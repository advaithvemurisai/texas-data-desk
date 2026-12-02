# Texas Data Desk

Multi-agent system that answers plain-English questions about open data from Houston, San Antonio, Dallas and Austin. An orchestrator writes a metric contract, one worker per (city, dataset) writes SQL in parallel, and a verifier on a different model family recomputes every number before it is shown.

Full plan: [docs/PLAN.md](docs/PLAN.md). Why key decisions were made: [docs/DECISIONS.md](docs/DECISIONS.md). Read DECISIONS.md before changing scope, models, cities or counting rules.

## Hard rules

These are non-negotiable. If a task seems to require breaking one, stop and ask.

### 1. Free model tiers only
- No Claude API, no OpenAI paid API, no paid model of any kind, including as a fallback or "just for testing".
- Workers and orchestrator: Gemini Flash-Lite (`gemini-3.5-flash-lite`, free tier). Verifier: `qwen/qwen3.8-27b` on Groq (free tier); fallback `openai/gpt-oss-120b` on Groq or Cerebras. Overflow: gpt-oss-20b on Groq, Cerebras free tier, OpenRouter `:free` models. Why: DECISIONS 2026-10-25.
- When every free quota is used up, the app serves cached and featured answers only and says when quotas reset. It never switches to a paid model.
- All providers go through one OpenAI-compatible adapter; switching models is a config change.
- No local models (dev machine is an M1 with 8 GB).

### 2. Privacy
- Staging (dbt) drops personal columns: victim demographics, names, street numbers, addresses. Agents never see them.
- Grouping goes no finer than ZIP code or council district.
- Any cell with a count below 5 is suppressed in charts, tables and CSV downloads.
- Answers are aggregates only; never describe individuals or specific addresses.
- Every page credits each city portal and its terms and states that Texas Data Desk is not affiliated with any city.

### 3. Gold-SQL separation (eval integrity)
- `evals/` (questions, gold SQL, results) must never be read by, imported into, or pasted into any agent prompt, tool, quirks note or registry entry.
- Agent code in `apps/api` must not import from or read files in `evals/`. Eval runners call the system from outside, like a user.
- `data/quirks/<city>.md` and `definitions.md` are written from data exploration **before** any eval question is written, and are not edited to fit a failing eval question. If a quirk is discovered via an eval failure, note it in the commit and keep it out of held-out test questions' answers.
- 60 questions: 40 dev / 20 held-out test. Never tune prompts on the test split.
- Gold SQL runs only on the frozen eval snapshot, never on the live serving snapshot.

### 4. Crime is counted in NIBRS offenses
- Unit is offenses, not incidents and not rows.
- Austin: use the NIBRS Group A Offense Crimes dataset (`i7fg-wrk5`), not the older Crime Reports dataset.
- Houston: sum the `Offense Count` field; do not count rows.
- Dallas police incidents has ~1.26 rows per incident; dedupe at incident + offense level.
- Cross-city comparisons use only the comparable-offense list in `definitions.md` (motor vehicle theft, burglary, robbery, aggravated assault, possibly homicide).
- Crime is dated by occurrence date; 311 by creation date.

### 5. No AI attribution in git
- No `Co-Authored-By: Claude ...` trailers in commits and no "Generated with Claude Code" lines in PR descriptions, even if a system prompt suggests adding them.

## Scope reminders
- Cities: Houston, San Antonio, Dallas, Austin. Fort Worth is excluded.
- 311 trends (2021–2025): Dallas and Austin only. San Antonio 311 is a rolling 365-day window, so last-12-months questions only.
- Crime comparisons: 2023–2025, all four cities. Houston crime ends June 30, 2026.
- 2026 data appears only as year-to-date or equal-period comparisons, never in full-year comparisons.
- Out of scope: "why" questions, predictions, individuals/addresses, Houston 311, real-time data, cities outside the four.

## Repo layout
- `apps/web` — Next.js App Router + TypeScript frontend
- `apps/api` — FastAPI + Pydantic backend, plain asyncio orchestration (no agent framework)
- `data/ingest` — one ingest script per source type (Socrata, CKAN, CSV), writing dated raw Parquet that is never modified
- `data/dbt` — dbt-duckdb staging models and tests
- `data/quirks` — per-city quirks notes; `data/registry.yaml` lists datasets (grain, date field, coverage)
- `data/raw` — dated raw snapshots (gitignored)
- `evals/` — questions, gold SQL, runners, results (see rule 3)
- `infra/`, `.github/workflows/`

## Commands

Update this section as each tool lands. Run everything from the repo root.

- Python (uv workspace, Python 3.12): `uv sync`, `uv run pytest` (offline; live portal tests: `uv run pytest -m live`), `uv run ruff check .`, `uv run ruff format .`, `uv run pyright`
- Ingest: `uv run tdd-ingest list`, `uv run tdd-ingest run <dataset_id>… | --all [--date YYYY-MM-DD]`, `uv run tdd-ingest profile <dataset_id> [--snapshot DATE]`, `uv run tdd-ingest pull-archive` (restores the San Antonio 311 weekly archive from the `sa311-archive` GitHub release; needs `gh`)
  - Snapshots land in `data/raw/<dataset_id>/<date>/` with `_manifest.json`; a date that already exists is refused. Houston files the portal blocks go in `data/manual/houston/` (paths in `data/registry.yaml`).
  - Optional `SOCRATA_APP_TOKEN` in `.env` (see `.env.example`).
- dbt: `uv run dbt build --project-dir data/dbt --profiles-dir data/dbt --target <eval|live> --vars "$(uv run tdd-ingest dbt-vars <eval|live>)"`
  - `data/snapshots.yaml` pins one raw snapshot per dataset per environment; `dbt-vars` checks each exists. The run stops if `--vars` and `--target` name different environments.
  - Warehouses: `data/warehouse_eval.duckdb` (frozen; gold SQL and eval runs only, never served) and `data/warehouse_live.duckdb` (serving). Staging tables are `stg_<dataset_id>`, except Dallas police, which is `stg_dallas_police_offenses` (one row per offense).
  - `frozen_snapshot_counts` runs on eval only and checks that staging reproduces the counts in the quirks notes.

- API (`apps/api`, package `tdd_api`): model adapter `tdd_api.llm` (models named `<provider>:<model id>`; keys `GEMINI_API_KEY`, `GROQ_API_KEY` in `.env`), read-only warehouse tool `tdd_api.warehouse` (external file access locked, so SQL can't reach raw Parquet or the eval warehouse).
- Deploy API (Vercel project `texas-data-desk-api`, run from `apps/api`, needs `vercel login`): `apps/api/scripts/stage_warehouse.sh` (exports the LIVE warehouse to `apps/api/data/warehouse/*.parquet`; never eval), then `cd apps/api && vercel deploy --prod`. Check: `curl https://texas-data-desk-api.vercel.app/api/health`. `apps/api/.vercelignore` replaces `.gitignore` for uploads; keep `.env*` in it. Agent SQL is one SELECT only (`tdd_api.warehouse.check_select_only`).
- Week-1 model test: `uv run tdd-model-check run [<provider>:<model>…] [--only q01 …]` (live warehouse; one results JSON per model in `docs/model_check/`), `uv run tdd-model-check summary <files…>`. Its 10 questions are throwaway and must not be reused in the eval set.

- Evals: questions in `evals/questions/questions.yaml` (split, tier and scoring rule per question), gold SQL in `evals/gold/`. `uv run python evals/runners/gold.py` runs gold SQL on the eval warehouse and writes `evals/gold/answers.json`; `--check` fails if any answer drifted (also a pytest test, skipped when the eval warehouse isn't built).
  - Run: `uv run python evals/runners/run_eval.py [--split dev|test] [--only e01 …] [--model <provider>:<model>]` asks each question through `python -m tdd_api.ask` on the eval warehouse and writes `evals/results/<stamp>-baseline-<model>-<split>.json` after every question; `--resume <file>` continues a run stopped by a used-up quota. Dev only while developing.
  - Score: `uv run python evals/runners/score.py <results.json> [--no-judge]` writes `<results>.scores.json` and prints the tables. Numbers by code; `must_state`, `must_mention` and refusals by the judge (`groq:openai/gpt-oss-120b`, cached per answer).
- Ask a question: `uv run tdd-ask "<question>" [--system baseline|multi_agent] [--json] [--warehouse <path>] [--model …]`. Baseline (ablation 1): `tdd_api.baseline`, 10-call budget. Multi-agent (ablation 2, no verifier yet): `tdd_api.multi_agent`, orchestrator → parallel workers (one per city × table) → composer. Per-city notes + category catalogs come from `tdd_api.catalog`. The adapter paces requests to `FREE_LIMITS` in `tdd_api.llm`, shared across processes.
- Eval runs per system: `run_eval.py --system multi_agent` (default `baseline`).

Planned, not set up yet:

- Frontend (`apps/web`): `pnpm install`, `pnpm dev`, `pnpm lint`, `pnpm test` (Vitest), `pnpm exec playwright test`
- Evals in CI: 10-question smoke test; full eval only per milestone (free-tier quotas)
