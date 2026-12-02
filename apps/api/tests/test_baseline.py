"""Pacing in the model adapter and the single-agent baseline's loop."""

import json
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from tdd_api import baseline
from tdd_api.baseline import BaselineAgent, parse_answer, parse_table
from tdd_api.llm import ChatClient, ModelRef, Pacer, Usage
from tdd_api.warehouse import Warehouse

ROOT = Path(__file__).resolve().parents[3]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.waits: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


def test_pacer_holds_requests_per_minute() -> None:
    clock = FakeClock()
    pacer = Pacer(rpm=2, tpm=None, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        pacer.acquire(10)
    assert clock.waits == [60.0]  # the third request waits for the first to leave the window


def test_pacer_holds_tokens_per_minute_using_actual_counts() -> None:
    clock = FakeClock()
    pacer = Pacer(rpm=None, tpm=1_000, clock=clock, sleep=clock.sleep)
    first = pacer.acquire(900)
    pacer.settle(first, 300)  # the provider counted fewer tokens than estimated
    clock.now = 5
    pacer.acquire(600)  # 300 + 600 fits
    assert clock.waits == []
    pacer.acquire(400)  # 900 + 400 does not: wait until the first leaves at t=60
    assert clock.waits == [55.0]


def test_pacer_lets_one_oversized_request_through() -> None:
    clock = FakeClock()
    Pacer(rpm=None, tpm=100, clock=clock, sleep=clock.sleep).acquire(5_000)
    assert clock.waits == []


def test_client_sends_temperature_zero_and_extra_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "test")
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        message = {"role": "assistant", "content": "{}"}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": {}})

    client = ChatClient(ModelRef.parse("groq:m"), transport=httpx.MockTransport(handler))
    client.complete([{"role": "user", "content": "x"}], response_format={"type": "json_object"})
    assert seen[0]["temperature"] == 0.0
    assert seen[0]["response_format"] == {"type": "json_object"}


class ScriptedClient:
    """Stands in for ChatClient: replays assistant messages and records what it was sent."""

    ref = "fake:model"

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.sent: list[list[dict[str, Any]]] = []
        self.usage = Usage()

    def complete(self, messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        self.sent.append(list(messages))
        self.usage.add({"total_tokens": 100})
        return self.replies.pop(0)


def call(name: str, args: dict[str, Any], i: int = 0) -> dict[str, Any]:
    return {
        "role": "assistant",
        "tool_calls": [{"id": f"c{i}", "function": {"name": name, "arguments": json.dumps(args)}}],
    }


FINAL = {
    "status": "answered",
    "summary": "Two.",
    "table_csv": "year,n\n2024,2",
    "caveats": ["x"],
    "sql": ["select 2"],
}


@pytest.fixture
def warehouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Warehouse:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.sql("create table stg_t as select 2024 as year")
    con.close()
    monkeypatch.setattr(baseline, "coverage_text", lambda _w: "- stg_t")
    monkeypatch.setattr(baseline, "city_catalog", lambda _w, _r, city: f"catalog for {city}")
    return Warehouse(path)


def test_agent_reads_notes_queries_and_answers(warehouse: Warehouse) -> None:
    client = ScriptedClient(
        [
            call("read_notes", {"city": "dallas"}),
            call("run_sql", {"sql": "select count(*) + 1 as n from stg_t"}, 1),
            call("final_answer", FINAL, 2),
        ]
    )
    trace = BaselineAgent(client, warehouse, ROOT).ask("q?")  # type: ignore[arg-type]
    assert trace.answer.status == "answered" and trace.answer.rows == [["2024", "2"]]
    assert trace.calls == 3 and trace.sql_calls == 1 and trace.sql_errors == 0
    assert trace.total_tokens == 300
    tool_results = [m["content"] for m in client.sent[-1] if m["role"] == "tool"]
    assert "catalog for dallas" in tool_results[0] and "Dallas quirks" in tool_results[0]
    assert tool_results[1] == "n\n2"


def test_agent_stops_at_the_call_budget(warehouse: Warehouse) -> None:
    client = ScriptedClient([call("run_sql", {"sql": "select 1"}, i) for i in range(3)])
    trace = BaselineAgent(client, warehouse, ROOT, max_calls=3).ask("q?")  # type: ignore[arg-type]
    assert trace.budget_exhausted and trace.calls == 3 and trace.answer.status == "error"
    last_prompt = client.sent[-1][-1]["content"]
    assert "last turn" in last_prompt


def test_agent_rejects_writes_and_unknown_cities(warehouse: Warehouse) -> None:
    client = ScriptedClient(
        [
            call("run_sql", {"sql": "drop table stg_t"}),
            call("read_notes", {"city": "fort_worth"}, 1),
            call("final_answer", FINAL, 2),
        ]
    )
    trace = BaselineAgent(client, warehouse, ROOT).ask("q?")  # type: ignore[arg-type]
    assert trace.sql_errors == 1 and trace.tool_errors == 1
    assert trace.answer.status == "answered"


def test_parse_answer_tolerates_bad_shapes() -> None:
    a = parse_answer({"status": "maybe", "table_csv": None, "caveats": ["c"]})
    assert a.status == "error" and a.rows == [] and a.columns == [] and a.caveats == ["c"]


def test_parse_table_reads_csv_quotes_and_pipe_tables() -> None:
    quoted = parse_table('city,n\n"San Antonio, TX",5\n')
    assert quoted == (["city", "n"], [["San Antonio, TX", "5"]])
    md = "```\n| city | n |\n|---|---:|\n| Austin | 3 |\n```"
    assert parse_table(md) == (["city", "n"], [["Austin", "3"]])
    assert parse_table("") == ([], [])


def test_pacers_in_different_processes_share_one_minute(tmp_path: Path) -> None:
    clock = FakeClock()
    state = tmp_path / "pace.json"
    first = Pacer(rpm=None, tpm=1_000, clock=clock, sleep=clock.sleep, state_file=state)
    entry = first.acquire(500)
    first.settle(entry, 800)
    # A new process (new Pacer) sees the 800 tokens already used this minute.
    second = Pacer(rpm=None, tpm=1_000, clock=clock, sleep=clock.sleep, state_file=state)
    clock.now = 10
    second.acquire(500)
    assert clock.waits == [50.0]


def test_timeouts_are_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "test")
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("slow", request=request)
        message = {"role": "assistant", "content": "ok"}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": {}})

    waits: list[float] = []
    client = ChatClient(
        ModelRef.parse("groq:m"), sleep=waits.append, transport=httpx.MockTransport(handler)
    )
    assert client.complete([{"role": "user", "content": "x"}])["content"] == "ok"
    assert len(attempts) == 2 and len(waits) == 1
