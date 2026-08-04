from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class Meta:
    """
    Metadata describing the source document.
    """

    data_version: str
    created: str
    revision: int