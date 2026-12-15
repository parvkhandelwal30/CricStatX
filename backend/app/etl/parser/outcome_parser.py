from __future__ import annotations

from typing import Any

from app.database.enums import MatchResult, OutcomeMethod
from app.etl.constants.cricsheet_fields import (
    BY,
    ELIMINATOR,
    METHOD,
    RESULT,
    WINNER,
)
from app.etl.dto.outcome import Outcome


class OutcomeParser:
    """
    Parses the outcome section of a Cricsheet match.

    OutcomeParser converts the raw Cricsheet outcome dictionary
    into the internal Outcome DTO.

    It does not validate cricket data, resolve database entities,
    or persist anything.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Outcome:
        """
        Parse the Cricsheet outcome section.

        Args:
            data:
                Raw Cricsheet outcome dictionary.

        Returns:
            Parsed Outcome DTO.

        Raises:
            ValueError:
                If the result or method value is not supported
                by the corresponding database enum.
        """

        result = None

        if RESULT in data:
            result = MatchResult(
                data[RESULT],
            )

        method = None

        if METHOD in data:
            method = OutcomeMethod(
                data[METHOD],
            )

        runs = None
        wickets = None

        by = data.get(BY)

        if isinstance(by, dict):
            runs = by.get("runs")
            wickets = by.get("wickets")

        winner = data.get(WINNER)
        if winner is not None and not isinstance(winner, str):
            raise ValueError("Outcome winner must be a string.")

        eliminator = data.get(ELIMINATOR)
        if eliminator is not None and not isinstance(eliminator, str):
            raise ValueError("Outcome eliminator must be a string.")

        return Outcome(
            winner=winner,
            result=result,
            runs=runs,
            wickets=wickets,
            method=method,
            eliminator=eliminator,
        )