from __future__ import annotations

from typing import Any

from app.database.enums import DismissalKind
from app.etl.constants.cricsheet_fields import (
    FIELDERS,
    KIND,
    NAME,
    PLAYER_OUT,
)
from app.etl.dto.fielder import Fielder
from app.etl.dto.player_reference import PlayerReference
from app.etl.dto.wicket import Wicket


class WicketParser:
    """
    Parses wicket information from a Cricsheet delivery.

    WicketParser converts the raw wicket dictionary into the
    internal Wicket DTO and delegates player identity handling
    to PlayerReference objects.

    It does not validate database relationships, resolve database
    entities, or persist anything.
    """

    def parse(
        self,
        data: dict[str, Any],
        registry: dict[str, str],
    ) -> Wicket:
        """
        Parse a Cricsheet wicket.

        Args:
            data:
                Raw Cricsheet wicket dictionary.

            registry:
                Mapping of player names to their Cricsheet source IDs.

        Returns:
            Parsed Wicket DTO.

        Raises:
            KeyError:
                If the required dismissal kind or player_out
                field is missing.

            ValueError:
                If the dismissal kind is not supported by the
                DismissalKind enum.
        """

        dismissal_kind = DismissalKind(
            data[KIND],
        )

        player_out_name = data[PLAYER_OUT]

        player_out = PlayerReference(
            name=player_out_name,
            source_id=registry.get(player_out_name),
        )

        fielders = tuple(
            Fielder(
                player=PlayerReference(
                    name=fielder[NAME],
                    source_id=registry.get(
                        fielder[NAME],
                    ),
                )
            )
            for fielder in data.get(
                FIELDERS,
                [],
            )
        )

        return Wicket(
            player_out=player_out,
            dismissal_kind=dismissal_kind,
            is_bowler_wicket=dismissal_kind.is_bowler_wicket,
            fielders=fielders,
        )