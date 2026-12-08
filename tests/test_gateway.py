"""Offline tests for the n8n forwarding mode - n8n is mocked, no network needed.  Run:  python -m pytest -q"""
import json
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("PAGE_SOURCE", "local")
os.environ.setdefault("TRUSTED_PROXY_COUNT", "0")

import requests  # noqa: E402

from app import main as gw  # noqa: E402
from app.config import Config  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def n8n_mode():
    # These tests cover the n8n forwarding mode; tests/test_backend.py covers BACKEND=local.
    with mock.patch.object(Config, "BACKEND", "n8n"):
        yield


def client():
    app = gw.create_app()
    app.testing = True
    return app.test_client()


class FakeResp:
    def __init__(self, body, status=200):
        self.content = json.dumps(body).encode()
        self.status_code = status
        self.headers = {"Content-Type": "application/json; charset=utf-8"}
        self.ok = status < 400


def test_pages_served_locally():
    c = client()
    r = c.get("/bull-assessment")
    assert r.status_code == 200 and b"bull-assessment-api" in r.data
    r = c.get("/bull-assessment-admin")
    assert r.status_code == 200 and b"bull-assessment-api" in r.data


def test_api_forwarded_with_client_headers():
    c = client()
    with mock.patch.object(gw._session, "post", return_value=FakeResp({"ok": True, "test_name": "X"})) as p:
        r = c.post("/bull-assessment-api", json={"action": "config"},
                   headers={"User-Agent": "UA-1"}, environ_base={"REMOTE_ADDR": "10.1.2.3"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    url = p.call_args.args[0]
    hdrs = p.call_args.kwargs["headers"]
    assert url.endswith("/webhook/bull-assessment-api")
    assert hdrs["X-Forwarded-For"] == "10.1.2.3" and hdrs["User-Agent"] == "UA-1"
    assert json.loads(p.call_args.kwargs["data"]) == {"action": "config"}


def test_upstream_down_returns_json_error():
    c = client()
    with mock.patch.object(gw._session, "post", side_effect=requests.ConnectionError("x")):
        r = c.post("/bull-assessment-api", json={"action": "config"})
    assert r.status_code == 502 and r.get_json()["ok"] is False


def test_admin_ip_allowlist():
    with mock.patch.object(Config, "ADMIN_ALLOWED_IPS", ["192.168.1.0/24"]):
        c = client()
        assert c.get("/bull-assessment-admin", environ_base={"REMOTE_ADDR": "8.8.8.8"}).status_code == 403
        assert c.get("/bull-assessment-admin", environ_base={"REMOTE_ADDR": "192.168.1.5"}).status_code == 200
        r = c.post("/bull-assessment-api", json={"action": "admin_data"}, environ_base={"REMOTE_ADDR": "8.8.8.8"})
        assert r.status_code == 403


def test_otp_rate_limit():
    gw._otp_hits.clear()
    with mock.patch.object(Config, "OTP_LIMIT_PER_WINDOW", 2), \
         mock.patch.object(gw._session, "post", return_value=FakeResp({"ok": True})):
        c = client()
        env = {"REMOTE_ADDR": "10.9.9.9"}
        codes = [c.post("/bull-assessment-api", json={"action": "request_otp", "email": "a@b.c"},
                        environ_base=env).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_url_prefix():
    with mock.patch.object(Config, "URL_PREFIX", "/assessment"):
        c = client()
        assert c.get("/assessment/bull-assessment").status_code == 200
        assert c.get("/bull-assessment").status_code == 404
