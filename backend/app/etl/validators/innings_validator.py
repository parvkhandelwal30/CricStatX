from app.etl.validators.errors import ETLValidationError

class InningsValidator:

    def validate(
        self,
        innings,
        *,
        match_teams: tuple[str, str],
        innings_index: int,
    ) -> None:

        prefix = f"innings[{innings_index}]"

        if not innings.team:
            raise ETLValidationError(
                "Batting team is required.",
                field=f"{prefix}.team",
                code="MISSING_BATTING_TEAM",
            )

        if innings.team not in match_teams:
            raise ETLValidationError(
                "Batting team does not belong to match.",
                field=f"{prefix}.team",
                code="INVALID_BATTING_TEAM",
            )

        if not innings.overs:
            raise ETLValidationError(
                "Innings must contain deliveries.",
                field=f"{prefix}.overs",
                code="MISSING_DELIVERIES",
            )

        for over_index, over in enumerate(
            innings.overs,
            start=1,
        ):

            if not over.deliveries:
                raise ETLValidationError(
                    "Over contains no deliveries.",
                    field=(
                        f"{prefix}.overs"
                        f"[{over_index}].deliveries"
                    ),
                    code="EMPTY_OVER",
                )

            for delivery_index, delivery in enumerate(
                over.deliveries,
                start=1,
            ):

                self._validate_delivery(
                    delivery,
                    prefix=prefix,
                    over_index=over_index,
                    delivery_index=delivery_index,
                )

    @staticmethod
    def _validate_delivery(
        delivery,
        *,
        prefix: str,
        over_index: int,
        delivery_index: int,
    ) -> None:

        field_prefix = (
            f"{prefix}.overs"
            f"[{over_index}].deliveries"
            f"[{delivery_index}]"
        )

        # -----------------------------------------------------
        # Delivery participants
        # -----------------------------------------------------

        if not delivery.batter.name:
            raise ETLValidationError(
                "Batter is required.",
                field=f"{field_prefix}.batter",
                code="MISSING_BATTER",
            )

        if not delivery.bowler.name:
            raise ETLValidationError(
                "Bowler is required.",
                field=f"{field_prefix}.bowler",
                code="MISSING_BOWLER",
            )

        if not delivery.non_striker.name:
            raise ETLValidationError(
                "Non-striker is required.",
                field=f"{field_prefix}.non_striker",
                code="MISSING_NON_STRIKER",
            )

        # -----------------------------------------------------
        # Runs
        # -----------------------------------------------------

        if delivery.runs.batter < 0:
            raise ETLValidationError(
                "Batter runs cannot be negative.",
                field=f"{field_prefix}.runs.batter",
                code="NEGATIVE_RUNS",
            )

        if delivery.runs.total < 0:
            raise ETLValidationError(
                "Total runs cannot be negative.",
                field=f"{field_prefix}.runs.total",
                code="NEGATIVE_RUNS",
            )

        # -----------------------------------------------------
        # Extras
        # -----------------------------------------------------

        extras = delivery.extras

        if extras.wides < 0:
            raise ETLValidationError(
                "Wide runs cannot be negative.",
                field=f"{field_prefix}.extras.wides",
                code="NEGATIVE_EXTRAS",
            )

        if extras.noballs < 0:
            raise ETLValidationError(
                "No-ball runs cannot be negative.",
                field=f"{field_prefix}.extras.noballs",
                code="NEGATIVE_EXTRAS",
            )

        if extras.byes < 0:
            raise ETLValidationError(
                "Bye runs cannot be negative.",
                field=f"{field_prefix}.extras.byes",
                code="NEGATIVE_EXTRAS",
            )

        if extras.legbyes < 0:
            raise ETLValidationError(
                "Leg-bye runs cannot be negative.",
                field=f"{field_prefix}.extras.legbyes",
                code="NEGATIVE_EXTRAS",
            )

        if extras.penalty < 0:
            raise ETLValidationError(
                "Penalty runs cannot be negative.",
                field=f"{field_prefix}.extras.penalty",
                code="NEGATIVE_EXTRAS",
            )