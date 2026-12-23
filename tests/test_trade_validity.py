"""The one trade check, on a small synthetic league."""

from __future__ import annotations

from datetime import date

import duckdb
import pytest

from savage_trade_evaluator.ingest import bref_contracts
from savage_trade_evaluator.modeling import structural
from savage_trade_evaluator.rules import trade_validity as tv
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS

VET, KID, FREE, GHOST = 1, 2, 3, 999


@pytest.fixture
def conn() -> duckdb.DuckDBPyConnection:
    """AAA (108) holds a signed veteran and a minor leaguer; BBB (109) has nobody."""
    c = duckdb.connect(":memory:")
    for ddl in DDL_STATEMENTS:
        c.execute(ddl)
    c.execute(
        "CREATE TABLE teams (mlb_team_id INTEGER, mlb_abbrev TEXT, bref_code TEXT, name TEXT)"
    )
    c.execute("CREATE TABLE IF NOT EXISTS team_aliases (bref_code TEXT, mlb_team_id INTEGER)")
    c.execute(
        "INSERT INTO teams (mlb_team_id, mlb_abbrev, bref_code, name) VALUES "
        "(108, 'AAA', 'AAA', 'A'), (109, 'BBB', 'BBB', 'B')"
    )
    moves = [
        ("2024-01-05", VET, "SFA", None, 108),
        ("2022-06-01", KID, "SGN", None, 108),
        ("2023-03-01", FREE, "SFA", None, 108),
        ("2023-11-02", FREE, "DFA", 108, None),
        ("2024-08-20", KID, "SE", None, 108),
        ("2024-06-01", 0, "TR", 109, 108),
    ]
    for i, (day, pid, code, frm, to) in enumerate(moves):
        c.execute(
            "INSERT INTO transactions (transaction_id, leg_index, date, type_code, from_team_id, "
            "to_team_id, player_id, player_name, season, source) "
            "VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?, 't')",
            [i, day, code, frm, to, pid, f"P{pid}" if pid else None, int(day[:4])],
        )
    c.execute(
        "CREATE OR REPLACE VIEW bwar_player_seasons AS SELECT * FROM (VALUES "
        + ", ".join(f"({VET}, {y}, 2.0, 'AAA', 1)" for y in range(2016, 2025))
        + f", ({KID}, 2024, 0.1, 'AAA', 1)) t(mlb_id, year_id, war, team_id, stint_id)"
    )
    c.execute(
        "CREATE TABLE mlb_free_agents (season INTEGER, mlb_player_id INTEGER, date_declared DATE, "
        "date_signed DATE, contract_years INTEGER, is_minor_league BOOLEAN, notes TEXT, kind TEXT)"
    )
    c.execute(
        "INSERT INTO mlb_free_agents (season, mlb_player_id, date_declared, date_signed, "
        "contract_years, is_minor_league, kind) "
        f"VALUES (2023, {VET}, '2023-11-02', '2024-01-05', 1, FALSE, 'free_agency')"
    )
    return c


def _check(c: duckdb.DuckDBPyConnection, *ids: int, **kw: object) -> tv.TradeCheck:
    args = {"receiver": "BBB", "sender": "AAA", "when": date(2024, 7, 30), **kw}
    return tv.check_trade(c, player_ids=list(ids), **args)  # type: ignore[arg-type]


def test_a_real_deal_is_valid_and_its_control_ends_with_the_contract(conn) -> None:
    r = _check(conn, VET)
    assert (r.status, r.refusals, r.assumptions) == ("valid", (), ())
    assert r.control[VET].ends == (2024,)


@pytest.mark.parametrize(
    ("ids", "kw", "why"),
    [
        ((GHOST,), {}, "no player has id 999"),
        ((VET, 0), {}, "placeholder for cash or a player to be named"),
        ((VET,), {"receiver": "AAA"}, "both sides"),
        ((VET,), {"receiver": "AAA", "sender": "BBB"}, "belongs to AAA, not BBB"),
        ((FREE,), {}, "under no club's control"),
        ((VET,), {"when": date(2024, 7, 31)}, "after the 2024-07-30 deadline"),
        ((VET,), {"when": date(2022, 1, 15)}, "frozen 2021-12-02"),
        ((VET, VET), {}, "listed twice"),
    ],
)
def test_contradictions_are_refused_with_the_reason(conn, ids, kw, why) -> None:
    r = _check(conn, *ids, **kw)
    assert r.status == "refused"
    assert any(why in x for x in r.refusals), r.refusals


def test_deadline_rules_moved_by_season_and_spare_players_off_the_40_man(conn) -> None:
    assert tv.market_window(date(2017, 8, 31)) == ("waivers", "2017-07-31")
    assert tv.market_window(date(2016, 8, 1)) == ("open", "2016-08-01")
    assert tv.market_window(date(2024, 8, 10))[0] == "barred"
    assert tv.market_window(date(2024, 10, 31))[0] == "open"
    # his contract was selected ten days later, so on August 10 he could still be traded
    assert _check(conn, KID, when=date(2024, 8, 10)).status == "valid"
    assert _check(conn, KID, when=date(2024, 8, 25)).status == "refused"


def test_a_hypothetical_prints_what_it_assumes_but_never_invents_a_player(conn) -> None:
    r = _check(conn, VET, receiver="AAA", sender="BBB", hypothetical=True)
    assert r.status == "unverified" and "belongs to AAA, not BBB" in r.assumptions[0]
    assert _check(conn, GHOST, hypothetical=True).status == "refused"


def test_unknown_end_gives_every_season_and_a_supplied_end_gives_one(conn) -> None:
    conn.execute("DELETE FROM mlb_free_agents")
    assert _check(conn, VET).control[VET].ends == tuple(range(2024, 2030))
    r = _check(conn, VET, contract_ends={VET: 2025})
    assert tv.control_scenarios(r.control) == [(2025, {VET: 2025})]


def test_scenarios_hold_each_player_inside_his_own_range() -> None:
    control = {
        1: tv.ControlEnd((2025,), ""),
        2: tv.ControlEnd((2024, 2025, 2026), ""),
        3: tv.ControlEnd((2026, 2027), ""),
    }
    assert tv.control_scenarios(control) == [
        (2024, {1: 2025, 2: 2024, 3: 2026}),
        (2025, {1: 2025, 2: 2025, 3: 2026}),
        (2026, {1: 2025, 2: 2026, 3: 2026}),
        (2027, {1: 2025, 2: 2026, 3: 2027}),
    ]


@pytest.mark.parametrize(
    ("when", "through", "seasons"),
    [("2024-07-01", 2024, 92 / 183), ("2024-07-01", 2026, 2 + 92 / 183), ("2024-12-01", 2026, 2.0)],
)
def test_value_stops_when_control_ends(conn, when, through, seasons) -> None:
    import pandas as pd

    legs = pd.DataFrame({"mlb_player_id": [VET], "date": [pd.Timestamp(when)]})
    f = structural.player_features(legs.assign(control_through=through), conn).iloc[0]
    assert f["held_ctrl_war"] == pytest.approx(2.0 * seasons)
    assert f["held_post_war"] == 0.0
    base = structural.player_features(legs, conn).iloc[0]
    assert base["held_post_war"] > 0  # the training sides' features are unchanged


def test_the_scorer_refuses_ids_and_histories_the_store_does_not_have(conn) -> None:
    conn.execute(
        "INSERT INTO mlb_people (mlb_player_id, full_name, mlb_debut_date, source) VALUES "
        "(50, 'Lost History', '2019-07-03', 't'), (51, 'Debutless', NULL, 't')"
    )
    structural.require_history(conn, [VET, KID, 51])
    with pytest.raises(ValueError, match="no player has id 999"):
        structural.require_history(conn, [VET, GHOST])
    with pytest.raises(ValueError, match="debuted 2019-07-03 but has no bWAR season"):
        structural.require_history(conn, [50])


def test_the_fit_refuses_a_half_loaded_season() -> None:
    c = duckdb.connect(":memory:")
    for t in ("bwar_batting", "bwar_pitching"):
        c.execute(
            f"CREATE TABLE {t} AS SELECT y AS year_id, p AS mlb_id FROM range(2010, 2015) a(y), "
            "range(100) b(p)"
        )
    structural.require_whole_seasons(c, 2010, 2014)
    c.execute("DELETE FROM bwar_pitching WHERE year_id = 2012 AND mlb_id % 2 = 0")
    with pytest.raises(ValueError, match=r"bwar_pitching is not loaded whole for \[2012\]"):
        structural.require_whole_seasons(c, 2010, 2014)


def _file(c: duckdb.DuckDBPyConnection, day: str, pid: int, frm: int, to: int, took: str) -> None:
    c.execute(
        "INSERT INTO transactions (transaction_id, leg_index, date, effective_date, type_code, "
        "from_team_id, to_team_id, player_id, player_name, season, source) "
        "VALUES (nextval('t_ids'), 0, ?, ?, 'TR', ?, ?, ?, 'x', 2024, 't')",
        [day, took, frm, to, pid],
    )


def test_a_trade_the_feed_files_that_day_is_conditional_not_refused(conn) -> None:
    conn.execute("CREATE SEQUENCE t_ids START 100")
    conn.execute("INSERT INTO teams (mlb_team_id, bref_code, name) VALUES (110, 'CCC', 'C')")
    # relay: AAA to BBB to CCC on one day; the holder read still says AAA
    _file(conn, "2024-07-01", VET, 108, 109, "2024-07-01")
    _file(conn, "2024-07-01", VET, 109, 110, "2024-07-01")
    relay = _check(conn, VET, sender="BBB", receiver="CCC", when=date(2024, 7, 1))
    assert relay.status == "unverified" and "last earlier move left him with AAA" in str(relay)
    # nobody filed CCC sending him that day
    assert _check(conn, VET, sender="CCC", receiver="AAA", when=date(2024, 7, 1)).refusals
    # a trade filed a day after it took effect, past the deadline, was still made
    _file(conn, "2024-08-26", KID, 108, 109, "2024-08-25")
    assert _check(conn, KID, when=date(2024, 8, 26)).status == "unverified"
    assert _check(conn, KID, sender="BBB", receiver="AAA", when=date(2024, 8, 26)).refusals


def test_a_silent_record_is_judged_by_last_seasons_club_and_says_so(conn) -> None:
    conn.execute("DELETE FROM transactions WHERE player_id = 1")
    conn.execute(
        "CREATE OR REPLACE VIEW bwar_player_seasons AS "
        "SELECT 1 AS mlb_id, 2023 AS year_id, 2.0 AS war, 'AAA' AS team_id, 1 AS stint_id"
    )
    conn.execute("INSERT INTO mlb_people (mlb_player_id, full_name, source) VALUES (1, 'V', 't')")
    right = _check(conn, VET)
    assert right.status == "unverified" and "inferred" in right.assumptions[0]
    wrong = _check(conn, VET, sender="BBB", receiver="AAA")
    assert wrong.status == "refused" and "an inference" in wrong.refusals[0]
    assert _check(conn, VET, sender="BBB", receiver="AAA", hypothetical=True).status == "unverified"


def test_a_rental_score_carries_its_known_bias(monkeypatch) -> None:
    import pandas as pd

    when = date(2024, 7, 30)
    row = pd.DataFrame([dict.fromkeys(structural.FEATURES, 1.0)])
    monkeypatch.setattr(structural, "hypothetical_legs", lambda *_: (row, "", when))
    monkeypatch.setattr(structural, "window_fit", lambda _: None)
    monkeypatch.setattr(structural, "unlike_training", lambda *_: None)
    monkeypatch.setattr(structural, "control_atoms", lambda *_: ())
    monkeypatch.setattr(structural, "export_params", lambda _: {})
    monkeypatch.setattr(structural, "side_atoms", lambda *_: ())
    monkeypatch.setattr(structural, "summarize_atoms", lambda *_: {"mean": 0.5})
    assert "WAR high" in structural.score_players([VET], when, {VET: 2024})["known_bias"]
    assert structural.score_players([VET], when, {VET: 2026})["known_bias"] is None


def test_two_lengths_for_one_signing_leave_the_end_open(conn) -> None:
    when, day = date(2017, 7, 27), date(2016, 12, 10)

    def ends(*last: int) -> tuple[int, ...]:
        return tv.control_end(conn, 1, when, {1: [(day, y) for y in last]}).ends

    assert ends(2018) == ends(2018, 2018) == (2018,)
    assert ends(2017, 2018) == ends(2018, 2017) == (2017, 2018)


def test_a_newer_contract_page_outranks_an_older_signing(conn) -> None:
    for ddl in bref_contracts.DDL:
        conn.execute(ddl)
    signings = {VET: [(date(2024, 1, 5), 2026)]}

    def page(as_of: str, *years: tuple[int, str, str | None]) -> None:
        conn.execute(
            "INSERT INTO bref_contract_players (team_bref, as_of, bref_id, mlb_player_id, "
            "player_name, source) VALUES ('AAA', ?, 'v', ?, 'V', 't')",
            [as_of, VET],
        )
        conn.executemany(
            "INSERT INTO bref_contract_years (team_bref, as_of, bref_id, season, kind, option_type,"
            " status_if_declined, raw_text) VALUES ('AAA', ?, 'v', ?, ?, ?, 'FA', '')",
            [(as_of, y, kind, option) for y, kind, option in years],
        )

    def ends(when: date) -> tuple[int, ...]:
        return tv.control_end(conn, VET, when, signings).ends

    page("2024-06-01", (2024, "guaranteed", None), (2028, "guaranteed", None), (2029, "fa", None))
    page("2025-06-01", (2025, "guaranteed", None), (2026, "option", "player"), (2027, "fa", None))
    assert ends(date(2024, 5, 30)) == (2026,)  # no page yet: the signing
    assert ends(date(2024, 7, 30)) == (2028,)  # an extension no signing row records
    assert ends(date(2025, 7, 30)) == (2025, 2026)  # his option leaves it open
    signings[VET].append((date(2025, 12, 1), 2029))
    assert ends(date(2026, 1, 5)) == (2029,)  # signed since the page
