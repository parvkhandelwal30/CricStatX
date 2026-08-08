from app.etl.dto.match import Match
from app.etl.validators.base_validator import BaseValidator
from app.etl.validators.info_validator import InfoValidator
from app.etl.validators.innings_validator import InningsValidator
from app.etl.validators.meta_validator import MetaValidator


class MatchValidator(BaseValidator[Match]):
    """
    Validates a complete cricket match.
    """

    def __init__(self) -> None:
        self.meta_validator = MetaValidator()
        self.info_validator = InfoValidator()
        self.innings_validator = InningsValidator()

    def validate(
        self,
        data: Match,
    ) -> list[str]:

        errors: list[str] = []

        errors.extend(
            self.meta_validator.validate(data.meta)
        )

        errors.extend(
            self.info_validator.validate(data.info)
        )

        errors.extend(
            self.innings_validator.validate(data.innings)
        )

        return errors