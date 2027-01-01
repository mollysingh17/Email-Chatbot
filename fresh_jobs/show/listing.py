import re
from collections import Counter
from datetime import date, datetime, timezone

from fresh_jobs.choose.filters import WORKDAY_ADDRESS, tidy_place
from fresh_jobs.choose.judge import trim
from fresh_jobs.choose.picks import checked_jobs, final_picks, since_cutoff, since_text
from fresh_jobs.find.boards import get
from fresh_jobs.find.lists import NOT_CHECKED
from fresh_jobs.store import DATA, connect

HISTORY_URL = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"
MIN_GAP_DAYS = 7
AREA_ORDER = ["NYC", "NYC commute (check)", "SF Bay", "SoCal", "DC area", "Remote US", "Other US", "Unknown"]
WORKDAY = re.compile(r"https://([^./]+)\.wd\d+\.myworkdayjobs\.com/.*_([^_/?]*?\d[^_/?]*?)(?:-\d{1,2})?(?:/apply[^?]*|/)?(?:\?.*)?$", re.I)
GREENHOUSE = re.compile(r"greenhouse\.io/.*?jobs/(\d+)|[?&]gh_jid=(\d+)", re.I)
ASHBY_OR_LEVER = re.compile(r"(?:ashbyhq\.com|lever\.co)/.*?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def job_key(url):
    match = WORKDAY.match(url)
    if match:
        return "workday", match.group(1).lower(), match.group(2).lower()
    match = GREENHOUSE.search(url)
    if match:
        return "greenhouse", match.group(1) or match.group(2)
    match = ASHBY_OR_LEVER.search(url)
    if match:
        return "id", match.group(1).lower()
    return None


def load_history():
    try:
        listings = get(HISTORY_URL)
    except Exception as e:
        print(f"Could not load the older dates ({type(e).__name__}), so some reposts won't be labeled this time")
        return {}
    history = {}
    for listing in listings:
        key = job_key(listing.get("url") or "")
        posted = listing.get("date_posted")
        if not key or not posted:
            continue
        day = datetime.fromtimestamp(posted, tz=timezone.utc).date().isoformat()
        if day < history.get(key, "9999"):
            history[key] = day
    return history


def oldest_day(job, history):
    days = [job["date_key"], (job["first_published"] or "")[:10], history.get(job_key(job["url"]), "")]
    return min(day for day in days if day)


def repost_label(job):
    first = date.fromisoformat(job["oldest"])
    if (date.fromisoformat(job["date_key"]) - first).days < MIN_GAP_DAYS:
        return ""
    weeks = (date.today() - first).days // 7
    year = f", {first.year}" if first.year != date.today().year else ""
    return f"  [reposted, first seen {first:%b} {first.day}{year}, {weeks} week{'' if weeks == 1 else 's'} ago]"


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
    cutoff = since_cutoff()
    db = connect()
    picks, waiting = final_picks(db)
    recent = [j for j in picks if j["date_key"] and j["date_key"] >= cutoff]
    no_text = sum(1 for j in recent if not j["description"] and not j["desc_verdict"])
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
    print(f"{len(keeps)} new jobs in the last {since_text()}" + (f" ({reposts} are reposts)" if reposts else ""))
    area = None
    for job in keeps:
        if job["check"]["area"] != area:
            area = job["check"]["area"]
            print(f"\n== {area} ==")
        print(f"{job['date_label']}  {job['company']}: {job['title']}  ({where(job)}){repost_label(job)}{'  [not checked]' if job['desc_reason'] == NOT_CHECKED else ''}")
        print(f"            {job['url']}")
    if waiting:
        print(f"\n{waiting} jobs still need the title AI, run: python -m fresh_jobs sort")
    if no_text:
        print(f"{no_text} jobs still need descriptions, run: python -m fresh_jobs describe")
    if unjudged:
        print(f"{unjudged} jobs still need the judge, run: python -m fresh_jobs judge")


def line(job):
    c = job["check"]
    early = " [early]" if c["early"] else ""
    note = f"  ({c['reason']})" if c["reason"] else ""
    if job.get("ai_reason") and c["verdict"] == "flag":
        note += f"\n            AI: {job['ai_reason']}"
    return f"{job['date_label']}  {job['company']}: {job['title']}{early}  [{c['area']}: {job['location']}]{note}\n            {job['url']}"


def review():
    db = connect()
    jobs = checked_jobs(db, with_old=True)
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
    with open(DATA / "review.txt", "w", encoding="utf-8-sig") as f:
        for group, items in groups.items():
            f.write(f"===== {group.upper()} ({len(items)}) =====\n")
            f.write("\n".join(line(j) for j in items) + "\n\n")
    print(", ".join(f"{g.upper()} {len(items)}" for g, items in groups.items()))
    print("Dropped because: " + ", ".join(f"{k} {v}" for k, v in dropped.most_common()))
    print("Full list written to review.txt")
