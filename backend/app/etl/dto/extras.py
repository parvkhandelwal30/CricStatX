from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Extras:
    """
    Extra runs awarded on a delivery.

    All fields are optional because a delivery may
    contain none or only one type of extra.
    """

    byes: int = 0
    legbyes: int = 0
    wides: int = 0
    noballs: int = 0
    penalty: int = 0