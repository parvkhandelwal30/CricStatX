"""Pydantic v2 response contracts mirroring immutable analytics service results."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.analytics.domain.partnerships import (
    DismissalCreaseRole,
    InningsCompletionState,
    PartnershipCompleteness,
    PartnershipEndReason,
    PartnershipWarningCode,
    ReconstructionReliability,
    StintEndReason,
)
from app.analytics.domain.versioning import CALCULATION_VERSION
from app.analytics.queries.scope import SuperOverFilter
from app.database.enums import OutcomeMethod, ResultType, TossDecision
from app.schemas.analytics.v1.common import (
    AnalyticsProvenanceResponse,
    IMMUTABLE_RESPONSE_CONFIG,
    InningsReconciliationStatusResponse,
    MetricQualityResponse,
    PageInfoResponse,
    ServiceWarningResponse,
    normalize_warning_context,
)


class AnalyticsScopeResponse(BaseModel):
    """Echoed ``AnalyticsScope`` serialized alongside scoped report responses."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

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


class MatchScopeResponse(BaseModel):
    """Match metadata projection serialized from ``MatchScopeRow``."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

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
    match_number: int | None = None
    toss_winner_id: int
    toss_decision: TossDecision
    winner_id: int | None = None
    result_type: ResultType | None = None
    result_margin: int | None = None
    outcome_method: OutcomeMethod | None = None
    player_of_match_id: int | None = None


class InningsScopeResponse(BaseModel):
    """Innings metadata projection serialized from ``InningsScopeRow``."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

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


class InningsAggregateResponse(BaseModel):
    """Delivery-, wicket-, and fielder-grain innings aggregate projection."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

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
    runs_match_persisted: bool | None = None
    balls_match_persisted: bool | None = None
    wickets_match_actual_team: bool | None = None
    wickets_match_total_rows: bool | None = None
    persisted_wickets_reflects_retired_hurt: bool | None = None


class BattingAggregateRowResponse(BaseModel):
    """Raw batting aggregate grouped strictly by ``(player_id, is_super_over)``."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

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


class BowlingAggregateRowResponse(BaseModel):
    """Raw bowling aggregate grouped strictly by ``(player_id, is_super_over)``."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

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


class FieldingAggregateRowResponse(BaseModel):
    """Raw fielding participation aggregate grouped strictly by ``(player_id, is_super_over)``."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    catches: int
    caught_and_bowled: int
    run_outs: int
    stumpings: int
    total_fielding_dismissals: int


class BattingSummaryResponse(BaseModel):
    """Pure-domain batting summary retaining distinct dismissal/not-out buckets."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    innings_batted_observed: int
    runs: int
    balls_faced: int
    ordinary_dismissals: int
    retired_outs: int
    retired_hurt_events: int
    retired_hurt_not_outs: int
    ordinary_not_outs_observed: int
    dismissals: int
    average: float | None = None
    strike_rate: float | None = None
    calculation_version: str


class BowlingSummaryResponse(BaseModel):
    """Pure-domain bowling summary including ruleset-dependent overs and rates."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    runs_conceded: int
    legal_balls: int
    wickets: int
    maidens: int
    wides: int
    noballs: int
    balls_per_over: int
    overs_display: str
    overs_decimal: float
    economy: float | None = None
    average: float | None = None
    strike_rate: float | None = None
    calculation_version: str


class RecordedDismissalResponse(BaseModel):
    """Sequential dismissal or retirement event bound to delivery chronology."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    delivery_sequence: int
    player_out_id: int
    dismissal_kind: str
    crease_role: DismissalCreaseRole
    counts_as_team_wicket: bool
    dismissal_event_order: int
    order_verified: bool


class StintBatterStatsResponse(BaseModel):
    """Individual batter runs and balls faced inside a ``BatterPairStint``."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    player_id: int
    runs: int
    balls_faced: int


class BatterPairStintResponse(BaseModel):
    """Continuous crease segment occupied by one batter pair within a partnership."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    stint_index: int
    partnership_index: int
    batter_ids: tuple[int, int]
    pair_key: tuple[int, int]
    player_stats: tuple[StintBatterStatsResponse, StintBatterStatsResponse]
    runs: int
    batter_runs: int
    extras_runs: int
    penalty_runs_excluded: int
    deliveries_count: int
    legal_balls: int
    balls_faced: int
    start_delivery_sequence: int
    end_delivery_sequence: int
    end_reason: StintEndReason
    dismissals: tuple[RecordedDismissalResponse, ...] = ()


class WicketPartnershipResponse(BaseModel):
    """Wicket-to-wicket analytical partnership composed of one or more stints."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    partnership_index: int
    starting_wickets: int
    wickets_fallen: int
    ending_wickets: int
    participant_ids: tuple[int, ...]
    stints: tuple[BatterPairStintResponse, ...]
    runs: int
    batter_runs: int
    extras_runs: int
    penalty_runs_excluded: int
    deliveries_count: int
    legal_balls: int
    balls_faced: int
    start_delivery_sequence: int
    end_delivery_sequence: int
    end_reason: PartnershipEndReason
    is_unbroken: bool | None = None
    dismissals: tuple[RecordedDismissalResponse, ...] = ()
    retired_hurt_events: tuple[RecordedDismissalResponse, ...] = ()


class PartnershipWarningResponse(BaseModel):
    """Structured warning raised during partnership stream reconstruction."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    code: PartnershipWarningCode
    message: str
    delivery_sequence: int | None = None
    context: dict[str, str | int] = Field(default_factory=dict)

    @field_validator("context", mode="before")
    @classmethod
    def _coerce_context(cls, value: Any) -> dict[str, str | int]:
        return normalize_warning_context(value)


class InningsPartnershipReconstructionResponse(BaseModel):
    """Complete pure-domain innings partnership reconstruction and reconciliation result."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    innings_id: int | None = None
    partnerships: tuple[WicketPartnershipResponse, ...]
    stints: tuple[BatterPairStintResponse, ...]
    observed_delivery_runs: int
    observed_penalty_runs: int
    total_partnership_runs: int
    expected_innings_runs: int | None = None
    reconciled: bool
    reconciliation_difference: int
    total_wickets: int
    retired_hurt_count: int
    completion_state: InningsCompletionState
    completeness: PartnershipCompleteness
    reliability: ReconstructionReliability
    is_complete_innings: bool
    warnings: tuple[PartnershipWarningResponse, ...] = ()
    calculation_version: str = CALCULATION_VERSION


class InningsAnalyticsResponse(BaseModel):
    """Single-innings analytics response separating totals, partnerships, and quality."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    scope: InningsScopeResponse
    aggregate: InningsAggregateResponse
    reconciliation: InningsReconciliationStatusResponse
    partnerships: InningsPartnershipReconstructionResponse | None = None
    totals_quality: MetricQualityResponse
    partnership_runs_quality: MetricQualityResponse | None = None
    partnership_structure_quality: MetricQualityResponse | None = None
    wicket_reconciliation_quality: MetricQualityResponse
    warnings: tuple[ServiceWarningResponse, ...] = ()
    provenance: AnalyticsProvenanceResponse


class PlayerBattingAnalyticsRowResponse(BaseModel):
    """Player batting analytics row keeping Super Over records distinct by ``is_super_over``."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    raw: BattingAggregateRowResponse
    summary: BattingSummaryResponse
    quality: MetricQualityResponse


class PlayerBowlingAnalyticsRowResponse(BaseModel):
    """
    Player bowling analytics row.

    ``summary`` and ``maidens`` remain ``null`` when ruleset verification fails
    closed (for example, unmapped competition/format or mixed unverified scopes),
    rather than substituting ``0``.
    """

    model_config = IMMUTABLE_RESPONSE_CONFIG

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    raw: BowlingAggregateRowResponse
    summary: BowlingSummaryResponse | None = None
    maidens: int | None = None
    maidens_quality: MetricQualityResponse
    quality: MetricQualityResponse


class PlayerFieldingAnalyticsRowResponse(BaseModel):
    """Player fielding participation analytics row."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    raw: FieldingAggregateRowResponse
    quality: MetricQualityResponse


class MatchAnalyticsResponse(BaseModel):
    """Match-level analytics response keeping regulation and Super Over innings distinct."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    match: MatchScopeResponse
    regulation_innings: tuple[InningsAnalyticsResponse, ...]
    super_over_innings: tuple[InningsAnalyticsResponse, ...]
    batting_summaries: tuple[PlayerBattingAnalyticsRowResponse, ...]
    bowling_summaries: tuple[PlayerBowlingAnalyticsRowResponse, ...]
    fielding_summaries: tuple[PlayerFieldingAnalyticsRowResponse, ...]
    match_quality: MetricQualityResponse
    warnings: tuple[ServiceWarningResponse, ...] = ()
    provenance: AnalyticsProvenanceResponse


class MatchPartnershipsResponse(BaseModel):
    """Match-level partnership reconstruction response with Super Over separation."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    match: MatchScopeResponse
    regulation_innings: tuple[InningsAnalyticsResponse, ...]
    super_over_innings: tuple[InningsAnalyticsResponse, ...]
    warnings: tuple[ServiceWarningResponse, ...] = ()
    provenance: AnalyticsProvenanceResponse


class BattingAnalyticsReportResponse(BaseModel):
    """
    Paginated player batting analytics report.

    Note: ``overall_quality`` summarizes the returned page of rows (matching
    ``MatchAnalyticsService.get_batting_stats``), alongside full SQL
    ``page.total_count``.
    """

    model_config = IMMUTABLE_RESPONSE_CONFIG

    scope: AnalyticsScopeResponse
    rows: tuple[PlayerBattingAnalyticsRowResponse, ...]
    page: PageInfoResponse
    overall_quality: MetricQualityResponse
    warnings: tuple[ServiceWarningResponse, ...] = ()
    provenance: AnalyticsProvenanceResponse


class BowlingAnalyticsReportResponse(BaseModel):
    """
    Paginated player bowling analytics report.

    Note: ``overall_quality`` summarizes the returned page of rows (matching
    ``MatchAnalyticsService.get_bowling_stats``), alongside full SQL
    ``page.total_count``.
    """

    model_config = IMMUTABLE_RESPONSE_CONFIG

    scope: AnalyticsScopeResponse
    rows: tuple[PlayerBowlingAnalyticsRowResponse, ...]
    page: PageInfoResponse
    overall_quality: MetricQualityResponse
    warnings: tuple[ServiceWarningResponse, ...] = ()
    provenance: AnalyticsProvenanceResponse


class FieldingAnalyticsReportResponse(BaseModel):
    """
    Paginated player fielding analytics report.

    Note: ``overall_quality`` reflects full-scope dismissal and unattributed
    caught-fielder accounting independent of the requested page slice
    (matching ``MatchAnalyticsService.get_fielding_stats``).
    """

    model_config = IMMUTABLE_RESPONSE_CONFIG

    scope: AnalyticsScopeResponse
    rows: tuple[PlayerFieldingAnalyticsRowResponse, ...]
    page: PageInfoResponse
    overall_quality: MetricQualityResponse
    warnings: tuple[ServiceWarningResponse, ...] = ()
    provenance: AnalyticsProvenanceResponse
