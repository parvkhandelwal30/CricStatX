from app.etl.dto.match import Match
from app.etl.validators.match_validator import MatchValidator


class ValidationService:
    """
    Coordinates validation of parsed cricket matches.
    """

    def __init__(self) -> None:
        self.match_validator = MatchValidator()

    def validate(
        self,
        match: Match,
    ) -> list[str]:
        """
        Validate a parsed match.

        Args:
            match:
                Parsed Match DTO.

        Returns:
            List of validation errors.
            Empty list indicates a valid match.
        """

        return self.match_validator.validate(match)