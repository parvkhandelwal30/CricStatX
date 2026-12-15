from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Literal, overload

from sqlalchemy import case, distinct, exists, func, or_, select, true, union
from sqlalchemy.orm import Session

from app.analytics.queries.scope import (
    AnalyticsScope,
    SuperOverFilter,
    _require_non_negative_int,
    _require_positive_int,
    build_delivery_over_filters,
    scoped_innings_ids_cte,
    validate_unsupported_scope_fields,
)
from app.database.enums import DismissalKind
from app.database.models.delivery import Delivery
from app.database.models.delivery_fielder import DeliveryFielder
from app.database.models.delivery_wicket import DeliveryWicket
from app.database.models.innings import Innings
from app.database.models.match import Match
from app.database.models.player import Player
from app.database.models.season import Season


@dataclass(slots=True, frozen=True)
class InningsAggregateRow:
    """
    Grain-safe innings reconciliation summary combining isolated delivery-grain,
    wicket-grain, and fielder-grain aggregates without join multiplication.
    """

    innings_id: int
    match_id: int
    match_source_id: str
    season_year: int
    innings_number: int
    is_super_over: bool
    batting_team_id: int
    bowling_team_id: int
    persisted_runs: int
    persisted_wickets: int
    persisted_balls: int
    deliveries_count: int
    legal_balls: int
    batter_runs: int
    wide_runs: int
    noball_runs: int
    bye_runs: int
    legbye_runs: int
    penalty_runs: int
    delivery_total_runs: int
    component_total_runs: int
    component_mismatch_deliveries_count: int
    total_wicket_rows: int
    actual_team_wickets: int
    retired_hurt_events: int
    bowler_wickets: int
    multi_wicket_deliveries_count: int
    fielder_participation_rows: int
    caught_wicket_rows: int
    caught_with_fielder_rows: int
    caught_without_fielder_rows: int
    has_empty_delivery_stream: bool
    persisted_reconciliation_applicable: bool
    runs_match_persisted: bool | None
    balls_match_persisted: bool | None
    wickets_match_actual_team: bool | None
    wickets_match_total_rows: bool | None
    persisted_wickets_reflects_retired_hurt: bool | None


@dataclass(slots=True, frozen=True)
class BattingAggregateRow:
    """
    Player batting aggregate grouped strictly by canonical ``(players.id, is_super_over)``.

    Uses ADR-013 definitions: ``balls_faced`` counts deliveries with ``wide_runs = 0``
    (including no-balls) and boundary counts remain withheld until ``non_boundary``
    is ingested.
    """

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    innings_batted_observed: int
    innings_as_striker: int
    runs: int
    balls_faced: int
    dots_faced: int
    ordinary_dismissals: int
    retired_outs: int
    retired_hurt_events: int
    dismissed_innings_observed: int
    retired_hurt_not_outs_observed: int
    ordinary_not_outs_observed: int


@dataclass(slots=True, frozen=True)
class BowlingAggregateRow:
    """
    Player bowling aggregate grouped strictly by canonical ``(players.id, is_super_over)``.

    Uses ADR-013 definitions: ``runs_conceded`` sums ``batter_runs + wide_runs + noball_runs``
    (excluding byes, leg-byes, and penalty runs) and maidens apply only to complete
    regulation overs.
    """

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    innings_bowled: int
    deliveries_bowled: int
    legal_balls: int
    runs_conceded: int
    bowler_wickets: int
    maidens: int
    wides: int
    wide_runs: int
    noballs: int
    noball_runs: int
    wicket_events_on_deliveries: int


@dataclass(slots=True, frozen=True)
class FieldingAggregateRow:
    """
    Player fielding aggregate grouped strictly by canonical ``(players.id, is_super_over)``
    using ``DISTINCT delivery_wicket.id`` across ``DeliveryFielder`` and
    ``caught and bowled`` bowler attributions.

    Note: ``run_outs`` and ``total_fielding_dismissals`` reflect fielder
    dismissal *participation* counts (shared across assisting fielders on a
    multi-fielder run-out), not exclusive direct-hit dismissal credit.
    """

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    catches: int
    caught_and_bowled: int
    run_outs: int
    stumpings: int
    total_fielding_dismissals: int


@dataclass(slots=True, frozen=True)
class BattingAggregatePage:
    """Paginated batting aggregate slice with exact SQL ``total_count``."""

    rows: tuple[BattingAggregateRow, ...]
    total_count: int
    limit: int | None
    offset: int


@dataclass(slots=True, frozen=True)
class BowlingAggregatePage:
    """Paginated bowling aggregate slice with exact SQL ``total_count``."""

    rows: tuple[BowlingAggregateRow, ...]
    total_count: int
    limit: int | None
    offset: int


@dataclass(slots=True, frozen=True)
class FieldingAggregatePage:
    """Paginated fielding aggregate slice with exact SQL ``total_count``."""

    rows: tuple[FieldingAggregateRow, ...]
    total_count: int
    limit: int | None
    offset: int


@dataclass(slots=True, frozen=True)
class FieldingScopeQualityTotals:
    """
    Pagination-independent fielding dismissal and missing caught-fielder
    evidence totals aggregated across an entire ``AnalyticsScope``.
    """

    regulation_fielding_dismissals: int
    super_over_fielding_dismissals: int
    missing_caught_fielder_regulation: int
    missing_caught_fielder_super_over: int

    @property
    def total_fielding_dismissals(self) -> int:
        return (
            self.regulation_fielding_dismissals
            + self.super_over_fielding_dismissals
        )

    @property
    def total_missing_caught_fielder_rows(self) -> int:
        return (
            self.missing_caught_fielder_regulation
            + self.missing_caught_fielder_super_over
        )


@overload
def normalize_aggregate_int(
    value: object,
    name: str,
    *,
    allow_none: Literal[False] = False,
    non_negative: bool = True,
) -> int: ...


@overload
def normalize_aggregate_int(
    value: object,
    name: str,
    *,
    allow_none: Literal[True],
    non_negative: bool = True,
) -> int | None: ...


def normalize_aggregate_int(
    value: object,
    name: str,
    *,
    allow_none: bool = False,
    non_negative: bool = True,
) -> int | None:
    """
    Validate and normalize a database numeric aggregate value to Python ``int``.

    Accepts exact Python integers (excluding ``bool``) and finite, mathematically
    integral ``decimal.Decimal`` values. Explicitly rejects booleans, floats,
    strings, non-finite Decimals (NaN/Infinity), fractional Decimals, and negative
    counts when ``non_negative=True``.
    """

    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{name} must be an integer, got None.")

    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer, not bool.")

    if isinstance(value, int):
        normalized = value if type(value) is int else int(value)
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(
                f"{name} must be a finite integer Decimal, got {value!r}."
            )
        if value != value.to_integral_value():
            raise ValueError(
                f"{name} must be an integral Decimal, got {value!r}."
            )
        normalized = int(value)
    else:
        raise ValueError(
            f"{name} must be an int or integral Decimal, got {type(value).__name__}."
        )

    if non_negative and normalized < 0:
        raise ValueError(f"{name} must be non-negative, got {normalized}.")

    return normalized


_TOTAL_COUNT_LABEL = "_analytics_total_count"


def _validate_pagination(limit: int | None, offset: int) -> None:
    if limit is not None:
        _require_positive_int(limit, "limit")
    _require_non_negative_int(offset, "offset")


def _execute_paged_aggregate(
    session: Session,
    stmt,
    row_mapper,
    *,
    limit: int | None,
    offset: int,
):
    """
    Execute an ordered aggregate query with SQL-level pagination.

    When pagination is active (``limit is not None or offset > 0``), total row
    count is retrieved in the same query using ``COUNT(*) OVER()`` so non-empty
    pages and empty ``offset == 0`` pages require only one SQL round-trip. A
    fallback ``COUNT(*)`` query runs only when ``offset > 0`` returns zero rows
    (past-the-end pages or non-zero offset over an empty result set).
    """
    _validate_pagination(limit, offset)

    if limit is None and offset == 0:
        raw_rows = session.execute(stmt).all()
        mapped_rows = tuple(row_mapper(row) for row in raw_rows)
        return mapped_rows, len(mapped_rows)

    page_stmt = stmt.add_columns(func.count().over().label(_TOTAL_COUNT_LABEL))
    if limit is not None:
        page_stmt = page_stmt.limit(limit)
    if offset > 0:
        page_stmt = page_stmt.offset(offset)

    raw_rows = session.execute(page_stmt).all()
    if raw_rows:
        mapped_rows = tuple(row_mapper(row) for row in raw_rows)
        total_count = normalize_aggregate_int(
            getattr(raw_rows[0], _TOTAL_COUNT_LABEL),
            "total_count",
        )
        return mapped_rows, total_count

    if offset == 0:
        return (), 0

    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    raw_total = normalize_aggregate_int(
        session.scalar(count_stmt),
        "total_count",
        allow_none=True,
    )
    return (), 0 if raw_total is None else raw_total


def fetch_innings_aggregates(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
) -> tuple[InningsAggregateRow, ...]:
    """
    Retrieve 1:1 innings aggregates with independent CTEs for delivery,
    wicket, and fielder grains so multi-wicket or multi-fielder records never
    multiply delivery totals.
    """

    validate_unsupported_scope_fields(
        scope,
        query_name="fetch_innings_aggregates",
        unsupported_fields=("player_id",),
    )

    innings_scope = scoped_innings_ids_cte(scope)
    over_filters = build_delivery_over_filters(scope)

    delivery_stmt = (
        select(
            Delivery.innings_id.label("innings_id"),
            func.count(Delivery.id).label("deliveries_count"),
            func.coalesce(
                func.sum(case((Delivery.is_legal_delivery.is_(True), 1), else_=0)),
                0,
            ).label("legal_balls"),
            func.coalesce(func.sum(Delivery.batter_runs), 0).label("batter_runs"),
            func.coalesce(func.sum(Delivery.wide_runs), 0).label("wide_runs"),
            func.coalesce(func.sum(Delivery.noball_runs), 0).label("noball_runs"),
            func.coalesce(func.sum(Delivery.bye_runs), 0).label("bye_runs"),
            func.coalesce(func.sum(Delivery.legbye_runs), 0).label("legbye_runs"),
            func.coalesce(func.sum(Delivery.penalty_runs), 0).label("penalty_runs"),
            func.coalesce(func.sum(Delivery.total_runs), 0).label(
                "delivery_total_runs"
            ),
            func.coalesce(
                func.sum(
                    Delivery.batter_runs
                    + Delivery.wide_runs
                    + Delivery.noball_runs
                    + Delivery.bye_runs
                    + Delivery.legbye_runs
                    + Delivery.penalty_runs
                ),
                0,
            ).label("component_total_runs"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            Delivery.total_runs
                            != (
                                Delivery.batter_runs
                                + Delivery.wide_runs
                                + Delivery.noball_runs
                                + Delivery.bye_runs
                                + Delivery.legbye_runs
                                + Delivery.penalty_runs
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("component_mismatch_deliveries_count"),
        )
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
    )
    if over_filters:
        delivery_stmt = delivery_stmt.where(*over_filters)
    delivery_agg = delivery_stmt.group_by(Delivery.innings_id).cte("delivery_agg")

    wicket_per_delivery_stmt = (
        select(
            Delivery.innings_id.label("innings_id"),
            DeliveryWicket.delivery_id.label("delivery_id"),
            func.count(DeliveryWicket.id).label("wicket_rows"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            DeliveryWicket.dismissal_kind
                            != DismissalKind.RETIRED_HURT,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("actual_wickets"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            DeliveryWicket.dismissal_kind
                            == DismissalKind.RETIRED_HURT,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("retired_hurt_events"),
            func.coalesce(
                func.sum(
                    case((DeliveryWicket.is_bowler_wicket.is_(True), 1), else_=0)
                ),
                0,
            ).label("bowler_wickets"),
            case((func.count(DeliveryWicket.id) > 1, 1), else_=0).label(
                "is_multi_wicket"
            ),
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
    )
    if over_filters:
        wicket_per_delivery_stmt = wicket_per_delivery_stmt.where(*over_filters)
    wicket_per_delivery = wicket_per_delivery_stmt.group_by(
        Delivery.innings_id, DeliveryWicket.delivery_id
    ).cte("wicket_per_delivery")

    wicket_agg = (
        select(
            wicket_per_delivery.c.innings_id.label("innings_id"),
            func.coalesce(func.sum(wicket_per_delivery.c.wicket_rows), 0).label(
                "total_wicket_rows"
            ),
            func.coalesce(func.sum(wicket_per_delivery.c.actual_wickets), 0).label(
                "actual_team_wickets"
            ),
            func.coalesce(
                func.sum(wicket_per_delivery.c.retired_hurt_events), 0
            ).label("retired_hurt_events"),
            func.coalesce(func.sum(wicket_per_delivery.c.bowler_wickets), 0).label(
                "bowler_wickets"
            ),
            func.coalesce(
                func.sum(wicket_per_delivery.c.is_multi_wicket), 0
            ).label("multi_wicket_deliveries_count"),
        )
        .group_by(wicket_per_delivery.c.innings_id)
        .cte("wicket_agg")
    )

    fielder_counts_stmt = (
        select(
            DeliveryFielder.delivery_wicket_id.label("delivery_wicket_id"),
            func.count(DeliveryFielder.id).label("fielder_count"),
        )
        .join(
            DeliveryWicket,
            DeliveryFielder.delivery_wicket_id == DeliveryWicket.id,
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
    )
    if over_filters:
        fielder_counts_stmt = fielder_counts_stmt.where(*over_filters)
    fielder_counts_per_wicket = fielder_counts_stmt.group_by(
        DeliveryFielder.delivery_wicket_id
    ).cte("fielder_counts_per_wicket")

    fielder_innings_stmt = (
        select(
            Delivery.innings_id.label("innings_id"),
            func.coalesce(
                func.sum(func.coalesce(fielder_counts_per_wicket.c.fielder_count, 0)),
                0,
            ).label("fielder_participation_rows"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            DeliveryWicket.dismissal_kind == DismissalKind.CAUGHT,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("caught_wicket_rows"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (DeliveryWicket.dismissal_kind == DismissalKind.CAUGHT)
                            & (
                                func.coalesce(
                                    fielder_counts_per_wicket.c.fielder_count, 0
                                )
                                > 0
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("caught_with_fielder_rows"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (DeliveryWicket.dismissal_kind == DismissalKind.CAUGHT)
                            & (
                                func.coalesce(
                                    fielder_counts_per_wicket.c.fielder_count, 0
                                )
                                == 0
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("caught_without_fielder_rows"),
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        .outerjoin(
            fielder_counts_per_wicket,
            DeliveryWicket.id == fielder_counts_per_wicket.c.delivery_wicket_id,
        )
    )
    if over_filters:
        fielder_innings_stmt = fielder_innings_stmt.where(*over_filters)
    fielder_agg = fielder_innings_stmt.group_by(Delivery.innings_id).cte(
        "fielder_agg"
    )

    stmt = (
        select(
            Innings.id.label("innings_id"),
            Match.id.label("match_id"),
            Match.source_id.label("match_source_id"),
            Season.year.label("season_year"),
            Innings.innings_number.label("innings_number"),
            Innings.is_super_over.label("is_super_over"),
            Innings.batting_team_id.label("batting_team_id"),
            Innings.bowling_team_id.label("bowling_team_id"),
            Innings.runs.label("persisted_runs"),
            Innings.wickets.label("persisted_wickets"),
            Innings.balls.label("persisted_balls"),
            func.coalesce(delivery_agg.c.deliveries_count, 0).label(
                "deliveries_count"
            ),
            func.coalesce(delivery_agg.c.legal_balls, 0).label("legal_balls"),
            func.coalesce(delivery_agg.c.batter_runs, 0).label("batter_runs"),
            func.coalesce(delivery_agg.c.wide_runs, 0).label("wide_runs"),
            func.coalesce(delivery_agg.c.noball_runs, 0).label("noball_runs"),
            func.coalesce(delivery_agg.c.bye_runs, 0).label("bye_runs"),
            func.coalesce(delivery_agg.c.legbye_runs, 0).label("legbye_runs"),
            func.coalesce(delivery_agg.c.penalty_runs, 0).label("penalty_runs"),
            func.coalesce(delivery_agg.c.delivery_total_runs, 0).label(
                "delivery_total_runs"
            ),
            func.coalesce(delivery_agg.c.component_total_runs, 0).label(
                "component_total_runs"
            ),
            func.coalesce(
                delivery_agg.c.component_mismatch_deliveries_count, 0
            ).label("component_mismatch_deliveries_count"),
            func.coalesce(wicket_agg.c.total_wicket_rows, 0).label(
                "total_wicket_rows"
            ),
            func.coalesce(wicket_agg.c.actual_team_wickets, 0).label(
                "actual_team_wickets"
            ),
            func.coalesce(wicket_agg.c.retired_hurt_events, 0).label(
                "retired_hurt_events"
            ),
            func.coalesce(wicket_agg.c.bowler_wickets, 0).label("bowler_wickets"),
            func.coalesce(wicket_agg.c.multi_wicket_deliveries_count, 0).label(
                "multi_wicket_deliveries_count"
            ),
            func.coalesce(fielder_agg.c.fielder_participation_rows, 0).label(
                "fielder_participation_rows"
            ),
            func.coalesce(fielder_agg.c.caught_wicket_rows, 0).label(
                "caught_wicket_rows"
            ),
            func.coalesce(fielder_agg.c.caught_with_fielder_rows, 0).label(
                "caught_with_fielder_rows"
            ),
            func.coalesce(fielder_agg.c.caught_without_fielder_rows, 0).label(
                "caught_without_fielder_rows"
            ),
        )
        .join(innings_scope, Innings.id == innings_scope.c.innings_id)
        .join(Match, Innings.match_id == Match.id)
        .join(Season, Match.season_id == Season.id)
        .outerjoin(delivery_agg, Innings.id == delivery_agg.c.innings_id)
        .outerjoin(wicket_agg, Innings.id == wicket_agg.c.innings_id)
        .outerjoin(fielder_agg, Innings.id == fielder_agg.c.innings_id)
        .order_by(
            Match.match_date.asc(),
            Match.id.asc(),
            Innings.innings_number.asc(),
        )
    )

    reconciliation_applicable = (
        scope.over_start is None and scope.over_end is None
    )

    rows = session.execute(stmt).all()
    return tuple(
        _map_innings_aggregate_row(
            row, reconciliation_applicable=reconciliation_applicable
        )
        for row in rows
    )


def _map_innings_aggregate_row(
    row,
    *,
    reconciliation_applicable: bool,
) -> InningsAggregateRow:
    innings_id = normalize_aggregate_int(row.innings_id, "innings_id")
    match_id = normalize_aggregate_int(row.match_id, "match_id")
    season_year = normalize_aggregate_int(row.season_year, "season_year")
    innings_number = normalize_aggregate_int(row.innings_number, "innings_number")
    batting_team_id = normalize_aggregate_int(row.batting_team_id, "batting_team_id")
    bowling_team_id = normalize_aggregate_int(row.bowling_team_id, "bowling_team_id")
    persisted_runs = normalize_aggregate_int(row.persisted_runs, "persisted_runs")
    persisted_wickets = normalize_aggregate_int(
        row.persisted_wickets, "persisted_wickets"
    )
    persisted_balls = normalize_aggregate_int(row.persisted_balls, "persisted_balls")
    deliveries_count = normalize_aggregate_int(row.deliveries_count, "deliveries_count")
    legal_balls = normalize_aggregate_int(row.legal_balls, "legal_balls")
    batter_runs = normalize_aggregate_int(row.batter_runs, "batter_runs")
    wide_runs = normalize_aggregate_int(row.wide_runs, "wide_runs")
    noball_runs = normalize_aggregate_int(row.noball_runs, "noball_runs")
    bye_runs = normalize_aggregate_int(row.bye_runs, "bye_runs")
    legbye_runs = normalize_aggregate_int(row.legbye_runs, "legbye_runs")
    penalty_runs = normalize_aggregate_int(row.penalty_runs, "penalty_runs")
    delivery_total_runs = normalize_aggregate_int(
        row.delivery_total_runs, "delivery_total_runs"
    )
    component_total_runs = normalize_aggregate_int(
        row.component_total_runs, "component_total_runs"
    )
    component_mismatch_deliveries_count = normalize_aggregate_int(
        row.component_mismatch_deliveries_count,
        "component_mismatch_deliveries_count",
    )
    total_wicket_rows = normalize_aggregate_int(
        row.total_wicket_rows, "total_wicket_rows"
    )
    actual_team_wickets = normalize_aggregate_int(
        row.actual_team_wickets, "actual_team_wickets"
    )
    retired_hurt_events = normalize_aggregate_int(
        row.retired_hurt_events, "retired_hurt_events"
    )
    bowler_wickets = normalize_aggregate_int(row.bowler_wickets, "bowler_wickets")
    multi_wicket_deliveries_count = normalize_aggregate_int(
        row.multi_wicket_deliveries_count, "multi_wicket_deliveries_count"
    )
    fielder_participation_rows = normalize_aggregate_int(
        row.fielder_participation_rows, "fielder_participation_rows"
    )
    caught_wicket_rows = normalize_aggregate_int(
        row.caught_wicket_rows, "caught_wicket_rows"
    )
    caught_with_fielder_rows = normalize_aggregate_int(
        row.caught_with_fielder_rows, "caught_with_fielder_rows"
    )
    caught_without_fielder_rows = normalize_aggregate_int(
        row.caught_without_fielder_rows, "caught_without_fielder_rows"
    )

    has_empty_stream = deliveries_count == 0
    if not reconciliation_applicable:
        runs_match: bool | None = None
        balls_match: bool | None = None
        wickets_match_actual: bool | None = None
        wickets_match_rows: bool | None = None
        persisted_reflects_rh: bool | None = None
    else:
        runs_match = (
            delivery_total_runs == persisted_runs
            and component_total_runs == persisted_runs
            and component_mismatch_deliveries_count == 0
        )
        balls_match = legal_balls == persisted_balls
        wickets_match_actual = actual_team_wickets == persisted_wickets
        wickets_match_rows = total_wicket_rows == persisted_wickets
        persisted_reflects_rh = (
            retired_hurt_events > 0
            and persisted_wickets == actual_team_wickets + retired_hurt_events
        )

    return InningsAggregateRow(
        innings_id=innings_id,
        match_id=match_id,
        match_source_id=row.match_source_id,
        season_year=season_year,
        innings_number=innings_number,
        is_super_over=bool(row.is_super_over),
        batting_team_id=batting_team_id,
        bowling_team_id=bowling_team_id,
        persisted_runs=persisted_runs,
        persisted_wickets=persisted_wickets,
        persisted_balls=persisted_balls,
        deliveries_count=deliveries_count,
        legal_balls=legal_balls,
        batter_runs=batter_runs,
        wide_runs=wide_runs,
        noball_runs=noball_runs,
        bye_runs=bye_runs,
        legbye_runs=legbye_runs,
        penalty_runs=penalty_runs,
        delivery_total_runs=delivery_total_runs,
        component_total_runs=component_total_runs,
        component_mismatch_deliveries_count=component_mismatch_deliveries_count,
        total_wicket_rows=total_wicket_rows,
        actual_team_wickets=actual_team_wickets,
        retired_hurt_events=retired_hurt_events,
        bowler_wickets=bowler_wickets,
        multi_wicket_deliveries_count=multi_wicket_deliveries_count,
        fielder_participation_rows=fielder_participation_rows,
        caught_wicket_rows=caught_wicket_rows,
        caught_with_fielder_rows=caught_with_fielder_rows,
        caught_without_fielder_rows=caught_without_fielder_rows,
        has_empty_delivery_stream=has_empty_stream,
        persisted_reconciliation_applicable=reconciliation_applicable,
        runs_match_persisted=runs_match,
        balls_match_persisted=balls_match,
        wickets_match_actual_team=wickets_match_actual,
        wickets_match_total_rows=wickets_match_rows,
        persisted_wickets_reflects_retired_hurt=persisted_reflects_rh,
    )


def _build_batting_aggregate_stmt(scope: AnalyticsScope):

    innings_scope = scoped_innings_ids_cte(scope)
    over_filters = build_delivery_over_filters(scope)

    # Collapse deliveries once at the (innings_id, is_super_over, batter_id,
    # non_striker_id) pair grain before deriving striker totals and distinct
    # crease-participation pairs, avoiding duplicate delivery scans and large
    # delivery-row UNION deduplication.
    pair_stmt = (
        select(
            Delivery.innings_id.label("innings_id"),
            innings_scope.c.is_super_over.label("is_super_over"),
            Delivery.batter_id.label("batter_id"),
            Delivery.non_striker_id.label("non_striker_id"),
            func.coalesce(func.sum(Delivery.batter_runs), 0).label("runs"),
            func.coalesce(
                func.sum(case((Delivery.wide_runs == 0, 1), else_=0)),
                0,
            ).label("balls_faced"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (Delivery.wide_runs == 0)
                            & (Delivery.batter_runs == 0),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("dots_faced"),
        )
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
    )
    if scope.player_id is not None:
        pair_stmt = pair_stmt.where(
            or_(
                Delivery.batter_id == scope.player_id,
                Delivery.non_striker_id == scope.player_id,
            )
        )
    if over_filters:
        pair_stmt = pair_stmt.where(*over_filters)
    base_pair_agg = pair_stmt.group_by(
        Delivery.innings_id,
        innings_scope.c.is_super_over,
        Delivery.batter_id,
        Delivery.non_striker_id,
    ).cte("base_pair_agg")

    batter_keys = select(
        base_pair_agg.c.innings_id.label("innings_id"),
        base_pair_agg.c.is_super_over.label("is_super_over"),
        base_pair_agg.c.batter_id.label("player_id"),
    )
    non_striker_keys = select(
        base_pair_agg.c.innings_id.label("innings_id"),
        base_pair_agg.c.is_super_over.label("is_super_over"),
        base_pair_agg.c.non_striker_id.label("player_id"),
    )
    if scope.player_id is not None:
        batter_keys = batter_keys.where(base_pair_agg.c.batter_id == scope.player_id)
        non_striker_keys = non_striker_keys.where(
            base_pair_agg.c.non_striker_id == scope.player_id
        )

    participation_pairs = union(batter_keys, non_striker_keys).cte(
        "participation_pairs"
    )

    dismissal_innings_stmt = (
        select(
            Delivery.innings_id.label("innings_id"),
            innings_scope.c.is_super_over.label("is_super_over"),
            DeliveryWicket.player_out_id.label("player_id"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            ~DeliveryWicket.dismissal_kind.in_(
                                (
                                    DismissalKind.RETIRED_HURT,
                                    DismissalKind.RETIRED_OUT,
                                )
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("ordinary_dismissals"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            DeliveryWicket.dismissal_kind
                            == DismissalKind.RETIRED_OUT,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("retired_outs"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            DeliveryWicket.dismissal_kind
                            == DismissalKind.RETIRED_HURT,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("retired_hurt_events"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            DeliveryWicket.dismissal_kind
                            != DismissalKind.RETIRED_HURT,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("actual_outs"),
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
    )
    if scope.player_id is not None:
        dismissal_innings_stmt = dismissal_innings_stmt.where(
            DeliveryWicket.player_out_id == scope.player_id
        )
    if over_filters:
        dismissal_innings_stmt = dismissal_innings_stmt.where(*over_filters)
    dismissal_by_innings = dismissal_innings_stmt.group_by(
        Delivery.innings_id,
        innings_scope.c.is_super_over,
        DeliveryWicket.player_out_id,
    ).cte("dismissal_by_innings")

    participation_agg = (
        select(
            participation_pairs.c.player_id.label("player_id"),
            participation_pairs.c.is_super_over.label("is_super_over"),
            func.count().label("innings_batted_observed"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            func.coalesce(dismissal_by_innings.c.actual_outs, 0)
                            > 0,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("dismissed_innings_observed"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (
                                func.coalesce(
                                    dismissal_by_innings.c.actual_outs, 0
                                )
                                == 0
                            )
                            & (
                                func.coalesce(
                                    dismissal_by_innings.c.retired_hurt_events,
                                    0,
                                )
                                > 0
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("retired_hurt_not_outs_observed"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (
                                func.coalesce(
                                    dismissal_by_innings.c.actual_outs, 0
                                )
                                == 0
                            )
                            & (
                                func.coalesce(
                                    dismissal_by_innings.c.retired_hurt_events,
                                    0,
                                )
                                == 0
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("ordinary_not_outs_observed"),
        )
        .outerjoin(
            dismissal_by_innings,
            (participation_pairs.c.innings_id == dismissal_by_innings.c.innings_id)
            & (
                participation_pairs.c.is_super_over
                == dismissal_by_innings.c.is_super_over
            )
            & (participation_pairs.c.player_id == dismissal_by_innings.c.player_id),
        )
        .group_by(
            participation_pairs.c.player_id,
            participation_pairs.c.is_super_over,
        )
        .cte("participation_agg")
    )

    dismissal_totals_agg = (
        select(
            dismissal_by_innings.c.player_id.label("player_id"),
            dismissal_by_innings.c.is_super_over.label("is_super_over"),
            func.coalesce(
                func.sum(dismissal_by_innings.c.ordinary_dismissals), 0
            ).label("ordinary_dismissals"),
            func.coalesce(
                func.sum(dismissal_by_innings.c.retired_outs), 0
            ).label("retired_outs"),
            func.coalesce(
                func.sum(dismissal_by_innings.c.retired_hurt_events), 0
            ).label("retired_hurt_events"),
        )
        .group_by(
            dismissal_by_innings.c.player_id,
            dismissal_by_innings.c.is_super_over,
        )
        .cte("dismissal_totals_agg")
    )

    striker_stmt = select(
        base_pair_agg.c.batter_id.label("player_id"),
        base_pair_agg.c.is_super_over.label("is_super_over"),
        func.count(distinct(base_pair_agg.c.innings_id)).label(
            "innings_as_striker"
        ),
        func.coalesce(func.sum(base_pair_agg.c.runs), 0).label("runs"),
        func.coalesce(func.sum(base_pair_agg.c.balls_faced), 0).label(
            "balls_faced"
        ),
        func.coalesce(func.sum(base_pair_agg.c.dots_faced), 0).label(
            "dots_faced"
        ),
    )
    if scope.player_id is not None:
        striker_stmt = striker_stmt.where(
            base_pair_agg.c.batter_id == scope.player_id
        )
    striker_agg = striker_stmt.group_by(
        base_pair_agg.c.batter_id, base_pair_agg.c.is_super_over
    ).cte("striker_agg")

    player_keys = union(
        select(
            participation_agg.c.player_id.label("player_id"),
            participation_agg.c.is_super_over.label("is_super_over"),
        ),
        select(
            dismissal_totals_agg.c.player_id.label("player_id"),
            dismissal_totals_agg.c.is_super_over.label("is_super_over"),
        ),
    ).cte("batting_player_keys")

    stmt = (
        select(
            Player.id.label("player_id"),
            Player.source_id.label("player_source_id"),
            Player.full_name.label("player_full_name"),
            player_keys.c.is_super_over.label("is_super_over"),
            func.coalesce(participation_agg.c.innings_batted_observed, 0).label(
                "innings_batted_observed"
            ),
            func.coalesce(striker_agg.c.innings_as_striker, 0).label(
                "innings_as_striker"
            ),
            func.coalesce(striker_agg.c.runs, 0).label("runs"),
            func.coalesce(striker_agg.c.balls_faced, 0).label("balls_faced"),
            func.coalesce(striker_agg.c.dots_faced, 0).label("dots_faced"),
            func.coalesce(dismissal_totals_agg.c.ordinary_dismissals, 0).label(
                "ordinary_dismissals"
            ),
            func.coalesce(dismissal_totals_agg.c.retired_outs, 0).label(
                "retired_outs"
            ),
            func.coalesce(dismissal_totals_agg.c.retired_hurt_events, 0).label(
                "retired_hurt_events"
            ),
            func.coalesce(
                participation_agg.c.dismissed_innings_observed, 0
            ).label("dismissed_innings_observed"),
            func.coalesce(
                participation_agg.c.retired_hurt_not_outs_observed, 0
            ).label("retired_hurt_not_outs_observed"),
            func.coalesce(
                participation_agg.c.ordinary_not_outs_observed, 0
            ).label("ordinary_not_outs_observed"),
        )
        .join(Player, player_keys.c.player_id == Player.id)
        .outerjoin(
            participation_agg,
            (player_keys.c.player_id == participation_agg.c.player_id)
            & (player_keys.c.is_super_over == participation_agg.c.is_super_over),
        )
        .outerjoin(
            striker_agg,
            (player_keys.c.player_id == striker_agg.c.player_id)
            & (player_keys.c.is_super_over == striker_agg.c.is_super_over),
        )
        .outerjoin(
            dismissal_totals_agg,
            (player_keys.c.player_id == dismissal_totals_agg.c.player_id)
            & (player_keys.c.is_super_over == dismissal_totals_agg.c.is_super_over),
        )
        .order_by(Player.id.asc(), player_keys.c.is_super_over.asc())
    )
    return stmt


def _map_batting_row(row) -> BattingAggregateRow:
    return BattingAggregateRow(
        player_id=normalize_aggregate_int(row.player_id, "player_id"),
        player_source_id=row.player_source_id,
        player_full_name=row.player_full_name,
        is_super_over=bool(row.is_super_over),
        innings_batted_observed=normalize_aggregate_int(
            row.innings_batted_observed, "innings_batted_observed"
        ),
        innings_as_striker=normalize_aggregate_int(
            row.innings_as_striker, "innings_as_striker"
        ),
        runs=normalize_aggregate_int(row.runs, "runs"),
        balls_faced=normalize_aggregate_int(row.balls_faced, "balls_faced"),
        dots_faced=normalize_aggregate_int(row.dots_faced, "dots_faced"),
        ordinary_dismissals=normalize_aggregate_int(
            row.ordinary_dismissals, "ordinary_dismissals"
        ),
        retired_outs=normalize_aggregate_int(row.retired_outs, "retired_outs"),
        retired_hurt_events=normalize_aggregate_int(
            row.retired_hurt_events, "retired_hurt_events"
        ),
        dismissed_innings_observed=normalize_aggregate_int(
            row.dismissed_innings_observed, "dismissed_innings_observed"
        ),
        retired_hurt_not_outs_observed=normalize_aggregate_int(
            row.retired_hurt_not_outs_observed, "retired_hurt_not_outs_observed"
        ),
        ordinary_not_outs_observed=normalize_aggregate_int(
            row.ordinary_not_outs_observed, "ordinary_not_outs_observed"
        ),
    )


def fetch_batting_aggregates_page(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
    *,
    limit: int | None = None,
    offset: int = 0,
) -> BattingAggregatePage:
    """
    Paginated SQL-level query over canonical batting aggregates ordered
    deterministically by ``(Player.id ASC, is_super_over ASC)``.
    """

    stmt = _build_batting_aggregate_stmt(scope)
    rows, total_count = _execute_paged_aggregate(
        session,
        stmt,
        _map_batting_row,
        limit=limit,
        offset=offset,
    )
    return BattingAggregatePage(
        rows=rows,
        total_count=total_count,
        limit=limit,
        offset=offset,
    )


def fetch_batting_aggregates(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
) -> tuple[BattingAggregateRow, ...]:
    """
    Aggregate batter statistics at isolated striker, crease-participation, and
    wicket grains keyed strictly by canonical ``(players.id, is_super_over)``.
    """

    return fetch_batting_aggregates_page(
        session, scope, limit=None, offset=0
    ).rows


def _build_bowling_aggregate_stmt(
    scope: AnalyticsScope,
    *,
    balls_per_over: int = 6,
):
    _require_positive_int(balls_per_over, "balls_per_over")

    innings_scope = scoped_innings_ids_cte(scope)
    over_filters = build_delivery_over_filters(scope)

    over_stmt = (
        select(
            Delivery.innings_id.label("innings_id"),
            innings_scope.c.is_super_over.label("is_super_over"),
            Delivery.over_number.label("over_number"),
            Delivery.bowler_id.label("player_id"),
            func.count(Delivery.id).label("deliveries_bowled"),
            func.coalesce(
                func.sum(case((Delivery.is_legal_delivery.is_(True), 1), else_=0)),
                0,
            ).label("legal_balls"),
            func.coalesce(
                func.sum(
                    Delivery.batter_runs
                    + Delivery.wide_runs
                    + Delivery.noball_runs
                ),
                0,
            ).label("runs_conceded"),
            func.coalesce(
                func.sum(case((Delivery.wide_runs > 0, 1), else_=0)),
                0,
            ).label("wides"),
            func.coalesce(func.sum(Delivery.wide_runs), 0).label("wide_runs"),
            func.coalesce(
                func.sum(case((Delivery.noball_runs > 0, 1), else_=0)),
                0,
            ).label("noballs"),
            func.coalesce(func.sum(Delivery.noball_runs), 0).label("noball_runs"),
        )
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
    )
    if scope.player_id is not None:
        over_stmt = over_stmt.where(Delivery.bowler_id == scope.player_id)
    if over_filters:
        over_stmt = over_stmt.where(*over_filters)
    over_agg = over_stmt.group_by(
        Delivery.innings_id,
        innings_scope.c.is_super_over,
        Delivery.over_number,
        Delivery.bowler_id,
    ).cte("bowling_over_agg")

    # Collapse per-(innings, over, bowler) to per-(innings, bowler, is_super_over)
    # so innings_bowled can use COUNT(*) without forcing a large DISTINCT sort.
    innings_agg = (
        select(
            over_agg.c.innings_id.label("innings_id"),
            over_agg.c.player_id.label("player_id"),
            over_agg.c.is_super_over.label("is_super_over"),
            func.coalesce(func.sum(over_agg.c.deliveries_bowled), 0).label(
                "deliveries_bowled"
            ),
            func.coalesce(func.sum(over_agg.c.legal_balls), 0).label("legal_balls"),
            func.coalesce(func.sum(over_agg.c.runs_conceded), 0).label(
                "runs_conceded"
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            over_agg.c.is_super_over.is_(False)
                            & (over_agg.c.legal_balls == balls_per_over)
                            & (over_agg.c.runs_conceded == 0),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("maidens"),
            func.coalesce(func.sum(over_agg.c.wides), 0).label("wides"),
            func.coalesce(func.sum(over_agg.c.wide_runs), 0).label("wide_runs"),
            func.coalesce(func.sum(over_agg.c.noballs), 0).label("noballs"),
            func.coalesce(func.sum(over_agg.c.noball_runs), 0).label("noball_runs"),
        )
        .group_by(
            over_agg.c.innings_id,
            over_agg.c.player_id,
            over_agg.c.is_super_over,
        )
        .cte("bowling_innings_agg")
    )

    delivery_agg = (
        select(
            innings_agg.c.player_id.label("player_id"),
            innings_agg.c.is_super_over.label("is_super_over"),
            func.count().label("innings_bowled"),
            func.coalesce(func.sum(innings_agg.c.deliveries_bowled), 0).label(
                "deliveries_bowled"
            ),
            func.coalesce(func.sum(innings_agg.c.legal_balls), 0).label(
                "legal_balls"
            ),
            func.coalesce(func.sum(innings_agg.c.runs_conceded), 0).label(
                "runs_conceded"
            ),
            func.coalesce(func.sum(innings_agg.c.maidens), 0).label("maidens"),
            func.coalesce(func.sum(innings_agg.c.wides), 0).label("wides"),
            func.coalesce(func.sum(innings_agg.c.wide_runs), 0).label("wide_runs"),
            func.coalesce(func.sum(innings_agg.c.noballs), 0).label("noballs"),
            func.coalesce(func.sum(innings_agg.c.noball_runs), 0).label(
                "noball_runs"
            ),
        )
        .group_by(innings_agg.c.player_id, innings_agg.c.is_super_over)
        .cte("bowling_delivery_agg")
    )

    wicket_stmt = (
        select(
            Delivery.bowler_id.label("player_id"),
            innings_scope.c.is_super_over.label("is_super_over"),
            func.coalesce(
                func.sum(
                    case((DeliveryWicket.is_bowler_wicket.is_(True), 1), else_=0)
                ),
                0,
            ).label("bowler_wickets"),
            func.count(DeliveryWicket.id).label("wicket_events_on_deliveries"),
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
    )
    if scope.player_id is not None:
        wicket_stmt = wicket_stmt.where(Delivery.bowler_id == scope.player_id)
    if over_filters:
        wicket_stmt = wicket_stmt.where(*over_filters)
    wicket_agg = wicket_stmt.group_by(
        Delivery.bowler_id, innings_scope.c.is_super_over
    ).cte("bowling_wicket_agg")

    stmt = (
        select(
            Player.id.label("player_id"),
            Player.source_id.label("player_source_id"),
            Player.full_name.label("player_full_name"),
            delivery_agg.c.is_super_over.label("is_super_over"),
            delivery_agg.c.innings_bowled.label("innings_bowled"),
            delivery_agg.c.deliveries_bowled.label("deliveries_bowled"),
            delivery_agg.c.legal_balls.label("legal_balls"),
            delivery_agg.c.runs_conceded.label("runs_conceded"),
            func.coalesce(wicket_agg.c.bowler_wickets, 0).label("bowler_wickets"),
            delivery_agg.c.maidens.label("maidens"),
            delivery_agg.c.wides.label("wides"),
            delivery_agg.c.wide_runs.label("wide_runs"),
            delivery_agg.c.noballs.label("noballs"),
            delivery_agg.c.noball_runs.label("noball_runs"),
            func.coalesce(wicket_agg.c.wicket_events_on_deliveries, 0).label(
                "wicket_events_on_deliveries"
            ),
        )
        .join(Player, delivery_agg.c.player_id == Player.id)
        .outerjoin(
            wicket_agg,
            (delivery_agg.c.player_id == wicket_agg.c.player_id)
            & (delivery_agg.c.is_super_over == wicket_agg.c.is_super_over),
        )
        .order_by(Player.id.asc(), delivery_agg.c.is_super_over.asc())
    )
    return stmt


def _map_bowling_row(row) -> BowlingAggregateRow:
    return BowlingAggregateRow(
        player_id=normalize_aggregate_int(row.player_id, "player_id"),
        player_source_id=row.player_source_id,
        player_full_name=row.player_full_name,
        is_super_over=bool(row.is_super_over),
        innings_bowled=normalize_aggregate_int(row.innings_bowled, "innings_bowled"),
        deliveries_bowled=normalize_aggregate_int(
            row.deliveries_bowled, "deliveries_bowled"
        ),
        legal_balls=normalize_aggregate_int(row.legal_balls, "legal_balls"),
        runs_conceded=normalize_aggregate_int(row.runs_conceded, "runs_conceded"),
        bowler_wickets=normalize_aggregate_int(row.bowler_wickets, "bowler_wickets"),
        maidens=normalize_aggregate_int(row.maidens, "maidens"),
        wides=normalize_aggregate_int(row.wides, "wides"),
        wide_runs=normalize_aggregate_int(row.wide_runs, "wide_runs"),
        noballs=normalize_aggregate_int(row.noballs, "noballs"),
        noball_runs=normalize_aggregate_int(row.noball_runs, "noball_runs"),
        wicket_events_on_deliveries=normalize_aggregate_int(
            row.wicket_events_on_deliveries, "wicket_events_on_deliveries"
        ),
    )


def fetch_bowling_aggregates_page(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
    *,
    balls_per_over: int = 6,
    limit: int | None = None,
    offset: int = 0,
) -> BowlingAggregatePage:
    """
    Paginated SQL-level query over canonical bowling aggregates ordered
    deterministically by ``(Player.id ASC, is_super_over ASC)``.
    """

    stmt = _build_bowling_aggregate_stmt(scope, balls_per_over=balls_per_over)
    rows, total_count = _execute_paged_aggregate(
        session,
        stmt,
        _map_bowling_row,
        limit=limit,
        offset=offset,
    )
    return BowlingAggregatePage(
        rows=rows,
        total_count=total_count,
        limit=limit,
        offset=offset,
    )


def fetch_bowling_aggregates(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
    *,
    balls_per_over: int = 6,
) -> tuple[BowlingAggregateRow, ...]:
    """
    Aggregate bowler statistics at isolated delivery, maiden-over, and
    wicket grains keyed strictly by canonical ``(players.id, is_super_over)``.
    """

    return fetch_bowling_aggregates_page(
        session,
        scope,
        balls_per_over=balls_per_over,
        limit=None,
        offset=0,
    ).rows


def _build_fielding_aggregate_stmt(scope: AnalyticsScope):

    innings_scope = scoped_innings_ids_cte(scope)
    over_filters = build_delivery_over_filters(scope)

    fielder_events = (
        select(
            DeliveryFielder.fielder_id.label("player_id"),
            DeliveryWicket.id.label("delivery_wicket_id"),
            DeliveryWicket.dismissal_kind.label("dismissal_kind"),
            innings_scope.c.is_super_over.label("is_super_over"),
        )
        .join(
            DeliveryWicket,
            DeliveryFielder.delivery_wicket_id == DeliveryWicket.id,
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        .where(
            DeliveryWicket.dismissal_kind != DismissalKind.CAUGHT_AND_BOWLED
        )
    )
    if scope.player_id is not None:
        fielder_events = fielder_events.where(
            DeliveryFielder.fielder_id == scope.player_id
        )
    if over_filters:
        fielder_events = fielder_events.where(*over_filters)

    c_and_b_events = (
        select(
            Delivery.bowler_id.label("player_id"),
            DeliveryWicket.id.label("delivery_wicket_id"),
            DeliveryWicket.dismissal_kind.label("dismissal_kind"),
            innings_scope.c.is_super_over.label("is_super_over"),
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        .where(
            DeliveryWicket.dismissal_kind == DismissalKind.CAUGHT_AND_BOWLED
        )
    )
    if scope.player_id is not None:
        c_and_b_events = c_and_b_events.where(
            Delivery.bowler_id == scope.player_id
        )
    if over_filters:
        c_and_b_events = c_and_b_events.where(*over_filters)

    combined = union(fielder_events, c_and_b_events).cte("fielding_events")

    stmt = (
        select(
            Player.id.label("player_id"),
            Player.source_id.label("player_source_id"),
            Player.full_name.label("player_full_name"),
            combined.c.is_super_over.label("is_super_over"),
            func.count(
                distinct(
                    case(
                        (
                            combined.c.dismissal_kind.in_(
                                (
                                    DismissalKind.CAUGHT,
                                    DismissalKind.CAUGHT_AND_BOWLED,
                                )
                            ),
                            combined.c.delivery_wicket_id,
                        ),
                        else_=None,
                    )
                )
            ).label("catches"),
            func.count(
                distinct(
                    case(
                        (
                            combined.c.dismissal_kind
                            == DismissalKind.CAUGHT_AND_BOWLED,
                            combined.c.delivery_wicket_id,
                        ),
                        else_=None,
                    )
                )
            ).label("caught_and_bowled"),
            func.count(
                distinct(
                    case(
                        (
                            combined.c.dismissal_kind == DismissalKind.RUN_OUT,
                            combined.c.delivery_wicket_id,
                        ),
                        else_=None,
                    )
                )
            ).label("run_outs"),
            func.count(
                distinct(
                    case(
                        (
                            combined.c.dismissal_kind == DismissalKind.STUMPED,
                            combined.c.delivery_wicket_id,
                        ),
                        else_=None,
                    )
                )
            ).label("stumpings"),
            func.count(distinct(combined.c.delivery_wicket_id)).label(
                "total_fielding_dismissals"
            ),
        )
        .join(Player, combined.c.player_id == Player.id)
        .group_by(
            Player.id,
            Player.source_id,
            Player.full_name,
            combined.c.is_super_over,
        )
        .order_by(Player.id.asc(), combined.c.is_super_over.asc())
    )
    return stmt


def _map_fielding_row(row) -> FieldingAggregateRow:
    return FieldingAggregateRow(
        player_id=normalize_aggregate_int(row.player_id, "player_id"),
        player_source_id=row.player_source_id,
        player_full_name=row.player_full_name,
        is_super_over=bool(row.is_super_over),
        catches=normalize_aggregate_int(row.catches, "catches"),
        caught_and_bowled=normalize_aggregate_int(
            row.caught_and_bowled, "caught_and_bowled"
        ),
        run_outs=normalize_aggregate_int(row.run_outs, "run_outs"),
        stumpings=normalize_aggregate_int(row.stumpings, "stumpings"),
        total_fielding_dismissals=normalize_aggregate_int(
            row.total_fielding_dismissals, "total_fielding_dismissals"
        ),
    )


def fetch_fielding_aggregates_page(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
    *,
    limit: int | None = None,
    offset: int = 0,
) -> FieldingAggregatePage:
    """
    Paginated SQL-level query over canonical fielding aggregates ordered
    deterministically by ``(Player.id ASC, is_super_over ASC)``.
    """

    stmt = _build_fielding_aggregate_stmt(scope)
    rows, total_count = _execute_paged_aggregate(
        session,
        stmt,
        _map_fielding_row,
        limit=limit,
        offset=offset,
    )
    return FieldingAggregatePage(
        rows=rows,
        total_count=total_count,
        limit=limit,
        offset=offset,
    )


def fetch_fielding_aggregates(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
) -> tuple[FieldingAggregateRow, ...]:
    """
    Aggregate fielder dismissals at ``DISTINCT delivery_wicket.id`` grain,
    combining observed ``DeliveryFielder`` rows with ``Delivery.bowler_id`` for
    ``caught and bowled`` without fabricating missing fielder records.
    """

    return fetch_fielding_aggregates_page(
        session, scope, limit=None, offset=0
    ).rows



_VALID_EXCLUSION_ROLES = frozenset({"innings", "batting", "bowling", "fielding"})


def fetch_super_over_exclusion_counts(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
    *,
    role: str,
    player_ids: Sequence[int] | None = None,
) -> tuple[int, dict[int, int]]:
    """
    Count eligible Super Over observations intentionally excluded when
    ``scope.super_over_filter == SuperOverFilter.EXCLUDE``.

    Returns ``(scope_total, per_player_counts)`` measured in the exact unit of
    each role's ``included_count`` (deliveries for ``innings`` and ``bowling``,
    ``balls_faced`` with ``wide_runs = 0`` for ``batting``, and distinct
    fielding dismissal wickets for ``fielding``).
    """

    if role not in _VALID_EXCLUSION_ROLES:
        raise ValueError(
            "role must be one of 'innings', 'batting', 'bowling', or 'fielding'."
        )

    filtered_player_ids: list[int] | None = None
    if player_ids is not None:
        filtered_player_ids = sorted(set(player_ids))
        for pid in filtered_player_ids:
            _require_positive_int(pid, "player_ids item")
        if not filtered_player_ids:
            return 0, {}

    if scope.super_over_filter != SuperOverFilter.EXCLUDE:
        return 0, {}

    so_scope = replace(scope, super_over_filter=SuperOverFilter.ONLY)
    innings_scope = scoped_innings_ids_cte(so_scope)
    over_filters = build_delivery_over_filters(so_scope)

    if role == "innings":
        validate_unsupported_scope_fields(
            scope,
            query_name="fetch_super_over_exclusion_counts(role='innings')",
            unsupported_fields=("player_id",),
        )
        stmt = select(func.count(Delivery.id)).join(
            innings_scope, Delivery.innings_id == innings_scope.c.innings_id
        )
        if over_filters:
            stmt = stmt.where(*over_filters)
        raw_total = normalize_aggregate_int(
            session.scalar(stmt),
            "innings_exclusion_total",
            allow_none=True,
        )
        total = 0 if raw_total is None else raw_total
        return total, {}

    if role == "batting":
        striker_events = (
            select(
                Delivery.batter_id.label("player_id"),
                Delivery.id.label("delivery_id"),
            )
            .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        )
        non_striker_events = (
            select(
                Delivery.non_striker_id.label("player_id"),
                Delivery.id.label("delivery_id"),
            )
            .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        )
        dismissal_events = (
            select(
                DeliveryWicket.player_out_id.label("player_id"),
                Delivery.id.label("delivery_id"),
            )
            .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
            .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        )
        if so_scope.player_id is not None:
            striker_events = striker_events.where(
                Delivery.batter_id == so_scope.player_id
            )
            non_striker_events = non_striker_events.where(
                Delivery.non_striker_id == so_scope.player_id
            )
            dismissal_events = dismissal_events.where(
                DeliveryWicket.player_out_id == so_scope.player_id
            )
        elif filtered_player_ids is not None:
            striker_events = striker_events.where(
                Delivery.batter_id.in_(filtered_player_ids)
            )
            non_striker_events = non_striker_events.where(
                Delivery.non_striker_id.in_(filtered_player_ids)
            )
            dismissal_events = dismissal_events.where(
                DeliveryWicket.player_out_id.in_(filtered_player_ids)
            )
        if over_filters:
            striker_events = striker_events.where(*over_filters)
            non_striker_events = non_striker_events.where(*over_filters)
            dismissal_events = dismissal_events.where(*over_filters)

        combined_bat = union(
            striker_events, non_striker_events, dismissal_events
        ).cte("so_batting_events")
        rows = session.execute(
            select(
                combined_bat.c.player_id.label("player_id"),
                func.count(distinct(combined_bat.c.delivery_id)).label("cnt"),
            ).group_by(combined_bat.c.player_id)
        ).all()
        counts = {
            normalize_aggregate_int(r.player_id, "player_id"): normalize_aggregate_int(
                r.cnt, "exclusion_count"
            )
            for r in rows
        }
        if len(counts) <= 1:
            return sum(counts.values()), counts
        raw_total_distinct = normalize_aggregate_int(
            session.scalar(select(func.count(distinct(combined_bat.c.delivery_id)))),
            "batting_exclusion_total",
            allow_none=True,
        )
        total_distinct = 0 if raw_total_distinct is None else raw_total_distinct
        return total_distinct, counts

    if role == "bowling":
        stmt = select(
            Delivery.bowler_id.label("player_id"),
            func.count(Delivery.id).label("cnt"),
        ).join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        if so_scope.player_id is not None:
            stmt = stmt.where(Delivery.bowler_id == so_scope.player_id)
        elif filtered_player_ids is not None:
            stmt = stmt.where(Delivery.bowler_id.in_(filtered_player_ids))
        if over_filters:
            stmt = stmt.where(*over_filters)
        stmt = stmt.group_by(Delivery.bowler_id)
        rows = session.execute(stmt).all()
        counts = {
            normalize_aggregate_int(r.player_id, "player_id"): normalize_aggregate_int(
                r.cnt, "exclusion_count"
            )
            for r in rows
        }
        return sum(counts.values()), counts

    # role == "fielding"
    fielder_events = (
        select(
            DeliveryFielder.fielder_id.label("player_id"),
            DeliveryWicket.id.label("delivery_wicket_id"),
        )
        .join(
            DeliveryWicket,
            DeliveryFielder.delivery_wicket_id == DeliveryWicket.id,
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        .where(DeliveryWicket.dismissal_kind != DismissalKind.CAUGHT_AND_BOWLED)
    )
    if so_scope.player_id is not None:
        fielder_events = fielder_events.where(
            DeliveryFielder.fielder_id == so_scope.player_id
        )
    elif filtered_player_ids is not None:
        fielder_events = fielder_events.where(
            DeliveryFielder.fielder_id.in_(filtered_player_ids)
        )
    if over_filters:
        fielder_events = fielder_events.where(*over_filters)

    c_and_b_events = (
        select(
            Delivery.bowler_id.label("player_id"),
            DeliveryWicket.id.label("delivery_wicket_id"),
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        .where(DeliveryWicket.dismissal_kind == DismissalKind.CAUGHT_AND_BOWLED)
    )
    if so_scope.player_id is not None:
        c_and_b_events = c_and_b_events.where(
            Delivery.bowler_id == so_scope.player_id
        )
    elif filtered_player_ids is not None:
        c_and_b_events = c_and_b_events.where(
            Delivery.bowler_id.in_(filtered_player_ids)
        )
    if over_filters:
        c_and_b_events = c_and_b_events.where(*over_filters)

    combined = union(fielder_events, c_and_b_events).cte("so_fielding_events")
    rows = session.execute(
        select(
            combined.c.player_id.label("player_id"),
            func.count(distinct(combined.c.delivery_wicket_id)).label("cnt"),
        ).group_by(combined.c.player_id)
    ).all()
    counts = {
        normalize_aggregate_int(r.player_id, "player_id"): normalize_aggregate_int(
            r.cnt, "exclusion_count"
        )
        for r in rows
    }
    return sum(counts.values()), counts



def fetch_fielding_scope_quality_totals(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
) -> FieldingScopeQualityTotals:
    """
    Compute full-scope fielding dismissal and missing caught-fielder totals
    across regulation and Super Over partitions in one bounded SQL query,
    independent of ``limit`` / ``offset`` pagination.
    """

    fielding_rows_subq = (
        _build_fielding_aggregate_stmt(scope).order_by(None).subquery("fld_scope_rows")
    )
    attr_totals_subq = (
        select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            fielding_rows_subq.c.is_super_over.is_(False),
                            fielding_rows_subq.c.total_fielding_dismissals,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("reg_attr"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            fielding_rows_subq.c.is_super_over.is_(True),
                            fielding_rows_subq.c.total_fielding_dismissals,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("so_attr"),
        )
        .subquery("fld_attr_totals")
    )

    innings_scope = scoped_innings_ids_cte(
        replace(scope, player_id=None)
    ).element.subquery("fld_missing_innings_scope")
    over_filters = build_delivery_over_filters(scope)
    has_fielder = exists(
        select(1).where(DeliveryFielder.delivery_wicket_id == DeliveryWicket.id)
    )

    missing_stmt = (
        select(
            func.coalesce(
                func.sum(
                    case((innings_scope.c.is_super_over.is_(False), 1), else_=0)
                ),
                0,
            ).label("reg_missing"),
            func.coalesce(
                func.sum(
                    case((innings_scope.c.is_super_over.is_(True), 1), else_=0)
                ),
                0,
            ).label("so_missing"),
        )
        .select_from(DeliveryWicket)
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .join(innings_scope, Delivery.innings_id == innings_scope.c.innings_id)
        .where(
            DeliveryWicket.dismissal_kind == DismissalKind.CAUGHT,
            ~has_fielder,
        )
    )
    if over_filters:
        missing_stmt = missing_stmt.where(*over_filters)
    missing_subq = missing_stmt.subquery("fld_missing_totals")

    combined_row = session.execute(
        select(
            attr_totals_subq.c.reg_attr,
            attr_totals_subq.c.so_attr,
            missing_subq.c.reg_missing,
            missing_subq.c.so_missing,
        ).select_from(attr_totals_subq.join(missing_subq, true()))
    ).one()

    return FieldingScopeQualityTotals(
        regulation_fielding_dismissals=normalize_aggregate_int(
            combined_row.reg_attr, "regulation_fielding_dismissals"
        ),
        super_over_fielding_dismissals=normalize_aggregate_int(
            combined_row.so_attr, "super_over_fielding_dismissals"
        ),
        missing_caught_fielder_regulation=normalize_aggregate_int(
            combined_row.reg_missing, "missing_caught_fielder_regulation"
        ),
        missing_caught_fielder_super_over=normalize_aggregate_int(
            combined_row.so_missing, "missing_caught_fielder_super_over"
        ),
    )
