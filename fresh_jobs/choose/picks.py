import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

from fresh_jobs.find.boards import ESTIMATED, load_watchlist
from fresh_jobs.choose.filters import classify, load_rules
from shared import runs

DEFAULT_SINCE = "7d"


def since_text():
    if "--since" in sys.argv and sys.argv.index("--since") + 1 < len(sys.argv):
        return sys.argv[sys.argv.index("--since") + 1]
    return DEFAULT_SINCE


def since_cutoff():
    match = re.fullmatch(r"(\d+)([hdw])", since_text().strip().lower())
    if not match:
        print("use --since like 24h, 7d or 2w")
        sys.exit(1)
    amount, unit = int(match.group(1)), match.group(2)
    delta = {"h": timedelta(hours=amount), "d": timedelta(days=amount), "w": timedelta(weeks=amount)}[unit]
    return (datetime.now(timezone.utc) - delta).date().isoformat()


def first_syncs(db):
    rows = db.execute("SELECT company, MIN(first_seen) AS first FROM jobs GROUP BY company")
    return {row["company"]: row["first"][:10] for row in rows}


def job_date(job, first_sync):
    if job["published"]:
        day = job["published"][:10]
        return day, f"around {day}" if job["posted_note"] == ESTIMATED else day
    if job["posted_note"]:
        return "", job["posted_note"]
    seen = job["first_seen"][:10]
    if seen > first_sync.get(job["company"], seen):
        return seen, f"seen {seen}"
    return "", "no date"


def too_old(job, cutoff):
    if job["posted_note"] == "30+ days":
        return True
    return bool(job["date_key"]) and job["date_key"] < cutoff


def open_jobs(db):
    watched = {row["company"] for row in load_watchlist()}
    rows = db.execute("SELECT * FROM jobs WHERE closed_at IS NULL")
    return [dict(row) for row in rows if row["company"] in watched]


def checked_jobs(db):
    rules = load_rules()
    first_sync = first_syncs(db)
    cutoff = since_cutoff()
    jobs = open_jobs(db)
    for job in jobs:
        job["date_key"], job["date_label"] = job_date(job, first_sync)
        if too_old(job, cutoff):
            job["check"] = {"verdict": "drop", "reason": f"older than {since_text()}", "area": "", "rank": 99, "early": False}
        else:
            job["check"] = classify(rules, job)
    old = sum(1 for job in jobs if job["check"]["reason"] == f"older than {since_text()}")
    verdicts = Counter(job["check"]["verdict"] for job in jobs)
    runs.note(open_jobs=len(jobs), too_old=old, dropped_by_rules=verdicts["drop"] - old,
              flagged_for_ai=verdicts["flag"], kept_by_rules=verdicts["keep"])
    return jobs


def final_picks(db):
    picks = []
    waiting = 0
    for job in checked_jobs(db):
        verdict = job["check"]["verdict"]
        if verdict == "drop" or job["country"] not in (None, "", "US"):
            continue
        if verdict == "flag" and job["ai_verdict"] != "keep":
            if job["ai_verdict"] is None:
                waiting += 1
            continue
        picks.append(job)
    return picks, waiting
