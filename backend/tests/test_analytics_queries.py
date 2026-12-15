from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
import inspect
from pathlib import Path
from types import SimpleNamespace
import unittest

from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.analytics.domain import (
    DismissalCreaseRole,
    InningsCompletionState,
    PartnershipCompleteness,
    PartnershipWarningCode,
    ReconstructionReliability,
)
from app.analytics.queries import (
    AnalyticsScope,
    BattingAggregatePage,
    BowlingAggregatePage,
    FieldingAggregatePage,
    FieldingScopeQualityTotals,
    SuperOverFilter,
    aggregations as aggregations_module,
    fetch_batting_aggregates,
    fetch_batting_aggregates_page,
    fetch_bowling_aggregates,
    fetch_bowling_aggregates_page,
    fetch_deliveries_and_wickets_for_innings_ids,
    fetch_fielding_aggregates,
    fetch_fielding_aggregates_page,
    fetch_fielding_scope_quality_totals,
    fetch_innings_aggregates,
    fetch_innings_deliveries_and_wickets,
    fetch_innings_quality_observations,
    fetch_innings_scope,
    fetch_match_scope,
    fetch_players_by_full_name,
    fetch_scoped_matches,
    fetch_super_over_exclusion_counts,
    partnerships as query_partnerships_module,
    prepare_batch_innings_partnership_inputs,
    prepare_batch_innings_partnership_inputs_for_rows,
    prepare_innings_partnership_input,
    prepare_innings_partnership_input_for_row,
    reconstruct_persisted_innings_partnerships,
    resolve_player_by_source_id,
    scope as scope_module,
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


class StageP03AnalyticsQueriesTests(unittest.TestCase):
    """Focused isolated SQLite tests for Milestone 2 Stage P0.3."""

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

    def _next_code(self) -> int:
        self._id_counter += 1
        return self._id_counter

    def _create_base_match(
        self,
        *,
        source_id: str = "match-test-1",
        year: int = 2024,
        result_type: ResultType | None = ResultType.RUNS,
    ) -> tuple[League, Season, Team, Team, Match]:
        idx = self._next_code()
        league = League(name=f"Test League {idx}")
        team1 = Team(full_name=f"Alpha XI {idx}")
        team2 = Team(full_name=f"Beta XI {idx}")
        venue = Venue(name=f"Test Ground {idx}")
        self.session.add_all([league, team1, team2, venue])
        self.session.flush()

        season = Season(league_id=league.id, year=year)
        self.session.add(season)
        self.session.flush()

        match = Match(
            source_id=source_id,
            season_id=season.id,
            venue_id=venue.id,
            team1_id=team1.id,
            team2_id=team2.id,
            match_date=date(year, 4, 15),
            match_number=idx,
            toss_winner_id=team1.id,
            toss_decision=TossDecision.BAT,
            winner_id=team1.id if result_type != ResultType.NO_RESULT else None,
            result_type=result_type,
            result_margin=10 if result_type == ResultType.RUNS else None,
        )
        self.session.add(match)
        self.session.flush()
        return league, season, team1, team2, match

    def _create_player(self, full_name: str, source_id: str) -> Player:
        player = Player(full_name=full_name, source_id=source_id)
        self.session.add(player)
        self.session.flush()
        return player

    def test_query_modules_are_read_only_and_sql_only_executes_selects(self) -> None:
        for mod in (scope_module, aggregations_module, query_partnerships_module):
            src = inspect.getsource(mod)
            self.assertNotIn("fastapi", src)
            self.assertNotIn("app.etl", src)
            self.assertNotIn(".commit(", src)
            self.assertNotIn(".flush(", src)
            self.assertNotIn(".add(", src)
            self.assertNotIn(".delete(", src)

        _, _, team1, team2, match = self._create_base_match()
        p1 = self._create_player("Batter One", "p-1")
        p2 = self._create_player("Batter Two", "p-2")
        bowler = self._create_player("Bowler One", "b-1")
        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=4,
            wickets=0,
            balls=1,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()
        self.session.add(
            Delivery(
                innings_id=inn.id,
                batter_id=p1.id,
                bowler_id=bowler.id,
                non_striker_id=p2.id,
                ball_number=1,
                over_number=0,
                ball_in_over=1,
                batter_runs=4,
                total_runs=4,
                is_legal_delivery=True,
            )
        )
        self.session.commit()

        statements: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement.lstrip().upper())

        try:
            scope = AnalyticsScope(match_id=match.id)
            fetch_match_scope(self.session, scope)
            fetch_innings_scope(self.session, scope)
            fetch_innings_aggregates(self.session, scope)
            fetch_batting_aggregates(self.session, scope)
            fetch_bowling_aggregates(self.session, scope)
            fetch_fielding_aggregates(self.session, scope)
            reconstruct_persisted_innings_partnerships(self.session, inn.id)
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture)

        self.assertGreater(len(statements), 0)
        for sql in statements:
            self.assertTrue(
                sql.startswith("SELECT") or sql.startswith("WITH"),
                f"Expected read-only SELECT/WITH SQL, got: {sql[:80]}",
            )

    def test_delivery_totals_unchanged_with_multiple_wickets_and_ambiguous_order(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Striker", "s1")
        b2 = self._create_player("Non Striker", "ns1")
        b3 = self._create_player("Incoming A", "in1")
        b4 = self._create_player("Incoming B", "in2")
        bowler = self._create_player("Bowler", "bw1")
        fielder = self._create_player("Fielder", "fl1")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=7,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        d1 = Delivery(
            innings_id=inn.id,
            batter_id=b1.id,
            bowler_id=bowler.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=1,
            total_runs=1,
            is_legal_delivery=True,
        )
        d2 = Delivery(
            innings_id=inn.id,
            batter_id=b3.id,
            bowler_id=bowler.id,
            non_striker_id=b4.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2])
        self.session.flush()

        # Two wickets attached to single delivery d1
        w1 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=b1.id,
            dismissal_kind=DismissalKind.RUN_OUT,
            is_bowler_wicket=False,
        )
        w2 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=b2.id,
            dismissal_kind=DismissalKind.RUN_OUT,
            is_bowler_wicket=False,
        )
        self.session.add_all([w1, w2])
        self.session.flush()
        self.session.add(
            DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=fielder.id)
        )
        self.session.commit()

        scope = AnalyticsScope(match_id=match.id)
        innings_aggs = fetch_innings_aggregates(self.session, scope)
        self.assertEqual(len(innings_aggs), 1)
        agg = innings_aggs[0]
        self.assertEqual(agg.deliveries_count, 2)
        self.assertEqual(agg.legal_balls, 2)
        self.assertEqual(agg.delivery_total_runs, 7)
        self.assertEqual(agg.actual_team_wickets, 2)
        self.assertEqual(agg.multi_wicket_deliveries_count, 1)
        self.assertTrue(agg.runs_match_persisted)
        self.assertTrue(agg.wickets_match_actual_team)

        batting = {r.player_id: r for r in fetch_batting_aggregates(self.session, scope)}
        self.assertEqual((batting[b1.id].runs, batting[b1.id].balls_faced), (1, 1))
        self.assertEqual(batting[b1.id].ordinary_dismissals, 1)
        self.assertEqual(batting[b2.id].ordinary_dismissals, 1)
        self.assertEqual((batting[b3.id].runs, batting[b3.id].balls_faced), (6, 1))

        bowling = {r.player_id: r for r in fetch_bowling_aggregates(self.session, scope)}
        self.assertEqual(bowling[bowler.id].runs_conceded, 7)
        self.assertEqual(bowling[bowler.id].legal_balls, 2)
        self.assertEqual(bowling[bowler.id].bowler_wickets, 0)
        self.assertEqual(bowling[bowler.id].wicket_events_on_deliveries, 2)

        # Verify P0.2 partnership adapter marks multi-wicket chronology ambiguous
        bundle = reconstruct_persisted_innings_partnerships(self.session, inn.id)
        self.assertIsNotNone(bundle)
        assert bundle is not None
        self.assertTrue(bundle.prepared_input.has_unverified_multi_wicket_order)
        self.assertEqual(bundle.prepared_input.multi_wicket_deliveries_count, 1)
        self.assertTrue(
            all(
                d.order_verified is False
                for d in bundle.prepared_input.deliveries[0].dismissals
            )
        )
        recon = bundle.reconstruction
        self.assertTrue(recon.reconciled)
        self.assertEqual(recon.observed_delivery_runs, 7)
        self.assertEqual(recon.total_wickets, 2)
        self.assertEqual(recon.reliability, ReconstructionReliability.AMBIGUOUS)
        self.assertIn(
            PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER,
            {w.code for w in recon.warnings},
        )
        self.assertEqual([p.runs for p in recon.partnerships], [1, 6])

    def test_delivery_and_wicket_totals_unchanged_with_multiple_fielders(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Batter", "mb1")
        b2 = self._create_player("NonStriker", "mns1")
        bw = self._create_player("Bowler", "mbw1")
        f1 = self._create_player("Fielder 1", "mf1")
        f2 = self._create_player("Fielder 2", "mf2")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=1,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        d1 = Delivery(
            innings_id=inn.id,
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
        self.session.add(d1)
        self.session.flush()

        w1 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=b2.id,
            dismissal_kind=DismissalKind.RUN_OUT,
            is_bowler_wicket=False,
        )
        self.session.add(w1)
        self.session.flush()

        # Three fielder rows on one wicket (f1 x 2 + f2 x 1)
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=f1.id),
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=f1.id),
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=f2.id),
            ]
        )
        self.session.commit()

        scope = AnalyticsScope(match_id=match.id)
        agg = fetch_innings_aggregates(self.session, scope)[0]
        self.assertEqual(agg.deliveries_count, 1)
        self.assertEqual(agg.delivery_total_runs, 1)
        self.assertEqual(agg.actual_team_wickets, 1)
        self.assertEqual(agg.fielder_participation_rows, 3)

        fielding = {r.player_id: r for r in fetch_fielding_aggregates(self.session, scope)}
        # Each distinct player is credited once per DISTINCT delivery_wicket_id.
        self.assertEqual(fielding[f1.id].run_outs, 1)
        self.assertEqual(fielding[f2.id].run_outs, 1)

        detailed = fetch_innings_deliveries_and_wickets(
            self.session, inn.id, include_fielders=True
        )
        assert detailed is not None
        self.assertEqual(len(detailed), 1)
        self.assertEqual(len(detailed[0].wickets), 1)
        self.assertEqual(len(detailed[0].wickets[0].fielders), 3)

    def test_zero_wicket_deliveries_missing_fielders_and_caught_and_bowled(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Batter", "zb1")
        b2 = self._create_player("NonStriker", "zns1")
        bw = self._create_player("Bowler", "zbw1")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=4,
            wickets=2,
            balls=3,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        d1 = Delivery(
            innings_id=inn.id,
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
        d2 = Delivery(
            innings_id=inn.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d3 = Delivery(
            innings_id=inn.id,
            batter_id=b2.id,
            bowler_id=bw.id,
            non_striker_id=b1.id,
            ball_number=3,
            over_number=0,
            ball_in_over=3,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2, d3])
        self.session.flush()

        # d2: caught with NO DeliveryFielder record (must not fabricate fielder)
        # d3: caught and bowled (bowler gets catch + c&b without DeliveryFielder row)
        self.session.add_all(
            [
                DeliveryWicket(
                    delivery_id=d2.id,
                    player_out_id=b1.id,
                    dismissal_kind=DismissalKind.CAUGHT,
                    is_bowler_wicket=True,
                ),
                DeliveryWicket(
                    delivery_id=d3.id,
                    player_out_id=b2.id,
                    dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
                    is_bowler_wicket=True,
                ),
            ]
        )
        self.session.commit()

        scope = AnalyticsScope(match_id=match.id)
        agg = fetch_innings_aggregates(self.session, scope)[0]
        self.assertEqual(agg.deliveries_count, 3)
        self.assertEqual(agg.caught_wicket_rows, 1)
        self.assertEqual(agg.caught_with_fielder_rows, 0)
        self.assertEqual(agg.caught_without_fielder_rows, 1)

        fielding = {r.player_id: r for r in fetch_fielding_aggregates(self.session, scope)}
        # Only bowler c&b is credited; absent caught fielder is never fabricated.
        self.assertEqual(list(fielding.keys()), [bw.id])
        self.assertEqual(fielding[bw.id].catches, 1)
        self.assertEqual(fielding[bw.id].caught_and_bowled, 1)

    def test_super_over_separation_on_1216517_double_super_over_fixture(self) -> None:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        self.assertTrue(fixture.is_file(), f"Missing fixture: {fixture}")

        loader = MatchLoader(ETLContext(self.session))
        match = loader.load(fixture)
        self.session.commit()

        reg_innings = fetch_innings_aggregates(
            self.session,
            AnalyticsScope(match_id=match.id, super_over_filter=SuperOverFilter.EXCLUDE),
        )
        so_innings = fetch_innings_aggregates(
            self.session,
            AnalyticsScope(match_id=match.id, super_over_filter=SuperOverFilter.ONLY),
        )
        all_innings = fetch_innings_aggregates(
            self.session,
            AnalyticsScope(match_id=match.id, super_over_filter=SuperOverFilter.INCLUDE),
        )

        self.assertEqual([r.innings_number for r in reg_innings], [1, 2])
        self.assertTrue(all(not r.is_super_over for r in reg_innings))
        self.assertEqual([r.innings_number for r in so_innings], [3, 4, 5, 6])
        self.assertTrue(all(r.is_super_over for r in so_innings))
        self.assertEqual(len(all_innings), 6)

        # Ensure regulation vs Super Over stats stay cleanly separated under INCLUDE
        include_batting = fetch_batting_aggregates(
            self.session,
            AnalyticsScope(match_id=match.id, super_over_filter=SuperOverFilter.INCLUDE),
        )
        self.assertTrue(any(not r.is_super_over for r in include_batting))
        self.assertTrue(any(r.is_super_over for r in include_batting))
        self.assertEqual(
            len({(r.player_id, r.is_super_over) for r in include_batting}),
            len(include_batting),
        )

        reg_bowling = fetch_bowling_aggregates(
            self.session,
            AnalyticsScope(match_id=match.id, super_over_filter=SuperOverFilter.EXCLUDE),
        )
        so_bowling = fetch_bowling_aggregates(
            self.session,
            AnalyticsScope(match_id=match.id, super_over_filter=SuperOverFilter.ONLY),
        )
        self.assertTrue(all(not r.is_super_over for r in reg_bowling))
        self.assertTrue(all(r.is_super_over and r.maidens == 0 for r in so_bowling))

        # Reconstruct partnerships cleanly across all 6 innings without mutating counts
        for inn_agg in all_innings:
            self.assertTrue(inn_agg.runs_match_persisted)
            bundle = reconstruct_persisted_innings_partnerships(
                self.session, inn_agg.innings_id
            )
            self.assertIsNotNone(bundle)
            assert bundle is not None
            self.assertTrue(bundle.reconstruction.reconciled)
            # Persisted schema cannot prove completion automatically -> UNKNOWN
            self.assertEqual(
                bundle.prepared_input.completion_state,
                InningsCompletionState.UNKNOWN,
            )

    def test_duplicate_player_full_names_remain_distinct_by_player_id(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        harmeet_1 = self._create_player("Harmeet Singh", "2a72fd4f")
        harmeet_2 = self._create_player("Harmeet Singh", "0bf15e52")
        bowler = self._create_player("Bowler X", "bwx")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=10,
            wickets=1,
            balls=2,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        d1 = Delivery(
            innings_id=inn.id,
            batter_id=harmeet_1.id,
            bowler_id=bowler.id,
            non_striker_id=harmeet_2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        d2 = Delivery(
            innings_id=inn.id,
            batter_id=harmeet_2.id,
            bowler_id=bowler.id,
            non_striker_id=harmeet_1.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2])
        self.session.flush()
        w = DeliveryWicket(
            delivery_id=d2.id,
            player_out_id=harmeet_2.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        self.session.add(w)
        self.session.flush()
        self.session.add(
            DeliveryFielder(delivery_wicket_id=w.id, fielder_id=harmeet_1.id)
        )
        self.session.commit()

        resolved = fetch_players_by_full_name(self.session, "Harmeet Singh")
        self.assertEqual([r.player_id for r in resolved], [harmeet_1.id, harmeet_2.id])
        self.assertEqual(
            resolve_player_by_source_id(self.session, "0bf15e52").player_id,
            harmeet_2.id,
        )

        scope = AnalyticsScope(match_id=match.id)
        batting = {r.player_id: r for r in fetch_batting_aggregates(self.session, scope)}
        self.assertEqual(batting[harmeet_1.id].runs, 4)
        self.assertEqual(batting[harmeet_1.id].ordinary_dismissals, 0)
        self.assertEqual(batting[harmeet_2.id].runs, 6)
        self.assertEqual(batting[harmeet_2.id].ordinary_dismissals, 1)

        fielding = {r.player_id: r for r in fetch_fielding_aggregates(self.session, scope)}
        self.assertEqual(fielding[harmeet_1.id].catches, 1)
        self.assertNotIn(harmeet_2.id, fielding)

    def test_empty_delivery_streams_never_inferred_completed(self) -> None:
        _, _, team1, team2, match = self._create_base_match(
            result_type=ResultType.NO_RESULT
        )
        inn_zero = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=0,
            wickets=0,
            balls=0,
            is_super_over=False,
        )
        inn_missing = Innings(
            match_id=match.id,
            innings_number=2,
            batting_team_id=team2.id,
            bowling_team_id=team1.id,
            runs=120,
            wickets=3,
            balls=72,
            is_super_over=False,
        )
        self.session.add_all([inn_zero, inn_missing])
        self.session.commit()

        b1 = reconstruct_persisted_innings_partnerships(self.session, inn_zero.id)
        b2 = reconstruct_persisted_innings_partnerships(self.session, inn_missing.id)
        assert b1 is not None and b2 is not None

        self.assertTrue(b1.prepared_input.has_empty_delivery_stream)
        self.assertEqual(
            b1.prepared_input.completion_state, InningsCompletionState.UNKNOWN
        )
        self.assertFalse(b1.reconstruction.is_complete_innings)
        self.assertEqual(
            b1.reconstruction.completeness, PartnershipCompleteness.UNKNOWN
        )
        self.assertIn(
            PartnershipWarningCode.EMPTY_DELIVERY_STREAM,
            {w.code for w in b1.reconstruction.warnings},
        )

        self.assertTrue(b2.prepared_input.has_empty_delivery_stream)
        self.assertEqual(
            b2.prepared_input.completion_state, InningsCompletionState.INCOMPLETE
        )
        self.assertFalse(b2.reconstruction.is_complete_innings)
        self.assertFalse(b2.reconstruction.reconciled)
        self.assertEqual(b2.reconstruction.reconciliation_difference, 120)
        self.assertEqual(
            b2.reconstruction.reliability, ReconstructionReliability.UNRECONCILED
        )

    def test_persisted_mismatch_and_retired_hurt_quality_observations(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Batter 1", "qb1")
        b2 = self._create_player("Batter 2", "qb2")
        b3 = self._create_player("Batter 3", "qb3")
        bw = self._create_player("Bowler", "qbw1")

        # Persisted Innings has mismatch on runs (20 vs 10) AND ETL retired-hurt wicket (1 vs 0)
        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=20,
            wickets=1,
            balls=2,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        d1 = Delivery(
            innings_id=inn.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=6,  # internal component mismatch too (4 != 6)
            is_legal_delivery=True,
        )
        d2 = Delivery(
            innings_id=inn.id,
            batter_id=b3.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2])
        self.session.flush()
        self.session.add(
            DeliveryWicket(
                delivery_id=d1.id,
                player_out_id=b1.id,
                dismissal_kind=DismissalKind.RETIRED_HURT,
                is_bowler_wicket=False,
            )
        )
        self.session.commit()

        observations = fetch_innings_quality_observations(
            self.session, AnalyticsScope(match_id=match.id)
        )
        self.assertEqual(len(observations), 1)
        obs = observations[0]
        self.assertFalse(obs.runs_match_persisted)
        self.assertTrue(obs.balls_match_persisted)
        self.assertFalse(obs.wickets_match_actual_team)
        self.assertTrue(obs.wickets_match_total_rows)
        self.assertTrue(obs.persisted_wickets_reflects_retired_hurt)
        self.assertEqual(obs.component_mismatch_deliveries_count, 1)

        bundle = reconstruct_persisted_innings_partnerships(self.session, inn.id)
        assert bundle is not None
        self.assertEqual(
            bundle.prepared_input.completion_state, InningsCompletionState.INCOMPLETE
        )
        self.assertTrue(bundle.prepared_input.persisted_wickets_reflects_retired_hurt)
        recon = bundle.reconstruction
        self.assertFalse(recon.reconciled)
        self.assertEqual(recon.observed_delivery_runs, 10)
        self.assertEqual(recon.total_partnership_runs, 8)
        self.assertEqual(recon.reconciliation_difference, 12)
        self.assertEqual(recon.reliability, ReconstructionReliability.UNRECONCILED)
        codes = {w.code for w in recon.warnings}
        self.assertIn(PartnershipWarningCode.DELIVERY_RUNS_COMPONENT_MISMATCH, codes)
        self.assertIn(PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH, codes)
        self.assertIn(PartnershipWarningCode.WICKETS_RECONCILIATION_MISMATCH, codes)

    def test_unsupported_scope_filters_raise_value_error(self) -> None:
        for bad_scope in (
            AnalyticsScope(innings_id=1),
            AnalyticsScope(batting_team_id=1),
            AnalyticsScope(bowling_team_id=1),
            AnalyticsScope(player_id=1),
            AnalyticsScope(innings_number=1),
            AnalyticsScope(super_over_filter=SuperOverFilter.ONLY),
            AnalyticsScope(over_start=0, over_end=5),
        ):
            with self.assertRaises(ValueError):
                fetch_match_scope(self.session, bad_scope)

        for bad_scope in (
            AnalyticsScope(player_id=1),
            AnalyticsScope(over_start=0),
            AnalyticsScope(over_end=5),
        ):
            with self.assertRaises(ValueError):
                fetch_innings_scope(self.session, bad_scope)

        with self.assertRaises(ValueError):
            fetch_innings_aggregates(self.session, AnalyticsScope(player_id=1))
        with self.assertRaises(ValueError):
            fetch_innings_quality_observations(self.session, AnalyticsScope(player_id=1))
        with self.assertRaises(ValueError):
            fetch_innings_quality_observations(
                self.session, AnalyticsScope(over_start=0, over_end=5)
            )

    def test_over_window_filtering_and_scoped_fielder_cte_across_queries(self) -> None:
        _, _, team1, team2, match1 = self._create_base_match(source_id="m-win-1")
        _, _, team3, team4, match2 = self._create_base_match(source_id="m-win-2")
        b1 = self._create_player("Batter 1", "ow-b1")
        b2 = self._create_player("Batter 2", "ow-b2")
        bw = self._create_player("Bowler 1", "ow-bw1")
        fl1 = self._create_player("Fielder 1", "ow-fl1")
        fl2 = self._create_player("Fielder 2", "ow-fl2")

        inn1 = Innings(
            match_id=match1.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=10,
            wickets=1,
            balls=2,
            is_super_over=False,
        )
        inn2 = Innings(
            match_id=match2.id,
            innings_number=1,
            batting_team_id=team3.id,
            bowling_team_id=team4.id,
            runs=6,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        self.session.add_all([inn1, inn2])
        self.session.flush()

        # Over 0 and Over 6 inside match1; Over 0 in match2
        d_m1_o0 = Delivery(
            innings_id=inn1.id,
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
        d_m1_o6 = Delivery(
            innings_id=inn1.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=2,
            over_number=6,
            ball_in_over=1,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        d_m2_o0 = Delivery(
            innings_id=inn2.id,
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
        self.session.add_all([d_m1_o0, d_m1_o6, d_m2_o0])
        self.session.flush()

        w1 = DeliveryWicket(
            delivery_id=d_m1_o6.id,
            player_out_id=b1.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w2 = DeliveryWicket(
            delivery_id=d_m2_o0.id,
            player_out_id=b2.id,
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

        # Phase window over_start=6, over_end=6 scoped to match1
        phase_scope = AnalyticsScope(match_id=match1.id, over_start=6, over_end=6)
        innings_aggs = fetch_innings_aggregates(self.session, phase_scope)
        self.assertEqual(len(innings_aggs), 1)
        agg = innings_aggs[0]
        self.assertEqual(agg.deliveries_count, 1)
        self.assertEqual(agg.delivery_total_runs, 6)
        self.assertEqual(agg.actual_team_wickets, 1)
        self.assertEqual(agg.fielder_participation_rows, 1)
        self.assertFalse(agg.persisted_reconciliation_applicable)
        self.assertIsNone(agg.runs_match_persisted)

        batting = {r.player_id: r for r in fetch_batting_aggregates(self.session, phase_scope)}
        self.assertEqual((batting[b1.id].runs, batting[b1.id].balls_faced), (6, 1))
        self.assertEqual(batting[b1.id].ordinary_dismissals, 1)

        bowling = {r.player_id: r for r in fetch_bowling_aggregates(self.session, phase_scope)}
        self.assertEqual((bowling[bw.id].runs_conceded, bowling[bw.id].bowler_wickets), (6, 1))

        # Powerplay window over 0..5 excludes over 6 catch in match1
        pp_scope = AnalyticsScope(match_id=match1.id, over_start=0, over_end=5)
        self.assertEqual(fetch_fielding_aggregates(self.session, pp_scope), ())
        self.assertEqual(fetch_innings_aggregates(self.session, pp_scope)[0].fielder_participation_rows, 0)

        # Narrow match1 scope only credits fl1 (not match2 fl2)
        m1_fielding = {
            r.player_id: r
            for r in fetch_fielding_aggregates(self.session, AnalyticsScope(match_id=match1.id))
        }
        self.assertEqual(list(m1_fielding.keys()), [fl1.id])

        # Verify compiled PostgreSQL SQL uses shared scoped_innings CTE and scopes fielder_counts_per_wicket
        pg = postgresql.dialect()
        compiled_sql: list[str] = []
        orig_exec = Session.execute

        def _capture_pg(sess, statement, *args, **kwargs):
            compiled_sql.append(str(statement.compile(dialect=pg)))
            return orig_exec(sess, statement, *args, **kwargs)

        Session.execute = _capture_pg
        try:
            fetch_innings_aggregates(self.session, phase_scope)
        finally:
            Session.execute = orig_exec

        self.assertEqual(len(compiled_sql), 1)
        pg_sql = compiled_sql[0]
        self.assertIn("WITH scoped_innings AS", pg_sql)
        self.assertIn("fielder_counts_per_wicket AS", pg_sql)
        # fielder_counts_per_wicket must join deliveries/innings_scope rather than global grouping
        fc_start = pg_sql.index("fielder_counts_per_wicket AS")
        fc_end = pg_sql.index("fielder_agg AS")
        self.assertIn("JOIN scoped_innings ON deliveries.innings_id = scoped_innings.innings_id", pg_sql[fc_start:fc_end])

    def test_caught_and_bowled_ignores_stray_or_duplicate_fielder_rows(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Batter", "cb-b1")
        b2 = self._create_player("NonStriker", "cb-b2")
        bw = self._create_player("Bowler", "cb-bw")
        stray_fielder = self._create_player("Stray Fielder", "cb-fl")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=0,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()
        d1 = Delivery(
            innings_id=inn.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add(d1)
        self.session.flush()
        w1 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=b1.id,
            dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
            is_bowler_wicket=True,
        )
        self.session.add(w1)
        self.session.flush()
        # Even if DeliveryFielder has stray rows on CAUGHT_AND_BOWLED, only bowler_id counts
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=bw.id),
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=stray_fielder.id),
            ]
        )
        self.session.commit()

        fielding = {
            r.player_id: r
            for r in fetch_fielding_aggregates(
                self.session, AnalyticsScope(match_id=match.id)
            )
        }
        self.assertEqual(list(fielding.keys()), [bw.id])
        self.assertEqual(fielding[bw.id].catches, 1)
        self.assertEqual(fielding[bw.id].caught_and_bowled, 1)
        self.assertEqual(fielding[bw.id].total_fielding_dismissals, 1)

    def test_batting_balls_faced_and_bowling_runs_conceded_extras_rules(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Batter", "ex-b1")
        b2 = self._create_player("NonStriker", "ex-b2")
        bw = self._create_player("Bowler", "ex-bw")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=16,
            wickets=0,
            balls=1,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        self.session.add_all(
            [
                # Wide (2 wide_runs): 0 balls_faced, +2 runs_conceded
                Delivery(
                    innings_id=inn.id,
                    batter_id=b1.id,
                    bowler_id=bw.id,
                    non_striker_id=b2.id,
                    ball_number=1,
                    over_number=0,
                    ball_in_over=1,
                    wide_runs=2,
                    total_runs=2,
                    is_legal_delivery=False,
                ),
                # No-ball with 1 noball_run + 4 batter_runs: +1 balls_faced, +5 runs_conceded
                Delivery(
                    innings_id=inn.id,
                    batter_id=b1.id,
                    bowler_id=bw.id,
                    non_striker_id=b2.id,
                    ball_number=2,
                    over_number=0,
                    ball_in_over=2,
                    batter_runs=4,
                    noball_runs=1,
                    total_runs=5,
                    is_legal_delivery=False,
                ),
                # No-ball with 1 noball_run + 2 bye_runs: +1 balls_faced, only +1 runs_conceded (byes excluded!)
                Delivery(
                    innings_id=inn.id,
                    batter_id=b1.id,
                    bowler_id=bw.id,
                    non_striker_id=b2.id,
                    ball_number=3,
                    over_number=0,
                    ball_in_over=3,
                    noball_runs=1,
                    bye_runs=2,
                    total_runs=3,
                    is_legal_delivery=False,
                ),
                # Legal delivery with 1 legbye + 5 penalty: +1 balls_faced, +0 runs_conceded
                Delivery(
                    innings_id=inn.id,
                    batter_id=b1.id,
                    bowler_id=bw.id,
                    non_striker_id=b2.id,
                    ball_number=4,
                    over_number=0,
                    ball_in_over=4,
                    legbye_runs=1,
                    penalty_runs=5,
                    total_runs=6,
                    is_legal_delivery=True,
                ),
            ]
        )
        self.session.commit()

        scope = AnalyticsScope(match_id=match.id)
        bat = {r.player_id: r for r in fetch_batting_aggregates(self.session, scope)}[b1.id]
        self.assertEqual(bat.runs, 4)
        self.assertEqual(bat.balls_faced, 3)  # 2 no-balls + 1 legal ball; wide excluded

        bowl = fetch_bowling_aggregates(self.session, scope)[0]
        self.assertEqual(bowl.deliveries_bowled, 4)
        self.assertEqual(bowl.legal_balls, 1)
        self.assertEqual(bowl.runs_conceded, 8)  # 2(w) + (4+1)(nb) + 1(nb); byes/legbyes/penalty excluded
        self.assertEqual((bowl.wides, bowl.wide_runs), (1, 2))
        self.assertEqual((bowl.noballs, bowl.noball_runs), (2, 2))

    def test_maiden_over_edge_cases(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Batter 1", "md-b1")
        b2 = self._create_player("Batter 2", "md-b2")
        bw_maiden = self._create_player("Maiden Bowler", "md-bw1")
        bw_split_a = self._create_player("Split A", "md-bw2")
        bw_split_b = self._create_player("Split B", "md-bw3")
        bw_partial = self._create_player("Partial Bowler", "md-bw4")

        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=10,
            wickets=0,
            balls=16,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        ball_seq = 0
        # Over 0: bw_maiden bowls 6 legal balls with 4 byes + 1 legbye + 5 penalty (0 bowler runs -> 1 maiden!)
        for bi in range(1, 7):
            ball_seq += 1
            self.session.add(
                Delivery(
                    innings_id=inn.id,
                    batter_id=b1.id,
                    bowler_id=bw_maiden.id,
                    non_striker_id=b2.id,
                    ball_number=ball_seq,
                    over_number=0,
                    ball_in_over=bi,
                    bye_runs=4 if bi == 1 else 0,
                    legbye_runs=1 if bi == 2 else 0,
                    penalty_runs=5 if bi == 3 else 0,
                    total_runs=4 if bi == 1 else (1 if bi == 2 else (5 if bi == 3 else 0)),
                    is_legal_delivery=True,
                )
            )
        # Over 1: split 3 + 3 legal balls for 0 runs -> 0 maidens for either bowler
        for bi in range(1, 7):
            ball_seq += 1
            bowler_id = bw_split_a.id if bi <= 3 else bw_split_b.id
            self.session.add(
                Delivery(
                    innings_id=inn.id,
                    batter_id=b1.id,
                    bowler_id=bowler_id,
                    non_striker_id=b2.id,
                    ball_number=ball_seq,
                    over_number=1,
                    ball_in_over=bi,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
        # Over 2: partial over (4 legal balls for 0 runs) -> 0 maidens
        for bi in range(1, 5):
            ball_seq += 1
            self.session.add(
                Delivery(
                    innings_id=inn.id,
                    batter_id=b1.id,
                    bowler_id=bw_partial.id,
                    non_striker_id=b2.id,
                    ball_number=ball_seq,
                    over_number=2,
                    ball_in_over=bi,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
        self.session.commit()

        bowling = {
            r.player_id: r
            for r in fetch_bowling_aggregates(
                self.session, AnalyticsScope(match_id=match.id)
            )
        }
        self.assertEqual(bowling[bw_maiden.id].maidens, 1)
        self.assertEqual(bowling[bw_maiden.id].runs_conceded, 0)
        self.assertEqual(bowling[bw_split_a.id].maidens, 0)
        self.assertEqual(bowling[bw_split_b.id].maidens, 0)
        self.assertEqual(bowling[bw_partial.id].maidens, 0)

    def test_retired_hurt_return_and_subsequent_dismissal_and_off_crease_timed_out(self) -> None:
        _, _, team1, team2, match = self._create_base_match()
        b1 = self._create_player("Return Batter", "rh-b1")
        b2 = self._create_player("Partner", "rh-b2")
        b3 = self._create_player("Replacement", "rh-b3")
        b4 = self._create_player("TimedOut OffCrease", "rh-b4")
        bw = self._create_player("Bowler", "rh-bw")

        # ETL counts all 4 DeliveryWicket rows (1 retired_hurt + 1 bowled + 1 timed out + 1 caught)
        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=14,
            wickets=4,
            balls=5,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()

        d1 = Delivery(
            innings_id=inn.id,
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
        d2 = Delivery(
            innings_id=inn.id,
            batter_id=b3.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=2,
            total_runs=2,
            is_legal_delivery=True,
        )
        d3 = Delivery(
            innings_id=inn.id,
            batter_id=b3.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=3,
            over_number=0,
            ball_in_over=3,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d4 = Delivery(
            innings_id=inn.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=4,
            over_number=0,
            ball_in_over=4,
            batter_runs=8,
            total_runs=8,
            is_legal_delivery=True,
        )
        d5 = Delivery(
            innings_id=inn.id,
            batter_id=b1.id,
            bowler_id=bw.id,
            non_striker_id=b2.id,
            ball_number=5,
            over_number=0,
            ball_in_over=5,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2, d3, d4, d5])
        self.session.flush()
        self.session.add_all(
            [
                DeliveryWicket(
                    delivery_id=d1.id,
                    player_out_id=b1.id,
                    dismissal_kind=DismissalKind.RETIRED_HURT,
                    is_bowler_wicket=False,
                ),
                DeliveryWicket(
                    delivery_id=d3.id,
                    player_out_id=b3.id,
                    dismissal_kind=DismissalKind.BOWLED,
                    is_bowler_wicket=True,
                ),
                DeliveryWicket(
                    delivery_id=d3.id,
                    player_out_id=b4.id,
                    dismissal_kind=DismissalKind.TIMED_OUT,
                    is_bowler_wicket=False,
                ),
                DeliveryWicket(
                    delivery_id=d5.id,
                    player_out_id=b1.id,
                    dismissal_kind=DismissalKind.CAUGHT,
                    is_bowler_wicket=True,
                ),
            ]
        )
        self.session.commit()

        scope = AnalyticsScope(match_id=match.id)
        batting = {r.player_id: r for r in fetch_batting_aggregates(self.session, scope)}
        # b1 returned and was subsequently dismissed -> 1 innings, 1 retired hurt event, 1 dismissal, 0 retired_hurt_not_outs
        self.assertEqual(batting[b1.id].innings_batted_observed, 1)
        self.assertEqual(batting[b1.id].runs, 12)
        self.assertEqual(batting[b1.id].retired_hurt_events, 1)
        self.assertEqual(batting[b1.id].retired_hurt_not_outs_observed, 0)
        self.assertEqual(batting[b1.id].ordinary_dismissals, 1)
        # b4 never occupied delivery crease yet suffered off-crease timed out
        self.assertEqual(batting[b4.id].innings_batted_observed, 0)
        self.assertEqual(batting[b4.id].ordinary_dismissals, 1)

        obs = fetch_innings_quality_observations(self.session, scope)[0]
        self.assertTrue(obs.runs_match_persisted)
        self.assertTrue(obs.balls_match_persisted)
        self.assertFalse(obs.wickets_match_actual_team)
        self.assertTrue(obs.wickets_match_total_rows)
        self.assertTrue(obs.persisted_wickets_reflects_retired_hurt)

        bundle = reconstruct_persisted_innings_partnerships(self.session, inn.id)
        assert bundle is not None
        self.assertTrue(bundle.prepared_input.persisted_wickets_reflects_retired_hurt)
        self.assertEqual(
            bundle.reconstruction.partnerships[0].dismissals[1].crease_role,
            DismissalCreaseRole.OFF_CREASE,
        )

    def test_nonexistent_innings_id_returns_none_and_skips_redundant_lookup(self) -> None:
        self.assertIsNone(fetch_innings_deliveries_and_wickets(self.session, 999999))
        self.assertIsNone(prepare_innings_partnership_input(self.session, 999999))
        self.assertIsNone(reconstruct_persisted_innings_partnerships(self.session, 999999))

        _, _, team1, team2, match = self._create_base_match()
        p1 = self._create_player("P1", "nq-1")
        p2 = self._create_player("P2", "nq-2")
        bw = self._create_player("BW", "nq-bw")
        inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=4,
            wickets=0,
            balls=1,
            is_super_over=False,
        )
        self.session.add(inn)
        self.session.flush()
        self.session.add(
            Delivery(
                innings_id=inn.id,
                batter_id=p1.id,
                bowler_id=bw.id,
                non_striker_id=p2.id,
                ball_number=1,
                over_number=0,
                ball_in_over=1,
                batter_runs=4,
                total_runs=4,
                is_legal_delivery=True,
            )
        )
        self.session.commit()
        innings_id = inn.id

        queries: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _count(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        try:
            prepare_innings_partnership_input(self.session, innings_id)
        finally:
            event.remove(self.engine, "before_cursor_execute", _count)

        # Exactly 3 SELECTs (InningsScope, Deliveries, DeliveryWickets) — no redundant Innings check.
        self.assertEqual(len(queries), 3)

    def test_batch_partnership_queries_across_1216517_and_edge_cases(self) -> None:
        # Empty input issues zero SQL queries
        zero_queries: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _capture_empty(conn, cursor, statement, parameters, context, executemany):
            zero_queries.append(statement)

        try:
            self.assertEqual(
                fetch_deliveries_and_wickets_for_innings_ids(self.session, ()), {}
            )
            self.assertEqual(
                prepare_batch_innings_partnership_inputs(self.session, []), {}
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_empty)
        self.assertEqual(zero_queries, [])

        # Validation guards
        for bad_batch in (0, -1, True):
            with self.assertRaises(ValueError):
                fetch_deliveries_and_wickets_for_innings_ids(
                    self.session, [1], batch_size=bad_batch
                )
            with self.assertRaises(ValueError):
                prepare_batch_innings_partnership_inputs(
                    self.session, [1], batch_size=bad_batch
                )
        for bad_id in (0, -2, True):
            with self.assertRaises(ValueError):
                fetch_deliveries_and_wickets_for_innings_ids(
                    self.session, [bad_id]
                )
            with self.assertRaises(ValueError):
                prepare_batch_innings_partnership_inputs(
                    self.session, [bad_id]
                )
        with self.assertRaises(ValueError):
            prepare_batch_innings_partnership_inputs(
                self.session, [1], completion_overrides={1: "completed"}  # type: ignore[dict-item]
            )

        # Load real 6-innings fixture 1216517 + create 1 empty innings + 1 multi-wicket innings
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        loader = MatchLoader(ETLContext(self.session))
        match_1216517 = loader.load(fixture)

        _, _, t1, t2, match_extra = self._create_base_match(source_id="batch-extra")
        p1 = self._create_player("Batch Bat 1", "bp1")
        p2 = self._create_player("Batch Bat 2", "bp2")
        p3 = self._create_player("Batch Bat 3", "bp3")
        p4 = self._create_player("Batch Bat 4", "bp4")
        bw = self._create_player("Batch Bowl", "bbw")
        fl = self._create_player("Batch Fielder", "bfl")

        inn_empty = Innings(
            match_id=match_extra.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=0,
            balls=0,
            is_super_over=False,
        )
        inn_multi = Innings(
            match_id=match_extra.id,
            innings_number=2,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=5,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        self.session.add_all([inn_empty, inn_multi])
        self.session.flush()

        d_m1 = Delivery(
            innings_id=inn_multi.id,
            batter_id=p1.id,
            bowler_id=bw.id,
            non_striker_id=p2.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=1,
            total_runs=1,
            is_legal_delivery=True,
        )
        d_m2 = Delivery(
            innings_id=inn_multi.id,
            batter_id=p4.id,
            bowler_id=bw.id,
            non_striker_id=p2.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        self.session.add_all([d_m1, d_m2])
        self.session.flush()
        w_m1 = DeliveryWicket(
            delivery_id=d_m1.id,
            player_out_id=p1.id,
            dismissal_kind=DismissalKind.RUN_OUT,
            is_bowler_wicket=False,
        )
        w_m2 = DeliveryWicket(
            delivery_id=d_m1.id,
            player_out_id=p3.id,
            dismissal_kind=DismissalKind.TIMED_OUT,
            is_bowler_wicket=False,
        )
        self.session.add_all([w_m1, w_m2])
        self.session.flush()
        self.session.add(
            DeliveryFielder(delivery_wicket_id=w_m1.id, fielder_id=fl.id)
        )
        self.session.commit()

        match_1216517_innings_ids = [
            row.innings_id
            for row in fetch_innings_scope(
                self.session,
                AnalyticsScope(
                    match_id=match_1216517.id,
                    super_over_filter=SuperOverFilter.INCLUDE,
                ),
            )
        ]
        self.assertEqual(len(match_1216517_innings_ids), 6)
        inn_empty_id = inn_empty.id
        inn_multi_id = inn_multi.id

        # Single batch query count check over all 6 innings of 1216517 + duplicates + nonexistent ID
        batch_queries: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _capture_batch(conn, cursor, statement, parameters, context, executemany):
            batch_queries.append(statement)

        try:
            prepared_1216517 = prepare_batch_innings_partnership_inputs(
                self.session,
                [*match_1216517_innings_ids, match_1216517_innings_ids[0], 999999],
                batch_size=50,
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_batch)

        # Constant 3 queries (InningsScope, Deliveries, DeliveryWickets) for all 6 innings
        self.assertEqual(len(batch_queries), 3)
        self.assertEqual(set(prepared_1216517.keys()), set(match_1216517_innings_ids))
        for iid in match_1216517_innings_ids:
            single = prepare_innings_partnership_input(self.session, iid)
            assert single is not None
            self.assertEqual(prepared_1216517[iid], single)

        # Multi-batch boundary (batch_size=3 across 8 existing + 1 nonexistent ID = 3 chunks)
        chunk_queries: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _capture_chunks(conn, cursor, statement, parameters, context, executemany):
            chunk_queries.append(statement)

        try:
            raw_with_fielders = fetch_deliveries_and_wickets_for_innings_ids(
                self.session,
                [*match_1216517_innings_ids, inn_empty_id, inn_multi_id, 999999],
                include_fielders=True,
                batch_size=3,
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_chunks)

        # 3 chunks -> each chunk executes bounded IN (...) queries instead of 1 per innings
        self.assertLessEqual(len(chunk_queries), 12)
        self.assertNotIn(999999, raw_with_fielders)
        self.assertEqual(raw_with_fielders[inn_empty_id], ())
        self.assertEqual([d.ball_number for d in raw_with_fielders[inn_multi_id]], [1, 2])
        self.assertEqual(len(raw_with_fielders[inn_multi_id][0].wickets), 2)
        self.assertEqual(
            [f.fielder_id for f in raw_with_fielders[inn_multi_id][0].wickets[0].fielders],
            [fl.id],
        )

        # Optional fielders omitted when include_fielders=False
        raw_no_fielders = fetch_deliveries_and_wickets_for_innings_ids(
            self.session, [inn_multi_id], include_fielders=False
        )
        self.assertEqual(raw_no_fielders[inn_multi_id][0].wickets[0].fielders, ())

        # Verify multi-wicket chronology ambiguity preserved via batch preparation
        batch_extra = prepare_batch_innings_partnership_inputs(
            self.session,
            [inn_empty_id, inn_multi_id, 999999],
            completion_overrides={inn_multi_id: InningsCompletionState.COMPLETED},
            batch_size=1,
        )
        self.assertEqual(set(batch_extra.keys()), {inn_empty_id, inn_multi_id})
        self.assertTrue(batch_extra[inn_empty_id].has_empty_delivery_stream)
        self.assertEqual(
            batch_extra[inn_empty_id].completion_state,
            InningsCompletionState.UNKNOWN,
        )
        self.assertTrue(batch_extra[inn_multi_id].has_unverified_multi_wicket_order)
        recon_multi = batch_extra[inn_multi_id].reconstruct()
        self.assertEqual(recon_multi.reliability, ReconstructionReliability.AMBIGUOUS)
        self.assertIn(
            PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER,
            {w.code for w in recon_multi.warnings},
        )

    def test_sql_pagination_across_batting_bowling_and_fielding(self) -> None:
        _, _, team1, team2, match = self._create_base_match(source_id="pg-match")
        # Five batters (two sharing full_name "Harmeet Singh"), two bowlers, three fielders
        p1 = self._create_player("Harmeet Singh", "pg-p1")
        p2 = self._create_player("Harmeet Singh", "pg-p2")
        p3 = self._create_player("Batter Three", "pg-p3")
        p4 = self._create_player("Batter Four", "pg-p4")
        p5 = self._create_player("Batter Five", "pg-p5")
        bw1 = self._create_player("Bowler One", "pg-bw1")
        bw2 = self._create_player("Bowler Two", "pg-bw2")
        fl1 = self._create_player("Fielder One", "pg-fl1")
        fl2 = self._create_player("Fielder Two", "pg-fl2")
        fl3 = self._create_player("Fielder Three", "pg-fl3")

        reg_inn = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=10,
            wickets=3,
            balls=3,
            is_super_over=False,
        )
        so_inn = Innings(
            match_id=match.id,
            innings_number=3,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=4,
            wickets=0,
            balls=1,
            is_super_over=True,
        )
        self.session.add_all([reg_inn, so_inn])
        self.session.flush()

        d1 = Delivery(
            innings_id=reg_inn.id,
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
            innings_id=reg_inn.id,
            batter_id=p3.id,
            bowler_id=bw1.id,
            non_striker_id=p4.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        d3 = Delivery(
            innings_id=reg_inn.id,
            batter_id=p5.id,
            bowler_id=bw2.id,
            non_striker_id=p4.id,
            ball_number=3,
            over_number=1,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        # Super Over delivery involving p1 & p2 against bw1
        d_so = Delivery(
            innings_id=so_inn.id,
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
        self.session.add_all([d1, d2, d3, d_so])
        self.session.flush()

        w1 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=p1.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w2 = DeliveryWicket(
            delivery_id=d2.id,
            player_out_id=p3.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w3 = DeliveryWicket(
            delivery_id=d3.id,
            player_out_id=p5.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        self.session.add_all([w1, w2, w3])
        self.session.flush()
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=fl1.id),
                DeliveryFielder(delivery_wicket_id=w2.id, fielder_id=fl2.id),
                DeliveryFielder(delivery_wicket_id=w3.id, fielder_id=fl3.id),
            ]
        )
        self.session.commit()

        # Validation guards on limit/offset
        for fn in (
            fetch_batting_aggregates_page,
            fetch_bowling_aggregates_page,
            fetch_fielding_aggregates_page,
        ):
            for bad_limit in (0, -1, True):
                with self.assertRaises(ValueError):
                    fn(self.session, limit=bad_limit)
            for bad_offset in (-1, True):
                with self.assertRaises(ValueError):
                    fn(self.session, offset=bad_offset)

        # Include Super Over -> batting has 5 regulation rows + 2 SO rows = 7 rows ordered by (player_id, is_super_over)
        include_scope = AnalyticsScope(
            match_id=match.id, super_over_filter=SuperOverFilter.INCLUDE
        )
        unpaged_sql: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _cap_unpaged(conn, cursor, statement, parameters, context, executemany):
            unpaged_sql.append(statement)

        try:
            full_bat_page = fetch_batting_aggregates_page(self.session, include_scope)
        finally:
            event.remove(self.engine, "before_cursor_execute", _cap_unpaged)

        self.assertIsInstance(full_bat_page, BattingAggregatePage)
        # limit=None, offset=0 avoids redundant count query
        self.assertEqual(len(unpaged_sql), 1)
        self.assertEqual(full_bat_page.total_count, 7)
        self.assertEqual(
            [(r.player_id, r.is_super_over) for r in full_bat_page.rows],
            [
                (p1.id, False),
                (p1.id, True),
                (p2.id, False),
                (p2.id, True),
                (p3.id, False),
                (p4.id, False),
                (p5.id, False),
            ],
        )
        self.assertEqual(full_bat_page.rows, fetch_batting_aggregates(self.session, include_scope))

        # Duplicate Harmeet Singh IDs stay distinct across paginated slices
        paged_sql: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _cap_paged(conn, cursor, statement, parameters, context, executemany):
            paged_sql.append(statement.upper())

        try:
            b_p1 = fetch_batting_aggregates_page(
                self.session, include_scope, limit=2, offset=0
            )
            b_p2 = fetch_batting_aggregates_page(
                self.session, include_scope, limit=2, offset=2
            )
            b_p3 = fetch_batting_aggregates_page(
                self.session, include_scope, limit=2, offset=4
            )
            b_p4 = fetch_batting_aggregates_page(
                self.session, include_scope, limit=2, offset=6
            )
            b_empty = fetch_batting_aggregates_page(
                self.session, include_scope, limit=2, offset=10
            )
            b_offset_only = fetch_batting_aggregates_page(
                self.session, include_scope, limit=None, offset=5
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _cap_paged)

        self.assertTrue(any("LIMIT" in sql for sql in paged_sql))
        self.assertEqual(b_p1.total_count, 7)
        self.assertEqual(b_p2.total_count, 7)
        self.assertEqual(b_p3.total_count, 7)
        self.assertEqual(b_p4.total_count, 7)
        self.assertEqual(b_empty.total_count, 7)
        self.assertEqual(b_empty.rows, ())
        self.assertEqual(len(b_offset_only.rows), 2)
        self.assertEqual(b_offset_only.total_count, 7)

        combined_rows = b_p1.rows + b_p2.rows + b_p3.rows + b_p4.rows
        self.assertEqual(combined_rows, full_bat_page.rows)

        # Bowling pagination (bw1 False, bw1 True, bw2 False -> 3 rows)
        bowl_page_1 = fetch_bowling_aggregates_page(
            self.session, include_scope, limit=2, offset=0
        )
        bowl_page_2 = fetch_bowling_aggregates_page(
            self.session, include_scope, limit=2, offset=2
        )
        bowl_empty = fetch_bowling_aggregates_page(
            self.session, include_scope, limit=2, offset=5
        )
        self.assertIsInstance(bowl_page_1, BowlingAggregatePage)
        self.assertEqual(bowl_page_1.total_count, 3)
        self.assertEqual(bowl_page_2.total_count, 3)
        self.assertEqual(bowl_empty.total_count, 3)
        self.assertEqual(bowl_empty.rows, ())
        self.assertEqual(
            bowl_page_1.rows + bowl_page_2.rows,
            fetch_bowling_aggregates(self.session, include_scope),
        )

        # Fielding pagination with over window filter (over 0..0 -> fl1 & fl2 only; excludes over 1 fl3)
        pp_scope = AnalyticsScope(match_id=match.id, over_start=0, over_end=0)
        fl_p1 = fetch_fielding_aggregates_page(self.session, pp_scope, limit=1, offset=0)
        fl_p2 = fetch_fielding_aggregates_page(self.session, pp_scope, limit=1, offset=1)
        fl_empty = fetch_fielding_aggregates_page(self.session, pp_scope, limit=1, offset=3)
        self.assertIsInstance(fl_p1, FieldingAggregatePage)
        self.assertEqual((fl_p1.total_count, fl_p2.total_count, fl_empty.total_count), (2, 2, 2))
        self.assertEqual(fl_empty.rows, ())
        self.assertEqual([r.player_id for r in fl_p1.rows + fl_p2.rows], [fl1.id, fl2.id])
        self.assertEqual(
            fl_p1.rows + fl_p2.rows,
            fetch_fielding_aggregates(self.session, pp_scope),
        )

        # Verify PostgreSQL SQL dialect compiles paginated queries cleanly with LIMIT/OFFSET
        pg = postgresql.dialect()
        pg_sqls: list[str] = []
        orig_exec = Session.execute
        orig_scalar = Session.scalar

        def _cap_pg_exec(sess, statement, *a, **kw):
            pg_sqls.append(str(statement.compile(dialect=pg)))
            return orig_exec(sess, statement, *a, **kw)

        def _cap_pg_scalar(sess, statement, *a, **kw):
            pg_sqls.append(str(statement.compile(dialect=pg)))
            return orig_scalar(sess, statement, *a, **kw)

        Session.execute = _cap_pg_exec
        Session.scalar = _cap_pg_scalar
        try:
            fetch_batting_aggregates_page(self.session, include_scope, limit=2, offset=1)
        finally:
            Session.execute = orig_exec
            Session.scalar = orig_scalar

        self.assertEqual(len(pg_sqls), 1)
        self.assertIn("LIMIT", pg_sqls[0])
        self.assertIn("OFFSET", pg_sqls[0])
        pg_lower = pg_sqls[0].lower()
        self.assertIn("count(*)", pg_lower)
        self.assertIn("over", pg_lower)

    def test_p0431_additive_scoped_matches_super_over_exclusions_and_row_prep(
        self,
    ) -> None:
        l1 = League(name="League One")
        l2 = League(name="League Two")
        t1 = Team(full_name="Team 1")
        t2 = Team(full_name="Team 2")
        v1 = Venue(name="Venue 1")
        self.session.add_all([l1, l2, t1, t2, v1])
        self.session.flush()

        s1 = Season(league_id=l1.id, year=2024)
        s2 = Season(league_id=l2.id, year=2024)
        self.session.add_all([s1, s2])
        self.session.flush()

        m1 = Match(
            source_id="scoped-m1",
            season_id=s1.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 5, 1),
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.RUNS,
            result_margin=5,
        )
        m2 = Match(
            source_id="scoped-m2",
            season_id=s2.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 5, 2),
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.RUNS,
            result_margin=5,
        )
        self.session.add_all([m1, m2])
        self.session.flush()

        p_bat_1 = self._create_player("Bat M1", "p-bm1")
        p_bowl_2 = self._create_player("Bowl M2", "p-bw2")
        p_ns = self._create_player("NS", "p-ns")
        self.session.flush()

        inn1 = Innings(
            match_id=m1.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=4,
            wickets=1,
            balls=1,
            is_super_over=False,
        )
        inn1_so = Innings(
            match_id=m1.id,
            innings_number=3,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=6,
            wickets=0,
            balls=1,
            is_super_over=True,
        )
        inn2 = Innings(
            match_id=m2.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=0,
            balls=1,
            is_super_over=False,
        )
        self.session.add_all([inn1, inn1_so, inn2])
        self.session.flush()

        d1 = Delivery(
            innings_id=inn1.id,
            batter_id=p_bat_1.id,
            bowler_id=p_ns.id,
            non_striker_id=p_ns.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        d_so = Delivery(
            innings_id=inn1_so.id,
            batter_id=p_bat_1.id,
            bowler_id=p_bowl_2.id,
            non_striker_id=p_ns.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        d2 = Delivery(
            innings_id=inn2.id,
            batter_id=p_ns.id,
            bowler_id=p_bowl_2.id,
            non_striker_id=p_ns.id,
            ball_number=1,
            over_number=12,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d_so, d2])
        self.session.flush()
        self.session.add(
            DeliveryWicket(
                delivery_id=d1.id,
                player_out_id=p_bat_1.id,
                dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
                is_bowler_wicket=True,
            )
        )
        self.session.commit()

        self.assertEqual(
            [m.match_id for m in fetch_scoped_matches(self.session, AnalyticsScope(player_id=p_bat_1.id), player_role="batting")],
            [m1.id],
        )
        self.assertEqual(
            [m.match_id for m in fetch_scoped_matches(self.session, AnalyticsScope(player_id=p_bowl_2.id), player_role="bowling")],
            [m2.id],
        )
        self.assertEqual(
            [m.match_id for m in fetch_scoped_matches(self.session, AnalyticsScope(over_start=0, over_end=5), player_role="bowling")],
            [m1.id],
        )
        self.assertEqual(
            [m.match_id for m in fetch_scoped_matches(self.session, AnalyticsScope(), player_role="fielding")],
            [m1.id],
        )
        with self.assertRaises(ValueError):
            fetch_scoped_matches(self.session, player_role="invalid")

        tot_innings, _ = fetch_super_over_exclusion_counts(
            self.session, AnalyticsScope(match_id=m1.id), role="innings"
        )
        self.assertEqual(tot_innings, 1)
        tot_bat, per_bat = fetch_super_over_exclusion_counts(
            self.session, AnalyticsScope(match_id=m1.id), role="batting", player_ids=[p_bat_1.id]
        )
        self.assertEqual((tot_bat, per_bat), (1, {p_bat_1.id: 1}))

        row_scope = fetch_innings_scope(
            self.session, AnalyticsScope(innings_id=inn1.id)
        )[0]
        self.assertEqual(
            prepare_innings_partnership_input_for_row(self.session, row_scope),
            prepare_innings_partnership_input(self.session, inn1.id),
        )

        # fetch_fielding_scope_quality_totals + non-striker SO batting exclusions
        fld_totals = fetch_fielding_scope_quality_totals(
            self.session,
            AnalyticsScope(match_id=m1.id, super_over_filter=SuperOverFilter.INCLUDE),
        )
        self.assertEqual(fld_totals.regulation_fielding_dismissals, 1)
        self.assertEqual(fld_totals.super_over_fielding_dismissals, 0)
        self.assertEqual(fld_totals.missing_caught_fielder_regulation, 0)
        self.assertEqual(fld_totals.missing_caught_fielder_super_over, 0)

        tot_bat_all, per_bat_all = fetch_super_over_exclusion_counts(
            self.session, AnalyticsScope(match_id=m1.id), role="batting"
        )
        self.assertEqual(tot_bat_all, 1)
        self.assertEqual(per_bat_all, {p_bat_1.id: 1, p_ns.id: 1})


class StageP0511IntegerNormalizationTests(unittest.TestCase):
    """Focused regression tests for P0.5.1.1 safe integer normalization."""

    def test_normalize_aggregate_int_accepts_python_int_and_integral_decimal(self) -> None:
        normalize = aggregations_module.normalize_aggregate_int

        for raw, expected in (
            (0, 0),
            (7, 7),
            (Decimal("0"), 0),
            (Decimal("0.00"), 0),
            (Decimal("-0.0"), 0),
            (Decimal("12"), 12),
            (Decimal("12.000"), 12),
            (Decimal("1E+3"), 1000),
            (Decimal("1000000000000000000000000000000.0"), 1000000000000000000000000000000),
        ):
            normalized = normalize(raw, "count")
            self.assertEqual(normalized, expected)
            self.assertIs(type(normalized), int)

        self.assertIs(type(normalize(-5, "delta", non_negative=False)), int)
        self.assertEqual(normalize(-5, "delta", non_negative=False), -5)
        self.assertEqual(
            normalize(Decimal("-5.00"), "delta", non_negative=False), -5
        )

    def test_normalize_aggregate_int_rejects_invalid_and_nullable_contracts(self) -> None:
        normalize = aggregations_module.normalize_aggregate_int

        self.assertIsNone(normalize(None, "nullable_count", allow_none=True))
        with self.assertRaises(ValueError):
            normalize(None, "required_count", allow_none=False)

        invalid_inputs = (
            True,
            False,
            Decimal("1.5"),
            Decimal("0.0001"),
            Decimal("1000000000000000000000000000000.5"),
            Decimal("NaN"),
            Decimal("sNaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
            1.0,
            1.5,
            "1",
            -1,
            Decimal("-1"),
            Decimal("-1.0"),
        )
        for bad in invalid_inputs:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize(bad, "test_field")

        # Nullable path must still reject booleans and invalid numerics.
        for bad_nullable in (True, False, Decimal("NaN"), Decimal("1.5"), -1):
            with self.subTest(bad_nullable=bad_nullable):
                with self.assertRaises(ValueError):
                    normalize(bad_nullable, "nullable_field", allow_none=True)

    def test_innings_and_batting_mappers_normalize_postgres_decimals(self) -> None:
        raw_innings = SimpleNamespace(
            innings_id=Decimal("10"),
            match_id=Decimal("5"),
            match_source_id="1216517",
            season_year=Decimal("2020"),
            innings_number=Decimal("1"),
            is_super_over=False,
            batting_team_id=Decimal("1"),
            bowling_team_id=Decimal("2"),
            persisted_runs=Decimal("176"),
            persisted_wickets=Decimal("7"),
            persisted_balls=Decimal("120"),
            deliveries_count=Decimal("121"),
            legal_balls=Decimal("120"),
            batter_runs=Decimal("168"),
            wide_runs=Decimal("2"),
            noball_runs=Decimal("1"),
            bye_runs=Decimal("1"),
            legbye_runs=Decimal("4"),
            penalty_runs=Decimal("0"),
            delivery_total_runs=Decimal("176"),
            component_total_runs=Decimal("176"),
            component_mismatch_deliveries_count=Decimal("0"),
            total_wicket_rows=Decimal("7"),
            actual_team_wickets=Decimal("6"),
            retired_hurt_events=Decimal("1"),
            bowler_wickets=Decimal("5"),
            multi_wicket_deliveries_count=Decimal("0"),
            fielder_participation_rows=Decimal("4"),
            caught_wicket_rows=Decimal("3"),
            caught_with_fielder_rows=Decimal("3"),
            caught_without_fielder_rows=Decimal("0"),
        )
        mapped_innings = aggregations_module._map_innings_aggregate_row(
            raw_innings, reconciliation_applicable=True
        )
        for field_name in (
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
        ):
            self.assertIs(type(getattr(mapped_innings, field_name)), int)
        self.assertTrue(mapped_innings.persisted_wickets_reflects_retired_hurt)
        self.assertFalse(mapped_innings.wickets_match_actual_team)
        self.assertTrue(mapped_innings.wickets_match_total_rows)

        raw_batting = SimpleNamespace(
            player_id=Decimal("42"),
            player_source_id="bat-42",
            player_full_name="Test Batter",
            is_super_over=False,
            innings_batted_observed=Decimal("10"),
            innings_as_striker=Decimal("10"),
            runs=Decimal("345"),
            balls_faced=Decimal("250"),
            dots_faced=Decimal("90"),
            ordinary_dismissals=Decimal("6"),
            retired_outs=Decimal("1"),
            retired_hurt_events=Decimal("1"),
            dismissed_innings_observed=Decimal("7"),
            retired_hurt_not_outs_observed=Decimal("1"),
            ordinary_not_outs_observed=Decimal("2"),
        )
        mapped_batting = aggregations_module._map_batting_row(raw_batting)
        for field_name in (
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
        ):
            self.assertIs(type(getattr(mapped_batting, field_name)), int)

        bad_batting = SimpleNamespace(**{**raw_batting.__dict__, "ordinary_dismissals": Decimal("1.5")})
        with self.assertRaises(ValueError):
            aggregations_module._map_batting_row(bad_batting)

        bad_innings = SimpleNamespace(**{**raw_innings.__dict__, "bowler_wickets": Decimal("-1")})
        with self.assertRaises(ValueError):
            aggregations_module._map_innings_aggregate_row(
                bad_innings, reconciliation_applicable=True
            )


class StageP0531ScopedMatchesParityTests(unittest.TestCase):
    """Focused adversarial parity and regression tests for P0.5.3.1 scope decorrelation."""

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

    def test_scoped_matches_adversarial_roles_duplicate_names_overs_and_filters(self) -> None:
        league_a = League(name="League Alpha")
        league_b = League(name="League Beta")
        t1 = Team(full_name="Tigers")
        t2 = Team(full_name="Lions")
        t3 = Team(full_name="Hawks")
        v1 = Venue(name="Venue One")
        v2 = Venue(name="Venue Two")
        self.session.add_all([league_a, league_b, t1, t2, t3, v1, v2])
        self.session.flush()

        s_a_2022 = Season(league_id=league_a.id, year=2022)
        s_a_2023 = Season(league_id=league_a.id, year=2023)
        s_b_2023 = Season(league_id=league_b.id, year=2023)
        self.session.add_all([s_a_2022, s_a_2023, s_b_2023])
        self.session.flush()

        # Two distinct canonical players with identical full_name
        p_dup_1 = Player(source_id="dup-1", full_name="Shared Name")
        p_dup_2 = Player(source_id="dup-2", full_name="Shared Name")
        p_bat_only = Player(source_id="bat-only", full_name="Bat Only")
        p_ns_only = Player(source_id="ns-only", full_name="NS Only")
        p_bowl_only = Player(source_id="bowl-only", full_name="Bowl Only")
        p_fld_only = Player(source_id="fld-only", full_name="Fld Only")
        p_off_crease = Player(source_id="off-crease", full_name="Off Crease")
        p_cb_bowler = Player(source_id="cb-bowl", full_name="CB Bowler")
        p_stray_cb_fld = Player(source_id="stray-cb-fld", full_name="Stray CB Fielder")
        p_never = Player(source_id="never-played", full_name="Bench Player")
        self.session.add_all(
            [
                p_dup_1,
                p_dup_2,
                p_bat_only,
                p_ns_only,
                p_bowl_only,
                p_fld_only,
                p_off_crease,
                p_cb_bowler,
                p_stray_cb_fld,
                p_never,
            ]
        )
        self.session.flush()

        # m1: Regulation + Super Over across overs 0 and 19 (League Alpha, 2022, Venue One)
        m1 = Match(
            source_id="adv-m1",
            season_id=s_a_2022.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2022, 4, 1),
            match_number=1,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.TIE,
        )
        # m2: Regulation + caught-and-bowled + normal catch by same bowler (no double-count),
        # plus off-crease timed_out wicket (League Alpha, 2023, Venue Two)
        m2 = Match(
            source_id="adv-m2",
            season_id=s_a_2023.id,
            venue_id=v2.id,
            team1_id=t1.id,
            team2_id=t3.id,
            match_date=date(2023, 5, 1),
            match_number=2,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t3.id,
            result_type=ResultType.WICKETS,
            result_margin=4,
        )
        # m3: League Beta, 2023, Venue One, only p_dup_2 + empty delivery stream match m4
        m3 = Match(
            source_id="adv-m3",
            season_id=s_b_2023.id,
            venue_id=v1.id,
            team1_id=t2.id,
            team2_id=t3.id,
            match_date=date(2023, 6, 1),
            match_number=3,
            toss_winner_id=t2.id,
            toss_decision=TossDecision.FIELD,
            winner_id=t2.id,
            result_type=ResultType.RUNS,
            result_margin=10,
        )
        m4_empty = Match(
            source_id="adv-m4-empty",
            season_id=s_a_2023.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2023, 7, 1),
            match_number=4,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=None,
            result_type=ResultType.NO_RESULT,
        )
        self.session.add_all([m1, m2, m3, m4_empty])
        self.session.flush()

        m1_reg = Innings(
            match_id=m1.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=5,
            wickets=1,
            balls=2,
            is_super_over=False,
        )
        m1_so = Innings(
            match_id=m1.id,
            innings_number=3,
            batting_team_id=t2.id,
            bowling_team_id=t1.id,
            runs=4,
            wickets=1,
            balls=1,
            is_super_over=True,
        )
        m2_reg = Innings(
            match_id=m2.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t3.id,
            runs=1,
            wickets=3,
            balls=2,
            is_super_over=False,
        )
        m3_reg = Innings(
            match_id=m3.id,
            innings_number=1,
            batting_team_id=t2.id,
            bowling_team_id=t3.id,
            runs=6,
            wickets=0,
            balls=1,
            is_super_over=False,
        )
        m4_inn = Innings(
            match_id=m4_empty.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=0,
            balls=0,
            is_super_over=False,
        )
        self.session.add_all([m1_reg, m1_so, m2_reg, m3_reg, m4_inn])
        self.session.flush()

        # Deliveries in m1_reg (over 0 and boundary over 19)
        d_m1_o0 = Delivery(
            innings_id=m1_reg.id,
            batter_id=p_bat_only.id,
            bowler_id=p_bowl_only.id,
            non_striker_id=p_ns_only.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        d_m1_o19 = Delivery(
            innings_id=m1_reg.id,
            batter_id=p_dup_1.id,
            bowler_id=p_bowl_only.id,
            non_striker_id=p_ns_only.id,
            ball_number=2,
            over_number=19,
            ball_in_over=1,
            batter_runs=1,
            total_runs=1,
            is_legal_delivery=True,
        )
        # Delivery in m1_so (Super Over)
        d_m1_so = Delivery(
            innings_id=m1_so.id,
            batter_id=p_dup_2.id,
            bowler_id=p_bowl_only.id,
            non_striker_id=p_bat_only.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        # Deliveries in m2_reg: p_cb_bowler takes 1 C&B (with stray DeliveryFielder) AND catches another ball
        d_m2_cb = Delivery(
            innings_id=m2_reg.id,
            batter_id=p_dup_1.id,
            bowler_id=p_cb_bowler.id,
            non_striker_id=p_bat_only.id,
            ball_number=1,
            over_number=5,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d_m2_caught = Delivery(
            innings_id=m2_reg.id,
            batter_id=p_bat_only.id,
            bowler_id=p_bowl_only.id,
            non_striker_id=p_dup_1.id,
            ball_number=2,
            over_number=5,
            ball_in_over=2,
            batter_runs=1,
            total_runs=1,
            is_legal_delivery=True,
        )
        # Delivery in m3_reg: p_dup_2 bats, no wickets
        d_m3 = Delivery(
            innings_id=m3_reg.id,
            batter_id=p_dup_2.id,
            bowler_id=p_bowl_only.id,
            non_striker_id=p_ns_only.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        self.session.add_all([d_m1_o0, d_m1_o19, d_m1_so, d_m2_cb, d_m2_caught, d_m3])
        self.session.flush()

        w_m1 = DeliveryWicket(
            delivery_id=d_m1_o19.id,
            player_out_id=p_dup_1.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w_m2_cb = DeliveryWicket(
            delivery_id=d_m2_cb.id,
            player_out_id=p_dup_1.id,
            dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
            is_bowler_wicket=True,
        )
        w_m2_caught = DeliveryWicket(
            delivery_id=d_m2_caught.id,
            player_out_id=p_bat_only.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w_m2_timed_out = DeliveryWicket(
            delivery_id=d_m2_caught.id,
            player_out_id=p_off_crease.id,
            dismissal_kind=DismissalKind.TIMED_OUT,
            is_bowler_wicket=False,
        )
        self.session.add_all([w_m1, w_m2_cb, w_m2_caught, w_m2_timed_out])
        self.session.flush()

        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w_m1.id, fielder_id=p_fld_only.id),
                # Stray fielder on CAUGHT_AND_BOWLED must NOT qualify p_stray_cb_fld
                DeliveryFielder(delivery_wicket_id=w_m2_cb.id, fielder_id=p_stray_cb_fld.id),
                # p_cb_bowler also acts as catcher on w_m2_caught -> m2 must appear once
                DeliveryFielder(delivery_wicket_id=w_m2_caught.id, fielder_id=p_cb_bowler.id),
            ]
        )
        self.session.commit()

        def ids(scope: AnalyticsScope, role: str | None = None) -> list[int]:
            return [m.match_id for m in fetch_scoped_matches(self.session, scope, player_role=role)]

        # 1. Batter-only vs non-striker-only participation across Super Over filters
        self.assertEqual(ids(AnalyticsScope(player_id=p_bat_only.id), "batting"), [m1.id, m2.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_bat_only.id, super_over_filter=SuperOverFilter.ONLY), "batting"), [m1.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_ns_only.id), "batting"), [m1.id, m3.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_ns_only.id, super_over_filter=SuperOverFilter.ONLY), "batting"), [])

        # 2. Bowler-only participation across roles
        self.assertEqual(ids(AnalyticsScope(player_id=p_bowl_only.id), "bowling"), [m1.id, m2.id, m3.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_bowl_only.id), "batting"), [])
        self.assertEqual(ids(AnalyticsScope(player_id=p_bowl_only.id), "fielding"), [])

        # 3. Fielder participation & caught-and-bowled stray fielder exclusion & no double-count
        self.assertEqual(ids(AnalyticsScope(player_id=p_fld_only.id), "fielding"), [m1.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_stray_cb_fld.id), "fielding"), [])
        self.assertEqual(ids(AnalyticsScope(player_id=p_cb_bowler.id), "fielding"), [m2.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_cb_bowler.id), None), [m2.id])

        # 4. Off-crease wicket player_out_id participation
        self.assertEqual(ids(AnalyticsScope(player_id=p_off_crease.id), "batting"), [m2.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_off_crease.id), None), [m2.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_off_crease.id), "bowling"), [])
        self.assertEqual(ids(AnalyticsScope(player_id=p_off_crease.id), "fielding"), [])

        # 5. Two distinct canonical players sharing full_name remain isolated by players.id
        self.assertEqual(ids(AnalyticsScope(player_id=p_dup_1.id), "batting"), [m1.id, m2.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_dup_2.id, super_over_filter=SuperOverFilter.EXCLUDE), "batting"), [m3.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_dup_2.id, super_over_filter=SuperOverFilter.ONLY), "batting"), [m1.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_dup_2.id, super_over_filter=SuperOverFilter.INCLUDE), "batting"), [m1.id, m3.id])

        # 6. Empty / non-qualifying player scopes & empty-delivery matches excluded when role set
        self.assertEqual(ids(AnalyticsScope(player_id=p_never.id), "batting"), [])
        self.assertEqual(ids(AnalyticsScope(player_id=999999), "fielding"), [])
        self.assertEqual(ids(AnalyticsScope(player_id=999999), None), [])
        self.assertEqual(ids(AnalyticsScope(), "batting"), [m1.id, m2.id, m3.id])
        self.assertEqual(ids(AnalyticsScope(), "fielding"), [m1.id, m2.id])  # m3 has no wickets

        # 7. Over-range boundaries (0..0, 19..19, 20..20)
        self.assertEqual(ids(AnalyticsScope(player_id=p_dup_1.id, over_start=0, over_end=0), "batting"), [])
        self.assertEqual(ids(AnalyticsScope(player_id=p_dup_1.id, over_start=19, over_end=19), "batting"), [m1.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_fld_only.id, over_start=19, over_end=19), "fielding"), [m1.id])
        self.assertEqual(ids(AnalyticsScope(player_id=p_fld_only.id, over_start=0, over_end=18), "fielding"), [])
        self.assertEqual(ids(AnalyticsScope(over_start=20, over_end=20), "bowling"), [])

        # 8. Combined league, season, venue, match_team, batting_team, bowling_team, innings_number
        self.assertEqual(
            ids(
                AnalyticsScope(
                    league_id=league_a.id,
                    season_year=2023,
                    venue_id=v2.id,
                    match_team_id=t3.id,
                    batting_team_id=t1.id,
                    bowling_team_id=t3.id,
                    innings_number=1,
                    player_id=p_cb_bowler.id,
                ),
                "fielding",
            ),
            [m2.id],
        )
        self.assertEqual(
            ids(AnalyticsScope(league_id=league_b.id, player_id=p_dup_1.id), "batting"),
            [],
        )

    def test_scoped_matches_parity_on_real_1216517_double_super_over_fixture(self) -> None:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        loader = MatchLoader(ETLContext(self.session))
        match_1216517 = loader.load(fixture)
        self.session.commit()

        # Verify actual players from 1216517 across regulation and Super Overs
        so_batter_id = self.session.query(Delivery.batter_id).join(
            Innings, Delivery.innings_id == Innings.id
        ).filter(
            Innings.match_id == match_1216517.id,
            Innings.is_super_over.is_(True),
        ).limit(1).scalar()
        so_bowler_id = self.session.query(Delivery.bowler_id).join(
            Innings, Delivery.innings_id == Innings.id
        ).filter(
            Innings.match_id == match_1216517.id,
            Innings.is_super_over.is_(True),
        ).limit(1).scalar()
        self.assertIsNotNone(so_batter_id)
        self.assertIsNotNone(so_bowler_id)

        for role, pid in (("batting", so_batter_id), ("bowling", so_bowler_id), ("fielding", None), (None, None)):
            for so_filter in (SuperOverFilter.EXCLUDE, SuperOverFilter.ONLY, SuperOverFilter.INCLUDE):
                rows = fetch_scoped_matches(
                    self.session,
                    AnalyticsScope(
                        match_source_id="double_super_over_match",
                        player_id=pid,
                        super_over_filter=so_filter,
                    ),
                    player_role=role,
                )
                self.assertEqual([r.match_id for r in rows], [match_1216517.id])

        executed_sql: list[str] = []

        def _capture_sql(conn, cursor, statement, parameters, context, executemany) -> None:
            executed_sql.append(statement)

        event.listen(self.engine, "before_cursor_execute", _capture_sql)
        try:
            rows_inc = fetch_scoped_matches(
                self.session,
                AnalyticsScope(match_source_id="double_super_over_match", super_over_filter=SuperOverFilter.INCLUDE),
                player_role="fielding",
            )
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_sql)
        self.assertEqual([r.match_id for r in rows_inc], [match_1216517.id])
        self.assertEqual(len(executed_sql), 1)
        self.assertNotIn("OR EXISTS", executed_sql[0].upper())


class StageP0532BattingAggregationTests(unittest.TestCase):
    """Focused adversarial parity and grain tests for P0.5.3.2 batting optimization."""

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

    def test_adversarial_participation_striker_grain_dismissals_overs_and_pagination(self) -> None:
        league = League(name="Test IPL")
        t1 = Team(full_name="Team One")
        t2 = Team(full_name="Team Two")
        venue = Venue(name="Test Venue")
        self.session.add_all([league, t1, t2, venue])
        self.session.flush()
        season = Season(league_id=league.id, year=2024)
        self.session.add(season)
        self.session.flush()

        p_bat_only = Player(source_id="b-only", full_name="Batter Only")
        p_ns_only = Player(source_id="ns-only", full_name="NonStriker Only")
        p_both = Player(source_id="both", full_name="Both Roles")
        p_wide_only = Player(source_id="wide-only", full_name="Wide Only")
        p_off_crease = Player(source_id="off-c", full_name="Off Crease")
        p_dup_1 = Player(source_id="dup-a", full_name="Same Name")
        p_dup_2 = Player(source_id="dup-b", full_name="Same Name")
        p_bowler = Player(source_id="bw-1", full_name="Bowler")
        self.session.add_all(
            [p_bat_only, p_ns_only, p_both, p_wide_only, p_off_crease, p_dup_1, p_dup_2, p_bowler]
        )
        self.session.flush()

        m1 = Match(
            source_id="p0532-m1",
            season_id=season.id,
            venue_id=venue.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 4, 10),
            match_number=1,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.TIE,
        )
        m2 = Match(
            source_id="p0532-m2",
            season_id=season.id,
            venue_id=venue.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 4, 11),
            match_number=2,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.RUNS,
            result_margin=5,
        )
        self.session.add_all([m1, m2])
        self.session.flush()

        inn1 = Innings(
            match_id=m1.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=10,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        inn1_so = Innings(
            match_id=m1.id,
            innings_number=3,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=6,
            wickets=1,
            balls=1,
            is_super_over=True,
        )
        inn2 = Innings(
            match_id=m2.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=2,
            wickets=3,
            balls=2,
            is_super_over=False,
        )
        self.session.add_all([inn1, inn1_so, inn2])
        self.session.flush()

        # inn1:
        # - over 0: p_bat_only faces no-ball (batter_runs=4, noball_runs=1 -> counts as 1 ball faced!), non-striker p_ns_only
        # - over 0: p_both faces wide-only? Wait: d2 has p_both vs p_ns_only (legal dot, then p_both retired hurt)
        # - over 19: p_both returns and hits 4, non-striker p_dup_1 -> then p_both ordinary bowled
        # - over 19: p_wide_only faces wide (wide_runs=1 -> 0 balls faced, 1 observed innings), non-striker p_dup_2
        d1 = Delivery(
            innings_id=inn1.id,
            batter_id=p_bat_only.id,
            bowler_id=p_bowler.id,
            non_striker_id=p_ns_only.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=4,
            noball_runs=1,
            total_runs=5,
            is_legal_delivery=False,
        )
        d2 = Delivery(
            innings_id=inn1.id,
            batter_id=p_both.id,
            bowler_id=p_bowler.id,
            non_striker_id=p_ns_only.id,
            ball_number=2,
            over_number=0,
            ball_in_over=1,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        d3 = Delivery(
            innings_id=inn1.id,
            batter_id=p_both.id,
            bowler_id=p_bowler.id,
            non_striker_id=p_dup_1.id,
            ball_number=3,
            over_number=19,
            ball_in_over=1,
            batter_runs=4,
            total_runs=4,
            is_legal_delivery=True,
        )
        d4 = Delivery(
            innings_id=inn1.id,
            batter_id=p_wide_only.id,
            bowler_id=p_bowler.id,
            non_striker_id=p_dup_2.id,
            ball_number=4,
            over_number=19,
            ball_in_over=2,
            batter_runs=0,
            wide_runs=1,
            total_runs=1,
            is_legal_delivery=False,
        )
        # inn1_so: p_both hits 6 as striker in Super Over, p_dup_1 non-striker
        d_so = Delivery(
            innings_id=inn1_so.id,
            batter_id=p_both.id,
            bowler_id=p_bowler.id,
            non_striker_id=p_dup_1.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=6,
            total_runs=6,
            is_legal_delivery=True,
        )
        # inn2: p_both is ONLY non-striker (never faces a ball in inn2 -> participation=2 reg inn, striker=1 reg inn!)
        # p_dup_1 faces 2 deliveries (retired hurt not-out + ordinary retired out)
        d5 = Delivery(
            innings_id=inn2.id,
            batter_id=p_dup_1.id,
            bowler_id=p_bowler.id,
            non_striker_id=p_both.id,
            ball_number=1,
            over_number=0,
            ball_in_over=1,
            batter_runs=2,
            total_runs=2,
            is_legal_delivery=True,
        )
        d6 = Delivery(
            innings_id=inn2.id,
            batter_id=p_dup_2.id,
            bowler_id=p_bowler.id,
            non_striker_id=p_both.id,
            ball_number=2,
            over_number=0,
            ball_in_over=2,
            batter_runs=0,
            total_runs=0,
            is_legal_delivery=True,
        )
        self.session.add_all([d1, d2, d3, d4, d_so, d5, d6])
        self.session.flush()

        self.session.add_all(
            [
                DeliveryWicket(delivery_id=d2.id, player_out_id=p_both.id, dismissal_kind=DismissalKind.RETIRED_HURT, is_bowler_wicket=False),
                DeliveryWicket(delivery_id=d3.id, player_out_id=p_both.id, dismissal_kind=DismissalKind.BOWLED, is_bowler_wicket=True),
                DeliveryWicket(delivery_id=d_so.id, player_out_id=p_both.id, dismissal_kind=DismissalKind.RETIRED_OUT, is_bowler_wicket=False),
                DeliveryWicket(delivery_id=d5.id, player_out_id=p_dup_1.id, dismissal_kind=DismissalKind.RETIRED_HURT, is_bowler_wicket=False),
                DeliveryWicket(delivery_id=d6.id, player_out_id=p_dup_2.id, dismissal_kind=DismissalKind.RETIRED_OUT, is_bowler_wicket=False),
                DeliveryWicket(delivery_id=d6.id, player_out_id=p_off_crease.id, dismissal_kind=DismissalKind.TIMED_OUT, is_bowler_wicket=False),
            ]
        )
        self.session.commit()

        # INCLUDE preserves (player_id, is_super_over) separation & deterministic ordering
        inc_rows = fetch_batting_aggregates(
            self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE)
        )
        self.assertEqual(
            [(r.player_id, r.is_super_over) for r in inc_rows],
            sorted((r.player_id, r.is_super_over) for r in inc_rows),
        )
        by_key = {(r.player_id, r.is_super_over): r for r in inc_rows}

        # 1. Batter-only with no-ball counting toward balls_faced
        bat_only = by_key[(p_bat_only.id, False)]
        self.assertEqual((bat_only.innings_batted_observed, bat_only.innings_as_striker, bat_only.runs, bat_only.balls_faced, bat_only.dots_faced, bat_only.ordinary_not_outs_observed), (1, 1, 4, 1, 0, 1))

        # 2. Non-striker-only: 1 innings_batted_observed, 0 innings_as_striker
        ns_only = by_key[(p_ns_only.id, False)]
        self.assertEqual((ns_only.innings_batted_observed, ns_only.innings_as_striker, ns_only.runs, ns_only.balls_faced, ns_only.ordinary_not_outs_observed), (1, 0, 0, 0, 1))

        # 3. Both roles + asymmetric participation (2 reg innings) vs striker (1 reg innings)
        # + retired hurt followed by dismissal in inn1, plus ordinary not-out in inn2!
        both_reg = by_key[(p_both.id, False)]
        self.assertEqual(
            (both_reg.innings_batted_observed, both_reg.innings_as_striker, both_reg.runs, both_reg.balls_faced, both_reg.dots_faced, both_reg.ordinary_dismissals, both_reg.retired_hurt_events, both_reg.dismissed_innings_observed, both_reg.retired_hurt_not_outs_observed, both_reg.ordinary_not_outs_observed),
            (2, 1, 4, 2, 1, 1, 1, 1, 0, 1),
        )
        both_so = by_key[(p_both.id, True)]
        self.assertEqual((both_so.innings_batted_observed, both_so.innings_as_striker, both_so.runs, both_so.balls_faced, both_so.retired_outs, both_so.dismissed_innings_observed), (1, 1, 6, 1, 1, 1))

        # 4. Wide-only: 1 innings_batted_observed, 1 innings_as_striker, 0 balls_faced
        wide_only = by_key[(p_wide_only.id, False)]
        self.assertEqual((wide_only.innings_batted_observed, wide_only.innings_as_striker, wide_only.runs, wide_only.balls_faced, wide_only.dots_faced), (1, 1, 0, 0, 0))

        # 5. Off-crease dismissal without delivery participation
        off_c = by_key[(p_off_crease.id, False)]
        self.assertEqual((off_c.innings_batted_observed, off_c.innings_as_striker, off_c.ordinary_dismissals, off_c.dismissed_innings_observed), (0, 0, 1, 0))

        # 6. Same-name players stay isolated by canonical players.id
        d1_reg = by_key[(p_dup_1.id, False)]
        d2_reg = by_key[(p_dup_2.id, False)]
        self.assertEqual((d1_reg.innings_batted_observed, d1_reg.runs, d1_reg.retired_hurt_events, d1_reg.retired_hurt_not_outs_observed, d1_reg.ordinary_not_outs_observed), (2, 2, 1, 1, 1))
        self.assertEqual((d2_reg.innings_batted_observed, d2_reg.runs, d2_reg.retired_outs, d2_reg.dismissed_innings_observed), (2, 0, 1, 1))
        self.assertIn((p_dup_1.id, True), by_key)
        self.assertNotIn((p_dup_2.id, True), by_key)

        # 7. EXCLUDE & ONLY scopes + player_id filter parity
        excl_rows = fetch_batting_aggregates(self.session, AnalyticsScope(super_over_filter=SuperOverFilter.EXCLUDE))
        only_rows = fetch_batting_aggregates(self.session, AnalyticsScope(super_over_filter=SuperOverFilter.ONLY))
        self.assertTrue(all(not r.is_super_over for r in excl_rows))
        self.assertTrue(all(r.is_super_over for r in only_rows))
        self.assertEqual(len(excl_rows) + len(only_rows), len(inc_rows))

        single_both_excl = fetch_batting_aggregates(
            self.session, AnalyticsScope(player_id=p_both.id, super_over_filter=SuperOverFilter.EXCLUDE)
        )
        self.assertEqual(single_both_excl, (both_reg,))
        single_off_c = fetch_batting_aggregates(
            self.session, AnalyticsScope(player_id=p_off_crease.id, super_over_filter=SuperOverFilter.EXCLUDE)
        )
        self.assertEqual(single_off_c, (off_c,))

        # 8. Over-range boundaries (0..0, 19..19, 20..20)
        o19 = fetch_batting_aggregates(self.session, AnalyticsScope(over_start=19, over_end=19))
        self.assertEqual({r.player_id for r in o19}, {p_both.id, p_wide_only.id, p_dup_1.id, p_dup_2.id})
        o20 = fetch_batting_aggregates(self.session, AnalyticsScope(over_start=20, over_end=20))
        self.assertEqual(o20, ())

        # 9. Pagination ordering, total_count accuracy, and past-end zero-result page
        p1 = fetch_batting_aggregates_page(self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE), limit=3, offset=0)
        p2 = fetch_batting_aggregates_page(self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE), limit=3, offset=3)
        p_end = fetch_batting_aggregates_page(self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE), limit=3, offset=999)
        self.assertEqual(p1.total_count, len(inc_rows))
        self.assertEqual(p2.total_count, len(inc_rows))
        self.assertEqual(p_end.total_count, len(inc_rows))
        self.assertEqual(p1.rows, inc_rows[:3])
        self.assertEqual(p2.rows, inc_rows[3:6])
        self.assertEqual(p_end.rows, ())

    def test_batting_aggregates_on_1216517_super_over_separation(self) -> None:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        loader = MatchLoader(ETLContext(self.session))
        match_1216517 = loader.load(fixture)
        self.session.commit()

        excl = fetch_batting_aggregates(
            self.session, AnalyticsScope(match_id=match_1216517.id, super_over_filter=SuperOverFilter.EXCLUDE)
        )
        only = fetch_batting_aggregates(
            self.session, AnalyticsScope(match_id=match_1216517.id, super_over_filter=SuperOverFilter.ONLY)
        )
        inc = fetch_batting_aggregates(
            self.session, AnalyticsScope(match_id=match_1216517.id, super_over_filter=SuperOverFilter.INCLUDE)
        )
        self.assertEqual(len(excl) + len(only), len(inc))
        self.assertGreater(len(only), 0)
        reg_deliveries = (
            self.session.query(Delivery)
            .join(Innings, Delivery.innings_id == Innings.id)
            .filter(Innings.match_id == match_1216517.id, Innings.is_super_over.is_(False))
            .all()
        )
        so_deliveries = (
            self.session.query(Delivery)
            .join(Innings, Delivery.innings_id == Innings.id)
            .filter(Innings.match_id == match_1216517.id, Innings.is_super_over.is_(True))
            .all()
        )
        self.assertEqual(sum(r.runs for r in excl), sum(d.batter_runs for d in reg_deliveries))
        self.assertEqual(sum(r.balls_faced for r in excl), sum(1 for d in reg_deliveries if d.wide_runs == 0))
        self.assertEqual(sum(r.runs for r in only), sum(d.batter_runs for d in so_deliveries))
        self.assertEqual(sum(r.balls_faced for r in only), sum(1 for d in so_deliveries if d.wide_runs == 0))


class StageP0533PaginationTests(unittest.TestCase):
    """Focused P0.5.3.3 SQL pagination parity, ordering, edge-case, and query-count tests."""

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

    def _count_queries(self, fn):
        executed: list[str] = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            executed.append(statement)

        event.listen(self.engine, "before_cursor_execute", _before)
        try:
            result = fn()
        finally:
            event.remove(self.engine, "before_cursor_execute", _before)
        return result, executed

    def _seed_multi_scope_fixture(self) -> dict:
        league = League(name="Test IPL")
        t1 = Team(full_name="Alpha")
        t2 = Team(full_name="Beta")
        v1 = Venue(name="Venue Alpha")
        v2 = Venue(name="Venue Beta")
        self.session.add_all([league, t1, t2, v1, v2])
        self.session.flush()

        s2023 = Season(league_id=league.id, year=2023)
        s2024 = Season(league_id=league.id, year=2024)
        self.session.add_all([s2023, s2024])
        self.session.flush()

        dup1 = Player(source_id="p-dup-1", full_name="Harmeet Singh")
        dup2 = Player(source_id="p-dup-2", full_name="Harmeet Singh")
        bat3 = Player(source_id="p-bat-3", full_name="Batter Three")
        bowl1 = Player(source_id="p-bowl-1", full_name="Bowler One")
        bowl2 = Player(source_id="p-bowl-2", full_name="Bowler Two")
        fld1 = Player(source_id="p-fld-1", full_name="Fielder One")
        fld2 = Player(source_id="p-fld-2", full_name="Fielder Two")
        self.session.add_all([dup1, dup2, bat3, bowl1, bowl2, fld1, fld2])
        self.session.flush()

        m1 = Match(
            source_id="p0533-m1",
            season_id=s2023.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2023, 4, 5),
            match_number=1,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.TIE,
        )
        m2 = Match(
            source_id="p0533-m2",
            season_id=s2024.id,
            venue_id=v2.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 4, 6),
            match_number=2,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.RUNS,
            result_margin=4,
        )
        m_empty = Match(
            source_id="p0533-m-empty",
            season_id=s2024.id,
            venue_id=v2.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 4, 7),
            match_number=3,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            result_type=ResultType.NO_RESULT,
        )
        self.session.add_all([m1, m2, m_empty])
        self.session.flush()

        i1_reg = Innings(
            match_id=m1.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=7,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        i1_so = Innings(
            match_id=m1.id,
            innings_number=3,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=6,
            wickets=1,
            balls=1,
            is_super_over=True,
        )
        i2_reg = Innings(
            match_id=m2.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=5,
            wickets=2,
            balls=2,
            is_super_over=False,
        )
        self.session.add_all([i1_reg, i1_so, i2_reg])
        self.session.flush()

        d1 = Delivery(
            innings_id=i1_reg.id,
            over_number=0,
            ball_in_over=1,
            ball_number=1,
            is_legal_delivery=True,
            batter_id=dup1.id,
            non_striker_id=dup2.id,
            bowler_id=bowl1.id,
            batter_runs=4,
            total_runs=4,
        )
        d2 = Delivery(
            innings_id=i1_reg.id,
            over_number=1,
            ball_in_over=1,
            ball_number=2,
            is_legal_delivery=True,
            batter_id=dup2.id,
            non_striker_id=bat3.id,
            bowler_id=bowl2.id,
            batter_runs=3,
            total_runs=3,
        )
        d_so = Delivery(
            innings_id=i1_so.id,
            over_number=0,
            ball_in_over=1,
            ball_number=1,
            is_legal_delivery=True,
            batter_id=dup1.id,
            non_striker_id=bat3.id,
            bowler_id=bowl1.id,
            batter_runs=6,
            total_runs=6,
        )
        d3 = Delivery(
            innings_id=i2_reg.id,
            over_number=0,
            ball_in_over=1,
            ball_number=1,
            is_legal_delivery=True,
            batter_id=bat3.id,
            non_striker_id=dup1.id,
            bowler_id=bowl2.id,
            batter_runs=1,
            total_runs=1,
        )
        d4 = Delivery(
            innings_id=i2_reg.id,
            over_number=1,
            ball_in_over=1,
            ball_number=2,
            is_legal_delivery=True,
            batter_id=bowl1.id,
            non_striker_id=bat3.id,
            bowler_id=fld2.id,
            batter_runs=4,
            total_runs=4,
        )
        self.session.add_all([d1, d2, d_so, d3, d4])
        self.session.flush()

        w1 = DeliveryWicket(
            delivery_id=d1.id,
            player_out_id=dup1.id,
            dismissal_kind=DismissalKind.CAUGHT,
            is_bowler_wicket=True,
        )
        w2 = DeliveryWicket(
            delivery_id=d2.id,
            player_out_id=dup2.id,
            dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
            is_bowler_wicket=True,
        )
        w_so = DeliveryWicket(
            delivery_id=d_so.id,
            player_out_id=dup1.id,
            dismissal_kind=DismissalKind.STUMPED,
            is_bowler_wicket=True,
        )
        w3 = DeliveryWicket(
            delivery_id=d3.id,
            player_out_id=bat3.id,
            dismissal_kind=DismissalKind.RUN_OUT,
            is_bowler_wicket=False,
        )
        self.session.add_all([w1, w2, w_so, w3])
        self.session.flush()

        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w1.id, fielder_id=fld1.id),
                DeliveryFielder(delivery_wicket_id=w_so.id, fielder_id=fld1.id),
                DeliveryFielder(delivery_wicket_id=w3.id, fielder_id=fld2.id),
            ]
        )
        self.session.commit()

        return {
            "dup1": dup1,
            "dup2": dup2,
            "bat3": bat3,
            "bowl1": bowl1,
            "bowl2": bowl2,
            "fld1": fld1,
            "fld2": fld2,
            "m1": m1,
            "m2": m2,
            "m_empty": m_empty,
            "v1": v1,
            "v2": v2,
        }

    def test_query_counts_and_empty_vs_past_end_across_all_three_aggregations(self) -> None:
        fx = self._seed_multi_scope_fixture()
        include_scope = AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE)
        empty_scope = AnalyticsScope(match_id=fx["m_empty"].id)

        configs = [
            (fetch_batting_aggregates_page, fetch_batting_aggregates),
            (fetch_bowling_aggregates_page, fetch_bowling_aggregates),
            (fetch_fielding_aggregates_page, fetch_fielding_aggregates),
        ]

        for page_fn, full_fn in configs:
            full_rows = full_fn(self.session, include_scope)
            expected_total = len(full_rows)
            self.assertGreaterEqual(expected_total, 4)

            # Unpaginated -> 1 query, no window function
            unpaged, sqls = self._count_queries(lambda fn=page_fn: fn(self.session, include_scope))
            self.assertEqual(len(sqls), 1)
            self.assertNotIn("_ANALYTICS_TOTAL_COUNT", sqls[0].upper())
            self.assertEqual(unpaged.total_count, expected_total)
            self.assertEqual(unpaged.rows, full_rows)

            # Non-empty first page & middle page & offset-only -> 1 query each
            p1, sqls_p1 = self._count_queries(
                lambda fn=page_fn: fn(self.session, include_scope, limit=2, offset=0)
            )
            p2, sqls_p2 = self._count_queries(
                lambda fn=page_fn: fn(self.session, include_scope, limit=2, offset=2)
            )
            off_only, sqls_off = self._count_queries(
                lambda fn=page_fn: fn(self.session, include_scope, limit=None, offset=2)
            )
            self.assertEqual(len(sqls_p1), 1)
            self.assertEqual(len(sqls_p2), 1)
            self.assertEqual(len(sqls_off), 1)
            self.assertIn("_ANALYTICS_TOTAL_COUNT", sqls_p1[0].upper())
            self.assertIn("_ANALYTICS_TOTAL_COUNT", sqls_p2[0].upper())
            self.assertIn("_ANALYTICS_TOTAL_COUNT", sqls_off[0].upper())
            self.assertEqual(p1.total_count, expected_total)
            self.assertEqual(p2.total_count, expected_total)
            self.assertEqual(off_only.total_count, expected_total)
            self.assertEqual(p1.rows, full_rows[:2])
            self.assertEqual(p2.rows, full_rows[2:4])
            self.assertEqual(off_only.rows, full_rows[2:])

            # Empty scope with offset=0 -> 1 query and total_count=0 (no fallback)
            empty_p0, sqls_e0 = self._count_queries(
                lambda fn=page_fn: fn(self.session, empty_scope, limit=5, offset=0)
            )
            self.assertEqual(len(sqls_e0), 1)
            self.assertEqual(empty_p0.rows, ())
            self.assertEqual(empty_p0.total_count, 0)

            # Empty scope with offset>0 -> 2 queries (fallback COUNT(*)), exact 0 total
            empty_p2, sqls_e2 = self._count_queries(
                lambda fn=page_fn: fn(self.session, empty_scope, limit=5, offset=2)
            )
            self.assertEqual(len(sqls_e2), 2)
            self.assertEqual(empty_p2.rows, ())
            self.assertEqual(empty_p2.total_count, 0)

            # Exact boundary offset == total_count and past-end offset > total_count -> 2 queries, exact total_count
            at_end, sqls_end = self._count_queries(
                lambda fn=page_fn: fn(self.session, include_scope, limit=2, offset=expected_total)
            )
            past_end, sqls_past = self._count_queries(
                lambda fn=page_fn: fn(self.session, include_scope, limit=2, offset=expected_total + 10)
            )
            self.assertEqual(len(sqls_end), 2)
            self.assertEqual(len(sqls_past), 2)
            self.assertEqual(at_end.rows, ())
            self.assertEqual(past_end.rows, ())
            self.assertEqual(at_end.total_count, expected_total)
            self.assertEqual(past_end.total_count, expected_total)

    def test_pagination_parity_across_page_sizes_filters_and_duplicate_names(self) -> None:
        fx = self._seed_multi_scope_fixture()

        scopes = [
            AnalyticsScope(super_over_filter=SuperOverFilter.EXCLUDE),
            AnalyticsScope(super_over_filter=SuperOverFilter.ONLY),
            AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE),
            AnalyticsScope(season_year=2023, super_over_filter=SuperOverFilter.INCLUDE),
            AnalyticsScope(venue_id=fx["v2"].id),
            AnalyticsScope(match_id=fx["m1"].id, over_start=0, over_end=0),
            AnalyticsScope(player_id=fx["dup1"].id, super_over_filter=SuperOverFilter.INCLUDE),
            AnalyticsScope(player_id=fx["dup2"].id, super_over_filter=SuperOverFilter.INCLUDE),
        ]

        for scope in scopes:
            for page_fn, full_fn in [
                (fetch_batting_aggregates_page, fetch_batting_aggregates),
                (fetch_bowling_aggregates_page, fetch_bowling_aggregates),
                (fetch_fielding_aggregates_page, fetch_fielding_aggregates),
            ]:
                expected = full_fn(self.session, scope)
                expected_keys = [(r.player_id, r.is_super_over) for r in expected]
                self.assertEqual(expected_keys, sorted(expected_keys))

                for page_size in (1, 2, 3):
                    collected = []
                    offset = 0
                    while True:
                        page = page_fn(self.session, scope, limit=page_size, offset=offset)
                        self.assertEqual(page.total_count, len(expected))
                        self.assertEqual(page.limit, page_size)
                        self.assertEqual(page.offset, offset)
                        if not page.rows:
                            self.assertGreaterEqual(offset, len(expected))
                            break
                        collected.extend(page.rows)
                        offset += page_size
                    self.assertEqual(tuple(collected), expected)

        # Duplicate-name players stay separate across pages in INCLUDE scope
        inc_bat = fetch_batting_aggregates_page(
            self.session,
            AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE),
            limit=2,
            offset=0,
        )
        p2_bat = fetch_batting_aggregates_page(
            self.session,
            AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE),
            limit=2,
            offset=2,
        )
        dup_ids_seen = {
            r.player_id
            for r in (inc_bat.rows + p2_bat.rows)
            if r.player_full_name == "Harmeet Singh"
        }
        self.assertEqual(dup_ids_seen, {fx["dup1"].id, fx["dup2"].id})

    def test_pagination_validation_rejects_invalid_and_boolean_arguments(self) -> None:
        for fn in (
            fetch_batting_aggregates_page,
            fetch_bowling_aggregates_page,
            fetch_fielding_aggregates_page,
        ):
            for bad_limit in (0, -1, True, False):
                with self.assertRaises(ValueError):
                    fn(self.session, limit=bad_limit)
            for bad_offset in (-1, True, False):
                with self.assertRaises(ValueError):
                    fn(self.session, offset=bad_offset)

    def test_1216517_double_super_over_pagination_parity_and_single_query(self) -> None:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        loader = MatchLoader(ETLContext(self.session))
        match_1216517 = loader.load(fixture)
        self.session.commit()

        for so_filter in (
            SuperOverFilter.EXCLUDE,
            SuperOverFilter.ONLY,
            SuperOverFilter.INCLUDE,
        ):
            scope = AnalyticsScope(match_id=match_1216517.id, super_over_filter=so_filter)
            for page_fn, full_fn in [
                (fetch_batting_aggregates_page, fetch_batting_aggregates),
                (fetch_bowling_aggregates_page, fetch_bowling_aggregates),
                (fetch_fielding_aggregates_page, fetch_fielding_aggregates),
            ]:
                expected = full_fn(self.session, scope)
                collected = []
                offset = 0
                while offset < len(expected):
                    page, sqls = self._count_queries(
                        lambda fn=page_fn, s=scope, o=offset: fn(self.session, s, limit=5, offset=o)
                    )
                    self.assertEqual(len(sqls), 1)
                    self.assertEqual(page.total_count, len(expected))
                    collected.extend(page.rows)
                    offset += 5
                self.assertEqual(tuple(collected), expected)

                past, past_sqls = self._count_queries(
                    lambda fn=page_fn, s=scope: fn(self.session, s, limit=5, offset=len(expected) + 1)
                )
                self.assertEqual(len(past_sqls), 2)
                self.assertEqual(past.rows, ())
                self.assertEqual(past.total_count, len(expected))


class StageP0534BowlingAggregationTests(unittest.TestCase):
    """Focused adversarial parity, maiden, wicket-grain, scope, and pagination tests for P0.5.3.4."""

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

    def _capture_sql(self, fn):
        executed: list[str] = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            executed.append(statement)

        event.listen(self.engine, "before_cursor_execute", _before)
        try:
            res = fn()
        finally:
            event.remove(self.engine, "before_cursor_execute", _before)
        return res, executed

    def test_adversarial_maidens_extras_split_overs_super_over_wickets_and_scopes(self) -> None:
        league = League(name="Test IPL")
        t1 = Team(full_name="Team One")
        t2 = Team(full_name="Team Two")
        t3 = Team(full_name="Team Three")
        v1 = Venue(name="Venue One")
        v2 = Venue(name="Venue Two")
        self.session.add_all([league, t1, t2, t3, v1, v2])
        self.session.flush()

        s2023 = Season(league_id=league.id, year=2023)
        s2024 = Season(league_id=league.id, year=2024)
        self.session.add_all([s2023, s2024])
        self.session.flush()

        bat1 = Player(source_id="bat-1", full_name="Batter One")
        bat2 = Player(source_id="bat-2", full_name="Batter Two")
        dup_a = Player(source_id="bw-dup-a", full_name="Harmeet Singh")
        dup_b = Player(source_id="bw-dup-b", full_name="Harmeet Singh")
        bw_split = Player(source_id="bw-split", full_name="Split Bowler")
        self.session.add_all([bat1, bat2, dup_a, dup_b, bw_split])
        self.session.flush()

        m1 = Match(
            source_id="p0534-m1",
            season_id=s2023.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2023, 4, 10),
            match_number=1,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.TIE,
        )
        m2 = Match(
            source_id="p0534-m2",
            season_id=s2024.id,
            venue_id=v2.id,
            team1_id=t1.id,
            team2_id=t3.id,
            match_date=date(2024, 4, 12),
            match_number=2,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.RUNS,
            result_margin=10,
        )
        m_empty = Match(
            source_id="p0534-m-empty",
            season_id=s2024.id,
            venue_id=v2.id,
            team1_id=t2.id,
            team2_id=t3.id,
            match_date=date(2024, 4, 15),
            match_number=3,
            toss_winner_id=t2.id,
            toss_decision=TossDecision.BAT,
            result_type=ResultType.NO_RESULT,
        )
        self.session.add_all([m1, m2, m_empty])
        self.session.flush()

        i1_reg = Innings(
            match_id=m1.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=14,
            wickets=3,
            balls=16,
            is_super_over=False,
        )
        i1_so = Innings(
            match_id=m1.id,
            innings_number=3,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=0,
            balls=6,
            is_super_over=True,
        )
        i2_reg = Innings(
            match_id=m2.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t3.id,
            runs=0,
            wickets=0,
            balls=9,
            is_super_over=False,
        )
        self.session.add_all([i1_reg, i1_so, i2_reg])
        self.session.flush()

        # i1_reg over 0: dup_a bowls 6 legal balls, byes/legbyes/penalty only -> 1 maiden
        d_multi_wicket = None
        for bi in range(1, 7):
            d = Delivery(
                innings_id=i1_reg.id,
                batter_id=bat1.id,
                non_striker_id=bat2.id,
                bowler_id=dup_a.id,
                ball_number=bi,
                over_number=0,
                ball_in_over=bi,
                bye_runs=2 if bi == 1 else 0,
                legbye_runs=1 if bi == 2 else 0,
                penalty_runs=5 if bi == 3 else 0,
                total_runs=2 if bi == 1 else (1 if bi == 2 else (5 if bi == 3 else 0)),
                is_legal_delivery=True,
            )
            self.session.add(d)
            if bi == 6:
                d_multi_wicket = d

        # i1_reg over 1: dup_a bowls 6 legal balls + 1 wide + 1 noball (2 conceded -> NOT maiden)
        d_noball_wicket = None
        i1_b = 6
        i1_b += 1
        self.session.add(
            Delivery(
                innings_id=i1_reg.id,
                batter_id=bat1.id,
                non_striker_id=bat2.id,
                bowler_id=dup_a.id,
                ball_number=i1_b,
                over_number=1,
                ball_in_over=1,
                wide_runs=1,
                total_runs=1,
                is_legal_delivery=False,
            )
        )
        i1_b += 1
        d_noball_wicket = Delivery(
            innings_id=i1_reg.id,
            batter_id=bat1.id,
            non_striker_id=bat2.id,
            bowler_id=dup_a.id,
            ball_number=i1_b,
            over_number=1,
            ball_in_over=2,
            noball_runs=1,
            total_runs=1,
            is_legal_delivery=False,
        )
        self.session.add(d_noball_wicket)
        for bi in range(1, 7):
            i1_b += 1
            self.session.add(
                Delivery(
                    innings_id=i1_reg.id,
                    batter_id=bat1.id,
                    non_striker_id=bat2.id,
                    bowler_id=dup_a.id,
                    ball_number=i1_b,
                    over_number=1,
                    ball_in_over=bi + 2,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )

        # i1_reg over 2: split over 3 legal by dup_b + 3 legal by bw_split, 0 runs -> 0 maidens each
        for bi in range(1, 7):
            i1_b += 1
            self.session.add(
                Delivery(
                    innings_id=i1_reg.id,
                    batter_id=bat1.id,
                    non_striker_id=bat2.id,
                    bowler_id=dup_b.id if bi <= 3 else bw_split.id,
                    ball_number=i1_b,
                    over_number=2,
                    ball_in_over=bi,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )

        # i1_so over 0 (Super Over): dup_a bowls 6 legal balls for 0 runs -> STILL 0 maidens in Super Over
        for bi in range(1, 7):
            self.session.add(
                Delivery(
                    innings_id=i1_so.id,
                    batter_id=bat1.id,
                    non_striker_id=bat2.id,
                    bowler_id=dup_a.id,
                    ball_number=bi,
                    over_number=0,
                    ball_in_over=bi,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )

        # i2_reg: dup_a bowls over 0 (6 legal balls, 0 runs -> 2nd maiden across separate innings)
        #         bw_split bowls over 2 (3 legal balls, 0 runs -> 0 maidens; must NOT combine with i1_reg over 2!)
        for bi in range(1, 7):
            self.session.add(
                Delivery(
                    innings_id=i2_reg.id,
                    batter_id=bat1.id,
                    non_striker_id=bat2.id,
                    bowler_id=dup_a.id,
                    ball_number=bi,
                    over_number=0,
                    ball_in_over=bi,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
        for bi in range(1, 4):
            self.session.add(
                Delivery(
                    innings_id=i2_reg.id,
                    batter_id=bat1.id,
                    non_striker_id=bat2.id,
                    bowler_id=bw_split.id,
                    ball_number=6 + bi,
                    over_number=2,
                    ball_in_over=bi,
                    total_runs=0,
                    is_legal_delivery=True,
                )
            )
        self.session.flush()

        # Multiple wicket records on one delivery + non-bowler run-out + retired-hurt: no aggregate multiplication
        w_bowled = DeliveryWicket(
            delivery_id=d_multi_wicket.id,
            player_out_id=bat1.id,
            dismissal_kind=DismissalKind.BOWLED,
            is_bowler_wicket=True,
        )
        w_retired = DeliveryWicket(
            delivery_id=d_multi_wicket.id,
            player_out_id=bat2.id,
            dismissal_kind=DismissalKind.RETIRED_HURT,
            is_bowler_wicket=False,
        )
        w_run_out = DeliveryWicket(
            delivery_id=d_noball_wicket.id,
            player_out_id=bat2.id,
            dismissal_kind=DismissalKind.RUN_OUT,
            is_bowler_wicket=False,
        )
        self.session.add_all([w_bowled, w_retired, w_run_out])
        self.session.commit()

        # 1. INCLUDE scope keeps regulation & Super Over separate and duplicate Harmeet Singh distinct
        inc_rows = fetch_bowling_aggregates(
            self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE)
        )
        by_key = {(r.player_id, r.is_super_over): r for r in inc_rows}
        self.assertEqual(set(by_key.keys()), {(dup_a.id, False), (dup_a.id, True), (dup_b.id, False), (bw_split.id, False)})

        ra = by_key[(dup_a.id, False)]
        self.assertEqual(ra.innings_bowled, 2)
        self.assertEqual(ra.deliveries_bowled, 20)  # 6 + 8 + 6
        self.assertEqual(ra.legal_balls, 18)
        self.assertEqual(ra.runs_conceded, 2)
        self.assertEqual(ra.maidens, 2)  # 1 in i1_reg over 0 + 1 in i2_reg over 0; over 1 broken by wd+nb
        self.assertEqual(ra.wides, 1)
        self.assertEqual(ra.wide_runs, 1)
        self.assertEqual(ra.noballs, 1)
        self.assertEqual(ra.noball_runs, 1)
        self.assertEqual(ra.bowler_wickets, 1)
        self.assertEqual(ra.wicket_events_on_deliveries, 3)

        ra_so = by_key[(dup_a.id, True)]
        self.assertEqual(ra_so.legal_balls, 6)
        self.assertEqual(ra_so.runs_conceded, 0)
        self.assertEqual(ra_so.maidens, 0)  # Super Over never earns regulation maidens
        self.assertEqual(ra_so.bowler_wickets, 0)

        rb = by_key[(dup_b.id, False)]
        self.assertEqual((rb.innings_bowled, rb.legal_balls, rb.maidens), (1, 3, 0))
        rc = by_key[(bw_split.id, False)]
        self.assertEqual((rc.innings_bowled, rc.legal_balls, rc.maidens), (2, 6, 0))

        # 2. Custom balls_per_over=3 grants maidens on 3-ball zero-run overs (no hardcoded 6)
        bpo3 = {
            (r.player_id, r.is_super_over): r
            for r in fetch_bowling_aggregates(
                self.session,
                AnalyticsScope(match_id=m1.id, super_over_filter=SuperOverFilter.EXCLUDE),
                balls_per_over=3,
            )
        }
        self.assertEqual(bpo3[(dup_a.id, False)].maidens, 0)  # 6 != 3
        self.assertEqual(bpo3[(dup_b.id, False)].maidens, 1)
        self.assertEqual(bpo3[(bw_split.id, False)].maidens, 1)

        # 3. Scope filters (player, match, innings, venue, season, teams, over range)
        only_rows = fetch_bowling_aggregates(self.session, AnalyticsScope(super_over_filter=SuperOverFilter.ONLY))
        self.assertEqual([(r.player_id, r.is_super_over, r.maidens) for r in only_rows], [(dup_a.id, True, 0)])

        s2023_rows = fetch_bowling_aggregates(self.session, AnalyticsScope(season_year=2023))
        self.assertEqual({r.player_id: r.maidens for r in s2023_rows}[dup_a.id], 1)

        v2_rows = fetch_bowling_aggregates(self.session, AnalyticsScope(venue_id=v2.id))
        self.assertEqual([(r.player_id, r.maidens) for r in v2_rows], [(dup_a.id, 1), (bw_split.id, 0)])

        inn1_rows = fetch_bowling_aggregates(self.session, AnalyticsScope(innings_id=i1_reg.id))
        self.assertEqual({r.player_id: r.legal_balls for r in inn1_rows}[dup_a.id], 12)

        t3_rows = fetch_bowling_aggregates(self.session, AnalyticsScope(bowling_team_id=t3.id, batting_team_id=t1.id))
        self.assertEqual([r.player_id for r in t3_rows], [dup_a.id, bw_split.id])

        p_dup_b_rows = fetch_bowling_aggregates(self.session, AnalyticsScope(player_id=dup_b.id))
        self.assertEqual([(r.player_id, r.legal_balls) for r in p_dup_b_rows], [(dup_b.id, 3)])

        over0_rows = fetch_bowling_aggregates(self.session, AnalyticsScope(match_id=m1.id, over_start=0, over_end=0))
        self.assertEqual([(r.player_id, r.maidens, r.legal_balls) for r in over0_rows], [(dup_a.id, 1, 6)])

        # 4. Pagination, past-end, empty offset=0, and P0.5.3.3 query counts + SQL structure check
        p1, sql1 = self._capture_sql(
            lambda: fetch_bowling_aggregates_page(
                self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE), limit=2, offset=0
            )
        )
        p2, sql2 = self._capture_sql(
            lambda: fetch_bowling_aggregates_page(
                self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE), limit=2, offset=2
            )
        )
        past, sql_past = self._capture_sql(
            lambda: fetch_bowling_aggregates_page(
                self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE), limit=2, offset=4
            )
        )
        m_empty_id = m_empty.id
        empty0, sql_e0 = self._capture_sql(
            lambda: fetch_bowling_aggregates_page(
                self.session, AnalyticsScope(match_id=m_empty_id), limit=2, offset=0
            )
        )
        self.assertEqual((len(sql1), len(sql2), len(sql_past), len(sql_e0)), (1, 1, 2, 1))
        self.assertIn("bowling_over_agg", sql1[0].lower())
        self.assertNotIn("bowling_over_totals", sql1[0].lower())
        self.assertEqual(p1.rows + p2.rows, inc_rows)
        self.assertEqual((p1.total_count, p2.total_count, past.total_count), (4, 4, 4))
        self.assertEqual(past.rows, ())
        self.assertEqual((empty0.rows, empty0.total_count), ((), 0))

    def test_1216517_bowling_aggregates_and_super_over_maidens(self) -> None:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        loader = MatchLoader(ETLContext(self.session))
        match_1216517 = loader.load(fixture)
        self.session.commit()

        for so_filter, expected_so in (
            (SuperOverFilter.EXCLUDE, False),
            (SuperOverFilter.ONLY, True),
        ):
            scope = AnalyticsScope(match_id=match_1216517.id, super_over_filter=so_filter)
            rows = fetch_bowling_aggregates(self.session, scope)
            deliveries = (
                self.session.query(Delivery)
                .join(Innings, Delivery.innings_id == Innings.id)
                .filter(Innings.match_id == match_1216517.id, Innings.is_super_over.is_(expected_so))
                .all()
            )
            wickets = (
                self.session.query(DeliveryWicket)
                .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
                .join(Innings, Delivery.innings_id == Innings.id)
                .filter(Innings.match_id == match_1216517.id, Innings.is_super_over.is_(expected_so))
                .all()
            )
            self.assertGreater(len(rows), 0)
            self.assertEqual(
                sum(r.runs_conceded for r in rows),
                sum(d.batter_runs + d.wide_runs + d.noball_runs for d in deliveries),
            )
            self.assertEqual(
                sum(r.legal_balls for r in rows),
                sum(1 for d in deliveries if d.is_legal_delivery),
            )
            self.assertEqual(
                sum(r.bowler_wickets for r in rows),
                sum(1 for w in wickets if w.is_bowler_wicket),
            )
            self.assertEqual(sum(r.wicket_events_on_deliveries for r in rows), len(wickets))
            if expected_so:
                self.assertTrue(all(r.is_super_over and r.maidens == 0 for r in rows))


class StageP0535QueryConsolidationTests(unittest.TestCase):
    """Focused P0.5.3.5 query consolidation tests for partnership prep and fielding quality."""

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

    def _capture_sql(self, fn):
        executed: list[str] = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            executed.append(statement)

        event.listen(self.engine, "before_cursor_execute", _before)
        try:
            res = fn()
        finally:
            event.remove(self.engine, "before_cursor_execute", _before)
        return res, executed

    def test_batch_partnership_reuses_innings_rows_and_preserves_batching_order_and_empty_edge_cases(self) -> None:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        loader = MatchLoader(ETLContext(self.session))
        match_1216517 = loader.load(fixture)

        season = self.session.query(Season).first()
        venue = self.session.query(Venue).first()
        teams = self.session.query(Team).limit(2).all()
        empty_match = Match(
            source_id="p0535-empty-del",
            season_id=season.id,
            venue_id=venue.id,
            team1_id=teams[0].id,
            team2_id=teams[1].id,
            match_date=date(2020, 10, 19),
            match_number=999,
            toss_winner_id=teams[0].id,
            toss_decision=TossDecision.BAT,
            result_type=ResultType.NO_RESULT,
        )
        self.session.add(empty_match)
        self.session.flush()

        # Two empty-delivery innings: one with persisted_runs>0 (INCOMPLETE), one all zero (UNKNOWN)
        inn_empty_persisted = Innings(
            match_id=empty_match.id,
            innings_number=1,
            batting_team_id=teams[0].id,
            bowling_team_id=teams[1].id,
            runs=12,
            wickets=0,
            balls=6,
            is_super_over=False,
        )
        inn_empty_zero = Innings(
            match_id=empty_match.id,
            innings_number=2,
            batting_team_id=teams[1].id,
            bowling_team_id=teams[0].id,
            runs=0,
            wickets=0,
            balls=0,
            is_super_over=False,
        )
        self.session.add_all([inn_empty_persisted, inn_empty_zero])
        self.session.commit()

        # Empty input issues zero SQL queries
        empty_res, empty_sql = self._capture_sql(
            lambda: prepare_batch_innings_partnership_inputs_for_rows(self.session, ())
        )
        self.assertEqual(empty_res, {})
        self.assertEqual(empty_sql, [])

        # Fetch all 8 InningsScopeRows once
        all_rows = fetch_innings_scope(
            self.session, AnalyticsScope(super_over_filter=SuperOverFilter.INCLUDE)
        )
        all_ids = [r.innings_id for r in all_rows]
        overrides = {all_ids[0]: InningsCompletionState.COMPLETED}

        baseline = prepare_batch_innings_partnership_inputs(
            self.session,
            all_ids,
            completion_overrides=overrides,
            batch_size=3,
        )

        # for_rows executes 2 queries per batch (Delivery + DeliveryWicket), zero innings-scope re-queries
        reused_res, reused_sql = self._capture_sql(
            lambda: prepare_batch_innings_partnership_inputs_for_rows(
                self.session,
                list(reversed(all_rows)),  # unsorted input must normalize deterministically
                completion_overrides=overrides,
                batch_size=3,
            )
        )
        self.assertEqual(reused_res, baseline)
        self.assertEqual(list(reused_res.keys()), sorted(all_ids))
        # 8 innings at batch_size=3 -> 3 chunks * 2 queries (or 1 if chunk has no deliveries) <= 6; no FROM innings
        self.assertLessEqual(len(reused_sql), 6)
        self.assertTrue(all("FROM INNINGS" not in s.upper() for s in reused_sql))
        self.assertEqual(
            reused_res[inn_empty_persisted.id].completion_state,
            InningsCompletionState.INCOMPLETE,
        )
        self.assertEqual(
            reused_res[inn_empty_zero.id].completion_state,
            InningsCompletionState.UNKNOWN,
        )
        self.assertEqual(
            reused_res[all_ids[0]].completion_state,
            InningsCompletionState.COMPLETED,
        )

        # Optional innings_rows on prepare_batch_innings_partnership_inputs skips scope re-fetch cleanly
        m_1216517_id = match_1216517.id
        m_1216517_innings_ids = [r.innings_id for r in all_rows if r.match_id == m_1216517_id]
        opt_res, opt_sql = self._capture_sql(
            lambda: prepare_batch_innings_partnership_inputs(
                self.session,
                m_1216517_innings_ids,
                innings_rows=all_rows,
                batch_size=50,
            )
        )
        self.assertEqual(len(opt_sql), 2)
        self.assertTrue(all("FROM INNINGS" not in s.upper() for s in opt_sql))
        self.assertEqual(len(opt_res), 6)

        # Nonexistent innings still omitted cleanly in legacy mode and mixed mode
        missing_res = prepare_batch_innings_partnership_inputs(
            self.session, [999999, all_ids[0]], innings_rows=[all_rows[0]]
        )
        self.assertEqual(list(missing_res.keys()), [all_ids[0]])

        # Conflicting duplicate innings_rows rejected explicitly
        with self.assertRaises(ValueError):
            prepare_batch_innings_partnership_inputs_for_rows(
                self.session,
                [
                    all_rows[0],
                    replace(
                        all_rows[0],
                        persisted_runs=all_rows[0].persisted_runs + 1,
                    ),
                ],
            )

    def test_consolidated_fielding_scope_quality_totals_single_query_and_edge_cases(self) -> None:
        league = League(name="Indian Premier League")
        t1 = Team(full_name="Team One")
        t2 = Team(full_name="Team Two")
        v1 = Venue(name="Venue One")
        self.session.add_all([league, t1, t2, v1])
        self.session.flush()
        season = Season(league_id=league.id, year=2024)
        self.session.add(season)
        self.session.flush()

        bat1 = Player(source_id="fq-bat1", full_name="Bat One")
        bat2 = Player(source_id="fq-bat2", full_name="Bat Two")
        bowler = Player(source_id="fq-bowl", full_name="Bowler")
        fld1 = Player(source_id="fq-fld1", full_name="Fielder One")
        fld2 = Player(source_id="fq-fld2", full_name="Fielder Two")
        self.session.add_all([bat1, bat2, bowler, fld1, fld2])
        self.session.flush()

        m1 = Match(
            source_id="p0535-fld-m1",
            season_id=season.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 5, 1),
            match_number=1,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            winner_id=t1.id,
            result_type=ResultType.TIE,
        )
        m_empty = Match(
            source_id="p0535-fld-empty",
            season_id=season.id,
            venue_id=v1.id,
            team1_id=t1.id,
            team2_id=t2.id,
            match_date=date(2024, 5, 2),
            match_number=2,
            toss_winner_id=t1.id,
            toss_decision=TossDecision.BAT,
            result_type=ResultType.NO_RESULT,
        )
        self.session.add_all([m1, m_empty])
        self.session.flush()

        i_reg = Innings(
            match_id=m1.id,
            innings_number=1,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=4,
            balls=4,
            is_super_over=False,
        )
        i_so = Innings(
            match_id=m1.id,
            innings_number=3,
            batting_team_id=t1.id,
            bowling_team_id=t2.id,
            runs=0,
            wickets=2,
            balls=2,
            is_super_over=True,
        )
        self.session.add_all([i_reg, i_so])
        self.session.flush()

        d_reg_ro = Delivery(
            innings_id=i_reg.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowler.id,
            ball_number=1, over_number=0, ball_in_over=1, total_runs=0, is_legal_delivery=True,
        )
        d_reg_miss = Delivery(
            innings_id=i_reg.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowler.id,
            ball_number=2, over_number=0, ball_in_over=2, total_runs=0, is_legal_delivery=True,
        )
        d_reg_cb = Delivery(
            innings_id=i_reg.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowler.id,
            ball_number=3, over_number=0, ball_in_over=3, total_runs=0, is_legal_delivery=True,
        )
        d_reg_caught_o1 = Delivery(
            innings_id=i_reg.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowler.id,
            ball_number=4, over_number=1, ball_in_over=1, total_runs=0, is_legal_delivery=True,
        )
        d_so_miss = Delivery(
            innings_id=i_so.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowler.id,
            ball_number=1, over_number=0, ball_in_over=1, total_runs=0, is_legal_delivery=True,
        )
        d_so_caught = Delivery(
            innings_id=i_so.id, batter_id=bat1.id, non_striker_id=bat2.id, bowler_id=bowler.id,
            ball_number=2, over_number=0, ball_in_over=2, total_runs=0, is_legal_delivery=True,
        )
        self.session.add_all([d_reg_ro, d_reg_miss, d_reg_cb, d_reg_caught_o1, d_so_miss, d_so_caught])
        self.session.flush()

        w_reg_ro = DeliveryWicket(
            delivery_id=d_reg_ro.id, player_out_id=bat1.id, dismissal_kind=DismissalKind.RUN_OUT, is_bowler_wicket=False
        )
        w_reg_miss = DeliveryWicket(
            delivery_id=d_reg_miss.id, player_out_id=bat2.id, dismissal_kind=DismissalKind.CAUGHT, is_bowler_wicket=True
        )
        w_reg_cb = DeliveryWicket(
            delivery_id=d_reg_cb.id, player_out_id=bat1.id, dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED, is_bowler_wicket=True
        )
        w_reg_caught_o1 = DeliveryWicket(
            delivery_id=d_reg_caught_o1.id, player_out_id=bat2.id, dismissal_kind=DismissalKind.CAUGHT, is_bowler_wicket=True
        )
        w_so_miss = DeliveryWicket(
            delivery_id=d_so_miss.id, player_out_id=bat1.id, dismissal_kind=DismissalKind.CAUGHT, is_bowler_wicket=True
        )
        w_so_caught = DeliveryWicket(
            delivery_id=d_so_caught.id, player_out_id=bat2.id, dismissal_kind=DismissalKind.CAUGHT, is_bowler_wicket=True
        )
        self.session.add_all([w_reg_ro, w_reg_miss, w_reg_cb, w_reg_caught_o1, w_so_miss, w_so_caught])
        self.session.flush()

        # Multiple fielders on w_reg_ro (2 credits), plus attributed reg over-1 catch and SO catch
        self.session.add_all(
            [
                DeliveryFielder(delivery_wicket_id=w_reg_ro.id, fielder_id=fld1.id),
                DeliveryFielder(delivery_wicket_id=w_reg_ro.id, fielder_id=fld2.id),
                DeliveryFielder(delivery_wicket_id=w_reg_caught_o1.id, fielder_id=fld1.id),
                DeliveryFielder(delivery_wicket_id=w_so_caught.id, fielder_id=fld2.id),
            ]
        )
        self.session.commit()

        m1_id = m1.id
        m_empty_id = m_empty.id
        fld1_id = fld1.id

        # Regulation EXCLUDE: reg_attr = 2 (ro) + 1 (c&b) + 1 (over 1 caught) = 4; reg_missing = 1
        t_excl, sql_excl = self._capture_sql(
            lambda: fetch_fielding_scope_quality_totals(
                self.session, AnalyticsScope(match_id=m1_id, super_over_filter=SuperOverFilter.EXCLUDE)
            )
        )
        self.assertEqual(len(sql_excl), 1)
        self.assertEqual(t_excl, FieldingScopeQualityTotals(4, 0, 1, 0))

        # Super Over ONLY: so_attr = 1; so_missing = 1
        t_only, sql_only = self._capture_sql(
            lambda: fetch_fielding_scope_quality_totals(
                self.session, AnalyticsScope(match_id=m1_id, super_over_filter=SuperOverFilter.ONLY)
            )
        )
        self.assertEqual(len(sql_only), 1)
        self.assertEqual(t_only, FieldingScopeQualityTotals(0, 1, 0, 1))

        # INCLUDE: both partitions populated accurately in 1 SQL query
        t_inc, sql_inc = self._capture_sql(
            lambda: fetch_fielding_scope_quality_totals(
                self.session, AnalyticsScope(match_id=m1_id, super_over_filter=SuperOverFilter.INCLUDE)
            )
        )
        self.assertEqual(len(sql_inc), 1)
        self.assertEqual(t_inc, FieldingScopeQualityTotals(4, 1, 1, 1))

        # Player-scoped filter keeps player-attributed total while preserving full-scope missing catch evidence
        t_p1, sql_p1 = self._capture_sql(
            lambda: fetch_fielding_scope_quality_totals(
                self.session, AnalyticsScope(match_id=m1_id, player_id=fld1_id, super_over_filter=SuperOverFilter.INCLUDE)
            )
        )
        self.assertEqual(len(sql_p1), 1)
        self.assertEqual(t_p1, FieldingScopeQualityTotals(2, 0, 1, 1))

        # Empty scope -> single query, all zeros
        t_empty, sql_empty = self._capture_sql(
            lambda: fetch_fielding_scope_quality_totals(
                self.session, AnalyticsScope(match_id=m_empty_id, super_over_filter=SuperOverFilter.INCLUDE)
            )
        )
        self.assertEqual(len(sql_empty), 1)
        self.assertEqual(t_empty, FieldingScopeQualityTotals(0, 0, 0, 0))


if __name__ == "__main__":
    unittest.main()
