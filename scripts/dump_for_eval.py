import json
from tracker.fetcher import fetch_recent_emails
from tracker.triage import might_be_application_update
from tracker.classifier import classify

emails = fetch_recent_emails(days=30, limit=300)
cases = []
for e in emails:
    if not might_be_application_update(e):
        continue
    r = classify(e)
    cases.append({
        "sender": e["sender"],
        "subject": e["subject"],
        "body": e["body"],
        "expected": {"category": r["category"], "company": r["company"]},
    })
    print(len(cases), r["category"], e["subject"][:60])

with open("evals/to_label.json", "w", encoding="utf-8") as f:
    json.dump(cases, f, indent=2, ensure_ascii=False)
print(f"\nSaved {len(cases)} emails to evals/to_label.json")