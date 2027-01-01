import hashlib
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

from fresh_jobs.choose.filters import check_title, classify, load_rules
from fresh_jobs.find.boards import BOARDS, HEADERS, Eightfold, ashby_page, fetch, load_watchlist, workday_api, workday_session
from fresh_jobs.find.lists import (KEEP_DAYS, LISTED, Gone, day_from_age, job_numbers, last_number, link_code, link_id,
                                   read_lists, read_pages, same_job)
from fresh_jobs.find.vc import board_from_link, host_of, squash
from fresh_jobs.store import connect, now
from shared import runs

PRACTICE = "https://raw.githubusercontent.com/zapplyjobs/New-Grad-Software-Engineering-Jobs-2027/HEAD/README.md"
HIDDEN = "https://raw.githubusercontent.com/vanshb03/New-Grad-2027/HEAD/.github/scripts/listings.json"
SHORT_LINKS = "vansh.nyc"
ADDED_WORDS = re.compile(r"^new grad(?: \d{4})?:\s*|\s*\((?:master's|bachelor's|phd)[^)]*\)\s*$", re.I)
LAST_LINK = re.compile(r"\]\((https?://[^)\s]+)\)\s*$")
EIGHTFOLD_JOB = re.compile(r"https?://([a-z0-9.-]+)/careers/job/(\d{6,})", re.I)
WORKERS = 8
CLEAR_TITLE = 4

FOUND = "found"
UNKNOWN = "company unknown"
UNREADABLE = "site can't be read"
OFF = "board known but not in the sync"
FAILED = "board failed in the last sync"
MISSING = "missing from a site we read"
REASONS = (UNKNOWN, UNREADABLE, OFF, FAILED, MISSING)
ON_OUR_LISTS = "already on Simplify or SpeedyApply"
WAITING = "waiting for your next sync"
CLOSED = "taken down"
CANT_TELL = "can't match its link"


def clean_title(title):
    return ADDED_WORDS.sub("", title).strip()


def read_practice():
    jobs = []
    for line in fetch(PRACTICE, 60).text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        link = LAST_LINK.search(cells[-1])
        if len(cells) >= 5 and link:
            jobs.append({"company": cells[0].strip("* "), "title": clean_title(cells[1]), "location": cells[2], "url": link.group(1),
                         "day": day_from_age(cells[3].removeprefix("First seen "))})
    return jobs


def read_hidden():
    return [{"company": job["company_name"], "title": clean_title(job["title"]), "location": "; ".join(job["locations"]), "url": job["url"],
             "day": datetime.fromtimestamp(job["date_posted"], timezone.utc).date().isoformat()}
            for job in fetch(HIDDEN, 60).json() if job["active"] and job.get("is_visible", True)]


def real_link(job):
    if SHORT_LINKS in host_of(job["url"]):
        try:
            job["url"] = requests.get(job["url"], allow_redirects=False, headers=HEADERS, timeout=20).headers.get("location") or job["url"]
        except requests.RequestException:
            pass
    return job


def ask_eightfold(job):
    found = EIGHTFOLD_JOB.match(job["url"])
    if found:
        host, number = found.groups()
        name = host.split(".")[0 if host.endswith(".eightfold.ai") else -2]
        try:
            details = Eightfold(f"{host}|{name}.com").details(f"{host}:{number}")
        except requests.HTTPError as error:
            job["gone"] = error.response.status_code in (404, 410)
            return job
        except Exception:
            return job
        job["number"] = str(details.get("displayJobId") or details.get("display_job_id") or "").lower()
    return job


def split_by_rules(rules, jobs):
    oldest = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).date().isoformat()
    fits, unclear, dropped = [], [], []
    for job in jobs:
        if job["day"] >= oldest:
            check = classify(rules, job)
            job["rule"] = check["reason"]
            (dropped if check["verdict"] == "drop" else fits if check_title(rules, job["title"])[0] == "keep" else unclear).append(job)
    return fits, unclear, dropped


def codes(company, url, *more):
    return {code for code in (link_code(company, url), last_number(company, url)) if code} | job_numbers(company, *more)


def on_lists(db, rows):
    rows = [(company, clean_title(title), url) for company, title, _, url, _ in rows]
    rows += [(row["company"], clean_title(row["title"]), row["url"]) for row in db.execute(
        "SELECT company, title, url FROM jobs WHERE ats = ?", (LISTED,))]
    keys = set()
    for company, title, url in rows:
        keys |= {link_id(url), same_job(company, title)} | codes(company, url)
    return keys


def our_boards(db):
    boards = {(row["ats"].strip().lower(), row["token"].strip().lower()): row["company"] for row in load_watchlist()}
    off = {(row["ats"], row["token"].lower()) for row in db.execute("SELECT ats, token FROM companies WHERE status NOT IN ('watch', 'copy')")}
    return boards, {squash(name): name for name in boards.values()}, off - boards.keys()


def last_syncs(db):
    good, failed = {}, set()
    for row in db.execute("SELECT company, ran_at, MAX(error) AS error FROM runs GROUP BY company, ran_at ORDER BY ran_at"):
        if row["error"]:
            failed.add(row["company"])
        else:
            failed.discard(row["company"])
            good[row["company"]] = row["ran_at"][:10]
    return good, failed


def saved_jobs(db, names):
    by_code, by_title = {}, {}
    for row in db.execute("SELECT rowid, company, title, job_id, url, closed_at FROM jobs WHERE ats != ?", (LISTED,)):
        if row["company"] in names:
            keep = dict.setdefault if row["closed_at"] else dict.__setitem__
            for code in codes(row["company"], row["url"] or "", row["job_id"], row["url"]):
                keep(by_code, code, row["rowid"])
            keep(by_title, same_job(row["company"], row["title"]), row["rowid"])
    return by_code, by_title


def longer_title(by_title, job):
    company, title = same_job(job["ours"] or job["company"], job["title"])
    words = set(title.split())
    if len(words) < CLEAR_TITLE:
        return None
    return next((row for (ours, saved), row in by_title.items() if ours == company and words <= set(saved.split())), None)


def sort_out(db, jobs, our_lists):
    boards, names, off = our_boards(db)
    good, failed = last_syncs(db)
    for job in jobs:
        job["board"] = board_from_link(job["url"])
        job["key"] = job["board"] and (job["board"][0], job["board"][1].lower())
        job["ours"] = boards.get(job["key"]) or names.get(squash(job["company"]))
    by_code, by_title = saved_jobs(db, {job["ours"] for job in jobs})
    for job in jobs:
        ours, readable = job["ours"], bool(job["board"] and job["board"][0] in BOARDS)
        numbers = codes(ours or job["company"], job["url"])
        numbers |= {(squash(ours or job["company"]), job["number"])} if job.get("number") else set()
        job["row"] = next((by_code[code] for code in numbers if code in by_code), None)
        if not job["row"] and job["key"] not in boards:
            job["row"] = by_title.get(same_job(ours or job["company"], job["title"])) or longer_title(by_title, job)
        if {link_id(job["url"]), same_job(job["company"], job["title"])} & our_lists or codes(job["company"], job["url"]) & our_lists:
            job["result"] = ON_OUR_LISTS
        elif job["row"]:
            job["result"] = FOUND
        elif job["key"] in off:
            job["result"] = OFF
        elif ours in failed:
            job["result"] = FAILED
        elif ours:
            comparable = job["key"] in boards or job.get("number")
            job["result"] = WAITING if job["day"] >= good.get(ours, "") else MISSING if comparable else CANT_TELL
        else:
            job["result"] = UNKNOWN if readable else UNREADABLE


def workday_gone(job):
    tenant, server, site = job["board"][1].split("|")
    path = re.sub(r"/apply.*$", "", job["url"].split("?")[0]).split("/job/", 1)
    if len(path) < 2:
        return False
    session = workday_session(f"https://{tenant}.{server}.myworkdayjobs.com", site)
    answer = session.get(f"{workday_api(tenant, server, site)}/job/{path[1]}", timeout=20)
    return answer.status_code in (404, 410) or (answer.status_code == 403 and "S22" in answer.text)


def ashby_gone(job):
    return ashby_page(job["url"].split("?")[0].split("ashbyhq.com/", 1)[1].removesuffix("/application"))[0].get("posting") is None


def check_open(jobs):
    special = {"workday": workday_gone, "ashby": ashby_gone}
    asked = [job for job in jobs if job["board"] and job["board"][0] in special]

    def gone(job):
        try:
            return special[job["board"][0]](job)
        except Exception:
            return False

    with ThreadPoolExecutor(WORKERS) as pool:
        closed = [job for job, answer in zip(asked, pool.map(gone, asked)) if answer]
    closed += [job for job, answer in read_pages([job for job in jobs if job not in asked]) if isinstance(answer, Gone)]
    for job in closed + [job for job in jobs if job.get("gone")]:
        job["result"] = CLOSED


def what_happened(db, rules, job):
    row = db.execute("SELECT * FROM jobs WHERE rowid = ?", (job["row"],)).fetchone()
    check = classify(rules, row)
    if check["verdict"] == "drop" or row["country"] not in (None, "", "US"):
        return "dropped by a rule", check["reason"] or "outside US"
    if check["verdict"] == "flag" and row["ai_verdict"] == "drop":
        return "dropped by the AI", row["ai_reason"]
    if row["desc_verdict"] == "drop":
        return "dropped after reading it", row["desc_reason"]
    return ("kept", "") if row["desc_verdict"] == "keep" else ("not judged yet", "")


def save(db, run_id, name, jobs):
    db.execute("CREATE TABLE IF NOT EXISTS coverage (run_id INTEGER, list TEXT, job TEXT, company TEXT, title TEXT, url TEXT, "
               "posted TEXT, result TEXT, after TEXT, checked_at TEXT)")
    before = {row["job"] for row in db.execute("SELECT job FROM coverage WHERE list = ? AND result != ?", (name, WAITING))}
    for job in jobs:
        job["id"] = hashlib.sha256(link_id(job["url"]).encode()).hexdigest()[:16]
        job["new"] = bool(before) and job["id"] not in before
    db.executemany("INSERT INTO coverage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        (run_id, name, job["id"], *((job["company"], job["title"], job["url"]) if name == "practice" else (None, None, None)),
         job["day"], job["result"], ": ".join(job.get("after") or ()), now()) for job in jobs])
    db.commit()


def count(jobs):
    return sum(job["result"] == FOUND for job in jobs), sum(job["result"] == FOUND or job["result"] in REASONS for job in jobs)


def percent(found, total):
    return f"{found} of {total}" + (f" ({100 * found / total:.0f}%)" if total else "")


def report(name, jobs, unclear, dropped):
    results = Counter(job["result"] for job in jobs)
    found, total = count(jobs)
    runs.note(**{f"{name}_found": found, f"{name}_total": total}, **{f"{name}: {reason}": results[reason] for reason in REASONS if results[reason]})
    print(f"\n{name.upper()} LIST: your search found {percent(found, total)} by itself")
    fresh = [job for job in jobs if job["new"]]
    if count(fresh)[1]:
        runs.note(**{f"{name}_new_found": count(fresh)[0], f"{name}_new_total": count(fresh)[1]})
        print(f"  only jobs added since your last score: {percent(*count(fresh))}")
    for reason in REASONS:
        if results[reason]:
            print(f"  missed, {reason}: {results[reason]}")
    after = Counter(job["after"][0] for job in jobs if job["result"] == FOUND)
    print("  what happened to the ones it found: " + (", ".join(f"{what} {number}" for what, number in after.most_common()) or "none"))
    print("  not counted: " + ", ".join(f"{why} {results[why]}" for why in (ON_OUR_LISTS, WAITING, CLOSED, CANT_TELL))
          + f", title unclear {len(unclear)}, dropped by your rules {len(dropped)}")


def show_practice(jobs, dropped):
    for reason in REASONS:
        group = [job for job in jobs if job["result"] == reason]
        if group:
            print(f"\nMissed, {reason}")
            for job in group:
                print(f"  {job['company']}: {job['title']}\n      {job['url'].split('?utm_')[0]}")
    lost = [job for job in jobs if job["result"] == FOUND and job["after"][0].startswith("dropped")]
    if lost:
        print("\nFound, then dropped")
        for job in lost:
            print(f"  {job['company']}: {job['title']}\n      {job['after'][0]}: {job['after'][1]}")
    if dropped:
        print("\nDropped by your title and place rules. Is a good job in here?")
        for job in dropped:
            print(f"  {job['title']} ({job['location']}): {job['rule']}")


def coverage(run):
    db = connect()
    rules = load_rules()
    print("Reading the two outside lists and your database", flush=True)
    practice, hidden = read_practice(), read_hidden()
    if not practice or not hidden:
        raise RuntimeError("one of the outside lists came back empty, so its layout may have changed")
    practice, *practice_rest = split_by_rules(rules, practice)
    hidden, *hidden_rest = split_by_rules(rules, hidden)
    with ThreadPoolExecutor(WORKERS) as pool:
        hidden = list(pool.map(real_link, hidden))
        practice, hidden = (list(pool.map(ask_eightfold, jobs)) for jobs in (practice, hidden))
    lists, unread = read_lists()
    if unread:
        raise RuntimeError(f"Couldn't read {', '.join(unread)}, so the score would be wrong. Try again in a minute")
    seen = {link_id(job["url"]) for job in practice}
    hidden = [job for job in hidden if link_id(job["url"]) not in seen]
    jobs = practice + hidden
    sort_out(db, jobs, on_lists(db, [row for rows in lists.values() for row in rows]))
    missed = [job for job in jobs if job["result"] in REASONS]
    print(f"Checking if the {len(missed)} missed jobs are still open", flush=True)
    check_open(missed)
    for job in jobs:
        if job["result"] == FOUND:
            job["after"] = what_happened(db, rules, job)
    for name, group, rest in (("practice", practice, practice_rest), ("hidden", hidden, hidden_rest)):
        save(db, run.id, name, group)
        report(name, group, *rest)
    show_practice(practice, practice_rest[1])
    db.close()


if __name__ == "__main__":
    with runs.run("job engine", "coverage", sys.argv[1:]) as current:
        coverage(current)