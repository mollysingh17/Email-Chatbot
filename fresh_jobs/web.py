import sqlite3
import sys
import webbrowser
from datetime import date, timedelta
from pathlib import Path
from threading import Timer

from flask import Flask, jsonify

from fresh_jobs.__main__ import AREA_ORDER, merge_copies, merge_requisitions, where
from fresh_jobs.boards import load_watchlist
from fresh_jobs.filters import classify, load_rules
from fresh_jobs.picks import first_syncs, job_date
from fresh_jobs.reposts import load_history, oldest_day, repost_label
from fresh_jobs.store import DB_PATH

PORT = 5050
MAX_DAYS = 30

app = Flask(__name__, static_folder="page", static_url_path="")
history = {}


def open_db():
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def judged_keeps(db):
    rules = load_rules()
    first_sync = first_syncs(db)
    watched = {row["company"] for row in load_watchlist()}
    oldest_allowed = (date.today() - timedelta(days=MAX_DAYS)).isoformat()
    keeps = []
    for row in db.execute("SELECT * FROM jobs WHERE closed_at IS NULL AND desc_verdict = 'keep'"):
        job = dict(row)
        job["date_key"], job["date_label"] = job_date(job, first_sync)
        if job["company"] not in watched or job["date_key"] < oldest_allowed:
            continue
        job["check"] = classify(rules, job)
        verdict = job["check"]["verdict"]
        if verdict == "drop" or job["country"] not in (None, "", "US"):
            continue
        if verdict == "flag" and job["ai_verdict"] != "keep":
            continue
        if job["check"]["area"] not in AREA_ORDER:
            job["check"] = dict(job["check"], area="Unknown")
        job["oldest"] = oldest_day(job, history)
        keeps.append(job)
    return keeps


def for_page(job):
    repost = repost_label(job).strip(" []")
    return {
        "id": f"{job['ats']}:{job['job_id']}",
        "company": job["company"],
        "title": job["title"],
        "place": where(job),
        "area": job["check"]["area"].replace(" (check)", ""),
        "date": job["date_key"],
        "repost": repost[:1].upper() + repost[1:],
        "url": job["url"],
        "description": job["description"] or "",
    }


@app.get("/")
def home():
    return app.send_static_file("index.html")


@app.get("/jobs")
def jobs():
    db = open_db()
    try:
        found = merge_requisitions(merge_copies(judged_keeps(db)))
    finally:
        db.close()
    found.sort(key=lambda job: job["date_key"], reverse=True)
    return jsonify([for_page(job) for job in found])


if __name__ == "__main__":
    if not Path(DB_PATH).exists():
        print("jobs.db isn't in this folder. Run this from C:\\malv\\Email-Chatbot")
        sys.exit(1)
    history = load_history()
    print(f"Your jobs are at http://localhost:{PORT}  (press Ctrl+C here to stop)")
    Timer(1, webbrowser.open, [f"http://localhost:{PORT}"]).start()
    app.run(host="127.0.0.1", port=PORT)
