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
    Parses wicket information from a delivery.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> Wicket:

        dismissal_kind = DismissalKind(data[KIND])

        fielders = tuple(
            Fielder(
                player=PlayerReference(
                    name=fielder[NAME],
                )
            )
            for fielder in data.get(FIELDERS, [])
        )

        return Wicket(
            player_out=PlayerReference(
                name=data[PLAYER_OUT],
            ),
            dismissal_kind=dismissal_kind,
            is_bowler_wicket=dismissal_kind.is_bowler_wicket,
            fielders=fielders,
        )