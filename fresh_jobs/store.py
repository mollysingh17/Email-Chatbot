import html
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from shared import runs

SETTINGS = Path(__file__).parent / "settings"
DATA = Path(__file__).parent / "data"
DB_PATH = DATA / "jobs.db"
EXTRA_COLUMNS = ["ai_verdict", "ai_reason", "ai_model", "ai_at", "posted_note", "description", "description_at",
                 "desc_verdict", "desc_reason", "desc_facts", "desc_model", "desc_at", "country",
                 "first_published"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    DATA.mkdir(exist_ok=True)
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
    for column in EXTRA_COLUMNS:
        if column not in columns:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
    return db


def unescape(text):
    text = text or ""
    while html.unescape(text) != text:
        text = html.unescape(text)
    return text.strip()


def save_company(db, company, jobs, seen_at):
    new = 0
    for job in jobs:
        title = unescape(job["title"])
        location = unescape(job["location"])
        exists = db.execute(
            "SELECT published, first_published FROM jobs WHERE ats = ? AND job_id = ?", (job["ats"], job["job_id"])
        ).fetchone()
        dates = [job["published"]] + (list(exists) if exists else [])
        first_published = min((d for d in dates if d), default=None)
        if exists:
            db.execute(
                """UPDATE jobs SET title = ?, location = ?, url = ?, published = ?, posted_note = ?,
                   first_published = ?, last_seen = ?, closed_at = NULL WHERE ats = ? AND job_id = ?""",
                (title, location, job["url"], job["published"], job.get("posted_note"), first_published, seen_at,
                 job["ats"], job["job_id"]),
            )
        else:
            db.execute(
                """INSERT INTO jobs (ats, job_id, company, title, location, url, published, posted_note,
                   first_published, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (job["ats"], job["job_id"], company, title, location, job["url"],
                 job["published"], job.get("posted_note"), first_published, seen_at, seen_at),
            )
            new += 1
    previous = db.execute(
        "SELECT MAX(ran_at) FROM runs WHERE company = ? AND error IS NULL AND ran_at < ?",
        (company, seen_at),
    ).fetchone()[0]
    closed = 0
    if previous:
        closed = db.execute(
            "UPDATE jobs SET closed_at = ? WHERE company = ? AND closed_at IS NULL AND last_seen < ?",
            (seen_at, company, previous),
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


_old_answers_saved = False


def save_history(db, stage, job, verdict, reason, facts, model):
    global _old_answers_saved
    if not _old_answers_saved:
        _old_answers_saved = True
        for name, start in (("title", "ai"), ("description", "desc")):
            facts_column = "desc_facts" if start == "desc" else "NULL"
            runs.save_old_answers(tuple(row) for row in db.execute(
                f"""SELECT {start}_at, '{name}', ats || ': ' || job_id, company || ': ' || title,
                    {start}_verdict, {start}_reason, {facts_column}, {start}_model FROM jobs WHERE {start}_verdict IS NOT NULL"""))
    runs.save_answer(stage, f"{job['ats']}: {job['job_id']}", f"{job['company']}: {job['title']}", verdict, reason, facts, model)


def save_verdict(db, job, verdict, reason, model):
    save_history(db, "title", job, verdict, reason, None, model)
    db.execute(
        "UPDATE jobs SET ai_verdict = ?, ai_reason = ?, ai_model = ?, ai_at = ? WHERE ats = ? AND job_id = ?",
        (verdict, reason, model, now(), job["ats"], job["job_id"]),
    )


def save_description(db, job, text, country=None):
    db.execute(
        "UPDATE jobs SET description = ?, description_at = ?, country = ? WHERE ats = ? AND job_id = ?",
        (text, now(), country, job["ats"], job["job_id"]),
    )


def save_judgment(db, job, verdict, reason, facts, model):
    save_history(db, "description", job, verdict, reason, facts, model)
    db.execute(
        """UPDATE jobs SET desc_verdict = ?, desc_reason = ?, desc_facts = ?, desc_model = ?, desc_at = ?
           WHERE ats = ? AND job_id = ?""",
        (verdict, reason, facts, model, now(), job["ats"], job["job_id"]),
    )