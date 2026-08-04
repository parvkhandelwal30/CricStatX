from app.etl.dto.delivery import Delivery
from app.etl.dto.extras import Extras
from app.etl.dto.over import Over
from app.etl.dto.player_reference import PlayerReference
from app.etl.dto.runs import Runs


def create_delivery(ball: int) -> Delivery:
    return Delivery(
        over_number=0,
        ball_number=ball,
        batter=PlayerReference("CH Gayle"),
        bowler=PlayerReference("Z Khan"),
        non_striker=PlayerReference("TM Dilshan"),
        runs=Runs(
            batter=1,
            extras=0,
            total=1,
        ),
        extras=Extras(),
    )


def main() -> None:

    over = Over(
        over_number=0,
        deliveries=(
            create_delivery(1),
            create_delivery(2),
            create_delivery(3),
            create_delivery(4),
            create_delivery(5),
            create_delivery(6),
        ),
    )

    print("=" * 60)
    print("OVER DTO TEST")
    print("=" * 60)

    print()

    print(f"Over Number : {over.over_number}")

    print(f"Deliveries  : {len(over.deliveries)}")

    print()

    for delivery in over.deliveries:
        print(
            f"{delivery.over_number}.{delivery.ball_number} "
            f"{delivery.batter.name} "
            f"{delivery.runs.total}"
        )


if __name__ == "__main__":
    main()