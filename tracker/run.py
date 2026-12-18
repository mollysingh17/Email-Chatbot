import argparse
from tracker import state
from tracker.fetcher import fetch_recent_emails
from tracker.triage import might_be_application_update
from tracker.classifier import classify, MODEL, uses_claude
from tracker.matcher import find_row
from tracker.policy import decide
from tracker.notion_store import list_applications, update_status


def check_model():
    if uses_claude():
        return
    import ollama
    try:
        ollama.list()
    except Exception:
        raise SystemExit("Ollama is not running. Open the Ollama app and try again.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    check_model()
    db = state.connect()
    apps = list_applications()
    emails = fetch_recent_emails(days=args.days)
    emails.sort(key=lambda e: e["date"].timestamp())

    waiting = {p["page_id"]: p["new_status"] for p in state.pending_proposals(db)
               if p["page_id"] and p["new_status"]}
    counts = {"skipped": 0, "filtered": 0, "auto": 0, "review": 0, "ignore": 0, "error": 0}
    print(f"Model: {MODEL} | {len(emails)} emails from the last {args.days} days"
          f"{' | DRY RUN, nothing will be saved' if args.dry_run else ''}\n")

    for e in emails:
        mid = e["message_id"]
        if not mid or state.already_processed(db, mid):
            counts["skipped"] += 1
            continue

        if not might_be_application_update(e):
            counts["filtered"] += 1
            if not args.dry_run:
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
                if not args.dry_run:
                    update_status(row["id"], d["new_status"])
                    state.log_change(db, row["id"], row["company"], row["status"], d["new_status"], "auto", mid)
                row["status"] = d["new_status"]

            elif d["action"] == "review":
                print(f"REVIEW  {label}\n        {row['status'] if row else '(no row)'} -> {d['new_status']}   because: {d['reason']}")
                if row and d["new_status"] and row_id not in waiting:
                    waiting[row_id] = d["new_status"]
                if not args.dry_run:
                    state.add_proposal(db, mid, row["id"] if row else None,
                                       row["company"] if row else c["company"],
                                       row["role"] if row else c["role"],
                                       row["status"] if row else None, d["new_status"],
                                       d["reason"], e["subject"], c["evidence"],
                                       e["date"].date().isoformat())

            counts[d["action"]] += 1
            if not args.dry_run:
                state.mark_processed(db, mid, e["subject"], c["category"], d["action"], d["reason"])

        except Exception as err:
            counts["error"] += 1
            print(f"ERROR   {e['subject'][:60]}\n        {err} (will retry next run)")

    print("\nSummary:", ", ".join(f"{k} {v}" for k, v in counts.items()))
    if counts["review"] and not args.dry_run:
        print("Run `python -m tracker.review` to go through the suggestions.")


if __name__ == "__main__":
    main()