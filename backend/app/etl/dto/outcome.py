from dataclasses import dataclass

from app.database.enums import MatchResult, OutcomeMethod


@dataclass(slots=True, frozen=True)
class Outcome:
    """
    Represents the outcome of a cricket match.
    """

    winner: str | None = None

    result: MatchResult | None = None

    runs: int | None = None

    wickets: int | None = None

    method: OutcomeMethod | None = None

    eliminator: str | None = None