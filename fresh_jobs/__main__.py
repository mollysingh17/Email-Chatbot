import sys
from collections import Counter

from fresh_jobs.boards import fetch_company, load_watchlist
from fresh_jobs.filters import classify, load_rules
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


def line(job):
    c = job["check"]
    early = " [early]" if c["early"] else ""
    note = f"  ({c['reason']})" if c["reason"] else ""
    if job.get("ai_reason") and c["verdict"] == "flag":
        note += f"\n            AI: {job['ai_reason']}"
    date = (job["published"] or job["first_seen"])[:10]
    return f"{date}  {job['company']}: {job['title']}{early}  [{c['area']}: {job['location']}]{note}\n            {job['url']}"


def review():
    db = connect()
    rules = load_rules()
    watched = {row["company"] for row in load_watchlist()}
    rows = db.execute("SELECT * FROM jobs WHERE closed_at IS NULL")
    jobs = [dict(row) for row in rows if row["company"] in watched]
    for job in jobs:
        job["check"] = classify(rules, job)
    jobs.sort(key=lambda j: j["published"] or j["first_seen"], reverse=True)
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


COMMANDS = {"sync": sync, "sort": sort_flags, "review": review}

if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in COMMANDS:
        print(f"usage: python -m fresh_jobs [{'|'.join(COMMANDS)}]")
        sys.exit(1)
    COMMANDS[command]()