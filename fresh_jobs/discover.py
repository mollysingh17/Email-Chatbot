import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import requests

from fresh_jobs.boards import BOARDS, WORKDAY_PAGE, load_watchlist, workday_request, workday_session
from fresh_jobs.filters import check_location, check_title, load_rules
from fresh_jobs.store import connect, now

SOURCES = {
    "simplify new grad": "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "simplify internships": "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json",
}
BOARD_LINKS = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I)),
    ("workday", re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)", re.I)),
]
NOT_BOARDS = {"embed", "job_app", "jobs"}


def board_from_link(url):
    for ats, pattern in BOARD_LINKS:
        match = pattern.search(url or "")
        if match:
            token = "|".join(match.groups()) if ats == "workday" else match.group(1)
            if token.lower() in NOT_BOARDS:
                return None
            return ats, token
    return None


def posted_day(listing):
    stamp = listing.get("date_posted")
    if not stamp:
        return ""
    return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()


def read_source(name, url):
    response = requests.get(url, timeout=60)
    response.raise_for_status()
    listings = response.json()
    boards = {}
    other_sites = Counter()
    for listing in listings:
        found = board_from_link(listing.get("url"))
        if not found:
            other_sites[re.sub(r"^https?://([^/]+).*$", r"\1", listing.get("url") or "")] += 1
            continue
        key = (found[0], found[1].lower())
        board = boards.setdefault(key, {"ats": found[0], "token": found[1], "company": listing.get("company_name", "").strip(),
                                        "listings": 0, "last_posted": ""})
        board["listings"] += 1
        board["last_posted"] = max(board["last_posted"], posted_day(listing))
    print(f"{name}: {len(listings)} listings, {len(boards)} job boards, {sum(other_sites.values())} links on other sites")
    return boards, other_sites


def save_boards(db, boards, found_at):
    db.execute("""
        CREATE TABLE IF NOT EXISTS companies (
            ats TEXT,
            token TEXT,
            company TEXT,
            sources TEXT,
            listings INTEGER,
            last_posted TEXT,
            first_found TEXT,
            status TEXT,
            PRIMARY KEY (ats, token)
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(companies)")}
    for column in ("open_jobs", "fit_jobs", "checked_at", "error"):
        if column not in columns:
            db.execute(f"ALTER TABLE companies ADD COLUMN {column} TEXT")
    added = 0
    for board in boards.values():
        row = db.execute("SELECT token, sources, listings, last_posted FROM companies WHERE ats = ? AND lower(token) = ?",
                         (board["ats"], board["token"].lower())).fetchone()
        if row:
            names = [n for n in (row["sources"] or "").split(", ") if n]
            names += [n for n in board["sources"].split(", ") if n not in names]
            listings = max(int(row["listings"] or 0), board["listings"])
            last_posted = max(row["last_posted"] or "", board["last_posted"])
            db.execute("UPDATE companies SET sources = ?, listings = ?, last_posted = ? WHERE ats = ? AND token = ?",
                       (", ".join(names), listings, last_posted, board["ats"], row["token"]))
            continue
        db.execute("INSERT INTO companies (ats, token, company, sources, listings, last_posted, first_found, status) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, 'new')",
                   (board["ats"], board["token"], board["company"], board["sources"], board["listings"],
                    board["last_posted"], found_at))
        added += 1
    db.commit()
    return added


def discover():
    watched = {(row["ats"].strip().lower(), row["token"].strip().lower()) for row in load_watchlist(discovered=False)}
    merged = {}
    other_sites = Counter()
    for name, url in SOURCES.items():
        boards, others = read_source(name, url)
        other_sites.update(others)
        for key, board in boards.items():
            if key not in merged:
                merged[key] = dict(board, sources=name)
                continue
            seen = merged[key]
            seen["listings"] += board["listings"]
            seen["last_posted"] = max(seen["last_posted"], board["last_posted"])
            seen["sources"] += f", {name}"
    already = {key for key in merged if key in watched}
    fresh = {key: board for key, board in merged.items() if key not in watched}
    added = save_boards(connect(), fresh, now())
    by_ats = Counter(board["ats"] for board in fresh.values())
    print(f"\n{len(merged)} job boards found, {len(already)} already in watchlist.csv, {added} new since last discover")
    print("Not watched yet: " + ", ".join(f"{ats} {count}" for ats, count in by_ats.most_common()))
    print("\nMost listings, not watched yet:")
    for board in sorted(fresh.values(), key=lambda b: -b["listings"])[:15]:
        print(f"  {board['listings']:>4}  {board['company']} ({board['ats']}: {board['token']})")
    print("\nSites with no reader yet (most links):")
    for site, count in other_sites.most_common(10):
        print(f"  {count:>5}  {site}")


CHECK_WORKERS = 12
WORKDAY_SEARCHES = ["", "software", "engineer", "developer", "data", "firmware"]
US_PLACE = re.compile(r"(United States( of America)?|USA|US)", re.I)
TECH_TITLE = re.compile(r"\b(engineer|engineering|developer|software|firmware|embedded|programmer|scientist|SWE|SDE)\b", re.I)


def us_facet(facets):
    for facet in facets or []:
        for value in facet.get("values") or []:
            if "values" in value:
                found = us_facet([value])
                if found:
                    return found
            elif US_PLACE.fullmatch((value.get("descriptor") or "").strip()) and "id" in value:
                return {facet.get("facetParameter"): [value["id"]]}
    return None


def workday_sample(token, rules):
    tenant, server, site = [part.strip() for part in token.split("|")]
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    url = f"{host}/wday/cxs/{tenant}/{site}/jobs"
    session = workday_session(host, site)
    first = workday_request(session, "POST", url, {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": 0, "searchText": ""})
    total = first.get("total") or 0
    jobs = {p.get("externalPath"): {"title": p.get("title"), "location": p.get("locationsText")} for p in first.get("jobPostings") or []}
    if not total or any(fits(rules, job) for job in jobs.values()):
        return total, list(jobs.values())
    in_us = us_facet(first.get("facets")) or {}
    for search in WORKDAY_SEARCHES:
        payload = {"appliedFacets": in_us, "limit": WORKDAY_PAGE, "offset": 0, "searchText": search}
        data = workday_request(session, "POST", url, payload)
        for posting in data.get("jobPostings") or []:
            jobs[posting.get("externalPath")] = {"title": posting.get("title"), "location": posting.get("locationsText")}
        if any(fits(rules, job) for job in jobs.values()):
            break
    return total, list(jobs.values())


def board_jobs(ats, token, rules):
    if ats == "workday":
        return workday_sample(token, rules)
    jobs = list(BOARDS[ats](token))
    return len(jobs), jobs


ROLE_FLAGS = ("level", "early career", "internship, maybe")


def fits(rules, job):
    verdict, reason = check_title(rules, job["title"] or "")
    clear = verdict == "keep" or (verdict == "flag" and ((reason or "").startswith(ROLE_FLAGS) or bool(TECH_TITLE.search(job["title"] or ""))))
    if not clear:
        return False
    area, rank = check_location(rules, job["location"])
    return rank is not None


def check_board(rules, row):
    try:
        total, jobs = board_jobs(row["ats"], row["token"], rules)
    except Exception as error:
        return row, None, None, str(error)[:200]
    return row, total, sum(1 for job in jobs if fits(rules, job)), None


def check_boards():
    again = "again" in sys.argv[2:]
    numbers = [int(arg) for arg in sys.argv[2:] if arg.isdigit()]
    limit = numbers[0] if numbers else None
    db = connect()
    save_boards(db, {}, now())
    wanted = "status IN ('new', 'no fit', 'broken')" if again else "status = 'new'"
    rows = [dict(row) for row in db.execute(f"SELECT ats, token, company FROM companies WHERE {wanted} ORDER BY listings DESC")]
    rows = rows[:limit] if limit else rows
    print(f"Checking {len(rows)} job boards...", flush=True)
    rules = load_rules()
    counts = Counter()
    with ThreadPoolExecutor(CHECK_WORKERS) as pool:
        futures = [pool.submit(check_board, rules, row) for row in rows]
        for done, future in enumerate(as_completed(futures), 1):
            row, total, fit, error = future.result()
            if error:
                status = "broken"
            elif not total:
                status = "empty"
            elif not fit:
                status = "no fit"
            else:
                status = "ok"
            counts[status] += 1
            db.execute("UPDATE companies SET status = ?, open_jobs = ?, fit_jobs = ?, checked_at = ?, error = ? WHERE ats = ? AND token = ?",
                       (status, total, fit, now(), error, row["ats"], row["token"]))
            db.commit()
            if done % 100 == 0:
                print(f"  {done}/{len(rows)} checked", flush=True)
    print("\n" + ", ".join(f"{status} {count}" for status, count in counts.most_common()))
    print("\nMost fitting jobs:")
    for row in db.execute("SELECT company, ats, token, open_jobs, fit_jobs FROM companies WHERE status = 'ok' ORDER BY CAST(fit_jobs AS INTEGER) DESC LIMIT 15"):
        print(f"  {row['fit_jobs']:>4} of {row['open_jobs']:>4}  {row['company']} ({row['ats']}: {row['token']})")


def watch_boards():
    count = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 0
    db = connect()
    save_boards(db, {}, now())
    rows = db.execute("SELECT ats, token FROM companies WHERE status = 'ok' "
                      "ORDER BY listings DESC, CAST(fit_jobs AS INTEGER) DESC LIMIT ?", (count,)).fetchall()
    for row in rows:
        db.execute("UPDATE companies SET status = 'watch' WHERE ats = ? AND token = ?", (row["ats"], row["token"]))
    db.commit()
    watching = Counter(row["ats"] for row in db.execute("SELECT ats FROM companies WHERE status = 'watch'"))
    left = db.execute("SELECT COUNT(*) FROM companies WHERE status = 'ok'").fetchone()[0]
    print(f"Added {len(rows)} boards to sync. Now watching {sum(watching.values())} discovered boards "
          f"({', '.join(f'{ats} {n}' for ats, n in watching.most_common())}), {left} more ok boards waiting")


COMMANDS = {"check": check_boards, "watch": watch_boards}

if __name__ == "__main__":
    COMMANDS.get(sys.argv[1] if len(sys.argv) > 1 else "", discover)()
