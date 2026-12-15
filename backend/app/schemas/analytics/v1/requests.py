"""Pydantic v2 request contracts for CricStatX analytics v1 endpoints."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, model_validator

from app.analytics.domain.partnerships import InningsCompletionState
from app.analytics.queries.scope import AnalyticsScope, SuperOverFilter
from app.schemas.analytics.v1.common import (
    BoundedNonNegativeInt,
    OptionalMatchFormatStrParam,
    OptionalNonNegativeIntParam,
    OptionalPositiveIntParam,
    OptionalSourceIdStrParam,
    STRICT_REQUEST_CONFIG,
    parse_strict_non_bool_int,
)

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 500

BoundedPageLimitInt = Annotated[
    int,
    Field(ge=1, le=MAX_PAGE_LIMIT),
]


class AnalyticsScopeQuery(BaseModel):
    """
    Validated query-parameter contract matching all 15 fields of
    ``app.analytics.queries.scope.AnalyticsScope``.

    Intended endpoint semantics:
    - Collection/filter endpoints (e.g. ``/api/v1/analytics/batting?...``) filter
      by ``player_id`` and other scope dimensions; an empty match yields HTTP 200
      with an empty paginated report rather than 404.
    - Player resource routes (e.g. ``/api/v1/players/{player_id}/analytics/...``)
      validate canonical ``players.id`` existence separately in the API layer
      (404 ``RESOURCE_NOT_FOUND`` when the player does not exist).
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
    player_id: OptionalPositiveIntParam = Field(
        default=None,
        description="Filter by canonical internal player identity (`players.id`).",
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
    def _validate_over_window(self) -> AnalyticsScopeQuery:
        if (
            self.over_start is not None
            and self.over_end is not None
            and self.over_end < self.over_start
        ):
            raise ValueError("over_end must be >= over_start.")
        return self

    def to_analytics_scope(self) -> AnalyticsScope:
        """Convert the validated request query into the internal ``AnalyticsScope``."""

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
            player_id=self.player_id,
            innings_number=self.innings_number,
            super_over_filter=self.super_over_filter,
            over_start=self.over_start,
            over_end=self.over_end,
        )


class PaginationQuery(BaseModel):
    """Validated pagination contract capped at ``MAX_PAGE_LIMIT`` rows per page."""

    model_config = STRICT_REQUEST_CONFIG

    limit: Annotated[
        BoundedPageLimitInt,
        BeforeValidator(parse_strict_non_bool_int),
    ] = Field(
        default=DEFAULT_PAGE_LIMIT,
        description=f"Maximum rows per page (default {DEFAULT_PAGE_LIMIT}, max {MAX_PAGE_LIMIT}).",
    )
    offset: Annotated[
        BoundedNonNegativeInt,
        BeforeValidator(parse_strict_non_bool_int),
    ] = Field(
        default=0,
        description="Zero-based row offset for SQL pagination (default 0, max 2147483647).",
    )


class SingleInningsAnalyticsQuery(BaseModel):
    """
    Request options for a single-innings analytics lookup.

    ``completion_state`` is supported only at single-innings granularity in v1;
    match-level ``completion_overrides`` mappings and custom ruleset overrides
    remain deferred.
    """

    model_config = STRICT_REQUEST_CONFIG

    match_format: OptionalMatchFormatStrParam = Field(
        default=None,
        description="Optional competition format qualifier (1..64 non-blank chars, e.g. `T20`).",
    )
    include_partnerships: bool = Field(
        default=True,
        description="Whether to include pure-domain wicket partnership and stint reconstruction.",
    )
    completion_state: InningsCompletionState | None = Field(
        default=None,
        description="Optional single-innings completion override (`completed`, `incomplete`, or `unknown`).",
    )


class MatchAnalyticsQuery(BaseModel):
    """
    Request options for match-level analytics.

    Defaults to ``super_over_filter=SuperOverFilter.INCLUDE`` to match
    ``MatchAnalyticsService.get_match_analytics``. Match-level
    ``completion_overrides`` are intentionally omitted in v1.
    """

    model_config = STRICT_REQUEST_CONFIG

    match_format: OptionalMatchFormatStrParam = Field(
        default=None,
        description="Optional competition format qualifier (1..64 non-blank chars, e.g. `T20`).",
    )
    super_over_filter: SuperOverFilter = Field(
        default=SuperOverFilter.INCLUDE,
        description=(
            "Match-level Super Over selection (default `include` keeping regulation and Super Over "
            "innings separated; `exclude` or `only` also supported)."
        ),
    )
    include_partnerships: bool = Field(
        default=True,
        description="Whether to reconstruct wicket partnerships and stints for returned innings.",
    )


class MatchPartnershipsQuery(BaseModel):
    """
    Request options for match-level partnership reconstruction.

    Defaults to ``super_over_filter=SuperOverFilter.INCLUDE`` to match
    ``MatchAnalyticsService.get_match_partnerships``. Match-level
    ``completion_overrides`` are intentionally omitted in v1.
    """

    model_config = STRICT_REQUEST_CONFIG

    match_format: OptionalMatchFormatStrParam = Field(
        default=None,
        description="Optional competition format qualifier (1..64 non-blank chars, e.g. `T20`).",
    )
    super_over_filter: SuperOverFilter = Field(
        default=SuperOverFilter.INCLUDE,
        description="Match-level Super Over selection (default `include`; `exclude` or `only` also supported).",
    )


class AnalyticsFormatQuery(BaseModel):
    """Optional match-format qualifier paired with scoped leaderboard reports."""

    model_config = STRICT_REQUEST_CONFIG

    match_format: OptionalMatchFormatStrParam = Field(
        default=None,
        description="Optional competition format qualifier (1..64 non-blank chars, e.g. `T20`).",
    )
