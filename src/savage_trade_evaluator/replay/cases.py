"""The replayed cases: stable ids only, with every contract fact tagged by where it comes from."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from savage_trade_evaluator.modeling.ti_price import TRADE_DEADLINES


@dataclass(frozen=True)
class Club:
    """A club by MLB team id and Baseball-Reference code."""

    mlb_id: int
    bref: str


@dataclass(frozen=True)
class Case:
    """One replayed deal. ``salary_usd`` is by season, from contract terms set before the cutoff."""

    key: str
    role: str  # "rental" or "control"
    label: str
    event_id: int
    deal_date: str
    player_id: int
    player_name: str
    buyer: Club
    seller: Club
    salary_usd: dict[int, int]
    aav_usd: int
    end_season: int  # last guaranteed season
    service_days_season_start: int | None
    free_agent_after_season: bool
    guaranteed_control_seasons_after: int  # full seasons after the deal season under contract
    contract_notes: tuple[str, ...] = ()
    substitution: str | None = None
    surrendered_ids: tuple[int, ...] = ()
    surrendered_names: tuple[str, ...] = ()
    unresolved_assets: tuple[str, ...] = ()
    flags: tuple[str, ...] = field(default_factory=tuple)
    deadline: str = ""  # the season's trade deadline (ISO date); required, see DEADLINES
    prior_qo: bool | None = None  # None = no record either way
    prior_qo_source: str | None = None
    joined_seller: str | None = None  # date the seller acquired him (10-and-5 club years)
    no_trade_record: str | None = None  # "granted", "denied" or None when there is no evidence
    option_seasons: tuple[int, ...] = ()  # club or mutual option seasons, terms unknown
    aav_alt_usd: int | None = None
    aav_note: str | None = None
    # By club id, when known. The store has neither, so every historical case leaves them empty.
    tax_payroll_usd: Mapping[int, int] = field(default_factory=dict)
    cbt_seasons_over: Mapping[int, int] = field(default_factory=dict)  # in a row, through last year
    retained_usd: Mapping[int, int] = field(default_factory=dict)  # by season, paid by the seller


# Non-waiver trade deadline by season, one source shared with C's deadline_gap_days.
DEADLINES = {y: TRADE_DEADLINES[y] for y in (2018, 2024)}


TOR = Club(141, "TOR")
NYY = Club(147, "NYY")
TBR = Club(139, "TBR")
PIT = Club(134, "PIT")
ARI = Club(109, "ARI")

HAPP = Case(
    key="happ_2018_rental",
    role="rental",
    label="J.A. Happ, Toronto to New York (AL), impending free agent",
    event_id=371204,
    deal_date="2018-07-26",
    player_id=457918,
    player_name="J.A. Happ",
    buyer=NYY,
    seller=TOR,
    salary_usd={2018: 13_000_000},
    aav_usd=12_000_000,
    end_season=2018,
    service_days_season_start=9 * 172 + 8,
    free_agent_after_season=True,
    guaranteed_control_seasons_after=0,
    contract_notes=(
        "three-year contract signed 2015-11-27 (mlb_free_agents); 2016-18 salaries 10/13/13M "
        "(bwar_pitching.salary) give AAV 12M",
        "contract end 2018 inferred from that three-year term; no club option in the snapshot",
        "service days: spotrac_player_contracts 9.047 years, convention unverified; "
        "over 6 either way",
    ),
    surrendered_ids=(641856, 592273),
    surrendered_names=("Billy McKinney", "Brandon Drury"),
    deadline=DEADLINES[2018],
)

ARCHER = Case(
    key="archer_2018_control",
    role="control",
    label="Chris Archer, Tampa Bay to Pittsburgh, years of control",
    event_id=372130,
    deal_date="2018-07-31",
    player_id=502042,
    player_name="Chris Archer",
    buyer=PIT,
    seller=TBR,
    salary_usd={2018: 6_416_666, 2019: 7_666_668},
    aav_usd=3_958_334,
    end_season=2019,
    service_days_season_start=4 * 172 + 156,
    free_agent_after_season=False,
    guaranteed_control_seasons_after=1,
    contract_notes=(
        "salaries are spotrac_player_contracts base salaries 2014-19 (2026 scrape of contract "
        "terms set in 2014); AAV is their mean",
        "club options for 2020 and 2021: terms and values are not in the snapshot as known on "
        "the cutoff, so control beyond 2019 is unknown, not zero",
    ),
    surrendered_ids=(607192, 640457),
    surrendered_names=("Tyler Glasnow", "Austin Meadows"),
    unresolved_assets=(
        "Player To Be Named Later (ledger asset_kind ptbnl, not named by the cutoff)",
    ),
    substitution=(
        "Ledger status is 'partial' (reason ptbnl_unnamed), so this is NOT the sanctioned control. "
        "It is run in addition because every player leg is identified; the unresolved asset is "
        "left unpriced, never zero."
    ),
    deadline=DEADLINES[2018],
    option_seasons=(2020, 2021),
    aav_alt_usd=4_250_000,
    aav_note=(
        "unresolved: spotrac_player_contracts rows for 2014-19 sum to $23,749,998 (salary plus "
        "a $166,666 yearly bonus proration), mean $3,958,333. A $25.5M guarantee over six years "
        "($4.25M) would include about $1.75M the snapshot does not carry (likely a 2020 option "
        "buyout); spotrac_contract_terms and bref_contract_* hold no Archer rows to settle it"
    ),
)

ANDRIESE = Case(
    key="andriese_2018_control",
    role="control",
    label="Matt Andriese, Tampa Bay to Arizona, years of control (substitute for Archer)",
    event_id=371004,
    deal_date="2018-07-25",
    player_id=542882,
    player_name="Matt Andriese",
    buyer=ARI,
    seller=TBR,
    salary_usd={2018: 558_400},
    aav_usd=558_400,
    end_season=2018,
    service_days_season_start=2 * 172 + 71,
    free_agent_after_season=False,
    guaranteed_control_seasons_after=0,
    contract_notes=(
        "pre-arbitration in 2018 (spotrac status); 2019-20 arbitration salaries are set later and "
        "are unknown on the cutoff",
        "control years come from the six-year service rule (B project_rights) on service "
        "entering 2018 (spotrac 2.071, convention unverified); arbitration money is not guaranteed",
    ),
    surrendered_ids=(605421, 675922),
    surrendered_names=("Michael Pérez", "Brian Shaffer"),
    substitution=(
        "Chris Archer (event 372130) is only 'partial' in the A ledger (unnamed PTBNL). Nearest "
        "complete starter-with-control event the same week is Matt Andriese, TB to ARI, 2018-07-25."
    ),
    deadline=DEADLINES[2018],
)

SDP = Club(135, "SDP")

PEREZ = Case(
    key="perez_2024_rental",
    role="rental",
    label="Martín Pérez, Pittsburgh to San Diego, impending free agent (Padres decision)",
    event_id=791230,
    deal_date="2024-07-30",
    player_id=527048,
    player_name="Martín Pérez",
    buyer=SDP,
    seller=PIT,
    salary_usd={2024: 8_000_000},
    aav_usd=8_000_000,
    end_season=2024,
    service_days_season_start=None,
    free_agent_after_season=True,
    guaranteed_control_seasons_after=0,
    contract_notes=(
        "one-year contract signed 2024-01-05 (mlb_free_agents, 2023 offseason row); 2024 salary "
        "8M (bwar_pitching.salary); spotrac has no row for him, so service days are unknown",
        "control ends with the one-year contract: free agent after 2024 by the contract term",
    ),
    surrendered_ids=(815858,),
    surrendered_names=("Ronaldys Jimenez",),
    deadline=DEADLINES[2024],
    prior_qo=True,
    prior_qo_source="mlb_free_agents 2022: 'Qualifying Offer Accepted' (Texas, 2022-11-15)",
    joined_seller="2024-01-05",
    flags=("surrendered_prospect_rights_after_2026_unpriced",),
)

CASES = {c.key: c for c in (HAPP, ANDRIESE, ARCHER, PEREZ)}
