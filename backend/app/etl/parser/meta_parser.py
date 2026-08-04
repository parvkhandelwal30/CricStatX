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
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Meta:

        return Meta(
            data_version=data[DATA_VERSION],
            created=data[CREATED],
            revision=data[REVISION],
        )