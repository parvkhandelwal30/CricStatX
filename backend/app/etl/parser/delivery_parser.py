from typing import Any

from app.etl.constants.cricsheet_fields import  (
    BATTER,
    BOWLER,
    EXTRAS,
    NON_STRIKER,
    RUNS,
    WICKETS,
)
from app.etl.dto.delivery import Delivery
from app.etl.dto.player_reference import PlayerReference
from app.etl.parser.extras_parser import ExtrasParser
from app.etl.parser.runs_parser import RunsParser
from app.etl.parser.wicket_parser import WicketParser


class DeliveryParser:
    """
    Parses a single delivery.
    """

    def __init__(self) -> None:
        self.runs_parser = RunsParser()
        self.extras_parser = ExtrasParser()
        self.wicket_parser = WicketParser()

    def parse(
        self,
        over_number: int,
        ball_number: int,
        data: dict[str, Any],
        registry: dict[str, str],
    ) -> Delivery:

        runs = self.runs_parser.parse(data[RUNS])

        extras = self.extras_parser.parse(
            data.get(EXTRAS)
        )

        wicket = None

        wickets = data.get(WICKETS)

        if wickets:
            wicket = self.wicket_parser.parse(
                data=wickets[0],
                registry=registry,
            )

        return Delivery(
            over_number=over_number,
            ball_number=ball_number,
            batter=PlayerReference(
                name=data[BATTER],
                source_id=registry.get(data[BATTER]),
            ),

            bowler=PlayerReference(
            name=data[BOWLER],
            source_id=registry.get(data[BOWLER]),
            ),

            non_striker=PlayerReference(
            name=data[NON_STRIKER],
            source_id=registry.get(data[NON_STRIKER]),
            ),
            runs=runs,
            extras=extras,
            wicket=wicket,
        )