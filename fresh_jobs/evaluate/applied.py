import json
from concurrent.futures import ThreadPoolExecutor

from fresh_jobs.choose.filters import check_title, load_rules
from fresh_jobs.choose.judge import EFFORT, MODEL, WORKERS, code_drop, decide, safe_ask
from fresh_jobs.evaluate.label import connect_labels
from fresh_jobs.store import DATA, now
from shared import runs

APPLIED_FILE = DATA / "applied.json"


def check(job):
    title_verdict, title_reason = check_title(load_rules(), job["title"])
    rule = title_reason if title_verdict == "drop" else code_drop(job["description"])
    facts, _ = safe_ask(job)
    if isinstance(facts, Exception):
        return {"verdict": "drop", "reason": rule, "by": "rule", "facts": {}} if rule else {
            "verdict": "failed", "reason": runs.explain(facts), "by": "", "facts": {}}
    verdict, reason = ("drop", rule) if rule else decide(facts, job["description"])
    return {"verdict": verdict, "reason": reason, "by": "rule" if rule else "AI", "facts": facts}


def ai_view(facts):
    if not facts:
        return "no answer"
    return f"{facts['min_years']} years, {facts['level']}, {facts['work'].replace('_', ' ')}"


def save(run_id, jobs):
    db = connect_labels()
    db.execute("CREATE TABLE IF NOT EXISTS applied_scored (run_id INTEGER, ats TEXT, job_id TEXT, verdict TEXT, "
               "dropped_by TEXT, reason TEXT, facts TEXT, scored_at TEXT)")
    db.executemany("INSERT INTO applied_scored VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   [(run_id, job["ats"], job["job_id"], job["verdict"], job["by"], job["reason"],
                     json.dumps(job["facts"]), now()) for job in jobs])
    db.commit()
    db.close()


def main(run):
    jobs = json.loads(APPLIED_FILE.read_text(encoding="utf-8"))
    print(f"Checking {len(jobs)} jobs you applied to with {MODEL}, effort {EFFORT}")
    with ThreadPoolExecutor(WORKERS) as pool:
        for job, answer in zip(jobs, pool.map(check, jobs)):
            job.update(answer)
    save(run.id, jobs)
    groups = {name: [job for job in jobs if (job["verdict"], job["by"]) == key] for name, key in
              {"kept": ("keep", "AI"), "dropped_by_rules": ("drop", "rule"), "dropped_by_ai": ("drop", "AI")}.items()}
    failed = [job for job in jobs if job["verdict"] == "failed"]
    runs.note(applied_jobs=len(jobs), failed=len(failed), **{name: len(group) for name, group in groups.items()})
    print(f"\nKept {len(groups['kept'])} of {len(jobs) - len(failed)}")
    for name, heading in (("dropped_by_rules", "Dropped by your rules"), ("dropped_by_ai", "Dropped by the AI")):
        print(f"\n{heading}: {len(groups[name])}")
        for job in groups[name]:
            print(f"  {job['company']}: {job['title']}\n      why: {job['reason']}\n      the AI read it as: {ai_view(job['facts'])}")
    if failed:
        print(f"\n{len(failed)} got no answer: {failed[0]['reason']}")


if __name__ == "__main__":
    with runs.run("job engine", "score applied") as current:
        main(current)