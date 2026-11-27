from tracker.fetcher import fetch_recent_emails

emails = fetch_recent_emails(days=3, limit=20)
print(len(emails), "emails\n")

for e in emails:
    print(f"{e['date']:%m/%d} | {e['sender']} | {e['subject']}")

print("\nFirst email body preview:")
print(emails[0]["message_id"])
print(emails[0]["body"][:400])