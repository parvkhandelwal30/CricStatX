from abc import ABC, abstractmethod
from typing import Generic, TypeVar

SourceType = TypeVar("SourceType")
TargetType = TypeVar("TargetType")


class BaseTransformer(
    ABC,
    Generic[SourceType, TargetType],
):
    """
    Base class for all ETL transformers.
    """

    @abstractmethod
    def transform(
        self,
        source: SourceType,
    ) -> TargetType:
        """
        Transform a source object into a target object.
        """
        raise NotImplementedError