"""The orchestrator -> workers -> composer flow, with a scripted model."""

import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

import duckdb
import pytest
from tdd_api import multi_agent
from tdd_api.llm import QuotaExhaustedError, Usage
from tdd_api.multi_agent import MultiAgentSystem, ResultTables, WorkerResult
from tdd_api.warehouse import Warehouse

ROOT = Path(__file__).resolve().parents[3]


def call(name: str, args: dict[str, Any], i: str = "c") -> dict[str, Any]:
    return {
        "role": "assistant",
        "tool_calls": [{"id": i, "function": {"name": name, "arguments": json.dumps(args)}}],
    }


class Script:
    """Replies per agent (picked from the system prompt), in order; thread-safe."""

    def __init__(self, **replies: list[Any]) -> None:
        self.replies = {k: list(v) for k, v in replies.items()}
        self.seen: dict[str, list[list[dict[str, Any]]]] = {k: [] for k in replies}
        self.lock = threading.Lock()

    def factory(self) -> "FakeClient":
        return FakeClient(self)


class FakeClient:
    ref = "fake:model"

    def __init__(self, script: Script) -> None:
        self.script = script
        self.usage = Usage()

    def complete(self, messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        system = messages[0]["content"]
        agent = next(
            a
            for a in ("orchestrator", "composer", "dallas worker", "austin worker")
            if system.startswith(f"You are the {a}")
        )
        with self.script.lock:
            self.script.seen[agent].append(list(messages))
            reply = self.script.replies[agent].pop(0)
        self.usage.add({"total_tokens": 10})
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self) -> None:
        pass


PLAN = {
    "status": "plan",
    "interpretation": "Loose-animal 311 requests in 2024, Dallas vs Austin.",
    "tasks": [
        {
            "city": "dallas",
            "table": "stg_dallas_311",
            "measure": "loose animal requests",
            "start": "2024-01-01",
            "end": "2025-01-01",
            "output_columns": ["city", "requests"],
        },
        {
            "city": "austin",
            "table": "stg_austin_311",
            "measure": "loose animal requests",
            "start": "2024-01-01",
            "end": "2025-01-01",
            "output_columns": ["city", "requests"],
        },
    ],
    "combine": "rank",
    "caveats": ["window caveat"],
}
DALLAS_SQL = "select 'Dallas' as city, count(*) as requests from stg_dallas_311"
AUSTIN_SQL = "select 'Austin' as city, count(*) as requests from stg_austin_311"
FINAL = {
    "status": "answered",
    "summary": "Dallas had more.",
    "table_csv": "city,requests\nDallas,3\nAustin,2",
    "caveats": ["window caveat"],
}


@pytest.fixture
def system_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.sql("create table stg_dallas_311 as select * from range(3) t(created_at)")
    con.sql("create table stg_austin_311 as select * from range(2) t(created_at)")
    con.close()
    monkeypatch.setattr(multi_agent, "coverage_text", lambda _w: "- coverage")
    monkeypatch.setattr(
        multi_agent,
        "coverage_dates",
        lambda _w: {"stg_dallas_311": (dt.date(2020, 10, 1), dt.date(2026, 10, 16))},
    )
    monkeypatch.setattr(multi_agent, "table_section", lambda _w, spec, _e: f"catalog {spec.table}")
    warehouse = Warehouse(path)

    def make(script: Script) -> MultiAgentSystem:
        return MultiAgentSystem(script.factory, warehouse, ROOT, model="fake:model")  # type: ignore[arg-type]

    return make


def test_full_flow_runs_workers_and_composes(system_for) -> None:
    script = Script(
        orchestrator=[call("submit_contract", PLAN)],
        **{
            "dallas worker": [call("submit_query", {"sql": DALLAS_SQL, "caveats": ["d"]})],
            "austin worker": [call("submit_query", {"sql": AUSTIN_SQL})],
        },
        composer=[
            call("run_sql", {"sql": "select * from t1 union all select * from t2 order by 2 desc"}),
            call("final_answer", FINAL),
        ],
    )
    trace = system_for(script).ask("Dallas or Austin?")
    assert trace.error is None, trace.error
    assert trace.answer.status == "answered" and trace.answer.rows[0] == ["Dallas", "3"]
    assert [w.rows for w in trace.workers] == [[["Dallas", 3]], [["Austin", 2]]]
    assert trace.calls == 5  # orchestrator 1, workers 2, composer 2
    assert {a.agent for a in trace.agents} == {"orchestrator", "composer"}
    # Workers see only their own city's notes; the composer's SQL ran over worker tables.
    dallas_prompt = script.seen["dallas worker"][0][0]["content"]
    assert "Dallas quirks" in dallas_prompt and "Austin quirks" not in dallas_prompt
    composer_tool_reply = script.seen["composer"][1][-1]["content"]
    assert composer_tool_reply.splitlines()[1:] == ["Dallas | 3", "Austin | 2"]


def test_decline_skips_workers(system_for) -> None:
    decline = {
        "status": "decline",
        "interpretation": "Fort Worth crime",
        "decline_reason": "Fort Worth is not covered.",
        "offer": "Dallas burglaries in 2024.",
    }
    trace = system_for(Script(orchestrator=[call("submit_contract", decline)])).ask("Fort Worth?")
    assert trace.answer.status == "declined" and trace.workers == [] and trace.calls == 1
    assert "Instead: Dallas burglaries" in trace.answer.summary


def test_contract_with_unknown_table_gets_one_repair(system_for) -> None:
    bad = PLAN | {"tasks": [PLAN["tasks"][0] | {"table": "stg_fort_worth"}]}
    good = PLAN | {"tasks": [PLAN["tasks"][0]]}
    script = Script(
        orchestrator=[call("submit_contract", bad), call("submit_contract", good)],
        **{"dallas worker": [call("submit_query", {"sql": DALLAS_SQL})]},
        composer=[call("final_answer", FINAL)],
    )
    trace = system_for(script).ask("q")
    assert trace.error is None and len(trace.workers) == 1
    assert "Contract rejected" in script.seen["orchestrator"][1][-1]["content"]


def test_unusable_contract_is_an_agent_failure(system_for) -> None:
    bad = PLAN | {"tasks": []}
    script = Script(orchestrator=[call("submit_contract", bad), call("submit_contract", bad)])
    trace = system_for(script).ask("q")
    assert trace.error and trace.error.startswith("ContractError")


def test_worker_repairs_a_failing_query(system_for) -> None:
    script = Script(
        orchestrator=[call("submit_contract", PLAN | {"tasks": [PLAN["tasks"][0]]})],
        **{
            "dallas worker": [
                call("submit_query", {"sql": "select nope from stg_dallas_311"}),
                call("submit_query", {"sql": DALLAS_SQL}),
            ]
        },
        composer=[call("final_answer", FINAL)],
    )
    trace = system_for(script).ask("q")
    worker = trace.workers[0]
    assert worker.error is None and worker.rows == [["Dallas", 3]] and worker.run.calls == 2
    assert "Query failed" in script.seen["dallas worker"][1][-1]["content"]


def test_failed_worker_is_reported_to_the_composer(system_for) -> None:
    script = Script(
        orchestrator=[call("submit_contract", PLAN)],
        **{
            "dallas worker": [call("submit_query", {"sql": DALLAS_SQL})],
            "austin worker": [
                call("submit_query", {"sql": "drop table stg_austin_311"}),
                call("submit_query", {"sql": "select 1 where false"}),
            ],
        },
        composer=[call("final_answer", FINAL)],
    )
    trace = system_for(script).ask("q")
    assert trace.workers[1].error and "no rows" in trace.workers[1].error
    assert "WORKER FAILED" in script.seen["composer"][0][1]["content"]


def test_worker_quota_stops_the_question(system_for) -> None:
    script = Script(
        orchestrator=[call("submit_contract", PLAN)],
        **{
            "dallas worker": [call("submit_query", {"sql": DALLAS_SQL})],
            "austin worker": [QuotaExhaustedError("gemini: daily quota used")],
        },
    )
    trace = system_for(script).ask("q")
    assert trace.error and trace.error.startswith("QuotaExhaustedError")
    assert trace.answer.status == "error"


def test_result_tables_are_select_only_and_cannot_read_files(tmp_path: Path) -> None:
    secret = tmp_path / "x.csv"
    secret.write_text("a\n1\n")
    tables = ResultTables([WorkerResult(task={}, columns=["n"], rows=[[1], [2]])])
    assert tables.query("select sum(n) from t1").rows == [(3,)]
    with pytest.raises(Exception):  # noqa: B017
        tables.query(f"select * from read_csv('{secret}')")
    with pytest.raises(Exception):  # noqa: B017
        tables.query("create table y as select 1")


def test_composer_last_turn_offers_only_final_answer_and_table_is_filled(system_for) -> None:
    number_only = FINAL | {"table_csv": "", "summary": "Dallas had 3."}
    script = Script(
        orchestrator=[call("submit_contract", PLAN | {"tasks": [PLAN["tasks"][0]]})],
        **{"dallas worker": [call("submit_query", {"sql": DALLAS_SQL})]},
        composer=[call("run_sql", {"sql": "select 1"}, str(i)) for i in range(3)]
        + [call("final_answer", number_only)],
    )
    trace = system_for(script).ask("q")
    assert trace.error is None and trace.answer.rows == [["Dallas", 3]]
    assert script.seen["composer"][3][-1]["content"] == "Last turn: call final_answer now."


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("2026-11-01", "2027-01-01", "has none"),  # after the data ends
        ("2025-10-17", "2026-10-16", "drops the last day"),  # exclusive end on the last day
    ],
)
def test_contract_dates_outside_coverage_are_sent_back(system_for, start, end, expected) -> None:
    bad = PLAN | {"tasks": [PLAN["tasks"][0] | {"start": start, "end": end}]}
    decline = {"status": "decline", "interpretation": "x", "decline_reason": "no data yet"}
    script = Script(orchestrator=[call("submit_contract", bad), call("submit_contract", decline)])
    trace = system_for(script).ask("q")
    assert expected in script.seen["orchestrator"][1][-1]["content"]
    assert trace.answer.status == "declined"
