from tracker.fetcher import fetch_recent_emails
from tracker.triage import might_be_application_update
from tracker.classifier import classify

USE_FILTER = True

emails = fetch_recent_emails(days=30, limit=300)
candidates = [e for e in emails if might_be_application_update(e)] if USE_FILTER else emails
print(f"{len(emails)} emails fetched, {len(candidates)} passed the filter\n")

for e in candidates:
    r = classify(e)
    print(f"{r['category']:<21} {e['sender'][:30]:<30} {e['subject'][:50]}")
    if r["category"] not in ("not_job", "job_alert"):
        print(f"    company: {r['company']} | role: {r['role']}")
        print(f"    evidence ({'found' if r['evidence_found'] else 'NOT FOUND'}): {r['evidence'][:120]}")