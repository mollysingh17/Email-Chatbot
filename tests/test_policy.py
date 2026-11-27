from tracker.policy import decide


def row(status):
    return {"id": "abc", "company": "Pallet", "role": "Software Engineer", "status": status}


def matched(status, score=1.0):
    return {"result": "match", "row": row(status), "candidates": [row(status)], "score": score}


def email(category, evidence_found=True):
    return {"category": category, "company": "Pallet", "role": "", "evidence_found": evidence_found}


def test_clear_rejection_from_applied_is_automatic():
    d = decide(email("rejection"), matched("Applied"))
    assert d["action"] == "auto"
    assert d["new_status"] == "Rejected"


def test_rejection_remembers_the_round_reached():
    assert decide(email("rejection"), matched("Round 1"))["new_status"] == "Rejected after Round 1"
    assert decide(email("rejection"), matched("Round 2"))["new_status"] == "Rejected after Round 2"
    assert decide(email("rejection"), matched("OA"))["new_status"] == "Rejected after OA"
    assert decide(email("rejection"), matched("Final Round"))["new_status"] == "Rejected after Final Round"


def test_rejection_without_evidence_goes_to_review():
    assert decide(email("rejection", evidence_found=False), matched("Applied"))["action"] == "review"


def test_rejection_with_weak_match_goes_to_review():
    assert decide(email("rejection"), matched("Applied", score=0.82))["action"] == "review"


def test_final_rows_are_never_changed():
    assert decide(email("rejection"), matched("Rejected"))["action"] == "ignore"
    assert decide(email("next_round"), matched("Offer"))["action"] == "ignore"


def test_next_round_is_always_reviewed():
    d = decide(email("next_round"), matched("Applied"))
    assert d["action"] == "review"
    assert d["new_status"] == "Round 1"
    assert decide(email("next_round"), matched("Round 3"))["new_status"] == "Final Round"


def test_unmatched_and_ambiguous_go_to_review():
    no_match = {"result": "no_match", "row": None, "candidates": [], "score": 0.4}
    ambiguous = {"result": "ambiguous", "row": None, "candidates": [row("Applied"), row("Applied")], "score": 1.0}
    assert decide(email("rejection"), no_match)["action"] == "review"
    assert decide(email("rejection"), ambiguous)["action"] == "review"


def test_new_application_proposes_a_row():
    no_match = {"result": "no_match", "row": None, "candidates": [], "score": 0.4}
    d = decide(email("application_received"), no_match)
    assert d["action"] == "review"
    assert d["new_status"] == "Applied"


def test_job_alerts_are_ignored():
    assert decide(email("job_alert"), matched("Applied"))["action"] == "ignore"