import json
from pathlib import Path

import pytest

from prompt_eval_arena.blind_judging.store import BlindJudgingStore, render_blind_report


def test_blind_session_hides_identities_persists_votes_and_counts_ties(tmp_path: Path):
    evaluation = {
        "id": "saved-evaluation",
        "model": "private-model",
        "variants": [
            {
                "name": "Prompt Alpha",
                "template": "private prompt alpha",
                "rows": [{
                    "case_id": "case-1",
                    "input": {"text": "Example input"},
                    "expected": "hidden reference",
                    "prompt": "private rendered prompt alpha",
                    "response": "Answer from alpha",
                }],
            },
            {
                "name": "Prompt Beta",
                "template": "private prompt beta",
                "rows": [{
                    "case_id": "case-1",
                    "input": {"text": "Example input"},
                    "expected": "hidden reference",
                    "prompt": "private rendered prompt beta",
                    "response": "Answer from beta",
                }],
            },
        ],
    }
    storage = tmp_path / "results"
    store = BlindJudgingStore(storage)

    session = store.get_or_create(evaluation)
    comparison = session["comparisons"][0]
    hidden = json.dumps(session)
    for secret in ("Prompt Alpha", "Prompt Beta", "private-model", "private prompt", "hidden reference", "case-1"):
        assert secret not in hidden
    assert {comparison["left"]["response"], comparison["right"]["response"]} == {
        "Answer from alpha", "Answer from beta"
    }

    store.vote(session["id"], comparison["id"], "correctness", "tie")
    store = BlindJudgingStore(storage)
    resumed = store.get_or_create(evaluation)
    assert resumed["id"] == session["id"]
    assert resumed["votes"] == [{"comparison_id": comparison["id"], "criterion": "correctness", "choice": "tie"}]
    store.vote(session["id"], comparison["id"], "usefulness", "left")
    store.vote(session["id"], comparison["id"], "preference", "skip")

    revealed = store.reveal(session["id"])
    assert revealed["revealed"] is True
    assert {revealed["comparisons"][0]["left"]["name"], revealed["comparisons"][0]["right"]["name"]} == {"Prompt Alpha", "Prompt Beta"}
    correctness = revealed["leaderboards"]["correctness"]
    assert [(row["wins"], row["ties"], row["losses"], row["votes"], row["comparisons"], row["points"], row["place"]) for row in correctness] == [
        (0, 1, 0, 1, 1, 0.5, 1),
        (0, 1, 0, 1, 1, 0.5, 1),
    ]
    usefulness = {row["name"]: row for row in revealed["leaderboards"]["usefulness"]}
    left_name = revealed["comparisons"][0]["left"]["name"]
    right_name = revealed["comparisons"][0]["right"]["name"]
    assert (usefulness[left_name]["wins"], usefulness[left_name]["losses"], usefulness[left_name]["points"]) == (1, 0, 1)
    assert (usefulness[right_name]["wins"], usefulness[right_name]["losses"], usefulness[right_name]["points"]) == (0, 1, 0)
    assert all(row["skips"] == 1 and row["votes"] == 0 for row in revealed["leaderboards"]["preference"])

    exported = store.export_votes(session["id"])
    assert len(exported["votes"]) == 3
    assert "Prompt Alpha" in render_blind_report(revealed)


def test_reveal_requires_every_criterion_and_leaderboard_counts_all_pairs(tmp_path: Path):
    evaluation = {
        "id": "three-variants",
        "variants": [
            {"name": "Alpha", "rows": [{"case_id": "one", "response": "answer-alpha"}]},
            {"name": "Beta", "rows": [{"case_id": "one", "response": "answer-beta"}]},
            {"name": "Gamma", "rows": [{"case_id": "one", "response": "answer-gamma"}]},
        ],
    }
    store = BlindJudgingStore(tmp_path)
    session = store.get_or_create(evaluation)
    assert len(session["comparisons"]) == 3

    for comparison in session["comparisons"]:
        with pytest.raises(ValueError, match="Vote or skip each comparison"):
            store.reveal(session["id"])
        left_response = comparison["left"]["response"]
        right_response = comparison["right"]["response"]
        alpha_choice = "left" if left_response == "answer-alpha" else "right"
        store.vote(session["id"], comparison["id"], "correctness", alpha_choice)
        store.vote(session["id"], comparison["id"], "usefulness", "tie")
        store.vote(session["id"], comparison["id"], "preference", "skip")

    revealed = store.reveal(session["id"])
    correctness = {row["name"]: row for row in revealed["leaderboards"]["correctness"]}
    assert (correctness["Alpha"]["wins"], correctness["Alpha"]["comparisons"], correctness["Alpha"]["points"]) == (2, 2, 2)
    assert correctness["Beta"]["losses"] + correctness["Gamma"]["losses"] == 3
    assert correctness["Beta"]["wins"] + correctness["Gamma"]["wins"] == 1

    usefulness = {row["name"]: row for row in revealed["leaderboards"]["usefulness"]}
    assert all((row["ties"], row["votes"], row["comparisons"], row["points"]) == (2, 2, 2, 1) for row in usefulness.values())
    assert {row["place"] for row in usefulness.values()} == {1}

    preference = {row["name"]: row for row in revealed["leaderboards"]["preference"]}
    assert all((row["skips"], row["votes"], row["comparisons"]) == (2, 0, 2) for row in preference.values())
