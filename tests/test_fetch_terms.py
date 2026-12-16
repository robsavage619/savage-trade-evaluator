"""Decision D8: the FanGraphs and MLB Pipeline fetchers must not reach the network."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

import httpx
import pytest

from savage_trade_evaluator.ingest import (
    fangraphs_board,
    fangraphs_leaders,
    fangraphs_projections,
    mlb_pipeline,
)
from savage_trade_evaluator.ingest.terms import FetchNotAllowedError

FETCHES: dict[str, Callable[[], Any]] = {
    "projections": fangraphs_projections.ingest_all,
    "snapshot": lambda: fangraphs_projections.ingest_snapshot(
        None,  # type: ignore[arg-type]
        date(2026, 12, 16),
        "steamer",
        "bat",
    ),
    "leaders-year": lambda: fangraphs_leaders.ingest_year("bat", 2024, api_key="k"),
    "leaders-range": fangraphs_leaders.ingest_range,
    "scrape": lambda: fangraphs_leaders._firecrawl_scrape("u", "k"),
    "board": lambda: fangraphs_board.fetch_year(2024, refresh=True),
    "pipeline": mlb_pipeline.ingest,
    "scouting": lambda: mlb_pipeline.fetch_scouting(None, 1),  # type: ignore[arg-type]
}


@pytest.mark.parametrize("fetch", FETCHES.values(), ids=FETCHES.keys())
def test_every_fetch_is_refused_before_any_request(
    fetch: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*a: Any, **k: Any) -> Any:
        raise AssertionError("reached the network")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(httpx, "post", no_network)
    with pytest.raises(FetchNotAllowedError, match="D8"):
        fetch()
