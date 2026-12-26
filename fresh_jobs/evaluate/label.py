import json
import random
import re
import sqlite3
import sys
import webbrowser
from collections import Counter
from threading import Timer

from flask import Flask, jsonify, request, send_file

from fresh_jobs.choose.filters import classify, load_rules
from fresh_jobs.choose.judge import GOOD_WORK, trim
from fresh_jobs.store import DATA, DB_PATH, now

LABELS_PATH = DATA / "labels.db"
PORT = 5051
SEED = 100
RANDOM_KEEPS = 40
RANDOM_AI_DROPS = 40
RANDOM_CODE_DROPS = 10
HELD_BACK = 0.3
TWO_YEAR_SIZES = {"2-year keep": 24, "2-year drop": 10, "no-years drop": 6}
SAME_COMPANY = 2
NOT_ABOUT_YEARS = re.compile(r"cyber|security|controls", re.I)
HARD_JOBS = [
    ("Honeywell%", "Software Engineer I"),
    ("Berkshire%", "Software Engineer 1/2/3%"),
    ("Emerson%", "Controls Engineer - Renewable%"),
    ("Emerson%", "Controls & Automation Engineer - Power%"),
    ("Goldman%", "%Cloud Migration%"),
    ("Northrop%", "%Level 2 or 3%"),
    ("Travelers%", "Data Engineer I"),
    ("Boeing%", "Entry%Software Engineer%Test%"),
    ("Symbotic%", "%Integrated Test%"),
]

app = Flask(__name__)


def connect_labels():
    db = sqlite3.connect(LABELS_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("""
        CREATE TABLE IF NOT EXISTS labeled_jobs (
            position INTEGER PRIMARY KEY,
            ats TEXT,
            job_id TEXT,
            company TEXT,
            title TEXT,
            location TEXT,
            url TEXT,
            description TEXT,
            picked_from TEXT,
            picked_out_of INTEGER,
            held_back INTEGER,
            ai_verdict TEXT,
            ai_reason TEXT,
            first_label TEXT,
            label TEXT,
            reason TEXT,
            note TEXT,
            labeled_at TEXT,
            UNIQUE (ats, job_id)
        )
    """)
    return db


def judged_jobs():
    db = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM jobs WHERE desc_verdict IS NOT NULL AND description != '' ORDER BY ats, job_id")]
    hard = set()
    for company, title in HARD_JOBS:
        row = db.execute("SELECT ats, job_id FROM jobs WHERE desc_verdict IS NOT NULL AND description != '' "
                         "AND company LIKE ? AND title LIKE ? ORDER BY desc_at DESC LIMIT 1", (company, title)).fetchone()
        if row:
            hard.add(tuple(row))
        else:
            print(f"  not found, skipped: {title.strip('%')} at {company.strip('%')}")
    db.close()
    return rows, hard


def pick_jobs():
    rules = load_rules()
    rows, hard = judged_jobs()
    groups = {"hard case": [], "random keep": [], "random AI drop": [], "random code drop": []}
    seen = set()
    for job in sorted(rows, key=lambda job: (job["ats"], job["job_id"]) not in hard):
        posting = (job["company"], job["title"], trim(job["description"]))
        if posting in seen:
            continue
        seen.add(posting)
        if (job["ats"], job["job_id"]) in hard:
            groups["hard case"].append(job)
        elif job["country"] not in (None, "", "US") or classify(rules, job)["verdict"] == "drop":
            continue
        elif job["desc_verdict"] == "keep":
            groups["random keep"].append(job)
        elif job["desc_model"] == "rule":
            groups["random code drop"].append(job)
        else:
            groups["random AI drop"].append(job)
    sizes = {"hard case": len(hard), "random keep": RANDOM_KEEPS, "random AI drop": RANDOM_AI_DROPS,
             "random code drop": RANDOM_CODE_DROPS}
    dice = random.Random(SEED)
    picked = []
    for name, jobs in groups.items():
        chosen = dice.sample(jobs, min(sizes[name], len(jobs)))
        held = 0 if name == "hard case" else round(len(chosen) * HELD_BACK)
        picked += [{**job, "picked_from": name, "picked_out_of": len(jobs), "held_back": int(index < held)}
                   for index, job in enumerate(chosen)]
        print(f"  {name:17} {len(chosen):3} of {len(jobs)}")
    dice.shuffle(picked)
    return picked


def two_year_group(job):
    facts = json.loads(job["desc_facts"] or "{}")
    if facts.get("work") not in GOOD_WORK or NOT_ABOUT_YEARS.search(job["title"]):
        return None
    if job["desc_verdict"] == "keep":
        return "2-year keep" if facts.get("min_years") == 2 else None
    return {"experienced role, 2 years": "2-year drop", "experienced role, no years given": "no-years drop"}.get(job["desc_reason"])


def pick_two_year_jobs(labels):
    rules = load_rules()
    db = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM jobs WHERE desc_verdict IS NOT NULL AND description != '' AND closed_at IS NULL ORDER BY ats, job_id")]
    db.close()
    seen = {(row["company"], row["title"], trim(row["description"])) for row in labels.execute("SELECT * FROM labeled_jobs")}
    groups = {name: [] for name in TWO_YEAR_SIZES}
    dice = random.Random(SEED)
    dice.shuffle(rows)
    for job in rows:
        name = two_year_group(job)
        posting = (job["company"], job["title"], trim(job["description"]))
        if not name or posting in seen or job["country"] not in (None, "", "US") or classify(rules, job)["verdict"] == "drop":
            continue
        seen.add(posting)
        groups[name].append(job)
    picked = []
    companies = Counter()
    for name, jobs in groups.items():
        chosen = []
        for job in jobs:
            if len(chosen) < TWO_YEAR_SIZES[name] and companies[job["company"]] < SAME_COMPANY:
                companies[job["company"]] += 1
                chosen.append(job)
        held = round(len(chosen) * HELD_BACK)
        picked += [{**job, "picked_from": name, "picked_out_of": len(jobs), "held_back": int(index < held)}
                   for index, job in enumerate(chosen)]
        print(f"  {name:17} {len(chosen):3} of {len(jobs)}")
    dice.shuffle(picked)
    return picked


def save_picks(db, picked):
    start = db.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM labeled_jobs").fetchone()[0]
    db.executemany(
        "INSERT INTO labeled_jobs (position, ats, job_id, company, title, location, url, description, picked_from, "
        "picked_out_of, held_back, ai_verdict, ai_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(position, job["ats"], job["job_id"], job["company"], job["title"], job["location"], job["url"],
          job["description"], job["picked_from"], job["picked_out_of"], job["held_back"], job["desc_verdict"],
          job["desc_reason"]) for position, job in enumerate(picked, start=start)])
    db.commit()


@app.get("/")
def page():
    return send_file("label.html")


@app.get("/jobs")
def jobs():
    db = connect_labels()
    rows = [dict(row) for row in db.execute(
        "SELECT position, company, title, location, url, description, label, reason, note, ai_verdict, ai_reason "
        "FROM labeled_jobs ORDER BY position")]
    db.close()
    for row in rows:
        if not row["label"]:
            row["ai_verdict"] = row["ai_reason"] = None
    return jsonify(rows)


@app.post("/label")
def save_label():
    answer = request.get_json()
    if answer["label"] not in ("keep", "drop", "unsure"):
        return jsonify(error="label must be keep, drop or unsure"), 400
    db = connect_labels()
    db.execute("UPDATE labeled_jobs SET first_label = COALESCE(first_label, ?), label = ?, reason = ?, note = ?, labeled_at = ? "
               "WHERE position = ?",
               (answer["label"], answer["label"], answer.get("reason", ""), answer.get("note", ""), now(), answer["position"]))
    db.commit()
    row = db.execute("SELECT ai_verdict, ai_reason FROM labeled_jobs WHERE position = ?", (answer["position"],)).fetchone()
    db.close()
    return jsonify(dict(row))


def main():
    if not DB_PATH.exists():
        print(f"Can't find {DB_PATH}")
        return
    db = connect_labels()
    total = db.execute("SELECT COUNT(*) FROM labeled_jobs").fetchone()[0]
    if not total:
        print("Picking the jobs (only happens once)")
        save_picks(db, pick_jobs())
    if "--two-years" in sys.argv:
        if db.execute("SELECT 1 FROM labeled_jobs WHERE picked_from IN (?, ?, ?)", list(TWO_YEAR_SIZES)).fetchone():
            print("The 2-year jobs were already added")
        else:
            print("Adding the 2-year jobs (only happens once)")
            save_picks(db, pick_two_year_jobs(db))
    done, total = db.execute("SELECT COUNT(label), COUNT(*) FROM labeled_jobs").fetchone()
    db.close()
    print(f"{done} of {total} labeled. Every answer is saved right away. Press Ctrl+C here to stop.")
    Timer(1, webbrowser.open, [f"http://127.0.0.1:{PORT}"]).start()
    app.run(port=PORT)


if __name__ == "__main__":
    main()