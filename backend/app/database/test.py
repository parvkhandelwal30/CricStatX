from sqlalchemy import text

from app.database.session import SessionLocal


def main() -> None:

    print("=" * 70)
    print("DATABASE CONNECTION TEST")
    print("=" * 70)

    session = SessionLocal()

    try:
        result = session.execute(text("SELECT 1"))

        print(f"Result : {result.scalar()}")

        print()
        print("✓ Database connection successful.")

    finally:
        session.close()

    print("=" * 70)
    print("TEST PASSED")
    print("=" * 70)


if __name__ == "__main__":
    main()
    