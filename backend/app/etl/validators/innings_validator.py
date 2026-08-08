from app.etl.dto.innings import Innings
from app.etl.validators.base_validator import BaseValidator


class InningsValidator(BaseValidator[tuple[Innings, ...]]):
    """
    Validates the innings of a cricket match.
    """

    def validate(
        self,
        data: tuple[Innings, ...],
    ) -> list[str]:

        errors: list[str] = []

        # ---------------------------------------------------------
        # Number of Innings
        # ---------------------------------------------------------

        if len(data) == 0:
            errors.append(
                "Innings: at least one innings is required."
            )

        if len(data) > 4:
            errors.append(
                "Innings: a match cannot contain more than four innings."
            )

        # ---------------------------------------------------------
        # Validate each innings
        # ---------------------------------------------------------

        for index, innings in enumerate(data, start=1):

            if not innings.team:
                errors.append(
                    f"Innings {index}: team name is required."
                )

            if len(innings.overs) == 0:
                errors.append(
                    f"Innings {index}: at least one over is required."
                )

        return errors