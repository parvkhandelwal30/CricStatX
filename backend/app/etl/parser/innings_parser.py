from typing import Any

from app.etl.constants.cricsheet_fields import (
    OVERS,
    TEAM,
)
from app.etl.dto.innings import Innings
from app.etl.parser.over_parser import OverParser


class InningsParser:
    """
    Parses a single innings from a Cricsheet match.
    """

    def __init__(self) -> None:
        self.over_parser = OverParser()

    def parse(
        self,
        data: dict[str, Any],
    ) -> Innings:

        overs = tuple(
            self.over_parser.parse(over)
            for over in data[OVERS]
        )

        return Innings(
            team=data[TEAM],
            overs=overs,
        )