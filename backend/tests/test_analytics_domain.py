from __future__ import annotations

from datetime import date
import math
import sys
import unittest

from app.analytics.domain import (
    CALCULATION_VERSION,
    CURRENT_CALCULATION_VERSION,
    CalculationVersionInfo,
    CompetitionRuleSet,
    INITIAL_CALCULATION_VERSION,
    IPL_CANONICAL_LEAGUE_ID,
    IPL_T20_STRUCTURAL_RULESET,
    MetricAccuracy,
    MetricQuality,
    PhaseDefinition,
    SourceCompleteness,
    TiePolicy,
    compute_batting_summary,
    compute_bowling_summary,
    compute_decided_win_pct,
    format_overs_display,
    get_calculation_version,
    overs_to_decimal,
    resolve_ruleset,
    safe_divide,
)


class StageP01AnalyticsDomainTests(unittest.TestCase):
    """Focused pure-domain unit tests for Milestone 2 Stage P0.1."""

    def test_pure_domain_modules_do_not_import_orm_or_fastapi(self) -> None:
        loaded_domain_modules = {
            name: mod
            for name, mod in sys.modules.items()
            if name.startswith("app.analytics.domain") and mod is not None
        }
        self.assertGreaterEqual(len(loaded_domain_modules), 5)
        # Verify domain modules themselves declare zero sqlalchemy/fastapi dependencies.
        for mod in loaded_domain_modules.values():
            mod_file = getattr(mod, "__file__", None)
            if mod_file and mod_file.endswith(".py"):
                with open(mod_file, encoding="utf-8") as handle:
                    src = handle.read()
                self.assertNotIn("sqlalchemy", src)
                self.assertNotIn("fastapi", src)

    def test_calculation_version_consistency_and_validation(self) -> None:
        self.assertEqual(INITIAL_CALCULATION_VERSION, "0.1.0")
        self.assertEqual(CALCULATION_VERSION, "0.1.0")
        self.assertEqual(get_calculation_version(), "0.1.0")
        self.assertEqual(CURRENT_CALCULATION_VERSION.version, "0.1.0")
        self.assertEqual(
            (
                CURRENT_CALCULATION_VERSION.major,
                CURRENT_CALCULATION_VERSION.minor,
                CURRENT_CALCULATION_VERSION.patch,
            ),
            (0, 1, 0),
        )

        for bad_version in ("1.0", "1.0.0.1", "a.b.c", "-1.0.0", ""):
            with self.assertRaises(ValueError):
                CalculationVersionInfo.parse(bad_version)

        quality = MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=10,
            excluded_count=0,
        )
        self.assertEqual(quality.calculation_version, "0.1.0")

    def test_canonical_league_id_ruleset_resolution_and_structural_limits(
        self,
    ) -> None:
        for year in (2008, 2016, 2020, 2026):
            ruleset = resolve_ruleset(
                IPL_CANONICAL_LEAGUE_ID,
                "T20",
                year,
                date(year, 4, 18),
            )
            self.assertIsNotNone(ruleset)
            assert ruleset is not None
            self.assertEqual(ruleset, IPL_T20_STRUCTURAL_RULESET)
            self.assertEqual(ruleset.ruleset_version, "ipl-t20-structural-v1")
            self.assertEqual(ruleset.balls_per_over, 6)
            self.assertEqual(ruleset.default_max_overs, 20)
            self.assertFalse(ruleset.covers_official_playing_conditions)
            self.assertFalse(ruleset.official_powerplays_verified)
            self.assertEqual(ruleset.version_info().ruleset_version, "ipl-t20-structural-v1")

        # Case-insensitive format match for explicit non-empty format.
        self.assertIsNotNone(resolve_ruleset(IPL_CANONICAL_LEAGUE_ID, " t20 ", 2024))

    def test_unsupported_league_format_and_unknown_ruleset_do_not_default_to_ipl(
        self,
    ) -> None:
        self.assertIsNone(resolve_ruleset(99, "T20", 2024))
        self.assertIsNone(resolve_ruleset(0, "T20", 2024))
        self.assertIsNone(resolve_ruleset(IPL_CANONICAL_LEAGUE_ID, None, 2024))
        self.assertIsNone(resolve_ruleset(IPL_CANONICAL_LEAGUE_ID, "", 2024))
        self.assertIsNone(resolve_ruleset(IPL_CANONICAL_LEAGUE_ID, "ODI", 2024))
        self.assertIsNone(resolve_ruleset(IPL_CANONICAL_LEAGUE_ID, "Test", 2024))
        self.assertIsNone(resolve_ruleset(IPL_CANONICAL_LEAGUE_ID, "T20", 2007))

        # Date-bounded custom rulesets resolve deterministically and reject overlap.
        r1 = CompetitionRuleSet(
            ruleset_version="custom-v1",
            league_id=42,
            match_format="T20",
            effective_from_year=2022,
            effective_to_year=2023,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition("pp", 0, 5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="Verified test rules v1",
            effective_from_date=date(2022, 1, 1),
            effective_to_date=date(2023, 12, 31),
        )
        r2_overlap = CompetitionRuleSet(
            ruleset_version="custom-v2",
            league_id=42,
            match_format="T20",
            effective_from_year=2023,
            effective_to_year=2025,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition("pp", 0, 5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="Verified test rules v2",
        )
        self.assertEqual(
            resolve_ruleset(42, "T20", 2022, date(2022, 5, 1), rulesets=(r1, r2_overlap)),
            r1,
        )
        with self.assertRaises(ValueError):
            resolve_ruleset(42, "T20", 2023, date(2023, 5, 1), rulesets=(r1, r2_overlap))

    def test_six_ball_over_formatting_and_decimal_conversion(self) -> None:
        self.assertEqual(format_overs_display(0), "0.0")
        self.assertEqual(overs_to_decimal(0), 0.0)
        self.assertEqual(format_overs_display(6), "1.0")
        self.assertEqual(overs_to_decimal(6), 1.0)
        self.assertEqual(format_overs_display(63), "10.3")
        self.assertEqual(overs_to_decimal(63), 10.5)
        self.assertEqual(format_overs_display(120), "20.0")
        self.assertEqual(format_overs_display(17, balls_per_over=5), "3.2")

        with self.assertRaises(ValueError):
            format_overs_display(-1)
        with self.assertRaises(ValueError):
            format_overs_display(6, balls_per_over=0)

    def test_safe_divide_zero_denominator_and_validation(self) -> None:
        self.assertIsNone(safe_divide(100, 0))
        self.assertIsNone(safe_divide(100, 0, scale=100.0))
        self.assertEqual(safe_divide(45, 30, scale=100.0), 150.0)
        with self.assertRaises(ValueError):
            safe_divide(10, -1)
        with self.assertRaises(ValueError):
            safe_divide(True, 1)  # type: ignore[arg-type]

    def test_batting_summary_average_strike_rate_and_participation(self) -> None:
        # Normal dismissed + retired out in average; retired hurt excluded from dismissals.
        summary = compute_batting_summary(
            innings_batted_observed=10,
            runs=330,
            balls_faced=220,
            ordinary_dismissals=5,
            retired_outs=1,
            retired_hurt_events=2,
            retired_hurt_not_outs=1,
            ordinary_not_outs_observed=3,
        )
        self.assertEqual(summary.dismissals, 6)
        self.assertAlmostEqual(summary.average or 0.0, 55.0)
        self.assertAlmostEqual(summary.strike_rate or 0.0, 150.0)
        self.assertEqual(summary.calculation_version, "0.1.0")

        # Zero dismissals and zero balls faced produce None safely.
        unout = compute_batting_summary(
            innings_batted_observed=2,
            runs=42,
            balls_faced=28,
            ordinary_dismissals=0,
            retired_outs=0,
            retired_hurt_events=1,
            retired_hurt_not_outs=1,
            ordinary_not_outs_observed=1,
        )
        self.assertEqual(unout.dismissals, 0)
        self.assertIsNone(unout.average)
        self.assertAlmostEqual(unout.strike_rate or 0.0, 150.0)

        zero_balls = compute_batting_summary(
            innings_batted_observed=1,
            runs=0,
            balls_faced=0,
            ordinary_dismissals=0,
            ordinary_not_outs_observed=1,
        )
        self.assertIsNone(zero_balls.average)
        self.assertIsNone(zero_balls.strike_rate)

        with self.assertRaises(ValueError):
            compute_batting_summary(
                innings_batted_observed=1,
                runs=10,
                balls_faced=5,
                ordinary_dismissals=0,
                retired_hurt_events=0,
                retired_hurt_not_outs=1,
            )

    def test_bowling_summary_economy_average_and_strike_rate(self) -> None:
        spell = compute_bowling_summary(
            runs_conceded=84,
            legal_balls=63,
            wickets=4,
            maidens=1,
            wides=3,
            noballs=1,
        )
        self.assertEqual(spell.overs_display, "10.3")
        self.assertEqual(spell.overs_decimal, 10.5)
        self.assertAlmostEqual(spell.economy or 0.0, 8.0)
        self.assertAlmostEqual(spell.average or 0.0, 21.0)
        self.assertAlmostEqual(spell.strike_rate or 0.0, 15.75)
        self.assertEqual(spell.calculation_version, "0.1.0")

        wicketless = compute_bowling_summary(
            runs_conceded=24,
            legal_balls=24,
            wickets=0,
        )
        self.assertAlmostEqual(wicketless.economy or 0.0, 6.0)
        self.assertIsNone(wicketless.average)
        self.assertIsNone(wicketless.strike_rate)

        unbowled = compute_bowling_summary(
            runs_conceded=2,
            legal_balls=0,
            wickets=0,
            wides=2,
        )
        self.assertEqual(unbowled.overs_display, "0.0")
        self.assertIsNone(unbowled.economy)
        self.assertIsNone(unbowled.average)
        self.assertIsNone(unbowled.strike_rate)

    def test_decided_win_pct_unresolved_ties_and_no_results(self) -> None:
        # Unresolved ties and no-results must never be treated as losses.
        decided = compute_decided_win_pct(
            wins_ordinary=8,
            losses_ordinary=4,
            super_over_ties_won=2,
            super_over_ties_lost=2,
            unresolved_ties=3,
            no_results=2,
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
        )
        self.assertEqual(decided.matches_played, 21)
        self.assertEqual(decided.decided_matches, 16)
        self.assertAlmostEqual(decided.win_pct or 0.0, 62.5)

        split_half = compute_decided_win_pct(
            wins_ordinary=8,
            losses_ordinary=4,
            super_over_ties_won=2,
            super_over_ties_lost=2,
            unresolved_ties=2,
            no_results=2,
            tie_policy=TiePolicy.UNRESOLVED_SPLIT_HALF,
        )
        # (10 + 0.5*2) / (20 - 2) = 11 / 18 = 61.111...%
        self.assertAlmostEqual(split_half.win_pct or 0.0, (11.0 / 18.0) * 100.0)

        only_nr_and_unresolved = compute_decided_win_pct(
            wins_ordinary=0,
            losses_ordinary=0,
            unresolved_ties=1,
            no_results=2,
        )
        self.assertIsNone(only_nr_and_unresolved.win_pct)
        self.assertEqual(only_nr_and_unresolved.calculation_version, "0.1.0")

    def test_metric_quality_validation_and_withheld_contracts(self) -> None:
        withheld_missing = MetricQuality.withheld(
            exclusion_reasons=("missing_non_boundary_flag",),
            excluded_count=1243,
            ruleset_version="ipl-t20-structural-v1",
        )
        self.assertEqual(withheld_missing.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(withheld_missing.source_completeness, SourceCompleteness.MISSING)
        self.assertEqual(withheld_missing.included_count, 0)
        self.assertEqual(withheld_missing.sample_coverage, 0.0)
        self.assertEqual(withheld_missing.scope_excluded_count, 0)
        self.assertEqual(withheld_missing.to_dict()["accuracy"], "withheld")

        # WITHHELD metrics can preserve observed complete or partial source evidence
        # when the block is a missing ruleset or calculation dependency.
        withheld_complete = MetricQuality.withheld(
            exclusion_reasons=("unverified_official_playing_conditions",),
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=1243,
            excluded_count=0,
            ruleset_version=None,
        )
        self.assertEqual(withheld_complete.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(withheld_complete.source_completeness, SourceCompleteness.COMPLETE)
        self.assertEqual(withheld_complete.included_count, 1243)
        self.assertEqual(withheld_complete.sample_coverage, 1.0)

        withheld_partial = MetricQuality(
            accuracy=MetricAccuracy.WITHHELD,
            source_completeness=SourceCompleteness.PARTIAL,
            sample_coverage=1200 / 1243,
            included_count=1200,
            excluded_count=43,
            scope_excluded_count=12,
            exclusion_reasons=("missing_bowling_subtype_metadata",),
            ruleset_version="ipl-t20-structural-v1",
        )
        self.assertEqual(withheld_partial.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(withheld_partial.source_completeness, SourceCompleteness.PARTIAL)
        self.assertEqual(withheld_partial.included_count, 1200)
        self.assertEqual(withheld_partial.scope_excluded_count, 12)

        # Intentional scope exclusions (e.g. excluding Super Overs from regulation stats)
        # do not degrade COMPLETE eligible coverage.
        regulation_complete = MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=1243,
            excluded_count=0,
            scope_excluded_count=34,
            exclusion_reasons=("super_overs_excluded_from_regulation",),
            ruleset_version="ipl-t20-structural-v1",
        )
        self.assertEqual(regulation_complete.source_completeness, SourceCompleteness.COMPLETE)
        self.assertEqual(regulation_complete.sample_coverage, 1.0)
        self.assertEqual(regulation_complete.to_dict()["scope_excluded_count"], 34)

        partial_exact = MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.PARTIAL,
            sample_coverage=1220 / 1243,
            included_count=1220,
            excluded_count=23,
            exclusion_reasons=("missing_dl_target_metadata",),
            ruleset_version="ipl-t20-structural-v1",
        )
        self.assertEqual(partial_exact.to_dict()["source_completeness"], "partial")

        # Invalid combinations must raise ValueError.
        invalid_cases = [
            dict(
                accuracy=MetricAccuracy.WITHHELD,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=1.0,
                included_count=10,
                excluded_count=0,
                exclusion_reasons=(),
            ),
            dict(
                accuracy=MetricAccuracy.WITHHELD,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=0.0,
                included_count=0,
                excluded_count=0,
                exclusion_reasons=("missing_rules",),
            ),
            dict(
                accuracy=MetricAccuracy.WITHHELD,
                source_completeness=SourceCompleteness.MISSING,
                sample_coverage=0.5,
                included_count=0,
                excluded_count=0,
                exclusion_reasons=("missing_data",),
            ),
            dict(
                accuracy=MetricAccuracy.WITHHELD,
                source_completeness=SourceCompleteness.MISSING,
                sample_coverage=0.0,
                included_count=1,
                excluded_count=0,
                exclusion_reasons=("missing_data",),
            ),
            dict(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.MISSING,
                sample_coverage=0.0,
                included_count=0,
                excluded_count=0,
            ),
            dict(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=1.0,
                included_count=10,
                excluded_count=1,
            ),
            dict(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=0.9,
                included_count=10,
                excluded_count=0,
            ),
            dict(
                accuracy=MetricAccuracy.ESTIMATED,
                source_completeness=SourceCompleteness.PARTIAL,
                sample_coverage=math.nan,
                included_count=10,
                excluded_count=1,
            ),
            dict(
                accuracy=MetricAccuracy.ESTIMATED,
                source_completeness=SourceCompleteness.PARTIAL,
                sample_coverage=1.2,
                included_count=10,
                excluded_count=1,
            ),
            dict(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.PARTIAL,
                sample_coverage=0.5,
                included_count=-1,
                excluded_count=1,
            ),
            dict(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.PARTIAL,
                sample_coverage=0.5,
                included_count=1,
                excluded_count=1,
                scope_excluded_count=-1,
            ),
            dict(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=1.0,
                included_count=True,
                excluded_count=0,
            ),
            dict(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=1.0,
                included_count=5,
                excluded_count=0,
                scope_excluded_count=True,
            ),
        ]
        for kwargs in invalid_cases:
            with self.assertRaises(ValueError):
                MetricQuality(**kwargs)

    def test_retired_hurt_return_and_subsequent_dismissal(self) -> None:
        summary = compute_batting_summary(
            innings_batted_observed=1,
            runs=64,
            balls_faced=45,
            ordinary_dismissals=1,
            retired_outs=0,
            retired_hurt_events=1,
            retired_hurt_not_outs=0,
            ordinary_not_outs_observed=0,
        )
        self.assertEqual(summary.innings_batted_observed, 1)
        self.assertEqual(summary.dismissals, 1)
        self.assertEqual(summary.ordinary_not_outs_observed, 0)
        self.assertEqual(summary.retired_hurt_events, 1)
        self.assertEqual(summary.retired_hurt_not_outs, 0)
        self.assertEqual(summary.average, 64.0)

    def test_retired_out_counts_as_batting_dismissal_not_bowler_wicket(self) -> None:
        from app.database.enums import DismissalKind

        self.assertFalse(DismissalKind.RETIRED_OUT.is_bowler_wicket)
        self.assertFalse(DismissalKind.RETIRED_HURT.is_bowler_wicket)

        summary = compute_batting_summary(
            innings_batted_observed=1,
            runs=25,
            balls_faced=20,
            ordinary_dismissals=0,
            retired_outs=1,
            retired_hurt_events=0,
            retired_hurt_not_outs=0,
            ordinary_not_outs_observed=0,
        )
        self.assertEqual(summary.ordinary_dismissals, 0)
        self.assertEqual(summary.retired_outs, 1)
        self.assertEqual(summary.dismissals, 1)
        self.assertEqual(summary.average, 25.0)

    def test_batting_participation_invariants_reject_overcounting(self) -> None:
        # Overlapping retired_hurt_events + retired_hurt_not_outs is valid for 1 innings.
        retired_hurt_not_out = compute_batting_summary(
            innings_batted_observed=1,
            runs=30,
            balls_faced=24,
            ordinary_dismissals=0,
            retired_outs=0,
            retired_hurt_events=1,
            retired_hurt_not_outs=1,
            ordinary_not_outs_observed=0,
        )
        self.assertEqual(retired_hurt_not_out.dismissals, 0)
        self.assertEqual(retired_hurt_not_out.retired_hurt_not_outs, 1)
        self.assertIsNone(retired_hurt_not_out.average)

        invalid_participation_cases = [
            dict(
                innings_batted_observed=1,
                ordinary_dismissals=1,
                ordinary_not_outs_observed=1,
            ),
            dict(
                innings_batted_observed=1,
                ordinary_dismissals=1,
                retired_outs=1,
            ),
            dict(
                innings_batted_observed=1,
                ordinary_dismissals=1,
                retired_hurt_events=1,
                retired_hurt_not_outs=1,
            ),
            dict(
                innings_batted_observed=1,
                retired_hurt_events=0,
                retired_hurt_not_outs=1,
            ),
        ]
        for overrides in invalid_participation_cases:
            kwargs = dict(
                innings_batted_observed=1,
                runs=10,
                balls_faced=10,
                ordinary_dismissals=0,
                retired_outs=0,
                retired_hurt_events=0,
                retired_hurt_not_outs=0,
                ordinary_not_outs_observed=0,
            )
            kwargs.update(overrides)
            with self.assertRaises(ValueError):
                compute_batting_summary(**kwargs)

    def test_summary_functions_reject_negative_and_boolean_counts(self) -> None:
        batting_base = dict(
            innings_batted_observed=1,
            runs=10,
            balls_faced=8,
            ordinary_dismissals=1,
            retired_outs=0,
            retired_hurt_events=0,
            retired_hurt_not_outs=0,
            ordinary_not_outs_observed=0,
        )
        for field_name in (
            "innings_batted_observed",
            "runs",
            "balls_faced",
            "ordinary_dismissals",
            "retired_outs",
            "retired_hurt_events",
            "retired_hurt_not_outs",
            "ordinary_not_outs_observed",
        ):
            for bad_value in (-1, True):
                bad_kwargs = dict(batting_base)
                bad_kwargs[field_name] = bad_value
                with self.assertRaises(ValueError):
                    compute_batting_summary(**bad_kwargs)

        bowling_base = dict(
            runs_conceded=20,
            legal_balls=24,
            wickets=1,
            maidens=0,
            wides=1,
            noballs=0,
            balls_per_over=6,
        )
        for field_name in ("runs_conceded", "legal_balls", "wickets", "maidens", "wides", "noballs"):
            for bad_value in (-1, True):
                bad_kwargs = dict(bowling_base)
                bad_kwargs[field_name] = bad_value
                with self.assertRaises(ValueError):
                    compute_bowling_summary(**bad_kwargs)
        for bad_bpo in (0, -6, True):
            with self.assertRaises(ValueError):
                compute_bowling_summary(**{**bowling_base, "balls_per_over": bad_bpo})

        win_pct_base = dict(
            wins_ordinary=5,
            losses_ordinary=3,
            super_over_ties_won=1,
            super_over_ties_lost=0,
            unresolved_ties=0,
            no_results=1,
        )
        valid_win_pct = compute_decided_win_pct(**win_pct_base)
        self.assertEqual(valid_win_pct.calculation_version, "0.1.0")
        for field_name in win_pct_base:
            for bad_value in (-1, True):
                bad_kwargs = dict(win_pct_base)
                bad_kwargs[field_name] = bad_value
                with self.assertRaises(ValueError):
                    compute_decided_win_pct(**bad_kwargs)

    def test_phase_definition_and_ruleset_validation_and_date_boundaries(self) -> None:
        with self.assertRaises(ValueError):
            PhaseDefinition(name="", start_over=0, end_over=5)
        with self.assertRaises(ValueError):
            PhaseDefinition(name="powerplay", start_over=-1, end_over=5)
        with self.assertRaises(ValueError):
            PhaseDefinition(name="powerplay", start_over=True, end_over=5)
        with self.assertRaises(ValueError):
            PhaseDefinition(name="powerplay", start_over=6, end_over=True)
        with self.assertRaises(ValueError):
            PhaseDefinition(name="powerplay", start_over=6, end_over=5)

        valid_ruleset_kwargs = dict(
            ruleset_version="v1",
            league_id=1,
            match_format="T20",
            effective_from_year=2008,
            effective_to_year=None,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition(name="powerplay_fixed", start_over=0, end_over=5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="verified_doc",
        )
        invalid_ruleset_overrides = [
            {"ruleset_version": "   "},
            {"league_id": True},
            {"league_id": 0},
            {"match_format": ""},
            {"balls_per_over": True},
            {"balls_per_over": 0},
            {"default_max_overs": True},
            {"default_max_overs": 0},
            {"effective_from_year": True},
            {"effective_from_year": 2020, "effective_to_year": 2019},
            {"effective_from_year": 2020, "effective_to_year": True},
            {"effective_from_date": date(2020, 9, 19), "effective_to_date": date(2020, 9, 18)},
            {"evidence_reference": "  "},
        ]
        for overrides in invalid_ruleset_overrides:
            with self.assertRaises(ValueError):
                CompetitionRuleSet(**{**valid_ruleset_kwargs, **overrides})

        bounded_ruleset = CompetitionRuleSet(
            ruleset_version="test-bounded-v1",
            league_id=IPL_CANONICAL_LEAGUE_ID,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2022,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition(name="powerplay_fixed", start_over=0, end_over=5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="verified_test_window",
            effective_from_date=date(2020, 9, 19),
            effective_to_date=date(2022, 5, 29),
        )
        self.assertFalse(bounded_ruleset.covers(2019, date(2020, 9, 19)))
        self.assertFalse(bounded_ruleset.covers(2023, date(2022, 5, 29)))
        self.assertFalse(bounded_ruleset.covers(2020, date(2020, 9, 18)))
        self.assertFalse(bounded_ruleset.covers(2022, date(2022, 5, 30)))
        self.assertTrue(bounded_ruleset.covers(2020, date(2020, 9, 19)))
        self.assertTrue(bounded_ruleset.covers(2022, date(2022, 5, 29)))
        self.assertTrue(bounded_ruleset.covers(2021, None))

        # Bounded resolution inside explicit catalog respects year & date boundaries.
        self.assertIsNone(
            resolve_ruleset(
                IPL_CANONICAL_LEAGUE_ID,
                "T20",
                2020,
                date(2020, 9, 18),
                rulesets=(bounded_ruleset,),
            )
        )
        self.assertEqual(
            resolve_ruleset(
                IPL_CANONICAL_LEAGUE_ID,
                "T20",
                2020,
                date(2020, 9, 19),
                rulesets=(bounded_ruleset,),
            ),
            bounded_ruleset,
        )


if __name__ == "__main__":
    unittest.main()
