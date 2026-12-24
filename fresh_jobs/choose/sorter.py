import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import anthropic
from dotenv import load_dotenv

from fresh_jobs.choose.picks import checked_jobs
from fresh_jobs.store import connect, save_verdict
from shared import runs

load_dotenv()

MODEL = os.getenv("FRESH_JOBS_MODEL", "claude-haiku-5-5")
BATCH_SIZE = 100
SORT_WORKERS = 8
DEV = "--dev" in sys.argv

PROFILE = """You are sorting job postings for one person. Here is who she is and what she wants.

Experience: new grad, up to 2 years of experience.

Roles she wants:
- Software engineer: backend, full stack, general
- AI/ML engineer, applied AI, agents
- Forward deployed engineer
- Data engineer, infrastructure engineer
- Quant developer
- Federal or GovTech developer roles are fine

Roles she does not want:
- IT, help desk, tech support, QA-only
- Pure frontend, mobile (iOS/Android)
- Product or program management
- Sales roles
- Anything non-technical (finance, legal, HR, marketing, operations, design, policy, research in non-computer sciences)
- Senior, staff, manager, or other roles that clearly need many years of experience

Locations are already checked. Ignore location."""

INSTRUCTIONS = PROFILE + """

You get a numbered list of job titles that a keyword filter could not decide on. Each line shows the title and the companies that posted it.

You only see the title, not the job description. A later step reads the descriptions. So:
- keep: there is a real chance this is a technical role she would want. When in doubt, keep. Missing a good job is worse than reading a bad one.
- drop: only when the title by itself makes it clear this is not a fit.

Things a title cannot tell you are not reasons to drop: how sales-heavy or customer-facing the job is, how senior it is, or what degree it needs. For example, a solutions architect, solutions engineer, applied AI architect or research scientist title stays in unless the title itself says sales, pre-sales, or a non-computer field.

Words like Fellow, Associate, Junior, I or 1 in a title usually mark an early-career role or program, not a senior one.

Similar titles get the same answer. Decide the role type once and apply it to every title of that type in the list.

Return one result for every number in the list.""" + ("\n\nreason: one short sentence on why." if DEV else "")

SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "verdict": {"type": "string", "enum": ["keep", "drop"]},
                    **({"reason": {"type": "string"}} if DEV else {}),
                },
                "required": ["number", "verdict"] + (["reason"] if DEV else []),
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

_client = None


def read_results(message):
    if message.stop_reason != "end_turn":
        raise RuntimeError(f"Claude stopped early ({message.stop_reason})")
    text = next(b.text for b in message.content if b.type == "text")
    return json.loads(text)["results"]


def ask_claude(batch):
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    listing = "\n".join(
        f"{number}. {title} (posted by: {', '.join(sorted(companies))})"
        for number, (title, companies) in enumerate(batch, start=1)
    )
    return runs.ask(
        _client, "sort titles", f"{len(batch)} titles from {batch[0][0]}", read_results,
        model=MODEL,
        max_tokens=16000,
        system=INSTRUCTIONS,
        messages=[{"role": "user", "content": listing}],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
    )


def flagged_jobs(db):
    return [j for j in checked_jobs(db) if j["check"]["verdict"] == "flag" and j["ai_verdict"] is None]


def group_by_title(jobs):
    groups = {}
    for job in jobs:
        key = " ".join(job["title"].lower().split())
        group = groups.setdefault(key, {"title": job["title"], "companies": set(), "jobs": []})
        group["companies"].add(job["company"])
        group["jobs"].append(job)
    return [groups[key] for key in sorted(groups)]


def sort_flags():
    db = connect()
    if "--redo" in sys.argv:
        db.execute("UPDATE jobs SET ai_verdict = NULL, ai_reason = NULL, ai_model = NULL, ai_at = NULL")
        db.commit()
        print("Cleared all old AI verdicts")
    if "--redo-title" in sys.argv and sys.argv.index("--redo-title") + 1 < len(sys.argv):
        word = sys.argv[sys.argv.index("--redo-title") + 1]
        cleared = db.execute(
            "UPDATE jobs SET ai_verdict = NULL, ai_reason = NULL, ai_model = NULL, ai_at = NULL WHERE lower(title) LIKE ?",
            (f"%{word.lower()}%",),
        ).rowcount
        db.commit()
        print(f"Cleared old AI verdicts for {cleared} jobs with '{word}' in the title")
    jobs = flagged_jobs(db)
    titles = group_by_title(jobs)
    print(f"{len(jobs)} flagged jobs not judged yet ({len(titles)} different titles), using {MODEL}" + (" (dev mode: reasons)" if DEV else ""))
    kept = dropped = missing = tokens_in = tokens_out = 0
    batches = [titles[start:start + BATCH_SIZE] for start in range(0, len(titles), BATCH_SIZE)]
    with ThreadPoolExecutor(SORT_WORKERS) as pool:
        futures = {pool.submit(ask_claude, [(g["title"], g["companies"]) for g in batch]): batch for batch in batches}
        for done, future in enumerate(as_completed(futures), 1):
            batch = futures[future]
            try:
                results, usage = future.result()
            except Exception as e:
                missing += sum(len(g["jobs"]) for g in batch)
                print(f"  [{done}/{len(batches)}] failed ({type(e).__name__}), will retry next run", flush=True)
                continue
            tokens_in += usage.input_tokens
            tokens_out += usage.output_tokens
            answers = {r["number"]: r for r in results}
            for number, group in enumerate(batch, start=1):
                answer = answers.get(number)
                if not answer:
                    missing += len(group["jobs"])
                    continue
                for job in group["jobs"]:
                    save_verdict(db, job, answer["verdict"], answer.get("reason"), MODEL)
                if answer["verdict"] == "keep":
                    kept += len(group["jobs"])
                else:
                    dropped += len(group["jobs"])
            db.commit()
            print(f"  [{done}/{len(batches)}] {len(batch)} titles done", flush=True)
    runs.note(sorted_jobs=len(jobs), sorted_titles=len(titles), sort_kept=kept, sort_dropped=dropped, sort_failed=missing)
    print(f"AI kept {kept} jobs, dropped {dropped}, skipped {missing} (will retry next run)")
    print(f"Tokens: {tokens_in} in, {tokens_out} out")
    print(f"Cost: about ${(tokens_in * 0.10 + tokens_out * 0.50) / 1_000_000:.2f}")
