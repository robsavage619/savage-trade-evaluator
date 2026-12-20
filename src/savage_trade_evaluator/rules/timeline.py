"""Labor-agreement timeline: one record per agreement, provision, shock or decision.

Rows follow the run's INTERFACE rule_row plus extra fields for the brief's separations
(signing date, effective season, first affected deadline, transition rule, category).

evidence_status:
  primary_verified     read in the agreement text (file, article and a short quote are in source_loc)
  secondary_fetched    text read on a fetched secondary page (URL and what it said are in source_loc)
  recalled_unverified  recollection with no fetched text; a lead, not a fact
  absent               searched and nothing found
The 1997-2001 through 2022-26 agreements were read; the 1970, 1976 and 1990-93 PDFs are scans
with no text layer and were not. Rows still carrying ``primary_text_not_read`` rest on secondary
or recalled evidence; code that depends on one must carry that flag forward.

Export: ``python -m savage_trade_evaluator.rules.timeline out.jsonl``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SNAPSHOT_ID = "55eba03a6f06"
RULE_VERSION = "B-rules-v0"
SABR = "https://sabr.org/research/business-of-baseball/files"
_W = "https://en.wikipedia.org/wiki/"
W_LUX = _W + "Major_League_Baseball_luxury_tax"
W_MLBPA = _W + "Major_League_Baseball_Players_Association"
W_LOCK22 = _W + "2021%E2%80%9322_Major_League_Baseball_lockout"
W_LOCK76 = _W + "1976_Major_League_Baseball_lockout"
W_94 = _W + "1994%E2%80%9395_Major_League_Baseball_strike"
W_TRADE = _W + "Trade_(sports)"
W_COLL = _W + "Major_League_Baseball_collusion"
SEC, REC, ABS = "secondary_fetched", "recalled_unverified", "absent"
NO_PRIMARY = (
    "primary agreement text blocked (mlbplayers.com and the SABR box host are not on the egress "
    "allowlist; the mlb.com glossary refuses scripted fetches with HTTP 406)"
)

ROWS: list[dict] = []


def _row(
    rid,
    agreement,
    provision,
    category,
    eff,
    known,
    *,
    src,
    loc,
    status,
    group,
    mech,
    direction,
    conf,
    testable,
    signed=None,
    season=None,
    deadline=None,
    transition=None,
    prec="day",
    notes="",
    missing=None,
    flags=(),
):
    if known is None and missing is None:
        missing = "date clubs knew not found in any fetched source"
    ROWS.append(
        {
            "rule_id": rid,
            "agreement": agreement,
            "provision": provision,
            "category": category,
            "effective_date": eff,
            "known_date": known,
            "signing_date": signed,
            "effective_season": season,
            "first_affected_deadline": deadline,
            "transition_rule": transition,
            "date_precision": prec,
            "source_url": src,
            "source_loc": loc,
            "evidence_status": status,
            "affected_group": group,
            "mechanism": mech,
            "direction": direction,
            "confidence": conf,
            "testable": testable,
            "notes": notes,
            "snapshot_id": SNAPSHOT_ID,
            "rule_version": RULE_VERSION,
            "quality_flags": ["primary_text_not_read", *flags],
            "missing_reason": missing,
        }
    )


# ---- pre-agreement baseline and the 1968-1990 agreements
_row(
    "R-1923-DEADLINE",
    "none (league rule)",
    "June 15 trade deadline, uniform in both leagues",
    "league_rule",
    "1923-01-01",
    "1923-01-01",
    src=W_TRADE,
    loc="Trade (sports), MLB deadline history: 1923 uniform June 15 rule, in place through the 1985 season",
    status=SEC,
    group="all clubs, all players",
    mech="Trades barred after June 15; the July/August deadline rental market did not exist.",
    direction="no deadline rental market",
    conf="medium",
    testable=False,
    season=1923,
    prec="year",
    transition="none",
    notes="Pre-agreement baseline. Trade Lab coverage starts 2010; Retrosheet transactions 1880-2009. Sourced narrative only.",
    missing="no per-deal data tied to this rule in Trade Lab",
)
_row(
    "R-1968-BA",
    "1968 Basic Agreement",
    "First collective bargaining agreement; minimum salary $6,000 to $10,000",
    "cba_provision",
    "1968-01-01",
    None,
    src=W_MLBPA,
    loc="MLBPA article: 1968 first CBA under Marvin Miller; min salary $10,000. Signing date and term absent in text",
    status=SEC,
    group="all players",
    mech="First negotiated floor; reserve clause untouched, so no price mechanism for traded players.",
    direction="none",
    conf="medium",
    testable=False,
    season=1968,
    prec="year",
    transition="none",
    missing="signing date absent in fetched text; SABR archive lists 1970 as its earliest document (1968 text not located)",
)
_row(
    "R-1970-BA",
    "1970 Basic Agreement",
    "Impartial grievance arbitration",
    "cba_provision",
    "1970-01-01",
    None,
    src=SABR,
    loc="SABR files page lists '1970 Basic Agreement' (box PDF not readable); MLBPA article: 'arbitration to resolve disputes'",
    status=SEC,
    group="all players",
    mech="Created the arbitral channel later used for Hunter and Seitz.",
    direction="none (enabling)",
    conf="medium",
    testable=False,
    season=1970,
    prec="year",
    transition="none",
    missing="signing date and article numbers not read",
)
_row(
    "R-1972-FLOOD",
    "court decision",
    "Flood v. Kuhn: antitrust exemption left intact",
    "arbitration_decision",
    "1972-06-19",
    "1972-06-19",
    src=_W + "Flood_v._Kuhn",
    loc="appears in Wikipedia search results; decision date recalled, text not read",
    status=REC,
    group="all players",
    mech="Reserve clause survived in court; no change to trade prices.",
    direction="none",
    conf="low",
    testable=False,
    season=1972,
    transition="none",
)
_row(
    "R-1972-STRIKE",
    "1970 Basic Agreement era",
    "Players' strike over pension funding",
    "temporary_arrangement",
    "1972-04-01",
    "1972-04-01",
    src=W_MLBPA,
    loc="MLBPA article: '1972 Player strike ... owners' refusal to increase pension funds'. Dates recalled",
    status=SEC,
    group="all players",
    mech="Season opened late; no rental mechanism.",
    direction="none",
    conf="low",
    testable=False,
    season=1972,
    transition="none",
    flags=["stoppage_dates_recalled"],
)
_row(
    "R-1973-ARB",
    "1973 Basic Agreement",
    "Salary arbitration introduced",
    "cba_provision",
    "1973-01-01",
    None,
    src=SABR,
    loc="not located in fetched text; recalled",
    status=REC,
    group="players with 2-plus years of service",
    mech="Salary set by arbitrator; raises the cost of controlled years versus fixed pre-arbitration pay.",
    direction="control years cost more; rentals unaffected",
    conf="low",
    testable=False,
    season=1973,
    prec="year",
    transition="none",
    missing="MLBPA article is silent on 1973",
)
_row(
    "R-1973-10-5",
    "1973 Basic Agreement",
    "10-and-5 rights (10 MLB years, 5 with current club) give a veto over trades",
    "cba_provision",
    "1973-01-01",
    None,
    src=W_TRADE,
    loc="Trade (sports): 10-and-5 described, 'no further detail'; introduction year recalled",
    status=REC,
    group="veterans with 10+ MLB years, 5+ with club",
    mech="Consent required: a trade cannot execute without the player's waiver.",
    direction="removes eligible buyers (lower seller price) when consent is withheld",
    conf="low",
    testable=True,
    season=1973,
    prec="year",
    transition="none",
    notes="Unchanged through the 2022-26 agreement as far as recalled; primary text needed.",
    missing="consent records are not in Trade Lab",
)
_row(
    "R-1974-HUNTER",
    "arbitration decision",
    "Catfish Hunter ruled a free agent",
    "arbitration_decision",
    "1974-12-16",
    "1974-12-16",
    src=W_MLBPA,
    loc="MLBPA article: 'Catfish Hunter arbitration ... could become a free agent'. Date recalled",
    status=SEC,
    group="one player",
    mech="Showed free agency was reachable by contract breach; no systematic price effect.",
    direction="none",
    conf="low",
    testable=False,
    season=1975,
    transition="none",
    flags=["date_recalled"],
)
_row(
    "R-1975-SEITZ",
    "arbitration decision",
    "Seitz decision: reserve clause limited to one renewal year (Messersmith, McNally)",
    "arbitration_decision",
    "1975-12-23",
    "1975-12-23",
    src=W_MLBPA,
    loc="MLBPA article: Seitz decision Dec 23 1975, 'modern free agent system followed the ruling'",
    status=SEC,
    group="players entering option year",
    mech="Ended the reserve clause in practice; the rental (player leaves after the season) begins.",
    direction="rental value for the buyer rises from a zero baseline; seller loses retention",
    conf="medium",
    testable=False,
    season=1976,
    transition="rules for how free agency works were left to 1976 bargaining",
    missing="no player-level data in coverage",
)
_row(
    "R-1976-LOCKOUT",
    "1976 Basic Agreement",
    "Owners' lockout Mar 1 to Mar 17, 1976",
    "temporary_arrangement",
    "1976-03-01",
    "1976-03-01",
    src=W_LOCK76,
    loc="Wikipedia: owners started the lockout Mar 1; Kuhn ordered camps open Mar 17",
    status=SEC,
    group="all players",
    mech="Spring training only; no deadline effect.",
    direction="none",
    conf="medium",
    testable=False,
    season=1976,
    transition="none",
)
_row(
    "R-1976-BA",
    "1976 Basic Agreement",
    "Free agency after six years of service via re-entry draft",
    "cba_provision",
    "1976-01-01",
    "1976-07-12",
    src=W_LOCK76,
    loc="Wikipedia: owners offered 6-year free agency Mar 3 1976; final signed terms and date not on page (signing 1976-07-12 recalled)",
    status=SEC,
    group="players with 6+ years",
    mech="Creates the impending-free-agent class.",
    direction="ambiguous (rental supply up; buyer rights end with the season)",
    conf="low",
    testable=False,
    signed="1976-07-12",
    season=1976,
    deadline="1977-06-15",
    transition="first re-entry draft after the 1976 season (recalled)",
    missing="no data coverage before 2010",
)
_row(
    "R-1980-BA",
    "1980 Basic Agreement",
    "Agreement reached; free-agent compensation deferred to a study committee",
    "cba_provision",
    "1980-01-01",
    None,
    src=SABR,
    loc="not read; MLBPA article silent on 1980; recalled",
    status=REC,
    group="all clubs",
    mech="Compensation fight postponed to 1981.",
    direction="none",
    conf="low",
    testable=False,
    season=1980,
    prec="year",
    transition="none",
    missing="signing date not verified",
)
_row(
    "R-1981-STRIKE",
    "1980 Basic Agreement",
    "Players' strike over free-agent compensation, about Jun 12 to Jul 31, 1981",
    "temporary_arrangement",
    "1981-06-12",
    "1981-07-31",
    src=W_MLBPA,
    loc="MLBPA article: 'Strike ... dispute over free agent compensation'; SABR lists '1981 Settlement memo'. Dates recalled",
    status=SEC,
    group="all clubs and players",
    mech="Split season; compensation system replaced later. Sourced narrative only.",
    direction="ambiguous",
    conf="low",
    testable=False,
    season=1981,
    transition="settlement compensation terms not read",
    flags=["date_recalled"],
    missing="settlement text not read (box PDF blocked)",
)
_row(
    "R-1985-BA",
    "1985 Basic Agreement",
    "Settlement after the Aug 6-7 1985 strike; arbitration at 3 years with a Super Two exception",
    "cba_provision",
    "1985-08-07",
    "1985-08-07",
    src=SABR,
    loc="SABR lists '1985 Settlement memo'; terms recalled",
    status=REC,
    group="players with 2-3 years of service",
    mech="Delays arbitration; Super Two admits the top slice of 2-3 year players (percentage history unverified).",
    direction="control years cheaper in year 3; no rental effect",
    conf="low",
    testable=False,
    season=1986,
    transition="none",
    missing="Super Two cutoff history not read",
)
_row(
    "R-1986-DEADLINE",
    "1986 Basic Agreement",
    "Trade deadline moved from June 15 to July 31",
    "cba_provision",
    "1986-07-31",
    "1985-08-07",
    src=W_TRADE,
    loc="Trade (sports): 'July 31 deadline took effect under the 1986 Basic Agreement, which followed the 1985 strike'",
    status=SEC,
    group="all clubs",
    mech="Opens the July window; the modern deadline rental market starts here.",
    direction="rental price exists; level unknowable pre-2010",
    conf="medium",
    testable=False,
    season=1986,
    deadline="1986-07-31",
    transition="none",
    missing="known date set to the 1985 settlement; exact notice not verified",
)
_row(
    "R-1985-87-COLLUSION",
    "arbitration decisions",
    "Collusion I-III rulings (1985-87 free-agent markets) and $280M settlement in 1990",
    "arbitration_decision",
    "1987-09-21",
    "1987-09-21",
    src=W_COLL,
    loc="MLBPA article: awards $10.5M (1987), $38M (1989), $280M settlement (1990); 'collusion charges cover the 1985-1987 seasons'",
    status=SEC,
    group="free agents 1985-87",
    mech="Depressed free-agent prices; a simultaneous shock to any 1985-88 comparison.",
    direction="rental prices likely lower",
    conf="low",
    testable=False,
    season=1985,
    transition="none",
    flags=["first_ruling_date_recalled"],
)
_row(
    "R-1990-BA",
    "1990-93 Basic Agreement",
    "Settlement of the Feb 15 to Mar 19 1990 lockout (32 days)",
    "cba_provision",
    "1990-03-19",
    "1990-03-19",
    src=SABR,
    loc="MLBPA article: 'Owners' lockout ... 32 days'; SABR lists '1990-93 Basic Agreement'; signing date recalled",
    status=SEC,
    group="all clubs",
    mech="Opens the 1990-93 term; contents beyond the lockout not read.",
    direction="none verified",
    conf="low",
    testable=False,
    season=1990,
    transition="none",
    missing="provisions not read",
)
_row(
    "R-1994-95-STRIKE",
    "expired 1990-93 agreement",
    "Strike Aug 12 1994 to Apr 2 1995 (232 days); expired terms bound by injunction",
    "temporary_arrangement",
    "1994-08-12",
    "1994-08-12",
    src=W_94,
    loc="Wikipedia: strike began Aug 12 1994, suspended Apr 2 1995 after 232 days; bound by the expired CBA under the injunction; 144-game 1995 season",
    status=SEC,
    group="all clubs and players",
    mech="No late-1994 price discovery; interrupted seasons 1994 and 1995. Exclude from any comparison.",
    direction="not estimable",
    conf="high",
    testable=False,
    season=1994,
    transition="1995 played under expired terms",
    notes="Simultaneous shock for 1994 and 1995.",
)
_row(
    "R-1996-BA",
    "1997-2001 Basic Agreement",
    "Agreement ending the post-strike period; first luxury tax; revenue sharing",
    "cba_provision",
    "1997-01-01",
    "1996-11-26",
    src=W_LUX,
    loc="Luxury tax page: 'first tax, set by the 1996 CBA; top five payrolls taxed' 1997-99. SABR lists the 1997-2001 CBA. Signing date recalled",
    status=SEC,
    group="high-payroll clubs",
    mech="First payroll tax; unmeasurable in Trade Lab coverage.",
    direction="slightly lowers high-payroll buyers' bids",
    conf="low",
    testable=False,
    signed="1996-11-26",
    season=1997,
    deadline="1997-07-31",
    transition="none",
)
_row(
    "R-1997-CBT",
    "1997-2001 Basic Agreement",
    "Luxury tax on the top five payrolls, 1997-1999",
    "cba_provision",
    "1997-01-01",
    "1996-11-26",
    src=W_LUX,
    loc="Luxury tax page sections 1 and 5: 1997-99 tax; Orioles and Yankees paid",
    status=SEC,
    group="top five payrolls",
    mech="Tax on payroll above threshold.",
    direction="buyer cost up for taxed clubs",
    conf="medium",
    testable=False,
    season=1997,
    deadline="1997-07-31",
    transition="none",
)
_row(
    "R-2000-CBT-OFF",
    "1997-2001 Basic Agreement",
    "Tax temporarily eliminated 2000-2002",
    "cba_provision",
    "2000-01-01",
    "1996-11-26",
    src=W_LUX,
    loc="Luxury tax page section 1: 'Tax temporarily eliminated' 2000-02",
    status=SEC,
    group="high-payroll clubs",
    mech="No tax cost.",
    direction="buyer cost down",
    conf="medium",
    testable=False,
    season=2000,
    prec="year",
    transition="none",
)
_row(
    "R-2002-BA",
    "2002-2006 Basic Agreement",
    "Agreement reached without a stoppage; tax returns for 2003",
    "cba_provision",
    "2003-01-01",
    "2002-08-30",
    src=W_MLBPA,
    loc="MLBPA article: 2002 CBA 'without a strike or lockout'; signing date recalled (2002-08-30)",
    status=SEC,
    group="all clubs",
    mech="Term 2002-06; revenue sharing and tax reinstated.",
    direction="none verified",
    conf="medium",
    testable=False,
    signed="2002-08-30",
    season=2003,
    deadline="2003-07-31",
    transition="tax first applies to 2003 payroll",
    missing="provisions beyond the tax not read",
)
_row(
    "R-2003-CBT",
    "2002-2006 Basic Agreement",
    "Competitive balance tax: $117M threshold, 17.5% in 2003; 2004-05 by total seasons over",
    "cba_provision",
    "2003-01-01",
    "2002-08-30",
    src=W_LUX,
    loc="Luxury tax page sections 2 and 3: 2003 $117M, 2004 $120.5M, 2005 $128M; rates 17.5% (2003), 22.5/30 (2004), 22.5/30/40 (2005)",
    status=SEC,
    group="clubs above threshold",
    mech="Tax on the amount above threshold.",
    direction="buyer cost up for few taxed clubs",
    conf="medium",
    testable=True,
    season=2003,
    deadline="2003-07-31",
    transition="none",
)
_row(
    "R-2005-JDA",
    "2002-2006 Basic Agreement",
    "Joint Drug Agreement stiffened (50/100-game and lifetime suspensions)",
    "cba_provision",
    "2005-01-01",
    None,
    src=W_MLBPA,
    loc="MLBPA article: 2005 stricter policy",
    status=SEC,
    group="all players",
    mech="Availability risk; no rights or price rule.",
    direction="none",
    conf="medium",
    testable=False,
    season=2005,
    prec="year",
    transition="none",
)
_row(
    "R-2006-BA",
    "2007-2011 Basic Agreement",
    "Agreement without a stoppage; consecutive-season tax resets",
    "cba_provision",
    "2007-01-01",
    "2006-10-24",
    src=W_LUX,
    loc="Luxury tax page section 1: 2006 CBA added consecutive-season resets. Signing date recalled",
    status=SEC,
    group="clubs above threshold",
    mech="Dropping below threshold resets repeat status.",
    direction="buyer cost depends on history",
    conf="medium",
    testable=True,
    signed="2006-10-24",
    season=2007,
    deadline="2007-07-31",
    transition="2006 rate row printed as 0% first-time (see notes)",
    notes="Page prints 2006 rates 0/30/40; treated as a source quirk, not a rule.",
)
_row(
    "R-2007-CBT",
    "2007-2011 Basic Agreement",
    "Tax rates 22.5% / 30% / 40% for 1st / 2nd / 3rd+ consecutive season; thresholds $148M (2007) to $178M (2011)",
    "cba_provision",
    "2007-01-01",
    "2006-10-24",
    src=W_LUX,
    loc="Luxury tax page sections 2 and 3 tables",
    status=SEC,
    group="clubs above threshold",
    mech="Rate by consecutive status.",
    direction="buyer cost up",
    conf="medium",
    testable=True,
    season=2007,
    deadline="2007-07-31",
    transition="none",
)
_row(
    "R-2006-TYPEAB",
    "2002-2006 and 2007-2011 Basic Agreements",
    "Type A / Type B Elias-ranked free-agent compensation picks (unchanged 2002-2011)",
    "unchanged",
    "2002-01-01",
    None,
    src=SABR,
    loc="not read; recalled",
    status=REC,
    group="sellers of impending free agents",
    mech="Offer arbitration to a ranked free agent; departure earns picks.",
    direction="seller keeps pick value (baseline for the 2012 change)",
    conf="low",
    testable=True,
    season=2002,
    prec="year",
    transition="none",
    missing="Elias ranking mechanics and 2006 tweaks not verified",
)
_row(
    "R-2006-COLLUSION0203",
    "2007-2011 Basic Agreement",
    "Owners pay $12M to settle 2002-03 collusion allegations",
    "arbitration_decision",
    "2006-10-24",
    "2006-10-24",
    src=W_COLL,
    loc="Collusion article: 2006 CBA, $12M from luxury-tax revenue-sharing funds, no admission",
    status=SEC,
    group="free agents 2002-03",
    mech="No direct trade rule.",
    direction="none",
    conf="medium",
    testable=False,
    season=2006,
    transition="none",
)
# ---- 2012-2016
_row(
    "R-2011-BA",
    "2012-2016 Basic Agreement",
    "Agreement reached Nov 2011; term 2012-16",
    "cba_provision",
    "2012-01-01",
    "2011-11-22",
    src=SABR,
    loc="SABR lists the 2012-2016 CBA and a summary; signing date recalled; text not read",
    status=REC,
    group="all clubs",
    mech="Container for the 2012 changes below.",
    direction="see child rows",
    conf="low",
    testable=True,
    signed="2011-11-22",
    season=2012,
    deadline="2012-07-31",
    transition="Type A/B ended for the 2012-13 class (recalled)",
)
_row(
    "R-2012-QO",
    "2012-2016 Basic Agreement",
    "Qualifying offer replaces Type A/B; one pick; a player can receive one QO in his career",
    "cba_provision",
    "2012-11-01",
    "2011-11-22",
    src=SABR,
    loc="MLB glossary qualifying-offer page refused (HTTP 406); Wikipedia 'Qualifying offer' has one sentence and no MLB detail; all terms recalled",
    status=REC,
    group="sellers and buyers of impending free agents",
    mech="Seller keeps a compensation pick if the player is offered and leaves; first QO after the 2012 season.",
    direction="seller's walk-away price vs the old Type A/B pick is ambiguous",
    conf="low",
    testable=True,
    season=2012,
    deadline="2012-07-31",
    transition="clubs knew by Nov 2011; the first deadline sellers could price it was 2012",
    missing="QO amounts and pick tier rules not verified",
)
_row(
    "R-2012-WC2",
    "league rule agreed in the 2011 talks",
    "Second wild card in each league starting 2012",
    "simultaneous_shock",
    "2012-01-01",
    "2011-11-22",
    src=SABR,
    loc="recalled",
    status=REC,
    group="all contenders",
    mech="More clubs in the race at the deadline: more bidders, fewer sellers.",
    direction="rental price up",
    conf="low",
    testable=True,
    season=2012,
    deadline="2012-07-31",
    transition="none",
    notes="Coincides with the QO change at the 2012 deadline; timing cannot separate them.",
)
_row(
    "R-2012-CBT",
    "2012-2016 Basic Agreement",
    "Tax 20/30/40% with 42.5% for 4+ seasons (2012); 17.5/30/40/50% (2013-16)",
    "cba_provision",
    "2012-01-01",
    "2011-11-22",
    src=W_LUX,
    loc="Luxury tax page section 3: 2012 and 2013-2016 tables; threshold 2014 $189M in text, 2012-13 and 2015-16 absent from text",
    status=SEC,
    group="clubs above threshold",
    mech="Fourth tier",
    direction="buyer cost up",
    conf="medium",
    testable=True,
    season=2012,
    deadline="2012-07-31",
    transition="none",
    missing="thresholds for 2012, 2013, 2015, 2016 absent from fetched text",
)
_row(
    "R-2012-POOLS",
    "2012-2016 Basic Agreement",
    "Draft signing-bonus pools and international spending caps; tradable competitive balance picks",
    "cba_provision",
    "2012-01-01",
    "2011-11-22",
    src=W_TRADE,
    loc="Trade (sports): draft picks generally not tradable except competitive balance selections; pools recalled",
    status=REC,
    group="prospect-heavy clubs",
    mech="Changes the currency (picks, slots) and the value of prospects in packages.",
    direction="ambiguous",
    conf="low",
    testable=True,
    season=2012,
    deadline="2012-07-31",
    transition="none",
)
# ---- 2017-2021
_row(
    "R-2016-BA",
    "2017-2021 Basic Agreement",
    "Agreement reached Nov 30 2016 (prior agreement ended Dec 1 2016); term 2017-21",
    "cba_provision",
    "2017-01-01",
    "2016-11-30",
    src=W_MLBPA,
    loc="MLBPA article: Joint Drug Agreement 'ends Dec 1, 2016, the same date as the Basic Agreement'; SABR lists 2017-2021 CBA; signing date recalled",
    status=SEC,
    group="all clubs",
    mech="Container for the 2017 changes.",
    direction="see child rows",
    conf="medium",
    testable=True,
    signed="2016-11-30",
    season=2017,
    deadline="2017-07-31",
    transition="none",
)
_row(
    "R-2017-CBT",
    "2017-2021 Basic Agreement",
    "Thresholds $195M (2017) to $210M (2021); rates 20/30/50%; surcharges 12% over +$20M and 45% (42.5% first-time) over +$40M; fourth tier removed",
    "cba_provision",
    "2017-01-01",
    "2016-11-30",
    src=W_LUX,
    loc="Luxury tax page section 2 (2017-2021 table) and section 3 (surcharges)",
    status=SEC,
    group="clubs above threshold",
    mech="Higher-payroll clubs face a steeper marginal cost.",
    direction="buyer cost up above threshold",
    conf="medium",
    testable=True,
    season=2017,
    deadline="2017-07-31",
    transition="none",
)
_row(
    "R-2017-QO",
    "2017-2021 Basic Agreement",
    "QO compensation linked to revenue-sharing status and contract size; signing-club penalties reduced",
    "cba_provision",
    "2017-11-01",
    "2016-11-30",
    src=SABR,
    loc="recalled; MLB glossary refused",
    status=REC,
    group="sellers of impending free agents",
    mech="Pick value to the seller depends on club type.",
    direction="ambiguous",
    conf="low",
    testable=True,
    season=2017,
    deadline="2017-07-31",
    transition="first class affected: after the 2017 season",
    missing="details unverified",
)
_row(
    "R-2019-WAIVER",
    "league rule with union consent",
    "August waiver trades eliminated; single deadline",
    "league_rule",
    "2019-07-31",
    None,
    src=W_TRADE,
    loc="Trade (sports): 'the 2019 change eliminated the August 31 waiver trade deadline'. Announcement date not found",
    status=SEC,
    group="all clubs",
    mech="No August trades of MLB players; 2019 is the first deadline with one window.",
    direction="ambiguous: sellers cannot wait; buyers cannot patch in August",
    conf="medium",
    testable=True,
    season=2019,
    deadline="2019-07-31",
    transition="none",
    missing="date clubs knew not found",
)
_row(
    "R-2020-MAR26",
    "March 26 2020 agreement",
    "COVID agreement on service time and prorated pay",
    "temporary_arrangement",
    "2020-03-26",
    "2020-03-26",
    src=SABR,
    loc="recalled",
    status=REC,
    group="all players",
    mech="Season-length conditions.",
    direction="not estimable",
    conf="low",
    testable=False,
    season=2020,
    transition="full service-time credit assumed (recalled)",
)
_row(
    "R-2020-SEASON",
    "2020 season rules",
    "60-game season, Aug 31 deadline, 16-team playoffs, NL DH",
    "simultaneous_shock",
    "2020-07-23",
    "2020-07-01",
    src=SABR,
    loc="recalled",
    status=REC,
    group="all clubs",
    mech="Interrupted season; rental rights worth two months rescaled to a few weeks.",
    direction="not comparable",
    conf="medium",
    testable=False,
    season=2020,
    deadline="2020-08-31",
    transition="none",
    notes="Exclude 2020 from any estimate; report as an interrupted season.",
)
# ---- 2022-2026 and the current status
_row(
    "R-2021-LOCKOUT",
    "expired 2017-21 agreement",
    "Lockout Dec 2 2021 to Mar 10 2022; 40-man transactions frozen",
    "temporary_arrangement",
    "2021-12-02",
    "2021-12-02",
    src=W_LOCK22,
    loc="Wikipedia: lockout Dec 2 2021 to Mar 10 2022; Opening Day Mar 31 to Apr 7. The 40-man freeze is recalled, not in fetched text",
    status=SEC,
    group="all clubs",
    mech="No MLB-contract trades during the freeze; deadline unaffected.",
    direction="none at deadline",
    conf="medium",
    testable=False,
    season=2022,
    transition="none",
    flags=["freeze_scope_recalled"],
)
_row(
    "R-2022-BA",
    "2022-2026 Basic Agreement",
    "Five-year agreement ratified Mar 10 2022",
    "cba_provision",
    "2022-03-10",
    "2022-03-10",
    src=W_LOCK22,
    loc="Wikipedia: 'new CBA ratified ... Mar 10 2022'; 'five years'",
    status=SEC,
    group="all clubs",
    mech="Container for the 2022 rows.",
    direction="see child rows",
    conf="medium",
    testable=True,
    signed="2022-03-10",
    season=2022,
    deadline="2022-08-02",
    transition="expires after the 2026 season",
    missing="actual text not read; deadline date recalled",
)
_row(
    "R-2022-CBT",
    "2022-2026 Basic Agreement",
    "Thresholds $230M/233/237/241/244M (2022-26); surcharge tiers +20/+40/+60M; rates 20/30/50%",
    "cba_provision",
    "2022-01-01",
    "2022-03-10",
    src=W_LUX,
    loc="Luxury tax page sections 2-4 (244M for 2026). The Wikipedia lockout page says $242M for 2026: a conflict, resolved by the tax page and by the brief's acceptance arithmetic",
    status=SEC,
    group="clubs above threshold",
    mech="Tax on the whole payroll above threshold; consecutive status; draft penalties above +40M.",
    direction="buyer cost up above threshold",
    conf="medium",
    testable=True,
    season=2022,
    deadline="2022-08-02",
    transition="tax computed on end-of-season payroll",
    flags=["2026_threshold_conflict_242_vs_244"],
    missing="primary schedule not read",
)
_row(
    "R-2022-QO",
    "2022-2026 Basic Agreement",
    "Qualifying offer system continues; a midseason acquirer cannot make a QO for a player acquired during the season",
    "unchanged",
    "2022-03-10",
    "2022-03-10",
    src=W_LOCK22,
    loc="Wikipedia lockout page lists no QO change (implies unchanged); midseason ineligibility is recalled and stated by the run brief",
    status=REC,
    group="sellers and buyers of rentals",
    mech="Seller alone holds the QO option; the buyer gets nothing for a departure.",
    direction="buyer price down versus the seller keeping",
    conf="low",
    testable=True,
    season=2022,
    deadline="2022-08-02",
    transition="none",
    missing="amount and pick tiers unverified",
)
_row(
    "R-2022-PLAYOFF12",
    "2022-2026 Basic Agreement",
    "Postseason expands from 10 to 12 teams (third wild card)",
    "simultaneous_shock",
    "2022-04-07",
    "2022-03-10",
    src=W_LOCK22,
    loc="Wikipedia lockout page: 'Postseason expanded from 10 teams to 12'",
    status=SEC,
    group="all contenders",
    mech="More clubs have a playoff chance at the deadline: more buyers.",
    direction="rental price up",
    conf="medium",
    testable=True,
    season=2022,
    deadline="2022-08-02",
    transition="none",
    notes="Same date as the CBT and QO terms; the 2022 deadline cannot separate them.",
)
_row(
    "R-2022-UDH",
    "2022-2026 Basic Agreement",
    "Universal designated hitter",
    "simultaneous_shock",
    "2022-04-07",
    "2022-03-10",
    src=W_LOCK22,
    loc="Wikipedia lockout page: DH in the National League",
    status=SEC,
    group="hitters and starters",
    mech="Changes pitcher run values in the NL.",
    direction="ambiguous",
    conf="medium",
    testable=True,
    season=2022,
    deadline="2022-08-02",
    transition="none",
)
_row(
    "R-2022-DRAFT-LOTTERY",
    "2022-2026 Basic Agreement",
    "Draft lottery adopted",
    "cba_provision",
    "2022-12-01",
    "2022-03-10",
    src=W_LOCK22,
    loc="Wikipedia lockout page: draft lottery adopted; first-use date recalled",
    status=SEC,
    group="non-playoff clubs",
    mech="Lowers the value of tanking picks; pick pricing in packages shifts.",
    direction="ambiguous",
    conf="low",
    testable=True,
    season=2023,
    deadline="2023-08-01",
    transition="first lottery after the 2022 season (recalled)",
)
_row(
    "R-2022-PPI",
    "2022-2026 Basic Agreement",
    "Prospect Promotion Incentive: draft picks tied to promoting top prospects",
    "cba_provision",
    "2022-04-07",
    "2022-03-10",
    src=SABR,
    loc="recalled",
    status=REC,
    group="clubs with top prospects",
    mech="Changes clubs' willingness to trade top prospects.",
    direction="ambiguous",
    conf="low",
    testable=True,
    season=2022,
    deadline="2022-08-02",
    transition="none",
)
_row(
    "R-2022-PREARB",
    "2022-2026 Basic Agreement",
    "Pre-arbitration bonus pool $50M; minimum salary $700,000 (+$20,000 per year)",
    "cba_provision",
    "2022-04-07",
    "2022-03-10",
    src=W_LOCK22,
    loc="Wikipedia lockout page: $50 million pool; minimum $570,500 to $700,000 in 2022, +$20,000 yearly",
    status=SEC,
    group="pre-arbitration players",
    mech="Raises the cost of young controlled players relative to the old schedule.",
    direction="control-year surplus down slightly",
    conf="medium",
    testable=True,
    season=2022,
    deadline="2022-08-02",
    transition="none",
)
_row(
    "R-2022-ROSTER",
    "2022-2026 Basic Agreement",
    "26-man active roster and pitcher limits; trade deadline may fall Jul 28 to Aug 3",
    "cba_provision",
    "2022-04-07",
    "2022-03-10",
    src=W_TRADE,
    loc="Trade (sports): deadline can fall between Jul 28 and Aug 3 (page calls it the 2023 CBA; same agreement, mislabeled). 13-pitcher limit recalled",
    status=SEC,
    group="all clubs",
    mech="Roster slots and deadline timing.",
    direction="ambiguous",
    conf="low",
    testable=True,
    season=2022,
    deadline="2022-08-02",
    transition="none",
    flags=["page_mislabels_agreement_year"],
)
_row(
    "R-2023-RULES",
    "Joint Competition Committee",
    "Pitch clock, shift ban, larger bases (league rules)",
    "simultaneous_shock",
    "2023-03-30",
    None,
    src=W_LOCK22,
    loc="Wikipedia lockout page: CBA created a Joint Competition Committee; the 2023 rules themselves recalled",
    status=REC,
    group="all players",
    mech="Run environment changes; breaks rate comparisons across 2022 and 2023.",
    direction="ambiguous",
    conf="low",
    testable=True,
    season=2023,
    deadline="2023-08-01",
    transition="none",
    missing="date announced not verified",
)
_row(
    "R-UNCH-6YR-FA",
    "1976 through 2022-26 agreements",
    "Free agency at six years of service (unchanged)",
    "unchanged",
    "1976-01-01",
    "1976-07-12",
    src=W_LOCK76,
    loc="1976 lockout page: 6-year offer (Mar 3 1976); unchanged through 2026 is recalled",
    status=REC,
    group="all players",
    mech="Determines who is a rental.",
    direction="none",
    conf="medium",
    testable=True,
    season=1976,
    prec="year",
    transition="none",
)
_row(
    "R-UNCH-10-5",
    "1973 through 2022-26 agreements",
    "10-and-5 consent right unchanged",
    "unchanged",
    "1973-01-01",
    None,
    src=W_TRADE,
    loc="Trade (sports) describes the rule; unchanged status recalled",
    status=REC,
    group="veterans",
    mech="Consent veto.",
    direction="none",
    conf="low",
    testable=True,
    season=1973,
    prec="year",
    transition="none",
)
_row(
    "R-UNCH-ARB3",
    "1985 through 2022-26 agreements",
    "Arbitration after three years plus Super Two (unchanged structure)",
    "unchanged",
    "1985-01-01",
    None,
    src=SABR,
    loc="recalled; Super Two cutoff percentage by agreement unverified",
    status=REC,
    group="2-3 year players",
    mech="Controls the cost of years 3-6.",
    direction="none",
    conf="low",
    testable=True,
    season=1985,
    prec="year",
    transition="none",
    missing="cutoff history not read",
)
_row(
    "R-2026-EXPIRY",
    "2022-2026 Basic Agreement",
    "Agreement expires after the 2026 season (Dec 1 2026 recalled)",
    "cba_provision",
    "2026-12-01",
    "2022-03-10",
    src=W_MLBPA,
    loc="MLBPA article: 'Effective March 2022; expires 2026'; ESPN Jul 13 2026 cited as saying expiry threatens a lockout",
    status=SEC,
    group="all clubs",
    mech="Ends the tax schedule beyond 2026.",
    direction="none",
    conf="medium",
    testable=False,
    season=2026,
    transition="no schedule beyond 2026 exists in any verified source",
)
_row(
    "R-2026-LOCKOUT",
    "expired 2022-2026 agreement",
    "Reported lockout from early December 2026; scope of the transaction freeze unverified",
    "temporary_arrangement",
    "2026-12-02",
    None,
    src=W_MLBPA,
    loc="Wikipedia (cached): 'no lockout is confirmed'. Project memory records Rob saying MLB is in a lockout and headshots were pulled; 'the lockout itself was not independently confirmed'",
    status=ABS,
    group="all clubs",
    mech="If a 40-man freeze applies, MLB-contract trades are blocked; execution status unknown.",
    direction="execution blocked",
    conf="low",
    testable=False,
    season=2026,
    transition="end date unknown",
    missing="no primary or secondary confirmation; MLB and MLBPA pages blocked",
    flags=["unconfirmed"],
)
_row(
    "R-ABSENT-POST2026",
    "none",
    "No agreement after the 2022-26 agreement was verified at run time",
    "unchanged",
    "2026-12-16",
    "2026-12-16",
    src=SABR,
    loc="SABR archive lists nothing after the 2022-2026 CBA",
    status=ABS,
    group="all clubs",
    mech="Rules for 2027 onward are unknown.",
    direction="not estimable",
    conf="high",
    testable=False,
    season=2027,
    transition="any 2027+ calculation must return unknown",
    missing="no agreement exists in the sources reachable",
)
_row(
    "R-ABSENT-PRIMARY",
    "all agreements",
    "Primary agreement text was not read for any row",
    "unchanged",
    "2026-12-16",
    "2026-12-16",
    src=SABR,
    loc=NO_PRIMARY,
    status=ABS,
    group="all",
    mech="Every row rests on secondary or recalled evidence.",
    direction="n/a",
    conf="high",
    testable=False,
    season=2026,
    transition="n/a",
    missing="blocked sources; add mlbplayers.com and the SABR box host to the egress allowlist, or supply the PDF",
)

# ---- primary-text verification (Rob supplied the SABR agreement PDFs; text read with pdftotext -layout)
_DOCS = {
    "1997": (
        "1997-2001 Collective Bargaining Agreement 1.pdf",
        "https://sabr.box.com/s/e1t4ddpse0gs9d5f7933m6au8nybqr5p",
    ),
    "2002": (
        "2002-2006 Basic Agreement.pdf",
        "https://sabr.box.com/s/l8xd0qoredlouskf1s282gog0wuwlgc7",
    ),
    "2007": (
        "2007-2011 Collective Bargaining Agreement.pdf",
        "https://sabr.box.com/s/l03xaw63kcxnc00y28b1ks20qz5gqv3i",
    ),
    "2012": (
        "2012-2016 Collective Bargaining Agreement.pdf",
        "https://sabr.box.com/s/frrqc2896iew9z46vm4nze1cncamhkec",
    ),
    "2017": (
        "2017-2021 MLB Basic Agreement.pdf",
        "https://sabr.box.com/shared/static/9k7zzjc1ejxk4ngla5clgn7b2027sr2c.pdf",
    ),
    "2022": (
        "2022-2026 Basic Agreement.pdf",
        "https://sabr.box.com/shared/static/gqz669xschpch4dnz5z1voeb948gvmep.pdf",
    ),
}
PRIMARY = "primary_verified"


def _prim(rid: str, doc: str, loc: str, **upd) -> None:
    """Mark a row verified against the agreement text; ``loc`` names the article and a short quote."""
    r = {x["rule_id"]: x for x in ROWS}[rid]
    name, url = _DOCS[doc]
    r.update(evidence_status=PRIMARY, source_url=url, source_loc=f"{name}: {loc}", **upd)
    r["quality_flags"] = [f for f in r["quality_flags"] if f != "primary_text_not_read"]
    if r["known_date"] is not None and "missing_reason" not in upd:
        r["missing_reason"] = None


def _note(rid: str, text: str) -> None:
    r = {x["rule_id"]: x for x in ROWS}[rid]
    r["notes"] = (r["notes"] + " " + text).strip()


_prim(
    "R-1996-BA",
    "1997",
    "preamble 'dated as of the 7th of December 1996'; 'effective January 1, 1997'",
    signing_date="1996-12-07",
    known_date="1996-12-07",
    effective_date="1997-01-01",
    provision="Agreement dated Dec 7 1996, effective Jan 1 1997; luxury tax in Art. XXIII; ends Oct 31 2000 unless extended to 2001 (Art. XXVII)",
    notes="Corrects the recalled signing date 1996-11-26. Known date is the agreement's own date; an earlier announcement is possible. Revenue sharing not checked.",
)
_prim(
    "R-1997-CBT",
    "1997",
    "Art. XXIII(B)(1),(2),(5): 'The Luxury Tax rate shall be 35% in the 1997 and 1998'",
    provision="Luxury tax 1997-99: thresholds $51M, $55M, $58.9M (raised to the mean of the 5th and 6th payrolls when higher), rate 35%, 35%, 34%",
    notes="Wikipedia's 'top five payrolls' is the 5th/6th payroll midpoint adjustment, Art. XXIII(B)(3). No tax in 1996, 2000 or 2001.",
)
_prim(
    "R-2000-CBT-OFF",
    "1997",
    "Art. XXIII(B)(1): 'There shall be no Luxury Tax in the 2000 Contract Year'",
    provision="No luxury tax in 2000, nor in 2001 if the union extended the agreement",
)
_prim(
    "R-2002-BA",
    "2002",
    "preamble 'This Agreement, effective September 30, 2002'; term 'shall terminate on December 19, 2006'",
    effective_date="2002-09-30",
    provision="Agreement effective Sept 30 2002, terminates Dec 19 2006; tax returns for the 2003 Contract Year",
    notes="Signing date 2002-08-30 is still recalled.",
)
_prim(
    "R-2003-CBT",
    "2002",
    "Art. XXIII(B)(2)-(3): 'The Tax Threshold shall be $117 Million in the 2003 Contract'",
    provision="Thresholds $117M (2003), $120.5M, $128M, $136.5M (2006); 17.5% in 2003; 22.5% first time, 30% second, 40% third or fourth, counted by years over during the agreement; a first-time 2006 payer pays nothing",
    notes="Counts years over during the agreement, not consecutive years (Art. XXIII(B)(3)).",
)
_prim(
    "R-2006-BA",
    "2007",
    "preamble 'This Agreement, effective December 20, 2006'; term 'shall terminate on December 11, 2011'",
    effective_date="2006-12-20",
    provision="Agreement effective Dec 20 2006, terminates Dec 11 2011; the tax rate moves one level down per year under the threshold",
    mechanism="Rate ladder 22.5/30/40% that steps up per year over and down one level per year under; a 30% payer under for one year stays at 30%.",
    notes="Corrects the secondary claim of consecutive-season resets: Art. XXIII(B)(3)(c) steps down one level; a full reset needs two years under.",
)
_prim(
    "R-2007-CBT",
    "2007",
    "Art. XXIII(B)(2)-(3): 'The Tax Threshold shall be $148 Million in the 2007 Contract'",
    provision="Thresholds $148M (2007), $155M, $162M, $170M, $178M (2011); rates 22.5/30/40% as a ratchet (one level up per year over, one down per year under)",
    notes="Not a consecutive-count schedule, so cbt.py does not encode 2007-2011.",
)
_prim(
    "R-2006-TYPEAB",
    "2007",
    "Art. XX(B)(4): 'Type A Player shall be a Player who ranks in the upper twenty percent'",
    category="cba_provision",
    provision="Type A (top 20% of position group) and Type B (next 20%) free agents carry draft pick compensation if offered arbitration or signed before Dec 1; Type A gets a signing-club pick plus a special pick, Type B a special pick",
    mechanism="Elias-style ranking decides compensation; no single offer amount.",
    confidence="high",
    notes="Not unchanged: the 2002-06 text has Types A, B and C (Art. XX(B)(4)); 2007-11 has A and B only.",
)
_prim(
    "R-2011-BA",
    "2012",
    "preamble 'This Agreement, effective December 12, 2011'; term 'shall terminate on December 1, 2016'",
    effective_date="2011-12-12",
    provision="Agreement effective Dec 12 2011, terminates Dec 1 2016",
    transition_rule="Type A/B and Elias rankings do not appear in the 2012-16 text; the qualifying offer governs (Art. XX(B)(3)-(4))",
    notes="Signing date 2011-11-22 is still recalled.",
)
_prim(
    "R-2012-QO",
    "2012",
    "Art. XX(B)(3): 'under reserve (without interruption) to the same Club'",
    provision="Qualifying offer equal to the average of the 125 highest salaries; former club gets one Special Draft Choice after the last first-round selection; signing club forfeits its highest pick outside the top ten; no once-per-career limit in this text",
    mechanism="Only a club that held the player since Opening Day can tender; a midseason acquirer cannot.",
    confidence="high",
    direction="seller keeps one compensation pick; buyer gets none",
    notes="Corrects the recalled once-per-career limit: that clause first appears in the 2017-21 text.",
)
_prim(
    "R-2012-WC2",
    "2012",
    "Art. V: 'ten Clubs shall qualify for Post-Season play' with a single-game Wild Card round",
    provision="Ten postseason clubs: three division champions and two wild cards per league, wild cards play one game",
    confidence="high",
)
_prim(
    "R-2012-CBT",
    "2012",
    "Art. XXIII(B)(2): '$178 Million in the 2012 Contract Year, $178 Million in the 2013'",
    provision="Thresholds 2012-16: $178M, $178M, $189M, $189M, $189M; 2012 rates 20/30/40/42.5% set from the 2011 rate level; 2013-16 rates 17.5/30/40/50% set from the prior-year rate",
    confidence="high",
    missing_reason=None,
)
_prim(
    "R-2012-POOLS",
    "2012",
    "Art. XX(B)(4)(c)(ii): 'draft selections obtained in the Competitive Balance Lotteries'",
    provision="Rule 4 Signing Bonus Pools with forfeiture; Competitive Balance Lottery picks exist and can be assigned between clubs",
    notes="International pool terms were seen in an attachment but not checked in detail.",
)
_prim(
    "R-2016-BA",
    "2017",
    "preamble 'This Agreement, effective December 1, 2016'; term 'shall terminate on December 1, 2021'",
    effective_date="2016-12-01",
    provision="Agreement effective Dec 1 2016, terminates Dec 1 2021 11:59 PM ET",
    notes="Signing date 2016-11-30 is still recalled.",
)
_prim(
    "R-2017-CBT",
    "2017",
    "Art. XXIII(B)(2)-(5): 'shall be $195 million in the 2017 Contract Year'",
    provision="Thresholds $195M (2017) to $210M (2021); rates 20/30/50%; +12% from $20M over, +45% (42.5% first-time) from $40M over; 2017 phase-in; second-surcharge draft penalty from 2018",
    transition_rule="2017 tax is the lesser of the full tax and the average of it and the tax under the old $189M schedule (Art. XXIII(B)(5)); 2012-16 payer years count toward status (B)(3)(b)",
    confidence="high",
    missing_reason=None,
)
_prim(
    "R-2017-QO",
    "2017",
    "Art. XX(B)(3): 'has never previously received a Qualifying Offer'",
    provision="Once-per-career limit added; former club's pick after Competitive Balance Round B, after round one for a revenue-sharing payee when the player signs for $50M+, after round four for a CBT payor; signing club forfeits 2nd and 5th picks (CBT payor), 3rd (payee) or 2nd, plus pool cuts",
    mechanism="Seller's pick value now depends on its own revenue-sharing and CBT status and on the contract size.",
    confidence="high",
    direction="seller pick value tiered by club status",
    effective_date="2016-12-01",
    transition_rule="first class affected: free agents after the 2017 season",
)
_prim(
    "R-2022-BA",
    "2022",
    "preamble 'This Agreement, effective March 10, 2022'; Art. XXVI 'terminate on December 1, 2026'",
    effective_date="2022-03-10",
    provision="Agreement effective Mar 10 2022, terminates Dec 1 2026 at 11:59 PM ET",
    confidence="high",
    transition_rule="expires after the 2026 season; 2022 deadline date is not in the agreement text",
)
_prim(
    "R-2022-CBT",
    "2022",
    "Art. XXIII(B)(2): 'and $244 million in the 2026 Contract Year'",
    provision="Thresholds $230M, $233M, $237M, $241M, $244M (2022-26); +20/+40/+60M surcharge bands at 12%, 45% (42.5% first-time), 60%; rates 20/30/50%; draft pick back ten places at or above the second surcharge threshold",
    confidence="high",
    quality_flags=["2026_threshold_conflict_resolved_244"],
    missing_reason=None,
    notes="Resolves 242 vs 244: Art. XXIII(B)(2) says $244M for 2026. Chart in (B)(4)(b); 2017-21 payer years count toward status (B)(3)(b).",
)
_prim(
    "R-2022-QO",
    "2022",
    "Art. XX(B)(3)-(4): 'has never previously received a Qualifying Offer'",
    provision="Qualifying offer terms identical to the 2017-21 text: continuous reserve since Opening Day, once per career, tiered pick compensation",
    confidence="high",
    missing_reason=None,
)
_prim(
    "R-2022-PLAYOFF12",
    "2022",
    "Art. V: 'twelve Clubs shall qualify for Post-Season play'",
    confidence="high",
)
_prim(
    "R-2022-PREARB",
    "2022",
    "Art. XV(D)(2): 'shall be $50 million'; Art. VI(A)(1): minimum $700,000 in 2022, $780,000 in 2026",
    provision="Pre-arbitration performance bonus pool $50M a year; minimum salary $700,000 (2022) rising $20,000 a year to $780,000 (2026)",
    confidence="high",
)
_prim(
    "R-2022-PPI",
    "2022",
    "Art. XX(B)(4)(b): 'after any Prospect Promotion Incentive Selections'",
    provision="Prospect Promotion Incentive draft selections exist and sit at the end of the first round",
    notes="Existence and draft position only; the earning rules are outside the agreement text read.",
)
_prim(
    "R-UNCH-6YR-FA",
    "2022",
    "Art. XX(B)(1): 'Player with 6 or more years of Major League service'",
    provision="Free agency at six years of service, same text in the 2002-06 through 2022-26 agreements",
    confidence="high",
    notes="Verified 2002-2026. Earlier years not read (1970, 1976 and 1990-93 are scans).",
)
_prim(
    "R-UNCH-10-5",
    "2022",
    "Art. XIX(A)(1): 'ten or more years of Major League service, the last five'",
    provision="Consent right for 10 years of service with 5 on one club; Art. XIX(A)(2) adds consent for assignment to a Minor League club at 5 or more years",
    confidence="high",
    notes="Same text in 2002-06 through 2022-26. 1973 introduction not verified.",
)
_prim(
    "R-UNCH-ARB3",
    "2022",
    "Art. VI(E)(1)(a)-(b): 'three or more years of Major League service'",
    provision="Arbitration at three years of service; Super Two admits the top 22% (17% in 2002-11) of the two-to-three year class with 86 days the prior season; 172 days make a service year (Art. XXI(A)(1))",
    confidence="high",
    notes="Super Two share moved from 17% (2002-06, 2007-11) to 22% (2012-16 on).",
)
_prim(
    "R-2026-EXPIRY",
    "2022",
    "Art. XXVI: 'shall terminate on December 1, 2026 at 11:59 P.M.'",
    effective_date="2026-12-01",
    confidence="high",
    provision="Agreement terminates Dec 1 2026 at 11:59 PM Eastern",
    mechanism="Ends the tax schedule after 2026.",
)
_row(
    "R-2012-SUPER2",
    "2012-2016 Basic Agreement",
    "Super Two cutoff raised from the top 17% to the top 22% of the class",
    "cba_provision",
    "2011-12-12",
    "2011-11-22",
    src="",
    loc="",
    status=REC,
    group="players with 2-3 years of service",
    mech="More 2-3 year players reach arbitration a year early, so control years cost more.",
    direction="control years cost more for clubs holding 2-3 year players",
    conf="high",
    testable=True,
    season=2012,
    transition="first arbitration class: after the 2012 season",
)
_prim(
    "R-2012-SUPER2",
    "2012",
    "Art. VI(E)(1)(b): 'ranks in the top 22% (rounded to the nearest whole number)'; 2007-11 text: top seventeen percent",
    missing_reason=None,
)
_row(
    "R-2022-CBT-ALLOC",
    "2022-2026 Basic Agreement",
    "Tax payroll allocation in a trade: by days, with a capped cash credit",
    "cba_provision",
    "2022-03-10",
    "2022-03-10",
    src="",
    loc="",
    status=REC,
    group="clubs trading players or cash",
    mech="Salary moves to the assignee the day after the assignment; in a season the assignee's AAV is recalculated as if the contract began then ((C)(2)(b)(i)(A), routed through (C)(2)(c) to E(2)); the assignor takes a net undercharge or overcharge true-up ((C)(2)(b)(i)(B)); salary-defraying cash is added to the payor and subtracted from the payee, capped at the acquired salaries.",
    direction="buyer's tax payroll rises by the days-remaining share of the recalculated AAV (not the original AAV) less received cash; the seller's changes by the true-up",
    conf="high",
    testable=True,
    season=2022,
    transition="a post-deadline cash payment not tied to salary lands in the next Contract Year",
    signed="2022-03-10",
)
_prim(
    "R-2022-CBT-ALLOC",
    "2022",
    "Art. XXIII(C)(2)(b): 'allocated to the assignee Club on the following day'",
    missing_reason=None,
    notes="Assignee AAV recalculation and assignor net overcharge/undercharge true-up (pdf p137-138) are modeled in economics.py from 2022-03-10; the true-up needs the assignor's paid and allocated totals, and an overcharge's earlier-season tax credit is reported, not applied.",
)
_note(
    "R-2022-DRAFT-LOTTERY",
    "Searched the 2022-26 agreement text: no 'lottery' string; the rule is outside the agreement text read.",
)
_note("R-2022-UDH", "Searched the 2022-26 agreement text: the designated hitter rule is not in it.")
_note(
    "R-2022-ROSTER",
    "Searched the 2022-26 agreement text: no roster-size, pitcher-limit or trade-deadline date; those sit in the Major League Rules.",
)
_note(
    "R-2023-RULES",
    "Searched the 2022-26 agreement text: no Joint Competition Committee clause found.",
)
_note(
    "R-2021-LOCKOUT",
    "The 2022-26 agreement text has no freeze or lockout clause, so the 40-man freeze scope stays unverified.",
)
for _rid in ("R-1970-BA", "R-1973-ARB", "R-1976-BA", "R-1976-LOCKOUT", "R-1980-BA", "R-1990-BA"):
    _note(_rid, "1970, 1976 and 1990-93 agreement PDFs are scans with no text layer; not read.")
_r = {x["rule_id"]: x for x in ROWS}["R-ABSENT-PRIMARY"]
_r.update(
    provision="Primary text read for 1997-2001 through 2022-26; scanned 1970, 1976 and 1990-93 agreements not read",
    mechanism="Rows touching those scans, pre-1997 rules, court and arbitration decisions and league rules stay secondary or recalled.",
    source_loc="B/text/*.txt via pdftotext -layout; scans have no text layer",
    missing_reason="OCR the three scans to verify pre-1997 rows",
)


def _fix(rid: str, *, note: str, caveat: bool = False, **upd) -> None:
    """Apply an audit correction to a row and keep the reason in its notes."""
    r = {x["rule_id"]: x for x in ROWS}[rid]
    r.update(upd)
    r["notes"] = (r["notes"] + " " + note).strip()
    if caveat and "audit_caveat" not in r["quality_flags"]:
        r["quality_flags"] = [*r["quality_flags"], "audit_caveat"]


# Stream-4 audit against the saved agreement text and an OCR pass of the scans (2026-12-18).
_fix(
    "R-2006-TYPEAB",
    effective_date="2006-12-20",
    effective_season=2007,
    prec="day",
    note="Audit: the 20/40 percent split and A/B-only ladder start with the 2007-11 agreement (effective 2006-12-20), "
    "signing deadline Dec 1. The 2002-06 text and the 1990-93 scan (OCR) use Types A/B/C at 30/50/60% with a Dec 7 deadline.",
)
_fix(
    "R-2022-CBT-ALLOC",
    provision="Tax payroll allocation in a trade: the 2022-26 agreement adds an assignee AAV recalculation and an assignor net over/undercharge true-up; allocation by days and the cash rules predate it",
    note="Audit: allocation by days (assignor through the assignment date, assignee from the next day) is already in the "
    "2007-11, 2012-16 and 2017-21 texts. The strings Net Undercharge, Net Overcharge and AAV recalculation appear only in 2022-26 "
    "(Art. XXIII(C)(2)(b)). Only the true-up and recalculation are a 2022 change; economics.py models both from 2022-03-10.",
    caveat=True,
)
_fix(
    "R-1990-BA",
    effective_date="1990-01-01",
    signing_date="1990-03-19",
    note="Audit (OCR of the scan): dated March 19 1990, provisions effective January 1 1990 unless stated; "
    "top-17% Super Two 'effective in 1991 and thereafter'; Types A/B/C at 30/50/60%.",
)
_fix(
    "R-UNCH-ARB3",
    provision="Arbitration at three years of service; Super Two admits the top 17% (effective 1991 through 2011) or 22% (2012 on) of the two-to-three year class with 86 days the prior season; 172 days make a service year (Art. XXI(A)(1))",
    confidence="medium",
    note="Audit: 17% appears in the 1990-93 (OCR), 1997-2001, 2002-06 and 2007-11 texts. A 1985 start is not supported by any text read.",
    caveat=True,
)
_fix(
    "R-UNCH-10-5",
    confidence="medium",
    note="Audit: same text in the 1976 and 1990-93 scans (OCR) and in 2002-26; absent from the 1970 OCR text. The 1973 introduction year stays unverified.",
    caveat=True,
)
_fix(
    "R-2012-POOLS",
    confidence="low",
    note="Audit: the cited text says forfeiture reaches picks obtained through assignments and in the lotteries; it does not state that lottery picks are tradable.",
    caveat=True,
)
_fix(
    "R-2022-PPI",
    confidence="low",
    note="Audit: one mention in the text (a pick placed after any PPI selections); 'end of the first round' is inferred.",
    caveat=True,
)
_fix(
    "R-2003-CBT",
    note="Audit: clause (d) says third or fourth consecutive time, which conflicts with the 'not consecutive' note above; 2006 has special cases in (b)-(d).",
    caveat=True,
)
_fix(
    "R-2007-CBT",
    note="Audit: 2007 starts at 40% for a club over in 2006; a 30% club stays at 30% after one year under and drops to 22.5% after two.",
    caveat=True,
)
_fix(
    "R-2022-QO",
    note="Audit: near-identical to 2017-21; the revenue-sharing-payee pick now sits after any Prospect Promotion Incentive selections.",
    caveat=True,
)


def rows() -> list[dict]:
    """Copies of every timeline row."""
    return [dict(r) for r in ROWS]


def by_id() -> dict[str, dict]:
    """Rows keyed by rule_id."""
    return {r["rule_id"]: r for r in ROWS}


def known_by(as_of: str) -> list[dict]:
    """Rows whose known_date is on or before ``as_of`` (ISO date). Null known_date is excluded."""
    return [dict(r) for r in ROWS if r["known_date"] is not None and r["known_date"] <= as_of]


def write_jsonl(path: str | Path) -> int:
    """Write the rows as JSON Lines and return the count."""
    with open(path, "w", encoding="utf-8") as f:
        for r in ROWS:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(ROWS)


if __name__ == "__main__":
    print(write_jsonl(sys.argv[1]))
