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

from app import backend, mailer, question_bank, store  # noqa: E402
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
         mock.patch.object(Config, "SHEET_WEBHOOK_URL", ""), \
         mock.patch.object(Config, "RESULTS_XLSX", ""), \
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
    c, _ = env
    assert api(c, {"action": "config"})["accepting"] is False
    r = api(c, dict(FORM, action="login"))
    assert not r["ok"] and r["code"] == "closed"


FORM = {"name": "Cand One", "phone": "9000000000", "bull_id": "bl-1001", "email": "cand@example.com", "consent": True}


def login(c, sent=None, em="cand@example.com", **extra):
    """Sign in with the details form. Returns the reply (menu, or a resumed test)."""
    form = dict(FORM, action="login", email=em, bull_id=extra.pop("bull_id", "BL-" + str(abs(hash(em)) % 10 ** 6)))
    form.update(extra)
    return api(c, form)


def start(c, em, token, **kw):
    api(c, {"action": "camera_ok", "email": em, "token": token})
    return api(c, dict({"action": "start_stage", "email": em, "token": token}, **kw))


KEYS = {q["qid"]: q["answer"] for q in question_bank.build_bank()}


def answer_all(qs, right=True):
    """Answer every question: the correct option (right) or the first option shown."""
    out = {}
    for q in qs:
        if q["type"] == "single" and right and q["qid"] in KEYS:
            out[q["qid"]] = ["ABCDEFGH".index(KEYS[q["qid"]])]
        elif q["type"] in ("single", "multi", "scale"):
            out[q["qid"]] = [q["options"][0]["o"]]
        else:
            out[q["qid"]] = "154"
    return out


def submit(c, em, token, ans, reason="manual", violations=0):
    return api(c, {"action": "submit", "email": em, "token": token, "answers": ans, "violations": violations,
                   "reason": reason})


def test_login_form_validation_and_identity(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    for field, bad, code in [("name", "A", "name"), ("phone", "12345", "phone"), ("bull_id", "!", "bull_id"),
                             ("email", "nope", "email")]:
        r = api(c, dict(FORM, action="login", **{field: bad}))
        assert not r["ok"] and r["code"] == code, (field, r)
    assert api(c, dict(FORM, action="login", consent=False))["code"] == "consent"
    r = api(c, dict(FORM, action="login"))
    assert r["ok"] and r["mode"] == "menu" and r["email"] == "cand@example.com"
    # same mail ID with another Bull ID, and the same Bull ID with another mail ID, are refused
    assert api(c, dict(FORM, action="login", bull_id="BL-9999"))["code"] == "mismatch"
    assert api(c, dict(FORM, action="login", email="other@example.com"))["code"] == "duplicate"
    # the Bull ID is case-insensitive and the candidate row carries all four details
    assert api(c, dict(FORM, action="login", bull_id="Bl-1001"))["ok"]
    cand = api(c, {"action": "admin_data", "token": tok})["candidates"][0]
    assert (cand["name"], cand["phone"], cand["bull_id"], cand["email"]) == ("Cand One", "9000000000", "BL-1001",
                                                                           "cand@example.com")


def test_four_tests_any_order_then_thank_you(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    em = "cand@example.com"
    v = login(c, sent, em, bull_id="BL-1")
    assert v["ok"] and v["mode"] == "menu" and "questions" not in v
    assert [m["name"] for m in v["menu"]] == ["Aptitude", "Mindset Quiz", "Engineering GK Quiz", "Technical"]
    assert [s["name"] for s in v["menu"][3]["stages"]] == ["Mechanical", "Electrical", "Electronics"]
    t = v["token"]

    # a test can be picked first, whichever it is: GK before Aptitude
    g = start(c, em, t, round="gk")
    assert g["stage"]["name"] == "Engineering GK Quiz" and len(g["questions"]) == 25
    s = submit(c, em, t, answer_all(g["questions"]))
    assert s["ok"] and not s["all_done"] and [m["status"] for m in s["menu"]] == ["new", "new", "done", "new"]
    assert start(c, em, t, round="gk")["code"] == "round"  # each test only once

    # Mindset: rating scale in a fixed order
    m = start(c, em, t, round="mindset")
    assert {q["type"] for q in m["questions"]} == {"scale"} and len(m["questions"]) == 20
    assert [o["t"] for o in m["questions"][0]["options"]] == question_bank.MINDSET_OPTIONS
    submit(c, em, t, answer_all(m["questions"], right=False))

    # Technical needs a department, then locks to it
    assert start(c, em, t, round="technical")["code"] == "branch"
    te = start(c, em, t, round="technical", branch="mechanical")
    assert te["stage"]["name"] == "Mechanical" and len(te["questions"]) == 25
    assert all(q["qid"].startswith("MECH") for q in te["questions"])
    submit(c, em, t, answer_all(te["questions"]))

    a = start(c, em, t, round="aptitude")
    assert a["stage"]["name"] == "Aptitude" and len(a["questions"]) == 5
    ans = answer_all(a["questions"])
    assert api(c, {"action": "save", "email": em, "token": t, "answers": ans, "violations": 1,
                   "events": [{"t": 1, "type": "tab_hidden", "d": "x"}]})["ok"]
    assert start(c, em, t, round="mindset")["code"] in ("active", "round")  # one test at a time
    # closing the browser and entering the same details again resumes the running test
    r2 = login(c, sent, em, bull_id="BL-1")
    assert r2["mode"] == "resume" and r2["resumes"] == 1 and r2["answers"] == ans and r2["violations"] == 1
    assert not api(c, {"action": "save", "email": em, "token": t, "answers": ans})["ok"]  # old window closed
    fin = submit(c, em, r2["token"], ans, violations=1)
    assert fin["ok"] and fin["all_done"] and "score" not in json.dumps(fin).lower().replace("scores", "")
    assert any("Submission received" in x["subject"] for x in sent if x["to"] == em)
    again = login(c, sent, em, bull_id="BL-1")
    assert not again["ok"] and again["code"] == "submitted"

    cand = api(c, {"action": "admin_data", "token": tok})["candidates"][0]
    assert cand["status"] == "submitted" and cand["violations"] == 1 and "stage_results" not in cand
    assert sorted(x["name"] for x in cand["stages"]) == ["Aptitude", "Engineering GK Quiz", "Mechanical", "Mindset Quiz"]
    assert cand["mindset_score"] == 30 and cand["mindset_result"] == "Fixed Mindset with some Growth ideas"
    assert cand["max_score"] == 5 + 25 + 25  # Mindset has no marks and is left out of the score
    assert len(json.loads(cand["answers"])) == 5 + 20 + 25 + 25 and len(json.loads(cand["paper"])) == 75
    assert {"login", "start_stage", "submit_stage", "resume"} <= {a["action"] for a in api(
        c, {"action": "admin_data", "token": tok})["audit"]}
    assert api(c, {"action": "admin_reset_candidate", "token": tok, "target": em, "reason": "t"})["ok"]
    assert login(c, sent, em, bull_id="BL-1")["mode"] == "menu"


def test_each_department_uses_its_own_questions(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    for i, (branch, prefix) in enumerate({"mechanical": "MECH", "electrical": "ELEC", "electronics": "ELN"}.items()):
        em = f"t{i}@example.com"
        v = login(c, sent, em)
        t = start(c, em, v["token"], round="technical", branch=branch)
        assert t["ok"] and t["stage"]["name"] == branch.capitalize() and len(t["questions"]) == 25
        assert all(q["qid"].startswith(prefix) and len(q["options"]) == 4 for q in t["questions"])
        s = submit(c, em, v["token"], answer_all(t["questions"]))
        assert not s["all_done"] and s["menu"][3]["status"] == "done"
        assert api(c, {"action": "admin_data", "token": tok})["candidates"][i]["status"] == "submitted"


def test_stage_settings_and_option_order(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    r = api(c, {"action": "admin_save_settings", "token": tok,
                "settings": {"stages": {"electrical": {"duration_min": 7, "q_count": 10}}}})
    assert r["ok"], r
    em = "s@example.com"
    v = login(c, sent, em)
    t = start(c, em, v["token"], round="technical", branch="electrical")
    assert len(t["questions"]) == 10
    assert 6 * 60000 < t["deadline_ms"] - t["now"] <= 7 * 60000
    assert t["warn_min"] == 1
    bank = {q["qid"]: q for q in api(c, {"action": "admin_data", "token": tok})["questions"]}
    assert bank["ELEC029"]["shuffle_opts"] is False and bank["ELEC001"]["shuffle_opts"] is True
    bad = api(c, {"action": "admin_save_settings", "token": tok, "settings": {"stages": {"gk": {"duration_min": 0}}}})
    assert not bad["ok"]


def test_violation_autosubmit_returns_to_menu(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    em = "v@example.com"
    v = login(c, sent, em)
    a = start(c, em, v["token"], round="aptitude")
    r = api(c, {"action": "save", "email": em, "token": v["token"], "answers": answer_all(a["questions"]),
                "violations": 5})
    assert r["ok"] and r["submitted"] and r["reason"] == "violations" and not r["all_done"]
    cand = api(c, {"action": "admin_data", "token": tok})["candidates"][0]
    assert cand["status"] == "submitted" and cand["violations"] == 5
    m = start(c, em, v["token"], round="mindset")  # the window-leave count starts again for the next test
    assert m["ok"] and m["violations"] == 0


def test_short_answer_grading(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    rows = [{"type": "short", "question": "Name a weld defect.", "answer": "porosity", "section": "Aptitude",
             "qid": "SHORT1", "marks": "2"}]
    assert api(c, {"action": "admin_upload_questions", "token": tok, "mode": "add", "rows": rows})["ok"]
    em = "g@example.com"
    v = login(c, sent, em)
    a = start(c, em, v["token"], round="aptitude")
    ans = {q["qid"]: "porosity" for q in a["questions"] if q["type"] == "short"}
    assert ans
    submit(c, em, v["token"], ans)
    cand = api(c, {"action": "admin_data", "token": tok})["candidates"][0]
    assert cand["result"] == "Pending grading"
    g = api(c, {"action": "admin_grade", "token": tok, "target": em, "qid": "SHORT1", "marks": 2})
    assert g["ok"], g
    cand = api(c, {"action": "admin_data", "token": tok})["candidates"][0]
    assert cand["score"] == 2 and cand["result"] != "Pending grading"
    assert not api(c, {"action": "admin_grade", "token": tok, "target": em, "qid": "SHORT1", "marks": 9})["ok"]


def test_admin_otp_lockout_after_5_wrong(env):
    c, sent = env
    assert api(c, {"action": "admin_request_otp", "email": ADMIN})["ok"]
    otp = last_otp(sent, ADMIN)
    wrong = "123456" if otp != "123456" else "654321"
    for _ in range(5):
        api(c, {"action": "admin_verify_otp", "email": ADMIN, "otp": wrong})
    r = api(c, {"action": "admin_verify_otp", "email": ADMIN, "otp": otp})
    assert not r["ok"] and "new OTP" in r["msg"]


def test_mail_failure_is_reported(env):
    c, sent = env
    with mock.patch.object(mailer, "send", return_value="Could not send the mail."):
        r = api(c, {"action": "admin_request_otp", "email": ADMIN})
    assert not r["ok"] and r["code"] == "mail"


def test_admin_settings_form_keys_and_scorecard_paper(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    d = api(c, {"action": "admin_data", "token": tok})
    assert d["settings"]["st_gk_min"] == 15 and d["settings"]["st_electrical_q"] == 25
    r = api(c, {"action": "admin_save_settings", "token": tok,
                "settings": {"st_gk_min": "12", "st_gk_q": "10", "marks_per_q": "1"}})
    assert r["ok"], r
    em = "p@example.com"
    v = login(c, sent, em)
    for rd in ("aptitude", "mindset", "gk"):
        x = start(c, em, v["token"], round=rd)
        if rd == "gk":
            assert len(x["questions"]) == 10 and 11 * 60000 < x["deadline_ms"] - x["now"] <= 12 * 60000
        submit(c, em, v["token"], answer_all(x["questions"], right=rd != "mindset"))
    cand = api(c, {"action": "admin_data", "token": tok})["candidates"][0]
    assert len(json.loads(cand["paper"])) == 5 + 20 + 10
    assert [x["result"] for x in cand["stages"] if x["name"] == "Mindset Quiz"] == ["Fixed Mindset with some Growth ideas"]


def test_sheet_rows_summary_page_and_no_marks_for_candidate(env):
    from app import sheets
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    rows = []
    em = "sheet@example.com"
    with mock.patch.object(sheets, "push_async", side_effect=rows.append):
        v = login(c, sent, em, bull_id="BL-77", name="Sheet One", phone="9876543210")
        a = start(c, em, v["token"], round="aptitude")
        s = submit(c, em, v["token"], answer_all(a["questions"]))
        t = start(c, em, v["token"], round="technical", branch="electronics")
        submit(c, em, v["token"], answer_all(t["questions"]))
    assert len(rows) == 2
    first, last = rows
    assert first["aptitude"].endswith("/ 5") and first["technical"] == "" and first["status"] == "Partly done"
    assert last["technical"] == "25 / 25 (Electronics)" and last["phone"] == "9876543210" and last["bull_id"] == "BL-77"
    assert last["summary_link"].endswith("/bull-assessment-summary?e=sheet%40example.com")
    for reply in (v, a, t, s):  # the candidate never sees marks
        assert not ({"score", "result", "pct", "max_score"} & set(reply))
    assert api(c, {"action": "admin_summary", "token": "bad", "target": em})["code"] == "auth"
    r = api(c, {"action": "admin_summary", "token": tok, "target": em})
    assert r["ok"] and [x["name"] for x in r["candidate"]["stages"]] == ["Aptitude", "Electronics"]
    assert r["candidate"]["bull_id"] == "BL-77"
    assert c.get("/bull-assessment-summary").status_code == 200


def test_results_workbook_is_written_and_updated(env, tmp_path):
    from openpyxl import load_workbook
    from app import sheets
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    out = tmp_path / "out" / "results.xlsx"
    with mock.patch.object(Config, "RESULTS_XLSX", str(out)):
        em = "x1@example.com"
        v = login(c, sent, em, bull_id="BL-5", name="X One", phone="09876543210")
        a = start(c, em, v["token"], round="aptitude")
        submit(c, em, v["token"], answer_all(a["questions"]))
        sheets.export_xlsx()  # the background thread does this after each test; run it directly here
        ws = load_workbook(out).active
        assert [x.value for x in ws[1]][:5] == ["Updated", "Name", "Phone", "Bull Registered ID", "Email"]
        row = [x.value for x in ws[2]]
        assert row[1:5] == ["X One", "09876543210", "BL-5", em] and row[5].endswith("/ 5") and row[8] in (None, "")
        assert ws.cell(row=2, column=12).hyperlink.target.endswith("e=x1%40example.com")
        t = start(c, em, v["token"], round="technical", branch="mechanical")
        submit(c, em, v["token"], answer_all(t["questions"]))
        sheets.export_xlsx()
        ws = load_workbook(out).active
        assert ws.max_row == 2 and ws.cell(row=2, column=9).value == "25 / 25 (Mechanical)"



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
    scale = [{"type": "scale", "question": "I enjoy learning", "option_a": "Agree", "option_b": "Disagree",
              "answer": "3,0", "section": "Mindset", "shuffle_options": "N"},
             {"type": "scale", "question": "bad scale", "option_a": "Agree", "option_b": "Disagree", "answer": "3"}]
    r = api(c, {"action": "admin_upload_questions", "token": tok, "mode": "add", "rows": scale})
    assert r["msg"].startswith("1 added") and len(r["errors"]) == 1
    r = api(c, {"action": "admin_upload_questions", "token": tok, "mode": "replace", "rows": rows[:1]})
    assert r["ok"]
    active = [q for q in api(c, {"action": "admin_data", "token": tok})["questions"] if q["active"]]
    assert len(active) == 1 and active[0]["question"] == "2+2?"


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


def test_sheet_push_posts_secret_and_row_and_survives_failure():
    from app import sheets
    row = {"email": "a@b.com", "name": "A"}
    ok_reply = mock.Mock(ok=True, status_code=200, headers={"content-type": "application/json"})
    ok_reply.json.return_value = {"ok": True, "action": "added"}
    with mock.patch.object(Config, "SHEET_WEBHOOK_URL", "https://script.example/exec"), \
         mock.patch.object(Config, "SHEET_WEBHOOK_SECRET", "s3"), \
         mock.patch("requests.post", return_value=ok_reply) as post:
        sheets.push(row)
        assert post.call_args.args[0] == "https://script.example/exec"
        assert post.call_args.kwargs["json"] == {"secret": "s3", "row": row}
    with mock.patch.object(Config, "SHEET_WEBHOOK_URL", "https://script.example/exec"), \
         mock.patch("requests.post", side_effect=OSError("down")):
        sheets.push(row)  # logged, never raised
    with mock.patch.object(Config, "SHEET_WEBHOOK_URL", ""), mock.patch("requests.post") as post:
        sheets.push_async(row)
        post.assert_not_called()


def test_camera_required_before_start(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    em = "cam@example.com"
    v = login(c, sent, em)
    r = api(c, {"action": "start_stage", "email": em, "token": v["token"], "round": "aptitude"})
    assert not r["ok"] and r["code"] == "camera"
    assert api(c, {"action": "camera_ok", "email": em, "token": v["token"]})["ok"]
    assert api(c, {"action": "start_stage", "email": em, "token": v["token"], "round": "aptitude"})["ok"]


def test_company_mail_gets_read_only_viewer(env):
    c, sent = env
    em = "someone@bullmachine.com"
    assert api(c, {"action": "admin_request_otp", "email": em})["ok"]
    r = api(c, {"action": "admin_verify_otp", "email": em, "otp": last_otp(sent, em)})
    assert r["ok"]
    assert api(c, {"action": "admin_data", "token": r["token"]})["ok"]
    w = api(c, {"action": "admin_save_settings", "token": r["token"], "settings": {"accepting": True}})
    assert not w["ok"] and w["code"] == "forbidden"
    assert not api(c, {"action": "admin_request_otp", "email": "x@gmail.com"})["ok"]


def test_department_locked_after_choice(env):
    c, sent = env
    tok = admin_login(c, sent)
    open_test(c, sent, tok)
    em = "dep@example.com"
    v = login(c, sent, em)
    assert start(c, em, v["token"], round="technical", branch="mechanical")["ok"]
    api(c, {"action": "submit", "email": em, "token": v["token"], "answers": {}, "reason": "manual"})
    v2 = login(c, sent, em)
    r = start(c, em, v2["token"], round="technical", branch="electrical")
    assert not r["ok"]
