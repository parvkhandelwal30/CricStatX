from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.etl.context import ETLContext


def main() -> None:

    print("=" * 70)
    print("ETL CONTEXT TEST")
    print("=" * 70)

    session: Session = SessionLocal()

    try:

        context = ETLContext(session)

        print("Checking repositories...")

        assert context.leagues is not None
        assert context.seasons is not None
        assert context.teams is not None
        assert context.players is not None
        assert context.venues is not None
        assert context.matches is not None
        assert context.innings is not None

        print("✓ Repository initialization passed")

        print("Checking shared session...")

        assert context.leagues.session is session
        assert context.seasons.session is session
        assert context.teams.session is session
        assert context.players.session is session
        assert context.venues.session is session
        assert context.matches.session is session
        assert context.innings.session is session

        print("✓ Shared session passed")

        print("Checking logger...")

        assert context.logger is not None

        print("✓ Logger passed")

        print()

        print("=" * 70)
        print("ETL CONTEXT PASSED")
        print("=" * 70)

    finally:

        session.close()


if __name__ == "__main__":
    main()