# Experiment Protocol

**Version:** 2.0 (scoring contract below), 2026-11-29. Version 1.0 (2026-05-20)
follows it; where the two disagree, 2.0 governs. Plan:
`docs/decision-drafts/2026-11-lab-plan.md`.

---

## Scoring contract (v2.0)

Fixed before any question is filed. Changing a number here is a recorded decision,
never a per-question choice.

| Item | Rule |
|---|---|
| Target | `captured_war` per trade side (`modeling/structural.py`). The player-season bench has its own rule, below. |
| Bench rule | Off-season bench (`modeling/bench.py`): effect = mean residual (bWAR minus calibrated Marcel) of the group under test minus that of matched stayers, within strata of projection band, age band, pitcher or hitter, and season, weighted by the tested group's count. Standard error by player-cluster bootstrap. Blocks 2011-14, 2015-18, 2019-22, 2023-25 stand in for folds (sign in the predicted direction in at least 3). Same alpha and budget as fold tests. Confirmation: mover-seasons from 2026 on. |
| Model to beat | The structural model (S0 in r65/r66). The median null (MAE) is reported beside it. |
| Metric | Paired per-side CRPS gain over S0 (`metrics.crps_empirical`), pooled across folds. |
| Folds | Expanding window, test seasons 2014, 2015, 2016, 2017, training on trade seasons from 2010 up to the test season. Same as r65/r66. |
| Known leak | Training sides' T..T+5 windows overlap the test seasons' calendar years. A T+5 target cannot be embargoed before 2018; results are read with that caveat. |
| Test budget | 20 scored fold tests per calendar year, across all questions. A failed or crashed run still counts. |
| Fold bar | Per-test alpha = 0.05 / 20 = 0.0025, so the one-sided interval on the pooled gain must clear zero at that level, and the spec must improve at least 3 of the 4 folds. The cutoff is a one-sided t, with degrees of freedom set by how unevenly the clusters move the gain, and the error is the larger of the cluster bootstrap and the leave-one-cluster-out error. A question resting on 8 or fewer clusters can hardly pass: 9 of 150 simulated runs did at a true effect of one cluster SD. |
| 2018-2021 holdout | Already used (scored twice). Reported, never confirming. No question may spend it. |
| Confirmation | Sealed cohorts only: trade sides from 2022 on (first readable after the 2027 season), mover-seasons from 2026 on for the bench. Opened by Rob once a year; one look per question. |
| Seal scope | The trade seal covers the players, not just the target (Rob, 2026-11-29): any season inside the T..T+5 window of a 2022+ trade side is left out of every bench too (`bench.TRADE_SEAL_FROM`). |
| Who scores | The registry runner, through `registry.score(conn, question, split, script)`. The script supplies rows and a gain function; the registry computes the gain, its error and the folds, and stores a hash. A bench question files `"instrument": "bench"`, otherwise the trade seasons apply. A number that did not come from a logged run does not count. |
| Exposure on record | On 2026-12-16, `scripts/ti_c_forecast_eval.py` scored trades first played in 2022 and 2023 at two seasons out, outside the registry. Rob ruled on 2026-12-22 that it was not authorized. Its 2022 and 2023 results are void: they may not be cited, or used to choose or tune anything. The run's commit (`babf964`) kept the structural model and did not adopt ridge, so no model change rests on it. Those two classes have been partly seen (only seasons 3 to 5 have not), so they are reported apart and cannot confirm a claim alone. Clean confirmation starts with trades first played in 2024. |
| Never seen by anyone | Trades from the 2026 season on, judged on seasons from 2027: readable after 2028 at two seasons out, after 2031 at five. |
| Repeats | A spec identical to one already filed is refused. A variant is a new question and spends budget. |

### Learning from mistakes

| Item | Rule |
|---|---|
| Verdict | Once a question has a result, nothing new can be filed until it is concluded: `supported` (passed folds, awaits sealed data), `killed`, `confirmed` or `refuted`. |
| Cause | A killed or refuted question names one cause: `leak`, `underpowered`, `mechanism_wrong`, `data_error` or `chance`. Cause counts show which kind of mistake the lab keeps making; a cause that recurs is a rule to change, not a question to retry. |
| Lesson | Every verdict carries one sentence of what it taught, and may name the follow-up, which becomes a lead. |
| Grade | The scoreboard reports, per area, how many fold passes survived their sealed look. A low replication rate means the fold bar is too loose for that area. |

### Choosing what to research next

| Item | Rule |
|---|---|
| Areas | `talent_aging`, `club_context`, `contracts_prospects`. |
| Leads | Ideas wait in the backlog with a source: an exploration, a lesson, or Rob. Ranked least-tested area first, then oldest. |
| Exploration | Free and unbudgeted, but only on trade seasons 2013 and earlier, which are never a test fold, plus data that holds no outcome. It produces leads, never results. |
| Power check | A question states the gain its mechanism implies and the smallest gain the folds can detect, from a planted-effect check as in R-65. If the implied gain is below the detectable one, it is not filed: the budget is not spent on questions the folds cannot answer. |

The registry lives in `data/duckdb/registry.db` (`modeling/registry.py`), apart from
`trades.db`, so the daily refresh's write lock cannot block it.

---

**Version 1.0 header (kept for history):** adopted 2026-05-20; superseded the
informal ablation process (R-01 through R-56). Its fold design, holdout window
(2021-2024) and 0.975 credibility bar are replaced by the contract above.

This document is the **pre-registration template and methodology contract** for all
feature-credibility experiments conducted in this project. No experiment result may be
recorded as "confirmed" unless it was run under this protocol.

---

## Motivation

The ablation phase (R-01 to R-56) tested 56 feature variants on a single 2021-2024
holdout. All 56 saw the same test window before a decision was recorded, a textbook
case of researcher degrees of freedom. The multiple-comparisons exposure is
uncontrolled; any feature that looked good on this specific 4-year window is
capitalizing on chance by construction.

Three concrete pathologies identified:

| Pathology | Manifestation |
|---|---|
| Test-set contamination | Every CRPS check guides the next experimental decision |
| No multiple-comparisons control | 56 comparisons, 0 FDR corrections |
| n too small | kpct_delta n_test=77; per-fold walk-forward will drop below 30 |

---

## Standard: Walk-Forward Cross-Validation

All feature-credibility claims must be validated through walk-forward CV
(`modeling/v3_cv.py`) rather than single-split backtests.

### Split design

| Parameter | Value | Rationale |
|---|---|---|
| Split type | Expanding window | Matches production setting; no future-data leakage |
| Test window | 2 seasons | Enough trades per fold; preserves multiple folds |
| Minimum training seasons | 5 | Enough history for stable hierarchical priors |
| Step size | `test_window` (non-overlapping) | Independent test observations across folds |

**Practical fold counts (2026-05-20 data)**:

| Outcome | N folds | Note |
|---|---|---|
| war_delta | 5 | Full 2009-2023 trade history; multi-fold validation holds up |
| dollar_surplus | 5 | Same population as war_delta |
| xwoba_delta | 1 | Statcast era only (2015+); single-fold = temporal robustness check, not multi-fold confirmation |
| kpct_delta | 1 | Same as xwoba_delta; all kpct results remain exploratory by design |

For outcomes with only 1 sufficient fold, the confirmation bar reduces to credible-in-1/1-fold with consistent sign (trivially satisfied). This is better than the old standard (same 2021-2024 window used 56 times) but weaker than a true multi-fold result. All xwoba_delta and kpct_delta results should be annotated as **EXPLORATORY** regardless of walk-forward result until more Statcast history accumulates.

### Sample-size gates

| Outcome | Min n_test per fold | Note |
|---|---|---|
| war_delta | 100 | 2+ seasons of mid-season trades |
| xwoba_delta | 50 | Statcast era (2015+) limits history |
| kpct_delta | 30 | Small population; exploratory if any fold < 50 |
| dollar_surplus | 100 | Derived from war_delta; same population |

Folds below the gate are computed and reported but marked **INSUFFICIENT**. They
do **not** count toward confirmation.

### Single-fold credibility threshold

A feature is credible in a fold if **both** of:
1. 90% posterior CI excludes zero (`p05 > 0` or `p95 < 0`)
2. Directional mass of at least **97.5%** (stricter than the ablation-phase 95%)

### Confirmation threshold

A feature is **CONFIRMED** if **all three** of:
1. Credible in at least `K/N` sufficient folds (see table)
2. Sign (direction) is consistent across **every** credible fold
3. At least one sufficient fold exists

| Outcome | Min credible fraction K/N |
|---|---|
| war_delta | 3/4 (75%) |
| xwoba_delta | 2/3 (67%) |
| kpct_delta | 2/3 (67%) |
| dollar_surplus | 3/4 (75%) |

Features that fail confirmation are **EXPLORATORY**. They may inform future
pre-registered hypotheses but must not appear in production feature sets.

---

## Pre-Registration Template

Every experiment must have a record filed **before** the script is run.
Record in `wiki/trade-eval--decisions.md` as a new entry:

```
### D-NN: <Feature name>, <Outcome>

**Status:** PRE-REGISTERED  
**Filed:** YYYY-MM-DD  
**Script:** scripts/rNN_<name>.py  

**Hypothesis:**
- Feature: `<column_name>`
- Outcome: `<outcome>`
- Predicted direction: positive / negative
- Mechanistic rationale: [1-3 sentences explaining WHY this feature should move the outcome]

**Falsifiability criteria (pre-committed):**
- Confirmed if: credible in at least K/N sufficient folds with consistent sign (per EXPERIMENT_PROTOCOL.md)
- Exploratory if: credible in some folds but fails K/N or sign-consistency gate
- Null if: fails single-fold credibility in all sufficient folds

**Sample size expectation:**
- Estimated n_test per fold for this outcome: ~N
- Folds expected sufficient: N of M

**Confounds to consider:**
- [List any known confounds or collinear features]
```

After results:

```
**Result:** CONFIRMED / EXPLORATORY / NULL  
**Run date:** YYYY-MM-DD  
**Fold summary:** [paste walk-forward report header]  
**Action:** [what changes in feature sets / V3_OUTCOME_FEATURES]
```

---

## Decision to Include in Production

A feature graduates from CONFIRMED to the production feature set only after:

1. Walk-forward confirmation recorded in `decisions.md`
2. `V3_OUTCOME_FEATURES` updated in `v3.py`
3. `ALL_FEATURES` / bucket tuples in `v2/features.py` updated if applicable
4. A commit tagged `feat: confirm <feature> for <outcome> (D-NN)`

---

## Numerical Stability Requirements

The following safeguards are implemented in `modeling/v3.py` and must remain active:

1. **Training-only imputation.** Missing features in the test set are filled with the
   training set mean, not the global mean. Prevents test-data leakage in imputation.

2. **Feature winsorization.** Test features are clipped to `[training_mean +/- 5 * training_std]`
   before standardization. Prevents catastrophic linear extrapolation when the test period
   contains out-of-distribution feature values (e.g., a feature not present in the training
   era receives a zero/imputed value that is far from the training distribution).

These are not optional. Walk-forward folds with early training windows (2009-2013)
commonly produce test observations with extreme standardized feature values on
Statcast-era features (null, then imputed to a value far from the early-era distribution).

## What Does NOT Count as Evidence

| Practice | Why it fails |
|---|---|
| Single-split backtest on 2021-2024 holdout alone | Single window, already used for selection |
| CRPS improvement < 0.001 in isolation | No uncertainty bound; could be noise |
| Credible in 1/4 folds | Consistent with false-positive rate at 97.5% mass |
| Directional mass 95-97.4% | Below new single-fold bar |
| Sign flips between folds | Model can't decide which direction; exploratory only |
| kpct_delta credibility claimed as "confirmed" without exploratory caveat | n too small in any individual fold |

---

## Known Exploratory Findings (Pre-Protocol)

The following were claimed "credible" under the old single-split standard (R-01 to R-56)
and are **not confirmed** under this protocol until R-57 walk-forward validation completes:

**war_delta** (claimed credible, must re-validate):
- `receiver_acquired_player_quality`
- `receiver_acquired_player_avg_war_trajectory`
- `receiver_dev_fit_pitching`: **withdrawn** (a)
- `receiver_dev_fit_hitting`: **withdrawn** (a)
- `receiver_org_pitcher_k_jump_3yr`: **withdrawn** (a)
- `receiver_org_hitter_xwoba_jump_3yr`: **withdrawn** (a)
- `receiver_total_payroll`
- `receiver_tech_adoption_lead_years`: **withdrawn** (b)
- `receiver_alumni_network_score`: **withdrawn** (b)
- `receiver_acquired_milb_hit_quality`

**kpct_delta** (claimed credible, likely exploratory given n=77 test):
- `receiver_acquired_pitcher_k_trajectory`
- `receiver_alumni_network_score`: **withdrawn** (b)
- `receiver_tech_adoption_lead_years`: **withdrawn** (b)

**xwoba_delta** (claimed credible, must re-validate):
- `receiver_acquired_player_quality`
- `receiver_tech_adoption_lead_years`: **withdrawn** (b)
- `receiver_platoon_woba_diff`: **withdrawn** (a)
- `receiver_org_hitter_xwoba_jump_3yr`: **withdrawn** (a)

Withdrawn on 2026-12-21, so R-57 cannot confirm them as they stood:

- (a) The column held the season being predicted (fixed in `bfb6ca7`).
- (b) The column came from sources published after the trades. It has left the models (`16142a0`).

Any live trade score printed before `16142a0` used features that did not match the model's training
data. Production fits are now v3.3. A cached v3.2 fit is refused and must be retrained.

For the claims still standing, status changes to **CONFIRMED** or **EXPLORATORY** when R-57 completes.

---

## Review and Revision

This protocol may be revised only by filing a decision (D-NN) explaining what changed
and why. The bar for raising thresholds is low; the bar for lowering them is high.
