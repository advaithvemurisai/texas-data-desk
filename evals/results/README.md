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

## Multi-agent v1 vs baseline, dev split (2026-12-02)

Orchestrator → parallel city workers → composer, no verifier (ablation 2), same model,
same scorer. Three dev runs; the system changed between them (fixes below), so they are
development iterations, not repeats. Reported: the last one,
`2026-12-02T054015Z-multi_agent-gemini_gemini-3.5-flash-lite-dev.json`. All runs, baseline
included, were rescored with the final scorer.

| Tier | Baseline | Multi-agent v1 |
| --- | --- | --- |
| single (7) | 6/7 | 5/7 |
| multi_dataset (5) | 4/5 | 3/5 |
| cross_city (5) | 3/5 | **4/5** |
| trap (3) | 2/3 | **3/3** |
| **all (20), answer and definitions correct** | **15/20** | **15/20** |
| answer correct | 17/20 | 17/20 |
| definitions correct | 18/20 | 16/20 |
| model calls | 84 | 89 |
| tokens | 1.71M | **0.59M** |
| median seconds per question | 11.4 | **5.6** |

Same accuracy for a third of the tokens and half the time; small per-agent contexts are the
saving. Multi-agent wins cross-city (e21) and traps (e29); the baseline wins e06 (a caveat the
composer dropped) and e12. With 20 questions and one run each, a 15 vs 15 tie says the two are
level, not that either is better.

**Run-to-run variance is large.** Between runs 2 and 3, e13, e17 and e18 flipped (right → wrong,
for different reasons) while e27 and e29 flipped back the other way, at temperature 0. Single
runs can't separate the systems; the PLAN's 3 runs per question for final results are needed.

Fixes between runs (all general, from dev traces):
- Run 1 → 2: the composer kept querying instead of answering (3 questions); its last turn now
  offers only `final_answer`, budget 4. The orchestrator now sees table schemas (it declined e12
  believing the shelter data had no council district). A single-number answer with an empty
  table gets its worker's table.
- Run 2 → 3: contracts are checked against the data's coverage dates (e27 asked a worker for
  Houston July–September 2026, got 0 and reported "0 robberies"; an exclusive end on the last
  day of data dropped a day in e09). Workers run in parallel, so dependent parts ("that
  district") must return all groups for the composer to pick from.
- Scorer (applied to every run): transposed tables, day-name abbreviations ("Sun"), and
  year-bearing headers ("count_2023") match; all three were right answers marked wrong.

Remaining failures, latest run: e12 (contract counted all shelter intakes, not strays), e13
(wrongly declined: the orchestrator doesn't see offense codes and thought vandalism undefined),
e24 (Austin's 12-month window differs from the other cities'), e06 and e09 (caveats dropped by
the composer).

Next for the multi-agent system: give the orchestrator each city's offense-code list (small)
so it stops over-declining; make the composer carry every contract caveat (code can append
them); week 4's verifier should catch wrong measures like e12's.
