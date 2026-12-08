"""A payroll page for the wrong season must never be stored (no network)."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from savage_trade_evaluator.ingest import spotrac


def _client(title: str, seen: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text=f"<html><title>{title}</title></html>")

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_refuses_a_page_for_another_season() -> None:
    client = _client("2027 San Diego Padres Payroll Table", [])

    with pytest.raises(spotrac.SpotracIncompleteError, match="2027"):
        spotrac.fetch_team_payroll(client, "SDP", 2026)


def test_refuses_a_page_with_no_season_in_its_title() -> None:
    client = _client("Just a moment...", [])

    with pytest.raises(spotrac.SpotracIncompleteError):
        spotrac.fetch_team_payroll(client, "SDP", 2026)


def test_current_season_is_requested_by_year() -> None:
    year = datetime.now(UTC).year
    seen: list[str] = []
    client = _client(f"{year} San Diego Padres Payroll Table", seen)

    spotrac.fetch_team_payroll(client, "SDP", year)

    assert seen[0].endswith(f"/_/year/{year}")
