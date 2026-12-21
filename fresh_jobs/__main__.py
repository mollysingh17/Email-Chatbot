import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

from fresh_jobs.boards import fetch_company, load_watchlist
from fresh_jobs.filters import WORKDAY_ADDRESS, classify, load_rules, tidy_place
from fresh_jobs.sorter import sort_flags
from fresh_jobs.store import connect, now, save_company, save_error


def sync():
    db = connect()
    seen_at = now()
    total_open = total_new = total_closed = 0
    for row in load_watchlist():
        jobs, error = fetch_company(row)
        if error:
            save_error(db, row["company"], error, seen_at)
            print(f"{row['company']}: ERROR {error}")
            continue
        new, closed = save_company(db, row["company"], jobs, seen_at)
        total_open += len(jobs)
        total_new += new
        total_closed += closed
        print(f"{row['company']}: {len(jobs)} open, {new} new, {closed} closed")
    print(f"\nTotal: {total_open} open, {total_new} new, {total_closed} closed since last sync")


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


def line(job):
    c = job["check"]
    early = " [early]" if c["early"] else ""
    note = f"  ({c['reason']})" if c["reason"] else ""
    if job.get("ai_reason") and c["verdict"] == "flag":
        note += f"\n            AI: {job['ai_reason']}"
    return f"{job['date_label']}  {job['company']}: {job['title']}{early}  [{c['area']}: {job['location']}]{note}\n            {job['url']}"


def review():
    db = connect()
    rules = load_rules()
    watched = {row["company"] for row in load_watchlist()}
    rows = db.execute("SELECT * FROM jobs WHERE closed_at IS NULL")
    jobs = [dict(row) for row in rows if row["company"] in watched]
    first_sync = first_syncs(db)
    for job in jobs:
        job["check"] = classify(rules, job)
        job["date_key"], job["date_label"] = job_date(job, first_sync)
    jobs.sort(key=lambda j: j["date_key"], reverse=True)
    jobs.sort(key=lambda j: (j["check"]["rank"], not j["check"]["early"]))
    for job in jobs:
        verdict = job["check"]["verdict"]
        if verdict == "flag":
            verdict = {"keep": "ai keep", "drop": "ai drop"}.get(job["ai_verdict"], "flag")
        job["group"] = verdict
    order = ("keep", "ai keep", "flag", "ai drop", "drop")
    groups = {g: [j for j in jobs if j["group"] == g] for g in order}
    dropped = Counter(j["check"]["reason"].split(":")[0] for j in groups["drop"])
    groups["drop"].sort(key=lambda j: j["check"]["reason"])
    with open("review.txt", "w", encoding="utf-8-sig") as f:
        for group, items in groups.items():
            f.write(f"===== {group.upper()} ({len(items)}) =====\n")
            f.write("\n".join(line(j) for j in items) + "\n\n")
    print(", ".join(f"{g.upper()} {len(items)}" for g, items in groups.items()))
    print("Dropped because: " + ", ".join(f"{k} {v}" for k, v in dropped.most_common()))
    print("Full list written to review.txt")


AREA_ORDER = ["NYC", "NYC commute (check)", "SF Bay", "SoCal", "DC area", "Remote US", "Other US", "Unknown"]


def parse_since(args):
    text = args[args.index("--since") + 1] if "--since" in args and args.index("--since") + 1 < len(args) else "7d"
    match = re.fullmatch(r"(\d+)([hdw])", text.strip().lower())
    if not match:
        print("use --since like 24h, 7d or 2w")
        sys.exit(1)
    amount, unit = int(match.group(1)), match.group(2)
    delta = {"h": timedelta(hours=amount), "d": timedelta(days=amount), "w": timedelta(weeks=amount)}[unit]
    return datetime.now(timezone.utc) - delta, text


def show_place(location):
    parts = [tidy_place(p.strip()) for p in WORKDAY_ADDRESS.sub("", location or "").split(";")]
    place = "; ".join(p for p in parts if p)
    return place if len(place) <= 70 else place[:67] + "..."


def new():
    cutoff, label = parse_since(sys.argv)
    cutoff_day = cutoff.date().isoformat()
    db = connect()
    rules = load_rules()
    watched = {row["company"] for row in load_watchlist()}
    rows = db.execute("SELECT * FROM jobs WHERE closed_at IS NULL")
    jobs = [dict(row) for row in rows if row["company"] in watched]
    first_sync = first_syncs(db)
    picks = []
    waiting = 0
    for job in jobs:
        check = classify(rules, job)
        if check["verdict"] == "drop":
            continue
        if check["verdict"] == "flag" and job["ai_verdict"] != "keep":
            if job["ai_verdict"] is None:
                waiting += 1
            continue
        date_key, date_label = job_date(job, first_sync)
        if not date_key or date_key < cutoff_day:
            continue
        job["check"], job["date_key"], job["date_label"] = check, date_key, date_label
        picks.append(job)
    picks.sort(key=lambda j: j["date_key"], reverse=True)
    picks.sort(key=lambda j: AREA_ORDER.index(j["check"]["area"]) if j["check"]["area"] in AREA_ORDER else 99)
    print(f"{len(picks)} new jobs in the last {label}")
    area = None
    for job in picks:
        if job["check"]["area"] != area:
            area = job["check"]["area"]
            heading = f"{area} (strong fit only)" if area == "Other US" else area
            print(f"\n== {heading} ==")
        print(f"{job['date_label']}  {job['company']}: {job['title']}  ({show_place(job['location'])})")
        print(f"            {job['url']}")
    if waiting:
        print(f"\n{waiting} jobs still need the AI, run: python -m fresh_jobs sort")


COMMANDS = {"sync": sync, "sort": sort_flags, "review": review, "new": new}

if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in COMMANDS:
        print(f"usage: python -m fresh_jobs [{'|'.join(COMMANDS)}]")
        sys.exit(1)
    COMMANDS[command]()