import re
from difflib import SequenceMatcher

SUFFIXES = {"inc", "llc", "ltd", "corp", "corporation", "co", "company", "group",
            "technologies", "labs", "ai", "hq", "the"}

EMAIL_HOSTS = ("greenhouse", "lever", "ashbyhq", "myworkday", "workday", "smartrecruiters",
                   "icims", "jobvite", "taleo", "bamboohr", "gmail", "outlook", "linkedin")


def clean_name(name):
    words = re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()
    kept = [w for w in words if w not in SUFFIXES]
    return " ".join(kept or words)


def name_variants(name):
    return [clean_name(part) for part in re.split(r"[/|]", name) if clean_name(part)]


def sender_domain(sender):
    match = re.search(r"@([\w.-]+)", sender or "")
    if not match:
        return ""
    domain = match.group(1).lower()
    if any(s in domain for s in EMAIL_HOSTS):
        return ""
    parts = domain.split(".")
    return parts[-2] if len(parts) >= 2 else ""


def similarity(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 4 and len(b) >= 4 and (a in b or b in a):
        return 0.9
    if a.replace(" ", "") == b.replace(" ", ""):
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


def company_score(email_company, sender, tracker_company):
    email_names = name_variants(email_company)
    domain = sender_domain(sender)
    if domain:
        email_names.append(domain)
    tracker_names = name_variants(tracker_company)
    return max((similarity(e, t) for e in email_names for t in tracker_names), default=0.0)


def role_score(email_role, tracker_role):
    return SequenceMatcher(None, clean_name(email_role), clean_name(tracker_role)).ratio() if email_role else 0.0


def find_row(email_company, email_role, sender, applications):
    scored = [(company_score(email_company, sender, a["company"]), a) for a in applications]
    candidates = [a for score, a in scored if score >= 0.8]
    top = max((score for score, a in scored), default=0.0)

    if not candidates:
        return {"result": "no_match", "row": None, "candidates": [], "score": top}
    if len(candidates) == 1:
        return {"result": "match", "row": candidates[0], "candidates": candidates, "score": top}

    ranked = sorted(candidates, key=lambda a: role_score(email_role, a["role"]), reverse=True)
    best = role_score(email_role, ranked[0]["role"])
    second = role_score(email_role, ranked[1]["role"])
    if best >= 0.6 and best - second >= 0.15:
        return {"result": "match", "row": ranked[0], "candidates": candidates, "score": top}
    return {"result": "ambiguous", "row": None, "candidates": candidates, "score": top}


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
