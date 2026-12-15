from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    BATTER_RUNS,
    EXTRA_RUNS,
    TOTAL,
)
from app.etl.dto.runs import Runs


class RunsParser:
    """
    Parses the runs section of a Cricsheet delivery.

    RunsParser extracts batter runs, extra runs, and total runs
    and converts them into the internal Runs DTO.

    It does not validate cricket data, calculate derived values,
    transform database models, or persist anything.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Runs:
        """
        Parse a Cricsheet runs dictionary.

        Args:
            data:
                Raw Cricsheet runs dictionary.

        Returns:
            Parsed Runs DTO.

        Raises:
            KeyError:
                If a required runs field is missing.
        """

        return Runs(
            batter=data[BATTER_RUNS],
            extras=data[EXTRA_RUNS],
            total=data[TOTAL],
        )