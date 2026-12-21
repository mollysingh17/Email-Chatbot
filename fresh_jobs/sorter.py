import json
import os
import sys

import anthropic
from dotenv import load_dotenv

from fresh_jobs.picks import checked_jobs
from fresh_jobs.store import connect, save_verdict

load_dotenv()

MODEL = os.getenv("FRESH_JOBS_MODEL", "claude-haiku-5-5")
BATCH_SIZE = 100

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

reason: one short sentence on why.
Return one result for every number in the list."""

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
                    "reason": {"type": "string"},
                },
                "required": ["number", "verdict", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

_client = None


def ask_claude(batch):
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    listing = "\n".join(
        f"{number}. {title} (posted by: {', '.join(sorted(companies))})"
        for number, (title, companies) in enumerate(batch, start=1)
    )
    response = _client.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=INSTRUCTIONS,
        messages=[{"role": "user", "content": listing}],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"Claude stopped early ({response.stop_reason})")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)["results"], response.usage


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
    print(f"{len(jobs)} flagged jobs not judged yet ({len(titles)} different titles), using {MODEL}")
    kept = dropped = missing = tokens_in = tokens_out = 0
    for start in range(0, len(titles), BATCH_SIZE):
        batch = titles[start:start + BATCH_SIZE]
        results, usage = ask_claude([(g["title"], g["companies"]) for g in batch])
        tokens_in += usage.input_tokens
        tokens_out += usage.output_tokens
        answers = {r["number"]: r for r in results}
        for number, group in enumerate(batch, start=1):
            answer = answers.get(number)
            if not answer:
                missing += len(group["jobs"])
                continue
            for job in group["jobs"]:
                save_verdict(db, job, answer["verdict"], answer["reason"], MODEL)
            if answer["verdict"] == "keep":
                kept += len(group["jobs"])
            else:
                dropped += len(group["jobs"])
        db.commit()
        print(f"  batch {start // BATCH_SIZE + 1}: {len(batch)} titles done")
    print(f"AI kept {kept} jobs, dropped {dropped}, skipped {missing} (will retry next run)")
    print(f"Tokens: {tokens_in} in, {tokens_out} out")


if __name__ == "__main__":
    sort_flags()