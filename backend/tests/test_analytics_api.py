from __future__ import annotations

from datetime import date
from pathlib import Path
import unittest
from unittest.mock import MagicMock

from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.analytics.domain import MetricAccuracy, SourceCompleteness
from app.analytics.queries import AnalyticsScope
from app.analytics.services.match_service import MatchAnalyticsService
from app.api.dependencies import get_analytics_service, get_db
from app.core.settings import Environment, Settings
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
from app.main import create_app
from app.schemas.analytics.v1 import (
    BattingAnalyticsReportResponse,
    BowlingAnalyticsReportResponse,
    DEFAULT_PAGE_LIMIT,
    FieldingAnalyticsReportResponse,
    MAX_PAGE_LIMIT,
)
from tests.test_api import _ASGITestClient


def _make_dev_settings() -> Settings:
    return Settings(
        _env_file=None,
        environment=Environment.DEVELOPMENT,
        log_json=True,
        log_level="WARNING",
    )


def _create_sqlite_session_factory() -> tuple[object, sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _connection_record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine, sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


class PlayerAnalyticsApiTests(unittest.TestCase):
    engine: object
    session_factory: sessionmaker[Session]
    match_1216517_id: int
    kl_rahul_id: int
    idle_player_id: int
    dup_player_1_id: int
    dup_player_2_id: int
    unmapped_match_id: int
    unmapped_bowler_id: int
    missing_catch_match_id: int

    @classmethod
    def setUpClass(cls) -> None:
        cls.engine, cls.session_factory = _create_sqlite_session_factory()
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        assert fixture.is_file(), f"Missing fixture: {fixture}"

        with cls.session_factory() as session:
            match_1216517 = MatchLoader(ETLContext(session)).load(fixture)
            session.flush()
            cls.match_1216517_id = match_1216517.id

            kl = (
                session.query(Player)
                .filter(Player.full_name == "KL Rahul")
                .first()
            )
            assert kl is not None
            cls.kl_rahul_id = kl.id

            # Existing player with zero recorded deliveries in any match
            idle_player = Player(full_name="Unused Squad Player", source_id="idle-001")
            # Duplicate full_name players with distinct source_ids and canonical IDs
            dup1 = Player(full_name="Harmeet Singh", source_id="dup-harmeet-1")
            dup2 = Player(full_name="Harmeet Singh", source_id="dup-harmeet-2")
            session.add_all([idle_player, dup1, dup2])
            session.flush()
            cls.idle_player_id = idle_player.id
            cls.dup_player_1_id = dup1.id
            cls.dup_player_2_id = dup2.id

            # Match in canonical IPL league (id=1) featuring duplicate names & missing caught fielder
            ipl_season = (
                session.query(Season)
                .filter(Season.league_id == match_1216517.season.league_id, Season.year == 2020)
                .first()
            )
            assert ipl_season is not None
            venue = session.query(Venue).first()
            assert venue is not None
            t1 = Team(full_name="Edge XI")
            t2 = Team(full_name="Test XI")
            fielder_a = Player(full_name="Fielder One", source_id="fld-001")
            fielder_b = Player(full_name="Fielder Two", source_id="fld-002")
            session.add_all([t1, t2, fielder_a, fielder_b])
            session.flush()

            mc_match = Match(
                source_id="edge-fld-match",
                season_id=ipl_season.id,
                venue_id=venue.id,
                team1_id=t1.id,
                team2_id=t2.id,
                match_date=date(2020, 10, 19),
                match_number=99,
                toss_winner_id=t1.id,
                toss_decision=TossDecision.BAT,
                winner_id=t1.id,
                result_type=ResultType.RUNS,
                result_margin=10,
            )
            session.add(mc_match)
            session.flush()
            cls.missing_catch_match_id = mc_match.id

            mc_inn = Innings(
                match_id=mc_match.id,
                innings_number=1,
                is_super_over=False,
                batting_team_id=t1.id,
                bowling_team_id=t2.id,
                runs=5,
                wickets=3,
                balls=3,
            )
            session.add(mc_inn)
            session.flush()

            d1 = Delivery(
                innings_id=mc_inn.id,
                over_number=0,
                ball_number=1,
                ball_in_over=1,
                batter_id=dup1.id,
                non_striker_id=dup2.id,
                bowler_id=fielder_a.id,
                batter_runs=4,
                wide_runs=0,
                noball_runs=0,
                bye_runs=0,
                legbye_runs=0,
                penalty_runs=0,
                total_runs=4,
                is_legal_delivery=True,
            )
            d2 = Delivery(
                innings_id=mc_inn.id,
                over_number=0,
                ball_number=2,
                ball_in_over=2,
                batter_id=dup2.id,
                non_striker_id=dup1.id,
                bowler_id=fielder_a.id,
                batter_runs=1,
                wide_runs=0,
                noball_runs=0,
                bye_runs=0,
                legbye_runs=0,
                penalty_runs=0,
                total_runs=1,
                is_legal_delivery=True,
            )
            d3 = Delivery(
                innings_id=mc_inn.id,
                over_number=0,
                ball_number=3,
                ball_in_over=3,
                batter_id=dup1.id,
                non_striker_id=dup2.id,
                bowler_id=fielder_b.id,
                batter_runs=0,
                wide_runs=0,
                noball_runs=0,
                bye_runs=0,
                legbye_runs=0,
                penalty_runs=0,
                total_runs=0,
                is_legal_delivery=True,
            )
            session.add_all([d1, d2, d3])
            session.flush()

            w_caught_known = DeliveryWicket(
                delivery_id=d1.id,
                player_out_id=dup1.id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            )
            w_caught_missing_fielder = DeliveryWicket(
                delivery_id=d2.id,
                player_out_id=dup2.id,
                dismissal_kind=DismissalKind.CAUGHT,
                is_bowler_wicket=True,
            )
            w_caught_b = DeliveryWicket(
                delivery_id=d3.id,
                player_out_id=dup1.id,
                dismissal_kind=DismissalKind.CAUGHT_AND_BOWLED,
                is_bowler_wicket=True,
            )
            session.add_all([w_caught_known, w_caught_missing_fielder, w_caught_b])
            session.flush()
            session.add(
                DeliveryFielder(
                    delivery_wicket_id=w_caught_known.id,
                    fielder_id=fielder_a.id,
                )
            )

            # Unmapped competition match to verify fail-closed bowling nulls
            unm_league = League(name="Unverified Cup")
            unm_season = Season(league=unm_league, year=2025)
            unm_bowl = Player(full_name="Unmapped Bowler", source_id="unm-bowl-01")
            session.add_all([unm_league, unm_season, unm_bowl])
            session.flush()
            cls.unmapped_bowler_id = unm_bowl.id

            unm_match = Match(
                source_id="unmapped-stats-1",
                season_id=unm_season.id,
                venue_id=venue.id,
                team1_id=t1.id,
                team2_id=t2.id,
                match_date=date(2025, 4, 5),
                match_number=1,
                toss_winner_id=t1.id,
                toss_decision=TossDecision.BAT,
                winner_id=t1.id,
                result_type=ResultType.RUNS,
                result_margin=2,
            )
            session.add(unm_match)
            session.flush()
            cls.unmapped_match_id = unm_match.id

            unm_inn = Innings(
                match_id=unm_match.id,
                innings_number=1,
                is_super_over=False,
                batting_team_id=t1.id,
                bowling_team_id=t2.id,
                runs=0,
                wickets=0,
                balls=6,
            )
            session.add(unm_inn)
            session.flush()
            session.add_all(
                [
                    Delivery(
                        innings_id=unm_inn.id,
                        over_number=0,
                        ball_number=i,
                        ball_in_over=i,
                        batter_id=fielder_a.id,
                        non_striker_id=fielder_b.id,
                        bowler_id=unm_bowl.id,
                        batter_runs=0,
                        wide_runs=0,
                        noball_runs=0,
                        bye_runs=0,
                        legbye_runs=0,
                        penalty_runs=0,
                        total_runs=0,
                        is_legal_delivery=True,
                    )
                    for i in range(1, 7)
                ]
            )
            session.commit()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.dispose()  # type: ignore[attr-defined]

    def setUp(self) -> None:
        self.app = create_app(_make_dev_settings(), session_factory=self.session_factory)
        self.client = _ASGITestClient(self.app)

    def test_six_endpoints_and_collection_vs_player_equivalence(self) -> None:
        for role, schema_cls in (
            ("batting", BattingAnalyticsReportResponse),
            ("bowling", BowlingAnalyticsReportResponse),
            ("fielding", FieldingAnalyticsReportResponse),
        ):
            with self.subTest(role=role):
                col_resp = self.client.get(
                    f"/api/v1/analytics/{role}?match_source_id=double_super_over_match&player_id={self.kl_rahul_id}&super_over_filter=include",
                    headers={"X-Request-ID": f"col-{role}"},
                )
                player_resp = self.client.get(
                    f"/api/v1/players/{self.kl_rahul_id}/analytics/{role}?match_source_id=double_super_over_match&super_over_filter=include",
                    headers={"X-Request-ID": f"plr-{role}"},
                )
                self.assertEqual(col_resp.status_code, 200)
                self.assertEqual(player_resp.status_code, 200)
                self.assertEqual(col_resp.headers["X-Request-ID"], f"col-{role}")
                self.assertEqual(col_resp.headers.get("X-Content-Type-Options"), "nosniff")

                col_model = schema_cls.model_validate_json(col_resp.text)
                plr_model = schema_cls.model_validate_json(player_resp.text)
                self.assertEqual(col_model, plr_model)

        # Collection baseline without player_id across Match 1216517
        all_bat = self.client.get("/api/v1/analytics/batting?match_source_id=double_super_over_match")
        all_bowl = self.client.get("/api/v1/analytics/bowling?match_source_id=double_super_over_match")
        all_fld = self.client.get("/api/v1/analytics/fielding?match_source_id=double_super_over_match")
        for r, cls in (
            (all_bat, BattingAnalyticsReportResponse),
            (all_bowl, BowlingAnalyticsReportResponse),
            (all_fld, FieldingAnalyticsReportResponse),
        ):
            self.assertEqual(r.status_code, 200)
            m = cls.model_validate_json(r.text)
            self.assertEqual(m.page.limit, DEFAULT_PAGE_LIMIT)
            self.assertEqual(m.page.offset, 0)
            self.assertGreater(len(m.rows), 0)

    def test_player_identity_404_vs_existing_empty_and_duplicate_names(self) -> None:
        for role in ("batting", "bowling", "fielding"):
            with self.subTest(role=role):
                # Existing player with no stats -> 200 empty report
                ok_empty = self.client.get(
                    f"/api/v1/players/{self.idle_player_id}/analytics/{role}"
                )
                self.assertEqual(ok_empty.status_code, 200)
                payload = ok_empty.json()
                assert isinstance(payload, dict)
                self.assertEqual(payload["rows"], [])
                self.assertEqual(payload["page"]["total_count"], 0)
                self.assertEqual(
                    payload["overall_quality"]["source_completeness"],
                    SourceCompleteness.MISSING.value,
                )

                # Nonexistent player resource -> 404 RESOURCE_NOT_FOUND
                not_found = self.client.get(
                    f"/api/v1/players/999999/analytics/{role}",
                    headers={"X-Request-ID": f"nf-{role}"},
                )
                self.assertEqual(not_found.status_code, 404)
                nf_body = not_found.json()
                assert isinstance(nf_body, dict)
                self.assertEqual(nf_body["code"], "RESOURCE_NOT_FOUND")
                self.assertEqual(nf_body["request_id"], f"nf-{role}")

                # Collection endpoint with unmatched player_id -> 200 empty report
                col_empty = self.client.get(
                    f"/api/v1/analytics/{role}?player_id=999999"
                )
                self.assertEqual(col_empty.status_code, 200)
                col_body = col_empty.json()
                assert isinstance(col_body, dict)
                self.assertEqual(col_body["rows"], [])
                self.assertEqual(col_body["page"]["total_count"], 0)

        # Duplicate full_name players stay separated by players.id
        dup_resp = self.client.get(
            "/api/v1/analytics/batting?match_source_id=edge-fld-match"
        )
        self.assertEqual(dup_resp.status_code, 200)
        dup_model = BattingAnalyticsReportResponse.model_validate_json(dup_resp.text)
        by_id = {row.player_id: row for row in dup_model.rows}
        self.assertIn(self.dup_player_1_id, by_id)
        self.assertIn(self.dup_player_2_id, by_id)
        self.assertEqual(by_id[self.dup_player_1_id].player_full_name, "Harmeet Singh")
        self.assertEqual(by_id[self.dup_player_2_id].player_full_name, "Harmeet Singh")
        self.assertEqual(by_id[self.dup_player_1_id].raw.runs, 4)
        self.assertEqual(by_id[self.dup_player_2_id].raw.runs, 1)

    def test_pagination_filters_and_super_over_separation(self) -> None:
        # Unpaginated baseline via max limit=500
        full_resp = self.client.get(
            f"/api/v1/analytics/batting?match_source_id=double_super_over_match&limit={MAX_PAGE_LIMIT}&super_over_filter=include"
        )
        self.assertEqual(full_resp.status_code, 200)
        full_model = BattingAnalyticsReportResponse.model_validate_json(full_resp.text)
        total = full_model.page.total_count
        self.assertGreater(total, 5)
        self.assertEqual(len(full_model.rows), total)

        # Multi-page consistency and deterministic ordering
        p1 = BattingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                "/api/v1/analytics/batting?match_source_id=double_super_over_match&limit=3&offset=0&super_over_filter=include"
            ).text
        )
        p2 = BattingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                "/api/v1/analytics/batting?match_source_id=double_super_over_match&limit=3&offset=3&super_over_filter=include"
            ).text
        )
        self.assertEqual(p1.page.total_count, total)
        self.assertEqual(p2.page.total_count, total)
        self.assertEqual((*p1.rows, *p2.rows), full_model.rows[:6])

        # Past-end page
        past_end = BattingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                "/api/v1/analytics/batting?match_source_id=double_super_over_match&limit=10&offset=5000&super_over_filter=include"
            ).text
        )
        self.assertEqual(past_end.rows, ())
        self.assertEqual(past_end.page.total_count, total)
        self.assertEqual(past_end.overall_quality.accuracy, MetricAccuracy.WITHHELD)

        # SuperOverFilter exclude / only / include on KL Rahul
        kl_reg = BattingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                f"/api/v1/players/{self.kl_rahul_id}/analytics/batting?match_source_id=double_super_over_match&super_over_filter=exclude"
            ).text
        )
        kl_so = BattingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                f"/api/v1/players/{self.kl_rahul_id}/analytics/batting?match_source_id=double_super_over_match&super_over_filter=only"
            ).text
        )
        kl_both = BattingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                f"/api/v1/players/{self.kl_rahul_id}/analytics/batting?match_source_id=double_super_over_match&super_over_filter=include"
            ).text
        )
        self.assertTrue(all(not r.is_super_over for r in kl_reg.rows))
        self.assertTrue(all(r.is_super_over for r in kl_so.rows))
        self.assertEqual(
            {r.is_super_over for r in kl_both.rows},
            {False, True},
        )

        # Over-window filter
        pp = BattingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                f"/api/v1/analytics/batting?match_id={self.match_1216517_id}&over_start=0&over_end=5"
            ).text
        )
        self.assertGreater(len(pp.rows), 0)

    def test_fielding_full_scope_quality_vs_batting_bowling_and_unmapped_nulls(
        self,
    ) -> None:
        # Fielding report overall_quality must stay full-scope and pagination-independent
        fld_p1 = FieldingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                "/api/v1/analytics/fielding?match_source_id=edge-fld-match&limit=1&offset=0"
            ).text
        )
        fld_p2 = FieldingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                "/api/v1/analytics/fielding?match_source_id=edge-fld-match&limit=1&offset=1"
            ).text
        )
        fld_past = FieldingAnalyticsReportResponse.model_validate_json(
            self.client.get(
                "/api/v1/analytics/fielding?match_source_id=edge-fld-match&limit=1&offset=500"
            ).text
        )
        self.assertEqual(fld_p1.page.total_count, 2)
        self.assertEqual(fld_p1.overall_quality.included_count, 2)
        self.assertEqual(fld_p1.overall_quality.excluded_count, 1)
        self.assertEqual(fld_p1.overall_quality, fld_p2.overall_quality)
        self.assertEqual(fld_past.rows, ())
        self.assertEqual(fld_past.overall_quality.included_count, 2)
        self.assertEqual(fld_past.overall_quality.excluded_count, 1)
        self.assertEqual(fld_past.overall_quality.accuracy, MetricAccuracy.WITHHELD)

        # Unmapped league bowling: fail-closed 200 with null summary/maidens
        unm_bowl = self.client.get(
            f"/api/v1/players/{self.unmapped_bowler_id}/analytics/bowling?match_id={self.unmapped_match_id}"
        )
        self.assertEqual(unm_bowl.status_code, 200)
        unm_json = unm_bowl.json()
        assert isinstance(unm_json, dict)
        self.assertEqual(len(unm_json["rows"]), 1)
        self.assertIsNone(unm_json["rows"][0]["summary"])
        self.assertIsNone(unm_json["rows"][0]["maidens"])
        self.assertEqual(
            unm_json["rows"][0]["quality"]["accuracy"], MetricAccuracy.WITHHELD.value
        )
        self.assertEqual(
            unm_json["rows"][0]["maidens_quality"]["accuracy"],
            MetricAccuracy.WITHHELD.value,
        )
        self.assertFalse(unm_json["provenance"]["covers_official_playing_conditions"])

    def test_validation_errors_on_collection_and_player_endpoints(self) -> None:
        invalid_urls = (
            "/api/v1/players/0/analytics/batting",
            "/api/v1/players/-3/analytics/bowling",
            "/api/v1/players/true/analytics/fielding",
            "/api/v1/players/2147483648/analytics/batting",
            f"/api/v1/players/{self.kl_rahul_id}/analytics/batting?player_id=1",
            "/api/v1/analytics/batting?limit=0",
            "/api/v1/analytics/batting?limit=501",
            "/api/v1/analytics/batting?limit=true",
            "/api/v1/analytics/bowling?offset=-1",
            "/api/v1/analytics/bowling?offset=false",
            "/api/v1/analytics/fielding?over_start=10&over_end=5",
            "/api/v1/analytics/batting?super_over_filter=bogus",
            "/api/v1/analytics/bowling?match_format=%20%20",
            "/api/v1/analytics/fielding?match_source_id=%20%20",
            "/api/v1/analytics/batting?unknown_filter=1",
            "/api/v1/analytics/bowling?completion_overrides=1",
            "/api/v1/analytics/batting?match_source_id=double_super_over_match&offset=2147483648",
            "/api/v1/analytics/batting?match_source_id=double_super_over_match&over_start=2147483648",
            "/api/v1/analytics/batting?league_id=2147483648",
            f"/api/v1/analytics/batting?match_source_id={'s' * 65}",
            "/api/v1/analytics/batting?match_source_id=bad%0Aid",
            f"/api/v1/analytics/bowling?match_format={'f' * 65}",
            f"/api/v1/players/{self.kl_rahul_id}/analytics/batting?match_source_id={'s' * 65}",
            f"/api/v1/players/{self.kl_rahul_id}/analytics/bowling?match_format={'f' * 65}",
        )
        for url in invalid_urls:
            with self.subTest(url=url):
                resp = self.client.get(url, headers={"X-Request-ID": "bad-analytics-422"})
                self.assertEqual(resp.status_code, 422, msg=f"{url} -> {resp.text}")
                body = resp.json()
                assert isinstance(body, dict)
                self.assertEqual(body["code"], "VALIDATION_ERROR")
                self.assertEqual(body["request_id"], "bad-analytics-422")
                self.assertEqual(resp.headers["X-Request-ID"], "bad-analytics-422")

        # Valid 32-bit boundary offset on populated dataset returns clean 200 empty page
        max_offset_resp = self.client.get(
            "/api/v1/analytics/batting?match_source_id=double_super_over_match&offset=2147483647"
        )
        self.assertEqual(max_offset_resp.status_code, 200)
        max_offset_model = BattingAnalyticsReportResponse.model_validate_json(
            max_offset_resp.text
        )
        self.assertEqual(max_offset_model.rows, ())
        self.assertEqual(max_offset_model.page.offset, 2_147_483_647)
        self.assertEqual(
            max_offset_model.overall_quality.accuracy, MetricAccuracy.WITHHELD
        )

    def test_query_parity_session_lifecycle_and_db_unavailable_503(self) -> None:
        executed_sql: list[str] = []

        def _capture_sql(
            _conn, _cursor, statement, _parameters, _context, _executemany
        ) -> None:
            executed_sql.append(statement)

        tracked_sessions: list[Session] = []
        committed_count = 0
        rolled_back_count = 0
        closed_count = 0

        def _tracked_factory() -> Session:
            nonlocal committed_count, rolled_back_count, closed_count
            sess = self.session_factory()
            tracked_sessions.append(sess)
            orig_commit = sess.commit
            orig_rollback = sess.rollback
            orig_close = sess.close

            def _commit() -> None:
                nonlocal committed_count
                committed_count += 1
                orig_commit()

            def _rollback() -> None:
                nonlocal rolled_back_count
                rolled_back_count += 1
                orig_rollback()

            def _close() -> None:
                nonlocal closed_count
                closed_count += 1
                orig_close()

            sess.commit = _commit  # type: ignore[method-assign]
            sess.rollback = _rollback  # type: ignore[method-assign]
            sess.close = _close  # type: ignore[method-assign]
            return sess

        tracked_app = create_app(_make_dev_settings(), session_factory=_tracked_factory)  # type: ignore[arg-type]
        client = _ASGITestClient(tracked_app)
        scope = AnalyticsScope(match_source_id="double_super_over_match")

        # Direct service baseline counts
        with self.session_factory() as base_session:
            svc = MatchAnalyticsService()
            event.listen(self.engine, "before_cursor_execute", _capture_sql)
            try:
                svc.get_batting_stats(base_session, scope, limit=50, offset=0)
                svc_bat_sql = len(executed_sql)
                executed_sql.clear()

                svc.get_bowling_stats(base_session, scope, limit=50, offset=0)
                svc_bowl_sql = len(executed_sql)
                executed_sql.clear()

                svc.get_fielding_stats(base_session, scope, limit=50, offset=0)
                svc_fld_sql = len(executed_sql)
                executed_sql.clear()
            finally:
                event.remove(self.engine, "before_cursor_execute", _capture_sql)

        event.listen(self.engine, "before_cursor_execute", _capture_sql)
        try:
            r_bat = client.get("/api/v1/analytics/batting?match_source_id=double_super_over_match")
            route_bat_sql = len(executed_sql)
            executed_sql.clear()

            r_bowl = client.get("/api/v1/analytics/bowling?match_source_id=double_super_over_match")
            route_bowl_sql = len(executed_sql)
            executed_sql.clear()

            r_fld = client.get("/api/v1/analytics/fielding?match_source_id=double_super_over_match")
            route_fld_sql = len(executed_sql)
            executed_sql.clear()

            r_nf = client.get("/api/v1/players/999999/analytics/batting")
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_sql)

        self.assertEqual(r_bat.status_code, 200)
        self.assertEqual(r_bowl.status_code, 200)
        self.assertEqual(r_fld.status_code, 200)
        self.assertEqual(r_nf.status_code, 404)

        self.assertEqual(route_bat_sql, svc_bat_sql)
        self.assertEqual(route_bowl_sql, svc_bowl_sql)
        self.assertEqual(route_fld_sql, svc_fld_sql)
        self.assertEqual(len(tracked_sessions), 4)
        self.assertEqual(committed_count, 0)
        self.assertEqual(rolled_back_count, 4)
        self.assertEqual(closed_count, 4)

        # DB failure -> safe 503 with dependency overrides
        broken_session = MagicMock()
        broken_session.bind = None
        broken_service = MagicMock(spec=MatchAnalyticsService)
        broken_service.get_batting_stats.side_effect = OperationalError(
            "SELECT * FROM deliveries",
            {},
            Exception("postgresql://user:secret_pw@db:5432/prod"),
        )
        self.app.dependency_overrides[get_db] = lambda: broken_session
        self.app.dependency_overrides[get_analytics_service] = lambda: broken_service
        try:
            err = self.client.get(
                "/api/v1/analytics/batting",
                headers={"X-Request-ID": "db-down-503"},
            )
            self.assertEqual(err.status_code, 503)
            err_body = err.json()
            assert isinstance(err_body, dict)
            self.assertEqual(err_body["code"], "DATABASE_UNAVAILABLE")
            self.assertEqual(err_body["request_id"], "db-down-503")
            self.assertNotIn("secret_pw", err.text)
            self.assertNotIn("SELECT *", err.text)
        finally:
            self.app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
