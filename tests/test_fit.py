import pytest

from fresh_jobs.choose import judge

FACTS = {"min_years": 2, "level": "entry", "degree": "bachelors_or_less", "clearance_quote": "", "internship": False,
         "work": "backend_fullstack"}
FIT = {"main_work": "Builds services", "must_haves": ["Python"], "missing_skill": "", "stretch_quote": "", "hiring_level": "normal",
       "match": "close"}
JOB = {"ats": "greenhouse", "job_id": "1", "company": "Acme", "title": "Software Engineer", "description": "Build our backend"}


@pytest.mark.parametrize("facts, asked", [
    ({}, True),
    ({"level": "experienced"}, True),
    ({"level": "experienced", "min_years": 0}, True),
    ({"min_years": 0}, False),
    ({"min_years": 1}, False),
    ({"level": "experienced", "min_years": 1}, False),
    ({"min_years": 3}, False),
    ({"work": "cybersecurity"}, False),
    ({"degree": "phd"}, False),
    ({"internship": True}, False),
])
def test_only_two_year_jobs_get_the_second_question(monkeypatch, facts, asked):
    monkeypatch.setattr(judge, "ABOUT", "someone")
    assert judge.needs_fit({**FACTS, **facts}, "Build our backend") == asked


def test_no_second_question_without_a_background(monkeypatch):
    monkeypatch.setattr(judge, "ABOUT", "")
    assert not judge.needs_fit(FACTS, "Build our backend")


@pytest.mark.parametrize("facts, fit, answer", [
    ({}, {}, ("keep", "passes")),
    ({"level": "experienced"}, {}, ("keep", "passes")),
    ({"level": "experienced"}, {"stretch_quote": "a track record"}, ("keep", "reach")),
    ({}, {"missing_skill": "SAP"}, ("drop", "needs a skill you don't have")),
    ({}, {"hiring_level": "mid", "stretch_quote": "2-5 years"}, ("drop", "meant for mid-level")),
    ({}, {"match": "far"}, ("drop", "not close to your work")),
    ({"min_years": 3}, {}, ("drop", "needs 3 years")),
    ({"work": "cybersecurity"}, {}, ("drop", "mostly cybersecurity work")),
])
def test_fit_answers(facts, fit, answer):
    assert judge.decide({**FACTS, **facts, "fit": {**FIT, **fit}}, "Build our backend") == answer


def test_judge_asks_the_second_question_once(monkeypatch):
    calls = []

    def fake_ask(client, name, item, read, wording=None, **params):
        calls.append((name, wording, params["system"][0]["text"]))
        return ({**FIT, "stretch_quote": "a track record"} if name == "judge fit" else {**FACTS, "level": "experienced"}), "usage"

    monkeypatch.setattr(judge, "ABOUT", "private text")
    monkeypatch.setattr(judge, "FIT_SYSTEM", "private text")
    monkeypatch.setattr(judge, "client", lambda: None)
    monkeypatch.setattr(judge.runs, "ask", fake_ask)
    facts, usages = judge.judge_job(JOB)
    assert [name for name, _, _ in calls] == ["judge job", "judge fit"]
    assert "private text" not in calls[1][1]
    assert len(usages) == 2
    assert judge.decide(facts, JOB["description"]) == ("keep", "reach")