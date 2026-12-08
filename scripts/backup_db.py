"""Online backup of the assessment database (safe while the app is running).

    python scripts/backup_db.py                 # -> data/backups/assessment-YYYYmmdd-HHMMSS.db
    python scripts/backup_db.py /path/out.db

Keeps the newest 30 files in data/backups. Schedule it daily with cron, e.g.:
    15 1 * * *  cd /opt/bull-assessment-gateway && .venv/bin/python scripts/backup_db.py
"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import backend  # noqa: E402,F401  (registers first-start setup)
from app.config import Config  # noqa: E402
from app.store import backup  # noqa: E402

KEEP = 30


def main() -> int:
    if len(sys.argv) > 1:
        dest = Path(sys.argv[1])
    else:
        folder = Path(Config.DATA_DIR) / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"assessment-{datetime.now():%Y%m%d-%H%M%S}.db"
    backup(str(dest))
    print(f"Backup written: {dest} ({dest.stat().st_size} bytes)")
    if len(sys.argv) == 1:
        old = sorted(dest.parent.glob("assessment-*.db"))[:-KEEP]
        for f in old:
            f.unlink()
    return 0



if __name__ == "__main__":
    sys.exit(main())
