import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

from fresh_jobs.boards import fetch_company, load_watchlist
from fresh_jobs.descriptions import describe
from fresh_jobs.filters import WORKDAY_ADDRESS, tidy_place
from fresh_jobs.judge import trim
from fresh_jobs.picks import checked_jobs, final_picks
from fresh_jobs.reposts import job_key, load_history, oldest_day, repost_label
from fresh_jobs.sorter import sort_flags
from fresh_jobs.store import connect, now, save_company, save_error


SYNC_WORKERS = 16


def sync():
    db = connect()
    seen_at = now()
    total_open = total_new = total_closed = 0
    sizes = dict(db.execute("SELECT company, MAX(found) FROM runs WHERE error IS NULL GROUP BY company").fetchall())
    rows = sorted(load_watchlist(), key=lambda row: sizes.get(row["company"]) or 0, reverse=True)
    with ThreadPoolExecutor(SYNC_WORKERS) as pool:
        futures = {pool.submit(fetch_company, row): row for row in rows}
        results = ((futures[future], *future.result()) for future in as_completed(futures))
        for done, (row, jobs, error) in enumerate(results, 1):
            step = f"[{done}/{len(rows)}]"
            if error:
                save_error(db, row["company"], error, seen_at)
                print(f"{step} {row['company']}: ERROR {error}", flush=True)
                continue
            new, closed = save_company(db, row["company"], jobs, seen_at)
            total_open += len(jobs)
            total_new += new
            total_closed += closed
            print(f"{step} {row['company']}: {len(jobs)} open, {new} new, {closed} closed", flush=True)
            if not jobs:
                print(f"  WARNING: {row['company']} has 0 jobs. Check the token, or the company may have no openings", flush=True)
    print(f"\nTotal: {total_open} open, {total_new} new, {total_closed} closed since last sync")


def line(job):
    c = job["check"]
    early = " [early]" if c["early"] else ""
    note = f"  ({c['reason']})" if c["reason"] else ""
    if job.get("ai_reason") and c["verdict"] == "flag":
        note += f"\n            AI: {job['ai_reason']}"
    return f"{job['date_label']}  {job['company']}: {job['title']}{early}  [{c['area']}: {job['location']}]{note}\n            {job['url']}"


def review():
    db = connect()
    jobs = checked_jobs(db)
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


def merge_copies(picks):
    merged = {}
    for job in picks:
        key = (job["company"], job["title"], trim(job["description"]))
        if key not in merged:
            merged[key] = dict(job, places=[])
        place = show_place(job["location"])
        if place and place not in merged[key]["places"]:
            merged[key]["places"].append(place)
        if AREA_ORDER.index(job["check"]["area"]) < AREA_ORDER.index(merged[key]["check"]["area"]):
            merged[key]["check"] = job["check"]
        if job["date_key"] > merged[key]["date_key"]:
            merged[key]["date_key"], merged[key]["date_label"] = job["date_key"], job["date_label"]
        merged[key]["oldest"] = min(merged[key]["oldest"], job["oldest"])
    return list(merged.values())


def merge_requisitions(jobs):
    merged = {}
    for job in jobs:
        key = job_key(job["url"]) or job["url"]
        if key not in merged:
            merged[key] = job
            continue
        first = merged[key]
        first["places"] += [place for place in job["places"] if place not in first["places"]]
        if AREA_ORDER.index(job["check"]["area"]) < AREA_ORDER.index(first["check"]["area"]):
            first["check"] = job["check"]
        if job["date_key"] > first["date_key"]:
            first["date_key"], first["date_label"] = job["date_key"], job["date_label"]
        first["oldest"] = min(first["oldest"], job["oldest"])
    return list(merged.values())


def where(job):
    places = job["places"]
    text = "; ".join(places[:3]) + (f" +{len(places) - 3} more" if len(places) > 3 else "")
    return text if len(text) <= 90 else text[:87] + "..."


def new():
    cutoff, label = parse_since(sys.argv)
    cutoff_day = cutoff.date().isoformat()
    db = connect()
    picks, waiting = final_picks(db)
    recent = [j for j in picks if j["date_key"] and j["date_key"] >= cutoff_day]
    no_text = sum(1 for j in recent if not j["description"])
    unjudged = sum(1 for j in recent if j["description"] and not j["desc_verdict"])
    keeps = [j for j in recent if j["desc_verdict"] == "keep"]
    history = load_history()
    for job in keeps:
        job["oldest"] = oldest_day(job, history)
        if job["check"]["area"] not in AREA_ORDER:
            job["check"] = dict(job["check"], area="Unknown")
    keeps = merge_requisitions(merge_copies(keeps))
    keeps.sort(key=lambda j: j["date_key"], reverse=True)
    keeps.sort(key=lambda j: AREA_ORDER.index(j["check"]["area"]))
    reposts = sum(1 for job in keeps if repost_label(job))
    print(f"{len(keeps)} new jobs in the last {label}" + (f" ({reposts} are reposts)" if reposts else ""))
    area = None
    for job in keeps:
        if job["check"]["area"] != area:
            area = job["check"]["area"]
            print(f"\n== {area} ==")
        print(f"{job['date_label']}  {job['company']}: {job['title']}  ({where(job)}){repost_label(job)}")
        print(f"            {job['url']}")
    if waiting:
        print(f"\n{waiting} jobs still need the title AI, run: python -m fresh_jobs sort")
    if no_text:
        print(f"{no_text} jobs still need descriptions, run: python -m fresh_jobs describe")
    if unjudged:
        print(f"{unjudged} jobs still need the judge, run: python -m fresh_jobs.judge")


COMMANDS = {"sync": sync, "sort": sort_flags, "review": review, "new": new, "describe": describe}

if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in COMMANDS:
        print(f"usage: python -m fresh_jobs [{'|'.join(COMMANDS)}]")
        sys.exit(1)
    COMMANDS[command]()