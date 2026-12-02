"""Orchestrator + parallel city workers + composer (PLAN, ablation 2: no verifier yet).

1. The orchestrator reads the question with the definitions, the date coverage and all four
   cities' quirks notes, and either declines (with the reason and what it can answer instead)
   or writes the metric contract: how the question is interpreted, the caveats the answer must
   carry, and one task per (city, dataset) with exact dates, grouping and output columns.
2. One worker per task, in parallel. A worker sees only its own city's quirks notes and the
   catalog of its one table, writes one SQL query, and gets one repair if the query fails or
   returns nothing (PLAN: 1-2 calls per worker).
3. The composer turns the worker tables into the answer. It can run SQL over those tables (in
   an in-memory database, loaded by code), so joins, rankings and % changes are computed, not
   done in a model's head.

Orchestration is plain asyncio (CLAUDE.md: no agent framework); the HTTP client is synchronous,
so each worker runs in a thread with its own client, and the shared pacer keeps the model's
rate limits.
"""

import asyncio
import datetime as dt
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from tdd_api.baseline import TOOLS as BASELINE_TOOLS
from tdd_api.baseline import Answer, parse_answer
from tdd_api.catalog import (
    CITIES,
    TABLES,
    TableSpec,
    coverage_dates,
    coverage_text,
    table_section,
)
from tdd_api.catalog import _registry as registry_entries
from tdd_api.llm import ChatClient, Usage
from tdd_api.warehouse import QueryResult, Warehouse, check_select_only

FINAL_ANSWER_TOOL = next(t for t in BASELINE_TOOLS if t["function"]["name"] == "final_answer")
SPECS = {s.table: s for s in TABLES}
WORKER_ROWS = 1_000  # rows a worker result may hold; the composer sees the first 60

ORCHESTRATOR_SYSTEM = """\
You are the orchestrator of a data desk that answers questions about open data from four Texas
cities (Houston, San Antonio, Dallas, Austin). You do not query data. You decide whether the
question can be answered and, if so, write a precise metric contract that city workers follow.
Each worker handles one (city, table) pair and writes one SQL query; a composer then combines
the worker tables into the answer.

Decline (submit_contract with status "decline") when the data cannot answer the question as
asked: the data does not exist or falls outside the coverage below, San Antonio 311 trends or
multi-year comparisons (it only holds a rolling last 12 months), Houston 311, cities other than
the four, comparisons broken by a known data change in the notes, no category that measures what
is asked, predictions, "why" questions, individuals or addresses. Give the reason and offer the
closest question the data can answer.

Otherwise write the contract (status "plan"):
- interpretation: one sentence saying exactly what will be counted, where and when.
- One task per (city, table) needed. Use the definitions below for categories and counting
  units, and the notes for traps. Give explicit start and end dates (end exclusive).
  "Last 12 months" means the latest 12 full months of data; use the same window for every city
  in the question.
- For each task say what to group by and which output columns to return, so the composer can
  combine the tables: same grouping and column names across workers for a comparison (one
  worker per city returns its own rows, e.g. city, count per period, and the % change), a shared
  key (council district, ZIP code, month, day of week) when two datasets are joined, with its
  exact format (e.g. district as an integer, month as YYYY-MM, full English day names) so the
  workers' keys match. No grouping means the worker returns a single row. Workers run in
  parallel and never see each other's results: when one part depends on another ("that
  district", "the top month"), have every worker return all groups and let the composer pick.
- combine: how the composer should turn the worker tables into the answer (join, rank, top N,
  compare, compute a change). Say if the answer is a single number.
- caveats: every caveat the definitions or notes require for this question (how a city dates
  crime, known undercounts, data breaks or year-over-year swings above 40%, what a category
  stands in for, the date window, correlation is not cause for cross-dataset comparisons).

Definitions (data/definitions.md):
{definitions}

Tables (one per city and dataset):
{tables}

Columns (DuckDB):
{schemas}

Date coverage of the analysis date column, per table:
{coverage}

Quirks notes, all four cities:
{notes}
"""

CONTRACT_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_contract",
        "description": "Submit the metric contract, or decline.",
        "parameters": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["plan", "decline"]},
                "interpretation": {"type": "string"},
                "decline_reason": {"type": "string", "description": "When declining."},
                "offer": {
                    "type": "string",
                    "description": "When declining: the closest question the data can answer.",
                },
                "tasks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "city": {"type": "string", "enum": list(CITIES)},
                            "table": {"type": "string", "enum": [s.table for s in TABLES]},
                            "measure": {
                                "type": "string",
                                "description": "What to count, with the categories and "
                                "counting unit per the definitions.",
                            },
                            "start": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
                            "end": {"type": "string", "description": "YYYY-MM-DD, exclusive"},
                            "group_by": {"type": "array", "items": {"type": "string"}},
                            "output_columns": {"type": "array", "items": {"type": "string"}},
                            "notes": {"type": "string", "description": "Anything else."},
                        },
                        "required": ["city", "table", "measure", "start", "end"],
                    },
                },
                "combine": {"type": "string"},
                "caveats": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["status", "interpretation"],
        },
    },
}

WORKER_SYSTEM = """\
You are the {city} worker of a data desk. You write one DuckDB SQL query against {table} that
does exactly what your task says, following the definitions and your city's notes. Answers are
aggregates only.

Submit the query with submit_query; code runs it and the result goes to the composer. Return
the output columns your task names, exactly one row per group in your task's group_by (a single
row when it has none), with keys in the format the task gives. Count with your city's counting rule
(crime: NIBRS offenses). Use category values exactly as the catalog lists them. Add caveats
from the notes that apply to your result.

Definitions (data/definitions.md):
{definitions}

Table (DuckDB): {schema}

{city} notes:
{notes}

Catalog for {table}:
{catalog}
"""

WORKER_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_query",
        "description": "Submit your one SQL query and the caveats for its result.",
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {"type": "string"},
                "caveats": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["sql"],
        },
    },
}

COMPOSER_SYSTEM = """\
You are the composer of a data desk. City workers have queried the data following a metric
contract; their results are DuckDB tables t1, t2, ... described below. Turn them into the answer
to the user's question.

- Use run_sql (DuckDB, over t1, t2, ... only) to join, rank, total or compute changes; don't do
  arithmetic yourself. Percent changes: round(100.0 * (new - old) / old, 1).
- Finish with final_answer, exactly once. Put every number the answer relies on in table_csv
  (CSV with a header row; plain digits, no thousands separators, no % sign), one row per item,
  label first. For a comparison include the change and % change columns.
- caveats: include every caveat in the contract and every worker caveat that applies.
- If a worker failed, say which part is missing; decline only if nothing useful is left.
You have at most {max_calls} turns.
"""

COMPOSER_SQL_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "run_sql",
        "description": "Run one read-only DuckDB SELECT over the worker tables t1, t2, ...",
        "parameters": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
        },
    },
}


class ContractError(ValueError):
    """The orchestrator gave no usable contract after its repair turn (an agent failure)."""


class QuotaStop(Exception):
    """A worker hit a used-up quota; the message is the worker's QuotaExhaustedError text."""


# --- records -------------------------------------------------------------------------------


@dataclass
class AgentRun:
    """One agent's share of a question: calls, tokens and time (PLAN: logged from day 1)."""

    agent: str
    calls: int = 0
    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    rate_limited: int = 0
    seconds: float = 0.0
    error: str | None = None

    def charge(self, before: dict[str, Any], usage: Usage) -> None:
        now = vars(usage)
        self.calls += now["requests"] - before["requests"]
        for key in ("total_tokens", "prompt_tokens", "completion_tokens", "rate_limited"):
            setattr(self, key, getattr(self, key) + now[key] - before[key])


@dataclass
class WorkerResult:
    task: dict[str, Any]
    sql: str = ""
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    error: str | None = None
    run: AgentRun = field(default_factory=lambda: AgentRun("worker"))


@dataclass
class MultiTrace:
    answer: Answer = field(default_factory=Answer)
    model: str = ""
    system: str = "multi_agent"
    contract: dict[str, Any] | None = None
    workers: list[WorkerResult] = field(default_factory=list)
    agents: list[AgentRun] = field(default_factory=list)
    calls: int = 0
    sql_calls: int = 0
    sql_errors: int = 0
    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    rate_limited: int = 0
    seconds: float = 0.0
    budget_exhausted: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def total_up(self) -> None:
        runs = [*self.agents, *(w.run for w in self.workers)]
        self.calls = sum(r.calls for r in runs)
        for key in ("total_tokens", "prompt_tokens", "completion_tokens", "rate_limited"):
            setattr(self, key, sum(getattr(r, key) for r in runs))


def _json_args(call: dict[str, Any]) -> dict[str, Any]:
    args = json.loads(call.get("function", {}).get("arguments") or "{}")
    if not isinstance(args, dict):
        raise ValueError("tool arguments must be a JSON object")
    return args


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dt.date | dt.datetime | dt.time):
        return value.isoformat()
    return value


# --- composer's in-memory tables -------------------------------------------------------------


class ResultTables:
    """Worker results as DuckDB tables t1, t2, ... for the composer; SELECT only, no files."""

    def __init__(self, results: list[WorkerResult]) -> None:
        self._con = duckdb.connect(":memory:")
        for i, r in enumerate(results, 1):
            if r.error or not r.columns:
                continue
            types = [self._type([row[j] for row in r.rows]) for j in range(len(r.columns))]
            cols = ", ".join(
                f'"{c.replace(chr(34), "")}" {t}' for c, t in zip(r.columns, types, strict=True)
            )
            self._con.execute(f"create table t{i} ({cols})")
            if r.rows:
                marks = ", ".join("?" for _ in r.columns)
                self._con.executemany(f"insert into t{i} values ({marks})", r.rows)
        self._con.execute("set enable_external_access = false")
        self._con.execute("set lock_configuration = true")

    @staticmethod
    def _type(values: list[Any]) -> str:
        present = [v for v in values if v is not None]
        if present and all(isinstance(v, int) and not isinstance(v, bool) for v in present):
            return "BIGINT"
        if present and all(isinstance(v, int | float) for v in present):
            return "DOUBLE"
        return "VARCHAR"

    def query(self, sql: str, max_rows: int = 200) -> QueryResult:
        check_select_only(sql)
        cur = self._con.cursor()
        try:
            cur.execute(sql)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(max_rows + 1)
        finally:
            cur.close()
        return QueryResult(columns, rows[:max_rows], len(rows) > max_rows)

    def close(self) -> None:
        self._con.close()


# --- the system --------------------------------------------------------------------------------


class MultiAgentSystem:
    def __init__(
        self,
        client_factory: Callable[[], ChatClient],
        warehouse: Warehouse,
        root: Path,
        model: str = "",
        composer_calls: int = 4,
    ) -> None:
        """Budget: orchestrator 1-2 calls, each worker 1-2, composer up to composer_calls."""
        self.client_factory = client_factory
        self.warehouse = warehouse
        self.root = root
        self.model = model
        self.composer_calls = composer_calls
        self.definitions = (root / "data" / "definitions.md").read_text()
        self.registry = registry_entries(root)
        self.notes = {c: (root / "data" / "quirks" / f"{c}.md").read_text() for c in CITIES}
        self._schemas = self._table_schemas()
        tables = "\n".join(
            f"- {s.table} (city {s.city}; date column `{s.date_column}`): "
            f"{self.registry.get(s.dataset_id, {}).get('title', '')}; "
            f"grain: {self.registry.get(s.dataset_id, {}).get('grain', '')}"
            for s in TABLES
        )
        self.orchestrator_prompt = ORCHESTRATOR_SYSTEM.format(
            definitions=self.definitions,
            tables=tables,
            schemas="\n".join(f"- {v}" for _, v in sorted(self._schemas.items())),
            coverage=coverage_text(warehouse),
            notes="\n\n".join(self.notes[c] for c in CITIES),
        )
        self._catalogs: dict[str, str] = {}
        self.coverage = coverage_dates(warehouse)

    def _table_schemas(self) -> dict[str, str]:
        rows = self.warehouse.query(
            "select table_name, string_agg(column_name || ' ' || data_type, ', '"
            " order by ordinal_position) from information_schema.columns"
            " where table_name like 'stg_%' group by 1"
        ).rows
        return {t: f"{t}({cols})" for t, cols in rows}

    def catalog(self, spec: TableSpec) -> str:
        if spec.table not in self._catalogs:
            entry = self.registry.get(spec.dataset_id)
            self._catalogs[spec.table] = table_section(self.warehouse, spec, entry)
        return self._catalogs[spec.table]

    # orchestrator

    def orchestrate(self, question: str, run: AgentRun) -> dict[str, Any]:
        client = self.client_factory()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.orchestrator_prompt},
            {"role": "user", "content": question},
        ]
        problem = "Call submit_contract."
        try:
            for _attempt in range(2):  # one repair if the contract is unusable
                before = dict(vars(client.usage))
                message = client.complete(messages, [CONTRACT_TOOL])
                run.charge(before, client.usage)
                messages.append(message)
                calls = message.get("tool_calls") or []
                problem = "Call submit_contract."
                if calls:
                    try:
                        contract = _json_args(calls[0])
                        problem = self._contract_problem(contract)
                        if not problem:
                            return contract
                    except (json.JSONDecodeError, ValueError) as exc:
                        problem = f"Could not read the arguments: {exc}"
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": calls[0].get("id", ""),
                            "content": f"Contract rejected: {problem} Submit a corrected one.",
                        }
                    )
                else:
                    messages.append({"role": "user", "content": problem})
            raise ContractError(f"no usable contract: {problem}")
        finally:
            client.close()

    def _contract_problem(self, contract: dict[str, Any]) -> str:
        if contract.get("status") == "decline":
            return "" if contract.get("decline_reason") else "A decline needs decline_reason."
        if contract.get("status") != "plan":
            return "status must be plan or decline."
        tasks = contract.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            return "A plan needs at least one task."
        for t in tasks:
            spec = SPECS.get(str(t.get("table")))
            if spec is None:
                return f"Unknown table {t.get('table')!r}."
            if t.get("city") != spec.city:
                return f"{spec.table} belongs to {spec.city}, not {t.get('city')!r}."
            try:
                start = dt.date.fromisoformat(str(t.get("start")))
                end = dt.date.fromisoformat(str(t.get("end")))
            except ValueError:
                return f"Task for {spec.table}: start and end must be YYYY-MM-DD."
            if end <= start:
                return f"Task for {spec.table}: end ({end}) must be after start ({start})."
            if problem := self._coverage_problem(spec, start, end):
                return problem
        if len(tasks) > 8:
            return "At most 8 tasks."
        return ""

    def _coverage_problem(self, spec: TableSpec, start: dt.date, end: dt.date) -> str:
        """Dates outside the data, checked against coverage computed from the warehouse."""
        if spec.table not in self.coverage:
            return ""
        first, last = self.coverage[spec.table]
        if start > last or end <= first:
            return (
                f"{spec.table} has data from {first} to {last}; the task's window {start} to "
                f"{end} has none. Decline, or use dates the data covers."
            )
        if end == last:
            return (
                f"end is exclusive and {spec.table}'s data ends on {last}, so this window drops "
                f"the last day. Use end {last + dt.timedelta(days=1)} to include it."
            )
        return ""

    # workers

    def work(self, question: str, contract: dict[str, Any], task: dict[str, Any]) -> WorkerResult:
        spec = SPECS[task["table"]]
        result = WorkerResult(task=task, run=AgentRun(f"worker:{spec.table}"))
        started = time.monotonic()
        client = self.client_factory()
        system = WORKER_SYSTEM.format(
            city=spec.city,
            table=spec.table,
            definitions=self.definitions,
            schema=self._schemas.get(spec.table, spec.table),
            notes=self.notes[spec.city],
            catalog=self.catalog(spec),
        )
        brief = {
            "question": question,
            "interpretation": contract.get("interpretation", ""),
            "your_task": task,
            "contract_caveats": contract.get("caveats", []),
        }
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(brief, indent=1)},
        ]
        try:
            for _attempt in range(2):  # PLAN: one repair
                before = dict(vars(client.usage))
                message = client.complete(messages, [WORKER_TOOL])
                result.run.charge(before, client.usage)
                messages.append(message)
                calls = message.get("tool_calls") or []
                if not calls:
                    messages.append({"role": "user", "content": "Call submit_query."})
                    result.error = "no query submitted"
                    continue
                feedback = self._run_worker_query(calls[0], result)
                if feedback is None:
                    result.error = None
                    break
                result.error = feedback
                messages.append(
                    {"role": "tool", "tool_call_id": calls[0].get("id", ""), "content": feedback}
                )
        except Exception as exc:  # quota, HTTP: this worker fails, the others go on
            result.error = f"{type(exc).__name__}: {exc}"[:500]
        finally:
            client.close()
        result.run.seconds = round(time.monotonic() - started, 1)
        result.run.error = result.error
        return result

    def _run_worker_query(self, call: dict[str, Any], result: WorkerResult) -> str | None:
        """Run the submitted query; None if it worked, else feedback for the repair turn."""
        try:
            args = _json_args(call)
            result.sql = str(args["sql"])
            result.caveats = [str(c) for c in args.get("caveats") or []]
            out = self.warehouse.query(result.sql, max_rows=WORKER_ROWS)
        except Exception as exc:
            return f"Query failed: {type(exc).__name__}: {exc}. Fix it and submit again."
        if not out.rows:
            return (
                "The query returned no rows. Check the category values against the catalog "
                "and the dates, then submit again."
            )
        result.columns = out.columns
        result.rows = [[_plain(v) for v in row] for row in out.rows]
        return None

    async def run_workers(self, question: str, contract: dict[str, Any]) -> list[WorkerResult]:
        jobs = [
            asyncio.to_thread(self.work, question, contract, task) for task in contract["tasks"]
        ]
        return list(await asyncio.gather(*jobs))

    # composer

    def compose(
        self,
        question: str,
        contract: dict[str, Any],
        results: list[WorkerResult],
        run: AgentRun,
        trace: MultiTrace,
    ) -> Answer:
        tables = ResultTables(results)
        client = self.client_factory()
        described = []
        for i, r in enumerate(results, 1):
            head = f"t{i}: {r.task['city']} · {r.task['table']} · {r.task.get('measure', '')}"
            if r.error:
                described.append(f"{head}\n  WORKER FAILED: {r.error}")
                continue
            shown = QueryResult(r.columns, [tuple(x) for x in r.rows[:60]], len(r.rows) > 60)
            caveats = "".join(f"\n  caveat: {c}" for c in r.caveats)
            described.append(f"{head} ({len(r.rows)} rows){caveats}\n{shown.as_text()}")
        brief = (
            f"Question: {question}\n\nContract:\n{json.dumps(contract, indent=1)}\n\n"
            "Worker tables:\n\n" + "\n\n".join(described)
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": COMPOSER_SYSTEM.format(max_calls=self.composer_calls)},
            {"role": "user", "content": brief},
        ]
        try:
            for turn in range(self.composer_calls):
                if turn == self.composer_calls - 1:
                    messages.append(
                        {"role": "user", "content": "Last turn: call final_answer now."}
                    )
                before = dict(vars(client.usage))
                last = turn == self.composer_calls - 1
                tools = [FINAL_ANSWER_TOOL] if last else [COMPOSER_SQL_TOOL, FINAL_ANSWER_TOOL]
                message = client.complete(messages, tools)
                run.charge(before, client.usage)
                messages.append(message)
                calls = message.get("tool_calls") or []
                if not calls:
                    messages.append({"role": "user", "content": "Use the tools."})
                    continue
                for call in calls:
                    name = call.get("function", {}).get("name")
                    try:
                        args = _json_args(call)
                        if name == "final_answer":
                            return self._with_table(parse_answer(args), results)
                        if name != "run_sql":
                            raise ValueError(f"unknown tool {name!r}")
                        trace.sql_calls += 1
                        content = tables.query(str(args["sql"])).as_text()
                    except Exception as exc:
                        trace.sql_errors += 1
                        content = f"error: {type(exc).__name__}: {exc}"
                    messages.append(
                        {"role": "tool", "tool_call_id": call.get("id", ""), "content": content}
                    )
            trace.budget_exhausted = True
            raise ValueError(f"composer used {self.composer_calls} turns without final_answer")
        finally:
            client.close()
            tables.close()

    @staticmethod
    def _with_table(answer: Answer, results: list[WorkerResult]) -> Answer:
        """An answered single-worker question whose table came back empty (the number only in
        the summary) gets the worker's table, which is where the number was computed."""
        usable = [r for r in results if not r.error and r.rows]
        if answer.status == "answered" and not answer.rows and len(usable) == 1:
            answer.columns = list(usable[0].columns)
            answer.rows = [list(row) for row in usable[0].rows]
        return answer

    # whole question

    def ask(self, question: str) -> MultiTrace:
        trace = MultiTrace(model=self.model)
        started = time.monotonic()
        orchestrator = AgentRun("orchestrator")
        trace.agents.append(orchestrator)
        try:
            t0 = time.monotonic()
            contract = self.orchestrate(question, orchestrator)
            orchestrator.seconds = round(time.monotonic() - t0, 1)
            trace.contract = contract
            if contract["status"] == "decline":
                offer = contract.get("offer") or ""
                trace.answer = Answer(
                    status="declined",
                    summary=" ".join(
                        x
                        for x in (contract.get("decline_reason", ""), offer and f"Instead: {offer}")
                        if x
                    ),
                    caveats=[str(c) for c in contract.get("caveats") or []],
                )
            else:
                trace.workers = asyncio.run(self.run_workers(question, contract))
                for w in trace.workers:  # a used-up quota stops the question, to be rerun
                    if (w.error or "").startswith("QuotaExhaustedError"):
                        raise QuotaStop(w.error or "")
                composer = AgentRun("composer")
                trace.agents.append(composer)
                t0 = time.monotonic()
                try:
                    trace.answer = self.compose(question, contract, trace.workers, composer, trace)
                finally:
                    composer.seconds = round(time.monotonic() - t0, 1)
        except QuotaStop as exc:
            trace.error = str(exc)[:500]
        except Exception as exc:  # quota, HTTP, unusable contract: this question fails
            trace.error = f"{type(exc).__name__}: {exc}"[:500]
        trace.total_up()
        trace.sql_calls += sum(1 for w in trace.workers if w.sql)
        trace.sql_errors += sum(1 for w in trace.workers if w.error)
        trace.seconds = round(time.monotonic() - started, 1)
        return trace
