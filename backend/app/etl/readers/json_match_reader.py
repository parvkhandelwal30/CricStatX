from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.etl.logging.logger import logger
from app.etl.readers.base_match_reader import BaseMatchReader


class JsonMatchReader(BaseMatchReader):
    """
    Reads a Cricsheet JSON file and returns its structured
    source document.

    This reader is responsible only for file reading and
    JSON deserialization. Cricket-specific validation and
    transformation are handled by later ETL stages.
    """

    def read(
        self,
        file_path: Path,
    ) -> dict[str, Any]:
        """
        Read and deserialize a JSON match file.

        Args:
            file_path:
                Path to the JSON match file.

        Returns:
            Parsed JSON document as a dictionary.

        Raises:
            FileNotFoundError:
                If the file does not exist.

            OSError:
                If the file cannot be opened or read.

            json.JSONDecodeError:
                If the file contains invalid JSON.

            ValueError:
                If the JSON document root is not an object.
        """

        logger.info(
            "Reading JSON file: %s",
            file_path,
        )

        with file_path.open(
            mode="r",
            encoding="utf-8",
        ) as file:
            document = json.load(file)

        if not isinstance(
            document,
            dict,
        ):
            raise ValueError(
                "Invalid JSON match document: "
                f"expected an object at the root, "
                f"got {type(document).__name__} "
                f"for file: {file_path}"
            )

        logger.info(
            "JSON file loaded successfully: %s",
            file_path,
        )

        return document