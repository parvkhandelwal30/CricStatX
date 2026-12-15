from __future__ import annotations

from dataclasses import dataclass

from app.analytics.domain import (
    BattingSummary,
    BowlingSummary,
    CALCULATION_VERSION,
    InningsPartnershipReconstruction,
    MetricQuality,
)
from app.analytics.queries import (
    AnalyticsScope,
    BattingAggregateRow,
    BowlingAggregateRow,
    FieldingAggregateRow,
    InningsAggregateRow,
    InningsScopeRow,
    MatchScopeRow,
)


def _require_positive_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer.")


def _require_non_negative_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")


@dataclass(slots=True, frozen=True)
class AnalyticsProvenance:
    """
    Immutable version attribution separating software calculation semantics from
    competition playing-conditions rulesets (ADR-013 Section 4).
    """

    calculation_version: str = CALCULATION_VERSION
    ruleset_versions: tuple[str, ...] = ()
    covers_official_playing_conditions: bool = False
    official_powerplays_verified: bool = False
    league_ids: tuple[int, ...] = ()
    match_format: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.calculation_version, str)
            or not self.calculation_version.strip()
        ):
            raise ValueError("calculation_version must not be empty.")
        if not isinstance(self.covers_official_playing_conditions, bool):
            raise ValueError(
                "covers_official_playing_conditions must be a boolean."
            )
        if not isinstance(self.official_powerplays_verified, bool):
            raise ValueError("official_powerplays_verified must be a boolean.")
        for version in self.ruleset_versions:
            if not isinstance(version, str) or not version.strip():
                raise ValueError("ruleset_versions must contain non-empty strings.")
        for league_id in self.league_ids:
            _require_positive_int(league_id, "league_id")
        if self.match_format is not None and not self.match_format.strip():
            raise ValueError("match_format must not be empty when provided.")


@dataclass(slots=True, frozen=True)
class ServiceWarning:
    """
    Structured orchestration-level warning preserving source discrepancies,
    withholding reasons, or format-configuration conflicts.
    """

    code: str
    message: str
    innings_id: int | None = None
    match_id: int | None = None
    context: tuple[tuple[str, str | int | bool], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise ValueError("ServiceWarning.code must not be empty.")
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("ServiceWarning.message must not be empty.")
        if self.innings_id is not None:
            _require_positive_int(self.innings_id, "innings_id")
        if self.match_id is not None:
            _require_positive_int(self.match_id, "match_id")

    def context_dict(self) -> dict[str, str | int | bool]:
        return dict(self.context)


@dataclass(slots=True, frozen=True)
class InningsReconciliationStatus:
    """
    Explicit innings-level source completeness and persisted reconciliation flags
    surfacing retired-hurt and delivery component discrepancies transparently.
    """

    runs_match_persisted: bool | None
    balls_match_persisted: bool | None
    wickets_match_actual_team: bool | None
    wickets_match_total_rows: bool | None
    persisted_wickets_reflects_retired_hurt: bool | None
    has_empty_delivery_stream: bool
    component_mismatch_deliveries_count: int
    multi_wicket_deliveries_count: int
    caught_without_fielder_rows: int

    def __post_init__(self) -> None:
        if not isinstance(self.has_empty_delivery_stream, bool):
            raise ValueError("has_empty_delivery_stream must be a boolean.")
        _require_non_negative_int(
            self.component_mismatch_deliveries_count,
            "component_mismatch_deliveries_count",
        )
        _require_non_negative_int(
            self.multi_wicket_deliveries_count,
            "multi_wicket_deliveries_count",
        )
        _require_non_negative_int(
            self.caught_without_fielder_rows,
            "caught_without_fielder_rows",
        )


@dataclass(slots=True, frozen=True)
class InningsAnalyticsResult:
    """
    Innings-level orchestration result separating totals, partnership runs,
    partnership structure/chronology, and persisted wicket reconciliation quality
    while keeping raw P0.2 reconstruction intact.
    """

    scope: InningsScopeRow
    aggregate: InningsAggregateRow
    reconciliation: InningsReconciliationStatus
    partnerships: InningsPartnershipReconstruction | None
    totals_quality: MetricQuality
    partnership_runs_quality: MetricQuality | None
    partnership_structure_quality: MetricQuality | None
    wicket_reconciliation_quality: MetricQuality
    warnings: tuple[ServiceWarning, ...]
    provenance: AnalyticsProvenance


@dataclass(slots=True, frozen=True)
class PlayerBattingAnalyticsRow:
    """
    Canonical player batting result row keeping ``is_super_over`` separated.
    """

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    raw: BattingAggregateRow
    summary: BattingSummary
    quality: MetricQuality

    def __post_init__(self) -> None:
        _require_positive_int(self.player_id, "player_id")
        if not isinstance(self.is_super_over, bool):
            raise ValueError("is_super_over must be a boolean.")


@dataclass(slots=True, frozen=True)
class PlayerBowlingAnalyticsRow:
    """
    Canonical player bowling result row separating ruleset-dependent maiden
    and overs quality from runs/wickets quality.
    """

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    raw: BowlingAggregateRow
    summary: BowlingSummary | None
    maidens: int | None
    maidens_quality: MetricQuality
    quality: MetricQuality

    def __post_init__(self) -> None:
        _require_positive_int(self.player_id, "player_id")
        if not isinstance(self.is_super_over, bool):
            raise ValueError("is_super_over must be a boolean.")
        if self.maidens is not None:
            _require_non_negative_int(self.maidens, "maidens")


@dataclass(slots=True, frozen=True)
class PlayerFieldingAnalyticsRow:
    """
    Canonical player fielding result row preserving shared run-out
    participation counts and quality metadata.
    """

    player_id: int
    player_source_id: str
    player_full_name: str
    is_super_over: bool
    raw: FieldingAggregateRow
    quality: MetricQuality

    def __post_init__(self) -> None:
        _require_positive_int(self.player_id, "player_id")
        if not isinstance(self.is_super_over, bool):
            raise ValueError("is_super_over must be a boolean.")


@dataclass(slots=True, frozen=True)
class MatchAnalyticsResult:
    """
    Match-level orchestration result partitioning regulation and Super Over
    innings cleanly into separate collections.
    """

    match: MatchScopeRow
    regulation_innings: tuple[InningsAnalyticsResult, ...]
    super_over_innings: tuple[InningsAnalyticsResult, ...]
    batting_summaries: tuple[PlayerBattingAnalyticsRow, ...]
    bowling_summaries: tuple[PlayerBowlingAnalyticsRow, ...]
    fielding_summaries: tuple[PlayerFieldingAnalyticsRow, ...]
    match_quality: MetricQuality
    warnings: tuple[ServiceWarning, ...]
    provenance: AnalyticsProvenance


@dataclass(slots=True, frozen=True)
class MatchPartnershipsResult:
    """
    Match-level partnership orchestration output keeping regulation and Super Over
    innings separated.
    """

    match: MatchScopeRow
    regulation_innings: tuple[InningsAnalyticsResult, ...]
    super_over_innings: tuple[InningsAnalyticsResult, ...]
    warnings: tuple[ServiceWarning, ...]
    provenance: AnalyticsProvenance


@dataclass(slots=True, frozen=True)
class PageInfo:
    """Deterministic pagination metadata aligned with SQL query pages."""

    limit: int | None
    offset: int
    total_count: int

    def __post_init__(self) -> None:
        if self.limit is not None:
            _require_positive_int(self.limit, "limit")
        _require_non_negative_int(self.offset, "offset")
        _require_non_negative_int(self.total_count, "total_count")


@dataclass(slots=True, frozen=True)
class BattingAnalyticsReport:
    """Paginated player batting analytics report with quality and provenance."""

    scope: AnalyticsScope
    rows: tuple[PlayerBattingAnalyticsRow, ...]
    page: PageInfo
    overall_quality: MetricQuality
    warnings: tuple[ServiceWarning, ...]
    provenance: AnalyticsProvenance


@dataclass(slots=True, frozen=True)
class BowlingAnalyticsReport:
    """Paginated player bowling analytics report with quality and provenance."""

    scope: AnalyticsScope
    rows: tuple[PlayerBowlingAnalyticsRow, ...]
    page: PageInfo
    overall_quality: MetricQuality
    warnings: tuple[ServiceWarning, ...]
    provenance: AnalyticsProvenance


@dataclass(slots=True, frozen=True)
class FieldingAnalyticsReport:
    """Paginated player fielding analytics report with quality and provenance."""

    scope: AnalyticsScope
    rows: tuple[PlayerFieldingAnalyticsRow, ...]
    page: PageInfo
    overall_quality: MetricQuality
    warnings: tuple[ServiceWarning, ...]
    provenance: AnalyticsProvenance
