from typing import Any

from app.etl.constants.cricsheet_fields import PEOPLE
from app.etl.dto.registry import Registry


class RegistryParser:
    """
    Parses the registry section.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Registry:

        return Registry(
            people=data.get(PEOPLE, {}),
        )