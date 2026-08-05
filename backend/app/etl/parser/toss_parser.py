from typing import Any

from app.database.enums import TossDecision
from app.etl.constants.cricsheet_fields import (
    DECISION,
    WINNER,
)
from app.etl.dto.toss import Toss


class TossParser:
    """
    Parses the toss section of a Cricsheet match.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Toss:

        return Toss(
            winner=data[WINNER],
            decision=TossDecision(data[DECISION]),
        )