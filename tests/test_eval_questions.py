"""The eval question set is well formed and its gold answers match the frozen snapshot."""

import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("gold", ROOT / "evals" / "runners" / "gold.py")
assert _spec and _spec.loader
gold = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gold)

QUESTIONS = gold.load_questions()
TIERS = {"single", "multi_dataset", "cross_city", "trap"}


def test_ids_unique_and_fields_valid() -> None:
    ids = [q["id"] for q in QUESTIONS]
    assert len(ids) == len(set(ids))
    for q in QUESTIONS:
        assert q["split"] in {"dev", "test"}, q["id"]
        assert q["tier"] in TIERS, q["id"]
        assert q["answer"] in {"number", "table", "refusal"}, q["id"]
        if q["answer"] == "refusal":
            assert q.get("expected") and not q.get("gold"), q["id"]
        else:
            assert q.get("gold") and q.get("score") and q.get("tolerance"), q["id"]


def test_split_keeps_two_to_one_ratio_in_every_tier() -> None:
    by_tier = Counter((q["tier"], q["split"]) for q in QUESTIONS)
    for tier in TIERS:
        dev, test = by_tier[(tier, "dev")], by_tier[(tier, "test")]
        assert test >= 1 and abs(dev - 2 * test) <= 1, tier


def test_gold_files_match_questions() -> None:
    referenced = set(gold.gold_files(QUESTIONS))
    on_disk = {p.name for p in gold.GOLD.glob("*.sql")}
    assert referenced == on_disk


def test_answers_recorded_for_every_gold_file() -> None:
    recorded = json.loads(gold.ANSWERS.read_text())["answers"]
    assert set(recorded) == set(gold.gold_files(QUESTIONS))
    assert all(a["rows"] for a in recorded.values())


@pytest.mark.skipif(not gold.EVAL_WAREHOUSE.exists(), reason="eval warehouse not built")
def test_gold_answers_have_not_drifted() -> None:
    recorded = json.loads(gold.ANSWERS.read_text())["answers"]
    assert gold.run_gold(gold.gold_files(QUESTIONS)) == recorded


def test_requirements_are_plain_strings() -> None:
    # YAML turns "yes: ..." or "no: ..." into a mapping; the judge must get text.
    for q in QUESTIONS:
        for key in ("must_state", "must_mention"):
            assert all(isinstance(x, str) for x in q.get(key, [])), (q["id"], key)
