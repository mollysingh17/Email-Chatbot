import re
import tomllib
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent.parent / "filters.toml"
SPLIT_LOCATIONS = re.compile(r"[;\u2022|/]|\bor\b|\band\b", re.I)


def compile_all(patterns):
    return [re.compile(p, re.I) for p in patterns]


def load_rules(path=RULES_PATH):
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return {
        "title": {key: compile_all(value) for key, value in raw["title"].items()},
        "foreign": compile_all(raw["foreign"]["patterns"]),
        "unknown": compile_all(raw["unknown"]["patterns"]),
        "us_words": compile_all(raw["us_words"]["patterns"]),
        "locations": [(t["name"], t["rank"], compile_all(t["patterns"])) for t in raw["locations"]],
    }


def first_hit(patterns, text):
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            return match.group(0).strip()
    return None


def check_title(rules, title):
    t = rules["title"]
    cleaned = title
    for pattern in t["ignore"]:
        cleaned = pattern.sub(" ", cleaned)
    hit = first_hit(t["drop_always"], cleaned) or first_hit(t["drop_job"], cleaned)
    if hit:
        return "drop", f"title: {hit}"
    if first_hit(t["intern"], cleaned):
        if first_hit(t["grad"], cleaned):
            return "flag", "internship, maybe open to grads"
        return "drop", "internship"
    is_role = bool(first_hit(t["roles"], title))
    is_program = bool(first_hit(t["programs"], title))
    is_tech = bool(first_hit(t["tech_nouns"], cleaned))
    is_techish = is_tech or bool(first_hit(t["tech_words"], cleaned))
    hit = first_hit(t["drop_function"], cleaned)
    if hit and not (is_role or is_program or is_tech):
        return "drop", f"title: {hit}"
    hit = first_hit(t["soft_drop"], cleaned)
    if hit and not (is_role or is_program or is_techish):
        return "drop", f"title: {hit}"
    hit = first_hit(t["unsure"], cleaned)
    if hit:
        return "flag", f"unclear from title ({hit})"
    if is_role:
        hit = first_hit(t["flag"], cleaned)
        if hit:
            return "flag", f"level {hit}, check years"
        return "keep", None
    if is_program:
        return "flag", "early career program, check it's tech"
    return "flag", "not a clear match, AI decides"


def match_area(rules, text):
    for name, rank, patterns in rules["locations"]:
        if first_hit(patterns, text):
            return name, rank
    return None


def check_location(rules, location):
    location = (location or "").strip()
    if not location or first_hit(rules["unknown"], location):
        return "Unknown", 9
    best = None
    for segment in SPLIT_LOCATIONS.split(location):
        foreign = bool(first_hit(rules["foreign"], segment))
        if foreign:
            pieces = [p for p in segment.split(",") if not first_hit(rules["foreign"], p)]
        else:
            pieces = [segment]
        for piece in pieces:
            area = match_area(rules, piece.strip())
            if area and foreign and area[0] == "Remote US" and not first_hit(rules["us_words"], piece):
                continue
            if area and (best is None or area[1] < best[1]):
                best = area
    return best or ("Outside US", None)


def classify(rules, job):
    verdict, reason = check_title(rules, job["title"])
    area, rank = check_location(rules, job["location"])
    if verdict != "drop":
        if rank is None:
            verdict, reason = "drop", "outside US"
        elif area == "Unknown" and verdict == "keep":
            verdict, reason = "flag", "location unknown, check posting"
        elif rank >= 4 and verdict == "keep":
            verdict, reason = "flag", f"{area}, strong fit only"
    early = bool(first_hit(rules["title"]["early"], job["title"]))
    return {"verdict": verdict, "reason": reason, "area": area, "rank": rank or 99, "early": early}