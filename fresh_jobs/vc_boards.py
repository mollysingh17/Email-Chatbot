import html
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

from fresh_jobs.boards import load_watchlist
from fresh_jobs.discover import board_from_link, save_boards
from fresh_jobs.store import connect, now

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; fresh-jobs/0.3; personal job search)"}
DELAY_SECONDS = 1.0
WORKERS = 4
MAX_PAGES = 200
INDEX_FACETS = re.compile(r'id="startup-jobs-facets"[^>]*>([^<]+)<')
LINK = re.compile(r'href="(https?://[^"]+)"')
A16Z_NAME = re.compile(r"<title>\s*(?:Jobs at )?(.+?)(?: Jobs| Careers)?\s*(?:\||</title>)", re.I)
A16Z_TIME = re.compile(r'<time dateTime="(\d{4}-\d{2}-\d{2})', re.I)
OTHER_ATS = re.compile(r"gh_jid=|workable\.com|rippling\.com|smartrecruiters\.com|comeet\.com|jobs\.gem\.com", re.I)
GREYLOCK_ROW = re.compile(r'uppercase">([^<]+)</span>|href="(https?://[^"]+)"[^>]*data-external="true"')
NOT_APPLY = re.compile(r"^https?://(?:www\.)?(?:greylock|linkedin|facebook|x|twitter|instagram|youtube)\.com(?:/|$)", re.I)


def get(session, url, params=None):
    time.sleep(DELAY_SECONDS)
    response = session.get(url, params=params, headers=HEADERS, timeout=60)
    response.raise_for_status()
    return response


def index_company(company):
    try:
        reply = get(requests, "https://www.indexventures.com/startup-jobs-search", {"companies": company, "page": 1}).json()
        jobs = [hit["_source"] for hit in reply["hits"]["hits"]]
    except (requests.RequestException, ValueError, KeyError) as error:
        return company, [], str(error)[:100]
    return company, [(company, job.get("job_application_url_filter"), (job.get("last_published_at_filter") or "")[:10])
                     for job in jobs], None


def read_index():
    text = get(requests, "https://www.indexventures.com/startup-jobs/").text
    facets = json.loads(INDEX_FACETS.search(text).group(1))
    companies = [bucket["key"] for bucket in facets["companies"]["buckets"]]
    return read_pages("index ventures", companies, index_company)


def read_greylock():
    session = requests.Session()
    before = set()
    found = []
    for page in range(1, MAX_PAGES + 1):
        text = get(session, "https://greylock.com/jobs/portfolio-jobs/", {"page": page}).text
        company = ""
        rows = []
        for name, link in GREYLOCK_ROW.findall(text):
            if name:
                company = html.unescape(name)
            elif not NOT_APPLY.search(link):
                rows.append((company, html.unescape(link), ""))
        links = {row[1] for row in rows}
        if not links - before:
            return found
        before |= links
        found.extend(rows)
    print(f"  greylock: stopped at {MAX_PAGES} pages, there may be more", flush=True)
    return found


def a16z_company(url):
    try:
        text = get(requests, url).text
    except requests.RequestException as error:
        return url, [], str(error)[:100]
    name = A16Z_NAME.search(text)
    company = html.unescape(name.group(1)) if name else url.split("/")[-1]
    posted = max(A16Z_TIME.findall(text), default="")
    links = {html.unescape(link) for link in LINK.findall(text)}
    return url, [(company, link, posted) for link in links if board_from_link(link) or OTHER_ATS.search(link)], None


def read_pages(name, pages, read_one):
    print(f"{name}: reading {len(pages)} companies...", flush=True)
    rows = []
    failed = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for done, (page, found, error) in enumerate(pool.map(read_one, pages), 1):
            rows.extend(found)
            if error:
                failed.append(page)
            if done % 200 == 0:
                print(f"  {name}: {done}/{len(pages)}", flush=True)
    if failed:
        print(f"  {name}: {len(failed)} companies failed, first ones: {', '.join(failed[:3])}", flush=True)
    return rows


def read_a16z():
    sitemap = get(requests, "https://jobs.a16z.com/sitemap.xml").text
    return read_pages("a16z", re.findall(r"<loc>(https://jobs\.a16z\.com/jobs/[^<]+)</loc>", sitemap), a16z_company)


SOURCES = {
    "index ventures": read_index,
    "greylock": read_greylock,
    "a16z": read_a16z,
}


def collect(name, reader):
    boards = {}
    other_sites = Counter()
    seen = set()
    for company, link, posted in reader():
        if not link or link in seen:
            continue
        seen.add(link)
        found = board_from_link(link)
        if not found:
            site = re.sub(r"^https?://([^/]+).*$", r"\1", link)
            other_sites["company sites running on Greenhouse" if "gh_jid=" in link else site] += 1
            continue
        key = (found[0], found[1].lower())
        board = boards.setdefault(key, {"ats": found[0], "token": found[1], "company": (company or found[1]).strip(),
                                        "listings": 0, "last_posted": "", "sources": name})
        board["listings"] += 1
        board["last_posted"] = max(board["last_posted"], posted)
    return boards, other_sites


def read_vcs():
    db = connect()
    watched = {(row["ats"].strip().lower(), row["token"].strip().lower()) for row in load_watchlist()}
    added = 0
    other_sites = Counter()
    with ThreadPoolExecutor(len(SOURCES)) as pool:
        futures = {pool.submit(collect, name, reader): name for name, reader in SOURCES.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                boards, others = future.result()
            except Exception as error:
                print(f"{name}: ERROR {type(error).__name__} {str(error)[:150]}", flush=True)
                continue
            other_sites.update(others)
            fresh = {key: board for key, board in boards.items() if key not in watched}
            new = save_boards(db, fresh, now())
            added += new
            print(f"{name}: {len(boards)} job boards, {len(boards) - len(fresh)} already in watchlist.csv, "
                  f"{new} new, {sum(others.values())} links on other sites", flush=True)
    print(f"\n{added} new job boards added to the companies table")
    print("\nSites with no reader yet (most links):")
    for site, count in other_sites.most_common(10):
        print(f"  {count:>5}  {site}")


if __name__ == "__main__":
    read_vcs()