import argparse
import sqlite3
import time

import anthropic

from agents.discovery import GOAL, explore, make_tables
from agents.loop import MODELS
from fresh_jobs.store import DB_PATH, connect
from shared import runs

TABLES = ["companies", "vc_companies", "agent_searches", "agent_finds", "agent_pages", "agent_results", "agent_jobs"]


def copy_tables(real):
    copy = sqlite3.connect(":memory:")
    copy.row_factory = sqlite3.Row
    copy.execute("ATTACH DATABASE ? AS real", (str(DB_PATH),))
    for table in TABLES:
        copy.execute(real.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0])
        copy.execute(f"INSERT INTO main.{table} SELECT * FROM real.{table}")
    copy.commit()
    copy.execute("DETACH DATABASE real")
    return copy


def save_finds(real, copy, old):
    known = {(row["ats"], row["token"].lower()) for row in real.execute("SELECT ats, token FROM companies")}
    for table in TABLES:
        rows = [dict(row) for row in copy.execute(f"SELECT * FROM {table}")]
        if table == "companies":
            rows = [row for row in rows if (row["ats"], row["token"].lower()) not in known]
        rows = rows[old.get(table, 0):]
        for row in rows:
            real.execute(f"INSERT OR IGNORE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    real.commit()


def kept_jobs(found):
    return sum(len(board["kept"]) for board in found.saved)


def show(results):
    print(f"\n{'model':8}{'jobs kept':>11}{'new boards':>12}{'only it found':>15}{'searches':>10}{'cost':>8}{'per kept job':>14}{'minutes':>9}")
    for model, (found, minutes) in results.items():
        mine = {board["board"] for board in found.saved}
        others = {board["board"] for other, (each, _) in results.items() if other != model for board in each.saved}
        cost = found.budget.cost
        per_job = f"${cost / kept_jobs(found):.2f}" if kept_jobs(found) else "-"
        print(f"{model:8}{kept_jobs(found):>11}{len(mine):>12}{len(mine - others):>15}{found.max_searches - found.searches_left:>10}{f'${cost:.2f}':>8}{per_job:>14}{minutes:>9.1f}")
        runs.note(**{f"{model}_kept": kept_jobs(found), f"{model}_boards": len(mine), f"{model}_only": len(mine - others), f"{model}_cost": round(cost, 4)})
    print(f"Total cost: ${sum(found.budget.cost for found, _ in results.values()):.2f}")


def main():
    options = argparse.ArgumentParser(prog="python -m agents.compare")
    options.add_argument("goal", nargs="?", default=GOAL)
    options.add_argument("--searches", type=int, default=5)
    options.add_argument("--models", nargs="+", choices=list(MODELS), default=list(MODELS))
    options = options.parse_args()
    real = connect()
    make_tables(real)
    old = {table: real.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("agent_searches", "agent_results")}
    copies = {model: copy_tables(real) for model in options.models}
    results = {}
    with runs.run("agents", "compare models", [options.goal, f"--searches {options.searches}"]):
        try:
            for model, copy in copies.items():
                started = time.time()
                try:
                    found = explore(copy, options.goal, options.searches, model)
                    results[model] = found, (time.time() - started) / 60
                except anthropic.APIError as error:
                    print(f"{model} failed: {error}")
                finally:
                    save_finds(real, copy, old)
        finally:
            show(results)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped. Everything found so far is saved.")