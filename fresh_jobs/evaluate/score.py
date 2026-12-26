import json
import sys
from concurrent.futures import ThreadPoolExecutor

from fresh_jobs.choose.judge import EFFORT, MODEL, WORKERS, code_drop, decide, safe_ask
from fresh_jobs.evaluate.label import TWO_YEAR_SIZES, connect_labels
from fresh_jobs.store import now
from shared import runs

FINAL = "--final" in sys.argv


def load_labeled(db):
    return [dict(row) for row in db.execute(
        "SELECT * FROM labeled_jobs WHERE label IN ('keep', 'drop') AND held_back = ? ORDER BY position", (int(FINAL),))]


def judge_labeled(job):
    reason = code_drop(job["description"])
    if reason:
        return "drop", reason, "{}"
    facts, _ = safe_ask(job)
    if isinstance(facts, Exception):
        return "failed", runs.explain(facts), "{}"
    verdict, reason = decide(facts, job["description"])
    return verdict, reason, json.dumps(facts)


def last_answers(db):
    row = db.execute("SELECT MAX(run_id) FROM scored WHERE held_back = ?", (int(FINAL),)).fetchone()
    rows = db.execute("SELECT position, verdict FROM scored WHERE run_id = ?", (row[0],))
    return row[0], {row["position"]: row["verdict"] for row in rows}


def save_answers(db, run_id, jobs):
    db.executemany(
        "INSERT INTO scored VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(run_id, job["position"], job["held_back"], job["label"], *job["answer"], now()) for job in jobs])
    db.commit()


def print_group(name, jobs):
    answered = [job for job in jobs if job["answer"][0] != "failed"]
    right = sum(job["answer"][0] == job["label"] for job in answered)
    missed = sum(job["label"] == "keep" and job["answer"][0] == "drop" for job in answered)
    wrong_keeps = sum(job["label"] == "drop" and job["answer"][0] == "keep" for job in answered)
    if answered:
        print(f"\n{name}: {right} of {len(answered)} right ({100 * right / len(answered):.0f}%)")
        print(f"  good jobs it dropped: {missed} of {sum(job['label'] == 'keep' for job in answered)}")
        print(f"  bad jobs it kept:     {wrong_keeps} of {sum(job['label'] == 'drop' for job in answered)}")
    key = name.split()[0].lower()
    runs.note(**{f"{key}_jobs": len(answered), f"{key}_right": right, f"{key}_good_dropped": missed, f"{key}_bad_kept": wrong_keeps})


def describe(job):
    why = f": {job['reason']}" if job["reason"] else ""
    note = f" (your note: {job['note']})" if job["note"] else ""
    return f"  #{job['position']} {job['company']}: {job['title']}\n      you: {job['label']}{why}{note}\n      AI:  {job['answer'][0]}: {job['answer'][1]}"


def print_changes(jobs, last_run, before):
    both = [job for job in jobs if job["position"] in before and "failed" not in (job["answer"][0], before[job["position"]])]
    changed = [job for job in both if job["answer"][0] != before[job["position"]]]
    fixed = [job for job in changed if job["answer"][0] == job["label"]]
    broken = [job for job in changed if job["answer"][0] != job["label"]]
    runs.note(compared_to_run=last_run, fixed=len(fixed), broken=len(broken))
    print(f"\nCompared to run {last_run}: {len(fixed)} fixed, {len(broken)} newly wrong")
    if FINAL:
        return
    for word, group in (("fixed", fixed), ("newly wrong", broken)):
        for job in group:
            print(f"  {word}: #{job['position']} {job['company']}: {job['title']}")


def score(run):
    db = connect_labels()
    db.execute("CREATE TABLE IF NOT EXISTS scored (run_id INTEGER, position INTEGER, held_back INTEGER, label TEXT, "
               "verdict TEXT, reason TEXT, facts TEXT, scored_at TEXT)")
    jobs = load_labeled(db)
    if not jobs:
        print("No labeled jobs yet. Run: python -m fresh_jobs.evaluate.label")
        return
    print(f"Scoring {len(jobs)} {'set-aside' if FINAL else 'labeled'} jobs with {MODEL}, effort {EFFORT}")
    last_run, before = last_answers(db)
    with ThreadPoolExecutor(WORKERS) as pool:
        for job, answer in zip(jobs, pool.map(judge_labeled, jobs)):
            job["answer"] = answer
    save_answers(db, run.id, jobs)
    print_group("Random jobs", [job for job in jobs if job["picked_from"] not in ("hard case", *TWO_YEAR_SIZES)])
    print_group("Tricky jobs", [job for job in jobs if job["picked_from"] == "hard case"])
    print_group("2-year jobs", [job for job in jobs if job["picked_from"] in TWO_YEAR_SIZES])
    wrong = [job for job in jobs if job["answer"][0] not in (job["label"], "failed")]
    if wrong and FINAL:
        print("\nThe set-aside mistakes stay hidden, so no fix gets built around them")
    elif wrong:
        print("\nWhere you and the AI disagree")
        for job in wrong:
            print(describe(job))
    failed = [job for job in jobs if job["answer"][0] == "failed"]
    runs.note(failed=len(failed))
    if failed:
        print(f"\n{len(failed)} jobs got no answer, so they aren't counted: {failed[0]['answer'][1]}")
    if before:
        print_changes(jobs, last_run, before)
    db.close()


if __name__ == "__main__":
    with runs.run("job engine", "score", sys.argv[1:]) as current:
        score(current)