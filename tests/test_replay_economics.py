"""Replay inputs, one replacement baseline, class price bands, and one deal priced by hand."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, cast

import duckdb
import numpy as np
import pandas as pd
import pytest

from savage_trade_evaluator.replay import data as D  # noqa: N812
from savage_trade_evaluator.replay import page, run
from savage_trade_evaluator.replay.cases import PEREZ
from savage_trade_evaluator.storage import trade_ledger
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS

pytest.importorskip("padres_analytics.study.rotation")
CUT = "2024-07-30"


# --- dated inputs ---


@pytest.fixture
def conn() -> duckdb.DuckDBPyConnection:
    """Two Padres starters: 1 is a regular with one bulk relief game, 2 left on the deal day."""
    c = duckdb.connect(":memory:")
    for ddl in DDL_STATEMENTS:
        c.execute(ddl)
    c.execute("CREATE TABLE teams (mlb_team_id INTEGER, bref_code TEXT, name TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS team_aliases (bref_code TEXT, mlb_team_id INTEGER)")
    c.execute("INSERT INTO teams VALUES (135, 'SDP', 'P'), (146, 'MIA', 'M')")
    c.execute("CREATE OR REPLACE VIEW bwar_player_seasons AS SELECT * FROM bwar_pitching")
    for pid in (1, 2):
        c.execute(
            "INSERT INTO chadwick_register (mlb_player_id, retro_id, name_first, name_last, source)"
            " VALUES (?, ?, 'P', ?, 't')",
            [pid, f"r{pid}", str(pid)],
        )
        c.execute(
            "INSERT INTO transactions (transaction_id, leg_index, date, type_code, to_team_id, "
            "player_id, player_name, season, source) "
            "VALUES (?, 0, '2024-01-05', 'SFA', 135, ?, 'x', 2024, 't')",
            [pid, pid],
        )
        for k in range(20):
            day = date(2024, 4, 1) + timedelta(days=6 * k + pid)
            c.execute(
                "INSERT INTO retrosheet_game_appearances (team, season, game_id, pitcher_id, "
                "is_reliever, n_batters_faced, source) VALUES ('SDN', 2024, ?, ?, FALSE, 24, 't')",
                [f"SDN{day:%Y%m%d}0", f"r{pid}"],
            )
    c.execute(
        "INSERT INTO retrosheet_game_appearances (team, season, game_id, pitcher_id, is_reliever, "
        "n_batters_faced, source) VALUES ('SDN', 2024, 'SDN202404300', 'r1', TRUE, 12, 't')"
    )
    _line(c, 1, "SDP", 1, g=33, ra=60)  # 21 of these are before the cutoff
    _line(c, 2, "SDP", 1, g=20, ra=80)
    _line(c, 1, "SDP", 1, g=30, ra=50, year=2023)
    return c


def _line(c: Any, pid: int, club: str, stint: int, *, g: int, ra: int, year: int = 2024) -> None:
    c.execute(
        "INSERT INTO bwar_pitching (bref_id, name_common, mlb_id, year_id, team_id, stint_id, "
        "lg_id, g, gs, ra, war_rep, source) "
        "VALUES (?, 'x', ?, ?, ?, ?, 'NL', ?, ?, ?, 1.0, 't')",
        [f"b{pid}", pid, year, club, stint, g, g, ra],
    )


def _inputs(c: Any) -> tuple[Any, ...]:
    hist = pd.DataFrame({"mlb_id": [1], "year_id": [2023], "gs": [30], "g": [30], "ip": [106.0]})
    s = D.starts_log(c, 2010, 2024, CUT)
    staff_, unsure = D.buyer_starters(c, s, 135, 2024, CUT)
    days = (date(2024, 3, 28), date(2024, 9, 29))
    taken = D.turns(s, 2024, cast(pd.Timestamp, pd.Timestamp(CUT)), days)
    return staff_.to_dict("records"), unsure, D.closed_lines(c, hist, 2024, CUT), taken.to_dict()


def test_a_later_club_change_moves_nothing_before_the_cutoff(conn) -> None:
    before = _inputs(conn)
    assert [r["starts"] for r in before[0]] == [20, 20]
    _line(conn, 2, "MIA", 2, g=9, ra=40)
    conn.execute(
        "INSERT INTO transactions (transaction_id, leg_index, date, type_code, from_team_id, "
        "to_team_id, player_id, player_name, season, source) "
        "VALUES (9, 0, '2024-07-30', 'TR', 135, 146, 2, 'x', 2024, 't')"
    )
    assert _inputs(conn) == before


def test_only_a_line_finished_before_the_cutoff_enters_the_rate(conn) -> None:
    closed = _inputs(conn)[2]
    # Pitcher 2 never pitched for the club again, but nobody knew that on the morning.
    assert closed == {}
    hist = pd.DataFrame({"mlb_id": [1], "year_id": [2023], "gs": [30], "g": [30], "ip": [106.0]})
    # The deal itself ends a traded pitcher's line; pitcher 1's season total still runs past it.
    assert D.closed_lines(conn, hist, 2024, CUT, (1, 2)) == {2: pytest.approx((80.0, 106.0))}
    conn.execute(
        "INSERT INTO retrosheet_game_appearances (team, season, game_id, pitcher_id, is_reliever, "
        "n_batters_faced, source) VALUES ('MIA', 2024, 'MIA202407280', 'r2', FALSE, 24, 't')"
    )
    _line(conn, 2, "MIA", 2, g=9, ra=40)  # already pitching for his next club
    assert set(D.closed_lines(conn, hist, 2024, CUT)) == {2}


def test_innings_and_turns_count_starts_only_and_a_regular_keeps_his_turns(conn) -> None:
    taken = pd.DataFrame(_inputs(conn)[3])
    s = D.starts_log(conn, 2010, 2024, CUT)
    fit = {"edges": [0.7, 0.95], "bands": [(0.1, 1.0)] * 3, "mean_share": 0.75}
    w = D.workload(s, taken, fit, 1, 2024, 0.24)
    assert w["ip_per_start"] == pytest.approx(24 * 0.24)  # the 12-batter relief game is not a start
    assert w["avail_mid"] > 0.6
    late = taken.assign(in_rotation=False)
    assert D.workload(s, late, fit, 1, 2024, 0.24)["avail_mid"] == 0.75


# --- one baseline ---


def _pitcher(name: str, ra9: float, share: float, ips: float, per_gap: float = 0.0) -> dict:
    return {
        "player_id": 0,
        "name": name,
        "ra9_forecast": ra9,
        "ra9_per_gap": per_gap,
        "ra9_by_season_weight": dict.fromkeys(D.SEASON_WEIGHTS, ra9),
        "ip_per_start": ips,
        "avail_low": share / 2,
        "avail_mid": share,
        "avail_high": 1.0,
        "starts_before_cutoff": 10,
        "season_line": None,
        "roster_state": "available",
        "roster_state_since": None,
        "weighted_ip": 0.0,
    }


def _staff(**kw: Any) -> dict[str, Any]:
    slot = _pitcher("Slot", 5.0, 0.5, 5.0)
    return {
        "season": 2024,
        "record_before_cutoff": {"w": 57, "l": 51, "played": 108},
        "games_remaining": 54,
        "league_starter_ra9_prior_season": 4.5,
        "replacement_gap_ra9": 0.9,
        "league_ip_per_start_prior_season": 5.0,
        "regulars": [slot],
        "slot_vacant": False,
        "bottleneck": slot,
        "internal_replacement": None,
        "not_available": [],
        "holder_not_on_record": [],
        **kw,
    }


def _target(ra9: float = 4.0, cheaper: float = 4.2) -> dict[str, Any]:
    t = _pitcher(PEREZ.player_name, ra9, 0.75, 6.0)
    return {**t, "hypothetical_cheaper_ra9": cheaper}


def test_runs_saved_by_hand() -> None:
    a = run.allocation_block(_staff(), _target())
    # 54 innings. Before: 27 at 5.0 and 27 at 5.4. After: 48.6 at 4.0 and 5.4 at 5.0.
    assert a["stand_pat"]["runs_allowed"] == pytest.approx((27 * 5.0 + 27 * 5.4) / 9, abs=1e-6)
    mid = a["target_scenarios"]["mid"]
    assert mid["runs_allowed"] == pytest.approx((48.6 * 4.0 + 5.4 * 5.0) / 9, abs=1e-6)
    assert mid["runs_saved"] == pytest.approx(6.6, abs=1e-6)


def test_the_real_next_arm_and_the_replacement_gap_both_move_runs_saved() -> None:
    a = run.allocation_block(_staff(), _target())
    assert len(set(a["runs_saved_by_replacement_gap"].values())) == len(run.GAP_SHARES)
    worse = _pitcher("Slot", 5.3, 0.5, 5.0)
    b = run.allocation_block(_staff(bottleneck=worse), _target())
    assert b["target_scenarios"]["mid"]["runs_saved"] > a["target_scenarios"]["mid"]["runs_saved"]
    # an arm with no history moves with the gap, not only the unnamed replacement
    rookie = _pitcher("Slot", 5.3, 1.0, 5.0, per_gap=0.9)
    c = run.allocation_block(_staff(bottleneck=rookie), _target())
    assert c["runs_saved_by_replacement_gap"][1.5] > c["runs_saved_by_replacement_gap"][0.5]


def test_the_cheaper_arm_differs_only_by_rate_and_the_printed_change_reverses_the_order() -> None:
    a = run.allocation_block(_staff(), _target())
    cheap = a["cheaper_hypothetical"]
    mid = a["target_scenarios"]["mid"]
    assert cheap["innings"]["hypothetical cheaper starter"] == mid["innings"][PEREZ.player_name]
    flip = a["ra9_change_reversing_order_vs_cheaper"]
    assert flip == pytest.approx(0.2)
    b = run.allocation_block(_staff(), _target(ra9=4.0 + flip + 0.01))
    assert b["target_scenarios"]["mid"]["runs_saved"] < b["cheaper_hypothetical"]["runs_saved"]


# --- price ---


def _deals(prices: list[float | None]) -> pd.DataFrame:
    n = len(prices)
    return pd.DataFrame(
        {
            "event_id": range(n),
            "receiver": "AAA",
            "date": pd.to_datetime([f"{2010 + i % 14}-07-20" for i in range(n)]),
            "season": [2010 + i % 14 for i in range(n)],
            "is_rental": True,
            "pitcher_share": 1.0,
            "acq_starter": True,
            "price_war": prices,
            "has_ptbnl": False,
            "mentions_pick": False,
            "price_missing_reason": [
                None if p is not None else "surrendered_legs_unresolved:1" for p in prices
            ],
            "n_unres_graded": 0,
            "n_unres_ungraded": [int(p is None) for p in prices],
        }
    )


def _wider(new: float | None, old: float | None, sign: int) -> bool:
    return new is None or (old is not None and sign * (new - old) >= -1e-12)


def test_losing_a_price_never_narrows_the_band() -> None:
    rng = np.random.default_rng(1)
    for _ in range(200):
        s = pd.Series(rng.gamma(1.0, 1.0, size=int(rng.integers(8, 60))))
        s[rng.random(len(s)) < rng.random() * 0.4] = np.nan
        a = run.class_band(s)
        if (at := s.first_valid_index()) is None:
            continue
        s[rng.choice(s.dropna().index) if rng.random() < 0.9 else at] = np.nan
        b = run.class_band(s)
        assert _wider(b["p10"], a["p10"], -1) and _wider(b["p90"], a["p90"], 1)
        assert not (a["p50"] is None and b["p50"] is not None)


def test_a_price_that_leaves_out_a_pick_is_only_a_minimum() -> None:
    s = pd.Series([0.1 * i for i in range(1, 13)])
    whole = run.class_band(s)
    part = run.class_band(s, pd.Series([i == 0 for i in range(12)]))
    assert part["n_priced"] == 11
    assert _wider(part["p10"], whole["p10"], -1) and _wider(part["p90"], whole["p90"], 1)
    assert run.class_band(s, pd.Series([i < 3 for i in range(12)]))["p50"] is None


def test_the_range_holds_the_true_band_whatever_the_unplaced_deals_were() -> None:
    rng = np.random.default_rng(2)
    keys = {0.1: ("p10", "p10"), 0.5: ("p50_low", "p50_high"), 0.9: ("p90", "p90")}
    narrowed = 0
    for _ in range(300):
        s = pd.Series(rng.gamma(1.0, 1.0, size=int(rng.integers(12, 60))))
        ours = rng.random(len(s)) < 0.7
        placed = ours & (rng.random(len(s)) < 0.8)
        maybe = ~placed & (ours | (rng.random(len(s)) < 0.5))
        no = pd.Series(False, s.index)
        out = run.membership_range(s.loc[placed], no.loc[placed], s.loc[maybe], no.loc[maybe])
        if out["p10"] is None:
            continue
        for q, (lo, hi) in keys.items():
            truth = float(np.quantile(s[ours], q))
            assert q == 0.9 or out[lo] <= truth
            assert q == 0.1 or out[hi] >= truth
        lost = rng.choice(np.flatnonzero(placed))
        placed[lost], maybe[lost] = False, True
        after = run.membership_range(s.loc[placed], no.loc[placed], s.loc[maybe], no.loc[maybe])
        if after["p10"] is not None:
            narrowed += after["p10"] > out["p10"] or after["p90"] < out["p90"]
    assert narrowed == 0


def test_a_thin_class_has_no_band() -> None:
    assert run.class_band(pd.Series([0.3]))["p50"] is None
    assert run.class_band(pd.Series([0.3] * 9))["p90"] is None
    assert run.class_band(pd.Series([0.1 * i for i in range(1, 13)]))["p50"] == pytest.approx(0.65)


CTX = {"desc": {}, "model_version": "t", "training_cutoff": "2024-01-01", "surrendered_text": []}


def _record(prices: list[float | None], case: Any = PEREZ) -> dict[str, Any]:
    st, tgt = _staff(), _target()
    alloc = run.allocation_block(st, tgt)
    rules = run.rules_block(case, st)
    fut = run.future_block(case, st, tgt, 2024)
    price = run.price_block(case, {**CTX, "deals": _deals(prices)}, "snap", 1)
    band = price["band"] if price["status"] == "priced" else run.NO_BAND
    ceiling = run.ceiling_block(case, alloc, fut, band, verdict=rules["transaction"])
    sal = dict.fromkeys(case.surrendered_ids, 900_000)
    return {
        "case": case.key,
        "label": case.label,
        "snapshot_id": "snap",
        "version": "t",
        "substitution": None,
        "validity": {"assumptions": ["he belongs to PIT"]},
        "control_usability": {"usable_as_control": None, "reasons": []},
        "ledger": {
            "deal_date": case.deal_date,
            "status": "complete",
            "player_leg": {"to_club": case.buyer.mlb_id, "from_club": case.seller.mlb_id},
        },
        "staff": st,
        "target_rate": tgt,
        "rate_fit": {"k_ip": 900.0, "prior_gap": 0.75},
        "allocation": alloc,
        "future": fut,
        "rules": rules,
        "economics": run.econ_block(case, ("2024-04-02", "2024-09-28"), sal),
        "season_end_cash_payroll_usd": None,
        "store_gaps": [],
        "price": price,
        "ceiling": ceiling,
        "switch_point": run.case_switch_point(case, alloc, fut, rules["transaction"]),
        "retrospective": {"rows": []},
    }


def test_the_page_renders_without_a_price_and_gives_no_break_even() -> None:
    rec = _record([0.3])
    text = page.render(rec)
    assert "maximum price is not estimable" in text and "At the class price" not in text
    assert "break_even_weight_vs_stand_pat" not in rec["ceiling"]
    assert text.index("CONDITIONAL") < text.index("Labels:")
    most_missing = _record([*[0.5] * 7, *[None] * 17])
    assert most_missing["price"]["status"] == "unpriced"


def test_denied_consent_blocks_the_ceiling() -> None:
    rec = _record([0.1 * i for i in range(1, 13)], replace(PEREZ, no_trade_record="denied"))
    assert rec["ceiling"]["status"] == "blocked"
    assert "by_workload" not in rec["ceiling"]
    assert "could not be made" in page.render(rec)


def test_the_switch_point_is_what_the_unknowns_must_add_up_to() -> None:
    out = run.switch_point(
        {"wins": (0.4, 0.7), "cash": (-0.2, -0.2), "prospect": None}, {"cheaper": (0.0, 0.3)}
    )
    # worst: 0.4 - 0.2 - 0.3; best: 0.7 - 0.2 - 0.0
    assert out["margin"] == pytest.approx([-0.1, 0.5])
    assert out["unknown_must_add"] == pytest.approx([-0.5, 0.1])
    assert (out["status"], out["unknown"]) == ("open", ["prospect"])
    assert run.switch_point({"wins": (0.4, 0.7)}, {"cheaper": (0.0, 0.3)})["status"] == "trade"
    assert run.switch_point({"wins": (0.1, 0.2)}, {"cheaper": (0.3, 0.4)})["status"] == "no_trade"


def test_an_unknown_alternative_never_counts_for_the_trade() -> None:
    out = run.switch_point({"wins": (5.0, 6.0)}, {"other offer": None})
    assert (out["status"], out["unknown"]) == ("open", [])
    assert out["unknown_rivals"] == ["other offer"]
    assert out["unknown_rival_wins_above"] == [5.0, 6.0]
    # it already loses to one that is known, and an unknown one cannot rescue it
    lost = run.switch_point({"wins": (0.1, 0.2)}, {"cheaper": (0.3, 0.4), "other offer": None})
    assert lost["status"] == "no_trade"


def test_a_range_from_high_to_low_is_refused() -> None:
    with pytest.raises(ValueError, match="low to high"):
        run.switch_point({"wins": (3.0, 2.0)}, {})
    with pytest.raises(ValueError, match="low to high"):
        run.switch_point({"wins": (2.0, 3.0)}, {"cheaper": (1.0, 0.0)})


def test_a_historical_case_names_its_unknowns_and_decides_nothing() -> None:
    rec = _record([0.3])
    assert rec["switch_point"]["status"] == "open"
    assert {"players given up", "playoff odds"} <= set(rec["switch_point"]["unknown"])
    assert "not counted as zero: players given up" in page.render(rec)


def test_only_outgoing_40_man_players_open_a_spot() -> None:
    case = replace(PEREZ, no_trade_record="granted")
    st = _staff()
    v = run.rules_block(case, st)["transaction"]
    assert v["status"] == "unknown" and "40-man capacity" in v["reasons"][0]
    assert run.rules_block(case, st, [815858])["transaction"]["status"] == "feasible"


def test_a_fully_specified_deal_is_priced_to_the_dollar_from_both_sides() -> None:
    case = replace(
        PEREZ,
        no_trade_record="granted",
        salary_usd={2024: 12_000_000},
        aav_usd=12_000_000,
        retained_usd={2024: 3_000_000},
        tax_payroll_usd={PEREZ.buyer.mlb_id: 236_000_000, PEREZ.seller.mlb_id: 90_000_000},
        cbt_seasons_over={PEREZ.buyer.mlb_id: 2, PEREZ.seller.mlb_id: 0},
    )
    rec = _record([0.1 * i for i in range(1, 13)], case)
    buyer, seller = rec["economics"]["actual_shape"]
    # a third of the season left: 4.0M salary, 1.0M kept by the seller, 0.3M sent back
    assert buyer["cash_delta_usd"] == 2_700_000 and seller["cash_delta_usd"] == -2_700_000
    assert buyer["tax_payroll_usd"] == 238_700_000 and seller["tax_payroll_usd"] == 87_300_000
    # third year over: 50 percent of 1.7M, and the rate would have reset without the deal
    assert buyer["incremental_tax_usd"] == 850_000 and buyer["reset_prevented"]
    assert seller["incremental_tax_usd"] == 0
    c = rec["ceiling"]
    assert c["wins_now_exact"] == pytest.approx(0.66, abs=1e-6)
    assert c["break_even_weight_vs_stand_pat"] == round(0.65 / 0.66, 2)
    assert rec["price"]["band"]["p90"] == pytest.approx(1.1)
    text = page.render(rec)
    assert "$850,000" in text and "would have reset" in text


def test_subsequent_war_adds_a_pitchers_hitting_to_his_pitching() -> None:
    c = duckdb.connect(":memory:")
    c.execute(
        "CREATE TABLE bwar_player_seasons AS SELECT * FROM (VALUES "
        f"({PEREZ.player_id}, 'x', 2024, 'SDP', 2, 'B', 10, -0.1), "
        f"({PEREZ.player_id}, 'x', 2024, 'SDP', 2, 'P', 10, 1.0)) "
        "t(mlb_id, name_common, year_id, team_id, stint_id, role, g, war)"
    )
    c.execute(
        f"CREATE TABLE bwar_pitching AS SELECT {PEREZ.player_id} mlb_id, 2024 year_id, "
        "'SDP' team_id, 10 gs, 20 ra"
    )
    assert [r["war"] for r in run.retrospective(c, PEREZ)] == [0.9]


def test_the_deal_is_read_as_it_stood_on_its_day(tmp_path) -> None:
    text = (
        "Pittsburgh Pirates traded LHP Martín Pérez to San Diego Padres for LHP Ronaldys Jimenez."
    )
    day = date.fromisoformat(PEREZ.deal_date)

    def row(leg: int, pid: int, name: str, frm: Any, to: Any) -> dict[str, Any]:
        return {
            "transaction_id": PEREZ.event_id, "leg_index": leg, "date": day, "effective_date": day,
            "resolution_date": None, "description": text, "from_team_id": frm.mlb_id,
            "from_team_name": None, "to_team_id": to.mlb_id, "to_team_name": None,
            "player_id": pid, "player_name": name, "season": 2024, "source": "t",
            "ingested_at": None,
        }  # fmt: skip

    legs = trade_ledger.build_event_legs(
        [
            row(0, PEREZ.player_id, "Martín Pérez", PEREZ.seller, PEREZ.buyer),
            row(1, PEREZ.surrendered_ids[0], "Ronaldys Jimenez", PEREZ.buyer, PEREZ.seller),
        ],
        "snap",
    )
    later = {**legs[0], "version": 2, "known_date": "2025-03-01", "to_club": 147}
    path = tmp_path / "ledger_legs.jsonl"
    path.write_text("\n".join(json.dumps(x, default=str) for x in [later, *legs]))
    led = run.ledger_block(PEREZ, tmp_path, "snap")
    assert led["player_leg"]["to_club"] == PEREZ.buyer.mlb_id
    assert len(led["legs"]) == 2 and led["visible_before_deal_day"] == 0
