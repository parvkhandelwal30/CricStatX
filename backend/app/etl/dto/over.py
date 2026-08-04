from dataclasses import dataclass

from app.etl.dto.delivery import Delivery


@dataclass(slots=True, frozen=True)
class Over:
    """
    Represents a single over in an innings.
    """

    over_number: int

    deliveries: tuple[Delivery, ...]