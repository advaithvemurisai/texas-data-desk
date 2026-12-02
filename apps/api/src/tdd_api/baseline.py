"""The single-agent baseline (PLAN, ablation 1).

One agent with the same information and call budget the multi-agent system gets: definitions,
table schemas and date coverage in the prompt; each city's quirks notes and full category
catalog through one tool call; SQL through another. It answers with a table, a short summary
and caveats, or declines.

The workers will hold one city's catalog in their prompt. A single agent holding all four
(~19k tokens) on every call would push Flash-Lite past 250k tokens a minute, so here a city's
catalog arrives with its notes, once per question.
"""

import csv
import io
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tdd_api.catalog import CITIES, city_catalog, coverage_text
from tdd_api.llm import ChatClient
from tdd_api.warehouse import Warehouse

DEFAULT_MODEL = "gemini:gemini-3.5-flash-lite"
MAX_CALLS = 10  # PLAN: about 8-10 model calls per question

SYSTEM = """\
You are a data desk that answers questions about open data from four Texas cities (Houston,
San Antonio, Dallas, Austin) by writing DuckDB SQL against the staging tables below. Answers
are aggregates only: never describe individuals or specific addresses.

How to work:
1. Call read_notes for every city the question involves, all in your first turn (parallel
   calls). Each returns that city's data traps and the exact category values with counts.
   Use category values exactly as listed there.
2. Query with run_sql. Batch independent queries in one turn. You have at most {max_calls}
   model turns in total, including the final one.
3. Finish with final_answer, exactly once. Never answer in plain text.

Rules:
- Follow the definitions below exactly: crime is counted in NIBRS offenses using each city's
  counting rule, crime is dated by occurrence date (San Antonio: report date), 311 by
  creation date, and cross-city crime comparisons use only the comparable-offense list.
- Put every number your answer relies on in table_csv (CSV text with a header row), as
  plain digits (no thousands separators, no % sign). Percentages are percent values (12.5
  means 12.5%), rounded to one decimal. One row per item (year, city, district, ...), with
  the label in the first column and one column per measure. For a comparison, include the
  change (and % change) columns.
- Caveats: state every caveat the definitions or notes require for this question (how a city
  dates crime, known undercounts, data breaks, what a category stands in for, date windows).
- Decline (status "declined") when the data cannot answer the question as asked: data that
  does not exist or is outside the coverage below, San Antonio 311 trends or multi-year
  comparisons (it only holds the last 12 months), Houston 311, cities other than the four,
  comparisons broken by a known data change, predictions, "why" questions, individuals or
  addresses. When declining, say why in the summary and offer the closest question the data
  can answer.
- "Last 12 months" means the latest 12 full months of the data window the notes give.

Definitions (data/definitions.md):
{definitions}

Tables (DuckDB):
{schema}

Date coverage of the analysis date column, per table:
{coverage}
"""

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_notes",
            "description": "One city's data-quirks notes, datasets and full category catalog "
            "(every category value with row count and years present).",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "enum": list(CITIES)}},
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_sql",
            "description": "Run one read-only DuckDB SELECT; returns up to 100 rows.",
            "parameters": {
                "type": "object",
                "properties": {"sql": {"type": "string"}},
                "required": ["sql"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "final_answer",
            "description": "Submit the answer. Call once, at the end.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["answered", "declined"]},
                    "summary": {
                        "type": "string",
                        "description": "One to three sentences answering the question in "
                        "plain English, or saying why it can't be answered and what can.",
                    },
                    "table_csv": {
                        "type": "string",
                        "description": "The answer table as CSV text: a header row, then one "
                        "row per item (year, city, district, ...), a label column first. "
                        "Numbers as plain digits. Empty string when declined.",
                    },
                    "caveats": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Caveats the reader must know.",
                    },
                    "sql": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The SQL behind the table.",
                    },
                },
                "required": ["status", "summary", "table_csv", "caveats"],
            },
        },
    },
]


@dataclass
class Answer:
    status: str = "error"  # answered | declined | error
    summary: str = ""
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


@dataclass
class Trace:
    answer: Answer = field(default_factory=Answer)
    model: str = ""
    calls: int = 0  # model calls
    sql_calls: int = 0
    sql_errors: int = 0
    tool_errors: int = 0  # unparseable arguments, unknown tools
    plain_text_turns: int = 0  # replies with no tool call (protocol slips)
    budget_exhausted: bool = False
    seconds: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    rate_limited: int = 0
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def parse_table(text: str) -> tuple[list[str], list[list[str]]]:
    """CSV text (or a markdown/pipe table, which models sometimes send) -> columns, rows."""
    text = re.sub(r"^```\w*\s*|\s*```$", "", text.strip())
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], []
    if "|" in lines[0]:
        parsed = [
            [c.strip() for c in ln.strip().strip("|").split("|")]
            for ln in lines
            if not re.fullmatch(r"[\s|:-]+", ln)
        ]
    else:
        parsed = [[c.strip() for c in row] for row in csv.reader(io.StringIO("\n".join(lines)))]
    return parsed[0], parsed[1:]


def parse_answer(args: dict[str, Any]) -> Answer:
    status = args.get("status")
    columns, rows = parse_table(str(args.get("table_csv") or ""))
    return Answer(
        status=status if status in ("answered", "declined") else "error",
        summary=str(args.get("summary") or ""),
        columns=columns,
        rows=[list(r) for r in rows],
        caveats=[str(c) for c in _as_list(args.get("caveats"))],
        sql=[str(s) for s in _as_list(args.get("sql"))],
    )


class BaselineAgent:
    def __init__(
        self, client: ChatClient, warehouse: Warehouse, root: Path, max_calls: int = MAX_CALLS
    ) -> None:
        self.client = client
        self.warehouse = warehouse
        self.root = root
        self.max_calls = max_calls
        self.system = SYSTEM.format(
            max_calls=max_calls,
            definitions=(root / "data" / "definitions.md").read_text(),
            schema=warehouse.schema_text(),
            coverage=coverage_text(warehouse),
        )
        self._notes_cache: dict[str, str] = {}

    def notes(self, city: str) -> str:
        if city not in CITIES:
            raise ValueError(f"unknown city {city!r}; use one of {', '.join(CITIES)}")
        if city not in self._notes_cache:
            quirks = (self.root / "data" / "quirks" / f"{city}.md").read_text()
            catalog = city_catalog(self.warehouse, self.root, city)
            self._notes_cache[city] = f"{quirks}\n\n{catalog}"
        return self._notes_cache[city]

    def _tool(self, name: str, args: dict[str, Any], trace: Trace) -> str:
        if name == "read_notes":
            return self.notes(str(args.get("city")))
        if name == "run_sql":
            trace.sql_calls += 1
            try:
                return self.warehouse.query(str(args["sql"])).as_text()
            except Exception as exc:  # SQL errors go back to the model
                trace.sql_errors += 1
                return f"SQL error: {type(exc).__name__}: {exc}"
        raise ValueError(f"unknown tool {name!r}")

    def ask(self, question: str) -> Trace:
        trace = Trace(model=str(self.client.ref))
        usage_before = dict(vars(self.client.usage))
        start = time.monotonic()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system},
            {"role": "user", "content": question},
        ]
        done = False
        try:
            while not done:
                if trace.calls >= self.max_calls:
                    trace.budget_exhausted = True
                    trace.error = f"call budget of {self.max_calls} used without final_answer"
                    break
                if trace.calls == self.max_calls - 1:
                    messages.append(
                        {
                            "role": "user",
                            "content": "This is your last turn: call final_answer now.",
                        }
                    )
                trace.calls += 1
                message = self.client.complete(messages, TOOLS)
                # Echo the message back unchanged: Gemini needs its thought signatures.
                messages.append(message)
                calls = message.get("tool_calls") or []
                if not calls:
                    trace.plain_text_turns += 1
                    messages.append(
                        {"role": "user", "content": "Use the tools; finish with final_answer."}
                    )
                    continue
                for call in calls:
                    fn = call.get("function", {})
                    name = fn.get("name", "")
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                        if name == "final_answer":
                            trace.answer = parse_answer(args)
                            done = True
                            result = "ok"
                        else:
                            result = self._tool(name, args, trace)
                    except (json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
                        trace.tool_errors += 1
                        result = f"tool error: {exc}"
                    trace.events.append({"tool": name, "args": fn.get("arguments")})
                    messages.append(
                        {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                    )
                    if done:
                        break
        except Exception as exc:  # quota, HTTP or provider errors end this question only
            trace.error = f"{type(exc).__name__}: {exc}"[:500]
        trace.seconds = round(time.monotonic() - start, 1)
        usage = vars(self.client.usage)
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "rate_limited"):
            setattr(trace, key, usage[key] - usage_before[key])
        return trace
