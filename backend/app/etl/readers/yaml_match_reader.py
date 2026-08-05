from pathlib import Path
from typing import Any

import yaml

from app.etl.logging.logger import logger
from app.etl.readers.base_match_reader import BaseMatchReader


class YamlMatchReader(BaseMatchReader):
    """
    Reads a Cricsheet YAML file and returns the parsed document.
    """

    def read(
        self,
        file_path: Path,
    ) -> dict[str, Any]:
        """
        Read and parse a YAML match file.

        Args:
            file_path: Path to the YAML match file.

        Returns:
            Parsed YAML document as a dictionary.
        """

        logger.info("Reading YAML file: %s", file_path)

        with file_path.open(
            mode="r",
            encoding="utf-8",
        ) as file:
            document = yaml.safe_load(file)

        logger.info("YAML file loaded successfully.")

        return document