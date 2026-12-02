"""Run eval questions through the system, from outside, and save every answer and trace.

    uv run python evals/runners/run_eval.py                        # baseline, dev split
    uv run python evals/runners/run_eval.py --system multi_agent   # orchestrator + workers
    uv run python evals/runners/run_eval.py --only e01 --only e02  # a few questions
    uv run python evals/runners/run_eval.py --resume evals/results/<file>.json

Each question goes to `python -m tdd_api.ask --json` in its own process, like a user asking
(CLAUDE.md rule 3: agent code never sees evals/), on the frozen eval warehouse. Results are
written after every question, so a run stopped by a used-up free quota resumes where it
stopped; questions lost to timeouts or HTTP errors are rerun on resume too. Never run the
test split while tuning prompts (rule 3); --split test asks first.
Score a results file with evals/runners/score.py.
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = ROOT / "evals" / "questions" / "questions.yaml"
RESULTS = ROOT / "evals" / "results"
EVAL_WAREHOUSE = ROOT / "data" / "warehouse_eval.duckdb"
DEFAULT_MODEL = "gemini:gemini-3.5-flash-lite"
QUESTION_TIMEOUT = 600  # seconds; the API's own limit per question is 300 s


def load_questions() -> list[dict[str, Any]]:
    return yaml.safe_load(QUESTIONS.read_text())


def git_commit() -> str:
    out = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True
    )
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "apps", "data/definitions.md", "data/quirks"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return out.stdout.strip() + ("-dirty" if dirty else "")


def ask(question: str, model: str, max_calls: int, system: str) -> dict[str, Any]:
    cmd = [
        sys.executable,
        "-m",
        "tdd_api.ask",
        "--json",
        "--system",
        system,
        "--warehouse",
        str(EVAL_WAREHOUSE),
        "--model",
        model,
        "--max-calls",
        str(max_calls),
        question,
    ]
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd, cwd=ROOT, capture_output=True, text=True, timeout=QUESTION_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return {"error": f"timed out after {QUESTION_TIMEOUT}s", "seconds": QUESTION_TIMEOUT}
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or not lines:
        return {
            "error": f"tdd_api.ask exited {proc.returncode}: {proc.stderr.strip()[-500:]}",
            "seconds": round(time.monotonic() - started, 1),
        }
    return json.loads(lines[-1])


def quota_stop(trace: dict[str, Any]) -> bool:
    return str(trace.get("error") or "").startswith("QuotaExhaustedError")


INFRA_ERRORS = (
    "QuotaExhaustedError",
    "HTTPStatusError",
    "ReadTimeout",
    "ConnectError",
    "ConnectTimeout",
    "RemoteProtocolError",
    "timed out",
    "tdd_api.ask exited",
)


def infra_failure(trace: dict[str, Any]) -> bool:
    """No answer because of quotas, timeouts or HTTP errors, not the agent: rerun on resume.

    Agent failures (call budget used up, no usable contract) are scored, not rerun.
    """
    return str(trace.get("error") or "").startswith(INFRA_ERRORS)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--only", action="append", help="question id (repeatable)")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--system", choices=["baseline", "multi_agent"], default="baseline")
    parser.add_argument("--max-calls", type=int, default=10)
    parser.add_argument("--resume", type=Path, help="results file to continue")
    parser.add_argument("--yes", action="store_true", help="don't ask before the test split")
    args = parser.parse_args()

    if not EVAL_WAREHOUSE.exists():
        print(f"{EVAL_WAREHOUSE} not built (dbt build --target eval, see CLAUDE.md)")
        return 1
    if args.split in ("test", "all") and not args.yes:
        reply = input("The test split is for final results only (CLAUDE.md rule 3). Go on? [y/N] ")
        if reply.strip().lower() != "y":
            return 1

    questions = [
        q
        for q in load_questions()
        if (args.split == "all" or q["split"] == args.split)
        and (not args.only or q["id"] in args.only)
        and q.get("status") != "on_hold"
    ]

    if args.resume:
        path = args.resume
        run = json.loads(path.read_text())
        if run["model"] != args.model and args.model != DEFAULT_MODEL:
            print(f"--resume file is for {run['model']}, not {args.model}")
            return 1
        model = run["model"]
        args.system = run["system"]
    else:
        model = args.model
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H%M%SZ")
        slug = model.replace(":", "_").replace("/", "_")
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / f"{stamp}-{args.system}-{slug}-{args.split}.json"
        run = {
            "system": args.system,
            "model": model,
            "split": args.split,
            "warehouse": "eval",
            "max_calls": args.max_calls,
            "run_at": stamp,
            "git_commit": git_commit(),
            "questions": [],
        }

    done = {r["id"] for r in run["questions"] if not infra_failure(r["trace"])}
    run["questions"] = [r for r in run["questions"] if r["id"] in done]
    todo = [q for q in questions if q["id"] not in done]
    print(f"{model}: {len(todo)} questions to run, {len(done)} already done -> {path}")

    for q in todo:
        print(f"  {q['id']} ({q['tier']}) ...", end="", flush=True)
        trace = ask(q["question"], model, run["max_calls"], args.system)
        run["questions"].append({"id": q["id"], "tier": q["tier"], "trace": trace})
        path.write_text(json.dumps(run, indent=2, default=str))
        answer = trace.get("answer") or {}
        print(
            f" {answer.get('status', 'error')} ({trace.get('calls', 0)} calls, "
            f"{trace.get('seconds', 0)}s){' ' + trace['error'] if trace.get('error') else ''}"
        )
        if quota_stop(trace):
            print(f"quota used up; resume later with --resume {path.relative_to(ROOT)}")
            return 2
    print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
