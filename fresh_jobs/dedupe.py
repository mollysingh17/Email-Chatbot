import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from fresh_jobs.boards import BOARDS, load_watchlist
from fresh_jobs.discover import save_boards
from fresh_jobs.store import connect, now
from fresh_jobs.vc_companies import squash

WORKERS = 12
SAME_PLACE = 0.8
ENOUGH_JOBS = 5
WAS = re.compile(r"\(was ([^)]+)\)$")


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
    for row in db.execute("SELECT ats, token, company, status, error FROM companies WHERE status NOT IN ('empty', 'broken')"):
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


def main():
    db = connect()
    save_boards(db, {}, now())
    groups = defaultdict(list)
    for board in load_boards(db):
        groups[squash(board["company"])].append(board)
    several = [group for name, group in groups.items() if name and len(group) > 1]
    readable = [[board for board in group if board["ats"] != "workday"] for group in several]
    readable = [group for group in readable if len(group) > 1]
    todo = [board for group in readable for board in group]
    print(f"{len(groups)} companies, {len(several)} have more than one board. Comparing the jobs on {len(todo)} boards...", flush=True)
    with ThreadPoolExecutor(WORKERS) as pool:
        jobs = {(board["ats"], board["token"]): found for board, found in zip(todo, pool.map(read_jobs, todo))}
    unread = sum(1 for found in jobs.values() if found is None)
    turned_off = turned_on = closed = 0
    for group in readable:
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
    print(f"\n{turned_off} copied boards are off, {turned_on} turned back on, {closed} repeated jobs closed, {unread} boards couldn't be read")
    print(f"company_list now has {write_company_list(db)} companies, one row each")


if __name__ == "__main__":
    main()