from dataclasses import dataclass

from app.etl.dto.over import Over


@dataclass(slots=True, frozen=True)
class Innings:
    """
    Represents one innings in a cricket match.
    """

    team: str

    overs: tuple[Over, ...]

    is_super_over: bool = False