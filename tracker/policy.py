NEXT_ROUND = {
    "Prospect": "Round 1",
    "Applied": "Round 1",
    "No Response": "Round 1",
    "OA": "Round 1",
    "Round 1": "Round 2",
    "Round 2": "Round 3",
    "Round 3": "Final Round",
}

REJECTED_AFTER = {
    "Prospect": "Rejected",
    "Applied": "Rejected",
    "No Response": "Rejected",
    "OA": "Rejected after OA",
    "Round 1": "Rejected after Round 1",
    "Round 2": "Rejected after Round 2",
    "Round 3": "Rejected after Round 3",
    "Final Round": "Rejected after Final Round",
}


def is_final(status):
    return status.startswith("Rejected") or status == "Offer"


def decision(action, reason, row=None, new_status=None):
    return {"action": action, "reason": reason, "row": row, "new_status": new_status}


def decide(classification, match):
    category = classification["category"]
    row = match["row"]

    if category in ("job_alert", "not_job"):
        return decision("ignore", "not an application update")

    if category == "application_received":
        if match["result"] == "no_match":
            return decision("review", "new application, no row in tracker yet", new_status="Applied")
        return decision("ignore", "application already in tracker", row)

    if match["result"] == "no_match":
        return decision("review", "could not find this company in the tracker")
    if match["result"] == "ambiguous":
        return decision("review", "several rows match this company")

    status = row["status"]
    if is_final(status):
        return decision("ignore", f"row is already final ({status})", row)

    if category == "rejection":
        new_status = REJECTED_AFTER.get(status, "Rejected")
        if classification["evidence_found"] and match["score"] >= 0.9:
            return decision("auto", "clear rejection, strong match", row, new_status)
        return decision("review", "rejection, but evidence or match is weak", row, new_status)

    if category == "next_round":
        return decision("review", "possible next round", row, NEXT_ROUND.get(status, status))

    if category == "assessment":
        return decision("review", "online assessment", row, "OA" if status in ("Prospect", "Applied", "No Response") else status)

    if category == "offer":
        return decision("review", "possible offer", row, "Offer")

    return decision("review", f"unknown category {category}", row)