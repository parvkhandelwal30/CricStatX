from typing import Any

from app.etl.constants.cricsheet_fields import PLAYER_OF_MATCH
from app.etl.dto.player_of_match import PlayerOfMatch


class PlayerOfMatchParser:
    """
    Parses the player_of_match section.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> PlayerOfMatch:

        return PlayerOfMatch(
            players=tuple(data.get(PLAYER_OF_MATCH, [])),
        )   