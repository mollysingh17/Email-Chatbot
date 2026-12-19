import csv
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; fresh-jobs/0.2)"}
DELAY_SECONDS = 1.0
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


BOARDS = {
    "greenhouse": greenhouse_board,
    "lever": lever_board,
    "ashby": ashby_board,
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
    except requests.HTTPError as e:
        return [], f"HTTP {e.response.status_code} (check the token)"
    except (requests.RequestException, ValueError) as e:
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
