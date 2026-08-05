from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class BaseMatchReader(ABC):
    """
    Abstract base class for all match readers.

    A match reader is responsible for reading a Cricsheet match file
    (JSON, YAML, etc.) and converting it into a Python dictionary that
    can be consumed by the parser layer.
    """

    @abstractmethod
    def read(
        self,
        file_path: Path,
    ) -> dict[str, Any]:
        """
        Read a match file and return its contents as a dictionary.

        Args:
            file_path: Path to the match file.

        Returns:
            A dictionary representing the parsed match data.

        Raises:
            FileNotFoundError:
                If the specified file does not exist.

            ValueError:
                If the file cannot be parsed.
        """
        raise NotImplementedError