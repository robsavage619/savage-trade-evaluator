"""Worker C: dated labels, regressed-rate forecast, comparable prices (run ti-20261216-1)."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from typing import cast

import duckdb
import numpy as np
import pandas as pd

from savage_trade_evaluator.modeling import ti_eval, ti_forecast, ti_labels, ti_price
from savage_trade_evaluator.modeling.metrics import crps_empirical

AAA, BBB = 101, 102
SCRIPT = Path(__file__).parents[1] / "scripts" / "ti_c_price_eval.py"


def _conn() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(":memory:")
    c.execute(
        """CREATE TABLE trade_player_unified (trade_event_id BIGINT, leg_index INT, date DATE,
        trade_season INT, mlb_player_id INT, player_name VARCHAR, from_team_id INT,
        from_team_bref VARCHAR, from_team_name VARCHAR, to_team_id INT, to_team_bref VARCHAR,
        to_team_name VARCHAR, description VARCHAR, from_org_id INT, to_org_id INT)"""
    )
    c.execute(
        """CREATE TABLE transactions (transaction_id BIGINT, leg_index INT, date DATE,
        type_code VARCHAR, from_team_id INT, to_team_id INT, player_id INT, season INT)"""
    )
    c.execute("CREATE TABLE affiliate_parents (season INT, team_id INT, parent_id INT)")
    c.execute(
        """CREATE TABLE bwar_player_seasons (role VARCHAR, mlb_id INT, year_id INT,
        team_id VARCHAR, war DOUBLE, g INT)"""
    )
    legs = [
        # event 1: P1 BBB -> AAA (2015); event 2: back to BBB (2016); event 3: reunion (2018)
        (1, 0, "2015-07-01", 2015, 1, BBB, "BBB", AAA, "AAA", "deal"),
        (2, 0, "2016-08-01", 2016, 1, AAA, "AAA", BBB, "BBB", "deal"),
        (3, 0, "2018-07-01", 2018, 1, BBB, "BBB", AAA, "AAA", "deal; Player To Be Named Later"),
        # event 4: P2 never plays for AAA, P3 plays and is below replacement
        (4, 0, "2015-07-02", 2015, 2, BBB, "BBB", AAA, "AAA", "deal"),
        (4, 1, "2015-07-02", 2015, 3, BBB, "BBB", AAA, "AAA", "deal"),
    ]
    for e, i, d, s, p, f, fb, t, tb, desc in legs:
        c.execute(
            "INSERT INTO trade_player_unified VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [e, i, d, s, p, f"P{p}", f, fb, fb, t, tb, tb, desc, f, t],
        )
    c.execute(
        "INSERT INTO transactions VALUES (2, 0, '2016-08-01', 'TR', ?, ?, 1, 2016)", [AAA, BBB]
    )
    bw = [
        (1, 2015, "AAA", 2.0, 100),
        (1, 2016, "AAA", 1.0, 80),
        (1, 2017, "BBB", 3.0, 150),
        (1, 2018, "AAA", 2.0, 120),
        (1, 2019, "AAA", 1.0, 130),
        (3, 2015, "AAA", -0.5, 10),
    ]
    for p, y, t, w, g in bw:
        c.execute("INSERT INTO bwar_player_seasons VALUES ('B', ?, ?, ?, ?, ?)", [p, y, t, w, g])
    return c


def test_maturity_rule() -> None:
    assert ti_labels.mature_through(date(2018, 7, 31)) == 2017
    assert ti_labels.mature_through(date(2018, 11, 1)) == 2018
    assert ti_labels.season_complete(2017, date(2018, 1, 1))
    assert not ti_labels.season_complete(2018, date(2018, 7, 31))
    # Trades 2013-2017 cannot supply complete T+5 labels for a July 2018 decision.
    fs = np.array([2012, 2013, 2017])
    assert ti_labels.is_mature(fs, 5, date(2018, 7, 31)).tolist() == [True, False, False]


def test_sealed_trades_get_no_labels_and_never_mature() -> None:
    c = _conn()
    c.execute(
        "INSERT INTO trade_player_unified SELECT * REPLACE (9 AS trade_event_id, 0 AS leg_index,"
        " DATE '2022-07-01' AS date, 2022 AS trade_season, 3 AS mlb_player_id, 'P3' AS player_name)"
        " FROM trade_player_unified WHERE trade_event_id = 1"
    )
    c.execute("INSERT INTO bwar_player_seasons VALUES ('B', 3, 2022, 'AAA', 9.0, 99)")
    legs = ti_labels.add_labels(ti_labels.build_legs(c, 2010), c, horizon=5).set_index(
        "trade_event_id"
    )
    labels = [x for x in legs.columns if x.startswith(("same_club_war", "rights_"))]
    assert labels and legs.loc[9, labels].isna().all()
    assert legs.loc[[1, 2, 3, 4], labels].notna().all().all()
    first = np.array([2019, 2021, 2022, 2023])
    assert ti_labels.is_mature(first, 2, date(2026, 12, 1)).tolist() == [True, True, False, False]


def test_rights_label_stops_at_exit_and_same_club_label_double_counts_reunion() -> None:
    c = _conn()
    legs = ti_labels.add_labels(ti_labels.build_legs(c, 2010), c, horizon=5).set_index(
        ["trade_event_id", "leg_index"]
    )
    e1, e3 = legs.loc[(1, 0)], legs.loc[(3, 0)]
    assert e1["rights_war_5"] == 3.0  # 2015 and 2016 with AAA, then traded away
    assert e1["same_club_war_5"] == 6.0  # also picks up the 2018-19 reunion
    assert e1["same_club_war_dedup_5"] == 3.0  # the reunion belongs to event 3
    assert e3["rights_war_5"] == 3.0 and e3["same_club_war_5"] == 3.0
    assert bool(e3["has_ptbnl"]) and not bool(e1["has_ptbnl"])
    total_same = legs["same_club_war_5"].loc[[(1, 0), (3, 0)]].sum()
    total_dedup = legs["same_club_war_dedup_5"].loc[[(1, 0), (3, 0)]].sum()
    assert total_same - total_dedup == 3.0


def test_no_appearance_is_distinct_from_negative_war() -> None:
    c = _conn()
    legs = ti_labels.add_labels(ti_labels.build_legs(c, 2010), c, horizon=5).set_index(
        ["trade_event_id", "leg_index"]
    )
    never, bad = legs.loc[(4, 0)], legs.loc[(4, 1)]
    assert never["rights_appeared_5"] == 0 and never["rights_war_5"] == 0.0
    assert bad["rights_appeared_5"] == 1 and bad["rights_war_5"] == -0.5
    side = ti_labels.side_table(legs.reset_index(), 5)
    row = side[side["trade_event_id"] == 4].iloc[0]
    assert row["any_appeared"] == 1 and row["rights_war_5"] == -0.5


def _deals(n: int = 30) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    d = pd.DataFrame(
        {
            "event_id": np.arange(n),
            "date": pd.date_range("2018-01-01", periods=n, freq="30D"),
            "acq_war": rng.uniform(0, 5, n),
            "control_left_max": rng.integers(0, 6, n).astype(float),
            "pitcher_share": rng.integers(0, 2, n).astype(float),
            "deadline_gap_days": rng.uniform(-100, 100, n),
            "n_acq": 1.0,
        }
    )
    d["season"] = d["date"].dt.year
    d["price_war"] = 0.5 * d["acq_war"] + rng.normal(0, 0.1, n)
    return d


def test_comparables_use_only_earlier_priced_deals_and_show_every_exclusion() -> None:
    pool = _deals()
    pool.loc[3, "price_war"] = np.nan
    target = pool.iloc[20]
    est = ti_price.comparable_estimate(target, pool, k=6)
    assert est.n_comparables == 6
    assert all(cast("float", c["event_id"]) < 20 and c["event_id"] != 3 for c in est.comparables)
    assert est.exclusions["not_known_by_cutoff"] == 9  # deals 21..29
    assert est.exclusions["price_unresolved"] == 1
    assert est.p10 is not None and est.p50 is not None and est.p90 is not None
    assert est.p10 <= est.p50 <= est.p90
    assert est.p50_without_closest is not None and est.closest_effect is not None
    first, last = est.comparables[0]["distance"], est.comparables[-1]["distance"]
    assert cast("float", first) <= cast("float", last)


def test_too_few_comparables_returns_no_estimate_not_zero() -> None:
    pool = _deals()
    est = ti_price.comparable_estimate(pool.iloc[2], pool)
    assert est.p50 is None and est.missing_reason == "fewer_than_5_comparables"


def test_a_rule_for_rentals_is_told_apart_from_prices_rising_for_everyone() -> None:
    """Both worlds used to print the same kind of gap across agreements (A5-15)."""

    def deals(only_rentals: bool, factor: float, controlled: float = 1.0) -> pd.DataFrame:
        rng = np.random.default_rng(8)
        n = 400
        d = pd.DataFrame({
            "event_id": np.arange(n), "season": rng.choice([2018, 2019, 2023], n),
            "acq_war": rng.normal(2.5, 0.8, n), "control_left_max": rng.choice([0.0, 3.0], n),
            "pitcher_share": rng.choice([0.0, 1.0], n),
            "deadline_gap_days": -rng.integers(0, 30, n), "n_acq": 1.0,
        })  # fmt: skip
        d["date"] = pd.to_datetime(d["season"].astype(str) + "-07-15")
        d["price_war"] = 3 + 1.5 * d["acq_war"] + rng.normal(0, 0.6, n)
        hit = (d["season"] == 2023) & ((d["control_left_max"] == 0) | (not only_rentals))
        d.loc[hit, "price_war"] *= factor
        d.loc[(d["season"] == 2023) & (d["control_left_max"] > 0), "price_war"] *= controlled
        return d

    def read(d: pd.DataFrame) -> dict:
        target = d.iloc[0].copy()
        target["event_id"], target["season"], target["control_left_max"] = -1, 2024, 0.0
        target["date"] = pd.Timestamp("2024-07-30")
        out = ti_price.comparable_estimate(target, d).agreement
        assert out is not None
        return out

    everyone, rentals, nobody = (read(deals(*w)) for w in ((False, 1.3), (True, 1.3), (True, 1.0)))
    assert "both classes moved" in str(everyone["reading"])
    assert "this class moved more" in str(rentals["reading"])
    assert nobody["reading"] == "cannot tell"
    # Rentals fell a little while the other class rose a lot: not a move in rentals.
    assert read(deals(True, 0.85, 1.5))["reading"] == "cannot tell"
    assert ti_price.agreement_check(_deals().iloc[20], _deals()) is None  # too few deals


def test_epoch_flag_marks_cross_agreement_comparables() -> None:
    pool = _deals(60)
    t = pool.iloc[55].copy()
    est = ti_price.comparable_estimate(t, pool, k=10)
    t_epoch = ti_price.epoch_of(int(t["season"]))
    assert all(c["cross_agreement"] == (c["epoch"] != t_epoch) for c in est.comparables)
    only = ti_price.comparable_estimate(t, pool, k=10, same_epoch_only=True)
    assert all(not c["cross_agreement"] for c in only.comparables)


def test_tier_map_pools_thin_top_buckets_downward() -> None:
    rng = np.random.default_rng(1)
    board = pd.DataFrame(
        {
            "fv": [55] * 5 + [50] * 40 + [40] * 100,
            "war": np.r_[rng.normal(4, 1, 5), rng.normal(2, 1, 40), rng.normal(0.2, 0.2, 100)],
        }
    )
    m = ti_price.tier_map(board, min_n=30)
    assert m["fv55+"] == m["fv50"]  # five 55s borrow the 50s
    assert m["fv<=40"] < m["fv50"]
    assert ti_price.tier_map(board.iloc[0:0]) == {}


def test_leg_model_keeps_no_appearance_at_exact_zero_and_allows_negative_war() -> None:
    rng = np.random.default_rng(2)
    n = 600
    x = pd.DataFrame({c: rng.normal(size=n) for c in ti_forecast.FEATURES})
    x["is_pitcher"] = rng.integers(0, 2, n).astype(float)
    appears = x["g1_share"].to_numpy() > -0.3
    games = np.where(appears, rng.integers(10, 150, n), 0)
    war = np.where(appears, x["held_ctrl_war"].to_numpy() * 0.5 + rng.normal(0, 0.8, n), 0.0)
    assert (war < 0).any()
    model = ti_forecast.fit_legs(x, war, games.astype(float), 2)
    p, _, _ = ti_forecast.predict_legs(model, x)
    assert p[appears].mean() > p[~appears].mean() + 0.3
    side = np.arange(n) // 2
    draws, p_any = ti_forecast.side_draws(model, x, side, n // 2, np.random.default_rng(3))
    assert (draws < 0).any() and (draws == 0).any()
    assert np.all((p_any >= 0) & (p_any <= 1))
    sc = ti_forecast.scenario_table(model, x.iloc[[0]])
    assert sc["no_appearance"]["p50"] is None  # no WAR is attached to "did not play"
    total = sum(float(v["prob"]) for v in sc.values())  # type: ignore[arg-type]
    assert abs(total - 1.0) < 1e-9


def test_crps_rows_matches_the_tested_scalar_and_brier() -> None:
    rng = np.random.default_rng(4)
    y = rng.normal(size=50)
    s = rng.normal(size=(50, 200))
    assert abs(ti_eval.crps_rows(y, s).mean() - crps_empirical(y, s)) < 1e-12
    assert ti_eval.brier(np.array([1.0, 0.0]), np.array([1, 0])) == 0.0
    m, lo, hi = ti_eval.cluster_bootstrap_mean(np.arange(10.0), np.repeat(np.arange(5), 2), 200)
    assert lo <= m <= hi


def test_deadline_gap_uses_the_seasons_dated_deadline() -> None:
    d24, fb24 = ti_price.deadline_for(2024)
    assert (d24, fb24) == (pd.Timestamp("2024-07-30"), False)
    assert ti_price.deadline_gap_days(d24, d24) == 0
    assert ti_price.deadline_for(2020)[0] == pd.Timestamp("2020-08-31")
    assert ti_price.deadline_for(2016)[0] == pd.Timestamp("2016-08-01")


def test_deadline_outside_the_mapping_falls_back_to_july_31_and_is_flagged() -> None:
    assert ti_price.deadline_for(1999) == (pd.Timestamp("1999-07-31"), True)


def test_a_prospect_grade_is_never_from_the_year_of_the_deal() -> None:
    spec = importlib.util.spec_from_file_location("price_eval", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    deals = pd.Series(pd.to_datetime(["2013-01-10", "2013-07-30", "2013-12-10"]))
    assert mod.board_season(deals).tolist() == [2012, 2012, 2012]
