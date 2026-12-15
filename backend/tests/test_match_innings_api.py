from __future__ import annotations

from datetime import date
from pathlib import Path
import unittest
from unittest.mock import MagicMock

from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.analytics.domain import MetricAccuracy
from app.analytics.services.match_service import MatchAnalyticsService
from app.api.dependencies import get_analytics_service, get_db
from app.core.settings import Environment, Settings
from app.database.base import Base
from app.database.enums import DismissalKind, ResultType, TossDecision
from app.database.models.delivery import Delivery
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
    InningsAnalyticsResponse,
    MatchAnalyticsResponse,
    MatchPartnershipsResponse,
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


class MatchAndInningsApiTests(unittest.TestCase):
    engine: object
    session_factory: sessionmaker[Session]
    match_1216517_id: int
    reg_innings_1_id: int
    super_over_innings_3_id: int
    unmapped_match_id: int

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
            match = MatchLoader(ETLContext(session)).load(fixture)
            session.flush()
            cls.match_1216517_id = match.id
            cls.reg_innings_1_id = (
                session.query(Innings.id)
                .filter(Innings.match_id == match.id, Innings.innings_number == 1)
                .scalar()
            )
            cls.super_over_innings_3_id = (
                session.query(Innings.id)
                .filter(Innings.match_id == match.id, Innings.innings_number == 3)
                .scalar()
            )

            # Seed an unmapped competition match to verify fail-closed 200 response.
            league = League(name="Unverified Invitational League")
            season = Season(league=league, year=2025)
            venue = Venue(name="Custom Oval")
            team1 = Team(full_name="Comets")
            team2 = Team(full_name="Meteors")
            batter = Player(full_name="A. Striker", source_id="unm-bat-1")
            non_striker = Player(full_name="B. Partner", source_id="unm-bat-2")
            bowler = Player(full_name="C. Bowler", source_id="unm-bowl-1")
            session.add_all(
                [league, season, venue, team1, team2, batter, non_striker, bowler]
            )
            session.flush()

            unmapped_match = Match(
                source_id="unmapped-ext-1",
                season_id=season.id,
                venue_id=venue.id,
                team1_id=team1.id,
                team2_id=team2.id,
                match_date=date(2025, 5, 1),
                match_number=1,
                toss_winner_id=team1.id,
                toss_decision=TossDecision.BAT,
                winner_id=team1.id,
                result_type=ResultType.RUNS,
                result_margin=5,
            )
            session.add(unmapped_match)
            session.flush()
            cls.unmapped_match_id = unmapped_match.id

            innings = Innings(
                match_id=unmapped_match.id,
                innings_number=1,
                is_super_over=False,
                batting_team_id=team1.id,
                bowling_team_id=team2.id,
                runs=0,
                wickets=1,
                balls=6,
            )
            session.add(innings)
            session.flush()

            deliveries = [
                Delivery(
                    innings_id=innings.id,
                    over_number=0,
                    ball_number=i,
                    ball_in_over=i,
                    batter_id=batter.id,
                    non_striker_id=non_striker.id,
                    bowler_id=bowler.id,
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
            session.add_all(deliveries)
            session.flush()
            session.add(
                DeliveryWicket(
                    delivery_id=deliveries[-1].id,
                    player_out_id=batter.id,
                    dismissal_kind=DismissalKind.BOWLED,
                    is_bowler_wicket=True,
                )
            )
            session.commit()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.dispose()  # type: ignore[attr-defined]

    def setUp(self) -> None:
        self.app = create_app(_make_dev_settings(), session_factory=self.session_factory)
        self.client = _ASGITestClient(self.app)

    def test_1216517_match_analytics_equivalence_and_super_over_filters(self) -> None:
        by_id = self.client.get(
            f"/api/v1/matches/{self.match_1216517_id}/analytics",
            headers={"X-Request-ID": "match-by-id"},
        )
        by_source = self.client.get(
            "/api/v1/matches/by-source/%20double_super_over_match%20/analytics",
            headers={"X-Request-ID": "match-by-src"},
        )

        self.assertEqual(by_id.status_code, 200)
        self.assertEqual(by_source.status_code, 200)
        self.assertEqual(by_id.headers["X-Request-ID"], "match-by-id")
        self.assertEqual(by_id.headers.get("X-Content-Type-Options"), "nosniff")

        id_model = MatchAnalyticsResponse.model_validate_json(by_id.text)
        src_model = MatchAnalyticsResponse.model_validate_json(by_source.text)
        self.assertEqual(id_model, src_model)
        self.assertEqual(id_model.match.source_id, "double_super_over_match")
        self.assertEqual(len(id_model.regulation_innings), 2)
        self.assertEqual(len(id_model.super_over_innings), 4)
        self.assertEqual(
            len(id_model.regulation_innings) + len(id_model.super_over_innings),
            6,
        )

        # Super Over filter: exclude vs only vs without partnerships
        so_excluded = self.client.get(
            f"/api/v1/matches/{self.match_1216517_id}/analytics?super_over_filter=exclude&include_partnerships=false"
        )
        self.assertEqual(so_excluded.status_code, 200)
        ex_model = MatchAnalyticsResponse.model_validate_json(so_excluded.text)
        self.assertEqual(len(ex_model.regulation_innings), 2)
        self.assertEqual(len(ex_model.super_over_innings), 0)
        self.assertIsNone(ex_model.regulation_innings[0].partnerships)

        so_only = self.client.get(
            f"/api/v1/matches/{self.match_1216517_id}/analytics?super_over_filter=only"
        )
        self.assertEqual(so_only.status_code, 200)
        only_model = MatchAnalyticsResponse.model_validate_json(so_only.text)
        self.assertEqual(len(only_model.regulation_innings), 0)
        self.assertEqual(len(only_model.super_over_innings), 4)

    def test_1216517_partnerships_equivalence_and_nested_structures(self) -> None:
        by_id = self.client.get(
            f"/api/v1/matches/{self.match_1216517_id}/partnerships"
        )
        by_source = self.client.get(
            "/api/v1/matches/by-source/double_super_over_match/partnerships"
        )
        self.assertEqual(by_id.status_code, 200)
        self.assertEqual(by_source.status_code, 200)

        id_model = MatchPartnershipsResponse.model_validate_json(by_id.text)
        src_model = MatchPartnershipsResponse.model_validate_json(by_source.text)
        self.assertEqual(id_model, src_model)
        self.assertEqual(len(id_model.regulation_innings), 2)
        self.assertEqual(len(id_model.super_over_innings), 4)
        self.assertIsNotNone(id_model.regulation_innings[0].partnerships)
        assert id_model.regulation_innings[0].partnerships is not None
        self.assertGreater(
            len(id_model.regulation_innings[0].partnerships.partnerships), 0
        )
        self.assertGreater(
            len(id_model.regulation_innings[0].partnerships.stints), 0
        )

        so_only = self.client.get(
            "/api/v1/matches/by-source/double_super_over_match/partnerships?super_over_filter=only"
        )
        self.assertEqual(so_only.status_code, 200)
        only_model = MatchPartnershipsResponse.model_validate_json(so_only.text)
        self.assertEqual(len(only_model.regulation_innings), 0)
        self.assertEqual(len(only_model.super_over_innings), 4)

    def test_1216517_single_innings_analytics_and_options(self) -> None:
        reg_resp = self.client.get(
            f"/api/v1/innings/{self.reg_innings_1_id}/analytics"
        )
        so_resp = self.client.get(
            f"/api/v1/innings/{self.super_over_innings_3_id}/analytics"
        )
        self.assertEqual(reg_resp.status_code, 200)
        self.assertEqual(so_resp.status_code, 200)

        reg_model = InningsAnalyticsResponse.model_validate_json(reg_resp.text)
        so_model = InningsAnalyticsResponse.model_validate_json(so_resp.text)
        self.assertFalse(reg_model.scope.is_super_over)
        self.assertTrue(so_model.scope.is_super_over)
        self.assertIsNotNone(reg_model.partnerships)

        no_part_resp = self.client.get(
            f"/api/v1/innings/{self.reg_innings_1_id}/analytics?include_partnerships=false&completion_state=incomplete"
        )
        self.assertEqual(no_part_resp.status_code, 200)
        no_part_payload = no_part_resp.json()
        assert isinstance(no_part_payload, dict)
        self.assertIsNone(no_part_payload["partnerships"])
        self.assertIsNone(no_part_payload["partnership_runs_quality"])
        self.assertIsNone(no_part_payload["partnership_structure_quality"])

    def test_unknown_competition_remains_200_withheld_with_nulls(self) -> None:
        resp = self.client.get(f"/api/v1/matches/{self.unmapped_match_id}/analytics")
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        assert isinstance(payload, dict)
        self.assertEqual(
            payload["match_quality"]["accuracy"], MetricAccuracy.ESTIMATED.value
        )
        self.assertFalse(payload["provenance"]["covers_official_playing_conditions"])
        self.assertGreater(len(payload["warnings"]), 0)
        self.assertEqual(len(payload["bowling_summaries"]), 1)
        self.assertEqual(
            payload["bowling_summaries"][0]["quality"]["accuracy"],
            MetricAccuracy.WITHHELD.value,
        )
        self.assertEqual(
            payload["bowling_summaries"][0]["maidens_quality"]["accuracy"],
            MetricAccuracy.WITHHELD.value,
        )
        self.assertIsNone(payload["bowling_summaries"][0]["summary"])
        self.assertIsNone(payload["bowling_summaries"][0]["maidens"])

    def test_not_found_and_validation_errors(self) -> None:
        for path in (
            "/api/v1/matches/999999/analytics",
            "/api/v1/matches/by-source/unknown-source-999/analytics",
            "/api/v1/matches/999999/partnerships",
            "/api/v1/matches/by-source/unknown-source-999/partnerships",
            "/api/v1/innings/999999/analytics",
        ):
            with self.subTest(path=path):
                resp = self.client.get(path, headers={"X-Request-ID": "nf-check-1"})
                self.assertEqual(resp.status_code, 404)
                body = resp.json()
                assert isinstance(body, dict)
                self.assertEqual(body["code"], "RESOURCE_NOT_FOUND")
                self.assertEqual(body["status"], 404)
                self.assertEqual(body["request_id"], "nf-check-1")
                self.assertEqual(resp.headers["X-Request-ID"], "nf-check-1")
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")

        invalid_paths = (
            "/api/v1/matches/0/analytics",
            "/api/v1/matches/-1/analytics",
            "/api/v1/matches/true/analytics",
            "/api/v1/matches/2147483648/analytics",
            "/api/v1/matches/by-source/%20%20/analytics",
            f"/api/v1/matches/by-source/{'x' * 65}/analytics",
            "/api/v1/matches/by-source/bad%0Aid/partnerships",
            "/api/v1/innings/0/analytics",
            f"/api/v1/matches/{self.match_1216517_id}/analytics?unknown=1",
            f"/api/v1/matches/{self.match_1216517_id}/analytics?completion_overrides=1",
            f"/api/v1/matches/{self.match_1216517_id}/analytics?super_over_filter=bogus",
            f"/api/v1/matches/{self.match_1216517_id}/analytics?match_format=%20%20",
            f"/api/v1/matches/{self.match_1216517_id}/partnerships?include_partnerships=false",
            f"/api/v1/innings/{self.reg_innings_1_id}/analytics?completion_state=bogus",
        )
        for bad_path in invalid_paths:
            with self.subTest(bad_path=bad_path):
                resp = self.client.get(bad_path, headers={"X-Request-ID": "bad-422"})
                self.assertEqual(resp.status_code, 422, msg=f"{bad_path} -> {resp.text}")
                body = resp.json()
                assert isinstance(body, dict)
                self.assertEqual(body["code"], "VALIDATION_ERROR")
                self.assertEqual(body["status"], 422)
                self.assertEqual(body["request_id"], "bad-422")

    def test_zero_extra_queries_during_route_serialization_and_session_lifecycle(
        self,
    ) -> None:
        executed_sql: list[str] = []

        def _capture_sql(
            _conn, _cursor, statement, _parameters, _context, _executemany
        ) -> None:
            executed_sql.append(statement)

        tracked_sessions: list[Session] = []
        closed_count = 0
        rolled_back_count = 0
        committed_count = 0

        def _tracked_factory() -> Session:
            nonlocal closed_count, rolled_back_count, committed_count
            sess = self.session_factory()
            tracked_sessions.append(sess)
            orig_rollback = sess.rollback
            orig_close = sess.close
            orig_commit = sess.commit

            def _rollback() -> None:
                nonlocal rolled_back_count
                rolled_back_count += 1
                orig_rollback()

            def _close() -> None:
                nonlocal closed_count
                closed_count += 1
                orig_close()

            def _commit() -> None:
                nonlocal committed_count
                committed_count += 1
                orig_commit()

            sess.rollback = _rollback  # type: ignore[method-assign]
            sess.close = _close  # type: ignore[method-assign]
            sess.commit = _commit  # type: ignore[method-assign]
            return sess

        tracked_app = create_app(_make_dev_settings(), session_factory=_tracked_factory)  # type: ignore[arg-type]
        client = _ASGITestClient(tracked_app)

        # Direct service baseline SQL counts
        with self.session_factory() as baseline_session:
            svc = MatchAnalyticsService()
            event.listen(self.engine, "before_cursor_execute", _capture_sql)
            try:
                svc.get_match_analytics(baseline_session, match_id=self.match_1216517_id)
                svc_match_sql_count = len(executed_sql)
                executed_sql.clear()

                svc.get_match_partnerships(
                    baseline_session, match_id=self.match_1216517_id
                )
                svc_part_sql_count = len(executed_sql)
                executed_sql.clear()

                svc.get_innings_analytics(baseline_session, self.reg_innings_1_id)
                svc_inn_sql_count = len(executed_sql)
                executed_sql.clear()
            finally:
                event.remove(self.engine, "before_cursor_execute", _capture_sql)

        event.listen(self.engine, "before_cursor_execute", _capture_sql)
        try:
            r1 = client.get(f"/api/v1/matches/{self.match_1216517_id}/analytics")
            route_match_sql_count = len(executed_sql)
            executed_sql.clear()

            r2 = client.get(f"/api/v1/matches/{self.match_1216517_id}/partnerships")
            route_part_sql_count = len(executed_sql)
            executed_sql.clear()

            r3 = client.get(f"/api/v1/innings/{self.reg_innings_1_id}/analytics")
            route_inn_sql_count = len(executed_sql)
            executed_sql.clear()

            r4 = client.get("/api/v1/matches/999999/analytics")
        finally:
            event.remove(self.engine, "before_cursor_execute", _capture_sql)

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r4.status_code, 404)

        self.assertEqual(route_match_sql_count, svc_match_sql_count)
        self.assertEqual(route_part_sql_count, svc_part_sql_count)
        self.assertEqual(route_inn_sql_count, svc_inn_sql_count)
        self.assertLessEqual(route_match_sql_count, 10)

        self.assertEqual(len(tracked_sessions), 4)
        self.assertEqual(committed_count, 0)
        self.assertEqual(rolled_back_count, 4)
        self.assertEqual(closed_count, 4)

    def test_database_unavailable_and_dependency_overrides(self) -> None:
        broken_session = MagicMock()
        broken_session.bind = None
        broken_factory = MagicMock(return_value=broken_session)

        broken_service = MagicMock(spec=MatchAnalyticsService)
        broken_service.get_match_analytics.side_effect = OperationalError(
            "SELECT * FROM matches",
            {},
            Exception("postgresql://user:secret_pw@localhost:5432/prod"),
        )

        self.app.dependency_overrides[get_db] = lambda: broken_session
        self.app.dependency_overrides[get_analytics_service] = lambda: broken_service
        try:
            resp = self.client.get(
                f"/api/v1/matches/{self.match_1216517_id}/analytics",
                headers={"X-Request-ID": "db-err-503"},
            )
            self.assertEqual(resp.status_code, 503)
            body = resp.json()
            assert isinstance(body, dict)
            self.assertEqual(body["code"], "DATABASE_UNAVAILABLE")
            self.assertEqual(body["request_id"], "db-err-503")
            self.assertNotIn("secret_pw", resp.text)
            self.assertNotIn("SELECT *", resp.text)
        finally:
            self.app.dependency_overrides.clear()
            _ = broken_factory


if __name__ == "__main__":
    unittest.main()
