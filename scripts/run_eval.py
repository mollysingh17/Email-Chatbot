import json
from tracker.classifier import classify, MODEL
from tracker.triage import might_be_application_update

IGNORE = {"job_alert", "not_job"}


def action(category):
    return "ignore" if category in IGNORE else category


with open("evals/emails.json", encoding="utf-8") as f:
    cases = json.load(f)

exact = 0
correct_action = 0
mistakes = []
for i, case in enumerate(cases, 1):
    print(f"  {i}/{len(cases)}", end="\r")
    expected = case["expected"]
    if might_be_application_update(case):
        got = classify(case)
    else:
        got = {"category": "not_job", "company": "", "filtered": True}
    company_ok = expected["company"].lower() in got["company"].lower()
    if got["category"] == expected["category"] and company_ok:
        exact += 1
    if action(got["category"]) == action(expected["category"]) and company_ok:
        correct_action += 1
    else:
        note = " (filtered out)" if got.get("filtered") else ""
        mistakes.append(f"got {got['category']:<20} expected {expected['category']:<20} "
                        f"{case['subject'][:50]}{note}")

print(f"Model: {MODEL}")
print(f"Exact labels:   {exact}/{len(cases)}")
print(f"Correct action: {correct_action}/{len(cases)}")
print("\nMistakes that matter:")
for m in mistakes:
    print("  " + m)