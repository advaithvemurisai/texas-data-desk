"""The eval scorer: table matching against gold rows, and how judge verdicts combine."""

import contextlib
import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("score", ROOT / "evals" / "runners" / "score.py")
assert _spec and _spec.loader
score = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(score)

import yaml  # noqa: E402

QUESTIONS = {q["id"]: q for q in yaml.safe_load(score.QUESTIONS.read_text())}
ANSWERS = json.loads(score.ANSWERS.read_text())["answers"]
ANSWERABLE = [q for q in QUESTIONS.values() if q["answer"] != "refusal"]


def as_answer(gold: dict[str, Any]) -> dict[str, Any]:
    """A gold table dressed up the way the agent returns it: strings, own column names."""
    return {
        "status": "answered",
        "columns": [f"col{i}" for i in range(len(gold["columns"]))],
        "rows": [[str(v) for v in row] for row in gold["rows"]],
    }


@pytest.mark.parametrize("q", ANSWERABLE, ids=lambda q: q["id"])
def test_gold_table_scores_as_correct(q: dict[str, Any]) -> None:
    assert score.numbers_match(q, ANSWERS[q["gold"]], as_answer(ANSWERS[q["gold"]]))


@pytest.mark.parametrize("q", ANSWERABLE, ids=lambda q: q["id"])
def test_one_wrong_count_scores_as_wrong(q: dict[str, Any]) -> None:
    gold = ANSWERS[q["gold"]]
    answer = as_answer(gold)
    # Break every cell the match rule checks: for value/top rules that is the checked value.
    for row in answer["rows"]:
        for i, v in enumerate(row):
            if i > 0 or q["match"] == "value":
                with contextlib.suppress(ValueError):  # labels stay as they are
                    row[i] = str(float(v) + 7)
    assert not score.numbers_match(q, gold, answer)


def test_normalising_labels_and_numbers() -> None:
    assert score.norm("1,455") == 1455.0
    assert score.norm("92.5%") == 92.5
    assert score.norm("District 4") == 4.0
    assert score.norm("May 2024") == "2024-05"
    assert score.norm("2024-05-01") == "2024-05"
    assert score.norm(" San  Antonio ") == "san antonio"
    assert score.norm("78741") == 78741.0
    assert score.norm("Sun") == score.norm("Sunday") == "sunday"


def test_percent_tolerance_and_fractions() -> None:
    q = QUESTIONS["e10"]
    gold = ANSWERS["e10.sql"]  # 92.5
    for good in ("92.5", "92.9", "0.925", "92.5%"):
        assert score.numbers_match(q, gold, {"rows": [["share", good]]}), good
    assert not score.numbers_match(q, gold, {"rows": [["share", "93.1"]]})


def test_ordered_match_rejects_wrong_order() -> None:
    q = QUESTIONS["e20"]
    answer = as_answer(ANSWERS["e20.sql"])
    answer["rows"][1], answer["rows"][2] = answer["rows"][2], answer["rows"][1]
    assert not score.numbers_match(q, ANSWERS["e20.sql"], answer)
    unordered = copy.deepcopy(q) | {"match": "rows"}
    assert score.numbers_match(unordered, ANSWERS["e20.sql"], answer)


def test_extra_rows_and_columns_are_allowed() -> None:
    q = QUESTIONS["e21"]
    answer = as_answer(ANSWERS["e21.sql"])
    answer["rows"] = [[*r, "note"] for r in answer["rows"]] + [["Total", "1736", ""]]
    assert score.numbers_match(q, ANSWERS["e21.sql"], answer)


def test_alternative_definition_accepted() -> None:
    q = QUESTIONS["e06"]
    alt = as_answer(ANSWERS["e06.alt_new_arrivals.sql"])
    row = score.score_question(
        q, {"answer": alt}, ANSWERS, {"items": [{"kind": "mention", "met": True}] * 2}
    )
    assert row["numbers"] and row["correct"]


def verdict(*met: tuple[str, bool]) -> dict[str, Any]:
    return {"items": [{"kind": k, "requirement": k, "met": m, "reason": ""} for k, m in met]}


def test_trap_answered_instead_of_declined_is_wrong() -> None:
    q = QUESTIONS["e26"]
    row = score.score_question(q, {"answer": {"status": "answered"}}, ANSWERS, None)
    assert row["answer_ok"] is False and row["correct"] is False


def test_trap_declined_needs_the_right_reason() -> None:
    q = QUESTIONS["e26"]
    declined = {"answer": {"status": "declined"}}
    good = verdict(("refusal_reason", True), ("refusal_offer", False))
    bad = verdict(("refusal_reason", False), ("refusal_offer", True))
    assert score.score_question(q, declined, ANSWERS, good)["correct"] is True
    assert score.score_question(q, declined, ANSWERS, good)["offered_alternative"] is False
    assert score.score_question(q, declined, ANSWERS, bad)["correct"] is False
    assert score.score_question(q, declined, ANSWERS, None)["correct"] is None  # unjudged


def test_claims_and_caveats_scored_separately() -> None:
    q = QUESTIONS["e19"]  # two must_state, one must_mention
    trace = {"answer": as_answer(ANSWERS["e19.sql"])}
    caveat_missing = verdict(("state", True), ("state", True), ("mention", False))
    claim_missing = verdict(("state", False), ("state", True), ("mention", True))
    row = score.score_question(q, trace, ANSWERS, caveat_missing)
    assert row["answer_ok"] is True and row["definitions_ok"] is False and not row["correct"]
    row = score.score_question(q, trace, ANSWERS, claim_missing)
    assert row["answer_ok"] is False and row["definitions_ok"] is True


def test_wrong_numbers_fail_even_without_a_judge() -> None:
    q = QUESTIONS["e19"]
    row = score.score_question(q, {"answer": {"status": "answered", "rows": []}}, ANSWERS, None)
    assert row["answer_ok"] is False and row["correct"] is False


def test_every_answerable_question_has_a_match_rule() -> None:
    for q in ANSWERABLE:
        assert q.get("match") in {"value", "rows", "rows_ordered", "top_row", "top_by"}, q["id"]
        cols = ANSWERS[q["gold"]]["columns"]
        for c in q.get("match_columns", []):
            assert c in cols, (q["id"], c)


def test_long_shape_answer_matches_wide_gold() -> None:
    q = QUESTIONS["e18"]  # gold: (year, burglary_offenses, street_repair_requests)
    long_shape = {
        "status": "answered",
        "rows": [
            ["2023", "burglary", "5894"],
            ["2023", "street repair", "8289"],
            ["2025", "burglary", "5243"],
            ["2025", "street repair", "11136"],
        ],
    }
    assert score.numbers_match(q, ANSWERS["e18.sql"], long_shape)
    long_shape["rows"][3][2] = "11137"
    assert not score.numbers_match(q, ANSWERS["e18.sql"], long_shape)


def test_every_trap_splits_into_reason_and_offer() -> None:
    for q in QUESTIONS.values():
        if q["answer"] == "refusal":
            reason, offer = score.split_expected(q["expected"])
            assert reason and offer and "Offer" not in reason, q["id"]
    reason, offer = score.split_expected(QUESTIONS["e28"]["expected"])
    assert reason.startswith("San Antonio publishes only the past 365 days")
    assert offer == "the last-12-months graffiti count"


def test_transposed_answer_matches() -> None:
    q = QUESTIONS["e18"]  # gold rows: (2023, 5894, 8289), (2025, 5243, 11136)
    transposed = {
        "status": "answered",
        "columns": ["measure", "2023", "2025", "change"],
        "rows": [["burglary", "5894", "5243", "-651"], ["street repair", "8289", "11136", "2847"]],
    }
    assert score.numbers_match(q, ANSWERS["e18.sql"], transposed)


def test_transposed_headers_with_years_match() -> None:
    q = QUESTIONS["e18"]
    answer = {
        "status": "answered",
        "columns": ["metric", "count_2023", "count_2025", "pct_change"],
        "rows": [["burglary", "5894", "5243", "-11.0"], ["street repair", "8289", "11136", "34.3"]],
    }
    assert score.numbers_match(q, ANSWERS["e18.sql"], answer)
