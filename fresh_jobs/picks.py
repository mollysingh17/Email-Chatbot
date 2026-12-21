from datetime import datetime, timedelta, timezone

from fresh_jobs.boards import load_watchlist
from fresh_jobs.filters import classify, load_rules

MAX_AGE_DAYS = 30


def first_syncs(db):
    rows = db.execute("SELECT company, MIN(first_seen) AS first FROM jobs GROUP BY company")
    return {row["company"]: row["first"][:10] for row in rows}


def job_date(job, first_sync):
    if job["published"]:
        return job["published"][:10], job["published"][:10]
    if job["posted_note"]:
        return "", job["posted_note"]
    seen = job["first_seen"][:10]
    if seen > first_sync.get(job["company"], seen):
        return seen, f"seen {seen}"
    return "", "no date"


def too_old(job):
    if job["posted_note"] == "30+ days":
        return True
    cutoff = (datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)).date().isoformat()
    return bool(job["date_key"]) and job["date_key"] < cutoff


def open_jobs(db):
    watched = {row["company"] for row in load_watchlist()}
    rows = db.execute("SELECT * FROM jobs WHERE closed_at IS NULL")
    return [dict(row) for row in rows if row["company"] in watched]


def checked_jobs(db):
    rules = load_rules()
    first_sync = first_syncs(db)
    jobs = open_jobs(db)
    for job in jobs:
        job["check"] = classify(rules, job)
        job["date_key"], job["date_label"] = job_date(job, first_sync)
        if job["check"]["verdict"] != "drop" and too_old(job):
            job["check"]["verdict"] = "drop"
            job["check"]["reason"] = f"older than {MAX_AGE_DAYS} days"
    return jobs


def final_picks(db):
    picks = []
    waiting = 0
    for job in checked_jobs(db):
        verdict = job["check"]["verdict"]
        if verdict == "drop":
            continue
        if verdict == "flag" and job["ai_verdict"] != "keep":
            if job["ai_verdict"] is None:
                waiting += 1
            continue
        picks.append(job)
    return picks, waiting