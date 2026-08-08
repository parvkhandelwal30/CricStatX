import json

from pathlib import Path

from app.database.models.match import Match
from app.etl.context import ETLContext

from app.etl.parser.match_parser import MatchParser
from app.etl.transformers.innings_transformer import InningsTransformer
from app.etl.transformers.match_transformer import MatchTransformer

class MatchLoader:
    """
    Loads a single Cricsheet match.
    """

    def __init__(
        self,
        context: ETLContext,
    ) -> None:
        self._context = context

    def load(
        self,
        path: Path,
    ) -> Match:
        """
        Load a single match from a Cricsheet JSON file.
        """

        with path.open(
            "r",
            encoding="utf-8",
        ) as file:
            document = json.load(file)

        dto = MatchParser().parse(
            document,
        )

        match_transformer = MatchTransformer(
            self._context,
        )

        innings_transformer = InningsTransformer(
            self._context,
        )

        match = match_transformer.transform(
            dto,
        )

        innings = []

        for index, innings_dto in enumerate(
            dto.innings,
            start=1,
        ):
            innings.append(
                innings_transformer.transform(
                    innings_dto,
                    match,
                    index,
                )
            )

        match.innings = innings

        return match