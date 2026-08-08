from app.etl.dto.delivery import Delivery
from app.etl.validators.base_validator import BaseValidator


class DeliveryValidator(BaseValidator[Delivery]):
    """
    Validates a single delivery.
    """

    def validate(
        self,
        data: Delivery,
    ) -> list[str]:

        errors: list[str] = []

        # ---------------------------------------------------------
        # Players
        # ---------------------------------------------------------

        if not data.batter.name.strip():
            errors.append(
                "Delivery: batter is required."
            )

        if not data.bowler.name.strip():
            errors.append(
                "Delivery: bowler is required."
            )

        if not data.non_striker.name.strip():
            errors.append(
                "Delivery: non-striker is required."
            )

        if data.batter.name == data.non_striker.name:
            errors.append(
                "Delivery: batter and non-striker cannot be the same player."
            )

        if data.bowler.name == data.batter.name:
            errors.append(
                "Delivery: bowler and batter cannot be the same player."
            )

        # ---------------------------------------------------------
        # Runs
        # ---------------------------------------------------------

        if data.runs.batter < 0:
            errors.append(
                "Delivery: batter runs cannot be negative."
            )

        if data.runs.extras < 0:
            errors.append(
                "Delivery: extra runs cannot be negative."
            )

        if data.runs.total < 0:
            errors.append(
                "Delivery: total runs cannot be negative."
            )

        if (
            data.runs.total
            != data.runs.batter + data.runs.extras
        ):
            errors.append(
                "Delivery: total runs must equal batter runs plus extras."
            )

        return errors