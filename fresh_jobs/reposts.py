import re
from datetime import date, datetime, timezone

from fresh_jobs.boards import get

HISTORY_URL = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json"
MIN_GAP_DAYS = 7
WORKDAY = re.compile(r"https://([^./]+)\.wd\d+\.myworkdayjobs\.com/.*_([^_/?]*?\d[^_/?]*?)(?:-\d{1,2})?(?:/apply[^?]*|/)?(?:\?.*)?$", re.I)
GREENHOUSE = re.compile(r"greenhouse\.io/.*?jobs/(\d+)|[?&]gh_jid=(\d+)", re.I)
ASHBY_OR_LEVER = re.compile(r"(?:ashbyhq\.com|lever\.co)/.*?([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def job_key(url):
    match = WORKDAY.match(url)
    if match:
        return "workday", match.group(1).lower(), match.group(2).lower()
    match = GREENHOUSE.search(url)
    if match:
        return "greenhouse", match.group(1) or match.group(2)
    match = ASHBY_OR_LEVER.search(url)
    if match:
        return "id", match.group(1).lower()
    return None


def load_history():
    try:
        listings = get(HISTORY_URL)
    except Exception as e:
        print(f"Could not load the older dates ({type(e).__name__}), so some reposts won't be labeled this time")
        return {}
    history = {}
    for listing in listings:
        key = job_key(listing.get("url") or "")
        posted = listing.get("date_posted")
        if not key or not posted:
            continue
        day = datetime.fromtimestamp(posted, tz=timezone.utc).date().isoformat()
        if day < history.get(key, "9999"):
            history[key] = day
    return history


def oldest_day(job, history):
    days = [job["date_key"], (job["first_published"] or "")[:10], history.get(job_key(job["url"]), "")]
    return min(day for day in days if day)


def repost_label(job):
    first = date.fromisoformat(job["oldest"])
    if (date.fromisoformat(job["date_key"]) - first).days < MIN_GAP_DAYS:
        return ""
    weeks = (date.today() - first).days // 7
    year = f", {first.year}" if first.year != date.today().year else ""
    return f"  [reposted, first seen {first:%b} {first.day}{year}, {weeks} week{'' if weeks == 1 else 's'} ago]"