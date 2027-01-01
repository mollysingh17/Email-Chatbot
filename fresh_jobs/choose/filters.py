import math
import re
import tomllib
import unicodedata
from functools import lru_cache

import geonamescache

from fresh_jobs.store import SETTINGS

RULES_PATH = SETTINGS / "filters.toml"
TEAM_MANAGER = re.compile(r"\bmanagers?\b", re.I)
CANADA = re.compile(r"canada|ontario|british columbia|alberta|qu[e\u00e9]bec|manitoba|saskatchewan|nova scotia|new brunswick|newfoundland", re.I)
STATE_CODE = re.compile(r"[A-Z]{2}")
REMOTE_WORD = re.compile(r"\bremote\b", re.I)
WORKDAY_PLACE = re.compile(r"^\s*([A-Z]{2})-([A-Z0-9]{2,3})-([^,\-]+)(?:-[^,]*)?$")
WORKDAY_ADDRESS = re.compile(r"\s*~[^;]*")
WORKDAY_STATE_PLACE = re.compile(r"^\s*United States(?: of America)?\s*-\s*([A-Za-z .]+?)\s*-\s*(.+)$", re.I)
STREET = re.compile(r"^\s*\d+\s.*?\b(st|street|ave|avenue|blvd|rd|road|way|dr|drive|pkwy|parkway|ln|lane|pl|place|ct|court|hwy|highway)\b\.?", re.I)
TRAILING_STATE = re.compile(r"[\s,]+([A-Z]{2})\s*$")
COUNTRY_ENDING = re.compile(r"(?:\s+\d{5}(?:-\d{4})?)?(?:[\s,(-]+(?:USA|US|United States(?: of America)?)\)?)?\s*$", re.I)
COUNTRY_PREFIX = re.compile(r"^\s*(USA|US|United States(?: of America)?)\s*-\s*", re.I)
LEADING_CODE = re.compile(r"^\s*([A-Z]{2,3})\s*[-:,]\s*(?!remote|virtual)\S", re.I)
LEADING_NAME = re.compile(r"^\s*([A-Za-z ]+?)\s+-\s+\S")
PLACE_PARTS = re.compile(r"[,:()]|\s-\s|(?<=[a-z])-(?=[A-Z])|\s-|-\s")
PLACE_EXTRAS = re.compile(r"\b(area|city|campus|office|plant|site|hub|remote|region)\b|\b[a-z]*-?\d[\w-]*", re.I)
NON_LATIN = re.compile(r"[\u0400-\u04ff\u0590-\u06ff\u0e00-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
LETTERS = str.maketrans({"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "ß": "ss", "ı": "i"})
US_CODES = {"USA", "PRI", "GUM", "VIR", "ASM", "MNP", "UMI", "US", "PR", "GU", "VI", "AS", "MP", "UM"}
UNCLEAR_CODES = {"IT", "HR", "SE", "SA", "ST", "NO", "SO", "PHL"}
HUBS = [
    ("NYC", 1, 40.7128, -74.0060, 15),
    ("NYC commute (check)", 2, 40.7128, -74.0060, 25),
    ("SF Bay", 2, 37.7749, -122.4194, 35),
    ("SF Bay", 2, 37.3382, -121.8863, 25),
    ("SoCal", 2, 34.0522, -118.2437, 40),
    ("SoCal", 2, 32.7157, -117.1611, 40),
    ("SoCal", 2, 33.6846, -117.8265, 25),
    ("DC area", 2, 38.9072, -77.0369, 40),
]
SPLIT_LOCATIONS = re.compile(r"[;\u2022|/]|(?!(?<=[,-])(?-i:OR)\b|(?<=,\s)(?-i:OR)\s*(?:$|[;\u2022|/,(\d-]|or\b|and\b))\bor\b|\band\b", re.I)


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
        "seen_titles": {},
        "seen_places": {},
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


@lru_cache(maxsize=1)
def state_codes():
    return {plain(state["name"]): code for code, state in geonamescache.GeonamesCache().get_us_states().items()}


def short_state(piece):
    return state_codes().get(plain(piece), piece)


def tidy_place(segment):
    match = WORKDAY_STATE_PLACE.match(segment)
    if match and plain(match.group(1)) in state_codes():
        return f"{match.group(2).strip()}, {short_state(match.group(1))}"
    match = WORKDAY_PLACE.match(segment)
    if not match:
        return segment
    country, state, city = match.groups()
    if country == "XX":
        return "Undisclosed"
    city = city.strip().title()
    if country == "US":
        return f"{city}, {state}"
    return f"{city}, abroad ({country})"


def plain(text):
    return unicodedata.normalize("NFKD", text.translate(LETTERS)).encode("ascii", "ignore").decode().lower().strip()


@lru_cache(maxsize=1)
def city_index():
    index = {}
    for city in geonamescache.GeonamesCache(min_city_population=5000).get_cities().values():
        name = plain(city["name"])
        if name:
            index.setdefault(name, []).append(city)
    return index


def miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(math.radians, (lat1, lon1, lat2, lon2))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3959 * 2 * math.asin(math.sqrt(a))


@lru_cache(maxsize=1)
def state_ending():
    names = "|".join(sorted((re.escape(state["name"]) for state in geonamescache.GeonamesCache().get_us_states().values()), key=len, reverse=True))
    return re.compile(rf",\s*({names})(?:,?\s*(?:US|USA|United States(?: of America)?))?\s*$", re.I)


@lru_cache(maxsize=1)
def country_names():
    countries = geonamescache.GeonamesCache().get_countries().values()
    return {plain(c["name"]) for c in countries if c["iso"] not in US_CODES} | {"uk"}


@lru_cache(maxsize=1)
def state_names():
    return {plain(state["name"]) for state in geonamescache.GeonamesCache().get_us_states().values()}


def lookup_place(segment):
    match = TRAILING_STATE.search(segment)
    state = match.group(1) if match else None
    name = plain((segment[:match.start()] if match else segment).split(",")[0])
    if len(name) < 3 or name in state_names():
        return None
    cities = city_index().get(name, [])
    if state:
        cities = [c for c in cities if c["countrycode"] == "US" and c["admin1code"] == state]
    if not cities:
        return None
    us_cities = [c for c in cities if c["countrycode"] == "US"]
    biggest = max(cities, key=lambda c: c["population"])
    if not us_cities or biggest["population"] >= 10 * max(c["population"] for c in us_cities):
        return "Outside US", None
    city = max(us_cities, key=lambda c: c["population"])
    for area, rank, lat, lon, radius in HUBS:
        if miles(city["latitude"], city["longitude"], lat, lon) <= radius:
            return area, rank
    return "Other US", 4


@lru_cache(maxsize=1)
def foreign_codes():
    countries = geonamescache.GeonamesCache().get_countries()
    codes = set(countries) | {c["iso3"] for c in countries.values()} | {"UK"}
    states = set(geonamescache.GeonamesCache().get_us_states())
    return codes - states - US_CODES - UNCLEAR_CODES


@lru_cache(maxsize=1)
def us_city_names():
    cities = geonamescache.GeonamesCache(min_city_population=500).get_cities().values()
    return {plain(c["name"]) for c in cities if c["countrycode"] in US_CODES}


@lru_cache(maxsize=1)
def foreign_city_names():
    names = set()
    for city in geonamescache.GeonamesCache(min_city_population=5000).get_cities().values():
        if city["countrycode"] in US_CODES or city["population"] < 15000:
            continue
        names.add(plain(city["name"]))
        if city["population"] >= 100000:
            names.update(plain(other) for other in city["alternatenames"])
    return {name for name in names if len(name) >= 5} - us_city_names() - state_names()


@lru_cache(maxsize=None)
def clearly_abroad(segment):
    code = LEADING_CODE.match(segment)
    if code and code.group(1) in foreign_codes():
        return True
    country = LEADING_NAME.match(segment)
    if country and plain(country.group(1)) in country_names() - state_names() - us_city_names():
        return True
    if NON_LATIN.search(segment) and not re.search(r"[A-Za-z]", segment):
        return True
    if TRAILING_STATE.search(segment) and TRAILING_STATE.search(segment).group(1) in state_codes().values():
        return False
    parts = [plain(part) for part in PLACE_PARTS.split(segment)]
    parts += [plain(PLACE_EXTRAS.sub(" ", part)) for part in PLACE_PARTS.split(segment)]
    if any(part in us_city_names() or part in state_names() for part in parts):
        return False
    return any(part in foreign_city_names() or part in country_names() for part in parts)


@lru_cache(maxsize=1)
def canadian_cities():
    cities = geonamescache.GeonamesCache(min_city_population=15000).get_cities().values()
    names = {plain(city["name"]) for city in cities if city["countrycode"] == "CA"}
    names -= {plain(city["name"]) for city in cities if (city["countrycode"], city["admin1code"]) == ("US", "CA")}
    return re.compile(rf"\b(?:{'|'.join(sorted(map(re.escape, names), key=len, reverse=True))})\b")


def in_canada(segment):
    return bool(CANADA.search(segment) or canadian_cities().search(plain(segment)))


def is_bare_remote(rules, segment):
    rest = REMOTE_WORD.sub(" ", segment).strip(" -:,()")
    return bool(rest) and match_area(rules, rest) is None and not first_hit(rules["us_words"], segment)


def check_location(rules, location):
    location = WORKDAY_ADDRESS.sub("", location or "").strip()
    if not location or first_hit(rules["unknown"], location):
        return "Unknown", 9
    best = None
    saw_foreign = False
    for segment in SPLIT_LOCATIONS.split(location):
        segment = tidy_place(segment.strip())
        if COUNTRY_PREFIX.match(segment) and TRAILING_STATE.search(segment):
            segment = COUNTRY_PREFIX.sub("", segment)
        pieces = [STREET.sub("", p).strip() for p in segment.split(",")]
        segment = ", ".join(p for p in pieces if p)
        if not segment:
            continue
        ending = state_ending().search(segment)
        named = f"{segment[:ending.start()]}, {short_state(ending.group(1))}" if ending else COUNTRY_ENDING.sub("", segment, count=1)
        state = TRAILING_STATE.search(named)
        place = lookup_place(named) if state and state.group(1) in state_codes().values() else None
        us_city = bool(place) and place[1] is not None
        california = bool(state) and state.group(1) == "CA" and not in_canada(segment)
        if not us_city and not first_hit(rules["us_words"], segment) and clearly_abroad(segment):
            saw_foreign = True
            continue
        foreign = (
            not us_city
            and not california
            and bool(first_hit(rules["foreign"], segment))
            and not first_hit(rules["us_states"], segment)
            and not first_hit(rules["us_words"], segment)
        )
        if foreign:
            saw_foreign = True
        pieces = [p.strip() for p in segment.split(",")]
        candidates = [] if foreign else [segment]
        if foreign and any(plain(p) in country_names() for p in pieces):
            pieces = []
        for index, piece in enumerate(pieces):
            if first_hit(rules["foreign"], piece) or (index > 0 and STATE_CODE.fullmatch(piece)):
                continue
            candidates.append(piece)
        found = None
        if us_city:
            candidates = []
            found = place
        for candidate in candidates:
            area = match_area(rules, candidate)
            if area and foreign and area[0] == "Remote US" and not first_hit(rules["us_words"], candidate):
                continue
            if area and (found is None or area[1] < found[1]):
                found = area
        if found is None and not foreign and first_hit(rules["us_words"], segment):
            found = ("Remote US", 3)
        if found and found[0] == "Remote US" and not first_hit(rules["us_words"], segment):
            place = lookup_place(REMOTE_WORD.sub(" ", segment).strip(" -:,()"))
            if place and place[1] is None:
                found = None
                saw_foreign = True
        if not foreign and (found is None or found[1] >= 4):
            place = lookup_place(named)
            if place and place[1] is None and found is None:
                saw_foreign = True
            elif place and place[1] is not None and (found is None or place[1] < found[1]):
                found = place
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


def remembered(answers, check, rules, text):
    if text not in answers:
        answers[text] = check(rules, text)
    return answers[text]


def title_answer(rules, title):
    verdict, reason = check_title(rules, title)
    return verdict, reason, bool(first_hit(rules["title"]["early"], title))


def classify(rules, job):
    verdict, reason, early = remembered(rules["seen_titles"], title_answer, rules, job["title"])
    area, rank = remembered(rules["seen_places"], check_location, rules, job["location"])
    if verdict != "drop":
        if rank is None:
            verdict, reason = "drop", "outside US"
        elif area == "Unknown" and verdict == "keep":
            verdict, reason = "flag", "location unknown, check posting"
    return {"verdict": verdict, "reason": reason, "area": area, "rank": rank or 99, "early": early}
