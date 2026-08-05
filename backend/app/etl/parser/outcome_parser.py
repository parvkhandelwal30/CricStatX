from typing import Any

from app.database.enums import MatchResult, OutcomeMethod
from app.etl.constants.cricsheet_fields import (
    BY,
    METHOD,
    RESULT,
    RUNS,
    WICKETS,
    WINNER,
)
from app.etl.dto.outcome import Outcome


class OutcomeParser:
    """
    Parses the outcome section of a Cricsheet match.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Outcome:

        by = data.get(BY, {})

        result = data.get(RESULT)
        method = data.get(METHOD)

        return Outcome(
            winner=data.get(WINNER),
            result=MatchResult(result) if result else None,
            runs=by.get(RUNS),
            wickets=by.get(WICKETS),
            method=OutcomeMethod(method) if method else None,
        )