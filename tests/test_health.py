import pytest

from fresh_jobs import store
from fresh_jobs.find import health


@pytest.fixture
def check(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jobs.db")
    db = store.connect()

    def check(*syncs, company="Acme"):
        for number, boards in enumerate(syncs, 1):
            for found in boards if isinstance(boards, list) else [boards]:
                if isinstance(found, str):
                    store.save_error(db, company, found, f"2027-01-{number:02}")
                else:
                    jobs = [{"ats": "greenhouse", "job_id": str(job), "title": "Engineer", "location": "New York, NY",
                             "url": "", "published": None} for job in range(found)]
                    store.save_company(db, company, jobs, f"2027-01-{number:02}")
        return [(name, kind) for name, kind, _, _ in health.check_boards(db, f"2027-01-{len(syncs):02}")]

    yield check
    db.close()


@pytest.mark.parametrize("syncs, kind", [
    ((40, 40, 0), "empty"),
    ((5, 0), "empty"),
    ((100, 100, 24), "far fewer"),
    ((40, "Timeout", "Timeout"), "failing"),
    (("Timeout", "Timeout"), "failing"),
    (([30, 10], [30, "Timeout"], [30, "Timeout"]), "failing"),
    ((40, 40, "Timeout", 0), "empty"),
])
def test_broken_boards_are_shown(check, syncs, kind):
    assert check(*syncs) == [("Acme", kind)]


@pytest.mark.parametrize("syncs", [
    (40, 38),
    (0,),
    (0, 0),
    (4, 0),
    (19, 1),
    (100, 25),
    (40, "Timeout"),
    (40, "Timeout", 40, "Timeout"),
    (40, "Timeout", "Timeout", 40),
    ([30, 10], [30, 0]),
])
def test_normal_changes_are_not_shown(check, syncs):
    assert check(*syncs) == []


def test_company_no_longer_in_the_sync_is_not_shown(check):
    check("Timeout", "Timeout", company="Old")
    assert check(40, 40, 40) == []


def test_biggest_company_comes_first(check, capsys):
    check(10, 0, company="Small")
    assert check(50, 0, company="Large") == [("Large", "empty"), ("Small", "empty")]
    assert "Large: 0 jobs now, usually 50" in capsys.readouterr().out