"""Spotrac bonus pages: table parsing (no network)."""

from __future__ import annotations

from savage_trade_evaluator.ingest.spotrac_bonuses import parse_draft, parse_intl

_DRAFT = """<table><tbody><tr><td>1</td><td>1</td><td>HOU</td>
<td><a href="https://www.spotrac.com/mlb/player/_/id/14168/carlos-correa">Carlos Correa</a></td>
<td>SS</td><td>17.7</td><td>HS</td><td>PR Academy</td><td>$4,800,000</td>
<td>$7,200,000</td><td>$2,400,000</td></tr></tbody></table>"""

_INTL = """<table><tbody><tr><td>
<a href="https://www.spotrac.com/mlb/player/_/id/28154/yadier-alvarez">Yadier Alvarez</a>
LAD · SP</td><td>CUB</td><td>$16,000,000</td><td>$555,000</td><td>0.00%</td></tr>
<tr><td><a href="https://www.spotrac.com/mlb/player/_/id/1/x-y">X Y</a> NYM · OF</td>
<td>DOM</td><td>-</td></tr></tbody></table>"""


def test_draft_row() -> None:
    (row,) = parse_draft(2012, _DRAFT)
    assert (row["pick_number"], row["spotrac_id"], row["signed_bonus"], row["slot_bonus"]) == (
        1,
        14168,
        4_800_000,
        7_200_000,
    )


def test_intl_rows_keep_unknown_bonus_as_none() -> None:
    rows = parse_intl(2015, _INTL)
    assert rows[0] | {} == {
        "signing_year": 2015,
        "player_name": "Yadier Alvarez",
        "spotrac_id": 28154,
        "team": "LAD",
        "position": "SP",
        "country": "CUB",
        "bonus": 16_000_000,
        "source": "spotrac",
    }
    assert rows[1]["bonus"] is None and rows[1]["team"] == "NYM"
