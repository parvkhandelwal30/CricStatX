from __future__ import annotations

from app.etl.dto.match import Match
from app.etl.validators.errors import ETLValidationError
from app.etl.validators.innings_validator import InningsValidator


class MatchValidator:
    """
    Validates a parsed ETL Match DTO before transformation.

    Match-level validation is handled here.

    Innings and delivery validation is delegated to
    InningsValidator.
    """

    def __init__(self) -> None:
        self._innings_validator = InningsValidator()

    def validate(
        self,
        match: Match,
    ) -> None:

        self._validate_source_id(
            match,
        )

        self._validate_info(
            match,
        )

        self._validate_outcome(
            match,
        )

        self._validate_innings(
            match,
        )

    @staticmethod
    def _validate_source_id(
        match: Match,
    ) -> None:

        if not match.source_id:
            raise ETLValidationError(
                "Match source_id is required.",
                field="source_id",
                code="MISSING_SOURCE_ID",
            )

    @staticmethod
    def _validate_info(
        match: Match,
    ) -> None:

        info = match.info

        if not info.teams:
            raise ETLValidationError(
                "Match must contain teams.",
                field="info.teams",
                code="MISSING_TEAMS",
            )

        if len(info.teams) != 2:
            raise ETLValidationError(
                "A match must contain exactly two teams.",
                field="info.teams",
                code="INVALID_TEAM_COUNT",
            )

        team1, team2 = info.teams

        if not team1:
            raise ETLValidationError(
                "Team 1 cannot be empty.",
                field="info.teams[0]",
                code="EMPTY_TEAM",
            )

        if not team2:
            raise ETLValidationError(
                "Team 2 cannot be empty.",
                field="info.teams[1]",
                code="EMPTY_TEAM",
            )

        if team1 == team2:
            raise ETLValidationError(
                "Team 1 and Team 2 must be different.",
                field="info.teams",
                code="DUPLICATE_TEAMS",
            )

        if not info.match_type:
            raise ETLValidationError(
                "Match type is required.",
                field="info.match_type",
                code="MISSING_MATCH_TYPE",
            )

        if not info.gender:
            raise ETLValidationError(
                "Match gender is required.",
                field="info.gender",
                code="MISSING_GENDER",
            )

        if not info.season:
            raise ETLValidationError(
                "Season is required.",
                field="info.season",
                code="MISSING_SEASON",
            )

        if not info.dates:
            raise ETLValidationError(
                "At least one match date is required.",
                field="info.dates",
                code="MISSING_MATCH_DATE",
            )

        if info.event is None:
            raise ETLValidationError(
                "Match event is required.",
                field="info.event",
                code="MISSING_EVENT",
            )

        if not info.event.name:
            raise ETLValidationError(
                "Event name is required.",
                field="info.event.name",
                code="MISSING_EVENT_NAME",
            )

    @staticmethod
    def _validate_outcome(
        match: Match,
    ) -> None:

        outcome = match.info.outcome

        if outcome is None:
            return

        match_teams = (
            match.info.teams[0],
            match.info.teams[1],
        )

        if outcome.winner is not None and outcome.winner.strip():
            if outcome.winner not in match_teams:
                raise ETLValidationError(
                    "Outcome winner must be one of the participating teams.",
                    field="info.outcome.winner",
                    code="INVALID_OUTCOME_WINNER",
                )

        if outcome.eliminator is not None and outcome.eliminator.strip():
            if outcome.eliminator not in match_teams:
                raise ETLValidationError(
                    "Outcome eliminator must be one of the participating teams.",
                    field="info.outcome.eliminator",
                    code="INVALID_OUTCOME_ELIMINATOR",
                )

        if outcome.runs is not None and outcome.runs < 0:
            raise ETLValidationError(
                "Outcome runs margin cannot be negative.",
                field="info.outcome.runs",
                code="INVALID_OUTCOME_MARGIN",
            )

        if outcome.wickets is not None and outcome.wickets < 0:
            raise ETLValidationError(
                "Outcome wickets margin cannot be negative.",
                field="info.outcome.wickets",
                code="INVALID_OUTCOME_MARGIN",
            )

    def _validate_innings(
        self,
        match: Match,
    ) -> None:

        if not match.innings:
            raise ETLValidationError(
                "Match must contain at least one innings.",
                field="innings",
                code="MISSING_INNINGS",
            )

        match_teams = (
            match.info.teams[0],
            match.info.teams[1],
        )

        for index, innings in enumerate(
            match.innings,
            start=1,
        ):

            if not innings.team:
                raise ETLValidationError(
                    "Innings batting team is required.",
                    field=f"innings[{index}].team",
                    code="MISSING_BATTING_TEAM",
                )

            if innings.team not in match_teams:
                raise ETLValidationError(
                    (
                        "Innings batting team must belong "
                        "to the match."
                    ),
                    field=f"innings[{index}].team",
                    code="INVALID_BATTING_TEAM",
                )

            if not innings.overs:
                raise ETLValidationError(
                    "Innings must contain deliveries.",
                    field=f"innings[{index}].overs",
                    code="MISSING_DELIVERIES",
                )

            self._innings_validator.validate(
                innings,
                match_teams=match_teams,
                innings_index=index,
            )