from datetime import date

from sqlalchemy.orm import Session

from app.database.enums import ResultType, TossDecision
from app.database.models.innings import Innings
from app.database.models.match import Match
from app.database.repositories.innings_repository import InningsRepository
from app.database.repositories.league_repository import LeagueRepository
from app.database.repositories.match_repository import MatchRepository
from app.database.repositories.player_repository import PlayerRepository
from app.database.repositories.season_repository import SeasonRepository
from app.database.repositories.team_repository import TeamRepository
from app.database.repositories.venue_repository import VenueRepository
from app.database.session import SessionLocal


def main() -> None:

    print("=" * 70)
    print("REPOSITORY INTEGRATION TEST")
    print("=" * 70)

    session: Session = SessionLocal()

    try:

        # --------------------------------------------------
        # Repositories
        # --------------------------------------------------

        league_repo = LeagueRepository(session)
        season_repo = SeasonRepository(session)
        team_repo = TeamRepository(session)
        player_repo = PlayerRepository(session)
        venue_repo = VenueRepository(session)
        match_repo = MatchRepository(session)
        innings_repo = InningsRepository(session)

        # --------------------------------------------------
        # Create Master Data
        # --------------------------------------------------

        print("Creating master data...")

        league = league_repo.get_or_create(
            "Indian Premier League",
        )

        season = season_repo.get_or_create(
            league.id,
            2025,
        )

        team1 = team_repo.get_or_create(
            "Royal Challengers Bengaluru",
        )

        team2 = team_repo.get_or_create(
            "Chennai Super Kings",
        )

        venue = venue_repo.get_or_create(
            name="M. Chinnaswamy Stadium",
            city="Bengaluru",
            country="India",
        )

        player = player_repo.get_or_create(
            full_name="Virat Kohli",
            cricsheet_id="12345678",
        )

        print("✓ Master data created")

        # --------------------------------------------------
        # Create Match
        # --------------------------------------------------

        match = Match(
            season_id=season.id,
            venue_id=venue.id,
            team1_id=team1.id,
            team2_id=team2.id,
            match_date=date(2025, 4, 10),
            match_number=1,
            toss_winner_id=team1.id,
            toss_decision=TossDecision.BAT,
            winner_id=team1.id,
            result_type=ResultType.RUNS,
            result_margin=12,
            player_of_match_id=player.id,
        )

        match = match_repo.get_or_create(match)

        print("✓ Match created")

        # --------------------------------------------------
        # Create Innings
        # --------------------------------------------------

        innings = Innings(
            match_id=match.id,
            innings_number=1,
            batting_team_id=team1.id,
            bowling_team_id=team2.id,
            runs=190,
            wickets=5,
            balls=120,
        )

        innings = innings_repo.get_or_create(innings)

        print("✓ Innings created")

        # --------------------------------------------------
        # Duplicate Prevention
        # --------------------------------------------------

        print("Testing duplicate prevention...")

        duplicate_league = league_repo.get_or_create(
            "Indian Premier League",
        )

        assert duplicate_league.id == league.id

        duplicate_season = season_repo.get_or_create(
            league.id,
            2025,
        )

        assert duplicate_season.id == season.id

        duplicate_team = team_repo.get_or_create(
            "Royal Challengers Bengaluru",
        )

        assert duplicate_team.id == team1.id

        duplicate_venue = venue_repo.get_or_create(
            name="M. Chinnaswamy Stadium",
            city="Bengaluru",
            country="India",
        )

        assert duplicate_venue.id == venue.id

        duplicate_player = player_repo.get_or_create(
            full_name="Virat Kohli",
            cricsheet_id="12345678",
        )

        assert duplicate_player.id == player.id

        duplicate_match = match_repo.get_or_create(
            match,
        )

        assert duplicate_match.id == match.id

        duplicate_innings = innings_repo.get_or_create(
            innings,
        )

        assert duplicate_innings.id == innings.id

        print("✓ Duplicate prevention passed")

        # --------------------------------------------------
        # Commit
        # --------------------------------------------------

        session.commit()

        print()
        print("=" * 70)
        print("ALL REPOSITORIES PASSED")
        print("=" * 70)

    except Exception as e:

        session.rollback()

        print()
        print("=" * 70)
        print("TEST FAILED")
        print("=" * 70)
        print(e)

        raise

    finally:

        session.close()


if __name__ == "__main__":
    main()