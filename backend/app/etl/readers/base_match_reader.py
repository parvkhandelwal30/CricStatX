from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class BaseMatchReader(ABC):
    """
    Abstract interface for source-file readers.

    A match reader is responsible only for reading a supported
    Cricsheet source file and returning its structured source
    document.

    Readers do not perform validation, transformation, database
    operations, or business-logic processing.
    """

    @abstractmethod
    def read(
        self,
        file_path: Path,
    ) -> dict[str, Any]:
        """
        Read a match source file.

        Args:
            file_path:
                Path to the source match file.

        Returns:
            The structured source document as a dictionary.

        Raises:
            FileNotFoundError:
                If the specified file does not exist.

            OSError:
                If the file cannot be opened or read.

            Exception:
                Concrete readers may raise a format-specific
                parsing exception when the source document is
                malformed.
        """
        raise NotImplementedError