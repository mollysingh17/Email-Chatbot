import re
from difflib import SequenceMatcher

SUFFIXES = {"inc", "llc", "ltd", "corp", "corporation", "co", "company", "group",
            "technologies", "labs", "ai", "hq", "the"}

HIRING_SOFTWARE = ("greenhouse", "lever", "ashbyhq", "myworkday", "workday", "smartrecruiters",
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
    if any(s in domain for s in HIRING_SOFTWARE):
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