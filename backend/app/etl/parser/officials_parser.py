from typing import Any

from app.etl.constants.cricsheet_fields import (
    MATCH_REFEREES,
    RESERVE_UMPIRES,
    TV_UMPIRES,
    UMPIRES,
)
from app.etl.dto.officials import Officials


class OfficialsParser:
    """
    Parses match officials.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Officials:

        return Officials(
            umpires=tuple(data.get(UMPIRES, [])),
            tv_umpires=tuple(data.get(TV_UMPIRES, [])),
            reserve_umpires=tuple(data.get(RESERVE_UMPIRES, [])),
            match_referees=tuple(data.get(MATCH_REFEREES, [])),
        )