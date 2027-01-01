import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from fresh_jobs.choose.descriptions import describe
from fresh_jobs.choose.judge import judge
from fresh_jobs.choose.sorter import sort_flags
from fresh_jobs.find.boards import fetch_company, load_watchlist
from fresh_jobs.find.discover import discover
from fresh_jobs.find.health import check_boards
from fresh_jobs.find.lists import save_listed
from fresh_jobs.show.listing import new, review
from fresh_jobs.show.web import web
from fresh_jobs.store import connect, now, save_company, save_error
from shared import runs

SYNC_WORKERS = 16


def sync():
    db = connect()
    seen_at = now()
    total_open = total_new = total_closed = failed = 0
    saving = 0.0
    boards_read = set()
    sizes = dict(db.execute("SELECT company, MAX(found) FROM runs WHERE error IS NULL GROUP BY company").fetchall())
    rows = sorted(load_watchlist(), key=lambda row: sizes.get(row["company"]) or 0, reverse=True)
    with ThreadPoolExecutor(SYNC_WORKERS) as pool, ThreadPoolExecutor(1) as eightfold:
        futures = {(eightfold if row["ats"] == "eightfold" else pool).submit(fetch_company, row): row for row in rows}
        results = ((futures[future], *future.result()) for future in as_completed(futures))
        for done, (row, jobs, error) in enumerate(results, 1):
            step = f"[{done}/{len(rows)}]"
            if error:
                failed += 1
                save_error(db, row["company"], error, seen_at)
                print(f"{step} {row['company']}: ERROR {error}", flush=True)
                continue
            boards_read.add((row["ats"].strip().lower(), row["token"].strip().lower()))
            started = time.perf_counter()
            new, closed = save_company(db, row["company"], jobs, seen_at)
            saving += time.perf_counter() - started
            total_open += len(jobs)
            total_new += new
            total_closed += closed
            print(f"{step} {row['company']}: {len(jobs)} open, {new} new, {closed} closed", flush=True)
            if not jobs:
                print(f"  WARNING: {row['company']} has 0 jobs. Check the token, or the company may have no openings", flush=True)
    runs.note(boards=len(rows), boards_failed=failed, open_jobs=total_open, new_jobs=total_new, closed_jobs=total_closed,
              saving_seconds=saving)
    print(f"\nTotal: {total_open} open, {total_new} new, {total_closed} closed since last sync")
    with runs.step("read job lists"):
        save_listed(db, boards_read, seen_at)
    with runs.step("check boards"):
        check_boards(db, seen_at)


COMMANDS = {"discover": discover, "sync": sync, "sort": sort_flags, "describe": describe, "judge": judge,
            "new": new, "web": web, "review": review}
TRACKED = ("discover", "sync", "sort", "describe", "judge")

if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in COMMANDS:
        print(f"usage: python -m fresh_jobs [{'|'.join(COMMANDS)}]")
        sys.exit(1)
    if command in TRACKED:
        with runs.run("job engine", command, sys.argv[2:]):
            COMMANDS[command]()
    else:
        COMMANDS[command]()