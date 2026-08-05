from pathlib import Path

from app.etl.dto.match import Match
from app.etl.logging.logger import logger
from app.etl.parser.match_parser import MatchParser
from app.etl.readers.reader_factory import MatchReaderFactory


class ImportService:
    """
    Coordinates the CricStatX ETL pipeline.

    The ImportService orchestrates the complete lifecycle of a match import.
    Reading, parsing, validation, transformation and persistence are
    delegated to dedicated components.
    """

    def __init__(self) -> None:
        self.parser = MatchParser()

    def import_match(
        self,
        file_path: Path,
    ) -> Match:
        """
        Import a single Cricsheet match.

        Args:
            file_path:
                Path to a Cricsheet match file.

        Returns:
            Parsed Match DTO.
        """

        logger.info("=" * 60)
        logger.info("Starting match import")
        logger.info("=" * 60)

        reader = MatchReaderFactory.get_reader(file_path)

        logger.info(
            "Selected reader: %s",
            reader.__class__.__name__,
        )

        document = reader.read(file_path)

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

        logger.info("=" * 60)
        logger.info("Match import completed successfully")
        logger.info("=" * 60)

        return match