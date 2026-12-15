from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    INFO,
    INNINGS,
    META,
)
from app.etl.dto.match import Match
from app.etl.parser.info_parser import InfoParser
from app.etl.parser.innings_parser import InningsParser
from app.etl.parser.meta_parser import MetaParser


class MatchParser:
    """
    Orchestrates parsing of an entire Cricsheet match.

    MatchParser coordinates the specialized parsers for:

        Metadata
        Match information
        Innings

    The parser converts a structured Cricsheet source document
    into the internal Match DTO.

    It does not perform validation, transformation, database
    operations, or persistence.
    """

    def __init__(self) -> None:
        self._meta_parser = MetaParser()
        self._info_parser = InfoParser()
        self._innings_parser = InningsParser()

    def parse(
        self,
        document: dict[str, Any],
        source_id: str,
    ) -> Match:
        """
        Parse an entire Cricsheet match document.

        Args:
            document:
                Structured Cricsheet source document produced
                by a match reader.

            source_id:
                Stable identifier derived from the source file.

        Returns:
            Parsed Match DTO.

        Raises:
            KeyError:
                If a required top-level Cricsheet section is absent.

            ValueError:
                If a parser receives an invalid structural value.
        """

        # ---------------------------------------------------------
        # Metadata
        # ---------------------------------------------------------

        meta = self._meta_parser.parse(
            document[META],
        )

        # ---------------------------------------------------------
        # Match information
        # ---------------------------------------------------------

        info = self._info_parser.parse(
            document[INFO],
        )

        # ---------------------------------------------------------
        # Player registry
        # ---------------------------------------------------------

        registry = (
            info.registry.people
            if info.registry is not None
            else {}
        )

        # ---------------------------------------------------------
        # Innings
        # ---------------------------------------------------------

        innings = tuple(
            self._innings_parser.parse(
                data=innings_data,
                registry=registry,
            )
            for innings_data in document[INNINGS]
        )

        # ---------------------------------------------------------
        # Match DTO
        # ---------------------------------------------------------

        return Match(
            source_id=source_id,
            meta=meta,
            info=info,
            innings=innings,
        )