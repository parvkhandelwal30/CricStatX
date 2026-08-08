from app.database.models.innings import Innings
from app.database.models.match import Match
from app.database.models.player import Player
from app.database.models.team import Team
from app.database.models.delivery import Delivery
from app.database.models.delivery_fielder import DeliveryFielder
from app.database.models.delivery_wicket import DeliveryWicket

from app.etl.dto.wicket import Wicket as WicketDTO

from app.etl.context import ETLContext
from app.etl.dto.innings import Innings as InningsDTO
from app.etl.dto.player_reference import PlayerReference
from app.etl.dto.delivery import Delivery as DeliveryDTO

from app.etl.transformers.base_transformer import BaseTransformer


class InningsTransformer(
    BaseTransformer[InningsDTO, Innings],
):
    """
    Transform an ETL Innings DTO into a database Innings model.
    """

    def __init__(
        self,
        context: ETLContext,
    ) -> None:
        self._context: ETLContext = context

    def transform(
        self,
        source: InningsDTO,
        match: Match,
        innings_number: int,
    ) -> Innings:
        raise NotImplementedError
    
    def _resolve_batting_team(
        self,
        source: InningsDTO,
    ) -> Team:
        """
        Resolve the batting team for the innings.
        """

        return self._context.teams.get_or_create(
            source.team,
        )


    def _resolve_bowling_team(
        self,
        match: Match,
        batting_team: Team,
    ) -> Team:
        """
        Resolve the bowling team.

        Since a cricket match has exactly two teams,
        the bowling team is the one that is not batting.
        """

        if match.team1.id == batting_team.id:
            return match.team2

        return match.team1

    def _create_delivery(
        self,
        source: DeliveryDTO,
    ) -> Delivery:
        """
        Transform a delivery DTO into a database delivery model.
        """

        batter = self._resolve_player(
            source.batter,
        )

        bowler = self._resolve_player(
            source.bowler,
        )

        non_striker = self._resolve_player(
            source.non_striker,
        )

        delivery = Delivery(
            batter=batter,
            bowler=bowler,
            non_striker=non_striker,
            ball_number=source.ball_number,
            over_number=source.over_number,
            ball_in_over=source.ball_number,
            batter_runs=source.runs.batter,
            wide_runs=source.extras.wides,
            noball_runs=source.extras.noballs,
            bye_runs=source.extras.byes,
            legbye_runs=source.extras.legbyes,
            penalty_runs=source.extras.penalty,
            total_runs=source.runs.total,
            is_legal_delivery=self._is_legal_delivery(
            source,
            ),
        )

        delivery.wickets = self._create_wickets(
            source,
        )

        return delivery
    
    def _is_legal_delivery(
        self,
        source: DeliveryDTO,
    ) -> bool:
        """
        Determine whether a delivery is legal.
        """

        return (
            source.extras.wides == 0
            and source.extras.noballs == 0
        )
    
    def _create_fielders(
        self,
        source: WicketDTO,
    ) -> list[DeliveryFielder]:
        """
        Transform wicket fielders into ORM objects.
        """

        fielders: list[DeliveryFielder] = []

        for fielder in source.fielders:

            player = self._resolve_player(
                fielder.player,
            )

            fielders.append(
                DeliveryFielder(
                    player=player,
                )
            )

        return fielders
    
    def _create_wickets(
        self,
        source: DeliveryDTO,
    ) -> list[DeliveryWicket]:
        """
        Transform delivery wicket into ORM objects.
        """

        if source.wicket is None:
            return []

        player_out = self._resolve_player(
            source.wicket.player_out,
        )

        delivery_wicket = DeliveryWicket(
            player_out=player_out,
            dismissal_kind=source.wicket.dismissal_kind,
            is_bowler_wicket=source.wicket.is_bowler_wicket,
        )

        delivery_wicket.fielders = self._create_fielders(
            source.wicket,
        )

        return [delivery_wicket]
    
    def _resolve_player(
        self,
        reference: PlayerReference,
    ) -> Player:
        """
        Resolve a player reference to a database player.
        """

        return self._context.players.get_or_create(
            full_name=reference.name,
        )
        
    def _update_statistics(
        self,
        innings: Innings,
    ) -> None:
        """
        Compute innings statistics from deliveries.
        """

        innings.runs = sum(
            delivery.total_runs
            for delivery in innings.deliveries
        )

        innings.wickets = sum(
            len(delivery.wickets)
            for delivery in innings.deliveries
        )

        innings.balls = sum(
            1
            for delivery in innings.deliveries
            if delivery.is_legal_delivery
        )
        
    def transform(
        self,
        source: InningsDTO,
        match: Match,
        innings_number: int,
    ) -> Innings:
        """
        Transform an innings DTO into a database innings model.
        """

        batting_team = self._resolve_batting_team(
            source,
        )

        bowling_team = self._resolve_bowling_team(
            match,
            batting_team,
        )

        innings = Innings(
            match=match,
            innings_number=innings_number,
            batting_team=batting_team,
            bowling_team=bowling_team,
        )

        deliveries: list[Delivery] = []

        delivery_number = 1

        for over in source.overs:

            for delivery in over.deliveries:

                orm_delivery = self._create_delivery(
                    delivery,
            )

            orm_delivery.ball_number = delivery_number

            innings.deliveries.append(
                orm_delivery,
            )

            delivery_number += 1

        innings.deliveries = deliveries

        self._update_statistics(
            innings,
        )

        return innings
    