from dataclasses import dataclass

from app.database.enums import DismissalKind
from app.etl.dto.fielder import Fielder
from app.etl.dto.player_reference import PlayerReference

@dataclass(slots=True, frozen=True)
class Wicket:
    """
    Represents a wicket on a delivery.
    """

    player_out: PlayerReference

    dismissal_kind: DismissalKind

    is_bowler_wicket: bool

    fielders: tuple[Fielder, ...] = ()