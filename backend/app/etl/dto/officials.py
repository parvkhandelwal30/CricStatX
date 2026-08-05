from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Officials:
    """
    Represents match officials.
    """

    umpires: tuple[str, ...] = ()

    tv_umpires: tuple[str, ...] = ()

    reserve_umpires: tuple[str, ...] = ()

    match_referees: tuple[str, ...] = ()