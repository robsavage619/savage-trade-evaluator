"""FanGraphs Board parsing (no network)."""

from __future__ import annotations

import datetime as dt

from savage_trade_evaluator.ingest.fangraphs_board import _unwrap, parse_board


def test_birth_serial_and_one_row_per_player() -> None:
    row = {
        "PlayerId": "26288",
        "minorMasterId": "sa3011643",
        "playerName": "Adley Rutschman",
        "BirthDate": "35832",
        "FV_Current": 70,
        "Sign_Bonus": 8100000,
    }
    rows = parse_board(2022, [row, {**row, "FV_Current": 65}])
    assert len(rows) == 1
    assert rows[0]["birth_date"] == dt.date(1998, 2, 6)
    assert rows[0]["sign_bonus"] == 8_100_000


def test_unwrap_handles_html_wrapped_json() -> None:
    assert _unwrap('<pre>[{"PlayerId": "1"}]</pre>') == [{"PlayerId": "1"}]
