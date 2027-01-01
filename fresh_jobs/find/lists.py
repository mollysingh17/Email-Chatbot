import html
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse

import requests

from fresh_jobs.find.boards import SIMPLIFY_JOBS, fetch
from fresh_jobs.find.vc import board_from_link, squash
from fresh_jobs.store import unescape
from shared import runs

LISTED = "listed"
NOT_CHECKED = "not checked, its page can't be read"
NOTE = "Not checked: we couldn't read this job's page, so only its title and place passed your rules. Open the job to read it."
SPEEDYAPPLY = {
    "speedyapply software": "https://raw.githubusercontent.com/speedyapply/2027-SWE-College-Jobs/HEAD/NEW_GRAD_USA.md",
    "speedyapply ai": "https://raw.githubusercontent.com/speedyapply/2027-AI-College-Jobs/HEAD/NEW_GRAD_USA.md",
}
KEEP_DAYS = 30
PAGE_WORKERS = 12
MIN_WORDS = 120
SHORT_PAGE = 400
MIN_TEXT = 400
LINK = re.compile(r'href="([^"]+)"')
TAG = re.compile(r"<[^>]+>")
AGE = re.compile(r"(\d+)\s*(h|d|w|mo)")
MORE_PLACES = re.compile(r"\s*\+\d+$")
TRACKING = re.compile(r"utm_|^(ats|ref|src|source|gh_src|lever-source.*|mode|iis|iisn|lang|mobile|needsredirect|icims)$", re.I)
DOVER = re.compile(r"dover\.(?:io|com)/.*?([0-9a-f]{8}-[0-9a-f-]{27})", re.I)
JOB_NUMBER = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]{22}|(?<![0-9a-f-])\d{5,}(?![0-9a-f-])", re.I)
SMARTRECRUITERS = re.compile(r"smartrecruiters\.com/([^/?#]+)/(\d+)", re.I)
HIDDEN = re.compile(r"<(script|style|noscript|svg|header|footer|nav)\b.*?</\1>", re.S | re.I)
ANSWER = re.compile(r'"QuestionName":"((?:[^"\\]|\\.)*)","AnswerValue":"((?:[^"\\]|\\.)*)"')
TEXT_FIELD = re.compile(r'"(content|[A-Za-z_]*[dD]escription[A-Za-z_]*)"\s*:\s*("(?:[^"\\]|\\.)*")')
JOB_WORDS = re.compile(r"responsibilit|qualification|requirements|experience|what you.ll", re.I)
GONE = re.compile(r"no longer (?:available|accepting|open|active|posted)|(?:position|job|posting) (?:has been|is|was) (?:filled|closed|removed)|job not found", re.I)


class Gone(Exception):
    pass


def read_simplify():
    rows = []
    for job in fetch(SIMPLIFY_JOBS, 60).json():
        if job.get("active") and job.get("is_visible", True) and job.get("url") and job.get("date_posted"):
            day = datetime.fromtimestamp(job["date_posted"], timezone.utc).date().isoformat()
            rows.append((job["company_name"], job["title"], "; ".join(job.get("locations") or []), job["url"], day))
    return rows


def day_from_age(text):
    found = AGE.fullmatch(text.strip())
    if not found:
        return ""
    amount, unit = int(found.group(1)), found.group(2)
    days = {"h": 0, "d": amount, "w": amount * 7, "mo": amount * 30}[unit]
    return (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()


def read_speedyapply(name):
    rows = []
    for line in fetch(SPEEDYAPPLY[name], 60).text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        links = LINK.findall(cells[-2]) if len(cells) >= 5 else []
        if links:
            company, title, place = (html.unescape(TAG.sub("", cell)).strip() for cell in cells[:3])
            rows.append((company, title, MORE_PLACES.sub("", place), html.unescape(links[-1]), day_from_age(cells[-1])))
    return rows


def link_id(url):
    parts = urlparse(url)
    query = urlencode(sorted((key.lower(), value) for key, value in parse_qsl(parts.query) if not TRACKING.search(key)))
    path = re.sub(r"/(apply|application)/?$", "", parts.path.rstrip("/"))
    return f"{parts.netloc.lower()}{path}" + (f"?{query}" if query else "")


def same_job(company, title):
    return squash(company), re.sub(r"[^a-z0-9+#]+", " ", unescape(title).lower()).strip()


def job_numbers(company, *texts):
    return {(squash(company), number.lower()) for text in texts for number in JOB_NUMBER.findall(text or "")}


def link_code(company, url):
    parts = urlparse(url or "")
    path = re.sub(r"/(apply|application)/?$", "", parts.path.rstrip("/"))
    code = path.rsplit("/", 1)[-1].lower()
    if "myworkday" in parts.netloc:
        code = re.sub(r"-\d{1,2}$", "", code.rsplit("_", 1)[-1])
    return (squash(company), code) if re.search(r"\d", code) or "jobvite.com" in parts.netloc else None


def last_number(company, url):
    numbers = JOB_NUMBER.findall(url)
    return (squash(company), numbers[-1].lower()) if numbers else None


def read_lists():
    readers = {"simplify new grad": (read_simplify,)} | {name: (read_speedyapply, name) for name in SPEEDYAPPLY}
    found, failed = {}, []
    with ThreadPoolExecutor(len(readers)) as pool:
        futures = {name: pool.submit(*reader) for name, reader in readers.items()}
        for name, future in futures.items():
            try:
                found[name] = future.result()
            except Exception as error:
                failed.append(f"{name}: {type(error).__name__}")
                continue
            if not found[name]:
                failed.append(f"{name}: no jobs found in it")
    return found, failed


def saved_jobs(db, companies):
    names = {row["company"]: squash(row["company"]) for row in db.execute("SELECT DISTINCT company FROM jobs WHERE ats != ?", (LISTED,))}
    wanted = {name for name, key in names.items() if key in companies}
    titles, numbers = set(), set()
    for row in db.execute("SELECT company, title, job_id, url FROM jobs WHERE closed_at IS NULL AND ats != ?", (LISTED,)):
        if row["company"] in wanted:
            titles.add(same_job(row["company"], row["title"]))
            numbers |= job_numbers(row["company"], row["job_id"], row["url"]) | {link_code(row["company"], row["url"])}
    return titles, numbers - {None}


def save_listed(db, boards_read, seen_at):
    found, failed = read_lists()
    oldest = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).date().isoformat()
    rows = [row for name in found for row in found[name] if row[4] >= oldest]
    our_titles, our_numbers = saved_jobs(db, {squash(row[0]) for row in rows})
    jobs, already, off_site = {}, 0, 0
    names, used = set(), set()
    for company, title, place, url, day in rows:
        board = board_from_link(url)
        name, number = same_job(company, title), last_number(company, url)
        if name in our_titles or number in our_numbers or link_code(company, url) in our_numbers:
            already += 1
        elif link_id(url) not in jobs and (*name, place) not in names and (not number or number not in used):
            jobs[link_id(url)] = (company, title, place, url, day)
            names.add((*name, place))
            used.add(number)
            off_site += bool(board and (board[0], board[1].lower()) in boards_read)
    before = {row["job_id"] for row in db.execute("SELECT job_id FROM jobs WHERE ats = ?", (LISTED,))}
    db.executemany(
        """INSERT INTO jobs (ats, job_id, company, title, location, url, published, first_published, first_seen, last_seen)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (ats, job_id) DO UPDATE SET title = excluded.title,
           location = excluded.location, url = excluded.url, last_seen = excluded.last_seen, closed_at = NULL""",
        [(LISTED, key, company, unescape(title), unescape(place), url, day, day, seen_at, seen_at)
         for key, (company, title, place, url, day) in jobs.items()])
    closed = 0 if failed else db.execute("UPDATE jobs SET closed_at = ? WHERE ats = ? AND closed_at IS NULL AND last_seen < ?",
                                         (seen_at, LISTED, seen_at)).rowcount
    db.commit()
    new = len(jobs.keys() - before)
    runs.note(listed_jobs=len(jobs), listed_new=new, listed_already_ours=already, listed_off_site=off_site, listed_closed=closed)
    for problem in failed:
        print(f"  Couldn't read {problem}")
    print(f"Job lists: {len(jobs)} jobs saved that we didn't get from the company's own site, {new} new, {closed} closed "
          f"({already} we already had, {off_site} are missing from a site we do read)", flush=True)


def list_boards(name):
    return [(company, url, day) for company, _, _, url, day in read_speedyapply(name)]


def posting_text(page):
    for block in re.findall(r"<\s*script[^>]*ld\+json[^>]*>(.*?)<\s*/\s*script\s*>", page, re.S | re.I):
        try:
            data = json.loads(block.strip(), strict=False)
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict) and item.get("@type") == "JobPosting" and item.get("description"):
                return str(item["description"])
    return ""


def field_text(page):
    texts = []
    for _, value in TEXT_FIELD.findall(page):
        try:
            texts.append(json.loads(value))
        except ValueError:
            continue
    return max(texts, key=len, default="")


def brassring_text(page):
    parts = []
    for name, value in ANSWER.findall(html.unescape(page)):
        try:
            name, value = json.loads(f'"{name}"'), json.loads(f'"{value}"')
        except ValueError:
            continue
        if len(value) >= 80 and not name.lower().startswith("eeo"):
            parts.append(f"<p>{name}</p>{value}")
    return "".join(parts)


def words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def visible_text(page, title):
    body = HIDDEN.sub(" ", page)
    plain = words(html.unescape(TAG.sub(" ", body)))
    named = words(unescape(title))
    found = sum(word in plain for word in named)
    return body if len(plain) >= MIN_WORDS and found >= 0.6 * len(named) and JOB_WORDS.search(body) else ""


def read_page(job):
    url = job["url"]
    smart, dover = SMARTRECRUITERS.search(url), DOVER.search(url)
    if smart:
        data = fetch(f"https://api.smartrecruiters.com/v1/companies/{smart.group(1)}/postings/{smart.group(2)}").json()
        parts = data["jobAd"]["sections"]
        return "".join(f"<p>{part.get('title') or ''}</p>{part.get('text') or ''}" for part in parts.values() if part.get("text"))
    if dover:
        data = fetch(f"https://app.dover.com/api/v1/inbound/application-portal-job/{dover.group(1)}").json()
        if not data.get("active", True):
            raise Gone("taken down")
        return data.get("user_provided_description") or ""
    response = fetch(url)
    if "charset" not in response.headers.get("Content-Type", "").lower():
        response.encoding = "utf-8"
    page = response.text
    found = [brassring_text(page)] if "brassring.com" in url or "/TGnewUI/" in url else [posting_text(page), field_text(page)]
    for text in found:
        if len(TAG.sub(" ", html.unescape(text))) >= MIN_TEXT:
            return text
    if "/TGnewUI/" in url:
        return ""
    text = visible_text(page, job["title"])
    plain = " ".join(TAG.sub(" ", HIDDEN.sub(" ", page)).split())
    if not text and len(plain.split()) < SHORT_PAGE and GONE.search(plain):
        raise Gone("taken down")
    return text


def read_site(jobs):
    answers, refused = [], None
    for job in jobs:
        if refused:
            answers.append((job, refused))
            continue
        try:
            answers.append((job, read_page(job) or ValueError("no description on the page")))
        except requests.HTTPError as error:
            code = error.response.status_code
            answers.append((job, Gone("taken down") if code in (404, 410) else error))
            refused = error if code in (401, 403, 429) else None
        except Exception as error:
            answers.append((job, error))
            refused = error if isinstance(error, requests.ConnectionError) else None
    return answers


def read_pages(jobs):
    sites = defaultdict(list)
    for job in jobs:
        sites[".".join(urlparse(job["url"]).netloc.lower().split(".")[-2:])].append(job)
    with ThreadPoolExecutor(PAGE_WORKERS) as pool:
        for answers in pool.map(read_site, sites.values()):
            yield from answers
