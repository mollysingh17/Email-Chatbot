import sqlite3
from types import SimpleNamespace

import pytest

from fresh_jobs.evaluate import coverage
from fresh_jobs.find import discover
from fresh_jobs.find.lists import Gone

SYNCED = "2027-01-05T10:00:00+00:00"
BOARDS = [
    {"company": "Acme", "ats": "greenhouse", "token": "acme"},
    {"company": "Broken", "ats": "lever", "token": "broken"},
    {"company": "Newly Added", "ats": "lever", "token": "newly"},
    {"company": "M&T Bank", "ats": "workday", "token": "mtb|wd5|Campus"},
]
SAVED = [
    ("greenhouse", "4400001", "Acme", "Software Engineer", "https://job-boards.greenhouse.io/acme/jobs/4400001", None),
    ("workday", "mtb:/job/NY/Engineer_R92468", "M&T Bank", "Software Engineer", "https://mtb.wd5.myworkdayjobs.com/Campus/job/NY/Engineer_R92468", None),
    ("successfactors", "jobs.acme.com:146", "Acme", "Software Engineer (Compute Test, Agoura Hills)", "https://jobs.acme.com/job/x/146/", None),
    ("listed", "x", "Listed Co", "Software Engineer", "https://listed.com/jobs/5500001", None),
]


@pytest.fixture
def db(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE jobs (ats TEXT, job_id TEXT, company TEXT, title TEXT, url TEXT, closed_at TEXT, location TEXT DEFAULT 'New York, NY', "
               "country TEXT, ai_verdict TEXT, ai_reason TEXT, desc_verdict TEXT, desc_reason TEXT)")
    db.execute("CREATE TABLE runs (ran_at TEXT, company TEXT, error TEXT)")
    db.executemany("INSERT INTO jobs (ats, job_id, company, title, url, closed_at) VALUES (?, ?, ?, ?, ?, ?)", SAVED)
    db.executemany("INSERT INTO runs VALUES (?, ?, ?)", [(SYNCED, "Acme", None), (SYNCED, "M&T Bank", None), (SYNCED, "Broken", "Timeout")])
    monkeypatch.setattr(discover, "pinned_boards", set)
    discover.make_tables(db)
    db.execute("INSERT INTO companies (ats, token, company, status) VALUES ('ashby', 'quiet', 'Quiet', 'no fit')")
    monkeypatch.setattr(coverage, "load_watchlist", lambda: BOARDS)
    yield db
    db.close()


def outside(company, url, title="Software Engineer", day="2027-01-02"):
    return {"company": company, "title": title, "location": "New York, NY", "url": url, "day": day}


@pytest.mark.parametrize("job, result", [
    (outside("Acme", "https://job-boards.greenhouse.io/acme/jobs/4400001?utm_source=zapply"), coverage.FOUND),
    (outside("Manufacturers and Traders Trust", "https://mtb.wd5.myworkdayjobs.com/en-US/campus/job/NY/Engineer_R92468-1"), coverage.FOUND),
    (outside("Acme", "https://careers.acme.com/software-engineer"), coverage.FOUND),
    (outside("Acme", "https://job-boards.greenhouse.io/acme/jobs/4400002"), coverage.MISSING),
    (outside("Acme", "https://job-boards.greenhouse.io/acme/jobs/4400002", day="2027-01-05"), coverage.WAITING),
    (outside("Acme", "https://career41.sapsf.com/career?job=13374", title="Software Engineer, Compute Test"), coverage.FOUND),
    (outside("Acme", "https://career41.sapsf.com/career?job=13387", title="Engineer, Compute"), coverage.CANT_TELL),
    (outside("Newly Added", "https://jobs.lever.co/newly/11111111-1111-1111-1111-111111111111"), coverage.WAITING),
    (outside("Broken", "https://jobs.lever.co/broken/11111111-1111-1111-1111-111111111111"), coverage.FAILED),
    (outside("Quiet", "https://jobs.ashbyhq.com/quiet/11111111-1111-1111-1111-111111111111"), coverage.OFF),
    (outside("Nobody", "https://jobs.ashbyhq.com/nobody/11111111-1111-1111-1111-111111111111"), coverage.UNKNOWN),
    (outside("Tesla", "https://www.tesla.com/careers/search/job/289873"), coverage.UNREADABLE),
    (outside("Listed Co", "https://listed.com/jobs/5500001?ref=abc"), coverage.ON_OUR_LISTS),
    (outside("Simple", "https://simple.com/jobs/6600001"), coverage.ON_OUR_LISTS),
])
def test_why_a_job_was_missed(db, job, result):
    lists = coverage.on_lists(db, [("Simple", "New Grad 2027: Software Engineer", "", "https://simple.com/apply", "")])
    coverage.sort_out(db, [job], lists)
    assert job["result"] == result


@pytest.mark.parametrize("answers, what", [
    ({"desc_verdict": "keep"}, "kept"),
    ({"desc_verdict": "drop", "desc_reason": "3 years"}, "dropped after reading it"),
    ({"title": "Data Analyst", "ai_verdict": "drop"}, "dropped by the AI"),
    ({"country": "CA"}, "dropped by a rule"),
    ({}, "not judged yet"),
])
def test_what_happened_to_a_found_job(db, answers, what):
    for column, value in answers.items():
        db.execute(f"UPDATE jobs SET {column} = ? WHERE job_id = '4400001'", (value,))
    row = db.execute("SELECT rowid FROM jobs WHERE job_id = '4400001'").fetchone()["rowid"]
    assert coverage.what_happened(db, coverage.load_rules(), {"row": row})[0] == what


def test_company_link_finds_the_same_job_on_its_own_board(db, monkeypatch):
    monkeypatch.setattr(coverage.Eightfold, "details", lambda site, number: {"displayJobId": "R92468"})
    job = coverage.ask_eightfold(outside("M&T Bank", "https://jobs.mtb.com/careers/job/893399093850", title="Renamed Engineer"))
    coverage.sort_out(db, [job], set())
    assert job["result"] == coverage.FOUND


def test_company_link_that_is_gone_is_not_counted(monkeypatch):
    def details(site, number):
        raise coverage.requests.HTTPError(response=SimpleNamespace(status_code=404))

    monkeypatch.setattr(coverage.Eightfold, "details", details)
    monkeypatch.setattr(coverage, "read_pages", lambda asked: [])
    job = coverage.ask_eightfold(outside("M&T Bank", "https://jobs.mtb.com/careers/job/893399093850")) | {"board": None, "result": coverage.MISSING}
    coverage.check_open([job])
    assert job["result"] == coverage.CLOSED


def test_taken_down_jobs_are_not_counted(monkeypatch):
    jobs = [outside("Tesla", f"https://tesla.com/{number}") | {"board": None, "result": coverage.UNREADABLE} for number in range(2)]
    monkeypatch.setattr(coverage, "read_pages", lambda asked: [(asked[0], Gone()), (asked[1], ValueError())])
    coverage.check_open(jobs)
    assert [job["result"] for job in jobs] == [coverage.CLOSED, coverage.UNREADABLE]
    assert coverage.count(jobs) == (0, 1)


def test_hidden_list_stays_hidden(db, monkeypatch, capsys):
    day = coverage.now()[:10]
    monkeypatch.setattr(coverage, "connect", lambda: SimpleNamespace(execute=db.execute, executemany=db.executemany, commit=db.commit, close=int))
    monkeypatch.setattr(coverage, "read_practice", lambda: [outside("Shown", "https://jobs.ashbyhq.com/shown/1", day=day)])
    monkeypatch.setattr(coverage, "read_hidden", lambda: [outside("Secret", "https://jobs.ashbyhq.com/secret/2", day=day)])
    monkeypatch.setattr(coverage, "read_lists", lambda: ({}, []))
    monkeypatch.setattr(coverage, "check_open", lambda jobs: None)
    coverage.coverage(SimpleNamespace(id=1))
    printed = capsys.readouterr().out
    assert "HIDDEN LIST: your search found 0 of 1 (0%)" in printed
    assert "Shown" in printed and "Secret" not in printed
    assert db.execute("SELECT company, title, url FROM coverage WHERE list = 'hidden'").fetchone()[:] == (None, None, None)


def test_only_new_jobs_are_scored_again(db, capsys):
    first = [outside("A", "https://a.com/1") | {"result": coverage.UNKNOWN}, outside("C", "https://c.com/3") | {"result": coverage.WAITING}]
    coverage.save(db, 1, "practice", first)
    assert not first[0]["new"]
    second = [dict(first[0]), dict(first[1]) | {"result": coverage.MISSING}, outside("B", "https://b.com/2") | {"result": coverage.FOUND, "after": ("kept", "")}]
    coverage.save(db, 2, "practice", second)
    coverage.report("practice", second, [], [])
    assert "only jobs added since your last score: 1 of 2 (50%)" in capsys.readouterr().out