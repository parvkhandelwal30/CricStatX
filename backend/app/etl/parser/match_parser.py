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
    """

    def __init__(self) -> None:
        self.meta_parser = MetaParser()
        self.info_parser = InfoParser()
        self.innings_parser = InningsParser()

    def parse(
        self,
        document: dict[str, Any],
    ) -> Match:
        """
        Parse an entire Cricsheet match document.
        """

        meta = self.meta_parser.parse(document[META])

        info = self.info_parser.parse(document[INFO])

        innings = tuple(
            self.innings_parser.parse(inning)
            for inning in document[INNINGS]
        )

        return Match(
            meta=meta,
            info=info,
            innings=innings,
        )