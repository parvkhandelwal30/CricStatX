from dataclasses import dataclass
from datetime import date

from app.etl.dto.event import Event
from app.etl.dto.officials import Officials
from app.etl.dto.outcome import Outcome
from app.etl.dto.player_of_match import PlayerOfMatch
from app.etl.dto.registry import Registry
from app.etl.dto.toss import Toss


@dataclass(slots=True, frozen=True)
class Info:
    """
    Represents the 'info' section of a Cricsheet match.
    """

    match_type: str
    gender: str
    season: str
    dates: tuple[date, ...]

    teams: tuple[str, str]

    event: Event | None = None
    venue: str | None = None
    city: str | None = None
    officials: Officials | None = None
    registry: Registry | None = None
    outcome: Outcome | None = None
    toss: Toss | None = None
    player_of_match: PlayerOfMatch | None = None