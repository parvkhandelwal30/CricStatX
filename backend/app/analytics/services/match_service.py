from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.analytics.domain import (
    BattingSummary,
    BowlingSummary,
    InningsCompletionState,
    InningsPartnershipReconstruction,
    MetricQuality,
    compute_batting_summary,
    compute_bowling_summary,
    get_calculation_version,
    reconstruct_innings_partnerships,
    safe_divide,
)
from app.analytics.queries import (
    AnalyticsScope,
    BattingAggregateRow,
    BowlingAggregateRow,
    FieldingAggregateRow,
    InningsAggregateRow,
    InningsScopeRow,
    MatchScopeRow,
    SuperOverFilter,
    fetch_batting_aggregates_page,
    fetch_bowling_aggregates_page,
    fetch_fielding_aggregates_page,
    fetch_fielding_scope_quality_totals,
    fetch_innings_aggregates,
    fetch_innings_scope,
    fetch_match_scope,
    fetch_scoped_matches,
    fetch_super_over_exclusion_counts,
    prepare_batch_innings_partnership_inputs_for_rows,
    prepare_innings_partnership_input_for_row,
)
from app.analytics.services.competition_resolver import CompetitionRulesetAdapter
from app.analytics.services.contracts import (
    AnalyticsProvenance,
    BattingAnalyticsReport,
    BowlingAnalyticsReport,
    FieldingAnalyticsReport,
    InningsAnalyticsResult,
    MatchAnalyticsResult,
    MatchPartnershipsResult,
    PageInfo,
    PlayerBattingAnalyticsRow,
    PlayerBowlingAnalyticsRow,
    PlayerFieldingAnalyticsRow,
    ServiceWarning,
    _require_non_negative_int,
    _require_positive_int,
)
from app.analytics.services.quality_mapper import (
    RulesetScopeAssessment,
    _scope_ruleset_reason,
    aggregate_match_quality,
    aggregate_report_quality,
    assess_innings_qualities,
    assess_ruleset_scope,
    map_batting_row_quality,
    map_bowling_row_qualities,
    map_fielding_row_quality,
)


def _dedupe_warnings(warnings: Sequence[ServiceWarning]) -> tuple[ServiceWarning, ...]:
    return tuple(dict.fromkeys(warnings))


def _validate_match_selector(
    match_id: int | None,
    match_source_id: str | None,
) -> tuple[int | None, str | None]:
    has_id = match_id is not None
    has_source_id = match_source_id is not None
    if has_id == has_source_id:
        raise ValueError("Specify exactly one of match_id or match_source_id.")
    if match_id is not None:
        _require_positive_int(match_id, "match_id")
    if match_source_id is not None:
        if not isinstance(match_source_id, str) or not match_source_id.strip():
            raise ValueError("match_source_id must be a non-empty string.")
        match_source_id = match_source_id.strip()
    return match_id, match_source_id


def _validate_match_format(match_format: str | None) -> str | None:
    if match_format is None:
        return None
    if not isinstance(match_format, str) or not match_format.strip():
        raise ValueError("match_format must be a non-empty string when provided.")
    return match_format


def _validate_super_over_filter(super_over_filter: SuperOverFilter) -> None:
    if not isinstance(super_over_filter, SuperOverFilter):
        raise ValueError("super_over_filter must be a SuperOverFilter enum value.")


def _validate_bool_flag(value: bool, name: str) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean.")


def _validate_pagination_args(limit: int | None, offset: int) -> None:
    if limit is not None:
        _require_positive_int(limit, "limit")
    _require_non_negative_int(offset, "offset")


def _validate_completion_overrides(
    completion_overrides: Mapping[int, InningsCompletionState] | None,
    *,
    valid_innings_ids: set[int] | None = None,
) -> dict[int, InningsCompletionState] | None:
    if completion_overrides is None:
        return None
    if not isinstance(completion_overrides, Mapping):
        raise ValueError("completion_overrides must be a mapping.")

    validated: dict[int, InningsCompletionState] = {}
    for innings_id, state in completion_overrides.items():
        _require_positive_int(innings_id, "completion_overrides key")
        if not isinstance(state, InningsCompletionState):
            raise ValueError(
                "completion_overrides values must be InningsCompletionState instances."
            )
        validated[innings_id] = state

    if valid_innings_ids is not None:
        unknown = sorted(set(validated) - valid_innings_ids)
        if unknown:
            raise ValueError(
                f"completion_overrides contains innings IDs outside the match scope: {unknown}"
            )
    return validated


@dataclass(slots=True, frozen=True)
class _MatchInningsContext:
    match_row: MatchScopeRow
    innings_scope: AnalyticsScope
    ruleset_assessment: RulesetScopeAssessment
    innings_scopes: tuple[InningsScopeRow, ...]
    innings_aggs: tuple[InningsAggregateRow, ...]
    regulation_innings: tuple[InningsAnalyticsResult, ...]
    super_over_innings: tuple[InningsAnalyticsResult, ...]
    innings_warnings: tuple[ServiceWarning, ...]


class MatchAnalyticsService:
    """
    Synchronous, read-only orchestration boundary coordinating P0.1 domain
    calculations, P0.2 partnership reconstruction, P0.3/P0.4.2 grain-safe SQL
    queries, and natural-identity competition ruleset resolution.
    """

    def __init__(
        self,
        *,
        competition_adapter: CompetitionRulesetAdapter | None = None,
        calculation_version: str | None = None,
    ) -> None:
        self._competition_adapter = (
            competition_adapter
            if competition_adapter is not None
            else CompetitionRulesetAdapter()
        )
        resolved_version = (
            get_calculation_version()
            if calculation_version is None
            else calculation_version
        )
        if not isinstance(resolved_version, str) or not resolved_version.strip():
            raise ValueError("calculation_version must be a non-empty string.")
        self._calculation_version = resolved_version.strip()

    @property
    def calculation_version(self) -> str:
        return self._calculation_version

    @property
    def competition_adapter(self) -> CompetitionRulesetAdapter:
        return self._competition_adapter

    def _assess_matches_ruleset(
        self,
        matches: Sequence[MatchScopeRow],
        *,
        match_format: str | None,
    ) -> RulesetScopeAssessment:
        resolutions = tuple(
            self._competition_adapter.resolve_for_match(
                match_row, match_format=match_format
            )
            for match_row in matches
        )
        return assess_ruleset_scope(
            resolutions,
            calculation_version=self._calculation_version,
        )

    def _resolve_scope_ruleset(
        self,
        session: Session,
        scope: AnalyticsScope,
        *,
        match_format: str | None,
        player_role: str | None = None,
    ) -> tuple[RulesetScopeAssessment, bool]:
        """
        Resolve rulesets strictly across matches that actually contain records
        matching ``scope`` (including ``player_id`` and ``over_start``/``over_end``),
        preventing unrelated competitions from contaminating narrowed queries.
        """

        match_rows = fetch_scoped_matches(
            session, scope, player_role=player_role
        )
        assessment = self._assess_matches_ruleset(
            match_rows, match_format=match_format
        )
        return assessment, bool(match_rows)

    def _build_innings_results(
        self,
        session: Session,
        *,
        innings_scopes: Sequence[InningsScopeRow],
        innings_aggs: Sequence[InningsAggregateRow],
        provenance: AnalyticsProvenance,
        include_partnerships: bool,
        completion_overrides: Mapping[int, InningsCompletionState] | None,
    ) -> tuple[
        tuple[InningsAnalyticsResult, ...],
        tuple[InningsAnalyticsResult, ...],
        list[ServiceWarning],
    ]:
        scope_by_id = {row.innings_id: row for row in innings_scopes}
        ordered_aggs = sorted(innings_aggs, key=lambda r: r.innings_number)
        warnings: list[ServiceWarning] = []

        non_empty_innings_ids = [
            row.innings_id
            for row in ordered_aggs
            if not row.has_empty_delivery_stream
        ]
        batch_preps = (
            prepare_batch_innings_partnership_inputs_for_rows(
                session,
                [scope_by_id[iid] for iid in non_empty_innings_ids],
                completion_overrides=completion_overrides,
            )
            if include_partnerships and non_empty_innings_ids
            else {}
        )

        regulation: list[InningsAnalyticsResult] = []
        super_over: list[InningsAnalyticsResult] = []

        for agg in ordered_aggs:
            innings_scope_row = scope_by_id[agg.innings_id]
            partnerships: InningsPartnershipReconstruction | None = None
            if include_partnerships:
                if agg.has_empty_delivery_stream:
                    override = (
                        completion_overrides.get(agg.innings_id)
                        if completion_overrides is not None
                        else None
                    )
                    partnerships = reconstruct_innings_partnerships(
                        (),
                        completion_state=override or InningsCompletionState.UNKNOWN,
                        expected_innings_runs=agg.persisted_runs,
                        expected_wickets=agg.persisted_wickets,
                        calculation_version=self._calculation_version,
                    )
                else:
                    prep = batch_preps.get(agg.innings_id)
                    if prep is not None:
                        partnerships = reconstruct_innings_partnerships(
                            prep.deliveries,
                            completion_state=prep.completion_state,
                            expected_innings_runs=prep.expected_innings_runs,
                            expected_wickets=prep.expected_wickets,
                            calculation_version=self._calculation_version,
                        )

            quality_assessment = assess_innings_qualities(
                agg,
                partnerships,
                provenance=provenance,
            )
            warnings.extend(quality_assessment.warnings)

            result = InningsAnalyticsResult(
                scope=innings_scope_row,
                aggregate=agg,
                reconciliation=quality_assessment.reconciliation,
                partnerships=partnerships,
                totals_quality=quality_assessment.totals_quality,
                partnership_runs_quality=quality_assessment.partnership_runs_quality,
                partnership_structure_quality=(
                    quality_assessment.partnership_structure_quality
                ),
                wicket_reconciliation_quality=(
                    quality_assessment.wicket_reconciliation_quality
                ),
                warnings=quality_assessment.warnings,
                provenance=provenance,
            )
            if innings_scope_row.is_super_over:
                super_over.append(result)
            else:
                regulation.append(result)

        return tuple(regulation), tuple(super_over), warnings

    def _load_match_innings_context(
        self,
        session: Session,
        *,
        match_id: int | None,
        match_source_id: str | None,
        match_format: str | None,
        super_over_filter: SuperOverFilter,
        include_partnerships: bool,
        completion_overrides: Mapping[int, InningsCompletionState] | None,
    ) -> _MatchInningsContext | None:
        validated_id, validated_source_id = _validate_match_selector(
            match_id, match_source_id
        )
        validated_format = _validate_match_format(match_format)
        _validate_super_over_filter(super_over_filter)
        _validate_bool_flag(include_partnerships, "include_partnerships")
        prevalidated_overrides = _validate_completion_overrides(completion_overrides)

        match_rows = fetch_match_scope(
            session,
            AnalyticsScope(
                match_id=validated_id,
                match_source_id=validated_source_id,
            ),
        )
        if not match_rows:
            return None

        match_row = match_rows[0]
        innings_scope = AnalyticsScope(
            match_id=match_row.match_id,
            super_over_filter=super_over_filter,
        )
        innings_scopes = fetch_innings_scope(session, innings_scope)
        validated_overrides = _validate_completion_overrides(
            prevalidated_overrides,
            valid_innings_ids={row.innings_id for row in innings_scopes},
        )

        ruleset_assessment = self._assess_matches_ruleset(
            (match_row,), match_format=validated_format
        )
        if not innings_scopes:
            return _MatchInningsContext(
                match_row=match_row,
                innings_scope=innings_scope,
                ruleset_assessment=ruleset_assessment,
                innings_scopes=(),
                innings_aggs=(),
                regulation_innings=(),
                super_over_innings=(),
                innings_warnings=(),
            )

        innings_aggs = fetch_innings_aggregates(session, innings_scope)
        regulation_innings, super_over_innings, innings_warnings = (
            self._build_innings_results(
                session,
                innings_scopes=innings_scopes,
                innings_aggs=innings_aggs,
                provenance=ruleset_assessment.provenance,
                include_partnerships=include_partnerships,
                completion_overrides=validated_overrides,
            )
        )
        return _MatchInningsContext(
            match_row=match_row,
            innings_scope=innings_scope,
            ruleset_assessment=ruleset_assessment,
            innings_scopes=innings_scopes,
            innings_aggs=innings_aggs,
            regulation_innings=regulation_innings,
            super_over_innings=super_over_innings,
            innings_warnings=tuple(innings_warnings),
        )

    def _to_batting_row(
        self,
        raw: BattingAggregateRow,
        *,
        ruleset_assessment: RulesetScopeAssessment,
        scope_excluded_super_over_deliveries: int = 0,
        warnings_sink: list[ServiceWarning] | None = None,
    ) -> PlayerBattingAnalyticsRow:
        terminal_outcomes = (
            raw.ordinary_dismissals
            + raw.retired_outs
            + raw.retired_hurt_not_outs_observed
            + raw.ordinary_not_outs_observed
        )
        has_off_crease_discrepancy = (
            terminal_outcomes > raw.innings_batted_observed
            or raw.retired_hurt_not_outs_observed > raw.retired_hurt_events
        )

        if not has_off_crease_discrepancy:
            summary = compute_batting_summary(
                innings_batted_observed=raw.innings_batted_observed,
                runs=raw.runs,
                balls_faced=raw.balls_faced,
                ordinary_dismissals=raw.ordinary_dismissals,
                retired_outs=raw.retired_outs,
                retired_hurt_events=raw.retired_hurt_events,
                retired_hurt_not_outs=raw.retired_hurt_not_outs_observed,
                ordinary_not_outs_observed=raw.ordinary_not_outs_observed,
                calculation_version=self._calculation_version,
            )
        else:
            # Verify the domain participation invariant explicitly and return a
            # safely downgraded summary preserving dismissal counts without
            # claiming a reliable batting average across unobserved innings.
            domain_error: str | None = None
            try:
                compute_batting_summary(
                    innings_batted_observed=raw.innings_batted_observed,
                    runs=raw.runs,
                    balls_faced=raw.balls_faced,
                    ordinary_dismissals=raw.ordinary_dismissals,
                    retired_outs=raw.retired_outs,
                    retired_hurt_events=raw.retired_hurt_events,
                    retired_hurt_not_outs=raw.retired_hurt_not_outs_observed,
                    ordinary_not_outs_observed=raw.ordinary_not_outs_observed,
                    calculation_version=self._calculation_version,
                )
            except ValueError as exc:
                domain_error = str(exc)

            if warnings_sink is not None:
                warnings_sink.append(
                    ServiceWarning(
                        code="off_crease_dismissal_without_delivery_participation",
                        message=(
                            domain_error
                            or "Terminal batting outcomes exceed delivery-observed innings participation."
                        ),
                        context=(
                            ("player_id", raw.player_id),
                            ("innings_batted_observed", raw.innings_batted_observed),
                            ("terminal_outcomes", terminal_outcomes),
                        ),
                    )
                )

            summary = BattingSummary(
                innings_batted_observed=raw.innings_batted_observed,
                runs=raw.runs,
                balls_faced=raw.balls_faced,
                ordinary_dismissals=raw.ordinary_dismissals,
                retired_outs=raw.retired_outs,
                retired_hurt_events=raw.retired_hurt_events,
                retired_hurt_not_outs=raw.retired_hurt_not_outs_observed,
                ordinary_not_outs_observed=raw.ordinary_not_outs_observed,
                dismissals=raw.ordinary_dismissals + raw.retired_outs,
                average=None,
                strike_rate=(
                    safe_divide(raw.runs, raw.balls_faced, scale=100.0)
                    if raw.innings_batted_observed > 0
                    else None
                ),
                calculation_version=self._calculation_version,
            )

        quality = map_batting_row_quality(
            raw,
            provenance=ruleset_assessment.provenance,
            has_verified_ruleset=ruleset_assessment.has_verified_single_ruleset,
            scope_excluded_super_over_deliveries=scope_excluded_super_over_deliveries,
            mixed_ruleset_reason=_scope_ruleset_reason(ruleset_assessment),
        )
        return PlayerBattingAnalyticsRow(
            player_id=raw.player_id,
            player_source_id=raw.player_source_id,
            player_full_name=raw.player_full_name,
            is_super_over=raw.is_super_over,
            raw=raw,
            summary=summary,
            quality=quality,
        )

    def _to_bowling_row(
        self,
        raw: BowlingAggregateRow,
        *,
        ruleset_assessment: RulesetScopeAssessment,
        scope_excluded_super_over_deliveries: int = 0,
    ) -> PlayerBowlingAnalyticsRow:
        verified_bpo = ruleset_assessment.verified_balls_per_over
        general_quality, maidens_quality = map_bowling_row_qualities(
            raw,
            provenance=ruleset_assessment.provenance,
            verified_balls_per_over=verified_bpo,
            has_verified_single_ruleset=ruleset_assessment.has_verified_single_ruleset,
            scope_excluded_super_over_deliveries=scope_excluded_super_over_deliveries,
            mixed_ruleset_reason=_scope_ruleset_reason(ruleset_assessment),
        )

        if verified_bpo is None:
            summary: BowlingSummary | None = None
            maidens: int | None = None
        elif raw.is_super_over:
            maidens = None
            summary = compute_bowling_summary(
                runs_conceded=raw.runs_conceded,
                legal_balls=raw.legal_balls,
                wickets=raw.bowler_wickets,
                maidens=0,
                wides=raw.wides,
                noballs=raw.noballs,
                balls_per_over=verified_bpo,
                calculation_version=self._calculation_version,
            )
        else:
            maidens = raw.maidens
            summary = compute_bowling_summary(
                runs_conceded=raw.runs_conceded,
                legal_balls=raw.legal_balls,
                wickets=raw.bowler_wickets,
                maidens=raw.maidens,
                wides=raw.wides,
                noballs=raw.noballs,
                balls_per_over=verified_bpo,
                calculation_version=self._calculation_version,
            )

        return PlayerBowlingAnalyticsRow(
            player_id=raw.player_id,
            player_source_id=raw.player_source_id,
            player_full_name=raw.player_full_name,
            is_super_over=raw.is_super_over,
            raw=raw,
            summary=summary,
            maidens=maidens,
            maidens_quality=maidens_quality,
            quality=general_quality,
        )

    def _to_fielding_row(
        self,
        raw: FieldingAggregateRow,
        *,
        ruleset_assessment: RulesetScopeAssessment,
        scope_excluded_super_over_deliveries: int = 0,
        missing_caught_fielder_rows: int = 0,
    ) -> PlayerFieldingAnalyticsRow:
        quality = map_fielding_row_quality(
            raw,
            provenance=ruleset_assessment.provenance,
            has_verified_ruleset=ruleset_assessment.has_verified_single_ruleset,
            scope_excluded_super_over_deliveries=scope_excluded_super_over_deliveries,
            missing_caught_fielder_rows=missing_caught_fielder_rows,
            mixed_ruleset_reason=_scope_ruleset_reason(ruleset_assessment),
        )
        return PlayerFieldingAnalyticsRow(
            player_id=raw.player_id,
            player_source_id=raw.player_source_id,
            player_full_name=raw.player_full_name,
            is_super_over=raw.is_super_over,
            raw=raw,
            quality=quality,
        )

    def get_match_analytics(
        self,
        session: Session,
        *,
        match_id: int | None = None,
        match_source_id: str | None = None,
        match_format: str | None = None,
        super_over_filter: SuperOverFilter = SuperOverFilter.INCLUDE,
        include_partnerships: bool = True,
        completion_overrides: Mapping[int, InningsCompletionState] | None = None,
    ) -> MatchAnalyticsResult | None:
        """
        Orchestrate complete match analytics: competition resolution, regulation
        vs. Super Over separation, batch partnership reconstruction, and player
        batting, bowling, and fielding summaries.
        """

        ctx = self._load_match_innings_context(
            session,
            match_id=match_id,
            match_source_id=match_source_id,
            match_format=match_format,
            super_over_filter=super_over_filter,
            include_partnerships=include_partnerships,
            completion_overrides=completion_overrides,
        )
        if ctx is None:
            return None

        if not ctx.innings_scopes:
            so_innings_excluded = 0
            if super_over_filter == SuperOverFilter.EXCLUDE:
                so_innings_excluded, _ = fetch_super_over_exclusion_counts(
                    session, ctx.innings_scope, role="innings"
                )
            match_quality = aggregate_match_quality(
                (),
                ruleset_assessment=ctx.ruleset_assessment,
                scope_excluded_super_over_deliveries=so_innings_excluded,
            )
            return MatchAnalyticsResult(
                match=ctx.match_row,
                regulation_innings=(),
                super_over_innings=(),
                batting_summaries=(),
                bowling_summaries=(),
                fielding_summaries=(),
                match_quality=match_quality,
                warnings=ctx.ruleset_assessment.warnings,
                provenance=ctx.ruleset_assessment.provenance,
            )

        innings_scope = ctx.innings_scope
        ruleset_assessment = ctx.ruleset_assessment

        batting_page = fetch_batting_aggregates_page(session, innings_scope)
        bowling_bpo = ruleset_assessment.verified_balls_per_over or 6
        bowling_page = fetch_bowling_aggregates_page(
            session, innings_scope, balls_per_over=bowling_bpo
        )
        fielding_page = fetch_fielding_aggregates_page(session, innings_scope)

        so_innings_excluded = 0
        so_bat_exclusions: dict[int, int] = {}
        so_bowl_exclusions: dict[int, int] = {}
        so_field_exclusions: dict[int, int] = {}
        if super_over_filter == SuperOverFilter.EXCLUDE:
            so_innings_excluded, _ = fetch_super_over_exclusion_counts(
                session, innings_scope, role="innings"
            )
            if so_innings_excluded > 0:
                if batting_page.rows:
                    _, so_bat_exclusions = fetch_super_over_exclusion_counts(
                        session,
                        innings_scope,
                        role="batting",
                        player_ids=[r.player_id for r in batting_page.rows],
                    )
                if bowling_page.rows:
                    _, so_bowl_exclusions = fetch_super_over_exclusion_counts(
                        session,
                        innings_scope,
                        role="bowling",
                        player_ids=[r.player_id for r in bowling_page.rows],
                    )
                if fielding_page.rows:
                    _, so_field_exclusions = fetch_super_over_exclusion_counts(
                        session,
                        innings_scope,
                        role="fielding",
                        player_ids=[r.player_id for r in fielding_page.rows],
                    )

        missing_caught_by_so = {
            False: sum(
                agg.caught_without_fielder_rows
                for agg in ctx.innings_aggs
                if not agg.is_super_over
            ),
            True: sum(
                agg.caught_without_fielder_rows
                for agg in ctx.innings_aggs
                if agg.is_super_over
            ),
        }

        extra_warnings: list[ServiceWarning] = []
        batting_summaries = tuple(
            self._to_batting_row(
                r,
                ruleset_assessment=ruleset_assessment,
                scope_excluded_super_over_deliveries=(
                    0 if r.is_super_over else so_bat_exclusions.get(r.player_id, 0)
                ),
                warnings_sink=extra_warnings,
            )
            for r in batting_page.rows
        )
        bowling_summaries = tuple(
            self._to_bowling_row(
                r,
                ruleset_assessment=ruleset_assessment,
                scope_excluded_super_over_deliveries=(
                    0 if r.is_super_over else so_bowl_exclusions.get(r.player_id, 0)
                ),
            )
            for r in bowling_page.rows
        )
        fielding_summaries = tuple(
            self._to_fielding_row(
                r,
                ruleset_assessment=ruleset_assessment,
                scope_excluded_super_over_deliveries=(
                    0 if r.is_super_over else so_field_exclusions.get(r.player_id, 0)
                ),
                missing_caught_fielder_rows=missing_caught_by_so.get(
                    r.is_super_over, 0
                ),
            )
            for r in fielding_page.rows
        )

        all_innings = (*ctx.regulation_innings, *ctx.super_over_innings)
        match_quality = aggregate_match_quality(
            all_innings,
            ruleset_assessment=ruleset_assessment,
            scope_excluded_super_over_deliveries=so_innings_excluded,
        )
        combined_warnings = _dedupe_warnings(
            (*ruleset_assessment.warnings, *ctx.innings_warnings, *extra_warnings)
        )

        return MatchAnalyticsResult(
            match=ctx.match_row,
            regulation_innings=ctx.regulation_innings,
            super_over_innings=ctx.super_over_innings,
            batting_summaries=batting_summaries,
            bowling_summaries=bowling_summaries,
            fielding_summaries=fielding_summaries,
            match_quality=match_quality,
            warnings=combined_warnings,
            provenance=ruleset_assessment.provenance,
        )

    def get_innings_analytics(
        self,
        session: Session,
        innings_id: int,
        *,
        match_format: str | None = None,
        include_partnerships: bool = True,
        completion_state: InningsCompletionState | None = None,
    ) -> InningsAnalyticsResult | None:
        """
        Orchestrate single-innings totals, wicket reconciliation, quality mapping,
        and optional partnership reconstruction without repeating innings-scope
        queries.
        """

        _require_positive_int(innings_id, "innings_id")
        validated_format = _validate_match_format(match_format)
        _validate_bool_flag(include_partnerships, "include_partnerships")
        if completion_state is not None and not isinstance(
            completion_state, InningsCompletionState
        ):
            raise ValueError(
                "completion_state must be an InningsCompletionState instance."
            )

        innings_scope = AnalyticsScope(
            innings_id=innings_id,
            super_over_filter=SuperOverFilter.INCLUDE,
        )
        innings_scopes = fetch_innings_scope(session, innings_scope)
        if not innings_scopes:
            return None

        innings_row = innings_scopes[0]
        match_rows = fetch_match_scope(
            session, AnalyticsScope(match_id=innings_row.match_id)
        )
        ruleset_assessment = self._assess_matches_ruleset(
            match_rows, match_format=validated_format
        )
        provenance = ruleset_assessment.provenance

        innings_aggs = fetch_innings_aggregates(session, innings_scope)
        agg = innings_aggs[0]

        partnerships: InningsPartnershipReconstruction | None = None
        if include_partnerships:
            if agg.has_empty_delivery_stream:
                partnerships = reconstruct_innings_partnerships(
                    (),
                    completion_state=completion_state or InningsCompletionState.UNKNOWN,
                    expected_innings_runs=agg.persisted_runs,
                    expected_wickets=agg.persisted_wickets,
                    calculation_version=self._calculation_version,
                )
            else:
                prep = prepare_innings_partnership_input_for_row(
                    session,
                    innings_row,
                    completion_state=completion_state,
                )
                partnerships = reconstruct_innings_partnerships(
                    prep.deliveries,
                    completion_state=prep.completion_state,
                    expected_innings_runs=prep.expected_innings_runs,
                    expected_wickets=prep.expected_wickets,
                    calculation_version=self._calculation_version,
                )

        quality_assessment = assess_innings_qualities(
            agg,
            partnerships,
            provenance=provenance,
        )
        combined_warnings = _dedupe_warnings(
            (*ruleset_assessment.warnings, *quality_assessment.warnings)
        )

        return InningsAnalyticsResult(
            scope=innings_row,
            aggregate=agg,
            reconciliation=quality_assessment.reconciliation,
            partnerships=partnerships,
            totals_quality=quality_assessment.totals_quality,
            partnership_runs_quality=quality_assessment.partnership_runs_quality,
            partnership_structure_quality=(
                quality_assessment.partnership_structure_quality
            ),
            wicket_reconciliation_quality=(
                quality_assessment.wicket_reconciliation_quality
            ),
            warnings=combined_warnings,
            provenance=provenance,
        )

    def get_match_partnerships(
        self,
        session: Session,
        *,
        match_id: int | None = None,
        match_source_id: str | None = None,
        match_format: str | None = None,
        super_over_filter: SuperOverFilter = SuperOverFilter.INCLUDE,
        completion_overrides: Mapping[int, InningsCompletionState] | None = None,
    ) -> MatchPartnershipsResult | None:
        """
        Orchestrate batch partnership reconstruction across all scoped innings of a
        match while keeping regulation and Super Over innings separate.
        """

        ctx = self._load_match_innings_context(
            session,
            match_id=match_id,
            match_source_id=match_source_id,
            match_format=match_format,
            super_over_filter=super_over_filter,
            include_partnerships=True,
            completion_overrides=completion_overrides,
        )
        if ctx is None:
            return None

        combined_warnings = _dedupe_warnings(
            (*ctx.ruleset_assessment.warnings, *ctx.innings_warnings)
        )
        return MatchPartnershipsResult(
            match=ctx.match_row,
            regulation_innings=ctx.regulation_innings,
            super_over_innings=ctx.super_over_innings,
            warnings=combined_warnings,
            provenance=ctx.ruleset_assessment.provenance,
        )

    def get_batting_stats(
        self,
        session: Session,
        scope: AnalyticsScope | None = None,
        *,
        match_format: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> BattingAnalyticsReport:
        """
        Orchestrate paginated player batting analytics using SQL-level pagination
        and strict canonical ``(player_id, is_super_over)`` separation.
        """

        if scope is not None and not isinstance(scope, AnalyticsScope):
            raise ValueError("scope must be an AnalyticsScope instance.")
        validated_format = _validate_match_format(match_format)
        _validate_pagination_args(limit, offset)

        effective_scope = scope if scope is not None else AnalyticsScope()
        ruleset_assessment, has_matches = self._resolve_scope_ruleset(
            session,
            effective_scope,
            match_format=validated_format,
            player_role="batting",
        )
        if not has_matches:
            so_empty_excluded = 0
            if effective_scope.super_over_filter == SuperOverFilter.EXCLUDE:
                so_empty_excluded, _ = fetch_super_over_exclusion_counts(
                    session, effective_scope, role="batting"
                )
            overall_quality = aggregate_report_quality(
                (),
                ruleset_assessment=ruleset_assessment,
                total_matching_rows=0,
                empty_reason="no_batting_records_in_scope",
                scope_excluded_count_when_empty=so_empty_excluded,
            )
            return BattingAnalyticsReport(
                scope=effective_scope,
                rows=(),
                page=PageInfo(limit=limit, offset=offset, total_count=0),
                overall_quality=overall_quality,
                warnings=ruleset_assessment.warnings,
                provenance=ruleset_assessment.provenance,
            )

        page = fetch_batting_aggregates_page(
            session, effective_scope, limit=limit, offset=offset
        )

        so_total_excluded = 0
        so_per_player: dict[int, int] = {}
        if effective_scope.super_over_filter == SuperOverFilter.EXCLUDE:
            so_total_excluded, so_per_player = fetch_super_over_exclusion_counts(
                session,
                effective_scope,
                role="batting",
                player_ids=[r.player_id for r in page.rows] if page.rows else None,
            )

        row_warnings: list[ServiceWarning] = []
        rows = tuple(
            self._to_batting_row(
                r,
                ruleset_assessment=ruleset_assessment,
                scope_excluded_super_over_deliveries=(
                    0 if r.is_super_over else so_per_player.get(r.player_id, 0)
                ),
                warnings_sink=row_warnings,
            )
            for r in page.rows
        )
        overall_quality: MetricQuality = aggregate_report_quality(
            [row.quality for row in rows],
            ruleset_assessment=ruleset_assessment,
            total_matching_rows=page.total_count,
            empty_reason="no_batting_records_in_scope",
            scope_excluded_count_when_empty=so_total_excluded,
        )
        combined_warnings = _dedupe_warnings(
            (*ruleset_assessment.warnings, *row_warnings)
        )
        return BattingAnalyticsReport(
            scope=effective_scope,
            rows=rows,
            page=PageInfo(
                limit=page.limit,
                offset=page.offset,
                total_count=page.total_count,
            ),
            overall_quality=overall_quality,
            warnings=combined_warnings,
            provenance=ruleset_assessment.provenance,
        )

    def get_bowling_stats(
        self,
        session: Session,
        scope: AnalyticsScope | None = None,
        *,
        match_format: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> BowlingAnalyticsReport:
        """
        Orchestrate paginated player bowling analytics, failing closed on overs,
        economy, and maidens when rulesets are unknown or mixed and keeping
        Super Over maidens withheld.
        """

        if scope is not None and not isinstance(scope, AnalyticsScope):
            raise ValueError("scope must be an AnalyticsScope instance.")
        validated_format = _validate_match_format(match_format)
        _validate_pagination_args(limit, offset)

        effective_scope = scope if scope is not None else AnalyticsScope()
        ruleset_assessment, has_matches = self._resolve_scope_ruleset(
            session,
            effective_scope,
            match_format=validated_format,
            player_role="bowling",
        )
        if not has_matches:
            so_empty_excluded = 0
            if effective_scope.super_over_filter == SuperOverFilter.EXCLUDE:
                so_empty_excluded, _ = fetch_super_over_exclusion_counts(
                    session, effective_scope, role="bowling"
                )
            overall_quality = aggregate_report_quality(
                (),
                ruleset_assessment=ruleset_assessment,
                total_matching_rows=0,
                empty_reason="no_bowling_records_in_scope",
                scope_excluded_count_when_empty=so_empty_excluded,
            )
            return BowlingAnalyticsReport(
                scope=effective_scope,
                rows=(),
                page=PageInfo(limit=limit, offset=offset, total_count=0),
                overall_quality=overall_quality,
                warnings=ruleset_assessment.warnings,
                provenance=ruleset_assessment.provenance,
            )

        bowling_bpo = ruleset_assessment.verified_balls_per_over or 6
        page = fetch_bowling_aggregates_page(
            session,
            effective_scope,
            balls_per_over=bowling_bpo,
            limit=limit,
            offset=offset,
        )

        so_total_excluded = 0
        so_per_player: dict[int, int] = {}
        if effective_scope.super_over_filter == SuperOverFilter.EXCLUDE:
            so_total_excluded, so_per_player = fetch_super_over_exclusion_counts(
                session,
                effective_scope,
                role="bowling",
                player_ids=[r.player_id for r in page.rows] if page.rows else None,
            )

        rows = tuple(
            self._to_bowling_row(
                r,
                ruleset_assessment=ruleset_assessment,
                scope_excluded_super_over_deliveries=(
                    0 if r.is_super_over else so_per_player.get(r.player_id, 0)
                ),
            )
            for r in page.rows
        )
        overall_quality = aggregate_report_quality(
            [row.quality for row in rows],
            ruleset_assessment=ruleset_assessment,
            total_matching_rows=page.total_count,
            empty_reason="no_bowling_records_in_scope",
            scope_excluded_count_when_empty=so_total_excluded,
        )
        return BowlingAnalyticsReport(
            scope=effective_scope,
            rows=rows,
            page=PageInfo(
                limit=page.limit,
                offset=page.offset,
                total_count=page.total_count,
            ),
            overall_quality=overall_quality,
            warnings=ruleset_assessment.warnings,
            provenance=ruleset_assessment.provenance,
        )

    def get_fielding_stats(
        self,
        session: Session,
        scope: AnalyticsScope | None = None,
        *,
        match_format: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> FieldingAnalyticsReport:
        """
        Orchestrate paginated player fielding analytics with shared run-out
        participation semantics preserved and missing caught-fielder attribution
        surfaced transparently.
        """

        if scope is not None and not isinstance(scope, AnalyticsScope):
            raise ValueError("scope must be an AnalyticsScope instance.")
        validated_format = _validate_match_format(match_format)
        _validate_pagination_args(limit, offset)

        effective_scope = scope if scope is not None else AnalyticsScope()
        ruleset_assessment, has_matches = self._resolve_scope_ruleset(
            session,
            effective_scope,
            match_format=validated_format,
            player_role="fielding",
        )
        if not has_matches:
            so_empty_excluded = 0
            if effective_scope.super_over_filter == SuperOverFilter.EXCLUDE:
                so_empty_excluded, _ = fetch_super_over_exclusion_counts(
                    session, effective_scope, role="fielding"
                )
            overall_quality = aggregate_report_quality(
                (),
                ruleset_assessment=ruleset_assessment,
                total_matching_rows=0,
                empty_reason="no_fielding_records_in_scope",
                scope_excluded_count_when_empty=so_empty_excluded,
            )
            return FieldingAnalyticsReport(
                scope=effective_scope,
                rows=(),
                page=PageInfo(limit=limit, offset=offset, total_count=0),
                overall_quality=overall_quality,
                warnings=ruleset_assessment.warnings,
                provenance=ruleset_assessment.provenance,
            )

        page = fetch_fielding_aggregates_page(
            session, effective_scope, limit=limit, offset=offset
        )

        so_total_excluded = 0
        so_per_player: dict[int, int] = {}
        if effective_scope.super_over_filter == SuperOverFilter.EXCLUDE:
            # Query full-scope SO exclusions without filtering to page.rows so
            # overall_quality.scope_excluded_count stays pagination-independent.
            so_total_excluded, so_per_player = fetch_super_over_exclusion_counts(
                session,
                effective_scope,
                role="fielding",
                player_ids=None,
            )

        scope_totals = fetch_fielding_scope_quality_totals(
            session, effective_scope
        )
        missing_caught_by_so: dict[bool, int] = {
            False: scope_totals.missing_caught_fielder_regulation,
            True: scope_totals.missing_caught_fielder_super_over,
        }
        total_missing_caught = scope_totals.total_missing_caught_fielder_rows
        extra_warnings: list[ServiceWarning] = []
        if total_missing_caught > 0:
            extra_warnings.append(
                ServiceWarning(
                    code="caught_wicket_missing_fielder_attribution",
                    message=(
                        f"{total_missing_caught} caught dismissal(s) in scope lack "
                        "persisted fielder records; caught-and-bowled credits "
                        "remain unaffected without fabricating missing fielders."
                    ),
                    context=(
                        ("caught_without_fielder_rows", total_missing_caught),
                    ),
                )
            )

        rows = tuple(
            self._to_fielding_row(
                r,
                ruleset_assessment=ruleset_assessment,
                scope_excluded_super_over_deliveries=(
                    0 if r.is_super_over else so_per_player.get(r.player_id, 0)
                ),
                missing_caught_fielder_rows=missing_caught_by_so.get(
                    r.is_super_over, 0
                ),
            )
            for r in page.rows
        )
        overall_quality = aggregate_report_quality(
            [row.quality for row in rows],
            ruleset_assessment=ruleset_assessment,
            total_matching_rows=page.total_count,
            empty_reason="no_fielding_records_in_scope",
            scope_excluded_count_when_empty=so_total_excluded,
            included_count_override=scope_totals.total_fielding_dismissals,
            excluded_count_override=total_missing_caught,
            scope_excluded_count_override=so_total_excluded,
            extra_exclusion_reasons=(
                ("caught_wicket_missing_fielder_attribution",)
                if total_missing_caught > 0
                else ()
            ),
        )
        combined_warnings = _dedupe_warnings(
            (*ruleset_assessment.warnings, *extra_warnings)
        )
        return FieldingAnalyticsReport(
            scope=effective_scope,
            rows=rows,
            page=PageInfo(
                limit=page.limit,
                offset=page.offset,
                total_count=page.total_count,
            ),
            overall_quality=overall_quality,
            warnings=combined_warnings,
            provenance=ruleset_assessment.provenance,
        )
