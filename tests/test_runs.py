import json
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from fresh_jobs import store
from shared import runs, show_runs


@pytest.fixture(autouse=True)
def own_database(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "DB_PATH", tmp_path / "runs.db")
    monkeypatch.delenv(runs.PARENT, raising=False)


def rows(table):
    return [dict(row) for row in runs.connect().execute(f"SELECT * FROM {table} ORDER BY id")]


def fake_client(tokens_in=1000, tokens_out=100):
    usage = SimpleNamespace(input_tokens=tokens_in, output_tokens=tokens_out, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    raw = SimpleNamespace(retries_taken=1, parse=lambda: SimpleNamespace(usage=usage, _request_id="req_1"))
    create = lambda **params: raw
    return SimpleNamespace(messages=SimpleNamespace(with_raw_response=SimpleNamespace(create=create)))


def test_run_saves_time_counts_and_status():
    with runs.run("job engine", "sync", ["--since", "7d"]):
        runs.count(boards=2)
        runs.count(boards=1)
        runs.note(new_jobs=5)
    saved = rows("runs")[0]
    assert saved["status"] == "ok"
    assert saved["seconds"] >= 0
    assert saved["options"] == "--since 7d"
    assert json.loads(saved["counts"]) == {"boards": 3, "new_jobs": 5}


def test_steps_in_threads_keep_their_own_counts_and_parent():
    def read(board):
        with runs.step("read board", board):
            for _ in range(int(board)):
                runs.count(requests=1)

    with runs.run("job engine", "discover"):
        with runs.step("check"):
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(read, map(str, range(1, 41))))
    check, *boards = rows("steps")
    assert len(boards) == 40
    assert all(json.loads(board["counts"]) == {"requests": int(board["item"])} for board in boards)
    assert {board["parent_step"] for board in boards} == {check["id"]}


def test_crash_is_saved_and_still_raised():
    with pytest.raises(ValueError):
        with runs.run("job engine", "sync"):
            with runs.step("read board", "Acme"):
                raise ValueError("bad page")
    assert rows("runs")[0]["status"] == rows("steps")[0]["status"] == "failed"
    assert rows("steps")[0]["error"] == "ValueError: bad page"
    assert "test_runs.py" in rows("steps")[0]["details"]


def test_ctrl_c_is_saved_as_stopped():
    with pytest.raises(KeyboardInterrupt):
        with runs.run("job engine", "sync"):
            raise KeyboardInterrupt
    assert rows("runs")[0]["status"] == "stopped"


def test_a_run_started_by_another_run_remembers_it():
    with runs.run("assistant", "chat") as outer:
        with runs.run("job engine", "sort"):
            pass
        assert os.environ[runs.PARENT] == str(outer.id)
    assert runs.PARENT not in os.environ
    assert rows("runs")[1]["parent_run"] == outer.id


def test_ai_call_saves_tokens_cost_and_prompt_version():
    params = {"model": "claude-haiku-5-5", "system": "one", "output_config": {"effort": "low"}}
    with runs.run("job engine", "judge"):
        answer, usage = runs.ask(fake_client(), "judge job", "job 1", lambda message: "keep", **params)
        runs.ask(fake_client(), "judge job", "job 2", lambda message: "keep", **{**params, "system": "two"})
    first, second = rows("steps")
    assert (answer, usage.input_tokens) == ("keep", 1000)
    assert first["cost"] == pytest.approx(0.00015)
    assert first["effort"] == "low"
    assert json.loads(first["counts"]) == {"retries": 1}
    assert first["prompt_version"] != second["prompt_version"]


def test_unreadable_ai_answer_is_a_failure_that_still_costs_money():
    with runs.run("job engine", "judge"):
        with pytest.raises(json.JSONDecodeError):
            runs.ask(fake_client(), "judge job", "job 1", lambda message: json.loads("not json"), model="claude-haiku-5-5")
    assert rows("steps")[0]["status"] == "failed"
    assert rows("steps")[0]["cost"] > 0


def test_cost_with_cache_batch_long_prompt_and_unknown_model():
    haiku = "claude-haiku-5-5"
    assert runs.token_cost(haiku, 684_772 // 100, 0) == pytest.approx(0.0006847)
    assert runs.token_cost(haiku, 0, 0, cache_read=100_000) == pytest.approx(0.001)
    assert runs.token_cost(haiku, 0, 0, cache_write=100_000) == pytest.approx(0.0125)
    assert runs.token_cost(haiku, 0, 1_000_000, share=0.5) == pytest.approx(0.25)
    assert runs.token_cost(haiku, 200_000, 0) == pytest.approx(0.1)
    assert runs.token_cost("some-new-model", 1000, 1000) is None


def test_nothing_breaks_without_a_run_or_a_database(monkeypatch, tmp_path):
    with runs.step("read board", "Acme"):
        runs.count(requests=1)
    (tmp_path / "blocked").write_text("a file, not a folder")
    monkeypatch.setattr(runs, "DB_PATH", tmp_path / "blocked" / "runs.db")
    with runs.run("job engine", "sync"):
        with runs.step("read board", "Acme"):
            runs.count(requests=1)


def make_jobs_db(monkeypatch, tmp_path, count=1):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(store, "_old_answers_saved", False)
    db = store.connect()
    db.executemany("INSERT INTO jobs (ats, job_id, company, title, desc_verdict, desc_reason, desc_facts, desc_model, desc_at, ai_verdict, ai_reason, ai_model, ai_at) "
                   "VALUES ('greenhouse', ?, 'Acme', 'Software Engineer', 'keep', 'passes', '{\"min_years\": 1}', 'claude-haiku-5-5', "
                   "'2026-12-20T10:00:00+00:00', 'keep', 'software', 'claude-haiku-5-5', '2026-12-19T10:00:00+00:00')", [(str(i),) for i in range(count)])
    db.commit()
    return db, [dict(row) for row in db.execute("SELECT * FROM jobs")]


def test_judging_again_keeps_the_old_answer(monkeypatch, tmp_path, capsys):
    db, jobs = make_jobs_db(monkeypatch, tmp_path, 2)
    for reason in ("needs 3 years", "needs 4 years"):
        with runs.run("job engine", "judge"):
            store.save_judgment(db, jobs[0], "drop", reason, '{"min_years": 3}', "claude-haiku-5-5")
    first = [row for row in rows("answers") if row["item"] == "greenhouse: 0" and row["stage"] == "description"]
    assert [(row["verdict"], row["reason"], row["run_id"]) for row in first] == [("keep", "passes", None), ("drop", "needs 3 years", 1), ("drop", "needs 4 years", 2)]
    assert len(rows("answers")) == 6
    show_runs.show_job(runs.connect(), ["acme", "engineer"])
    shown = capsys.readouterr().out
    assert "KEEP  passes" in shown and "DROP  needs 4 years" in shown and "min years: 3" in shown


def test_answers_outside_a_run_still_reach_the_jobs_database(monkeypatch, tmp_path):
    db, jobs = make_jobs_db(monkeypatch, tmp_path)
    store.save_judgment(db, jobs[0], "drop", "internship", "{}", "rule")
    assert db.execute("SELECT desc_reason FROM jobs").fetchone()[0] == "internship"


def test_instructions_are_saved_once_and_can_be_compared(capsys):
    for system in ("old rule\nsame", "new rule\nsame", "new rule\nsame"):
        with runs.run("job engine", "judge"):
            runs.ask(fake_client(), "judge job", "greenhouse: 1", lambda message: {}, wording=system, model="claude-haiku-5-5", system=system)
    db = runs.connect()
    versions = [row[0] for row in db.execute("SELECT prompt_version FROM prompts ORDER BY rowid")]
    assert len(versions) == 2
    show_runs.show_prompt(db, versions)
    shown = capsys.readouterr().out
    assert "- old rule" in shown and "+ new rule" in shown and "same" not in shown