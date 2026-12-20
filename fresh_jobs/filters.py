import re
import tomllib
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent.parent / "filters.toml"
TEAM_MANAGER = re.compile(r"\bmanagers?\b", re.I)
STATE_CODE = re.compile(r"[A-Z]{2}")
REMOTE_WORD = re.compile(r"\bremote\b", re.I)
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
        "us_states": compile_all(raw["us_states"]["patterns"]),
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
    head, comma, rest = cleaned.partition(",")
    if comma and first_hit(t["roles"], head):
        cleaned = head + comma + TEAM_MANAGER.sub(" ", rest)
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


def is_bare_remote(rules, segment):
    rest = REMOTE_WORD.sub(" ", segment).strip(" -:,()")
    return bool(rest) and match_area(rules, rest) is None and not first_hit(rules["us_words"], segment)


def check_location(rules, location):
    location = (location or "").strip()
    if not location or first_hit(rules["unknown"], location):
        return "Unknown", 9
    best = None
    saw_foreign = False
    for segment in SPLIT_LOCATIONS.split(location):
        foreign = (
            bool(first_hit(rules["foreign"], segment))
            and not first_hit(rules["us_states"], segment)
            and not first_hit(rules["us_words"], segment)
        )
        if foreign:
            saw_foreign = True
        pieces = [p.strip() for p in segment.split(",")]
        candidates = [] if foreign else [segment]
        for index, piece in enumerate(pieces):
            if first_hit(rules["foreign"], piece) or (index > 0 and STATE_CODE.fullmatch(piece)):
                continue
            candidates.append(piece)
        found = None
        for candidate in candidates:
            area = match_area(rules, candidate)
            if area and foreign and area[0] == "Remote US" and not first_hit(rules["us_words"], candidate):
                continue
            if area and (found is None or area[1] < found[1]):
                found = area
        if found is None and not foreign and first_hit(rules["us_words"], segment):
            found = ("Remote US", 3)
        if found and found[0] == "Remote US" and is_bare_remote(rules, segment):
            found = ("Remote, place unclear", 3.5)
        if found and (best is None or found[1] < best[1]):
            best = found
    if best and best[0] == "Remote, place unclear":
        return ("Unknown", 9) if saw_foreign else ("Remote US", 3)
    if best:
        return best
    if saw_foreign:
        return "Outside US", None
    return "Unknown", 9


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