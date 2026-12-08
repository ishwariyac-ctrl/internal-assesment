"""Tests for the local backend (BACKEND=local): SQLite + mail, no network.  Run:  python -m pytest -q"""
import json
import os
import re
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("PAGE_SOURCE", "local")
os.environ.setdefault("TRUSTED_PROXY_COUNT", "0")

from app import backend, mailer, store  # noqa: E402
from app import main as gw  # noqa: E402
from app.config import Config  # noqa: E402

ADMIN = "hr.admin@example.com"


@pytest.fixture
def env(tmp_path):
    """Fresh database, local backend, mail captured instead of sent."""
    sent = []

    def fake_send(to, subject, body):
        sent.append({"to": to, "subject": subject, "body": body})
        return None

    gw._otp_hits.clear()
    with mock.patch.object(Config, "BACKEND", "local"), \
         mock.patch.object(Config, "DB_PATH", str(tmp_path / "t.db")), \
         mock.patch.object(Config, "ADMIN_EMAILS", [ADMIN]), \
         mock.patch.object(Config, "SEED_SAMPLE_QUESTIONS", True), \
         mock.patch.object(Config, "DEV_FIXED_OTP", ""), \
         mock.patch.object(Config, "OTP_LIMIT_PER_WINDOW", 0), \
         mock.patch.object(mailer, "send", side_effect=fake_send), \
         mock.patch.object(mailer, "send_async", side_effect=fake_send), \
         mock.patch.object(backend, "OTP_RESEND_MS", 0):
        app = gw.create_app()
        app.testing = True
        yield app.test_client(), sent


def api(c, body, ip="10.0.0.5"):
    r = c.post("/bull-assessment-api", json=body, headers={"User-Agent": "pytest"},
               environ_base={"REMOTE_ADDR": ip})
    return r.get_json()


def last_otp(sent, to):
    m = [x for x in sent if x["to"] == to and "OTP" in x["subject"]][-1]
    return re.search(r"\b(\d{6})\b", m["subject"]).group(1)


def admin_login(c, sent):
    assert api(c, {"action": "admin_request_otp", "email": ADMIN})["ok"]
    r = api(c, {"action": "admin_verify_otp", "email": ADMIN, "otp": last_otp(sent, ADMIN)})
    assert r["ok"]
    return r["token"]


def open_test(c, sent, tok):
    r = api(c, {"action": "admin_save_settings", "token": tok, "settings": {"accepting": True, "q_count": 6}})
    assert r["ok"], r


def test_pages_and_health(env):
    c, _ = env
    assert c.get("/bull-assessment").status_code == 200
    assert c.get("/bull-assessment-admin").status_code == 200
    h = c.get("/healthz?deep=1").get_json()
    assert h["ok"] and h["backend"] == "local" and h["db"] == "ok"


def test_closed_until_admin_opens(env):
    c, sent = env
    assert api(c, {"action": "config"})["accepting"] is False
    r = api(c, {"action": "request_otp", "email": "a@b.com"})
    assert not r["ok"] and r["code"] == "closed"


def test_full_candidate_and_admin_flow(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    em = "cand@example.com"

    r = api(c, {"action": "request_otp", "email": em, "name": "Cand One", "phone": "9000000000", "consent": True})
    assert r["ok"] and r["mode"] == "new"
    otp = last_otp(sent, em)

    bad = api(c, {"action": "verify_otp", "email": em, "otp": "000000" if otp != "000000" else "111111"})
    assert not bad["ok"] and "attempt" in bad["msg"]

    v = api(c, {"action": "verify_otp", "email": em, "otp": otp})
    assert v["ok"] and v["mode"] == "start" and len(v["questions"]) == 6
    # OTP is single use
    assert not api(c, {"action": "verify_otp", "email": em, "otp": otp})["ok"]

    ans = {}
    for q in v["questions"]:
        ans[q["qid"]] = [q["options"][0]["o"]] if q["type"] in ("single", "multi") else \
            ("154" if q["type"] == "numeric" else "porosity")
    s = api(c, {"action": "save", "email": em, "token": v["token"], "answers": ans,
                "events": [{"t": 1, "type": "tab_hidden", "d": "x"}], "violations": 1})
    assert s["ok"]

    # re-entry restores answers and closes the old window
    api(c, {"action": "request_otp", "email": em})
    r2 = api(c, {"action": "verify_otp", "email": em, "otp": last_otp(sent, em)})
    assert r2["mode"] == "resume" and r2["resumes"] == 1 and r2["answers"] == ans
    old = api(c, {"action": "save", "email": em, "token": v["token"], "answers": ans})
    assert not old["ok"] and old["code"] == "session"

    sub = api(c, {"action": "submit", "email": em, "token": r2["token"], "answers": ans, "violations": 1,
                  "reason": "manual"})
    assert sub["ok"] and sub["reason"] == "manual"
    assert any("Submission received" in m["subject"] for m in sent if m["to"] == em)
    again = api(c, {"action": "request_otp", "email": em})
    assert not again["ok"] and again["code"] == "submitted"

    d = api(c, {"action": "admin_data", "token": tok})
    cand = d["candidates"][0]
    assert cand["status"] == "submitted" and cand["ip"] == "10.0.0.5" and cand["violations"] == 1
    assert "token" not in cand and "otp_hash" not in cand
    assert {"start", "resume", "submit", "admin_login"} <= {a["action"] for a in d["audit"]}

    short = [p for p in json.loads(cand["paper"]) if p["t"] == "short"]
    if short:
        g = api(c, {"action": "admin_grade", "token": tok, "target": em, "qid": short[0]["q"], "marks": 1})
        assert g["ok"]
    assert api(c, {"action": "admin_set_shortlist", "token": tok, "target": em, "shortlist": "Shortlisted"})["ok"]
    assert api(c, {"action": "admin_reset_candidate", "token": tok, "target": em, "reason": "test"})["ok"]
    assert api(c, {"action": "request_otp", "email": em})["ok"]


def test_scoring_and_violation_autosubmit(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    # only one single-choice question in the pool
    for q in api(c, {"action": "admin_data", "token": tok})["questions"]:
        api(c, {"action": "admin_toggle_question", "token": tok, "qid": q["qid"], "active": q["qid"] == "Q005"})
    em = "v@example.com"
    api(c, {"action": "request_otp", "email": em})
    v = api(c, {"action": "verify_otp", "email": em, "otp": last_otp(sent, em)})
    assert [q["qid"] for q in v["questions"]] == ["Q005"]
    right = 1  # key "B" = original option index 1
    r = api(c, {"action": "save", "email": em, "token": v["token"], "answers": {"Q005": [right]}, "violations": 3})
    assert r["ok"] and r["submitted"] and r["reason"] == "violations"
    cand = api(c, {"action": "admin_data", "token": tok})["candidates"][0]
    assert cand["score"] == 1 and cand["pct"] == 100 and cand["result"] == "Pass"


def test_otp_lockout_after_5_wrong(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    em = "x@example.com"
    api(c, {"action": "request_otp", "email": em})
    otp = last_otp(sent, em)
    wrong = "123456" if otp != "123456" else "654321"
    for _ in range(5):
        api(c, {"action": "verify_otp", "email": em, "otp": wrong})
    r = api(c, {"action": "verify_otp", "email": em, "otp": otp})
    assert not r["ok"] and "new OTP" in r["msg"]


def test_admin_auth_and_management(env):
    c, sent = env
    assert api(c, {"action": "admin_data", "token": "nope"})["code"] == "auth"
    assert api(c, {"action": "admin_request_otp", "email": "stranger@example.com"})["code"] == "auth_email"
    tok = admin_login(c, sent)
    assert api(c, {"action": "admin_add_admin", "token": tok, "target": "hr2@example.com", "role": "HR"})["ok"]
    # new admin can log in, then is removed and their session ends
    api(c, {"action": "admin_request_otp", "email": "hr2@example.com"})
    t2 = api(c, {"action": "admin_verify_otp", "email": "hr2@example.com",
                 "otp": last_otp(sent, "hr2@example.com")})["token"]
    assert api(c, {"action": "admin_data", "token": t2})["ok"]
    assert api(c, {"action": "admin_remove_admin", "token": tok, "target": "hr2@example.com"})["ok"]
    assert api(c, {"action": "admin_data", "token": t2})["code"] == "auth"
    assert not api(c, {"action": "admin_remove_admin", "token": tok, "target": ADMIN})["ok"]


def test_question_upload(env):
    c, sent = env
    tok = admin_login(c, sent)
    rows = [
        {"type": "single", "question": "2+2?", "option_a": "3", "option_b": "4", "answer": "B", "section": "Aptitude"},
        {"type": "multi", "question": "Primes?", "option_a": "2", "option_b": "3", "option_c": "4",
         "answer": "A, B", "section": "Aptitude"},
        {"type": "single", "question": "bad", "option_a": "x", "answer": "C"},
        {"type": "numeric", "question": "pi?", "answer": "abc"},
    ]
    r = api(c, {"action": "admin_upload_questions", "token": tok, "mode": "add", "rows": rows, "file": "q.xlsx"})
    assert r["ok"] and r["msg"].startswith("2 added") and len(r["errors"]) == 2
    r = api(c, {"action": "admin_upload_questions", "token": tok, "mode": "replace", "rows": rows[:1]})
    assert r["ok"]
    active = [q for q in api(c, {"action": "admin_data", "token": tok})["questions"] if q["active"]]
    assert len(active) == 1 and active[0]["question"] == "2+2?"


def test_mail_failure_is_reported(env, tmp_path):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    with mock.patch.object(mailer, "send", return_value="Could not send the mail."):
        r = api(c, {"action": "request_otp", "email": "m@example.com"})
    assert not r["ok"] and r["code"] == "mail"


def test_backup(env, tmp_path):
    c, _ = env
    api(c, {"action": "config"})
    dest = tmp_path / "copy.db"
    store.backup(str(dest))
    assert dest.stat().st_size > 0


def test_mailer_smtp_path():
    """The real mailer.send: STARTTLS, login and send, with the SMTP server mocked."""
    import importlib
    real = importlib.reload(mailer)  # undo any patching from fixtures
    with mock.patch.object(Config, "SMTP_HOST", "smtp.example.com"), \
         mock.patch.object(Config, "SMTP_PORT", 587), \
         mock.patch.object(Config, "SMTP_SSL", False), \
         mock.patch.object(Config, "SMTP_USER", "noreply@example.com"), \
         mock.patch.object(Config, "SMTP_PASSWORD", "pw"), \
         mock.patch.object(Config, "SMTP_FROM", "noreply@example.com"), \
         mock.patch("smtplib.SMTP") as smtp:
        s = smtp.return_value.__enter__.return_value
        assert real.send("a@example.com", "123456 is your OTP", "body") is None
        s.starttls.assert_called_once()
        s.login.assert_called_once_with("noreply@example.com", "pw")
        msg = s.send_message.call_args.args[0]
        assert msg["To"] == "a@example.com" and "123456" in msg["Subject"]
        smtp.return_value.__enter__.return_value.send_message.side_effect = OSError("refused")
        assert real.send("a@example.com", "x", "y") is not None
    with mock.patch.object(Config, "SMTP_HOST", ""), mock.patch.object(Config, "DEV_FIXED_OTP", ""):
        assert "not configured" in real.send("a@example.com", "x", "y")
