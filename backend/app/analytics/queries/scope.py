from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum

from sqlalchemy import ColumnElement, exists, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.database.enums import DismissalKind, OutcomeMethod, ResultType, TossDecision
from app.database.models.delivery import Delivery
from app.database.models.delivery_fielder import DeliveryFielder
from app.database.models.delivery_wicket import DeliveryWicket
from app.database.models.innings import Innings
from app.database.models.league import League
from app.database.models.match import Match
from app.database.models.player import Player
from app.database.models.season import Season
from app.database.models.team import Team
from app.database.models.venue import Venue


def _require_positive_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer.")


def _require_non_negative_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")


class SuperOverFilter(str, Enum):
    """Explicit separation policy for regulation vs. Super Over innings."""

    EXCLUDE = "exclude"
    ONLY = "only"
    INCLUDE = "include"


@dataclass(slots=True, frozen=True)
class AnalyticsScope:
    """
    Composable read-only scope filters anchored to canonical surrogate IDs
    (``players.id``, ``teams.id``, ``leagues.id``, ``seasons.id``, ``matches.id``)
    and explicit Super Over separation.
    """

    league_id: int | None = None
    season_id: int | None = None
    season_year: int | None = None
    match_id: int | None = None
    innings_id: int | None = None
    match_source_id: str | None = None
    venue_id: int | None = None
    match_team_id: int | None = None
    batting_team_id: int | None = None
    bowling_team_id: int | None = None
    player_id: int | None = None
    innings_number: int | None = None
    super_over_filter: SuperOverFilter = SuperOverFilter.EXCLUDE
    over_start: int | None = None
    over_end: int | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "league_id",
            "season_id",
            "season_year",
            "match_id",
            "innings_id",
            "venue_id",
            "match_team_id",
            "batting_team_id",
            "bowling_team_id",
            "player_id",
            "innings_number",
        ):
            val = getattr(self, field_name)
            if val is not None:
                _require_positive_int(val, field_name)

        if self.match_source_id is not None:
            if (
                not isinstance(self.match_source_id, str)
                or not self.match_source_id.strip()
            ):
                raise ValueError("match_source_id must be a non-empty string.")
            object.__setattr__(
                self, "match_source_id", self.match_source_id.strip()
            )

        if not isinstance(self.super_over_filter, SuperOverFilter):
            raise ValueError(
                "super_over_filter must be a SuperOverFilter enum value."
            )

        if self.over_start is not None:
            _require_non_negative_int(self.over_start, "over_start")
        if self.over_end is not None:
            _require_non_negative_int(self.over_end, "over_end")
        if (
            self.over_start is not None
            and self.over_end is not None
            and self.over_end < self.over_start
        ):
            raise ValueError("over_end must be >= over_start.")


@dataclass(slots=True, frozen=True)
class PlayerIdentityRow:
    """Canonical internal player identity mapped to its source-specific ID."""

    player_id: int
    source_id: str
    full_name: str


@dataclass(slots=True, frozen=True)
class MatchScopeRow:
    """Read-only match metadata projection resolved within an AnalyticsScope."""

    match_id: int
    source_id: str
    league_id: int
    league_name: str
    season_id: int
    season_year: int
    venue_id: int
    venue_name: str
    team1_id: int
    team1_name: str
    team2_id: int
    team2_name: str
    match_date: date
    match_number: int | None
    toss_winner_id: int
    toss_decision: TossDecision
    winner_id: int | None
    result_type: ResultType | None
    result_margin: int | None
    outcome_method: OutcomeMethod | None
    player_of_match_id: int | None


@dataclass(slots=True, frozen=True)
class InningsScopeRow:
    """Read-only innings metadata projection keeping Super Over explicitly tagged."""

    innings_id: int
    match_id: int
    match_source_id: str
    league_id: int
    season_id: int
    season_year: int
    match_date: date
    venue_id: int
    innings_number: int
    is_super_over: bool
    batting_team_id: int
    batting_team_name: str
    bowling_team_id: int
    bowling_team_name: str
    persisted_runs: int
    persisted_wickets: int
    persisted_balls: int


def build_match_filters(scope: AnalyticsScope) -> tuple[ColumnElement[bool], ...]:
    """Build SQLAlchemy predicate clauses targeting Match and Season."""

    clauses: list[ColumnElement[bool]] = []
    if scope.league_id is not None:
        clauses.append(Season.league_id == scope.league_id)
    if scope.season_id is not None:
        clauses.append(Match.season_id == scope.season_id)
    if scope.season_year is not None:
        clauses.append(Season.year == scope.season_year)
    if scope.match_id is not None:
        clauses.append(Match.id == scope.match_id)
    if scope.match_source_id is not None:
        clauses.append(Match.source_id == scope.match_source_id)
    if scope.venue_id is not None:
        clauses.append(Match.venue_id == scope.venue_id)
    if scope.match_team_id is not None:
        clauses.append(
            or_(
                Match.team1_id == scope.match_team_id,
                Match.team2_id == scope.match_team_id,
            )
        )
    return tuple(clauses)


def build_innings_filters(scope: AnalyticsScope) -> tuple[ColumnElement[bool], ...]:
    """Build SQLAlchemy predicate clauses targeting Innings, Match, and Season."""

    clauses = list(build_match_filters(scope))
    if scope.innings_id is not None:
        clauses.append(Innings.id == scope.innings_id)
    if scope.batting_team_id is not None:
        clauses.append(Innings.batting_team_id == scope.batting_team_id)
    if scope.bowling_team_id is not None:
        clauses.append(Innings.bowling_team_id == scope.bowling_team_id)
    if scope.innings_number is not None:
        clauses.append(Innings.innings_number == scope.innings_number)
    if scope.super_over_filter == SuperOverFilter.EXCLUDE:
        clauses.append(Innings.is_super_over.is_(False))
    elif scope.super_over_filter == SuperOverFilter.ONLY:
        clauses.append(Innings.is_super_over.is_(True))
    return tuple(clauses)


def build_delivery_over_filters(
    scope: AnalyticsScope,
) -> tuple[ColumnElement[bool], ...]:
    """Build SQLAlchemy over-window predicate clauses targeting Delivery."""

    clauses: list[ColumnElement[bool]] = []
    if scope.over_start is not None:
        clauses.append(Delivery.over_number >= scope.over_start)
    if scope.over_end is not None:
        clauses.append(Delivery.over_number <= scope.over_end)
    return tuple(clauses)


def scoped_innings_ids_cte(scope: AnalyticsScope):
    """
    Return a shared SQLAlchemy CTE of ``innings.id`` rows matching ``scope``
    so multi-CTE queries expand the scope predicate once rather than inline.
    """

    stmt = (
        select(
            Innings.id.label("innings_id"),
            Innings.is_super_over.label("is_super_over"),
        )
        .join(Match, Innings.match_id == Match.id)
        .join(Season, Match.season_id == Season.id)
    )
    filters = build_innings_filters(scope)
    if filters:
        stmt = stmt.where(*filters)
    return stmt.cte("scoped_innings")


def validate_unsupported_scope_fields(
    scope: AnalyticsScope,
    *,
    query_name: str,
    unsupported_fields: Sequence[str],
) -> None:
    """
    Reject non-default ``AnalyticsScope`` filters that a given query cannot apply,
    preventing callers from mistaking an ignored filter for an applied predicate.
    """

    active: list[str] = []
    for field_name in unsupported_fields:
        if field_name == "super_over_filter":
            if scope.super_over_filter != SuperOverFilter.EXCLUDE:
                active.append("super_over_filter")
        elif getattr(scope, field_name) is not None:
            active.append(field_name)

    if active:
        joined = ", ".join(active)
        raise ValueError(
            f"{query_name} does not support AnalyticsScope filter(s): {joined}."
        )


def resolve_player_by_source_id(
    session: Session,
    source_id: str,
) -> PlayerIdentityRow | None:
    """Resolve a canonical player row from its source-specific external ID."""

    if not isinstance(source_id, str) or not source_id.strip():
        raise ValueError("source_id must be a non-empty string.")

    row = session.execute(
        select(Player.id, Player.source_id, Player.full_name).where(
            Player.source_id == source_id.strip()
        )
    ).one_or_none()
    if row is None:
        return None
    return PlayerIdentityRow(
        player_id=row.id,
        source_id=row.source_id,
        full_name=row.full_name,
    )


def fetch_players_by_full_name(
    session: Session,
    full_name: str,
) -> tuple[PlayerIdentityRow, ...]:
    """
    Return all distinct canonical players sharing ``full_name`` ordered by ``players.id``.

    Never merges or collapses distinct ``players.id`` rows sharing a display name.
    """

    if not isinstance(full_name, str) or not full_name.strip():
        raise ValueError("full_name must be a non-empty string.")

    rows = session.execute(
        select(Player.id, Player.source_id, Player.full_name)
        .where(Player.full_name == full_name.strip())
        .order_by(Player.id.asc())
    ).all()
    return tuple(
        PlayerIdentityRow(
            player_id=row.id,
            source_id=row.source_id,
            full_name=row.full_name,
        )
        for row in rows
    )


def fetch_players_by_ids(
    session: Session,
    player_ids: Sequence[int],
) -> dict[int, PlayerIdentityRow]:
    """Fetch canonical player metadata keyed strictly by ``players.id``."""

    unique_ids = sorted(set(player_ids))
    for pid in unique_ids:
        _require_positive_int(pid, "player_id")
    if not unique_ids:
        return {}

    rows = session.execute(
        select(Player.id, Player.source_id, Player.full_name).where(
            Player.id.in_(unique_ids)
        )
    ).all()
    return {
        row.id: PlayerIdentityRow(
            player_id=row.id,
            source_id=row.source_id,
            full_name=row.full_name,
        )
        for row in rows
    }


def fetch_match_scope(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
) -> tuple[MatchScopeRow, ...]:
    """Retrieve read-only match metadata ordered deterministically by date and id."""

    validate_unsupported_scope_fields(
        scope,
        query_name="fetch_match_scope",
        unsupported_fields=(
            "innings_id",
            "batting_team_id",
            "bowling_team_id",
            "player_id",
            "innings_number",
            "super_over_filter",
            "over_start",
            "over_end",
        ),
    )

    team1_alias = aliased(Team)
    team2_alias = aliased(Team)

    stmt = (
        select(
            Match.id.label("match_id"),
            Match.source_id.label("source_id"),
            League.id.label("league_id"),
            League.name.label("league_name"),
            Season.id.label("season_id"),
            Season.year.label("season_year"),
            Venue.id.label("venue_id"),
            Venue.name.label("venue_name"),
            Match.team1_id.label("team1_id"),
            team1_alias.full_name.label("team1_name"),
            Match.team2_id.label("team2_id"),
            team2_alias.full_name.label("team2_name"),
            Match.match_date.label("match_date"),
            Match.match_number.label("match_number"),
            Match.toss_winner_id.label("toss_winner_id"),
            Match.toss_decision.label("toss_decision"),
            Match.winner_id.label("winner_id"),
            Match.result_type.label("result_type"),
            Match.result_margin.label("result_margin"),
            Match.outcome_method.label("outcome_method"),
            Match.player_of_match_id.label("player_of_match_id"),
        )
        .join(Season, Match.season_id == Season.id)
        .join(League, Season.league_id == League.id)
        .join(Venue, Match.venue_id == Venue.id)
        .join(team1_alias, Match.team1_id == team1_alias.id)
        .join(team2_alias, Match.team2_id == team2_alias.id)
        .order_by(Match.match_date.asc(), Match.id.asc())
    )

    filters = build_match_filters(scope)
    if filters:
        stmt = stmt.where(*filters)

    rows = session.execute(stmt).all()
    return tuple(
        MatchScopeRow(
            match_id=row.match_id,
            source_id=row.source_id,
            league_id=row.league_id,
            league_name=row.league_name,
            season_id=row.season_id,
            season_year=row.season_year,
            venue_id=row.venue_id,
            venue_name=row.venue_name,
            team1_id=row.team1_id,
            team1_name=row.team1_name,
            team2_id=row.team2_id,
            team2_name=row.team2_name,
            match_date=row.match_date,
            match_number=row.match_number,
            toss_winner_id=row.toss_winner_id,
            toss_decision=row.toss_decision,
            winner_id=row.winner_id,
            result_type=row.result_type,
            result_margin=row.result_margin,
            outcome_method=row.outcome_method,
            player_of_match_id=row.player_of_match_id,
        )
        for row in rows
    )


def fetch_innings_scope(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
) -> tuple[InningsScopeRow, ...]:
    """
    Retrieve read-only innings metadata ordered deterministically by
    ``(match_date, match_id, innings_number)``.
    """

    validate_unsupported_scope_fields(
        scope,
        query_name="fetch_innings_scope",
        unsupported_fields=(
            "player_id",
            "over_start",
            "over_end",
        ),
    )

    batting_team = aliased(Team)
    bowling_team = aliased(Team)

    stmt = (
        select(
            Innings.id.label("innings_id"),
            Match.id.label("match_id"),
            Match.source_id.label("match_source_id"),
            Season.league_id.label("league_id"),
            Season.id.label("season_id"),
            Season.year.label("season_year"),
            Match.match_date.label("match_date"),
            Match.venue_id.label("venue_id"),
            Innings.innings_number.label("innings_number"),
            Innings.is_super_over.label("is_super_over"),
            Innings.batting_team_id.label("batting_team_id"),
            batting_team.full_name.label("batting_team_name"),
            Innings.bowling_team_id.label("bowling_team_id"),
            bowling_team.full_name.label("bowling_team_name"),
            Innings.runs.label("persisted_runs"),
            Innings.wickets.label("persisted_wickets"),
            Innings.balls.label("persisted_balls"),
        )
        .join(Match, Innings.match_id == Match.id)
        .join(Season, Match.season_id == Season.id)
        .join(batting_team, Innings.batting_team_id == batting_team.id)
        .join(bowling_team, Innings.bowling_team_id == bowling_team.id)
        .order_by(
            Match.match_date.asc(),
            Match.id.asc(),
            Innings.innings_number.asc(),
        )
    )

    filters = build_innings_filters(scope)
    if filters:
        stmt = stmt.where(*filters)

    rows = session.execute(stmt).all()
    return tuple(
        InningsScopeRow(
            innings_id=row.innings_id,
            match_id=row.match_id,
            match_source_id=row.match_source_id,
            league_id=row.league_id,
            season_id=row.season_id,
            season_year=row.season_year,
            match_date=row.match_date,
            venue_id=row.venue_id,
            innings_number=row.innings_number,
            is_super_over=row.is_super_over,
            batting_team_id=row.batting_team_id,
            batting_team_name=row.batting_team_name,
            bowling_team_id=row.bowling_team_id,
            bowling_team_name=row.bowling_team_name,
            persisted_runs=row.persisted_runs,
            persisted_wickets=row.persisted_wickets,
            persisted_balls=row.persisted_balls,
        )
        for row in rows
    )



_VALID_SCOPED_MATCH_ROLES = frozenset({"batting", "bowling", "fielding"})


def _build_innings_only_clauses(scope: AnalyticsScope) -> tuple[ColumnElement[bool], ...]:
    clauses: list[ColumnElement[bool]] = []
    if scope.innings_id is not None:
        clauses.append(Innings.id == scope.innings_id)
    if scope.batting_team_id is not None:
        clauses.append(Innings.batting_team_id == scope.batting_team_id)
    if scope.bowling_team_id is not None:
        clauses.append(Innings.bowling_team_id == scope.bowling_team_id)
    if scope.innings_number is not None:
        clauses.append(Innings.innings_number == scope.innings_number)
    if scope.super_over_filter == SuperOverFilter.EXCLUDE:
        clauses.append(Innings.is_super_over.is_(False))
    elif scope.super_over_filter == SuperOverFilter.ONLY:
        clauses.append(Innings.is_super_over.is_(True))
    return tuple(clauses)


def _build_role_qualifying_match_branches(
    scope: AnalyticsScope,
    *,
    player_role: str | None,
    match_filters: tuple[ColumnElement[bool], ...],
    innings_filters: tuple[ColumnElement[bool], ...],
    over_filters: tuple[ColumnElement[bool], ...],
) -> tuple:
    """
    Build independent decorrelatable SELECT branches returning qualifying
    ``Innings.match_id`` values so PostgreSQL avoids correlated ``OR(EXISTS, ...)``
    SubPlan loops while preserving match/innings/over predicate pushdown.
    """

    pid = scope.player_id

    def _scope_branch(stmt):
        if match_filters:
            stmt = (
                stmt.join(Match, Innings.match_id == Match.id)
                .join(Season, Match.season_id == Season.id)
                .where(*match_filters)
            )
        if innings_filters:
            stmt = stmt.where(*innings_filters)
        return stmt

    if player_role == "batting":
        delivery_branch = _scope_branch(
            select(Innings.match_id.label("match_id"))
            .join(Delivery, Delivery.innings_id == Innings.id)
            .where(*over_filters)
        )
        if pid is None:
            return (delivery_branch,)
        delivery_branch = delivery_branch.where(
            or_(Delivery.batter_id == pid, Delivery.non_striker_id == pid)
        )
        wicket_branch = _scope_branch(
            select(Innings.match_id.label("match_id"))
            .join(Delivery, Delivery.innings_id == Innings.id)
            .join(DeliveryWicket, DeliveryWicket.delivery_id == Delivery.id)
            .where(DeliveryWicket.player_out_id == pid, *over_filters)
        )
        return (delivery_branch, wicket_branch)

    if player_role == "bowling":
        bowling_branch = _scope_branch(
            select(Innings.match_id.label("match_id"))
            .join(Delivery, Delivery.innings_id == Innings.id)
            .where(*over_filters)
        )
        if pid is not None:
            bowling_branch = bowling_branch.where(Delivery.bowler_id == pid)
        return (bowling_branch,)

    if player_role == "fielding":
        fielder_branch = (
            select(Innings.match_id.label("match_id"))
            .join(Delivery, Delivery.innings_id == Innings.id)
            .join(DeliveryWicket, DeliveryWicket.delivery_id == Delivery.id)
            .join(
                DeliveryFielder,
                DeliveryFielder.delivery_wicket_id == DeliveryWicket.id,
            )
            .where(
                DeliveryWicket.dismissal_kind != DismissalKind.CAUGHT_AND_BOWLED,
                *over_filters,
            )
        )
        if pid is not None:
            fielder_branch = fielder_branch.where(DeliveryFielder.fielder_id == pid)

        caught_and_bowled_branch = (
            select(Innings.match_id.label("match_id"))
            .join(Delivery, Delivery.innings_id == Innings.id)
            .join(DeliveryWicket, DeliveryWicket.delivery_id == Delivery.id)
            .where(
                DeliveryWicket.dismissal_kind == DismissalKind.CAUGHT_AND_BOWLED,
                *over_filters,
            )
        )
        if pid is not None:
            caught_and_bowled_branch = caught_and_bowled_branch.where(
                Delivery.bowler_id == pid
            )
        return (_scope_branch(fielder_branch), _scope_branch(caught_and_bowled_branch))

    # Unspecified role: any delivery (and, when player_id is provided, any wicket
    # or fielder participation).
    any_delivery_branch = _scope_branch(
        select(Innings.match_id.label("match_id"))
        .join(Delivery, Delivery.innings_id == Innings.id)
        .where(*over_filters)
    )
    if pid is None:
        return (any_delivery_branch,)

    any_delivery_branch = any_delivery_branch.where(
        or_(
            Delivery.batter_id == pid,
            Delivery.bowler_id == pid,
            Delivery.non_striker_id == pid,
        )
    )
    any_wicket_branch = _scope_branch(
        select(Innings.match_id.label("match_id"))
        .join(Delivery, Delivery.innings_id == Innings.id)
        .join(DeliveryWicket, DeliveryWicket.delivery_id == Delivery.id)
        .where(DeliveryWicket.player_out_id == pid, *over_filters)
    )
    any_fielder_branch = _scope_branch(
        select(Innings.match_id.label("match_id"))
        .join(Delivery, Delivery.innings_id == Innings.id)
        .join(DeliveryWicket, DeliveryWicket.delivery_id == Delivery.id)
        .join(
            DeliveryFielder,
            DeliveryFielder.delivery_wicket_id == DeliveryWicket.id,
        )
        .where(DeliveryFielder.fielder_id == pid, *over_filters)
    )
    return (any_delivery_branch, any_wicket_branch, any_fielder_branch)


def fetch_scoped_matches(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
    *,
    player_role: str | None = None,
) -> tuple[MatchScopeRow, ...]:
    """
    Retrieve read-only match metadata filtered by ALL active ``AnalyticsScope``
    predicates (including ``innings_*``, ``super_over_filter``, ``player_id``,
    and ``over_start`` / ``over_end``) without altering ``fetch_match_scope`` or
    ``fetch_innings_scope`` contracts.
    """

    if player_role is not None and player_role not in _VALID_SCOPED_MATCH_ROLES:
        raise ValueError(
            "player_role must be one of None, 'batting', 'bowling', or 'fielding'."
        )

    team1_alias = aliased(Team)
    team2_alias = aliased(Team)

    stmt = (
        select(
            Match.id.label("match_id"),
            Match.source_id.label("source_id"),
            League.id.label("league_id"),
            League.name.label("league_name"),
            Season.id.label("season_id"),
            Season.year.label("season_year"),
            Venue.id.label("venue_id"),
            Venue.name.label("venue_name"),
            Match.team1_id.label("team1_id"),
            team1_alias.full_name.label("team1_name"),
            Match.team2_id.label("team2_id"),
            team2_alias.full_name.label("team2_name"),
            Match.match_date.label("match_date"),
            Match.match_number.label("match_number"),
            Match.toss_winner_id.label("toss_winner_id"),
            Match.toss_decision.label("toss_decision"),
            Match.winner_id.label("winner_id"),
            Match.result_type.label("result_type"),
            Match.result_margin.label("result_margin"),
            Match.outcome_method.label("outcome_method"),
            Match.player_of_match_id.label("player_of_match_id"),
        )
        .join(Season, Match.season_id == Season.id)
        .join(League, Season.league_id == League.id)
        .join(Venue, Match.venue_id == Venue.id)
        .join(team1_alias, Match.team1_id == team1_alias.id)
        .join(team2_alias, Match.team2_id == team2_alias.id)
        .order_by(Match.match_date.asc(), Match.id.asc())
    )

    match_filters = build_match_filters(scope)
    if match_filters:
        stmt = stmt.where(*match_filters)

    innings_only_clauses = _build_innings_only_clauses(scope)
    over_filters = build_delivery_over_filters(scope)
    needs_delivery_or_role_exists = (
        player_role is not None
        or scope.player_id is not None
        or bool(over_filters)
    )

    if needs_delivery_or_role_exists:
        branches = _build_role_qualifying_match_branches(
            scope,
            player_role=player_role,
            match_filters=match_filters,
            innings_filters=innings_only_clauses,
            over_filters=over_filters,
        )
        if len(branches) == 1:
            stmt = stmt.where(Match.id.in_(branches[0]))
        else:
            qualifying_matches = union_all(*branches).alias("qualifying_matches")
            stmt = stmt.where(Match.id.in_(select(qualifying_matches.c.match_id)))
    elif (
        scope.innings_id is not None
        or scope.batting_team_id is not None
        or scope.bowling_team_id is not None
        or scope.innings_number is not None
        or scope.super_over_filter != SuperOverFilter.EXCLUDE
    ):
        stmt = stmt.where(
            exists(
                select(Innings.id).where(
                    Innings.match_id == Match.id, *innings_only_clauses
                )
            )
        )

    rows = session.execute(stmt).all()
    return tuple(
        MatchScopeRow(
            match_id=row.match_id,
            source_id=row.source_id,
            league_id=row.league_id,
            league_name=row.league_name,
            season_id=row.season_id,
            season_year=row.season_year,
            venue_id=row.venue_id,
            venue_name=row.venue_name,
            team1_id=row.team1_id,
            team1_name=row.team1_name,
            team2_id=row.team2_id,
            team2_name=row.team2_name,
            match_date=row.match_date,
            match_number=row.match_number,
            toss_winner_id=row.toss_winner_id,
            toss_decision=row.toss_decision,
            winner_id=row.winner_id,
            result_type=row.result_type,
            result_margin=row.result_margin,
            outcome_method=row.outcome_method,
            player_of_match_id=row.player_of_match_id,
        )
        for row in rows
    )
