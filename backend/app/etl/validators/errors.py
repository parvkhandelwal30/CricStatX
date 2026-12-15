from __future__ import annotations


class ETLValidationError(ValueError):
    """
    Raised when an ETL DTO fails data-quality validation.
    """

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        code: str | None = None,
    ) -> None:
        self.field = field
        self.code = code

        super().__init__(message)