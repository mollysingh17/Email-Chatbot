import difflib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime

from shared.runs import DB_PATH, connect

SHOWN = 10


def clock(seconds):
    if seconds is None:
        return "?"
    if seconds < 60:
        return f"{seconds:.1f} s"
    hours, rest = divmod(round(seconds), 3600)
    return (f"{hours} h " if hours else "") + f"{rest // 60} min {rest % 60} s"


def local(when):
    return datetime.fromisoformat(when).astimezone()


def words(name):
    return name.replace("_", " ")


def number(value):
    return f"{value:,.0f}" if isinstance(value, (int, float)) else str(value)


def money(cost):
    return "" if cost is None else f"${cost:.4f}" if cost < 0.01 else f"${cost:.2f}"


def status(row):
    return "running or cut off" if row["status"] == "running" else row["status"]


def get_run(db, run_id):
    row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        sys.exit(f"There is no run {run_id}")
    return row


def get_steps(db, run_id):
    steps = [dict(row) for row in db.execute("SELECT * FROM steps WHERE run_id = ? ORDER BY id", (run_id,))]
    for step in steps:
        step["counts"] = json.loads(step["counts"] or "{}")
    return steps


def show_list(db):
    rows = db.execute("""SELECT runs.*, (SELECT SUM(cost) FROM steps WHERE run_id = runs.id) AS cost,
                         (SELECT COUNT(*) FROM steps WHERE run_id = runs.id AND status = 'failed') AS failed
                         FROM runs ORDER BY id DESC LIMIT 20""").fetchall()
    if not rows:
        print("No runs saved yet")
        return
    print(f"{'run':>4}  {'started':16}  {'what':22}  {'time':>14}  {'AI cost':>8}  {'failed steps':>12}  status")
    for row in rows:
        what = f"{row['project']}: {row['command']}"
        print(f"{row['id']:>4}  {local(row['started_at']):%Y-%m-%d %H:%M}  {what:22}  {clock(row['seconds']):>14}  "
              f"{money(row['cost']):>8}  {row['failed']:>12}  {status(row)}")


def by_name(steps):
    groups = defaultdict(list)
    for step in steps:
        groups[step["name"]].append(step)
    return groups


def total(steps, name):
    return sum(step["counts"].get(name, 0) for step in steps)


def show_ai(steps):
    calls = [step for step in steps if step["kind"] == "ai"]
    if not calls:
        return
    print("\nAI")
    groups = defaultdict(list)
    for call in calls:
        groups[call["name"], call["model"], call["effort"], call["prompt_version"]].append(call)
    for (name, model, effort, prompt), group in groups.items():
        costs = [call["cost"] for call in group]
        price = "price unknown" if None in costs else money(sum(costs))
        tokens = {kind: sum(call[f"{kind}_tokens"] or 0 for call in group) for kind in ("input", "cache_read", "cache_write", "output")}
        print(f"  {name}: {len(group):,} calls, {price}, {model or 'no answer'}, effort {effort or '?'}, prompt {prompt or '?'}, "
              f"{int(total(group, 'retries'))} retries")
        print(f"    tokens: {tokens['input']:,} in, {tokens['cache_read']:,} from cache, {tokens['cache_write']:,} to cache, {tokens['output']:,} out")


def show_run(db, run_id):
    run, steps = get_run(db, run_id), get_steps(db, run_id)
    print(f"Run {run['id']}  {run['project']}: {run['command']} {run['options'] or ''}".rstrip())
    print(f"{local(run['started_at']):%Y-%m-%d %H:%M}, {clock(run['seconds'])}, {status(run)}, code {run['code_version'] or '?'}"
          + (f", started by run {run['parent_run']}" if run["parent_run"] else ""))
    if run["error"]:
        print(f"\nIt stopped because: {run['error']}\n{run['details'] or ''}")
    counts = json.loads(run["counts"] or "{}")
    if counts:
        print("\nCounts")
        for name, value in counts.items():
            print(f"  {words(name):24} {number(value):>12}")
    if steps:
        print("\nSteps (many run at once, so added time is longer than the run)")
        for name, group in by_name(steps).items():
            times = [step["seconds"] for step in group if step["seconds"] is not None]
            if len(group) == 1:
                print(f"  {name}: {clock(times[0] if times else None)}, {status(group[0])}")
                for key, value in group[0]["counts"].items():
                    if isinstance(value, (int, float)):
                        print(f"    {words(key)} {number(value)}")
                continue
            states = Counter(status(step) for step in group)
            print(f"  {name}: {len(group):,} times, {', '.join(f'{count:,} {state}' for state, count in states.items())}, "
                  f"{clock(sum(times))} added up")
        show_ai(steps)
    show_systems(steps)
    begun = datetime.fromisoformat(run["started_at"])
    items = [step for step in steps if step["item"]]
    slow = sorted((step for step in items if step["seconds"] is not None), key=lambda step: step["seconds"], reverse=True)[:SHOWN]
    if slow:
        print("\nSlowest")
        for step in slow:
            ended = (datetime.fromisoformat(step["started_at"]) - begun).total_seconds() + step["seconds"]
            extra = [f"{number(step['counts'][key])} {words(key)}" for key in ("jobs", "requests", "job_pages", "retries") if step["counts"].get(key)]
            print(f"  {clock(step['seconds']):>14}  {step['item']}  (done {clock(ended)} in" + "".join(f", {text}" for text in extra) + ")")
    show_missed(steps)
    failed = [step for step in items if step["status"] in ("failed", "running")]
    if failed:
        print("\nFailed or never finished")
        reasons = defaultdict(list)
        for step in failed:
            reasons[step["error"] or "never finished"].append(step["item"])
        for reason, names in sorted(reasons.items(), key=lambda pair: -len(pair[1])):
            print(f"  {reason}")
            print("".join(f"    {name}\n" for name in names[:SHOWN]) + (f"    and {len(names) - SHOWN} more\n" if len(names) > SHOWN else ""), end="")


def show_missed(steps):
    reasons = defaultdict(list)
    for step in steps:
        for job, reason in step["counts"].get("why_missed", {}).items():
            reasons[reason].append(job)
    if reasons:
        print("\nJobs it could not read")
    for reason, jobs in sorted(reasons.items(), key=lambda pair: -len(pair[1])):
        print(f"  {reason}: {len(jobs)}")
        for job in jobs[:SHOWN]:
            print(f"    {job}")


def show_systems(steps):
    groups = defaultdict(list)
    for step in steps:
        if step["counts"].get("system"):
            groups[step["counts"]["system"]].append(step)
    if not groups:
        return
    print("\nBy job system")
    print(f"  {'':11}{'boards':>7}  {'jobs':>9}  {'requests':>9}  {'job pages':>9}  {'time added up':>16}  {'our pauses':>16}")
    for system, group in sorted(groups.items(), key=lambda pair: -sum(step["seconds"] or 0 for step in pair[1])):
        print(f"  {system:11}{len(group):>7,}  {total(group, 'jobs'):>9,}  {total(group, 'requests'):>9,}  {total(group, 'job_pages'):>9,}  "
              f"{clock(sum(step['seconds'] or 0 for step in group)):>16}  {clock(total(group, 'paused_seconds')):>16}")


def sums(steps):
    return {"seconds": sum(step["seconds"] or 0 for step in steps),
            **{key: total(steps, key) for key in ("requests", "job_pages", "retries")}}


def compare(db, first, second):
    old, new = get_run(db, first), get_run(db, second)
    if old["command"] != new["command"]:
        sys.exit(f"Run {first} is {old['command']} and run {second} is {new['command']}, so they can't be compared")
    print(f"{old['project']}: {old['command']}, run {first} (code {old['code_version'] or '?'}) and run {second} (code {new['code_version'] or '?'})")
    for run in (old, new):
        if run["status"] != "ok":
            print(f"Careful: run {run['id']} did not finish normally ({status(run)})")
    print(f"\n  {'':24} {'before':>16}  {'after':>16}")
    print(f"  {'time':24} {clock(old['seconds']):>16}  {clock(new['seconds']):>16}")
    before, after = (json.loads(run["counts"] or "{}") for run in (old, new))
    for name in dict.fromkeys([*before, *after]):
        print(f"  {words(name):24} {number(before.get(name, '-')):>16}  {number(after.get(name, '-')):>16}")
    steps = [{step["item"]: step for step in get_steps(db, run_id) if step["item"] and step["kind"] != "ai"} for run_id in (first, second)]
    both = steps[0].keys() & steps[1].keys()
    parts = [("In both runs", [[side[item] for item in both] for side in steps]),
             ("Only in one run", [[step for item, step in side.items() if item not in both] for side in steps])]
    for title, sides in parts:
        if any(sides):
            totals = [sums(side) for side in sides]
            print(f"\n{title} ({len(sides[0]):,} and {len(sides[1]):,})")
            print(f"  {'time added up':24} {clock(totals[0]['seconds']):>16}  {clock(totals[1]['seconds']):>16}")
            for key in ("requests", "job_pages", "retries"):
                print(f"  {words(key):24} {number(totals[0][key]):>16}  {number(totals[1][key]):>16}")
    changed = sorted(both, key=lambda item: abs((steps[1][item]["seconds"] or 0) - (steps[0][item]["seconds"] or 0)), reverse=True)[:SHOWN]
    if changed:
        print("\nBiggest changes")
        for item in changed:
            print(f"  {clock(steps[0][item]['seconds']):>14} -> {clock(steps[1][item]['seconds']):>14}  {item}")


def show_facts(facts):
    parts = []
    for name, value in json.loads(facts or "{}").items():
        if value not in ("", None, False):
            text = str(value).replace("_", " ")
            parts.append(f"{words(name)}: {text if len(text) <= 80 else text[:80] + '...'}")
    if parts:
        print(f"        the AI read: {', '.join(parts)}")


def show_job(db, search):
    match = " AND ".join("name LIKE ?" for _ in search)
    jobs = db.execute(f"SELECT item, MAX(name) AS name, MAX(made_at) AS latest FROM answers WHERE {match} GROUP BY item ORDER BY latest DESC",
                      [f"%{word}%" for word in search]).fetchall()
    if not jobs:
        sys.exit("No saved answers for that job")
    for job in jobs[:SHOWN]:
        print(f"\n{job['name']}  ({job['item']})")
        events = [dict(row) for row in db.execute("SELECT * FROM answers WHERE item = ?", (job["item"],))]
        events += [{**dict(row), "made_at": row["started_at"], "verdict": None} for row in
                   db.execute("SELECT * FROM steps WHERE item = ? AND kind = 'ai' AND status = 'failed'", (job["item"],))]
        for event in sorted(events, key=lambda event: event["made_at"] or ""):
            when = f"{local(event['made_at']):%Y-%m-%d %H:%M}" if event["made_at"] else "date unknown"
            source = f"run {event['run_id']}" if event["run_id"] else "before history was kept"
            if event["verdict"] is None:
                print(f"    {when}  FAILED  {event['error']}  ({source})")
                continue
            prompt = db.execute("SELECT prompt_version FROM steps WHERE run_id = ? AND kind = 'ai' AND prompt_version IS NOT NULL LIMIT 1",
                                (event["run_id"],)).fetchone()
            by = "by a rule" if event["model"] == "rule" else event["model"] or "model unknown"
            if prompt and event["model"] != "rule":
                by += f", prompt {prompt[0]}"
            print(f"    {when}  {event['verdict'].upper():5} {event['reason'] or ''}  ({event['stage']}, {source}, {by})")
            show_facts(event["facts"])
    if len(jobs) > SHOWN:
        print(f"\n{len(jobs) - SHOWN} more jobs match. Add words from the title to narrow it down")


def get_prompt(db, version):
    row = db.execute("SELECT * FROM prompts WHERE prompt_version = ?", (version,)).fetchone()
    if not row:
        sys.exit(f"The wording of prompt {version} was not saved")
    return row


def show_prompt(db, versions):
    prompts = [get_prompt(db, version) for version in versions]
    if len(prompts) == 1:
        print(f"Prompt {versions[0]}, first used {local(prompts[0]['first_used']):%Y-%m-%d %H:%M}\n\n{prompts[0]['wording']}")
        return
    print(f"What changed from prompt {versions[0]} to {versions[1]} (- is old, + is new)\n")
    for line in difflib.ndiff(*[prompt["wording"].splitlines() for prompt in prompts]):
        if line[0] in "+-":
            print(line)


def main():
    words_given = sys.argv[1:]
    if not DB_PATH.exists():
        sys.exit("No runs saved yet")
    db = connect()
    if not words_given:
        show_list(db)
    elif len(words_given) == 1 and words_given[0].isdigit():
        show_run(db, int(words_given[0]))
    elif len(words_given) == 3 and words_given[0] == "compare" and all(word.isdigit() for word in words_given[1:]):
        compare(db, int(words_given[1]), int(words_given[2]))
    elif len(words_given) >= 2 and words_given[0] == "job":
        show_job(db, " ".join(words_given[1:]).split())
    elif len(words_given) in (2, 3) and words_given[0] == "prompt":
        show_prompt(db, words_given[1:])
    else:
        sys.exit("usage: python -m shared.show_runs [RUN], or with: compare RUN RUN, job WORDS, prompt CODE, prompt CODE CODE")


if __name__ == "__main__":
    main()