"""Local backend: implements every API action of the assessment without n8n.

Used when BACKEND=local. Request and reply shapes match what the candidate
and admin pages (app/pages/*.html) expect, which were built for the n8n
workflow "Bull Online Assessment - Portal and API".

Rules implemented here (review with HR before go-live):
- single / multi: full marks only when the selected options exactly match the
  key (no partial marks for multi). Wrong answer: minus `negative` marks.
- numeric: correct when |given - key| <= tolerance ("154|0.5"); else negative.
- short: 0 until an admin grades it; result is "Pending grading" until then.
- Pass when percent >= cutoff_pct.
- Re-entry: allowed within resume_window_min of the start time and up to
  max_resumes times. A new login closes the session in the older window.
- Auto-submit when window-leave count reaches max_violations, at time-up, or
  (on the next admin refresh / login attempt) 2 minutes after the deadline.
"""
import hashlib
import json
import logging
import random
import re
import secrets
import time
from datetime import datetime, timezone

from . import mailer
from .config import Config
from .store import on_first_connect, transaction

log = logging.getLogger("bull_assessment.backend")

LETTERS = "ABCDEFGH"
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
OTP_TTL_MS = 10 * 60 * 1000
OTP_MAX_TRIES = 5
OTP_RESEND_MS = 30 * 1000
SUBMIT_GRACE_MS = 2 * 60 * 1000
ADMIN_SESSION_MS = 12 * 3600 * 1000

DEFAULT_SETTINGS = {
    # Placeholder values: set the real ones in the admin console, Settings tab.
    "test_name": "Bull Machines Online Assessment",
    "duration_min": 30, "q_count": 20, "marks_per_q": 1, "negative": 0,
    "cutoff_pct": 50, "warn_at_min": 25, "max_violations": 3,
    "resume_window_min": 30, "max_resumes": 2,
    "accepting": False,  # closed until an admin switches it on
}


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _num(x):
    x = float(x)
    return int(x) if x.is_integer() else round(x, 2)


def _fmt_time(ms) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%d %b %Y %H:%M")


# ------------------------------------------------------------------ seeding
def _sample(qid, section, topic, diff, qtype, text, options, answer, shuffle=True):
    return {"qid": qid, "section": section, "topic": topic, "difficulty": diff, "role": "All",
            "qtype": qtype, "question": text, "image": "",
            "options": [{"t": o, "img": ""} for o in options], "answer": answer, "marks": None,
            "shuffle_opts": shuffle, "active": True, "updated_by": "sample", "updatedAt": iso_now()}


@on_first_connect
def _seed(db):
    if db.settings() is None:
        db.set_settings(dict(DEFAULT_SETTINGS))
    for email in Config.ADMIN_EMAILS:
        if EMAIL_RE.match(email) and not db.admin(email):
            db.put_admin({"email": email, "role": "Super admin", "active": True,
                          "added_by": "ADMIN_EMAILS", "added_ms": now_ms(), "removed_by": ""})
    if Config.SEED_SAMPLE_QUESTIONS and not db.questions():
        for q in [
            _sample("Q001", "Aptitude", "Percentages", "Easy", "single", "What is 20% of 150?",
                    ["25", "30", "35", "40"], "B"),
            _sample("Q002", "Aptitude", "Mensuration", "Medium", "numeric",
                    "Area of a circle of radius 7 cm, in cm2 (use pi = 22/7)?", [], "154|0.5", False),
            _sample("Q003", "Logical Reasoning", "Series", "Easy", "single",
                    "Next number in the series 2, 6, 12, 20, 30, ?", ["40", "42", "44", "36"], "B"),
            _sample("Q004", "Technical", "Hydraulics", "Medium", "multi",
                    "Which of these are hydraulic pump types? (select all that apply)",
                    ["Gear", "Vane", "Piston", "Venturi"], "A,B,C"),
            _sample("Q005", "Technical", "Units", "Easy", "single", "The SI unit of pressure is:",
                    ["Newton", "Pascal", "Joule", "Watt"], "B"),
            _sample("Q006", "Technical", "Welding", "Medium", "short",
                    "Name one common weld defect and its cause.", [],
                    "porosity - gas entrapment (evaluator key)", False),
            _sample("Q007", "Logical Reasoning", "Coding", "Medium", "single",
                    "If CAT is coded as DBU, how is DOG coded?", ["EPH", "EPG", "DPH", "FQI"], "A"),
            _sample("Q008", "Aptitude", "Time and work", "Medium", "numeric",
                    "A can finish a job in 10 days and B in 15 days. Working together, in how many days?",
                    [], "6", False),
        ]:
            db.put_question(q)


# ------------------------------------------------------------------ helpers
class Ctx:
    def __init__(self, db, ip, ua):
        self.db, self.ip, self.ua = db, ip, ua
        self.settings = db.settings() or dict(DEFAULT_SETTINGS)
        self.me = None
        self.otp_mail = None      # (to, subject, body) sent after commit; failure is reported
        self.later_mail = []      # sent after commit in the background

    def audit(self, actor, action, detail=""):
        self.db.audit(now_ms(), actor, action, detail)


def err(code, msg):
    return {"ok": False, "code": code, "msg": msg}


def ok(**kw):
    out = {"ok": True}
    out.update(kw)
    return out


def _hash_otp(salt, otp):
    return hashlib.sha256(f"{salt}:{otp}".encode()).hexdigest()


def _issue_otp(rec):
    """Set a new OTP on a candidate/admin record. Returns the plain OTP."""
    otp = Config.DEV_FIXED_OTP or f"{secrets.randbelow(10 ** 6):06d}"
    rec["otp_salt"] = secrets.token_hex(8)
    rec["otp_hash"] = _hash_otp(rec["otp_salt"], otp)
    rec["otp_exp"] = now_ms() + OTP_TTL_MS
    rec["otp_tries"] = 0
    rec["otp_sent_ms"] = now_ms()
    return otp


def _check_otp(rec, otp):
    """Returns None if OTP is valid (and consumes it), else an error dict."""
    if not rec.get("otp_hash"):
        return err("otp", "Request an OTP first.")
    if now_ms() > rec.get("otp_exp", 0):
        return err("otp", "The OTP has expired. Please request a new one.")
    if rec.get("otp_tries", 0) >= OTP_MAX_TRIES:
        return err("otp", "Too many wrong attempts. Please request a new OTP.")
    if not secrets.compare_digest(_hash_otp(rec.get("otp_salt", ""), str(otp or "").strip()),
                                  rec["otp_hash"]):
        rec["otp_tries"] = rec.get("otp_tries", 0) + 1
        left = OTP_MAX_TRIES - rec["otp_tries"]
        return err("otp", f"Incorrect OTP. {left} attempt(s) left." if left else
                   "Too many wrong attempts. Please request a new OTP.")
    for k in ("otp_hash", "otp_salt", "otp_exp", "otp_tries"):
        rec.pop(k, None)
    return None


def _resend_wait(rec):
    sent = rec.get("otp_sent_ms") or 0
    wait = (sent + OTP_RESEND_MS - now_ms()) // 1000
    return wait if wait > 0 else 0


def _otp_mail(ctx, email, otp):
    s = ctx.settings
    body = (f"Dear Candidate,\n\nYour one-time password (OTP) for {s['test_name']} is:\n\n    {otp}\n\n"
            f"It is valid for {OTP_TTL_MS // 60000} minutes. Do not share it with anyone.\n\n"
            "If you did not request this OTP, please ignore this mail.\n\n"
            "Regards,\nBull Machines Pvt Ltd\n")
    ctx.otp_mail = (email, f"{otp} is your OTP for {s['test_name']}", body)


# ------------------------------------------------------------------ scoring
def q_marks(ctx, q):
    m = q.get("marks")
    return float(m) if m not in (None, "") else float(ctx.settings["marks_per_q"])


def score_candidate(ctx, c):
    s = ctx.settings
    neg = float(s.get("negative") or 0)
    paper = json.loads(c.get("paper") or "[]")
    answers = json.loads(c.get("answers") or "{}")
    grades = c.get("grades") or {}
    detail, secs = [], {}
    tot = {"score": 0.0, "max": 0.0, "right": 0, "wrong": 0, "skipped": 0, "pending": 0}
    for p in paper:
        qid, qt, key, m = p["q"], p["t"], str(p["a"]), float(p["m"])
        given = answers.get(qid)
        st, got = "skipped", 0.0
        if qt in ("single", "multi"):
            g = sorted({int(x) for x in (given or []) if str(x).lstrip("-").isdigit()})
            k = sorted({LETTERS.index(x) for x in re.split(r"[,\s]+", key.upper()) if x and x in LETTERS})
            if g:
                st, got = ("right", m) if g == k else ("wrong", -neg)
        elif qt == "numeric":
            g = str(given if given is not None else "").strip()
            if g:
                val, _, tol = key.partition("|")
                try:
                    good = abs(float(g) - float(val)) <= float(tol or 0) + 1e-9
                except ValueError:
                    good = False
                st, got = ("right", m) if good else ("wrong", -neg)
        else:  # short answer: graded by an admin
            if str(given or "").strip():
                if qid in grades:
                    got = float(grades[qid])
                    st = "right" if got > 0 else "wrong"
                else:
                    st = "pending"
        detail.append({"q": qid, "st": st, "got": _num(got)})
        sec = secs.setdefault(p.get("s") or "General",
                              {"score": 0.0, "max": 0.0, "right": 0, "wrong": 0, "skipped": 0, "pending": 0})
        for bucket in (sec, tot):
            bucket["score"] += got
            bucket["max"] += m
            bucket[st] += 1
    for sec in secs.values():
        sec["pct"] = round(sec["score"] / sec["max"] * 100, 1) if sec["max"] else 0
        sec["score"], sec["max"] = _num(sec["score"]), _num(sec["max"])
    pct = round(tot["score"] / tot["max"] * 100, 1) if tot["max"] else 0
    c.update(score=_num(tot["score"]), max_score=_num(tot["max"]), pct=pct,
             right=tot["right"], wrong=tot["wrong"], skipped=tot["skipped"],
             section_scores=json.dumps(secs), detail=detail,
             result="Pending grading" if tot["pending"] else
             ("Pass" if pct >= float(s.get("cutoff_pct") or 0) else "Fail"))


def finalize(ctx, c, reason):
    c["status"] = "submitted"
    c["submitted_ms"] = now_ms()
    c["submit_reason"] = reason
    c["token"] = ""
    score_candidate(ctx, c)
    ctx.db.put_candidate(c)
    ctx.audit(c["email"], "submit", f"reason={reason} score={c['score']}/{c['max_score']} ({c['pct']}%)")
    if Config.SEND_CONFIRMATION_MAIL:
        s = ctx.settings
        ctx.later_mail.append((
            c["email"], f"Submission received - {s['test_name']}",
            f"Dear {c.get('name') or 'Candidate'},\n\nYour answers for {s['test_name']} were recorded on "
            f"{_fmt_time(c['submitted_ms'])}.\n\nHR will contact you about the next steps.\n\n"
            "Regards,\nBull Machines Pvt Ltd\n"))


def _expire_if_overdue(ctx, c):
    if c and c.get("status") == "in_progress" and now_ms() > (c.get("deadline_ms") or 0) + SUBMIT_GRACE_MS:
        finalize(ctx, c, "time_expired")
        return True
    return False


# ------------------------------------------------------------ candidate flow
def _build_paper(ctx, c):
    pool = [q for q in ctx.db.questions() if q.get("active")]
    picked = random.sample(pool, min(int(ctx.settings["q_count"]), len(pool)))
    c["paper"] = json.dumps([{"q": q["qid"], "s": q.get("section") or "General", "t": q["qtype"],
                              "a": q["answer"], "m": _num(q_marks(ctx, q))} for q in picked])
    order = {}
    for q in picked:
        idx = list(range(len(q.get("options") or [])))
        if q.get("shuffle_opts"):
            random.shuffle(idx)
        order[q["qid"]] = idx
    c["opt_order"] = order


def _candidate_questions(ctx, c):
    out = []
    for p in json.loads(c.get("paper") or "[]"):
        q = ctx.db.question(p["q"]) or {}
        opts = q.get("options") or []
        order = (c.get("opt_order") or {}).get(p["q"], list(range(len(opts))))
        out.append({"qid": p["q"], "type": p["t"], "text": q.get("question", ""), "image": q.get("image", ""),
                    "options": [{"o": i, "t": opts[i].get("t", ""), "img": opts[i].get("img", "")}
                                for i in order if i < len(opts)]})
    return out


def _resume_block(ctx, c):
    s = ctx.settings
    if now_ms() - (c.get("start_ms") or 0) > int(s["resume_window_min"]) * 60000:
        return "The re-entry window for this test has closed. Please contact HR."
    if int(c.get("resumes") or 0) >= int(s["max_resumes"]):
        return "You have used all allowed re-entries. Please contact HR."
    return None


def a_config(ctx, _b):
    s = ctx.settings
    return ok(test_name=s["test_name"], q_count=s["q_count"], marks_per_q=s["marks_per_q"],
              duration_min=s["duration_min"], max_violations=s["max_violations"],
              resume_window_min=s["resume_window_min"], max_resumes=s["max_resumes"],
              negative=s["negative"], accepting=bool(s["accepting"]))


def a_request_otp(ctx, b):
    email = str(b.get("email", "")).strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        return err("email", "Please enter a valid email ID.")
    c = ctx.db.candidate(email)
    if _expire_if_overdue(ctx, c) or (c and c["status"] == "submitted"):
        return err("submitted", "You have already submitted this test.")
    mode = "new"
    if c and c["status"] == "in_progress":
        block = _resume_block(ctx, c)
        if block:
            return err("resume", block)
        mode = "resume"
    elif not ctx.settings["accepting"]:
        return err("closed", "The assessment is not accepting candidates at present.")
    if c and _resend_wait(c):
        return err("wait", f"Please wait {_resend_wait(c)} seconds before requesting another OTP.")
    if not c:
        c = {"email": email, "status": "otp_sent", "violations": 0, "resumes": 0, "createdAt": iso_now(),
             "answers": "{}", "events": "[]", "paper": "[]", "shortlist": "", "grades": {}}
    for k in ("name", "phone"):
        v = str(b.get(k) or "").strip()[:120]
        if v:
            c[k] = v
    if "consent" in b:
        c["consent"] = bool(b.get("consent"))
    c["ip"] = ctx.ip
    _otp_mail(ctx, email, _issue_otp(c))
    ctx.db.put_candidate(c)
    ctx.audit(email, "request_otp", f"mode={mode} ip={ctx.ip}")
    return ok(mode=mode, msg=f"OTP sent to {email}. Please check your inbox and spam folder.")


def a_verify_otp(ctx, b):
    email = str(b.get("email", "")).strip().lower()
    c = ctx.db.candidate(email)
    if not c:
        return err("otp", "Request an OTP first.")
    if _expire_if_overdue(ctx, c) or c["status"] == "submitted":
        return err("submitted", "You have already submitted this test.")
    bad = _check_otp(c, b.get("otp"))
    if bad:
        ctx.db.put_candidate(c)  # keep the failed-attempt count
        return bad
    s = ctx.settings
    if c["status"] == "in_progress":
        block = _resume_block(ctx, c)
        if block:
            ctx.db.put_candidate(c)
            return err("resume", block)
        c["resumes"] = int(c.get("resumes") or 0) + 1
        mode = "resume"
        ctx.audit(email, "resume", f"re-entry {c['resumes']} ip={ctx.ip}")
    else:
        if not s["accepting"]:
            ctx.db.put_candidate(c)
            return err("closed", "The assessment is not accepting candidates at present.")
        _build_paper(ctx, c)
        if not json.loads(c["paper"]):
            ctx.db.put_candidate(c)
            return err("no_questions", "No questions are available. Please contact HR.")
        t = now_ms()
        c.update(status="in_progress", start_ms=t, deadline_ms=t + int(s["duration_min"]) * 60000,
                 answers="{}", events="[]", violations=0, resumes=0, grades={})
        mode = "start"
        ctx.audit(email, "start", f"ip={ctx.ip} ua={ctx.ua[:120]}")
    c["token"] = secrets.token_urlsafe(24)
    c["ip"] = ctx.ip
    c["ua"] = ctx.ua[:300]
    ctx.db.put_candidate(c)
    return ok(mode=mode, token=c["token"], email=email, name=c.get("name", ""), test_name=s["test_name"],
              questions=_candidate_questions(ctx, c), answers=json.loads(c["answers"]),
              deadline_ms=c["deadline_ms"], now=now_ms(),
              warn_at_ms=c["start_ms"] + int(s["warn_at_min"]) * 60000,
              max_violations=int(s["max_violations"]), violations=int(c.get("violations") or 0),
              resumes=c["resumes"], max_resumes=int(s["max_resumes"]))


def _session_candidate(ctx, b):
    c = ctx.db.candidate(str(b.get("email", "")).strip().lower())
    if not c:
        return None, err("session", "Session not found. Please log in again.")
    if c["status"] == "submitted":
        return None, err("submitted", "Your test has already been submitted.")
    tok = str(b.get("token") or "")
    if c["status"] != "in_progress" or not tok or not secrets.compare_digest(tok, c.get("token") or ""):
        return None, err("session", "This test was opened in another window or device. This window is closed.")
    return c, None


def _apply_progress(c, b):
    if isinstance(b.get("answers"), dict):
        c["answers"] = json.dumps(b["answers"])[:500000]
    ev = b.get("events")
    if isinstance(ev, list) and ev:
        old = json.loads(c.get("events") or "[]")
        c["events"] = json.dumps((old + [e for e in ev if isinstance(e, dict)])[-2000:])
    try:
        c["violations"] = max(int(c.get("violations") or 0), int(b.get("violations") or 0))
    except (TypeError, ValueError):
        pass


def a_save(ctx, b):
    c, e = _session_candidate(ctx, b)
    if e:
        return e
    _apply_progress(c, b)
    if now_ms() > c["deadline_ms"]:
        ctx.db.put_candidate(c)
        return err("timeup", "Time is over.")
    if c["violations"] >= int(ctx.settings["max_violations"]):
        finalize(ctx, c, "violations")
        return ok(submitted=True, reason="violations", msg="Your test has been submitted.")
    ctx.db.put_candidate(c)
    return ok(saved_at=now_ms())


def a_submit(ctx, b):
    c, e = _session_candidate(ctx, b)
    if e:
        return e
    _apply_progress(c, b)
    reason = str(b.get("reason") or "manual")
    if reason not in ("manual", "time", "violations"):
        reason = "manual"
    if now_ms() > c["deadline_ms"] and reason == "manual":
        reason = "time"
    finalize(ctx, c, reason)
    return ok(submitted=True, reason=reason, msg="Your test has been submitted.")


# ---------------------------------------------------------------- admin flow
def a_admin_request_otp(ctx, b):
    email = str(b.get("email", "")).strip().lower()
    a = ctx.db.admin(email)
    if not a or a.get("active") is False:
        ctx.audit(email[:254], "admin_login_denied", f"ip={ctx.ip}")
        return err("auth_email", "This email ID is not an admin.")
    if _resend_wait(a):
        return err("wait", f"Please wait {_resend_wait(a)} seconds before requesting another OTP.")
    otp = _issue_otp(a)
    ctx.db.put_admin(a)
    ctx.otp_mail = (email, f"{otp} is your admin OTP - {ctx.settings['test_name']}",
                    f"Your admin console OTP is:\n\n    {otp}\n\nIt is valid for {OTP_TTL_MS // 60000} minutes."
                    f"\nRequested from IP {ctx.ip}. If this was not you, inform IT.\n\nBull Machines Pvt Ltd\n")
    return ok(msg=f"OTP sent to {email}.")


def a_admin_verify_otp(ctx, b):
    email = str(b.get("email", "")).strip().lower()
    a = ctx.db.admin(email)
    if not a or a.get("active") is False:
        return err("otp", "Request an OTP first.")
    bad = _check_otp(a, b.get("otp"))
    ctx.db.put_admin(a)
    if bad:
        return bad
    tok = secrets.token_urlsafe(32)
    ctx.db.sessions_purge(now_ms())
    ctx.db.session_create(tok, email, now_ms() + ADMIN_SESSION_MS)
    ctx.audit(email, "admin_login", f"ip={ctx.ip}")
    return ok(token=tok, email=email)


_HIDDEN_CAND = {"otp_hash", "otp_salt", "otp_exp", "otp_tries", "otp_sent_ms", "token", "opt_order", "grades"}
_HIDDEN_ADMIN = {"otp_hash", "otp_salt", "otp_exp", "otp_tries", "otp_sent_ms"}


def a_admin_data(ctx, _b):
    cands = []
    for c in ctx.db.candidates():
        _expire_if_overdue(ctx, c)
        cands.append({k: v for k, v in c.items() if k not in _HIDDEN_CAND})
    admins = [{k: v for k, v in a.items() if k not in _HIDDEN_ADMIN} for a in ctx.db.admins()]
    return ok(me=ctx.me, settings=ctx.settings, candidates=cands, questions=ctx.db.questions(),
              admins=admins, audit=ctx.db.audit_list())


def _target(ctx, b):
    return ctx.db.candidate(str(b.get("target", "")).strip().lower())


def a_admin_grade(ctx, b):
    c = _target(ctx, b)
    if not c or c.get("status") != "submitted":
        return err("target", "Candidate not found or not submitted.")
    paper = {p["q"]: p for p in json.loads(c.get("paper") or "[]")}
    qid = str(b.get("qid", ""))
    if qid not in paper:
        return err("qid", "Question is not in this candidate's paper.")
    try:
        marks = float(b.get("marks"))
    except (TypeError, ValueError):
        return err("marks", "Enter the marks as a number.")
    if not 0 <= marks <= float(paper[qid]["m"]):
        return err("marks", f"Marks must be between 0 and {paper[qid]['m']}.")
    c.setdefault("grades", {})[qid] = marks
    score_candidate(ctx, c)
    ctx.db.put_candidate(c)
    ctx.audit(ctx.me, "admin_grade", f"{c['email']} {qid}={marks}")
    return ok(msg=f"Saved. New score {c['score']} / {c['max_score']} ({c['result']}).")


def a_admin_set_shortlist(ctx, b):
    c = _target(ctx, b)
    if not c:
        return err("target", "Candidate not found.")
    val = str(b.get("shortlist") or "")
    if val not in ("", "Shortlisted", "On hold", "Rejected"):
        return err("shortlist", "Invalid shortlist value.")
    c["shortlist"] = val
    ctx.db.put_candidate(c)
    ctx.audit(ctx.me, "admin_set_shortlist", f"{c['email']} -> {val or 'Not set'}")
    return ok(msg="Shortlist status saved")


def a_admin_reset_candidate(ctx, b):
    c = _target(ctx, b)
    if not c:
        return err("target", "Candidate not found.")
    ctx.audit(ctx.me, "admin_reset_candidate",
              f"{c['email']} reason={str(b.get('reason', ''))[:300]} previous={c.get('status')} "
              f"score={c.get('score')} answers={c.get('answers')}")
    for k in ("start_ms", "deadline_ms", "submitted_ms", "submit_reason", "score", "max_score", "pct", "result",
              "right", "wrong", "skipped", "section_scores", "detail", "token", "opt_order"):
        c.pop(k, None)
    c.update(status="reset", answers="{}", events="[]", paper="[]", violations=0, resumes=0, grades={})
    ctx.db.put_candidate(c)
    return ok(msg="Re-attempt allowed")


def a_admin_toggle_question(ctx, b):
    q = ctx.db.question(str(b.get("qid", "")))
    if not q:
        return err("qid", "Question not found.")
    q["active"] = bool(b.get("active"))
    q["updated_by"], q["updatedAt"] = ctx.me, iso_now()
    ctx.db.put_question(q)
    ctx.audit(ctx.me, "admin_toggle_question", f"{q['qid']} active={q['active']}")
    return ok(msg=f"{q['qid']} is now {'active' if q['active'] else 'inactive'}")


def _yn(v, default):
    v = str(v or "").strip().upper()
    return default if not v else v in ("Y", "YES", "TRUE", "1")


def _is_img(v):
    return bool(re.match(r"^(https?://|data:image/)", v, re.I))


def a_admin_upload_questions(ctx, b):
    rows = b.get("rows") or []
    if not isinstance(rows, list) or not rows:
        return err("rows", "No question rows found. Use the template.")
    mode = "replace" if b.get("mode") == "replace" else "add"
    bank = {q["qid"]: q for q in ctx.db.questions()}
    nums = [int(m.group(1)) for k in bank for m in [re.match(r"^Q(\d+)$", k)] if m]
    nxt = max(nums or [0]) + 1
    errors, seen, added, updated = [], set(), 0, 0
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            continue
        line = f"Row {i + 2}"

        def g(k, r=r):
            return str(r.get(k, "") or "").strip()

        qtype = g("type").lower()
        if qtype not in ("single", "multi", "numeric", "short"):
            errors.append(f"{line}: type must be single, multi, numeric or short.")
            continue
        if not g("question"):
            errors.append(f"{line}: question is blank.")
            continue
        qid = g("qid").upper()
        if qid and not re.match(r"^[A-Z0-9_-]{1,20}$", qid):
            errors.append(f"{line}: qid may contain only letters, digits, - and _.")
            continue
        if qid in seen:
            errors.append(f"{line}: qid {qid} appears twice in the file.")
            continue
        old = bank.get(qid) if qid else None
        old_opts = (old or {}).get("options") or []
        opts = []
        for j, col in enumerate("abcdef"):
            v = g(f"option_{col}")
            if not v:
                continue
            if v == "[image]":
                opts.append({"t": "", "img": old_opts[j]["img"] if j < len(old_opts) else ""})
            elif _is_img(v):
                opts.append({"t": "", "img": v})
            else:
                opts.append({"t": v, "img": ""})
        ans = g("answer")
        if qtype in ("single", "multi"):
            letters = [x for x in re.split(r"[,\s]+", ans.upper()) if x]
            if len(opts) < 2:
                errors.append(f"{line}: at least two options are needed.")
                continue
            if not letters or any(x not in LETTERS[:len(opts)] for x in letters):
                errors.append(f"{line}: answer must be option letters A-{LETTERS[len(opts) - 1]}.")
                continue
            if qtype == "single" and len(letters) != 1:
                errors.append(f"{line}: single type needs exactly one answer letter.")
                continue
            ans = ",".join(sorted(set(letters)))
        elif qtype == "numeric":
            try:
                val, _, tol = ans.partition("|")
                float(val)
                float(tol or 0)
            except ValueError:
                errors.append(f"{line}: numeric answer must be value or value|tolerance, e.g. 154|0.5.")
                continue
        marks = g("marks")
        if marks:
            try:
                marks = _num(marks)
            except ValueError:
                errors.append(f"{line}: marks must be a number.")
                continue
        img = g("image_url")
        if img in ("", "[embedded]"):
            img = (old or {}).get("image", "")
        if not qid:
            while f"Q{nxt:03d}" in bank:
                nxt += 1
            qid = f"Q{nxt:03d}"
            nxt += 1
        if qid in bank:
            updated += 1
        else:
            added += 1
        bank[qid] = {"qid": qid, "section": g("section") or "General", "topic": g("topic"),
                     "difficulty": g("difficulty"), "role": g("role") or "All", "qtype": qtype,
                     "question": g("question"), "image": img, "options": opts, "answer": ans,
                     "marks": marks if marks != "" else None,
                     "shuffle_opts": _yn(r.get("shuffle_options"), True), "active": _yn(r.get("active"), True),
                     "updated_by": ctx.me, "updatedAt": iso_now()}
        ctx.db.put_question(bank[qid])
        seen.add(qid)
    deactivated = 0
    if mode == "replace" and seen:
        for k, q in bank.items():
            if k not in seen and q.get("active"):
                q["active"] = False
                q["updated_by"], q["updatedAt"] = ctx.me, iso_now()
                ctx.db.put_question(q)
                deactivated += 1
    msg = (f"{added} added, {updated} updated" + (f", {deactivated} deactivated" if mode == "replace" else "")
           + (f", {len(errors)} row(s) skipped." if errors else "."))
    ctx.audit(ctx.me, "admin_upload_questions", f"file={str(b.get('file', ''))[:120]} mode={mode} {msg}")
    out = {"ok": bool(seen), "msg": msg}
    if errors:
        out["errors"] = errors[:200]
    return out


def a_admin_save_settings(ctx, b):
    src = b.get("settings") or {}
    s = ctx.settings
    try:
        new = dict(s)
        if "test_name" in src:
            new["test_name"] = str(src["test_name"]).strip()[:150] or s["test_name"]
        for k in ("duration_min", "q_count", "warn_at_min", "max_violations", "resume_window_min", "max_resumes"):
            if k in src:
                new[k] = int(float(src[k]))
        for k in ("marks_per_q", "negative", "cutoff_pct"):
            if k in src:
                new[k] = _num(src[k])
        if "accepting" in src:
            new["accepting"] = bool(src["accepting"])
    except (TypeError, ValueError):
        return err("settings", "All settings except the test name must be numbers.")
    if new["duration_min"] < 1 or new["q_count"] < 1 or new["max_violations"] < 1:
        return err("settings", "Duration, questions per candidate and window-leave limit must be at least 1.")
    if not 0 < new["warn_at_min"] < new["duration_min"]:
        return err("settings", "Warning minute must be between 0 and the duration.")
    if new["negative"] < 0 or not 0 <= new["cutoff_pct"] <= 100 or new["marks_per_q"] <= 0:
        return err("settings", "Check marks, negative marks and cut-off % values.")
    ctx.db.set_settings(new)
    ctx.audit(ctx.me, "admin_save_settings", json.dumps(new))
    return ok(msg="Settings saved")


def a_admin_add_admin(ctx, b):
    email = str(b.get("target", "")).strip().lower()
    if not EMAIL_RE.match(email):
        return err("target", "Enter a valid email ID.")
    role = str(b.get("role") or "HR")[:40]
    a = ctx.db.admin(email)
    if a and a.get("active") is not False:
        return err("target", "Already an admin.")
    a = a or {"email": email}
    a.update(active=True, role=role, added_by=ctx.me, added_ms=now_ms(), removed_by="")
    ctx.db.put_admin(a)
    ctx.audit(ctx.me, "admin_add_admin", f"{email} role={role}")
    return ok(msg=f"{email} added as admin")


def a_admin_remove_admin(ctx, b):
    email = str(b.get("target", "")).strip().lower()
    a = ctx.db.admin(email)
    if not a or a.get("active") is False:
        return err("target", "Admin not found.")
    if email == ctx.me:
        return err("target", "You cannot remove yourself.")
    a.update(active=False, removed_by=ctx.me)
    ctx.db.put_admin(a)
    ctx.db.sessions_delete_for(email)
    ctx.audit(ctx.me, "admin_remove_admin", email)
    return ok(msg=f"{email} removed")


PUBLIC = {
    "config": a_config, "request_otp": a_request_otp, "verify_otp": a_verify_otp,
    "start": a_verify_otp, "resume": a_verify_otp, "otp_resume": a_verify_otp,
    "save": a_save, "submit": a_submit,
    "admin_request_otp": a_admin_request_otp, "admin_verify_otp": a_admin_verify_otp,
}
ADMIN = {
    "admin_data": a_admin_data, "admin_grade": a_admin_grade,
    "admin_set_shortlist": a_admin_set_shortlist, "admin_reset_candidate": a_admin_reset_candidate,
    "admin_toggle_question": a_admin_toggle_question, "admin_upload_questions": a_admin_upload_questions,
    "admin_save_settings": a_admin_save_settings, "admin_add_admin": a_admin_add_admin,
    "admin_remove_admin": a_admin_remove_admin,
}


def handle(payload, ip: str, ua: str):
    """Run one API action. Returns (reply_dict, http_status)."""
    if not isinstance(payload, dict):
        return err("bad_request", "Invalid request."), 400
    action = str(payload.get("action", ""))
    fn = PUBLIC.get(action) or ADMIN.get(action)
    if not fn:
        return err("action", "Unknown action."), 400
    try:
        with transaction(write=action != "config") as db:
            ctx = Ctx(db, ip, ua or "")
            if action in ADMIN:
                me = db.session_email(str(payload.get("token") or ""), now_ms())
                admin = db.admin(me) if me else None
                if not admin or admin.get("active") is False:
                    return err("auth", "Your admin session has expired. Please log in again."), 200
                ctx.me = me
            reply = fn(ctx, payload)
    except Exception:  # noqa: BLE001
        log.exception("action=%s failed", action)
        return err("server_error", "Server error. Please try again."), 500

    # Mail is sent after the transaction so the database is never locked during SMTP.
    if ctx.otp_mail and reply.get("ok"):
        fail = mailer.send(*ctx.otp_mail)
        if fail:
            return err("mail", fail), 200
    for m in ctx.later_mail:
        mailer.send_async(*m)
    return reply, 200


def health():
    with transaction(write=False) as db:
        db.settings()
    return {"db": "ok", "mail_configured": mailer.configured()}
