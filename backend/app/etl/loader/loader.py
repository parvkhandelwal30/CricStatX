from pathlib import Path

from app.database.session import SessionLocal

from app.etl.context import ETLContext
from app.etl.loader.match_loader import MatchLoader


def main() -> None:
    """
    Load a single Cricsheet match into the database.
    """

    with SessionLocal() as session:

        context = ETLContext(session)

        loader = MatchLoader(
            context,
        )

        match = loader.load(
            Path("../data/sample_match.json"),
        )

        session.add(match)
        session.commit()

        print()
        print("✅ Match imported successfully.")
    
if __name__ == "__main__":
    main()