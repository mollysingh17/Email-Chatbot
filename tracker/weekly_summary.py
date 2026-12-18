import os
import argparse
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from dotenv import load_dotenv
from tracker import state

load_dotenv()


def build_summary(db, days):
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    changes = db.execute(
        "SELECT * FROM changes WHERE changed_at >= ? ORDER BY changed_at", (since,)).fetchall()
    pending = state.pending_proposals(db)
    if not changes and not pending:
        return None, None

    subject = f"Job tracker weekly: {len(changes)} updated, {len(pending)} to review"
    lines = []
    if changes:
        lines.append(f"Updated in Notion in the last {days} days:")
        for c in changes:
            lines.append(f"  {c['company']}: {c['old_status']} -> {c['new_status']} ({c['source']}, {c['changed_at'][:10]})")
        lines.append("")
    if pending:
        lines.append("Waiting for your review:")
        for p in pending:
            target = p["new_status"] or "no suggestion"
            lines.append(f"  {p['company']}: {p['current_status'] or '(no row)'} -> {target}   because: {p['reason']}")
            lines.append(f"      email: {p['subject']}")
        lines.append("")
        lines.append("Run `python -m tracker.review` to go through them.")
    return subject, "\n".join(lines)


def send(subject, body):
    address = os.getenv("GMAIL_ADDRESS")
    msg = EmailMessage()
    msg["From"] = address
    msg["To"] = address
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(address, os.getenv("GMAIL_APP_PASSWORD"))
        server.send_message(msg)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--print", action="store_true", dest="print_only")
    args = parser.parse_args()

    db = state.connect()
    subject, body = build_summary(db, args.days)
    if subject is None:
        print("Nothing changed and nothing to review. No email sent.")
        return
    print(subject + "\n\n" + body)
    if args.print_only:
        print("\n(preview only, no email sent)")
        return
    send(subject, body)
    print("\nSummary emailed.")


if __name__ == "__main__":
    main()