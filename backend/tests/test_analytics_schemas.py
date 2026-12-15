from __future__ import annotations

import ast
from datetime import date
import json
from pathlib import Path
import unittest

from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.analytics.domain import (
    CALCULATION_VERSION,
    MetricAccuracy,
    MetricQuality,
    PartnershipWarningCode,
    SourceCompleteness,
)
from app.analytics.domain.partnerships import InningsCompletionState
from app.analytics.queries import AnalyticsScope, SuperOverFilter
from app.analytics.services import MatchAnalyticsService, ServiceWarning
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
from app.schemas.analytics.v1 import (
    AnalyticsFormatQuery,
    AnalyticsScopeQuery,
    BattingAnalyticsReportResponse,
    BowlingAnalyticsReportResponse,
    DEFAULT_PAGE_LIMIT,
    ErrorDetail,
    ErrorResponse,
    FieldingAnalyticsReportResponse,
    InningsAnalyticsResponse,
    MAX_PAGE_LIMIT,
    MatchAnalyticsQuery,
    MatchAnalyticsResponse,
    MatchPartnershipsQuery,
    MatchPartnershipsResponse,
    MetricQualityResponse,
    PaginationQuery,
    PartnershipWarningResponse,
    ServiceWarningResponse,
    SingleInningsAnalyticsQuery,
)
import app.schemas.analytics.v1 as v1_schemas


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


class AnalyticsSchemaBoundaryTests(unittest.TestCase):
    def test_v1_schemas_have_no_fastapi_or_sqlalchemy_imports(self) -> None:
        schema_dir = Path(v1_schemas.__file__).resolve().parent
        py_files = sorted(schema_dir.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 4)

        forbidden_roots = {"fastapi", "sqlalchemy", "starlette"}
        for path in py_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top_pkg = alias.name.split(".")[0]
                        self.assertNotIn(top_pkg, forbidden_roots, msg=f"{path}: {alias.name}")
                        self.assertFalse(
                            alias.name.startswith("app.api"),
                            msg=f"{path}: forbidden import {alias.name}",
                        )
                        self.assertFalse(
                            alias.name.startswith("app.etl"),
                            msg=f"{path}: forbidden import {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top_pkg = node.module.split(".")[0]
                    self.assertNotIn(top_pkg, forbidden_roots, msg=f"{path}: {node.module}")
                    self.assertFalse(
                        node.module.startswith("app.api"),
                        msg=f"{path}: forbidden import {node.module}",
                    )
                    self.assertFalse(
                        node.module.startswith("app.etl"),
                        msg=f"{path}: forbidden import {node.module}",
                    )

    def test_all_exported_schemas_generate_json_schema(self) -> None:
        from pydantic import BaseModel

        for name in v1_schemas.__all__:
            obj = getattr(v1_schemas, name)
            if isinstance(obj, type) and issubclass(obj, BaseModel):
                schema = obj.model_json_schema()
                self.assertIn("properties", schema, msg=name)


class AnalyticsRequestSchemaTests(unittest.TestCase):
    def test_scope_query_defaults_and_to_analytics_scope(self) -> None:
        query = AnalyticsScopeQuery()
        self.assertEqual(query.super_over_filter, SuperOverFilter.EXCLUDE)
        scope = query.to_analytics_scope()
        self.assertEqual(scope, AnalyticsScope())

    def test_scope_query_valid_all_15_fields_and_trimming(self) -> None:
        query = AnalyticsScopeQuery.model_validate(
            {
                "league_id": "1",
                "season_id": 2,
                "season_year": 2020,
                "match_id": 3,
                "innings_id": 4,
                "match_source_id": "  1216517  ",
                "venue_id": 5,
                "match_team_id": 6,
                "batting_team_id": 7,
                "bowling_team_id": 8,
                "player_id": 9,
                "innings_number": 1,
                "super_over_filter": "include",
                "over_start": 0,
                "over_end": 5,
            }
        )
        scope = query.to_analytics_scope()
        self.assertEqual(scope.league_id, 1)
        self.assertEqual(scope.match_source_id, "1216517")
        self.assertEqual(scope.super_over_filter, SuperOverFilter.INCLUDE)
        self.assertEqual(scope.over_start, 0)
        self.assertEqual(scope.over_end, 5)

        same_over = AnalyticsScopeQuery(over_start=6, over_end=6)
        self.assertEqual(same_over.to_analytics_scope().over_end, 6)

    def test_scope_query_rejects_booleans_floats_invalid_bounds_and_extra_fields(
        self,
    ) -> None:
        positive_fields = (
            "league_id",
            "season_id",
            "season_year",
            "match_id",
            "innings_id",
            "venue_id",
            "match_team_id",
            "batting_team_id",
            "bowling_team_id",
            "player_id",
            "innings_number",
        )
        for field in positive_fields:
            for invalid in (True, False, "true", "false", 0, -1, 1.5):
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaises(ValidationError):
                        AnalyticsScopeQuery.model_validate({field: invalid})

        for over_field in ("over_start", "over_end"):
            for invalid in (True, False, "true", -1, 2.5):
                with self.subTest(field=over_field, invalid=invalid):
                    with self.assertRaises(ValidationError):
                        AnalyticsScopeQuery.model_validate({over_field: invalid})

        for blank in ("", "   "):
            with self.assertRaises(ValidationError):
                AnalyticsScopeQuery(match_source_id=blank)

        with self.assertRaises(ValidationError):
            AnalyticsScopeQuery(over_start=10, over_end=9)

        with self.assertRaises(ValidationError):
            AnalyticsScopeQuery.model_validate({"super_over_filter": "invalid"})

        with self.assertRaises(ValidationError):
            AnalyticsScopeQuery.model_validate({"unknown_filter": 1})

        frozen_query = AnalyticsScopeQuery(league_id=1)
        with self.assertRaises(ValidationError):
            frozen_query.league_id = 2  # type: ignore[misc]

    def test_scope_and_pagination_optional_none_int32_and_string_bounds(
        self,
    ) -> None:
        from app.schemas.analytics.v1.common import (
            MAX_INT32,
            MAX_MATCH_FORMAT_LENGTH,
            MAX_MATCH_SOURCE_ID_LENGTH,
        )

        # Regression: explicit Python None and JSON null must be accepted without
        # triggering Pydantic outer union constraint TypeError.
        none_kwargs = {
            "league_id": None,
            "season_id": None,
            "season_year": None,
            "match_id": None,
            "innings_id": None,
            "match_source_id": None,
            "venue_id": None,
            "match_team_id": None,
            "batting_team_id": None,
            "bowling_team_id": None,
            "player_id": None,
            "innings_number": None,
            "over_start": None,
            "over_end": None,
        }
        explicit_none = AnalyticsScopeQuery(**none_kwargs)  # type: ignore[arg-type]
        self.assertEqual(explicit_none, AnalyticsScopeQuery())

        json_null = AnalyticsScopeQuery.model_validate_json(json.dumps(none_kwargs))
        self.assertEqual(json_null, AnalyticsScopeQuery())

        # MAX_INT32 boundary accepted; MAX_INT32 + 1 rejected across int fields and offset.
        max_bound = AnalyticsScopeQuery(
            league_id=MAX_INT32,
            over_start=0,
            over_end=MAX_INT32,
            match_source_id="s" * MAX_MATCH_SOURCE_ID_LENGTH,
        )
        self.assertEqual(max_bound.league_id, MAX_INT32)
        self.assertEqual(max_bound.over_end, MAX_INT32)
        self.assertEqual(len(max_bound.match_source_id or ""), MAX_MATCH_SOURCE_ID_LENGTH)

        for field in (
            "league_id",
            "season_id",
            "season_year",
            "match_id",
            "innings_id",
            "venue_id",
            "match_team_id",
            "batting_team_id",
            "bowling_team_id",
            "player_id",
            "innings_number",
            "over_start",
            "over_end",
        ):
            with self.subTest(overflow_field=field):
                with self.assertRaises(ValidationError):
                    AnalyticsScopeQuery.model_validate({field: MAX_INT32 + 1})

        with self.assertRaises(ValidationError):
            AnalyticsScopeQuery(match_source_id="s" * (MAX_MATCH_SOURCE_ID_LENGTH + 1))
        with self.assertRaises(ValidationError):
            AnalyticsScopeQuery(match_source_id="bad\nsource")

        max_offset_page = PaginationQuery(limit=MAX_PAGE_LIMIT, offset=MAX_INT32)
        self.assertEqual(max_offset_page.offset, MAX_INT32)
        with self.assertRaises(ValidationError):
            PaginationQuery(offset=MAX_INT32 + 1)

        # match_format length bounds across format-bearing request schemas
        valid_fmt = "f" * MAX_MATCH_FORMAT_LENGTH
        too_long_fmt = "f" * (MAX_MATCH_FORMAT_LENGTH + 1)
        self.assertEqual(
            SingleInningsAnalyticsQuery(match_format=valid_fmt).match_format, valid_fmt
        )
        self.assertEqual(
            MatchAnalyticsQuery(match_format=valid_fmt).match_format, valid_fmt
        )
        self.assertEqual(
            MatchPartnershipsQuery(match_format=valid_fmt).match_format, valid_fmt
        )
        self.assertEqual(
            AnalyticsFormatQuery(match_format=valid_fmt).match_format, valid_fmt
        )
        for cls in (
            SingleInningsAnalyticsQuery,
            MatchAnalyticsQuery,
            MatchPartnershipsQuery,
            AnalyticsFormatQuery,
        ):
            with self.assertRaises(ValidationError):
                cls(match_format=too_long_fmt)

    def test_pagination_query_validation(self) -> None:
        default_page = PaginationQuery()
        self.assertEqual(default_page.limit, DEFAULT_PAGE_LIMIT)
        self.assertEqual(default_page.offset, 0)

        max_page = PaginationQuery.model_validate({"limit": str(MAX_PAGE_LIMIT), "offset": "10"})
        self.assertEqual(max_page.limit, MAX_PAGE_LIMIT)
        self.assertEqual(max_page.offset, 10)

        for bad_limit in (0, -5, MAX_PAGE_LIMIT + 1, True, False, "true", 10.5, None):
            with self.subTest(bad_limit=bad_limit):
                with self.assertRaises(ValidationError):
                    PaginationQuery.model_validate({"limit": bad_limit})

        for bad_offset in (-1, True, False, "false", 1.2, None):
            with self.subTest(bad_offset=bad_offset):
                with self.assertRaises(ValidationError):
                    PaginationQuery.model_validate({"offset": bad_offset})

        with self.assertRaises(ValidationError):
            PaginationQuery.model_validate({"cursor": "abc"})

    def test_endpoint_option_queries_reject_deferred_overrides_and_blank_format(
        self,
    ) -> None:
        innings_q = SingleInningsAnalyticsQuery.model_validate(
            {
                "match_format": " T20 ",
                "include_partnerships": False,
                "completion_state": "incomplete",
            }
        )
        self.assertEqual(innings_q.match_format, "T20")
        self.assertFalse(innings_q.include_partnerships)
        self.assertEqual(innings_q.completion_state, InningsCompletionState.INCOMPLETE)

        with self.assertRaises(ValidationError):
            SingleInningsAnalyticsQuery.model_validate({"match_format": "   "})
        with self.assertRaises(ValidationError):
            SingleInningsAnalyticsQuery.model_validate({"completion_state": "bad"})
        with self.assertRaises(ValidationError):
            SingleInningsAnalyticsQuery.model_validate({"ruleset_override": "x"})

        match_q = MatchAnalyticsQuery()
        self.assertEqual(match_q.super_over_filter, SuperOverFilter.INCLUDE)
        self.assertTrue(match_q.include_partnerships)
        with self.assertRaises(ValidationError):
            MatchAnalyticsQuery.model_validate({"completion_overrides": {1: "completed"}})

        partnerships_q = MatchPartnershipsQuery()
        self.assertEqual(partnerships_q.super_over_filter, SuperOverFilter.INCLUDE)
        with self.assertRaises(ValidationError):
            MatchPartnershipsQuery.model_validate({"completion_overrides": {1: "completed"}})

        fmt_q = AnalyticsFormatQuery(match_format="T20")
        self.assertEqual(fmt_q.match_format, "T20")
        with self.assertRaises(ValidationError):
            AnalyticsFormatQuery(match_format="  ")


class AnalyticsErrorContractTests(unittest.TestCase):
    def test_error_response_round_trip_and_validation(self) -> None:
        err = ErrorResponse(
            code="INVALID_ANALYTICS_SCOPE",
            message="Validation failed for query parameters.",
            status=422,
            request_id="req-001",
            details=(
                ErrorDetail(
                    field="over_end",
                    reason="over_end must be >= over_start.",
                    code="INVALID_RANGE",
                ),
            ),
        )
        payload = err.model_dump(mode="json")
        self.assertEqual(payload["status"], 422)
        self.assertEqual(payload["details"][0]["field"], "over_end")

        round_tripped = ErrorResponse.model_validate_json(err.model_dump_json())
        self.assertEqual(round_tripped, err)

        for bad_status in (True, 99, 600):
            with self.assertRaises(ValidationError):
                ErrorResponse(code="ERR", message="Bad", status=bad_status)

        with self.assertRaises(ValidationError):
            ErrorResponse.model_validate(
                {"code": "ERR", "message": "Bad", "status": 400, "extra": 1}
            )


class AnalyticsResponseSerializationTests(unittest.TestCase):
    engine: object
    session_factory: sessionmaker[Session]
    match_id: int
    first_innings_id: int

    @classmethod
    def setUpClass(cls) -> None:
        cls.engine, cls.session_factory = _create_sqlite_session_factory()
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        assert fixture.is_file(), f"Missing tracked fixture {fixture}"
        with cls.session_factory() as session:
            match = MatchLoader(ETLContext(session)).load(fixture)
            session.commit()
            cls.match_id = match.id
            first_innings = (
                session.query(Innings)
                .filter(Innings.match_id == match.id, Innings.innings_number == 1)
                .one()
            )
            cls.first_innings_id = first_innings.id

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.dispose()  # type: ignore[attr-defined]

    def setUp(self) -> None:
        self.service = MatchAnalyticsService()

    def test_1216517_match_partnerships_and_innings_json_round_trip(self) -> None:
        with self.session_factory() as session:
            match_res = self.service.get_match_analytics(
                session, match_source_id="double_super_over_match"
            )
            partnerships_res = self.service.get_match_partnerships(
                session, match_source_id="double_super_over_match"
            )
            innings_res = self.service.get_innings_analytics(
                session,
                self.first_innings_id,
                include_partnerships=True,
            )
            innings_no_part = self.service.get_innings_analytics(
                session,
                self.first_innings_id,
                include_partnerships=False,
            )

        self.assertIsNotNone(match_res)
        self.assertIsNotNone(partnerships_res)
        self.assertIsNotNone(innings_res)
        self.assertIsNotNone(innings_no_part)
        assert match_res is not None
        assert partnerships_res is not None
        assert innings_res is not None
        assert innings_no_part is not None

        match_schema = MatchAnalyticsResponse.model_validate(match_res)
        self.assertEqual(len(match_schema.regulation_innings), 2)
        self.assertEqual(len(match_schema.super_over_innings), 4)
        self.assertIsInstance(match_schema.regulation_innings, tuple)

        match_json_dict = match_schema.model_dump(mode="json")
        self.assertEqual(match_json_dict["match"]["match_date"], "2020-10-18")
        self.assertEqual(match_json_dict["match"]["result_type"], ResultType.TIE.value)
        self.assertEqual(
            match_json_dict["provenance"]["calculation_version"], CALCULATION_VERSION
        )

        match_rehydrated = MatchAnalyticsResponse.model_validate_json(
            json.dumps(match_json_dict)
        )
        self.assertEqual(match_rehydrated, match_schema)

        part_schema = MatchPartnershipsResponse.model_validate(partnerships_res)
        self.assertEqual(len(part_schema.regulation_innings), 2)
        self.assertEqual(len(part_schema.super_over_innings), 4)
        self.assertEqual(
            MatchPartnershipsResponse.model_validate_json(part_schema.model_dump_json()),
            part_schema,
        )

        inn_schema = InningsAnalyticsResponse.model_validate(innings_res)
        self.assertIsNotNone(inn_schema.partnerships)
        self.assertEqual(
            InningsAnalyticsResponse.model_validate_json(inn_schema.model_dump_json()),
            inn_schema,
        )

        no_part_schema = InningsAnalyticsResponse.model_validate(innings_no_part)
        no_part_json = no_part_schema.model_dump(mode="json")
        self.assertIsNone(no_part_json["partnerships"])
        self.assertIsNone(no_part_json["partnership_runs_quality"])
        self.assertIsNone(no_part_json["partnership_structure_quality"])

        with self.assertRaises(ValidationError):
            match_schema.warnings = ()  # type: ignore[misc]

    def test_1216517_paginated_reports_and_past_end_page(self) -> None:
        scope_query = AnalyticsScopeQuery(
            match_source_id="double_super_over_match",
            super_over_filter=SuperOverFilter.INCLUDE,
        )
        page_query = PaginationQuery(limit=5, offset=0)
        past_end_query = PaginationQuery(limit=5, offset=5000)

        with self.session_factory() as session:
            batting = self.service.get_batting_stats(
                session,
                scope_query.to_analytics_scope(),
                limit=page_query.limit,
                offset=page_query.offset,
            )
            bowling = self.service.get_bowling_stats(
                session,
                scope_query.to_analytics_scope(),
                limit=page_query.limit,
                offset=page_query.offset,
            )
            fielding = self.service.get_fielding_stats(
                session,
                scope_query.to_analytics_scope(),
                limit=page_query.limit,
                offset=page_query.offset,
            )
            fielding_past_end = self.service.get_fielding_stats(
                session,
                scope_query.to_analytics_scope(),
                limit=past_end_query.limit,
                offset=past_end_query.offset,
            )

        bat_schema = BattingAnalyticsReportResponse.model_validate(batting)
        bowl_schema = BowlingAnalyticsReportResponse.model_validate(bowling)
        fld_schema = FieldingAnalyticsReportResponse.model_validate(fielding)
        fld_empty_schema = FieldingAnalyticsReportResponse.model_validate(
            fielding_past_end
        )

        self.assertEqual(len(bat_schema.rows), 5)
        self.assertEqual(bat_schema.page.limit, 5)
        self.assertGreater(bat_schema.page.total_count, 5)
        self.assertEqual(
            BattingAnalyticsReportResponse.model_validate_json(bat_schema.model_dump_json()),
            bat_schema,
        )

        self.assertEqual(len(bowl_schema.rows), 5)
        self.assertIsNotNone(bowl_schema.rows[0].summary)
        self.assertIsNotNone(bowl_schema.rows[0].maidens)
        self.assertEqual(
            BowlingAnalyticsReportResponse.model_validate_json(bowl_schema.model_dump_json()),
            bowl_schema,
        )

        self.assertGreater(fld_schema.page.total_count, 0)
        self.assertEqual(fld_empty_schema.rows, ())
        self.assertEqual(fld_empty_schema.page.total_count, fld_schema.page.total_count)
        self.assertEqual(
            fld_empty_schema.overall_quality.included_count,
            fld_schema.overall_quality.included_count,
        )
        self.assertEqual(
            fld_empty_schema.overall_quality.excluded_count,
            fld_schema.overall_quality.excluded_count,
        )
        self.assertEqual(
            fld_empty_schema.overall_quality.scope_excluded_count,
            fld_schema.overall_quality.scope_excluded_count,
        )
        self.assertEqual(
            fld_empty_schema.overall_quality.accuracy,
            MetricAccuracy.WITHHELD,
        )

    def test_empty_scope_report_and_unmapped_league_fail_closed_json(self) -> None:
        empty_scope = AnalyticsScopeQuery(player_id=9999999).to_analytics_scope()
        with self.session_factory() as session:
            empty_bat = self.service.get_batting_stats(
                session, empty_scope, limit=50, offset=0
            )
            empty_bowl = self.service.get_bowling_stats(
                session, empty_scope, limit=50, offset=0
            )
            empty_fld = self.service.get_fielding_stats(
                session, empty_scope, limit=50, offset=0
            )

        for schema_cls, report in (
            (BattingAnalyticsReportResponse, empty_bat),
            (BowlingAnalyticsReportResponse, empty_bowl),
            (FieldingAnalyticsReportResponse, empty_fld),
        ):
            parsed = schema_cls.model_validate(report)
            self.assertEqual(parsed.rows, ())
            self.assertEqual(parsed.page.total_count, 0)
            self.assertEqual(
                parsed.overall_quality.source_completeness,
                SourceCompleteness.MISSING,
            )

        # Unmapped league must serialize summary=None and maidens=None as JSON null
        # rather than substituting 0.
        engine, local_session_factory = _create_sqlite_session_factory()
        try:
            with local_session_factory() as session:
                league = League(name="Unverified Invitational League")
                season = Season(league=league, year=2025)
                venue = Venue(name="Custom Ground")
                team1 = Team(full_name="Alpha")
                team2 = Team(full_name="Beta")
                batter = Player(full_name="Test Batter", source_id="bat01")
                non_striker = Player(full_name="Test Partner", source_id="ns01")
                bowler = Player(full_name="Test Bowler", source_id="bowl01")
                session.add_all(
                    [league, season, venue, team1, team2, batter, non_striker, bowler]
                )
                session.flush()

                match = Match(
                    source_id="unmapped-001",
                    season_id=season.id,
                    venue_id=venue.id,
                    team1_id=team1.id,
                    team2_id=team2.id,
                    match_date=date(2025, 4, 1),
                    match_number=1,
                    toss_winner_id=team1.id,
                    toss_decision=TossDecision.BAT,
                    winner_id=team1.id,
                    result_type=ResultType.RUNS,
                    result_margin=10,
                )
                session.add(match)
                session.flush()

                innings = Innings(
                    match_id=match.id,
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

                wicket = DeliveryWicket(
                    delivery_id=deliveries[-1].id,
                    player_out_id=batter.id,
                    dismissal_kind=DismissalKind.BOWLED,
                    is_bowler_wicket=True,
                )
                session.add(wicket)
                session.commit()

                bowl_report = self.service.get_bowling_stats(
                    session,
                    AnalyticsScope(match_source_id="unmapped-001"),
                    limit=50,
                    offset=0,
                )

            schema_report = BowlingAnalyticsReportResponse.model_validate(bowl_report)
            self.assertEqual(len(schema_report.rows), 1)
            row = schema_report.rows[0]
            self.assertIsNone(row.summary)
            self.assertIsNone(row.maidens)
            self.assertEqual(row.maidens_quality.accuracy, MetricAccuracy.WITHHELD)
            self.assertEqual(row.quality.accuracy, MetricAccuracy.WITHHELD)
            self.assertFalse(schema_report.provenance.covers_official_playing_conditions)

            payload = schema_report.model_dump(mode="json")
            self.assertIsNone(payload["rows"][0]["summary"])
            self.assertIsNone(payload["rows"][0]["maidens"])
            self.assertGreater(len(payload["warnings"]), 0)
            self.assertIsInstance(payload["warnings"][0]["context"], dict)
        finally:
            engine.dispose()

    def test_warning_contexts_and_quality_ruleset_union_serialization(self) -> None:
        svc_warning = ServiceWarning(
            code="UNVERIFIED_RULESET",
            message="Ruleset not verified",
            innings_id=10,
            match_id=20,
            context=(("league_name", "Custom"), ("year", 2025), ("official", False)),
        )
        svc_schema = ServiceWarningResponse.model_validate(svc_warning)
        self.assertEqual(
            svc_schema.context,
            {"league_name": "Custom", "year": 2025, "official": False},
        )
        self.assertEqual(
            svc_schema.model_dump(mode="json")["context"],
            {"league_name": "Custom", "year": 2025, "official": False},
        )

        part_schema = PartnershipWarningResponse.model_validate(
            {
                "code": PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH,
                "message": "Runs mismatch",
                "delivery_sequence": 12,
                "context": (("expected", 150), ("observed", 148)),
            }
        )
        self.assertEqual(
            part_schema.model_dump(mode="json")["context"],
            {"expected": 150, "observed": 148},
        )

        q_single = MetricQualityResponse.model_validate(
            MetricQuality(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=1.0,
                included_count=2,
                excluded_count=0,
                ruleset_version="ipl_t20_v1",
            )
        )
        self.assertEqual(q_single.ruleset_version, "ipl_t20_v1")

        q_multi = MetricQualityResponse.model_validate(
            MetricQuality(
                accuracy=MetricAccuracy.EXACT,
                source_completeness=SourceCompleteness.COMPLETE,
                sample_coverage=1.0,
                included_count=2,
                excluded_count=0,
                ruleset_version=("ipl_t20_v1", "ipl_t20_v2"),
            )
        )
        self.assertEqual(
            q_multi.model_dump(mode="json")["ruleset_version"],
            ["ipl_t20_v1", "ipl_t20_v2"],
        )

        q_none = MetricQualityResponse.model_validate(
            MetricQuality(
                accuracy=MetricAccuracy.WITHHELD,
                source_completeness=SourceCompleteness.PARTIAL,
                sample_coverage=0.5,
                included_count=1,
                excluded_count=1,
                exclusion_reasons=("missing_ruleset",),
                ruleset_version=None,
            )
        )
        self.assertIsNone(q_none.model_dump(mode="json")["ruleset_version"])


if __name__ == "__main__":
    unittest.main()
