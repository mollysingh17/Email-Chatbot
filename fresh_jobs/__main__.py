import sys
from collections import Counter

from fresh_jobs.boards import fetch_company, load_watchlist
from fresh_jobs.filters import classify, load_rules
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
    date = (job["published"] or job["first_seen"])[:10]
    return f"{date}  {job['company']}: {job['title']}{early}  [{c['area']}: {job['location']}]{note}\n            {job['url']}"


def review():
    db = connect()
    rules = load_rules()
    jobs = [dict(row) for row in db.execute("SELECT * FROM jobs WHERE closed_at IS NULL")]
    for job in jobs:
        job["check"] = classify(rules, job)
    jobs.sort(key=lambda j: j["published"] or j["first_seen"], reverse=True)
    jobs.sort(key=lambda j: (j["check"]["rank"], not j["check"]["early"]))
    groups = {v: [j for j in jobs if j["check"]["verdict"] == v] for v in ("keep", "flag", "drop")}
    dropped = Counter(j["check"]["reason"].split(":")[0] for j in groups["drop"])
    groups["drop"].sort(key=lambda j: j["check"]["reason"])
    with open("review.txt", "w", encoding="utf-8-sig") as f:
        for verdict, items in groups.items():
            f.write(f"===== {verdict.upper()} ({len(items)}) =====\n")
            f.write("\n".join(line(j) for j in items) + "\n\n")
    print(f"KEEP {len(groups['keep'])}, FLAG {len(groups['flag'])}, DROP {len(groups['drop'])}")
    print("Dropped because: " + ", ".join(f"{k} {v}" for k, v in dropped.most_common()))
    print("Full list written to review.txt")


COMMANDS = {"sync": sync, "review": review}

if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in COMMANDS:
        print(f"usage: python -m fresh_jobs [{'|'.join(COMMANDS)}]")
        sys.exit(1)
    COMMANDS[command]()