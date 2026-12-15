"""Read-only player batting, bowling, and fielding analytics endpoints."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.analytics.queries.scope import AnalyticsScope, SuperOverFilter
from app.analytics.services.match_service import MatchAnalyticsService
from app.api.dependencies import get_analytics_service, get_db
from app.api.errors import ResourceNotFoundError
from app.api.v1.routers._params import PlayerIdPath
from app.database.models.player import Player
from app.schemas.analytics.v1.common import (
    ErrorResponse,
    OptionalNonNegativeIntParam,
    OptionalPositiveIntParam,
    OptionalSourceIdStrParam,
    STRICT_REQUEST_CONFIG,
)
from app.schemas.analytics.v1.requests import (
    AnalyticsFormatQuery,
    AnalyticsScopeQuery,
    PaginationQuery,
)
from app.schemas.analytics.v1.responses import (
    BattingAnalyticsReportResponse,
    BowlingAnalyticsReportResponse,
    FieldingAnalyticsReportResponse,
)

router = APIRouter(tags=["analytics"])

_ReportModelT = TypeVar("_ReportModelT", bound=BaseModel)

_COLLECTION_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {"model": ErrorResponse, "description": "Validation error"},
    503: {"model": ErrorResponse, "description": "Database unavailable"},
}

_PLAYER_RESOURCE_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Player not found"},
    422: {"model": ErrorResponse, "description": "Validation error"},
    503: {"model": ErrorResponse, "description": "Database unavailable"},
}


class AnalyticsCollectionQueryParams(
    AnalyticsFormatQuery,
    PaginationQuery,
    AnalyticsScopeQuery,
):
    """
    Composite query-parameter model combining P1.2 ``AnalyticsScopeQuery``,
    ``PaginationQuery``, and ``AnalyticsFormatQuery`` as flat OpenAPI query
    parameters while strictly rejecting unknown parameters.
    """


class PlayerScopedAnalyticsQueryParams(AnalyticsFormatQuery, PaginationQuery):
    """
    Query parameters for canonical ``/players/{player_id}/analytics/...`` routes.

    Excludes ``player_id`` from query params so the canonical path parameter
    cannot be silently overridden or duplicated in query parameters.
    """

    model_config = STRICT_REQUEST_CONFIG

    league_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by canonical competition/league database ID (1..2147483647).",
    )
    season_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by canonical season database ID (1..2147483647).",
    )
    season_year: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by season calendar year (e.g., 2020).",
    )
    match_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by canonical match database ID (1..2147483647).",
    )
    innings_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by canonical innings database ID (1..2147483647).",
    )
    match_source_id: OptionalSourceIdStrParam = Field(
        default=None,
        description="Filter by external source match identifier (1..64 non-blank characters).",
    )
    venue_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by canonical venue database ID (1..2147483647).",
    )
    match_team_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter to matches involving this team ID as either side.",
    )
    batting_team_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter to innings batted by this team ID.",
    )
    bowling_team_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter to innings bowled by this team ID.",
    )
    innings_number: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by 1-based match innings number.",
    )
    super_over_filter: SuperOverFilter = Field(
        default=SuperOverFilter.EXCLUDE,
        description=(
            "Super Over inclusion mode: `exclude` (default; standard regulation stats), "
            "`only` (Super Over innings only), or `include` (both kept separated by `is_super_over`)."
        ),
    )
    over_start: OptionalNonNegativeIntParam = Field(
        default=None,
        description="Inclusive 0-based starting over number (`>= 0`, `<= 2147483647`).",
    )
    over_end: OptionalNonNegativeIntParam = Field(
        default=None,
        description="Inclusive 0-based ending over number (`>= over_start`, `<= 2147483647`).",
    )

    @model_validator(mode="after")
    def _validate_over_window(self) -> PlayerScopedAnalyticsQueryParams:
        if (
            self.over_start is not None
            and self.over_end is not None
            and self.over_end < self.over_start
        ):
            raise ValueError("over_end must be >= over_start.")
        return self

    def to_analytics_scope(self, *, player_id: int) -> AnalyticsScope:
        return AnalyticsScope(
            league_id=self.league_id,
            season_id=self.season_id,
            season_year=self.season_year,
            match_id=self.match_id,
            innings_id=self.innings_id,
            match_source_id=self.match_source_id,
            venue_id=self.venue_id,
            match_team_id=self.match_team_id,
            batting_team_id=self.batting_team_id,
            bowling_team_id=self.bowling_team_id,
            player_id=player_id,
            innings_number=self.innings_number,
            super_over_filter=self.super_over_filter,
            over_start=self.over_start,
            over_end=self.over_end,
        )


def _ensure_player_exists(db: Session, player_id: int) -> None:
    """Verify canonical ``players.id`` existence before executing player report queries."""

    found_id = db.scalar(select(Player.id).where(Player.id == player_id).limit(1))
    if found_id is None:
        raise ResourceNotFoundError(f"Player with id {player_id} was not found.")


def _execute_collection_report(
    db: Session,
    query: AnalyticsCollectionQueryParams,
    service_call: Callable[..., object],
    response_cls: type[_ReportModelT],
) -> _ReportModelT:
    result = service_call(
        db,
        query.to_analytics_scope(),
        match_format=query.match_format,
        limit=query.limit,
        offset=query.offset,
    )
    return response_cls.model_validate(result)


def _execute_player_report(
    db: Session,
    player_id: int,
    query: PlayerScopedAnalyticsQueryParams,
    service_call: Callable[..., object],
    response_cls: type[_ReportModelT],
) -> _ReportModelT:
    _ensure_player_exists(db, player_id)
    result = service_call(
        db,
        query.to_analytics_scope(player_id=player_id),
        match_format=query.match_format,
        limit=query.limit,
        offset=query.offset,
    )
    return response_cls.model_validate(result)


@router.get(
    "/analytics/batting",
    response_model=BattingAnalyticsReportResponse,
    status_code=status.HTTP_200_OK,
    responses=_COLLECTION_ERROR_RESPONSES,
    summary="Get paginated player batting analytics report",
    description=(
        "Return SQL-paginated batting analytics grouped strictly by canonical `(players.id, is_super_over)` "
        "(pagination default `limit=50`, max `500`, `offset=0`). Defaults to `super_over_filter=exclude`; "
        "`include` and `only` are also supported. Unmatched scope filters return HTTP 200 with an empty report. "
        "Report `overall_quality` reflects the returned page (`exact`, `estimated`, or `withheld`); unknown "
        "competitions fail closed without fabricating unsupported metrics. API `v1` is independent of analytics versions."
    ),
)
def get_batting_analytics(
    query: Annotated[AnalyticsCollectionQueryParams, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> BattingAnalyticsReportResponse:
    """Return SQL-paginated batting analytics across the requested scope."""

    return _execute_collection_report(
        db, query, service.get_batting_stats, BattingAnalyticsReportResponse
    )


@router.get(
    "/players/{player_id}/analytics/batting",
    response_model=BattingAnalyticsReportResponse,
    status_code=status.HTTP_200_OK,
    responses=_PLAYER_RESOURCE_ERROR_RESPONSES,
    summary="Get batting analytics report for a canonical player ID",
    description=(
        "Return SQL-paginated batting analytics for canonical `players.id`. Returns HTTP 404 "
        "`RESOURCE_NOT_FOUND` if `players.id` does not exist, and HTTP 200 with an empty report if the "
        "player exists without matching batting statistics. Defaults to `super_over_filter=exclude` and "
        "`limit=50` (max `500`), `offset=0`. Quality (`exact`, `estimated`, `withheld`) is page-scoped."
    ),
)
def get_player_batting_analytics(
    player_id: PlayerIdPath,
    query: Annotated[PlayerScopedAnalyticsQueryParams, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> BattingAnalyticsReportResponse:
    """Return batting analytics scoped to canonical ``players.id`` (404 if unknown player)."""

    return _execute_player_report(
        db, player_id, query, service.get_batting_stats, BattingAnalyticsReportResponse
    )


@router.get(
    "/analytics/bowling",
    response_model=BowlingAnalyticsReportResponse,
    status_code=status.HTTP_200_OK,
    responses=_COLLECTION_ERROR_RESPONSES,
    summary="Get paginated player bowling analytics report",
    description=(
        "Return SQL-paginated bowling analytics grouped strictly by canonical `(players.id, is_super_over)` "
        "(default `limit=50`, max `500`, `offset=0`, `super_over_filter=exclude`; `include`/`only` supported). "
        "Unmatched scope filters return HTTP 200 with an empty report. Unknown or mixed competition rulesets "
        "fail closed with `summary=null`, `maidens=null`, and `withheld` quality; report `overall_quality` is page-scoped."
    ),
)
def get_bowling_analytics(
    query: Annotated[AnalyticsCollectionQueryParams, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> BowlingAnalyticsReportResponse:
    """Return SQL-paginated bowling analytics across the requested scope."""

    return _execute_collection_report(
        db, query, service.get_bowling_stats, BowlingAnalyticsReportResponse
    )


@router.get(
    "/players/{player_id}/analytics/bowling",
    response_model=BowlingAnalyticsReportResponse,
    status_code=status.HTTP_200_OK,
    responses=_PLAYER_RESOURCE_ERROR_RESPONSES,
    summary="Get bowling analytics report for a canonical player ID",
    description=(
        "Return SQL-paginated bowling analytics for canonical `players.id`. Returns HTTP 404 "
        "`RESOURCE_NOT_FOUND` if `players.id` does not exist, and HTTP 200 with an empty report if the "
        "player exists without matching bowling records. Unknown rulesets fail closed (`summary=null`, "
        "`maidens=null`, `withheld` quality); defaults to `super_over_filter=exclude`, `limit=50` (max `500`), `offset=0`."
    ),
)
def get_player_bowling_analytics(
    player_id: PlayerIdPath,
    query: Annotated[PlayerScopedAnalyticsQueryParams, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> BowlingAnalyticsReportResponse:
    """Return bowling analytics scoped to canonical ``players.id`` (404 if unknown player)."""

    return _execute_player_report(
        db, player_id, query, service.get_bowling_stats, BowlingAnalyticsReportResponse
    )


@router.get(
    "/analytics/fielding",
    response_model=FieldingAnalyticsReportResponse,
    status_code=status.HTTP_200_OK,
    responses=_COLLECTION_ERROR_RESPONSES,
    summary="Get paginated player fielding analytics report",
    description=(
        "Return SQL-paginated fielding participation analytics grouped by canonical `(players.id, is_super_over)` "
        "(default `limit=50`, max `500`, `offset=0`, `super_over_filter=exclude`; `include`/`only` supported). "
        "Unmatched scope filters return HTTP 200 with an empty report. Unlike batting/bowling, fielding "
        "`overall_quality` reflects full-scope dismissal and missing-caught-fielder accounting independent of pagination; "
        "past-end empty pages retain full-scope exclusion counts with `accuracy=withheld`."
    ),
)
def get_fielding_analytics(
    query: Annotated[AnalyticsCollectionQueryParams, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> FieldingAnalyticsReportResponse:
    """
    Return SQL-paginated fielding analytics across the requested scope with
    full-scope, pagination-independent ``overall_quality`` accounting.
    """

    return _execute_collection_report(
        db, query, service.get_fielding_stats, FieldingAnalyticsReportResponse
    )


@router.get(
    "/players/{player_id}/analytics/fielding",
    response_model=FieldingAnalyticsReportResponse,
    status_code=status.HTTP_200_OK,
    responses=_PLAYER_RESOURCE_ERROR_RESPONSES,
    summary="Get fielding analytics report for a canonical player ID",
    description=(
        "Return SQL-paginated fielding participation analytics for canonical `players.id`. Returns HTTP 404 "
        "`RESOURCE_NOT_FOUND` if `players.id` does not exist, and HTTP 200 with an empty report if the "
        "player exists without matching fielding records. Defaults to `super_over_filter=exclude`, `limit=50` "
        "(max `500`), `offset=0`; report `overall_quality` remains full-scope."
    ),
)
def get_player_fielding_analytics(
    player_id: PlayerIdPath,
    query: Annotated[PlayerScopedAnalyticsQueryParams, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> FieldingAnalyticsReportResponse:
    """Return fielding analytics scoped to canonical ``players.id`` (404 if unknown player)."""

    return _execute_player_report(
        db, player_id, query, service.get_fielding_stats, FieldingAnalyticsReportResponse
    )
