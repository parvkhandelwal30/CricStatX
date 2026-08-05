from pathlib import Path

from app.etl.readers.base_match_reader import BaseMatchReader
from app.etl.readers.json_match_reader import JsonMatchReader
from app.etl.readers.yaml_match_reader import YamlMatchReader


class MatchReaderFactory:
    """
    Factory for creating the appropriate match reader based on
    the file extension.
    """

    _READERS: dict[str, type[BaseMatchReader]] = {
        ".json": JsonMatchReader,
        ".yaml": YamlMatchReader,
        ".yml": YamlMatchReader,
    }

    @classmethod
    def get_reader(
        cls,
        file_path: Path,
    ) -> BaseMatchReader:
        """
        Return a reader suitable for the given file.

        Args:
            file_path: Path to the match file.

        Returns:
            An instance of BaseMatchReader.

        Raises:
            ValueError:
                If the file extension is unsupported.
        """

        extension = file_path.suffix.lower()

        reader = cls._READERS.get(extension)

        if reader is None:
            raise ValueError(
                f"Unsupported match file format: {extension}"
            )

        return reader()