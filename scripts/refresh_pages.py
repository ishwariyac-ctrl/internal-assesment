"""Download the latest candidate/admin pages from n8n into app/pages/.

Run after the n8n workflow's pages are changed, if you use PAGE_SOURCE=local
(or just to keep the fallback copies current):

    python scripts/refresh_pages.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

from app.config import Config  # noqa: E402

PAGES = {"candidate": Config.N8N_CANDIDATE_PATH, "admin": Config.N8N_ADMIN_PATH}
OUT = Path(__file__).resolve().parents[1] / "app" / "pages"


def main() -> int:
    headers = {}
    if Config.N8N_AUTH_HEADER_NAME and Config.N8N_AUTH_HEADER_VALUE:
        headers[Config.N8N_AUTH_HEADER_NAME] = Config.N8N_AUTH_HEADER_VALUE
    failed = 0
    for name, path in PAGES.items():
        url = Config.n8n_url(path)
        try:
            r = requests.get(url, headers=headers, timeout=Config.N8N_TIMEOUT_SECONDS,
                             verify=Config.VERIFY_TLS)
            r.raise_for_status()
            r.encoding = r.encoding or "utf-8"
            if "<html" not in r.text.lower():
                raise ValueError("response is not HTML")
            (OUT / f"{name}.html").write_text(r.text, encoding="utf-8")
            print(f"OK   {name:9s} {len(r.text):>7d} chars  <- {url}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name:9s} {exc}  <- {url}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
