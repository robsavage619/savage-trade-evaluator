"""Whether a proposed trade could happen on its date, and when control of each player ends.

One check for every path that values a trade (CLI, scenario engine, replay). It runs before any
number is computed and answers, from rows dated before the trade:

* who the player is, and which club holds him (``storage.rights_holder``);
* whether trades were open. The July deadline moved by season. Through 2018 a deal after it
  needed waivers; since 2019 it is barred for anyone who has been on a 40-man roster that season,
  until the day after the World Series;
* the last season of control. When the evidence does not fix it, every plausible last season is
  returned, and the caller values the deal once per end.

A contradiction refuses the trade. Missing evidence is an assumption, printed with the answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING

from savage_trade_evaluator.modeling.ti_price import TRADE_DEADLINES
from savage_trade_evaluator.rules import control_evidence, rights, transactions
from savage_trade_evaluator.storage import rights_holder
from savage_trade_evaluator.storage.affiliate_parent import club_of, learn_parent_map

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import duckdb

    from savage_trade_evaluator.storage.affiliate_parent import ParentMap

WINDOW = 5  # seasons after the trade season that the captured-WAR window covers
WAIVER_ERA_END = 2018
WORLD_SERIES_END = {
    2010: "2010-11-01", 2011: "2011-10-28", 2012: "2012-10-28", 2013: "2013-10-30",
    2014: "2014-10-29", 2015: "2015-11-01", 2016: "2016-11-02", 2017: "2017-11-01",
    2018: "2018-10-28", 2019: "2019-10-30", 2020: "2020-10-27", 2021: "2021-11-02",
    2022: "2022-11-05", 2023: "2023-11-01", 2024: "2024-10-30", 2025: "2025-11-01",
}  # fmt: skip


class InvalidTradeError(ValueError):
    """The trade contradicts the record; ``reasons`` says how."""

    def __init__(self, reasons: tuple[str, ...]) -> None:
        """Keep the reasons as a tuple for the caller to print."""
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class ControlEnd:
    """Last season of control: one entry when known, else every plausible one."""

    ends: tuple[int, ...]
    basis: str

    @property
    def known(self) -> bool:
        """Whether the evidence fixes one last season."""
        return len(self.ends) == 1


@dataclass(frozen=True)
class TradeCheck:
    """Result of :func:`check_trade`.

    Attributes:
        status: ``refused``, ``unverified`` (something is assumed) or ``valid``.
        refusals: What contradicts the trade.
        assumptions: What the answer takes as given.
        control: Last season of control per player.
    """

    status: str
    refusals: tuple[str, ...]
    assumptions: tuple[str, ...]
    control: dict[int, ControlEnd] = field(default_factory=dict)


def _names(conn: duckdb.DuckDBPyConnection, ids: list[int]) -> dict[int, str]:
    q = ",".join(str(int(i)) for i in ids)
    rows = conn.execute(
        f"""SELECT mlb_player_id, full_name, 0 FROM mlb_people WHERE mlb_player_id IN ({q})
            UNION ALL
            SELECT player_id, any_value(player_name), 1 FROM transactions
            WHERE player_id IN ({q}) GROUP BY 1
            ORDER BY 3 DESC"""
    ).fetchall()
    # The feed files a player to be named under id 0 with no name.
    return {int(i): str(n) for i, n, _ in rows if n and i > 0}


def _filed_trades(
    conn: duckdb.DuckDBPyConnection, ids: list[int], when: date, parent_map: ParentMap | None
) -> dict[int, set[tuple[int | None, int | None]]]:
    """(sending, receiving) club of each trade leg the feed files on ``when``, per player.

    Same-day relays, Rule 5 picks moved on, and trades filed the day after they took effect leave
    the holder read naming another club. The day's own trade leg settles who sent him.
    """
    rows = conn.execute(
        """SELECT player_id, from_team_id, to_team_id FROM transactions
           WHERE type_code = 'TR' AND player_id IN (SELECT unnest(?))
             AND (date = ? OR effective_date = ?)""",
        [ids, when, when],
    ).fetchall()
    out: dict[int, set[tuple[int | None, int | None]]] = {}
    if rows:
        pmap = learn_parent_map(conn) if parent_map is None else parent_map
        clubs = {r[0] for r in conn.execute("SELECT mlb_team_id FROM teams").fetchall()}
        for pid, a, b in rows:
            leg = (club_of(pmap, clubs, when.year, a), club_of(pmap, clubs, when.year, b))
            out.setdefault(pid, set()).add(leg)
    return out


def on_40man_this_season(conn: duckdb.DuckDBPyConnection, pid: int, when: date) -> bool:
    """Whether he had held a 40-man spot in ``when``'s season by that date.

    An MLB season line counts unless his contract was selected on or after ``when``, which means
    the line came later.
    """
    row = conn.execute(
        """SELECT
             (SELECT COUNT(*) FROM transactions WHERE player_id = ? AND year(date) = ?
                AND date < ? AND type_code IN ('SE', 'CU', 'OPT', 'DES')),
             (SELECT COUNT(*) FROM bwar_player_seasons WHERE mlb_id = ? AND year_id = ?),
             (SELECT COUNT(*) FROM transactions WHERE player_id = ? AND year(date) = ?
                AND date >= ? AND type_code = 'SE')""",
        [pid, when.year, when, pid, when.year, pid, when.year, when],
    ).fetchone()
    dated, lines, selected_later = row or (0, 0, 0)
    return bool(dated or (lines and not selected_later))


def market_window(when: date) -> tuple[str, str | None]:
    """Whether MLB clubs could trade 40-man players on ``when``: (state, deadline).

    State is ``open``, ``waivers`` (after the July deadline, through 2018), ``barred`` (after a
    single deadline, since 2019) or ``unknown`` (no recorded deadline for the season).
    """
    deadline = TRADE_DEADLINES.get(when.year)
    if deadline is None:
        return ("open" if when.month < 7 or when.month > 11 else "unknown"), None
    if when.isoformat() <= deadline or when.isoformat() > WORLD_SERIES_END[when.year]:
        return "open", deadline
    return ("waivers" if when.year <= WAIVER_ERA_END else "barred"), deadline


def control_end(
    conn: duckdb.DuckDBPyConnection,
    pid: int,
    when: date,
    signings: control_evidence.Signings,
    supplied: int | None = None,
) -> ControlEnd:
    """Last season of control for one player, from facts dated before ``when``.

    Args:
        conn: Open connection.
        pid: MLBAM id.
        when: Trade date.
        signings: ``control_evidence.load_signings`` output.
        supplied: A contract end the caller states; it wins over the record.
    """
    first = when.year + (when.month >= 11)
    if supplied is not None:
        return ControlEnd((supplied,), "supplied by the caller")
    signed = signings.get(pid, ())
    page = _contract_page(conn, pid, when)
    if page and not any(page[0] < day < when for day, _ in signed):
        return page[1]
    row = conn.execute(
        """SELECT (SELECT MAX(service_time) FROM spotrac_player_contracts
                   WHERE mlb_player_id = ? AND season = ? AND service_time > 0),
                  (SELECT COUNT(DISTINCT year_id) FROM bwar_player_seasons
                   WHERE mlb_id = ? AND year_id < ?)""",
        [pid, first, pid, first],
    ).fetchone()
    service, prior = row or (None, 0)
    return end_on_record(when, service, prior, signed)


def _contract_page(
    conn: duckdb.DuckDBPyConnection, pid: int, when: date
) -> tuple[date, ControlEnd] | None:
    """The end shown on his club's newest contract page seen by ``when``, or None.

    A page also covers extensions, which no signing row records. An option leaves the end open.
    """
    loaded = conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'bref_contract_years'"
    ).fetchone()
    if not loaded:
        return None
    rows = conn.execute(
        """SELECT p.as_of, y.season, y.kind, y.status_if_declined
           FROM bref_contract_players p JOIN bref_contract_years y USING (team_bref, as_of, bref_id)
           WHERE p.mlb_player_id = ? AND p.as_of <= ?
           QUALIFY p.as_of = MAX(p.as_of) OVER ()""",
        [pid, when],
    ).fetchall()
    first, horizon = when.year + (when.month >= 11), when.year + WINDOW
    held = [
        season
        for _, season, kind, declined in rows
        if kind in ("guaranteed", "arb", "pre_arb") or (kind == "option" and declined == "Arb")
    ]
    if max(held, default=0) < first or not any(kind == "fa" for _, _, kind, _ in rows):
        return None
    options = {s for _, s, kind, _ in rows if kind == "option" and s > max(held)}
    ends = tuple(sorted({min(s, horizon) for s in {max(held), *options}}))
    basis = f"club contract page of {rows[0][0]}" + (", with an option" if options else "")
    return rows[0][0], ControlEnd(ends, basis)


def end_on_record(
    when: date, service: float | None, prior: int, signings: Sequence[tuple[date, int]]
) -> ControlEnd:
    """Last season of control from facts already read.

    Args:
        when: Trade date.
        service: Service time entering the first season with the new club, or None.
        prior: MLB seasons before that one.
        signings: His (date signed, last season) pairs, of any date.
    """
    first = when.year + (when.month >= 11)
    horizon = when.year + WINDOW
    by_service = None
    if service is not None:
        days = int(service) * rights.DAYS_PER_YEAR + round((service - int(service)) * 1000)
        by_service = rights.project_rights(
            service_days_now=days,
            days_remaining=rights.DAYS_PER_YEAR,
            season=first,
            contract_end_season=first,
        ).control_through
    signed = [s for s in signings if s[0] < when and s[1] >= first]
    if signed:
        on = max(day for day, _ in signed)
        said = {last for day, last in signings if day == on}
        ends = {min(max(last, first, by_service or 0), horizon) for last in said}
        basis = f"free-agent contract signed {on}"
        if len(ends) > 1:
            basis += ", recorded with conflicting lengths"
        return ControlEnd(tuple(sorted(ends)), basis)
    if by_service is not None and by_service > first:
        return ControlEnd(
            (min(by_service, horizon),),
            f"{service:.3f} service years entering {first}, full accrual assumed",
        )
    if prior == 0:
        return ControlEnd((horizon,), "no MLB season yet: six years of control ahead")
    if by_service is None and prior < 6:
        # Prior seasons cap service, so control lasts at least this long; a partial season adds one.
        low = first + 5 - prior
        return ControlEnd(
            tuple(sorted({min(low, horizon), min(low + 1, horizon)})),
            f"{prior} earlier MLB seasons, service time not recorded",
        )
    return ControlEnd(
        tuple(range(first, horizon + 1)),
        "service reaches six years this season and no contract is on record",
    )


def check_trade(
    conn: duckdb.DuckDBPyConnection,
    *,
    receiver: str,
    sender: str,
    player_ids: list[int],
    when: date,
    contract_ends: Mapping[int, int] | None = None,
    hypothetical: bool = False,
    parent_map: ParentMap | None = None,
) -> TradeCheck:
    """Check one side of a trade: ``sender`` sends ``player_ids`` to ``receiver`` on ``when``.

    Args:
        conn: Open connection.
        receiver: Acquiring club, Baseball-Reference code.
        sender: Sending club, Baseball-Reference code.
        player_ids: MLBAM ids moving from ``sender`` to ``receiver``.
        when: Trade date.
        contract_ends: Last contract season per player, when the caller knows it.
        hypothetical: Value an offer that contradicts the holder or the deadline, and print that
            as an assumption. An unknown player and a same-club deal are still refused.
        parent_map: From ``learn_parent_map``, to share one map across many checks.

    Returns:
        A :class:`TradeCheck`.
    """
    refused: list[str] = []
    assumed: list[str] = []
    contradiction = assumed if hypothetical else refused
    if receiver == sender:
        refused.append(f"{receiver} is on both sides")
    names = _names(conn, player_ids)
    unknown = [p for p in player_ids if p not in names]
    refused += [
        f"no player has id {p}"
        if p > 0
        else "id 0 is the feed's placeholder for cash or a player to be named, not a player"
        for p in unknown
    ]
    known = [p for p in dict.fromkeys(player_ids) if p in names]
    if len(set(player_ids)) < len(player_ids):
        refused.append("a player is listed twice")
    clubs = {
        b: int(i) for i, b in conn.execute("SELECT mlb_team_id, bref_code FROM teams").fetchall()
    }
    codes: dict[int | None, str] = {i: b for b, i in clubs.items()}

    holders = rights_holder.holders(conn, known, when, parent_map=parent_map)
    holders = rights_holder.last_season_club(conn, holders, when)
    filed = _filed_trades(conn, known, when, parent_map)
    sent = {p for p in known if any(a == clubs.get(sender) for a, _ in filed.get(p, ()))}
    done = bool(known) and all(
        (clubs.get(sender), clubs.get(receiver)) in filed.get(p, ()) for p in known
    )
    by_date = assumed if done or hypothetical else refused
    for p in known:
        h = holders[p]
        who = f"{names[p]} ({p})"
        if h.state in ("unknown", "disputed"):
            assumed.append(f"{who} belongs to {sender} (record {h.state}: {h.evidence})")
        elif h.state == "inferred" and h.team_id == clubs.get(sender):
            assumed.append(f"{who} belongs to {sender}: inferred, he {h.evidence}")
        elif p in sent and (h.state, h.team_id) != ("held", clubs.get(sender)):
            was = codes.get(h.team_id, "no club") if h.team_id else "no club"
            assumed.append(
                f"{who} belongs to {sender}: the feed files his trade out of {sender} that day, "
                f"though its last earlier move left him with {was}"
            )
        elif h.state == "unsigned":
            contradiction.append(f"{who} is under no club's control since {h.date}")
        elif h.state == "inferred":
            contradiction.append(
                f"{who} is not known to be {sender}'s: no transaction says who holds him, and he "
                f"played for {codes.get(h.team_id, h.team_id)} last season (an inference; "
                "--hypothetical overrides it)"
            )
        elif h.team_id != clubs.get(sender):
            contradiction.append(
                f"{who} belongs to {codes.get(h.team_id, h.team_id)}, not {sender} (since {h.date})"
            )

    window, deadline = market_window(when)
    if window == "unknown":
        assumed.append(f"trades are open on {when}: no deadline is recorded for {when.year}")
    elif window != "open":
        rostered = [p for p in known if on_40man_this_season(conn, p, when)]
        if rostered and window == "waivers":
            assumed.append(f"waivers cleared: {when} is after the {deadline} deadline")
        elif rostered:
            listed = ", ".join(names[p] for p in rostered)
            by_date.append(
                f"after the {deadline} deadline, and on a 40-man roster this season: {listed}"
            )
    verdict = transactions.check_transaction(
        as_of=when.isoformat(), involves_40man_player=True, deadline=when.isoformat()
    )
    for reason in verdict.reasons:
        if reason.startswith("blocked"):
            by_date.append(reason.removeprefix("blocked: "))
        elif "R-" in reason:
            assumed.append(reason.removeprefix("unknown: "))

    signings = control_evidence.load_signings(conn)
    ends = {p: control_end(conn, p, when, signings, (contract_ends or {}).get(p)) for p in known}
    for p, c in ends.items():
        last = max(c.ends)
        if last < when.year + (when.month >= 11):
            refused.append(f"{names[p]} ({p}): control ended in {last}")
    status = "refused" if refused else "unverified" if assumed else "valid"
    return TradeCheck(status, tuple(refused), tuple(assumed), ends)


def default_date(season: int | None) -> date:
    """Trade date when none is given: today for this season, else January 1 of ``season``."""
    today = date.today()
    return today if season in (None, today.year) else date(int(season), 1, 1)


def current_clubs(
    conn: duckdb.DuckDBPyConnection, last_clubs: Mapping[int, str | None], when: date
) -> dict[int, str]:
    """Club holding each candidate on ``when``, dropping players no club holds.

    Args:
        conn: Open connection.
        last_clubs: Club he last appeared for, kept only where the record names no holder.
        when: Date of the offer.
    """
    codes = dict(conn.execute("SELECT mlb_team_id, bref_code FROM teams").fetchall())
    out: dict[int, str] = {}
    for p, h in rights_holder.holders(conn, last_clubs, when).items():
        club = codes.get(h.team_id) if h.state == "held" else last_clubs[p]
        if club and h.state != "unsigned":
            out[p] = club
    return out


def control_scenarios(control: Mapping[int, ControlEnd]) -> list[tuple[int, dict[int, int]]]:
    """One valuation per plausible end: (end season, last season of control per player).

    Known ends stay fixed; each unknown player takes the scenario season, held inside his own
    plausible range.
    """
    open_ends = sorted({e for c in control.values() if not c.known for e in c.ends})
    grid = open_ends or [max(e for c in control.values() for e in c.ends)]
    return [(g, {p: min(max(g, c.ends[0]), c.ends[-1]) for p, c in control.items()}) for g in grid]
