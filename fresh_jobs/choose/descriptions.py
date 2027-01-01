import html
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache

import geonamescache
import requests

from fresh_jobs.find.boards import GEM, SMARTRECRUITERS, WORKDAY_DELAY, WORKFORCENOW, Eightfold, amazon_search, apple_page, applytojob_feed, ashby_page, bamboohr_job, careersite_job, csod_list, fetch, get, google_job, ibm_list, jobvite_page, load_watchlist, myjobs_list, oracle_api, pause, paylocity_page, rippling_job, successfactors_jobs, tiktok_list, ultipro_job, workday_api, workday_request, workday_session
from fresh_jobs.find.lists import LISTED, NOT_CHECKED, Gone, brassring_text, read_pages
from fresh_jobs.choose.filters import TRAILING_STATE, check_location, first_hit, load_rules, plain
from fresh_jobs.choose.picks import final_picks
from fresh_jobs.store import connect, save_description, save_judgment
from shared import runs

MAX_CHARS = 8000
DESCRIBE_WORKERS = 6
TAG = re.compile(r"<[^>]+>")
BREAK = re.compile(r"<\s*(br|/p|/li|/h[1-6]|/div|/ul)\s*/?>", re.I)
BULLET = re.compile(r"<\s*li[^>]*>", re.I)
SPACES = re.compile(r"[ \t\u00a0]+")
PICTURE = re.compile(r"\[?data:image/[^\]\s]*\]?")
BLANKS = re.compile(r"\n{3,}")
US_COUNTRIES = {"united states of america", "united states", "puerto rico", "guam"}


def to_text(markup):
    text = html.unescape(markup or "")
    text = BULLET.sub("\n- ", text)
    text = BREAK.sub("\n", text)
    text = html.unescape(TAG.sub(" ", text))
    lines = [SPACES.sub(" ", line).strip() for line in text.splitlines()]
    return BLANKS.sub("\n\n", "\n".join(lines)).strip()[:MAX_CHARS]


def greenhouse_text(token, job_id):
    data = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job_id}")
    return to_text(data.get("content"))


def lever_text(token, job_id):
    job = get(f"https://api.lever.co/v0/postings/{token}/{job_id}?mode=json")
    parts = [job.get("descriptionPlain") or ""]
    for block in job.get("lists") or []:
        parts.append(block.get("text") or "")
        parts.append(to_text(block.get("content")))
    parts.append(job.get("additionalPlain") or "")
    return PICTURE.sub("", "\n\n".join(p.strip() for p in parts if p and p.strip())).strip()[:MAX_CHARS]


def ashby_page_text(token, job_id):
    posting = ashby_page(f"{token}/{job_id}")[0].get("posting")
    if not posting:
        raise ValueError("not on the board anymore")
    return to_text(posting["descriptionHtml"])


def ashby_texts(token):
    try:
        data = get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
    except requests.HTTPError as error:
        if error.response.status_code != 404:
            raise
        return None
    return {
        job["id"]: PICTURE.sub("", job.get("descriptionPlain") or to_text(job.get("descriptionHtml"))).strip()[:MAX_CHARS]
        for job in data.get("jobs", [])
    }


def workable_texts(token):
    jobs = get(f"https://apply.workable.com/api/v1/widget/accounts/{token}?details=true", timeout=60)["jobs"]
    return {job["shortcode"]: to_text(job["description"]) for job in jobs}


def applytojob_texts(token):
    return {job["id"]: to_text(job["description"]) for job in applytojob_feed(token)}


def breezy_texts(token):
    return {job["id"]: to_text(job.get("description")) for job in get(f"https://{token}.breezy.hr/json?verbose=true", 60)}


def myjobs_texts(token):
    return {f"{token}:{job['reqId']}": to_text(f"{job.get('jobDescription') or ''}<br>{job.get('jobQualifications') or ''}")
            for job in myjobs_list(token)}


def rippling_text(token, job_id):
    parts = rippling_job(token, job_id)["description"]
    return "\n\n".join(text for text in (to_text(parts.get("role")), to_text(parts.get("company"))) if text)[:MAX_CHARS]


def bamboohr_text(token, job_id):
    return to_text(bamboohr_job(token, job_id)["description"])


def workforcenow_text(token, job_id):
    return to_text(get(f"{WORKFORCENOW}/{job_id.split(':')[1]}?cid={token}&lang=en_US&locale=en_US").get("requisitionDescription"))


def paylocity_text(token, job_id):
    page = paylocity_page(f"Details/{job_id}")
    start = page.find('<div class="job-preview-details')
    if start < 0:
        raise ValueError("not on the board anymore")
    return to_text(re.sub(r"(?s)<(script|style).*?</\1>", " ", page[start:].split("<footer")[0]))


def gem_texts(token):
    return {job["id"]: to_text(job.get("content")) for job in get(f"{GEM}/{token}/job_posts/", 60)}


def successfactors_texts(host):
    return {f"{host}:{number}": to_text(text) for _, text, _, number, _ in successfactors_jobs(host)}


def jobvite_text(token, job_id):
    page = jobvite_page(token, job_id)
    start = page.find('class="jv-job-detail-description')
    if start < 0:
        raise ValueError("not on the board anymore")
    return to_text("<" + re.split(r"<[^<>]*jv-job-detail-bottom-actions|<footer", page[start:])[0])


def csod_texts(token):
    return {job_id: to_text(job["externalDescription"]) for job_id, job in csod_list(token).items()}


def ibm_texts(country):
    return {job_id: to_text(job["body"]) for job_id, job in ibm_list(country).items()}


@lru_cache(maxsize=None)
def google_text(sitemap, job_id):
    job = google_job(job_id)
    return to_text("<p>".join(part[1] for part in (job[10], job[3], job[4]) if part))


def apple_text(country, job_id):
    job = apple_page(f"details/{job_id}")["jobDetails"]["jobsData"]
    parts = [job.get("jobSummary"), job.get("description"), "Minimum qualifications", job.get("minimumQualifications"),
             "Preferred qualifications", job.get("preferredQualifications")]
    return to_text("\n\n".join(part for part in parts if part))


def tiktok_texts(token):
    return {number: to_text(f"{job['description']}\n\nQualifications\n{job['requirement']}") for number, job in tiktok_list(token).items()}


def careersite_text(sitemap, job_id):
    return to_text(html.unescape(careersite_job(job_id)["description"]))


def smartrecruiters_text(company, job_id):
    parts = get(f"{SMARTRECRUITERS}/{company}/postings/{job_id}")["jobAd"]["sections"]
    parts = [parts.get(name) or {} for name in ("jobDescription", "qualifications", "additionalInformation", "companyDescription")]
    return to_text("".join(f"<p>{part.get('title') or ''}</p>{part['text']}<p></p>" for part in parts if part.get("text")))


def ultipro_text(token, job_id):
    return to_text(ultipro_job(token, job_id)["Description"])


def brassring_page_text(token, job_id):
    host, partner, site = token.split("|")
    number = job_id.split(":")[1]
    page = fetch(f"https://{host}/TGnewUI/Search/home/HomeWithPreLoad?partnerid={partner}&siteid={site}&PageType=JobDetails&jobid={number}", 60).text
    return to_text(brassring_text(page))


def cities_in(country):
    world = geonamescache.GeonamesCache()
    codes = {c["iso"] for c in world.get_countries().values() if plain(c["name"]) == plain(country)}
    names = set()
    for city in world.get_cities().values():
        if city["countrycode"] in codes:
            names.add(plain(city["name"]))
            names.update(plain(other) for other in city["alternatenames"])
    return names


def names_us_place(rules, place, country):
    if first_hit(rules["us_words"], place) or TRAILING_STATE.search(place):
        return check_location(rules, place)[1] is not None
    if plain(place.split(",")[0]) in cities_in(country):
        return False
    area, rank = check_location(rules, place)
    return rank is not None and area not in ("Unknown", "Remote US")


def workday_country(rules, info):
    country = ((info.get("country") or {}).get("descriptor") or "").strip()
    if not country or country.lower() in US_COUNTRIES:
        return "US" if country else ""
    if any(names_us_place(rules, place, country) for place in info.get("additionalLocations") or []):
        return "US"
    return country


def oracle_text(token, job_id):
    host, site = token.split("|")
    found = oracle_api(host, "recruitingCEJobRequisitionDetails", f'ById;Id="{job_id.split(":")[1]}",siteNumber={site}')
    if not found:
        raise ValueError("not on the board anymore")
    parts = ["ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"]
    return "\n\n".join(text for text in (to_text(found[0][part]) for part in parts) if text)[:MAX_CHARS]


@lru_cache(maxsize=None)
def eightfold_site(token):
    return Eightfold(token)


def eightfold_text(token, job_id):
    details = eightfold_site(token).details(job_id)
    return to_text(details.get("jobDescription") or details.get("job_description"))


def amazon_text(country, job_id):
    for job in amazon_search(country, base_query=job_id)["jobs"]:
        if job["id_icims"] == job_id:
            return "\n\n".join(["Description", to_text(job["description"]),
                                "Basic qualifications", to_text(job["basic_qualifications"]),
                                "Preferred qualifications", to_text(job["preferred_qualifications"])])[:MAX_CHARS]
    raise ValueError("not on the board anymore")


def workday_texts(token, job_ids):
    rules = load_rules()
    tenant, server, site = [part.strip() for part in token.split("|")]
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    api = workday_api(tenant, server, site)
    session = workday_session(host, site)
    for job_id in job_ids:
        pause(WORKDAY_DELAY)
        try:
            info = workday_request(session, "GET", api + job_id.split(":", 1)[1]).get("jobPostingInfo") or {}
            yield job_id, (to_text(info.get("jobDescription")), workday_country(rules, info))
        except Exception as e:
            yield job_id, e


def why(error):
    code = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    return f"HTTP {code}" if code else str(error) if isinstance(error, ValueError) else type(error).__name__


def company_texts(ats, token, job_ids):
    if ats == "workday":
        yield from workday_texts(token, job_ids)
        return
    whole_board = {"ashby": ashby_texts, "workable": workable_texts, "applytojob": applytojob_texts,
                   "breezy": breezy_texts, "myjobs.adp": myjobs_texts, "csod": csod_texts, "gem": gem_texts, "successfactors": successfactors_texts, "ibm": ibm_texts,
                   "tiktok": tiktok_texts}.get(ats)
    texts = whole_board(token) if whole_board else None
    if texts is not None:
        for job_id in job_ids:
            yield job_id, texts.get(job_id) or ValueError("not on the board anymore")
        return
    fetch = {"greenhouse": greenhouse_text, "lever": lever_text, "ashby": ashby_page_text, "oracle": oracle_text,
             "eightfold": eightfold_text, "amazon": amazon_text, "rippling": rippling_text,
             "bamboohr": bamboohr_text, "workforcenow": workforcenow_text, "paylocity": paylocity_text,
             "jobvite": jobvite_text, "apple": apple_text, "google": google_text, "careersite": careersite_text,
             "smartrecruiters": smartrecruiters_text, "ultipro": ultipro_text,
             "brassring": brassring_page_text}.get(ats)
    for job_id in job_ids:
        if fetch is None:
            yield job_id, ValueError(f"no description fetcher for {ats} yet")
            continue
        try:
            yield job_id, fetch(token, job_id)
        except Exception as e:
            yield job_id, e


def fetch_texts(ats, token, job_ids):
    with runs.step("read descriptions", f"{ats}: {token}") as step:
        try:
            texts = list(company_texts(ats, token, job_ids))
        except Exception as e:
            step.fail(e)
            return [], type(e).__name__
        missed = {job_id: why(text) for job_id, text in texts if isinstance(text, Exception)}
        step.note(system=ats, jobs=len(job_ids), missed=len(missed))
        if missed:
            step.note(why_missed=missed)
        return texts, None


def describe_listed(db, jobs):
    print(f"Opening {len(jobs)} jobs from the job lists", flush=True)
    counts = Counter()
    for job, answer in read_pages(jobs):
        text = "" if isinstance(answer, Exception) else to_text(answer)
        if isinstance(answer, Gone):
            save_description(db, job, "", "")
            save_judgment(db, job, "drop", "taken down", "{}", "rule")
            counts["taken down"] += 1
        elif text:
            save_description(db, job, text, "")
            counts["read"] += 1
        else:
            save_description(db, job, "", "")
            save_judgment(db, job, "keep", NOT_CHECKED, "{}", "rule")
            counts["shown without a description"] += 1
        db.commit()
    runs.note(**{f"listed_{name.replace(' ', '_')}": count for name, count in counts.items()})
    print("  " + ", ".join(f"{name} {count}" for name, count in counts.most_common()), flush=True)


def describe():
    db = connect()
    picks, waiting = final_picks(db)
    dated = [j for j in picks if j["date_key"]]
    todo = [j for j in dated if not j["description"] and not (j["ats"] == LISTED and j["desc_verdict"])]
    todo += [j for j in dated if j["description"] and j["country"] is None
             and j["ats"].strip().lower() == "workday" and j["desc_verdict"] != "drop"]
    pictures = {j["job_id"] for j in dated if PICTURE.search(j["description"] or "")}
    todo += [j for j in dated if j["job_id"] in pictures and j not in todo]
    if pictures:
        print(f"{len(pictures)} saved descriptions have a pasted picture, getting their real text")
    if waiting:
        print(f"{waiting} flagged jobs still need the AI, run sort first to include them")
    if not todo:
        print("No new picks need a description")
        return
    listed = [j for j in todo if j["ats"] == LISTED]
    todo = [j for j in todo if j["ats"] != LISTED]
    if listed:
        describe_listed(db, listed)
    boards = defaultdict(list)
    for row in load_watchlist():
        boards[row["company"]].append((row["ats"].strip().lower(), row["token"].strip()))
    choices = {}
    for job in todo:
        options = [b for b in boards[job["company"]] if b[0] == job["ats"].strip().lower()]
        if job["ats"].strip().lower() == "workday":
            tenant = job["job_id"].split(":", 1)[0].lower()
            options = [b for b in options if b[1].split("|")[0].strip().lower() == tenant] or options
        choices[job["job_id"]] = options
    print(f"Getting descriptions for {len(todo)} jobs at {len({j['company'] for j in todo})} companies", flush=True)
    saved = 0
    abroad = 0
    reasons = {}
    left = todo
    given_up = []
    for attempt in range(max((len(c) for c in choices.values()), default=1)):
        by_board = defaultdict(list)
        for job in left:
            if attempt < len(choices[job["job_id"]]):
                by_board[choices[job["job_id"]][attempt]].append(job)
            else:
                given_up.append(job)
        left = []
        if not by_board:
            break
        if attempt:
            print(f"Trying {sum(len(j) for j in by_board.values())} failed jobs on the same company's other boards", flush=True)
        failed_now = []
        with ThreadPoolExecutor(DESCRIBE_WORKERS) as pool:
            futures = {pool.submit(fetch_texts, ats, token, [job["job_id"] for job in jobs]): jobs
                       for (ats, token), jobs in by_board.items()}
            for future in as_completed(futures):
                jobs = futures[future]
                results, error = future.result()
                lookup = {job["job_id"]: job for job in jobs}
                got = set()
                for job_id, text in results:
                    if isinstance(text, Exception):
                        reasons[job_id] = why(text)
                        continue
                    text, country = text if isinstance(text, tuple) else (text, "")
                    if not text:
                        reasons[job_id] = "empty description"
                        continue
                    save_description(db, lookup[job_id], text, country)
                    if job_id in pictures:
                        db.execute("UPDATE jobs SET desc_verdict = NULL, desc_reason = NULL, desc_facts = NULL, desc_model = NULL, "
                                   "desc_at = NULL WHERE ats = ? AND job_id = ?", (lookup[job_id]["ats"], job_id))
                    abroad += country not in ("", "US")
                    got.add(job_id)
                if error:
                    reasons.update({job["job_id"]: f"board error {error}" for job in jobs})
                db.commit()
                missed = [job for job in jobs if job["job_id"] not in got]
                failed_now.extend(missed)
                saved += len(got)
                note = f" (ERROR {error})" if error else ""
                print(f"  {jobs[0]['company']}: {len(got)} saved" + (f", {len(missed)} failed" if missed else "") + note, flush=True)
        left = failed_now
    left = given_up + left
    print(f"Done: {saved} saved" + (f", {len(left)} failed (the next run tries them again)" if left else ""))
    if abroad:
        print(f"{abroad} of them are outside the US, so they are left out")
    runs.note(needed_text=len(todo), text_saved=saved, text_failed=len(left), outside_us=abroad)
    counts = Counter(reasons.get(job["job_id"], "not returned") for job in left)
    if counts:
        print("Why they failed: " + ", ".join(f"{k} {v}" for k, v in counts.most_common()))
