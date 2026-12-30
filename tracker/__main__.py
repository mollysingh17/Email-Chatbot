import os
import json
import argparse
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from tracker import state
from tracker.gmail import fetch_recent_emails
from tracker.classify import classify, is_job_alert, might_be_application_update, read_alert, MODEL, uses_claude
from tracker.rules import find_row, decide
from tracker.notion_store import list_applications, update_status, create_application


def check_model():
    if uses_claude():
        return
    import ollama
    try:
        ollama.list()
    except Exception:
        raise SystemExit("Ollama is not running. Open the Ollama app and try again.")


def collect_alert(db, email, dry_run):
    jobs = read_alert(email)
    print(f"ALERT   {len(jobs)} jobs in: {email['subject'].strip()[:60]}")
    for job in jobs:
        print(f"        {job['title']} | {job['company']} | {job['place'] or '(no place)'} | {job['link'] or '(no link)'}")
    if not dry_run:
        state.save_alert(db, email, jobs)


def run(days, dry_run):
    check_model()
    db = state.connect()
    apps = list_applications()
    emails = fetch_recent_emails(days=days)
    emails.sort(key=lambda e: e["date"].timestamp())

    waiting = {p["page_id"]: p["new_status"] for p in state.pending_proposals(db)
               if p["page_id"] and p["new_status"]}
    counts = {"skipped": 0, "filtered": 0, "auto": 0, "review": 0, "ignore": 0, "alert": 0, "error": 0}
    print(f"Model: {MODEL} | {len(emails)} emails from the last {days} days"
          f"{' | DRY RUN, nothing will be saved' if dry_run else ''}\n")

    for e in emails:
        mid = e["message_id"]
        alert = is_job_alert(e)
        if not mid or (state.alert_saved(db, mid) if alert else state.already_processed(db, mid)):
            counts["skipped"] += 1
            continue

        if alert:
            try:
                collect_alert(db, e, dry_run)
                counts["alert"] += 1
            except Exception as err:
                counts["error"] += 1
                print(f"ERROR   {e['subject'][:60]}\n        {err} (will retry next run)")
            continue

        if not might_be_application_update(e):
            counts["filtered"] += 1
            if not dry_run:
                state.mark_processed(db, mid, e["subject"], "", "filtered", "did not pass filter")
            continue

        try:
            c = classify(e)
            m = find_row(c["company"], c["role"], e["sender"], apps)
            row_id = m["row"]["id"] if m["row"] else None
            if row_id in waiting and c["category"] == "rejection":
                m = {**m, "row": {**m["row"], "status": waiting[row_id]}}
            d = decide(c, m)
            if row_id in waiting and d["action"] == "auto":
                d = {**d, "action": "review",
                     "reason": f"you haven't reviewed the earlier suggestion ({waiting[row_id]}) yet"}
            row = d["row"]
            label = f"{c['category']:<20} {(row['company'] if row else c['company'] or '?')[:25]:<25} {e['subject'][:45]}"

            if d["action"] == "auto":
                print(f"AUTO    {label}\n        {row['status']} -> {d['new_status']}")
                if not dry_run:
                    update_status(row["id"], d["new_status"])
                    state.log_change(db, row["id"], row["company"], row["status"], d["new_status"], "auto", mid)
                row["status"] = d["new_status"]

            elif d["action"] == "review":
                current = row["status"] if row else ("(several rows)" if m["result"] == "ambiguous" else "(no row)")
                print(f"REVIEW  {label}\n        {current} -> {d['new_status']}   because: {d['reason']}")
                if row and d["new_status"] and row_id not in waiting:
                    waiting[row_id] = d["new_status"]
                if not dry_run:
                    state.add_proposal(db, mid, row["id"] if row else None,
                                       row["company"] if row else c["company"],
                                       row["role"] if row else c["role"],
                                       row["status"] if row else None, d["new_status"],
                                       d["reason"], e["subject"], c["evidence"],
                                       e["date"].date().isoformat())

            counts[d["action"]] += 1
            if not dry_run:
                state.mark_processed(db, mid, e["subject"], c["category"], d["action"], d["reason"])

        except Exception as err:
            counts["error"] += 1
            print(f"ERROR   {e['subject'][:60]}\n        {err} (will retry next run)")

    print("\nSummary:", ", ".join(f"{k} {v}" for k, v in counts.items()))
    if counts["review"] and not dry_run:
        print("Run `python -m tracker review` to go through the suggestions.")


def show_proposal(p):
    print("\n" + "-" * 70)
    print(f"{p['company']} | {p['role'] or '(role unknown)'}")
    print(f"  {p['current_status'] or '(no row)'} -> {p['new_status'] or '(no suggestion)'}   because: {p['reason']}")
    print(f"  email: {p['subject']}")
    print(f"  quote: {p['evidence'][:200]}")


def approve(db, p, apps_by_id):
    if not p["new_status"]:
        print("  Nothing to apply automatically. Fix this one in Notion by hand.")
        state.resolve_proposal(db, p["id"], "manual")
        return

    if p["page_id"] is None:
        create_application(p["company"], p["role"] or "", p["new_status"], p["email_date"])
        state.log_change(db, None, p["company"], None, p["new_status"], "review", p["message_id"])
        state.resolve_proposal(db, p["id"], "approved")
        print(f"  Added {p['company']} as {p['new_status']}.")
        return

    current = apps_by_id.get(p["page_id"])
    if current is None or current["status"] != p["current_status"]:
        now = current["status"] if current else "deleted"
        print(f"  Skipped: this row changed since the suggestion was made (now {now}).")
        state.resolve_proposal(db, p["id"], "stale")
        return

    update_status(p["page_id"], p["new_status"])
    state.log_change(db, p["page_id"], p["company"], p["current_status"], p["new_status"], "review", p["message_id"])
    state.resolve_proposal(db, p["id"], "approved")
    current["status"] = p["new_status"]
    print(f"  Updated {p['company']}: {p['current_status']} -> {p['new_status']}.")


def review():
    db = state.connect()
    proposals = state.pending_proposals(db)
    if not proposals:
        print("Nothing to review.")
        return

    apps_by_id = {a["id"]: a for a in list_applications()}
    print(f"{len(proposals)} suggestions to review.")

    for p in proposals:
        show_proposal(p)
        answer = input("  [a]pprove  [r]eject  [s]kip  [q]uit: ").strip().lower()
        if answer == "a":
            approve(db, p, apps_by_id)
        elif answer == "r":
            state.resolve_proposal(db, p["id"], "rejected")
            print("  Rejected.")
        elif answer == "q":
            break
        else:
            print("  Skipped, will ask again next time.")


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
        lines.append("Run `python -m tracker review` to go through them.")
    return subject, "\n".join(lines)


def summary(days, print_only):
    db = state.connect()
    subject, body = build_summary(db, days)
    if subject is None:
        print("Nothing changed and nothing to review. No email sent.")
        return
    print(subject + "\n\n" + body)
    if print_only:
        print("\n(preview only, no email sent)")
        return
    address = os.getenv("GMAIL_ADDRESS")
    msg = EmailMessage()
    msg["From"] = address
    msg["To"] = address
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(address, os.getenv("GMAIL_APP_PASSWORD"))
        server.send_message(msg)
    print("\nSummary emailed.")


def action(category):
    return "ignore" if category in ("job_alert", "not_job") else category


def evaluate():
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


def dump_for_labeling(days):
    cases = []
    for e in fetch_recent_emails(days=days, limit=300):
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


def main():
    parser = argparse.ArgumentParser(prog="python -m tracker")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("run", help="read new emails and update Notion")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--dry-run", action="store_true")

    commands.add_parser("review", help="approve or reject suggestions")

    p = commands.add_parser("summary", help="email yourself what changed this week")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--print", action="store_true", dest="print_only")

    p = commands.add_parser("eval", help="score the model on evals/emails.json")
    p.add_argument("--dump", action="store_true", help="save recent emails to evals/to_label.json instead")
    p.add_argument("--days", type=int, default=30)

    args = parser.parse_args()
    if args.command == "run":
        run(args.days, args.dry_run)
    elif args.command == "review":
        review()
    elif args.command == "summary":
        summary(args.days, args.print_only)
    elif args.dump:
        dump_for_labeling(args.days)
    else:
        evaluate()


if __name__ == "__main__":
    main()