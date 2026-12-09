import json
import os
import sqlite3
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from .ats import detect_ats

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# Everything personal lives here (git-ignored). AUTOAPPLY_DATA_DIR moves it, e.g. to a Docker volume.
DATA_DIR = (ROOT / Path(os.getenv("AUTOAPPLY_DATA_DIR") or "data").expanduser()).resolve()  # relative to the project
DB_PATH = DATA_DIR / "autoapply.db"

SEED_COMPANIES = [
    ("NVIDIA", "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"),
    ("Google", "https://www.google.com/about/careers/applications/jobs/results"),
    ("Apple", "https://jobs.apple.com"),
    ("KBC", "https://www.kbc.com/en/careers"),
]


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    with connect() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                careers_url TEXT NOT NULL DEFAULT '',
                ats TEXT NOT NULL DEFAULT 'custom',
                reason TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS internships (
                id INTEGER PRIMARY KEY,
                company_id INTEGER,
                company TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                location TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'suggested',
                found_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS profile (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mail_events (
                message_id TEXT PRIMARY KEY,
                internship_id INTEGER,
                outcome TEXT NOT NULL,
                sender TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL DEFAULT '',
                received_at TEXT NOT NULL,
                new_status TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS answers (
                question TEXT PRIMARY KEY COLLATE NOCASE,
                answer TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
        """)
        # Columns added after the first release; keep existing databases working.
        for table, col, typ in (("companies", "last_search_at", "TEXT"), ("companies", "last_found", "INTEGER"),
                                ("companies", "last_error", "TEXT"),
                                ("internships", "cv_tex", "TEXT NOT NULL DEFAULT ''"),
                                ("internships", "cv_pdf", "BLOB"),
                                ("internships", "fit_score", "INTEGER"),
                                ("internships", "fit_reason", "TEXT NOT NULL DEFAULT ''")):
            if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        # Re-detect on start so companies added before a new reader existed get it.
        conn.executemany("UPDATE companies SET ats = ? WHERE id = ?",
                         [(detect_ats(r[1]), r[0]) for r in conn.execute("SELECT id, careers_url FROM companies")])
        if conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO companies (name, careers_url, ats) VALUES (?, ?, ?)",
                [(n, u, detect_ats(u)) for n, u in SEED_COMPANIES],
            )
        _migrate_flat_profile(conn)
    backup()


BACKUPS_KEPT = 7


def backup() -> None:
    """One copy of the database per day, the last 7 kept: a bad migration or mistake can be undone."""
    folder = DATA_DIR / "backups"
    folder.mkdir(exist_ok=True)
    target = folder / f"autoapply-{date.today()}.db"
    if target.exists():
        return
    src, dst = connect(), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        src.close(); dst.close()
    for old in sorted(folder.glob("autoapply-*.db"))[:-BACKUPS_KEPT]:
        old.unlink()


OLD_PROFILE_KEYS = ("university", "degree", "graduation_date", "gpa", "address", "work_authorization")


def _migrate_flat_profile(conn: sqlite3.Connection) -> None:
    """Move fields of the first, flat profile into the structured one, so no saved data is lost."""
    old = {k: v for k, v in conn.execute(
        f"SELECT key, value FROM profile WHERE key IN ({','.join('?' * len(OLD_PROFILE_KEYS))})", OLD_PROFILE_KEYS)}
    if not old:
        return
    new = {"address_line": old.get("address", ""), "authorization_notes": old.get("work_authorization", "")}
    edu = {"school": old.get("university", ""), "degree": old.get("degree", ""), "field": "",
           "gpa": old.get("gpa", ""), "start": "", "end": old.get("graduation_date", "")}
    if any(edu.values()):
        new["education"] = json.dumps([edu])
    # OR IGNORE: never overwrite a value already saved in the new structure
    conn.executemany("INSERT OR IGNORE INTO profile (key, value) VALUES (?, ?)", [(k, v) for k, v in new.items() if v])
    conn.executemany("DELETE FROM profile WHERE key = ?", [(k,) for k in old])
