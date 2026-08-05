from dataclasses import dataclass

from app.database.enums import TossDecision


@dataclass(slots=True, frozen=True)
class Toss:
    """
    Represents toss information.
    """

    winner: str
    decision: TossDecision