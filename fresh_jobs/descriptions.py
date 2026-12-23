import html
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

from fresh_jobs.boards import WORKDAY_DELAY, get, load_watchlist, workday_request, workday_session
from fresh_jobs.picks import final_picks
from fresh_jobs.store import connect, save_description

MAX_CHARS = 8000
DESCRIBE_WORKERS = 6
TAG = re.compile(r"<[^>]+>")
BREAK = re.compile(r"<\s*(br|/p|/li|/h[1-6]|/div|/ul)\s*/?>", re.I)
BULLET = re.compile(r"<\s*li[^>]*>", re.I)
SPACES = re.compile(r"[ \t\u00a0]+")
BLANKS = re.compile(r"\n{3,}")


def to_text(markup):
    text = html.unescape(markup or "")
    text = BULLET.sub("\n- ", text)
    text = BREAK.sub("\n", text)
    text = html.unescape(TAG.sub(" ", text))
    lines = [SPACES.sub(" ", line).strip() for line in text.splitlines()]
    return BLANKS.sub("\n\n", "\n".join(lines)).strip()[:MAX_CHARS]


def greenhouse_text(token, job_id):
    data = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job_id}")
    return to_text(data.get("content"))


def lever_text(token, job_id):
    job = get(f"https://api.lever.co/v0/postings/{token}/{job_id}?mode=json")
    parts = [job.get("descriptionPlain") or ""]
    for block in job.get("lists") or []:
        parts.append(block.get("text") or "")
        parts.append(to_text(block.get("content")))
    parts.append(job.get("additionalPlain") or "")
    return "\n\n".join(p.strip() for p in parts if p and p.strip())[:MAX_CHARS]


def ashby_texts(token):
    data = get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
    return {
        job["id"]: (job.get("descriptionPlain") or to_text(job.get("descriptionHtml")))[:MAX_CHARS]
        for job in data.get("jobs", [])
    }


def workday_texts(token, job_ids):
    tenant, server, site = [part.strip() for part in token.split("|")]
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    api = f"{host}/wday/cxs/{tenant}/{site}"
    session = workday_session(host, site)
    for job_id in job_ids:
        time.sleep(WORKDAY_DELAY)
        try:
            info = workday_request(session, "GET", api + job_id.split(":", 1)[1]).get("jobPostingInfo") or {}
            yield job_id, to_text(info.get("jobDescription"))
        except Exception as e:
            yield job_id, e


def why(error):
    code = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    return f"HTTP {code}" if code else str(error) if isinstance(error, ValueError) else type(error).__name__


def company_texts(ats, token, job_ids):
    if ats == "workday":
        yield from workday_texts(token, job_ids)
        return
    if ats == "ashby":
        texts = ashby_texts(token)
        for job_id in job_ids:
            yield job_id, texts.get(job_id) or ValueError("not on the board anymore")
        return
    fetch = {"greenhouse": greenhouse_text, "lever": lever_text}.get(ats)
    for job_id in job_ids:
        if fetch is None:
            yield job_id, ValueError(f"no description fetcher for {ats} yet")
            continue
        try:
            yield job_id, fetch(token, job_id)
        except Exception as e:
            yield job_id, e


def fetch_texts(ats, token, job_ids):
    try:
        return list(company_texts(ats, token, job_ids)), None
    except Exception as e:
        return [], type(e).__name__


def describe():
    db = connect()
    picks, waiting = final_picks(db)
    todo = [j for j in picks if j["date_key"] and not j["description"]]
    if waiting:
        print(f"{waiting} flagged jobs still need the AI, run sort first to include them")
    if not todo:
        print("No new picks need a description")
        return
    boards = defaultdict(list)
    for row in load_watchlist():
        boards[row["company"]].append((row["ats"].strip().lower(), row["token"].strip()))
    choices = {}
    for job in todo:
        options = [b for b in boards[job["company"]] if b[0] == job["ats"].strip().lower()]
        if job["ats"].strip().lower() == "workday":
            tenant = job["job_id"].split(":", 1)[0].lower()
            options = [b for b in options if b[1].split("|")[0].strip().lower() == tenant] or options
        choices[job["job_id"]] = options
    print(f"Getting descriptions for {len(todo)} jobs at {len({j['company'] for j in todo})} companies", flush=True)
    saved = 0
    reasons = {}
    left = todo
    given_up = []
    for attempt in range(max((len(c) for c in choices.values()), default=1)):
        by_board = defaultdict(list)
        for job in left:
            if attempt < len(choices[job["job_id"]]):
                by_board[choices[job["job_id"]][attempt]].append(job)
            else:
                given_up.append(job)
        left = []
        if not by_board:
            break
        if attempt:
            print(f"Trying {sum(len(j) for j in by_board.values())} failed jobs on the same company's other boards", flush=True)
        failed_now = []
        with ThreadPoolExecutor(DESCRIBE_WORKERS) as pool:
            futures = {pool.submit(fetch_texts, ats, token, [job["job_id"] for job in jobs]): jobs
                       for (ats, token), jobs in by_board.items()}
            for future in as_completed(futures):
                jobs = futures[future]
                results, error = future.result()
                lookup = {job["job_id"]: job for job in jobs}
                got = set()
                for job_id, text in results:
                    if isinstance(text, Exception):
                        reasons[job_id] = why(text)
                        continue
                    if not text:
                        reasons[job_id] = "empty description"
                        continue
                    save_description(db, lookup[job_id], text)
                    got.add(job_id)
                if error:
                    reasons.update({job["job_id"]: f"board error {error}" for job in jobs})
                db.commit()
                missed = [job for job in jobs if job["job_id"] not in got]
                failed_now.extend(missed)
                saved += len(got)
                note = f" (ERROR {error})" if error else ""
                print(f"  {jobs[0]['company']}: {len(got)} saved" + (f", {len(missed)} failed" if missed else "") + note, flush=True)
        left = failed_now
    left = given_up + left
    print(f"Done: {saved} saved" + (f", {len(left)} failed (the next run tries them again)" if left else ""))
    counts = Counter(reasons.get(job["job_id"], "not returned") for job in left)
    if counts:
        print("Why they failed: " + ", ".join(f"{k} {v}" for k, v in counts.most_common()))