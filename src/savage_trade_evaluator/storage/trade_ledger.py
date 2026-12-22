"""Dated ledger of trade events and legs reconstructed from raw ``transactions`` rows.

One raw row is one *leg*. A leg is a player, cash, a pick, an international slot, a
player to be named later, an undisclosed "future consideration" or something we could
not identify. Rows without a player id are kept and classified from the free-text
description; they are never dropped and never read as zero.

Dates are kept apart on purpose:

* ``known_date`` is the earliest date the leg can be verified from the record. For the
  MLB feed it is the recorded transaction date; for Retrosheet it is the leg's own
  dated record. It is a lower bound on public knowledge, not a first-seen timestamp.
* ``effective_date`` is the feed's own effective date, untouched.
* ``first_ingested_at`` is when this store first wrote the row (always after the fact).

Legs are versioned. A correction is a new version with its own ``known_date``; a replay
as of day D only sees versions known on or before D, so a later correction cannot change
an earlier replay.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from savage_trade_evaluator.storage.affiliate_parent import ParentMap, club_of, learn_parent_map
from savage_trade_evaluator.storage.teams import TEAMS

if TYPE_CHECKING:
    import duckdb

logger = logging.getLogger(__name__)

MLB_TEAM_IDS: frozenset[int] = frozenset(t[0] for t in TEAMS)

_HISTORICAL_CLUB_NAMES: dict[str, int] = {
    "cleveland indians": 114,
    "oakland athletics": 133,
    "athletics": 133,
    "florida marlins": 146,
    "los angeles angels of anaheim": 108,
    "anaheim angels": 108,
    "california angels": 108,
    "tampa bay devil rays": 139,
    "montreal expos": 120,
}

# Reasons ordered by priority. The first present one is the event's primary reason.
EXCLUDING_REASONS: tuple[str, ...] = (
    "duplicate",
    "completion_of_earlier_trade",
    "no_club_ids",
    "counterparty_club_missing",
    "counterparty_not_mlb",
    "no_identified_asset",
)
PARTIAL_REASONS: tuple[str, ...] = (
    "club_unmapped_leg",
    "player_id_missing",
    "player_name_redacted",
    "ptbnl_unnamed",
    "future_considerations",
    "draft_pick_unspecified",
    "intl_slot_unspecified",
    "unknown_leg",
    "one_sided_return_unstated",
)
ALL_REASONS: tuple[str, ...] = EXCLUDING_REASONS + PARTIAL_REASONS


def _norm(text: str | None) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    if not text:
        return ""
    base = unicodedata.normalize("NFKD", text)
    base = "".join(ch for ch in base if not unicodedata.combining(ch))
    base = re.sub(r"[^a-z0-9 ]+", " ", base.lower())
    return " ".join(base.split())


def _build_club_lookup() -> tuple[dict[str, int], dict[str, int]]:
    full: dict[str, int] = dict(_HISTORICAL_CLUB_NAMES)
    nick: dict[str, int] = {}
    for team_id, _abbr, _bref, name in TEAMS:
        n = _norm(name)
        full[n] = team_id
        words = n.split()
        two = " ".join(words[-2:])
        nick[two if two in _TWO_WORD_NICKNAMES else words[-1]] = team_id
    for old, team_id in _HISTORICAL_CLUB_NAMES.items():
        nick.setdefault(old.split()[-1], team_id)
    return full, nick


_TWO_WORD_NICKNAMES = frozenset({"red sox", "white sox", "blue jays"})
_FULL_CLUBS, _NICK_CLUBS = _build_club_lookup()


def club_from_name(name: str | None) -> int | None:
    """Map a club name from description text to an MLB team id, or None.

    Matches full current or historical names, bare nicknames and ``<nickname>
    Organization`` pseudo-clubs. A minor-league name that merely ends in a nickname
    ("Indianapolis Indians") is not mapped.
    """
    n = _norm(name)
    if n in _FULL_CLUBS:
        return _FULL_CLUBS[n]
    return _NICK_CLUBS.get(n.removesuffix(" organization")) if n else None


def map_club(
    team_id: int | None,
    team_name: str | None,
    *,
    season: int | None = None,
    parent_map: ParentMap | None = None,
) -> tuple[int | None, str]:
    """Map a raw team id/name to an MLB club.

    ``parent_map`` is opt-in: with it (and ``season``) an affiliate id resolves to its parent club.

    Returns:
        ``(mlb_team_id | None, basis)`` where basis is ``direct``, ``org_pseudo``,
        ``affiliate_parent``, ``missing`` or ``non_mlb``.
    """
    if team_id is None:
        return None, "missing"
    if team_id in MLB_TEAM_IDS:
        return team_id, "direct"
    if team_name and _norm(team_name).endswith("organization"):
        mapped = club_from_name(team_name)
        if mapped is not None:
            return mapped, "org_pseudo"
    if parent_map and season is not None:
        parent = club_of(parent_map, MLB_TEAM_IDS, season, team_id)
        if parent is not None:
            return parent, "affiliate_parent"
    return None, "non_mlb"


# --------------------------------------------------------------------------- parsing


@dataclass
class Token:
    """One asset named in a description clause, with its stated direction."""

    from_id: int | None
    to_id: int | None
    from_name: str
    to_name: str
    text: str
    kind: str
    subkind: str | None = None
    claimed: bool = False


_TRADED = re.compile(r"\btraded\b", re.IGNORECASE)
_CONNECTORS = {"de", "del", "la", "las", "los", "el", "do", "da", "of"}


def _club_start(prefix: str) -> tuple[int, str]:
    """Locate the club name that ends at the end of ``prefix`` (the text before 'traded')."""
    start = len(prefix)
    for m in reversed(list(re.finditer(r"\S+", prefix))):
        w = m.group(0)
        if w.endswith((";", ",")) or not (
            w[0].isupper() or w[0].isdigit() or w.lower() in _CONNECTORS
        ):
            break
        start = m.start()
    return start, prefix[start:].strip()


def _classify_item(item: str) -> tuple[str, str | None]:
    low = item.lower()
    if not item.strip() or low.strip() in ("a player", "player", "an unnamed player"):
        return "blank_player", None
    if "international" in low or "bonus pool" in low:
        return "intl_slot", None
    if "to be named" in low or "named later" in low:
        return "ptbnl", "ptbnl_or_cash" if "cash" in low else None
    if "pick" in low or "competitive balance" in low or "competetive balance" in low:
        return "draft_pick", None
    if low.strip(" .") == "cash":
        return "cash", None
    if "consideration" in low:
        return "consideration", "future_considerations"
    return "player", None


@dataclass
class Parsed:
    """A parsed description: asset tokens plus what the trailing sentences say."""

    tokens: list[Token]
    tail: str = ""
    completion_names: list[str] | None = None
    completion_club: int | None = None
    completion_date: str | None = None
    completes_earlier_trade: bool = False
    part_of_multi_event: bool = False


_SENTENCE_BREAK = re.compile(r"(?<=[a-z0-9\)])\.\s+(?=[A-Z0-9])")
_COMPLETE_SENT = re.compile(
    r"^(?:(?P<n1>.+?) sent to (?P<c1>[^,]+?)|(?P<c2>.+?) acquired (?P<n2>.+?)) "
    r"to complete (?:the )?(?:trade|deal)(?:,\s*(?P<d>\d{1,2}/\d{1,2}/\d{4}))?\.?$"
)
_COMPLETES_EARLIER = re.compile(
    r"(?i)\b(?:ptbnl?|pbtn)\b|player (?:to be )?named later|^to complete\b"
)
_ITEM_SPLIT = re.compile(r"\s*,\s*|\s+and(?:\s+|$)")


def _parse_completion(tail: str, parsed: Parsed) -> None:
    m = _COMPLETE_SENT.match(tail.strip())
    if m:
        parsed.completion_names = [
            n.strip() for n in _ITEM_SPLIT.split(m.group("n1") or m.group("n2")) if n.strip()
        ]
        parsed.completion_club = club_from_name(m.group("c1") or m.group("c2"))
        if m.group("d"):
            mo, dy, yr = (int(x) for x in m.group("d").split("/"))
            parsed.completion_date = date(yr, mo, dy).isoformat()
    elif _COMPLETES_EARLIER.search(tail):
        parsed.completes_earlier_trade = True
    if re.search(r"(?i)part of (?:a )?(?:three|multi)", tail):
        parsed.part_of_multi_event = True
    if re.search(r"(?i)international|bonus (?:pool|slot)", tail):
        for tok in parsed.tokens:
            if tok.kind in ("cash", "consideration"):
                tok.kind, tok.subkind = "intl_slot", None
                break


def parse_description(text: str | None) -> Parsed | None:
    """Split a trade description into directed asset tokens and trailing notes.

    Returns:
        A ``Parsed``, or None when the text has no ``<club> traded ... to <club>`` clause.
    """
    if not text:
        return None
    full = text.strip().replace("St. ", "St ")
    first, *rest = _SENTENCE_BREAK.split(full, maxsplit=1)
    body, tail = first, (rest[0] if rest else "")
    hits = list(_TRADED.finditer(body))
    if not hits:
        return None
    starts: list[tuple[int, int, str]] = []
    for m in hits:
        s, club = _club_start(body[: m.start()])
        starts.append((s, m.end(), club))
    parsed = Parsed(tokens=[], tail=tail)
    for i, (_s, body_start, club) in enumerate(starts):
        last = i + 1 == len(starts)
        clause = body[body_start : len(body) if last else starts[i + 1][0]]
        clause = (
            clause.rstrip().removesuffix(".") if last else re.sub(r"(?:;|\s+and)?\s*$", "", clause)
        )
        m = re.match(
            r"^(?P<out>.*?)\s*\bto\s+(?P<dest>.*?)(?:\s+for\s+(?P<inn>.*))?$", clause, re.DOTALL
        )
        if not m:
            return None
        dest = (m.group("dest") or "").strip().removesuffix(".")
        for part, frm, to in ((m.group("out"), club, dest), (m.group("inn"), dest, club)):
            if part is None:
                continue
            items: list[str] = []
            for piece in _ITEM_SPLIT.split(part.rstrip(" .") if last else part):
                # A bare "and" between redacted names hides one blank on each side.
                items.extend(["", ""] if piece.strip().lower() == "and" else [piece])
            for item in items:
                kind, sub = _classify_item(item)
                parsed.tokens.append(
                    Token(club_from_name(frm), club_from_name(to), frm, to, item.strip(), kind, sub)
                )
    if tail:
        _parse_completion(tail, parsed)
        if parsed.completes_earlier_trade and not any(
            t.from_name == t.to_name for t in parsed.tokens
        ):
            pass
    return parsed


def _name_match(row_name: str, token_text: str, loose: bool) -> bool:
    a, b = _norm(row_name), _norm(token_text)
    a = re.sub(r" (jr|sr|ii|iii|iv)$", "", a)
    if not a or not b:
        return False
    if a in b:
        return True
    if not loose:
        return False
    stripped = re.sub(r"^(rhp|lhp|shp|p|c|1b|2b|3b|ss|lf|cf|rf|of|if|dh|ut|inf) ", "", b)
    if len(stripped.split()) >= 2 and f" {stripped} " in f" {a} ":
        return True
    parts, words = a.split(), b.split()
    return loose and len(parts) > 1 and parts[-1] in words and parts[0][0] in {w[0] for w in words}


# ------------------------------------------------------------------------ leg build


def _iso(d: date | datetime | str | None) -> str | None:
    if d is None:
        return None
    return d if isinstance(d, str) else d.isoformat()


def _compat(row_end: int | None, token_end: int | None) -> bool:
    return row_end is None or token_end is None or row_end == token_end


def build_event_legs(
    rows: list[dict[str, Any]], snapshot_id: str, parent_map: ParentMap | None = None
) -> list[dict[str, Any]]:
    """Turn all raw rows of one transaction id into version-1 leg records.

    Args:
        rows: Raw ``transactions`` rows for a single ``transaction_id`` (type ``TR``).
        snapshot_id: Snapshot identifier stamped on each record.
        parent_map: Optional (season, affiliate id) to parent club map; off by default.

    Returns:
        Leg dicts (one per raw row, plus text-only legs for assets the rows omit).
    """
    rows = sorted(rows, key=lambda r: r["leg_index"])
    eid = rows[0]["transaction_id"]
    desc = next((r["description"] for r in rows if r.get("description")), None)
    parsed = parse_description(desc) if rows[0]["source"] != "retrosheet" else None
    parse_failed = desc is not None and parsed is None and rows[0]["source"] != "retrosheet"

    legs: list[dict[str, Any]] = []
    for r in rows:
        r = dict(r)
        sentinel = r["player_id"] is not None and r["player_id"] <= 0
        if sentinel:
            r["player_id"] = None
        season = r["date"].year
        fc, fb = map_club(
            r["from_team_id"], r["from_team_name"], season=season, parent_map=parent_map
        )
        tc, tb = map_club(r["to_team_id"], r["to_team_name"], season=season, parent_map=parent_map)
        legs.append(
            {
                "event_id": eid,
                "leg_id": f"{eid}:{r['leg_index']}",
                "version": 1,
                "leg_date": _iso(r["date"]),
                "known_date": _iso(r["date"]),
                "effective_date": _iso(r.get("effective_date")),
                "resolution_date": _iso(r.get("resolution_date")),
                "first_ingested_at": _iso(r.get("ingested_at")),
                "source": r["source"],
                "from_club": fc,
                "to_club": tc,
                "from_club_basis": fb,
                "to_club_basis": tb,
                "raw_from_team_id": r["from_team_id"],
                "raw_to_team_id": r["to_team_id"],
                "player_id": r["player_id"],
                "player_name": r["player_name"],
                "asset_kind": None,
                "asset_subkind": None,
                "raw_text": r.get("description"),
                "resolved": False,
                "quality_flags": ["player_id_sentinel_not_positive"] if sentinel else [],
                "missing_reason": None,
                "_row": r,
            }
        )

    toks = parsed.tokens if parsed else []
    learned: dict[str, int] = {}

    def _learn(tok: Token, leg: dict[str, Any]) -> None:
        _fill_ends(leg, tok)
        if leg["from_club"] is not None and tok.from_name:
            learned.setdefault(_norm(tok.from_name), leg["from_club"])
        if leg["to_club"] is not None and tok.to_name:
            learned.setdefault(_norm(tok.to_name), leg["to_club"])

    named = [lg for lg in legs if lg["player_name"]]
    for mode in ("exact", "fuzzy", "surname"):
        for leg in named:
            if leg.get("_matched"):
                continue
            surname = _norm(leg["player_name"]).split()[-1] if _norm(leg["player_name"]) else ""
            cands = [
                t
                for t in toks
                if not t.claimed
                and t.kind == "player"
                and (
                    surname in _norm(t.text).split()
                    if mode == "surname"
                    else _name_match(leg["player_name"], t.text, mode == "fuzzy")
                )
            ]
            fits = [
                t
                for t in cands
                if _compat(leg["from_club"], t.from_id) and _compat(leg["to_club"], t.to_id)
            ]
            tok = fits or cands[:1] if mode != "surname" else fits[:1] if len(fits) == 1 else []
            if not tok:
                continue
            tok[0].claimed = True
            leg["_matched"] = True
            if mode != "exact":
                leg["quality_flags"].append(f"player_name_{mode}_matched")
            _learn(tok[0], leg)
    for tok in toks:
        tok.from_id = tok.from_id or learned.get(_norm(tok.from_name))
        tok.to_id = tok.to_id or learned.get(_norm(tok.to_name))

    id_by_name = {_norm(lg["player_name"]): lg["player_id"] for lg in named if lg["player_id"]}
    for leg in legs:
        if leg["player_id"] is not None:
            leg["asset_kind"] = "player"
            leg["resolved"] = True
            if toks and not leg.get("_matched"):
                leg["quality_flags"].append("player_not_in_description")
        elif leg["player_name"]:
            leg["asset_kind"] = "player"
            leg["missing_reason"] = "player_id_missing_name_only"
            leg["quality_flags"].append("name_only")
        else:
            claimed = _claim_token(leg, toks)
            if claimed is None:
                leg["asset_kind"] = "unknown"
                leg["missing_reason"] = (
                    "text_has_no_matching_asset"
                    if toks
                    else ("description_unparsed" if parse_failed else "no_asset_detail_in_feed")
                )
                continue
            _fill_ends(leg, claimed)
            _apply_token(leg, claimed, id_by_name)
    for tok in toks:
        if tok.claimed:
            continue
        leg = _text_only_leg(eid, len(legs), tok, rows[0], snapshot_id)
        legs.append(leg)
    event_flags = []
    if parsed and parsed.completes_earlier_trade:
        event_flags.append("completes_earlier_trade")
    if parsed and parsed.part_of_multi_event:
        event_flags.append("part_of_multi_event_trade")
    for leg in legs:
        leg.pop("_matched", None)
        row = leg.pop("_row", None)
        if row is not None:
            _row_flags(leg, row)
        leg["quality_flags"].extend(event_flags)
        leg["snapshot_id"] = snapshot_id
        leg["rule_version"] = None
        leg["side_club"] = leg["from_club"]
    if parsed and parsed.completion_names:
        legs.extend(_name_later_players(legs, parsed))
    return legs


def _name_later_players(legs: list[dict[str, Any]], parsed: Parsed) -> list[dict[str, Any]]:
    """Version-2 legs for PTBNL slots that a completion sentence names, on its stated date."""
    slots = sorted(
        (lg for lg in legs if lg["asset_kind"] == "ptbnl"),
        key=lambda lg: (lg["to_club"] != parsed.completion_club, lg["leg_id"]),
    )
    names = list(parsed.completion_names or [])
    if len(names) > len(slots):
        for lg in legs[:1]:
            lg["quality_flags"].append("completion_names_exceed_ptbnl_legs")
    newer: list[dict[str, Any]] = []
    for slot, name in zip(slots, names, strict=False):
        if parsed.completion_date is None:
            slot["quality_flags"].append("ptbnl_named_in_text_undated")
            continue
        newer.append(
            {
                **slot,
                "version": slot["version"] + 1,
                "known_date": parsed.completion_date,
                "effective_date": parsed.completion_date,
                "asset_kind": "player",
                "player_name": name,
                "resolved": False,
                "missing_reason": "ptbnl_named_player_id_not_resolved",
                "quality_flags": sorted(
                    {*slot["quality_flags"], "ptbnl_named_later", "name_only"} - {"ptbnl_unnamed"}
                ),
            }
        )
    return newer


def _fill_ends(leg: dict[str, Any], tok: Token) -> None:
    """Take a missing club end from the description when the feed row left it null."""
    for end, tok_id in (("from", tok.from_id), ("to", tok.to_id)):
        if leg[f"{end}_club_basis"] == "missing" and tok_id is not None:
            leg[f"{end}_club"], leg[f"{end}_club_basis"] = tok_id, "text"


def _claim_token(leg: dict[str, Any], toks: list[Token]) -> Token | None:
    """Claim the first direction-compatible unclaimed token, non-players before players."""
    open_toks = [
        t
        for t in toks
        if not t.claimed
        and _compat(leg["from_club"], t.from_id)
        and _compat(leg["to_club"], t.to_id)
    ]
    pick = next((t for t in open_toks if t.kind != "player"), open_toks[0] if open_toks else None)
    if pick is not None:
        pick.claimed = True
    return pick


def _apply_token(leg: dict[str, Any], tok: Token, id_by_name: dict[str, int | None]) -> None:
    kind = tok.kind
    leg["raw_asset_text"] = tok.text
    if kind == "blank_player":
        leg["asset_kind"] = "player"
        leg["missing_reason"] = "player_name_redacted_in_feed"
        leg["quality_flags"].append("player_name_redacted")
    elif kind == "player":
        leg["asset_kind"] = "player"
        leg["player_name"] = tok.text
        pid = next((v for k, v in id_by_name.items() if k and k in _norm(tok.text)), None)
        if pid is not None:
            leg["player_id"] = pid
            leg["resolved"] = True
            leg["quality_flags"].append("player_id_inferred_second_hop")
        else:
            leg["missing_reason"] = "player_id_missing_name_only"
            leg["quality_flags"].append("name_only")
    elif kind == "cash":
        leg["asset_kind"] = "cash"
        leg["resolved"] = True
        leg["missing_reason"] = "cash_amount_not_in_feed"
        leg["quality_flags"].append("cash_amount_unknown")
    elif kind == "ptbnl":
        leg["asset_kind"] = "ptbnl"
        leg["asset_subkind"] = tok.subkind
        leg["missing_reason"] = "ptbnl_not_named_in_feed"
        leg["quality_flags"].append("ptbnl_unnamed")
    elif kind == "draft_pick":
        leg["asset_kind"] = "draft_pick"
        leg["missing_reason"] = "pick_identity_not_in_feed"
        leg["quality_flags"].append("draft_pick_unspecified")
    elif kind == "intl_slot":
        leg["asset_kind"] = "intl_slot"
        leg["missing_reason"] = "slot_amount_not_in_feed"
        leg["quality_flags"].append("intl_slot_unspecified")
    else:
        leg["asset_kind"] = "unknown"
        leg["asset_subkind"] = tok.subkind
        leg["missing_reason"] = "future_considerations_undisclosed"
        leg["quality_flags"].append("future_considerations")


def _text_only_leg(
    eid: int, n: int, tok: Token, first_row: dict[str, Any], snapshot_id: str
) -> dict[str, Any]:
    leg: dict[str, Any] = {
        "event_id": eid,
        "leg_id": f"{eid}:t{n}",
        "version": 1,
        "leg_date": _iso(first_row["date"]),
        "known_date": _iso(first_row["date"]),
        "effective_date": None,
        "resolution_date": None,
        "first_ingested_at": _iso(first_row.get("ingested_at")),
        "source": first_row["source"],
        "from_club": tok.from_id,
        "to_club": tok.to_id,
        "from_club_basis": "text" if tok.from_id else "missing",
        "to_club_basis": "text" if tok.to_id else "missing",
        "raw_from_team_id": None,
        "raw_to_team_id": None,
        "player_id": None,
        "player_name": None,
        "asset_kind": None,
        "asset_subkind": None,
        "raw_text": first_row.get("description"),
        "resolved": False,
        "quality_flags": ["text_only_asset"],
        "missing_reason": None,
    }
    _apply_token(leg, tok, {})
    if leg["asset_kind"] == "player" and leg["missing_reason"] is None:
        leg["missing_reason"] = "player_id_missing_name_only"
    return leg


def _row_flags(leg: dict[str, Any], row: dict[str, Any]) -> None:
    d, eff, res = row["date"], row.get("effective_date"), row.get("resolution_date")
    if eff is not None and d is not None:
        gap = (eff - d).days
        if gap > 30:
            leg["quality_flags"].append("effective_date_over_30d_after_deal")
        elif gap > 0:
            leg["quality_flags"].append("effective_date_after_deal")
        elif gap < 0:
            leg["quality_flags"].append("effective_date_before_deal")
    if res is not None and d is not None and res != d:
        leg["quality_flags"].append("resolution_date_differs")
    if leg["from_club_basis"] == "non_mlb" or leg["to_club_basis"] == "non_mlb":
        leg["quality_flags"].append("non_mlb_club_leg")
    if leg["from_club_basis"] == "missing" or leg["to_club_basis"] == "missing":
        leg["quality_flags"].append("club_missing_leg")
    if "affiliate_parent" in (leg["from_club_basis"], leg["to_club_basis"]):
        leg["quality_flags"].append("club_via_affiliate_parent")
    if "org_pseudo" in (leg["from_club_basis"], leg["to_club_basis"]):
        leg["quality_flags"].append("org_pseudo_club")


# ------------------------------------------------------------------- club inference


def _infer_clubs(legs: list[dict[str, Any]]) -> None:
    """Fill one unmapped end of a leg by elimination when exactly two MLB clubs trade.

    A leg moves an asset between the two sides of a deal. If one end is a known MLB club
    and the event has exactly two MLB clubs, the other end is the other club.
    """
    clubs = {c for lg in legs for c in (lg["from_club"], lg["to_club"]) if c is not None}
    if len(clubs) != 2:
        return
    for lg in legs:
        f, t = lg["from_club"], lg["to_club"]
        if f is None and t is not None and lg["from_club_basis"] == "non_mlb":
            lg["from_club"] = next(iter(clubs - {t}))
            lg["from_club_basis"] = "eliminated"
            lg["quality_flags"].append("club_inferred_by_elimination")
        elif t is None and f is not None and lg["to_club_basis"] == "non_mlb":
            lg["to_club"] = next(iter(clubs - {f}))
            lg["to_club_basis"] = "eliminated"
            lg["quality_flags"].append("club_inferred_by_elimination")
        lg["side_club"] = lg["from_club"]


# ------------------------------------------------------------------------ assemble


def _leg_reasons(leg: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    kind, flags = leg["asset_kind"], leg["quality_flags"]
    if leg["from_club"] is None or leg["to_club"] is None:
        out.add("club_unmapped_leg")
    if kind == "player" and not leg["resolved"]:
        out.add("player_name_redacted" if "player_name_redacted" in flags else "player_id_missing")
    elif kind == "ptbnl" and not leg["resolved"]:
        out.add("ptbnl_unnamed")
    elif kind == "draft_pick" and not leg["resolved"]:
        out.add("draft_pick_unspecified")
    elif kind == "intl_slot" and not leg["resolved"]:
        out.add("intl_slot_unspecified")
    elif kind == "unknown":
        out.add("future_considerations" if "future_considerations" in flags else "unknown_leg")
    return out


def _signature(legs: list[dict[str, Any]]) -> tuple[Any, ...]:
    items = sorted(
        (
            str(lg["raw_from_team_id"]),
            str(lg["raw_to_team_id"]),
            lg["asset_kind"] or "",
            str(lg["player_id"] or _norm(lg["player_name"])),
        )
        for lg in legs
    )
    return (min(lg["leg_date"] for lg in legs), tuple(items))


def assemble(legs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group visible legs into events, classify them and mark duplicates.

    Args:
        legs: Leg records (latest visible version of each leg).

    Returns:
        One event dict per ``event_id``, sorted by deal date then id.
    """
    by_event: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for lg in legs:
        by_event[lg["event_id"]].append(lg)
    events: dict[int, dict[str, Any]] = {}
    for eid, group in by_event.items():
        events[eid] = _event_record(eid, group)
    _mark_duplicates(events, by_event)
    for ev in events.values():
        _finalize_status(ev)
    return sorted(events.values(), key=lambda e: (e["deal_date"], e["event_id"]))


def _event_record(eid: int, group: list[dict[str, Any]]) -> dict[str, Any]:
    group = sorted(group, key=lambda lg: lg["leg_id"])
    _infer_clubs(group)
    clubs = sorted({c for lg in group for c in (lg["from_club"], lg["to_club"]) if c is not None})
    reasons: set[str] = set()
    for lg in group:
        reasons |= _leg_reasons(lg)
    ends = [(lg["from_club_basis"], lg["to_club_basis"]) for lg in group]
    any_missing = any("missing" in e for e in ends)
    any_non_mlb = any("non_mlb" in e for e in ends)
    if len(clubs) < 2:
        if not clubs and not any_missing and not any_non_mlb:
            reasons.add("no_club_ids")
        elif any_missing and not any_non_mlb:
            reasons.add("counterparty_club_missing")
        elif any_non_mlb:
            reasons.add("counterparty_not_mlb")
        else:
            reasons.add("counterparty_club_missing")
    identified = [lg for lg in group if lg["asset_kind"] not in (None, "unknown")]
    if not identified:
        reasons.add("no_identified_asset")
    if any("completes_earlier_trade" in lg["quality_flags"] for lg in group):
        reasons.add("completion_of_earlier_trade")
    if len(clubs) >= 2 and not (reasons & {"club_unmapped_leg", "unknown_leg"}):
        gives = Counter(lg["from_club"] for lg in group)
        gets = Counter(lg["to_club"] for lg in group)
        if any((gives[c] == 0) != (gets[c] == 0) for c in clubs):
            reasons.add("one_sided_return_unstated")
    kinds = Counter(lg["asset_kind"] for lg in group)
    return {
        "event_id": eid,
        "snapshot_id": group[0]["snapshot_id"],
        "rule_version": None,
        "source": group[0]["source"],
        "raw_text": next((lg["raw_text"] for lg in group if lg["raw_text"]), None),
        "deal_date": min(lg["leg_date"] for lg in group),
        "known_date": min(lg["known_date"] for lg in group),
        "terms_known_date": max(lg["known_date"] for lg in group),
        "last_effective_date": max(
            (lg["effective_date"] for lg in group if lg["effective_date"]), default=None
        ),
        "first_ingested_at": min(
            (lg["first_ingested_at"] for lg in group if lg["first_ingested_at"]), default=None
        ),
        "clubs": clubs,
        "n_raw_legs": sum(1 for lg in group if not lg["leg_id"].split(":")[1].startswith("t")),
        "n_legs": len(group),
        "n_leg_dates": len({lg["leg_date"] for lg in group}),
        "asset_counts": dict(sorted((k or "none", v) for k, v in kinds.items())),
        "has_cash": kinds.get("cash", 0) > 0,
        "reasons": [r for r in ALL_REASONS if r in reasons],
        "status": None,
        "exclusion_reason": None,
        "duplicate_of": None,
        "quality_flags": sorted({f for lg in group for f in lg["quality_flags"]}),
        "missing_reason": None,
        "year": int(min(lg["leg_date"] for lg in group)[:4]),
    }


def _mark_duplicates(
    events: dict[int, dict[str, Any]], by_event: dict[int, list[dict[str, Any]]]
) -> None:
    sigs: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for eid, group in by_event.items():
        sigs[_signature(group)].append(eid)
    for ids in sigs.values():
        if len(ids) > 1:
            ids.sort()
            for dup in ids[1:]:
                events[dup]["duplicate_of"] = ids[0]
    api_by_player: dict[int, list[int]] = defaultdict(list)
    for eid, ev in events.items():
        if ev["source"] != "retrosheet":
            for lg in by_event[eid]:
                if lg["player_id"]:
                    api_by_player[lg["player_id"]].append(eid)
    for eid, ev in events.items():
        if ev["source"] != "retrosheet" or ev["duplicate_of"] is not None:
            continue
        d0 = date.fromisoformat(ev["deal_date"])
        votes: Counter[int] = Counter()
        for lg in by_event[eid]:
            for other in set(api_by_player.get(lg["player_id"] or -1, ())):
                if abs((date.fromisoformat(events[other]["deal_date"]) - d0).days) <= 3:
                    votes[other] += 1
        if votes:
            ev["duplicate_of"] = votes.most_common(1)[0][0]
            ev["quality_flags"] = sorted({*ev["quality_flags"], "cross_source_duplicate"})
    for ev in events.values():
        if ev["duplicate_of"] is not None:
            ev["reasons"] = ["duplicate", *ev["reasons"]]


def _finalize_status(ev: dict[str, Any]) -> None:
    reasons = ev["reasons"]
    primary = next((r for r in ALL_REASONS if r in reasons), None)
    if primary is None:
        ev["status"] = "complete"
    elif primary in EXCLUDING_REASONS:
        ev["status"] = "excluded"
        ev["exclusion_reason"] = primary
    else:
        ev["status"] = "partial"
        ev["exclusion_reason"] = primary
    if primary is not None:
        ev["missing_reason"] = ",".join(reasons)


# ------------------------------------------------------------- versions and replay


def correct_leg(
    legs: list[dict[str, Any]],
    leg_id: str,
    known_date: str,
    reason: str,
    **changes: Any,
) -> dict[str, Any]:
    """Append a new version of ``leg_id`` that became known on ``known_date``.

    The earlier version is untouched. Returns the new version record.
    """
    latest = max((lg for lg in legs if lg["leg_id"] == leg_id), key=lambda lg: lg["version"])
    new = {
        **latest,
        **changes,
        "version": latest["version"] + 1,
        "known_date": known_date,
        "quality_flags": sorted(
            {*latest["quality_flags"], "corrected", *changes.get("quality_flags", [])}
        ),
        "correction_reason": reason,
    }
    legs.append(new)
    return new


def visible_legs(legs: list[dict[str, Any]], as_of: str) -> list[dict[str, Any]]:
    """Latest version of each leg known by ``as_of``, less any the feed had withdrawn by then."""
    best: dict[str, dict[str, Any]] = {}
    for lg in legs:
        if lg["known_date"] > as_of:
            continue
        cur = best.get(lg["leg_id"])
        if cur is None or lg["version"] > cur["version"]:
            best[lg["leg_id"]] = lg
    return [lg for lg in best.values() if not lg.get("withdrawn")]


def revise_event(
    legs: list[dict[str, Any]], rebuilt: list[dict[str, Any]], known_date: str
) -> None:
    """Append versions to one event's ``legs`` so that from ``known_date`` it reads as ``rebuilt``.

    Args:
        legs: Every version so far of one event's legs. Existing versions are untouched.
        rebuilt: The same event built from the feed's later wording.
        known_date: The day that wording was first seen.
    """

    def said(lg: dict[str, Any], *ignore: str) -> dict[str, Any]:
        skip = {"version", "first_ingested_at", "snapshot_id", "correction_reason", *ignore}
        kept = {k: v for k, v in lg.items() if k not in skip and not k.startswith("_")}
        return {**kept, "quality_flags": sorted({*lg["quality_flags"]} - {"corrected"})}

    now: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for lg in rebuilt:
        now[lg["leg_id"]].append(lg)
    current = {lg["leg_id"]: lg for lg in sorted(legs, key=lambda lg: lg["version"])}
    for leg_id in sorted(current.keys() | now.keys()):
        last = current.get(leg_id)
        version = last["version"] if last else 0
        if leg_id not in now:
            if last and not last.get("withdrawn"):
                gone = {"version": version + 1, "known_date": known_date, "withdrawn": True}
                legs.append({**last, **gone, "correction_reason": "feed withdrew the row"})
            continue
        steps = sorted(now[leg_id], key=lambda lg: lg["version"])
        if last and said(last, "known_date") == said(steps[-1], "known_date"):
            continue
        for lg in steps:
            version += 1
            new = {**lg, "version": version, "known_date": max(known_date, lg["known_date"])}
            if last and said(last, "known_date", "raw_text") != said(lg, "known_date", "raw_text"):
                new["quality_flags"] = sorted({*lg["quality_flags"], "corrected"})
            legs.append({**new, "correction_reason": "feed row changed"})


def replay_as_of(legs: list[dict[str, Any]], as_of: str) -> list[dict[str, Any]]:
    """Events as they could be known on ``as_of``, ignoring anything learned later."""
    return assemble(
        [dict(lg, quality_flags=list(lg["quality_flags"])) for lg in visible_legs(legs, as_of)]
    )


def replay_digest(events: list[dict[str, Any]]) -> str:
    """Stable hash of a replay, used to prove an earlier replay did not move."""
    return hashlib.sha256(json.dumps(events, sort_keys=True, default=str).encode()).hexdigest()[:16]


# -------------------------------------------------------------------- reconciliation


def reconcile_by_year(
    events: list[dict[str, Any]], raw_rows_by_event: dict[int, int]
) -> list[dict[str, Any]]:
    """Raw-to-final funnel per year of ``deal_date``.

    Columns satisfy ``raw_event_ids = duplicate_ids + dedup_deals`` and
    ``dedup_deals = excluded + partial + complete``.
    """
    by_year: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for ev in events:
        by_year[ev["year"]].append(ev)
    table: list[dict[str, Any]] = []
    for year in sorted(by_year):
        evs = by_year[year]
        dups = [e for e in evs if e["duplicate_of"] is not None]
        deals = [e for e in evs if e["duplicate_of"] is None]
        two_clubs = [e for e in deals if len(e["clubs"]) >= 2]
        strict = [e for e in two_clubs if "club_unmapped_leg" not in e["reasons"]]
        complete = [e for e in deals if e["status"] == "complete"]
        row: dict[str, Any] = {
            "year": year,
            "raw_rows": sum(raw_rows_by_event.get(e["event_id"], 0) for e in evs),
            "raw_event_ids": len(evs),
            "duplicate_ids": len(dups),
            "dedup_deals": len(deals),
            "two_mlb_clubs_any_leg": len(two_clubs),
            "both_clubs_mapped_every_leg": len(strict),
            "usable_terms": len(complete),
            "usable_terms_without_cash": sum(1 for e in complete if not e["has_cash"]),
            "partial": sum(1 for e in deals if e["status"] == "partial"),
            "excluded_not_mlb_pair": sum(1 for e in deals if e["status"] == "excluded"),
            "multi_date_ids": sum(1 for e in evs if e["n_leg_dates"] > 1),
        }
        reasons = Counter(e["exclusion_reason"] for e in deals if e["exclusion_reason"])
        for r in ALL_REASONS:
            if r != "duplicate":
                row[f"primary_{r}"] = reasons.get(r, 0)
        any_reason = Counter(r for e in deals for r in e["reasons"])
        for r in ALL_REASONS:
            if r != "duplicate":
                row[f"any_{r}"] = any_reason.get(r, 0)
        table.append(row)
    return table


def check_reconciliation(table: list[dict[str, Any]]) -> list[str]:
    """Return arithmetic violations in the funnel (empty when it balances)."""
    bad: list[str] = []
    for r in table:
        if r["raw_event_ids"] != r["duplicate_ids"] + r["dedup_deals"]:
            bad.append(f"{r['year']}: raw ids != duplicates + deals")
        if r["dedup_deals"] != r["usable_terms"] + r["partial"] + r["excluded_not_mlb_pair"]:
            bad.append(f"{r['year']}: deals != complete + partial + excluded")
        prim = sum(r[f"primary_{x}"] for x in ALL_REASONS if x != "duplicate")
        if prim != r["partial"] + r["excluded_not_mlb_pair"]:
            bad.append(f"{r['year']}: primary reasons do not sum to partial + excluded")
    return bad


def build_exceptions(
    events: list[dict[str, Any]], legs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Itemized exceptions: one row per problem, with the ids needed to look at it."""
    out: list[dict[str, Any]] = []
    by_event: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for lg in legs:
        by_event[lg["event_id"]].append(lg)
    for ev in events:
        eid = ev["event_id"]
        if ev["duplicate_of"] is not None:
            out.append(_exc(ev, "duplicate", f"duplicate_of={ev['duplicate_of']}"))
        if ev["n_leg_dates"] > 1:
            dates = sorted({lg["leg_date"] for lg in by_event[eid]})
            out.append(_exc(ev, "multi_date_id", f"{len(dates)} dates {dates[0]}..{dates[-1]}"))
        if any(lg["leg_date"][:4] != ev["deal_date"][:4] for lg in by_event[eid]):
            out.append(_exc(ev, "id_spans_calendar_years", "legs dated in more than one year"))
        for flag in sorted(set(ev["quality_flags"]) & _EVENT_EXCEPTION_FLAGS):
            out.append(_exc(ev, flag, ev["raw_text"] or ""))
        for lg in by_event[eid]:
            for flag in lg["quality_flags"]:
                if flag in _LEG_EXCEPTION_FLAGS:
                    out.append(
                        _exc(
                            ev, flag, lg["leg_id"], leg_id=lg["leg_id"], asset_kind=lg["asset_kind"]
                        )
                    )
    return out


_EVENT_EXCEPTION_FLAGS = frozenset(
    {"completes_earlier_trade", "part_of_multi_event_trade", "completion_names_exceed_ptbnl_legs"}
)


_LEG_EXCEPTION_FLAGS = frozenset(
    {
        "player_name_redacted",
        "ptbnl_unnamed",
        "future_considerations",
        "draft_pick_unspecified",
        "intl_slot_unspecified",
        "text_only_asset",
        "player_id_inferred_second_hop",
        "player_name_fuzzy_matched",
        "player_name_surname_matched",
        "ptbnl_named_later",
        "ptbnl_named_in_text_undated",
        "player_id_sentinel_not_positive",
        "player_not_in_description",
        "effective_date_over_30d_after_deal",
        "resolution_date_differs",
        "club_inferred_by_elimination",
        "org_pseudo_club",
        "name_only",
    }
)


def _exc(ev: dict[str, Any], kind: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {
        "event_id": ev["event_id"],
        "deal_date": ev["deal_date"],
        "year": ev["year"],
        "status": ev["status"],
        "exception": kind,
        "detail": detail,
        **extra,
    }


# ---------------------------------------------------------------------------- I/O

RAW_SQL = """
SELECT transaction_id, leg_index, date, effective_date, resolution_date, description,
       from_team_id, from_team_name, to_team_id, to_team_name,
       player_id, player_name, season, source, ingested_at
FROM transactions
WHERE type_code = 'TR'
ORDER BY transaction_id, leg_index
"""

_COLS = [
    "transaction_id",
    "leg_index",
    "date",
    "effective_date",
    "resolution_date",
    "description",
    "from_team_id",
    "from_team_name",
    "to_team_id",
    "to_team_name",
    "player_id",
    "player_name",
    "season",
    "source",
    "ingested_at",
]


def load_raw(conn: duckdb.DuckDBPyConnection) -> dict[int, list[dict[str, Any]]]:
    """Read every raw trade row, grouped by ``transaction_id``."""
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for tup in conn.execute(RAW_SQL).fetchall():
        row = dict(zip(_COLS, tup, strict=True))
        grouped[row["transaction_id"]].append(row)
    return grouped


def load_history(conn: duckdb.DuckDBPyConnection) -> dict[int, list[dict[str, Any]]]:
    """Superseded trade rows by ``transaction_id``; empty in a store from before they were kept."""
    if not conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_name = 'transaction_history'"
    ).fetchone():
        return {}
    cols = [*_COLS, "superseded_at"]
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for tup in conn.execute(
        f"SELECT {', '.join(cols)} FROM transaction_history WHERE type_code = 'TR' "
        "ORDER BY transaction_id, superseded_at, leg_index"
    ).fetchall():
        row = dict(zip(cols, tup, strict=True))
        grouped[row["transaction_id"]].append(row)
    return grouped


def snapshot_id_of(path: Path) -> str:
    """First 12 hex chars of the sha256 of the snapshot file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def build_ledger(
    raw: dict[int, list[dict[str, Any]]],
    snapshot_id: str,
    parent_map: ParentMap | None = None,
    history: dict[int, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Every version of every leg.

    The feed's first wording gives version 1, dated by the feed. Each later wording adds versions
    known from the day this store first read it, so an earlier replay does not move.

    Args:
        raw: Current rows by transaction id, from :func:`load_raw`.
        snapshot_id: Id of the snapshot the rows came from.
        parent_map: Affiliate to parent club, or None.
        history: Superseded rows by transaction id, from :func:`load_history`.
    """
    past = history or {}
    legs: list[dict[str, Any]] = []
    for eid in [*raw, *(e for e in past if e not in raw)]:
        rows = [*past.get(eid, ()), *raw.get(eid, ())]
        times = {r["ingested_at"] for r in rows} | {r["superseded_at"] for r in past.get(eid, ())}
        # Knowledge is dated by day, so a load that took several seconds is one wording.
        days = {at.date(): at for at in sorted(times)} if len(times) > 1 else {}
        if len(days) < 2 and eid not in past:
            legs.extend(build_event_legs(rows, snapshot_id, parent_map))
            continue
        event: list[dict[str, Any]] = []
        for day, at in days.items():
            live = [
                r
                for r in rows
                if r["ingested_at"] <= at and (r.get("superseded_at") or datetime.max) > at
            ]
            built = build_event_legs(live, snapshot_id, parent_map) if live else []
            if event:
                revise_event(event, built, day.isoformat())
            else:
                event = built
        legs.extend(event)
    return legs


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    with path.open("w") as fh:
        for rec in records:
            fh.write(json.dumps(rec, default=str, sort_keys=True) + "\n")


def _write_csv(path: Path, records: list[dict[str, Any]]) -> None:
    if not records:
        return
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(records[0].keys()))
        writer.writeheader()
        writer.writerows(records)


def run(snapshot: Path, out_dir: Path, use_parent_map: bool = False) -> dict[str, Any]:
    """Build the ledger from a read-only snapshot and write every artifact to ``out_dir``."""
    import duckdb

    out_dir.mkdir(parents=True, exist_ok=True)
    sid = snapshot_id_of(snapshot)
    conn = duckdb.connect(str(snapshot), read_only=True)
    try:
        raw = load_raw(conn)
        history = load_history(conn)
        pmap = learn_parent_map(conn) if use_parent_map else None
    finally:
        conn.close()
    legs = build_ledger(raw, sid, pmap, history)
    events = assemble(visible_legs(legs, "9999-12-31"))
    raw_rows = {eid: len(rows) for eid, rows in raw.items()}
    table = reconcile_by_year(events, raw_rows)
    problems = check_reconciliation(table)
    if problems:
        raise AssertionError("; ".join(problems))
    exceptions = build_exceptions(events, legs)
    public_legs = [{k: v for k, v in lg.items() if not k.startswith("_")} for lg in legs]
    _write_jsonl(out_dir / "ledger_events.jsonl", events)
    _write_jsonl(out_dir / "ledger_legs.jsonl", public_legs)
    _write_jsonl(out_dir / "exceptions.jsonl", exceptions)
    _write_csv(out_dir / "recon_by_year.csv", table)
    summary = {
        "snapshot_id": sid,
        "raw_rows": sum(raw_rows.values()),
        "raw_event_ids": len(events),
        "legs": len(public_legs),
        "events_by_status": dict(Counter(e["status"] for e in events)),
        "exceptions": dict(Counter(x["exception"] for x in exceptions)),
        "events_without_primary_reason_count": sum(1 for e in events if not e["reasons"]),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    return summary


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) != 3:
        raise SystemExit(
            "usage: python -m savage_trade_evaluator.storage.trade_ledger SNAPSHOT.db OUT_DIR"
        )
    print(json.dumps(run(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
