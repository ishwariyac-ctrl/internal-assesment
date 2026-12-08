"""Bull Online Assessment - Python gateway for the n8n workflow.

Routes (relative to URL_PREFIX):
    GET  /bull-assessment          Candidate test page
    GET  /bull-assessment-admin    Admin console
    POST /bull-assessment-api      JSON API -> local backend (BACKEND=local) or the n8n webhook
    GET  /healthz                  Liveness / database or n8n check

The pages call the API with a path relative to their own URL, so the three
routes must stay side by side under the same prefix.
"""
import ipaddress
import json
import logging
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

import requests
from flask import Blueprint, Flask, Response, jsonify, request
from werkzeug.middleware.proxy_fix import ProxyFix

from . import backend
from .config import Config

log = logging.getLogger("bull_assessment")
PAGES_DIR = Path(__file__).resolve().parent / "pages"

# Hop-by-hop / transport headers that must not be copied between connections
_SKIP_RESPONSE_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailers", "transfer-encoding", "upgrade", "content-encoding", "content-length",
    "server", "date",
}

_session = requests.Session()
_session.headers.update({"Accept-Encoding": "gzip, deflate"})

# ---------------------------------------------------------------- page cache
_page_cache = {}  # name -> (fetched_at, html)
_page_lock = threading.Lock()


def _local_page(name: str) -> str:
    return (PAGES_DIR / f"{name}.html").read_text(encoding="utf-8")


def _n8n_headers(extra=None) -> dict:
    headers = {}
    if Config.N8N_AUTH_HEADER_NAME and Config.N8N_AUTH_HEADER_VALUE:
        headers[Config.N8N_AUTH_HEADER_NAME] = Config.N8N_AUTH_HEADER_VALUE
    if extra:
        headers.update(extra)
    return headers


def get_page(name: str, n8n_path: str) -> str:
    """Return page HTML: live from n8n (cached) with fallback to the bundled copy."""
    if Config.BACKEND == "local" or Config.PAGE_SOURCE != "n8n":
        return _local_page(name)

    now = time.time()
    with _page_lock:
        cached = _page_cache.get(name)
        if cached and now - cached[0] < Config.PAGE_CACHE_SECONDS:
            return cached[1]
    try:
        r = _session.get(
            Config.n8n_url(n8n_path),
            headers=_n8n_headers(),
            timeout=Config.N8N_TIMEOUT_SECONDS,
            verify=Config.VERIFY_TLS,
        )
        r.raise_for_status()
        r.encoding = r.encoding or "utf-8"
        html = r.text
        if "<html" not in html.lower():
            raise ValueError("n8n did not return an HTML page")
        with _page_lock:
            _page_cache[name] = (now, html)
        return html
    except Exception as exc:  # noqa: BLE001 - any failure falls back to the snapshot
        log.warning("Live page fetch failed for %s (%s); serving bundled copy", name, exc)
        with _page_lock:
            cached = _page_cache.get(name)
        return cached[1] if cached else _local_page(name)


# ------------------------------------------------------------- access checks
def client_ip() -> str:
    return request.remote_addr or ""


def admin_ip_allowed() -> bool:
    if not Config.ADMIN_ALLOWED_IPS:
        return True
    try:
        ip = ipaddress.ip_address(client_ip())
    except ValueError:
        return False
    for entry in Config.ADMIN_ALLOWED_IPS:
        try:
            if ip in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            log.error("Invalid ADMIN_ALLOWED_IPS entry: %s", entry)
    return False


_otp_hits = defaultdict(deque)
_otp_lock = threading.Lock()


def otp_rate_ok(ip: str) -> bool:
    limit = Config.OTP_LIMIT_PER_WINDOW
    if limit <= 0:
        return True
    now = time.time()
    with _otp_lock:
        q = _otp_hits[ip]
        while q and now - q[0] > Config.OTP_WINDOW_SECONDS:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


def api_error(code: str, msg: str, status: int):
    # Same shape the n8n workflow uses, so the pages show the message normally
    return jsonify({"ok": False, "code": code, "msg": msg}), status


# -------------------------------------------------------------------- routes
bp = Blueprint("assessment", __name__)


def _html(html: str) -> Response:
    resp = Response(html, mimetype="text/html")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@bp.get("/bull-assessment")
def candidate_page():
    return _html(get_page("candidate", Config.N8N_CANDIDATE_PATH))


@bp.get("/bull-assessment-admin")
def admin_page():
    if not admin_ip_allowed():
        return Response("Forbidden", status=403)
    return _html(get_page("admin", Config.N8N_ADMIN_PATH))


@bp.get("/bull-assessment-summary")
def summary_page():
    """One-candidate result graphs, linked from the results sheet. Needs an admin sign-in."""
    if not admin_ip_allowed():
        return Response("Forbidden", status=403)
    return _html(_local_page("summary"))


@bp.post("/bull-assessment-api")
def assessment_api():
    raw = request.get_data()
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        payload = {}
    action = str(payload.get("action", "")) if isinstance(payload, dict) else ""
    ip = client_ip()

    if action.startswith("admin_") and not admin_ip_allowed():
        return api_error("forbidden", "Admin access is not allowed from this network.", 403)
    if action in ("request_otp", "admin_request_otp") and not otp_rate_ok(ip):
        return api_error("rate_limited", "Too many OTP requests. Please wait a few minutes and try again.", 429)

    if Config.BACKEND == "local":
        started = time.time()
        body, status = backend.handle(payload if isinstance(payload, dict) else None, ip,
                                      request.headers.get("User-Agent", ""))
        log.info("api action=%s ok=%s ms=%d ip=%s", action or "-", body.get("ok"),
                 int((time.time() - started) * 1000), ip)
        resp = jsonify(body)
        resp.status_code = status
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # n8n "Normalize Request" reads the candidate IP from X-Forwarded-For and the
    # User-Agent for proctoring, so pass the real client values through.
    # Only the IP resolved by ProxyFix is sent, so a client cannot spoof it.
    headers = _n8n_headers({
        "Content-Type": "application/json",
        "User-Agent": request.headers.get("User-Agent", ""),
        "X-Forwarded-For": ip,
        "X-Real-IP": ip,
    })

    started = time.time()
    try:
        r = _session.post(
            Config.n8n_url(Config.N8N_API_PATH),
            data=raw,
            headers=headers,
            timeout=Config.N8N_TIMEOUT_SECONDS,
            verify=Config.VERIFY_TLS,
        )
    except requests.Timeout:
        log.error("n8n timeout action=%s ip=%s", action, ip)
        return api_error("upstream_timeout", "The server is taking too long. Please try again.", 504)
    except requests.RequestException as exc:
        log.error("n8n unreachable action=%s ip=%s err=%s", action, ip, exc)
        return api_error("upstream_error", "Unable to reach the assessment server. Please try again.", 502)

    log.info("api action=%s status=%s ms=%d ip=%s", action or "-", r.status_code,
             int((time.time() - started) * 1000), ip)

    resp = Response(r.content, status=r.status_code)
    for k, v in r.headers.items():
        if k.lower() not in _SKIP_RESPONSE_HEADERS:
            resp.headers[k] = v
    resp.headers.setdefault("Content-Type", "application/json; charset=utf-8")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/healthz")
def healthz():
    if Config.BACKEND == "local":
        out = {"ok": True, "backend": "local"}
        if request.args.get("deep") == "1":
            try:
                out.update(backend.health())
            except Exception as exc:  # noqa: BLE001
                log.error("Health check failed: %s", exc)
                out.update(ok=False, db="error")
        return jsonify(out), (200 if out["ok"] else 503)

    out = {"ok": True, "backend": "n8n", "page_source": Config.PAGE_SOURCE, "n8n": Config.N8N_BASE_URL}
    if request.args.get("deep") == "1":
        try:
            r = _session.post(Config.n8n_url(Config.N8N_API_PATH), json={"action": "config"},
                              headers=_n8n_headers(), timeout=15, verify=Config.VERIFY_TLS)
            out["n8n_status"] = r.status_code
            out["ok"] = r.ok
        except requests.RequestException as exc:
            out.update(ok=False, n8n_error=str(exc))
    return jsonify(out), (200 if out["ok"] else 503)


# ------------------------------------------------------------------- factory
def create_app() -> Flask:
    logging.basicConfig(level=Config.LOG_LEVEL,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = Config.MAX_BODY_MB * 1024 * 1024
    if Config.TRUSTED_PROXY_COUNT > 0:
        n = Config.TRUSTED_PROXY_COUNT
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n, x_prefix=n)

    app.register_blueprint(bp, url_prefix=Config.URL_PREFIX or None)

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        return resp

    @app.errorhandler(413)
    def too_large(_e):
        return api_error("too_large", f"Upload is larger than {Config.MAX_BODY_MB} MB.", 413)

    @app.get("/")
    def root():
        # Convenience redirect to the candidate page
        from flask import redirect
        return redirect(f"{Config.URL_PREFIX}/bull-assessment", code=302)

    if Config.BACKEND == "local":
        log.info("Gateway ready: prefix=%r backend=local db=%s", Config.URL_PREFIX or "/", Config.DB_PATH)
        if Config.DEV_FIXED_OTP:
            log.warning("DEV_FIXED_OTP is set: every OTP is the same value. Never use this on a server.")
        from . import mailer
        if not mailer.configured():
            log.warning("SMTP is not configured: OTP mail cannot be sent.")
    else:
        log.info("Gateway ready: prefix=%r n8n=%s pages=%s", Config.URL_PREFIX or "/",
                 Config.N8N_BASE_URL, Config.PAGE_SOURCE)
    return app
