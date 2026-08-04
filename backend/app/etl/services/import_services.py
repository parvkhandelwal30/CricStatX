from pathlib import Path
from typing import Any

from app.etl.logging.logger import logger
from app.etl.readers.yaml_match_reader import YamlMatchReader

from app.etl.parser.match_parser import MatchParser
from backend.app.etl.dto import match


class ImportService:
    """
    Coordinates the CricStatX ETL pipeline.

    The ImportService orchestrates the complete lifecycle of a match import.
    Individual responsibilities such as reading, parsing, validation,
    transformation, and persistence are delegated to dedicated components.
    """

    def __init__(self) -> None:
        self.reader = YamlMatchReader()
        self.parser = MatchParser()

    def import_match(
        self,
        file_path: Path,
    ) -> dict[str, Any]:
        """
        Import a single Cricsheet match.

        Args:
            file_path:
                Path to the Cricsheet YAML file.

        Returns:
            Parsed YAML document.
        """

        logger.info("=" * 60)
        logger.info("Starting match import")
        logger.info("=" * 60)

        document = self.reader.read(file_path)

        logger.info("✓ Reader stage completed")

        match = self.parser.parse(document)

        logger.info("✓ Parser stage completed")

        logger.info(
            "Match Type : %s",
            match.info.match_type,
        )

        logger.info(
            "Teams : %s vs %s",
            match.info.teams[0],
            match.info.teams[1],
        )

        return match