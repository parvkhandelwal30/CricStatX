from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.analytics.domain import (
    CALCULATION_VERSION,
    CompetitionRuleSet,
    InningsCompletionState,
    InningsPartnershipReconstruction,
    MetricAccuracy,
    MetricQuality,
    PartnershipWarningCode,
    SourceCompleteness,
)
from app.analytics.queries import (
    BattingAggregateRow,
    BowlingAggregateRow,
    FieldingAggregateRow,
    InningsAggregateRow,
)
from app.analytics.services.competition_resolver import CompetitionResolutionResult
from app.analytics.services.contracts import (
    AnalyticsProvenance,
    InningsAnalyticsResult,
    InningsReconciliationStatus,
    ServiceWarning,
)


@dataclass(slots=True, frozen=True)
class RulesetScopeAssessment:
    """Evaluated ruleset coverage and safe `balls_per_over` eligibility for a scope."""

    provenance: AnalyticsProvenance
    verified_balls_per_over: int | None
    has_verified_single_ruleset: bool
    warnings: tuple[ServiceWarning, ...]


@dataclass(slots=True, frozen=True)
class InningsQualityAssessment:
    """Separated quality descriptors and warnings for one innings."""

    reconciliation: InningsReconciliationStatus
    totals_quality: MetricQuality
    partnership_runs_quality: MetricQuality | None
    partnership_structure_quality: MetricQuality | None
    wicket_reconciliation_quality: MetricQuality
    warnings: tuple[ServiceWarning, ...]


def _ruleset_version_ref(
    ruleset_versions: tuple[str, ...],
) -> str | tuple[str, ...] | None:
    if not ruleset_versions:
        return None
    if len(ruleset_versions) == 1:
        return ruleset_versions[0]
    return ruleset_versions


def _dedupe_str_sequence(items: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _reconciliation_coverage(observed: int, expected: int) -> float:
    """
    Compute bounded reconciliation coverage in [0.0, 1.0].

    Preserves ``< 1.0`` whenever ``observed != expected`` (including when
    ``expected == 0`` with positive observations or ``observed > expected``)
    and ``> 0.0`` when positive observations exist alongside positive or zero
    expectations.
    """

    if observed == expected:
        return 1.0
    if observed <= 0:
        return 0.0
    if expected <= 0:
        # Positive observed evidence vs. zero persisted expectation cannot claim 1.0
        # or collapse to 0.0 when deliveries exist.
        return observed / (observed + abs(observed - expected))
    return min(observed, expected) / max(observed, expected)


def _scope_ruleset_reason(assessment: RulesetScopeAssessment) -> str:
    if (
        assessment.verified_balls_per_over is not None
        and len(assessment.provenance.ruleset_versions) > 1
    ):
        return "mixed_competition_rulesets"
    return "unverified_or_mixed_competition_ruleset"


def assess_ruleset_scope(
    resolutions: Sequence[CompetitionResolutionResult],
    *,
    calculation_version: str = CALCULATION_VERSION,
) -> RulesetScopeAssessment:
    """
    Aggregate competition/ruleset resolutions across all matches in scope.

    Official ruleset-dependent metrics (such as maidens and overs display) fail
    closed whenever any match lacks a verified ruleset or matches span mixed
    ``balls_per_over`` configurations. Mixed verified rulesets sharing the same
    ``balls_per_over`` retain mixed-ruleset provenance and never claim a single
    verified ruleset.
    """

    resolved_rulesets: list[CompetitionRuleSet] = []
    warnings: list[ServiceWarning] = []
    seen_conflict_keys: set[tuple[int, str]] = set()
    seen_failure_keys: set[tuple[int, str]] = set()

    for res in resolutions:
        for warn_code in res.warnings:
            key = (res.league_id, warn_code)
            if key not in seen_conflict_keys:
                seen_conflict_keys.add(key)
                warnings.append(
                    ServiceWarning(
                        code=warn_code,
                        message=(
                            f"Explicit format '{res.resolved_format}' differs from "
                            f"configured default for league '{res.league_name}'."
                        ),
                        context=(
                            ("league_id", res.league_id),
                            ("league_name", res.league_name),
                            ("resolved_format", res.resolved_format or ""),
                        ),
                    )
                )

        if res.ruleset is None:
            reason = res.failure_reason or "unverified_ruleset"
            key = (res.league_id, reason)
            if key not in seen_failure_keys:
                seen_failure_keys.add(key)
                warnings.append(
                    ServiceWarning(
                        code=reason,
                        message=(
                            f"Competition '{res.league_name}' (league_id={res.league_id}) "
                            f"could not resolve a verified ruleset ({reason}); official "
                            "ruleset-dependent metrics withheld."
                        ),
                        context=(
                            ("league_id", res.league_id),
                            ("league_name", res.league_name),
                        ),
                    )
                )
        else:
            resolved_rulesets.append(res.ruleset)

    ruleset_versions = tuple(sorted({r.ruleset_version for r in resolved_rulesets}))
    league_ids = tuple(sorted({r.league_id for r in resolutions}))
    distinct_formats = sorted(
        {r.resolved_format for r in resolutions if r.resolved_format is not None}
    )
    distinct_bpo = sorted({r.balls_per_over for r in resolved_rulesets})

    all_verified = len(resolutions) > 0 and len(resolved_rulesets) == len(resolutions)
    verified_balls_per_over: int | None = (
        distinct_bpo[0] if all_verified and len(distinct_bpo) == 1 else None
    )

    if len(distinct_bpo) > 1:
        warnings.append(
            ServiceWarning(
                code="mixed_ruleset_balls_per_over",
                message=(
                    f"Scoped matches use differing balls_per_over values {distinct_bpo}; "
                    "official overs and maiden metrics withheld."
                ),
            )
        )
    elif all_verified and len(ruleset_versions) > 1:
        warnings.append(
            ServiceWarning(
                code="mixed_competition_rulesets",
                message=(
                    "Scoped matches span multiple verified rulesets "
                    f"{ruleset_versions}; single-ruleset certainty is not claimed."
                ),
                context=(("ruleset_versions", ",".join(ruleset_versions)),),
            )
        )

    covers_official = all_verified and all(
        r.covers_official_playing_conditions for r in resolved_rulesets
    )
    powerplays_verified = all_verified and all(
        r.official_powerplays_verified for r in resolved_rulesets
    )

    provenance = AnalyticsProvenance(
        calculation_version=calculation_version,
        ruleset_versions=ruleset_versions,
        covers_official_playing_conditions=covers_official,
        official_powerplays_verified=powerplays_verified,
        league_ids=league_ids,
        match_format=distinct_formats[0] if len(distinct_formats) == 1 else None,
    )

    return RulesetScopeAssessment(
        provenance=provenance,
        verified_balls_per_over=verified_balls_per_over,
        has_verified_single_ruleset=all_verified and len(ruleset_versions) == 1,
        warnings=tuple(warnings),
    )


def build_reconciliation_status(
    agg: InningsAggregateRow,
) -> InningsReconciliationStatus:
    """Map P0.3 innings aggregate flags into immutable reconciliation status."""

    return InningsReconciliationStatus(
        runs_match_persisted=agg.runs_match_persisted,
        balls_match_persisted=agg.balls_match_persisted,
        wickets_match_actual_team=agg.wickets_match_actual_team,
        wickets_match_total_rows=agg.wickets_match_total_rows,
        persisted_wickets_reflects_retired_hurt=(
            agg.persisted_wickets_reflects_retired_hurt
        ),
        has_empty_delivery_stream=agg.has_empty_delivery_stream,
        component_mismatch_deliveries_count=(
            agg.component_mismatch_deliveries_count
        ),
        multi_wicket_deliveries_count=agg.multi_wicket_deliveries_count,
        caught_without_fielder_rows=agg.caught_without_fielder_rows,
    )


def _assess_innings_totals_quality(
    agg: InningsAggregateRow,
    *,
    ruleset_ref: str | tuple[str, ...] | None,
    calc_ver: str,
    warnings: list[ServiceWarning],
) -> MetricQuality:
    if not agg.persisted_reconciliation_applicable:
        if agg.component_mismatch_deliveries_count == 0:
            return MetricQuality(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=1.0,
                included_count=agg.deliveries_count,
                excluded_count=0,
                exclusion_reasons=(
                    "phase_window_persisted_innings_reconciliation_not_applicable",
                ),
                ruleset_version=ruleset_ref,
                calculation_version=calc_ver,
            )
        included = max(
            agg.deliveries_count - agg.component_mismatch_deliveries_count, 0
        )
        return MetricQuality(
            accuracy=MetricAccuracy.ESTIMATED,
            source_completeness=SourceCompleteness.PARTIAL,
            sample_coverage=included / max(agg.deliveries_count, 1),
            included_count=included,
            excluded_count=agg.component_mismatch_deliveries_count,
            exclusion_reasons=("delivery_runs_component_mismatch",),
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    if (
        agg.runs_match_persisted
        and agg.balls_match_persisted
        and agg.component_mismatch_deliveries_count == 0
    ):
        return MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=agg.deliveries_count,
            excluded_count=0,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    mismatch_reasons: list[str] = []
    if agg.component_mismatch_deliveries_count > 0:
        mismatch_reasons.append("delivery_runs_component_mismatch")
    if not agg.runs_match_persisted:
        mismatch_reasons.append("innings_runs_reconciliation_mismatch")
    if not agg.balls_match_persisted:
        mismatch_reasons.append("innings_balls_reconciliation_mismatch")

    warnings.append(
        ServiceWarning(
            code="innings_totals_reconciliation_mismatch",
            message=(
                "Observed delivery runs/balls do not reconcile with persisted "
                "innings totals."
            ),
            innings_id=agg.innings_id,
            match_id=agg.match_id,
            context=(
                ("persisted_runs", agg.persisted_runs),
                ("delivery_total_runs", agg.delivery_total_runs),
                ("persisted_balls", agg.persisted_balls),
                ("legal_balls", agg.legal_balls),
            ),
        )
    )

    included = max(
        agg.deliveries_count - agg.component_mismatch_deliveries_count, 0
    )
    delivery_cov = (
        included / max(agg.deliveries_count, 1)
        if agg.component_mismatch_deliveries_count > 0
        else 1.0
    )
    run_cov = (
        1.0
        if agg.runs_match_persisted
        else _reconciliation_coverage(agg.delivery_total_runs, agg.persisted_runs)
    )
    ball_cov = (
        1.0
        if agg.balls_match_persisted
        else _reconciliation_coverage(agg.legal_balls, agg.persisted_balls)
    )
    coverage = min(delivery_cov, run_cov, ball_cov)

    return MetricQuality(
        accuracy=MetricAccuracy.ESTIMATED,
        source_completeness=SourceCompleteness.PARTIAL,
        sample_coverage=coverage,
        included_count=included,
        excluded_count=agg.component_mismatch_deliveries_count,
        exclusion_reasons=tuple(mismatch_reasons),
        ruleset_version=ruleset_ref,
        calculation_version=calc_ver,
    )


def _assess_innings_wicket_quality(
    agg: InningsAggregateRow,
    *,
    ruleset_ref: str | tuple[str, ...] | None,
    calc_ver: str,
    warnings: list[ServiceWarning],
) -> MetricQuality:
    if agg.caught_without_fielder_rows > 0:
        warnings.append(
            ServiceWarning(
                code="caught_wicket_missing_fielder_attribution",
                message=(
                    f"{agg.caught_without_fielder_rows} caught dismissal(s) lack "
                    "persisted fielder records; caught-and-bowled bowler credits "
                    "remain preserved without fabricating missing fielders."
                ),
                innings_id=agg.innings_id,
                match_id=agg.match_id,
                context=(
                    ("caught_without_fielder_rows", agg.caught_without_fielder_rows),
                ),
            )
        )

    if agg.wickets_match_actual_team is None:
        return MetricQuality.withheld(
            exclusion_reasons=("phase_window_wicket_reconciliation_not_applicable",),
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=agg.deliveries_count,
            excluded_count=0,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    if agg.wickets_match_actual_team:
        return MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=agg.deliveries_count,
            excluded_count=0,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    if agg.persisted_wickets_reflects_retired_hurt:
        warnings.append(
            ServiceWarning(
                code="persisted_wickets_includes_retired_hurt",
                message=(
                    "Persisted innings.wickets includes retired-hurt rows while "
                    "analytical team wickets exclude retired hurt."
                ),
                innings_id=agg.innings_id,
                match_id=agg.match_id,
                context=(
                    ("persisted_wickets", agg.persisted_wickets),
                    ("actual_team_wickets", agg.actual_team_wickets),
                    ("retired_hurt_events", agg.retired_hurt_events),
                ),
            )
        )
        return MetricQuality.withheld(
            exclusion_reasons=("persisted_innings_wickets_includes_retired_hurt_rows",),
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=agg.deliveries_count,
            excluded_count=0,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    warnings.append(
        ServiceWarning(
            code="innings_wickets_reconciliation_mismatch",
            message=(
                "Persisted innings.wickets does not match reconstructed actual "
                "team wickets or total wicket rows."
            ),
            innings_id=agg.innings_id,
            match_id=agg.match_id,
            context=(
                ("persisted_wickets", agg.persisted_wickets),
                ("actual_team_wickets", agg.actual_team_wickets),
                ("total_wicket_rows", agg.total_wicket_rows),
            ),
        )
    )
    return MetricQuality.withheld(
        exclusion_reasons=("innings_wickets_reconciliation_mismatch",),
        source_completeness=SourceCompleteness.PARTIAL,
        sample_coverage=_reconciliation_coverage(
            agg.actual_team_wickets, agg.persisted_wickets
        ),
        included_count=agg.deliveries_count,
        excluded_count=0,
        ruleset_version=ruleset_ref,
        calculation_version=calc_ver,
    )


def _assess_partnership_runs_quality(
    agg: InningsAggregateRow,
    partnerships: InningsPartnershipReconstruction,
    *,
    ruleset_ref: str | tuple[str, ...] | None,
    calc_ver: str,
    warnings: list[ServiceWarning],
) -> MetricQuality:
    p_warning_codes = {w.code for w in partnerships.warnings}
    has_run_mismatch = (
        PartnershipWarningCode.DELIVERY_RUNS_COMPONENT_MISMATCH in p_warning_codes
        or PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH
        in p_warning_codes
        or partnerships.reconciliation_difference != 0
    )
    if not has_run_mismatch:
        return MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=agg.deliveries_count,
            excluded_count=0,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    warnings.append(
        ServiceWarning(
            code="partnership_runs_reconciliation_mismatch",
            message=(
                "Reconstructed partnership runs plus penalty runs do not "
                "reconcile with expected innings totals."
            ),
            innings_id=agg.innings_id,
            match_id=agg.match_id,
            context=(
                ("reconciliation_difference", partnerships.reconciliation_difference),
            ),
        )
    )

    observed_total = (
        partnerships.total_partnership_runs + partnerships.observed_penalty_runs
    )
    expected_total = (
        partnerships.expected_innings_runs
        if partnerships.expected_innings_runs is not None
        else partnerships.observed_delivery_runs
    )
    included = max(
        agg.deliveries_count - agg.component_mismatch_deliveries_count, 0
    )
    component_cov = included / max(agg.deliveries_count, 1)
    run_cov = _reconciliation_coverage(observed_total, expected_total)
    coverage = min(component_cov, run_cov)
    if coverage >= 1.0:
        # Never report 1.0 when component mismatch or expected-runs disagreement forced mismatch.
        coverage = (
            _reconciliation_coverage(
                partnerships.observed_delivery_runs, expected_total
            )
            if partnerships.observed_delivery_runs != expected_total
            else 0.99
        )

    reasons: list[str] = []
    if PartnershipWarningCode.DELIVERY_RUNS_COMPONENT_MISMATCH in p_warning_codes:
        reasons.append("delivery_runs_component_mismatch")
    if (
        PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH in p_warning_codes
        or partnerships.reconciliation_difference != 0
        or not reasons
    ):
        reasons.append("partnership_runs_reconciliation_mismatch")

    return MetricQuality.withheld(
        exclusion_reasons=tuple(reasons),
        source_completeness=SourceCompleteness.PARTIAL,
        sample_coverage=coverage,
        included_count=included,
        excluded_count=agg.component_mismatch_deliveries_count,
        ruleset_version=ruleset_ref,
        calculation_version=calc_ver,
    )


def _assess_partnership_structure_quality(
    agg: InningsAggregateRow,
    partnerships: InningsPartnershipReconstruction,
    *,
    ruleset_ref: str | tuple[str, ...] | None,
    calc_ver: str,
) -> MetricQuality:
    p_warning_codes = {w.code for w in partnerships.warnings}
    structure_reasons: list[str] = []
    if PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER in p_warning_codes:
        structure_reasons.append("ambiguous_multi_wicket_order")
    if PartnershipWarningCode.UNATTRIBUTED_PAIR_TRANSITION in p_warning_codes:
        structure_reasons.append("unattributed_pair_transition")
    if partnerships.completion_state == InningsCompletionState.INCOMPLETE:
        structure_reasons.append("incomplete_innings_input")
    elif partnerships.completion_state == InningsCompletionState.UNKNOWN:
        structure_reasons.append("unknown_innings_completion")
    if (
        PartnershipWarningCode.WICKETS_RECONCILIATION_MISMATCH in p_warning_codes
        and not agg.persisted_wickets_reflects_retired_hurt
    ):
        structure_reasons.append("innings_wickets_reconciliation_mismatch")

    if not structure_reasons and partnerships.reconciled:
        return MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=agg.deliveries_count,
            excluded_count=0,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    if not structure_reasons:
        structure_reasons.append("unreconciled_partnership_state")

    is_partial = (
        partnerships.completion_state == InningsCompletionState.INCOMPLETE
        or PartnershipWarningCode.UNATTRIBUTED_PAIR_TRANSITION in p_warning_codes
        or (
            PartnershipWarningCode.WICKETS_RECONCILIATION_MISMATCH in p_warning_codes
            and not agg.persisted_wickets_reflects_retired_hurt
        )
    )
    return MetricQuality(
        accuracy=MetricAccuracy.ESTIMATED,
        source_completeness=(
            SourceCompleteness.PARTIAL if is_partial else SourceCompleteness.COMPLETE
        ),
        sample_coverage=1.0 if not is_partial else 0.99,
        included_count=agg.deliveries_count,
        excluded_count=0,
        exclusion_reasons=tuple(structure_reasons),
        ruleset_version=ruleset_ref,
        calculation_version=calc_ver,
    )


def assess_innings_qualities(
    agg: InningsAggregateRow,
    partnerships: InningsPartnershipReconstruction | None,
    *,
    provenance: AnalyticsProvenance,
) -> InningsQualityAssessment:
    """
    Build separate quality dimensions for innings totals, partnership runs,
    partnership structure/chronology, and persisted wicket reconciliation
    without altering raw P0.2 reconstruction outputs.
    """

    reconciliation = build_reconciliation_status(agg)
    ruleset_ref = _ruleset_version_ref(provenance.ruleset_versions)
    calc_ver = provenance.calculation_version
    warnings: list[ServiceWarning] = []

    if agg.has_empty_delivery_stream:
        has_nonzero_persisted = (
            agg.persisted_runs > 0
            or agg.persisted_wickets > 0
            or agg.persisted_balls > 0
        )
        reason = (
            "empty_delivery_stream_with_nonzero_persisted_totals"
            if has_nonzero_persisted
            else "empty_delivery_stream"
        )
        excluded = max(agg.persisted_balls, 1) if has_nonzero_persisted else 0
        warnings.append(
            ServiceWarning(
                code=reason,
                message=(
                    "Innings has no persisted delivery rows; completion cannot be "
                    "assumed from an empty stream."
                ),
                innings_id=agg.innings_id,
                match_id=agg.match_id,
            )
        )
        empty_quality = MetricQuality.withheld(
            exclusion_reasons=(reason,),
            source_completeness=SourceCompleteness.MISSING,
            sample_coverage=0.0,
            included_count=0,
            excluded_count=excluded,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )
        return InningsQualityAssessment(
            reconciliation=reconciliation,
            totals_quality=empty_quality,
            partnership_runs_quality=(
                empty_quality if partnerships is not None else None
            ),
            partnership_structure_quality=(
                empty_quality if partnerships is not None else None
            ),
            wicket_reconciliation_quality=empty_quality,
            warnings=tuple(warnings),
        )

    totals_quality = _assess_innings_totals_quality(
        agg, ruleset_ref=ruleset_ref, calc_ver=calc_ver, warnings=warnings
    )
    wicket_reconciliation_quality = _assess_innings_wicket_quality(
        agg, ruleset_ref=ruleset_ref, calc_ver=calc_ver, warnings=warnings
    )

    if partnerships is None:
        return InningsQualityAssessment(
            reconciliation=reconciliation,
            totals_quality=totals_quality,
            partnership_runs_quality=None,
            partnership_structure_quality=None,
            wicket_reconciliation_quality=wicket_reconciliation_quality,
            warnings=tuple(warnings),
        )

    partnership_runs_quality = _assess_partnership_runs_quality(
        agg,
        partnerships,
        ruleset_ref=ruleset_ref,
        calc_ver=calc_ver,
        warnings=warnings,
    )
    partnership_structure_quality = _assess_partnership_structure_quality(
        agg,
        partnerships,
        ruleset_ref=ruleset_ref,
        calc_ver=calc_ver,
    )

    return InningsQualityAssessment(
        reconciliation=reconciliation,
        totals_quality=totals_quality,
        partnership_runs_quality=partnership_runs_quality,
        partnership_structure_quality=partnership_structure_quality,
        wicket_reconciliation_quality=wicket_reconciliation_quality,
        warnings=tuple(warnings),
    )


def map_batting_row_quality(
    raw: BattingAggregateRow,
    *,
    provenance: AnalyticsProvenance,
    has_verified_ruleset: bool,
    scope_excluded_super_over_deliveries: int = 0,
    mixed_ruleset_reason: str = "unverified_or_mixed_competition_ruleset",
) -> MetricQuality:
    """
    Map a player batting aggregate into ``MetricQuality``, explicitly handling
    off-crease dismissals where terminal outcomes exceed observed innings and
    preserving Super Over scope exclusions separately from missing data.
    """

    ruleset_ref = _ruleset_version_ref(provenance.ruleset_versions)
    reasons: list[str] = []
    if not has_verified_ruleset:
        reasons.append(mixed_ruleset_reason)

    terminal_outcomes = (
        raw.ordinary_dismissals
        + raw.retired_outs
        + raw.retired_hurt_not_outs_observed
        + raw.ordinary_not_outs_observed
    )
    has_unobserved_participation = (
        terminal_outcomes > raw.innings_batted_observed
        or raw.retired_hurt_not_outs_observed > raw.retired_hurt_events
    )
    if has_unobserved_participation:
        reasons.append("off_crease_dismissal_without_delivery_participation")
        if raw.innings_batted_observed == 0:
            included_count = 0
            excluded_count = max(terminal_outcomes, 1)
            coverage = 0.0
        else:
            included_count = raw.balls_faced
            excluded_count = max(terminal_outcomes - raw.innings_batted_observed, 1)
            coverage = min(
                0.99,
                raw.innings_batted_observed / max(terminal_outcomes, 1),
            )
        return MetricQuality(
            accuracy=MetricAccuracy.ESTIMATED,
            source_completeness=SourceCompleteness.PARTIAL,
            sample_coverage=coverage,
            included_count=included_count,
            excluded_count=excluded_count,
            scope_excluded_count=scope_excluded_super_over_deliveries,
            exclusion_reasons=tuple(reasons),
            ruleset_version=ruleset_ref,
            calculation_version=provenance.calculation_version,
        )

    return MetricQuality(
        accuracy=(
            MetricAccuracy.EXACT
            if has_verified_ruleset
            else MetricAccuracy.ESTIMATED
        ),
        source_completeness=SourceCompleteness.COMPLETE,
        sample_coverage=1.0,
        included_count=raw.balls_faced,
        excluded_count=0,
        scope_excluded_count=scope_excluded_super_over_deliveries,
        exclusion_reasons=tuple(reasons),
        ruleset_version=ruleset_ref,
        calculation_version=provenance.calculation_version,
    )


def map_bowling_row_qualities(
    raw: BowlingAggregateRow,
    *,
    provenance: AnalyticsProvenance,
    verified_balls_per_over: int | None,
    has_verified_single_ruleset: bool = True,
    scope_excluded_super_over_deliveries: int = 0,
    mixed_ruleset_reason: str = "mixed_competition_rulesets",
) -> tuple[MetricQuality, MetricQuality]:
    """
    Return ``(general_quality, maidens_quality)`` for a player bowling row.

    Fails closed by withholding ``maidens_quality`` and general overs/economy
    whenever rulesets are unknown or have differing ``balls_per_over``,
    downgrades to ``ESTIMATED`` under mixed compatible rulesets, and keeps
    Super Over maidens withheld.
    """

    ruleset_ref = _ruleset_version_ref(provenance.ruleset_versions)
    calc_ver = provenance.calculation_version

    if verified_balls_per_over is None:
        maidens_quality = MetricQuality.withheld(
            exclusion_reasons=("unverified_or_mixed_ruleset_for_maidens",),
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=raw.legal_balls,
            excluded_count=0,
            scope_excluded_count=(
                raw.deliveries_bowled
                if raw.is_super_over
                else scope_excluded_super_over_deliveries
            ),
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )
        general_quality = MetricQuality.withheld(
            exclusion_reasons=("unverified_or_mixed_ruleset_overs_and_economy_withheld",),
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=raw.deliveries_bowled,
            excluded_count=0,
            scope_excluded_count=scope_excluded_super_over_deliveries,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )
        return general_quality, maidens_quality

    mixed_reasons: tuple[str, ...] = (
        () if has_verified_single_ruleset else (mixed_ruleset_reason,)
    )
    row_accuracy = (
        MetricAccuracy.EXACT if has_verified_single_ruleset else MetricAccuracy.ESTIMATED
    )

    general_quality = MetricQuality(
        accuracy=row_accuracy,
        source_completeness=SourceCompleteness.COMPLETE,
        sample_coverage=1.0,
        included_count=raw.deliveries_bowled,
        excluded_count=0,
        scope_excluded_count=scope_excluded_super_over_deliveries,
        exclusion_reasons=mixed_reasons,
        ruleset_version=ruleset_ref,
        calculation_version=calc_ver,
    )

    if raw.is_super_over:
        maidens_quality = MetricQuality.withheld(
            exclusion_reasons=("maidens_not_applicable_to_super_overs",),
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=raw.legal_balls,
            excluded_count=0,
            scope_excluded_count=raw.deliveries_bowled,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )
    else:
        maidens_quality = MetricQuality(
            accuracy=row_accuracy,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=raw.legal_balls,
            excluded_count=0,
            scope_excluded_count=scope_excluded_super_over_deliveries,
            exclusion_reasons=mixed_reasons,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    return general_quality, maidens_quality


def map_fielding_row_quality(
    raw: FieldingAggregateRow,
    *,
    provenance: AnalyticsProvenance,
    has_verified_ruleset: bool,
    scope_excluded_super_over_deliveries: int = 0,
    missing_caught_fielder_rows: int = 0,
    mixed_ruleset_reason: str = "unverified_or_mixed_competition_ruleset",
) -> MetricQuality:
    """
    Map a player fielding aggregate into ``MetricQuality`` without fabricating
    substitute-fielder flags or exclusive run-out credit, and downgrading when
    caught wickets in the same scope lack fielder attribution.
    """

    if isinstance(missing_caught_fielder_rows, bool) or missing_caught_fielder_rows < 0:
        raise ValueError("missing_caught_fielder_rows must be a non-negative integer.")

    ruleset_ref = _ruleset_version_ref(provenance.ruleset_versions)
    reasons: list[str] = []
    if not has_verified_ruleset:
        reasons.append(mixed_ruleset_reason)

    if missing_caught_fielder_rows > 0:
        reasons.append("caught_wicket_missing_fielder_attribution")
        included = raw.total_fielding_dismissals
        total = included + missing_caught_fielder_rows
        return MetricQuality(
            accuracy=MetricAccuracy.ESTIMATED,
            source_completeness=SourceCompleteness.PARTIAL,
            sample_coverage=included / total if total > 0 else 0.0,
            included_count=included,
            excluded_count=missing_caught_fielder_rows,
            scope_excluded_count=scope_excluded_super_over_deliveries,
            exclusion_reasons=tuple(reasons),
            ruleset_version=ruleset_ref,
            calculation_version=provenance.calculation_version,
        )

    return MetricQuality(
        accuracy=(
            MetricAccuracy.EXACT
            if has_verified_ruleset
            else MetricAccuracy.ESTIMATED
        ),
        source_completeness=SourceCompleteness.COMPLETE,
        sample_coverage=1.0,
        included_count=raw.total_fielding_dismissals,
        excluded_count=0,
        scope_excluded_count=scope_excluded_super_over_deliveries,
        exclusion_reasons=tuple(reasons),
        ruleset_version=ruleset_ref,
        calculation_version=provenance.calculation_version,
    )


def aggregate_match_quality(
    innings_results: Sequence[InningsAnalyticsResult],
    *,
    ruleset_assessment: RulesetScopeAssessment,
    scope_excluded_super_over_deliveries: int = 0,
) -> MetricQuality:
    """
    Aggregate innings-level quality dimensions into a conservative match-level
    ``MetricQuality`` with delivery-weighted coverage, preserving WITHHELD
    innings signals and never using min() across unrelated dimensions.
    """

    provenance = ruleset_assessment.provenance
    ruleset_ref = _ruleset_version_ref(provenance.ruleset_versions)
    calc_ver = provenance.calculation_version

    if not innings_results:
        return MetricQuality.withheld(
            exclusion_reasons=("no_innings_in_scope",),
            source_completeness=SourceCompleteness.MISSING,
            sample_coverage=0.0,
            included_count=0,
            excluded_count=0,
            scope_excluded_count=scope_excluded_super_over_deliveries,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    included = sum(r.totals_quality.included_count for r in innings_results)
    excluded = sum(r.totals_quality.excluded_count for r in innings_results)

    dimensions: list[MetricQuality] = []
    reasons: list[str] = []
    if not ruleset_assessment.has_verified_single_ruleset:
        ruleset_codes = [w.code for w in ruleset_assessment.warnings]
        reasons.extend(ruleset_codes or ["unverified_or_mixed_competition_ruleset"])

    for result in innings_results:
        dimensions.append(result.totals_quality)
        dimensions.append(result.wicket_reconciliation_quality)
        if result.partnership_runs_quality is not None:
            dimensions.append(result.partnership_runs_quality)
        if result.partnership_structure_quality is not None:
            dimensions.append(result.partnership_structure_quality)

    for q in dimensions:
        reasons.extend(q.exclusion_reasons)
    deduped_reasons = _dedupe_str_sequence(reasons)

    if included == 0 and all(
        r.aggregate.has_empty_delivery_stream for r in innings_results
    ):
        return MetricQuality.withheld(
            exclusion_reasons=deduped_reasons or ("empty_delivery_stream",),
            source_completeness=SourceCompleteness.MISSING,
            sample_coverage=0.0,
            included_count=0,
            excluded_count=excluded,
            scope_excluded_count=scope_excluded_super_over_deliveries,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    if (
        ruleset_assessment.has_verified_single_ruleset
        and all(q.accuracy == MetricAccuracy.EXACT for q in dimensions)
        and not deduped_reasons
    ):
        return MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=included,
            excluded_count=excluded,
            scope_excluded_count=scope_excluded_super_over_deliveries,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    accuracy = (
        MetricAccuracy.WITHHELD
        if all(r.totals_quality.accuracy == MetricAccuracy.WITHHELD for r in innings_results)
        else MetricAccuracy.ESTIMATED
    )
    is_complete = (
        all(q.source_completeness == SourceCompleteness.COMPLETE for q in dimensions)
        and excluded == 0
    )
    completeness = (
        SourceCompleteness.COMPLETE if is_complete else SourceCompleteness.PARTIAL
    )

    if is_complete:
        coverage = 1.0
    else:
        # Weight totals coverage across innings by observed + excluded deliveries so
        # one empty/mismatched innings degrades match coverage proportionally rather
        # than collapsing positive included deliveries to 0.0 via unrelated min().
        weighted_sum = 0.0
        total_weight = 0
        for r in innings_results:
            weight = max(
                r.totals_quality.included_count + r.totals_quality.excluded_count,
                1,
            )
            innings_cov = r.totals_quality.sample_coverage
            if r.partnership_runs_quality is not None:
                innings_cov = min(innings_cov, r.partnership_runs_quality.sample_coverage)
            weighted_sum += innings_cov * weight
            total_weight += weight
        coverage = weighted_sum / total_weight if total_weight > 0 else 0.0
        if included > 0 and coverage == 0.0:
            # Guard: positive included observations with partial evidence should
            # only happen cleanly if every observed delivery failed component checks.
            coverage = min(0.99, included / max(included + excluded, 1)) if excluded > 0 else coverage

    return MetricQuality(
        accuracy=accuracy,
        source_completeness=completeness,
        sample_coverage=coverage,
        included_count=included,
        excluded_count=excluded,
        scope_excluded_count=scope_excluded_super_over_deliveries,
        exclusion_reasons=deduped_reasons,
        ruleset_version=ruleset_ref,
        calculation_version=calc_ver,
    )


def aggregate_report_quality(
    row_qualities: Sequence[MetricQuality],
    *,
    ruleset_assessment: RulesetScopeAssessment,
    total_matching_rows: int,
    empty_reason: str = "no_matching_records_in_scope",
    scope_excluded_count_when_empty: int = 0,
    included_count_override: int | None = None,
    excluded_count_override: int | None = None,
    scope_excluded_count_override: int | None = None,
    extra_exclusion_reasons: Sequence[str] = (),
) -> MetricQuality:
    """
    Aggregate row-level ``MetricQuality`` values into a paginated report
    ``overall_quality`` descriptor agreeing consistently with row classifications
    and optional full-scope totals independent of pagination slicing.
    """

    for name, val in (
        ("included_count_override", included_count_override),
        ("excluded_count_override", excluded_count_override),
        ("scope_excluded_count_override", scope_excluded_count_override),
    ):
        if val is not None and (
            isinstance(val, bool) or not isinstance(val, int) or val < 0
        ):
            raise ValueError(f"{name} must be a non-negative integer.")

    provenance = ruleset_assessment.provenance
    ruleset_ref = _ruleset_version_ref(provenance.ruleset_versions)
    calc_ver = provenance.calculation_version

    if not row_qualities:
        if total_matching_rows == 0:
            return MetricQuality.withheld(
                exclusion_reasons=(empty_reason,),
                source_completeness=SourceCompleteness.MISSING,
                sample_coverage=0.0,
                included_count=0,
                excluded_count=0,
                scope_excluded_count=scope_excluded_count_when_empty,
                ruleset_version=ruleset_ref,
                calculation_version=calc_ver,
            )
        included = included_count_override if included_count_override is not None else 0
        excluded = excluded_count_override if excluded_count_override is not None else 0
        scope_excluded = (
            scope_excluded_count_override
            if scope_excluded_count_override is not None
            else scope_excluded_count_when_empty
        )
        past_end_reasons: list[str] = ["pagination_offset_past_total_count"]
        if (
            not ruleset_assessment.has_verified_single_ruleset
            or ruleset_assessment.verified_balls_per_over is None
        ):
            ruleset_codes = [w.code for w in ruleset_assessment.warnings]
            past_end_reasons.extend(
                ruleset_codes or ["unverified_or_mixed_competition_ruleset"]
            )
        past_end_reasons.extend(extra_exclusion_reasons)
        past_end_completeness = (
            SourceCompleteness.PARTIAL if excluded > 0 else SourceCompleteness.COMPLETE
        )
        total_obs = included + excluded
        past_end_coverage = (
            (included / total_obs if total_obs > 0 else 0.0)
            if excluded > 0
            else 1.0
        )
        return MetricQuality.withheld(
            exclusion_reasons=_dedupe_str_sequence(past_end_reasons),
            source_completeness=past_end_completeness,
            sample_coverage=past_end_coverage,
            included_count=included,
            excluded_count=excluded,
            scope_excluded_count=scope_excluded,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    included = (
        included_count_override
        if included_count_override is not None
        else sum(q.included_count for q in row_qualities)
    )
    excluded = (
        excluded_count_override
        if excluded_count_override is not None
        else sum(q.excluded_count for q in row_qualities)
    )
    scope_excluded = (
        scope_excluded_count_override
        if scope_excluded_count_override is not None
        else sum(q.scope_excluded_count for q in row_qualities)
    )

    reasons: list[str] = []
    if (
        not ruleset_assessment.has_verified_single_ruleset
        or ruleset_assessment.verified_balls_per_over is None
    ):
        ruleset_codes = [w.code for w in ruleset_assessment.warnings]
        reasons.extend(ruleset_codes or ["unverified_or_mixed_competition_ruleset"])
    reasons.extend(extra_exclusion_reasons)
    for q in row_qualities:
        reasons.extend(q.exclusion_reasons)
    deduped_reasons = _dedupe_str_sequence(reasons)

    if (
        ruleset_assessment.has_verified_single_ruleset
        and all(q.accuracy == MetricAccuracy.EXACT for q in row_qualities)
        and excluded == 0
        and not deduped_reasons
    ):
        return MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=included,
            excluded_count=excluded,
            scope_excluded_count=scope_excluded,
            ruleset_version=ruleset_ref,
            calculation_version=calc_ver,
        )

    accuracy = (
        MetricAccuracy.WITHHELD
        if all(q.accuracy == MetricAccuracy.WITHHELD for q in row_qualities)
        else MetricAccuracy.ESTIMATED
    )
    is_complete = (
        all(q.source_completeness == SourceCompleteness.COMPLETE for q in row_qualities)
        and excluded == 0
    )
    completeness = (
        SourceCompleteness.COMPLETE if is_complete else SourceCompleteness.PARTIAL
    )
    if is_complete:
        coverage = 1.0
    else:
        total_obs = included + excluded
        if total_obs > 0 and excluded > 0:
            coverage = included / total_obs
        else:
            coverage = sum(q.sample_coverage for q in row_qualities) / len(row_qualities)

    return MetricQuality(
        accuracy=accuracy,
        source_completeness=completeness,
        sample_coverage=coverage,
        included_count=included,
        excluded_count=excluded,
        scope_excluded_count=scope_excluded,
        exclusion_reasons=deduped_reasons,
        ruleset_version=ruleset_ref,
        calculation_version=calc_ver,
    )
