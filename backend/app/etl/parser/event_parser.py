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
    Parses the event section.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Event:

        return Event(
            name=data[NAME],
            match_number=data.get(MATCH_NUMBER),
            stage=data.get(STAGE),
            group=data.get(GROUP),
        )