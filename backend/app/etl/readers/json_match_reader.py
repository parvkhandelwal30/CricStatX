import json
from pathlib import Path
from typing import Any

from app.etl.logging.logger import logger
from app.etl.readers.base_match_reader import BaseMatchReader


class JsonMatchReader(BaseMatchReader):
    """
    Reads a Cricsheet JSON file and returns the parsed document.
    """

    def read(
        self,
        file_path: Path,
    ) -> dict[str, Any]:
        """
        Read and parse a JSON match file.

        Args:
            file_path: Path to the JSON match file.

        Returns:
            Parsed JSON document as a dictionary.

        Raises:
            FileNotFoundError:
                If the file does not exist.

            json.JSONDecodeError:
                If the JSON file is invalid.
        """

        logger.info("Reading JSON file: %s", file_path)

        with file_path.open(
            mode="r",
            encoding="utf-8",
        ) as file:
            document = json.load(file)

        logger.info("JSON file loaded successfully.")

        return document