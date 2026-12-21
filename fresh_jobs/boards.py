import csv
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from curl_cffi import requests as browser_requests

from fresh_jobs.filters import check_title, load_rules
from fresh_jobs.store import DB_PATH

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; fresh-jobs/0.2)"}
DELAY_SECONDS = 1.0
WORKDAY_PAGE = 20
WORKDAY_DELAY = 0.5
WORKDAY_TRIES = 5
WATCHLIST = Path(__file__).resolve().parent.parent / "watchlist.csv"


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


def workday_list(session, page_url):
    postings = []
    offset = 0
    total = None
    while total is None or offset < total:
        time.sleep(WORKDAY_DELAY)
        payload = {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": offset, "searchText": ""}
        data = workday_request(session, "POST", page_url, payload)
        if total is None:
            total = data.get("total") or 0
        page = data.get("jobPostings") or []
        if not page:
            break
        postings.extend(page)
        offset += WORKDAY_PAGE
    return postings


def workday_detail(session, detail_url):
    time.sleep(WORKDAY_DELAY)
    try:
        info = workday_request(session, "GET", detail_url).get("jobPostingInfo") or {}
    except Exception:
        return None, None
    places = [info.get("location")] + list(info.get("additionalLocations") or [])
    location = "; ".join(p for p in places if p)
    return location or None, to_iso(info.get("startDate"))


def workday_board(token):
    tenant, server, site = [part.strip() for part in token.split("|")]
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    api = f"{host}/wday/cxs/{tenant}/{site}"
    prefix = f"{tenant}:"
    known = known_dates("workday", prefix)
    rules = load_rules()
    session = workday_session(host, site)
    jobs = []
    to_date = []
    for posting in workday_list(session, f"{api}/jobs"):
        path = posting.get("externalPath") or ""
        job_id = prefix + path
        old_location, old_published = known.get(job_id, (None, None))
        too_old = "30+" in (posting.get("postedOn") or "")
        job = {
            "job_id": job_id,
            "title": posting.get("title"),
            "location": old_location or posting.get("locationsText"),
            "url": f"{host}/en-US/{site}{path}",
            "published": old_published,
            "posted_note": "30+ days" if too_old and old_published is None else None,
        }
        jobs.append(job)
        verdict, _ = check_title(rules, job["title"] or "")
        if old_published is None and verdict != "drop" and not too_old:
            to_date.append((job, f"{api}{path}"))
    if to_date:
        print(f"  getting post dates for {len(to_date)} jobs...")
    failed = 0
    for job, detail_url in to_date:
        location, published = workday_detail(session, detail_url)
        if location:
            job["location"] = location
        job["published"] = published
        if published is None:
            failed += 1
    if failed:
        print(f"  {failed} post dates missing, the next sync will try them again")
    return jobs


BOARDS = {
    "greenhouse": greenhouse_board,
    "lever": lever_board,
    "ashby": ashby_board,
    "workday": workday_board,
}


def load_watchlist(path=WATCHLIST):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [row for row in csv.DictReader(f) if row.get("company")]


def fetch_company(row):
    fetcher = BOARDS.get(row["ats"].strip().lower())
    if fetcher is None:
        return [], f"no fetcher for ats '{row['ats']}' yet"
    try:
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


if __name__ == "__main__":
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