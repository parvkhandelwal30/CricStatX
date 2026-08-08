from app.etl.dto.info import Info
from app.etl.validators.base_validator import BaseValidator


class InfoValidator(BaseValidator[Info]):
    """
    Validates match information.
    """

    def validate(
        self,
        data: Info,
    ) -> list[str]:

        errors: list[str] = []

        # ---------------------------------------------------------
        # Match Type
        # ---------------------------------------------------------

        if not data.match_type:
            errors.append(
                "Info: match_type is required."
            )

        # ---------------------------------------------------------
        # Gender
        # ---------------------------------------------------------

        if not data.gender:
            errors.append(
                "Info: gender is required."
            )

        # ---------------------------------------------------------
        # Venue
        # ---------------------------------------------------------

        if not data.venue:
            errors.append(
                "Info: venue is required."
            )

        # ---------------------------------------------------------
        # Teams
        # ---------------------------------------------------------

        if len(data.teams) != 2:
            errors.append(
                "Info: exactly two teams are required."
            )

        for team in data.teams:

            if not team.strip():
                errors.append(
                    "Info: team name cannot be empty."
                )

        # ---------------------------------------------------------
        # Toss
        # ---------------------------------------------------------

        if data.toss:

            if data.toss.winner not in data.teams:
                errors.append(
                    "Info: toss winner must be one of the participating teams."
                )

        # ---------------------------------------------------------
        # Outcome
        # ---------------------------------------------------------

        if data.outcome:

            if (
                data.outcome.winner is not None
                and data.outcome.winner not in data.teams
            ):
                errors.append(
                    "Info: match winner must be one of the participating teams."
                )

        return errors