from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class PlayerReference:
    """
    Lightweight reference to a player extracted from the source data.

    This object contains only the information available during parsing.
    It is resolved to a database Player entity during the transformation stage.
    """

    name: str
    source_id: str | None = None