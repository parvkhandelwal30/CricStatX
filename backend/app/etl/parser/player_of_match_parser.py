from __future__ import annotations

from typing import Any

from app.etl.constants.cricsheet_fields import PLAYER_OF_MATCH
from app.etl.dto.player_of_match import PlayerOfMatch


class PlayerOfMatchParser:
    """
    Parses the player-of-the-match section of a Cricsheet match.

    PlayerOfMatchParser converts the raw Cricsheet player-of-match
    value into the internal PlayerOfMatch DTO.

    It does not perform validation, player resolution,
    database operations, or persistence.
    """

    def parse(
        self,
        data: dict[str, Any],
    ) -> PlayerOfMatch:
        """
        Parse the player-of-the-match section.

        Args:
            data:
                Raw Cricsheet player-of-match dictionary.

        Returns:
            Parsed PlayerOfMatch DTO.
        """

        return PlayerOfMatch(
            players=tuple(
                data.get(
                    PLAYER_OF_MATCH,
                    [],
                )
            ),
        )