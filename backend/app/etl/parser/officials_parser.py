from __future__ import annotations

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
    Parses the officials section of a Cricsheet match.

    OfficialsParser converts the raw Cricsheet officials
    dictionary into the internal Officials DTO.

    It does not validate officials, resolve database entities,
    or persist anything.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Officials:
        """
        Parse the Cricsheet officials section.

        Args:
            data:
                Raw Cricsheet officials dictionary.

        Returns:
            Parsed Officials DTO.

        Missing optional official categories are represented
        by empty tuples.
        """

        return Officials(
            umpires=tuple(
                data.get(
                    UMPIRES,
                    [],
                )
            ),
            tv_umpires=tuple(
                data.get(
                    TV_UMPIRES,
                    [],
                )
            ),
            reserve_umpires=tuple(
                data.get(
                    RESERVE_UMPIRES,
                    [],
                )
            ),
            match_referees=tuple(
                data.get(
                    MATCH_REFEREES,
                    [],
                )
            ),
        )