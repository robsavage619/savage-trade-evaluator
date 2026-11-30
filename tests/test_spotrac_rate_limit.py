"""Spotrac payroll fetch under CloudFront rate limiting (no network)."""

from __future__ import annotations

import httpx
import pytest

from savage_trade_evaluator.ingest import spotrac


def _client(statuses: list[int]) -> tuple[httpx.Client, list[int]]:
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        status = statuses[min(len(seen), len(statuses) - 1)]
        seen.append(status)
        return httpx.Response(status, text="<html></html>")

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_retries_through_429_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(spotrac.time, "sleep", waits.append)
    client, seen = _client([429, 429, 200])

    rows, _ = spotrac.fetch_team_payroll(client, "DET", 2013)

    assert seen == [429, 429, 200]
    assert rows == []
    assert len(waits) == 2 and waits[1] > waits[0]


def test_gives_up_after_max_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spotrac.time, "sleep", lambda _s: None)
    client, seen = _client([429])

    with pytest.raises(httpx.HTTPStatusError):
        spotrac.fetch_team_payroll(client, "DET", 2013)
    assert len(seen) == spotrac.MAX_429_RETRIES + 1


def test_incomplete_year_is_not_reported_as_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spotrac.time, "sleep", lambda _s: None)

    def boom(_client: httpx.Client, team: str, _season: int) -> tuple[list, dict]:
        request = httpx.Request("GET", "https://example.test")
        raise httpx.HTTPStatusError(
            "429", request=request, response=httpx.Response(429, request=request)
        )

    monkeypatch.setattr(spotrac, "fetch_team_payroll", boom)
    with pytest.raises(spotrac.SpotracIncompleteError, match="DET"):
        spotrac.ingest_year(2013, team_filter=("DET",))
