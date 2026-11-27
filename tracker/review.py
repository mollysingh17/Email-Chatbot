from tracker import state
from tracker.notion_store import list_applications, update_status, create_application


def show(p):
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


def main():
    db = state.connect()
    proposals = state.pending_proposals(db)
    if not proposals:
        print("Nothing to review.")
        return

    apps_by_id = {a["id"]: a for a in list_applications()}
    print(f"{len(proposals)} suggestions to review.")

    for p in proposals:
        show(p)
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


if __name__ == "__main__":
    main()