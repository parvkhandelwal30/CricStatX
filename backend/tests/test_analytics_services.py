from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import date
from decimal import Decimal
import inspect
import os
from pathlib import Path
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.analytics.domain import (
    CALCULATION_VERSION,
    CompetitionRuleSet,
    IPL_CANONICAL_LEAGUE_ID,
    IPL_T20_STRUCTURAL_RULESET,
    MetricAccuracy,
    MetricQuality,
    PartnershipWarningCode,
    PhaseDefinition,
    SourceCompleteness,
    TiePolicy,
    compute_batting_summary,
    reconstruct_innings_partnerships,
)
from app.analytics.domain.partnerships import DeliveryEvent, InningsCompletionState
from app.analytics.queries import (
    AnalyticsScope,
    BattingAggregateRow,
    InningsAggregateRow,
    InningsScopeRow,
    MatchScopeRow,
    SuperOverFilter,
    fetch_innings_scope,
)
from app.analytics.services import (
    AnalyticsProvenance,
    BattingAnalyticsReport,
    CompetitionDefinition,
    CompetitionRulesetAdapter,
    InningsAnalyticsResult,
    InningsReconciliationStatus,
    MatchAnalyticsService,
    PageInfo,
    PlayerBattingAnalyticsRow,
    ServiceWarning,
    competition_resolver as resolver_module,
    contracts as contracts_module,
    match_service as match_service_module,
    quality_mapper as quality_mapper_module,
)
from app.database.base import Base
from app.database.enums import DismissalKind, ResultType, TossDecision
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
from app.etl.context import ETLContext
from app.etl.loader.match_loader import MatchLoader


def _make_match_row(
    *,
    league_id: int = 1,
    league_name: str = "Indian Premier League",
    season_year: int = 2020,
    match_date: date = date(2020, 10, 18),
    match_id: int = 10,
) -> MatchScopeRow:
    return MatchScopeRow(
        match_id=match_id,
        source_id=f"src-{match_id}",
        league_id=league_id,
        league_name=league_name,
        season_id=100,
        season_year=season_year,
        venue_id=200,
        venue_name="Test Stadium",
        team1_id=1,
        team1_name="Team A",
        team2_id=2,
        team2_name="Team B",
        match_date=match_date,
        match_number=1,
        toss_winner_id=1,
        toss_decision=TossDecision.BAT,
        winner_id=1,
        result_type=ResultType.RUNS,
        result_margin=10,
        outcome_method=None,
        player_of_match_id=None,
    )


class StageP041ServiceContractsAndAdapterTests(unittest.TestCase):
    """Focused unit tests for Milestone 2 Stage P0.4.1."""

    def test_p041_modules_contain_no_sql_api_or_etl_dependencies(self) -> None:
        for mod in (contracts_module, resolver_module):
            src = inspect.getsource(mod)
            self.assertNotIn("fastapi", src)
            self.assertNotIn("pydantic", src)
            self.assertNotIn("app.etl", src)
            self.assertNotIn("sqlalchemy", src)

    def test_ipl_resolves_with_league_id_1_and_42_without_mutating_template(self) -> None:
        adapter = CompetitionRulesetAdapter()

        res_id_1 = adapter.resolve_for_match(
            _make_match_row(league_id=1, league_name="Indian Premier League")
        )
        res_id_42 = adapter.resolve_for_match(
            _make_match_row(league_id=42, league_name="  indian premier league  ")
        )

        for runtime_id, res in ((1, res_id_1), (42, res_id_42)):
            self.assertIsNone(res.failure_reason)
            self.assertEqual(res.warnings, ())
            self.assertEqual(res.competition_key, "ipl")
            self.assertEqual(res.resolved_format, "T20")
            self.assertIsNotNone(res.ruleset)
            assert res.ruleset is not None
            self.assertEqual(res.ruleset.league_id, runtime_id)
            self.assertEqual(
                res.ruleset.ruleset_version,
                IPL_T20_STRUCTURAL_RULESET.ruleset_version,
            )
            self.assertEqual(res.ruleset.balls_per_over, 6)
            self.assertEqual(
                res.ruleset.evidence_reference,
                IPL_T20_STRUCTURAL_RULESET.evidence_reference,
            )
            self.assertFalse(res.ruleset.covers_official_playing_conditions)
            self.assertFalse(res.ruleset.official_powerplays_verified)

        # Original P0.1 template remains strictly unmodified.
        self.assertEqual(IPL_T20_STRUCTURAL_RULESET.league_id, IPL_CANONICAL_LEAGUE_ID)
        self.assertEqual(IPL_CANONICAL_LEAGUE_ID, 1)

    def test_unrelated_competition_at_id_1_fails_closed(self) -> None:
        adapter = CompetitionRulesetAdapter()

        for explicit_format in (None, "T20"):
            res = adapter.resolve_for_match(
                _make_match_row(league_id=1, league_name="Unrelated T20 League"),
                match_format=explicit_format,
            )
            self.assertIsNone(res.competition_key)
            self.assertIsNone(res.ruleset)
            self.assertEqual(res.failure_reason, "unknown_competition_identity")

    def test_duplicate_competition_keys_names_and_rulesets_rejected(self) -> None:
        with self.assertRaises(ValueError):
            CompetitionRulesetAdapter(
                definitions=(
                    CompetitionDefinition(
                        competition_key="ipl",
                        league_name="Indian Premier League",
                        default_match_format="T20",
                        rulesets=(IPL_T20_STRUCTURAL_RULESET,),
                    ),
                    CompetitionDefinition(
                        competition_key=" IPL ",
                        league_name="Another League",
                        default_match_format="T20",
                        rulesets=(IPL_T20_STRUCTURAL_RULESET,),
                    ),
                )
            )

        with self.assertRaises(ValueError):
            CompetitionRulesetAdapter(
                definitions=(
                    CompetitionDefinition(
                        competition_key="comp-1",
                        league_name="Indian Premier League",
                        default_match_format="T20",
                        rulesets=(IPL_T20_STRUCTURAL_RULESET,),
                    ),
                    CompetitionDefinition(
                        competition_key="comp-2",
                        league_name="  indian premier league ",
                        default_match_format="T20",
                        rulesets=(IPL_T20_STRUCTURAL_RULESET,),
                    ),
                )
            )

        # Duplicate exact ruleset object rejected
        with self.assertRaises(ValueError):
            CompetitionDefinition(
                competition_key="ipl",
                league_name="Indian Premier League",
                default_match_format="T20",
                rulesets=(IPL_T20_STRUCTURAL_RULESET, IPL_T20_STRUCTURAL_RULESET),
            )

        # Duplicate (ruleset_version, match_format) rejected
        alt_rule_same_version = CompetitionRuleSet(
            ruleset_version=IPL_T20_STRUCTURAL_RULESET.ruleset_version,
            league_id=1,
            match_format="T20",
            effective_from_year=2023,
            effective_to_year=None,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition("pp", 0, 5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="alt_doc",
        )
        with self.assertRaises(ValueError):
            CompetitionDefinition(
                competition_key="ipl",
                league_name="Indian Premier League",
                default_match_format="T20",
                rulesets=(IPL_T20_STRUCTURAL_RULESET, alt_rule_same_version),
            )

        # Incompatible template league_ids or unmatched default_match_format rejected
        other_id_rule = CompetitionRuleSet(
            ruleset_version="other-v1",
            league_id=99,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=None,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition("pp", 0, 5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="other_doc",
        )
        with self.assertRaises(ValueError):
            CompetitionDefinition(
                competition_key="ipl",
                league_name="Indian Premier League",
                default_match_format="T20",
                rulesets=(IPL_T20_STRUCTURAL_RULESET, other_id_rule),
            )
        with self.assertRaises(ValueError):
            CompetitionDefinition(
                competition_key="ipl",
                league_name="Indian Premier League",
                default_match_format="ODI",
                rulesets=(IPL_T20_STRUCTURAL_RULESET,),
            )

    def test_effective_date_boundaries_formats_conflicts_and_overlaps(self) -> None:
        v1 = CompetitionRuleSet(
            ruleset_version="comp-t20-v1",
            league_id=1,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2022,
            effective_from_date=date(2020, 9, 19),
            effective_to_date=date(2022, 5, 29),
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition("pp", 0, 5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="doc_v1",
        )
        v2 = CompetitionRuleSet(
            ruleset_version="comp-t20-v2",
            league_id=1,
            match_format="T20",
            effective_from_year=2023,
            effective_to_year=None,
            effective_from_date=date(2023, 3, 31),
            effective_to_date=None,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition("pp", 0, 5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="doc_v2",
        )

        adapter = CompetitionRulesetAdapter(
            definitions=(
                CompetitionDefinition(
                    competition_key="custom-t20",
                    league_name="Custom Premier League",
                    default_match_format="T20",
                    rulesets=(v1, v2),
                ),
            )
        )

        # Historical effective dates resolve distinct immutable versions with runtime league_id=42
        m_2022 = _make_match_row(
            league_id=42,
            league_name="Custom Premier League",
            season_year=2022,
            match_date=date(2022, 5, 29),
        )
        r_2022 = adapter.resolve_for_match(m_2022)
        assert r_2022.ruleset is not None
        self.assertEqual(r_2022.ruleset.ruleset_version, "comp-t20-v1")
        self.assertEqual(r_2022.ruleset.league_id, 42)
        self.assertEqual(v1.league_id, 1)

        m_2023 = _make_match_row(
            league_id=42,
            league_name="Custom Premier League",
            season_year=2023,
            match_date=date(2023, 3, 31),
        )
        r_2023 = adapter.resolve_for_match(m_2023)
        assert r_2023.ruleset is not None
        self.assertEqual(r_2023.ruleset.ruleset_version, "comp-t20-v2")

        # Out-of-window date fails closed
        m_gap = _make_match_row(
            league_id=42,
            league_name="Custom Premier League",
            season_year=2023,
            match_date=date(2023, 3, 30),
        )
        r_gap = adapter.resolve_for_match(m_gap)
        self.assertIsNone(r_gap.ruleset)
        self.assertEqual(
            r_gap.failure_reason, "no_verified_ruleset_for_format_or_date"
        )

        # Unsupported explicit format fails closed and emits conflict warning
        r_odi = adapter.resolve_for_match(m_2022, match_format="ODI")
        self.assertIsNone(r_odi.ruleset)
        self.assertEqual(
            r_odi.failure_reason, "no_verified_ruleset_for_format_or_date"
        )
        self.assertIn(
            "explicit_format_differs_from_competition_default", r_odi.warnings
        )

        with self.assertRaises(ValueError):
            adapter.resolve_for_match(m_2022, match_format="   ")

        # Missing default format fails closed unless caller supplies format explicitly
        no_default_adapter = CompetitionRulesetAdapter(
            definitions=(
                CompetitionDefinition(
                    competition_key="multi-format",
                    league_name="Multi Format League",
                    default_match_format=None,
                    rulesets=(v1,),
                ),
            )
        )
        r_missing_fmt = no_default_adapter.resolve_for_match(
            _make_match_row(
                league_id=42,
                league_name="Multi Format League",
                season_year=2021,
                match_date=date(2021, 5, 1),
            )
        )
        self.assertIsNone(r_missing_fmt.ruleset)
        self.assertEqual(r_missing_fmt.failure_reason, "missing_match_format")

        r_with_fmt = no_default_adapter.resolve_for_match(
            _make_match_row(
                league_id=42,
                league_name="Multi Format League",
                season_year=2021,
                match_date=date(2021, 5, 1),
            ),
            match_format="t20",
        )
        self.assertIsNotNone(r_with_fmt.ruleset)
        assert r_with_fmt.ruleset is not None
        self.assertEqual(r_with_fmt.ruleset.ruleset_version, "comp-t20-v1")

        # Overlapping distinct rulesets propagate ValueError from P0.1 resolve_ruleset
        v1_overlap = CompetitionRuleSet(
            ruleset_version="comp-t20-v1-amend",
            league_id=1,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2022,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(PhaseDefinition("pp", 0, 5),),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="doc_overlap",
        )
        overlap_adapter = CompetitionRulesetAdapter(
            definitions=(
                CompetitionDefinition(
                    competition_key="overlap-comp",
                    league_name="Overlap League",
                    default_match_format="T20",
                    rulesets=(v1, v1_overlap),
                ),
            )
        )
        with self.assertRaises(ValueError):
            overlap_adapter.resolve_for_match(
                _make_match_row(
                    league_id=42,
                    league_name="Overlap League",
                    season_year=2021,
                    match_date=date(2021, 5, 1),
                )
            )

    def test_contracts_are_immutable_and_preserve_domain_objects_and_validation(self) -> None:
        prov = AnalyticsProvenance(
            calculation_version=CALCULATION_VERSION,
            ruleset_versions=("ipl-t20-structural-v1",),
            league_ids=(1,),
            match_format="T20",
        )
        warn = ServiceWarning(
            code="persisted_wickets_includes_retired_hurt",
            message="Persisted wickets include retired hurt events.",
            innings_id=5,
            context=(("retired_hurt_events", 1),),
        )
        self.assertEqual(warn.context_dict(), {"retired_hurt_events": 1})

        quality_exact = MetricQuality(
            accuracy=MetricAccuracy.EXACT,
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=10,
            excluded_count=0,
            ruleset_version="ipl-t20-structural-v1",
        )
        quality_withheld = MetricQuality.withheld(
            exclusion_reasons=("persisted_innings_wickets_includes_retired_hurt_rows",),
            source_completeness=SourceCompleteness.COMPLETE,
            sample_coverage=1.0,
            included_count=10,
            ruleset_version="ipl-t20-structural-v1",
        )

        recon = reconstruct_innings_partnerships(
            [DeliveryEvent(1, 10, 20, batter_runs=4)],
            completion_state=InningsCompletionState.UNKNOWN,
        )
        innings_scope = InningsScopeRow(
            innings_id=5,
            match_id=10,
            match_source_id="src-10",
            league_id=1,
            season_id=100,
            season_year=2020,
            match_date=date(2020, 10, 18),
            venue_id=200,
            innings_number=1,
            is_super_over=False,
            batting_team_id=1,
            batting_team_name="Team A",
            bowling_team_id=2,
            bowling_team_name="Team B",
            persisted_runs=4,
            persisted_wickets=0,
            persisted_balls=1,
        )
        innings_agg = InningsAggregateRow(
            innings_id=5,
            match_id=10,
            match_source_id="src-10",
            season_year=2020,
            innings_number=1,
            is_super_over=False,
            batting_team_id=1,
            bowling_team_id=2,
            persisted_runs=4,
            persisted_wickets=0,
            persisted_balls=1,
            deliveries_count=1,
            legal_balls=1,
            batter_runs=4,
            wide_runs=0,
            noball_runs=0,
            bye_runs=0,
            legbye_runs=0,
            penalty_runs=0,
            delivery_total_runs=4,
            component_total_runs=4,
            component_mismatch_deliveries_count=0,
            total_wicket_rows=0,
            actual_team_wickets=0,
            retired_hurt_events=0,
            bowler_wickets=0,
            multi_wicket_deliveries_count=0,
            fielder_participation_rows=0,
            caught_wicket_rows=0,
            caught_with_fielder_rows=0,
            caught_without_fielder_rows=0,
            has_empty_delivery_stream=False,
            persisted_reconciliation_applicable=True,
            runs_match_persisted=True,
            balls_match_persisted=True,
            wickets_match_actual_team=True,
            wickets_match_total_rows=True,
            persisted_wickets_reflects_retired_hurt=False,
        )
        innings_res = InningsAnalyticsResult(
            scope=innings_scope,
            aggregate=innings_agg,
            reconciliation=InningsReconciliationStatus(
                runs_match_persisted=True,
                balls_match_persisted=True,
                wickets_match_actual_team=True,
                wickets_match_total_rows=True,
                persisted_wickets_reflects_retired_hurt=False,
                has_empty_delivery_stream=False,
                component_mismatch_deliveries_count=0,
                multi_wicket_deliveries_count=0,
                caught_without_fielder_rows=0,
            ),
            partnerships=recon,
            totals_quality=quality_exact,
            partnership_runs_quality=quality_exact,
            partnership_structure_quality=quality_exact,
            wicket_reconciliation_quality=quality_withheld,
            warnings=(warn,),
            provenance=prov,
        )
        self.assertIs(innings_res.partnerships, recon)

        bat_raw = BattingAggregateRow(
            player_id=10,
            player_source_id="p10",
            player_full_name="Player Ten",
            is_super_over=False,
            innings_batted_observed=1,
            innings_as_striker=1,
            runs=4,
            balls_faced=1,
            dots_faced=0,
            ordinary_dismissals=0,
            retired_outs=0,
            retired_hurt_events=0,
            dismissed_innings_observed=0,
            retired_hurt_not_outs_observed=0,
            ordinary_not_outs_observed=1,
        )
        bat_sum = compute_batting_summary(
            innings_batted_observed=1,
            runs=4,
            balls_faced=1,
            ordinary_dismissals=0,
            ordinary_not_outs_observed=1,
        )
        bat_row = PlayerBattingAnalyticsRow(
            player_id=10,
            player_source_id="p10",
            player_full_name="Player Ten",
            is_super_over=False,
            raw=bat_raw,
            summary=bat_sum,
            quality=quality_exact,
        )
        report = BattingAnalyticsReport(
            scope=AnalyticsScope(),
            rows=(bat_row,),
            page=PageInfo(limit=10, offset=0, total_count=1),
            overall_quality=quality_exact,
            warnings=(),
            provenance=prov,
        )

        # Frozen immutability checks
        for obj, attr, val in (
            (prov, "calculation_version", "9.9.9"),
            (warn, "code", "other"),
            (innings_res, "warnings", ()),
            (bat_row, "player_id", 99),
            (report, "rows", ()),
        ):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, attr, val)

        # Validation guards
        with self.assertRaises(ValueError):
            AnalyticsProvenance(calculation_version="  ")
        with self.assertRaises(ValueError):
            AnalyticsProvenance(league_ids=(0,))
        with self.assertRaises(ValueError):
            ServiceWarning(code="", message="msg")
        with self.assertRaises(ValueError):
            PageInfo(limit=0, offset=0, total_count=0)
        with self.assertRaises(ValueError):
            PageInfo(limit=True, offset=0, total_count=0)
        with self.assertRaises(ValueError):
            PageInfo(limit=10, offset=-1, total_count=0)


class _ReadOnlySessionGuard:
    """Proxy verifying read-only service methods never invoke Session mutations."""

    def __init__(self, wrapped: Session) -> None:
        self._wrapped = wrapped

    def __getattr__(self, name: str):
        if name in {
            "commit",
            "rollback",
            "flush",
            "add",
            "add_all",
            "merge",
            "delete",
            "expunge",
            "expunge_all",
        }:
            raise AssertionError(f"Service layer attempted write operation: {name}()")
        return getattr(self._wrapped, name)


class StageP043MatchAnalyticsServiceTests(unittest.TestCase):
    """Focused integration and boundary tests for Milestone 2 Stage P0.4.3."""

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine, class_=Session)
        self.session = self.SessionLocal()
        self._id_counter = 0

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    def _next_id(self) -> int:
        self._id_counter += 1
        return self._id_counter

    def _create_match_graph(
        self,
        *,
        league_name: str = "Indian Premier League",
        source_id: str | None = None,
        year: int = 2024,
        match_date: date = date(2024, 4, 15),
        league_id: int | None = None,
    ) -> tuple[League, Season, Team, Team, Match]:
        idx = self._next_id()
        league = (
            self.session.query(League).filter_by(name=league_name).one_or_none()
            if league_id is None
            else None
        )
        if league is None:
            league = (
                League(id=league_id, name=league_name)
                if league_id is not None
                else League(name=league_name)
            )
            self.session.add(league)
            self.session.flush()

        team1 = Team(full_name=f"Team Alpha {idx}")
        team2 = Team(full_name=f"Team Beta {idx}")
        venue = Venue(name=f"Stadium {idx}")
        self.session.add_all([team1, team2, venue])
        self.session.flush()

        season = (
            self.session.query(Season)
            .filter_by(league_id=league.id, year=year)
            .one_or_none()
        )
        if season is None:
            season = Season(league_id=league.id, year=year)
            self.session.add(season)
            self.session.flush()

        match = Match(
            source_id=source_id or f"match-{idx}",
            season_id=season.id,
            venue_id=venue.id,
            team1_id=team1.id,
            team2_id=team2.id,
            match_date=match_date,
            match_number=idx,
            toss_winner_id=team1.id,
            toss_decision=TossDecision.BAT,
            winner_id=team1.id,
            result_type=ResultType.RUNS,
            result_margin=10,
        )
        self.session.add(match)
        self.session.flush()
        return league, season, team1, team2, match

    def _create_player(self, full_name: str) -> Player:
        idx = self._next_id()
        player = Player(full_name=full_name, source_id=f"src-player-{idx}")
        self.session.add(player)
        self.session.flush()
        return player

    def _load_1216517(self) -> Match:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        self.assertTrue(fixture.is_file(), f"Missing fixture: {fixture}")
        loader = MatchLoader(ETLContext(self.session))
        match = loader.load(fixture)
        self.session.commit()
        return match

    def test_p043_layer_separation_no_orm_sql_api_or_write_calls(self) -> None:
        qm_src = inspect.getsource(quality_mapper_module)
        self.assertNotIn("sqlalchemy", qm_src)
        self.assertNotIn("fastapi", qm_src)
        self.assertNotIn("pydantic", qm_src)
        self.assertNotIn("app.etl", qm_src)
        self.assertNotIn("app.database.models", qm_src)

        svc_src = inspect.getsource(match_service_module)
        self.assertNotIn("fastapi", svc_src)
        self.assertNotIn("pydantic", svc_src)
        self.assertNotIn("app.etl", svc_src)
        self.assertNotIn("app.database.models", svc_src)
        self.assertNotIn("select(", svc_src)
        for forbidden_call in (
            ".commit(",
            ".rollback(",
            ".flush(",
            ".add(",
            ".merge(",
            ".delete(",
        ):
            self.assertNotIn(forbidden_call, svc_src)

    def test_1216517_double_super_over_orchestration_and_batch_queries(self) -> None:
        match = self._load_1216517()
        service = MatchAnalyticsService()

        # Unknown selectors and ambiguous selector validation
        with self.assertRaises(ValueError):
            service.get_match_analytics(self.session)
        with self.assertRaises(ValueError):
            service.get_match_analytics(
                self.session, match_id=match.id, match_source_id="double_super_over_match"
            )
        self.assertIsNone(
            service.get_match_analytics(self.session, match_source_id="does-not-exist")
        )
        self.assertIsNone(
            service.get_match_partnerships(self.session, match_source_id="does-not-exist")
        )
        self.assertIsNone(service.get_innings_analytics(self.session, 999999))

        executed_sql: list[str] = []

        def _capture_sql(conn, cursor, statement, parameters, context, executemany):
            executed_sql.append(statement)

        event.listen(self.engine, "before_cursor_execute", _capture_sql)
        try:
            partnerships_res = service.get_match_partnerships(
                self.session, match_source_id="double_super_over_match"
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_sql)

        self.assertIsNotNone(partnerships_res)
        assert partnerships_res is not None
        self.assertEqual(len(partnerships_res.regulation_innings), 2)
        self.assertEqual(len(partnerships_res.super_over_innings), 4)
        self.assertLessEqual(len(executed_sql), 8)

        executed_match_sql: list[str] = []

        def _capture_match_sql(conn, cursor, statement, parameters, context, executemany):
            executed_match_sql.append(statement)

        event.listen(self.engine, "before_cursor_execute", _capture_match_sql)
        try:
            match_res = service.get_match_analytics(
                self.session, match_source_id="double_super_over_match"
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_match_sql)

        self.assertIsNotNone(match_res)
        assert match_res is not None
        self.assertLessEqual(len(executed_match_sql), 12)

        self.assertEqual(match_res.match.source_id, "double_super_over_match")
        self.assertEqual(match_res.match.result_type, ResultType.TIE)
        self.assertEqual(
            {(match_res.match.team1_name, match_res.match.team2_name)},
            {("Mumbai Indians", "Kings XI Punjab")},
        )
        self.assertEqual(
            match_res.provenance.ruleset_versions,
            (IPL_T20_STRUCTURAL_RULESET.ruleset_version,),
        )
        self.assertEqual(match_res.provenance.calculation_version, CALCULATION_VERSION)
        self.assertFalse(match_res.provenance.covers_official_playing_conditions)
        self.assertFalse(match_res.provenance.official_powerplays_verified)

        # Concrete persisted innings metadata, totals, wickets, legal balls
        reg_summary = [
            (
                r.scope.innings_number,
                r.scope.batting_team_name,
                r.aggregate.delivery_total_runs,
                r.aggregate.actual_team_wickets,
                r.aggregate.legal_balls,
            )
            for r in match_res.regulation_innings
        ]
        self.assertEqual(
            reg_summary,
            [
                (1, "Mumbai Indians", 16, 3, 13),
                (2, "Kings XI Punjab", 16, 4, 10),
            ],
        )
        so_summary = [
            (
                r.scope.innings_number,
                r.scope.batting_team_name,
                r.aggregate.delivery_total_runs,
                r.aggregate.actual_team_wickets,
                r.aggregate.legal_balls,
            )
            for r in match_res.super_over_innings
        ]
        self.assertEqual(
            so_summary,
            [
                (3, "Kings XI Punjab", 6, 1, 3),
                (4, "Mumbai Indians", 6, 0, 2),
                (5, "Mumbai Indians", 6, 1, 2),
                (6, "Kings XI Punjab", 10, 0, 2),
            ],
        )

        for inn in (*match_res.regulation_innings, *match_res.super_over_innings):
            self.assertIsNotNone(inn.partnerships)
            assert inn.partnerships is not None
            self.assertTrue(inn.partnerships.reconciled)
            self.assertEqual(
                inn.partnerships.total_partnership_runs + inn.partnerships.observed_penalty_runs,
                inn.aggregate.persisted_runs,
            )
            self.assertEqual(inn.totals_quality.accuracy, MetricAccuracy.EXACT)
            self.assertEqual(inn.partnership_runs_quality.accuracy, MetricAccuracy.EXACT)
            self.assertEqual(inn.wicket_reconciliation_quality.accuracy, MetricAccuracy.EXACT)
            # Default UNKNOWN completion never claims EXACT partnership structure
            self.assertEqual(
                inn.partnership_structure_quality.accuracy, MetricAccuracy.ESTIMATED
            )
            self.assertIn(
                "unknown_innings_completion",
                inn.partnership_structure_quality.exclusion_reasons,
            )
        self.assertEqual(match_res.match_quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(match_res.match_quality.included_count, 33)
        self.assertEqual(match_res.match_quality.excluded_count, 0)

        # Regulation and Super Over player summaries stay separated
        self.assertTrue(any(not r.is_super_over for r in match_res.batting_summaries))
        self.assertTrue(any(r.is_super_over for r in match_res.batting_summaries))
        reg_bowling = [r for r in match_res.bowling_summaries if not r.is_super_over]
        so_bowling = [r for r in match_res.bowling_summaries if r.is_super_over]
        self.assertTrue(reg_bowling)
        self.assertTrue(so_bowling)
        for row in reg_bowling:
            self.assertIsNotNone(row.maidens)
            self.assertEqual(row.maidens_quality.accuracy, MetricAccuracy.EXACT)
            self.assertIsNotNone(row.summary)
        for row in so_bowling:
            self.assertIsNone(row.maidens)
            self.assertEqual(row.maidens_quality.accuracy, MetricAccuracy.WITHHELD)
            self.assertIn(
                "maidens_not_applicable_to_super_overs",
                row.maidens_quality.exclusion_reasons,
            )

        # Explicit COMPLETED completion + EXCLUDE Super Over -> EXACT + 9 SO deliveries excluded
        reg_ids = {r.scope.innings_id: InningsCompletionState.COMPLETED for r in match_res.regulation_innings}
        reg_only = service.get_match_analytics(
            self.session,
            match_source_id="double_super_over_match",
            super_over_filter=SuperOverFilter.EXCLUDE,
            completion_overrides=reg_ids,
        )
        assert reg_only is not None
        self.assertEqual(reg_only.super_over_innings, ())
        self.assertEqual(reg_only.match_quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(reg_only.match_quality.source_completeness, SourceCompleteness.COMPLETE)
        self.assertEqual(reg_only.match_quality.included_count, 24)
        self.assertEqual(reg_only.match_quality.scope_excluded_count, 9)
        self.assertTrue(
            any(r.quality.scope_excluded_count > 0 for r in reg_only.batting_summaries)
        )
        self.assertTrue(
            any(r.quality.scope_excluded_count == 0 for r in reg_only.batting_summaries)
        )
        self.assertTrue(
            any(r.quality.scope_excluded_count > 0 for r in reg_only.bowling_summaries)
        )

        # Single-innings verifies non-redundant query count (1 innings_scope query total)
        first_innings_id = match_res.regulation_innings[0].scope.innings_id
        single_sql: list[str] = []

        def _capture_single(conn, cursor, statement, parameters, context, executemany):
            single_sql.append(statement)

        event.listen(self.engine, "before_cursor_execute", _capture_single)
        try:
            single_inn_with_p = service.get_innings_analytics(
                self.session,
                first_innings_id,
                include_partnerships=True,
                completion_state=InningsCompletionState.COMPLETED,
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_single)

        assert single_inn_with_p is not None
        self.assertLessEqual(len(single_sql), 5)
        self.assertEqual(single_inn_with_p.partnership_structure_quality.accuracy, MetricAccuracy.EXACT)

        single_inn = service.get_innings_analytics(
            self.session,
            first_innings_id,
            include_partnerships=False,
        )
        self.assertIsNotNone(single_inn)
        assert single_inn is not None
        self.assertIsNone(single_inn.partnerships)
        self.assertIsNone(single_inn.partnership_runs_quality)
        self.assertIsNone(single_inn.partnership_structure_quality)
        self.assertEqual(single_inn.totals_quality.accuracy, MetricAccuracy.EXACT)

        # Out-of-scope completion override rejected explicitly
        with self.assertRaises(ValueError):
            service.get_match_analytics(
                self.session,
                match_id=match.id,
                completion_overrides={999999: InningsCompletionState.COMPLETED},
            )

    def test_id_independent_competition_resolution_and_fail_closed_withholding(
        self,
    ) -> None:
        # Unrelated competition occupies league_id=1; IPL gets league_id=42.
        unknown_league, _, u_t1, u_t2, unknown_match = self._create_match_graph(
            league_name="Unknown Regional League",
            source_id="unknown-1",
            league_id=1,
        )
        ipl_league, _, i_t1, i_t2, ipl_match = self._create_match_graph(
            league_name="Indian Premier League",
            source_id="ipl-42",
            league_id=42,
        )

        u_bat1 = self._create_player("U Batter 1")
        u_bat2 = self._create_player("U Batter 2")
        u_bowl = self._create_player("U Bowler 1")
        i_bat1 = self._create_player("I Batter 1")
        i_bat2 = self._create_player("I Batter 2")
        i_bowl = self._create_player("I Bowler 1")

        u_inn = Innings(
            match_id=unknown_match.id,
            innings_number=1,
            batting_team_id=u_t1.id,
            bowling_team_id=u_t2.id,
            runs=0,
            wickets=0,
            balls=6,
            is_super_over=False,
        )
        i_inn = Innings(
            match_id=ipl_match.id,
            innings_number=1,
            batting_team_id=i_t1.id,
            bowling_team_id=i_t2.id,
            runs=0,
            wickets=0,
            balls=6,
            is_super_over=False,
        )
        self.session.add_all([u_inn, i_inn])
        self.session.flush()

        deliveries: list[Delivery] = []
        for b in range(1, 7):
            deliveries.append(
                Delivery(
                    innings_id=u_inn.id,
                    batter_id=u_bat1.id,
                    bowler_id=u_bowl.id,
                    non_striker_id=u_bat2.id,
                    ball_number=b,
                    over_number=0,
                    ball_in_over=b,
                    batter_runs=0,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
            deliveries.append(
                Delivery(
                    innings_id=i_inn.id,
                    batter_id=i_bat1.id,
                    bowler_id=i_bowl.id,
                    non_striker_id=i_bat2.id,
                    ball_number=b,
                    over_number=0,
                    ball_in_over=b,
                    batter_runs=0,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
        self.session.add_all(deliveries)
        self.session.commit()

        service = MatchAnalyticsService()

        # Unknown competition at league_id=1 must FAIL CLOSED
        unknown_report = service.get_bowling_stats(
            self.session, AnalyticsScope(league_id=unknown_league.id)
        )
        self.assertEqual(unknown_report.provenance.ruleset_versions, ())
        self.assertEqual(unknown_report.provenance.league_ids, (1,))
        self.assertEqual(len(unknown_report.rows), 1)
        u_row = unknown_report.rows[0]
        self.assertIsNone(u_row.summary)
        self.assertIsNone(u_row.maidens)
        self.assertEqual(u_row.quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(u_row.maidens_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(unknown_report.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertTrue(
            any(w.code == "unknown_competition_identity" for w in unknown_report.warnings)
        )

        # IPL at league_id=42 resolves verified IPL ruleset despite ID 42 != 1
        ipl_report = service.get_bowling_stats(
            self.session, AnalyticsScope(league_id=ipl_league.id)
        )
        self.assertEqual(
            ipl_report.provenance.ruleset_versions,
            (IPL_T20_STRUCTURAL_RULESET.ruleset_version,),
        )
        self.assertEqual(ipl_report.provenance.league_ids, (42,))
        self.assertEqual(len(ipl_report.rows), 1)
        i_row = ipl_report.rows[0]
        self.assertIsNotNone(i_row.summary)
        self.assertEqual(i_row.maidens, 1)
        self.assertEqual(i_row.quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(i_row.maidens_quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(ipl_report.overall_quality.accuracy, MetricAccuracy.EXACT)

        # Narrowing to i_inn.id must inspect ONLY IPL match (not unknown league_id=1)
        narrowed_report = service.get_bowling_stats(
            self.session, AnalyticsScope(innings_id=i_inn.id)
        )
        self.assertEqual(narrowed_report.provenance.league_ids, (42,))
        self.assertEqual(narrowed_report.overall_quality.accuracy, MetricAccuracy.EXACT)

    def test_separated_quality_dimensions_for_retired_hurt_multi_wicket_empty_and_unreconciled(
        self,
    ) -> None:
        _, _, t1, t2, match = self._create_match_graph(source_id="quality-edge-cases")
        b1 = self._create_player("Batter One")
        b2 = self._create_player("Batter Two")
        b3 = self._create_player("Batter Three")
        b4 = self._create_player("Batter Four")
        bw = self._create_player("Bowler One")
        fl = self._create_player("Fielder One")

        # 1. Retired hurt innings: persisted_wickets=1, actual_team_wickets=0, runs exact
        inn_rh = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=4,
            wickets=1,
            balls=2,
            is_super_over=False,
        )
        # 2. Ambiguous multi-wicket delivery (2 dismissals on 1 delivery)
        inn_mw = Innings(
            match_id=match.id,
            innings_number=2,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=1,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        # 3. Unreconciled runs innings (persisted_runs=20 vs observed 6)
        inn_unrec = Innings(
            match_id=match.id,
            innings_number=3,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=20,
            wickets=0,
            balls=1,
            is_super_over=True,
        )
        # 4. Empty stream with nonzero persisted totals
        inn_empty = Innings(
            match_id=match.id,
            innings_number=4,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=12,
            wickets=1,
            balls=6,
            is_super_over=True,
        )
        self.session.add_all([inn_rh, inn_mw, inn_unrec, inn_empty])
        self.session.flush()

        d_rh_1 = Delivery(
            innings_id=inn_rh.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        d_rh_2 = Delivery(
            innings_id=inn_rh.id,
            batter_id=b3.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d_mw_1 = Delivery(
            innings_id=inn_mw.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=1,
            total_runs=1,
            is_legal_delivery=True,
        )
        d_mw_2 = Delivery(
            innings_id=inn_mw.id,
            batter_id=b3.id,
            bowler_id=bw.id,
            non_striker_id=b4.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d_unrec_1 = Delivery(
            innings_id=inn_unrec.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        self.session.add_all([d_rh_1, d_rh_2, d_mw_1, d_mw_2, d_unrec_1])
        self.session.flush()

        w_rh = DeliveryWicket(
            delivery_id=d_rh_1.id,
            player_out_id=b1.id,
            dismissal_kind=DismissalKind.RETIRED_HURT,
            is_bowler_wicket=False,
        )
        w_mw_1 = DeliveryWicket(
            delivery_id=d_mw_1.id,
            player_out_id=b1.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w_mw_2 = DeliveryWicket(
            delivery_id=d_mw_1.id,
            player_out_id=b2.id,
            dismissal_kind=DismissalKind.RUN_OUT,
            is_bowler_wicket=False,
        )
        self.session.add_all([w_rh, w_mw_1, w_mw_2])
        self.session.flush()
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w_mw_1.id, fielder_id=fl.id),
                DeliveryFielder(delivery_wicket_id=w_mw_2.id, fielder_id=fl.id),
            ]
        )
        self.session.commit()

        service = MatchAnalyticsService(calculation_version="0.9.9-test")

        # Retired hurt: totals & partnership runs & partnership structure stay EXACT,
        # wicket reconciliation is WITHHELD, raw P0.2 keeps WICKETS_RECONCILIATION_MISMATCH
        rh_res = service.get_innings_analytics(
            self.session,
            inn_rh.id,
            completion_state=InningsCompletionState.COMPLETED,
        )
        assert rh_res is not None
        self.assertTrue(rh_res.reconciliation.persisted_wickets_reflects_retired_hurt)
        self.assertEqual(rh_res.totals_quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(rh_res.partnership_runs_quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(
            rh_res.partnership_structure_quality.accuracy, MetricAccuracy.EXACT
        )
        self.assertEqual(
            rh_res.wicket_reconciliation_quality.accuracy, MetricAccuracy.WITHHELD
        )
        self.assertIn(
            "persisted_innings_wickets_includes_retired_hurt_rows",
            rh_res.wicket_reconciliation_quality.exclusion_reasons,
        )
        assert rh_res.partnerships is not None
        self.assertTrue(
            any(
                w.code == PartnershipWarningCode.WICKETS_RECONCILIATION_MISMATCH
                for w in rh_res.partnerships.warnings
            )
        )
        self.assertEqual(rh_res.provenance.calculation_version, "0.9.9-test")

        # Incomplete completion state must never claim EXACT structure quality
        rh_incomplete = service.get_innings_analytics(
            self.session,
            inn_rh.id,
            completion_state=InningsCompletionState.INCOMPLETE,
        )
        assert rh_incomplete is not None
        self.assertEqual(
            rh_incomplete.partnership_structure_quality.accuracy,
            MetricAccuracy.ESTIMATED,
        )
        self.assertEqual(
            rh_incomplete.partnership_structure_quality.source_completeness,
            SourceCompleteness.PARTIAL,
        )
        self.assertIn(
            "incomplete_innings_input",
            rh_incomplete.partnership_structure_quality.exclusion_reasons,
        )

        # Unknown completion state defaults from batch/single prep must not claim EXACT
        rh_unknown = service.get_innings_analytics(self.session, inn_rh.id)
        assert rh_unknown is not None
        self.assertNotEqual(
            rh_unknown.partnership_structure_quality.accuracy, MetricAccuracy.EXACT
        )
        self.assertIn(
            "unknown_innings_completion",
            rh_unknown.partnership_structure_quality.exclusion_reasons,
        )

        # Multi-wicket delivery: runs EXACT, structure ESTIMATED with ambiguity
        mw_res = service.get_innings_analytics(
            self.session,
            inn_mw.id,
            completion_state=InningsCompletionState.COMPLETED,
        )
        assert mw_res is not None
        self.assertEqual(mw_res.reconciliation.multi_wicket_deliveries_count, 1)
        self.assertEqual(mw_res.totals_quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(mw_res.partnership_runs_quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(
            mw_res.partnership_structure_quality.accuracy, MetricAccuracy.ESTIMATED
        )
        self.assertIn(
            "ambiguous_multi_wicket_order",
            mw_res.partnership_structure_quality.exclusion_reasons,
        )

        # Unreconciled runs: totals ESTIMATED, partnership runs WITHHELD
        unrec_res = service.get_innings_analytics(
            self.session,
            inn_unrec.id,
            completion_state=InningsCompletionState.COMPLETED,
        )
        assert unrec_res is not None
        self.assertEqual(unrec_res.totals_quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(
            unrec_res.partnership_runs_quality.accuracy, MetricAccuracy.WITHHELD
        )
        assert unrec_res.partnerships is not None
        self.assertEqual(unrec_res.partnerships.reconciliation_difference, 14)

        # Empty stream with nonzero totals: WITHHELD + MISSING across dimensions
        empty_res = service.get_innings_analytics(self.session, inn_empty.id)
        assert empty_res is not None
        self.assertTrue(empty_res.reconciliation.has_empty_delivery_stream)
        self.assertEqual(empty_res.totals_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            empty_res.totals_quality.source_completeness, SourceCompleteness.MISSING
        )
        self.assertIn(
            "empty_delivery_stream_with_nonzero_persisted_totals",
            empty_res.totals_quality.exclusion_reasons,
        )

        match_res = service.get_match_analytics(self.session, match_id=match.id)
        assert match_res is not None
        self.assertNotEqual(match_res.match_quality.accuracy, MetricAccuracy.EXACT)

    def test_paginated_reports_and_read_only_session_contract(self) -> None:
        league, _, t1, t2, match = self._create_match_graph(source_id="pagination-1")
        p1 = self._create_player("Batter One")
        p2 = self._create_player("Batter Two")
        p3 = self._create_player("Batter Three")
        p4 = self._create_player("Batter Four")
        bw1 = self._create_player("Bowler One")
        bw2 = self._create_player("Bowler Two")
        fl1 = self._create_player("Fielder One")
        fl2 = self._create_player("Fielder Two")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=10,
            wickets=2,
            balls=3,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        d1 = Delivery(
            innings_id=inn.id,
            batter_id=p1.id,
            bowler_id=bw1.id,
            non_striker_id=p2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        d2 = Delivery(
            innings_id=inn.id,
            batter_id=p3.id,
            bowler_id=bw2.id,
            non_striker_id=p2.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        d3 = Delivery(
            innings_id=inn.id,
            batter_id=p4.id,
            bowler_id=bw2.id,
            non_striker_id=p2.id,
            ball_number=3,
            over_number=0,
            ball_in_over=3,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2, d3])
        self.session.flush()

        w1 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=p1.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w2 = DeliveryWicket(
            delivery_id=d3.id,
            player_out_id=p4.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        self.session.add_all([w1, w2])
        self.session.flush()
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=fl1.id),
                DeliveryFielder(delivery_wicket_id=w2.id, fielder_id=fl2.id),
            ]
        )
        self.session.commit()

        service = MatchAnalyticsService()
        ro_session = _ReadOnlySessionGuard(self.session)

        # Full vs sliced batting report
        full_bat = service.get_batting_stats(
            ro_session,  # type: ignore[arg-type]
            AnalyticsScope(league_id=league.id),
        )
        self.assertEqual(full_bat.page.total_count, 4)
        self.assertEqual(len(full_bat.rows), 4)
        self.assertEqual(full_bat.overall_quality.accuracy, MetricAccuracy.EXACT)

        page_bat = service.get_batting_stats(
            ro_session,  # type: ignore[arg-type]
            AnalyticsScope(league_id=league.id),
            limit=2,
            offset=1,
        )
        self.assertEqual(page_bat.page, PageInfo(limit=2, offset=1, total_count=4))
        self.assertEqual(
            [r.player_id for r in page_bat.rows],
            [r.player_id for r in full_bat.rows[1:3]],
        )

        # Past-end pagination slice stays honest
        empty_slice = service.get_fielding_stats(
            ro_session,  # type: ignore[arg-type]
            AnalyticsScope(league_id=league.id),
            limit=2,
            offset=50,
        )
        self.assertEqual(empty_slice.rows, ())
        self.assertEqual(empty_slice.page.total_count, 2)
        self.assertEqual(empty_slice.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertIn(
            "pagination_offset_past_total_count",
            empty_slice.overall_quality.exclusion_reasons,
        )

        # Empty scope
        no_data = service.get_batting_stats(
            ro_session,  # type: ignore[arg-type]
            AnalyticsScope(league_id=999999),
        )
        self.assertEqual(no_data.rows, ())
        self.assertEqual(no_data.page.total_count, 0)
        self.assertEqual(no_data.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            no_data.overall_quality.source_completeness, SourceCompleteness.MISSING
        )

        # Remaining read-only service entrypoints succeed under _ReadOnlySessionGuard
        self.assertIsNotNone(
            service.get_match_analytics(
                ro_session, match_id=match.id  # type: ignore[arg-type]
            )
        )
        self.assertIsNotNone(
            service.get_innings_analytics(
                ro_session, inn.id  # type: ignore[arg-type]
            )
        )
        self.assertIsNotNone(
            service.get_match_partnerships(
                ro_session, match_id=match.id  # type: ignore[arg-type]
            )
        )
        bowl_report = service.get_bowling_stats(
            ro_session, AnalyticsScope(league_id=league.id)  # type: ignore[arg-type]
        )
        self.assertEqual(bowl_report.page.total_count, 2)
        self.assertEqual(bowl_report.overall_quality.accuracy, MetricAccuracy.EXACT)

    def test_off_crease_dismissal_single_and_multi_innings_downgrades_safely(
        self,
    ) -> None:
        league, _, t1, t2, match = self._create_match_graph(source_id="off-crease-test")
        b_only_off = self._create_player("Timed Out Only")
        b_multi = self._create_player("Batted Then Timed Out")
        b_anchor = self._create_player("Anchor NonStriker")
        bw = self._create_player("Bowler One")

        inn1 = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=12,
            wickets=1,
            balls=6,
            is_super_over=False,
        )
        inn2 = Innings(
            match_id=match.id,
            innings_number=2,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        self.session.add_all([inn1, inn2])
        self.session.flush()

        # Innings 1: b_multi faces 6 balls, scores 12 not out; b_only_off is timed out off-crease on ball 6
        deliveries_1 = [
            Delivery(
                innings_id=inn1.id,
                batter_id=b_multi.id,
                bowler_id=bw.id,
                non_striker_id=b_anchor.id,
                ball_number=i,
                over_number=0,
                ball_in_over=i,
                batter_runs=2,
                total_runs=2,
                is_legal_delivery=True,
            )
            for i in range(1, 7)
        ]
        # Innings 2: b_anchor faces 1 ball; b_multi is timed out off-crease without participating in a delivery
        d_2 = Delivery(
            innings_id=inn2.id,
            batter_id=b_anchor.id,
            bowler_id=bw.id,
            non_striker_id=b_only_off.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        # Note: use a second anchor so b_only_off is strictly off-crease across BOTH innings!
        b_anchor_2 = self._create_player("Anchor Two")
        d_2.non_striker_id = b_anchor_2.id
        self.session.add_all([*deliveries_1, d_2])
        self.session.flush()

        w_off_1 = DeliveryWicket(
            delivery_id=deliveries_1[-1].id,
            player_out_id=b_only_off.id,
            dismissal_kind=DismissalKind.TIMED_OUT,
            is_bowler_wicket=False,
        )
        w_off_2 = DeliveryWicket(
            delivery_id=d_2.id,
            player_out_id=b_multi.id,
            dismissal_kind=DismissalKind.TIMED_OUT,
            is_bowler_wicket=False,
        )
        self.session.add_all([w_off_1, w_off_2])
        self.session.commit()

        service = MatchAnalyticsService()
        report = service.get_batting_stats(
            self.session, AnalyticsScope(league_id=league.id)
        )
        by_id = {r.player_id: r for r in report.rows}

        # Case 1: 0 delivery-observed innings + 1 off-crease dismissal
        r_zero = by_id[b_only_off.id]
        self.assertEqual(r_zero.summary.innings_batted_observed, 0)
        self.assertEqual(r_zero.summary.dismissals, 1)
        self.assertIsNone(r_zero.summary.average)
        self.assertIsNone(r_zero.summary.strike_rate)
        self.assertEqual(r_zero.quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(r_zero.quality.source_completeness, SourceCompleteness.PARTIAL)
        self.assertEqual(r_zero.quality.sample_coverage, 0.0)
        self.assertEqual(r_zero.quality.excluded_count, 1)
        self.assertIn(
            "off_crease_dismissal_without_delivery_participation",
            r_zero.quality.exclusion_reasons,
        )

        # Case 2: 1 delivery-observed innings (not out) + 1 additional off-crease dismissal -> no crash!
        r_multi = by_id[b_multi.id]
        self.assertEqual(r_multi.summary.innings_batted_observed, 1)
        self.assertEqual(r_multi.summary.runs, 12)
        self.assertEqual(r_multi.summary.balls_faced, 6)
        self.assertEqual(r_multi.summary.dismissals, 1)
        self.assertIsNone(r_multi.summary.average)
        self.assertEqual(r_multi.summary.strike_rate, 200.0)
        self.assertEqual(r_multi.quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(r_multi.quality.source_completeness, SourceCompleteness.PARTIAL)
        self.assertEqual(r_multi.quality.sample_coverage, 0.5)
        self.assertEqual(r_multi.quality.excluded_count, 1)
        self.assertIn(
            "off_crease_dismissal_without_delivery_participation",
            r_multi.quality.exclusion_reasons,
        )
        self.assertEqual(report.overall_quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(
            report.overall_quality.source_completeness, SourceCompleteness.PARTIAL
        )
        self.assertTrue(
            any(
                w.code == "off_crease_dismissal_without_delivery_participation"
                for w in report.warnings
            )
        )

    def test_narrowed_player_and_phase_scopes_and_mixed_rulesets_consistency(
        self,
    ) -> None:
        unknown_league, _, u_t1, u_t2, u_match = self._create_match_graph(
            league_name="Unknown Regional League",
            source_id="u-narrow",
            league_id=1,
        )
        ipl_league, _, i_t1, i_t2, i_match = self._create_match_graph(
            league_name="Indian Premier League",
            source_id="i-narrow",
            league_id=42,
        )

        ipl_bat = self._create_player("IPL Batter")
        ipl_ns = self._create_player("IPL NonStriker")
        ipl_bowl = self._create_player("IPL Bowler")
        u_bat = self._create_player("Unknown Batter")
        u_bowl = self._create_player("Unknown Bowler")
        unplayed = self._create_player("Never Played")

        u_inn = Innings(
            match_id=u_match.id,
            innings_number=1,
            batting_team_id=u_t1.id,
            bowling_team_id=u_t2.id,
            runs=4,
            wickets=0,
            balls=6,
            is_super_over=False,
        )
        i_inn = Innings(
            match_id=i_match.id,
            innings_number=1,
            batting_team_id=i_t1.id,
            bowling_team_id=i_t2.id,
            runs=0,
            wickets=1,
            balls=6,
            is_super_over=False,
        )
        self.session.add_all([u_inn, i_inn])
        self.session.flush()

        # Unknown league plays in overs 10..10; IPL plays in overs 0..0
        deliveries: list[Delivery] = []
        for b in range(1, 7):
            deliveries.append(
                Delivery(
                    innings_id=u_inn.id,
                    batter_id=u_bat.id,
                    bowler_id=u_bowl.id,
                    non_striker_id=u_bat.id,
                    ball_number=b,
                    over_number=10,
                    ball_in_over=b,
                    batter_runs=0,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
            deliveries.append(
                Delivery(
                    innings_id=i_inn.id,
                    batter_id=ipl_bat.id,
                    bowler_id=ipl_bowl.id,
                    non_striker_id=ipl_ns.id,
                    ball_number=b,
                    over_number=0,
                    ball_in_over=b,
                    batter_runs=0,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
        self.session.add_all(deliveries)
        self.session.flush()
        self.session.add(
            DeliveryWicket(
                delivery_id=deliveries[-1].id,
                player_out_id=ipl_bat.id,
                dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
                is_bowler_wicket=True,
            )
        )
        self.session.commit()

        service = MatchAnalyticsService()

        # 1. Player-only IPL scope (without league_id) must NOT be contaminated by unknown league_id=1
        ipl_bowl_only = service.get_bowling_stats(
            self.session, AnalyticsScope(player_id=ipl_bowl.id)
        )
        self.assertEqual(ipl_bowl_only.provenance.league_ids, (42,))
        self.assertEqual(ipl_bowl_only.warnings, ())
        self.assertEqual(ipl_bowl_only.rows[0].maidens, 1)
        self.assertEqual(ipl_bowl_only.rows[0].quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(ipl_bowl_only.overall_quality.accuracy, MetricAccuracy.EXACT)

        # Zero-denominator batting stats preserved honestly (0 runs / 1 dismissal = 0.0, 0 balls = 0.0, or bowler wkt=0 average=None)
        ipl_bat_only = service.get_batting_stats(
            self.session, AnalyticsScope(player_id=ipl_ns.id)
        )
        self.assertEqual(ipl_bat_only.provenance.league_ids, (42,))
        self.assertIsNone(ipl_bat_only.rows[0].summary.average)
        self.assertIsNone(ipl_bat_only.rows[0].summary.strike_rate)

        # 2. Player scope with zero matching records must NOT inherit unrelated league provenance/warnings
        empty_player = service.get_bowling_stats(
            self.session, AnalyticsScope(player_id=unplayed.id)
        )
        self.assertEqual(empty_player.rows, ())
        self.assertEqual(empty_player.page.total_count, 0)
        self.assertEqual(empty_player.provenance.league_ids, ())
        self.assertEqual(empty_player.warnings, ())
        self.assertEqual(empty_player.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            empty_player.overall_quality.source_completeness, SourceCompleteness.MISSING
        )

        # 3. Phase-filtered over_start/over_end isolates IPL overs 0..5 from unknown over 10
        phase_bowl = service.get_bowling_stats(
            self.session, AnalyticsScope(over_start=0, over_end=5)
        )
        self.assertEqual(phase_bowl.provenance.league_ids, (42,))
        self.assertEqual(phase_bowl.overall_quality.accuracy, MetricAccuracy.EXACT)

        # 4. Combined IPL + Unknown competition fails closed
        combined_bowl = service.get_bowling_stats(self.session, AnalyticsScope())
        self.assertEqual(combined_bowl.provenance.league_ids, (1, 42))
        self.assertTrue(all(r.summary is None and r.maidens is None for r in combined_bowl.rows))
        self.assertEqual(combined_bowl.overall_quality.accuracy, MetricAccuracy.WITHHELD)

        # 5. Unsupported explicit match_format on IPL fails closed
        bad_fmt = service.get_bowling_stats(
            self.session,
            AnalyticsScope(league_id=ipl_league.id),
            match_format="ODI",
        )
        self.assertTrue(all(r.summary is None and r.maidens is None for r in bad_fmt.rows))
        self.assertTrue(
            any(
                w.code == "no_verified_ruleset_for_format_or_date"
                for w in bad_fmt.warnings
            )
        )
        self.assertTrue(
            any(
                w.code == "explicit_format_differs_from_competition_default"
                for w in bad_fmt.warnings
            )
        )

        # 6. Mixed verified competitions with same bpo=6 and different bpo (5 vs 6)
        r_a = CompetitionRuleSet(
            ruleset_version="comp-a-v1",
            league_id=1,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2026,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="test-comp-a",
            covers_official_playing_conditions=True,
            official_powerplays_verified=False,
        )
        r_b = CompetitionRuleSet(
            ruleset_version="comp-b-v1",
            league_id=1,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2026,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="test-comp-b",
            covers_official_playing_conditions=True,
            official_powerplays_verified=False,
        )
        r_five = CompetitionRuleSet(
            ruleset_version="comp-five-v1",
            league_id=1,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2026,
            balls_per_over=5,
            default_max_overs=20,
            fixed_phases=(),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="test-comp-five",
            covers_official_playing_conditions=True,
            official_powerplays_verified=False,
        )
        same_bpo_adapter = CompetitionRulesetAdapter(
            definitions=(
                CompetitionDefinition(
                    competition_key="comp_a",
                    league_name="Unknown Regional League",
                    rulesets=(r_a,),
                    default_match_format="T20",
                ),
                CompetitionDefinition(
                    competition_key="comp_b",
                    league_name="Indian Premier League",
                    rulesets=(r_b,),
                    default_match_format="T20",
                ),
            )
        )
        same_bpo_service = MatchAnalyticsService(competition_adapter=same_bpo_adapter)
        mixed_bowl = same_bpo_service.get_bowling_stats(self.session, AnalyticsScope())
        self.assertEqual(
            mixed_bowl.provenance.ruleset_versions, ("comp-a-v1", "comp-b-v1")
        )
        self.assertTrue(all(r.quality.accuracy == MetricAccuracy.ESTIMATED for r in mixed_bowl.rows))
        self.assertTrue(
            all(r.maidens_quality.accuracy == MetricAccuracy.ESTIMATED for r in mixed_bowl.rows)
        )
        self.assertEqual(mixed_bowl.overall_quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertIn(
            "mixed_competition_rulesets",
            mixed_bowl.overall_quality.exclusion_reasons,
        )
        self.assertTrue(any(w.code == "mixed_competition_rulesets" for w in mixed_bowl.warnings))

        diff_bpo_adapter = CompetitionRulesetAdapter(
            definitions=(
                CompetitionDefinition(
                    competition_key="comp_a",
                    league_name="Unknown Regional League",
                    rulesets=(r_a,),
                    default_match_format="T20",
                ),
                CompetitionDefinition(
                    competition_key="comp_five",
                    league_name="Indian Premier League",
                    rulesets=(r_five,),
                    default_match_format="T20",
                ),
            )
        )
        diff_bpo_service = MatchAnalyticsService(competition_adapter=diff_bpo_adapter)
        diff_bowl = diff_bpo_service.get_bowling_stats(self.session, AnalyticsScope())
        self.assertTrue(all(r.summary is None and r.maidens is None for r in diff_bowl.rows))
        self.assertTrue(all(r.quality.accuracy == MetricAccuracy.WITHHELD for r in diff_bowl.rows))
        self.assertEqual(diff_bowl.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertTrue(any(w.code == "mixed_ruleset_balls_per_over" for w in diff_bowl.warnings))

    def test_partial_reconciliation_coverage_missing_fielders_and_validation_order(
        self,
    ) -> None:
        _, _, t1, t2, match_empty_and_partial = self._create_match_graph(
            source_id="partial-cov-match"
        )
        b1 = self._create_player("Batter 1")
        b2 = self._create_player("Batter 2")
        b3 = self._create_player("Batter 3")
        b4 = self._create_player("Batter 4")
        bw = self._create_player("Bowler 1")

        # 1. Partial match: Innings 1 EXACT (6 balls, 10 runs) + Innings 2 WITHHELD empty (persisted 12 runs, 6 balls)
        inn_ok = Innings(
            match_id=match_empty_and_partial.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=10,
            wickets=2,
            balls=6,
            is_super_over=False,
        )
        inn_missing = Innings(
            match_id=match_empty_and_partial.id,
            innings_number=2,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=12,
            wickets=0,
            balls=6,
            is_super_over=False,
        )
        # 2. Zero-persisted runs vs positive observed runs + missing caught fielder + preserved C&B
        inn_zero_pers = Innings(
            match_id=match_empty_and_partial.id,
            innings_number=3,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=0,
            balls=1,
            is_super_over=True,
        )
        # 3. Runs match (6 == 6) but legal balls mismatch (persisted=2, observed=1)
        inn_balls_mismatch = Innings(
            match_id=match_empty_and_partial.id,
            innings_number=4,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=6,
            wickets=0,
            balls=2,
            is_super_over=True,
        )
        # 4. Observed runs exceed persisted (25 > 20)
        inn_exceeds = Innings(
            match_id=match_empty_and_partial.id,
            innings_number=5,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=20,
            wickets=0,
            balls=1,
            is_super_over=True,
        )
        # 5. Component mismatch (total_runs=4 != 2+0+0+0+0+0)
        inn_comp = Innings(
            match_id=match_empty_and_partial.id,
            innings_number=6,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=4,
            wickets=0,
            balls=1,
            is_super_over=True,
        )
        # 6. Empty stream with ZERO persisted totals
        inn_empty_zero = Innings(
            match_id=match_empty_and_partial.id,
            innings_number=7,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=0,
            balls=0,
            is_super_over=True,
        )
        self.session.add_all(
            [
                inn_ok,
                inn_missing,
                inn_zero_pers,
                inn_balls_mismatch,
                inn_exceeds,
                inn_comp,
                inn_empty_zero,
            ]
        )
        self.session.flush()

        ok_deliveries = [
            Delivery(
                innings_id=inn_ok.id,
                batter_id=b1.id if i == 1 else (b3.id if i == 2 else b4.id),
                bowler_id=bw.id,
                non_striker_id=b2.id,
                ball_number=i,
                over_number=0,
                ball_in_over=i,
                batter_runs=4 if i == 1 else (6 if i == 2 else 0),
                total_runs=4 if i == 1 else (6 if i == 2 else 0),
                is_legal_delivery=True,
            )
            for i in range(1, 7)
        ]
        d_zero_pers = Delivery(
            innings_id=inn_zero_pers.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=5,
            total_runs=5,
            is_legal_delivery=True,
        )
        d_balls = Delivery(
            innings_id=inn_balls_mismatch.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        d_exceeds = Delivery(
            innings_id=inn_exceeds.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=25,
            total_runs=25,
            is_legal_delivery=True,
        )
        d_comp = Delivery(
            innings_id=inn_comp.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=2,
            total_runs=4,
            is_legal_delivery=True,
        )
        self.session.add_all(
            [*ok_deliveries, d_zero_pers, d_balls, d_exceeds, d_comp]
        )
        self.session.flush()

        # In inn_ok: 1 CAUGHT without DeliveryFielder row + 1 CAUGHT_AND_BOWLED
        self.session.add_all(
            [
                DeliveryWicket(
                    delivery_id=ok_deliveries[0].id,
                    player_out_id=b1.id,
                    dismissal_kind=DismissalKind.CAUGHT,
                    is_bowler_wicket=True,
                ),
                DeliveryWicket(
                    delivery_id=ok_deliveries[1].id,
                    player_out_id=b3.id,
                    dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
                    is_bowler_wicket=True,
                ),
            ]
        )
        self.session.commit()

        service = MatchAnalyticsService()

        # Match with ONLY inn_ok + inn_missing via another match for pure 2-innings test
        _, _, pt1, pt2, p_match = self._create_match_graph(source_id="two-inn-partial")
        p_inn1 = Innings(
            match_id=p_match.id,
            innings_number=1,
            batting_team_id=pt1.id,
            bowling_team_id=pt2.id,
            runs=4,
            wickets=0,
            balls=6,
            is_super_over=False,
        )
        p_inn2 = Innings(
            match_id=p_match.id,
            innings_number=2,
            batting_team_id=pt2.id,
            bowling_team_id=pt1.id,
            runs=12,
            wickets=0,
            balls=6,
            is_super_over=False,
        )
        self.session.add_all([p_inn1, p_inn2])
        self.session.flush()
        self.session.add_all(
            [
                Delivery(
                    innings_id=p_inn1.id,
                    batter_id=b1.id,
                    bowler_id=bw.id,
                    non_striker_id=b2.id,
                    ball_number=i,
                    over_number=0,
                    ball_in_over=i,
                    batter_runs=4 if i == 1 else 0,
                    total_runs=4 if i == 1 else 0,
                    is_legal_delivery=True,
                )
                for i in range(1, 7)
            ]
        )
        self.session.commit()

        partial_match_res = service.get_match_analytics(
            self.session, match_id=p_match.id
        )
        assert partial_match_res is not None
        self.assertEqual(partial_match_res.match_quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(
            partial_match_res.match_quality.source_completeness,
            SourceCompleteness.PARTIAL,
        )
        self.assertEqual(partial_match_res.match_quality.included_count, 6)
        self.assertEqual(partial_match_res.match_quality.excluded_count, 6)
        self.assertAlmostEqual(partial_match_res.match_quality.sample_coverage, 0.5)

        # Individual partial innings checks (D)
        r_zp = service.get_innings_analytics(self.session, inn_zero_pers.id)
        assert r_zp is not None
        self.assertEqual(r_zp.totals_quality.source_completeness, SourceCompleteness.PARTIAL)
        self.assertGreater(r_zp.totals_quality.sample_coverage, 0.0)
        self.assertLess(r_zp.totals_quality.sample_coverage, 1.0)

        r_bm = service.get_innings_analytics(self.session, inn_balls_mismatch.id)
        assert r_bm is not None
        self.assertEqual(r_bm.totals_quality.source_completeness, SourceCompleteness.PARTIAL)
        self.assertAlmostEqual(r_bm.totals_quality.sample_coverage, 0.5)

        r_exc = service.get_innings_analytics(self.session, inn_exceeds.id)
        assert r_exc is not None
        self.assertEqual(r_exc.totals_quality.source_completeness, SourceCompleteness.PARTIAL)
        self.assertAlmostEqual(r_exc.totals_quality.sample_coverage, 0.8)
        self.assertAlmostEqual(r_exc.partnership_runs_quality.sample_coverage, 0.8)

        r_comp = service.get_innings_analytics(self.session, inn_comp.id)
        assert r_comp is not None
        self.assertEqual(r_comp.totals_quality.excluded_count, 1)
        self.assertEqual(r_comp.totals_quality.sample_coverage, 0.0)

        r_ez = service.get_innings_analytics(self.session, inn_empty_zero.id)
        assert r_ez is not None
        self.assertEqual(r_ez.totals_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(r_ez.totals_quality.source_completeness, SourceCompleteness.MISSING)
        self.assertEqual(r_ez.totals_quality.excluded_count, 0)
        self.assertIn("empty_delivery_stream", r_ez.totals_quality.exclusion_reasons)

        # Missing caught fielder downgrades fielding quality while preserving C&B (E)
        fld_match_res = service.get_match_analytics(
            self.session, match_id=match_empty_and_partial.id
        )
        assert fld_match_res is not None
        self.assertEqual(len(fld_match_res.fielding_summaries), 1)
        bowler_fld = fld_match_res.fielding_summaries[0]
        self.assertEqual(bowler_fld.raw.caught_and_bowled, 1)
        self.assertEqual(bowler_fld.raw.catches, 1)
        self.assertEqual(bowler_fld.quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(bowler_fld.quality.source_completeness, SourceCompleteness.PARTIAL)
        self.assertEqual(bowler_fld.quality.excluded_count, 1)
        self.assertAlmostEqual(bowler_fld.quality.sample_coverage, 0.5)
        self.assertTrue(
            any(
                w.code == "caught_wicket_missing_fielder_attribution"
                for w in fld_match_res.warnings
            )
        )

        fld_report = service.get_fielding_stats(
            self.session, AnalyticsScope(match_id=match_empty_and_partial.id)
        )
        self.assertEqual(len(fld_report.rows), 1)
        self.assertEqual(fld_report.rows[0].quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(fld_report.overall_quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertTrue(
            any(
                w.code == "caught_wicket_missing_fielder_attribution"
                for w in fld_report.warnings
            )
        )

        # Validation ordering BEFORE returning None on nonexistent matches & zero-innings match
        with self.assertRaises(ValueError):
            service.get_match_analytics(
                self.session, match_id=999999, match_format="   "
            )
        with self.assertRaises(ValueError):
            service.get_match_analytics(
                self.session,
                match_id=999999,
                super_over_filter="bad",  # type: ignore[arg-type]
            )
        with self.assertRaises(ValueError):
            service.get_match_partnerships(
                self.session,
                match_source_id="nonexistent",
                completion_overrides={True: InningsCompletionState.COMPLETED},
            )
        with self.assertRaises(ValueError):
            service.get_innings_analytics(
                self.session, 999999, completion_state="completed"  # type: ignore[arg-type]
            )
        with self.assertRaises(ValueError):
            service.get_batting_stats(self.session, limit=0)

        # Match with zero innings returns cleanly without aggregate queries
        _, _, _, _, zero_inn_match = self._create_match_graph(source_id="zero-innings")
        self.session.commit()
        zero_res = service.get_match_analytics(
            self.session, match_id=zero_inn_match.id
        )
        assert zero_res is not None
        self.assertEqual(zero_res.regulation_innings, ())
        self.assertEqual(zero_res.match_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(zero_res.match_quality.source_completeness, SourceCompleteness.MISSING)

    def test_fielding_report_missing_catches_never_multiplied_across_fielders(
        self,
    ) -> None:
        service = MatchAnalyticsService()

        # Scenario 1: 1 unattributed caught dismissal and 1 fielder (1 catch)
        _, _, t1_a, t2_a, m_1f = self._create_match_graph(source_id="fld-1x1")
        bat_a = self._create_player("Bat A")
        bat_a_ns = self._create_player("Bat A NS")
        bw_a = self._create_player("Bowler A")
        fl_a = self._create_player("Fielder A")

        inn_1f = Innings(
            match_id=m_1f.id,
            innings_number=1,
            batting_team_id=t1_a.id,
            bowling_team_id=t2_a.id,
            runs=0,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        self.session.add(inn_1f)
        self.session.flush()
        d1 = Delivery(
            innings_id=inn_1f.id,
            batter_id=bat_a.id,
            bowler_id=bw_a.id,
            non_striker_id=bat_a_ns.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d2 = Delivery(
            innings_id=inn_1f.id,
            batter_id=bat_a_ns.id,
            bowler_id=bw_a.id,
            non_striker_id=bat_a.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2])
        self.session.flush()
        w1 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=bat_a.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w2_unattr = DeliveryWicket(
            delivery_id=d2.id,
            player_out_id=bat_a_ns.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        self.session.add_all([w1, w2_unattr])
        self.session.flush()
        self.session.add(DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=fl_a.id))
        self.session.commit()

        rep_1f = service.get_fielding_stats(
            self.session, AnalyticsScope(match_id=m_1f.id)
        )
        self.assertEqual(len(rep_1f.rows), 1)
        self.assertEqual(rep_1f.rows[0].quality.excluded_count, 1)
        self.assertAlmostEqual(rep_1f.rows[0].quality.sample_coverage, 0.5)
        self.assertEqual(rep_1f.overall_quality.included_count, 1)
        self.assertEqual(rep_1f.overall_quality.excluded_count, 1)
        self.assertAlmostEqual(rep_1f.overall_quality.sample_coverage, 0.5)

        # Scenario 2: 1 unattributed caught dismissal and 5 distinct fielders (1 catch each)
        _, _, t1_b, t2_b, m_5f = self._create_match_graph(source_id="fld-5x1")
        bw_b = self._create_player("Bowler B")
        ns_b = self._create_player("NS B")
        batters_b = [self._create_player(f"Bat B{i}") for i in range(6)]
        fielders_b = [self._create_player(f"Fielder B{i}") for i in range(5)]

        inn_5f = Innings(
            match_id=m_5f.id,
            innings_number=1,
            batting_team_id=t1_b.id,
            bowling_team_id=t2_b.id,
            runs=0,
            wickets=6,
            balls=6,
            is_super_over=False,
        )
        self.session.add(inn_5f)
        self.session.flush()
        d_5f = [
            Delivery(
                innings_id=inn_5f.id,
                batter_id=batters_b[i].id,
                bowler_id=bw_b.id,
                non_striker_id=ns_b.id,
                ball_number=i + 1,
                over_number=0,
                ball_in_over=i + 1,
                batter_runs=0,
                total_runs=0,
                is_legal_delivery=True,
            )
            for i in range(6)
        ]
        self.session.add_all(d_5f)
        self.session.flush()
        wkts_5f = [
            DeliveryWicket(
                delivery_id=d_5f[i].id,
                player_out_id=batters_b[i].id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            )
            for i in range(6)
        ]
        self.session.add_all(wkts_5f)
        self.session.flush()
        # First 5 caught wickets attributed to 5 distinct fielders; 6th lacks DeliveryFielder
        self.session.add_all(
            [
                DeliveryFielder(
                    delivery_wicket_id=wkts_5f[i].id, fielder_id=fielders_b[i].id
                )
                for i in range(5)
            ]
        )
        self.session.commit()

        rep_5f = service.get_fielding_stats(
            self.session, AnalyticsScope(match_id=m_5f.id)
        )
        self.assertEqual(len(rep_5f.rows), 5)
        for row in rep_5f.rows:
            self.assertEqual(row.quality.accuracy, MetricAccuracy.ESTIMATED)
            self.assertEqual(row.quality.source_completeness, SourceCompleteness.PARTIAL)
            self.assertEqual(row.quality.excluded_count, 1)
            self.assertAlmostEqual(row.quality.sample_coverage, 0.5)
        self.assertEqual(rep_5f.overall_quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(
            rep_5f.overall_quality.source_completeness, SourceCompleteness.PARTIAL
        )
        self.assertEqual(rep_5f.overall_quality.included_count, 5)
        self.assertEqual(rep_5f.overall_quality.excluded_count, 1)
        self.assertAlmostEqual(rep_5f.overall_quality.sample_coverage, 5 / 6)

        # Scenario 3: Multiple unattributed caught dismissals (2) + multiple fielders (3) + preserved C&B (1)
        _, _, t1_c, t2_c, m_multi = self._create_match_graph(source_id="fld-multi")
        bw_c = self._create_player("Bowler C")
        ns_c = self._create_player("NS C")
        batters_c = [self._create_player(f"Bat C{i}") for i in range(6)]
        fielders_c = [self._create_player(f"Fielder C{i}") for i in range(2)]

        inn_multi = Innings(
            match_id=m_multi.id,
            innings_number=1,
            batting_team_id=t1_c.id,
            bowling_team_id=t2_c.id,
            runs=0,
            wickets=6,
            balls=6,
            is_super_over=False,
        )
        self.session.add(inn_multi)
        self.session.flush()
        d_multi = [
            Delivery(
                innings_id=inn_multi.id,
                batter_id=batters_c[i].id,
                bowler_id=bw_c.id,
                non_striker_id=ns_c.id,
                ball_number=i + 1,
                over_number=0,
                ball_in_over=i + 1,
                batter_runs=0,
                total_runs=0,
                is_legal_delivery=True,
            )
            for i in range(6)
        ]
        self.session.add_all(d_multi)
        self.session.flush()
        wkts_multi = [
            DeliveryWicket(
                delivery_id=d_multi[0].id,
                player_out_id=batters_c[0].id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            ),
            DeliveryWicket(
                delivery_id=d_multi[1].id,
                player_out_id=batters_c[1].id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            ),
            DeliveryWicket(
                delivery_id=d_multi[2].id,
                player_out_id=batters_c[2].id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            ),
            DeliveryWicket(
                delivery_id=d_multi[3].id,
                player_out_id=batters_c[3].id,
                dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
                is_bowler_wicket=True,
            ),
            DeliveryWicket(
                delivery_id=d_multi[4].id,
                player_out_id=batters_c[4].id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            ),
            DeliveryWicket(
                delivery_id=d_multi[5].id,
                player_out_id=batters_c[5].id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            ),
        ]
        self.session.add_all(wkts_multi)
        self.session.flush()
        # 3 attributed catches (fielders_c[0]=2, fielders_c[1]=1) + 1 C&B (bw_c=1) + 2 unattributed
        self.session.add_all(
            [
                DeliveryFielder(
                    delivery_wicket_id=wkts_multi[0].id, fielder_id=fielders_c[0].id
                ),
                DeliveryFielder(
                    delivery_wicket_id=wkts_multi[1].id, fielder_id=fielders_c[0].id
                ),
                DeliveryFielder(
                    delivery_wicket_id=wkts_multi[2].id, fielder_id=fielders_c[1].id
                ),
            ]
        )
        self.session.commit()

        rep_multi = service.get_fielding_stats(
            self.session, AnalyticsScope(match_id=m_multi.id)
        )
        self.assertEqual(len(rep_multi.rows), 3)
        by_pid = {r.player_id: r for r in rep_multi.rows}
        self.assertEqual(by_pid[bw_c.id].raw.caught_and_bowled, 1)
        self.assertEqual(by_pid[bw_c.id].raw.catches, 1)
        self.assertEqual(by_pid[fielders_c[0].id].raw.catches, 2)
        self.assertEqual(by_pid[fielders_c[1].id].raw.catches, 1)
        for row in rep_multi.rows:
            self.assertEqual(row.quality.excluded_count, 2)
            self.assertEqual(row.quality.accuracy, MetricAccuracy.ESTIMATED)
            self.assertEqual(row.quality.source_completeness, SourceCompleteness.PARTIAL)
        self.assertEqual(rep_multi.overall_quality.included_count, 4)
        self.assertEqual(rep_multi.overall_quality.excluded_count, 2)
        self.assertAlmostEqual(rep_multi.overall_quality.sample_coverage, 4 / 6)

    def test_super_over_only_empty_scopes_preserve_exact_scope_exclusions(
        self,
    ) -> None:
        league, season, t1, t2, match_so_only = self._create_match_graph(
            source_id="so-only-match",
            year=2025,
            match_date=date(2025, 4, 20),
        )
        p_so_bat = self._create_player("SO Only Batter")
        p_so_ns = self._create_player("SO Only NS")
        p_so_bowl = self._create_player("SO Only Bowler")
        p_so_fld = self._create_player("SO Only Fielder")
        p_unused = self._create_player("No Appearances")

        # Match containing ONLY Super Over innings
        so_inn = Innings(
            match_id=match_so_only.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=10,
            wickets=1,
            balls=4,
            is_super_over=True,
        )
        self.session.add(so_inn)
        self.session.flush()

        # 4 deliveries in over 0 + 1 wide delivery in over 0 (4 balls_faced for batter, 5 deliveries bowled)
        deliveries = [
            Delivery(
                innings_id=so_inn.id,
                batter_id=p_so_bat.id,
                bowler_id=p_so_bowl.id,
                non_striker_id=p_so_ns.id,
                ball_number=1,
                over_number=0,
                ball_in_over=1,
                batter_runs=4,
                total_runs=4,
                is_legal_delivery=True,
            ),
            Delivery(
                innings_id=so_inn.id,
                batter_id=p_so_bat.id,
                bowler_id=p_so_bowl.id,
                non_striker_id=p_so_ns.id,
                ball_number=2,
                over_number=0,
                ball_in_over=2,
                batter_runs=0,
                wide_runs=1,
                total_runs=1,
                is_legal_delivery=False,
            ),
            Delivery(
                innings_id=so_inn.id,
                batter_id=p_so_bat.id,
                bowler_id=p_so_bowl.id,
                non_striker_id=p_so_ns.id,
                ball_number=3,
                over_number=0,
                ball_in_over=2,
                batter_runs=5,
                total_runs=5,
                is_legal_delivery=True,
            ),
            Delivery(
                innings_id=so_inn.id,
                batter_id=p_so_bat.id,
                bowler_id=p_so_bowl.id,
                non_striker_id=p_so_ns.id,
                ball_number=4,
                over_number=0,
                ball_in_over=3,
                batter_runs=0,
                total_runs=0,
                is_legal_delivery=True,
            ),
            Delivery(
                innings_id=so_inn.id,
                batter_id=p_so_bat.id,
                bowler_id=p_so_bowl.id,
                non_striker_id=p_so_ns.id,
                ball_number=5,
                over_number=0,
                ball_in_over=4,
                batter_runs=0,
                total_runs=0,
                is_legal_delivery=True,
            ),
        ]
        self.session.add_all(deliveries)
        self.session.flush()
        w_so = DeliveryWicket(
            delivery_id=deliveries[-1].id,
            player_out_id=p_so_bat.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        self.session.add(w_so)
        self.session.flush()
        self.session.add(
            DeliveryFielder(delivery_wicket_id=w_so.id, fielder_id=p_so_fld.id)
        )
        self.session.commit()

        service = MatchAnalyticsService()

        # 4. Match containing ONLY Super Over innings under SuperOverFilter.EXCLUDE
        match_excl = service.get_match_analytics(
            self.session,
            match_id=match_so_only.id,
            super_over_filter=SuperOverFilter.EXCLUDE,
        )
        assert match_excl is not None
        self.assertEqual(match_excl.regulation_innings, ())
        self.assertEqual(match_excl.super_over_innings, ())
        self.assertEqual(match_excl.match_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            match_excl.match_quality.source_completeness, SourceCompleteness.MISSING
        )
        self.assertEqual(match_excl.match_quality.included_count, 0)
        self.assertEqual(match_excl.match_quality.excluded_count, 0)
        self.assertEqual(match_excl.match_quality.sample_coverage, 0.0)
        self.assertEqual(match_excl.match_quality.scope_excluded_count, 5)

        # 1. Player with ONLY Super Over batting appearances (5 SO deliveries excluded; 4 balls faced + 1 wide)
        bat_so = service.get_batting_stats(
            self.session,
            AnalyticsScope(
                player_id=p_so_bat.id, super_over_filter=SuperOverFilter.EXCLUDE
            ),
        )
        self.assertEqual(bat_so.rows, ())
        self.assertEqual(bat_so.page.total_count, 0)
        self.assertEqual(bat_so.provenance.league_ids, ())
        self.assertEqual(bat_so.warnings, ())
        self.assertEqual(bat_so.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            bat_so.overall_quality.source_completeness, SourceCompleteness.MISSING
        )
        self.assertEqual(bat_so.overall_quality.included_count, 0)
        self.assertEqual(bat_so.overall_quality.sample_coverage, 0.0)
        self.assertEqual(bat_so.overall_quality.scope_excluded_count, 5)

        # 2. Player with ONLY Super Over bowling appearances (5 deliveries bowled)
        bowl_so = service.get_bowling_stats(
            self.session,
            AnalyticsScope(
                player_id=p_so_bowl.id, super_over_filter=SuperOverFilter.EXCLUDE
            ),
        )
        self.assertEqual(bowl_so.rows, ())
        self.assertEqual(bowl_so.overall_quality.scope_excluded_count, 5)
        self.assertEqual(bowl_so.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            bowl_so.overall_quality.source_completeness, SourceCompleteness.MISSING
        )

        # 3. Player with ONLY Super Over fielding appearances (1 catch)
        fld_so = service.get_fielding_stats(
            self.session,
            AnalyticsScope(
                player_id=p_so_fld.id, super_over_filter=SuperOverFilter.EXCLUDE
            ),
        )
        self.assertEqual(fld_so.rows, ())
        self.assertEqual(fld_so.overall_quality.scope_excluded_count, 1)
        self.assertEqual(fld_so.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            fld_so.overall_quality.source_completeness, SourceCompleteness.MISSING
        )

        # 5. Empty player scope with NO Super Over appearances -> scope_excluded_count=0
        unused_rep = service.get_batting_stats(
            self.session,
            AnalyticsScope(
                player_id=p_unused.id, super_over_filter=SuperOverFilter.EXCLUDE
            ),
        )
        self.assertEqual(unused_rep.overall_quality.scope_excluded_count, 0)
        self.assertEqual(unused_rep.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(
            unused_rep.overall_quality.source_completeness, SourceCompleteness.MISSING
        )

        # 6. Combined with venue, season_year, and over window filters (matching vs non-matching)
        matched_filters = service.get_bowling_stats(
            self.session,
            AnalyticsScope(
                player_id=p_so_bowl.id,
                venue_id=match_so_only.venue_id,
                season_year=2025,
                over_start=0,
                over_end=0,
                super_over_filter=SuperOverFilter.EXCLUDE,
            ),
        )
        self.assertEqual(matched_filters.overall_quality.scope_excluded_count, 5)

        mismatched_phase = service.get_bowling_stats(
            self.session,
            AnalyticsScope(
                player_id=p_so_bowl.id,
                venue_id=match_so_only.venue_id,
                season_year=2025,
                over_start=1,
                over_end=5,
                super_over_filter=SuperOverFilter.EXCLUDE,
            ),
        )
        self.assertEqual(mismatched_phase.overall_quality.scope_excluded_count, 0)

    def test_mixed_ruleset_reason_consistency_with_format_conflict_warning(
        self,
    ) -> None:
        _, _, t1_a, t2_a, m_a = self._create_match_graph(
            league_name="Format Conflict Comp A",
            source_id="mix-fmt-a",
        )
        _, _, t1_b, t2_b, m_b = self._create_match_graph(
            league_name="Format Default Comp B",
            source_id="mix-fmt-b",
        )
        bat_a = self._create_player("Mix Bat A")
        ns_a = self._create_player("Mix NS A")
        bw_a = self._create_player("Mix Bowl A")
        fl_a = self._create_player("Mix Fld A")
        bat_b = self._create_player("Mix Bat B")
        ns_b = self._create_player("Mix NS B")
        bw_b = self._create_player("Mix Bowl B")
        fl_b = self._create_player("Mix Fld B")

        inn_a = Innings(
            match_id=m_a.id,
            innings_number=1,
            batting_team_id=t1_a.id,
            bowling_team_id=t2_a.id,
            runs=4,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        inn_b = Innings(
            match_id=m_b.id,
            innings_number=1,
            batting_team_id=t1_b.id,
            bowling_team_id=t2_b.id,
            runs=6,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        self.session.add_all([inn_a, inn_b])
        self.session.flush()

        da = Delivery(
            innings_id=inn_a.id,
            batter_id=bat_a.id,
            bowler_id=bw_a.id,
            non_striker_id=ns_a.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        db = Delivery(
            innings_id=inn_b.id,
            batter_id=bat_b.id,
            bowler_id=bw_b.id,
            non_striker_id=ns_b.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        self.session.add_all([da, db])
        self.session.flush()
        wa = DeliveryWicket(
            delivery_id=da.id,
            player_out_id=bat_a.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        wb = DeliveryWicket(
            delivery_id=db.id,
            player_out_id=bat_b.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        self.session.add_all([wa, wb])
        self.session.flush()
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=wa.id, fielder_id=fl_a.id),
                DeliveryFielder(delivery_wicket_id=wb.id, fielder_id=fl_b.id),
            ]
        )
        self.session.commit()

        r_a_odi = CompetitionRuleSet(
            ruleset_version="alpha-odi-v1",
            league_id=1,
            match_format="ODI",
            effective_from_year=2020,
            effective_to_year=2026,
            balls_per_over=6,
            default_max_overs=50,
            fixed_phases=(),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="alpha-odi",
            covers_official_playing_conditions=True,
            official_powerplays_verified=False,
        )
        r_a = CompetitionRuleSet(
            ruleset_version="alpha-t20-v1",
            league_id=1,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2026,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="alpha",
            covers_official_playing_conditions=True,
            official_powerplays_verified=False,
        )
        r_b = CompetitionRuleSet(
            ruleset_version="beta-t20-v1",
            league_id=1,
            match_format="T20",
            effective_from_year=2020,
            effective_to_year=2026,
            balls_per_over=6,
            default_max_overs=20,
            fixed_phases=(),
            tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
            evidence_reference="beta",
            covers_official_playing_conditions=True,
            official_powerplays_verified=False,
        )
        adapter = CompetitionRulesetAdapter(
            definitions=(
                CompetitionDefinition(
                    competition_key="comp_fmt_a",
                    league_name="Format Conflict Comp A",
                    default_match_format="ODI",  # triggers explicit_format_differs_from_competition_default
                    rulesets=(r_a_odi, r_a),
                ),
                CompetitionDefinition(
                    competition_key="comp_fmt_b",
                    league_name="Format Default Comp B",
                    default_match_format="T20",
                    rulesets=(r_b,),
                ),
            )
        )
        service = MatchAnalyticsService(competition_adapter=adapter)

        for report_fn in (
            service.get_batting_stats,
            service.get_bowling_stats,
            service.get_fielding_stats,
        ):
            report = report_fn(self.session, AnalyticsScope(), match_format="T20")
            self.assertEqual(
                report.provenance.ruleset_versions,
                ("alpha-t20-v1", "beta-t20-v1"),
            )
            self.assertEqual(
                report.overall_quality.accuracy, MetricAccuracy.ESTIMATED
            )
            self.assertIn(
                "mixed_competition_rulesets",
                report.overall_quality.exclusion_reasons,
            )
            self.assertIn(
                "explicit_format_differs_from_competition_default",
                report.overall_quality.exclusion_reasons,
            )
            warning_codes = {w.code for w in report.warnings}
            self.assertIn("mixed_competition_rulesets", warning_codes)
            self.assertIn(
                "explicit_format_differs_from_competition_default", warning_codes
            )
            for row in report.rows:
                self.assertEqual(row.quality.accuracy, MetricAccuracy.ESTIMATED)
                self.assertEqual(
                    row.quality.exclusion_reasons,
                    ("mixed_competition_rulesets",),
                )
                if hasattr(row, "maidens_quality"):
                    self.assertEqual(
                        row.maidens_quality.accuracy, MetricAccuracy.ESTIMATED
                    )
                    self.assertEqual(
                        row.maidens_quality.exclusion_reasons,
                        ("mixed_competition_rulesets",),
                    )

    def test_fielding_report_quality_is_pagination_independent_across_partitions(
        self,
    ) -> None:
        _, _, t1, t2, match = self._create_match_graph(source_id="fld-paginated-both")
        bw = self._create_player("Bowler P")
        ns = self._create_player("NS P")
        batters = [self._create_player(f"Bat P{i}") for i in range(9)]
        # Deterministic player ID order: F1, F2 in regulation (catches), F3, F4 in Super Over (catches)
        f1 = self._create_player("Fielder Reg 1")
        f2 = self._create_player("Fielder Reg 2")
        f3 = self._create_player("Fielder SO 1")
        f4 = self._create_player("Fielder SO 2")

        # Regulation innings: 2 attributed catches (f1=1, f2=1) + 2 missing caught fielders
        reg_inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=4,
            balls=4,
            is_super_over=False,
        )
        # Super Over innings: 2 attributed catches (f3=1, f4=1) + 3 missing caught fielders
        so_inn = Innings(
            match_id=match.id,
            innings_number=3,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=0,
            wickets=5,
            balls=5,
            is_super_over=True,
        )
        self.session.add_all([reg_inn, so_inn])
        self.session.flush()

        reg_d = [
            Delivery(
                innings_id=reg_inn.id,
                batter_id=batters[i].id,
                bowler_id=bw.id,
                non_striker_id=ns.id,
                ball_number=i + 1,
                over_number=0,
                ball_in_over=i + 1,
                batter_runs=0,
                total_runs=0,
                is_legal_delivery=True,
            )
            for i in range(4)
        ]
        so_d = [
            Delivery(
                innings_id=so_inn.id,
                batter_id=batters[4 + i].id,
                bowler_id=bw.id,
                non_striker_id=ns.id,
                ball_number=i + 1,
                over_number=0,
                ball_in_over=i + 1,
                batter_runs=0,
                total_runs=0,
                is_legal_delivery=True,
            )
            for i in range(5)
        ]
        self.session.add_all([*reg_d, *so_d])
        self.session.flush()

        reg_w = [
            DeliveryWicket(
                delivery_id=d.id,
                player_out_id=d.batter_id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            )
            for d in reg_d
        ]
        so_w = [
            DeliveryWicket(
                delivery_id=d.id,
                player_out_id=d.batter_id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            )
            for d in so_d
        ]
        self.session.add_all([*reg_w, *so_w])
        self.session.flush()

        # Attribute first 2 catches in reg (f1, f2 -> 2 missing) and first 2 catches in SO (f3, f4 -> 3 missing)
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=reg_w[0].id, fielder_id=f1.id),
                DeliveryFielder(delivery_wicket_id=reg_w[1].id, fielder_id=f2.id),
                DeliveryFielder(delivery_wicket_id=so_w[0].id, fielder_id=f3.id),
                DeliveryFielder(delivery_wicket_id=so_w[1].id, fielder_id=f4.id),
            ]
        )
        self.session.commit()

        service = MatchAnalyticsService()
        scope_include = AnalyticsScope(
            match_id=match.id, super_over_filter=SuperOverFilter.INCLUDE
        )

        # Full-scope expectations under INCLUDE:
        # Attributed = 4 (2 reg + 2 SO), Missing = 5 (2 reg + 3 SO), Coverage = 4 / 9
        pages = [
            service.get_fielding_stats(self.session, scope_include, limit=2, offset=0),  # Reg only
            service.get_fielding_stats(self.session, scope_include, limit=2, offset=2),  # SO only
            service.get_fielding_stats(self.session, scope_include, limit=2, offset=1),  # Mixed Reg + SO
            service.get_fielding_stats(self.session, scope_include, limit=3, offset=0),  # Different page size (partial mixed)
            service.get_fielding_stats(self.session, scope_include, limit=1, offset=0),  # Single-row page
            service.get_fielding_stats(self.session, scope_include, limit=2, offset=50), # Past-end empty page
        ]

        # Verify partition layout across pages
        self.assertEqual([r.player_id for r in pages[0].rows], [f1.id, f2.id])
        self.assertEqual([r.is_super_over for r in pages[0].rows], [False, False])
        self.assertEqual([r.player_id for r in pages[1].rows], [f3.id, f4.id])
        self.assertEqual([r.is_super_over for r in pages[1].rows], [True, True])
        self.assertEqual([r.player_id for r in pages[2].rows], [f2.id, f3.id])
        self.assertEqual([r.is_super_over for r in pages[2].rows], [False, True])
        self.assertEqual(pages[5].rows, ())

        for page_report in pages:
            self.assertEqual(page_report.page.total_count, 4)
            self.assertEqual(page_report.overall_quality.included_count, 4)
            self.assertEqual(page_report.overall_quality.excluded_count, 5)
            self.assertAlmostEqual(
                page_report.overall_quality.sample_coverage, 4 / 9
            )
            self.assertEqual(
                page_report.overall_quality.source_completeness,
                SourceCompleteness.PARTIAL,
            )
            self.assertIn(
                "caught_wicket_missing_fielder_attribution",
                page_report.overall_quality.exclusion_reasons,
            )
            self.assertTrue(
                any(
                    w.code == "caught_wicket_missing_fielder_attribution"
                    and w.context_dict()["caught_without_fielder_rows"] == 5
                    for w in page_report.warnings
                )
            )
            for r in page_report.rows:
                expected_row_missing = 3 if r.is_super_over else 2
                self.assertEqual(r.quality.excluded_count, expected_row_missing)
                self.assertAlmostEqual(
                    r.quality.sample_coverage, 1 / (1 + expected_row_missing)
                )

        # Filtered scope excluding Super Over partition -> 2 attributed, 2 missing, 2 SO exclusions
        scope_exclude = AnalyticsScope(
            match_id=match.id, super_over_filter=SuperOverFilter.EXCLUDE
        )
        excl_p1 = service.get_fielding_stats(
            self.session, scope_exclude, limit=1, offset=0
        )
        excl_p2 = service.get_fielding_stats(
            self.session, scope_exclude, limit=1, offset=1
        )
        excl_past = service.get_fielding_stats(
            self.session, scope_exclude, limit=1, offset=20
        )
        for rep in (excl_p1, excl_p2, excl_past):
            self.assertEqual(rep.page.total_count, 2)
            self.assertEqual(rep.overall_quality.included_count, 2)
            self.assertEqual(rep.overall_quality.excluded_count, 2)
            self.assertAlmostEqual(rep.overall_quality.sample_coverage, 0.5)
            self.assertEqual(rep.overall_quality.scope_excluded_count, 2)

        # Clean scope with ZERO missing catches remains pagination-independent and EXACT
        _, _, ct1, ct2, clean_match = self._create_match_graph(source_id="fld-clean-pag")
        cf1 = self._create_player("Clean F1")
        cf2 = self._create_player("Clean F2")
        c_inn = Innings(
            match_id=clean_match.id,
            innings_number=1,
            batting_team_id=ct1.id,
            bowling_team_id=ct2.id,
            runs=0,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        self.session.add(c_inn)
        self.session.flush()
        cd1 = Delivery(
            innings_id=c_inn.id,
            batter_id=batters[0].id,
            bowler_id=bw.id,
            non_striker_id=ns.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        cd2 = Delivery(
            innings_id=c_inn.id,
            batter_id=batters[1].id,
            bowler_id=bw.id,
            non_striker_id=ns.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add_all([cd1, cd2])
        self.session.flush()
        cw1 = DeliveryWicket(
            delivery_id=cd1.id,
            player_out_id=batters[0].id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        cw2 = DeliveryWicket(
            delivery_id=cd2.id,
            player_out_id=batters[1].id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        self.session.add_all([cw1, cw2])
        self.session.flush()
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=cw1.id, fielder_id=cf1.id),
                DeliveryFielder(delivery_wicket_id=cw2.id, fielder_id=cf2.id),
            ]
        )
        self.session.commit()

        clean_p1 = service.get_fielding_stats(
            self.session, AnalyticsScope(match_id=clean_match.id), limit=1, offset=0
        )
        clean_p2 = service.get_fielding_stats(
            self.session, AnalyticsScope(match_id=clean_match.id), limit=1, offset=1
        )
        clean_past = service.get_fielding_stats(
            self.session, AnalyticsScope(match_id=clean_match.id), limit=1, offset=10
        )
        for rep in (clean_p1, clean_p2):
            self.assertEqual(rep.overall_quality.accuracy, MetricAccuracy.EXACT)
            self.assertEqual(rep.overall_quality.included_count, 2)
            self.assertEqual(rep.overall_quality.excluded_count, 0)
            self.assertEqual(rep.overall_quality.sample_coverage, 1.0)
        self.assertEqual(clean_past.overall_quality.accuracy, MetricAccuracy.WITHHELD)
        self.assertEqual(clean_past.overall_quality.included_count, 2)
        self.assertEqual(clean_past.overall_quality.excluded_count, 0)
        self.assertEqual(clean_past.overall_quality.sample_coverage, 1.0)

    def test_super_over_non_striker_and_off_crease_participation_dimensions_distinct(
        self,
    ) -> None:
        _, _, t1, t2, match = self._create_match_graph(source_id="so-bat-dims")
        striker = self._create_player("SO Striker")
        ns_only = self._create_player("SO NonStriker Only")
        off_crease = self._create_player("SO OffCrease TimedOut")
        wide_only = self._create_player("SO Wide Only")
        bowler = self._create_player("SO Bowler")

        so_inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=5,
            wickets=1,
            balls=2,
            is_super_over=True,
        )
        self.session.add(so_inn)
        self.session.flush()

        # 2 legal deliveries: striker faces, ns_only only stands at non-striker end;
        # wide_only faces 1 wide delivery (0 balls_faced); off_crease is timed out on d2.
        d1 = Delivery(
            innings_id=so_inn.id,
            batter_id=striker.id,
            bowler_id=bowler.id,
            non_striker_id=ns_only.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        d2 = Delivery(
            innings_id=so_inn.id,
            batter_id=striker.id,
            bowler_id=bowler.id,
            non_striker_id=ns_only.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d_wide = Delivery(
            innings_id=so_inn.id,
            batter_id=wide_only.id,
            bowler_id=bowler.id,
            non_striker_id=ns_only.id,
            ball_number=3,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            wide_runs=1,
            total_runs=1,
            is_legal_delivery=False,
        )
        self.session.add_all([d1, d2, d_wide])
        self.session.flush()
        self.session.add(
            DeliveryWicket(
                delivery_id=d2.id,
                player_out_id=off_crease.id,
                dismissal_kind=DismissalKind.TIMED_OUT,
                is_bowler_wicket=False,
            )
        )
        self.session.commit()

        service = MatchAnalyticsService()

        # 1. Under SuperOverFilter.ONLY: verify balls_faced, observed participation, and dismissals stay distinct
        so_only_rep = service.get_batting_stats(
            self.session,
            AnalyticsScope(match_id=match.id, super_over_filter=SuperOverFilter.ONLY),
        )
        by_pid = {r.player_id: r for r in so_only_rep.rows}

        # Non-striker only: 0 balls faced, 1 observed innings participation, 0 dismissals, 1 ordinary not-out
        ns_row = by_pid[ns_only.id]
        self.assertEqual(ns_row.raw.balls_faced, 0)
        self.assertEqual(ns_row.summary.innings_batted_observed, 1)
        self.assertEqual(ns_row.summary.dismissals, 0)
        self.assertEqual(ns_row.summary.ordinary_not_outs_observed, 1)
        self.assertEqual(ns_row.quality.accuracy, MetricAccuracy.EXACT)

        # Wide only: 0 balls faced (wide_runs=1), 1 observed innings participation
        wide_row = by_pid[wide_only.id]
        self.assertEqual(wide_row.raw.balls_faced, 0)
        self.assertEqual(wide_row.summary.innings_batted_observed, 1)
        self.assertEqual(wide_row.summary.dismissals, 0)

        # Off-crease timed out: 0 balls faced, 0 delivery-observed innings, 1 dismissal, downgraded quality
        off_row = by_pid[off_crease.id]
        self.assertEqual(off_row.raw.balls_faced, 0)
        self.assertEqual(off_row.summary.innings_batted_observed, 0)
        self.assertEqual(off_row.summary.dismissals, 1)
        self.assertEqual(off_row.quality.accuracy, MetricAccuracy.ESTIMATED)
        self.assertEqual(off_row.quality.source_completeness, SourceCompleteness.PARTIAL)

        # 2. Under SuperOverFilter.EXCLUDE: each player reports exact excluded SO deliveries
        ns_excl = service.get_batting_stats(
            self.session,
            AnalyticsScope(player_id=ns_only.id, super_over_filter=SuperOverFilter.EXCLUDE),
        )
        self.assertEqual(ns_excl.rows, ())
        self.assertEqual(ns_excl.overall_quality.scope_excluded_count, 3)

        wide_excl = service.get_batting_stats(
            self.session,
            AnalyticsScope(player_id=wide_only.id, super_over_filter=SuperOverFilter.EXCLUDE),
        )
        self.assertEqual(wide_excl.rows, ())
        self.assertEqual(wide_excl.overall_quality.scope_excluded_count, 1)

        off_excl = service.get_batting_stats(
            self.session,
            AnalyticsScope(player_id=off_crease.id, super_over_filter=SuperOverFilter.EXCLUDE),
        )
        self.assertEqual(off_excl.rows, ())
        self.assertEqual(off_excl.overall_quality.scope_excluded_count, 1)


def _assert_all_fields_strict_int(
    testcase: unittest.TestCase, obj: object, fields: tuple[str, ...]
) -> None:
    for field_name in fields:
        val = getattr(obj, field_name)
        testcase.assertIs(
            type(val),
            int,
            f"Expected strict Python int for {type(obj).__name__}.{field_name}, got {type(val).__name__}={val!r}",
        )


_INNINGS_INT_FIELDS = (
    "innings_id",
    "match_id",
    "season_year",
    "innings_number",
    "batting_team_id",
    "bowling_team_id",
    "persisted_runs",
    "persisted_wickets",
    "persisted_balls",
    "deliveries_count",
    "legal_balls",
    "batter_runs",
    "wide_runs",
    "noball_runs",
    "bye_runs",
    "legbye_runs",
    "penalty_runs",
    "delivery_total_runs",
    "component_total_runs",
    "component_mismatch_deliveries_count",
    "total_wicket_rows",
    "actual_team_wickets",
    "retired_hurt_events",
    "bowler_wickets",
    "multi_wicket_deliveries_count",
    "fielder_participation_rows",
    "caught_wicket_rows",
    "caught_with_fielder_rows",
    "caught_without_fielder_rows",
)

_BATTING_RAW_INT_FIELDS = (
    "player_id",
    "innings_batted_observed",
    "innings_as_striker",
    "runs",
    "balls_faced",
    "dots_faced",
    "ordinary_dismissals",
    "retired_outs",
    "retired_hurt_events",
    "dismissed_innings_observed",
    "retired_hurt_not_outs_observed",
    "ordinary_not_outs_observed",
)


class StageP0511DecimalBoundaryServiceTests(unittest.TestCase):
    """
    Offline SQLite unit verification proving MatchAnalyticsService handles
    PostgreSQL-style Decimal aggregate outputs cleanly via the query mapper.
    """

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine, class_=Session)
        self.session = self.SessionLocal()

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    def test_service_handles_simulated_postgres_decimals_on_affected_fields(self) -> None:
        league = League(name="Indian Premier League")
        t1 = Team(full_name="Team Alpha")
        t2 = Team(full_name="Team Beta")
        venue = Venue(name="Ground")
        self.session.add_all([league, t1, t2, venue])
        self.session.flush()
        season = Season(league_id=league.id, year=2020)
        self.session.add(season)
        self.session.flush()
        p_bat = Player(source_id="pb-1", full_name="Batter One")
        p_ns = Player(source_id="pn-1", full_name="Batter Two")
        p_bowl = Player(source_id="pw-1", full_name="Bowler One")
        self.session.add_all([p_bat, p_ns, p_bowl])
        self.session.flush()

        match = Match(
            source_id="pg-dec-sim-1",
            season_id=season.id,
            venue_id=venue.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2020, 10, 18),
            match_number=1,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.RUNS,
            result_margin=5,
        )
        self.session.add(match)
        self.session.flush()
        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=4,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()
        d1 = Delivery(
            innings_id=inn.id,
            batter_id=p_bat.id,
            bowler_id=p_bowl.id,
            non_striker_id=p_ns.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        self.session.add(d1)
        self.session.flush()
        self.session.add(
            DeliveryWicket(
                delivery_id=d1.id,
                player_out_id=p_bat.id,
                dismissal_kind=DismissalKind.BOWLED,
                is_bowler_wicket=True,
            )
        )
        self.session.commit()
        match_id = match.id

        orig_execute = self.session.execute
        decimal_keys = {
            "total_wicket_rows",
            "actual_team_wickets",
            "retired_hurt_events",
            "bowler_wickets",
            "fielder_participation_rows",
            "ordinary_dismissals",
            "retired_outs",
        }

        class _DecimalRowResultProxy:
            def __init__(self, inner) -> None:
                self._inner = inner

            def __getattr__(self, item: str):
                return getattr(self._inner, item)

            def all(self):
                rows = self._inner.all()
                wrapped = []
                for row in rows:
                    if hasattr(row, "_mapping"):
                        mapping = dict(row._mapping)
                        for key in decimal_keys:
                            if key in mapping and isinstance(mapping[key], int) and not isinstance(mapping[key], bool):
                                mapping[key] = Decimal(mapping[key])
                        wrapped.append(SimpleNamespace(**mapping))
                    else:
                        wrapped.append(row)
                return wrapped

        def _execute_with_decimals(stmt, *args, **kwargs):
            return _DecimalRowResultProxy(orig_execute(stmt, *args, **kwargs))

        service = MatchAnalyticsService()
        with patch.object(self.session, "execute", side_effect=_execute_with_decimals):
            match_res = service.get_match_analytics(self.session, match_id=match_id)
            bat_res = service.get_batting_stats(
                self.session, AnalyticsScope(match_id=match_id)
            )

        self.assertIsNotNone(match_res)
        assert match_res is not None
        self.assertEqual(len(match_res.regulation_innings), 1)
        _assert_all_fields_strict_int(
            self, match_res.regulation_innings[0].aggregate, _INNINGS_INT_FIELDS
        )
        for bat_row in (*match_res.batting_summaries, *bat_res.rows):
            _assert_all_fields_strict_int(self, bat_row.raw, _BATTING_RAW_INT_FIELDS)
            _assert_all_fields_strict_int(
                self,
                bat_row.summary,
                (
                    "innings_batted_observed",
                    "runs",
                    "balls_faced",
                    "ordinary_dismissals",
                    "retired_outs",
                    "retired_hurt_events",
                    "retired_hurt_not_outs",
                    "ordinary_not_outs_observed",
                    "dismissals",
                ),
            )


class StageP0511PostgreSQLIntegrationTests(unittest.TestCase):
    """
    Read-only PostgreSQL 17 integration tests executing all six
    MatchAnalyticsService methods against the isolated Stage 6D corpus DB.
    """

    STAGE6D_PG_URL = os.environ.get(
        "CRICSTATX_STAGE6D_PG_URL",
        "postgresql+psycopg://cricstatx_test:cricstatx_test_pw_6d@127.0.0.1:15433/cricstatx_ingest_test",
    )

    def setUp(self) -> None:
        parsed = make_url(self.STAGE6D_PG_URL)
        if (
            parsed.host not in {"127.0.0.1", "localhost"}
            or parsed.port != 15433
            or parsed.database != "cricstatx_ingest_test"
        ):
            self.fail(
                "Refusing PostgreSQL integration test: URL must target isolated Stage 6D DB on 127.0.0.1:15433/cricstatx_ingest_test."
            )

        try:
            with socket.create_connection((parsed.host, parsed.port), timeout=1.0):
                pass
        except OSError as exc:
            self.skipTest(
                f"Stage 6D PostgreSQL 17 container unreachable on {parsed.host}:{parsed.port}: {exc}"
            )

        self.engine = create_engine(
            self.STAGE6D_PG_URL,
            connect_args={"options": "-c default_transaction_read_only=on"},
        )
        self.addCleanup(self.engine.dispose)

        self.SessionLocal = sessionmaker(bind=self.engine, class_=Session)
        self.session = self.SessionLocal()
        self.addCleanup(self.session.close)

        ro_state = self.session.execute(text("SHOW transaction_read_only")).scalar_one()
        db_name = self.session.execute(text("SELECT current_database()")).scalar_one()
        self.assertEqual(ro_state, "on")
        self.assertEqual(db_name, "cricstatx_ingest_test")

    def test_all_six_service_methods_on_postgresql_17_return_strict_ints(self) -> None:
        service = MatchAnalyticsService()

        # 1. get_match_analytics() on double-Super-Over match 1216517
        match_res = service.get_match_analytics(self.session, match_source_id="1216517")
        self.assertIsNotNone(match_res)
        assert match_res is not None
        self.assertEqual(len(match_res.regulation_innings), 2)
        self.assertEqual(len(match_res.super_over_innings), 4)
        for inn in (*match_res.regulation_innings, *match_res.super_over_innings):
            _assert_all_fields_strict_int(self, inn.aggregate, _INNINGS_INT_FIELDS)
        self.assertGreater(len(match_res.batting_summaries), 0)
        for bat_row in match_res.batting_summaries:
            _assert_all_fields_strict_int(self, bat_row.raw, _BATTING_RAW_INT_FIELDS)

        # 2. get_batting_stats() across corpus scope + retired-hurt match scope
        bat_corpus = service.get_batting_stats(
            self.session,
            AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE),
            limit=100,
            offset=0,
        )
        self.assertGreater(len(bat_corpus.rows), 0)
        self.assertIs(type(bat_corpus.page.total_count), int)
        self.assertTrue(any(r.raw.ordinary_dismissals > 0 for r in bat_corpus.rows))
        for bat_row in bat_corpus.rows:
            _assert_all_fields_strict_int(self, bat_row.raw, _BATTING_RAW_INT_FIELDS)

        bat_rh = service.get_batting_stats(
            self.session,
            AnalyticsScope(match_source_id="335985", super_over_filter=SuperOverFilter.EXCLUDE),
        )
        self.assertTrue(any(r.raw.retired_hurt_events > 0 for r in bat_rh.rows))
        for bat_row in bat_rh.rows:
            _assert_all_fields_strict_int(self, bat_row.raw, _BATTING_RAW_INT_FIELDS)

        # 3. get_innings_analytics() on regulation + Super Over + retired-hurt innings
        inn_1216517 = fetch_innings_scope(
            self.session,
            AnalyticsScope(match_source_id="1216517", super_over_filter=SuperOverFilter.INCLUDE),
        )
        inn_335985 = fetch_innings_scope(
            self.session,
            AnalyticsScope(match_source_id="335985", super_over_filter=SuperOverFilter.EXCLUDE),
        )
        rep_reg_inn = next(i for i in inn_1216517 if i.innings_number == 1)
        rep_so_inn = next(i for i in inn_1216517 if i.innings_number == 3)
        rep_rh_inn = next(i for i in inn_335985 if i.innings_number == 1)
        for target_inn, expected_so in (
            (rep_reg_inn, False),
            (rep_so_inn, True),
            (rep_rh_inn, False),
        ):
            inn_res = service.get_innings_analytics(self.session, target_inn.innings_id)
            self.assertIsNotNone(inn_res)
            assert inn_res is not None
            self.assertEqual(inn_res.scope.is_super_over, expected_so)
            _assert_all_fields_strict_int(self, inn_res.aggregate, _INNINGS_INT_FIELDS)

        # 4. get_match_partnerships() on match 1216517
        part_res = service.get_match_partnerships(
            self.session,
            match_source_id="1216517",
            super_over_filter=SuperOverFilter.INCLUDE,
        )
        self.assertIsNotNone(part_res)
        assert part_res is not None
        self.assertEqual(len(part_res.regulation_innings), 2)
        self.assertEqual(len(part_res.super_over_innings), 4)
        for inn in (*part_res.regulation_innings, *part_res.super_over_innings):
            _assert_all_fields_strict_int(self, inn.aggregate, _INNINGS_INT_FIELDS)
            assert inn.partnerships is not None
            self.assertTrue(inn.partnerships.reconciled)

        # 5. get_bowling_stats() on regulation and Super Over scopes
        for so_filter, expect_so_maidens_none in (
            (SuperOverFilter.EXCLUDE, False),
            (SuperOverFilter.ONLY, True),
        ):
            bowl_res = service.get_bowling_stats(
                self.session,
                AnalyticsScope(match_source_id="1216517", super_over_filter=so_filter),
            )
            self.assertGreater(len(bowl_res.rows), 0)
            self.assertIs(type(bowl_res.page.total_count), int)
            for row in bowl_res.rows:
                _assert_all_fields_strict_int(
                    self,
                    row.raw,
                    (
                        "player_id",
                        "innings_bowled",
                        "deliveries_bowled",
                        "legal_balls",
                        "runs_conceded",
                        "bowler_wickets",
                        "maidens",
                        "wides",
                        "wide_runs",
                        "noballs",
                        "noball_runs",
                        "wicket_events_on_deliveries",
                    ),
                )
                if expect_so_maidens_none:
                    self.assertIsNone(row.maidens)
                else:
                    self.assertIs(type(row.maidens), int)

        # 6. get_fielding_stats() on regulation and Super Over scopes
        for so_filter in (SuperOverFilter.EXCLUDE, SuperOverFilter.ONLY):
            fld_res = service.get_fielding_stats(
                self.session,
                AnalyticsScope(match_source_id="1216517", super_over_filter=so_filter),
            )
            self.assertGreater(len(fld_res.rows), 0)
            self.assertIs(type(fld_res.page.total_count), int)
            self.assertIs(type(fld_res.overall_quality.included_count), int)
            self.assertIs(type(fld_res.overall_quality.scope_excluded_count), int)
            for row in fld_res.rows:
                _assert_all_fields_strict_int(
                    self,
                    row.raw,
                    (
                        "player_id",
                        "catches",
                        "caught_and_bowled",
                        "run_outs",
                        "stumpings",
                        "total_fielding_dismissals",
                    ),
                )


class StageP0535ServiceQueryConsolidationTests(unittest.TestCase):
    """Verify P0.5.3.5 query-count reductions and parity across the four consolidated services."""

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine, class_=Session)
        self.session = self.SessionLocal()

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    def _capture_queries(self, fn):
        queries: list[str] = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(self.engine, "before_cursor_execute", _before)
        try:
            res = fn()
        finally:
            event.remove(self.engine, "before_cursor_execute", _before)
        return res, queries

    def _load_1216517(self) -> Match:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        loader = MatchLoader(ETLContext(self.session))
        match = loader.load(fixture)
        self.session.commit()
        return match

    def test_match_partnerships_and_innings_service_query_counts_on_1216517(self) -> None:
        match = self._load_1216517()
        match_id = match.id
        first_innings_id = (
            self.session.query(Innings.id)
            .filter(Innings.match_id == match_id, Innings.innings_number == 1)
            .scalar()
        )
        svc = MatchAnalyticsService()

        # 1. get_match_analytics (INCLUDE -> 8 SQL queries, down from 9; zero duplicate FROM innings)
        m_res, m_sql = self._capture_queries(
            lambda: svc.get_match_analytics(
                self.session, match_id=match_id, super_over_filter=SuperOverFilter.INCLUDE
            )
        )
        self.assertIsNotNone(m_res)
        assert m_res is not None
        self.assertEqual(len(m_sql), 8)
        self.assertEqual(len(m_res.regulation_innings), 2)
        self.assertEqual(len(m_res.super_over_innings), 4)
        scope_queries = [q for q in m_sql if "FROM INNINGS JOIN MATCHES" in q.upper() and "WITH " not in q.upper()]
        self.assertEqual(len(scope_queries), 1)

        # 2. get_match_partnerships (INCLUDE -> 5 SQL queries, down from 6; matches get_match_analytics partnerships)
        p_res, p_sql = self._capture_queries(
            lambda: svc.get_match_partnerships(
                self.session, match_id=match_id, super_over_filter=SuperOverFilter.INCLUDE
            )
        )
        self.assertIsNotNone(p_res)
        assert p_res is not None
        self.assertEqual(len(p_sql), 5)
        self.assertEqual(p_res.regulation_innings, m_res.regulation_innings)
        self.assertEqual(p_res.super_over_innings, m_res.super_over_innings)

        # 3. get_innings_analytics -> 5 SQL queries unchanged, exact parity with match context
        i_res, i_sql = self._capture_queries(
            lambda: svc.get_innings_analytics(self.session, first_innings_id)
        )
        self.assertIsNotNone(i_res)
        assert i_res is not None
        self.assertEqual(len(i_sql), 5)
        self.assertEqual(i_res.partnerships, m_res.regulation_innings[0].partnerships)

    def test_fielding_service_consolidated_quality_counts_pagination_and_clean_complete_scope(self) -> None:
        league = League(name="Indian Premier League")
        t1 = Team(full_name="Alpha")
        t2 = Team(full_name="Beta")
        v1 = Venue(name="Ground")
        self.session.add_all([league, t1, t2, v1])
        self.session.flush()
        season = Season(league_id=league.id, year=2024)
        self.session.add(season)
        self.session.flush()

        bat1 = Player(source_id="fs-b1", full_name="Bat One")
        bat2 = Player(source_id="fs-b2", full_name="Bat Two")
        bowl = Player(source_id="fs-bw", full_name="Bowl One")
        fld1 = Player(source_id="fs-f1", full_name="Field One")
        fld2 = Player(source_id="fs-f2", full_name="Field Two")
        self.session.add_all([bat1, bat2, bowl, fld1, fld2])
        self.session.flush()

        m_clean = Match(
            source_id="p0535-clean",
            season_id=season.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 5, 10),
            match_number=1,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.RUNS,
            result_margin=10,
        )
        m_mixed = Match(
            source_id="p0535-mixed",
            season_id=season.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 5, 11),
            match_number=2,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.TIE,
        )
        self.session.add_all([m_clean, m_mixed])
        self.session.flush()

        i_clean = Innings(
            match_id=m_clean.id, innings_number=1, batting_team_id=t1.id, bowling_team_id=t2.id,
            runs=0, wickets=1, balls=1, is_super_over=False,
        )
        i_mix_reg = Innings(
            match_id=m_mixed.id, innings_number=1, batting_team_id=t1.id, bowling_team_id=t2.id,
            runs=0, wickets=2, balls=2, is_super_over=False,
        )
        i_mix_so = Innings(
            match_id=m_mixed.id, innings_number=3, batting_team_id=t1.id, bowling_team_id=t2.id,
            runs=0, wickets=1, balls=1, is_super_over=True,
        )
        self.session.add_all([i_clean, i_mix_reg, i_mix_so])
        self.session.flush()

        d_clean = Delivery(
            innings_id=i_clean.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowl.id,
            ball_number=1, over_number=0, ball_in_over=1, total_runs=0, is_legal_delivery=True,
        )
        d_mix_ro = Delivery(
            innings_id=i_mix_reg.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowl.id,
            ball_number=1, over_number=0, ball_in_over=1, total_runs=0, is_legal_delivery=True,
        )
        d_mix_miss = Delivery(
            innings_id=i_mix_reg.id, batter_id=bat2.id, non_striker_id=bat1.id, bowler_id=bowl.id,
            ball_number=2, over_number=0, ball_in_over=2, total_runs=0, is_legal_delivery=True,
        )
        d_mix_so = Delivery(
            innings_id=i_mix_so.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowl.id,
            ball_number=1, over_number=0, ball_in_over=1, total_runs=0, is_legal_delivery=True,
        )
        self.session.add_all([d_clean, d_mix_ro, d_mix_miss, d_mix_so])
        self.session.flush()

        w_clean = DeliveryWicket(
            delivery_id=d_clean.id, player_out_id=bat1.id, dismissal_kind=DismissalKind.CAUGHT, is_bowler_wicket=True
        )
        w_mix_ro = DeliveryWicket(
            delivery_id=d_mix_ro.id, player_out_id=bat1.id, dismissal_kind=DismissalKind.RUN_OUT, is_bowler_wicket=False
        )
        w_mix_miss = DeliveryWicket(
            delivery_id=d_mix_miss.id, player_out_id=bat2.id, dismissal_kind=DismissalKind.CAUGHT, is_bowler_wicket=True
        )
        w_mix_so = DeliveryWicket(
            delivery_id=d_mix_so.id, player_out_id=bat1.id, dismissal_kind=DismissalKind.CAUGHT, is_bowler_wicket=True
        )
        self.session.add_all([w_clean, w_mix_ro, w_mix_miss, w_mix_so])
        self.session.flush()

        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w_clean.id, fielder_id=fld1.id),
                DeliveryFielder(delivery_wicket_id=w_mix_ro.id, fielder_id=fld1.id),
                DeliveryFielder(delivery_wicket_id=w_mix_ro.id, fielder_id=fld2.id),
                DeliveryFielder(delivery_wicket_id=w_mix_so.id, fielder_id=fld2.id),
            ]
        )
        self.session.commit()

        m_clean_id = m_clean.id
        m_mixed_id = m_mixed.id
        svc = MatchAnalyticsService()

        # 1. Clean scope: 4 SQL queries (down from 5), COMPLETE & 100% coverage
        clean_rep, clean_sql = self._capture_queries(
            lambda: svc.get_fielding_stats(self.session, AnalyticsScope(match_id=m_clean_id))
        )
        self.assertEqual(len(clean_sql), 4)
        self.assertEqual(clean_rep.overall_quality.accuracy, MetricAccuracy.EXACT)
        self.assertEqual(clean_rep.overall_quality.source_completeness, SourceCompleteness.COMPLETE)
        self.assertEqual(clean_rep.overall_quality.sample_coverage, 1.0)
        self.assertEqual(clean_rep.overall_quality.included_count, 1)
        self.assertEqual(clean_rep.overall_quality.excluded_count, 0)

        # 2. Mixed scope (multi-fielder RO + 1 missing catch + 1 SO exclusion)
        unpaged, u_sql = self._capture_queries(
            lambda: svc.get_fielding_stats(
                self.session, AnalyticsScope(match_id=m_mixed_id, super_over_filter=SuperOverFilter.EXCLUDE)
            )
        )
        p1, p1_sql = self._capture_queries(
            lambda: svc.get_fielding_stats(
                self.session, AnalyticsScope(match_id=m_mixed_id, super_over_filter=SuperOverFilter.EXCLUDE),
                limit=1, offset=0,
            )
        )
        p2, p2_sql = self._capture_queries(
            lambda: svc.get_fielding_stats(
                self.session, AnalyticsScope(match_id=m_mixed_id, super_over_filter=SuperOverFilter.EXCLUDE),
                limit=1, offset=1,
            )
        )
        past, past_sql = self._capture_queries(
            lambda: svc.get_fielding_stats(
                self.session, AnalyticsScope(match_id=m_mixed_id, super_over_filter=SuperOverFilter.EXCLUDE),
                limit=1, offset=99,
            )
        )
        # Paginated non-empty pages -> 4 queries (vs 5); past-end fallback -> 5 (vs 6)
        self.assertEqual((len(u_sql), len(p1_sql), len(p2_sql), len(past_sql)), (4, 4, 4, 5))
        self.assertEqual(unpaged.overall_quality.included_count, 2)
        self.assertEqual(unpaged.overall_quality.excluded_count, 1)
        self.assertEqual(unpaged.overall_quality.scope_excluded_count, 1)
        self.assertEqual(p1.overall_quality, unpaged.overall_quality)
        self.assertEqual(p2.overall_quality, unpaged.overall_quality)
        self.assertEqual(past.overall_quality.included_count, unpaged.overall_quality.included_count)
        self.assertEqual(past.overall_quality.excluded_count, unpaged.overall_quality.excluded_count)
        self.assertEqual(past.overall_quality.scope_excluded_count, unpaged.overall_quality.scope_excluded_count)
        self.assertAlmostEqual(past.overall_quality.sample_coverage, unpaged.overall_quality.sample_coverage)
        self.assertEqual(past.overall_quality.source_completeness, unpaged.overall_quality.source_completeness)
        self.assertEqual(
            past.overall_quality.exclusion_reasons,
            ("pagination_offset_past_total_count", "caught_wicket_missing_fielder_attribution"),
        )
        self.assertEqual(p1.warnings, unpaged.warnings)
        self.assertEqual(past.warnings, unpaged.warnings)
        self.assertEqual(p1.rows + p2.rows, unpaged.rows)
        self.assertEqual(past.rows, ())
        self.assertEqual(past.page.total_count, 2)

        # 3. ONLY & INCLUDE -> 3 SQL queries each (down from 4)
        only_rep, only_sql = self._capture_queries(
            lambda: svc.get_fielding_stats(
                self.session, AnalyticsScope(match_id=m_mixed_id, super_over_filter=SuperOverFilter.ONLY)
            )
        )
        inc_rep, inc_sql = self._capture_queries(
            lambda: svc.get_fielding_stats(
                self.session, AnalyticsScope(match_id=m_mixed_id, super_over_filter=SuperOverFilter.INCLUDE),
                limit=2, offset=0,
            )
        )
        self.assertEqual((len(only_sql), len(inc_sql)), (3, 3))
        self.assertEqual(only_rep.overall_quality.included_count, 1)
        self.assertEqual(inc_rep.overall_quality.included_count, 3)
        self.assertEqual(inc_rep.overall_quality.excluded_count, 1)


if __name__ == "__main__":
    unittest.main()
