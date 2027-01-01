import random
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import requests
from curl_cffi import requests as browser_requests

from fresh_jobs.find import vc
from fresh_jobs.find.archive import ARCHIVE, SlowDown, company_name, crawls_to_read, plain_name, read_crawl
from fresh_jobs.find.boards import BOARDS, EIGHTFOLD_PAGE, LISTS, WORKDAY_PAGE, Eightfold, fetch, load_watchlist, workday_api, workday_request, workday_session
from fresh_jobs.find.lists import SPEEDYAPPLY, list_boards
from fresh_jobs.choose.filters import check_location, check_title, load_rules
from fresh_jobs.store import SETTINGS, connect, now
from fresh_jobs.find.vc import board_from_link, squash
from shared import runs

SIMPLIFY = {
    "simplify new grad": "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "simplify internships": "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json",
}
MY_LIST = SETTINGS / "my_companies.txt"
WEBSITE = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?$", re.I)
LOOKUP_WORKERS = 32
CHECK_WORKERS = 24
COPY_WORKERS = 12
OPEN_WORKERS = 8
SAVE_EVERY = 100
READABLE_NOW = "'other: workable.com', 'other: rippling.com', 'other: bamboohr.com', 'other: breezy.hr', 'other: adp.com', 'other: paylocity.com', 'other: jobs.gem.com', 'other: jobvite.com', 'other: smartrecruiters.com', 'other: ultipro.com'"
EIGHTFOLD_CHECK_JOBS = 100
WORKDAY_SEARCHES = ["", "software", "engineer", "developer", "data", "firmware"]
US_PLACE = re.compile(r"(United States( of America)?|USA|US)", re.I)
TECH_TITLE = re.compile(r"\b(engineer|engineering|developer|software|firmware|embedded|programmer|scientist|SWE|SDE)\b", re.I)
ROLE_FLAGS = ("level", "early career", "internship, maybe")
SAME_PLACE = 0.8
ENOUGH_JOBS = 5
GONE = ("nothing at this address anymore", "closed or made private by the company")
RECHECK_DAYS = 30
ARCHIVE_WAIT = 300
WAS = re.compile(r"\(was ([^)]+)\)$")


def make_tables(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS companies (
            ats TEXT,
            token TEXT,
            company TEXT,
            sources TEXT,
            listings INTEGER,
            last_posted TEXT,
            first_found TEXT,
            status TEXT,
            PRIMARY KEY (ats, token)
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(companies)")}
    for column in ("open_jobs", "fit_jobs", "checked_at", "error"):
        if column not in columns:
            db.execute(f"ALTER TABLE companies ADD COLUMN {column} TEXT")
    db.execute("CREATE TABLE IF NOT EXISTS vc_companies (key TEXT PRIMARY KEY, name TEXT, vcs TEXT, website TEXT, "
               "result TEXT, boards TEXT, checked_at TEXT)")
    db.commit()


def pinned_boards():
    return {(row["ats"].strip().lower(), row["token"].strip().lower()) for row in load_watchlist(discovered=False)}


def add_board(boards, ats, token, company, source, listings=1, last_posted=""):
    board = boards.setdefault((ats, token.lower()), {"ats": ats, "token": token, "company": (company or token).strip(),
                                                     "sources": [], "listings": 0, "last_posted": ""})
    if source not in board["sources"]:
        board["sources"].append(source)
    board["listings"] += listings
    board["last_posted"] = max(board["last_posted"], last_posted)


def save_boards(db, boards):
    pinned = pinned_boards()
    saved = {(row["ats"], row["token"].lower()): row for row in db.execute("SELECT * FROM companies")}
    added = 0
    for key, board in boards.items():
        if key in pinned:
            continue
        row = saved.get(key)
        if row:
            names = [name for name in (row["sources"] or "").split(", ") if name]
            names += [name for name in board["sources"] if name not in names]
            db.execute("UPDATE companies SET sources = ?, listings = ?, last_posted = ? WHERE ats = ? AND token = ?",
                       (", ".join(names), max(int(row["listings"] or 0), board["listings"]),
                        max(row["last_posted"] or "", board["last_posted"]), row["ats"], row["token"]))
            continue
        db.execute("INSERT INTO companies (ats, token, company, sources, listings, last_posted, first_found, status) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, 'new')",
                   (board["ats"], board["token"], board["company"], ", ".join(board["sources"]), board["listings"],
                    board["last_posted"], now()))
        added += 1
    db.commit()
    runs.count(new_boards=added)
    return added


def read_simplify(name):
    response = requests.get(SIMPLIFY[name], timeout=60)
    response.raise_for_status()
    rows = []
    for listing in response.json():
        posted = listing.get("date_posted")
        day = datetime.fromtimestamp(posted, timezone.utc).date().isoformat() if posted else ""
        rows.append((listing.get("company_name"), listing.get("url"), day))
    return rows


def open_link(link):
    try:
        found = vc.boards_in(fetch(link).text)
    except requests.RequestException:
        return None
    return next((token for ats, token in found if ats == "paylocity"), "")


def open_links(db, links):
    db.execute("CREATE TABLE IF NOT EXISTS opened_links (link TEXT PRIMARY KEY, token TEXT)")
    known = {row["link"]: row["token"] for row in db.execute("SELECT link, token FROM opened_links")}
    todo = [link for link in dict.fromkeys(links) if vc.PAYLOCITY_JOB.search(link or "") and link not in known]
    with ThreadPoolExecutor(OPEN_WORKERS) as pool:
        opened = {link: token for link, token in zip(todo, pool.map(open_link, todo)) if token is not None}
    db.executemany("INSERT INTO opened_links VALUES (?, ?)", opened.items())
    db.commit()
    return {link: ("paylocity", token) for link, token in (known | opened).items() if token}


def find_from_links(db):
    readers = {name: (read_simplify, name) for name in SIMPLIFY}
    readers |= {name: (list_boards, name) for name in SPEEDYAPPLY}
    readers |= {name: (reader,) for name, reader in vc.JOB_PAGES.items()}
    with ThreadPoolExecutor(len(readers)) as pool:
        futures = {pool.submit(*reader): name for name, reader in readers.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                rows = future.result()
            except Exception as error:
                print(f"  {name}: ERROR {type(error).__name__} {str(error)[:120]}", flush=True)
                continue
            boards, opened = {}, open_links(db, [link for _, link, _ in rows])
            for company, link, posted in dict.fromkeys(rows):
                found = board_from_link(link) or opened.get(link)
                if found:
                    add_board(boards, *found, company, name, last_posted=posted)
            print(f"  {name}: {len(boards)} boards, {save_boards(db, boards)} new", flush=True)


def read_my_list():
    companies = {}
    lines = MY_LIST.read_text(encoding="utf-8-sig").splitlines() if MY_LIST.exists() else []
    for line in lines:
        name, _, website = (part.strip() for part in line.rpartition(","))
        if not name or not WEBSITE.match(website):
            name, website = line.strip(), ""
        if website and not website.startswith("http"):
            website = "https://" + website
        if squash(name):
            companies[name] = website
    return companies


def list_companies():
    companies = {}
    readers = {name: (vc.read_vc, name) for name in vc.VCS} | {"my list": (read_my_list,)}
    with ThreadPoolExecutor(len(readers)) as pool:
        futures = {pool.submit(*reader): name for name, reader in readers.items()}
        for future in as_completed(futures):
            source = futures[future]
            try:
                found = future.result()
            except Exception as error:
                print(f"  {source}: ERROR {type(error).__name__} {str(error)[:120]}", flush=True)
                continue
            if found:
                print(f"  {source}: {len(found)} companies", flush=True)
            for name, url in found.items():
                company = companies.setdefault(squash(name), {"name": name, "url": url, "vcs": []})
                if vc.host_of(company["url"]) in vc.VC_HOSTS | {""} and url and vc.host_of(url) not in vc.VC_HOSTS:
                    company.update(name=name, url=url)
                if source not in company["vcs"]:
                    company["vcs"].append(source)
    return companies


def save_lookups(db, results):
    boards = {}
    for company, website, result, found in results:
        guessed = " (name guess)" if result == "name guess" else ""
        for ats, token, board in found:
            for source in company["vcs"]:
                add_board(boards, ats, token, vc.display_name(company["name"], ats, token, board), source + guessed,
                          listings=0, last_posted=board["last_posted"])
            boards[ats, token.lower()]["listings"] = board["listings"]
        db.execute("INSERT OR REPLACE INTO vc_companies VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (squash(company["name"]), company["name"], ", ".join(company["vcs"]), website, result,
                    ", ".join(f"{ats}: {token}" for ats, token, _ in found), now()))
    return save_boards(db, boards)


def find_from_companies(db):
    companies = list_companies()
    tried = {row["key"]: row["website"] for row in db.execute("SELECT key, website FROM vc_companies WHERE result NOT LIKE 'error%' "
                                                                f"AND result NOT IN ({READABLE_NOW})")}
    todo = [company for key, company in sorted(companies.items())
            if key not in tried or ("my list" in company["vcs"] and company["url"] and not tried[key])]
    print(f"  {len(companies)} companies, {len(companies) - len(todo)} looked up before, looking up {len(todo)}...", flush=True)
    results = []
    added = 0
    counts = Counter()
    with ThreadPoolExecutor(LOOKUP_WORKERS) as pool:
        futures = [pool.submit(vc.check_company, company) for company in todo]
        for done, future in enumerate(as_completed(futures), 1):
            results.append(future.result())
            result = results[-1][2]
            counts["job site we can't read yet" if result.startswith("other") else result] += 1
            if done % SAVE_EVERY == 0:
                added += save_lookups(db, results)
                results = []
                print(f"  {done}/{len(todo)}, {added} new boards", flush=True)
    added += save_lookups(db, results)
    if todo:
        print("  " + ", ".join(f"{result} {count}" for result, count in counts.most_common()))
    print(f"  {added} new boards", flush=True)


def read_patiently(crawl):
    try:
        return read_crawl(crawl)
    except SlowDown:
        print(f"  the web archive asked us to slow down, waiting {ARCHIVE_WAIT // 60} minutes", flush=True)
        time.sleep(ARCHIVE_WAIT)
        return read_crawl(crawl)


def find_from_archive(db):
    try:
        crawls = crawls_to_read(db)
    except (requests.RequestException, ValueError) as error:
        print(f"  the web archive didn't answer ({type(error).__name__}), it will be tried next time", flush=True)
        return
    saved = {(row["ats"], unquote(row["token"]).lower()) for row in db.execute("SELECT ats, token FROM companies")} | pinned_boards()
    print(f"  {len(crawls)} monthly copies to read" if crawls else "  nothing new since last time", flush=True)
    added = failed = 0
    for crawl in crawls:
        try:
            found = read_patiently(crawl)
        except (requests.RequestException, OSError) as error:
            failed += 1
            print(f"  {crawl}: ERROR {error or type(error).__name__}, will be tried next time", flush=True)
            if isinstance(error, SlowDown):
                break
            continue
        boards = {}
        for ats, token in sorted(found):
            key = (ats, unquote(token).lower())
            if key not in saved:
                saved.add(key)
                add_board(boards, ats, token, plain_name(ats, token), ARCHIVE, listings=0)
        new = save_boards(db, boards)
        db.execute("INSERT OR REPLACE INTO archive_crawls VALUES (?, ?, ?)", (crawl, len(found), now()))
        db.commit()
        added += new
        print(f"  {crawl}: {len(found)} boards, {new} new", flush=True)
    runs.note(archive_crawls_failed=failed, archive_boards=added)


def us_facet(facets):
    for facet in facets or []:
        for value in facet.get("values") or []:
            if "values" in value:
                found = us_facet([value])
                if found:
                    return found
            elif US_PLACE.fullmatch((value.get("descriptor") or "").strip()) and "id" in value:
                return {facet.get("facetParameter"): [value["id"]]}
    return None


def workday_sample(token, rules):
    tenant, server, site = [part.strip() for part in token.split("|")]
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    url = f"{workday_api(tenant, server, site)}/jobs"
    session = workday_session(host, site)
    first = workday_request(session, "POST", url, {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": 0, "searchText": ""})
    total = first.get("total") or 0
    jobs = {p.get("externalPath"): {"title": p.get("title"), "location": p.get("locationsText")} for p in first.get("jobPostings") or []}
    if not total or any(fits(rules, job) for job in jobs.values()):
        return total, list(jobs.values())
    in_us = us_facet(first.get("facets")) or {}
    for search in WORKDAY_SEARCHES:
        payload = {"appliedFacets": in_us, "limit": WORKDAY_PAGE, "offset": 0, "searchText": search}
        data = workday_request(session, "POST", url, payload)
        for posting in data.get("jobPostings") or []:
            jobs[posting.get("externalPath")] = {"title": posting.get("title"), "location": posting.get("locationsText")}
        if any(fits(rules, job) for job in jobs.values()):
            break
    return total, list(jobs.values())


def eightfold_sample(token, rules):
    site, jobs = Eightfold(token), []
    for start in range(0, EIGHTFOLD_CHECK_JOBS, EIGHTFOLD_PAGE):
        total, page = site.page(start)
        jobs += page
        if not page or any(fits(rules, job) for job in page):
            break
    return total, jobs


def fits(rules, job):
    verdict, reason = check_title(rules, job["title"] or "")
    clear = verdict == "keep" or (verdict == "flag" and ((reason or "").startswith(ROLE_FLAGS) or bool(TECH_TITLE.search(job["title"] or ""))))
    if not clear:
        return False
    area, rank = check_location(rules, job["location"])
    return rank is not None


def why_broken(row, error):
    code = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    if code in (404, 410, 422) or (code == 500 and row["ats"] == "workday"):
        return "nothing at this address anymore"
    if code == 403:
        return "closed or made private by the company"
    if code == 429:
        return "asked us to slow down"
    return f"site error {code}" if code else f"no answer ({type(error).__name__})"


def check_board(rules, row):
    try:
        if row["ats"] == "workday":
            total, jobs = workday_sample(row["token"], rules)
        elif row["ats"] == "eightfold":
            total, jobs = eightfold_sample(row["token"], rules)
        else:
            jobs = list(LISTS.get(row["ats"], BOARDS[row["ats"]])(row["token"]))
            total = len(jobs)
    except Exception as error:
        return row, "broken", None, None, why_broken(row, error)
    fit = sum(1 for job in jobs if fits(rules, job))
    return row, "ok" if fit else "no fit" if total else "empty", total, fit, None


def other_server(row, servers):
    tenant, server, site = [part.strip() for part in row["token"].split("|")]
    for other in servers:
        if other == server:
            continue
        url = f"{workday_api(tenant, other, site)}/jobs"
        payload = {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": 0, "searchText": ""}
        response = browser_requests.post(url, json=payload, impersonate="chrome", timeout=20)
        if response.status_code == 200:
            return [("workday", f"{tenant}|{other}|{site}", {"listings": response.json().get("total") or 0, "last_posted": ""})]
    return []


def moved_to(row, servers):
    found = other_server(row, servers) if row["ats"] == "workday" else []
    return found or vc.guess_board(row["company"])


def find_moved(db):
    rows = [dict(row) for row in db.execute(
        f"SELECT ats, token, company FROM companies WHERE (status = 'broken' AND sources IS NOT '{ARCHIVE}') OR (status = 'watch' AND company IN "
        "(SELECT company FROM runs WHERE (error LIKE 'HTTP 404%' OR error LIKE 'HTTP 422%' OR error LIKE 'HTTP 500%') "
        "AND ran_at = (SELECT MAX(ran_at) FROM runs)))")]
    saved = [(row["ats"], row["token"]) for row in db.execute("SELECT ats, token FROM companies")]
    known = {(ats, token.lower()) for ats, token in saved}
    servers = [server for server, _ in Counter(token.split("|")[1] for ats, token in saved if ats == "workday").most_common()]
    boards = {}
    failed = 0
    with ThreadPoolExecutor(CHECK_WORKERS) as pool:
        futures = {pool.submit(moved_to, row, servers): row["company"] for row in rows}
        for future in as_completed(futures):
            try:
                found = future.result()
            except (requests.RequestException, browser_requests.RequestsError, ValueError):
                failed += 1
                continue
            for ats, token, board in found:
                if (ats, token.lower()) not in known:
                    add_board(boards, ats, token, futures[future], "moved", listings=board["listings"], last_posted=board["last_posted"])
    for board in boards.values():
        print(f"  {board['company']}: now on {board['ats']} {board['token']}")
    print(f"  {len(rows)} broken boards, {save_boards(db, boards)} new boards found"
          + (f", {failed} failed and will be tried next time" if failed else ""), flush=True)


@contextmanager
def checkers():
    pool = ThreadPoolExecutor(CHECK_WORKERS)
    try:
        yield pool
    except BaseException as error:
        pool.shutdown(wait=False, cancel_futures=True)
        if isinstance(error, KeyboardInterrupt):
            raise SystemExit("  Stopped, and everything checked so far is saved. To carry on: python -m fresh_jobs discover check")
        raise
    pool.shutdown()


def check_and_name(rules, row):
    answer = check_board(rules, row)
    return answer, company_name(row["ats"], row["token"]) if answer[1] == "ok" and row["sources"] == ARCHIVE else row["company"]


def due(row):
    if row["sources"] != ARCHIVE or row["status"] in ("new", "ok"):
        return True
    if row["status"] == "broken":
        return row["error"] not in GONE
    return (row["checked_at"] or "") < (datetime.now(timezone.utc) - timedelta(days=RECHECK_DAYS)).isoformat()


def check_boards(db):
    pinned = pinned_boards()
    rows = [dict(row) for row in db.execute("SELECT ats, token, company, status, sources, checked_at, error FROM companies WHERE status IN "
                                            "('new', 'ok', 'no fit', 'empty', 'broken') ORDER BY listings DESC")]
    rows = [row for row in rows if (row["ats"], row["token"].lower()) not in pinned and due(row)]
    random.shuffle(rows)
    fresh = sum(1 for row in rows if row["status"] == "new")
    print(f"  {fresh} new boards, {len(rows) - fresh} that had nothing for you last time", flush=True)
    rules = load_rules()
    counts = Counter()
    reasons = Counter()
    newly_broken = []
    with checkers() as pool:
        futures = [pool.submit(check_and_name, rules, row) for row in rows]
        for done, future in enumerate(as_completed(futures), 1):
            (row, status, total, fit, error), company = future.result()
            counts[status] += 1
            if status == "broken":
                reasons[error] += 1
                if row["status"] != "broken" and row["sources"] != ARCHIVE:
                    newly_broken.append(f"    {row['company']} ({row['ats']}: {row['token']}): {error}")
            db.execute("UPDATE companies SET company = ?, status = ?, open_jobs = ?, fit_jobs = ?, checked_at = ?, error = ? WHERE ats = ? AND token = ?",
                       (company, status, total, fit, now(), error, row["ats"], row["token"]))
            db.commit()
            if done % (200 if len(rows) < 10000 else 2000) == 0:
                print(f"  {done}/{len(rows)} checked", flush=True)
    runs.note(boards_checked=len(rows), **{f"boards_{status.replace(' ', '_')}": count for status, count in counts.items()})
    print("  " + ", ".join(f"{status} {count}" for status, count in counts.most_common()), flush=True)
    if reasons:
        print("  Why they are broken: " + ", ".join(f"{reason} {count}" for reason, count in reasons.most_common()))
    if newly_broken:
        print("  Broken since last time:\n" + "\n".join(newly_broken), flush=True)


def read_jobs(board):
    try:
        return {job["job_id"]: ((job["title"] or "").strip().lower(), (job["location"] or "").strip().lower())
                for job in BOARDS[board["ats"]](board["token"])}
    except Exception:
        return None


def load_boards(db):
    boards = {}
    for row in load_watchlist(discovered=False):
        ats, token = row["ats"].strip().lower(), row["token"].strip()
        boards[ats, token.lower()] = {"ats": ats, "token": token, "company": row["company"], "status": "pinned"}
    for row in db.execute("SELECT ats, token, company, status, error FROM companies WHERE status NOT IN ('empty', 'broken') "
                          f"AND (sources IS NOT '{ARCHIVE}' OR status IN ('ok', 'watch', 'copy'))"):
        boards.setdefault((row["ats"], row["token"].lower()), dict(row))
    return list(boards.values())


def overlap(small, big):
    return sum((Counter(small) & Counter(big)).values())


def is_copy(board, other, jobs):
    ours = list(jobs[board["ats"], board["token"]].values())
    theirs = list(jobs[other["ats"], other["token"]].values())
    if not ours or overlap([title for title, _ in ours], [title for title, _ in theirs]) < len(ours):
        return False
    other_site = board["ats"] != other["ats"] and len(ours) >= ENOUGH_JOBS
    return other_site or overlap(ours, theirs) >= SAME_PLACE * len(ours)


def find_copies(boards, jobs):
    rank = {"pinned": 3, "watch": 2, "copy": 0}
    ordered = sorted(boards, key=lambda b: (rank.get(b["status"], 1), len(jobs[b["ats"], b["token"]])), reverse=True)
    kept = []
    copies = []
    for board in ordered:
        original = next((other for other in kept if is_copy(board, other, jobs)), None)
        if original and board["status"] != "pinned":
            copies.append((board, original))
        else:
            kept.append(board)
    return copies, [board for board in kept if board["status"] == "copy"]


def turn_off(db, board, original, job_ids):
    if board["status"] == "copy":
        was = WAS.search(board["error"] or "")
        before = was.group(1) if was else "new"
    else:
        before = board["status"]
    db.execute("UPDATE companies SET status = 'copy', error = ? WHERE ats = ? AND token = ?",
               (f"copy of {original['ats']}: {original['token']} (was {before})", board["ats"], board["token"]))
    return sum(db.execute("UPDATE jobs SET closed_at = ? WHERE ats = ? AND job_id = ? AND closed_at IS NULL",
                          (now(), board["ats"], job_id)).rowcount for job_id in job_ids)


def turn_on(db, board):
    was = WAS.search(board["error"] or "")
    db.execute("UPDATE companies SET status = ?, error = NULL WHERE ats = ? AND token = ?",
               (was.group(1) if was else "new", board["ats"], board["token"]))


def write_company_list(db):
    sources = {(row["ats"], row["token"].lower()): row["sources"] or "" for row in db.execute("SELECT ats, token, sources FROM companies")}
    groups = defaultdict(list)
    for board in load_boards(db):
        if board["status"] != "copy":
            groups[squash(board["company"]) or board["token"]].append(board)
    rows = []
    for key, boards in groups.items():
        found = ",".join(sources.get((board["ats"], board["token"].lower()), "") for board in boards)
        found = sorted({source.strip() for source in found.split(",") if source.strip()})
        rows.append((key, boards[0]["company"], len(boards), ", ".join(f"{b['ats']}: {b['token']}" for b in boards), ", ".join(found)))
    db.execute("DROP TABLE IF EXISTS company_list")
    db.execute("CREATE TABLE company_list (key TEXT PRIMARY KEY, company TEXT, boards INTEGER, board_list TEXT, sources TEXT)")
    db.executemany("INSERT INTO company_list VALUES (?, ?, ?, ?, ?)", rows)
    db.commit()
    return len(rows)


def turn_off_copies(db):
    groups = defaultdict(list)
    for board in load_boards(db):
        if board["ats"] not in ("workday", "eightfold") and squash(board["company"]):
            groups[squash(board["company"])].append(board)
    groups = [group for group in groups.values() if len(group) > 1]
    todo = [board for group in groups for board in group]
    with ThreadPoolExecutor(COPY_WORKERS) as pool:
        jobs = {(board["ats"], board["token"]): found for board, found in zip(todo, pool.map(read_jobs, todo))}
    turned_off = turned_on = closed = 0
    for group in groups:
        copies, different = find_copies([board for board in group if jobs[board["ats"], board["token"]] is not None], jobs)
        for board, original in copies:
            repeated = jobs[board["ats"], board["token"]].keys() - jobs[original["ats"], original["token"]].keys()
            closed += turn_off(db, board, original, repeated)
            turned_off += 1
            print(f"  {board['company']}: {board['ats']} {board['token']} is a copy of {original['ats']} {original['token']}")
        for board in different:
            turn_on(db, board)
            turned_on += 1
            print(f"  {board['company']}: {board['ats']} {board['token']} has its own jobs now, turned back on")
    db.commit()
    runs.note(boards_compared=len(todo), copies_off=turned_off, copies_on=turned_on)
    print(f"  {len(todo)} boards compared, {turned_off} copies off, {turned_on} turned back on, {closed} repeated jobs closed", flush=True)


def watch_boards(db):
    added = db.execute("SELECT company, ats, token, open_jobs, fit_jobs FROM companies WHERE status = 'ok' "
                       "ORDER BY CAST(fit_jobs AS INTEGER) DESC").fetchall()
    db.execute("UPDATE companies SET status = 'watch' WHERE status = 'ok'")
    db.commit()
    for row in added[:15]:
        print(f"  {row['fit_jobs']:>4} of {row['open_jobs']:>4} jobs could fit  {row['company']} ({row['ats']}: {row['token']})")
    total = db.execute("SELECT COUNT(*) FROM companies WHERE status = 'watch'").fetchone()[0]
    runs.note(boards_added_to_sync=len(added), boards_in_sync=total)
    print(f"  {len(added)} boards added to your sync, {total} discovered boards in it now")
    print(f"  {write_company_list(db)} companies in company_list")


FIND = [("Reading Simplify, SpeedyApply and the VC job pages", find_from_links), ("Looking up companies the VCs funded", find_from_companies),
        ("Finding boards in the web archive", find_from_archive)]
CHECK = [("Finding companies that moved to a new board", find_moved), ("Checking which boards have jobs for you", check_boards),
         ("Turning off copied boards", turn_off_copies), ("Adding boards to your sync", watch_boards)]


def discover():
    db = connect()
    make_tables(db)
    steps = CHECK if "check" in sys.argv[1:] else FIND + CHECK
    for number, (title, step) in enumerate(steps, 1):
        started = time.time()
        print(f"\n[{number}/{len(steps)}] {title}", flush=True)
        with runs.step(title):
            step(db)
        print(f"  took {(time.time() - started) / 60:.1f} min", flush=True)
