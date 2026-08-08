import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.base import Base
from app.etl.context import ETLContext
from app.etl.parser.match_parser import MatchParser
from app.etl.transformers.match_transformer import MatchTransformer
from app.etl.transformers.innings_transformer import InningsTransformer


def main() -> None:
    # ------------------------------------------------------------------
    # Load sample match
    # ------------------------------------------------------------------
    with open(
        "../data/sample_match.json",
        "r",
        encoding="utf-8",
    ) as file:
        document = json.load(file)

    dto = MatchParser().parse(document)

    # ------------------------------------------------------------------
    # Create in-memory database
    # ------------------------------------------------------------------
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:

        context = ETLContext(session)

        match_transformer = MatchTransformer(context)
        innings_transformer = InningsTransformer(context)

        # --------------------------------------------------------------
        # Transform Match
        # --------------------------------------------------------------
        match = match_transformer.transform(dto)

        session.add(match)
        session.flush()

        print("=" * 70)
        print("MATCH")
        print("=" * 70)

        print(f"Team 1 : {match.team1.full_name}")
        print(f"Team 2 : {match.team2.full_name}")
        print()

        # --------------------------------------------------------------
        # Transform Innings
        # --------------------------------------------------------------
        print("=" * 70)
        print("INNINGS")
        print("=" * 70)

        for index, innings_dto in enumerate(dto.innings):

            innings = innings_transformer.transform(
                innings_dto,
                match,
                index + 1,
            )

            print()
            print("-" * 70)
            print(f"Innings : {innings.innings_number}")
            print("-" * 70)

            print(f"Batting Team  : {innings.batting_team.full_name}")
            print(f"Bowling Team  : {innings.bowling_team.full_name}")
            print(f"Runs          : {innings.runs}")
            print(f"Wickets       : {innings.wickets}")
            print(f"Balls         : {innings.balls}")
            print(f"Deliveries    : {len(innings.deliveries)}")

            # ----------------------------------------------------------
            # Find first wicket delivery
            # ----------------------------------------------------------
            wicket_delivery = None

            for delivery in innings.deliveries:
                if delivery.wickets:
                    wicket_delivery = delivery
                    break

            if wicket_delivery is None:
                print("\nNo wickets found in this innings.")
                continue

            print()
            print("FIRST WICKET DELIVERY")
            print("-" * 70)

            print(f"Over          : {wicket_delivery.over_number}")
            print(f"Ball          : {wicket_delivery.ball_in_over}")
            print(f"Batter        : {wicket_delivery.batter.full_name}")
            print(f"Bowler        : {wicket_delivery.bowler.full_name}")
            print(f"Non Striker   : {wicket_delivery.non_striker.full_name}")
            print(f"Runs          : {wicket_delivery.total_runs}")
            print(f"Legal Ball    : {wicket_delivery.is_legal_delivery}")

            print()

            print("WICKETS")
            print("-" * 70)

            for wicket in wicket_delivery.wickets:

                print(f"Player Out      : {wicket.player_out.full_name}")
                print(f"Dismissal Kind  : {wicket.dismissal_kind}")
                print(f"Bowler Wicket   : {wicket.is_bowler_wicket}")

                if wicket.fielders:
                    print("Fielders:")

                    for fielder in wicket.fielders:
                        print(f"  • {fielder.player.full_name}")

                else:
                    print("Fielders        : None")

                print()


if __name__ == "__main__":
    main()