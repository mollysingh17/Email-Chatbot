import csv
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from curl_cffi import requests as browser_requests

from fresh_jobs.filters import check_title, load_rules
from fresh_jobs.store import DB_PATH

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; fresh-jobs/0.2)"}
DELAY_SECONDS = 1.0
WORKDAY_PAGE = 20
WORKDAY_DELAY = 0.25
WORKDAY_TRIES = 5
WORKDAY_CAP = 2000
POSTED_AGO = re.compile(r"posted (today|yesterday|(\d+) days? ago)", re.I)
MANY_PLACES = re.compile(r"^\d+ locations?$", re.I)
WATCHLIST = Path(__file__).resolve().parent.parent / "watchlist.csv"
TECH_SEARCHES = ["software", "engineer", "developer", "data", "firmware", "embedded", "machine learning", "AI", "quant",
                 "analyst", "systems", "technology", "IT", "platform", "cloud", "security", "automation", "research",
                 "scientist", "programmer", "devops", "infrastructure"]
US_PLACE = re.compile(r"(United States( of America)?|USA|US)", re.I)


def get(url):
    time.sleep(DELAY_SECONDS)
    response = requests.get(url, headers=HEADERS, timeout=20)
    response.raise_for_status()
    return response.json()


def to_iso(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).isoformat()
    except ValueError:
        return None


def greenhouse_board(token):
    data = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    for job in data.get("jobs", []):
        yield {
            "job_id": str(job["id"]),
            "title": job.get("title"),
            "location": (job.get("location") or {}).get("name"),
            "url": job.get("absolute_url"),
            "published": to_iso(job.get("first_published")),
        }


def lever_board(token):
    for job in get(f"https://api.lever.co/v0/postings/{token}?mode=json"):
        yield {
            "job_id": job["id"],
            "title": job.get("text"),
            "location": (job.get("categories") or {}).get("location"),
            "url": job.get("hostedUrl"),
            "published": to_iso(job.get("createdAt")),
        }


def ashby_board(token):
    data = get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
    for job in data.get("jobs", []):
        yield {
            "job_id": job["id"],
            "title": job.get("title"),
            "location": job.get("location"),
            "url": job.get("jobUrl"),
            "published": to_iso(job.get("publishedAt")),
        }


def listed_date(posted_on):
    match = POSTED_AGO.search(posted_on or "")
    if not match:
        return None
    word = match.group(1).lower()
    days = 0 if word == "today" else 1 if word == "yesterday" else int(match.group(2))
    day = datetime.now(timezone.utc).date() - timedelta(days=days)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).isoformat()


def known_dates(ats, prefix):
    if not Path(DB_PATH).exists():
        return {}
    db = sqlite3.connect(DB_PATH)
    rows = db.execute(
        "SELECT job_id, location, published FROM jobs WHERE ats = ? AND job_id LIKE ?",
        (ats, prefix + "%"),
    ).fetchall()
    db.close()
    return {job_id: (location, published) for job_id, location, published in rows}


class WorkdayError(Exception):
    def __init__(self, status_code):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def workday_session(host, site):
    session = browser_requests.Session(impersonate="chrome")
    page = session.get(f"{host}/en-US/{site}", timeout=30)
    if page.status_code != 200:
        raise WorkdayError(page.status_code)
    session.headers.update({"Accept": "application/json", "Referer": f"{host}/en-US/{site}"})
    return session


def workday_request(session, method, url, payload=None):
    for attempt in range(WORKDAY_TRIES):
        response = session.request(method, url, json=payload, timeout=30)
        if response.status_code == 200:
            return response.json()
        if response.status_code not in (429, 503):
            raise WorkdayError(response.status_code)
        time.sleep(5 * 2 ** attempt)
    raise WorkdayError(response.status_code)


def workday_pages(session, page_url, facets):
    postings = []
    offset = 0
    total = None
    first = {}
    while total is None or offset < total:
        time.sleep(WORKDAY_DELAY)
        payload = {"appliedFacets": facets, "limit": WORKDAY_PAGE, "offset": offset, "searchText": ""}
        data = workday_request(session, "POST", page_url, payload)
        if total is None:
            total = data.get("total") or 0
            first = data
        page = data.get("jobPostings") or []
        if not page:
            break
        postings.extend(page)
        offset += WORKDAY_PAGE
    return postings, total, first.get("facets") or []


def split_facet(facets):
    choices = []
    for facet in facets:
        values = facet.get("values") or []
        if not values or not all("id" in v and "count" in v for v in values):
            continue
        if max(v["count"] for v in values) < WORKDAY_CAP:
            choices.append(facet)
    return min(choices, key=lambda f: len(f["values"]), default=None)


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


def workday_search(session, page_url, facets):
    found = {}
    for search in TECH_SEARCHES:
        offset = 0
        while True:
            time.sleep(WORKDAY_DELAY)
            payload = {"appliedFacets": facets, "limit": WORKDAY_PAGE, "offset": offset, "searchText": search}
            data = workday_request(session, "POST", page_url, payload)
            page = data.get("jobPostings") or []
            for posting in page:
                found.setdefault(posting.get("externalPath"), posting)
            offset += WORKDAY_PAGE
            if not page or offset >= (data.get("total") or 0):
                break
    return list(found.values())


def workday_list(session, page_url, targeted=False):
    company = page_url.split("/")[-3]
    if targeted:
        time.sleep(WORKDAY_DELAY)
        first = workday_request(session, "POST", page_url, {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": 0, "searchText": ""})
        if (first.get("total") or 0) >= WORKDAY_CAP:
            postings = workday_search(session, page_url, us_facet(first.get("facets")) or {})
            print(f"  {company}: big board, searched US tech words and found {len(postings)} jobs", flush=True)
            return postings
    postings, total, facets = workday_pages(session, page_url, {})
    if total != WORKDAY_CAP:
        return postings
    facet = split_facet(facets)
    if facet is None:
        last = postings[-1].get("postedOn") if postings else "nothing"
        print(f"  {company}: list stopped at {len(postings)} jobs and can't be split, the last one says: {last}", flush=True)
        return postings
    found = {p.get("externalPath"): p for p in postings}
    for value in facet["values"]:
        part, _, _ = workday_pages(session, page_url, {facet["facetParameter"]: [value["id"]]})
        for posting in part:
            found.setdefault(posting.get("externalPath"), posting)
    print(f"  {company}: list is capped at {WORKDAY_CAP}, split by {facet['facetParameter']} into {len(facet['values'])} parts, found {len(found)} jobs", flush=True)
    return list(found.values())


def workday_detail(session, detail_url):
    time.sleep(WORKDAY_DELAY)
    try:
        info = workday_request(session, "GET", detail_url).get("jobPostingInfo") or {}
    except Exception:
        return None, None
    places = [info.get("location")] + list(info.get("additionalLocations") or [])
    location = "; ".join(p for p in places if p)
    return location or None, to_iso(info.get("startDate"))


def workday_board(token, targeted=False):
    tenant, server, site = [part.strip() for part in token.split("|")]
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    api = f"{host}/wday/cxs/{tenant}/{site}"
    prefix = f"{tenant}:"
    known = known_dates("workday", prefix)
    rules = load_rules()
    session = workday_session(host, site)
    jobs = []
    to_date = []
    for posting in workday_list(session, f"{api}/jobs", targeted):
        path = posting.get("externalPath") or ""
        job_id = prefix + path
        old_location, old_published = known.get(job_id, (None, None))
        too_old = "30+" in (posting.get("postedOn") or "")
        places = posting.get("locationsText") or ""
        job = {
            "job_id": job_id,
            "title": posting.get("title"),
            "location": old_location or places,
            "url": f"{host}/en-US/{site}{path}",
            "published": old_published or listed_date(posting.get("postedOn")),
            "posted_note": "30+ days" if too_old and old_published is None else None,
        }
        jobs.append(job)
        needs_places = MANY_PLACES.match(job["location"] or "")
        if too_old or (job["published"] is not None and not needs_places):
            continue
        verdict, _ = check_title(rules, job["title"] or "")
        if verdict != "drop":
            to_date.append((job, f"{api}{path}"))
    if to_date:
        print(f"  {tenant}: opening {len(to_date)} job pages for dates or full location lists...", flush=True)
    failed = 0
    for job, detail_url in to_date:
        location, published = workday_detail(session, detail_url)
        if location:
            job["location"] = location
        job["published"] = published or job["published"]
        if job["published"] is None:
            failed += 1
    if failed:
        print(f"  {tenant}: {failed} post dates missing, the next sync will try them again")
    return jobs


BOARDS = {
    "greenhouse": greenhouse_board,
    "lever": lever_board,
    "ashby": ashby_board,
    "workday": workday_board,
}


def load_watchlist(path=WATCHLIST, discovered=True):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [row for row in csv.DictReader(f) if row.get("company")]
    if not discovered or not Path(DB_PATH).exists():
        return rows
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    try:
        found = db.execute("SELECT company, ats, token FROM companies WHERE status = 'watch'").fetchall()
    except sqlite3.OperationalError:
        found = []
    finally:
        db.close()
    listed = {(row["ats"].strip().lower(), row["token"].strip().lower()) for row in rows}
    for row in found:
        if (row["ats"], row["token"].lower()) not in listed:
            rows.append({"company": row["company"], "ats": row["ats"], "token": row["token"], "tags": "discovered"})
    return rows


def fetch_company(row):
    fetcher = BOARDS.get(row["ats"].strip().lower())
    if fetcher is None:
        return [], f"no fetcher for ats '{row['ats']}' yet"
    try:
        if fetcher is workday_board:
            jobs = list(workday_board(row["token"].strip(), row.get("tags") == "discovered"))
        else:
            jobs = list(fetcher(row["token"].strip()))
    except (requests.HTTPError, WorkdayError) as e:
        code = e.status_code if isinstance(e, WorkdayError) else e.response.status_code
        if code in (429, 503):
            return [], f"HTTP {code} (site is blocking or rate limiting us, try again later)"
        return [], f"HTTP {code} (check the token)"
    except Exception as e:
        return [], type(e).__name__
    for job in jobs:
        job["company"] = row["company"]
        job["ats"] = row["ats"]
    return jobs, None


def try_board(ats, token):
    started = time.time()
    jobs, error = fetch_company({"company": token, "ats": ats, "token": token, "tags": "discovered"})
    print(error or f"{len(jobs)} jobs in {time.time() - started:.0f} seconds")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        try_board(sys.argv[1], sys.argv[2])
        sys.exit()
    total = 0
    for row in load_watchlist():
        jobs, error = fetch_company(row)
        if error:
            print(f"{row['company']}: ERROR {error}\n")
            continue
        total += len(jobs)
        dated = sum(1 for j in jobs if j["published"])
        print(f"{row['company']} ({row['ats']}): {len(jobs)} open jobs, {dated} with a post date")
        newest = sorted(jobs, key=lambda j: j["published"] or "", reverse=True)[:3]
        for job in newest:
            print(f"  {(job['published'] or '?')[:10]}  {job['title']}  [{job['location']}]")
        print()
    print(f"Total: {total} jobs")