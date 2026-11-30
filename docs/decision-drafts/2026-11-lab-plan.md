# Savage Trade Lab: plan for a standing research lab

Status: draft for handoff, 2026-11-29. Reviewed by four blind reviewers (methodology,
baseball operations, data engineering, agent-loop design), then a referee on the
three Phase 0 calls (one blocked, two revised; all three are rewritten below).
Nothing here is built.
Every factual claim below was checked against the repo or the live DB on 2026-11-29
unless marked unverified.

## Goal

Turn the project from a trade retrospective into a lab that keeps testing theories
without fooling itself. Done means: a question can be pre-registered, scored by a
fixed runner on data the proposer has not seen, counted against a test budget, and
confirmed or killed on a sealed season. Agents come last, after that works by hand.

## Where things stand

- One model has out-of-sample evidence: the structural two-part forecast of
  `captured_war` (MAE 1.079 vs 1.127 median null, CRPS 0.867 vs 0.975,
  `docs/evaluation.md`). Club-context features added nothing (R-65); displacement
  was suggestive only (R-66, +0.0104 CRPS, half-width 0.0175).
- 58 tables, 44 views. Views already hold things the first audit called missing:
  `il_stints` (52,754 rows, 2009-2026) and `player_option_years` (10,878 rows).
- No research loop exists. `modeling/experiment.py:write_manifest` records inputs
  only; two manifests exist, both from June. A one-off agent sweep ran May 27-28.
- The loop Rob has in mind is `savage-health-center/deploy/jobs/lab.md`.

## Phase 0 decisions (accepted by Rob, 2026-11-29, as written below)

1. **Which holdout standard governs.** Three disagree today:
   `docs/EXPERIMENT_PROTOCOL.md` names 2021-2024; `modeling/v3_cv.py:walk_forward_splits`
   tiles every season, so its folds test on 2018-2021; `scripts/r65_context_on_structural.py`
   uses pre-2018 folds and spends the 2018-2021 holdout automatically when a spec
   qualifies. Recommended: r65's split, because the other two cannot deliver a
   complete T..T+5 `captured_war` after 2021 (`structural.py` TRAIN_END_SEASON = 2020).
   But 2018-2021 is **already used, not a clean holdout**: it was scored twice
   (`docs/evaluation.md:158-163`) and `scripts/benchmark_vs_naive.py` re-scores it on
   every run and writes `structural_validation.json`. From here it is a reported
   number, never a confirming one. The standard has to cover every script that
   touches those seasons, not r65 alone.
2. **What the lab reads, and where it runs.** Recommended: a frozen, dated snapshot
   of the database, on the laptop, with the registry under `data/`. A referee blocked
   the first draft's "run it on the iMac": the daily refresh rewrites rows under any
   logged score, `deploy/imac.sh` deploys with `rsync --delete` from `git archive`,
   so the iMac is a deploy target and not a working copy, the Intel build pins a
   different numba/llvmlite, and nobody has confirmed the iMac can run agent sessions
   or a refit. Take one fresh snapshot (from the iMac, or refresh the laptop once);
   new outcome data only arrives yearly.
3. **Whether to restore Spotrac history.** A product and data-integrity repair, not a
   gate on lab work: the validated path (`build_captured_war`, `structural.py`) reads
   bWAR only, and `spotrac_team_payroll` is intact (480 rows, 2011-2026). It is needed
   before registry question 3 and for the legacy dollar paths. It needs network access
   the sandbox does not have, so Rob runs it. Whether Spotrac still serves 2011-2024
   is unverified.

## Phase 1: repair and seal (about 2 days)

- **Spotrac history is gone.** Commit 96de4d9 (migration v37 to v38) dropped
  `spotrac_player_contracts` to change its key; only 2026 was re-scraped. The table
  holds 1,136 rows, all 2026. `ingest/catalog.py:663` still says 17,352 rows. Readers
  that expect 2011-2025: `modeling/value_player.py`, `modeling/v2/outcomes.py`,
  `scripts/export_warroom.py`, `export_org_profiles.py`, `export_player_profiles.py`,
  `enrich_player_projection.py`, `refresh_rosters.py`. `outcomes.py`'s empirical $/WAR
  curve silently falls back to the hand-set `LEAGUE_DOLLAR_PER_WAR` table (and to $8M
  where a season has neither). Fix the catalog
  text now; the re-scrape can run in parallel with the lab work (see decision 3).
- **Dead tables.** `player_counterfactuals` has DDL and no writer.
  `org_retention_factors` has a builder (`modeling/counterfactuals.py:65`) that never
  persists. `pitcher_monthly_trends` is an orphan. Wire or drop each.
- **Stale claim.** `CLAUDE.md:30` states the 28.2% beat as fact; the README retracts
  it. Agents read CLAUDE.md first.
- **Seal the future, by cohort.** `captured_war` sums WAR from T to T+5
  (`modeling/v2/outcomes.py:234`), so the 2021 sides already depend on 2026 WAR and a
  blanket "seal 2026" would contradict the split above. Seal instead: trade sides
  with trade_season 2022 or later (first cohort completes after the 2027 season), and
  for the player-season bench, mover-seasons from 2026 on. Keep them in a separate
  file the lab cannot read, opened once a year against a fixed test budget. Until the
  2022 cohort matures there is **no clean confirming data for `captured_war`**; the
  bench's 2026 season is the only sealed set available now. This is
  the methodologist's one non-negotiable change, because the existing data is used up:
  the 2014-2017 folds carried 13 spec comparisons across R-64 to R-66, the holdout was
  re-scored once after a classifier change (`docs/evaluation.md:158-163`), and the
  folds look ahead (training sides from 2013 include WAR through 2018 when testing 2014).

## Phase 2: scoring contract and registry (about 1.5 days)

- Write the scoring contract first: metric, which null to beat (median null and the
  structural model), fold definition, sample-size gate, and the alpha rule (alpha
  investing or a fixed budget per season), all fixed before any question is filed.
- Extend `modeling/experiment.py` manifests with `question_id` and results. Do not add
  a second pattern.
- Registry lives in its own `registry.db` (or one JSONL file per question), not in
  `trades.db`: a read-only DuckDB connection still fails while the refresh holds the
  write lock.
- A fixed runner is the only way to get a score, and it logs every invocation,
  failures included. Counting tests that agents self-report controls nothing.
- Results go under `data/` (gitignored), never `frontend/src/data/model/`, which is
  tracked and public. The May sweep wrote there.

## Phase 3: the player-season bench (3 to 4 days)

- Estimate **movers minus matched stayers scored by the same projection**, so the
  projection's bias cancels. Against a crude Marcel, stayers beat it by +0.32 WAR and
  movers by +0.03 (reviewer's estimate, unverified), so a raw residual mostly measures
  projection error.
- Fix `modeling/marcel.py` first: it barely regresses, ages at a flat 0.3 a year,
  drops missing seasons instead of counting zero, and scores MAE 1.851 vs 1.127
  (`docs/evaluation.md:30`). Only one Steamer snapshot exists (as_of 2026-11-12), so
  there is no outside projection for 2010-2024. Whether a public archive exists is
  unverified.
- Extend `modeling/counterfactuals.py`; `r60_marcel_residual_validation.py` is
  per-trade, not per-player-season. Most of the work is deriving org changes from
  transaction legs.
- Expected size (reviewer's estimate, unverified): about 5,300 mover-seasons, 2,500
  players, 450 club-seasons, effective n about 4,200. Club-level traits still rest on
  30 clusters.
- **This is not the same thesis as `captured_war`.** Captured WAR is rate times
  seasons held, so its value runs through playing time and retention. A per-season
  rate residual drops that channel. Treat the bench as a second instrument, not a
  replacement.

## Phase 4: data, in this order

1. Full FanGraphs board (1 to 2 days, costs Firecrawl credits). Held now: about 50 a
   year. The FanGraphs-id bridge matches 0 of 72 `sa` prospect ids, so prospects who
   never reached MLB need a name, birth date and org match.
2. Fielding innings by position (`mlb-fielding-by-position`, back to 1901). Better
   than depth charts, which start in 2019.
3. Injury type parsed from `il_stints` text. Near free.
4. 2025 refresh of FanGraphs leaders and Retrosheet. Both sources answered a probe.
5. Pitch-level Statcast last (1.5 to 2 days of code, 1 to 3 nights of pulls, about 8M
   rows, Parquet under `data/`, aggregates only in the DB). Write a day loop with a
   manifest per day; `pybaseball` requests with `timeout=None`, has no retry, and can
   cache an empty response. Rebuilding Stuff+ has no edge against clubs with Hawk-Eye.

## Phase 5: the agent loop (2 to 3 days, only after Phases 1 and 2)

- Three specialists: player talent and aging; club context and capture; contracts
  and prospect cost. Every agent reads `docs/lab/CHARTER.md` first.
- Runtime (Rob, 2026-11-29, supersedes "all agents on the top model"): daily on the
  iMac; specialists on a cheaper large-context model, the blind methodologist and
  devil's advocate on the top model, run only when a scored test is proposed. This
  reverses Phase 0 decision 2 for the lab's runner. Conditions carried over from the
  referee: read a snapshot copied after the 05:30 refresh, never the live trades.db;
  registry and lab state under `data/`, which the deploy's rsync skips; the iMac's
  Intel stack is the reference for scores. Unconfirmed: that the iMac can run
  headless Claude sessions at all; check before building the job.
- Agents write no Python. A new feature is a SQL SELECT stored in the registry; the
  methodologist sees the SQL, coverage and fold n, never the score.
- Enforcement, not instruction: agents get a `lab.db` export with trade sides from
  2018 on removed, no read access to `trades.db` or the sealed file, and a tool list
  limited to `ste lab` subcommands. `ste lab holdout` is Rob's alone and is logged.
- As built (2026-11-29, after a referee BLOCK): `deploy/run-lab.sh` runs two
  `claude -p --restricted` sessions, so user and project settings (their allow lists
  and hooks) never load. The specialist may run only `scripts/lab_agent.py` brief,
  query, lead (own area) and propose; the methodologist only brief, query and rule.
  File reads are confined to a bare work dir (copies of the charter and protocol)
  plus the vault. An adversarial probe with the same flags failed to read the
  frontend JSON, run Python, cat repo files, chain a command, rule, or file a lead
  outside its area. `lab.db` now stops every season table at 2013 and clips player
  reference data to what 2013 knew (Rob, 2026-11-29), which meets and goes past the
  bullet above.
- Cadence: proposals and reviews can run weekly; scored tests draw on a fixed budget
  per season. New outcome data arrives once a year.
- Learning and exploring are registry rules, not prompts (added 2026-11-29): a
  result blocks new filings until it has a verdict, a cause and a lesson; lessons
  feed a ranked lead backlog; a question must clear its own power check; the
  scoreboard grades the lab by how often fold passes survive sealed data. Each cycle
  starts from `next_leads` and the cause counts. See `docs/EXPERIMENT_PROTOCOL.md`.

## First five questions for the registry

1. Do waiver claims beat projection at the new club? (3,137 `CLW` transactions)
2. Do traded prospects underperform kept prospects of the same FV?
3. Do longer free-agent contracts miss projection by more in year one?
4. After a pitcher changes orgs, does a usage shift of 10 points or more predict his
   residual, and does that depend on the receiving org?
5. Does injury type predict next-season residual and recurrence?

## Where the reviewers disagree

- **New data now or later.** Baseball operations: the full board first, because
  prospects drive the zero outcomes. Methodology: defer all ingest, because features
  add ways to slice the data and no outcome n. Not resolved here. The board is worth
  it only as its own bench (prospect outcomes), not as more columns on trades.
- **Loop effort.** Loop reviewer: about 3 days. Data engineering: 1 to 2. This draft
  uses 2 to 3.
- **Share of zero-outcome legs.** 43% (holdout `war_delta`) vs 54% (T+1 to T+3,
  2010-2024, inflated by censoring). Different definitions; state which when citing.

## Total

About 14 to 16 working days. The first estimate (about 4.5 days) was low on every step.

## Constraints for whoever builds this

- Commit to `main`, conventional commits, confirm before push, no pull requests.
- 20 or more seed JSON files are usually dirty in the tree; stage hunks, not paths.
- DuckDB takes an exclusive write lock; open read-only for inspection.
- The repo is a public portfolio piece: show findings and method, not the model code.
