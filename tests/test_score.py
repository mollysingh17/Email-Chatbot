import json

import pytest

from fresh_jobs.evaluate import label, score
from shared import runs

FACTS = {"min_years": 0, "level": "entry", "degree": "bachelors_or_less", "clearance_quote": "", "internship": False,
         "work": "general_software"}


@pytest.fixture(autouse=True)
def own_databases(tmp_path, monkeypatch):
    monkeypatch.setattr(label, "LABELS_PATH", tmp_path / "labels.db")
    monkeypatch.setattr(runs, "DB_PATH", tmp_path / "runs.db")
    monkeypatch.delenv(runs.PARENT, raising=False)


def add_job(position, answer, picked_from="random keep", held_back=0, description="Build things"):
    db = label.connect_labels()
    db.execute("INSERT INTO labeled_jobs (position, ats, job_id, company, title, description, picked_from, held_back, label, reason, note) "
               "VALUES (?, 'x', ?, 'Acme', 'Software Engineer', ?, ?, ?, ?, '', '')",
               (position, str(position), description, picked_from, held_back, answer))
    db.commit()


def run_score(monkeypatch, work):
    asked = []

    def fake_ask(job):
        asked.append(job["position"])
        answer = work.get(job["position"], "general_software")
        return (answer, None) if isinstance(answer, Exception) else ({**FACTS, "work": answer}, [])

    monkeypatch.setattr(score, "safe_ask", fake_ask)
    with runs.run("job engine", "score") as current:
        score.score(current)
    saved = runs.connect().execute("SELECT counts FROM runs WHERE id = ?", (current.id,)).fetchone()
    return json.loads(saved["counts"]), sorted(asked)


def test_score_counts_each_kind_of_mistake(monkeypatch):
    add_job(1, "keep")
    add_job(2, "keep")
    add_job(3, "drop")
    add_job(4, "drop")
    add_job(5, "keep", picked_from="hard case")
    counts, _ = run_score(monkeypatch, {2: "test", 4: "test", 5: "test"})
    assert (counts["random_jobs"], counts["random_right"]) == (4, 2)
    assert (counts["random_good_dropped"], counts["random_bad_kept"]) == (1, 1)
    assert (counts["tricky_jobs"], counts["tricky_good_dropped"]) == (1, 1)


def test_unsure_unlabeled_and_set_aside_jobs_are_left_out(monkeypatch):
    add_job(1, "keep")
    add_job(2, "unsure")
    add_job(3, None)
    add_job(4, "keep", held_back=1)
    counts, asked = run_score(monkeypatch, {})
    assert asked == [1]
    assert counts["random_jobs"] == 1


def test_final_uses_only_the_set_aside_jobs_and_hides_mistakes(monkeypatch, capsys):
    monkeypatch.setattr(score, "FINAL", True)
    add_job(1, "keep")
    add_job(2, "keep", held_back=1)
    assert run_score(monkeypatch, {2: "test"})[1] == [2]
    assert "Acme" not in capsys.readouterr().out


def test_code_rules_run_before_the_ai(monkeypatch):
    add_job(1, "drop", description="5+ years of experience")
    counts, asked = run_score(monkeypatch, {})
    assert asked == []
    assert counts["random_right"] == 1


def test_failed_answers_are_not_counted_as_right_or_wrong(monkeypatch):
    add_job(1, "keep")
    add_job(2, "keep")
    counts, _ = run_score(monkeypatch, {2: RuntimeError("no answer")})
    assert (counts["random_jobs"], counts["random_right"], counts["failed"]) == (1, 1, 1)


def test_second_score_says_what_got_fixed_and_what_broke(monkeypatch):
    add_job(1, "keep")
    add_job(2, "keep")
    run_score(monkeypatch, {1: "test"})
    counts, _ = run_score(monkeypatch, {2: "test"})
    assert (counts["compared_to_run"], counts["fixed"], counts["broken"]) == (1, 1, 1)


def test_two_year_jobs_get_their_own_score(monkeypatch):
    add_job(1, "keep")
    add_job(2, "drop", picked_from="2-year keep")
    counts, _ = run_score(monkeypatch, {})
    assert (counts["random_jobs"], counts["random_right"]) == (1, 1)
    assert (counts["2-year_jobs"], counts["2-year_bad_kept"]) == (1, 1)