import html
import sqlite3
from datetime import datetime, timezone

DB_PATH = "jobs.db"
AI_COLUMNS = ["ai_verdict", "ai_reason", "ai_model", "ai_at"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            ats TEXT,
            job_id TEXT,
            company TEXT,
            title TEXT,
            location TEXT,
            url TEXT,
            published TEXT,
            first_seen TEXT,
            last_seen TEXT,
            closed_at TEXT,
            PRIMARY KEY (ats, job_id)
        );
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ran_at TEXT,
            company TEXT,
            found INTEGER,
            new INTEGER,
            closed INTEGER,
            error TEXT
        );
    """)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
    for column in AI_COLUMNS:
        if column not in columns:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
    return db


def save_company(db, company, jobs, seen_at):
    new = 0
    for job in jobs:
        title = html.unescape(job["title"] or "").strip()
        location = html.unescape(job["location"] or "").strip()
        exists = db.execute(
            "SELECT 1 FROM jobs WHERE ats = ? AND job_id = ?", (job["ats"], job["job_id"])
        ).fetchone()
        if exists:
            db.execute(
                """UPDATE jobs SET title = ?, location = ?, url = ?, published = ?,
                   last_seen = ?, closed_at = NULL WHERE ats = ? AND job_id = ?""",
                (title, location, job["url"], job["published"], seen_at, job["ats"], job["job_id"]),
            )
        else:
            db.execute(
                """INSERT INTO jobs (ats, job_id, company, title, location, url, published, first_seen, last_seen)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (job["ats"], job["job_id"], company, title, location, job["url"],
                 job["published"], seen_at, seen_at),
            )
            new += 1
    closed = db.execute(
        "UPDATE jobs SET closed_at = ? WHERE company = ? AND closed_at IS NULL AND last_seen < ?",
        (seen_at, company, seen_at),
    ).rowcount
    db.execute(
        "INSERT INTO runs (ran_at, company, found, new, closed) VALUES (?, ?, ?, ?, ?)",
        (seen_at, company, len(jobs), new, closed),
    )
    db.commit()
    return new, closed


def save_error(db, company, error, seen_at):
    db.execute(
        "INSERT INTO runs (ran_at, company, error) VALUES (?, ?, ?)", (seen_at, company, error)
    )
    db.commit()


def save_verdict(db, job, verdict, reason, model):
    db.execute(
        "UPDATE jobs SET ai_verdict = ?, ai_reason = ?, ai_model = ?, ai_at = ? WHERE ats = ? AND job_id = ?",
        (verdict, reason, model, now(), job["ats"], job["job_id"]),
    )