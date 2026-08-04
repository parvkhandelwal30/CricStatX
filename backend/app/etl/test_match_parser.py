from pathlib import Path

from app.etl.parser.match_parser import MatchParser
from app.etl.readers.yaml_match_reader import YamlMatchReader


def main() -> None:

    reader = YamlMatchReader()

    parser = MatchParser()

    document = reader.read(
        Path("../data/test/sample_match.yaml")
    )

    match = parser.parse(document)

    print("=" * 70)
    print("MATCH PARSER TEST")
    print("=" * 70)

    print()

    print("Match Information")
    print("-" * 70)

    print(f"Match Type : {match.info.match_type}")
    print(f"Gender     : {match.info.gender}")

    print(
        f"Teams      : "
        f"{match.info.teams[0]} vs {match.info.teams[1]}"
    )

    print()

    print("Innings")
    print("-" * 70)

    print(f"Total Innings : {len(match.innings)}")

    for innings in match.innings:

        print()

        print(f"Batting Team : {innings.team}")

        print(f"Overs        : {len(innings.overs)}")

        total_deliveries = sum(
            len(over.deliveries)
            for over in innings.overs
        )

        print(f"Deliveries   : {total_deliveries}")

    print()

    print("=" * 70)
    print("END-TO-END PARSER TEST PASSED")
    print("=" * 70)


if __name__ == "__main__":
    main()