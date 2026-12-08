"""Local backend: implements every API action of the assessment without n8n.

Used when BACKEND=local. Request and reply shapes match what the candidate
and admin pages (app/pages/*.html) expect, which were built for the n8n
workflow "Bull Online Assessment - Portal and API".

Staged journey: login -> menu -> Round 1 (Aptitude, Mindset Quiz, GK Quiz in sequence) and/or the
Technical Round (Mechanical, Electrical or Electronics). Each stage has its own paper and timer.

Rules implemented here (review with HR before go-live):
- scale (Mindset Quiz): points per option; no right or wrong; result is a mindset band.
- single / multi: full marks only when the selected options exactly match the
  key (no partial marks for multi). Wrong answer: minus `negative` marks.
- numeric: correct when |given - key| <= tolerance ("154|0.5"); else negative.
- short: 0 until an admin grades it; result is "Pending grading" until then.
- Pass when percent >= cutoff_pct.
- Re-entry: allowed within resume_window_min of the start time and up to
  max_resumes times. A new login closes the session in the older window.
- Auto-submit (of the running stage) when window-leave count reaches max_violations, at time-up, or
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

from urllib.parse import quote

from . import mailer, question_bank, sheets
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
    "cutoff_pct": 50, "warn_at_min": 25, "max_violations": 5,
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


# ------------------------------------------------------------------ tests (called "rounds" in the code)
# Candidate journey:  details form (name, phone, Bull registered ID, mail ID)  ->  menu of four tests.
# The candidate may take them in any order, whenever they like, each once:
#   Aptitude | Mindset Quiz | Engineering GK Quiz | Technical (Mechanical, Electrical or Electronics).
# Each test draws its questions from the question-bank section named below and has its own timer.
ROUNDS = [
    {"key": "aptitude", "name": "Aptitude", "branch": False, "desc": "Reasoning and numerical aptitude.",
     "stages": [{"key": "aptitude", "name": "Aptitude", "section": "Aptitude", "kind": "marks"}]},
    {"key": "mindset", "name": "Mindset Quiz", "branch": False,
     "desc": "No right or wrong answers. Choose what fits you best.",
     "stages": [{"key": "mindset", "name": "Mindset Quiz", "section": "Mindset", "kind": "mindset"}]},
    {"key": "gk", "name": "Engineering GK Quiz", "branch": False, "desc": "General engineering and automobile knowledge.",
     "stages": [{"key": "gk", "name": "Engineering GK Quiz", "section": "General Knowledge", "kind": "marks"}]},
    {"key": "technical", "name": "Technical", "branch": True,
     "desc": "Choose your department: Mechanical, Electrical or Electronics.",
     "stages": [
         {"key": "mechanical", "name": "Mechanical", "section": "Technical - Mechanical", "kind": "marks"},
         {"key": "electrical", "name": "Electrical", "section": "Technical - Electrical", "kind": "marks"},
         {"key": "electronics", "name": "Electronics", "section": "Technical - Electronics", "kind": "marks"}]},
]
# PLACEHOLDER timings and counts: confirm with HR. q_count 0 = every active question of the section.
STAGE_DEFAULTS = {
    "aptitude": {"duration_min": 20, "q_count": 0},
    "mindset": {"duration_min": 10, "q_count": 0},
    "gk": {"duration_min": 15, "q_count": 0},
    "mechanical": {"duration_min": 30, "q_count": 0},
    "electrical": {"duration_min": 30, "q_count": 25},
    "electronics": {"duration_min": 30, "q_count": 0},
}


def _round(rk):
    return next((r for r in ROUNDS if r["key"] == rk), None)


def _stage_def(rk, sk):
    r = _round(rk)
    return next((s for s in (r or {}).get("stages", []) if s["key"] == sk), None)


def _stage_id(rk, sk):
    return f"{rk}:{sk}"


def stage_cfg(ctx, sk):
    cfg = dict(STAGE_DEFAULTS.get(sk, {"duration_min": 30, "q_count": 0}))
    cfg.update({k: v for k, v in ((ctx.settings.get("stages") or {}).get(sk) or {}).items()
                if k in ("duration_min", "q_count")})
    return cfg


def _pool(ctx, stg):
    want = stg["section"].strip().lower()
    return [q for q in ctx.db.questions() if q.get("active") and (q.get("section") or "").strip().lower() == want]


def _stage_count(ctx, stg):
    n, qc = len(_pool(ctx, stg)), int(stage_cfg(ctx, stg["key"])["q_count"] or 0)
    return n if qc <= 0 else min(n, qc)


def _stage_info(ctx, stg, state):
    return {"key": stg["key"], "name": stg["name"], "q": _stage_count(ctx, stg),
            "min": int(stage_cfg(ctx, stg["key"])["duration_min"]), "state": state}


def _progress(c):
    p = c.setdefault("progress", {})
    for rd in ROUNDS:
        p.setdefault(rd["key"], {"done": False, "branch": ""})
    return p


def _round_done(c, rk):
    return bool(_progress(c)[rk]["done"])


def _all_done(c):
    return all(_round_done(c, r["key"]) for r in ROUNDS)


def _any_done(c):
    return any(_round_done(c, r["key"]) for r in ROUNDS)


def _menu(ctx, c):
    prog, cur, out = _progress(c), c.get("cur") or {}, []
    for rd in ROUNDS:
        p = prog[rd["key"]]
        sel = p.get("branch", "")
        if rd["branch"]:
            stages = [_stage_info(ctx, s, "done" if p["done"] and s["key"] == sel else
                                  "next" if s["key"] == sel else "todo") for s in rd["stages"]]
        else:
            stages = [_stage_info(ctx, rd["stages"][0], "done" if p["done"] else "next")]
        started = bool(sel) or cur.get("round") == rd["key"]
        out.append({"key": rd["key"], "name": rd["name"], "desc": rd["desc"], "branch": rd["branch"],
                    "selected": sel, "stages": stages,
                    "status": "done" if p["done"] else "started" if started else "new"})
    return out


def _stage_label(ctx, c):
    cur = c.get("cur") or {}
    rd, stg = _round(cur.get("round")), _stage_def(cur.get("round"), cur.get("stage"))
    if not rd or not stg:
        return {}
    return {"round": rd["key"], "round_name": rd["name"], "key": stg["key"], "name": stg["name"],
            "kind": stg["kind"], "index": 1, "total": 1}


# ------------------------------------------------------------------ seeding
@on_first_connect
def _seed(db):
    if db.settings() is None:
        db.set_settings(dict(DEFAULT_SETTINGS))
    for email in Config.ADMIN_EMAILS:
        if EMAIL_RE.match(email) and not db.admin(email):
            db.put_admin({"email": email, "role": "Super admin", "active": True,
                          "added_by": "ADMIN_EMAILS", "added_ms": now_ms(), "removed_by": ""})
    if Config.SEED_QUESTION_BANK and not db.questions():
        question_bank.load_bank(db, include_samples=Config.SEED_SAMPLE_QUESTIONS)


# ------------------------------------------------------------------ helpers
class Ctx:
    def __init__(self, db, ip, ua):
        self.db, self.ip, self.ua = db, ip, ua
        self.settings = db.settings() or dict(DEFAULT_SETTINGS)
        self.me = None
        self.otp_mail = None      # (to, subject, body) sent after commit; failure is reported
        self.later_mail = []      # sent after commit in the background
        self.sheet_rows = []      # result rows pushed to the Google Sheet after commit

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


# ------------------------------------------------------------------ scoring
def q_marks(ctx, q):
    m = q.get("marks")
    return float(m) if m not in (None, "") else float(ctx.settings["marks_per_q"])


def _scale_points(key):
    return [float(x) for x in re.split(r"[,\s]+", str(key)) if x != ""]


def score_paper(ctx, paper, answers, grades):
    """Score one paper. Returns totals, per-section totals and per-question detail."""
    neg = float(ctx.settings.get("negative") or 0)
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
        elif qt == "scale":  # rating scale: points per option, no right or wrong (Mindset Quiz)
            g = [int(x) for x in (given or []) if str(x).lstrip("-").isdigit()]
            pts = _scale_points(key)
            if g and 0 <= g[0] < len(pts):
                st, got = "right", pts[g[0]]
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
    return {"tot": tot, "secs": secs, "detail": detail}


def _finish_secs(secs):
    for sec in secs.values():
        sec["pct"] = round(sec["score"] / sec["max"] * 100, 1) if sec["max"] else 0
        sec["score"], sec["max"] = _num(sec["score"]), _num(sec["max"])
    return secs


def _stage_result_label(ctx, kind, tot):
    if kind == "mindset":
        if not tot["right"]:
            return "Not attempted"
        return next(label for floor, label in question_bank.MINDSET_BANDS if tot["score"] >= floor)
    if tot["pending"]:
        return "Pending grading"
    pct = tot["score"] / tot["max"] * 100 if tot["max"] else 0
    return "Pass" if pct >= float(ctx.settings.get("cutoff_pct") or 0) else "Fail"


def _rescore_stage(ctx, rec):
    """(Re)score a stored stage result from its paper, answers and admin grades."""
    sc = score_paper(ctx, rec["paper"], rec["answers"], rec.get("grades") or {})
    tot = sc["tot"]
    rec.update(score=_num(tot["score"]), max_score=_num(tot["max"]),
               pct=round(tot["score"] / tot["max"] * 100, 1) if tot["max"] else 0,
               right=tot["right"], wrong=tot["wrong"], skipped=tot["skipped"], pending=tot["pending"],
               section_scores=_finish_secs(sc["secs"]), detail=sc["detail"],
               result=_stage_result_label(ctx, rec["kind"], tot))


def _aggregate(ctx, c):
    """Candidate-level totals shown in the admin console: all stages except the Mindset Quiz
    (which has no pass mark) count toward score and percentage."""
    tot = {"score": 0.0, "max": 0.0, "right": 0, "wrong": 0, "skipped": 0, "pending": 0}
    secs, detail, summary = {}, [], []
    c.pop("mindset_score", None)
    c.pop("mindset_result", None)
    for rec in (c.get("stage_results") or {}).values():
        detail += rec.get("detail") or []
        for name, s in (rec.get("section_scores") or {}).items():
            into = secs.setdefault(name, {"score": 0.0, "max": 0.0, "right": 0, "wrong": 0, "skipped": 0,
                                          "pending": 0})
            for k in ("score", "max", "right", "wrong", "skipped", "pending"):
                into[k] += s.get(k, 0)
        summary.append({"round": rec["round"], "stage": rec["stage"], "name": rec["name"], "kind": rec["kind"],
                        "score": rec["score"], "max_score": rec["max_score"], "pct": rec["pct"],
                        "result": rec["result"], "reason": rec.get("reason"), "submitted_ms": rec.get("submitted_ms")})
        if rec["kind"] == "mindset":
            c["mindset_score"], c["mindset_result"] = rec["score"], rec["result"]
            continue
        tot["score"] += rec["score"]
        tot["max"] += rec["max_score"]
        for k in ("right", "wrong", "skipped", "pending"):
            tot[k] += rec.get(k, 0)
    pct = round(tot["score"] / tot["max"] * 100, 1) if tot["max"] else 0
    if not tot["max"]:
        result = ""
    elif tot["pending"]:
        result = "Pending grading"
    else:
        result = "Pass" if pct >= float(ctx.settings.get("cutoff_pct") or 0) else "Fail"
    c.update(score=_num(tot["score"]), max_score=_num(tot["max"]), pct=pct, right=tot["right"],
             wrong=tot["wrong"], skipped=tot["skipped"], section_scores=json.dumps(_finish_secs(secs)),
             detail=detail, result=result, stages=summary)


def sheet_row(ctx, c):
    """One row for the results sheet: contact details, score per test, summary link."""
    res = c.get("stage_results") or {}

    def score(sid, band=False):
        r = res.get(sid)
        return "" if not r else f"{r['score']} / {r['max_score']}" + (f" - {r['result']}" if band else "")

    tech = next((r for sid, r in res.items() if sid.startswith("technical:")), None)
    link = f"{Config.PUBLIC_BASE_URL}{Config.URL_PREFIX}/bull-assessment-summary?e={quote(c['email'])}"
    return {"updated": datetime.now().strftime("%d %b %Y %H:%M"), "name": c.get("name", ""),
            "phone": c.get("phone", ""), "bull_id": c.get("bull_id", ""), "email": c["email"],
            "aptitude": score("aptitude:aptitude"), "mindset": score("mindset:mindset", band=True),
            "gk": score("gk:gk"),
            "technical": f"{tech['score']} / {tech['max_score']} ({tech['name']})" if tech else "",
            "overall": f"{c['pct']}%" if c.get("max_score") else "",
            "status": "Completed" if _all_done(c) else "Partly done", "summary_link": link}


def _after_stage(ctx, c, rk):
    """Reply fields that tell the page what to show after a submitted test (never any marks)."""
    return {"all_done": _all_done(c), "menu": _menu(ctx, c), "round": rk}


def finalize_stage(ctx, c, reason):
    """Close the running stage: score it, store the result and move the candidate on."""
    cur = c.get("cur") or {}
    rk, sk = cur.get("round"), cur.get("stage")
    stg = _stage_def(rk, sk)
    t = now_ms()
    if not stg:  # nothing is running; just make sure the record is consistent
        c["status"] = "submitted" if _any_done(c) else "idle"
        ctx.db.put_candidate(c)
        return None
    rec = {"round": rk, "stage": sk, "name": stg["name"], "kind": stg["kind"], "start_ms": c.get("stage_start_ms"),
           "submitted_ms": t, "reason": reason, "paper": json.loads(c.get("paper") or "[]"),
           "answers": json.loads(c.get("answers") or "{}"), "grades": {}}
    _rescore_stage(ctx, rec)
    c.setdefault("stage_results", {})[_stage_id(rk, sk)] = rec
    prog = _progress(c)
    prog[rk]["done"] = True
    c["vio_prev"] = int(c.get("vio_prev") or 0) + int(c.get("stage_vio") or 0)
    c.update(paper="[]", answers="{}", opt_order={}, cur=None, stage_vio=0, violations=c["vio_prev"],
             submitted_ms=t, submit_reason=reason, status="submitted" if _any_done(c) else "idle")
    if _all_done(c):
        c["token"] = ""
    _aggregate(ctx, c)
    ctx.db.put_candidate(c)
    ctx.sheet_rows.append(sheet_row(ctx, c))
    ctx.audit(c["email"], "submit_stage",
              f"{_stage_id(rk, sk)} reason={reason} score={rec['score']}/{rec['max_score']} ({rec['pct']}%)")
    if _all_done(c) and Config.SEND_CONFIRMATION_MAIL and c.get("email"):
        s = ctx.settings
        ctx.later_mail.append((
            c["email"], f"Submission received - {s['test_name']}",
            f"Dear {c.get('name') or 'Candidate'},\n\nYour answers for {s['test_name']} were recorded on "
            f"{_fmt_time(t)}.\n\nHR will contact you about the next steps.\n\n"
            "Regards,\nBull Machines Pvt Ltd\n"))
    return rec


def _expire_if_overdue(ctx, c):
    if c and c.get("status") == "in_progress" and now_ms() > (c.get("deadline_ms") or 0) + SUBMIT_GRACE_MS:
        finalize_stage(ctx, c, "time_expired")
        return True
    return False


# ------------------------------------------------------------ candidate flow
def _build_paper(ctx, c, stg):
    pool = _pool(ctx, stg)
    qc = int(stage_cfg(ctx, stg["key"])["q_count"] or 0)
    if stg["kind"] == "mindset":
        picked = sorted(pool, key=lambda q: q["qid"])  # fixed order; statements are not shuffled
        picked = picked[:qc] if qc > 0 else picked
    else:
        picked = random.sample(pool, len(pool) if qc <= 0 else min(qc, len(pool)))
    paper = []
    for q in picked:
        m = max(_scale_points(q["answer"])) if q["qtype"] == "scale" else q_marks(ctx, q)
        paper.append({"q": q["qid"], "s": q.get("section") or "General", "t": q["qtype"],
                      "a": q["answer"], "m": _num(m)})
    c["paper"] = json.dumps(paper)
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
    if now_ms() - (c.get("stage_start_ms") or c.get("start_ms") or 0) > int(s["resume_window_min"]) * 60000:
        return "The re-entry window for this test has closed. Please contact HR."
    if int(c.get("resumes") or 0) >= int(s["max_resumes"]):
        return "You have used all allowed re-entries. Please contact HR."
    return None


def _stage_payload(ctx, c, mode):
    s = ctx.settings
    cur = c.get("cur") or {}
    dur = int(stage_cfg(ctx, cur.get("stage"))["duration_min"])
    warn_before = min(5, max(1, dur // 4)) * 60000
    return ok(mode=mode, token=c["token"], email=c["email"], name=c.get("name", ""), test_name=s["test_name"],
              questions=_candidate_questions(ctx, c), answers=json.loads(c["answers"]),
              deadline_ms=c["deadline_ms"], now=now_ms(), warn_at_ms=c["deadline_ms"] - warn_before,
              warn_min=warn_before // 60000, max_violations=int(s["max_violations"]),
              violations=int(c.get("stage_vio") or 0), resumes=int(c.get("resumes") or 0),
              max_resumes=int(s["max_resumes"]), stage=_stage_label(ctx, c))


def a_config(ctx, _b):
    s = ctx.settings
    tests = [{"key": rd["key"], "name": rd["name"], "desc": rd["desc"],
              "stages": [_stage_info(ctx, st, "todo") for st in rd["stages"]]} for rd in ROUNDS]
    return ok(test_name=s["test_name"], marks_per_q=s["marks_per_q"], max_violations=s["max_violations"],
              resume_window_min=s["resume_window_min"], max_resumes=s["max_resumes"], negative=s["negative"],
              accepting=bool(s["accepting"]), rounds=tests)


PHONE_RE = re.compile(r"^\+?[0-9][0-9 \-]{8,14}[0-9]$")
BULL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{1,29}$")


def a_login(ctx, b):
    """Start from the details form: no OTP. The Bull registered ID must match the one saved for the mail ID."""
    name = " ".join(str(b.get("name") or "").split())[:80]
    phone = str(b.get("phone") or "").strip()
    bull_id = str(b.get("bull_id") or "").strip().upper()
    email = str(b.get("email", "")).strip().lower()
    if len(name) < 2:
        return err("name", "Please enter your full name.")
    if not PHONE_RE.match(phone):
        return err("phone", "Please enter a valid mobile number (10 to 13 digits).")
    if not BULL_ID_RE.match(bull_id):
        return err("bull_id", "Please enter your Bull registered ID.")
    if not EMAIL_RE.match(email) or len(email) > 254:
        return err("email", "Please enter a valid mail ID.")
    if not b.get("consent"):
        return err("consent", "Please tick the consent box to continue.")
    c = ctx.db.candidate(email)
    if c and (c.get("bull_id") or "") != bull_id:
        return err("mismatch", "This mail ID is already registered with a different Bull registered ID. "
                   "Please check your details or contact HR.")
    if not c and any(o.get("bull_id") == bull_id for o in ctx.db.candidates()):
        return err("duplicate", "This Bull registered ID is already registered with another mail ID. "
                   "Please check your details or contact HR.")
    _expire_if_overdue(ctx, c)
    if c and _all_done(c):
        return err("submitted", "You have already completed all the tests.")
    if not c and not ctx.settings["accepting"]:
        return err("closed", "The assessment is not accepting candidates at present.")
    s = ctx.settings
    if not c:
        c = {"email": email, "bull_id": bull_id, "status": "idle", "violations": 0, "resumes": 0,
             "createdAt": iso_now(), "answers": "{}", "events": "[]", "paper": "[]", "shortlist": "",
             "grades": {}, "progress": {}, "stage_results": {}}
    c.update(name=name, phone=phone, consent=True, ip=ctx.ip, ua=ctx.ua[:300])
    if c["status"] == "in_progress":
        block = _resume_block(ctx, c)
        if block:
            ctx.db.put_candidate(c)
            return err("resume", block)
        c["resumes"] = int(c.get("resumes") or 0) + 1
        c["token"] = secrets.token_urlsafe(24)
        ctx.db.put_candidate(c)
        ctx.audit(email, "resume", f"re-entry {c['resumes']} ip={ctx.ip}")
        return _stage_payload(ctx, c, "resume")
    c["status"] = "submitted" if _any_done(c) else "idle"
    c["camera_ok"] = 0  # the camera is checked again at every sign-in
    c["token"] = secrets.token_urlsafe(24)
    ctx.db.put_candidate(c)
    ctx.audit(email, "login", f"bull_id={bull_id} ip={ctx.ip} ua={ctx.ua[:120]}")
    return ok(mode="menu", token=c["token"], email=email, name=name, test_name=s["test_name"],
              menu=_menu(ctx, c), max_violations=int(s["max_violations"]))


def _session_candidate(ctx, b, running=True):
    """Find the candidate for a request and check its session token."""
    c = ctx.db.candidate(str(b.get("email", "")).strip().lower())
    if not c:
        return None, err("session", "Session not found. Please log in again.")
    if _all_done(c) and c["status"] != "in_progress":
        return None, err("submitted", "Your test has already been submitted.")
    tok = str(b.get("token") or "")
    if not tok or not secrets.compare_digest(tok, c.get("token") or ""):
        return None, err("session", "This test was opened in another window or device. This window is closed.")
    if running and c["status"] != "in_progress":
        return None, err("session", "No test is running in this session. Please log in again.")
    if not running and c["status"] == "in_progress":
        return None, err("active", "A test is already running. Please log in again to continue it.")
    return c, None


def a_camera_ok(ctx, b):
    """The page confirms the camera is on. Required before a test starts (best effort: set by the page)."""
    c, e = _session_candidate(ctx, b, running=False)
    if e:
        return e
    c["camera_ok"] = now_ms()
    ctx.db.put_candidate(c)
    ctx.audit(c["email"], "camera_ok", f"ip={ctx.ip}")
    return ok()


def a_start_stage(ctx, b):
    """Start the next stage of Round 1, or the chosen branch of the Technical Round."""
    c, e = _session_candidate(ctx, b, running=False)
    if e:
        return e
    rk = str(b.get("round") or "")
    rd = _round(rk)
    if not rd:
        return err("round", "Choose a round to start.")
    prog = _progress(c)
    if prog[rk]["done"]:
        return err("round", f"{rd['name']} is already completed.")
    if not c.get("stage_results") and not ctx.settings["accepting"]:
        return err("closed", "The assessment is not accepting candidates at present.")
    if Config.REQUIRE_CAMERA and not c.get("camera_ok"):
        return err("camera", "Please allow camera access and complete the camera check to start the test.")
    if rd["branch"]:
        branch = prog[rk]["branch"] or str(b.get("branch") or "")
        stg = _stage_def(rk, branch)
        if not stg:
            return err("branch", "Choose Mechanical, Electrical or Electronics.")
    else:
        stg = rd["stages"][0]
    _build_paper(ctx, c, stg)
    if not json.loads(c["paper"]):
        c.update(paper="[]", opt_order={})
        ctx.db.put_candidate(c)
        return err("no_questions", f"No questions are available for {stg['name']}. Please contact HR.")
    if rd["branch"]:
        prog[rk]["branch"] = stg["key"]
    t = now_ms()
    c.update(status="in_progress", cur={"round": rk, "stage": stg["key"]}, stage_start_ms=t,
             deadline_ms=t + int(stage_cfg(ctx, stg["key"])["duration_min"]) * 60000,
             answers="{}", stage_vio=0, resumes=0, ip=ctx.ip, ua=ctx.ua[:300])
    c.setdefault("start_ms", t)
    ctx.db.put_candidate(c)
    ctx.audit(c["email"], "start_stage", f"{_stage_id(rk, stg['key'])} ip={ctx.ip}")
    return _stage_payload(ctx, c, "start")


def _apply_progress(c, b):
    if isinstance(b.get("answers"), dict):
        c["answers"] = json.dumps(b["answers"])[:500000]
    ev = b.get("events")
    if isinstance(ev, list) and ev:
        old = json.loads(c.get("events") or "[]")
        c["events"] = json.dumps((old + [e for e in ev if isinstance(e, dict)])[-2000:])
    try:
        c["stage_vio"] = max(int(c.get("stage_vio") or 0), int(b.get("violations") or 0))
    except (TypeError, ValueError):
        pass
    c["violations"] = int(c.get("vio_prev") or 0) + int(c.get("stage_vio") or 0)


def a_save(ctx, b):
    c, e = _session_candidate(ctx, b)
    if e:
        return e
    _apply_progress(c, b)
    if now_ms() > c["deadline_ms"]:
        ctx.db.put_candidate(c)
        return err("timeup", "Time is over.")
    if c["stage_vio"] >= int(ctx.settings["max_violations"]):
        done, rk = _stage_label(ctx, c), (c.get("cur") or {}).get("round")
        finalize_stage(ctx, c, "violations")
        return ok(submitted=True, reason="violations", msg="Your test has been submitted.", stage_done=done,
                  **_after_stage(ctx, c, rk))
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
    done, rk = _stage_label(ctx, c), (c.get("cur") or {}).get("round")
    finalize_stage(ctx, c, reason)
    return ok(submitted=True, reason=reason, msg="Your test has been submitted.", stage_done=done,
              **_after_stage(ctx, c, rk))


# ---------------------------------------------------------------- admin flow
def a_admin_request_otp(ctx, b):
    email = str(b.get("email", "")).strip().lower()
    a = ctx.db.admin(email)
    if not a and EMAIL_RE.match(email) and email.rsplit("@", 1)[-1] in Config.ADMIN_DOMAINS:
        # Company mail ID: read-only Viewer. The OTP sent to the mailbox proves ownership.
        a = {"email": email, "role": "Viewer", "active": True, "added_by": "domain",
             "added_ms": now_ms(), "removed_by": ""}
        ctx.db.put_admin(a)
    if not a or a.get("active") is False:
        ctx.audit(email[:254], "admin_login_denied", f"ip={ctx.ip}")
        return err("auth_email", "Please use your Bull Machines mail ID.")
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


_HIDDEN_CAND = {"otp_hash", "otp_salt", "otp_exp", "otp_tries", "otp_sent_ms", "token", "opt_order", "grades",
                "stage_results", "progress"}
_HIDDEN_ADMIN = {"otp_hash", "otp_salt", "otp_exp", "otp_tries", "otp_sent_ms"}


def a_admin_data(ctx, _b):
    cands = []
    for c in ctx.db.candidates():
        _expire_if_overdue(ctx, c)
        d = {k: v for k, v in c.items() if k not in _HIDDEN_CAND}
        merged = {}
        for rec in (c.get("stage_results") or {}).values():
            merged.update(rec.get("answers") or {})
        if c.get("status") == "in_progress":
            merged.update(json.loads(c.get("answers") or "{}"))
        d["answers"] = json.dumps(merged)
        paper = [p for rec in (c.get("stage_results") or {}).values() for p in rec["paper"]]
        if c.get("status") == "in_progress":
            paper += json.loads(c.get("paper") or "[]")
        d["paper"] = json.dumps(paper)
        cands.append(d)
    admins = [{k: v for k, v in a.items() if k not in _HIDDEN_ADMIN} for a in ctx.db.admins()]
    settings = dict(ctx.settings)
    for r in ROUNDS:  # flat per-test keys for the admin settings form
        for st in r["stages"]:
            cfg = stage_cfg(ctx, st["key"])
            settings[f"st_{st['key']}_min"], settings[f"st_{st['key']}_q"] = cfg["duration_min"], cfg["q_count"]
    return ok(me=ctx.me, settings=settings, candidates=cands, questions=ctx.db.questions(),
              admins=admins, audit=ctx.db.audit_list())


def _target(ctx, b):
    return ctx.db.candidate(str(b.get("target", "")).strip().lower())


def a_admin_grade(ctx, b):
    c = _target(ctx, b)
    qid = str(b.get("qid", ""))
    rec = next((r for r in ((c or {}).get("stage_results") or {}).values()
                if any(p["q"] == qid for p in r["paper"])), None)
    if not c or not rec:
        return err("qid", "Candidate not found, or the question is not in a submitted stage of this candidate.")
    paper = {p["q"]: p for p in rec["paper"]}
    try:
        marks = float(b.get("marks"))
    except (TypeError, ValueError):
        return err("marks", "Enter the marks as a number.")
    if not 0 <= marks <= float(paper[qid]["m"]):
        return err("marks", f"Marks must be between 0 and {paper[qid]['m']}.")
    rec.setdefault("grades", {})[qid] = marks
    _rescore_stage(ctx, rec)
    _aggregate(ctx, c)
    ctx.db.put_candidate(c)
    ctx.sheet_rows.append(sheet_row(ctx, c))
    ctx.audit(ctx.me, "admin_grade", f"{c['email']} {qid}={marks}")
    return ok(msg=f"Saved. New score {c['score']} / {c['max_score']} ({c['result']}).")


def a_admin_summary(ctx, b):
    """Data for the one-candidate summary page (opened from the results sheet)."""
    c = _target(ctx, b)
    if not c:
        return err("target", "Candidate not found.")
    keep = ("name", "email", "phone", "status", "result", "score", "max_score", "pct", "violations", "resumes",
            "start_ms", "submitted_ms", "mindset_score", "mindset_result", "stages", "shortlist")
    cand = {k: c.get(k) for k in keep + ("bull_id",)}
    cand["sections"] = json.loads(c.get("section_scores") or "{}")
    cand["rounds_done"] = {r["key"]: _round_done(c, r["key"]) for r in ROUNDS}
    return ok(candidate=cand, cutoff_pct=ctx.settings.get("cutoff_pct"),
              mindset_bands=[{"min": m, "label": l} for m, l in question_bank.MINDSET_BANDS])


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
              "right", "wrong", "skipped", "section_scores", "detail", "token", "opt_order", "stages", "cur",
              "stage_start_ms", "vio_prev", "stage_vio", "mindset_score", "mindset_result"):
        c.pop(k, None)
    c.update(status="reset", answers="{}", events="[]", paper="[]", violations=0, resumes=0, grades={},
             progress={}, stage_results={})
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
        if qtype not in ("single", "multi", "numeric", "short", "scale"):
            errors.append(f"{line}: type must be single, multi, numeric, short or scale.")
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
        elif qtype == "scale":
            try:
                pts = _scale_points(ans)
            except ValueError:
                pts = []
            if len(opts) < 2 or len(pts) != len(opts):
                errors.append(f"{line}: scale needs one point value per option in answer, e.g. 3,2,1,0.")
                continue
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
        flat = {}  # the admin form sends st_<test>_min and st_<test>_q
        for r in ROUNDS:
            for st in r["stages"]:
                vals = {k: src[f"st_{st['key']}_{sfx}"] for k, sfx in (("duration_min", "min"), ("q_count", "q"))
                        if f"st_{st['key']}_{sfx}" in src}
                if vals:
                    flat[st["key"]] = vals
        if isinstance(src.get("stages"), dict) or flat:
            stages = dict(new.get("stages") or {})
            for sk, vals in {**(src.get("stages") or {}), **flat}.items():
                if not any(s["key"] == sk for r in ROUNDS for s in r["stages"]) or not isinstance(vals, dict):
                    continue
                cur = dict(stages.get(sk) or {})
                for k in ("duration_min", "q_count"):
                    if k in vals:
                        cur[k] = int(float(vals[k]))
                if cur.get("duration_min", 1) < 1 or cur.get("q_count", 0) < 0:
                    return err("settings", f"{sk}: duration must be at least 1 and questions 0 or more.")
                stages[sk] = cur
            new["stages"] = stages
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


VIEWER_ACTIONS = {"admin_data", "admin_summary"}

PUBLIC = {
    "config": a_config, "login": a_login, "camera_ok": a_camera_ok,
    "start_stage": a_start_stage, "save": a_save, "submit": a_submit,
    "admin_request_otp": a_admin_request_otp, "admin_verify_otp": a_admin_verify_otp,
}
ADMIN = {
    "admin_data": a_admin_data, "admin_summary": a_admin_summary, "admin_grade": a_admin_grade,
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
                if admin.get("role") == "Viewer" and action not in VIEWER_ACTIONS:
                    return err("forbidden", "Viewer access is read-only. Ask an admin to make this change."), 200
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
    for row in ctx.sheet_rows:
        sheets.push_async(row)
    if ctx.sheet_rows:
        sheets.export_async()
    return reply, 200


def health():
    with transaction(write=False) as db:
        db.settings()
    return {"db": "ok", "mail_configured": mailer.configured()}
