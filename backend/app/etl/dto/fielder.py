from dataclasses import dataclass

from app.etl.dto.player_reference import PlayerReference


@dataclass(slots=True, frozen=True)
class Fielder:
    """
    Represents a fielder involved in a wicket.
    """

    player: PlayerReference