from abc import ABC, abstractmethod
from typing import Generic, TypeVar

T = TypeVar("T")


class BaseValidator(ABC, Generic[T]):
    """
    Abstract base class for all ETL validators.

    Each validator validates a single DTO and returns a list of
    validation error messages. An empty list indicates that the
    object is valid.
    """

    @abstractmethod
    def validate(
        self,
        data: T,
    ) -> list[str]:
        """
        Validate a DTO.

        Args:
            data:
                DTO instance to validate.

        Returns:
            A list of validation error messages.
        """
        raise NotImplementedError