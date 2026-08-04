from pathlib import Path
import argparse

from app.etl.services.import_services import ImportService


def parse_arguments() -> argparse.Namespace:
    """
    Parse command-line arguments.
    """

    parser = argparse.ArgumentParser(
        prog="cricstatx-etl",
        description="Import a single Cricsheet YAML match into CricStatX.",
    )

    parser.add_argument(
        "file",
        type=Path,
        help="Path to the Cricsheet YAML file.",
    )

    return parser.parse_args()


def main() -> None:
    """
    ETL entry point.
    """

    args = parse_arguments()

    service = ImportService()

    service.import_match(args.file)


if __name__ == "__main__":
    main()