import html
import json
import re
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, unquote, urlparse

import requests

from fresh_jobs.find.boards import HEADERS, fetch
from fresh_jobs.find.vc import board_from_link, host_of

ARCHIVE = "web archive"
CRAWLS = "https://index.commoncrawl.org/collinfo.json"
INDEX = "https://data.commoncrawl.org/cc-index/collections/{}/indexes/"
CRAWLS_READ = 13
LAST_LEVER = "CC-MAIN-2025-43"
WORKERS = 4
PAUSE = 5
STEP = 4000
WINDOW = 300000
SITES = {
    "greenhouse": ["io,greenhouse,boards)", "io,greenhouse,job-boards)"],
    "ashby": ["com,ashbyhq,jobs)"],
    "lever": ["co,lever,jobs)"],
    "workable": ["com,workable,apply)"],
    "rippling": ["com,rippling,ats)"],
    "gem": ["com,gem,jobs)"],
    "workday": ["com,myworkdayjobs,"],
    "smartrecruiters": ["com,smartrecruiters,jobs)", "com,smartrecruiters,careers)"],
    "bamboohr": ["com,bamboohr,"],
    "applytojob": ["com,applytojob,"],
    "breezy": ["hr,breezy,"],
    "paylocity": ["com,paylocity,recruiting)"],
    "oracle": ["com,oraclecloud,"],
    "jobvite": ["com,jobvite,jobs)"],
    "csod": ["com,csod,"],
    "ultipro": ["com,ultipro,", "ca,ultipro,"],
    "workforcenow": ["com,adp,workforcenow)"],
    "myjobs.adp": ["com,adp,myjobs)"],
    "eightfold": ["ai,eightfold,"],
    "brassring": ["com,brassring,"],
}
DEPTH = {"greenhouse": 4, "ashby": 4, "lever": 4, "workable": 4, "gem": 4, "workday": 5, "rippling": 6, "smartrecruiters": 6, "oracle": 9}
LINK = re.compile(r'"url": ?"([^"]+)"')
NOT_PAGES = re.compile(r"/(?:robots\.txt|sitemap[^/]*|favicon\.ico)$", re.I)
TEST_SITE = re.compile(r"-(?:dev|test)\d*-", re.I)
LANGUAGE = re.compile(r"[a-z]{2}(?:[-_][a-z]{2})?$", re.I)
EIGHTFOLD_HOST = re.compile(r"https?://((?!www\.|app\.|static\.|docs\.)[a-z0-9-]+)\.eightfold\.ai/careers", re.I)
TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
SITE_NAME = re.compile(r'<meta[^>]+og:site_name[^>]+content="([^"]+)"|<meta[^>]+content="([^"]+)"[^>]+og:site_name', re.I)
LOGO = re.compile(r"logoHref: '(https?://[^']+)'")
TITLE_WORDS = re.compile(r"^(?:openings at|careers at|jobs at|candidate experience site)\s+|\s*(?:[-|]\s*)?(?:career page|careers|jobs|job opportunities|talent acquisition team)$", re.I)
NAME_PAGES = {
    "ashby": "https://jobs.ashbyhq.com/{}",
    "lever": "https://jobs.lever.co/{}",
    "gem": "https://jobs.gem.com/{}",
    "applytojob": "https://{}.applytojob.com/apply",
    "breezy": "https://{}.breezy.hr",
    "paylocity": "https://recruiting.paylocity.com/recruiting/jobs/All/{}",
    "jobvite": "https://jobs.jobvite.com/{}/jobs",
    "bamboohr": "https://{}.bamboohr.com/careers",
    "oracle": "https://{}/hcmUI/CandidateExperience/en/sites/{}",
    "ultipro": "https://{}/{}/JobBoard/{}",
}
NO_NAMES = {"", "bamboohr", "careers", "jobs", "job not found", "recruitment", "career"}


archive = requests.Session()
archive.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=WORKERS))


class SlowDown(OSError):
    pass


def part_of(url, start, end):
    for attempt in range(4):
        try:
            response = archive.get(url, headers={**HEADERS, "Range": f"bytes={start}-{end}"}, timeout=60)
            if response.status_code == 206:
                return response.content
            if response.status_code in (403, 429):
                raise SlowDown("the web archive asked us to slow down")
        except requests.RequestException:
            pass
        time.sleep(3 * (attempt + 1))
    raise OSError("the web archive didn't answer")


def blocks_for(index, size, prefix, seen):
    def key_at(position):
        if position not in seen:
            lines = part_of(index, position, min(position + STEP, size) - 1).split(b"\n")
            seen[position] = lines[1].split(b" ")[0].decode("utf-8", "replace")
        return seen[position]

    def find(key):
        low, high = 0, size
        while high - low > WINDOW:
            middle = (low + high) // 2
            low, high = (middle, high) if key_at(middle) < key else (low, middle)
        return low, high

    start, end = max(find(prefix)[0] - STEP, 0), min(find(prefix + "~")[1] + STEP, size)
    lines = part_of(index, start, end - 1).decode("utf-8", "replace").split("\n")
    rows = [line.split("\t") for line in lines[1 if start else 0:] if line.count("\t") >= 3]
    nexts = [row[0].split(" ")[0] for row in rows[1:]] + ["~"]
    return [(row[1], int(row[2]), int(row[3])) for row, following in zip(rows, nexts)
            if row[0].split(" ")[0] < prefix + "~" and following >= prefix]


def board_of(ats, url):
    if NOT_PAGES.search(url.split("?")[0]) or TEST_SITE.search(urlparse(url).netloc):
        return None
    if ats == "eightfold":
        found = EIGHTFOLD_HOST.match(url)
        if not found:
            return None
        domain = parse_qs(urlparse(url).query).get("domain", [f"{found[1].lower()}.com"])[0]
        return ats, f"{found[1].lower()}.eightfold.ai|{domain}"
    board = board_from_link(url)
    if not board or board[0] != ats or (ats == "workday" and LANGUAGE.match(board[1].split("|")[-1])):
        return None
    return board


def shorten(ats, link):
    return link if ats not in DEPTH or "for=" in link else "/".join(link.split("?")[0].split("/")[:DEPTH[ats]])


def boards_in_block(folder, ats, prefix, block):
    name, start, length = block
    lines = zlib.decompress(part_of(folder + name, start, start + length - 1), 31).decode("utf-8", "replace").split("\n")
    links = {shorten(ats, found[1]) for line in lines if line.startswith(prefix) and (found := LINK.search(line))}
    return {board for board in (board_of(ats, link) for link in links) if board}


def read_crawl(crawl):
    folder = INDEX.format(crawl)
    index = folder + "cluster.idx"
    time.sleep(PAUSE)
    answer = archive.head(index, headers=HEADERS, timeout=60)
    if answer.status_code in (403, 429):
        raise SlowDown("the web archive asked us to slow down")
    answer.raise_for_status()
    size = int(answer.headers["Content-Length"])
    prefixes = [(ats, prefix) for ats, found in SITES.items() if ats == "lever" or crawl != LAST_LEVER for prefix in found]
    seen = {}
    with ThreadPoolExecutor(WORKERS) as pool:
        found = pool.map(lambda pair: blocks_for(index, size, pair[1], seen), prefixes)
        todo = [(*pair, block) for pair, blocks in zip(prefixes, found) for block in blocks]
        return set().union(*pool.map(lambda each: boards_in_block(folder, *each), todo))


def crawls_to_read(db):
    db.execute("CREATE TABLE IF NOT EXISTS archive_crawls (crawl TEXT PRIMARY KEY, boards INTEGER, read_at TEXT)")
    done = {row["crawl"] for row in db.execute("SELECT crawl FROM archive_crawls")}
    newest = [crawl["id"] for crawl in fetch(CRAWLS, 60).json()[:CRAWLS_READ]]
    return [crawl for crawl in dict.fromkeys([*newest, LAST_LEVER]) if crawl not in done]


def plain_name(ats, token):
    parts = token.split("|")
    name = unquote(parts[1] if ats == "ultipro" else parts[0].split(".")[0])
    return f"Company on ADP ({name[:8]})" if ats == "workforcenow" else re.sub(r"[-_]+", " ", name).strip() or token


def name_on_page(ats, token):
    if ats == "greenhouse":
        return fetch(f"https://boards-api.greenhouse.io/v1/boards/{token}").json().get("name") or ""
    if ats == "workable":
        return fetch(f"https://apply.workable.com/api/v1/widget/accounts/{token}").json().get("name") or ""
    if ats == "smartrecruiters":
        jobs = fetch(f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=1").json().get("content") or [{}]
        return (jobs[0].get("company") or {}).get("name") or ""
    if ats not in NAME_PAGES:
        return ""
    page = fetch(NAME_PAGES[ats].format(*token.split("|"))).text
    if ats == "ultipro":
        logo = LOGO.search(page)
        return host_of(logo[1]) if logo else ""
    site, title = SITE_NAME.search(page), TITLE.search(page)
    names = [next(filter(None, site.groups())) if site else "", title[1] if title else ""]
    names = [TITLE_WORDS.sub("", TITLE_WORDS.sub("", html.unescape(name).strip())).strip() for name in names]
    return next((name for name in names if name.lower() not in NO_NAMES), "")


def company_name(ats, token):
    try:
        name = name_on_page(ats, token)
    except (requests.RequestException, json.JSONDecodeError, KeyError, AttributeError):
        name = ""
    return " ".join(name.split())[:80] or plain_name(ats, token)
