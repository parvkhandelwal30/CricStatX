from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Runs:
    """
    Runs scored from a delivery.
    """

    batter: int
    extras: int
    total: int