import sqlite3
import sys
import webbrowser
from datetime import date, datetime, timedelta
from threading import Timer

from flask import Flask, jsonify, request

from fresh_jobs.choose.filters import classify, load_rules
from fresh_jobs.choose.judge import trim
from fresh_jobs.choose.picks import first_syncs, job_date
from fresh_jobs.find.boards import load_watchlist
from fresh_jobs.find.lists import LISTED, NOTE, NOT_CHECKED
from fresh_jobs.show.listing import AREA_ORDER, job_key, load_history, merge_copies, merge_requisitions, oldest_day, repost_label, show_place, where
from fresh_jobs.store import DB_PATH, now
from tracker.notion_store import create_application, list_applications, remove_application
from tracker.rules import clean_name, company_score, role_score

PORT = 5050
MAX_DAYS = 30
MARKS = ["saved", "applied", "no"]
REASONS = ["", "Wrong kind of work", "Wrong place", "Too senior"]

app = Flask(__name__, static_folder="page", static_url_path="")
history = {}


def open_db(mode="ro"):
    db = sqlite3.connect(f"{DB_PATH.as_uri()}?mode={mode}", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def make_tables():
    db = open_db("rw")
    db.execute("""
        CREATE TABLE IF NOT EXISTS marks (
            ats TEXT,
            job_id TEXT,
            mark TEXT,
            reason TEXT,
            marked_at TEXT,
            PRIMARY KEY (ats, job_id)
        )
    """)
    db.execute("CREATE TABLE IF NOT EXISTS connections (company TEXT PRIMARY KEY, added_at TEXT)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS notion_rows (
            ats TEXT,
            job_id TEXT,
            page_id TEXT,
            added_by_page INTEGER,
            PRIMARY KEY (ats, job_id)
        )
    """)
    db.commit()
    db.close()


def is_listed(job, watched, oldest_allowed):
    verdict = job["check"]["verdict"]
    if job["closed_at"] or job["desc_verdict"] != "keep" or (job["company"] not in watched and job["ats"] != LISTED):
        return False
    if job["date_key"] < oldest_allowed or job["country"] not in (None, "", "US"):
        return False
    return verdict == "keep" or (verdict == "flag" and job["ai_verdict"] == "keep")


def load_jobs(db):
    rules = load_rules()
    first_sync = first_syncs(db)
    watched = {row["company"] for row in load_watchlist()}
    oldest_allowed = (date.today() - timedelta(days=MAX_DAYS)).isoformat()
    marks = {(row["ats"], row["job_id"]): dict(row) for row in db.execute("SELECT * FROM marks")}
    rows = db.execute("SELECT * FROM jobs WHERE closed_at IS NULL AND desc_verdict = 'keep'").fetchall()
    rows += db.execute("SELECT jobs.* FROM marks CROSS JOIN jobs USING (ats, job_id)").fetchall()
    listed, only_marked = {}, {}
    for row in rows:
        job = dict(row)
        key = (job["ats"], job["job_id"])
        job["date_key"], job["date_label"] = job_date(job, first_sync)
        if job["date_key"] < oldest_allowed and key not in marks:
            continue
        job["check"] = classify(rules, job)
        job["listed"] = is_listed(job, watched, oldest_allowed)
        if not job["listed"] and key not in marks:
            continue
        job["date_key"] = job["date_key"] or (job["first_published"] or job["first_seen"])[:10]
        if job["check"]["area"] not in AREA_ORDER:
            job["check"] = dict(job["check"], area="Unknown")
        job["oldest"] = oldest_day(job, history)
        (listed if job["listed"] else only_marked)[key] = job
    return list(listed.values()) + list(only_marked.values()), marks


def merge_with_marks(jobs, marks):
    names = {(job["ats"], job["job_id"]): job["company"] for job in jobs}
    copies, postings = {}, {}
    for job in jobs:
        copies.setdefault((job["company"], job["title"], trim(job["description"])), []).append((job["ats"], job["job_id"]))
    merged = merge_copies(jobs)
    for job in merged:
        keys = copies[(job["company"], job["title"], trim(job["description"]))]
        postings.setdefault(job_key(job["url"]) or job["url"], []).extend(keys)
    merged = merge_requisitions(merged)
    for job in merged:
        job["keys"] = postings[job_key(job["url"]) or job["url"]]
        job["names"] = sorted({names[key] for key in job["keys"]})
        found = [marks[key] for key in job["keys"] if key in marks]
        job["marked"] = max(found, key=lambda mark: mark["marked_at"], default=None)
    return merged


def for_page(job):
    repost = repost_label(job).strip(" []")
    marked = job["marked"] or {"mark": "", "reason": "", "marked_at": ""}
    return {
        "keys": job["keys"],
        "listed": job["listed"],
        "mark": marked["mark"],
        "reason": marked["reason"],
        "marked_at": marked["marked_at"],
        "in_notion": job["in_notion"],
        "company": job["company"],
        "names": job["names"],
        "title": job["title"],
        "place": where(job),
        "area": job["check"]["area"].replace(" (check)", ""),
        "date": job["date_key"],
        "around": job["date_label"].startswith("around"),
        "repost": repost[:1].upper() + repost[1:],
        "url": job["url"],
        "description": job["description"] or (NOTE if job["desc_reason"] == NOT_CHECKED else ""),
    }


@app.get("/")
def home():
    return app.send_static_file("index.html")


@app.get("/jobs")
def jobs():
    db = open_db()
    try:
        found = merge_with_marks(*load_jobs(db))
        in_notion = {tuple(row) for row in db.execute("SELECT ats, job_id FROM notion_rows")}
    finally:
        db.close()
    for job in found:
        job["in_notion"] = any(key in in_notion for key in job["keys"])
    found.sort(key=lambda job: job["date_key"], reverse=True)
    return jsonify([for_page(job) for job in found])


@app.post("/mark")
def mark():
    change = request.get_json()
    keys = [(ats, job_id) for ats, job_id in change["keys"]]
    if change["mark"] not in ["", *MARKS] or change["reason"] not in REASONS:
        return "Unknown mark", 400
    marked_at = change["marked_at"] or now()
    db = open_db("rw")
    try:
        with db:
            db.executemany("DELETE FROM marks WHERE ats = ? AND job_id = ?", keys)
            if change["mark"]:
                db.executemany(
                    "INSERT INTO marks (ats, job_id, mark, reason, marked_at) VALUES (?, ?, ?, ?, ?)",
                    [(ats, job_id, change["mark"], change["reason"], marked_at) for ats, job_id in keys],
                )
    finally:
        db.close()
    return jsonify(marked_at=marked_at if change["mark"] else "")


def closest_application(names, title):
    best, best_score = None, 0
    for row in list_applications():
        if max(company_score(name, "", row["company"]) for name in names) < 0.95:
            continue
        score = role_score(title, row["role"]) if row["role"] else 0.75
        if score > best_score:
            best, best_score = row, score
    return best if best_score >= 0.75 else None


def place_of(keys):
    db = open_db()
    try:
        rows = [db.execute("SELECT location FROM jobs WHERE ats = ? AND job_id = ?", key).fetchone() for key in keys]
    finally:
        db.close()
    places = [show_place(row["location"]) for row in rows if row]
    return where({"places": [place for place in dict.fromkeys(places) if place]})


def remember_row(keys, page_id, added_by_page):
    db = open_db("rw")
    try:
        with db:
            db.executemany(
                "INSERT OR REPLACE INTO notion_rows (ats, job_id, page_id, added_by_page) VALUES (?, ?, ?, ?)",
                [(ats, job_id, page_id, added_by_page) for ats, job_id in keys],
            )
    finally:
        db.close()


@app.post("/notion")
def add_to_notion():
    job = request.get_json()
    if not job["add_anyway"]:
        row = closest_application(job["names"], job["title"])
        if row:
            same = clean_name(row["role"]) == clean_name(job["title"])
            if same or job["same_job"]:
                remember_row(job["keys"], row["id"], 0)
            return jsonify(result="exists" if same or job["same_job"] else "similar", role=row["role"],
                           status=row["status"], date=row["date_applied"])
    applied_on = datetime.fromisoformat(job["marked_at"]).astimezone().date().isoformat()
    page_id = create_application(job["company"], job["title"], "Applied", applied_on, place_of(job["keys"]))
    remember_row(job["keys"], page_id, 1)
    return jsonify(result="added")


@app.post("/notion/undo")
def undo_notion():
    keys = request.get_json()["keys"]
    db = open_db("rw")
    try:
        for ats, job_id in keys:
            row = db.execute("SELECT * FROM notion_rows WHERE ats = ? AND job_id = ?", (ats, job_id)).fetchone()
            if not row:
                continue
            if row["added_by_page"]:
                remove_application(row["page_id"])
            with db:
                db.execute("DELETE FROM notion_rows WHERE page_id = ?", (row["page_id"],))
    finally:
        db.close()
    return jsonify(saved=True)


@app.get("/companies")
def companies():
    db = open_db()
    try:
        mine = [row["company"] for row in db.execute("SELECT company FROM connections")]
    finally:
        db.close()
    return jsonify(mine=mine, known=sorted({row["company"] for row in load_watchlist()}, key=str.lower))


@app.post("/companies")
def change_companies():
    change = request.get_json()
    db = open_db("rw")
    try:
        with db:
            db.executemany("DELETE FROM connections WHERE company = ?", [(name,) for name in change["remove"]])
            db.executemany(
                "INSERT OR IGNORE INTO connections (company, added_at) VALUES (?, ?)",
                [(name, now()) for name in change["add"]],
            )
    finally:
        db.close()
    return jsonify(saved=True)


def web():
    if not DB_PATH.exists():
        print("There are no jobs yet. Run this first: python -m fresh_jobs sync")
        sys.exit(1)
    make_tables()
    history.update(load_history())
    print(f"Your jobs are at http://localhost:{PORT}  (press Ctrl+C here to stop)")
    Timer(1, webbrowser.open, [f"http://localhost:{PORT}"]).start()
    app.run(host="127.0.0.1", port=PORT)