from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import PEOPLE
from app.etl.dto.registry import Registry


class RegistryParser:
    """
    Parses the registry section of a Cricsheet match.

    RegistryParser converts the raw Cricsheet registry dictionary
    into the internal Registry DTO.

    It does not resolve players, perform validation, access the
    database, or persist data.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Registry:
        """
        Parse the Cricsheet registry section.

        Args:
            data:
                Raw Cricsheet registry dictionary.

        Returns:
            Parsed Registry DTO.
        """

        return Registry(
            people=data.get(
                PEOPLE,
                {},
            ),
        )
        