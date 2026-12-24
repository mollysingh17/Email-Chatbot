import html
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

import requests

from fresh_jobs.discover import save_boards
from fresh_jobs.store import connect, now

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; fresh-jobs/0.3; personal job search)"}
VC_DELAY = 0.5
WORKERS = 32
SAVE_EVERY = 100
MAX_PAGES = 60
VCS = {
    "sequoia": ("https://sequoiacap.com/sitemap.xml", r"<loc>(https://sequoiacap\.com/companies/([^</]+))", None),
    "accel": ("https://www.accel.com/sitemap.xml", r"<loc>(https://(?:www\.)?accel\.com/companies/([^</]+))", None),
    "nea": ("https://www.nea.com/portfolio", r'"@type":"Organization","name":"(?P<name>[^"]+)","url":"(?P<url>https://www\.nea\.com/portfolio/[^"]+)","description":"(?:Private|IPO)', None),
    "capitalg": ("https://capitalg.com/portfolio/", r"Companies/[^&]+&quot;,&quot;title&quot;:&quot;(?P<name>.+?)&quot;,&quot;href&quot;:&quot;(?P<url>[^&]+)&quot;", None),
    "khosla": ("https://www.khoslaventures.com/portfolio", r'href="(https?://[^"]+)"[^>]*class="company-card-wrapper.{0,1500}?alt="([^"]+)" class="company-card-image"', None),
    "alumni ventures": ("https://www.av.vc/portfolio", r'portfolio-list_item[^>]*><a href="([^"]+)".{0,400}? alt="([^"]+?)(?: logo)?"', None),
    "lerer hippeau": ("https://www.lererhippeau.com/portfolio", r'href="([^"]+)" target="_blank" class="link-holder[^>]*><div class="website-url">Visit</div><div class="website-url">([^<]+)', r"\?([a-z0-9]+)_page=2"),
    "notable": ("https://www.notablecap.com/companies", r'role="listitem"[^>]*>(?:<div[^>]*>)*<a [^>]*href="([^"]+)"[^>]*><[^>]*alt="([^"]+)"', r"\?([a-z0-9]+)_page=2"),
    "revolution": ("https://www.revolution.com/portfolio", r'href="([^"]+)"[^>]*class="portfolio_link-full[^>]*></a>.{0,250}?company-name">([^<]+)', r"\?([a-z0-9]+)_page=2"),
}
VC_HOSTS = {urlparse(url).netloc.removeprefix("www.") for url, _, _ in VCS.values()}
VISIT = re.compile(r'href="(https?://[^"]+)"[^>]*aria-label="Visit the', re.I)
OUTSIDE = re.compile(r'href=\\?"(https?://[^"\\]+)')
NOT_COMPANY = re.compile(r"(?:^|\.)(?:linkedin|twitter|x|facebook|instagram|youtube|google|googleapis|gstatic|googletagmanager|website-files|sanity|framer|framerusercontent|medium|spotify|apple|transcend-cdn|crunchbase|github|tiktok|threads|vimeo|typekit)\.(?:com|net|io|co|website)$")
BOARD_LINKS = [
    ("greenhouse", re.compile(r"greenhouse\.io/(?:v1/boards/|embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s]*?&)?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"(?:jobs|api)\.lever\.co/(?:v0/postings/)?([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([A-Za-z0-9_.%-]+)", re.I)),
    ("workday", re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", re.I)),
]
NOT_BOARDS = {"embed", "v1", "boards", "js", "jobs", "job_app", "job_board", "wday", "ashby-embed-demo-org"}
OTHER_ATS = re.compile(r"workable\.com|rippling\.com|smartrecruiters\.com|bamboohr\.com|breezy\.hr|jobs\.gem\.com|recruitee\.com|teamtailor\.com|comeet\.com|icims\.com|jobvite\.com|paylocity\.com|personio\.|pinpointhq\.com|dover\.com|workatastartup\.com|ultipro\.com|adp\.com|trinethire\.com", re.I)
CAREERS = re.compile(r"career|\bjobs?\b|join|hiring|open-?(?:roles|positions)|work-(?:with|at)-|opportunit", re.I)
ANCHOR = re.compile(r'<a\b[^>]*?href=["\']?([^"\'\s>]+)[^>]*>(.*?)</a>', re.S | re.I)
FILES = re.compile(r"\.(?:svg|png|ico|css|js|xml|json|woff2?|webp|avif|jpe?g|pdf)(?:\?|$)", re.I)
host_locks = {host: threading.Lock() for host in VC_HOSTS}


def host_of(url):
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except ValueError:
        return ""


def is_vc(host):
    return any(host == vc or host.endswith("." + vc) for vc in VC_HOSTS)


def fetch_vc(url):
    with host_locks[host_of(url)]:
        time.sleep(VC_DELAY)
        response = requests.get(url, headers=HEADERS, timeout=60)
    response.raise_for_status()
    return response.text


def fetch_site(url):
    if is_vc(host_of(url)):
        return None
    try:
        response = requests.get(url, headers=HEADERS, timeout=12)
    except (requests.RequestException, ValueError):
        return None
    is_page = "html" in response.headers.get("content-type", "html")
    return response if response.ok and is_page else None


def words(name):
    name = re.sub(r"\(.*?\)|,? (?:inc|corp|corporation|llc)\.?$", "", name, flags=re.I)
    return re.findall(r"[a-z0-9]+", name.replace("'", "").replace("’", "").lower())


def squash(name):
    return "".join(words(name))


def read_vc(vc):
    start, pattern, pager = VCS[vc]
    pattern = re.compile(pattern, re.S)
    text = fetch_vc(start)
    matches = list(pattern.finditer(text))
    for list_id in sorted(set(re.findall(pager, text))) if pager else []:
        for page in range(2, MAX_PAGES + 1):
            text = fetch_vc(f"{start}?{list_id}_page={page}")
            matches += pattern.finditer(text)
            if f"{list_id}_page={page + 1}" not in text:
                break
    found = {}
    for match in matches:
        named = match.groupdict()
        url, name = (named["url"], named["name"]) if named else match.groups()
        name = html.unescape(name).strip()
        if start.endswith("sitemap.xml"):
            name = name.replace("-", " ").title()
        if squash(name):
            found.setdefault(name, urljoin(start, html.unescape(url)))
    return found


def company_website(url):
    if host_of(url) not in VC_HOSTS:
        return url
    text = fetch_vc(url)
    visit = VISIT.search(text)
    if visit:
        return html.unescape(visit.group(1))
    for link in OUTSIDE.findall(text):
        host = host_of(link)
        if host and not is_vc(host) and not NOT_COMPANY.search(host) and not FILES.search(link):
            return html.unescape(link)
    return None


def boards_in(text):
    text = html.unescape(text).replace("\\/", "/").replace("\\u002F", "/")
    found = []
    for ats, pattern in BOARD_LINKS:
        for match in pattern.finditer(text):
            token = "|".join(match.groups())
            if token.split("|")[-1].lower() not in NOT_BOARDS and (ats, token) not in found:
                found.append((ats, token))
    return found


def careers_links(page):
    found = []
    for href, label in ANCHOR.findall(page.text):
        try:
            url = urljoin(page.url, html.unescape(href)).split("#")[0]
            path = urlparse(url).netloc + urlparse(url).path
        except ValueError:
            continue
        label = re.sub(r"<[^>]+>", "", label)[:60]
        if url.startswith("http") and url not in found and (CAREERS.search(path) or CAREERS.search(label)):
            found.append(url)
    return found[:3]


def search_website(website):
    home = fetch_site(website)
    if not home:
        return "site blocked us or is down", []
    boards = boards_in(home.text)
    if boards:
        return "website", boards
    other = OTHER_ATS.findall(home.text)
    seen = {home.url}
    queue = careers_links(home) or [urljoin(home.url, "/careers"), urljoin(home.url, "/jobs")]
    for _ in range(2):
        following = []
        for url in queue[:3]:
            if url in seen:
                continue
            seen.add(url)
            boards = boards_in(url)
            page = None if boards else fetch_site(url)
            if page:
                boards = boards_in(page.url + " " + page.text)
                other += OTHER_ATS.findall(page.url + " " + page.text)
                following += careers_links(page)
            if boards:
                return "website", boards
        queue = following
    return (f"other: {other[0].lower().strip('.')}" if other else "nothing found"), []


def ask(url):
    for attempt in range(3):
        response = requests.get(url, headers=HEADERS, timeout=30)
        if response.status_code != 429:
            break
        time.sleep(5 * 2 ** attempt)
    if response.status_code in (400, 404):
        return None
    response.raise_for_status()
    return response.json()


def open_board(ats, token):
    if ats == "workday":
        return {"listings": 0, "name": token.split("|")[0], "text": "", "last_posted": ""}
    if ats == "greenhouse":
        board = ask(f"https://boards-api.greenhouse.io/v1/boards/{token}")
        jobs = ((ask(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs") or {}).get("jobs") or []) if board else []
        return {"listings": len(jobs), "name": board.get("name") or token, "text": board.get("name") or "",
                "last_posted": max(((job.get("first_published") or "")[:10] for job in jobs), default="")} if jobs else None
    if ats == "ashby":
        jobs = (ask(f"https://api.ashbyhq.com/posting-api/job-board/{token}") or {}).get("jobs") or []
        return {"listings": len(jobs), "name": token, "text": " ".join(job.get("descriptionPlain") or "" for job in jobs[:5]),
                "last_posted": max((job.get("publishedAt") or "")[:10] for job in jobs)} if jobs else None
    jobs = ask(f"https://api.lever.co/v0/postings/{token}?mode=json") or []
    return {"listings": len(jobs), "name": token, "text": " ".join(f"{job.get('descriptionPlain')} {job.get('additionalPlain')}" for job in jobs[:5]),
            "last_posted": ""} if jobs else None


def says_name(name, text):
    found = re.findall(r"\b" + r"[\s.\-]*".join(words(name)) + r"\b", text, re.I)
    return bool(found) and (len(squash(name)) >= 8 or any(match != match.lower() or match.isdigit() for match in found))


def guess_board(name):
    for ats in ("ashby", "greenhouse", "lever"):
        for token in dict.fromkeys([squash(name), "-".join(words(name))]):
            board = open_board(ats, token)
            if board and says_name(name, board["text"]):
                return [(ats, token, board)]
    return []


def check_company(company):
    name = company["name"]
    website = None
    try:
        website = company_website(company["url"])
        result, links = search_website(website) if website else ("no website listed", [])
        opened = [(ats, token, open_board(ats, token)) for ats, token in links[:3]]
        boards = [found for found in opened if found[2]]
        if links and not boards:
            result = "board has no open jobs"
        if not links and not result.startswith("other"):
            boards = guess_board(name)
            result = "name guess" if boards else result
    except (requests.RequestException, ValueError) as error:
        return company, website, f"error: {type(error).__name__}", []
    return company, website, result, boards


def display_name(name, ats, token, board):
    ours, theirs = squash(name), squash(token)
    return name if ours in theirs or theirs in ours or squash(board["name"]) in ours else board["name"]


def save_progress(db, results):
    boards = {}
    for company, website, result, found in results:
        vcs = company["vcs"]
        if result == "name guess":
            vcs = [f"{vc} (name guess)" for vc in vcs]
        for ats, token, board in found:
            boards[ats, token.lower()] = {"ats": ats, "token": token, "company": display_name(company["name"], ats, token, board),
                                          "sources": ", ".join(vcs), "listings": board["listings"], "last_posted": board["last_posted"]}
        db.execute("INSERT OR REPLACE INTO vc_companies VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (squash(company["name"]), company["name"], ", ".join(company["vcs"]), website, result,
                    ", ".join(f"{ats}: {token}" for ats, token, _ in found), now()))
    added = save_boards(db, boards, now())
    db.commit()
    return added


def read_all_vcs():
    companies = {}
    with ThreadPoolExecutor(len(VCS)) as pool:
        futures = {pool.submit(read_vc, vc): vc for vc in VCS}
        for future in as_completed(futures):
            vc = futures[future]
            try:
                found = future.result()
            except requests.RequestException as error:
                print(f"{vc}: ERROR {str(error)[:120]}", flush=True)
                continue
            print(f"{vc}: {len(found)} companies", flush=True)
            for name, url in found.items():
                company = companies.setdefault(squash(name), {"name": name, "url": url, "vcs": []})
                if host_of(company["url"]) in VC_HOSTS and host_of(url) not in VC_HOSTS:
                    company.update(name=name, url=url)
                if vc not in company["vcs"]:
                    company["vcs"].append(vc)
    return companies


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    db = connect()
    save_boards(db, {}, now())
    db.execute("CREATE TABLE IF NOT EXISTS vc_companies (key TEXT PRIMARY KEY, name TEXT, vcs TEXT, website TEXT, result TEXT, boards TEXT, checked_at TEXT)")
    companies = read_all_vcs()
    done_before = {row["key"] for row in db.execute("SELECT key FROM vc_companies WHERE result NOT LIKE 'error%'")}
    todo = [company for key, company in sorted(companies.items()) if key not in done_before]
    print(f"\n{len(companies)} different companies, {len(companies) - len(todo)} checked in an earlier run")
    todo = todo[:limit] if limit else todo
    print(f"Checking {len(todo)} companies...", flush=True)
    results = []
    added = 0
    counts = Counter()
    others = Counter()
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(check_company, company) for company in todo]
        for done, future in enumerate(as_completed(futures), 1):
            results.append(future.result())
            result = results[-1][2]
            counts["other job site" if result.startswith("other") else result] += 1
            if result.startswith("other"):
                others[result.removeprefix("other: ")] += 1
            if done % SAVE_EVERY == 0:
                added += save_progress(db, results)
                results = []
                print(f"  {done}/{len(todo)}, {counts['website']} boards from websites, {counts['name guess']} from name guesses", flush=True)
    added += save_progress(db, results)
    print(f"\n{added} new job boards added to the companies table")
    for result, count in counts.most_common():
        print(f"  {count:>5}  {result}")
    print("Job sites with no reader yet: " + ", ".join(f"{site} {count}" for site, count in others.most_common(8)))


if __name__ == "__main__":
    main()