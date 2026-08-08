from datetime import date
from typing import Any

from app.etl.constants.cricsheet_fields import (
    CITY,
    DATES,
    EVENT,
    GENDER,
    MATCH_TYPE,
    OFFICIALS,
    OUTCOME,
    PLAYER_OF_MATCH,
    REGISTRY,
    SEASON,
    TEAMS,
    TOSS,
    VENUE,
)
from app.etl.dto.info import Info
from app.etl.parser.event_parser import EventParser
from app.etl.parser.officials_parser import OfficialsParser
from app.etl.parser.outcome_parser import OutcomeParser
from app.etl.parser.player_of_match_parser import PlayerOfMatchParser
from app.etl.parser.registry_parser import RegistryParser
from app.etl.parser.toss_parser import TossParser


class InfoParser:
    """
    Parses the 'info' section of a Cricsheet match.
    """

    def __init__(self) -> None:
        self.event_parser = EventParser()
        self.officials_parser = OfficialsParser()
        self.outcome_parser = OutcomeParser()
        self.registry_parser = RegistryParser()
        self.toss_parser = TossParser()
        self.player_of_match_parser = PlayerOfMatchParser()

    def parse(
        self,
        data: dict[str, Any],
    ) -> Info:
        """
        Parse the match information section.
        """

        return Info(
            match_type=data[MATCH_TYPE],
            gender=data[GENDER],
            season=data[SEASON],
            dates=tuple(
                date.fromisoformat(match_date)
                for match_date in data[DATES]
            ),
            teams=tuple(data[TEAMS]),
            event=(
                self.event_parser.parse(data[EVENT])
                if EVENT in data
                else None
            ),
            venue=data.get(VENUE),
            city=data.get(CITY),
            officials=(
                self.officials_parser.parse(data[OFFICIALS])
                if OFFICIALS in data
                else None
            ),
            registry=(
                self.registry_parser.parse(data[REGISTRY])
                if REGISTRY in data
                else None
            ),
            outcome=(
                self.outcome_parser.parse(data[OUTCOME])
                if OUTCOME in data
                else None
            ),
            toss=(
                self.toss_parser.parse(data[TOSS])
                if TOSS in data
                else None
            ),
            player_of_match=(
                self.player_of_match_parser.parse(
                    {
                        PLAYER_OF_MATCH: data[PLAYER_OF_MATCH],
                    }
                )
                if PLAYER_OF_MATCH in data
                else None
            ),
        )