from typing import Any

from app.etl.dto.extras import Extras


class ExtrasParser:
    """
    Parses delivery extras.
    """

    def parse(
        self,
        data: dict[str, Any] | None,
    ) -> Extras:

        if data is None:
            return Extras()

        return Extras(
            byes=data.get("byes", 0),
            legbyes=data.get("legbyes", 0),
            wides=data.get("wides", 0),
            noballs=data.get("noballs", 0),
            penalty=data.get("penalty", 0),
        )