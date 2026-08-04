from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Info:
    """
    General information about the match.
    """

    match_type: str
    gender: str
    teams: list[str]