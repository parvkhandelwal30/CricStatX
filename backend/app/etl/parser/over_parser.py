from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import (
    DELIVERIES,
    OVER,
)
from app.etl.dto.over import Over
from app.etl.parser.delivery_parser import DeliveryParser


class OverParser:
    """
    Parses a single over from a Cricsheet innings.

    OverParser extracts the over number and delegates each
    delivery to DeliveryParser.

    It does not validate cricket data, resolve database entities,
    transform values, or persist anything.
    """

    def __init__(self) -> None:
        self.delivery_parser = DeliveryParser()

    def parse(
        self,
        data: dict[str, Any],
        registry: dict[str, str],
    ) -> Over:
        """
        Parse a Cricsheet over.

        Args:
            data:
                Raw Cricsheet over dictionary.

            registry:
                Mapping of player names to their Cricsheet source IDs.

        Returns:
            Parsed Over DTO.

        Raises:
            KeyError:
                If the required over number or deliveries field
                is missing.
        """

        over_number = data[OVER]

        deliveries = tuple(
            self.delivery_parser.parse(
                over_number=over_number,
                ball_number=index + 1,
                data=delivery,
                registry=registry,
            )
            for index, delivery in enumerate(
                data[DELIVERIES]
            )
        )

        return Over(
            over_number=over_number,
            deliveries=deliveries,
        )