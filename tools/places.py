import csv
import html
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Literal

import requests

from fresh_jobs.choose.filters import check_location, check_title
from fresh_jobs.find import discover, vc
from fresh_jobs.find.boards import load_watchlist
from shared import runs
from tools.careers import ELSEWHERE, NOT_LISTED
from tools.careers import LISTED as LISTED_THERE
from tools.companies import BUILDER, LISTED, MAX_COMPANIES, SOFTWARE, Company, off_limits, page_text
from tracker import state

SWE_JOB_LISTS = "https://swejoblists.com/download/jobs.csv"
FAST_AI_JOBS = "https://www.fastaijobs.com/data/companies.json"
HACKER_NEWS = "https://hn.algolia.com/api/v1/search_by_date"
GITHUB = "https://api.github.com"
TIMEOUT = 30
LINE_CHARS = 220
LAUNCH_DAYS = 180
HIRING_DAYS = 90
REPO_DAYS = 60
REPOS = 15
UNKNOWN = 9
EMAIL_SITES = {"linkedin.com": "LinkedIn", "glassdoor.com": "Glassdoor", "builtin.com": "Built In", "hi.wellfound.com": "Wellfound"}
NAME_ENDINGS = {"inc", "corp", "corporation", "llc", "ltd", "limited", "co", "company", "technology", "technologies"}
OTHER_NAMES = {"amazonwebservices": "amazon", "amazoncom": "amazon", "amazoncomservices": "amazon", "aws": "amazon"}
AI_TRAINING = {"dataannotation", "afterquery", "opentrain", "opentrainai"}
AI_TRAINER = re.compile(r"\bAI trainer\b", re.I)
NOT_THERE = {NOT_LISTED: " (we didn't see the job there, so it may be closed)", ELSEWHERE: " (its jobs are on a site we can't read, so use the link above)", LISTED_THERE: ""}
REPO_NAME = re.compile(r"(?:https?://github\.com/)?([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
REPO_LINK = re.compile(r"\]\((?!https?:|mailto:|#)\.?/?")
LAUNCH = re.compile(r"Launch HN: (.+?)(?: \(YC \w+\))? [–—-] (.+)")
HIRING = re.compile(r"(.+?)(?: \(YC \w+\))? is (?:hiring|looking)", re.I)
LINK = re.compile(r'href="(https?://[^"]+)"')
BIG_SITES = re.compile(r"(?:^|\.)(?:google|ycombinator|gist\.github|github|youtube|youtu|notion|docsend|calendly|medium|substack|loom)\.(?:com|site|so|be)$")


def since(days):
    return int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())


def own_site(links):
    return next((link for link in links if not vc.board_from_link(link) and not vc.OTHER_ATS.search(link) and not off_limits(link)
                 and not vc.NOT_COMPANY.search(vc.host_of(link)) and not BIG_SITES.search(vc.host_of(link))), "")


def short_name(name):
    parts = vc.words(name)
    while len(parts) > 1 and parts[-1] in NAME_ENDINGS:
        parts.pop()
    short = "".join(parts)
    return OTHER_NAMES.get(short, short)


class Places:
    def __init__(self, companies):
        self.companies = companies
        self.read = {}
        self.sites = None

    def get(self, url, **options):
        asked = url, str(options)
        if asked in self.read:
            return self.read[asked]
        site = vc.host_of(url)
        if site in self.companies.refused:
            raise ValueError(f"{site} refused earlier in this run, so leave it alone")
        try:
            reply = requests.get(url, timeout=TIMEOUT, **{"headers": vc.HEADERS, **options})
        except requests.RequestException:
            raise ValueError(f"{site} didn't answer")
        if reply.status_code in (401, 403, 429):
            self.companies.refused.add(site)
            raise ValueError(f"{site} refused (HTTP {reply.status_code}), so leave it alone for this run")
        if not reply.ok:
            raise ValueError(f"{site} answered HTTP {reply.status_code}")
        self.read[asked] = reply
        return reply

    def offer(self, source, entries):
        boards = {(ats, token.lower()): (ats, token) for entry in entries for ats, token in entry["boards"]}
        names = {(ats, token.lower()): entry["name"] for entry in reversed(entries) for ats, token in entry["boards"]}
        taken = self.companies.take_in(list(boards.values()), source, names)
        known = self.companies.known_names() | self.companies.shown.keys()
        others = {}
        for entry in entries:
            if not entry["boards"] and vc.squash(entry["name"]) not in known:
                others.setdefault(vc.squash(entry["name"]), entry)
        page = dict(list(others.items())[:LISTED])
        self.companies.shown |= dict.fromkeys(page, source)
        self.companies.remember(source)
        lines = [f"Source: {source}. {taken['summary']}.", *taken["lines"]]
        if page:
            lines.append(f"{len(others)} companies we don't know, without a job board link. The first {len(page)}, pass the promising ones to investigate:")
            lines += [f"- {entry['name']}: {entry['line'][:LINE_CHARS]}" + (f" ({entry['site']})" if entry["site"] else "") for entry in page.values()]
        return "\n".join(lines)

    def free_list(self, name: Literal["SWE Job Lists", "Fast AI Jobs"]) -> str:
        """Reads a free list, tests its job boards that are new to us and shows new companies without one. Use it again for the next ones.

        Args:
            name: SWE Job Lists has thousands of current software jobs. Fast AI Jobs has about 3,000 funded AI startups, newest funding first.
        """
        return self.offer(name, self.swe_job_lists() if name == "SWE Job Lists" else self.fast_ai_jobs())

    def swe_job_lists(self):
        found = {}
        for job in csv.DictReader(io.StringIO(self.get(SWE_JOB_LISTS).text)):
            area = check_location(self.companies.rules, job["Location"])[1]
            if "intern" in job["Type"].lower() or area is None or check_title(self.companies.rules, job["Title"])[0] == "drop":
                continue
            entry = found.setdefault(vc.squash(job["Company"]), {"name": job["Company"], "area": area, "jobs": [], "boards": [], "site": ""})
            entry["area"] = min(entry["area"], area)
            entry["jobs"].append(f"{job['Title']} in {job['Location']}")
            board = vc.board_from_link(job["Apply URL"])
            if board and board not in entry["boards"]:
                entry["boards"].append(board)
        return [{**entry, "line": "; ".join(entry["jobs"][:3])} for entry in sorted(found.values(), key=lambda entry: entry["area"])]

    def fast_ai_jobs(self):
        entries = []
        listed = self.get(FAST_AI_JOBS).json()["companies"]
        for company in sorted(listed, key=lambda company: company.get("recentFundingDate") or "", reverse=True):
            if not company.get("jobCount"):
                continue
            jobs = company.get("jobSource") or {}
            boards = [(jobs["platform"], jobs["board"])] if jobs.get("platform") in ("ashby", "greenhouse", "lever") and jobs.get("board") else []
            line = f"{company.get('recentFundingStage') or 'no funding listed'}, {company.get('employeeCount') or '?'} people. {company.get('description') or ''}"
            entries.append({"name": company["name"], "line": line, "boards": boards, "site": company.get("website") or ""})
        return entries

    def hacker_news(self, kind: Literal["who is hiring", "startup launches", "startups hiring"]) -> str:
        """Reads Hacker News, tests job boards that are new to us and shows new companies without one. Use it again for the next ones.

        Args:
            kind: who is hiring is this month's thread where companies post their own jobs. startup launches are startups that launched in the last six months.
                startups hiring are recent hiring posts by young startups.
        """
        read = {"who is hiring": self.who_is_hiring, "startup launches": self.launches, "startups hiring": self.startups_hiring}[kind]
        source, entries = read()
        return self.offer(source, entries)

    def posts(self, **ask):
        return self.get(HACKER_NEWS, params={"hitsPerPage": 1000, **ask}).json()["hits"]

    def who_is_hiring(self):
        thread = next(post for post in self.posts(tags="story,author_whoishiring", hitsPerPage=10) if "who is hiring" in post["title"].lower())
        entries = []
        for post in self.posts(tags=f"comment,story_{thread['objectID']}"):
            text = html.unescape(post.get("comment_text") or "")
            header = " ".join(re.sub(r"<[^>]+>", " ", text.split("<p>")[0]).split())
            if str(post["parent_id"]) != thread["objectID"] or "|" not in header or not SOFTWARE.search(text) or not BUILDER.search(text):
                continue
            areas = [check_location(self.companies.rules, part)[1] for part in header.split("|")[1:]]
            if None in areas and not any(area is not None and area < UNKNOWN for area in areas):
                continue
            name = re.sub(r"\(.*?\)|https?://\S+", "", header.split("|")[0]).strip()
            if name:
                entries.append({"name": name, "line": header.partition("|")[2].strip(), "boards": vc.boards_in(text), "site": own_site(LINK.findall(text)),
                                "area": min([area for area in areas if area is not None], default=UNKNOWN)})
        return "Hacker News " + thread["title"].removeprefix("Ask HN: "), sorted(entries, key=lambda entry: entry["area"])

    def launches(self):
        entries = []
        for post in self.posts(tags="launch_hn", numericFilters=f"created_at_i>{since(LAUNCH_DAYS)}"):
            if match := LAUNCH.match(post["title"]):
                links = [post.get("url") or "", *LINK.findall(html.unescape(post.get("story_text") or ""))]
                entries.append({"name": match[1], "line": match[2], "boards": [], "site": own_site(filter(None, links))})
        return "Hacker News startup launches", entries

    def startups_hiring(self):
        entries = []
        for post in self.posts(tags="job", numericFilters=f"created_at_i>{since(HIRING_DAYS)}"):
            if match := HIRING.match(post["title"]):
                link = post.get("url") or ""
                entries.append({"name": match[1], "line": post["title"], "boards": vc.boards_in(link), "site": own_site([link] if link else [])})
        return "Hacker News startups hiring", entries

    def find_repos(self, words: str) -> str:
        """Searches public GitHub repos updated in the last two months, such as lists of new grad jobs or of startups in one city.

        Args:
            words: Two to four words, such as new grad jobs or nyc startups.
        """
        day = datetime.fromtimestamp(since(REPO_DAYS), timezone.utc).date().isoformat()
        reply = self.get(f"{GITHUB}/search/repositories", params={"q": f"{words} pushed:>{day}", "per_page": REPOS})
        read = {row["url"] for row in self.companies.db.execute("SELECT url FROM agent_pages")}
        repos = [f"- {repo['full_name']}: {repo['stargazers_count']} stars, updated {repo['pushed_at'][:10]}{', read before' if 'GitHub ' + repo['full_name'] in read else ''}. "
                 f"{(repo['description'] or '')[:LINE_CHARS]}" for repo in reply.json()["items"]]
        return "\n".join([f"{len(repos)} repos. Open the promising ones with read_repo.", *repos])

    def read_repo(self, repo: str, part: int = 1, full_text: bool = False) -> str:
        """Reads a public GitHub repo's front page, tests the job boards on it that are new to us and lists the companies it names that are new to us.

        Args:
            repo: Owner and name, such as octocat/hello-world.
            part: Long pages come in parts. Ask for part 2 to read on.
            full_text: True returns the page's own words instead of the list. It costs much more, so use it only when you need the exact words.
        """
        name = REPO_NAME.fullmatch(repo.strip())
        if not name:
            raise ValueError("write the repo as owner/name")
        page = self.get(f"{GITHUB}/repos/{name[1]}/readme", headers={**vc.HEADERS, "Accept": "application/vnd.github.raw+json"})
        source = f"GitHub {name[1]}"
        taken = self.companies.take_in(vc.boards_in(page.text), source)
        self.companies.remember(source)
        text = REPO_LINK.sub(f"](https://github.com/{name[1]}/blob/HEAD/", page_text(page))
        return f"Source: {source}. " + self.companies.show_page(source, text, part, full_text, taken)

    def website_of(self, name):
        if self.sites is None:
            self.sites = {}
            for read in (lambda: self.get(FAST_AI_JOBS).json()["companies"], lambda: json.loads(vc.fetch_vc(vc.VCS["y combinator"][0]))):
                try:
                    self.sites |= {vc.squash(company["name"]): company["website"] for company in read() if company.get("website")}
                except (requests.RequestException, ValueError):
                    continue
        return self.sites.get(vc.squash(name), "")

    def job_emails(self) -> str:
        """Takes the next new companies from the person's own job alert emails, finds their job boards or careers pages and judges their jobs. Use it again for the next ones."""
        return self.look_up_emails()[0]

    def look_up_emails(self):
        db = state.connect()
        try:
            waiting = state.waiting_alert_jobs(db)
            known, new, done = self.companies.known_names(), {}, []
            in_sync = {short_name(row["company"]): row["company"] for row in load_watchlist()}
            same, training = {}, 0
            for job in waiting:
                key = vc.squash(job["company"])
                if key in AI_TRAINING or AI_TRAINER.search(job["title"]):
                    training += 1
                    done.append(job)
                    continue
                fits = discover.fits(self.companies.rules, {"title": job["title"], "location": job["place"]})
                if key and key not in known and fits and short_name(job["company"]) in in_sync:
                    same[job["company"]] = in_sync[short_name(job["company"])]
                    done.append(job)
                elif key and key not in known and fits:
                    new.setdefault(key, []).append(job)
                else:
                    done.append(job)
            state.mark_alert_jobs(db, done)
            batch = dict(list(new.items())[:MAX_COMPANIES])
            skipped = "".join(f"\nSkipped {name}, your sync already has it as {ours}" for name, ours in same.items())
            skipped += f"\nSkipped {training} AI training jobs" if training else ""
            if not batch:
                return f"{len(waiting)} jobs waiting from job emails, none at a new company that fits.{skipped}", 0
            for key, jobs in batch.items():
                source = f"{EMAIL_SITES.get(jobs[0]['sender'].lower().split('@')[1], 'job')} emails"
                self.companies.shown[key] = source
                self.companies.wanted |= {vc.squash(job["title"]) for job in jobs}
                self.companies.remember(source)
            websites = {key: self.website_of(jobs[0]["company"]) for key, jobs in batch.items()}
            sites, lines = self.find_sites({key: jobs for key, jobs in batch.items() if not websites[key]})
            companies = [Company(name=jobs[0]["company"], website=websites[key] or sites[key][0]) for key, jobs in batch.items()]
            lines.append(self.companies.investigate(companies, "job emails"))
            lines = "\n".join(lines)
            self.keep_not_found(batch, sites)
            state.mark_alert_jobs(db, [job for jobs in batch.values() for job in jobs])
        finally:
            db.close()
        left = len(new) - len(batch)
        return f"{len(waiting)} jobs waiting from job emails, {len(new)} new companies that fit, {left} left after these.{skipped}\n{lines}", left

    def find_site(self, jobs):
        name = jobs[0]["company"]
        try:
            return self.companies.careers.find_site(name, jobs)
        except Exception as error:
            print(f"     couldn't look for the website of {name}: {runs.explain(error)[:100]}", flush=True)
            return "", NOT_LISTED

    def find_sites(self, batch):
        if not batch:
            return {}, []
        with ThreadPoolExecutor(MAX_COMPANIES) as pool:
            sites = dict(zip(batch, pool.map(self.find_site, batch.values())))
        found = [batch[key][0]["company"] for key, (url, _) in sites.items() if url]
        lines = [f"Found by trying likely addresses: {', '.join(found)}"] if found else []
        return sites, lines

    def keep_not_found(self, batch, sites):
        read = {vc.squash(board["name"]) for board in self.companies.saved if board["judged"]}
        agencies = {vc.squash(row["company"]) for row in self.companies.db.execute("SELECT company FROM companies WHERE status = 'agency'")}
        for key, jobs in batch.items():
            if key not in read | agencies:
                titles = {}
                for job in jobs:
                    title = vc.squash(job["title"]), job["place"]
                    if title not in titles or job["link"] and not titles[title]["link"]:
                        titles[title] = job
                lines = [f"{job['title']}, {job['place'] or 'place not listed'}" + (f"\n      {job['link']}" if job["link"] else "") for job in titles.values()]
                url, listed = sites.get(key, ("", NOT_LISTED))
                if url:
                    lines.append(f"its own site: {url}" + NOT_THERE[listed])
                self.companies.not_found.append("\n    ".join([f"{jobs[0]['company']} ({self.companies.shown[key]}, {jobs[0]['email_date']})", *lines]))