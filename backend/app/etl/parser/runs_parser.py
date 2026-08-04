from typing import Any

from app.etl.dto.runs import Runs


class RunsParser:
    """
    Parses the runs section of a delivery.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Runs:

        return Runs(
            batter=data["batter"],
            extras=data["extras"],
            total=data["total"],
        )