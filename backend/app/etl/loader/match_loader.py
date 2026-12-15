from __future__ import annotations

from pathlib import Path

from app.database.models.match import Match
from app.etl.context import ETLContext
from app.etl.models.import_report import ImportResult, ImportStatus
from app.etl.parser.match_parser import MatchParser
from app.etl.readers.reader_factory import MatchReaderFactory
from app.etl.transformers.innings_transformer import InningsTransformer
from app.etl.transformers.match_transformer import MatchTransformer
from app.etl.validators.match_validator import MatchValidator


class MatchLoader:
    """
    Loads a single Cricsheet match.

    The loader coordinates the match ingestion pipeline:

        Read → Parse → Validate → Transform → Persist

    MatchLoader does not manage database transactions.
    Transaction ownership belongs to ImportService.
    """

    def __init__(
        self,
        context: ETLContext,
    ) -> None:
        self._context = context
        self._validator = MatchValidator()

    def load_with_result(
        self,
        path: Path,
    ) -> ImportResult:
        """
        Load a single match and return an explicit ``ImportResult``
        indicating whether the match was newly imported or skipped.

        Existing matches identified by ``source_id`` return
        ``ImportStatus.SKIPPED`` without reading, parsing, or transforming.
        """

        source_id = path.stem

        existing_match = (
            self._context.matches.get_by_source_id(
                source_id,
            )
        )

        if existing_match is not None:
            return ImportResult(
                status=ImportStatus.SKIPPED,
                match=existing_match,
            )

        match = self._load_new_match(
            path,
            source_id=source_id,
        )

        return ImportResult(
            status=ImportStatus.IMPORTED,
            match=match,
        )

    def load(
        self,
        path: Path,
    ) -> Match:
        """
        Load a single match from a supported Cricsheet file.

        The appropriate reader is selected through
        MatchReaderFactory based on the file extension.

        Existing matches are identified by source_id
        and returned without creating duplicates.

        Args:
            path:
                Path to the Cricsheet match file.

        Returns:
            The persisted Match model.
        """

        return self.load_with_result(path).match

    def _load_new_match(
        self,
        path: Path,
        *,
        source_id: str,
    ) -> Match:
        """
        Read, parse, validate, transform, and stage a match whose
        ``source_id`` has already been checked against the database.
        """

        # -----------------------------------------------------
        # Read source document
        # -----------------------------------------------------

        reader = MatchReaderFactory.get_reader(
            path,
        )

        document = reader.read(
            path,
        )

        # -----------------------------------------------------
        # Parse
        # -----------------------------------------------------

        dto = MatchParser().parse(
            document,
            source_id=source_id,
        )

        # -----------------------------------------------------
        # Validate
        # -----------------------------------------------------

        self._validator.validate(
            dto,
        )

        # -----------------------------------------------------
        # Transform
        # -----------------------------------------------------

        match_transformer = MatchTransformer(
            self._context,
        )

        innings_transformer = InningsTransformer(
            self._context,
        )

        match = match_transformer.transform(
            dto,
        )

        innings = []

        for index, innings_dto in enumerate(
            dto.innings,
            start=1,
        ):
            innings.append(
                innings_transformer.transform(
                    innings_dto,
                    match,
                    index,
                )
            )

        match.innings = innings

        # -----------------------------------------------------
        # Persist
        # -----------------------------------------------------

        match = self._context.matches.get_or_create(
            match,
            check_database=False,
        )

        return match