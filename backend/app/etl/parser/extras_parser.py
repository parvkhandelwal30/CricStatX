from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    BYES,
    LEGBYES,
    NOBALLS,
    PENALTY,
    WIDES,
)
from app.etl.dto.extras import Extras


class ExtrasParser:
    """
    Parses the extras section of a Cricsheet delivery.

    ExtrasParser extracts the supported extras from the source
    dictionary and converts them into the internal Extras DTO.

    Missing extras are treated as zero because the extras section
    itself is optional in a Cricsheet delivery.

    It does not validate cricket data, calculate derived values,
    resolve database entities, or persist anything.
    """

    def parse(
        self,
        data: dict[str, Any] | None,
    ) -> Extras:
        """
        Parse a Cricsheet extras dictionary.

        Args:
            data:
                Raw Cricsheet extras dictionary, or None when the
                delivery contains no extras.

        Returns:
            Parsed Extras DTO with zero values for missing extras.
        """

        if data is None:
            return Extras(
                byes=0,
                legbyes=0,
                wides=0,
                noballs=0,
                penalty=0,
            )

        return Extras(
            byes=data.get(BYES, 0),
            legbyes=data.get(LEGBYES, 0),
            wides=data.get(WIDES, 0),
            noballs=data.get(NOBALLS, 0),
            penalty=data.get(PENALTY, 0),
        )