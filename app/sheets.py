"""Push one result row per candidate to a Google Sheet through an Apps Script web app.

The script (deploy/google_sheet_webhook.gs) adds or updates the row for the candidate's email ID.
A failure here is logged and never affects the candidate or the test.
"""
import logging
import os
import threading
from pathlib import Path

import requests

from .config import Config

log = logging.getLogger("bull_assessment.sheets")


def configured() -> bool:
    return bool(Config.SHEET_WEBHOOK_URL)


def push(row: dict) -> None:
    if not configured():
        return
    try:
        r = requests.post(Config.SHEET_WEBHOOK_URL, json={"secret": Config.SHEET_WEBHOOK_SECRET, "row": row},
                          timeout=25)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if not r.ok or not body.get("ok"):
            log.error("Sheet update failed for %s: HTTP %s %s", row.get("email"), r.status_code,
                      (body.get("error") or r.text[:120]))
        else:
            log.info("Sheet updated for %s (%s)", row.get("email"), body.get("action", ""))
    except Exception as exc:  # noqa: BLE001 - the sheet must never break the assessment
        log.error("Sheet update failed for %s: %s", row.get("email"), exc)


def push_async(row: dict) -> None:
    if configured():
        threading.Thread(target=push, args=(row,), daemon=True).start()


# ------------------------------------------------------------ results workbook
HEADERS = ["Updated", "Name", "Phone", "Bull Registered ID", "Email", "Aptitude", "Mindset Quiz",
           "Engineering GK Quiz", "Technical (Mechanical / Electrical / Electronics)", "Overall %", "Status", "Summary"]
_export_lock = threading.Lock()


def results_path() -> Path:
    p = Path(Config.RESULTS_XLSX)
    return p if p.is_absolute() else Path(__file__).resolve().parents[1] / p


def export_xlsx() -> None:
    """Rewrite the whole results workbook from the database (so a skipped update heals itself)."""
    if not Config.RESULTS_XLSX:
        return
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from . import backend, store
    try:
        with _export_lock:
            with store.transaction(write=False) as db:
                rows = [backend.sheet_row(None, c) for c in db.candidates() if c.get("stage_results")]
            rows.sort(key=lambda r: r["email"])
            wb = Workbook()
            ws = wb.active
            ws.title = "Results"
            ws.append(HEADERS)
            for cell in ws[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="C8102E")
            for r in rows:
                ws.append([r["updated"], r["name"], r["phone"], r["bull_id"], r["email"], r["aptitude"],
                           r["mindset"], r["gk"], r["technical"], r["overall"], r["status"], "View summary"])
                c = ws.cell(row=ws.max_row, column=len(HEADERS))
                c.hyperlink = r["summary_link"]
                c.font = Font(color="0563C1", underline="single")
                ws.cell(row=ws.max_row, column=3).number_format = "@"
            for col, w in zip("ABCDEFGHIJKL", (18, 22, 14, 18, 32, 12, 46, 18, 32, 11, 13, 15)):
                ws.column_dimensions[col].width = w
            ws.freeze_panes = "A2"
            path = results_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
            wb.save(tmp)
            try:
                os.replace(tmp, path)
            except PermissionError:
                tmp.unlink(missing_ok=True)
                log.error("Results file %s is open in Excel; close it. It updates on the next submitted test.", path)
                return
        log.info("Results workbook updated: %s (%d candidates)", path, len(rows))
    except Exception as exc:  # noqa: BLE001 - never affect the assessment
        log.error("Results workbook update failed: %s", exc)


def export_async() -> None:
    if Config.RESULTS_XLSX:
        threading.Thread(target=export_xlsx, daemon=True).start()
