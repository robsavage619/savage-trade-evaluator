"""Hermetic tests for the dated trade ledger: swaps, cash, three clubs, later-named, corrections."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest

from savage_trade_evaluator.storage import trade_ledger as tl
from savage_trade_evaluator.storage.affiliate_parent import learn_parent_map
from savage_trade_evaluator.storage.schemas import DDL_STATEMENTS

SNAPSHOT = Path("/Users/robsavage/Documents/Trade-Intelligence/ti-20261216-1/snapshots/trades.db")
SNAP = "testsnap0001"
SD = (135, "San Diego Padres")
DOD = (119, "Los Angeles Dodgers")
SOX = (145, "Chicago White Sox")
ROY = (118, "Kansas City Royals")
HOU = (117, "Houston Astros")
OAK = (133, "Athletics")
MIA = (146, "Miami Marlins")
PHI = (143, "Philadelphia Phillies")
TB = (139, "Tampa Bay Rays")
NYY = (147, "New York Yankees")

Club = tuple[int, str] | None


def row(
    tid: int,
    leg: int,
    d: str,
    frm: Club,
    to: Club,
    pid: int | None,
    pname: str | None,
    desc: str | None,
    *,
    eff: str | None = None,
    source: str = "mlb-stats-api",
) -> dict[str, Any]:
    return {
        "transaction_id": tid,
        "leg_index": leg,
        "date": date.fromisoformat(d),
        "effective_date": date.fromisoformat(eff or d),
        "resolution_date": None,
        "description": desc,
        "from_team_id": frm[0] if frm else None,
        "from_team_name": frm[1] if frm else None,
        "to_team_id": to[0] if to else None,
        "to_team_name": to[1] if to else None,
        "player_id": pid,
        "player_name": pname,
        "season": int(d[:4]),
        "source": source,
        "ingested_at": None,
    }


def ledger(raw_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[int, list[dict[str, Any]]] = {}
    for r in raw_rows:
        by_id.setdefault(r["transaction_id"], []).append(r)
    legs: list[dict[str, Any]] = []
    for rows in by_id.values():
        legs.extend(tl.build_event_legs(rows, SNAP))
    return legs


def event(events: list[dict[str, Any]], eid: int) -> dict[str, Any]:
    return next(e for e in events if e["event_id"] == eid)


SWAP_DESC = "San Diego Padres traded RHP Pitcher One to Houston Astros for CF Prospect Two."
SWAP = [
    row(1, 0, "2018-07-27", SD, HOU, 11, "Pitcher One", SWAP_DESC),
    row(1, 1, "2018-07-27", HOU, SD, 22, "Prospect Two", SWAP_DESC),
]


def test_simple_swap_is_complete_with_both_sides() -> None:
    legs = ledger(SWAP)
    ev = event(tl.assemble(legs), 1)
    assert ev["status"] == "complete"
    assert ev["clubs"] == [117, 135]
    assert {(lg["from_club"], lg["to_club"], lg["player_id"]) for lg in legs} == {
        (135, 117, 11),
        (117, 135, 22),
    }
    assert all(lg["resolved"] and lg["asset_kind"] == "player" for lg in legs)


def test_cash_deal_keeps_cash_leg_with_unknown_amount() -> None:
    desc = "San Diego Padres traded RHP Sold Guy to Athletics for cash."
    legs = ledger(
        [
            row(2, 0, "2018-01-02", SD, OAK, 31, "Sold Guy", desc),
            row(2, 1, "2018-01-02", OAK, SD, None, None, desc),
        ]
    )
    cash = next(lg for lg in legs if lg["asset_kind"] == "cash")
    assert cash["resolved"] is True
    assert cash["missing_reason"] == "cash_amount_not_in_feed"
    assert (cash["from_club"], cash["to_club"]) == (133, 135)
    ev = event(tl.assemble(legs), 2)
    assert ev["status"] == "complete" and ev["has_cash"] is True


def test_three_club_deal_assigns_every_leg_and_infers_second_hop_id() -> None:
    desc = (
        "Chicago White Sox Traded 2B Jake Peter to Los Angeles Dodgers; "
        "Los Angeles Dodgers Traded cash, RHP Joakim Soria and LHP Luis Avilan "
        "to Chicago White Sox; "
        "Los Angeles Dodgers Traded SS Erick Mejia to Kansas City Royals "
        "and Kansas City Royals Traded RHP Joakim Soria to Los Angeles Dodgers."
    )
    legs = ledger(
        [
            row(3, 0, "2018-01-04", ROY, DOD, 465657, "Joakim Soria", desc),
            row(3, 1, "2018-01-04", DOD, SOX, None, None, desc),
            row(3, 2, "2018-01-04", DOD, SOX, 501593, "Luis Avilán", desc),
            row(3, 3, "2018-01-04", SOX, DOD, 656846, "Jake Peter", desc),
            row(3, 4, "2018-01-04", DOD, SOX, None, None, desc),
            row(3, 5, "2018-01-04", DOD, ROY, 625510, "Erick Mejia", desc),
        ]
    )
    ev = event(tl.assemble(legs), 3)
    assert ev["clubs"] == [118, 119, 145]
    assert sorted(lg["asset_kind"] for lg in legs) == ["cash"] + ["player"] * 5
    second = next(lg for lg in legs if "player_id_inferred_second_hop" in lg["quality_flags"])
    assert (second["player_id"], second["from_club"], second["to_club"]) == (465657, 119, 145)
    assert ev["status"] == "complete"


def test_blank_name_and_future_considerations_stay_visible_not_zero() -> None:
    desc = "San Diego Padres traded RHP Kept Name and  to Houston Astros for Future Considerations."
    legs = ledger(
        [
            row(4, 0, "2019-05-01", SD, HOU, 41, "Kept Name", desc),
            row(4, 1, "2019-05-01", SD, HOU, None, None, desc),
            row(4, 2, "2019-05-01", HOU, SD, None, None, desc),
        ]
    )
    redacted = next(lg for lg in legs if "player_name_redacted" in lg["quality_flags"])
    assert redacted["resolved"] is False and redacted["player_id"] is None
    fut = next(lg for lg in legs if "future_considerations" in lg["quality_flags"])
    assert fut["asset_kind"] == "unknown" and fut["resolved"] is False
    ev = event(tl.assemble(legs), 4)
    assert ev["status"] == "partial"
    assert {"player_name_redacted", "future_considerations"} <= set(ev["reasons"])


def test_one_sided_move_is_unknown_return_and_non_mlb_pair_is_excluded() -> None:
    mex_desc = "Pericos de Puebla traded LHP Mex Guy to Leones de Yucatan."
    events = tl.assemble(
        ledger(
            [
                row(
                    5,
                    0,
                    "2021-11-19",
                    SD,
                    HOU,
                    51,
                    "Lone Guy",
                    "San Diego Padres traded RHP Lone Guy to Houston Astros.",
                ),
                row(
                    6,
                    0,
                    "2021-11-20",
                    (520, "Pericos de Puebla"),
                    (496, "Leones de Yucatan"),
                    61,
                    "Mex Guy",
                    mex_desc,
                ),
            ]
        )
    )
    assert (event(events, 5)["status"], event(events, 5)["exclusion_reason"]) == (
        "partial",
        "one_sided_return_unstated",
    )
    assert (event(events, 6)["status"], event(events, 6)["exclusion_reason"]) == (
        "excluded",
        "counterparty_not_mlb",
    )


def test_sentinel_player_id_zero_is_not_a_player() -> None:
    desc = "San Diego Padres traded RHP Sent Guy to Houston Astros for cash."
    legs = ledger(
        [
            row(7, 0, "2010-05-17", SD, HOU, 71, "Sent Guy", desc),
            row(7, 1, "2010-05-17", HOU, SD, 0, None, desc),
        ]
    )
    leg = next(lg for lg in legs if lg["leg_id"] == "7:1")
    assert leg["player_id"] is None and leg["asset_kind"] == "cash"
    assert "player_id_sentinel_not_positive" in leg["quality_flags"]


PTBNL_DESC = (
    "Miami Marlins traded Jonathan Villar to Houston Astros for Player To Be Named Later. "
    "Marlins acquired Griffin Conine to complete trade, 9/18/2020"
)


def _ptbnl_rows() -> list[dict[str, Any]]:
    return [
        row(8, 0, "2020-08-31", MIA, HOU, 542340, "Jonathan Villar", PTBNL_DESC),
        row(8, 1, "2020-08-31", HOU, MIA, None, None, PTBNL_DESC, eff="2020-09-18"),
    ]


def test_later_named_player_is_a_dated_new_version_not_an_edit() -> None:
    legs = ledger(_ptbnl_rows())
    assert sorted((lg["leg_id"], lg["version"]) for lg in legs) == [
        ("8:0", 1),
        ("8:1", 1),
        ("8:1", 2),
    ]
    before = next(lg for lg in tl.visible_legs(legs, "2020-08-31") if lg["leg_id"] == "8:1")
    after = next(lg for lg in tl.visible_legs(legs, "2020-09-18") if lg["leg_id"] == "8:1")
    assert before["asset_kind"] == "ptbnl" and before["player_name"] is None
    assert after["player_name"] == "Griffin Conine" and after["resolved"] is False
    assert event(tl.replay_as_of(legs, "2020-08-31"), 8)["reasons"] == ["ptbnl_unnamed"]
    assert event(tl.replay_as_of(legs, "2020-08-31"), 8)["terms_known_date"] == "2020-08-31"
    assert event(tl.replay_as_of(legs, "2020-09-18"), 8)["terms_known_date"] == "2020-09-18"


def test_correction_changes_replay_only_from_its_known_date() -> None:
    legs = ledger(SWAP)
    digest_before = tl.replay_digest(tl.replay_as_of(legs, "2018-08-15"))
    tl.correct_leg(legs, "1:1", "2018-09-01", "feed fixed player id", player_id=99)
    assert tl.replay_digest(tl.replay_as_of(legs, "2018-08-15")) == digest_before
    mid = next(lg for lg in tl.visible_legs(legs, "2018-08-31") if lg["leg_id"] == "1:1")
    late = next(lg for lg in tl.visible_legs(legs, "2018-09-01") if lg["leg_id"] == "1:1")
    assert (mid["player_id"], mid["version"]) == (22, 1)
    assert (late["player_id"], late["version"]) == (99, 2)
    assert "corrected" in late["quality_flags"]


def test_later_correction_cannot_silently_change_an_earlier_replay() -> None:
    legs = ledger(SWAP + _ptbnl_rows())
    as_of = "2020-08-31"
    snapshot = tl.replay_as_of(legs, as_of)
    digest = tl.replay_digest(snapshot)
    tl.correct_leg(legs, "8:0", "2020-12-01", "wrong club", to_club=118, to_club_basis="direct")
    tl.correct_leg(legs, "1:0", "2021-01-01", "id typo", player_id=12)
    assert tl.replay_digest(tl.replay_as_of(legs, as_of)) == digest
    assert tl.replay_as_of(legs, as_of) == snapshot
    assert tl.replay_digest(tl.replay_as_of(legs, "2021-02-01")) != digest


def test_duplicate_ids_collapse_to_one_deal_and_reconciliation_balances() -> None:
    desc = "Tampa Bay Rays traded RHP Colten Brewer to New York Yankees for cash."
    rows = [
        row(10, 0, "2023-03-30", TB, NYY, 605155, "Colten Brewer", desc),
        row(10, 1, "2023-03-30", NYY, TB, None, None, desc),
        row(11, 0, "2023-03-30", NYY, TB, None, None, desc),
        row(11, 1, "2023-03-30", TB, NYY, 605155, "Colten Brewer", desc),
    ]
    events = tl.assemble(ledger(rows + SWAP))
    assert event(events, 11)["duplicate_of"] == 10
    assert event(events, 11)["status"] == "excluded"
    table = tl.reconcile_by_year(events, {10: 2, 11: 2, 1: 2})
    assert tl.check_reconciliation(table) == []
    y2023 = next(r for r in table if r["year"] == 2023)
    assert (y2023["raw_event_ids"], y2023["duplicate_ids"], y2023["dedup_deals"]) == (2, 1, 1)


def test_retrosheet_multi_date_event_is_known_leg_by_leg() -> None:
    rows = [
        row(10000063753, 0, "2005-11-25", PHI, SOX, 123272, "Jim Thome", None, source="retrosheet"),
        row(
            10000063753,
            1,
            "2005-11-25",
            SOX,
            PHI,
            400023,
            "Aaron Rowand",
            None,
            source="retrosheet",
        ),
        row(
            10000063753,
            2,
            "2005-12-08",
            SOX,
            PHI,
            461829,
            "Gio Gonzalez",
            None,
            source="retrosheet",
        ),
    ]
    legs = ledger(rows)
    early = event(tl.replay_as_of(legs, "2005-11-30"), 10000063753)
    late = event(tl.replay_as_of(legs, "2005-12-31"), 10000063753)
    assert (early["n_legs"], late["n_legs"]) == (2, 3)
    assert late["n_leg_dates"] == 2 and late["deal_date"] == "2005-11-25"


def test_load_raw_reads_only_trade_rows_from_duckdb() -> None:
    conn = duckdb.connect(":memory:")
    conn.execute(next(s for s in DDL_STATEMENTS if "CREATE TABLE IF NOT EXISTS transactions" in s))
    conn.execute(
        "INSERT INTO transactions (transaction_id, leg_index, date, type_code, description, "
        "from_team_id, from_team_name, to_team_id, to_team_name, player_id, player_name, "
        "season, source) VALUES "
        "(1,0,'2018-07-27','TR','d',135,'San Diego Padres',117,'Houston Astros',"
        "11,'Pitcher One',2018,'t'),"
        "(2,0,'2018-07-28','SFA','x',NULL,NULL,117,'Houston Astros',12,'Other',2018,'t')"
    )
    raw = tl.load_raw(conn)
    assert list(raw) == [1]
    assert raw[1][0]["player_id"] == 11


# ---- affiliate-parent map (opt-in) ------------------------------------------------

TEX = (140, "Texas Rangers")
BUR = (420, "Burlington Bees")
HIC = (448, "Hickory Crawdads")
COMPANION_DESC = (
    "Texas Rangers Traded RHP Guillermo Moscoso to Oakland Athletics and "
    "Burlington Bees Traded RHP Ryan Kelly to Hickory Crawdads."
)


def _companion_rows() -> list[dict[str, Any]]:
    return [
        row(5, 0, "2011-01-08", BUR, HIC, 502462, "Ryan Kelly", COMPANION_DESC),
        row(5, 1, "2011-01-08", TEX, OAK, 446861, "Guillermo Moscoso", COMPANION_DESC),
    ]


def test_affiliate_legs_stay_unmapped_by_default() -> None:
    legs = tl.build_event_legs(_companion_rows(), SNAP)
    kelly = next(lg for lg in legs if lg["player_id"] == 502462)
    assert (kelly["from_club"], kelly["from_club_basis"]) == (None, "non_mlb")


def test_parent_map_maps_affiliate_legs_to_parent_clubs() -> None:
    pmap = {(2011, 420): 133, (2011, 448): 140}
    legs = tl.build_event_legs(_companion_rows(), SNAP, parent_map=pmap)
    kelly = next(lg for lg in legs if lg["player_id"] == 502462)
    assert (kelly["from_club"], kelly["to_club"]) == (133, 140)
    assert kelly["from_club_basis"] == "affiliate_parent"
    assert "club_via_affiliate_parent" in kelly["quality_flags"]
    assert "non_mlb_club_leg" not in kelly["quality_flags"]
    ev = event(tl.assemble(legs), 5)
    assert ev["status"] == "complete" and sorted(ev["clubs"]) == [133, 140]


def test_map_club_ignores_an_affiliate_missing_from_the_map() -> None:
    assert tl.map_club(420, "Burlington Bees", season=2011, parent_map={}) == (None, "non_mlb")
    assert tl.map_club(420, "Burlington Bees", season=2011, parent_map={(2011, 420): 133}) == (
        133,
        "affiliate_parent",
    )


@pytest.mark.skipif(not SNAPSHOT.exists(), reason="trade snapshot not on this machine")
def test_snapshot_2011_13_mapped_events_default_and_with_parent_map() -> None:
    conn = duckdb.connect(str(SNAPSHOT), read_only=True)
    raw = {k: v for k, v in tl.load_raw(conn).items() if v[0]["date"].year in (2011, 2012, 2013)}
    pmap = learn_parent_map(conn)
    bad = {"club_unmapped_leg", "counterparty_club_missing", "counterparty_not_mlb", "no_club_ids"}

    def mapped_by_year(parent_map: Any) -> dict[int, int]:
        events = tl.assemble(tl.visible_legs(tl.build_ledger(raw, "x", parent_map), "9999-12-31"))
        out = {2011: 0, 2012: 0, 2013: 0}
        for e in events:
            if not e.get("duplicate_of") and len(e["clubs"]) >= 2 and not bad & set(e["reasons"]):
                out[int(e["deal_date"][:4])] += 1
        return out

    assert mapped_by_year(None) == {2011: 65, 2012: 148, 2013: 160}
    assert mapped_by_year(pmap) == {2011: 142, 2012: 171, 2013: 185}
