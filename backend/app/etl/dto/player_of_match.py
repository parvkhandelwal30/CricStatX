from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class PlayerOfMatch:
    """
    Represents the Player(s) of the Match.
    """

    players: tuple[str, ...] = ()