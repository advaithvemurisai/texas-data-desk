"""Score a results file from run_eval.py against the gold answers.

    uv run python evals/runners/score.py evals/results/<file>.json
    uv run python evals/runners/score.py <file>.json --no-judge      # numbers only, no model calls

Three scores per question, kept apart as the PLAN's metrics are:
- answer: the table matches the gold rows (by code, below) and the answer makes every
  `must_state` claim; for traps, the system declined for the right reason.
- definitions: the answer states every `must_mention` caveat.
- correct: both.

Numbers are checked by code: each gold row must appear as a row of the answer's table.
Labels match after normalising case, separators, "District 4" and month formats; counts must be
equal; percentage columns (named pct_*) must be within the question's tolerance. Claims,
caveats and refusals are judged by an LLM from a third model family (gpt-oss-120b on Groq;
the agents run on Gemini and the verifier on Qwen), one call per question, and cached in the
scores file so re-scoring only calls the judge for changed answers.
"""

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from itertools import permutations
from pathlib import Path
from typing import Any

import yaml
from tdd_api import config
from tdd_api.llm import ChatClient, ModelRef

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = ROOT / "evals" / "questions" / "questions.yaml"
ANSWERS = ROOT / "evals" / "gold" / "answers.json"
JUDGE_MODEL = "groq:openai/gpt-oss-120b"
TIER_ORDER = ["single", "multi_dataset", "cross_city", "trap"]

Cell = float | str | None


# --- numbers: table vs gold rows -------------------------------------------------------------

_MONTH_FORMATS = ("%B %Y", "%b %Y", "%Y-%m", "%m/%Y")
_DAYS = {
    k: full
    for full in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    for k in (full, full[:3])
}
_PREFIXES = re.compile(r"^(council district|district|zip code|zip|cd)\s*#?\s*", re.IGNORECASE)


def norm(value: Any) -> Cell:
    """A cell as a float (numbers, numeric strings) or a normalised string."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    s = str(value).strip()
    if m := re.match(r"^(\d{4})-(\d{2})(-01)?([ T]00:00(:00)?)?$", s):
        return f"{m[1]}-{m[2]}"
    for fmt in _MONTH_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m")
        except ValueError:
            pass
    if (day := _DAYS.get(s.lower().rstrip("."))) is not None:
        return day
    s = _PREFIXES.sub("", s)
    number = s.replace(",", "").replace("%", "").replace("$", "").strip()
    try:
        return float(number)
    except ValueError:
        return re.sub(r"\s+", " ", s).strip(" .").lower()


def cell_matches(gold: Cell, got: Cell, pct_tolerance: float | None) -> bool:
    if isinstance(gold, float) and isinstance(got, float):
        if pct_tolerance is None:
            return gold == got
        # Percent values; also accept a fraction (0.925 for 92.5).
        return abs(gold - got) <= pct_tolerance + 1e-9 or abs(gold - got * 100) <= (
            pct_tolerance + 1e-9
        )
    return isinstance(gold, str) and gold == got


def row_matches(
    gold_row: list[Any], gold_cols: list[str], got_row: list[Any], tolerance: float
) -> bool:
    """Every gold cell matches a distinct cell of got_row."""
    gold = [norm(v) for v in gold_row]
    got = [norm(v) for v in got_row]
    if len(got) < len(gold):
        return False
    tols = [tolerance if c.startswith("pct") else None for c in gold_cols]
    got = got[:16]  # keep the search small; real answer rows are short
    for perm in permutations(range(len(got)), len(gold)):
        if all(cell_matches(g, got[j], t) for g, j, t in zip(gold, perm, tols, strict=True)):
            return True
    return False


def pct_tolerance(question: dict[str, Any]) -> float:
    m = re.search(r"([\d.]+) percentage points", str(question.get("tolerance", "")))
    return float(m[1]) if m else 0.0


def required_rows(question: dict[str, Any], gold: dict[str, Any]) -> list[tuple[list, list]]:
    """(cells, column names) the table must contain, per the question's match rule."""
    cols, rows = gold["columns"], gold["rows"]
    mode = question["match"]
    if mode in ("rows", "rows_ordered"):
        return [(r, cols) for r in rows]
    if mode == "top_row":
        return [(rows[0], cols)]
    if mode == "top_by":
        out = []
        for c in question["match_columns"]:
            i = cols.index(c)
            top = max(rows, key=lambda r, i=i: r[i])
            out.append(([top[0], top[i]], [cols[0], c]))
        return out
    raise ValueError(f"{question['id']}: unknown match {mode!r}")


def numbers_match(question: dict[str, Any], gold: dict[str, Any], answer: dict[str, Any]) -> bool:
    """The table matches the gold rows as given, or transposed (years as columns, say)."""
    table = [r if isinstance(r, list) else [r] for r in answer.get("rows") or []]
    if _table_matches(question, gold, table):
        return True
    columns = [str(c) for c in answer.get("columns") or []]
    if columns and table and question["match"] != "rows_ordered":
        width = max(len(r) for r in table)
        transposed = [
            [_header_label(columns[j]) if j < len(columns) else ""]
            + [r[j] if j < len(r) else "" for r in table]
            for j in range(width)
        ]
        return _table_matches(question, gold, transposed)
    return False


def _header_label(header: str) -> str:
    """A transposed header names its row: "count_2023" or "2023 offenses" -> "2023"."""
    years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", header)
    return years[0] if len(years) == 1 else header


def _table_matches(question: dict[str, Any], gold: dict[str, Any], table: list[list[Any]]) -> bool:
    tol = pct_tolerance(question)
    if question["match"] == "value":
        cols = gold["columns"]
        col = (question.get("match_columns") or [cols[0]])[0]
        value = norm(gold["rows"][0][cols.index(col)])
        t = tol if col.startswith("pct") else None
        return any(cell_matches(value, norm(v), t) for r in table for v in r)
    found = -1
    for cells, cols in required_rows(question, gold):
        start = found + 1 if question["match"] == "rows_ordered" else 0
        hits = [i for i in range(start, len(table)) if row_matches(cells, cols, table[i], tol)]
        if not hits:
            hits = spread_rows(cells, cols, table, start, tol)
        if not hits:
            return False
        found = hits[0]
    return True


def spread_rows(
    cells: list[Any], cols: list[str], table: list[list[Any]], start: int, tol: float
) -> list[int]:
    """A gold row given in "long" shape: e.g. gold (Austin, 1951, 1701) answered as rows
    (2025, Austin, 1951) and (2026, Austin, 1701). Matches when the answer rows that carry the
    gold row's label hold all its cells between them; returns their indices, else []."""
    label = norm(cells[0])
    rows = [i for i in range(start, len(table)) if any(norm(v) == label for v in table[i])]
    if len(rows) < 2:
        return []
    merged = [v for i in rows for v in table[i] if norm(v) != label]
    if row_matches(cells[1:], cols[1:], merged, tol):
        return rows
    return []


# --- judge: claims, caveats, refusals ---------------------------------------------------------

JUDGE_SYSTEM = """\
You grade answers from a data question-answering system. You get the question, the system's
answer and a numbered list of requirements. For each requirement decide whether the answer
meets it. A requirement is met when the answer conveys it anywhere (summary, table or caveats),
in any wording; meaning matters, not exact words. Do not check numbers unless a requirement
asks for something numeric. Do not reward an answer for things the requirement doesn't ask.
Reply with JSON only: {"results": [{"id": 1, "met": true, "reason": "<one short sentence>"}]}
"""


def answer_text(answer: dict[str, Any], max_rows: int = 40) -> str:
    lines = [f"Status: {answer.get('status')}", f"Summary: {answer.get('summary', '')}"]
    if answer.get("columns"):
        lines.append("Table:")
        lines.append(" | ".join(str(c) for c in answer["columns"]))
        rows = answer.get("rows") or []
        lines += [" | ".join(str(v) for v in r) for r in rows[:max_rows]]
        if len(rows) > max_rows:
            lines.append(f"... ({len(rows) - max_rows} more rows)")
    caveats = answer.get("caveats") or []
    if caveats:
        lines.append("Caveats:")
        lines += [f"- {c}" for c in caveats]
    return "\n".join(lines)


def requirements(question: dict[str, Any]) -> list[tuple[str, str]]:
    """(kind, text) pairs for the judge: state, mention, refusal_reason, refusal_offer."""
    if question["answer"] == "refusal":
        reason, offer = split_expected(question["expected"])
        return [
            (
                "refusal_reason",
                "The answer does not present a figure for what was asked, and its reason "
                f"for declining agrees with this: {reason}",
            ),
            ("refusal_offer", f"The answer offers this alternative: {offer}"),
        ]
    reqs = [("state", s) for s in question.get("must_state", [])]
    reqs += [("mention", m) for m in question.get("must_mention", [])]
    return reqs


def split_expected(expected: str) -> tuple[str, str]:
    """A trap's expected response, "Decline: <reason>. Offer <alternative>.", in two parts.

    Kept apart so the judge doesn't fail a correct decline for a missing offer (it did on the
    first baseline run, e28)."""
    text = " ".join(expected.split())
    reason, sep, offer = text.partition(" Offer ")
    if not sep:
        raise ValueError(f"expected response has no 'Offer ...' part: {text!r}")
    reason = re.sub(r"^Decline[^:]*:\s*", "", reason)
    return reason, offer.rstrip(".")


def judge(client: Any, question: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    reqs = requirements(question)
    numbered = "\n".join(f"{i}. {text}" for i, (_, text) in enumerate(reqs, 1))
    prompt = (
        f"Question: {question['question']}\n\nAnswer:\n{answer_text(answer)}\n\n"
        f"Requirements:\n{numbered}"
    )
    messages = [{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": prompt}]
    last_error = ""
    for _ in range(2):
        reply = client.complete(messages, response_format={"type": "json_object"})
        try:
            results = json.loads(reply.get("content") or "")["results"]
            by_id = {int(r["id"]): r for r in results}
            items = [
                {
                    "kind": kind,
                    "requirement": text,
                    "met": bool(by_id[i]["met"]),
                    "reason": str(by_id[i].get("reason", "")),
                }
                for i, (kind, text) in enumerate(reqs, 1)
            ]
            return {"model": str(client.ref), "items": items}
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
    return {"model": str(client.ref), "items": [], "error": last_error}


def worth_judging(question: dict[str, Any], answer: dict[str, Any]) -> bool:
    """Skip judge calls that can't change the score (it already failed on status)."""
    if question["answer"] == "refusal":
        return answer.get("status") == "declined"
    return answer.get("status") == "answered"


def judge_key(question: dict[str, Any], answer: dict[str, Any]) -> str:
    blob = json.dumps([requirements(question), answer_text(answer)], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


# --- scoring -----------------------------------------------------------------------------------


def score_question(
    question: dict[str, Any],
    trace: dict[str, Any],
    answers: dict[str, Any],
    verdict: dict[str, Any] | None,
) -> dict[str, Any]:
    answer = trace.get("answer") or {}
    status = answer.get("status", "error")
    items = (verdict or {}).get("items", [])
    met = defaultdict(list)
    for item in items:
        met[item["kind"]].append(item["met"])
    judged = verdict is not None and not verdict.get("error")

    def all_met(kind: str) -> bool | None:
        if not requirements_of_kind(question, kind):
            return True
        return all(met[kind]) if judged else None

    row: dict[str, Any] = {
        "id": question["id"],
        "tier": question["tier"],
        "status": status,
        "error": trace.get("error"),
    }
    if question["answer"] == "refusal":
        declined = status == "declined"
        row["numbers"] = None
        # Not declining is wrong whatever the judge says; a decline needs the right reason.
        row["refusal"] = all_met("refusal_reason") if declined else False
        row["offered_alternative"] = all_met("refusal_offer") if declined else False
        row["answer_ok"] = row["refusal"]
        row["definitions_ok"] = True  # traps have no must_mention; the reason is the test
    else:
        golds = [question["gold"], *question.get("alternatives", [])]
        numbers = status == "answered" and any(
            numbers_match(question, answers[g], answer) for g in golds
        )
        states = all_met("state")
        row["numbers"] = numbers
        row["states"] = states
        if not numbers:
            row["answer_ok"] = False
        else:
            row["answer_ok"] = states  # None while unjudged
        row["definitions_ok"] = all_met("mention") if status == "answered" else False
    a, d = row["answer_ok"], row["definitions_ok"]
    # Wrong on either count is wrong, even if the other is still unjudged.
    row["correct"] = False if False in (a, d) else (None if None in (a, d) else True)
    row["judge"] = items
    row["calls"] = trace.get("calls", 0)
    row["total_tokens"] = trace.get("total_tokens", 0)
    row["seconds"] = trace.get("seconds", 0)
    return row


def requirements_of_kind(question: dict[str, Any], kind: str) -> list[tuple[str, str]]:
    return [r for r in requirements(question) if r[0] == kind]


def _pct(rows: list[dict[str, Any]], key: str) -> str:
    vals = [r[key] for r in rows if r.get(key) is not None]
    if not rows:
        return ""
    ok = sum(bool(v) for v in vals)
    unknown = len(rows) - len(vals)
    return f"{ok}/{len(rows)}" + (f" ({unknown} unjudged)" if unknown else "")


def summary_markdown(run: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    lines = [
        f"**{run['system']}** · {run['model']} · {run['split']} split · eval snapshot · "
        f"run {run['run_at']} · commit {run.get('git_commit', '?')}",
        "",
        "| Tier | Questions | Answer correct | Definitions correct | Both | Model calls (median) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    groups = [(t, [r for r in rows if r["tier"] == t]) for t in TIER_ORDER]
    for tier, rs in [*groups, ("all", rows)]:
        if not rs:
            continue
        calls = sorted(r["calls"] for r in rs)
        lines.append(
            f"| {tier} | {len(rs)} | {_pct(rs, 'answer_ok')} | {_pct(rs, 'definitions_ok')} "
            f"| {_pct(rs, 'correct')} | {calls[len(calls) // 2]} |"
        )
    lines += ["", "| Question | Tier | Status | Numbers | Claims | Caveats | Calls | Notes |"]
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    mark = {True: "✓", False: "✗", None: "?"}
    for r in rows:
        failed = [i["requirement"][:70] for i in r["judge"] if not i["met"]]
        notes = "; ".join(failed)
        if r.get("error"):
            notes = (notes + "; " if notes else "") + str(r["error"])[:80]
        if r["numbers"] is None:
            numbers = "trap"
            claims = mark[r["refusal"]]
        else:
            numbers = mark[r["numbers"]]
            claims = mark[r.get("states")]
        lines.append(
            f"| {r['id']} | {r['tier']} | {r['status']} | {numbers} | {claims} "
            f"| {mark[r['definitions_ok']]} | {r['calls']} | {notes.replace('|', '/')} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", type=Path)
    parser.add_argument("--no-judge", action="store_true", help="numbers only")
    parser.add_argument("--judge-model", default=JUDGE_MODEL)
    args = parser.parse_args()

    run = json.loads(args.results.read_text())
    questions = {q["id"]: q for q in yaml.safe_load(QUESTIONS.read_text())}
    answers = json.loads(ANSWERS.read_text())["answers"]
    scores_path = args.results.with_suffix(".scores.json")
    cache: dict[str, Any] = {}
    if scores_path.exists():
        cache = json.loads(scores_path.read_text()).get("judge_cache", {})

    client = None
    if not args.no_judge:
        config.load_dotenv()
        client = ChatClient(ModelRef.parse(args.judge_model))

    rows = []
    for result in run["questions"]:
        q = questions[result["id"]]
        answer = result["trace"].get("answer") or {}
        verdict = None
        if requirements(q):
            key = judge_key(q, answer)
            cached = cache.get(q["id"])
            if cached and cached["key"] == key and not cached["verdict"].get("error"):
                verdict = cached["verdict"]
            elif client is not None and worth_judging(q, answer):
                print(f"  judging {q['id']} ...", file=sys.stderr)
                try:
                    verdict = judge(client, q, answer)
                except Exception as exc:  # quota or HTTP: leave this question unjudged
                    verdict = {"items": [], "error": f"{type(exc).__name__}: {exc}"[:300]}
                cache[q["id"]] = {"key": key, "verdict": verdict}
        rows.append(score_question(q, result["trace"], answers, verdict))
    if client is not None:
        client.close()

    md = summary_markdown(run, rows)
    scores_path.write_text(
        json.dumps({"summary": md, "scores": rows, "judge_cache": cache}, indent=2, default=str)
    )
    print(md)
    print(f"\nwrote {scores_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
