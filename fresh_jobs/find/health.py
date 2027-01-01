from statistics import median

from shared import runs

LOOK_BACK = 5
FAILED_IN_A_ROW = 2
SMALL = 5
BIG = 20
FAR_FEWER = 0.25
SHOWN = 20


def read_history(db):
    history = {}
    for row in db.execute("SELECT company, ran_at, SUM(found) AS found, MAX(error) AS error FROM runs "
                          "GROUP BY company, ran_at ORDER BY ran_at DESC"):
        history.setdefault(row["company"], []).append((row["ran_at"], row["found"] or 0, row["error"]))
    return history


def check_company(syncs):
    _, found, error = syncs[0]
    good = [jobs for _, jobs, failed in syncs[1:] if not failed][:LOOK_BACK]
    usual = median(good) if good else 0
    if error:
        in_a_row = next((number for number, sync in enumerate(syncs) if not sync[2]), len(syncs))
        if in_a_row < FAILED_IN_A_ROW:
            return None
        return "failing", usual, f"couldn't be read {in_a_row} syncs in a row, usually {usual:.0f} jobs: {error[:80]}"
    if not found and usual >= SMALL:
        return "empty", usual, f"0 jobs now, usually {usual:.0f}"
    if usual >= BIG and found < usual * FAR_FEWER:
        return "far fewer", usual, f"{found} jobs now, usually {usual:.0f}"
    return None


def check_boards(db, seen_at):
    problems = []
    for company, syncs in read_history(db).items():
        if syncs[0][0] == seen_at and (problem := check_company(syncs)):
            problems.append((company, *problem))
    problems.sort(key=lambda problem: problem[2], reverse=True)
    kinds = [kind for _, kind, _, _ in problems]
    runs.note(boards_failing=kinds.count("failing"), boards_empty=kinds.count("empty"), boards_far_fewer=kinds.count("far fewer"))
    if not problems:
        print("\nBoard check: nothing looks broken")
        return problems
    print(f"\nBoard check: companies to look at, biggest first ({len(problems)} in total)")
    for company, _, _, reason in problems[:SHOWN]:
        print(f"  {company}: {reason}")
    if len(problems) > SHOWN:
        print(f"  and {len(problems) - SHOWN} more")
    return problems