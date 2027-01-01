import csv
import html
import json
import re
import sqlite3
import time
from bisect import bisect_left
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from threading import Lock
from urllib.parse import unquote
from xml.etree import ElementTree

import geonamescache
import requests
from curl_cffi import requests as browser_requests

from fresh_jobs.choose.filters import check_location, check_title, load_rules
from fresh_jobs.store import DB_PATH, SETTINGS
from shared import runs

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; fresh-jobs/0.2)"}
DELAY_SECONDS = 1.0
ORACLE_PAGE = 200
EIGHTFOLD_PAGE = 10
EIGHTFOLD_DELAY = 0.8
EIGHTFOLD_SLOW = 8
EIGHTFOLD_WAIT = 60
EIGHTFOLD_TRIES = 8
EIGHTFOLD_OLD_DAYS = 30
EIGHTFOLD_ENTRY = re.compile(r"/careers/job/(\d+)-?([^?<]*)[^<]*</loc>.*?<lastmod>(\d{4}-\d\d-\d\d)", re.S)
RIPPLING = "https://api.rippling.com/platform/api/ats/v1/board"
WORKFORCENOW = "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions"
WORKFORCENOW_PAGES = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
WORKFORCENOW_PAGE = 20
MYJOBS = ("https://my.adp.com/myadp_prefix/mycareer/public/staffing/v1/job-requisitions/apply-custom-filters"
          "?$select=reqId,jobTitle,publishedJobTitle,postingDate,requisitionLocations,jobDescription,jobQualifications&$filter=&tz=America/New_York")
MYJOBS_PAGE = 100
PAYLOCITY = "https://recruiting.paylocity.com/Recruiting/Jobs"
PAYLOCITY_TRIES = 4
PAYLOCITY_WAIT = 15
GEM = "https://api.gem.com/job_board/v0"
JOBVITE = "https://jobs.jobvite.com"
JOBVITE_TOTAL = re.compile(r"jv-pagination-text[^>]*>[^<]*? of ([0-9,]+)")
SIMPLIFY_JOBS = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"
ENOUGH_LISTINGS = 100
ESTIMATED = "around"
ONE_DOWNLOAD = Lock()
SUCCESSFACTORS_DAY = re.compile(r'lang="[a-z]{2}-(US|GB)" class="rtltextaligneligible">\s*(\d{1,2})/(\d{1,2})/(\d{2,4})\s*<')
SUCCESSFACTORS_TAGS = "{http://base.google.com/ns/1.0}"
GOOGLE = "https://www.google.com/about/careers/applications/jobs/results/"
GOOGLE_DATA = re.compile(r"AF_initDataCallback\(\{key: 'ds:0'.*?data:(.*?), sideChannel", re.S)
GOOGLE_LINK = re.compile(r"/jobs/results/(\d+)-([^/<]*)")
APPLE = "https://jobs.apple.com/en-us"
APPLE_DATA = re.compile(r'__staticRouterHydrationData = JSON\.parse\("(.*?)"\);', re.S)
APPLE_PAGE = 20
APPLE_TRIES = 4
APPLE_WAIT = 10
TIKTOK_PAGE = 100
JOB_DATA = re.compile(r"application/ld[^>]*json[^>]*>\s*")
JOB_LINK = re.compile(r"/jobs?/[^/]+")
CSOD_PAGE = 1000
SMARTRECRUITERS = "https://api.smartrecruiters.com/v1/companies"
SMARTRECRUITERS_PAGE = 100
ULTIPRO_PAGE = 1000
ULTIPRO_REMOTE = 2
ULTIPRO_DATA = "CandidateOpportunityDetail("
BRASSRING_TOKEN = re.compile(r'__RequestVerificationToken[^>]*value="([^"]+)')
BRASSRING_FIELDS = '"JobFieldsToDisplay":'
BRASSRING_DATES = ("%d-%b-%Y", "%m/%d/%Y")
IBM_SEARCH = "https://www-api.ibm.com/search/api/v2"
IBM_PAGE = 100
AMAZON_SEARCH = "https://www.amazon.jobs/en/search.json"
AMAZON_PAGE = 100
AMAZON_CAP = 10000
AMAZON_TRIES = 4
AMAZON_WAIT = 20
WORKDAY_PAGE = 20
WORKDAY_DELAY = 0.5
WORKDAY_TRIES = 5
WORKDAY_CAP = 2000
WORKDAY_BATCH_JOBS = 1900
WORKDAY_BATCH_GROUPS = 200
WORKDAY_HUGE = 20000
CLOSE_ENOUGH = 0.995
US_NAME = re.compile(r"United States( of America)?|USA|US", re.I)
POSTED_AGO = re.compile(r"posted (today|yesterday|(\d+) days? ago)", re.I)
ASHBY_DATA = "window.__appData = "
POSTED_DAY = re.compile(r'"datePosted":"(\d{4}-\d\d-\d\d)')
MANY_PLACES = re.compile(r"^\d+ locations?$", re.I)
WATCHLIST = SETTINGS / "watchlist.csv"


def pause(seconds):
    time.sleep(seconds)
    runs.count(paused_seconds=seconds)


def fetch(url, timeout=20, headers=HEADERS):
    pause(DELAY_SECONDS)
    runs.count(requests=1)
    response = requests.get(url, headers=headers, timeout=timeout)
    response.raise_for_status()
    return response


def get(url, timeout=20, headers=HEADERS):
    return fetch(url, timeout, headers).json()


def to_iso(value):
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).isoformat()
    except ValueError:
        return None


def all_places(first, others):
    return "; ".join(dict.fromkeys(place for place in [first, *others] if place))


def greenhouse_board(token):
    data = get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs")
    for job in data.get("jobs", []):
        yield {
            "job_id": str(job["id"]),
            "title": job.get("title"),
            "location": (job.get("location") or {}).get("name"),
            "url": job.get("absolute_url"),
            "published": to_iso(job.get("first_published")),
        }


def lever_board(token):
    for job in get(f"https://api.lever.co/v0/postings/{token}?mode=json"):
        places = job.get("categories") or {}
        yield {
            "job_id": job["id"],
            "title": job.get("text"),
            "location": all_places(places.get("location"), places.get("allLocations") or []),
            "url": job.get("hostedUrl"),
            "published": to_iso(job.get("createdAt")),
        }


def ashby_page(path):
    pause(DELAY_SECONDS)
    runs.count(requests=1)
    response = requests.get(f"https://jobs.ashbyhq.com/{path}", headers=HEADERS, timeout=20)
    response.raise_for_status()
    start = response.text.index(ASHBY_DATA) + len(ASHBY_DATA)
    return json.JSONDecoder().raw_decode(response.text, start)[0], response.text


def ashby_page_board(token):
    postings = ashby_page(token)[0]["jobBoard"]["jobPostings"]
    known = known_dates("ashby", "")
    rules = load_rules()
    for job in postings:
        published = known.get(job["id"], (None, None))[1]
        if published is None and check_title(rules, job["title"] or "")[0] != "drop":
            day = POSTED_DAY.search(ashby_page(f"{token}/{job['id']}")[1])
            published = to_iso(day.group(1)) if day else None
        yield {
            "job_id": job["id"],
            "title": job["title"],
            "location": all_places(job["locationName"], [place["locationName"] for place in job["secondaryLocations"]]),
            "url": f"https://jobs.ashbyhq.com/{token}/{job['id']}",
            "published": published,
        }


def ashby_board(token):
    try:
        data = get(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
    except requests.HTTPError as error:
        if error.response.status_code != 404:
            raise
        yield from ashby_page_board(token)
        return
    for job in data.get("jobs", []):
        yield {
            "job_id": job["id"],
            "title": job.get("title"),
            "location": all_places(job.get("location"), [place.get("location") for place in job.get("secondaryLocations") or []]),
            "url": job.get("jobUrl"),
            "published": to_iso(job.get("publishedAt")),
        }


def workable_places(job):
    place = ", ".join(part for part in (job["city"], job["state"], job["country"]) if part)
    remote = ", ".join(part for part in ("Remote", job["country"]) if part)
    if not job["telecommuting"]:
        return [place]
    return [remote, place] if job["city"] or job["state"] else [remote]


def workable_board(token):
    jobs, places = {}, {}
    for job in get(f"https://apply.workable.com/api/v1/widget/accounts/{token}")["jobs"]:
        jobs[job["shortcode"]] = job
        places.setdefault(job["shortcode"], []).extend(workable_places(job))
    for job_id, job in jobs.items():
        yield {
            "job_id": job_id,
            "title": job["title"],
            "location": all_places(None, places[job_id]),
            "url": f"https://apply.workable.com/{token}/j/{job_id}/",
            "published": to_iso(job["published_on"]),
        }


def joined(*parts):
    return ", ".join(part for part in parts if part)


def with_dates(ats, jobs, open_day):
    known, rules = known_dates(ats, ""), load_rules()
    for job in jobs:
        job["published"] = known.get(job["job_id"], (None, None))[1]
        abroad = check_location(rules, job["location"] or "")[1] is None
        if job["published"] is None and not abroad and check_title(rules, job["title"] or "")[0] != "drop":
            try:
                job["published"] = to_iso(open_day(job["job_id"]))
            except requests.RequestException:
                runs.count(dates_missed=1)
        yield job


def rippling_job(token, job_id):
    return get(f"{RIPPLING}/{token}/jobs/{job_id}")


def rippling_list(token):
    jobs = {}
    for job in get(f"{RIPPLING}/{token}/jobs"):
        place = (job.get("workLocation") or {}).get("label")
        same = jobs.setdefault(job["uuid"], {"job_id": job["uuid"], "title": job["name"], "location": "", "url": job["url"], "published": None})
        same["location"] = all_places(same["location"], [place])
    return list(jobs.values())


def rippling_board(token):
    return with_dates("rippling", rippling_list(token), lambda job_id: rippling_job(token, job_id).get("createdOn"))


def bamboohr_job(token, job_id):
    return get(f"https://{token}.bamboohr.com/careers/{job_id.split(':')[1]}/detail")["result"]["jobOpening"]


def bamboohr_place(job):
    near, far = job.get("location") or {}, job.get("atsLocation") or {}
    place = joined(far.get("city") or near.get("city"), far.get("state") or far.get("province") or near.get("state"), far.get("country"))
    remote = joined("Remote", far.get("country")) if str(job.get("locationType")) == "1" else None
    return all_places(remote, [place])


def bamboohr_list(token):
    return [{"job_id": f"{token}:{job['id']}", "title": job["jobOpeningName"], "location": bamboohr_place(job),
             "url": f"https://{token}.bamboohr.com/careers/{job['id']}", "published": None}
            for job in get(f"https://{token}.bamboohr.com/careers/list")["result"]]


def bamboohr_board(token):
    return with_dates("bamboohr", bamboohr_list(token), lambda job_id: bamboohr_job(token, job_id).get("datePosted"))


def applytojob_feed(token):
    page = fetch(f"https://app.jazz.co/feeds/export/jobs/{token}", 60)
    return [{field.tag: (field.text or "").strip() for field in job} for job in ElementTree.fromstring(page.content).iter("job")]


def applytojob_board(token):
    for job in applytojob_feed(token):
        day = job["id"].split("_")[1]
        yield {"job_id": job["id"], "title": job["title"], "location": joined(job["city"], job["state"], job["country"]),
               "url": job["url"], "published": to_iso(f"{day[:4]}-{day[4:6]}-{day[6:8]}")}


def breezy_place(place):
    country = (place.get("country") or {}).get("name")
    name = joined(place.get("name"), None if country == "United States" else country)
    return [joined("Remote", country), name] if place.get("is_remote") else [name]


def breezy_board(token):
    for job in get(f"https://{token}.breezy.hr/json"):
        places = job.get("locations") or [job.get("location") or {}]
        yield {"job_id": job["id"], "title": job["name"], "url": job["url"], "published": to_iso(job.get("published_date")),
               "location": all_places(None, [name for place in places for name in breezy_place(place)])}


def adp_place(place):
    address = place.get("address") or {}
    state = (address.get("countrySubdivisionLevel1") or {}).get("codeValue")
    country = (address.get("country") or {}).get("codeValue")
    name = place.get("nameCode") or {}
    if not address.get("cityName"):
        return name.get("shortName") or name.get("longName") or joined(state, country)
    return joined(address["cityName"], state, None if state and country in ("USA", "US") else country)


def adp_places(job):
    return all_places(None, [adp_place(place) for place in job.get("requisitionLocations") or []])


def workforcenow_board(token):
    found, start, total = {}, 1, 1
    while start <= total:
        page = get(f"{WORKFORCENOW}?cid={token}&lang=en_US&locale=en_US&$top={WORKFORCENOW_PAGE}&$skip={start}", 60)
        total = page["meta"]["totalNumber"]
        for job in page.get("jobRequisitions") or []:
            job_id = f"{token}:{job['itemID']}"
            found[job_id] = {"job_id": job_id, "title": job.get("requisitionTitle"), "location": adp_places(job),
                             "url": f"{WORKFORCENOW_PAGES}?cid={token}&jobId={job['itemID']}", "published": to_iso(job.get("postDate"))}
        start += WORKFORCENOW_PAGE
    return list(found.values())


def myjobs_list(token):
    site = get(f"https://myjobs.adp.com/public/staffing/v1/career-site/{token}")
    headers = {**HEADERS, "myjobstoken": site["myJobsToken"], "rolecode": "manager"}
    found, start, total = [], 0, 1
    while start < total:
        page = get(f"{MYJOBS}&$top={MYJOBS_PAGE}&$skip={start}", 60, headers)
        total = page["count"]
        found += page.get("jobRequisitions") or []
        start += MYJOBS_PAGE
    return found


def myjobs_board(token):
    jobs = {f"{token}:{job['reqId']}": job for job in myjobs_list(token)}
    for job_id, job in jobs.items():
        yield {"job_id": job_id, "title": job.get("publishedJobTitle") or job.get("jobTitle"), "location": adp_places(job),
               "url": f"https://myjobs.adp.com/{token}/cx/job-details?reqId={job['reqId']}", "published": to_iso(job.get("postingDate"))}


def paylocity_place(job):
    place = job.get("JobLocation") or {}
    city, state, country = place.get("City"), place.get("State"), place.get("Country")
    name = joined(city, state, None if state and country == "USA" else country) if city else job.get("LocationName")
    return all_places("Remote" if job.get("IsRemote") else None, [name])


def paylocity_board(token):
    page = paylocity_page(f"All/{token}", 60)
    start = page.index("{", page.index("window.pageData"))
    for job in json.JSONDecoder().raw_decode(page, start)[0]["Jobs"]:
        yield {"job_id": str(job["JobId"]), "title": job["JobTitle"], "location": paylocity_place(job),
               "url": f"{PAYLOCITY}/Details/{job['JobId']}", "published": to_iso(job["PublishedDate"])}


def post(url, body, headers=HEADERS):
    pause(DELAY_SECONDS)
    runs.count(requests=1)
    response = requests.post(url, json=body, headers=headers, timeout=60)
    response.raise_for_status()
    return response.json()


def smartrecruiters_board(company):
    found, offset, total = {}, 0, 1
    while offset < total:
        page = get(f"{SMARTRECRUITERS}/{company}/postings?limit={SMARTRECRUITERS_PAGE}&offset={offset}", 60)
        total = page["totalFound"]
        found.update({job["id"]: job for job in page["content"]})
        offset += SMARTRECRUITERS_PAGE
    if len(found) < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {total} jobs")
    for job_id, job in found.items():
        spot = job["location"]
        in_us = spot.get("country") == "us"
        country = "United States" if in_us else country_name((spot.get("country") or "").upper())
        place = joined(spot.get("city"), spot.get("region") if in_us else None, country)
        remote = joined("Remote", country) if spot.get("remote") else None
        yield {"job_id": job_id, "title": job["name"], "location": all_places(remote, [place]),
               "url": f"https://jobs.smartrecruiters.com/{company}/{job_id}", "published": to_iso(job["releasedDate"])}


def ultipro_url(token):
    host, company, board = token.split("|")
    return f"https://{host}/{company}/JobBoard/{board}"


def ultipro_place(place):
    address = place.get("Address") or {}
    state, country = address.get("State") or {}, address.get("Country") or {}
    where = joined(address.get("City"), state.get("Code") if country.get("Code") in (None, "USA") else None, country.get("Name"))
    return where or place.get("LocalizedName") or place.get("LocalizedDescription")


def ultipro_board(token):
    found, skip, total = {}, 0, 1
    while skip < total:
        search = {"Top": ULTIPRO_PAGE, "Skip": skip, "QueryString": "", "Filters": [],
                  "OrderBy": [{"Value": "postedDateDesc", "PropertyName": "PostedDate", "Ascending": False}]}
        page = post(f"{ultipro_url(token)}/JobBoardView/LoadSearchResults", {"opportunitySearch": search})
        total = page["totalCount"]
        found.update({job["Id"]: job for job in page["opportunities"]})
        skip += ULTIPRO_PAGE
    if len(found) < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {total} jobs")
    for job_id, job in found.items():
        countries = [((place.get("Address") or {}).get("Country") or {}).get("Name") for place in job["Locations"]]
        remote = joined("Remote", next(filter(None, countries), None)) if job["JobLocationType"] == ULTIPRO_REMOTE else None
        yield {"job_id": job_id, "title": job["Title"], "location": all_places(remote, [ultipro_place(place) for place in job["Locations"]]),
               "url": f"{ultipro_url(token)}/OpportunityDetail?opportunityId={job_id}", "published": to_iso(job["PostedDate"])}


def ultipro_job(token, job_id):
    page = fetch(f"{ultipro_url(token)}/OpportunityDetail?opportunityId={job_id}", 60).text
    start = page.find(ULTIPRO_DATA)
    if start < 0:
        raise ValueError("not on the board anymore")
    return json.JSONDecoder().raw_decode(page, start + len(ULTIPRO_DATA))[0]


def brassring_list(host, partner, site):
    home = fetch(f"https://{host}/TGnewUI/Search/Home/Home?partnerid={partner}&siteid={site}", 60)
    page = html.unescape(home.text)
    shown = json.JSONDecoder().raw_decode(page, page.index(BRASSRING_FIELDS) + len(BRASSRING_FIELDS))[0]
    cookies = "; ".join(f"{name}={value}" for name, value in home.cookies.items())
    headers = {**HEADERS, "RFT": BRASSRING_TOKEN.search(page).group(1), "Cookie": cookies}
    search = {"partnerId": partner, "siteId": site, "keyword": "", "location": "", "keywordCustomSolrFields": "",
              "locationCustomSolrFields": "", "linkId": "", "Latitude": 0, "Longitude": 0, "facetfilterfields": {"Facet": []},
              "powersearchoptions": {"PowerSearchOption": []}, "SortType": "reqid", "encryptedSessionValue": ""}
    found, number, total, before = {}, 0, 1, -1
    while before < len(found) < total:
        before, number = len(found), number + 1
        data = post(f"https://{host}/TgNewUI/Search/Ajax/ProcessSortAndShowMoreJobs", {**search, "pageNumber": number}, headers)
        total = data["JobsCount"]
        for job in (data.get("Jobs") or {}).get("Job") or []:
            facts = {fact["QuestionName"].lower(): (fact["Value"] or "").strip() for fact in job["Questions"]}
            found[facts["reqid"]] = facts
    if len(found) < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {total} jobs")
    return shown, found


@lru_cache(maxsize=None)
def place_names():
    world = geonamescache.GeonamesCache()
    groups = [world.get_cities().values(), world.get_us_states().values(), world.get_countries().values()]
    cities, states, countries = ({place["name"].lower() for place in group} for group in groups)
    return cities, states, countries | {"united states of america", "usa"}


def place_fields(jobs, skip):
    values = {}
    for facts in jobs:
        for name, value in facts.items():
            if name.startswith("formtext") and name not in skip and 0 < len(value) <= 60 and "<" not in value:
                values.setdefault(name, []).append([part.strip().lower() for part in re.split(r"[,\-]", value)] + [value.lower()])
    fields = {}
    for name, seen in values.items():
        scores = [sum(any(part in names for part in parts) for parts in seen) for names in place_names()]
        if max(scores) >= len(seen) / 2:
            fields[name] = 2 - scores[::-1].index(max(scores))
    return sorted(fields, key=fields.get)


def brassring_day(text):
    for form in BRASSRING_DATES:
        try:
            return datetime.strptime(text or "", form).date().isoformat()
        except ValueError:
            continue
    return None


def brassring_board(token):
    host, partner, site = token.split("|")
    shown, found = brassring_list(host, partner, site)
    title = (shown.get("JobTitle") or "jobtitle").lower()
    fields = place_fields(found.values(), {title})
    known = known_dates("brassring", f"{partner}|{site}:")
    for number, facts in found.items():
        job_id = f"{partner}|{site}:{number}"
        yield {"job_id": job_id, "title": facts.get(title) or facts.get("jobtitle"), "location": joined(*(facts.get(name) for name in fields)),
               "url": f"https://{host}/TGnewUI/Search/home/HomeWithPreLoad?partnerid={partner}&siteid={site}&PageType=JobDetails&jobid={number}",
               "published": known.get(job_id, (None, None))[1] or brassring_day(facts.get("lastupdated")), "posted_note": ESTIMATED}


def csod_list(token):
    name, site = token.split("|")
    page = fetch(f"https://{name}.csod.com/ux/ats/careersite/{site}/home?c={name}", 60).text
    key, api = (re.search(rf'"{field}":"([^"]+)"', page).group(1) for field in ("token", "cloud"))
    found, number, total = {}, 1, 1
    while (number - 1) * CSOD_PAGE < total:
        search = {"careerSiteId": int(site), "careerSitePageId": int(site), "pageNumber": number, "pageSize": CSOD_PAGE,
                  "cultureId": 1, "cultureName": "en-US", "searchText": ""}
        data = post(f"{api.rstrip('/')}/rec-job-search/external/jobs", search, {**HEADERS, "Authorization": f"Bearer {key}"})["data"]
        total = data["totalCount"]
        found.update({f"{token}:{job['requisitionId']}": job for job in data["requisitions"]})
        number += 1
    if len(found) < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {total} jobs")
    return found


@lru_cache(maxsize=None)
def country_name(code):
    return (geonamescache.GeonamesCache().get_countries().get(code) or {}).get("name", code)


def csod_place(place):
    code = place.get("country")
    return joined(place.get("city"), place.get("state"), None if code == "US" and place.get("state") else country_name(code))


def csod_board(token):
    name, site = token.split("|")
    for job_id, job in csod_list(token).items():
        posted = job["postingEffectiveDate"]
        yield {"job_id": job_id, "title": job["displayJobTitle"], "location": all_places(None, [csod_place(place) for place in job["locations"] or []]),
               "url": f"https://{name}.csod.com/ux/ats/careersite/{site}/home/requisition/{job['requisitionId']}?c={name}",
               "published": datetime.strptime(posted, "%m/%d/%Y").replace(tzinfo=timezone.utc).isoformat() if posted else None}


def ibm_list(country):
    found, start, total = {}, 0, 1
    while start < total:
        hits = post(IBM_SEARCH, {
            "appId": "careers", "scopes": ["careers2"], "query": {"bool": {"must": []}}, "lang": "zz", "localeSelector": {},
            "sm": {"query": "", "lang": "zz"}, "post_filter": {"term": {"field_keyword_05": country}},
            "size": IBM_PAGE, "from": start, "sort": [{"_id": "asc"}],
            "_source": ["title", "url", "dcdate", "body", "field_keyword_17", "field_keyword_19"]})["hits"]
        total = hits["total"]["value"]
        found.update({hit["_source"]["url"].split("jobId=")[1]: hit["_source"] for hit in hits["hits"]})
        start += IBM_PAGE
    if len(found) < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {total} jobs")
    return found


def ibm_board(country):
    for job_id, job in ibm_list(country).items():
        yield {"job_id": job_id, "title": job["title"], "url": job["url"], "published": to_iso(job["dcdate"]),
               "location": all_places("Remote, US" if job.get("field_keyword_17") == "Remote" else None, [job.get("field_keyword_19")])}


def paylocity_page(path, timeout=20):
    for left in range(PAYLOCITY_TRIES - 1, -1, -1):
        try:
            return fetch(f"{PAYLOCITY}/{path}", timeout).text
        except requests.HTTPError as error:
            if error.response.status_code != 429 or not left:
                raise
            runs.count(retries=1)
            pause(PAYLOCITY_WAIT)


def gem_board(token):
    for job in get(f"{GEM}/{token}/job_posts/", 60):
        place = (job.get("location") or {}).get("name")
        offices = [office.get("name") for office in job.get("offices") or []]
        offices = [name for name in offices if name and not (place and name.strip().lower() == "remote")]
        yield {"job_id": job["id"], "title": job["title"], "location": all_places(place, offices),
               "url": job["absolute_url"], "published": to_iso(job.get("first_published_at"))}


def successfactors_place(place, has_codes):
    parts = [part.strip() for part in place.split(",") if part.strip()]
    if len(parts) > 1 and re.search(r"\d", parts[-1]):
        parts.pop()
    if has_codes and parts:
        code = parts.pop()
        parts += [] if code == "US" and len(parts) > 1 else [country_name(code)]
    return ", ".join(parts)


def successfactors_jobs(host):
    feed = ElementTree.fromstring(fetch(f"https://{host}/sitemal.xml", 120).content)
    if feed.tag != "rss":
        raise ValueError("no job feed")
    names = ("title", "description", "link", f"{SUCCESSFACTORS_TAGS}id", f"{SUCCESSFACTORS_TAGS}location")
    return [[(job.findtext(name) or "").strip() for name in names] for job in feed.iter("item")]


def successfactors_list(host):
    rows = successfactors_jobs(host)
    has_codes = any(re.search(r", US(?:,|$)", place) for *_, place in rows)
    return [{"job_id": f"{host}:{number}", "title": title.removesuffix(f" ({place})"), "url": url.split("?")[0],
             "location": successfactors_place(place, has_codes), "published": None} for title, _, url, number, place in rows]


@lru_cache(maxsize=None)
def first_listings():
    earliest = {}
    for listing in get(SIMPLIFY_JOBS, 60):
        number = re.search(r"/(\d{8,})/?\?.*ats=successfactors", listing.get("url") or "")
        if number and listing.get("date_posted"):
            day = datetime.fromtimestamp(listing["date_posted"], timezone.utc).date().isoformat()
            series = earliest.setdefault(number.group(1)[-2:], {})
            series[int(number.group(1))] = min(day, series.get(int(number.group(1)), day))
    listings = {}
    for series, days in earliest.items():
        if len(days) >= ENOUGH_LISTINGS:
            oldest, points = date.today().isoformat(), []
            for number in sorted(days, reverse=True):
                oldest = min(oldest, days[number])
                points.append((number, oldest))
            listings[series] = points[::-1]
    return listings


def day_from_number(number):
    with ONE_DOWNLOAD:
        points = first_listings().get(number[-2:])
    if not points:
        return None
    spot = bisect_left(points, (int(number), ""))
    return points[spot][1] if spot < len(points) else date.today().isoformat()


def day_from_page(page):
    for language, *numbers in SUCCESSFACTORS_DAY.findall(page):
        day, month = numbers[:2] if language == "GB" else numbers[1::-1]
        found = f"{2000 + int(numbers[2]) % 100}-{int(month):02}-{int(day):02}"
        if found <= date.today().isoformat():
            return found
    return None


def successfactors_known(host):
    if not DB_PATH.exists():
        return {}
    db = sqlite3.connect(DB_PATH)
    rows = db.execute("SELECT job_id, published, posted_note FROM jobs WHERE ats = 'successfactors' AND job_id LIKE ?", (f"{host}:%",)).fetchall()
    db.close()
    return {job_id: (published, note) for job_id, published, note in rows}


def successfactors_board(host):
    known, rules = successfactors_known(host), load_rules()
    shows_days = not known or any(day and note != ESTIMATED for day, note in known.values())
    for job in successfactors_list(host):
        job_id, number = job["job_id"], job["job_id"].split(":")[1]
        if job_id in known:
            job["published"], job["posted_note"] = known[job_id]
        else:
            abroad = check_location(rules, job["location"])[1] is None
            if shows_days and not abroad and check_title(rules, job["title"])[0] != "drop":
                try:
                    page = fetch(f"https://{host}/job/x/{number}/", 60)
                    shows_days = bool(re.search(r"/\d+-[a-z]{2}_[A-Z]{2}", page.url))
                    job["published"] = day_from_page(page.text) if shows_days else None
                except requests.RequestException:
                    runs.count(dates_missed=1)
            if not known and not job["published"]:
                job["published"] = day_from_number(number)
                job["posted_note"] = ESTIMATED if job["published"] else None
        yield job


def jobvite_rows(page):
    for row in re.split(r'(?=<a [^>]*href="[^"]*/job/)', page)[1:]:
        title = row.split("</a>")[0].split("jv-job-list-name")[-1].split(">", 1)[1]
        place = row.split("jv-job-list-location")[-1].split(">", 1)[1] if "jv-job-list-location" in row else ""
        texts = (re.split(r"</a>|</td>|</li>|<div class=", text)[0] for text in (title, place.replace('<div class="jv-meta">', "")))
        yield re.search(r"/job/([A-Za-z0-9]+)", row).group(1), *(" ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split()).replace(" ,", ",") for text in texts)


def jobvite_list(token):
    found, number, total, before = {}, 0, 0, -1
    while not number or before < len(found) < total:
        before = len(found)
        page = fetch(f"{JOBVITE}/{token}/search?p={number}", 60).text
        if "jv-" not in page:
            raise ValueError("no job list")
        count = JOBVITE_TOTAL.search(page)
        total = int(count.group(1).replace(",", "")) if count else total
        for job_id, title, place in jobvite_rows(page):
            if place or job_id not in found:
                found[job_id] = {"job_id": job_id, "title": title, "location": place, "url": f"{JOBVITE}/{token}/job/{job_id}", "published": None}
        number += 1
    if len(found) < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {total} jobs")
    return list(found.values())


def jobvite_page(token, job_id):
    return fetch(f"{JOBVITE}/{token}/job/{job_id}", 60).text


def jobvite_day(token, job_id):
    found = re.search(r'"datePosted": *"(\d{4}-\d\d-\d\d)', jobvite_page(token, job_id))
    return found.group(1) if found else None


def jobvite_board(token):
    return with_dates("jobvite", jobvite_list(token), lambda job_id: jobvite_day(token, job_id))


def google_job(job_id):
    data = json.loads(GOOGLE_DATA.search(fetch(f"{GOOGLE}{job_id}", 60).text).group(1))
    if not data or not data[0]:
        raise ValueError("not on the board anymore")
    return data[0]


def google_facts(job_id):
    job = google_job(job_id)
    return job[1], all_places(None, [place[0] for place in job[9] or []]), to_iso(job[12][0] * 1000)


def google_board(sitemap):
    links = dict(GOOGLE_LINK.findall(fetch(sitemap, 60).text))
    yield from sitemap_jobs("google", "", {number: (words.replace("-", " "), f"{GOOGLE}{number}") for number, words in links.items()}, google_facts)


def apple_page(path):
    for left in range(APPLE_TRIES - 1, -1, -1):
        try:
            page = fetch(f"{APPLE}/{path}", 60).text
            break
        except (requests.ConnectionError, requests.Timeout):
            if not left:
                raise
            runs.count(retries=1)
            pause(APPLE_WAIT)
    return json.loads(json.loads(f'"{APPLE_DATA.search(page).group(1)}"'))["loaderData"]


def apple_board(country):
    found, rows, number, total = {}, 0, 1, 1
    while (number - 1) * APPLE_PAGE < total:
        search = apple_page(f"search?location={country}&sort=newest&page={number}")["search"]
        total = search["totalRecords"]
        rows += len(search["searchResults"])
        for job in search["searchResults"]:
            places = [", ".join(part for part in (place["name"], place["stateProvince"], place["countryName"]) if part) for place in job["locations"]]
            same = found.setdefault(job["positionId"], {
                "job_id": job["positionId"], "title": job["postingTitle"], "location": "", "published": to_iso(job["postDateInGMT"]),
                "url": f"{APPLE}/details/{job['reqId']}/{job['transformedPostingTitle']}"})
            same["location"] = all_places(same["location"], places)
        number += 1
    if rows < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {rows} of {total} jobs")
    return list(found.values())


def tiktok_list(token):
    host, site = token.split("|")
    found, offset, total = {}, 0, 1
    while offset < total:
        page = post(f"https://{host}/api/v1/public/supplier/search/job/posts", {"keyword": "", "limit": TIKTOK_PAGE, "offset": offset},
                    {**HEADERS, "website-path": site})["data"]
        total = page["count"]
        found.update({job["id"]: job for job in page["job_post_list"]})
        offset += TIKTOK_PAGE
    if len(found) < total * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {total} jobs")
    return found


def tiktok_board(token):
    link = "https://lifeattiktok.com/search/{}" if token.endswith("|tiktok") else "https://jobs.bytedance.com/en/position/{}/detail"
    for number, job in tiktok_list(token).items():
        places, city = [], job["city_info"]
        while city:
            places.append(city["en_name"])
            city = city.get("parent")
        yield {"job_id": number, "title": job["title"], "location": ", ".join(places), "url": link.format(number),
               "published": to_iso((int(number) >> 32) * 1000)}


def careersite_job(job_id):
    page = fetch(f"https://{job_id}", 60).content.decode("utf-8", "replace")
    for start in JOB_DATA.finditer(page):
        try:
            job = json.JSONDecoder(strict=False).raw_decode(page, start.end())[0]
        except ValueError:
            continue
        if isinstance(job, dict) and job.get("@type") == "JobPosting":
            return job
    raise ValueError("not on the board anymore")


def careersite_city(job_id, job, state):
    title = re.sub(r"[^a-z0-9]+", "-", html.unescape(job["title"]).lower()).strip("-")
    link = re.sub(r"-\d{5,}.*", "", job_id.rstrip("/").rsplit("/", 1)[1])
    name = (geonamescache.GeonamesCache().get_us_states().get(state) or {}).get("name", "").lower().replace(" ", "-")
    if not name or not link.startswith(f"{title}-") or not link.endswith(f"-{name}"):
        return state
    city = link[len(title) + 1:-len(name) - 1].replace("-", " ").title()
    return f"{city}, {state}" if city else state


def careersite_place(job_id, job):
    spots = job.get("jobLocation") or []
    places = []
    for spot in spots if isinstance(spots, list) else [spots]:
        address = spot.get("address") or {}
        parts = [address.get(part) for part in ("addressLocality", "addressRegion", "addressCountry")]
        parts = [part for part in parts if isinstance(part, str) and part]
        places.append(careersite_city(job_id, job, parts[0]) if len(parts) == 1 else ", ".join(parts))
    return all_places("Remote, US" if job.get("jobLocationType") == "TELECOMMUTE" and not any(places) else None, places)


def sitemap_known(ats, prefix):
    if not DB_PATH.exists():
        return {}
    db = sqlite3.connect(DB_PATH)
    rows = db.execute("SELECT job_id, title, location, published FROM jobs WHERE ats = ? AND job_id LIKE ?", (ats, f"{prefix}%")).fetchall()
    db.close()
    return {job_id: (title, location, published) for job_id, title, location, published in rows}


def sitemap_jobs(ats, prefix, links, read_facts):
    if not links:
        raise ValueError("no jobs in the sitemap")
    known, rules = sitemap_known(ats, prefix), load_rules()
    for job_id, (words, url) in links.items():
        title, location, published = known.get(job_id, (words.title(), "", None))
        if published is None and check_title(rules, title)[0] != "drop":
            try:
                title, location, published = read_facts(job_id)
            except (requests.RequestException, ValueError):
                runs.count(dates_missed=1)
        yield {"job_id": job_id, "title": title, "location": location, "url": url, "published": published}


def careersite_facts(job_id):
    job = careersite_job(job_id)
    return html.unescape(job["title"]), careersite_place(job_id, job), to_iso(job.get("datePosted"))


def careersite_board(sitemap):
    links = {}
    for job_id in re.findall(r"<loc>\s*https?://([^<\s]+)", fetch(sitemap, 60).text):
        if JOB_LINK.search(job_id):
            words = re.sub(r"-(?:jid-)?\d{5,}.*", "", job_id.rstrip("/").rsplit("/", 1)[1]).replace("-", " ")
            links[job_id] = (words, f"https://{job_id}")
    yield from sitemap_jobs("careersite", next(iter(links), "").split("/")[0] + "/", links, careersite_facts)


def oracle_api(host, resource, finder, expand=""):
    return get(f"https://{host}/hcmRestApi/resources/latest/{resource}?onlyData=true&finder={finder}{expand}", timeout=60)["items"]


def oracle_board(token):
    host, site = token.split("|")
    offset, total = 0, 1
    while offset < total:
        found = oracle_api(host, "recruitingCEJobRequisitions",
                           f"findReqs;siteNumber={site},limit={ORACLE_PAGE},offset={offset},sortBy=POSTING_DATES_DESC",
                           "&expand=requisitionList.secondaryLocations")[0]
        for job in found["requisitionList"]:
            yield {
                "job_id": f"{host}:{job['Id']}",
                "title": job["Title"],
                "location": all_places(job["PrimaryLocation"], [place["Name"] for place in job["secondaryLocations"]]),
                "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{job['Id']}",
                "published": to_iso(job["PostedDate"]),
            }
        total = found["TotalJobsCount"]
        offset += ORACLE_PAGE


class Eightfold:
    def __init__(self, token):
        self.host, self.domain = token.split("|")
        self.delay = EIGHTFOLD_DELAY
        self.older_api = False

    def get(self, path):
        for left in range(EIGHTFOLD_TRIES - 1, -1, -1):
            pause(self.delay)
            runs.count(requests=1)
            try:
                response = requests.get(f"https://{self.host}{path}domain={self.domain}", headers=HEADERS, timeout=60)
            except (requests.ConnectionError, requests.Timeout):
                if not left:
                    raise
                runs.count(retries=1)
                pause(EIGHTFOLD_WAIT)
                continue
            refused = response.status_code == 403 and "PCSX" not in response.text
            if response.status_code != 429 and response.status_code < 500 and not refused:
                self.delay = max(EIGHTFOLD_DELAY, self.delay * 0.9)
                break
            runs.count(retries=1)
            if response.status_code == 429:
                self.delay = EIGHTFOLD_SLOW
            elif left:
                pause(EIGHTFOLD_WAIT)
        response.raise_for_status()
        return response

    def ask(self, path, older_path):
        if not self.older_api:
            try:
                return self.get(path).json()["data"]
            except requests.HTTPError as error:
                if "PCSX" not in error.response.text:
                    raise
                self.older_api = True
        return self.get(older_path).json()

    def page(self, start):
        found = self.ask(f"/api/pcsx/search?query=&start={start}&sort_by=timestamp&",
                         f"/api/apply/v2/jobs?start={start}&num={EIGHTFOLD_PAGE}&sort_by=timestamp&")
        return found["count"], [self.job(posting) for posting in found["positions"]]

    def details(self, job_id):
        number = job_id.split(":")[1]
        return self.ask(f"/api/pcsx/position_details?position_id={number}&", f"/api/apply/v2/jobs/{number}?")

    def job(self, posting):
        posted = posting.get("postedTs") or posting.get("t_create")
        return self.row(posting["id"], posting["name"], all_places(None, posting["locations"] or []),
                        to_iso(posted * 1000) if posted else None)

    def row(self, number, title, location, published, note=None):
        return {"job_id": f"{self.host}:{number}", "title": title, "location": location,
                "url": f"https://{self.host}/careers/job/{number}", "published": published, "posted_note": note}

    def listed(self):
        text = self.get("/careers/sitemap.xml?").text
        return {f"{self.host}:{number}": (unquote(title).replace("-", " "), day)
                for entry in text.split("<url>") for number, title, day in EIGHTFOLD_ENTRY.findall(entry)}

    def saved(self):
        if not DB_PATH.exists():
            return {}
        db = sqlite3.connect(DB_PATH, timeout=60)
        rows = db.execute("SELECT job_id, title, location, published, posted_note FROM jobs WHERE ats = 'eightfold' "
                          "AND job_id LIKE ?", (f"{self.host}:%",)).fetchall()
        db.close()
        return {row[0]: self.row(row[0].split(":")[1], *row[1:]) for row in rows}


def eightfold_board(token):
    site = Eightfold(token)
    listed, saved = site.listed(), site.saved()
    if not listed:
        raise ValueError("the site's own job list came back empty")
    old = (datetime.now(timezone.utc) - timedelta(days=EIGHTFOLD_OLD_DAYS)).isoformat()
    found, start, total = {}, 0, 1
    while start < total:
        total, jobs = site.page(start)
        unknown = [job for job in jobs if job["job_id"] not in saved and job["job_id"] not in found]
        found.update({job["job_id"]: job for job in jobs})
        start += EIGHTFOLD_PAGE
        if not unknown or all((job["published"] or old) < old for job in jobs):
            break
    for job_id, (title, day) in listed.items():
        if job_id in found:
            continue
        if job_id in saved:
            found[job_id] = saved[job_id]
        elif saved or day > old[:10]:
            try:
                found[job_id] = site.job(site.details(job_id))
            except requests.HTTPError as error:
                if error.response.status_code != 404:
                    raise
        else:
            found[job_id] = site.row(job_id.split(":")[1], title, "", to_iso(day), "30+ days")
    return list(found.values())


def amazon_search(country, **search):
    params = {"normalized_country_code[]": country, "result_limit": AMAZON_PAGE, "sort": "recent", **search}
    for left in range(AMAZON_TRIES - 1, -1, -1):
        pause(DELAY_SECONDS)
        runs.count(requests=1)
        try:
            response = requests.get(AMAZON_SEARCH, params=params, headers=HEADERS, timeout=60)
            if left and (response.status_code == 429 or response.status_code >= 500):
                raise requests.ConnectionError(f"HTTP {response.status_code}")
        except (requests.ConnectionError, requests.Timeout):
            if not left:
                raise
            runs.count(retries=1)
            pause(AMAZON_WAIT)
            continue
        response.raise_for_status()
        return response.json()


def amazon_job(posting):
    places = [json.loads(place).get("normalizedLocation") for place in posting["locations"] or []]
    return {
        "job_id": posting["id_icims"],
        "title": posting["title"],
        "location": all_places(posting["normalized_location"], places),
        "url": f"https://www.amazon.jobs{posting['job_path']}",
        "published": datetime.strptime(posting["posted_date"], "%B %d, %Y").replace(tzinfo=timezone.utc).isoformat(),
    }


def amazon_board(country):
    facets = amazon_search(country, **{"facets[]": "business_category"})["facets"]["business_category_facet"]
    groups = {name: count for facet in facets for name, count in facet.items()}
    if not groups or max(groups.values()) >= AMAZON_CAP:
        raise ValueError("Amazon's groups are missing or too big to read in full")
    found = {}
    for group in groups:
        offset, total = 0, 1
        while offset < total:
            page = amazon_search(country, **{"business_category[]": group, "offset": offset})
            total = page["hits"]
            found.update({posting["id_icims"]: amazon_job(posting) for posting in page["jobs"]})
            offset += AMAZON_PAGE
    if len(found) < sum(groups.values()) * CLOSE_ENOUGH:
        raise ValueError(f"read only {len(found)} of {sum(groups.values())} Amazon jobs")
    return list(found.values())


def listed_date(posted_on):
    match = POSTED_AGO.search(posted_on or "")
    if not match:
        return None
    word = match.group(1).lower()
    days = 0 if word == "today" else 1 if word == "yesterday" else int(match.group(2))
    day = datetime.now(timezone.utc).date() - timedelta(days=days)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).isoformat()


def known_dates(ats, prefix):
    if not DB_PATH.exists():
        return {}
    db = sqlite3.connect(DB_PATH)
    rows = db.execute(
        "SELECT job_id, location, published FROM jobs WHERE ats = ? AND job_id LIKE ?",
        (ats, prefix + "%"),
    ).fetchall()
    db.close()
    return {job_id: (location, published) for job_id, location, published in rows}


class WorkdayError(Exception):
    def __init__(self, status_code):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def workday_session(host, site):
    session = browser_requests.Session(impersonate="chrome")
    page_url = f"{host}/en-US/{site}"
    workday_send(session, "GET", page_url, None, lambda response: response.text)
    session.headers.update({"Accept": "application/json", "Referer": page_url})
    return session


def workday_send(session, method, url, payload, read):
    problem = None
    for attempt in range(WORKDAY_TRIES):
        if attempt:
            pause(5 * 2 ** (attempt - 1))
            runs.count(retries=1)
        runs.count(requests=1)
        try:
            response = session.request(method, url, json=payload, timeout=30)
            if response.status_code == 200:
                return read(response)
            problem = WorkdayError(response.status_code)
        except (browser_requests.RequestsError, ValueError) as e:
            problem = e
        if isinstance(problem, WorkdayError) and problem.status_code != 429 and problem.status_code < 500:
            break
    raise problem


def workday_request(session, method, url, payload=None):
    return workday_send(session, method, url, payload, lambda response: response.json())


def workday_page(session, page_url, facets, offset):
    pause(WORKDAY_DELAY)
    payload = {"appliedFacets": facets, "limit": WORKDAY_PAGE, "offset": offset, "searchText": ""}
    return workday_request(session, "POST", page_url, payload)


def flat_facets(facets):
    found = []
    for facet in facets or []:
        values = facet.get("values") or []
        if values and all("id" in v and "count" in v for v in values):
            counts = [v["count"] for v in values]
            found.append({"name": facet["facetParameter"], "groups": {v["id"]: v["count"] for v in values},
                          "covers": sum(counts), "biggest": max(counts)})
        else:
            found += flat_facets([v for v in values if "values" in v])
    return found


def expected_total(facets):
    sizes = sorted((f["covers"] for f in facets), reverse=True)
    for bigger, smaller in zip(sizes, sizes[1:]):
        if smaller >= bigger * CLOSE_ENOUGH:
            return max(WORKDAY_CAP, bigger)
    return max([WORKDAY_CAP] + sizes[:1])


def batches(groups):
    batch, size = [], 0
    for group, count in groups.items():
        if batch and (size + count > WORKDAY_BATCH_JOBS or len(batch) == WORKDAY_BATCH_GROUPS):
            yield batch, size
            batch, size = [], 0
        batch.append(group)
        size += count
    yield batch, size


def split_cost(facet):
    split_again = facet["biggest"] / 2 if facet["biggest"] >= WORKDAY_CAP else 0
    return len(list(batches(facet["groups"]))) + (facet["covers"] + split_again) / WORKDAY_PAGE


def workday_read(session, page_url, facets, expected=None):
    first = workday_page(session, page_url, facets, 0)
    total = first.get("total") or 0
    found = {p.get("externalPath"): p for p in first.get("jobPostings") or []}
    if total == WORKDAY_CAP:
        choices = [f for f in flat_facets(first.get("facets")) if f["name"] not in facets and len(f["groups"]) > 1
                   and f["covers"] >= WORKDAY_CAP / 2]
        expected = expected or expected_total(choices)
        choices.sort(key=lambda f: (f["covers"] < expected * CLOSE_ENOUGH, split_cost(f)))
        for facet in choices[:3]:
            for batch, size in batches(facet["groups"]):
                part, _ = workday_read(session, page_url, {**facets, facet["name"]: batch}, size)
                found.update(part)
            if len(found) >= expected * CLOSE_ENOUGH:
                return found, expected
    for offset in range(WORKDAY_PAGE, total, WORKDAY_PAGE):
        page = workday_page(session, page_url, facets, offset).get("jobPostings") or []
        if not page:
            break
        found.update({p.get("externalPath"): p for p in page})
    return found, expected or total


def us_group(facets):
    for facet in facets or []:
        for value in facet.get("values") or []:
            if "values" in value:
                nested = us_group([value])
                if nested:
                    return nested
            elif "id" in value and US_NAME.fullmatch((value.get("descriptor") or "").strip()):
                return {facet["facetParameter"]: [value["id"]]}
    return None


def workday_list(session, page_url):
    company = page_url.split("/")[-3]
    first = workday_page(session, page_url, {}, 0)
    facets = first.get("facets")
    size = first.get("total") or 0
    if size == WORKDAY_CAP:
        size = expected_total(flat_facets(facets))
    only_us = us_group(facets) if size >= WORKDAY_HUGE else None
    if size >= WORKDAY_CAP:
        print(f"  {company}: big board, about {size} jobs, reading {'only the US ones' if only_us else 'all of them'}...", flush=True)
    found, expected = workday_read(session, page_url, only_us or {})
    if size >= WORKDAY_CAP:
        print(f"  {company}: read {len(found)} of about {expected} jobs", flush=True)
    return [posting for path, posting in found.items() if path]


def workday_detail(session, detail_url):
    pause(WORKDAY_DELAY)
    runs.count(job_pages=1)
    try:
        info = workday_request(session, "GET", detail_url).get("jobPostingInfo") or {}
    except Exception:
        return None, None
    places = [info.get("location")] + list(info.get("additionalLocations") or [])
    location = "; ".join(p for p in places if p)
    return location or None, to_iso(info.get("startDate"))


def workday_api(tenant, server, site):
    return f"https://{tenant}.{server}.myworkdayjobs.com/wday/cxs/{tenant.replace('-', '_')}/{site}"


def workday_board(token):
    tenant, server, site = [part.strip() for part in token.split("|")]
    host = f"https://{tenant}.{server}.myworkdayjobs.com"
    api = workday_api(tenant, server, site)
    prefix = f"{tenant}:"
    known = known_dates("workday", prefix)
    rules = load_rules()
    session = workday_session(host, site)
    jobs = []
    to_date = []
    for posting in workday_list(session, f"{api}/jobs"):
        path = posting.get("externalPath") or ""
        job_id = prefix + path
        old_location, old_published = known.get(job_id, (None, None))
        too_old = "30+" in (posting.get("postedOn") or "")
        places = posting.get("locationsText") or ""
        job = {
            "job_id": job_id,
            "title": posting.get("title"),
            "location": old_location or places,
            "url": f"{host}/en-US/{site}{path}",
            "published": old_published or listed_date(posting.get("postedOn")),
            "posted_note": "30+ days" if too_old and old_published is None else None,
        }
        jobs.append(job)
        needs_places = not job["location"] or MANY_PLACES.match(job["location"])
        if too_old or (job["published"] is not None and not needs_places):
            continue
        verdict, _ = check_title(rules, job["title"] or "")
        if verdict != "drop":
            to_date.append((job, f"{api}{path}"))
    if to_date:
        print(f"  {tenant}: opening {len(to_date)} job pages for dates or full location lists...", flush=True)
    failed = 0
    for job, detail_url in to_date:
        location, published = workday_detail(session, detail_url)
        if location:
            job["location"] = location
        job["published"] = published or job["published"]
        if job["published"] is None:
            failed += 1
    if failed:
        print(f"  {tenant}: {failed} post dates missing, the next sync will try them again")
    return jobs


BOARDS = {
    "greenhouse": greenhouse_board,
    "lever": lever_board,
    "ashby": ashby_board,
    "workday": workday_board,
    "oracle": oracle_board,
    "eightfold": eightfold_board,
    "amazon": amazon_board,
    "workable": workable_board,
    "rippling": rippling_board,
    "bamboohr": bamboohr_board,
    "applytojob": applytojob_board,
    "breezy": breezy_board,
    "workforcenow": workforcenow_board,
    "myjobs.adp": myjobs_board,
    "paylocity": paylocity_board,
    "csod": csod_board,
    "gem": gem_board,
    "successfactors": successfactors_board,
    "jobvite": jobvite_board,
    "ibm": ibm_board,
    "google": google_board,
    "apple": apple_board,
    "tiktok": tiktok_board,
    "careersite": careersite_board,
    "smartrecruiters": smartrecruiters_board,
    "ultipro": ultipro_board,
    "brassring": brassring_board,
}
LISTS = {"rippling": rippling_list, "bamboohr": bamboohr_list, "jobvite": jobvite_list, "successfactors": successfactors_list}


def load_watchlist(path=WATCHLIST, discovered=True):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [row for row in csv.DictReader(f) if row.get("company")]
    if not discovered or not DB_PATH.exists():
        return rows
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    try:
        found = db.execute("SELECT company, ats, token FROM companies WHERE status = 'watch'").fetchall()
    except sqlite3.OperationalError:
        found = []
    finally:
        db.close()
    listed = {(row["ats"].strip().lower(), row["token"].strip().lower()) for row in rows}
    for row in found:
        if (row["ats"], row["token"].lower()) not in listed:
            rows.append({"company": row["company"], "ats": row["ats"], "token": row["token"], "tags": "discovered"})
    return rows


def fetch_company(row):
    ats, token = row["ats"].strip().lower(), row["token"].strip()
    with runs.step("read board", f"{row['company']} ({ats}: {token})") as step:
        jobs, error = read_board(row, ats, token, step)
        step.note(system=ats, jobs=len(jobs))
        return jobs, error


def read_board(row, ats, token, step):
    fetcher = BOARDS.get(ats)
    if fetcher is None:
        step.fail(ValueError(f"no fetcher for ats '{row['ats']}' yet"))
        return [], f"no fetcher for ats '{row['ats']}' yet"
    try:
        jobs = list(fetcher(token))
    except (requests.HTTPError, WorkdayError) as e:
        step.fail(e)
        code = e.status_code if isinstance(e, WorkdayError) else e.response.status_code
        if code in (429, 503):
            return [], f"HTTP {code} (site is blocking or rate limiting us, try again later)"
        return [], f"HTTP {code} (check the token)"
    except Exception as e:
        step.fail(e)
        return [], type(e).__name__
    for job in jobs:
        job["company"] = row["company"]
        job["ats"] = row["ats"]
    return jobs, None
