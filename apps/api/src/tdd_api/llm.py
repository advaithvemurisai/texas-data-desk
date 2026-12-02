"""One OpenAI-compatible chat client for every free-tier provider (CLAUDE.md rule 1).

Switching models is a config change: a model is named "<provider>:<model id>", e.g.
"gemini:gemini-3.8-flash" or "groq:openai/gpt-oss-120b". Only free tiers are listed here.
"""

import fcntl
import json
import logging
import os
import re
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    key_env: str


PROVIDERS = {
    p.name: p
    for p in [
        Provider(
            "gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"
        ),
        Provider("groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
        Provider("cerebras", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY"),
        Provider("openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    ]
}


# A 429 for a per-day limit will not clear by waiting minutes. Gemini names the quota
# (..._PerDay...), Groq says "requests per day (RPD)" / "tokens per day (TPD)".
DAILY_QUOTA = re.compile(r"PerDay|per day|\bRPD\b|\bTPD\b", re.IGNORECASE)


# Provider errors name the account (Groq: org_...); results files are committed, so drop it.
ACCOUNT_ID = re.compile(r"org_[A-Za-z0-9]{10,}")


def _snippet(text: str, limit: int = 300) -> str:
    return ACCOUNT_ID.sub("org_<redacted>", text)[:limit]


# Client-side pacing, kept just under the measured free-tier limits (docs/model_check/README.md):
# requests per minute and tokens per minute. Unknown models are not paced; 429 backoff still
# applies. The week-1 test peaked at 19 requests/minute against Flash-Lite's 15 without this.
FREE_LIMITS: dict[str, tuple[int | None, int | None]] = {
    "gemini:gemini-3.5-flash-lite": (14, 240_000),
    "gemini:gemini-3.5-flash": (4, 240_000),
    "gemini:gemini-3.8-flash": (4, 240_000),
    "groq:openai/gpt-oss-120b": (28, 7_500),
    "groq:qwen/qwen3.8-27b": (28, 6_500),
}


class Pacer:
    """Waits before a request so the last 60 seconds stay under rpm requests and tpm tokens.

    Token use is estimated before the request and replaced by the provider's count after it.
    With state_file, the history is shared (under a file lock) by every process using the same
    model: the eval runner starts one process per question, and each would otherwise start with
    an empty minute and overrun the limit, as the first baseline run did.
    """

    WINDOW = 60.0

    def __init__(
        self,
        rpm: int | None,
        tpm: int | None,
        clock: Callable[[], float] = time.time,  # wall clock: comparable across processes
        sleep: Callable[[float], None] = time.sleep,
        state_file: Path | None = None,
    ) -> None:
        self.rpm, self.tpm = rpm, tpm
        self.clock, self.sleep = clock, sleep
        self.state_file = state_file
        self._memory: list[list[Any]] = []  # [sent_at, tokens, id]

    @contextmanager
    def _state(self) -> Iterator[list[list[Any]]]:
        if self.state_file is None:
            yield self._memory
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        with self.state_file.open("a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            try:
                entries = json.loads(f.read() or "[]")
            except json.JSONDecodeError:
                entries = []
            yield entries
            f.seek(0)
            f.truncate()
            f.write(json.dumps(entries))

    def acquire(self, tokens: int) -> str:
        """Block until the request fits; returns an id for settle()."""
        while True:
            with self._state() as sent:
                now = self.clock()
                sent[:] = [e for e in sent if now - e[0] < self.WINDOW]
                used = sum(e[1] for e in sent)
                over_rpm = self.rpm is not None and len(sent) >= self.rpm
                over_tpm = self.tpm is not None and bool(sent) and used + tokens > self.tpm
                if not (over_rpm or over_tpm):
                    entry_id = uuid.uuid4().hex
                    sent.append([now, float(tokens), entry_id])
                    return entry_id
                wait = min(e[0] for e in sent) + self.WINDOW - now
            log.info(
                "pacing: waiting %.1fs (%d requests, %d tokens in the last minute)",
                wait,
                len(sent),
                used,
            )
            self.sleep(max(wait, 0.05))

    def settle(self, entry_id: str, tokens: int) -> None:
        """Replace a request's estimate with the provider's token count."""
        with self._state() as sent:
            for e in sent:
                if e[2] == entry_id:
                    e[1] = float(tokens)


def estimate_tokens(body: dict[str, Any], output_allowance: int = 2_000) -> int:
    """Rough token count for a request: ~3 characters a token, plus room for the reply."""
    return int(len(json.dumps(body)) / 3) + output_allowance


def pace_file(ref: "ModelRef") -> Path:
    """Shared pacing history for one model, in the system temp folder."""
    slug = re.sub(r"[^A-Za-z0-9_.-]", "_", str(ref))
    return Path(tempfile.gettempdir()) / f"tdd-pace-{slug}.json"


class QuotaExhaustedError(RuntimeError):
    """The provider kept answering 429 after every retry (likely the daily free quota)."""


@dataclass(frozen=True)
class ModelRef:
    provider: Provider
    model: str

    @classmethod
    def parse(cls, ref: str) -> "ModelRef":
        name, sep, model = ref.partition(":")
        if not sep or name not in PROVIDERS or not model:
            known = ", ".join(PROVIDERS)
            raise ValueError(f"model must be <provider>:<model id> with provider in {known}")
        if name == "openrouter" and not model.endswith(":free"):
            raise ValueError("OpenRouter models must be :free variants (CLAUDE.md rule 1)")
        return cls(PROVIDERS[name], model)

    def __str__(self) -> str:
        return f"{self.provider.name}:{self.model}"


@dataclass
class Usage:
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0  # includes hidden reasoning tokens where the provider counts them
    rate_limited: int = 0  # 429 responses
    seconds: float = 0.0  # time spent waiting on the provider, excluding backoff

    def add(self, usage: dict[str, Any] | None) -> None:
        self.requests += 1
        usage = usage or {}
        self.prompt_tokens += usage.get("prompt_tokens") or 0
        self.completion_tokens += usage.get("completion_tokens") or 0
        self.total_tokens += usage.get("total_tokens") or 0


def _retry_wait(response: httpx.Response, attempt: int, base_wait: float) -> float:
    """Seconds to wait before retrying: provider hints first, then exponential backoff."""
    if after := response.headers.get("retry-after"):
        try:
            return float(after)
        except ValueError:
            pass
    # Gemini puts it in the body: "retryDelay": "37s".
    if match := re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', response.text):
        return float(match[1])
    return base_wait * 2**attempt


@dataclass
class ChatClient:
    ref: ModelRef
    timeout: float = 120.0
    max_attempts: int = 6
    base_wait: float = 2.0
    max_wait: float = 90.0
    sleep: Callable[[float], None] = time.sleep
    usage: Usage = field(default_factory=Usage)
    transport: httpx.BaseTransport | None = None
    temperature: float | None = 0.0  # PLAN: temperature 0, so reruns measure real instability
    pace: bool = True  # pace to FREE_LIMITS for this model, if listed

    def __post_init__(self) -> None:
        rpm, tpm = FREE_LIMITS.get(str(self.ref), (None, None)) if self.pace else (None, None)
        shared = pace_file(self.ref) if (rpm or tpm) else None
        self.pacer = Pacer(rpm, tpm, sleep=self.sleep, state_file=shared)
        key = os.environ.get(self.ref.provider.key_env)
        if not key:
            raise RuntimeError(f"{self.ref.provider.key_env} is not set (see .env.example)")
        self._http = httpx.Client(
            base_url=self.ref.provider.base_url,
            headers={"Authorization": f"Bearer {key}"},
            timeout=self.timeout,
            transport=self.transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ChatClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """One chat completion; returns the first choice's message.

        extra goes into the request body as is (e.g. response_format).
        """
        body: dict[str, Any] = {"model": self.ref.model, "messages": messages}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        body.update(extra)
        estimate = estimate_tokens(body)
        response: httpx.Response | None = None
        for attempt in range(self.max_attempts):
            if response is not None:  # back off before every retry, not after the last try
                wait = min(_retry_wait(response, attempt - 1, self.base_wait), self.max_wait)
                log.info("%s: HTTP %s, retrying in %.0fs", self.ref, response.status_code, wait)
                self.sleep(wait)
            entry = self.pacer.acquire(estimate)
            started = time.monotonic()
            try:
                response = self._http.post("/chat/completions", json=body)
            except httpx.TimeoutException:
                # A slow provider: retry like a 5xx (a synthetic 504 drives the backoff).
                self.usage.seconds += time.monotonic() - started
                log.info("%s: timed out after %.0fs", self.ref, self.timeout)
                response = httpx.Response(504, text="client timeout")
                if attempt == self.max_attempts - 1:
                    raise
                continue
            self.usage.seconds += time.monotonic() - started
            retryable = response.status_code == 429 or response.status_code >= 500
            if not retryable:
                response.raise_for_status()
                data = response.json()
                usage = data.get("usage") or {}
                self.pacer.settle(entry, usage.get("total_tokens") or estimate)
                self.usage.add(usage)
                return data["choices"][0]["message"]
            if response.status_code == 429:
                self.usage.rate_limited += 1
                log.info("%s: 429 body: %s", self.ref, _snippet(response.text, 600))
                if DAILY_QUOTA.search(response.text):
                    raise QuotaExhaustedError(
                        f"{self.ref}: daily quota used: {_snippet(response.text)}"
                    )
        assert response is not None
        if response.status_code == 429:
            raise QuotaExhaustedError(f"{self.ref}: still rate-limited: {_snippet(response.text)}")
        response.raise_for_status()
        raise AssertionError("unreachable")
