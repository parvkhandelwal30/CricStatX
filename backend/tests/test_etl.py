from __future__ import annotations

import errno
import io
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import yaml
from sqlalchemy import create_engine, event, inspect as sa_inspect, select
from sqlalchemy.exc import (
    DataError,
    DisconnectionError,
    IntegrityError,
    OperationalError,
    ProgrammingError,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.database.enums import (
    DismissalKind,
    MatchResult,
    OutcomeMethod,
    ResultType,
    TossDecision,
)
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
from app.database.repositories.match_repository import MatchRepository
from app.database.repositories.player_repository import PlayerRepository
from app.etl.cli import bulk_import as bulk_import_cli
from app.etl.cli import import_match as import_match_cli
from app.etl.context import ETLContext
from app.etl.logging.logger import logger as etl_logger
from app.etl.dto.delivery import Delivery as DeliveryDTO
from app.etl.dto.event import Event
from app.etl.dto.extras import Extras
from app.etl.dto.info import Info
from app.etl.dto.innings import Innings as InningsDTO
from app.etl.dto.match import Match as MatchDTO
from app.etl.dto.meta import Meta
from app.etl.dto.outcome import Outcome
from app.etl.dto.over import Over
from app.etl.dto.player_reference import PlayerReference
from app.etl.dto.runs import Runs
from app.etl.dto.toss import Toss
from app.etl.loader.match_loader import MatchLoader
from app.etl.models.import_report import (
    ErrorCategory,
    FileImportStatus,
    ImportResult,
    ImportStatus,
    REPORT_SCHEMA_VERSION,
    SkipReason,
)
from app.etl.reports.error_classifier import classify_exception
from app.etl.reports.report_writer import (
    ManifestValidationError,
    validate_manifest_item_path,
    write_json_atomic,
)
from app.etl.reports.snapshot import compute_sha256
from app.etl.parser.innings_parser import InningsParser
from app.etl.parser.outcome_parser import OutcomeParser
from app.etl.services.bulk_import_service import BulkImportService
from app.etl.services.import_services import ImportService
from app.etl.transformers.innings_transformer import InningsTransformer
from app.etl.transformers.match_transformer import MatchTransformer
from app.etl.validators.errors import ETLValidationError
from app.etl.validators.match_validator import MatchValidator


def _build_match_dto(
    *,
    source_id: str = "test-match-1",
    season: str = "2024",
    dates: tuple[date, ...] = (date(2024, 4, 1),),
    outcome: Outcome | None = None,
    innings: list[InningsDTO] | tuple[InningsDTO, ...] = (),
) -> MatchDTO:
    info = Info(
        match_type="T20",
        gender="male",
        season=season,
        dates=dates,
        teams=("Mumbai Indians", "Chennai Super Kings"),
        event=Event(name="Indian Premier League", match_number=1),
        venue="Wankhede Stadium",
        city="Mumbai",
        toss=Toss(winner="Mumbai Indians", decision=TossDecision.BAT),
        outcome=outcome,
    )
    return MatchDTO(
        source_id=source_id,
        meta=Meta(data_version="1.2.0", created="2024-04-02", revision=1),
        info=info,
        innings=list(innings),
    )


def _sample_over(
    batter_id: str = "b1",
    bowler_id: str = "bw1",
    ns_id: str = "ns1",
) -> Over:
    delivery = DeliveryDTO(
        over_number=0,
        ball_number=1,
        batter=PlayerReference(name="Batter One", source_id=batter_id),
        bowler=PlayerReference(name="Bowler One", source_id=bowler_id),
        non_striker=PlayerReference(name="Non Striker", source_id=ns_id),
        runs=Runs(batter=4, extras=0, total=4),
        extras=Extras(),
        wicket=None,
    )
    return Over(over_number=0, deliveries=(delivery,))


class Milestone1Stage1Tests(unittest.TestCase):
    """Focused unit and in-memory persistence tests for Milestone 1 Stage 1."""

    def setUp(self) -> None:
        self.engine = create_engine("sqlite:///:memory:", future=True)

        @event.listens_for(self.engine, "connect")
        def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        self.session: Session = session_factory()

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    # ------------------------------------------------------------------
    # 1. Player identity
    # ------------------------------------------------------------------

    def test_player_allows_duplicate_full_name_with_distinct_source_ids(self) -> None:
        repo = PlayerRepository(self.session)

        p1 = repo.get_or_create(full_name="Harmeet Singh", source_id="2a72fd4f")
        p2 = repo.get_or_create(full_name="Harmeet Singh", source_id="0bf15e52")
        self.session.commit()

        self.assertNotEqual(p1.id, p2.id)
        self.assertEqual(p1.source_id, "2a72fd4f")
        self.assertEqual(p2.source_id, "0bf15e52")

        matches = repo.list_by_full_name("Harmeet Singh")
        self.assertEqual([p.source_id for p in matches], ["2a72fd4f", "0bf15e52"])

        self.assertTrue(repo.exists_by_full_name("Harmeet Singh"))
        self.assertFalse(repo.exists_by_full_name("Nonexistent Player"))
        self.assertEqual(repo.get_by_full_name("Harmeet Singh"), p1)

    def test_player_source_id_remains_unique(self) -> None:
        self.session.add(Player(full_name="Player A", source_id="same1234"))
        self.session.flush()

        self.session.add(Player(full_name="Player B", source_id="same1234"))
        with self.assertRaises(IntegrityError):
            self.session.flush()
        self.session.rollback()

    # ------------------------------------------------------------------
    # 2. Super Overs
    # ------------------------------------------------------------------

    def test_innings_parser_reads_super_over_flag_with_false_default(self) -> None:
        parser = InningsParser()
        base_payload = {
            "team": "Mumbai Indians",
            "overs": [
                {
                    "over": 0,
                    "deliveries": [
                        {
                            "batter": "R Sharma",
                            "bowler": "JJ Bumrah",
                            "non_striker": "Ishan Kishan",
                            "runs": {"batter": 1, "extras": 0, "total": 1},
                        }
                    ],
                }
            ],
        }
        reg = {
            "R Sharma": "aaaa1111",
            "JJ Bumrah": "bbbb2222",
            "Ishan Kishan": "cccc3333",
        }

        regular_dto = parser.parse(base_payload, registry=reg)
        self.assertFalse(regular_dto.is_super_over)

        so_payload = {**base_payload, "super_over": True}
        super_over_dto = parser.parse(so_payload, registry=reg)
        self.assertTrue(super_over_dto.is_super_over)

    def test_innings_transformer_persists_is_super_over_and_sequential_numbers(self) -> None:
        context = ETLContext(self.session)
        match_transformer = MatchTransformer(context)
        innings_transformer = InningsTransformer(context)

        match_dto = _build_match_dto(
            source_id="so-match",
            outcome=Outcome(result=MatchResult.TIE, eliminator="Mumbai Indians"),
        )
        match = match_transformer.transform(match_dto)

        innings_dtos = [
            InningsDTO(team="Mumbai Indians", overs=(_sample_over(),), is_super_over=False),
            InningsDTO(team="Chennai Super Kings", overs=(_sample_over(),), is_super_over=False),
            InningsDTO(team="Chennai Super Kings", overs=(_sample_over(),), is_super_over=True),
            InningsDTO(team="Mumbai Indians", overs=(_sample_over(),), is_super_over=True),
        ]

        match.innings = [
            innings_transformer.transform(inn_dto, match, idx)
            for idx, inn_dto in enumerate(innings_dtos, start=1)
        ]
        self.session.add(match)
        self.session.commit()

        persisted = self.session.get(Match, match.id)
        self.assertIsNotNone(persisted)
        assert persisted is not None
        ordered = sorted(persisted.innings, key=lambda i: i.innings_number)
        self.assertEqual(
            [(i.innings_number, i.is_super_over) for i in ordered],
            [(1, False), (2, False), (3, True), (4, True)],
        )

    # ------------------------------------------------------------------
    # 3. Outcome
    # ------------------------------------------------------------------

    def test_outcome_parser_parses_eliminator_dl_and_ordinary_results(self) -> None:
        parser = OutcomeParser()

        tie_so = parser.parse({"result": "tie", "eliminator": "Mumbai Indians"})
        self.assertEqual(tie_so.result, MatchResult.TIE)
        self.assertEqual(tie_so.eliminator, "Mumbai Indians")
        self.assertIsNone(tie_so.winner)
        self.assertIsNone(tie_so.method)

        dl_win = parser.parse(
            {"winner": "Chennai Super Kings", "by": {"runs": 12}, "method": "D/L"}
        )
        self.assertEqual(dl_win.winner, "Chennai Super Kings")
        self.assertEqual(dl_win.runs, 12)
        self.assertEqual(dl_win.method, OutcomeMethod.DL)
        self.assertIsNone(dl_win.eliminator)

        no_res = parser.parse({"result": "no result"})
        self.assertEqual(no_res.result, MatchResult.NO_RESULT)
        self.assertIsNone(no_res.winner)
        self.assertIsNone(no_res.eliminator)

    def test_match_transformer_persists_eliminator_dl_ordinary_and_no_result(self) -> None:
        context = ETLContext(self.session)
        transformer = MatchTransformer(context)

        tie_match = transformer.transform(
            _build_match_dto(
                source_id="m-tie",
                dates=(date(2020, 10, 18),),
                season="2020/21",
                outcome=Outcome(result=MatchResult.TIE, eliminator="Mumbai Indians"),
            )
        )
        self.session.add(tie_match)
        self.session.commit()

        dl_match = transformer.transform(
            _build_match_dto(
                source_id="m-dl",
                dates=(date(2019, 4, 5),),
                season="2019",
                outcome=Outcome(
                    winner="Chennai Super Kings",
                    runs=15,
                    method=OutcomeMethod.DL,
                ),
            )
        )
        self.session.add(dl_match)
        self.session.commit()

        wickets_match = transformer.transform(
            _build_match_dto(
                source_id="m-wkts",
                dates=(date(2022, 4, 10),),
                season="2022",
                outcome=Outcome(winner="Mumbai Indians", wickets=6),
            )
        )
        self.session.add(wickets_match)
        self.session.commit()

        nr_match = transformer.transform(
            _build_match_dto(
                source_id="m-nr",
                dates=(date(2023, 5, 3),),
                season="2023",
                outcome=Outcome(result=MatchResult.NO_RESULT),
            )
        )
        self.session.add(nr_match)
        self.session.commit()

        self.assertEqual(tie_match.result_type, ResultType.TIE)
        self.assertIsNone(tie_match.result_margin)
        self.assertIsNotNone(tie_match.winner)
        assert tie_match.winner is not None
        self.assertEqual(tie_match.winner.full_name, "Mumbai Indians")
        self.assertIsNone(tie_match.outcome_method)

        self.assertEqual(dl_match.result_type, ResultType.RUNS)
        self.assertEqual(dl_match.result_margin, 15)
        self.assertIsNotNone(dl_match.winner)
        assert dl_match.winner is not None
        self.assertEqual(dl_match.winner.full_name, "Chennai Super Kings")
        self.assertEqual(dl_match.outcome_method, OutcomeMethod.DL)

        self.assertEqual(wickets_match.result_type, ResultType.WICKETS)
        self.assertEqual(wickets_match.result_margin, 6)
        self.assertIsNone(wickets_match.outcome_method)

        self.assertEqual(nr_match.result_type, ResultType.NO_RESULT)
        self.assertIsNone(nr_match.winner)
        self.assertIsNone(nr_match.result_margin)
        self.assertIsNone(nr_match.outcome_method)

    # ------------------------------------------------------------------
    # 4. Season
    # ------------------------------------------------------------------

    def test_season_year_uses_primary_match_date(self) -> None:
        context = ETLContext(self.session)
        transformer = MatchTransformer(context)
        cases = [
            ("2007/08", date(2008, 4, 18), 2008),
            ("2009", date(2009, 4, 18), 2009),
            ("2009/10", date(2010, 3, 12), 2010),
            ("2020/21", date(2020, 9, 19), 2020),
            ("2021", date(2021, 4, 9), 2021),
        ]
        for season_str, match_date, expected_year in cases:
            with self.subTest(season=season_str, match_date=match_date):
                match = transformer.transform(
                    _build_match_dto(
                        source_id=f"season-{expected_year}",
                        season=season_str,
                        dates=(match_date,),
                    )
                )
                self.assertEqual(match.season.year, expected_year)

    def test_season_year_raises_explicitly_when_dates_missing(self) -> None:
        context = ETLContext(self.session)
        transformer = MatchTransformer(context)
        dto = _build_match_dto(source_id="missing-dates", season="2009/10", dates=())

        with self.assertRaisesRegex(ValueError, "Match dates are required"):
            transformer.transform(dto)

    # ------------------------------------------------------------------
    # 5. Dismissal classification
    # ------------------------------------------------------------------

    def test_dismissal_kind_is_bowler_wicket(self) -> None:
        cases = [
            (DismissalKind.BOWLED, True),
            (DismissalKind.CAUGHT, True),
            (DismissalKind.LBW, True),
            (DismissalKind.STUMPED, True),
            (DismissalKind.HIT_WICKET, True),
            (DismissalKind.CAUGHT_AND_BOWLED, True),
            (DismissalKind.RUN_OUT, False),
            (DismissalKind.RETIRED_HURT, False),
            (DismissalKind.RETIRED_OUT, False),
            (DismissalKind.HANDLED_THE_BALL, False),
            (DismissalKind.HIT_THE_BALL_TWICE, False),
            (DismissalKind.OBSTRUCTING_THE_FIELD, False),
            (DismissalKind.TIMED_OUT, False),
        ]
        for kind, expected in cases:
            with self.subTest(kind=kind):
                self.assertEqual(kind.is_bowler_wicket, expected)

    # ------------------------------------------------------------------
    # 6. Stage 5: Outcome validation & Super Over edge cases
    # ------------------------------------------------------------------

    def test_winner_precedence_and_empty_or_invalid_winner_fallback(self) -> None:
        context = ETLContext(self.session)
        validator = MatchValidator()
        transformer = MatchTransformer(context)

        both_dto = _build_match_dto(
            source_id="both-winner-eliminator",
            outcome=Outcome(
                winner="Chennai Super Kings",
                eliminator="Mumbai Indians",
                runs=5,
            ),
            innings=[
                InningsDTO(team="Mumbai Indians", overs=(_sample_over(),)),
            ],
        )
        validator.validate(both_dto)
        both_match = transformer.transform(both_dto)
        self.session.add(both_match)
        self.session.commit()
        self.assertIsNotNone(both_match.winner)
        assert both_match.winner is not None
        self.assertEqual(both_match.winner.full_name, "Chennai Super Kings")

        for idx, empty_val in enumerate(("", "   "), start=1):
            with self.subTest(empty_winner=repr(empty_val)):
                empty_dto = _build_match_dto(
                    source_id=f"empty-winner-{idx}",
                    outcome=Outcome(
                        result=MatchResult.TIE,
                        winner=empty_val,
                        eliminator="Mumbai Indians",
                    ),
                    innings=[
                        InningsDTO(team="Mumbai Indians", overs=(_sample_over(),)),
                    ],
                )
                validator.validate(empty_dto)
                empty_match = transformer.transform(empty_dto)
                self.session.add(empty_match)
                self.session.commit()
                self.assertEqual(empty_match.result_type, ResultType.TIE)
                self.assertIsNotNone(empty_match.winner)
                assert empty_match.winner is not None
                self.assertEqual(empty_match.winner.full_name, "Mumbai Indians")

        # Defense-in-depth: an invalid winner cannot override a valid eliminator
        # or create a bogus Team even if MatchTransformer is called directly.
        invalid_winner_dto = _build_match_dto(
            source_id="invalid-winner-valid-eliminator",
            outcome=Outcome(
                result=MatchResult.TIE,
                winner="Unknown Rogue Team",
                eliminator="Chennai Super Kings",
            ),
        )
        resolved_match = transformer.transform(invalid_winner_dto)
        self.session.add(resolved_match)
        self.session.commit()
        self.assertIsNotNone(resolved_match.winner)
        assert resolved_match.winner is not None
        self.assertEqual(resolved_match.winner.full_name, "Chennai Super Kings")
        rogue_team = self.session.scalar(
            select(Team).where(Team.full_name == "Unknown Rogue Team")
        )
        self.assertIsNone(rogue_team)

    def test_validator_rejects_unknown_outcome_winner_or_eliminator_without_creating_teams(
        self,
    ) -> None:
        validator = MatchValidator()

        bad_winner = _build_match_dto(
            source_id="bad-winner",
            outcome=Outcome(winner="Sunrisers Hyderabad", runs=10),
            innings=[InningsDTO(team="Mumbai Indians", overs=(_sample_over(),))],
        )
        with self.assertRaises(ETLValidationError) as winner_ctx:
            validator.validate(bad_winner)
        self.assertEqual(winner_ctx.exception.code, "INVALID_OUTCOME_WINNER")
        self.assertEqual(winner_ctx.exception.field, "info.outcome.winner")

        bad_eliminator = _build_match_dto(
            source_id="bad-eliminator",
            outcome=Outcome(result=MatchResult.TIE, eliminator="Rajasthan Royals"),
            innings=[InningsDTO(team="Mumbai Indians", overs=(_sample_over(),))],
        )
        with self.assertRaises(ETLValidationError) as elim_ctx:
            validator.validate(bad_eliminator)
        self.assertEqual(elim_ctx.exception.code, "INVALID_OUTCOME_ELIMINATOR")
        self.assertEqual(elim_ctx.exception.field, "info.outcome.eliminator")

        bad_margin = _build_match_dto(
            source_id="bad-margin",
            outcome=Outcome(winner="Mumbai Indians", runs=-1),
            innings=[InningsDTO(team="Mumbai Indians", overs=(_sample_over(),))],
        )
        with self.assertRaises(ETLValidationError) as margin_ctx:
            validator.validate(bad_margin)
        self.assertEqual(margin_ctx.exception.code, "INVALID_OUTCOME_MARGIN")

        with self.assertRaises(ValueError):
            OutcomeParser().parse({"winner": 123})

        self.assertEqual(self.session.query(Team).count(), 0)

    def test_dls_and_vjd_outcome_methods_map_and_persist(self) -> None:
        parser = OutcomeParser()
        context = ETLContext(self.session)
        transformer = MatchTransformer(context)

        for idx, (raw_method, expected_enum) in enumerate(
            (("DLS", OutcomeMethod.DLS), ("VJD", OutcomeMethod.VJD)),
            start=1,
        ):
            with self.subTest(method=raw_method):
                parsed_outcome = parser.parse(
                    {
                        "winner": "Mumbai Indians",
                        "by": {"runs": 8 + idx},
                        "method": raw_method,
                    }
                )
                self.assertEqual(parsed_outcome.method, expected_enum)

                dto = _build_match_dto(
                    source_id=f"method-{raw_method}",
                    dates=(date(2024, 4, idx + 10),),
                    outcome=parsed_outcome,
                )
                match = transformer.transform(dto)
                self.session.add(match)
                self.session.commit()

                persisted = self.session.get(Match, match.id)
                self.assertIsNotNone(persisted)
                assert persisted is not None
                self.assertEqual(persisted.outcome_method, expected_enum)

    def test_double_super_over_six_innings_fixture_end_to_end(self) -> None:
        fixture = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "double_super_over_match.json"
        )
        self.assertTrue(fixture.is_file(), f"Missing fixture: {fixture}")

        loader = MatchLoader(ETLContext(self.session))
        match = loader.load(fixture)
        self.session.commit()

        persisted = self.session.get(Match, match.id)
        self.assertIsNotNone(persisted)
        assert persisted is not None
        self.assertEqual(persisted.source_id, "double_super_over_match")
        self.assertEqual(persisted.season.year, 2020)
        self.assertEqual(persisted.result_type, ResultType.TIE)
        self.assertIsNone(persisted.result_margin)
        self.assertIsNotNone(persisted.winner)
        assert persisted.winner is not None
        self.assertEqual(persisted.winner.full_name, "Kings XI Punjab")

        ordered_innings = sorted(persisted.innings, key=lambda inn: inn.innings_number)
        self.assertEqual(len(ordered_innings), 6)
        self.assertEqual(
            [
                (inn.innings_number, inn.batting_team.full_name, inn.is_super_over)
                for inn in ordered_innings
            ],
            [
                (1, "Mumbai Indians", False),
                (2, "Kings XI Punjab", False),
                (3, "Kings XI Punjab", True),
                (4, "Mumbai Indians", True),
                (5, "Mumbai Indians", True),
                (6, "Kings XI Punjab", True),
            ],
        )


class _CountingSessionProxy:
    """Proxy wrapping a SQLAlchemy Session to count commit/rollback/close calls."""

    def __init__(self, wrapped: Session) -> None:
        self._wrapped = wrapped
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0

    def commit(self) -> None:
        self.commits += 1
        self._wrapped.commit()

    def rollback(self) -> None:
        self.rollbacks += 1
        self._wrapped.rollback()

    def close(self) -> None:
        self.closes += 1
        self._wrapped.close()

    def __getattr__(self, name: str):
        return getattr(self._wrapped, name)


class Stage6BBulkImportTests(unittest.TestCase):
    """Focused Stage 6B tests for import outcomes, transaction safety, and deduplication."""

    SAMPLE_FIXTURE = (
        Path(__file__).resolve().parent / "fixtures" / "sample_match.json"
    )

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.SessionFactory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        self.created_proxies: list[_CountingSessionProxy] = []

    def tearDown(self) -> None:
        self.engine.dispose()

    def _counting_session_factory(self) -> _CountingSessionProxy:
        proxy = _CountingSessionProxy(self.SessionFactory())
        self.created_proxies.append(proxy)
        return proxy

    def test_first_import_returns_imported_and_reimport_returns_skipped_without_commit(
        self,
    ) -> None:
        self.assertTrue(self.SAMPLE_FIXTURE.is_file())
        service = ImportService(session_factory=self._counting_session_factory)

        match_select_queries: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _record_match_selects(
            _conn, _cursor, statement, _parameters, _context, _executemany
        ) -> None:
            normalized = " ".join(statement.split())
            if normalized.startswith("SELECT") and "FROM matches" in normalized:
                match_select_queries.append(normalized)

        with tempfile.TemporaryDirectory() as tmp_dir:
            match_file = Path(tmp_dir) / "335982.json"
            shutil.copy2(self.SAMPLE_FIXTURE, match_file)

            first = service.import_match_with_result(match_file)
            self.assertEqual(first.status, ImportStatus.IMPORTED)
            self.assertEqual(first.match.source_id, "335982")
            self.assertEqual(len(match_select_queries), 1)
            self.assertEqual(self.created_proxies[0].commits, 1)
            self.assertEqual(self.created_proxies[0].rollbacks, 0)
            self.assertEqual(self.created_proxies[0].closes, 1)

            match_select_queries.clear()

            with (
                patch(
                    "app.etl.readers.json_match_reader.JsonMatchReader.read",
                    side_effect=AssertionError("Reader must not run for skipped match"),
                ),
                patch(
                    "app.etl.loader.match_loader.MatchParser.parse",
                    side_effect=AssertionError("Parser must not run for skipped match"),
                ),
                patch(
                    "app.etl.validators.match_validator.MatchValidator.validate",
                    side_effect=AssertionError("Validator must not run for skipped match"),
                ),
                patch(
                    "app.etl.loader.match_loader.MatchTransformer.transform",
                    side_effect=AssertionError("Transformer must not run for skipped match"),
                ),
                patch(
                    "app.etl.loader.match_loader.InningsTransformer.transform",
                    side_effect=AssertionError(
                        "InningsTransformer must not run for skipped match"
                    ),
                ),
            ):
                second = service.import_match_with_result(match_file)

            self.assertEqual(second.status, ImportStatus.SKIPPED)
            self.assertEqual(second.match.id, first.match.id)
            self.assertEqual(second.match.source_id, "335982")
            self.assertEqual(len(match_select_queries), 1)
            self.assertEqual(self.created_proxies[1].commits, 0)
            self.assertEqual(self.created_proxies[1].rollbacks, 0)
            self.assertEqual(self.created_proxies[1].closes, 1)

            # Preserved import_match() interface still returns Match and skips empty commit.
            third_match = service.import_match(match_file)
            self.assertEqual(third_match.id, first.match.id)
            self.assertEqual(self.created_proxies[2].commits, 0)

        with self.SessionFactory() as verify_session:
            self.assertEqual(verify_session.query(Match).count(), 1)

    def test_bulk_import_counts_and_failure_isolation(self) -> None:
        service = ImportService(session_factory=self._counting_session_factory)
        bulk = BulkImportService(import_service=service)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            # Name invalid file alphabetically first to verify failure does not stop later files.
            (tmp_path / "aaa_broken.json").write_text("{not valid json", encoding="utf-8")
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "bbb_match.json")
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "ccc_match.json")

            first_summary = bulk.import_directory(tmp_path)
            self.assertEqual(first_summary["discovered"], 3)
            self.assertEqual(first_summary["imported"], 2)
            self.assertEqual(first_summary["skipped"], 0)
            self.assertEqual(first_summary["failed"], 1)
            self.assertEqual(len(first_summary["failures"]), 1)
            self.assertEqual(first_summary["failures"][0]["file"], "aaa_broken.json")
            # Failed session rolled back; 2 successful sessions committed.
            self.assertEqual(self.created_proxies[0].rollbacks, 1)
            self.assertEqual(self.created_proxies[0].commits, 0)
            self.assertEqual(self.created_proxies[1].commits, 1)
            self.assertEqual(self.created_proxies[2].commits, 1)

            # Re-run directory: 2 existing skipped without commits, 1 still fails cleanly.
            second_summary = bulk.import_directory(tmp_path)
            self.assertEqual(second_summary["discovered"], 3)
            self.assertEqual(second_summary["imported"], 0)
            self.assertEqual(second_summary["skipped"], 2)
            self.assertEqual(second_summary["failed"], 1)
            self.assertEqual(self.created_proxies[4].commits, 0)
            self.assertEqual(self.created_proxies[5].commits, 0)

        with self.SessionFactory() as verify_session:
            source_ids = sorted(
                s for s in verify_session.scalars(select(Match.source_id))
            )
            self.assertEqual(source_ids, ["bbb_match", "ccc_match"])

    def test_bulk_import_preserves_legacy_import_service_compatibility(self) -> None:
        class _LegacySpyService:
            def __init__(self) -> None:
                self.calls: list[Path] = []

            def import_match(self, file_path: Path):
                self.calls.append(file_path)
                return object()

        spy = _LegacySpyService()
        bulk = BulkImportService(import_service=spy)
        with tempfile.TemporaryDirectory() as tmp_dir:
            shutil.copy2(self.SAMPLE_FIXTURE, Path(tmp_dir) / "one.json")
            summary = bulk.import_directory(Path(tmp_dir))

        self.assertEqual(len(spy.calls), 1)
        self.assertEqual(summary["imported"], 1)
        self.assertEqual(summary["skipped"], 0)
        self.assertEqual(summary["failed"], 0)

    def test_match_repository_deduplicates_only_by_source_id_and_leaves_no_orphans(
        self,
    ) -> None:
        with self.SessionFactory() as session:
            loader = MatchLoader(ETLContext(session))
            with tempfile.TemporaryDirectory() as tmp_dir:
                f1 = Path(tmp_dir) / "match_one.json"
                f2 = Path(tmp_dir) / "match_two.json"
                shutil.copy2(self.SAMPLE_FIXTURE, f1)
                shutil.copy2(self.SAMPLE_FIXTURE, f2)

                res1 = loader.load_with_result(f1)
                self.assertEqual(res1.status, ImportStatus.IMPORTED)
                session.commit()

                # Same date/teams/season/match_number but distinct source_id is NOT merged.
                res2 = loader.load_with_result(f2)
                self.assertEqual(res2.status, ImportStatus.IMPORTED)
                self.assertNotEqual(res2.match.source_id, res1.match.source_id)
                session.commit()

                # Re-loading match_one skips cleanly with zero pending/orphaned ORM objects.
                res1_again = loader.load_with_result(f1)
                self.assertEqual(res1_again.status, ImportStatus.SKIPPED)
                self.assertEqual(res1_again.match.id, res1.match.id)
                self.assertEqual(len(session.new), 0)
                self.assertEqual(len(session.dirty), 0)

                # Calling MatchRepository.get_or_create directly with duplicate source_id
                # returns existing match without adding duplicate ORM objects or mutating caller.
                repo = MatchRepository(session)
                duplicate_candidate = Match(
                    source_id="match_one",
                    season_id=res1.match.season_id,
                    venue_id=res1.match.venue_id,
                    team1_id=res1.match.team1_id,
                    team2_id=res1.match.team2_id,
                    match_date=res1.match.match_date,
                    match_number=res1.match.match_number,
                    toss_winner_id=res1.match.toss_winner_id,
                    toss_decision=res1.match.toss_decision,
                )
                returned = repo.get_or_create(duplicate_candidate)
                self.assertEqual(returned.id, res1.match.id)
                self.assertEqual(duplicate_candidate.team1_id, res1.match.team1_id)
                self.assertNotIn(duplicate_candidate, session)
                self.assertEqual(len(session.new), 0)

                # Same-session duplicate staged Match before flush is also deduplicated.
                pending_a = Match(
                    source_id="pending_dup",
                    season_id=res1.match.season_id,
                    venue_id=res1.match.venue_id,
                    team1_id=res1.match.team1_id,
                    team2_id=res1.match.team2_id,
                    match_date=res1.match.match_date,
                    match_number=99,
                    toss_winner_id=res1.match.toss_winner_id,
                    toss_decision=res1.match.toss_decision,
                )
                pending_b = Match(
                    source_id="pending_dup",
                    season_id=res1.match.season_id,
                    venue_id=res1.match.venue_id,
                    team1_id=res1.match.team1_id,
                    team2_id=res1.match.team2_id,
                    match_date=res1.match.match_date,
                    match_number=99,
                    toss_winner_id=res1.match.toss_winner_id,
                    toss_decision=res1.match.toss_decision,
                )
                first_staged = repo.get_or_create(pending_a)
                second_staged = repo.get_or_create(pending_b)
                self.assertIs(first_staged, second_staged)
                self.assertEqual(
                    [m for m in session.new if isinstance(m, Match)],
                    [pending_a],
                )
                session.commit()

            self.assertEqual(session.query(Match).count(), 3)

    def test_mid_transaction_failure_rolls_back_flushed_dimensions_and_continues_batch(
        self,
    ) -> None:
        service = ImportService(session_factory=self._counting_session_factory)
        bulk = BulkImportService(import_service=service)

        doc = json.loads(self.SAMPLE_FIXTURE.read_text(encoding="utf-8"))
        doc["info"]["event"]["name"] = "MidFail League"
        doc["info"]["teams"] = ["MidFail Team A", "MidFail Team B"]
        doc["info"]["toss"]["winner"] = "MidFail Team A"
        doc["info"]["outcome"]["winner"] = "MidFail Team A"
        doc["info"]["venue"] = "MidFail Stadium"
        doc["info"]["registry"]["people"]["SC Ganguly"] = "midfail01"
        doc["innings"][0]["team"] = "MidFail Team A"
        doc["innings"][1]["team"] = "MidFail Team B"

        original_get_or_create = MatchRepository.get_or_create

        def fail_on_midfail_match(repo_self, match: Match, **kwargs) -> Match:
            if match.source_id == "aaa_mid_fail":
                raise RuntimeError("Forced failure after dimension flushes")
            return original_get_or_create(repo_self, match, **kwargs)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            (tmp_path / "aaa_mid_fail.json").write_text(
                json.dumps(doc),
                encoding="utf-8",
            )
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "bbb_valid.json")

            with patch.object(
                MatchRepository,
                "get_or_create",
                autospec=True,
                side_effect=fail_on_midfail_match,
            ):
                summary = bulk.import_directory(tmp_path)

        self.assertEqual(summary["discovered"], 2)
        self.assertEqual(summary["imported"], 1)
        self.assertEqual(summary["skipped"], 0)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["failures"][0]["file"], "aaa_mid_fail.json")

        self.assertEqual(self.created_proxies[0].rollbacks, 1)
        self.assertEqual(self.created_proxies[0].commits, 0)
        self.assertEqual(self.created_proxies[0].closes, 1)
        self.assertEqual(self.created_proxies[1].commits, 1)
        self.assertEqual(self.created_proxies[1].closes, 1)

        with self.SessionFactory() as verify_session:
            self.assertIsNone(
                verify_session.scalar(
                    select(League).where(League.name == "MidFail League")
                )
            )
            self.assertIsNone(
                verify_session.scalar(
                    select(Team).where(Team.full_name == "MidFail Team A")
                )
            )
            self.assertIsNone(
                verify_session.scalar(
                    select(Player).where(Player.source_id == "midfail01")
                )
            )
            self.assertEqual(
                list(verify_session.scalars(select(Match.source_id))),
                ["bbb_valid"],
            )

    def test_mixed_bulk_batch_counts_imported_skipped_and_failed(self) -> None:
        service = ImportService(session_factory=self._counting_session_factory)
        bulk = BulkImportService(import_service=service)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            existing_file = tmp_path / "a_existing.json"
            shutil.copy2(self.SAMPLE_FIXTURE, existing_file)
            pre = service.import_match_with_result(existing_file)
            self.assertEqual(pre.status, ImportStatus.IMPORTED)

            (tmp_path / "b_malformed.json").write_text("{bad json", encoding="utf-8")
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "c_new.json")

            summary = bulk.import_directory(tmp_path)

        self.assertEqual(summary["discovered"], 3)
        self.assertEqual(summary["imported"], 1)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(len(summary["failures"]), 1)
        self.assertEqual(summary["failures"][0]["file"], "b_malformed.json")

        # Proxy 0: pre-import; 1: a_existing (skipped); 2: b_malformed (failed); 3: c_new (imported)
        self.assertEqual(self.created_proxies[1].commits, 0)
        self.assertEqual(self.created_proxies[1].closes, 1)
        self.assertEqual(self.created_proxies[2].rollbacks, 1)
        self.assertEqual(self.created_proxies[2].commits, 0)
        self.assertEqual(self.created_proxies[2].closes, 1)
        self.assertEqual(self.created_proxies[3].commits, 1)
        self.assertEqual(self.created_proxies[3].closes, 1)

    def test_reimport_preserves_all_dependent_table_counts(self) -> None:
        service = ImportService(session_factory=self._counting_session_factory)
        bulk = BulkImportService(import_service=service)

        def _snapshot() -> dict[str, int]:
            with self.SessionFactory() as s:
                return {
                    "leagues": s.query(League).count(),
                    "seasons": s.query(Season).count(),
                    "venues": s.query(Venue).count(),
                    "teams": s.query(Team).count(),
                    "players": s.query(Player).count(),
                    "matches": s.query(Match).count(),
                    "innings": s.query(Innings).count(),
                    "deliveries": s.query(Delivery).count(),
                    "delivery_wickets": s.query(DeliveryWicket).count(),
                    "delivery_fielders": s.query(DeliveryFielder).count(),
                }

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            match_file = tmp_path / "335982.json"
            shutil.copy2(self.SAMPLE_FIXTURE, match_file)

            first = service.import_match_with_result(match_file)
            self.assertEqual(first.status, ImportStatus.IMPORTED)
            baseline = _snapshot()
            self.assertGreater(baseline["deliveries"], 0)
            self.assertGreater(baseline["delivery_wickets"], 0)
            self.assertGreater(baseline["delivery_fielders"], 0)

            second = service.import_match_with_result(match_file)
            self.assertEqual(second.status, ImportStatus.SKIPPED)
            self.assertEqual(_snapshot(), baseline)

            bulk_summary = bulk.import_directory(tmp_path)
            self.assertEqual(bulk_summary["imported"], 0)
            self.assertEqual(bulk_summary["skipped"], 1)
            self.assertEqual(bulk_summary["failed"], 0)
            self.assertEqual(_snapshot(), baseline)


class Stage6C1PlayerCacheTests(unittest.TestCase):
    """Focused Stage 6C.1 tests for per-match ETLContext player lookup caching."""

    SAMPLE_FIXTURE = (
        Path(__file__).resolve().parent / "fixtures" / "sample_match.json"
    )

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.SessionFactory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

    def tearDown(self) -> None:
        self.engine.dispose()

    def _attach_player_select_counter(self) -> list[str]:
        player_selects: list[str] = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def _capture(
            _conn,
            _cursor,
            statement: str,
            _parameters,
            _context,
            _executemany,
        ) -> None:
            normalized = " ".join(statement.strip().upper().split())
            if normalized.startswith("SELECT") and "FROM PLAYERS" in normalized:
                player_selects.append(statement)

        return player_selects

    def test_sample_match_import_reduces_player_queries_and_preserves_relationships(
        self,
    ) -> None:
        self.assertTrue(self.SAMPLE_FIXTURE.is_file())
        player_selects = self._attach_player_select_counter()
        resolve_calls = 0
        orig_resolve = ETLContext.resolve_player

        def _counting_resolve(
            ctx: ETLContext, full_name: str, source_id: str | None
        ) -> Player:
            nonlocal resolve_calls
            resolve_calls += 1
            return orig_resolve(ctx, full_name, source_id)

        service = ImportService(session_factory=self.SessionFactory)
        with patch.object(ETLContext, "resolve_player", _counting_resolve):
            result = service.import_match_with_result(self.SAMPLE_FIXTURE)

        self.assertEqual(result.status, ImportStatus.IMPORTED)
        first_import_selects = len(player_selects)
        self.assertGreater(resolve_calls, first_import_selects)

        # Second match reusing the same persisted players also queries once per player.
        with tempfile.TemporaryDirectory() as tmp_dir:
            second_fixture = Path(tmp_dir) / "335982_copy.json"
            shutil.copy2(self.SAMPLE_FIXTURE, second_fixture)
            second_fixture_selects_start = len(player_selects)
            second_result = service.import_match_with_result(second_fixture)
            second_import_selects = len(player_selects) - second_fixture_selects_start

        self.assertEqual(second_result.status, ImportStatus.IMPORTED)

        with self.SessionFactory() as verify_session:
            distinct_players = verify_session.query(Player).count()
            self.assertEqual(distinct_players, 9)
            self.assertEqual(first_import_selects, distinct_players)
            self.assertEqual(second_import_selects, distinct_players)

            match = verify_session.get(Match, result.match.id)
            self.assertIsNotNone(match)
            assert match is not None
            self.assertIsNotNone(match.player_of_match_id)
            pom = verify_session.get(Player, match.player_of_match_id)
            self.assertIsNotNone(pom)
            assert pom is not None
            self.assertEqual(pom.source_id, "kkr-001")

            deliveries = list(
                verify_session.scalars(
                    select(Delivery)
                    .join(Innings, Delivery.innings_id == Innings.id)
                    .where(Innings.match_id == match.id)
                )
            )
            self.assertGreater(len(deliveries), 0)
            for delivery in deliveries:
                self.assertIsNotNone(delivery.batter_id)
                self.assertIsNotNone(delivery.bowler_id)
                self.assertIsNotNone(delivery.non_striker_id)

            wickets = list(
                verify_session.scalars(
                    select(DeliveryWicket)
                    .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
                    .join(Innings, Delivery.innings_id == Innings.id)
                    .where(Innings.match_id == match.id)
                )
            )
            self.assertGreater(len(wickets), 0)
            for wicket in wickets:
                self.assertIsNotNone(wicket.player_out_id)

            fielders = list(
                verify_session.scalars(
                    select(DeliveryFielder)
                    .join(DeliveryWicket, DeliveryFielder.delivery_wicket_id == DeliveryWicket.id)
                    .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
                    .join(Innings, Delivery.innings_id == Innings.id)
                    .where(Innings.match_id == match.id)
                )
            )
            self.assertGreater(len(fielders), 0)
            for fielder in fielders:
                self.assertIsNotNone(fielder.fielder_id)

    def test_persisted_pending_and_newly_created_players_hit_cache(self) -> None:
        with self.SessionFactory() as setup_session:
            setup_session.add(
                Player(full_name="Persisted Player", source_id="p_persisted")
            )
            setup_session.commit()

        player_selects = self._attach_player_select_counter()
        with self.SessionFactory() as session:
            ctx = ETLContext(session)

            # 1. Already-persisted player: 1 SELECT total across repeated calls.
            p1 = ctx.resolve_player("Persisted Player", "p_persisted")
            p2 = ctx.resolve_player("Persisted Player", "p_persisted")
            self.assertIs(p1, p2)
            self.assertEqual(len(player_selects), 1)

            # 2. Pending in session.new (added before flush): resolved once, cached thereafter.
            pending = Player(full_name="Pending Player", source_id="p_pending")
            session.add(pending)
            self.assertIn(pending, session.new)

            r1 = ctx.resolve_player("Pending Player", "p_pending")
            r2 = ctx.resolve_player("Pending Player", "p_pending")
            self.assertIs(r1, pending)
            self.assertIs(r2, pending)
            self.assertEqual(len(player_selects), 2)

            # 3. Newly created (flushed by repository): 1 SELECT + flush, 0 on repeat.
            n1 = ctx.resolve_player("New Player", "p_new")
            n2 = ctx.resolve_player("New Player", "p_new")
            self.assertIs(n1, n2)
            self.assertEqual(len(player_selects), 3)

            session.commit()

    def test_duplicate_full_name_with_distinct_source_ids_remains_distinct(
        self,
    ) -> None:
        player_selects = self._attach_player_select_counter()

        with self.SessionFactory() as session:
            ctx = ETLContext(session)
            p1_a = ctx.resolve_player("Harmeet Singh", "2a72fd4f")
            p2_a = ctx.resolve_player("Harmeet Singh", "0bf15e52")
            p1_b = ctx.resolve_player("Harmeet Singh", "2a72fd4f")
            p2_b = ctx.resolve_player("Harmeet Singh", "0bf15e52")

            self.assertIs(p1_a, p1_b)
            self.assertIs(p2_a, p2_b)
            self.assertIsNot(p1_a, p2_a)
            self.assertNotEqual(p1_a.id, p2_a.id)
            self.assertEqual(p1_a.source_id, "2a72fd4f")
            self.assertEqual(p2_a.source_id, "0bf15e52")
            self.assertEqual(len(player_selects), 2)
            session.commit()

        with self.SessionFactory() as verify_session:
            rows = list(
                verify_session.scalars(
                    select(Player).where(Player.full_name == "Harmeet Singh")
                )
            )
            self.assertEqual(len(rows), 2)
            self.assertEqual({r.source_id for r in rows}, {"2a72fd4f", "0bf15e52"})

    def test_missing_or_empty_source_id_bypasses_cache(self) -> None:
        with self.SessionFactory() as session:
            ctx = ETLContext(session)
            sentinel = Player(full_name="Fallback", source_id="fallback")

            with patch.object(
                ctx.players, "get_or_create", return_value=sentinel
            ) as mock_get_or_create:
                res_empty_1 = ctx.resolve_player("Unknown A", "")
                res_empty_2 = ctx.resolve_player("Unknown A", "")
                res_none = ctx.resolve_player("Unknown B", None)

            self.assertIs(res_empty_1, sentinel)
            self.assertIs(res_empty_2, sentinel)
            self.assertIs(res_none, sentinel)
            self.assertEqual(mock_get_or_create.call_count, 3)
            self.assertEqual(ctx._player_cache, {})

    def test_cache_does_not_leak_across_etl_contexts_or_sessions(self) -> None:
        with self.SessionFactory() as s1:
            ctx1 = ETLContext(s1)
            p1 = ctx1.resolve_player("Virat Kohli", "ba607b88")
            s1.commit()

        player_selects = self._attach_player_select_counter()
        with self.SessionFactory() as s2:
            ctx2 = ETLContext(s2)
            ctx2_alt = ETLContext(s2)

            self.assertNotIn("ba607b88", ctx2._player_cache)
            p2 = ctx2.resolve_player("Virat Kohli", "ba607b88")
            p2_alt = ctx2_alt.resolve_player("Virat Kohli", "ba607b88")

            # Separate sessions/contexts never share cache entries or ORM instances across sessions.
            self.assertIsNot(p2, p1)
            # Separate ETLContext instances on the same session still maintain separate caches
            # (2 SELECTs issued), even though SQLAlchemy's session identity map unifies p2/p2_alt.
            self.assertIs(p2_alt, p2)
            self.assertEqual(len(player_selects), 2)

        with self.SessionFactory() as s3:
            ctx3 = ETLContext(s3)
            p3 = ctx3.resolve_player("Virat Kohli", "ba607b88")
            self.assertIsNot(p3, p2)
            self.assertEqual(len(player_selects), 3)

    def test_expunge_and_rollback_sqlalchemy_states_with_cache(self) -> None:
        with self.SessionFactory() as setup_session:
            setup_session.add(
                Player(full_name="Committed Player", source_id="comm_01")
            )
            setup_session.commit()

        player_selects = self._attach_player_select_counter()

        with self.SessionFactory() as session:
            ctx = ETLContext(session)

            # Case 1: Explicit expunge detaches persistent object; cache must miss and re-resolve.
            committed = ctx.resolve_player("Committed Player", "comm_01")
            self.assertIs(sa_inspect(committed).session, session)
            self.assertEqual(len(player_selects), 1)

            session.expunge(committed)
            self.assertIsNone(sa_inspect(committed).session)
            self.assertTrue(sa_inspect(committed).detached)

            re_resolved = ctx.resolve_player("Committed Player", "comm_01")
            self.assertIsNot(re_resolved, committed)
            self.assertIs(sa_inspect(re_resolved).session, session)
            self.assertEqual(len(player_selects), 2)

            # Case 2: Uncommitted newly flushed player becomes detached on rollback; cache re-resolves.
            uncommitted = ctx.resolve_player("Temp Player", "temp_01")
            self.assertIs(sa_inspect(uncommitted).session, session)
            self.assertEqual(len(player_selects), 3)

            session.rollback()
            # Uncommitted insert becomes transient again (no session, never committed).
            self.assertIsNone(sa_inspect(uncommitted).session)
            self.assertTrue(sa_inspect(uncommitted).transient)

            # Already-committed persistent player remains bound to session after rollback,
            # though expired; cache still safely reuses it without DetachedInstanceError.
            self.assertIs(sa_inspect(re_resolved).session, session)
            self.assertTrue(sa_inspect(re_resolved).expired)

            reused_committed = ctx.resolve_player("Committed Player", "comm_01")
            self.assertIs(reused_committed, re_resolved)
            self.assertEqual(reused_committed.full_name, "Committed Player")
            # Reused committed cache entry did not issue a source_id lookup query.
            re_temp = ctx.resolve_player("Temp Player", "temp_01")
            self.assertIsNot(re_temp, uncommitted)
            self.assertIs(sa_inspect(re_temp).session, session)
            session.commit()


class Stage6C2BulkImportCLITests(unittest.TestCase):
    """Focused Stage 6C.2 tests for the bulk import CLI and logging controls."""

    SAMPLE_FIXTURE = (
        Path(__file__).resolve().parent / "fixtures" / "sample_match.json"
    )

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.SessionFactory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        self.created_proxies: list[_CountingSessionProxy] = []

    def tearDown(self) -> None:
        self.engine.dispose()

    def _counting_session_factory(self) -> _CountingSessionProxy:
        proxy = _CountingSessionProxy(self.SessionFactory())
        self.created_proxies.append(proxy)
        return proxy

    def test_cli_successful_multi_file_import_and_idempotent_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "match_001.json")
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "match_002.json")

            out_1 = io.StringIO()
            err_1 = io.StringIO()
            code_1 = bulk_import_cli.main(
                [str(tmp_path)],
                session_factory=self._counting_session_factory,
                stdout=out_1,
                stderr=err_1,
            )

            self.assertEqual(code_1, 0)
            self.assertEqual(err_1.getvalue(), "")
            output_1 = out_1.getvalue()
            self.assertIn("Discovered : 2", output_1)
            self.assertIn("Imported   : 2", output_1)
            self.assertIn("Skipped    : 0", output_1)
            self.assertIn("Failed     : 0", output_1)
            self.assertEqual(self.created_proxies[0].commits, 1)
            self.assertEqual(self.created_proxies[1].commits, 1)

            # Second run is idempotent: all matches skipped, zero commits.
            out_2 = io.StringIO()
            err_2 = io.StringIO()
            code_2 = bulk_import_cli.main(
                [str(tmp_path)],
                session_factory=self._counting_session_factory,
                stdout=out_2,
                stderr=err_2,
            )

            self.assertEqual(code_2, 0)
            self.assertEqual(err_2.getvalue(), "")
            output_2 = out_2.getvalue()
            self.assertIn("Discovered : 2", output_2)
            self.assertIn("Imported   : 0", output_2)
            self.assertIn("Skipped    : 2", output_2)
            self.assertIn("Failed     : 0", output_2)
            self.assertEqual(self.created_proxies[2].commits, 0)
            self.assertEqual(self.created_proxies[3].commits, 0)

        with self.SessionFactory() as verify_session:
            source_ids = sorted(
                s for s in verify_session.scalars(select(Match.source_id))
            )
            self.assertEqual(source_ids, ["match_001", "match_002"])

    def test_cli_mixed_success_and_failure_isolates_error_and_exits_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            (tmp_path / "01_broken.json").write_text("{bad json", encoding="utf-8")
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "02_valid.json")

            out = io.StringIO()
            err = io.StringIO()
            code = bulk_import_cli.main(
                [str(tmp_path)],
                session_factory=self._counting_session_factory,
                stdout=out,
                stderr=err,
            )

        self.assertEqual(code, 1)
        out_text = out.getvalue()
        err_text = err.getvalue()
        self.assertIn("Discovered : 2", out_text)
        self.assertIn("Imported   : 1", out_text)
        self.assertIn("Skipped    : 0", out_text)
        self.assertIn("Failed     : 1", out_text)
        self.assertIn("01_broken.json", err_text)
        self.assertNotIn("Traceback (most recent call last)", err_text)
        self.assertNotIn("Traceback (most recent call last)", out_text)

        self.assertEqual(self.created_proxies[0].rollbacks, 1)
        self.assertEqual(self.created_proxies[0].commits, 0)
        self.assertEqual(self.created_proxies[1].commits, 1)

        with self.SessionFactory() as verify_session:
            self.assertEqual(
                list(verify_session.scalars(select(Match.source_id))),
                ["02_valid"],
            )

    def test_cli_empty_and_unsupported_directory_exits_0_with_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")
            (tmp_path / "nested").mkdir()

            out = io.StringIO()
            err = io.StringIO()
            code = bulk_import_cli.main(
                [str(tmp_path)],
                session_factory=self._counting_session_factory,
                stdout=out,
                stderr=err,
            )

        self.assertEqual(code, 0)
        self.assertEqual(len(self.created_proxies), 0)
        self.assertIn("Discovered : 0", out.getvalue())
        self.assertIn("WARNING:", err.getvalue())

    def test_cli_invalid_paths_and_arguments_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            missing_path = tmp_path / "does_not_exist"
            regular_file = tmp_path / "file.json"
            regular_file.write_text("{}", encoding="utf-8")

            out_missing = io.StringIO()
            err_missing = io.StringIO()
            code_missing = bulk_import_cli.main(
                [str(missing_path)],
                session_factory=self._counting_session_factory,
                stdout=out_missing,
                stderr=err_missing,
            )
            self.assertEqual(code_missing, 2)
            self.assertIn("ERROR:", err_missing.getvalue())

            out_file = io.StringIO()
            err_file = io.StringIO()
            code_file = bulk_import_cli.main(
                [str(regular_file)],
                session_factory=self._counting_session_factory,
                stdout=out_file,
                stderr=err_file,
            )
            self.assertEqual(code_file, 2)
            self.assertIn("ERROR:", err_file.getvalue())

            # Conflicting --verbose and --quiet flags return exit code 2.
            out_flags = io.StringIO()
            err_flags = io.StringIO()
            code_flags = bulk_import_cli.main(
                [str(tmp_path), "--verbose", "--quiet"],
                session_factory=self._counting_session_factory,
                stdout=out_flags,
                stderr=err_flags,
            )
            self.assertEqual(code_flags, 2)

        self.assertEqual(len(self.created_proxies), 0)

    def test_cli_directory_access_error_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            out = io.StringIO()
            err = io.StringIO()

            with patch.object(
                Path,
                "iterdir",
                side_effect=PermissionError("Access denied"),
            ):
                code = bulk_import_cli.main(
                    [str(tmp_path)],
                    session_factory=self._counting_session_factory,
                    stdout=out,
                    stderr=err,
                )

        self.assertEqual(code, 2)
        self.assertIn("Access denied", err.getvalue())
        self.assertEqual(len(self.created_proxies), 0)

    def test_cli_keyboard_interrupt_cleans_up_session_and_preserves_committed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "01_committed.json")
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "02_interrupted.json")

            orig_transform = InningsTransformer.transform
            call_count = 0

            def _interrupt_second(
                transformer: InningsTransformer,
                source: InningsDTO,
                match: Match,
                innings_number: int,
            ):
                nonlocal call_count
                call_count += 1
                # Sample match has 2 innings: allow match 1 completely, interrupt match 2.
                if call_count >= 3:
                    raise KeyboardInterrupt()
                return orig_transform(transformer, source, match, innings_number)

            out = io.StringIO()
            err = io.StringIO()
            before_level = etl_logger.level
            with patch.object(InningsTransformer, "transform", _interrupt_second):
                code = bulk_import_cli.main(
                    [str(tmp_path)],
                    session_factory=self._counting_session_factory,
                    stdout=out,
                    stderr=err,
                )

        self.assertEqual(code, 130)
        self.assertEqual(etl_logger.level, before_level)
        self.assertIn("interrupted", err.getvalue().lower())
        # First match committed and closed; interrupted match closed without committing.
        self.assertEqual(self.created_proxies[0].commits, 1)
        self.assertEqual(self.created_proxies[0].closes, 1)
        self.assertEqual(self.created_proxies[1].commits, 0)
        self.assertEqual(self.created_proxies[1].closes, 1)

        with self.SessionFactory() as verify_session:
            self.assertEqual(
                list(verify_session.scalars(select(Match.source_id))),
                ["01_committed"],
            )

    def test_cli_unexpected_fatal_exception_exits_1_and_restores_logger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            out = io.StringIO()
            err = io.StringIO()
            before_level = etl_logger.level

            with patch.object(
                BulkImportService,
                "import_directory",
                side_effect=RuntimeError("Unexpected orchestration failure"),
            ):
                code = bulk_import_cli.main(
                    [str(tmp_path)],
                    session_factory=self._counting_session_factory,
                    stdout=out,
                    stderr=err,
                )

        self.assertEqual(code, 1)
        self.assertEqual(etl_logger.level, before_level)
        self.assertIn("Unexpected orchestration failure", err.getvalue())

    def test_cli_default_verbose_and_quiet_logging_and_level_restoration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            (tmp_path / "01_bad.json").write_text("{invalid", encoding="utf-8")
            shutil.copy2(self.SAMPLE_FIXTURE, tmp_path / "02_good.json")

            original_level = etl_logger.level

            # Default mode: concise progress + summary, single-line error, no banners/tracebacks.
            out_def = io.StringIO()
            err_def = io.StringIO()
            code_def = bulk_import_cli.main(
                [str(tmp_path)],
                session_factory=self._counting_session_factory,
                stdout=out_def,
                stderr=err_def,
            )
            self.assertEqual(code_def, 1)
            self.assertEqual(etl_logger.level, original_level)
            self.assertIn("Bulk import summary", out_def.getvalue())
            self.assertNotIn("Starting match import", out_def.getvalue())
            self.assertNotIn("Traceback (most recent call last)", err_def.getvalue())
            self.assertIn("01_bad.json", err_def.getvalue())

            # Quiet mode: suppresses stdout progress/summary, retains failure output on stderr.
            out_quiet = io.StringIO()
            err_quiet = io.StringIO()
            code_quiet = bulk_import_cli.main(
                [str(tmp_path), "--quiet"],
                session_factory=self._counting_session_factory,
                stdout=out_quiet,
                stderr=err_quiet,
            )
            self.assertEqual(code_quiet, 1)
            self.assertEqual(etl_logger.level, original_level)
            self.assertEqual(out_quiet.getvalue(), "")
            self.assertIn("01_bad.json", err_quiet.getvalue())
            self.assertIn("failed=1", err_quiet.getvalue())

            # Verbose mode: emits full INFO-level ETL logs including banners and tracebacks.
            out_verb = io.StringIO()
            err_verb = io.StringIO()
            code_verb = bulk_import_cli.main(
                [str(tmp_path), "--verbose"],
                session_factory=self._counting_session_factory,
                stdout=out_verb,
                stderr=err_verb,
            )
            self.assertEqual(code_verb, 1)
            self.assertEqual(etl_logger.level, original_level)
            self.assertIn("Starting bulk import", out_verb.getvalue())
            self.assertIn("Starting match import", out_verb.getvalue())

    def test_existing_single_file_cli_remains_compatible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample_copy = Path(tmp_dir) / "single_match.json"
            shutil.copy2(self.SAMPLE_FIXTURE, sample_copy)

            real_service = ImportService(session_factory=self._counting_session_factory)
            with (
                patch("sys.argv", ["cricstatx-etl", str(sample_copy)]),
                patch.object(import_match_cli, "ImportService", return_value=real_service),
            ):
                import_match_cli.main()

        self.assertEqual(self.created_proxies[0].commits, 1)
        with self.SessionFactory() as verify_session:
            self.assertEqual(
                list(verify_session.scalars(select(Match.source_id))),
                ["single_match"],
            )


class Stage6C3ReportAndRetryTests(unittest.TestCase):
    """Focused Stage 6C.3 tests for structured reports, snapshots, and retry manifests."""

    SAMPLE_FIXTURE = (
        Path(__file__).resolve().parent / "fixtures" / "sample_match.json"
    )

    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.SessionFactory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        self.created_proxies: list[_CountingSessionProxy] = []

    def tearDown(self) -> None:
        self.engine.dispose()

    def _counting_session_factory(self) -> _CountingSessionProxy:
        proxy = _CountingSessionProxy(self.SessionFactory())
        self.created_proxies.append(proxy)
        return proxy

    def test_report_schema_reconciliation_scalar_match_id_and_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            data_dir = tmp_path / "matches"
            data_dir.mkdir()
            report_path = tmp_path / "reports" / "run.json"
            report_path.parent.mkdir()

            existing_file = data_dir / "01_existing.json"
            new_file = data_dir / "02_new.json"
            broken_file = data_dir / "03_broken.json"
            shutil.copy2(self.SAMPLE_FIXTURE, existing_file)
            shutil.copy2(self.SAMPLE_FIXTURE, new_file)
            broken_file.write_text("{not valid json", encoding="utf-8")

            # Pre-import 01_existing so run sees 1 skipped, 1 imported, 1 failed.
            ImportService(session_factory=self._counting_session_factory).import_match_with_result(
                existing_file
            )

            out = io.StringIO()
            err = io.StringIO()
            code = bulk_import_cli.main(
                [str(data_dir), "--report-json", str(report_path)],
                session_factory=self._counting_session_factory,
                stdout=out,
                stderr=err,
            )

            self.assertEqual(code, 1)
            payload = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], REPORT_SCHEMA_VERSION)
            self.assertEqual(payload["artifact_type"], "bulk_import_report")
            self.assertTrue(payload["run_id"])
            self.assertEqual(payload["source_directory"], str(data_dir))
            self.assertIsNone(payload["manifest_source"])
            self.assertTrue(payload["started_at"].endswith("Z"))
            self.assertTrue(payload["finished_at"].endswith("Z"))
            self.assertGreaterEqual(payload["duration_seconds"], 0.0)
            self.assertFalse(payload["interrupted"])
            self.assertEqual(payload["planned_files"], 3)

            summary = payload["summary"]
            self.assertEqual(summary["discovered"], 3)
            self.assertEqual(summary["imported"], 1)
            self.assertEqual(summary["skipped"], 1)
            self.assertEqual(summary["failed"], 1)
            self.assertTrue(summary["reconciled"])
            self.assertEqual(
                summary["skip_reasons"],
                {SkipReason.ALREADY_EXISTS_SOURCE_ID.value: 1},
            )

            entries = {e["file"]: e for e in payload["entries"]}
            self.assertEqual(len(entries), 3)
            self.assertEqual(entries["01_existing.json"]["status"], "skipped")
            self.assertIsInstance(entries["01_existing.json"]["match_id"], int)
            self.assertEqual(
                entries["01_existing.json"]["skip_reason"],
                SkipReason.ALREADY_EXISTS_SOURCE_ID.value,
            )
            self.assertEqual(
                entries["01_existing.json"]["sha256"],
                compute_sha256(existing_file),
            )
            self.assertEqual(entries["02_new.json"]["status"], "imported")
            self.assertIsInstance(entries["02_new.json"]["match_id"], int)
            self.assertTrue(entries["02_new.json"]["integrity_verified"])
            self.assertEqual(
                entries["02_new.json"]["sha256"],
                entries["02_new.json"]["post_sha256"],
            )
            self.assertEqual(entries["03_broken.json"]["status"], "failed")
            self.assertIsNone(entries["03_broken.json"]["match_id"])
            self.assertEqual(
                entries["03_broken.json"]["error"]["category"],
                ErrorCategory.MALFORMED.value,
            )
            self.assertFalse(entries["03_broken.json"]["error"]["retryable"])

    def test_snapshot_isolates_imported_bytes_and_blocks_mid_copy_mutation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            source_file = tmp_path / "335982.json"
            shutil.copy2(self.SAMPLE_FIXTURE, source_file)
            expected_sha256 = compute_sha256(source_file)

            seen_paths: list[Path] = []
            orig_import = ImportService.import_match_with_result

            def _mutate_original_during_import(
                svc: ImportService,
                file_path: Path,
            ) -> ImportResult:
                seen_paths.append(file_path)
                # Mutate original source file after snapshot creation; DB must ingest snapshot.
                source_file.write_text('{"corrupted": true}', encoding="utf-8")
                return orig_import(svc, file_path)

            service = ImportService(session_factory=self._counting_session_factory)
            bulk = BulkImportService(import_service=service)

            with patch.object(
                ImportService,
                "import_match_with_result",
                _mutate_original_during_import,
            ):
                report = bulk.import_directory_with_report(tmp_path)

            self.assertEqual(len(seen_paths), 1)
            snapshot_path = seen_paths[0]
            self.assertNotEqual(snapshot_path.parent, tmp_path)
            self.assertEqual(snapshot_path.name, "335982.json")
            self.assertFalse(snapshot_path.exists())
            self.assertEqual(report.summary.imported, 1)
            self.assertEqual(report.summary.failed, 0)
            self.assertEqual(report.entries[0].sha256, expected_sha256)
            self.assertTrue(report.entries[0].integrity_verified)

            # Case B: source changes while snapshot stream is being copied -> fail before DB.
            source_file_2 = tmp_path / "999001.json"
            shutil.copy2(self.SAMPLE_FIXTURE, source_file_2)
            with (
                patch(
                    "app.etl.reports.snapshot.compute_sha256",
                    return_value="0" * 64,
                ),
                patch.object(
                    ImportService,
                    "import_match_with_result",
                ) as mock_import,
            ):
                # Re-run on a fresh dir containing only source_file_2 to test mid-copy mismatch.
                sub_dir = tmp_path / "sub"
                sub_dir.mkdir()
                mid_file = sub_dir / "999001.json"
                shutil.copy2(self.SAMPLE_FIXTURE, mid_file)
                mid_report = bulk.import_directory_with_report(sub_dir)

            mock_import.assert_not_called()
            self.assertEqual(mid_report.summary.failed, 1)
            self.assertEqual(mid_report.entries[0].status, FileImportStatus.FAILED)
            self.assertFalse(mid_report.entries[0].integrity_verified)
            self.assertEqual(
                mid_report.entries[0].error.type,
                "FileModifiedDuringImportError",
            )

    def test_hashing_failure_prevents_import_and_db_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            match_file = tmp_path / "unreadable.json"
            shutil.copy2(self.SAMPLE_FIXTURE, match_file)

            service = ImportService(session_factory=self._counting_session_factory)
            bulk = BulkImportService(import_service=service)

            with (
                patch(
                    "app.etl.reports.snapshot.compute_sha256",
                    side_effect=PermissionError("Read denied"),
                ),
                patch.object(
                    ImportService,
                    "import_match_with_result",
                ) as mock_import,
            ):
                report = bulk.import_directory_with_report(tmp_path)

        mock_import.assert_not_called()
        self.assertEqual(len(self.created_proxies), 0)
        self.assertEqual(report.summary.failed, 1)
        entry = report.entries[0]
        self.assertIsNone(entry.sha256)
        self.assertFalse(entry.integrity_verified)
        self.assertFalse(entry.error.retryable)
        self.assertEqual(entry.error.category, ErrorCategory.IO)

    def test_conservative_error_classification_and_credential_redaction(self) -> None:
        val_err = ETLValidationError(
            "Invalid team count", field="info.teams", code="INVALID_TEAM_COUNT"
        )
        val_detail = classify_exception(val_err)
        self.assertEqual(val_detail.category, ErrorCategory.VALIDATION)
        self.assertFalse(val_detail.retryable)
        self.assertEqual(val_detail.code, "INVALID_TEAM_COUNT")
        self.assertEqual(val_detail.field, "info.teams")

        json_err = json.JSONDecodeError("Expecting value", "{", 1)
        self.assertEqual(classify_exception(json_err).category, ErrorCategory.MALFORMED)
        self.assertFalse(classify_exception(json_err).retryable)

        yaml_err = yaml.YAMLError("bad yaml")
        self.assertEqual(classify_exception(yaml_err).category, ErrorCategory.MALFORMED)
        self.assertFalse(classify_exception(yaml_err).retryable)

        self.assertEqual(
            classify_exception(ValueError("generic value error")).category,
            ErrorCategory.MALFORMED,
        )
        self.assertFalse(classify_exception(ValueError("x")).retryable)

        int_err = IntegrityError("INSERT", {}, Exception("duplicate key"))
        self.assertEqual(classify_exception(int_err).category, ErrorCategory.INTEGRITY)
        self.assertFalse(classify_exception(int_err).retryable)

        prog_err = ProgrammingError("SELECT", {}, Exception("syntax error"))
        self.assertFalse(classify_exception(prog_err).retryable)
        data_err = DataError("INSERT", {}, Exception("value too long"))
        self.assertFalse(classify_exception(data_err).retryable)
        self.assertFalse(classify_exception(PermissionError("denied")).retryable)
        self.assertFalse(classify_exception(FileNotFoundError("missing")).retryable)
        self.assertFalse(classify_exception(RuntimeError("boom")).retryable)

        class _OrigWithSqlstate(Exception):
            def __init__(self, msg: str, pgcode: str) -> None:
                super().__init__(msg)
                self.pgcode = pgcode

        auth_op = OperationalError(
            "CONNECT",
            {},
            _OrigWithSqlstate(
                "password authentication failed for postgresql+psycopg://postgres:topsecret@localhost:5432/cricstatx",
                "28P01",
            ),
        )
        auth_detail = classify_exception(auth_op)
        self.assertFalse(auth_detail.retryable)
        self.assertEqual(auth_detail.category, ErrorCategory.CONFIGURATION)
        self.assertNotIn("topsecret", auth_detail.message)
        self.assertIn("***", auth_detail.message)

        missing_db_op = OperationalError(
            "CONNECT",
            {},
            _OrigWithSqlstate('database "cricstatx_missing" does not exist', "3D000"),
        )
        self.assertFalse(classify_exception(missing_db_op).retryable)

        dns_op = OperationalError(
            "CONNECT",
            {},
            Exception("could not translate host name \"badhost\" to address"),
        )
        self.assertFalse(classify_exception(dns_op).retryable)

        deadlock_op = OperationalError(
            "UPDATE",
            {},
            _OrigWithSqlstate("deadlock detected", "40P01"),
        )
        deadlock_detail = classify_exception(deadlock_op)
        self.assertTrue(deadlock_detail.retryable)
        self.assertEqual(deadlock_detail.category, ErrorCategory.TRANSIENT)

        self.assertTrue(
            classify_exception(DisconnectionError("lost")).retryable
        )
        self.assertTrue(classify_exception(TimeoutError("timed out")).retryable)
        transient_os = OSError(errno.ETIMEDOUT, "timed out")
        self.assertTrue(classify_exception(transient_os).retryable)
        self.assertEqual(
            classify_exception(OSError(errno.ENOSPC, "no space left")).retryable,
            False,
        )

    def test_retry_manifest_generation_and_empty_manifest_on_clean_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            shutil.copy2(self.SAMPLE_FIXTURE, data_dir / "clean_match.json")

            manifest_path = tmp_path / "empty_retry.json"
            out = io.StringIO()
            err = io.StringIO()
            code = bulk_import_cli.main(
                [str(data_dir), "--retry-manifest", str(manifest_path)],
                session_factory=self._counting_session_factory,
                stdout=out,
                stderr=err,
            )

            self.assertEqual(code, 0)
            self.assertTrue(manifest_path.is_file())
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest_data["schema_version"], REPORT_SCHEMA_VERSION)
            self.assertEqual(manifest_data["artifact_type"], "retry_manifest")
            self.assertEqual(manifest_data["items"], [])

    def test_retry_policies_changed_files_missing_files_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            data_dir = tmp_path / "dataset"
            data_dir.mkdir()

            existing_ok = data_dir / "01_existing.json"
            transient_file = data_dir / "02_transient.json"
            perm_file = data_dir / "03_permanent.json"
            shutil.copy2(self.SAMPLE_FIXTURE, existing_ok)
            shutil.copy2(self.SAMPLE_FIXTURE, transient_file)
            perm_file.write_text("{broken json", encoding="utf-8")

            run1_report = tmp_path / "run1_report.json"
            run1_manifest = tmp_path / "run1_manifest.json"

            orig_import = ImportService.import_match_with_result

            def _fail_transient_once(svc: ImportService, file_path: Path) -> ImportResult:
                if file_path.name == "02_transient.json":
                    raise TimeoutError("transient timeout on attempt 1")
                return orig_import(svc, file_path)

            out1, err1 = io.StringIO(), io.StringIO()
            with patch.object(
                ImportService,
                "import_match_with_result",
                _fail_transient_once,
            ):
                code1 = bulk_import_cli.main(
                    [
                        str(data_dir),
                        "--report-json",
                        str(run1_report),
                        "--retry-manifest",
                        str(run1_manifest),
                    ],
                    session_factory=self._counting_session_factory,
                    stdout=out1,
                    stderr=err1,
                )

            self.assertEqual(code1, 1)
            r1 = json.loads(run1_report.read_text(encoding="utf-8"))
            m1 = json.loads(run1_manifest.read_text(encoding="utf-8"))
            self.assertEqual(r1["summary"]["imported"], 1)
            self.assertEqual(r1["summary"]["failed"], 2)
            # Manifest includes BOTH transient and permanent failures, excluding imported file.
            self.assertEqual(
                [i["file"] for i in m1["items"]],
                ["02_transient.json", "03_permanent.json"],
            )
            self.assertTrue(m1["items"][0]["retryable"])
            self.assertFalse(m1["items"][1]["retryable"])
            run1_id = r1["run_id"]

            # Run 2: fail transient again so chained retry manifest keeps run_1 provenance.
            run2_report = tmp_path / "run2_report.json"
            run2_manifest = tmp_path / "run2_manifest.json"

            def _fail_transient_again(svc: ImportService, file_path: Path) -> ImportResult:
                if file_path.name == "02_transient.json":
                    raise ConnectionResetError("connection reset on attempt 2")
                return orig_import(svc, file_path)

            out2, err2 = io.StringIO(), io.StringIO()
            with patch.object(
                ImportService,
                "import_match_with_result",
                _fail_transient_again,
            ):
                code2 = bulk_import_cli.main(
                    [
                        "--from-manifest",
                        str(run1_manifest),
                        "--report-json",
                        str(run2_report),
                        "--retry-manifest",
                        str(run2_manifest),
                    ],
                    session_factory=self._counting_session_factory,
                    stdout=out2,
                    stderr=err2,
                )

            self.assertEqual(code2, 1)
            r2 = json.loads(run2_report.read_text(encoding="utf-8"))
            self.assertEqual(r2["origin_run_id"], run1_id)
            self.assertEqual(r2["summary"]["discovered"], 2)
            self.assertEqual(r2["summary"]["skipped"], 1)
            self.assertEqual(r2["summary"]["failed"], 1)
            self.assertTrue(r2["summary"]["reconciled"])
            self.assertEqual(
                r2["summary"]["skip_reasons"],
                {SkipReason.POLICY_EXCLUDED_PERMANENT.value: 1},
            )
            r2_entries = {e["file"]: e for e in r2["entries"]}
            self.assertEqual(
                r2_entries["02_transient.json"]["provenance"]["origin_run_id"],
                run1_id,
            )
            self.assertEqual(
                r2_entries["02_transient.json"]["provenance"]["attempts"],
                2,
            )
            self.assertEqual(
                r2_entries["02_transient.json"]["provenance"]["original_failure"]["error_type"],
                "TimeoutError",
            )
            self.assertEqual(
                r2_entries["02_transient.json"]["error"]["type"],
                "ConnectionResetError",
            )

            m2 = json.loads(run2_manifest.read_text(encoding="utf-8"))
            self.assertEqual(m2["origin_run_id"], run1_id)
            self.assertEqual(len(m2["items"]), 1)
            self.assertEqual(m2["items"][0]["origin_run_id"], run1_id)
            self.assertEqual(m2["items"][0]["attempts"], 2)
            self.assertEqual(m2["items"][0]["original_failure"]["error_type"], "TimeoutError")
            self.assertEqual(m2["items"][0]["latest_failure"]["error_type"], "ConnectionResetError")

            # Run 3: succeed on transient item, then re-run m2 again -> idempotent SKIPPED!
            run3_report = tmp_path / "run3_report.json"
            out3, err3 = io.StringIO(), io.StringIO()
            code3 = bulk_import_cli.main(
                ["--from-manifest", str(run2_manifest), "--report-json", str(run3_report)],
                session_factory=self._counting_session_factory,
                stdout=out3,
                stderr=err3,
            )
            self.assertEqual(code3, 0)
            r3 = json.loads(run3_report.read_text(encoding="utf-8"))
            self.assertEqual(r3["summary"]["imported"], 1)

            run3b_report = tmp_path / "run3b_report.json"
            code3b = bulk_import_cli.main(
                ["--from-manifest", str(run2_manifest), "--report-json", str(run3b_report)],
                session_factory=self._counting_session_factory,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            self.assertEqual(code3b, 0)
            r3b = json.loads(run3b_report.read_text(encoding="utf-8"))
            self.assertEqual(r3b["summary"]["skipped"], 1)
            self.assertEqual(
                r3b["entries"][0]["skip_reason"],
                SkipReason.ALREADY_EXISTS_SOURCE_ID.value,
            )

            # Repair 03_permanent.json and test --include-permanent + --on-changed-file policies.
            shutil.copy2(self.SAMPLE_FIXTURE, perm_file)

            # Default --on-changed-file fail: fails ChangedFileError, transient file skips idempotently.
            run4_fail_report = tmp_path / "run4_fail.json"
            code4_fail = bulk_import_cli.main(
                [
                    "--from-manifest",
                    str(run1_manifest),
                    "--include-permanent",
                    "--report-json",
                    str(run4_fail_report),
                ],
                session_factory=self._counting_session_factory,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            self.assertEqual(code4_fail, 1)
            r4_fail = json.loads(run4_fail_report.read_text(encoding="utf-8"))
            r4_fail_entries = {e["file"]: e for e in r4_fail["entries"]}
            self.assertEqual(
                r4_fail_entries["02_transient.json"]["skip_reason"],
                SkipReason.ALREADY_EXISTS_SOURCE_ID.value,
            )
            self.assertEqual(
                r4_fail_entries["03_permanent.json"]["error"]["type"],
                "ChangedFileError",
            )

            # --on-changed-file skip: records changed_file_skipped, exit 0.
            run4_skip_report = tmp_path / "run4_skip.json"
            code4_skip = bulk_import_cli.main(
                [
                    "--from-manifest",
                    str(run1_manifest),
                    "--include-permanent",
                    "--on-changed-file",
                    "skip",
                    "--report-json",
                    str(run4_skip_report),
                ],
                session_factory=self._counting_session_factory,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            self.assertEqual(code4_skip, 0)
            r4_skip = json.loads(run4_skip_report.read_text(encoding="utf-8"))
            self.assertEqual(
                r4_skip["summary"]["skip_reasons"][SkipReason.CHANGED_FILE_SKIPPED.value],
                1,
            )

            # --on-changed-file retry: imports repaired 03_permanent.json!
            run4_retry_report = tmp_path / "run4_retry.json"
            code4_retry = bulk_import_cli.main(
                [
                    "--from-manifest",
                    str(run1_manifest),
                    "--include-permanent",
                    "--on-changed-file",
                    "retry",
                    "--report-json",
                    str(run4_retry_report),
                ],
                session_factory=self._counting_session_factory,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            self.assertEqual(code4_retry, 0)
            r4_retry = json.loads(run4_retry_report.read_text(encoding="utf-8"))
            self.assertEqual(r4_retry["summary"]["imported"], 1)
            self.assertEqual(r4_retry["summary"]["skipped"], 1)

            # Missing file in manifest fails item without stopping remaining items.
            perm_file.unlink()
            run5_missing_report = tmp_path / "run5_missing.json"
            code5 = bulk_import_cli.main(
                [
                    "--from-manifest",
                    str(run1_manifest),
                    "--include-permanent",
                    "--report-json",
                    str(run5_missing_report),
                ],
                session_factory=self._counting_session_factory,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            self.assertEqual(code5, 1)
            r5 = json.loads(run5_missing_report.read_text(encoding="utf-8"))
            r5_entries = {e["file"]: e for e in r5["entries"]}
            self.assertEqual(
                r5_entries["03_permanent.json"]["error"]["type"],
                "FileNotFoundError",
            )
            self.assertEqual(r5_entries["02_transient.json"]["status"], "skipped")

    def test_manifest_path_containment_and_invalid_manifest_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            source_dir = tmp_path / "dataset"
            outside_dir = tmp_path / "outside"
            source_dir.mkdir()
            outside_dir.mkdir()
            outside_file = outside_dir / "secret.json"
            outside_file.write_text("{}", encoding="utf-8")

            def _write_manifest(items: list[dict[str, object]], version: str = "1.0") -> Path:
                p = tmp_path / "bad_manifest.json"
                p.write_text(
                    json.dumps(
                        {
                            "schema_version": version,
                            "artifact_type": "retry_manifest",
                            "origin_run_id": "run1",
                            "last_run_id": "run1",
                            "created_at": "2026-12-14T00:00:00.000Z",
                            "source_directory": str(source_dir),
                            "items": items,
                        }
                    ),
                    encoding="utf-8",
                )
                return p

            base_failure = {
                "run_id": "run1",
                "error_type": "TimeoutError",
                "error_category": "transient",
                "retryable": True,
                "error_code": None,
                "error_message": "timeout",
                "sha256": None,
            }

            # Traversal with '..'
            m_trav = _write_manifest(
                [
                    {
                        "file": "secret.json",
                        "path": "../outside/secret.json",
                        "source_id": "secret",
                        "sha256": None,
                        "origin_run_id": "run1",
                        "last_run_id": "run1",
                        "attempts": 1,
                        "error_type": "TimeoutError",
                        "error_category": "transient",
                        "retryable": True,
                        "error_code": None,
                        "error_message": "timeout",
                        "original_failure": base_failure,
                        "latest_failure": base_failure,
                    }
                ]
            )
            self.assertEqual(
                bulk_import_cli.main(
                    ["--from-manifest", str(m_trav)],
                    session_factory=self._counting_session_factory,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                ),
                2,
            )

            # Absolute outside path
            m_abs = _write_manifest(
                [
                    {
                        "file": "secret.json",
                        "path": str(outside_file),
                        "source_id": "secret",
                        "sha256": None,
                        "origin_run_id": "run1",
                        "last_run_id": "run1",
                        "attempts": 1,
                        "error_type": "TimeoutError",
                        "error_category": "transient",
                        "retryable": True,
                        "error_code": None,
                        "error_message": "timeout",
                        "original_failure": base_failure,
                        "latest_failure": base_failure,
                    }
                ]
            )
            self.assertEqual(
                bulk_import_cli.main(
                    ["--from-manifest", str(m_abs)],
                    session_factory=self._counting_session_factory,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                ),
                2,
            )

            # Symlink escape verified directly via Path.resolve returning outside path
            with patch.object(
                Path,
                "resolve",
                side_effect=[source_dir.resolve(), outside_file.resolve()],
            ):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest_item_path(
                        source_dir,
                        str(source_dir / "link.json"),
                        expected_filename="link.json",
                    )

            # Unsupported schema_version, invalid JSON, missing both / passing both
            m_ver = _write_manifest([], version="9.9")
            self.assertEqual(
                bulk_import_cli.main(
                    ["--from-manifest", str(m_ver)],
                    session_factory=self._counting_session_factory,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                ),
                2,
            )
            m_bad_json = tmp_path / "corrupt_manifest.json"
            m_bad_json.write_text("{corrupt", encoding="utf-8")
            self.assertEqual(
                bulk_import_cli.main(
                    ["--from-manifest", str(m_bad_json)],
                    session_factory=self._counting_session_factory,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                ),
                2,
            )
            self.assertEqual(
                bulk_import_cli.main(
                    [],
                    session_factory=self._counting_session_factory,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                ),
                2,
            )
            self.assertEqual(
                bulk_import_cli.main(
                    [str(source_dir), "--from-manifest", str(m_ver)],
                    session_factory=self._counting_session_factory,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                ),
                2,
            )

        self.assertEqual(len(self.created_proxies), 0)

    def test_atomic_write_failure_isolation_and_keyboard_interrupt_partial_report(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            shutil.copy2(self.SAMPLE_FIXTURE, data_dir / "01_first.json")

            # Report write failure preserves committed match and prints real summary, exits 1.
            bad_report_path = tmp_path / "no_such_dir" / "report.json"
            out_w, err_w = io.StringIO(), io.StringIO()
            code_w = bulk_import_cli.main(
                [str(data_dir), "--report-json", str(bad_report_path)],
                session_factory=self._counting_session_factory,
                stdout=out_w,
                stderr=err_w,
            )
            self.assertEqual(code_w, 1)
            self.assertIn("Imported   : 1", out_w.getvalue())
            self.assertIn("Failed to write report JSON", err_w.getvalue())

            # Atomic write failure via os.replace keeps pre-existing target untouched and cleans temp.
            existing_report = tmp_path / "existing.json"
            existing_report.write_text('{"preserved": true}\n', encoding="utf-8")
            with patch("os.replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    write_json_atomic(existing_report, {"preserved": False})
            self.assertEqual(
                existing_report.read_text(encoding="utf-8"),
                '{"preserved": true}\n',
            )
            leftover_tmps = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftover_tmps, [])

            # KeyboardInterrupt partial report persistence while preserving exit 130.
            shutil.copy2(self.SAMPLE_FIXTURE, data_dir / "02_second.json")
            partial_report_path = tmp_path / "partial_report.json"
            orig_transform = InningsTransformer.transform
            calls = 0

            def _interrupt_second(
                transformer: InningsTransformer,
                source: InningsDTO,
                match: Match,
                innings_number: int,
            ):
                nonlocal calls
                calls += 1
                if calls >= 2:
                    raise KeyboardInterrupt()
                return orig_transform(transformer, source, match, innings_number)

            out_k, err_k = io.StringIO(), io.StringIO()
            with patch.object(InningsTransformer, "transform", _interrupt_second):
                code_k = bulk_import_cli.main(
                    [str(data_dir), "--report-json", str(partial_report_path)],
                    session_factory=self._counting_session_factory,
                    stdout=out_k,
                    stderr=err_k,
                )

            self.assertEqual(code_k, 130)
            self.assertTrue(partial_report_path.is_file())
            partial = json.loads(partial_report_path.read_text(encoding="utf-8"))
            self.assertTrue(partial["interrupted"])
            self.assertEqual(partial["planned_files"], 2)
            self.assertEqual(partial["summary"]["discovered"], 1)
            self.assertEqual(partial["summary"]["skipped"], 1)
            self.assertTrue(partial["summary"]["reconciled"])
            self.assertEqual(self.created_proxies[-1].closes, 1)

    def test_intra_root_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            source_dir = tmp_path / "dataset"
            source_dir.mkdir()
            target_json = source_dir / "other.json"
            target_txt = source_dir / "notes.txt"
            alias_json = source_dir / "alias.json"
            target_json.write_text("{}", encoding="utf-8")
            target_txt.write_text("ignored", encoding="utf-8")
            alias_json.write_text("{}", encoding="utf-8")

            # Explicit symlink check (portable without OS symlink privileges).
            with patch.object(Path, "is_symlink", return_value=True):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest_item_path(
                        source_dir,
                        str(alias_json),
                        expected_filename="alias.json",
                    )

            # Symlink target resolving inside root to another supported file name.
            with patch.object(
                Path,
                "resolve",
                side_effect=[source_dir.resolve(), target_json.resolve()],
            ):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest_item_path(
                        source_dir,
                        str(alias_json),
                        expected_filename="alias.json",
                    )

            # Symlink target resolving inside root to an unsupported extension.
            with patch.object(
                Path,
                "resolve",
                side_effect=[source_dir.resolve(), target_txt.resolve()],
            ):
                with self.assertRaises(ManifestValidationError):
                    validate_manifest_item_path(
                        source_dir,
                        str(alias_json),
                        expected_filename="alias.json",
                    )

    def test_strict_retry_manifest_field_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            source_dir = tmp_path / "dataset"
            source_dir.mkdir()
            match_file = source_dir / "335982.json"
            shutil.copy2(self.SAMPLE_FIXTURE, match_file)

            def _make_manifest(item_overrides: dict[str, object], failure_overrides: dict[str, object] | None = None) -> Path:
                failure = {
                    "run_id": "run1",
                    "error_type": "TimeoutError",
                    "error_category": "transient",
                    "retryable": False,
                    "error_code": None,
                    "error_message": "timeout",
                    "sha256": None,
                }
                if failure_overrides:
                    failure.update(failure_overrides)

                item: dict[str, object] = {
                    "file": "335982.json",
                    "path": str(match_file),
                    "source_id": "335982",
                    "sha256": None,
                    "origin_run_id": "run1",
                    "last_run_id": "run1",
                    "attempts": 1,
                    "error_type": "TimeoutError",
                    "error_category": "transient",
                    "retryable": False,
                    "error_code": None,
                    "error_message": "timeout",
                    "original_failure": failure,
                    "latest_failure": dict(failure),
                }
                item.update(item_overrides)
                manifest_file = tmp_path / "invalid_manifest.json"
                manifest_file.write_text(
                    json.dumps(
                        {
                            "schema_version": REPORT_SCHEMA_VERSION,
                            "artifact_type": "retry_manifest",
                            "origin_run_id": "run1",
                            "last_run_id": "run1",
                            "created_at": "2026-12-14T00:00:00.000Z",
                            "source_directory": str(source_dir),
                            "items": [item],
                        }
                    ),
                    encoding="utf-8",
                )
                return manifest_file

            invalid_cases: list[tuple[dict[str, object], dict[str, object] | None]] = [
                ({"retryable": "false"}, None),
                ({"retryable": 1}, None),
                ({"attempts": 0}, None),
                ({"attempts": -2}, None),
                ({"attempts": True}, None),
                ({"sha256": 12345}, None),
                ({}, {"retryable": "false"}),
            ]

            for item_ov, fail_ov in invalid_cases:
                manifest_path = _make_manifest(item_ov, fail_ov)
                out, err = io.StringIO(), io.StringIO()
                code = bulk_import_cli.main(
                    ["--from-manifest", str(manifest_path)],
                    session_factory=self._counting_session_factory,
                    stdout=out,
                    stderr=err,
                )
                self.assertEqual(code, 2)
                self.assertIn("ERROR:", err.getvalue())

        self.assertEqual(len(self.created_proxies), 0)

    def test_credential_redaction_for_quoted_unquoted_and_empty_user_uris(
        self,
    ) -> None:
        secrets = [
            "s1ngle_secret!",
            "d0uble secret!",
            "tok_secret_value",
            "unquoted_secret_val",
            "empty_user_secret",
        ]
        raw_message = (
            "Auth error host=db.local "
            "password='s1ngle_secret!' "
            'pwd="d0uble secret!" '
            'token="tok_secret_value" '
            "password=unquoted_secret_val "
            "postgresql://:empty_user_secret@db.internal:5432/cricstatx"
        )
        detail = classify_exception(
            OperationalError("CONNECT", {}, Exception(raw_message))
        )
        for secret in secrets:
            self.assertNotIn(secret, detail.message)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            shutil.copy2(self.SAMPLE_FIXTURE, data_dir / "335982.json")

            report_path = tmp_path / "report.json"
            manifest_path = tmp_path / "manifest.json"

            def _raise_with_secrets(_svc, _path):
                raise OperationalError("CONNECT", {}, Exception(raw_message))

            with patch.object(
                ImportService,
                "import_match_with_result",
                _raise_with_secrets,
            ):
                code = bulk_import_cli.main(
                    [
                        str(data_dir),
                        "--report-json",
                        str(report_path),
                        "--retry-manifest",
                        str(manifest_path),
                    ],
                    session_factory=self._counting_session_factory,
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                )

            self.assertEqual(code, 1)
            report_text = report_path.read_text(encoding="utf-8")
            manifest_text = manifest_path.read_text(encoding="utf-8")
            for secret in secrets:
                self.assertNotIn(secret, report_text)
                self.assertNotIn(secret, manifest_text)

    def test_manifest_source_directory_unreadable_preflight_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            source_dir = tmp_path / "dataset"
            source_dir.mkdir()
            manifest_file = tmp_path / "retry.json"
            manifest_file.write_text(
                json.dumps(
                    {
                        "schema_version": REPORT_SCHEMA_VERSION,
                        "artifact_type": "retry_manifest",
                        "origin_run_id": "run1",
                        "last_run_id": "run1",
                        "created_at": "2026-12-14T00:00:00.000Z",
                        "source_directory": str(source_dir),
                        "items": [],
                    }
                ),
                encoding="utf-8",
            )

            out, err = io.StringIO(), io.StringIO()
            with patch.object(
                Path,
                "iterdir",
                side_effect=PermissionError("Source root cannot be listed"),
            ):
                code = bulk_import_cli.main(
                    ["--from-manifest", str(manifest_file)],
                    session_factory=self._counting_session_factory,
                    stdout=out,
                    stderr=err,
                )

        self.assertEqual(code, 2)
        self.assertIn("Source root cannot be listed", err.getvalue())
        self.assertEqual(len(self.created_proxies), 0)

    def test_keyboard_interrupt_during_preflight_and_artifact_persistence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            shutil.copy2(self.SAMPLE_FIXTURE, data_dir / "335982.json")
            manifest_file = tmp_path / "retry.json"
            manifest_file.write_text("{}", encoding="utf-8")

            # 1. Interrupt during directory preflight.
            out_d, err_d = io.StringIO(), io.StringIO()
            with patch.object(
                bulk_import_cli,
                "validate_input_directory",
                side_effect=KeyboardInterrupt(),
            ):
                code_d = bulk_import_cli.main(
                    [str(data_dir)],
                    session_factory=self._counting_session_factory,
                    stdout=out_d,
                    stderr=err_d,
                )
            self.assertEqual(code_d, 130)
            self.assertIn("interrupted", err_d.getvalue().lower())
            self.assertEqual(len(self.created_proxies), 0)

            # 2. Interrupt during manifest preflight.
            out_m, err_m = io.StringIO(), io.StringIO()
            with patch.object(
                bulk_import_cli,
                "load_retry_manifest",
                side_effect=KeyboardInterrupt(),
            ):
                code_m = bulk_import_cli.main(
                    ["--from-manifest", str(manifest_file)],
                    session_factory=self._counting_session_factory,
                    stdout=out_m,
                    stderr=err_m,
                )
            self.assertEqual(code_m, 130)
            self.assertIn("interrupted", err_m.getvalue().lower())

            # 3. Interrupt during post-run report persistence; committed import preserved.
            report_path = tmp_path / "report.json"
            out_p, err_p = io.StringIO(), io.StringIO()
            with patch.object(
                bulk_import_cli,
                "write_json_atomic",
                side_effect=KeyboardInterrupt(),
            ):
                code_p = bulk_import_cli.main(
                    [str(data_dir), "--report-json", str(report_path)],
                    session_factory=self._counting_session_factory,
                    stdout=out_p,
                    stderr=err_p,
                )
            self.assertEqual(code_p, 130)
            self.assertIn("interrupted", err_p.getvalue().lower())
            self.assertEqual(self.created_proxies[0].commits, 1)

        with self.SessionFactory() as verify_session:
            self.assertEqual(
                list(verify_session.scalars(select(Match.source_id))),
                ["335982"],
            )


if __name__ == "__main__":
    unittest.main()
