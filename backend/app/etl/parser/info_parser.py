from typing import Any

from app.etl.constants.cricsheet_fields import (
    GENDER,
    MATCH_TYPE,
    TEAMS,
)
from app.etl.dto.info import Info


class InfoParser:
    """
    Parses the match information section.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Info:

        return Info(
            match_type=data[MATCH_TYPE],
            gender=data[GENDER],
            teams=tuple(data[TEAMS]),
        )