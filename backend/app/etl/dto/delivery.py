from dataclasses import dataclass

from app.etl.dto.extras import Extras
from app.etl.dto.player_reference import PlayerReference
from app.etl.dto.runs import Runs
from app.etl.dto.wicket import Wicket


@dataclass(slots=True, frozen=True)
class Delivery:
    """
    Represents a single legal or illegal delivery.
    """

    over_number: int

    ball_number: int

    batter: PlayerReference

    bowler: PlayerReference

    non_striker: PlayerReference

    runs: Runs

    extras: Extras

    wicket: Wicket | None = None