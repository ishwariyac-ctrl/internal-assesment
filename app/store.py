"""SQLite storage for the local backend.

One database file (Config.DB_PATH). Each API request runs in one transaction;
write requests use BEGIN IMMEDIATE so that requests from all gunicorn workers
are applied one at a time. WAL mode lets reads continue during a write.

Records are stored as JSON documents keyed by qid / email, which keeps the
shapes identical to what the candidate and admin pages already use.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .config import Config

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS questions (qid TEXT PRIMARY KEY, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS candidates (email TEXT PRIMARY KEY, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS admins (email TEXT PRIMARY KEY, doc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS admin_sessions (
    token TEXT PRIMARY KEY, email TEXT NOT NULL, expires_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL,
    actor TEXT, action TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS audit_at ON audit (at_ms);
"""

_init_lock = threading.Lock()
_ready = set()
_seed_hooks = []  # functions(db) run once per database at first connection


def on_first_connect(fn):
    _seed_hooks.append(fn)
    return fn


class DB:
    def __init__(self, conn: sqlite3.Connection):
        self.c = conn

    # -- generic document helpers
    def _get(self, table, key_col, key):
        row = self.c.execute(f"SELECT doc FROM {table} WHERE {key_col}=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _all(self, table, key_col):
        return [json.loads(r[0]) for r in self.c.execute(f"SELECT doc FROM {table} ORDER BY {key_col}")]

    def _put(self, table, key_col, key, doc):
        self.c.execute(f"INSERT INTO {table} ({key_col}, doc) VALUES (?, ?) "
                       f"ON CONFLICT({key_col}) DO UPDATE SET doc=excluded.doc",
                       (key, json.dumps(doc, ensure_ascii=False)))

    # -- settings
    def settings(self):
        row = self.c.execute("SELECT v FROM kv WHERE k='settings'").fetchone()
        return json.loads(row[0]) if row else None

    def set_settings(self, s):
        self.c.execute("INSERT INTO kv (k, v) VALUES ('settings', ?) "
                       "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (json.dumps(s),))

    # -- questions / candidates / admins
    def question(self, qid):
        return self._get("questions", "qid", qid)

    def questions(self):
        return self._all("questions", "qid")

    def put_question(self, q):
        self._put("questions", "qid", q["qid"], q)

    def candidate(self, email):
        return self._get("candidates", "email", email)

    def candidates(self):
        return self._all("candidates", "email")

    def put_candidate(self, c):
        self._put("candidates", "email", c["email"], c)

    def admin(self, email):
        return self._get("admins", "email", email)

    def admins(self):
        return self._all("admins", "email")

    def put_admin(self, a):
        self._put("admins", "email", a["email"], a)

    # -- admin sessions
    def session_create(self, token, email, expires_ms):
        self.c.execute("INSERT INTO admin_sessions (token, email, expires_ms) VALUES (?, ?, ?)",
                       (token, email, expires_ms))

    def session_email(self, token, now_ms):
        row = self.c.execute("SELECT email FROM admin_sessions WHERE token=? AND expires_ms>?",
                             (token, now_ms)).fetchone()
        return row[0] if row else None

    def sessions_delete_for(self, email):
        self.c.execute("DELETE FROM admin_sessions WHERE email=?", (email,))

    def sessions_purge(self, now_ms):
        self.c.execute("DELETE FROM admin_sessions WHERE expires_ms<=?", (now_ms,))

    # -- audit log
    def audit(self, at_ms, actor, action, detail=""):
        self.c.execute("INSERT INTO audit (at_ms, actor, action, detail) VALUES (?, ?, ?, ?)",
                       (at_ms, actor, action, detail))

    def audit_list(self, limit=5000):
        rows = self.c.execute("SELECT at_ms, actor, action, detail FROM audit ORDER BY id DESC LIMIT ?",
                              (limit,)).fetchall()
        return [{"at_ms": r[0], "actor": r[1], "action": r[2], "detail": r[3]} for r in reversed(rows)]


def _connect() -> sqlite3.Connection:
    path = Config.DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA busy_timeout=30000")
    if path not in _ready:
        with _init_lock:
            if path not in _ready:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(SCHEMA)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    db = DB(conn)
                    for fn in _seed_hooks:
                        fn(db)
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
                _ready.add(path)
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def transaction(write: bool = True):
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield DB(conn)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def backup(dest: str) -> None:
    """Consistent online copy of the database (safe while the app is running)."""
    src = _connect()
    try:
        out = sqlite3.connect(dest)
        with out:
            src.backup(out)
        out.close()
    finally:
        src.close()
