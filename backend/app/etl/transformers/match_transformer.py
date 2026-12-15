from __future__ import annotations
from datetime import date
from logging import info
from typing import TypeAlias

from app.database.enums import (
    MatchResult,
    OutcomeMethod,
    ResultType,
    TossDecision,
)
from app.database.models.league import League
from app.database.models.match import Match
from app.database.models.player import Player
from app.database.models.season import Season
from app.database.models.team import Team
from app.database.models.venue import Venue

from app.etl.context import ETLContext

from app.etl.dto.info import Info
from app.etl.dto.match import Match as MatchDTO

from app.etl.transformers.base_transformer import (
    BaseTransformer,
)


MatchResultData: TypeAlias = tuple[
    ResultType | None,
    int | None,
]


class MatchTransformer(
    BaseTransformer[MatchDTO, Match],
):
    """
    Transform a validated ETL Match DTO into an
    unsaved SQLAlchemy Match ORM object.

    Responsibilities
    ----------------
    - Resolve dependent entities.
    - Normalize ETL data.
    - Construct an unsaved Match ORM object.

    This transformer never persists data.
    """

    def __init__(
        self,
        context: ETLContext,
    ) -> None:
        self._context: ETLContext = context

    @staticmethod
    def _season_year(
        info: Info,
    ) -> int:
        """
        Return the canonical IPL season year from the primary match date.

        Raises:
            ValueError:
                If match dates are missing.
        """

        if not info.dates:
            raise ValueError(
                "Match dates are required to determine season year."
            )

        return info.dates[0].year

    @staticmethod
    def _match_date(
        info: Info,
    ) -> date:
        """
        Return the primary match date.

        For multi-day matches this is the first
        scheduled match date.
        """

        return info.dates[0]

    @staticmethod
    def _event_match_number(
        info: Info,
    ) -> int | None:
        """
        Return the event match number if present.
        """

        if info.event is None:
            return None

        return info.event.match_number

    @staticmethod
    def _registry_id(
        info: Info,
        player_name: str,
    ) -> str | None:
        """
        Return the Cricsheet registry id for a player.
        """

        if info.registry is None:
            return None

        return info.registry.people.get(
            player_name,
        )

    def _resolve_league(
        self,
        info: Info,
    ) -> League:
        """
        Resolve the league associated with the match.
        """

        if info.event is None:
            raise ValueError("Match event is required.")

        return self._context.leagues.get_or_create(
            info.event.name,
        )

    def _resolve_season(
        self,
        info: Info,
        league: League,
    ) -> Season:
        """
        Resolve the season for the given league.

        Raises:
            ValueError:
                If the season is missing or invalid.
        """

        if not info.season:
            raise ValueError(
                "Season is required."
            )

        season_year = self._season_year(
            info,
        )

        return self._context.seasons.get_or_create(
            league_id=league.id,
            year=season_year,
        )

    def _resolve_result(
        self,
        info: Info,
    ) -> MatchResultData:
        """
        Resolve the match result type and result margin.
        """

        if info.outcome is None:
            return None, None

        if info.outcome.runs is not None:
            return (
                ResultType.RUNS,
                info.outcome.runs,
            )

        if info.outcome.wickets is not None:
            return (
                ResultType.WICKETS,
                info.outcome.wickets,
            )      

        if info.outcome.result is None:
            return None, None

        if info.outcome.result == MatchResult.TIE:
            return (
                ResultType.TIE,
                None,
            )

        if info.outcome.result == MatchResult.NO_RESULT:
            return (
                ResultType.NO_RESULT,
                None,
            )

        return None, None

    def _resolve_competing_teams(
        self,
        info: Info,
    ) -> tuple[Team, Team]:
        """
        Resolve both competing teams.
        """

        team1_name, team2_name = info.teams

        return (
            self._context.teams.get_or_create(
                team1_name,
            ),
            self._context.teams.get_or_create(
                team2_name,
            ),
        )

    def _resolve_toss(
        self,
        info: Info,
    ) -> tuple[Team | None, TossDecision | None]:
        if info.toss is None:
            return None, None

        winner = self._context.teams.get_or_create(
            info.toss.winner,
        )

        return winner, info.toss.decision

    def _resolve_winner(
        self,
        info: Info,
    ) -> Team | None:
        """
        Resolve the match winner if one exists.

        A valid participating ``winner`` takes precedence; an empty or
        invalid ``winner`` cannot override a valid ``eliminator``.
        """

        if info.outcome is None:
            return None

        match_teams = set(info.teams)

        for candidate in (info.outcome.winner, info.outcome.eliminator):
            if candidate is None or not candidate.strip():
                continue
            if candidate in match_teams:
                return self._context.teams.get_or_create(
                    candidate,
                )

        return None

    @staticmethod
    def _resolve_outcome_method(
        info: Info,
    ) -> OutcomeMethod | None:
        """
        Return the match outcome calculation method if present.
        """

        if info.outcome is None:
            return None

        return info.outcome.method

    def _resolve_player_of_match(
        self,
        info: Info,
    ) -> Player | None:
        """
        Resolve the Player of the Match.

        Returns:
            Player if present, otherwise None.
        """

        player_of_match = info.player_of_match

        if (
            player_of_match is None
            or not player_of_match.players
        ):
            return None

        player_name = player_of_match.players[0]

        cricsheet_id = self._registry_id(
            info,
            player_name,
        )

        return self._context.resolve_player(
            full_name=player_name,
            source_id=cricsheet_id,
        )

    def _resolve_venue(
        self,
        info: Info,
    ) -> Venue:
        """
        Resolve the venue where the match was played.

        Raises:
            ValueError:
                If the venue is missing from the ETL data.
        """

        if info.venue is None:
            raise ValueError(
                "Venue is required."
            )

        return self._context.venues.get_or_create(
            name=info.venue,
            city=info.city,
        )

    def transform(
        self,
        source: MatchDTO,
    ) -> Match:
        """
        Transform an ETL Match DTO into an unsaved
        Match ORM model.
        """

        info = source.info

        league = self._resolve_league(info)
        season = self._resolve_season(
            info,
            league,
        )

        venue = self._resolve_venue(info)

        team1, team2 = self._resolve_competing_teams(info)

        toss_winner, toss_decision = self._resolve_toss(info)

        winner = self._resolve_winner(info)

        player_of_match = self._resolve_player_of_match(info)

        result_type, result_margin = self._resolve_result(info)

        match_date = self._match_date(info)

        return Match(
            source_id=source.source_id,
            season=season,
            venue=venue,
            team1=team1,
            team2=team2,
            match_date=match_date,
            match_number=self._event_match_number(
                info,
            ),
            toss_winner=toss_winner,
            toss_decision=info.toss.decision,
            winner=winner,
            result_type=result_type,
            result_margin=result_margin,
            outcome_method=self._resolve_outcome_method(
                info,
            ),
            player_of_match=player_of_match,
        )
