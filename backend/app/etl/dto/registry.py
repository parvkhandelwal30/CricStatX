from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Registry:
    """
    Represents the Cricsheet player registry.
    """

    people: dict[str, str]