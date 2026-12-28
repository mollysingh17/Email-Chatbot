import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Literal

import requests
from pydantic import BaseModel

from fresh_jobs.choose import judge
from fresh_jobs.choose.descriptions import company_texts
from fresh_jobs.choose.filters import check_location, check_title, load_rules
from fresh_jobs.find import discover, vc
from fresh_jobs.find.boards import BOARDS, WORKDAY_PAGE, listed_date, load_watchlist, workday_api, workday_request, workday_session
from fresh_jobs.store import now
from shared import runs
from tools.pages import OFF_LIMITS, PAGE_NOTES, READ_PAGE, is_public, links_on, off_limits, page_text

SOURCE = "discovery agent"
JOB_BOARDS = ["jobs.ashbyhq.com", "job-boards.greenhouse.io", "boards.greenhouse.io", "jobs.lever.co", "myworkdayjobs.com"]
SITE_PAUSE = 3
SITE_PAGES = 30
FEWER_PAGES = {"wellfound.com": 5}
PAGE_CHARS = 10000
READ_CHARS = 30000
SHORT_PAGE = 1500
LISTED = 25
NOTE_CHARS = 160
LINKS_SHOWN = 8
MAX_BOARDS = 75
MAX_COMPANIES = 10
JUDGE_DAYS = 30
JUDGE_JOBS = 10
JUDGE_WORKERS = 12
READ_WORKERS = 12
LOOK_AGAIN = ("watch", "ok", "new", "no software")
JUDGED_BOARDS = ("ashby", "greenhouse", "lever", "workday", "workable")
WORKDAY_TITLES = ("software engineer", "new grad software", "data engineer", "AI engineer", "developer")
SOFTWARE = re.compile(r"software|full[ -]?stack|front[ -]?end|back[ -]?end|\bAI\b|\bML\b|machine learning|\bLLM|agentic|(data|analytics) engineer|dev(sec)?ops|site reliability|founding engineer|firmware|embedded (software|systems?|linux|engineer)|avionics|(cloud|platform|infrastructure)\b.*\bengineer|programmer|technical staff|quant"
                      r"|(web|python|java|c\+\+|\.net|sql|applications?|systems?)\b.*\bdeveloper", re.I)
BUILDER = re.compile(r"engineer|developer|programmer|scientist|technical staff", re.I)
GIG = re.compile(r"(per|each) (accepted |approved |completed )?task\b", re.I)
NOT_THE_EMPLOYER = re.compile(rf"independent contractor|freelanc|{GIG.pattern}|(on behalf of|for) (one of )?(a|our) (partner|client)|(partner|client) compan(y|ies)", re.I)
AGENCY = {"type": "object", "properties": {"agency": {"type": "boolean"}, "why": {"type": "string"}}, "required": ["agency", "why"], "additionalProperties": False}
PROFILE = re.compile(r"/(?:company|companies|startups?|organizations?)/([^/?#]+)/?$", re.I)
WEBSITE_LABEL = re.compile(r"website|homepage|visit", re.I)
NO_WEBSITE = "no website listed"
NAME_IN_TITLE = re.compile(r"(?:.* @ |^Job Application for .* at )(.+)$")


class Company(BaseModel):
    name: str
    website: str = ""


def judge_version():
    params = judge.request_params({"company": "", "title": "", "description": ""})
    prompt = json.dumps([params["system"], params["output_config"]["format"]], sort_keys=True)
    return hashlib.sha256(prompt.encode()).hexdigest()[:8]


def tally(reasons):
    return ", ".join(f"{reason} ({count})" if count > 1 else reason for reason, count in Counter(reasons).most_common())


class Companies:
    def __init__(self, db, budget, max_searches=0):
        self.db = db
        self.budget = budget
        self.rules = load_rules()
        self.max_searches = self.searches_left = max_searches
        self.saved = []
        self.finds = []
        self.pages = {}
        self.notes = {}
        self.shown = set()
        self.profiles = {}
        self.visits = {}
        self.refused = set()
        self.run_id = None
        self.cutoff = (datetime.now(timezone.utc) - timedelta(days=JUDGE_DAYS)).date().isoformat()

    def known_boards(self):
        known = {board: "in the sync" for board in discover.pinned_boards()}
        for row in self.db.execute("SELECT ats, token, status FROM companies"):
            known.setdefault((row["ats"], row["token"].lower()), row["status"])
        return known

    def known_names(self):
        names = {vc.squash(row["company"]) for row in [*self.db.execute("SELECT company FROM companies"), *load_watchlist(discovered=False)]}
        return names | {row["key"] for row in self.db.execute("SELECT key FROM vc_companies WHERE result NOT LIKE 'error%'")}

    def remember(self, place):
        self.db.execute("INSERT OR REPLACE INTO agent_pages VALUES (?, ?)", (place, now()))
        self.db.commit()

    def read_page(self, url):
        if url in self.pages:
            return self.pages[url]
        if not url.startswith(("http://", "https://")) or not is_public(url):
            raise ValueError("that address doesn't work")
        site = vc.host_of(url).removeprefix("www.")
        if off_limits(url) or site in self.refused:
            raise ValueError("this site doesn't allow automated reading")
        count, last = self.visits.get(site, (0, 0))
        limit = FEWER_PAGES.get(site, SITE_PAGES)
        if count >= limit:
            raise ValueError(f"you already opened {limit} pages on this site, try another source")
        time.sleep(max(0, last + SITE_PAUSE - time.time()))
        try:
            page = requests.get(url, headers=vc.HEADERS, timeout=vc.SITE_TIMEOUT)
        except (requests.RequestException, ValueError):
            raise ValueError("the page didn't open")
        finally:
            self.visits[site] = count + 1, time.time()
        if page.status_code in (401, 403, 429):
            self.refused.add(site)
            raise ValueError(f"the site refused (HTTP {page.status_code}), so leave it alone for this run")
        if off_limits(page.url):
            raise ValueError("this site doesn't allow automated reading")
        if not page.ok or "html" not in page.headers.get("content-type", "html"):
            raise ValueError("the page didn't open")
        self.pages[url] = page
        return page

    def workday_jobs(self, token):
        tenant, server, site = [part.strip() for part in token.split("|")]
        host, api = f"https://{tenant}.{server}.myworkdayjobs.com", workday_api(tenant, server, site)
        session = workday_session(host, site)
        ask = {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": 0, "searchText": ""}
        first = workday_request(session, "POST", f"{api}/jobs", ask)
        ask["appliedFacets"] = discover.us_facet(first.get("facets")) or {}
        jobs = {}
        for title in WORKDAY_TITLES:
            for job in workday_request(session, "POST", f"{api}/jobs", {**ask, "searchText": title}).get("jobPostings") or []:
                path, posted = job.get("externalPath"), job.get("postedOn") or ""
                if path:
                    jobs[path] = {"job_id": f"{tenant}:{path}", "title": job.get("title") or "", "location": job.get("locationsText") or "",
                                  "url": f"{host}/en-US/{site}{path}", "published": "" if "30+" in posted else listed_date(posted) or ""}
        return list(jobs.values())

    def is_software(self, job):
        return check_title(self.rules, job["title"] or "")[0] == "keep" or bool(SOFTWARE.search(job["title"] or ""))

    def hires_software(self, job):
        clear = check_title(self.rules, job["title"] or "")[0] == "keep" or BUILDER.search(job["title"] or "")
        return clear and self.is_software(job) and check_location(self.rules, job["location"])[1] is not None

    def read_jobs(self, board):
        ats, token = board["ats"], board["token"]
        if ats not in JUDGED_BOARDS:
            return True, []
        try:
            jobs = list(self.workday_jobs(token) if ats == "workday" else BOARDS[ats](token))
            if not any(self.hires_software(job) for job in jobs):
                return False, []
            jobs = [job for job in jobs if discover.fits(self.rules, job)]
            if ats == "workday":
                jobs = [job for job in jobs if job["published"] and self.is_software(job)]
            jobs = sorted(jobs, key=lambda job: ((job["published"] or "")[:10] >= self.cutoff, self.is_software(job), job["published"] or ""), reverse=True)[:JUDGE_JOBS]
            texts = dict(company_texts(ats, token, [job["job_id"] for job in jobs]))
        except Exception as error:
            print(f"     couldn't read the jobs of {board['company']}: {runs.explain(error)[:100]}", flush=True)
            return None, []
        found = []
        for job in jobs:
            text = texts.get(job["job_id"])
            text, country = text if isinstance(text, tuple) else (text, "US")
            if isinstance(text, str) and text and country in ("US", ""):
                found.append({**job, "ats": ats, "company": board["company"], "description": text})
        return True, found

    def agency(self, board, jobs):
        names = [vc.squash(name)[:5] for name in (board["company"], board["token"].split("|")[0])]
        named = any(name in vc.squash(job["description"]) for job in jobs for name in names)
        if len(jobs) < 2 or named and sum(bool(NOT_THE_EMPLOYER.search(job["description"])) for job in jobs) * 2 < len(jobs):
            return None
        listings = "\n\n".join(f"{job['title']}\n{job['description'][:800]}" for job in jobs[:5])
        question = (f"These job listings are all on the job board of {board['company']}. Is it a recruiting or staffing agency, a site that reposts other companies' jobs, "
                    "or a freelance marketplace? Answer true only if the listings clearly show that. If they could all be normal jobs at one company, even one that has "
                    f"clients or partners or doesn't say its name, answer false. Say why in a few words.\n\n{listings}")
        message = self.budget.ask("check for agency", board["company"], max_tokens=2000, messages=[{"role": "user", "content": question}],
                                 output_config={"effort": "low", "format": {"type": "json_schema", "schema": AGENCY}})
        try:
            answer = json.loads(next(block.text for block in message.content if block.type == "text"))
        except (StopIteration, ValueError):
            return None
        return answer["why"] if answer["agency"] else None

    def judge_jobs(self, jobs):
        def ask(job):
            early = "freelance, paid per task" if GIG.search(job["description"]) else judge.code_drop(job["description"])
            return ("drop", early, None) if early else (None, *judge.safe_ask(job))

        with ThreadPoolExecutor(JUDGE_WORKERS) as pool:
            answers = list(pool.map(ask, jobs))
        judged = []
        for job, (verdict, answer, usages) in zip(jobs, answers):
            if isinstance(answer, Exception):
                print(f"     couldn't judge {job['company']}: {job['title']} ({runs.explain(answer)[:100]})", flush=True)
                continue
            for usage in usages or []:
                self.budget.cost += runs.token_cost(judge.MODEL, usage.input_tokens, usage.output_tokens, usage.cache_read_input_tokens or 0,
                                                   usage.cache_creation_input_tokens or 0) or 0
            verdict, reason = (verdict, answer) if verdict else judge.decide(answer, job["description"])
            judged.append({**job, "verdict": verdict, "reason": reason})
        return judged

    def judge_boards(self, boards):
        keys = [(board["ats"], board["token"]) for board in boards]
        with ThreadPoolExecutor(READ_WORKERS) as pool:
            read = dict(zip(keys, pool.map(self.read_jobs, boards)))
        skipped = {}
        for board, key in zip(boards, keys):
            software, jobs = read[key]
            if software is False:
                skipped[key] = "no software", "no software jobs"
            elif why := self.agency(board, jobs):
                skipped[key] = "agency", why
        recent = [{**job, "token": token} for (ats, token), (_, found) in read.items() if (ats, token) not in skipped
                  for job in found if (job["published"] or "")[:10] >= self.cutoff]
        judged = defaultdict(list)
        for job in self.judge_jobs(recent):
            judged[job["ats"], job["token"]].append(job)
            self.db.execute("INSERT OR REPLACE INTO agent_jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (job["ats"], job["job_id"], job["token"], job["company"], job["title"], job["location"], job["url"], job["published"],
                             job["verdict"], job["reason"], judge_version(), self.run_id, now()))
        for key in (key for key in keys if read[key][0] is not None):
            self.db.execute("UPDATE companies SET status = ?, error = ? WHERE ats = ? AND token = ?", (*skipped.get(key, ("watch", None)), *key))
        self.db.commit()
        return skipped, judged

    def test_boards(self, boards, source):
        with ThreadPoolExecutor(READ_WORKERS) as pool:
            results = list(pool.map(lambda board: discover.check_board(self.rules, board), boards))
        for board, status, total, fit, error in results:
            self.db.execute("UPDATE companies SET status = ?, open_jobs = ?, fit_jobs = ?, checked_at = ?, error = ? WHERE ats = ? AND token = ?",
                            ("watch" if status == "ok" else status, total, fit, now(), error, board["ats"], board["token"]))
        self.db.commit()
        skipped, judged = self.judge_boards([board for board, status, *_ in results if status == "ok"])
        lines, quiet, left_out, saved = [], [], [], 0
        for board, status, total, fit, error in results:
            name, key = board["company"], (board["ats"], board["token"])
            if key in skipped or status != "ok":
                left_out.append(f"{name} ({skipped[key][1] if key in skipped else error or status})")
                continue
            saved += 1
            jobs = judged[key]
            kept = [job for job in jobs if job["verdict"] == "keep"]
            dropped = tally(job["reason"] for job in jobs if job not in kept)
            titles = "; ".join(f"{job['title']} in {job['location']}" for job in kept)
            line = f"{name}: {len(kept)} KEPT, {len(jobs) - len(kept)} dropped" + (f". Kept: {titles}" if kept else "") + (f". Dropped: {dropped}" if dropped else "")
            (lines if jobs else quiet).append(line if jobs else name)
            board_key = (board["ats"], board["token"].lower())
            if board_key not in {each["board"] for each in self.saved}:
                self.saved.append({"board": board_key, "name": name, "source": source, "judged": len(jobs), "kept": kept, "line": line})
        if quiet:
            lines.append(f"Saved, but no fitting job from the last {JUDGE_DAYS} days: {', '.join(quiet)}")
        if left_out:
            lines.append(f"Not saved: {', '.join(left_out)}")
        runs.count(boards_saved=saved, jobs_judged=sum(len(jobs) for jobs in judged.values()),
                   jobs_kept=sum(job["verdict"] == "keep" for jobs in judged.values() for job in jobs))
        return lines, saved

    def take_in(self, found, source, names={}):
        known = self.known_boards()
        found = {(ats, token.lower()): token for ats, token in found}
        new = [key for key in found if key not in known]
        boards = {}
        for ats, token in new[:MAX_BOARDS]:
            name = names.get((ats, token)) or found[ats, token].split("|")[0].replace("%20", " ")
            discover.add_board(boards, ats, found[ats, token], name, SOURCE)
        discover.save_boards(self.db, boards)
        lines, saved = self.test_boards(list(boards.values()), source) if boards else ([], 0)
        more = f", {len(new) - MAX_BOARDS} more not tested yet, use this tool the same way again for those" if len(new) > MAX_BOARDS else ""
        return {"boards": len(found), "new": len(boards), "saved": saved, "lines": lines, "summary": f"{len(found)} job boards, {len(new)} new to us, {saved} saved{more}"}

    def search_web(self, query: str, where: Literal["job boards", "whole web"]) -> str:
        """Searches the web once. Tests and saves every new job board in the results, and lists the other pages.

        Args:
            query: What to search for.
            where: job boards searches only Ashby, Greenhouse, Lever and Workday pages. whole web is for news, directories, investors and niche job boards.
        """
        if self.searches_left <= 0:
            return "No searches left. Finish what you have and stop."
        if self.db.execute("SELECT 1 FROM agent_searches WHERE lower(query) = lower(?) AND sites = ?", (query, where)).fetchone():
            return "That exact search was done before. Try something different."
        if self.budget.used_up():
            return "The dollar limit is reached. Stop."
        self.searches_left -= 1
        limits = {"allowed_domains": JOB_BOARDS} if where == "job boards" else {"blocked_domains": OFF_LIMITS}
        message = self.budget.ask("web search", query, max_tokens=2000, output_config={"effort": "low"},
                                 tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 1, **limits}],
                                 messages=[{"role": "user", "content": f"Search the web once for exactly this, then answer with only the word done: {query}"}])
        answers = [block.content for block in message.content if block.type == "web_search_tool_result"]
        results = [result for answer in answers if isinstance(answer, list) for result in answer]
        if not any(isinstance(answer, list) for answer in answers):
            self.searches_left += 1
            raise RuntimeError(f"search failed: {answers[0].error_code if answers else 'no search was made'}. It didn't use up a search.")
        links = [(result, vc.board_from_link(result.url)) for result in results]
        named = [(NAME_IN_TITLE.match(result.title or ""), board) for result, board in links if board]
        names = {(ats, token.lower()): match[1].strip() for match, (ats, token) in named if match}
        taken = self.take_in([board for _, board in named], f"search: {query}", names)
        self.db.execute("INSERT INTO agent_searches VALUES (?, ?, ?, ?, ?, ?)", (query, where, taken["boards"], taken["new"], taken["saved"], now()))
        self.db.commit()
        pages = [f"{result.title}: {result.url}" for result, board in links if not board]
        return "\n".join([f"{len(results)} results, {taken['summary']}. {self.searches_left} searches left.", *taken["lines"], *(["Other pages:"] if pages else []), *pages])

    def remember_profiles(self, place, page):
        host = vc.host_of(page.url)
        if host in FEWER_PAGES:
            return
        for url, label in links_on(page):
            slug = PROFILE.search(url.split("?")[0])
            if slug and vc.host_of(url) == host:
                self.profiles.setdefault(url.split("?")[0], (place, vc.words(slug[1]), set()))[2].add(vc.squash(label))

    def profile_of(self, name):
        key, words = vc.squash(name), vc.words(name)
        same_label = [(url, place) for url, (place, _, labels) in self.profiles.items() if key and key in labels]
        same_slug = [(url, place) for url, (place, slug, _) in self.profiles.items() if words and slug[:len(words)] == words]
        return next(iter(same_label + same_slug), None)

    def read_profile(self, name, url):
        try:
            page = self.read_page(url)
        except ValueError:
            return "", []
        host, first = vc.host_of(page.url), vc.words(name)[0]
        website = ""
        for link, label in links_on(page):
            site = vc.host_of(link)
            if site == host or site.endswith("." + host) or vc.NOT_COMPANY.search(site) or vc.OTHER_ATS.search(link) or vc.board_from_link(link) or off_limits(link):
                continue
            if (len(first) >= 4 and first in vc.squash(site) or vc.squash(name) in vc.squash(site) or WEBSITE_LABEL.search(label)) and is_public(link):
                website = link
                break
        return website, [board for board in vc.boards_in(page.text) if vc.is_own(name, website, board[1])]

    def read_notes(self, place, part, piece):
        if (place, part) not in self.notes:
            message = self.budget.ask("read page", place, max_tokens=16000, output_config={"effort": "low", "format": {"type": "json_schema", "schema": PAGE_NOTES}},
                                     messages=[{"role": "user", "content": f"{READ_PAGE}\n\n<page>\n{piece}\n</page>"}])
            try:
                self.notes[place, part] = json.loads(next(block.text for block in message.content if block.type == "text"))
            except (StopIteration, ValueError):
                runs.note(page_list={"place": place, "part": part})
                return None
            self.save_list(place, part, piece)
        return self.notes[place, part]

    def save_list(self, place, part, piece):
        notes, flat = self.notes[place, part], "".join(re.findall(r"[a-z0-9]+", piece.lower()))
        companies = [{**company, "on_page": bool(vc.squash(company["name"])) and vc.squash(company["name"]) in flat,
                      "website_on_page": company["website"] in piece} for company in notes["companies"]]
        runs.note(page_list={"place": place, "part": part, "about": notes["about"], "companies": companies,
                              "links": [{**link, "on_page": link["url"] in piece} for link in notes["links"]]})

    def list_companies(self, notes, piece):
        flat, real = "".join(re.findall(r"[a-z0-9]+", piece.lower())), {}
        no_website = {row["key"] for row in self.db.execute("SELECT key FROM vc_companies WHERE result = ? AND boards = ''", (NO_WEBSITE,))}
        for company in notes["companies"]:
            key = vc.squash(company["name"])
            if key and key in flat:
                real.setdefault(key, company)
        found_now = {key for key, company in real.items() if key in no_website and (company["website"] in piece and company["website"] or self.profile_of(company["name"]))}
        known = self.known_names() - found_now | self.shown
        new = {key: company for key, company in real.items() if key not in known}
        page = dict(list(new.items())[:LISTED])
        self.shown |= set(page)
        lines = [f"About the page: {notes['about'][:300]}", f"It names {len(real)} companies, {len(new)} new to us."]
        if page:
            more = f" The first {len(page)}, open the same part again for the next ones." if len(new) > len(page) else ""
            lines.append(f"New companies without a job board link we can read, pass the promising ones to investigate.{more}")
            for company in page.values():
                site = company["website"] if company["website"].startswith("http") and company["website"] in piece else ""
                lines.append(f"- {company['name']}: {company['note'][:NOTE_CHARS]}" + (f" ({site})" if site else ""))
        links = {link["url"]: link["title"] for link in notes["links"] if link["url"].startswith("http") and link["url"] in piece
                 and link["url"] not in self.pages and not vc.board_from_link(link["url"]) and not off_limits(link["url"])}
        if links:
            lines += ["Links to more:", *(f"- {title[:80]}: {url}" for url, title in list(links.items())[:LINKS_SHOWN])]
        return lines

    def show_page(self, place, text, part, full_text, taken):
        size = PAGE_CHARS if full_text else READ_CHARS
        parts = max(1, -(-len(text) // size))
        piece = text[(part - 1) * size:part * size] if part > 0 else ""
        notes = self.read_notes(place, part, piece) if len(piece) > SHORT_PAGE and not full_text else None
        shown = self.list_companies(notes, piece) if notes else [piece[:PAGE_CHARS] or "No text here. The page may only work in a real browser."]
        return "\n".join([f"Part {part} of {parts}, {taken['summary']}.", *taken["lines"], *shown])

    def open_page(self, url: str, part: int = 1, full_text: bool = False) -> str:
        """Opens a web page, tests and saves every new job board linked on it, and lists the companies it names that are new to us, with links to more pages.

        Args:
            url: The full address.
            part: Long pages come in parts. Ask for part 2 to read on.
            full_text: True returns the page's own words instead of the list. It costs much more, so use it only when you need the exact words, such as proof for save_find.
        """
        page = self.read_page(url)
        taken = self.take_in(vc.boards_in(page.url + " " + page.text), url)
        self.remember(url)
        self.remember_profiles(url, page)
        return self.show_page(url, page_text(page), part, full_text, taken)

    def investigate(self, companies: list[Company], found_on: str) -> str:
        """Researches companies: finds each one's careers page and job board, then tests and saves the board.

        Args:
            companies: Up to 10 companies, each with its name, and its website if a page shows it.
            found_on: The address of the page, or the source a tool printed, that named them.
        """
        lines, todo, found_boards = [], [], 0
        for company in companies[:MAX_COMPANIES]:
            key = vc.squash(company.name)
            board = next((row for row in self.db.execute("SELECT company, ats, status FROM companies") if key and vc.squash(row["company"]) == key), None)
            before = self.db.execute("SELECT result FROM vc_companies WHERE key = ? AND result NOT LIKE 'error%'", (key,)).fetchone()
            profile = None if company.website else self.profile_of(company.name)
            if before and before["result"] == NO_WEBSITE and (company.website or profile):
                before = None
            if not key or company.website and (not is_public(company.website) or off_limits(company.website)):
                lines.append(f"{company.name}: that isn't its own website, leave it empty if unknown")
            elif board or before:
                lines.append(f"{company.name}: already known, " + (f"{board['ats']} board, {board['status']}" if board else before["result"]))
            else:
                website, boards = self.read_profile(company.name, profile[0]) if profile else (company.website, [])
                looked_up = {"name": company.name, "url": website, "vcs": [SOURCE]}
                if boards:
                    found_boards += 1
                    taken = self.take_in(boards, profile[1], {(ats, token.lower()): company.name for ats, token in boards})
                    discover.save_lookups(self.db, [(looked_up, website, "its page on another site", [])])
                    lines += taken["lines"] or [f"{company.name}: we already read its board"]
                else:
                    todo.append(looked_up)
        with ThreadPoolExecutor(MAX_COMPANIES) as pool:
            results = list(pool.map(vc.check_company, todo))
        known = self.known_boards()
        discover.save_lookups(self.db, results)
        for company, website, result, found in results:
            new = [(ats, token) for ats, token, _ in found if (ats, token.lower()) not in known]
            rows = [dict(self.db.execute("SELECT ats, token, company FROM companies WHERE ats = ? AND lower(token) = lower(?)", board).fetchone()) for board in new]
            known.update({(ats, token.lower()): "new" for ats, token in new})
            lines += (self.test_boards(rows, found_on)[0] if rows else []) or [f"{company['name']}: " + ("we already read its board" if found else f"no board we can read ({result})")]
        if len(companies) > MAX_COMPANIES:
            lines.append(f"Only the first {MAX_COMPANIES} were done, send the rest again.")
        return "\n".join([f"{len(todo) + found_boards} companies researched", *lines])

    def look(self, names):
        pinned = [{"ats": row["ats"].strip().lower(), "token": row["token"].strip(), "company": row["company"], "status": "watch"} for row in load_watchlist(discovered=False)]
        rows = pinned + [dict(row) for row in self.db.execute("SELECT ats, token, company, status FROM companies")]
        lines, unknown, known = [], [], []
        for name in names:
            site = discover.WEBSITE.match(name)
            website = "" if not site else name if name.startswith("http") else f"https://{name}"
            company = Company(name=vc.host_of(website).split(".")[0] if site else name, website=website)
            mine = list({(row["ats"], row["token"].lower()): row for row in reversed(rows) if vc.squash(row["company"]) == vc.squash(company.name)}.values())
            boards = [row for row in mine if row["status"] in LOOK_AGAIN]
            known += [(company.name, row) for row in boards]
            retry = [row for row in mine if row["status"] in ("no fit", "empty", "broken")]
            if retry and not boards:
                lines += self.test_boards(retry, "companies you named")[0]
            elif mine and not boards:
                lines.append(f"{company.name}: left out before ({mine[0]['status']})")
            elif not mine:
                self.db.execute("DELETE FROM vc_companies WHERE key = ? AND boards = ''", (vc.squash(company.name),))
                unknown.append(company)
        for start in range(0, len(unknown), MAX_COMPANIES):
            lines += self.investigate(unknown[start:start + MAX_COMPANIES], "companies you named").split("\n")[1:]
        if known:
            skipped, judged = self.judge_boards([row for _, row in known])
            for name, row in known:
                jobs = judged[row["ats"], row["token"]]
                kept = [job for job in jobs if job["verdict"] == "keep"]
                why = tally(job["reason"] for job in jobs if job not in kept)
                left_out = skipped.get((row["ats"], row["token"]))
                lines.append(f"{name}: already in your sync, " + (left_out[1] if left_out else f"no fitting job from the last {JUDGE_DAYS} days" if not jobs else f"{len(kept)} KEPT, {len(jobs) - len(kept)} dropped" + (f". Dropped: {why}" if why else "")))
                self.saved.append({"board": (row["ats"], row["token"].lower()), "name": name, "source": "companies you named", "judged": len(jobs), "kept": kept, "known": True})
        return lines

    def save_find(self, url: str, kind: Literal["startup directory", "niche job board", "job system", "company job page"], name: str, proof: str) -> str:
        """Saves a place worth coming back to. The page must open and contain the proof.

        Args:
            url: The page's address.
            kind: What it is. company job page means a fitting job posted only on the company's own site.
            name: Name of the site or company.
            proof: A few words copied exactly from the page that show it is what you say, such as the job title.
        """
        if len(vc.squash(proof)) < 6 or vc.squash(proof) not in vc.squash(page_text(self.read_page(url))):
            return "Not saved, that proof isn't on the page."
        self.db.execute("INSERT OR REPLACE INTO agent_finds VALUES (?, ?, ?, ?, ?)", (url, kind, name, proof, now()))
        self.db.commit()
        self.finds.append(f"{kind}: {name}, {url}")
        runs.count(finds_saved=1)
        return "Saved."

    def show_kept(self):
        jobs = [job for board in self.saved for job in board["kept"]]
        print(f"\n{len(jobs)} jobs you could apply to:" if jobs else "\nNo jobs passed the judge this time.")
        print("\n".join(f"  {job['company']}: {job['title']}, {job['location']}, posted {job['published'][:10]}\n    {job['url']}" for job in jobs))