import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from fresh_jobs.find import lists

OURS = [
    ("greenhouse", "4400001", "Acme, Inc.", "Software Engineer", "https://acme.com/careers/engineer"),
    ("workday", "acme:R-123", "Acme, Inc.", "Data Engineer", "https://acme.wd1.myworkdayjobs.com/Jobs/job/NYC/Data_R-123"),
]
LINK = "https://careers.beta.com/jobs/7700001"


def day(ago=0):
    return (datetime.now(timezone.utc) - timedelta(days=ago)).date().isoformat()


def listed(company="Beta", title="Software Engineer", place="New York, NY", url=LINK, posted=None):
    return company, title, place, url, posted or day()


@pytest.fixture
def db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE jobs (ats TEXT, job_id TEXT, company TEXT, title TEXT, location TEXT, url TEXT, published TEXT, "
               "first_published TEXT, first_seen TEXT, last_seen TEXT, closed_at TEXT, PRIMARY KEY (ats, job_id))")
    db.executemany("INSERT INTO jobs (ats, job_id, company, title, url) VALUES (?, ?, ?, ?, ?)", OURS)
    yield db
    db.close()


@pytest.fixture
def save(db, monkeypatch):
    def save(rows, seen_at="2027-01-01", failed=()):
        monkeypatch.setattr(lists, "read_lists", lambda: ({"simplify new grad": rows}, list(failed)))
        lists.save_listed(db, set(), seen_at)
        return [dict(row) for row in db.execute("SELECT * FROM jobs WHERE ats = 'listed' ORDER BY job_id")]

    return save


@pytest.mark.parametrize("text, ago", [("5h", 0), ("3d", 3), ("2w", 14), ("1mo", 30)])
def test_age_becomes_a_day(text, ago):
    assert lists.day_from_age(text) == day(ago)


def test_unreadable_age_has_no_day():
    assert lists.day_from_age("soon") == ""


@pytest.mark.parametrize("url, same", [
    (LINK + "?utm_source=Simplify&ref=Simplify", True),
    (LINK + "/apply", True),
    (LINK + "/", True),
    ("https://careers.beta.com/jobs/7700002", False),
    (LINK + "?team=2", False),
])
def test_links_to_the_same_job(url, same):
    assert (lists.link_id(url) == lists.link_id(LINK)) == same


@pytest.mark.parametrize("company, title, same", [
    ("ACME", "Software Engineer", True),
    ("Acme, Inc.", "Software  Engineer", True),
    ("Acme", "Software Engineer II", False),
    ("Acme", "C++ Engineer", False),
    ("Beta", "Software Engineer", False),
])
def test_same_job(company, title, same):
    assert (lists.same_job(company, title) == lists.same_job("Acme", "Software Engineer")) == same


def test_cpp_and_c_are_different_jobs():
    assert lists.same_job("Acme", "C++ Engineer") != lists.same_job("Acme", "C Engineer")


@pytest.mark.parametrize("url, code", [
    ("https://acme.wd1.myworkdayjobs.com/en-US/Jobs/job/NYC/Engineer_R-12345-1", "r-12345"),
    ("https://acme.wd1.myworkdayjobs.com/Jobs/job/NYC/Engineer_R-12345/apply", "r-12345"),
    ("https://jobs.jobvite.com/acme/job/oAbCdEfG", "oabcdefg"),
])
def test_link_code(url, code):
    assert lists.link_code("Acme", url) == ("acme", code)


def test_link_without_a_number_has_no_code():
    assert lists.link_code("Acme", "https://acme.com/careers") is None


def test_last_number_is_the_job():
    assert lists.last_number("Acme", "https://acme.com/90001/jobs/4400001") == ("acme", "4400001")
    assert lists.last_number("Acme", "https://acme.com/careers") is None


@pytest.mark.parametrize("row", [
    listed("Acme", "Software Engineer", url="https://acme.com/careers/other"),
    listed("Acme", "New Grad Engineer", url="https://acme.com/careers?gh_jid=4400001"),
    listed("Acme", "New Grad Data Engineer", url="https://acme.wd1.myworkdayjobs.com/en-US/Jobs/job/NYC/New-Grad_R-123-1"),
])
def test_job_we_already_have_is_not_saved_again(save, row):
    assert save([row]) == []


def test_closed_job_does_not_count_as_ours(db, save):
    db.execute("UPDATE jobs SET closed_at = '2026-12-01'")
    assert len(save([listed("Acme")])) == 1


def test_same_number_at_another_company_is_kept(save):
    assert len(save([listed("Beta", url="https://beta.com/jobs/4400001")])) == 1


@pytest.mark.parametrize("copy", [
    listed(url=LINK + "?utm_source=Simplify"),
    listed(url="https://jobs.beta.com/other-page"),
    listed(title="Engineer", place="New York", url=LINK + "/apply"),
    listed(title="Software Engineer, New Grad", url="https://beta.com/apply/7700001"),
])
def test_job_on_two_lists_is_saved_once(save, copy):
    assert len(save([listed(), copy])) == 1


def test_same_title_in_two_cities_is_two_jobs(save):
    assert len(save([listed(), listed(place="Chicago, IL", url="https://careers.beta.com/jobs/7700002")])) == 2


def test_old_jobs_are_left_out(save):
    assert save([listed(posted=day(lists.KEEP_DAYS + 1))]) == []
    assert len(save([listed(posted=day(lists.KEEP_DAYS))])) == 1


def test_job_closes_when_it_leaves_the_list(save):
    save([listed()], "2027-01-01")
    assert [job["closed_at"] for job in save([], "2027-01-02")] == ["2027-01-02"]


def test_nothing_closes_when_a_list_cant_be_read(save):
    save([listed()], "2027-01-01")
    assert [job["closed_at"] for job in save([], "2027-01-02", ["speedyapply ai: Timeout"])] == [None]


def test_job_that_comes_back_opens_again(save):
    save([listed()], "2027-01-01")
    save([], "2027-01-02")
    job, = save([listed()], "2027-01-03")
    assert (job["closed_at"], job["first_seen"], job["last_seen"]) == (None, "2027-01-01", "2027-01-03")


def test_speedyapply_rows(monkeypatch):
    table = ("| Company | Position | Location | Posting | Age |\n|---|---|---|---|---|\n"
             '| <a href="https://beta.com"><strong>Beta &amp; Co</strong></a> | Software Engineer | New York, NY +2 | '
             f'<a href="{LINK}"><b>Apply</b></a> | 3d |\n')
    monkeypatch.setattr(lists, "fetch", lambda url, timeout: type("Page", (), {"text": table}))
    assert lists.read_speedyapply("speedyapply ai") == [("Beta & Co", "Software Engineer", "New York, NY", LINK, day(3))]


def test_a_list_that_suddenly_looks_empty_counts_as_failed(monkeypatch):
    monkeypatch.setattr(lists, "read_simplify", lambda: [listed()])
    monkeypatch.setattr(lists, "read_speedyapply", lambda name: [])
    found, failed = lists.read_lists()
    assert len(found["simplify new grad"]) == 1
    assert len(failed) == len(lists.SPEEDYAPPLY)