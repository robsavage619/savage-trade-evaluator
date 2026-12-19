"""Corrections from the stream-4 audit of the labor-rule rows against the agreement text."""

from __future__ import annotations

from savage_trade_evaluator.rules import timeline


def _row(rid: str) -> dict:
    return timeline.by_id()[rid]


def test_type_ab_ladder_starts_with_the_2007_11_agreement():
    r = _row("R-2006-TYPEAB")
    assert r["effective_date"] == "2006-12-20"
    assert r["effective_season"] == 2007
    assert "30/50/60" in r["notes"]


def test_cbt_allocation_by_days_is_not_new_in_2022():
    r = _row("R-2022-CBT-ALLOC")
    assert "AAV" in r["provision"] and "true-up" in r["provision"]
    assert "2007" in r["notes"] and "by days" in r["notes"]


def test_1990_agreement_dates_split_effective_from_signing():
    r = _row("R-1990-BA")
    assert (r["effective_date"], r["signing_date"]) == ("1990-01-01", "1990-03-19")


def test_weak_rows_are_downgraded_and_flagged():
    assert _row("R-UNCH-ARB3")["confidence"] != "high"
    assert "1991" in _row("R-UNCH-ARB3")["provision"]
    assert _row("R-UNCH-10-5")["confidence"] != "high"
    for rid in ("R-2012-POOLS", "R-2022-PPI", "R-2003-CBT", "R-2007-CBT", "R-2022-QO"):
        assert "audit_caveat" in _row(rid)["quality_flags"], rid
    assert _row("R-2012-POOLS")["confidence"] == "low"
    assert _row("R-2022-PPI")["confidence"] == "low"
