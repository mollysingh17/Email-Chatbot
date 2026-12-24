import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from anthropic import beta_tool

from fresh_jobs.choose.filters import classify, load_rules
from fresh_jobs.choose.picks import final_picks, first_syncs, job_date, since_cutoff, too_old
from fresh_jobs.choose.sorter import flagged_jobs, group_by_title
from fresh_jobs.find.boards import load_watchlist
from fresh_jobs.show.listing import where
from fresh_jobs.show.web import load_jobs, make_tables, merge_with_marks
from fresh_jobs.store import connect

SORT_PRICE = 0.00002
JUDGE_PRICE = 0.0003
MAX_BOARDS = 15
MAX_JOBS = 30
STATUS = {"watch": "in the sync", "no fit": "not synced, had no fitting jobs when checked", "empty": "not synced, had no jobs when checked",
          "broken": "not synced, the board didn't open", "copy": "not synced, a copy of another board",
          "new": "found but not checked yet", "ok": "checked but not added yet"}


def squash(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def count_waiting(db):
    picks, sort = final_picks(db)
    cutoff = since_cutoff()
    recent = [job for job in picks if job["date_key"] and job["date_key"] >= cutoff]
    describe = sum(1 for job in recent if not job["description"])
    judge = sum(1 for job in recent if job["description"] and not job["desc_verdict"])
    return sort, describe, judge


def job_state(job, rules, first_sync):
    if job["closed_at"]:
        return f"closed {job['closed_at'][:10]}"
    check = classify(rules, job)
    if check["verdict"] == "drop":
        return f"dropped by the title and place rules: {check['reason']}"
    if job["country"] not in (None, "", "US"):
        return "dropped, outside the US"
    if check["verdict"] == "flag" and job["ai_verdict"] == "drop":
        return "dropped by sort"
    if job["desc_verdict"] == "keep":
        return "kept"
    if job["desc_verdict"] == "drop":
        return f"dropped by judge: {job['desc_reason']}"
    job["date_key"], _ = job_date(job, first_sync)
    if not job["date_key"] or too_old(job, since_cutoff()):
        return "passed the rules, but older than 7 days or undated, so not read"
    if check["verdict"] == "flag" and job["ai_verdict"] is None:
        return "waiting for sort"
    return "waiting for judge" if job["description"] else "waiting for describe"


@beta_tool
def overview() -> str:
    """Shows when the last sync ran and what it found."""
    db = connect()
    last = db.execute("SELECT ran_at, COUNT(*) AS boards, SUM(error IS NOT NULL) AS errors, SUM(found) AS found, SUM(new) AS new, "
                      "SUM(closed) AS closed FROM runs WHERE ran_at = (SELECT MAX(ran_at) FROM runs)").fetchone()
    if not last["ran_at"]:
        return "No sync has run yet."
    ran_at = datetime.fromisoformat(last["ran_at"])
    hours = (datetime.now(timezone.utc) - ran_at).total_seconds() / 3600
    return "\n".join([
        f"Last sync started {ran_at.astimezone():%A %B %d, %I:%M %p} ({hours:.0f} hours ago)",
        f"It read {last['boards']} of {len(load_watchlist())} boards, {last['errors']} failed",
        f"{last['found'] or 0} open jobs, {last['new'] or 0} new, {last['closed'] or 0} closed",
    ])


@beta_tool
def waiting_jobs() -> str:
    """Counts the jobs from the last 7 days that still wait for sort, describe or judge. Slow, so only use it when asked what is left to run."""
    sort, describe, judge = count_waiting(connect())
    return f"{sort} jobs wait for sort, {describe} for describe, {judge} for judge"


@beta_tool
def find_company(name: str) -> str:
    """Looks up a company's job boards: which ones are known, whether they are in the sync, and how many jobs they have.

    Args:
        name: The company name or part of it.
    """
    wanted = squash(name)
    if not wanted:
        return "Give a company name."
    db = connect()
    has_companies = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'companies'").fetchone()
    boards = {(row["ats"], row["token"].lower()): (row["company"], "in the sync") for row in load_watchlist()}
    for row in db.execute("SELECT ats, token, company, status FROM companies").fetchall() if has_companies else []:
        boards.setdefault((row["ats"], row["token"].lower()), (row["company"], STATUS.get(row["status"], row["status"])))
    found = [(company, ats, token, status) for (ats, token), (company, status) in boards.items()
             if wanted in squash(company) or wanted in squash(token)]
    if not found:
        return f"No board for {name} is known."
    found.sort(key=lambda board: (squash(board[0]) != wanted, board[3] != "in the sync", board[0].lower()))
    lines = [f"{len(found)} boards match" + (f", showing {MAX_BOARDS}" if len(found) > MAX_BOARDS else "")]
    for company, ats, token, status in found[:MAX_BOARDS]:
        jobs = db.execute("SELECT COUNT(*) AS open, COALESCE(SUM(desc_verdict = 'keep'), 0) AS kept FROM jobs "
                          "WHERE company = ? AND closed_at IS NULL", (company,)).fetchone()
        run = db.execute("SELECT ran_at, error FROM runs WHERE company = ? ORDER BY id DESC LIMIT 1", (company,)).fetchone()
        synced = "never synced" if not run else f"last synced {run['ran_at'][:10]}" + (f", failed: {run['error']}" if run["error"] else "")
        lines.append(f"{company} ({ats}: {token}): {status}, {jobs['open']} open jobs saved, {jobs['kept']} kept, {synced}")
    return "\n".join(lines)


@beta_tool
def find_jobs(company: str = "", title: str = "", include_closed: bool = False) -> str:
    """Searches every saved job, including dropped ones, and says what happened to each and why. Use it for questions like why a job isn't on the page.

    Args:
        company: Company name or part of it. Empty for all companies.
        title: Words that must all be in the job title. Empty for all titles.
        include_closed: Also show jobs that were taken down.
    """
    words = title.split()
    if not company.strip() and not words:
        return "Give a company or title words."
    tests = ["title LIKE ?"] * len(words) + ([] if include_closed else ["closed_at IS NULL"])
    values = [f"%{word}%" for word in words]
    db = connect()
    if company.strip():
        names = [row[0] for row in db.execute("SELECT DISTINCT company FROM jobs") if squash(company) in squash(row[0])]
        if not names:
            return f"No saved jobs from {company}."
        tests.append(f"company IN ({','.join('?' * len(names))})")
        values += names
    where_sql = " AND ".join(tests)
    total = db.execute(f"SELECT COUNT(*) FROM jobs WHERE {where_sql}", values).fetchone()[0]
    rows = db.execute(f"SELECT * FROM jobs WHERE {where_sql} ORDER BY desc_verdict = 'keep' DESC, desc_verdict IS NOT NULL DESC, "
                      f"COALESCE(published, first_seen) DESC LIMIT {MAX_JOBS}", values).fetchall()
    rules, first_sync = load_rules(), first_syncs(db)
    lines = [f"{total} jobs match" + (f", showing {MAX_JOBS}" if total > MAX_JOBS else "")]
    for job in map(dict, rows):
        state = job_state(job, rules, first_sync)
        posted = (job["published"] or "")[:10] or job["posted_note"] or f"seen {job['first_seen'][:10]}"
        lines.append(f"{posted} | {job['company']} | {job['title']} | {(job['location'] or 'no place')[:80]} | {state} | {job['url']}")
    return "\n".join(lines)


@beta_tool
def my_jobs(group: Literal["new", "saved", "applied", "not interested"] = "new", days: int = 7, search: str = "") -> str:
    """Lists the jobs on the user's jobs page, the ones that passed every step.

    Args:
        group: Which tab of the page to read. New means not saved, applied or turned down yet.
        days: For new jobs, how many days back they were posted, 1 to 30.
        search: Only jobs with this text in the company, title, place or area, such as NYC.
    """
    make_tables()
    db = connect()
    mark = {"new": "", "not interested": "no"}.get(group, group)
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    lines = []
    for job in sorted(merge_with_marks(*load_jobs(db)), key=lambda job: job["date_key"], reverse=True):
        if (job["marked"]["mark"] if job["marked"] else "") != mark or (not mark and job["date_key"] < cutoff):
            continue
        line = f"{job['date_key']} | {job['company']} | {job['title']} | {where(job)} | {job['check']['area']} | {job['url']}"
        if search.lower() in line.lower():
            lines.append(line)
    return "\n".join([f"{len(lines)} jobs" + (f", showing {MAX_JOBS}" if len(lines) > MAX_JOBS else "")] + lines[:MAX_JOBS])


@beta_tool
def run_step(step: Literal["discover", "sync", "sort", "describe", "judge"]) -> str:
    """Runs one step of the job search and waits for it to finish.

    Args:
        step: discover finds new companies. sync reads every board for new jobs. sort lets AI pick through unclear titles. describe downloads the descriptions. judge lets AI read them and keep the ones that fit.
    """
    run = subprocess.Popen([sys.executable, "-u", "-m", "fresh_jobs", step], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    lines = []
    try:
        for line in run.stdout:
            print(f"    {line}", end="", flush=True)
            lines.append(line.rstrip())
        ended = "finished" if run.wait() == 0 else "FAILED"
    except KeyboardInterrupt:
        run.kill()
        run.wait()
        ended = "was stopped by the user before it finished"
    return "\n".join([f"{step} {ended}. The end of what it printed:"] + lines[-25:])


def approve_step(step):
    if step == "sync":
        return "Run sync? It reads every board, takes over an hour and is free."
    if step == "discover":
        return "Run discover? It takes about 10 minutes and is free."
    if step == "sort":
        count = len(group_by_title(flagged_jobs(connect())))
        return f"Run sort? {count} titles, about ${count * SORT_PRICE:.2f}." if count else None
    if step == "judge":
        _, _, count = count_waiting(connect())
        return f"Run judge? Up to {count} jobs, about ${count * JUDGE_PRICE:.2f}." if count else None
    return None


TOOLS = [overview, waiting_jobs, find_company, find_jobs, my_jobs, run_step]
APPROVALS = {"run_step": approve_step}
