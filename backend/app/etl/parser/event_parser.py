from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    GROUP,
    MATCH_NUMBER,
    NAME,
    STAGE,
)
from app.etl.dto.event import Event


class EventParser:
    """
    Parses the event section of a Cricsheet match.

    EventParser is responsible only for converting the raw
    Cricsheet event dictionary into the internal Event DTO.

    It does not perform validation, transformation, database
    operations, or persistence.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Event:
        """
        Parse the Cricsheet event section.

        Args:
            data:
                Raw Cricsheet event dictionary.

        Returns:
            Parsed Event DTO.

        Raises:
            KeyError:
                If the required event name is missing.
        """

        return Event(
            name=data[NAME],
            match_number=data.get(MATCH_NUMBER),
            stage=data.get(STAGE),
            group=data.get(GROUP),
        )