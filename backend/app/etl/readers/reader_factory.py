from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from app.etl.readers.base_match_reader import BaseMatchReader
from app.etl.readers.json_match_reader import JsonMatchReader
from app.etl.readers.yaml_match_reader import YamlMatchReader


class MatchReaderFactory:
    """
    Factory for selecting the appropriate match reader
    based on the source file extension.

    The factory is responsible only for reader selection.
    It does not read, parse, validate, transform, or persist
    match data.
    """

    _READERS: Mapping[str, type[BaseMatchReader]] = MappingProxyType(
        {
            ".json": JsonMatchReader,
            ".yaml": YamlMatchReader,
            ".yml": YamlMatchReader,
        }
    )

    @classmethod
    def get_reader(
        cls,
        file_path: Path,
    ) -> BaseMatchReader:
        """
        Return the appropriate reader for a match file.

        File extensions are matched case-insensitively.

        Args:
            file_path:
                Path to the match file.

        Returns:
            An instance of the appropriate BaseMatchReader.

        Raises:
            ValueError:
                If the file extension is unsupported.
        """

        extension = file_path.suffix.lower()

        reader_class = cls._READERS.get(
            extension,
        )

        if reader_class is None:
            raise ValueError(
                f"Unsupported match file format "
                f"'{extension}' for file: {file_path}"
            )

        return reader_class()