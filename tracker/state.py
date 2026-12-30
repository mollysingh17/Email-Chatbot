import sqlite3
from datetime import datetime

DB_PATH = "state.db"


def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS processed (
            message_id TEXT PRIMARY KEY,
            processed_at TEXT,
            subject TEXT,
            category TEXT,
            action TEXT,
            reason TEXT
        );
        CREATE TABLE IF NOT EXISTS proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT,
            message_id TEXT,
            page_id TEXT,
            company TEXT,
            role TEXT,
            current_status TEXT,
            new_status TEXT,
            reason TEXT,
            subject TEXT,
            evidence TEXT,
            email_date TEXT,
            outcome TEXT DEFAULT 'pending'
        );
        CREATE TABLE IF NOT EXISTS changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            changed_at TEXT,
            page_id TEXT,
            company TEXT,
            old_status TEXT,
            new_status TEXT,
            source TEXT,
            message_id TEXT
        );
        CREATE TABLE IF NOT EXISTS alert_jobs (
            message_id TEXT,
            sender TEXT,
            email_date TEXT,
            title TEXT,
            company TEXT,
            place TEXT,
            looked_at TEXT,
            PRIMARY KEY (message_id, title, company, place)
        );
    """)
    if "link" not in {column["name"] for column in db.execute("PRAGMA table_info(alert_jobs)")}:
        db.execute("ALTER TABLE alert_jobs ADD COLUMN link TEXT")
        db.commit()
    return db


def now():
    return datetime.now().isoformat(timespec="seconds")


def already_processed(db, message_id):
    return db.execute("SELECT 1 FROM processed WHERE message_id = ?", (message_id,)).fetchone() is not None


def mark_processed(db, message_id, subject, category, action, reason):
    db.execute("INSERT OR REPLACE INTO processed VALUES (?, ?, ?, ?, ?, ?)",
               (message_id, now(), subject, category, action, reason))
    db.commit()


def alert_saved(db, message_id):
    return db.execute("SELECT 1 FROM processed WHERE message_id = ? AND action = 'alert' "
                      "AND NOT EXISTS (SELECT 1 FROM alert_jobs WHERE message_id = processed.message_id AND link IS NULL)",
                      (message_id,)).fetchone() is not None


def save_alert(db, email, jobs):
    db.execute("UPDATE alert_jobs SET link = '' WHERE message_id = ? AND link IS NULL", (email["message_id"],))
    db.executemany("INSERT INTO alert_jobs (message_id, sender, email_date, title, company, place, link) VALUES (?, ?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT DO UPDATE SET link = excluded.link",
                   [(email["message_id"], email["sender"], email["date"].date().isoformat(), job["title"], job["company"], job["place"], job["link"])
                    for job in jobs])
    mark_processed(db, email["message_id"], email["subject"], "job_alert", "alert", f"{len(jobs)} jobs saved")


def waiting_alert_jobs(db):
    return db.execute("SELECT rowid, * FROM alert_jobs WHERE looked_at IS NULL ORDER BY email_date DESC, rowid").fetchall()


def mark_alert_jobs(db, jobs):
    db.executemany("UPDATE alert_jobs SET looked_at = ? WHERE rowid = ?", [(now(), job["rowid"]) for job in jobs])
    db.commit()


def add_proposal(db, message_id, page_id, company, role, current_status, new_status,
                 reason, subject, evidence, email_date):
    duplicate = db.execute(
        "SELECT 1 FROM proposals WHERE outcome = 'pending' AND new_status IS ? "
        "AND (page_id = ? OR (page_id IS NULL AND ? IS NULL AND lower(company) = lower(?)))",
        (new_status, page_id, page_id, company)).fetchone()
    if duplicate:
        return False
    db.execute(
        "INSERT INTO proposals (created_at, message_id, page_id, company, role, current_status, "
        "new_status, reason, subject, evidence, email_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (now(), message_id, page_id, company, role, current_status, new_status,
         reason, subject, evidence, email_date))
    db.commit()
    return True


def pending_proposals(db):
    return db.execute("SELECT * FROM proposals WHERE outcome = 'pending' ORDER BY id").fetchall()


def resolve_proposal(db, proposal_id, outcome):
    db.execute("UPDATE proposals SET outcome = ? WHERE id = ?", (outcome, proposal_id))
    db.commit()


def log_change(db, page_id, company, old_status, new_status, source, message_id):
    db.execute(
        "INSERT INTO changes (changed_at, page_id, company, old_status, new_status, source, message_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now(), page_id, company, old_status, new_status, source, message_id))
    db.commit()