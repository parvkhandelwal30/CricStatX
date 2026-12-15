from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from app.etl.logging.logger import logger
from app.etl.readers.base_match_reader import BaseMatchReader


class YamlMatchReader(BaseMatchReader):
    """
    Reads a Cricsheet YAML file and returns its structured
    source document.

    This reader is responsible only for file reading and
    YAML deserialization. Cricket-specific validation and
    transformation are handled by later ETL stages.
    """

    def read(
        self,
        file_path: Path,
    ) -> dict[str, Any]:
        """
        Read and deserialize a YAML match file.

        Args:
            file_path:
                Path to the YAML match file.

        Returns:
            Parsed YAML document as a dictionary.

        Raises:
            FileNotFoundError:
                If the file does not exist.

            OSError:
                If the file cannot be opened or read.

            yaml.YAMLError:
                If the file contains invalid YAML.

            ValueError:
                If the YAML document root is not an object.
        """

        logger.info(
            "Reading YAML file: %s",
            file_path,
        )

        with file_path.open(
            mode="r",
            encoding="utf-8",
        ) as file:
            document = yaml.safe_load(file)

        if not isinstance(
            document,
            dict,
        ):
            raise ValueError(
                "Invalid YAML match document: "
                f"expected an object at the root, "
                f"got {type(document).__name__} "
                f"for file: {file_path}"
            )

        logger.info(
            "YAML file loaded successfully: %s",
            file_path,
        )

        return document