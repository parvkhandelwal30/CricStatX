from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Event:
    """
    Represents the event or tournament information.
    """

    name: str

    match_number: int | None = None

    stage: str | None = None

    group: str | None = None