from __future__ import annotations

from dataclasses import dataclass

from app.analytics.domain.rules import TiePolicy
from app.analytics.domain.versioning import CALCULATION_VERSION


def _require_non_negative_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")


def safe_divide(
    numerator: int | float,
    denominator: int | float,
    *,
    scale: float = 1.0,
) -> float | None:
    """
    Divide ``numerator * scale`` by ``denominator``, returning ``None`` when
    ``denominator == 0``.
    """

    if isinstance(denominator, bool) or isinstance(numerator, bool):
        raise ValueError("Boolean arguments are invalid for safe_divide.")
    if denominator < 0:
        raise ValueError("denominator must be >= 0.")
    if denominator == 0:
        return None
    return (numerator * scale) / denominator


def format_overs_display(
    legal_balls: int,
    balls_per_over: int = 6,
) -> str:
    """
    Format integer ``legal_balls`` into cricket overs notation (e.g. ``10.3``).
    """

    _require_non_negative_int(legal_balls, "legal_balls")
    _require_non_negative_int(balls_per_over, "balls_per_over")
    if balls_per_over <= 0:
        raise ValueError("balls_per_over must be > 0.")

    completed_overs = legal_balls // balls_per_over
    remaining_balls = legal_balls % balls_per_over
    return f"{completed_overs}.{remaining_balls}"


def overs_to_decimal(
    legal_balls: int,
    balls_per_over: int = 6,
) -> float:
    """
    Convert integer ``legal_balls`` into exact decimal overs (e.g. ``10.5``).
    """

    _require_non_negative_int(legal_balls, "legal_balls")
    _require_non_negative_int(balls_per_over, "balls_per_over")
    if balls_per_over <= 0:
        raise ValueError("balls_per_over must be > 0.")

    return legal_balls / balls_per_over


@dataclass(slots=True, frozen=True)
class BattingSummary:
    """
    Pure domain batting summary preserving explicit participation buckets.
    """

    innings_batted_observed: int
    runs: int
    balls_faced: int
    ordinary_dismissals: int
    retired_outs: int
    retired_hurt_events: int
    retired_hurt_not_outs: int
    ordinary_not_outs_observed: int
    dismissals: int
    average: float | None
    strike_rate: float | None
    calculation_version: str


def compute_batting_summary(
    *,
    innings_batted_observed: int,
    runs: int,
    balls_faced: int,
    ordinary_dismissals: int,
    retired_outs: int = 0,
    retired_hurt_events: int = 0,
    retired_hurt_not_outs: int = 0,
    ordinary_not_outs_observed: int = 0,
    calculation_version: str = CALCULATION_VERSION,
) -> BattingSummary:
    """
    Compute batting average and strike rate from explicit participation counts
    without inferring official not-outs from ``innings_batted - dismissals``.
    """

    for name, value in (
        ("innings_batted_observed", innings_batted_observed),
        ("runs", runs),
        ("balls_faced", balls_faced),
        ("ordinary_dismissals", ordinary_dismissals),
        ("retired_outs", retired_outs),
        ("retired_hurt_events", retired_hurt_events),
        ("retired_hurt_not_outs", retired_hurt_not_outs),
        ("ordinary_not_outs_observed", ordinary_not_outs_observed),
    ):
        _require_non_negative_int(value, name)

    if retired_hurt_not_outs > retired_hurt_events:
        raise ValueError(
            "retired_hurt_not_outs cannot exceed retired_hurt_events."
        )

    # Terminal per-innings outcomes are mutually exclusive; retired_hurt_events
    # is omitted from this sum because an innings may include a retired-hurt
    # exit followed by return and subsequent dismissal in the same innings_id.
    terminal_outcomes_count = (
        ordinary_dismissals
        + retired_outs
        + retired_hurt_not_outs
        + ordinary_not_outs_observed
    )
    if terminal_outcomes_count > innings_batted_observed:
        raise ValueError(
            "Mutually exclusive terminal innings outcomes cannot exceed "
            "innings_batted_observed."
        )

    dismissals = ordinary_dismissals + retired_outs
    average = safe_divide(runs, dismissals)
    strike_rate = safe_divide(runs, balls_faced, scale=100.0)

    return BattingSummary(
        innings_batted_observed=innings_batted_observed,
        runs=runs,
        balls_faced=balls_faced,
        ordinary_dismissals=ordinary_dismissals,
        retired_outs=retired_outs,
        retired_hurt_events=retired_hurt_events,
        retired_hurt_not_outs=retired_hurt_not_outs,
        ordinary_not_outs_observed=ordinary_not_outs_observed,
        dismissals=dismissals,
        average=average,
        strike_rate=strike_rate,
        calculation_version=calculation_version,
    )


@dataclass(slots=True, frozen=True)
class BowlingSummary:
    """
    Pure domain bowling summary using ADR-013 legal-ball and bowler-run rules.
    """

    runs_conceded: int
    legal_balls: int
    wickets: int
    maidens: int
    wides: int
    noballs: int
    balls_per_over: int
    overs_display: str
    overs_decimal: float
    economy: float | None
    average: float | None
    strike_rate: float | None
    calculation_version: str


def compute_bowling_summary(
    *,
    runs_conceded: int,
    legal_balls: int,
    wickets: int,
    maidens: int = 0,
    wides: int = 0,
    noballs: int = 0,
    balls_per_over: int = 6,
    calculation_version: str = CALCULATION_VERSION,
) -> BowlingSummary:
    """
    Compute overs, economy, average, and bowling strike rate from explicit
    bowler-conceded runs, legal balls, and bowler-credited wickets.
    """

    for name, value in (
        ("runs_conceded", runs_conceded),
        ("legal_balls", legal_balls),
        ("wickets", wickets),
        ("maidens", maidens),
        ("wides", wides),
        ("noballs", noballs),
        ("balls_per_over", balls_per_over),
    ):
        _require_non_negative_int(value, name)

    if balls_per_over <= 0:
        raise ValueError("balls_per_over must be > 0.")

    overs_display = format_overs_display(legal_balls, balls_per_over)
    overs_decimal = overs_to_decimal(legal_balls, balls_per_over)
    economy = safe_divide(runs_conceded * balls_per_over, legal_balls)
    average = safe_divide(runs_conceded, wickets)
    strike_rate = safe_divide(legal_balls, wickets)

    return BowlingSummary(
        runs_conceded=runs_conceded,
        legal_balls=legal_balls,
        wickets=wickets,
        maidens=maidens,
        wides=wides,
        noballs=noballs,
        balls_per_over=balls_per_over,
        overs_display=overs_display,
        overs_decimal=overs_decimal,
        economy=economy,
        average=average,
        strike_rate=strike_rate,
        calculation_version=calculation_version,
    )


@dataclass(slots=True, frozen=True)
class TeamWinPctSummary:
    """
    Pure domain outcome breakdown ensuring unresolved ties are never losses.
    """

    matches_played: int
    wins_ordinary: int
    losses_ordinary: int
    super_over_ties_won: int
    super_over_ties_lost: int
    unresolved_ties: int
    no_results: int
    decided_matches: int
    win_pct: float | None
    tie_policy: TiePolicy
    calculation_version: str


def compute_decided_win_pct(
    *,
    wins_ordinary: int,
    losses_ordinary: int,
    super_over_ties_won: int = 0,
    super_over_ties_lost: int = 0,
    unresolved_ties: int = 0,
    no_results: int = 0,
    tie_policy: TiePolicy = TiePolicy.SUPER_OVER_AS_DECIDED,
    calculation_version: str = CALCULATION_VERSION,
) -> TeamWinPctSummary:
    """
    Compute team win percentage from separated raw match outcomes without
    counting unresolved ties as losses.
    """

    for name, value in (
        ("wins_ordinary", wins_ordinary),
        ("losses_ordinary", losses_ordinary),
        ("super_over_ties_won", super_over_ties_won),
        ("super_over_ties_lost", super_over_ties_lost),
        ("unresolved_ties", unresolved_ties),
        ("no_results", no_results),
    ):
        _require_non_negative_int(value, name)

    matches_played = (
        wins_ordinary
        + losses_ordinary
        + super_over_ties_won
        + super_over_ties_lost
        + unresolved_ties
        + no_results
    )
    wins = wins_ordinary + super_over_ties_won
    losses = losses_ordinary + super_over_ties_lost
    decided_matches = wins + losses

    if tie_policy == TiePolicy.SUPER_OVER_AS_DECIDED:
        win_pct = safe_divide(wins, decided_matches, scale=100.0)
    elif tie_policy == TiePolicy.UNRESOLVED_SPLIT_HALF:
        eligible = matches_played - no_results
        win_pct = safe_divide(wins + 0.5 * unresolved_ties, eligible, scale=100.0)
    else:
        raise ValueError(f"Unsupported tie_policy: {tie_policy}")

    return TeamWinPctSummary(
        matches_played=matches_played,
        wins_ordinary=wins_ordinary,
        losses_ordinary=losses_ordinary,
        super_over_ties_won=super_over_ties_won,
        super_over_ties_lost=super_over_ties_lost,
        unresolved_ties=unresolved_ties,
        no_results=no_results,
        decided_matches=decided_matches,
        win_pct=win_pct,
        tie_policy=tie_policy,
        calculation_version=calculation_version,
    )
