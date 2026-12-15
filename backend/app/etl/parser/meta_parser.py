from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    CREATED,
    DATA_VERSION,
    REVISION,
)
from app.etl.dto.meta import Meta


class MetaParser:
    """
    Parses the metadata section of a Cricsheet match.

    MetaParser is responsible only for converting the raw
    Cricsheet metadata dictionary into the internal Meta DTO.

    It does not perform validation, transformation, database
    operations, or persistence.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Meta:
        """
        Parse the Cricsheet metadata section.

        Args:
            data:
                Raw Cricsheet metadata dictionary.

        Returns:
            Parsed Meta DTO.

        Raises:
            KeyError:
                If a required metadata field is missing.
        """

        return Meta(
            data_version=data[DATA_VERSION],
            created=data[CREATED],
            revision=data[REVISION],
        )