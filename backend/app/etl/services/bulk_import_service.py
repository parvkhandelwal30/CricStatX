from pathlib import Path

from app.etl.dto.match import Match
from app.etl.services.import_services import ImportService
from app.etl.logging.logger import logger


class BulkImportService:
    """
    Imports all supported Cricsheet match files
    from a directory.
    """

    SUPPORTED_EXTENSIONS = {
        ".json",
        ".yaml",
        ".yml",
    }

    def __init__(self) -> None:
        self.import_service = ImportService()

    def import_directory(
        self,
        directory: Path,
    ) -> list[Match]:
        """
        Import every supported match file in a directory.

        Args:
            directory:
                Directory containing Cricsheet match files.

        Returns:
            List of parsed Match DTOs.
        """

        logger.info("=" * 60)
        logger.info("Starting bulk import")
        logger.info("Directory: %s", directory)
        logger.info("=" * 60)

        matches: list[Match] = []

        files = sorted(
            file
            for file in directory.iterdir()
            if file.suffix.lower() in self.SUPPORTED_EXTENSIONS
        )

        logger.info(
            "Discovered %d supported files.",
            len(files),
        )

        for index, file in enumerate(files, start=1):

            logger.info(
                "[%d/%d] Importing %s",
                index,
                len(files),
                file.name,
            )

            try:
                match = self.import_service.import_match(file)
                matches.append(match)

            except Exception:
                logger.exception(
                    "Failed to import %s",
                    file.name,
                )

        logger.info("=" * 60)
        logger.info(
            "Bulk import completed. Imported %d/%d matches.",
            len(matches),
            len(files),
        )
        logger.info("=" * 60)

        return matches