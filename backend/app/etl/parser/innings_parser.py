from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    OVERS,
    SUPER_OVER,
    TEAM,
)
from app.etl.dto.innings import Innings
from app.etl.parser.over_parser import OverParser


class InningsParser:
    """
    Parses a single innings from a Cricsheet match.

    InningsParser is responsible for extracting the batting team
    and delegating each over to OverParser.

    It does not validate cricket data, resolve database entities,
    transform values, or persist anything.
    """

    def __init__(self) -> None:
        self.over_parser = OverParser()

    def parse(
        self,
        data: dict[str, Any],
        registry: dict[str, str],
    ) -> Innings:
        """
        Parse a Cricsheet innings.

        Args:
            data:
                Raw Cricsheet innings dictionary.

            registry:
                Mapping of player names to their Cricsheet source IDs.

        Returns:
            Parsed Innings DTO.

        Raises:
            KeyError:
                If the required team or overs field is missing.
        """

        overs = tuple(
            self.over_parser.parse(
                data=over,
                registry=registry,
            )
            for over in data[OVERS]
        )

        return Innings(
            team=data[TEAM],
            overs=overs,
            is_super_over=bool(data.get(SUPER_OVER, False)),
        )