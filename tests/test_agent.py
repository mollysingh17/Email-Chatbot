import json
import sqlite3
from datetime import datetime
from email.message import EmailMessage
from types import SimpleNamespace

import pytest
import requests
from imap_tools import MailMessage

from agents.discovery import make_tables
from fresh_jobs.find import vc
from fresh_jobs.find.boards import BOARDS
from tools import careers, companies, places
from tools.careers import ELSEWHERE, LISTED, NOT_LISTED
from tracker import classify, gmail, state

JOB = {"title": "Junior Software Engineer", "place": "New York, NY"}
JOB_ON_PAGE = "<h2>Junior Software Engineer</h2><p>New York, NY</p>"
LINKEDIN = "https://www.linkedin.com/comm/jobs/view/4400000001/?trackingId=secret&midToken=secret"
CLEAN_LINKEDIN = "https://www.linkedin.com/jobs/view/4400000001"


class Web:
    def __init__(self):
        self.pages = {}
        self.asked = []

    def add(self, url, text="", status=200, lands_on=None):
        self.pages[url] = text, status, lands_on or url

    def get(self, url, **options):
        self.asked.append(url)
        if url not in self.pages:
            raise requests.ConnectionError("no such page")
        page = requests.Response()
        text, page.status_code, page.url = self.pages[url]
        page._content = text.encode()
        page.headers["content-type"] = "text/html; charset=utf-8"
        page.encoding = "utf-8"
        return page

    def has(self, url):
        return vc.host_of(url) in {vc.host_of(page) for page in self.pages}


class FakeClaude:
    def __init__(self):
        self.cost = 0
        self.answer = None
        self.asked = []

    def ask(self, step, item, **params):
        self.asked.append(step)
        assert self.answer is not None, f"Claude was asked to {step}"
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(self.answer))])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def refuse(*args, **options):
        raise AssertionError("a test tried to use the internet")

    monkeypatch.setattr("socket.socket.connect", refuse)
    monkeypatch.setattr("socket.getaddrinfo", refuse)
    monkeypatch.setattr(vc, "guess_board", lambda name: [])
    monkeypatch.setattr(vc, "fetch_vc", lambda url: "[]")


@pytest.fixture
def web(monkeypatch):
    web = Web()
    monkeypatch.setattr(requests, "get", web.get)
    monkeypatch.setattr(careers, "is_public", web.has)
    monkeypatch.setattr(companies, "is_public", web.has)
    return web


@pytest.fixture
def pauses(monkeypatch):
    pauses = []
    monkeypatch.setattr(companies.time, "sleep", pauses.append)
    return pauses


@pytest.fixture
def finder(monkeypatch, web, pauses):
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    make_tables(db)
    synced = [{"company": "Palantir", "ats": "lever", "token": "palantir"}, {"company": "Amazon", "ats": "amazon", "token": "amazon"}]
    monkeypatch.setattr(companies, "load_watchlist", lambda **options: synced)
    monkeypatch.setattr(places, "load_watchlist", lambda **options: synced)
    yield companies.Companies(db, FakeClaude())
    db.close()


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "DB_PATH", str(tmp_path / "state.db"))
    db = state.connect()
    yield db
    db.close()


def alert(number=1):
    return {"message_id": f"<{number}@example.com>", "sender": "jobalerts-noreply@linkedin.com", "subject": "New jobs", "date": datetime(2026, 12, 20)}


def emailed(company, title="Junior Software Engineer", place="New York, NY", link=CLEAN_LINKEDIN):
    return {"company": company, "title": title, "place": place, "link": link}


def message(text=None, page=None):
    mail = EmailMessage()
    mail["From"] = "LinkedIn <jobalerts-noreply@linkedin.com>"
    mail["To"] = "Robin Tester <robin@example.com>"
    if text:
        mail.set_content(text)
    if page:
        mail.add_alternative(page, subtype="html")
    return MailMessage.from_bytes(mail.as_bytes())


@pytest.mark.parametrize("name, synced", [
    ("Palantir Technologies", "Palantir"),
    ("Amazon Web Services (AWS)", "Amazon"),
    ("Amazon.com Services LLC", "Amazon"),
    ("Acme, Inc.", "ACME"),
    ("Acme Technology Corporation", "Acme"),
])
def test_same_company(name, synced):
    assert places.short_name(name) == places.short_name(synced)


@pytest.mark.parametrize("name, other", [
    ("Acme Robotics", "Acme"),
    ("Palantir Foods", "Palantir"),
    ("Technology", "Company"),
])
def test_different_company(name, other):
    assert places.short_name(name) != places.short_name(other)


def test_likely_sites():
    sites = careers.likely_sites("Acme Rocket Technologies")
    assert {"https://acmerockettechnologies.com", "https://acmerockettech.com", "https://acmerocket.ai", "https://acme-rocket-technologies.io"} <= set(sites)


@pytest.mark.parametrize("title, other, same", [
    ("Jr. Software Engineer", "Junior Software Engineer", True),
    ("Software Engineer - Backend", "Software Engineer, Backend", True),
    ("Senior Software Engineer", "Junior Software Engineer", False),
])
def test_same_title(title, other, same):
    assert (careers.same_title(title) == careers.same_title(other)) == same


@pytest.mark.parametrize("name, place, city", [
    ("Acme", "New York, NY", "newyork"),
    ("Acme", "San Francisco Bay Area", "sanfrancisco"),
    ("Acme", "United States", ""),
    ("Acme", "Remote", ""),
    ("Acme Rocket", "New York, NY", ""),
])
def test_city_is_needed_for_short_names(name, place, city):
    assert careers.city(name, place) == city


def test_careers_page_comes_before_other_pages():
    page = SimpleNamespace(url="https://acmerocket.com", text='<a href="/blog/we-are-hiring">News</a><a href="/team">Join our team</a><a href="/careers">Work here</a>'
                                                            '<a href="https://www.linkedin.com/company/acme/jobs">Jobs</a>')
    assert careers.careers_links(page) == ["https://acmerocket.com/careers", "https://acmerocket.com/team", "https://acmerocket.com/blog/we-are-hiring"]


def test_site_with_the_job(finder, web):
    web.add("https://acmerocket.com", '<title>Acme Rocket</title><a href="/careers">Careers</a>')
    web.add("https://acmerocket.com/careers", JOB_ON_PAGE)
    assert finder.careers.find_site("Acme Rocket", [JOB]) == ("https://acmerocket.com", LISTED)


def test_site_with_the_job_beats_one_with_the_name(finder, web):
    web.add("https://acmerocket.com", "<title>Acme Rocket</title>Model kits")
    web.add("https://acmerocket.ai", f"<title>Rockets</title>{JOB_ON_PAGE}")
    assert finder.careers.find_site("Acme Rocket", [JOB]) == ("https://acmerocket.ai", LISTED)


@pytest.mark.parametrize("title, found", [("Jr. Software Engineer", LISTED), ("Accountant", NOT_LISTED)])
def test_job_on_the_sites_board(finder, web, monkeypatch, title, found):
    monkeypatch.setitem(BOARDS, "ashby", lambda token: [{"title": title, "location": "New York"}])
    web.add("https://acmerocket.com", '<title>Acme Rocket</title><a href="https://jobs.ashbyhq.com/acmerocket">Jobs</a>')
    assert finder.careers.find_site("Acme Rocket", [JOB]) == ("https://acmerocket.com", found)


def test_own_site_without_the_job(finder, web):
    web.add("https://acmerocket.com", "<title>Acme Rocket</title>We build rockets")
    assert finder.careers.find_site("Acme Rocket", [JOB]) == ("https://acmerocket.com", NOT_LISTED)


def test_jobs_on_a_site_we_cant_read(finder, web):
    web.add("https://acmerocket.com", '<title>Acme Rocket</title><a href="https://acmerocket.icims.com/jobs">Jobs</a>')
    assert finder.careers.find_site("Acme Rocket", [JOB]) == ("https://acmerocket.com", ELSEWHERE)


@pytest.mark.parametrize("name, url, text, lands_on", [
    ("Acme", "https://acme.com", "<title>Acme</title>Hardware store", None),
    ("Acme Rocket", "https://acmerocket.com", "<title>Acme Rocket</title>This domain is for sale", None),
    ("Acme Rocket", "https://acmerocket.com", "<title>Acme Rocket</title>Welcome", "https://otherplace.com"),
    ("Acme Rocket", "https://acmerocket.com", "<title>Garden tools</title>Welcome", None),
])
def test_wrong_sites_are_refused(finder, web, name, url, text, lands_on):
    web.add(url, text, lands_on=lands_on)
    assert finder.careers.find_site(name, [JOB]) == ("", NOT_LISTED)


def test_short_name_needs_the_right_city(finder, web):
    web.add("https://acme.com", "<title>Acme</title><h2>Junior Software Engineer</h2><p>Chicago</p>")
    assert finder.careers.find_site("Acme", [JOB]) == ("", NOT_LISTED)


def test_repost_site_is_refused_without_asking_claude(finder, web):
    links = "".join(f'<a href="/jobs/greenhouse:{name}:1">Software Engineer</a>' for name in ("one", "two", "three", "four"))
    web.add("https://jobcopies.com/careers", links)
    with pytest.raises(ValueError, match="other companies"):
        finder.careers.own_jobs("Job Copies", "https://jobcopies.com/careers")
    assert finder.budget.asked == []


def test_repost_site_is_refused_when_claude_says_so(finder, web):
    web.add("https://jobcopies.com/careers", JOB_ON_PAGE)
    finder.budget.answer = {"jobs": [], "other_companies": True}
    with pytest.raises(ValueError, match="other companies"):
        finder.careers.own_jobs("Job Copies", "https://jobcopies.com/careers")


def test_own_jobs_must_be_on_the_page(finder, web):
    web.add("https://acmerocket.com/careers", f'{JOB_ON_PAGE}<a href="/careers/1">Read more</a>')
    web.add("https://acmerocket.com/careers/1", "You will write software for our rockets. " * 20)
    listed = [{"title": title, "location": "New York, NY", "url": "https://acmerocket.com/careers/1"} for title in ("Junior Software Engineer", "Junior Data Engineer")]
    finder.budget.answer = {"jobs": listed, "other_companies": False}
    assert [job["title"] for job in finder.careers.own_jobs("Acme Rocket", "https://acmerocket.com/careers")] == ["Junior Software Engineer"]


def test_emailed_jobs(finder, web, inbox, monkeypatch):
    looked_up = []
    monkeypatch.setattr(finder, "investigate", lambda found, source: looked_up.extend(found) or "")
    web.add("https://acmerocket.com", f"<title>Acme Rocket</title>{JOB_ON_PAGE}")
    state.save_alert(inbox, alert(), [
        emailed("Acme Rocket"), emailed("DataAnnotation"), emailed("AfterQuery"), emailed("OpenTrain AI"),
        emailed("Fresh Startup", "Software Engineer - AI Trainer"), emailed("Palantir Technologies"), emailed("Zebra Foods", "Senior Accountant")])
    text, left = places.Places(finder).look_up_emails()
    assert [(company.name, company.website) for company in looked_up] == [("Acme Rocket", "https://acmerocket.com")]
    assert "Skipped 4 AI training jobs" in text
    assert "Skipped Palantir Technologies, your sync already has it as Palantir" in text
    assert left == 0
    assert state.waiting_alert_jobs(inbox) == []
    assert not any("linkedin.com" in url for url in web.asked)


@pytest.mark.parametrize("url, clean", [
    (LINKEDIN, CLEAN_LINKEDIN),
    ("https://www.linkedin.com/jobs/view/junior-engineer-at-acme-4400000001?refId=secret", CLEAN_LINKEDIN),
    ("https://www.glassdoor.com/partner/jobListing.htm?pos=101&amp;jobListingId=1009&amp;token=secret", "https://www.glassdoor.com/job-listing/j?jl=1009"),
    ("https://wellfound.com/jobs?job_listing_slug=12-engineer&token=secret", "https://wellfound.com/jobs?job_listing_slug=12-engineer"),
    ("https://abc.awstrack.me/L0/https:%2F%2Fbuiltin.com%2Fjob%2Fengineer%2F77%3Ftoken=secret/1/xyz", "https://builtin.com/job/engineer/77"),
    ("https://www.linkedin.com/comm/feed/?midToken=secret", ""),
    ("https://example.com/unsubscribe?token=secret", ""),
])
def test_email_links_are_cleaned(url, clean):
    assert gmail.job_link(url) == clean


def test_email_text_has_no_private_details():
    text, links = gmail.readable(message(f"Hi Robin,\nJunior Software Engineer\nAcme Rocket\nView job: {LINKEDIN}\nSent to Robin Tester robin@example.com"))
    assert links == [CLEAN_LINKEDIN]
    assert "Acme Rocket" in text and "[link 1]" in text
    assert not any(private in text for private in ("Robin", "Tester", "robin@example.com", "secret", "http"))


def test_emailed_jobs_keep_their_own_link_and_invented_ones_are_dropped(monkeypatch):
    page = f'<p>Junior Software Engineer</p><p>Acme Rocket</p><a href="{LINKEDIN}">View</a>'
    answer = [{**emailed("Acme Rocket"), "link": 1}, {**emailed("Acme Rocket"), "link": 9}, {**emailed("Made Up Company"), "link": 1}]
    monkeypatch.setattr(classify, "MODEL", "claude-haiku-5-5")
    monkeypatch.setattr(classify, "ask_claude", lambda *args, **options: {"jobs": answer})
    assert [(job["company"], job["link"]) for job in classify.read_alert({"message": message(page=page)})] == [("Acme Rocket", CLEAN_LINKEDIN), ("Acme Rocket", "")]


def test_old_alerts_without_links_are_read_once_more(inbox):
    state.save_alert(inbox, alert(), [emailed("Acme Rocket")])
    assert state.alert_saved(inbox, alert()["message_id"])
    inbox.execute("UPDATE alert_jobs SET link = NULL")
    assert not state.alert_saved(inbox, alert()["message_id"])
    state.save_alert(inbox, alert(), [emailed("Acme Rocket")])
    assert state.alert_saved(inbox, alert()["message_id"])
    assert [job["link"] for job in state.waiting_alert_jobs(inbox)] == [CLEAN_LINKEDIN]


def test_waits_between_pages_on_one_site(finder, web, pauses, monkeypatch):
    monkeypatch.setattr(companies.time, "time", lambda: 1000)
    for url in ("https://acme.com/1", "https://acme.com/2", "https://other.com"):
        web.add(url)
        finder.read_page(url)
    assert pauses == [0, companies.SITE_PAUSE, 0]
    assert companies.SITE_PAUSE >= 3


def test_page_limit_for_each_site(finder, web, monkeypatch):
    monkeypatch.setattr(companies, "SITE_PAGES", 2)
    for number in range(3):
        web.add(f"https://acme.com/{number}")
    finder.read_page("https://acme.com/0")
    finder.read_page("https://acme.com/0")
    finder.read_page("https://acme.com/1")
    with pytest.raises(ValueError, match="already opened 2 pages"):
        finder.read_page("https://acme.com/2")
    assert web.asked == ["https://acme.com/0", "https://acme.com/1"]


@pytest.mark.parametrize("status", [401, 403, 429])
@pytest.mark.parametrize("reader", ["read_page", "get"])
def test_stops_when_a_site_refuses(finder, web, status, reader):
    read = finder.read_page if reader == "read_page" else places.Places(finder).get
    web.add("https://acme.com/1", status=status)
    web.add("https://acme.com/2")
    web.add("https://other.com")
    with pytest.raises(ValueError, match="refused"):
        read("https://acme.com/1")
    with pytest.raises(ValueError):
        read("https://acme.com/2")
    assert read("https://other.com").ok
    assert web.asked == ["https://acme.com/1", "https://other.com"]