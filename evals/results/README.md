# Eval results

One `<stamp>-<system>-<model>-<split>.json` per run (answers and full traces, from
`evals/runners/run_eval.py`) and a `.scores.json` next to it (from `evals/runners/score.py`:
per-question scores, judge verdicts with reasons, and the summary tables). All runs use the
frozen eval snapshot.

## Baseline, dev split (2026-12-02)

Single agent (ablation 1), `gemini-3.5-flash-lite`, 20 dev questions, 1 run each.
File: `2026-12-02T045625Z-baseline-gemini_gemini-3.5-flash-lite-dev.json`.

| Tier | Questions | Answer correct | Definitions correct | Both |
| --- | --- | --- | --- | --- |
| single | 7 | 6/7 | 7/7 | 6/7 |
| multi_dataset | 5 | 5/5 | 4/5 | 4/5 |
| cross_city | 5 | 4/5 | 4/5 | 3/5 |
| trap | 3 | 2/3 | 3/3 | 2/3 |
| **all** | **20** | **17/20** | **18/20** | **15/20** |

Cost: 84 model calls (median 4 per question, max 7 of the 10 allowed), 1.7M tokens, median
11 s per question. No quota stops.

Every failure was checked by hand:

| Question | Failure | Kind |
| --- | --- | --- |
| e09 | Gave the top 5 request *types*; the question asks for *categories* | wrong reading of the question |
| e24 | San Antonio 15,382 vs 15,447: its 12-month window drops the last day; its summary also gives Austin a different number (9,341) than its table (9,333) | wrong date window |
| e29 | Explains that general dumping can't be separated, but still presents a 415 total from three narrower types instead of declining | trap answered |
| e13 | No "correlation, not a cause" caveat | missing caveat |
| e21 | Doesn't say homicide means 09A only (it does state the Dallas undercount) | missing caveat |
| e28 | Passes, but doesn't offer the last-12-months count (recorded, not required) | — |

What the first run taught the tooling (fixed before this run, which is the one reported):
- Pacing has to be shared across processes. Each question runs in its own process, so a
  per-process pacer started every question with an empty minute; three heavy questions in a
  row hit Gemini's 250k tokens/minute and stopped the run. The pacer now keeps its history in a
  locked file per model.
- Flash-Lite mangles nested JSON arrays (whole rows packed into one string, one row split
  into several). The answer table is now CSV text parsed by code.
- The judge must see a trap's reason and its offer as separate requirements; given both at
  once, it failed a correct decline (e28) for a missing offer.

Judge passes were spot-checked too (e04, e06, e18, e25: all match the answers). One lenient
call: e19's "Austin had the smallest fall" was credited from the table's % column, not from a
sentence in the answer; the judge prompt allows that by design.
