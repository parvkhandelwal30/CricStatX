from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    DECISION,
    WINNER,
)
from app.etl.dto.toss import Toss


class TossParser:
    """
    Parses the toss section of a Cricsheet match.

    TossParser converts the raw Cricsheet toss dictionary
    into the internal Toss DTO.

    It does not perform validation, team resolution,
    database operations, or persistence.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Toss:
        """
        Parse the Cricsheet toss section.

        Args:
            data:
                Raw Cricsheet toss dictionary.

        Returns:
            Parsed Toss DTO.

        Raises:
            KeyError:
                If the required toss winner or decision
                is missing.
        """

        return Toss(
            winner=data[WINNER],
            decision=data[DECISION],
        )