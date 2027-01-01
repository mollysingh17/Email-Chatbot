import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urljoin, urlparse

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; fresh-jobs/0.3; personal job search)"}
VC_DELAY = 0.5
VC_AT_ONCE = 4
JOB_PAGE_DELAY = 1.0
SITE_TIMEOUT = 12
MAX_PAGES = 200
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
    "y combinator": ("https://yc-oss.github.io/api/companies/hiring.json", None, None),
}
YC_PLACES = {"United States of America", "Remote"}
VC_HOSTS = {urlparse(url).netloc.removeprefix("www.") for url, _, _ in VCS.values()}
VISIT = re.compile(r'href="(https?://[^"]+)"[^>]*aria-label="Visit the', re.I)
OUTSIDE = re.compile(r'href=\\?"(https?://[^"\\]+)')
NOT_COMPANY = re.compile(r"(?:^|\.)(?:linkedin|twitter|x|facebook|instagram|youtube|google|googleapis|gstatic|googletagmanager|website-files|sanity|framer|framerusercontent|medium|spotify|apple|transcend-cdn|crunchbase|github|tiktok|threads|vimeo|typekit)\.(?:com|net|io|co|website)$")
BOARD_LINKS = [
    ("greenhouse", re.compile(r"greenhouse\.io/(?:v1/boards/|embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s]*?&)?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"(?:jobs|api)\.lever\.co/(?:v0/postings/)?([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([A-Za-z0-9_.%-]+)", re.I)),
    ("workday", re.compile(r"([a-z0-9_-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?:api/v\d/(?:widget/)?accounts/)?(?!(?:api|j|view|jobs)(?:[/?#\"']|$))([A-Za-z0-9_-]+)", re.I)),
    ("rippling", re.compile(r"ats\.rippling\.com/(?:[a-z]{2}-[a-z]{2}/)?([A-Za-z0-9_.-]+)/jobs", re.I)),
    ("bamboohr", re.compile(r"(?:^|[^\w.-])(?!www\.)([a-z0-9-]+)\.bamboohr\.com/(?:careers|jobs)", re.I)),
    ("applytojob", re.compile(r"(?:^|[^\w.-])(?!www\.|app\.)([a-z0-9-]+)\.applytojob\.com", re.I)),
    ("breezy", re.compile(r"(?:^|[^\w.-])(?!www\.|app\.|api\.|[a-z-]*cdn\.)([a-z0-9-]+)\.breezy\.hr", re.I)),
    ("workforcenow", re.compile(r"workforcenow\.adp\.com/[^\"'\s<>]*?[?&]cid=([0-9a-f-]{36})", re.I)),
    ("myjobs.adp", re.compile(r"myjobs\.adp\.com/(?!(?:public|assets|static)/)([A-Za-z0-9_-]+)", re.I)),
    ("paylocity", re.compile(r"recruiting\.paylocity\.com/recruiting/jobs/all/([0-9a-f-]{36})", re.I)),
    ("csod", re.compile(r"(?:^|[^\w.-])([a-z0-9-]+)\.csod\.com/ux/ats/careersite/(\d+)", re.I)),
    ("gem", re.compile(r"(?:jobs\.gem\.com|api\.gem\.com/job_board/v0)/([A-Za-z0-9_-]+)", re.I)),
    ("jobvite", re.compile(r"jobs\.jobvite\.com/(?:careers/)?(?!(?:careers|support|__assets__)/)([A-Za-z0-9_-]+)/(?:jobs?|search)\b", re.I)),
    ("smartrecruiters", re.compile(r"(?:(?:jobs|careers)\.smartrecruiters\.com/(?:oneclick-ui/company/)?|api\.smartrecruiters\.com/v1/companies/)(?!(?:oneclick-ui|company|sr-jobs|static|assets)\b)([A-Za-z0-9_-]+)", re.I)),
    ("ultipro", re.compile(r"(recruiting\d?\.ultipro\.(?:com|ca))/([A-Za-z0-9]+)/JobBoard/([0-9a-f-]{36})", re.I)),
    ("brassring", re.compile(r"([a-z-]+\.brassring\.com)/[^\"'\s]*?partnerid=(\d+)(?:&|&amp;)siteid=(\d+)", re.I)),
    ("successfactors", re.compile(r"https?://([a-z0-9.-]+)/(?:[^?\s\"']*/)?job/[^?\s\"']+\?ats=successfactors", re.I)),
]
SECOND_WORKDAY = re.compile(r"(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)", re.I)
LISTED_LATER = {"brassring", "smartrecruiters", "ultipro", "gem", "jobvite", "successfactors", "csod", "paylocity", "workday", "rippling", "bamboohr", "applytojob", "breezy", "workforcenow", "myjobs.adp"}
PAYLOCITY_JOB = re.compile(r"recruiting\.paylocity\.com/recruiting/jobs/details/\d+", re.I)
ORACLE_LINK = re.compile(r"https?://([a-z0-9.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/(?:[^/]+/)?sites/([^/?#]+)", re.I)
EIGHTFOLD_LINK = re.compile(r"https?://([a-z0-9.-]+)/careers(?:/job/|\?(?:.*&)?pid=)\d{11,}", re.I)
NOT_BOARDS = {"embed", "v1", "boards", "js", "jobs", "job_app", "job_board", "wday", "ashby-embed-demo-org"}
OTHER_ATS = re.compile(r"workable\.com|rippling\.com|smartrecruiters\.com|bamboohr\.com|breezy\.hr|jobs\.gem\.com|recruitee\.com|teamtailor\.com|comeet\.com|icims\.com|jobvite\.com|paylocity\.com|personio\.|pinpointhq\.com|dover\.com|workatastartup\.com|ultipro\.com|adp\.com|trinethire\.com", re.I)
CAREERS = re.compile(r"career|\bjobs?\b|join|hiring|open-?(?:roles|positions)|work-(?:with|at)-|opportunit", re.I)
ANCHOR = re.compile(r'<a\b[^>]*?href=["\']?([^"\'\s>]+)[^>]*>(.*?)</a>', re.S | re.I)
FILES = re.compile(r"\.(?:svg|png|ico|css|js|xml|json|woff2?|webp|avif|jpe?g|pdf)(?:\?|$)", re.I)
INDEX_FACETS = re.compile(r'id="startup-jobs-facets"[^>]*>([^<]+)<')
LINK = re.compile(r'href="(https?://[^"]+)"')
A16Z_NAME = re.compile(r"<title>\s*(?:Jobs at )?(.+?)(?: Jobs| Careers)?\s*(?:\||</title>)", re.I)
A16Z_TIME = re.compile(r'<time dateTime="(\d{4}-\d{2}-\d{2})', re.I)
A16Z_OTHER = re.compile(r"gh_jid=|workable\.com|rippling\.com|smartrecruiters\.com|comeet\.com|jobs\.gem\.com", re.I)
GREYLOCK_ROW = re.compile(r'uppercase">([^<]+)</span>|href="(https?://[^"]+)"[^>]*data-external="true"')
NOT_APPLY = re.compile(r"^https?://(?:www\.)?(?:greylock|linkedin|facebook|x|twitter|instagram|youtube)\.com(?:/|$)", re.I)
host_slots = {host: threading.Semaphore(VC_AT_ONCE) for host in VC_HOSTS}


def host_of(url):
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except ValueError:
        return ""


def is_vc(host):
    return any(host == vc or host.endswith("." + vc) for vc in VC_HOSTS)


def fetch_vc(url):
    with host_slots[host_of(url)]:
        time.sleep(VC_DELAY)
        response = requests.get(url, headers=HEADERS, timeout=60)
    response.raise_for_status()
    return response.text


def fetch_site(url):
    if is_vc(host_of(url)):
        return None
    try:
        response = requests.get(url, headers=HEADERS, timeout=SITE_TIMEOUT)
    except (requests.RequestException, ValueError):
        return None
    is_page = "html" in response.headers.get("content-type", "html")
    return response if response.ok and is_page else None


def words(name):
    name = re.sub(r"\(.*?\)|,? (?:inc|corp|corporation|llc)\.?$", "", name, flags=re.I)
    return re.findall(r"[a-z0-9]+", name.replace("'", "").replace("’", "").lower())


def squash(name):
    return "".join(words(name))


def boards_in(text):
    text = html.unescape(text).replace("\\/", "/").replace("\\u002F", "/")
    text = SECOND_WORKDAY.sub(r"\2.\1.myworkdayjobs.com/\3", text)
    found = []
    lowered = text.lower()
    for ats, pattern in BOARD_LINKS:
        if ats not in lowered:
            continue
        skip = NOT_BOARDS - {"jobs"} if ats == "workday" else NOT_BOARDS
        for match in pattern.finditer(text):
            token = "|".join(match.groups())
            if token.split("|")[-1].lower() not in skip and (ats, token) not in found:
                found.append((ats, token))
    return found


def board_from_link(url):
    oracle = ORACLE_LINK.match(url or "")
    if oracle:
        return "oracle", "|".join(oracle.groups())
    eightfold = EIGHTFOLD_LINK.match(url or "")
    if eightfold:
        host = eightfold.group(1).lower()
        name = host.split(".")[0 if host.endswith(".eightfold.ai") else -2]
        return "eightfold", f"{host}|{parse_qs(urlparse(url).query).get('domain', [name + '.com'])[0]}"
    return next(iter(boards_in(url or "")), None)


def get(session, url, params=None):
    time.sleep(JOB_PAGE_DELAY)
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
    return url, [(company, link, posted) for link in links if board_from_link(link) or A16Z_OTHER.search(link)], None


def read_pages(name, pages, read_one):
    print(f"  {name}: reading {len(pages)} companies...", flush=True)
    rows = []
    failed = []
    with ThreadPoolExecutor(4) as pool:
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


JOB_PAGES = {"index ventures": read_index, "greylock": read_greylock, "a16z": read_a16z}


def read_yc(companies):
    return {company["name"].strip(): company["website"] for company in companies
            if company["website"] and squash(company["name"]) and YC_PLACES & set(company["regions"])}


def read_vc(vc):
    start, pattern, pager = VCS[vc]
    if pattern is None:
        return read_yc(json.loads(fetch_vc(start)))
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


def is_own(company, website, token):
    names = [squash(company), squash(host_of(website).rsplit(".", 1)[0])]
    token = squash(token.replace("%20", " "))
    return any(name and (name in token or token in name) for name in names)


def search_website(company, website):
    home = fetch_site(website)
    if not home:
        return "site blocked us or is down", []
    found = boards_in(home.text)
    if any(is_own(company, website, token) for _, token in found):
        return "website", found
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
            found += [board for board in boards if board not in found]
            if any(is_own(company, website, token) for _, token in boards):
                return "website", found
        queue = following
    if found:
        return "someone else's board", found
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
    if ats in LISTED_LATER:
        return {"listings": 0, "name": "" if ats in ("ultipro", "brassring") else token.split("|")[0], "text": "", "last_posted": ""}
    if ats == "greenhouse":
        board = ask(f"https://boards-api.greenhouse.io/v1/boards/{token}")
        jobs = ((ask(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs") or {}).get("jobs") or []) if board else []
        return {"listings": len(jobs), "name": board.get("name") or token, "text": board.get("name") or "",
                "last_posted": max(((job.get("first_published") or "")[:10] for job in jobs), default="")} if jobs else None
    if ats == "ashby":
        jobs = (ask(f"https://api.ashbyhq.com/posting-api/job-board/{token}") or {}).get("jobs") or []
        return {"listings": len(jobs), "name": token, "text": " ".join(job.get("descriptionPlain") or "" for job in jobs[:5]),
                "last_posted": max((job.get("publishedAt") or "")[:10] for job in jobs)} if jobs else None
    if ats == "workable":
        board = ask(f"https://apply.workable.com/api/v1/widget/accounts/{token}") or {}
        jobs = board.get("jobs") or []
        return {"listings": len({job["shortcode"] for job in jobs}), "name": board["name"] or token, "text": board["name"] or "",
                "last_posted": max(job["published_on"] or "" for job in jobs)} if jobs else None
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
        result, links = search_website(name, website) if website else ("no website listed", [])
        links.sort(key=lambda link: not is_own(name, website, link[1]))
        opened = [(ats, token, open_board(ats, token)) for ats, token in links[:3]]
        boards = [found for found in opened if found[2]]
        if links and not boards:
            result = "board has no open jobs"
        if result == "someone else's board" or (not links and not result.startswith("other")):
            guess = guess_board(name)
            result = "name guess" if guess and not boards else result
            boards += guess
    except (requests.RequestException, ValueError) as error:
        return company, website, f"error: {type(error).__name__}", []
    return company, website, result, boards


def display_name(name, ats, token, board):
    ours, theirs = squash(name), squash(token)
    return name if ours in theirs or theirs in ours or squash(board["name"]) in ours else board["name"]
