from app.etl.dto.meta import Meta
from app.etl.validators.base_validator import BaseValidator


class MetaValidator(BaseValidator[Meta]):
    """
    Validates match metadata.
    """

    def validate(
        self,
        data: Meta,
    ) -> list[str]:

        errors: list[str] = []

        if not data.data_version:
            errors.append(
                "Meta: data_version is required."
            )

        if not data.created:
            errors.append(
                "Meta: created date is required."
            )

        if data.revision < 1:
            errors.append(
                "Meta: revision must be greater than or equal to 1."
            )

        return errors