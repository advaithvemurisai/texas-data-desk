"""Run every gold SQL file on the frozen eval warehouse and record the answers.

    uv run python evals/runners/gold.py           # writes evals/gold/answers.json
    uv run python evals/runners/gold.py --check   # fails if any answer drifted

Gold SQL runs only on data/warehouse_eval.duckdb, never on the live warehouse (CLAUDE.md
rule 3). answers.json is committed: it is what agent answers are scored against, and --check
catches an eval warehouse that no longer matches the frozen snapshot.
"""

import argparse
import datetime as dt
import decimal
import json
import sys
from pathlib import Path
from typing import Any

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = ROOT / "evals" / "questions" / "questions.yaml"
GOLD = ROOT / "evals" / "gold"
ANSWERS = GOLD / "answers.json"
EVAL_WAREHOUSE = ROOT / "data" / "warehouse_eval.duckdb"


def load_questions() -> list[dict[str, Any]]:
    return yaml.safe_load(QUESTIONS.read_text())


def gold_files(questions: list[dict[str, Any]]) -> list[str]:
    files = []
    for q in questions:
        if q.get("gold"):
            files.append(q["gold"])
        files += q.get("alternatives", [])
    return files


def _plain(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dt.date | dt.datetime):
        return value.isoformat()
    return value


def run_gold(files: list[str]) -> dict[str, dict[str, Any]]:
    con = duckdb.connect(str(EVAL_WAREHOUSE), read_only=True)
    answers = {}
    for name in files:
        rel = con.sql((GOLD / name).read_text())
        answers[name] = {
            "columns": rel.columns,
            "rows": [[_plain(v) for v in row] for row in rel.fetchall()],
        }
    return answers


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare with answers.json")
    args = parser.parse_args()

    if not EVAL_WAREHOUSE.exists():
        print(f"{EVAL_WAREHOUSE} not built (dbt build --target eval, see CLAUDE.md)")
        return 1
    answers = run_gold(gold_files(load_questions()))

    if args.check:
        recorded = json.loads(ANSWERS.read_text())["answers"]
        drifted = sorted(
            n for n in answers.keys() | recorded.keys() if answers.get(n) != recorded.get(n)
        )
        for name in drifted:
            print(f"drifted: {name}")
        print(f"{len(answers) - len(drifted)}/{len(answers)} gold answers unchanged")
        return 1 if drifted else 0

    ANSWERS.write_text(json.dumps({"warehouse": "eval", "answers": answers}, indent=1) + "\n")
    print(f"wrote {len(answers)} gold answers to {ANSWERS.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
