from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from app.analytics.domain.versioning import CALCULATION_VERSION

RETIRED_HURT_KIND = "retired hurt"
RETIRED_OUT_KIND = "retired out"
TIMED_OUT_KIND = "timed out"

STRIKER_ONLY_DISMISSAL_KINDS = frozenset(
    {
        "bowled",
        "caught",
        "lbw",
        "stumped",
        "hit wicket",
        "caught and bowled",
    }
)

VALID_DISMISSAL_KINDS = frozenset(
    {
        "bowled",
        "caught",
        "lbw",
        "run out",
        "stumped",
        "hit wicket",
        "caught and bowled",
        RETIRED_HURT_KIND,
        RETIRED_OUT_KIND,
        "handled the ball",
        "hit the ball twice",
        "obstructing the field",
        TIMED_OUT_KIND,
    }
)


def _require_positive_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer.")


def _require_non_negative_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")


def _normalize_dismissal_kind(raw_kind: str) -> str:
    raw_value = raw_kind.value if isinstance(raw_kind, Enum) else raw_kind
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ValueError("dismissal_kind must be a non-empty string.")
    normalized = raw_value.strip().lower()
    if normalized not in VALID_DISMISSAL_KINDS:
        raise ValueError(f"Unsupported dismissal_kind '{raw_kind}'.")
    return normalized


class InningsCompletionState(str, Enum):
    """Caller-supplied completion state of the innings input stream."""

    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    UNKNOWN = "unknown"


class PartnershipCompleteness(str, Enum):
    """Structural completeness classification of reconstructed innings stands."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    UNKNOWN = "unknown"


class ReconstructionReliability(str, Enum):
    """Data-integrity classification for partnership reconstruction."""

    EXACT = "exact"
    AMBIGUOUS = "ambiguous"
    UNRECONCILED = "unreconciled"


class PartnershipEndReason(str, Enum):
    """Terminal state of a reconstructed WicketPartnership."""

    WICKET = "wicket"
    INNINGS_COMPLETE_UNBROKEN = "innings_complete_unbroken"
    INCOMPLETE_INPUT = "incomplete_input"


class StintEndReason(str, Enum):
    """Terminal state of a continuous BatterPairStint."""

    WICKET = "wicket"
    RETIRED_HURT = "retired_hurt"
    UNATTRIBUTED_PAIR_TRANSITION = "unattributed_pair_transition"
    INNINGS_COMPLETE = "innings_complete"
    INCOMPLETE_INPUT = "incomplete_input"


class DismissalCreaseRole(str, Enum):
    """Role of the dismissed batter on the delivery."""

    STRIKER = "striker"
    NON_STRIKER = "non_striker"
    OFF_CREASE = "off_crease"


class PartnershipWarningCode(str, Enum):
    """Stable machine-readable codes for reconstruction ambiguity or mismatch."""

    AMBIGUOUS_MULTI_WICKET_ORDER = "ambiguous_multi_wicket_order"
    UNATTRIBUTED_PAIR_TRANSITION = "unattributed_pair_transition"
    DELIVERY_RUNS_COMPONENT_MISMATCH = "delivery_runs_component_mismatch"
    INNINGS_RUNS_RECONCILIATION_MISMATCH = "innings_runs_reconciliation_mismatch"
    WICKETS_RECONCILIATION_MISMATCH = "wickets_reconciliation_mismatch"
    INCOMPLETE_INNINGS_INPUT = "incomplete_innings_input"
    UNKNOWN_INNINGS_COMPLETION = "unknown_innings_completion"
    EMPTY_DELIVERY_STREAM = "empty_delivery_stream"


@dataclass(slots=True, frozen=True)
class DismissalEvent:
    """
    Typed dismissal or retirement event attached to a delivery.

    ``event_order`` is optional (1-based verified source chronology within the
    delivery). When multiple dismissals occur on one delivery, chronology is
    considered verified only when every event specifies both a non-null
    ``event_order`` and ``order_verified=True``; ``None`` and ``False`` both
    produce ambiguous ordering so database-ID order is never implicitly trusted
    as source chronology.
    """

    player_out_id: int
    dismissal_kind: str
    event_order: int | None = None
    order_verified: bool | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.player_out_id, "player_out_id")
        normalized_kind = _normalize_dismissal_kind(self.dismissal_kind)
        object.__setattr__(self, "dismissal_kind", normalized_kind)

        if self.event_order is not None:
            _require_positive_int(self.event_order, "event_order")
        if self.order_verified is not None and not isinstance(
            self.order_verified, bool
        ):
            raise ValueError("order_verified must be a boolean when provided.")
        if self.order_verified is True and self.event_order is None:
            raise ValueError(
                "order_verified=True requires an explicit positive event_order."
            )

    @property
    def is_retired_hurt(self) -> bool:
        return self.dismissal_kind == RETIRED_HURT_KIND

    @property
    def is_retired_out(self) -> bool:
        return self.dismissal_kind == RETIRED_OUT_KIND

    @property
    def counts_as_team_wicket(self) -> bool:
        """Retired hurt is a crease exit event, never a team wicket."""
        return not self.is_retired_hurt


@dataclass(slots=True, frozen=True)
class DeliveryEvent:
    """
    Typed pure-domain delivery input for partnership reconstruction.
    """

    delivery_sequence: int
    batter_id: int
    non_striker_id: int
    batter_runs: int = 0
    wide_runs: int = 0
    noball_runs: int = 0
    bye_runs: int = 0
    legbye_runs: int = 0
    penalty_runs: int = 0
    total_runs: int | None = None
    is_legal_delivery: bool | None = None
    dismissals: tuple[DismissalEvent, ...] = ()

    def __post_init__(self) -> None:
        _require_positive_int(self.delivery_sequence, "delivery_sequence")
        _require_positive_int(self.batter_id, "batter_id")
        _require_positive_int(self.non_striker_id, "non_striker_id")
        if self.batter_id == self.non_striker_id:
            raise ValueError(
                "batter_id and non_striker_id cannot be the same player."
            )

        for field_name in (
            "batter_runs",
            "wide_runs",
            "noball_runs",
            "bye_runs",
            "legbye_runs",
            "penalty_runs",
        ):
            _require_non_negative_int(getattr(self, field_name), field_name)

        component_total = (
            self.batter_runs
            + self.wide_runs
            + self.noball_runs
            + self.bye_runs
            + self.legbye_runs
            + self.penalty_runs
        )
        if self.total_runs is None:
            object.__setattr__(self, "total_runs", component_total)
        else:
            _require_non_negative_int(self.total_runs, "total_runs")

        derived_legal = self.wide_runs == 0 and self.noball_runs == 0
        if self.is_legal_delivery is None:
            object.__setattr__(self, "is_legal_delivery", derived_legal)
        else:
            if not isinstance(self.is_legal_delivery, bool):
                raise ValueError(
                    "is_legal_delivery must be a boolean when provided."
                )
            if self.is_legal_delivery and not derived_legal:
                raise ValueError(
                    "A delivery with wide_runs or noball_runs cannot be legal."
                )

        if not isinstance(self.dismissals, tuple):
            object.__setattr__(self, "dismissals", tuple(self.dismissals))

        seen_players: set[int] = set()
        seen_orders: set[int] = set()
        for dismissal in self.dismissals:
            if not isinstance(dismissal, DismissalEvent):
                raise ValueError("All dismissals must be DismissalEvent instances.")
            if dismissal.player_out_id in seen_players:
                raise ValueError(
                    f"Duplicate dismissal for player_out_id={dismissal.player_out_id} "
                    f"on delivery_sequence={self.delivery_sequence}."
                )
            seen_players.add(dismissal.player_out_id)

            if dismissal.event_order is not None:
                if dismissal.event_order in seen_orders:
                    raise ValueError(
                        f"Duplicate event_order={dismissal.event_order} "
                        f"on delivery_sequence={self.delivery_sequence}."
                    )
                seen_orders.add(dismissal.event_order)

            on_crease = dismissal.player_out_id in {
                self.batter_id,
                self.non_striker_id,
            }
            if not on_crease and dismissal.dismissal_kind != TIMED_OUT_KIND:
                raise ValueError(
                    f"player_out_id={dismissal.player_out_id} is neither batter "
                    f"nor non_striker on delivery_sequence={self.delivery_sequence}."
                )
            if (
                dismissal.player_out_id == self.non_striker_id
                and dismissal.dismissal_kind in STRIKER_ONLY_DISMISSAL_KINDS
            ):
                raise ValueError(
                    f"Non-striker {self.non_striker_id} cannot suffer striker-only "
                    f"dismissal '{dismissal.dismissal_kind}' on "
                    f"delivery_sequence={self.delivery_sequence}."
                )

    @property
    def non_penalty_extras(self) -> int:
        return (
            self.wide_runs
            + self.noball_runs
            + self.bye_runs
            + self.legbye_runs
        )

    @property
    def partnership_runs(self) -> int:
        """Runs attributable to the active partnership/stint (excludes penalty runs)."""
        return self.batter_runs + self.non_penalty_extras


@dataclass(slots=True, frozen=True)
class RecordedDismissal:
    """Sequential dismissal/retirement record bound to its delivery context."""

    delivery_sequence: int
    player_out_id: int
    dismissal_kind: str
    crease_role: DismissalCreaseRole
    counts_as_team_wicket: bool
    dismissal_event_order: int
    order_verified: bool


@dataclass(slots=True, frozen=True)
class StintBatterStats:
    """
    Individual batter contribution inside one BatterPairStint.

    Under ADR-013, batter runs come strictly from ``batter_runs`` (never
    extras or penalty runs) and balls faced exclude wides while including
    no-balls.
    """

    player_id: int
    runs: int
    balls_faced: int


@dataclass(slots=True, frozen=True)
class BatterPairStint:
    """
    Continuous segment within a WicketPartnership occupied by one batter pair.

    A retired-hurt event closes the current stint; returning later creates a
    new BatterPairStint rather than merging disconnected segments.
    """

    stint_index: int
    partnership_index: int
    batter_ids: tuple[int, int]
    pair_key: tuple[int, int]
    player_stats: tuple[StintBatterStats, StintBatterStats]
    runs: int
    batter_runs: int
    extras_runs: int
    penalty_runs_excluded: int
    deliveries_count: int
    legal_balls: int
    balls_faced: int
    start_delivery_sequence: int
    end_delivery_sequence: int
    end_reason: StintEndReason
    dismissals: tuple[RecordedDismissal, ...] = ()


@dataclass(slots=True, frozen=True)
class WicketPartnership:
    """
    Analytical partnership between actual team wickets (excluding retired hurt).

    Simultaneous dismissals on one delivery close the partnership once and
    record all actual dismissal events sequentially without fabricating an
    intermediate zero-run stand.
    """

    partnership_index: int
    starting_wickets: int
    wickets_fallen: int
    ending_wickets: int
    participant_ids: tuple[int, ...]
    stints: tuple[BatterPairStint, ...]
    runs: int
    batter_runs: int
    extras_runs: int
    penalty_runs_excluded: int
    deliveries_count: int
    legal_balls: int
    balls_faced: int
    start_delivery_sequence: int
    end_delivery_sequence: int
    end_reason: PartnershipEndReason
    is_unbroken: bool | None
    dismissals: tuple[RecordedDismissal, ...] = ()
    retired_hurt_events: tuple[RecordedDismissal, ...] = ()


@dataclass(slots=True, frozen=True)
class PartnershipWarning:
    """Structured warning surfaced when evidence is incomplete or ambiguous."""

    code: PartnershipWarningCode
    message: str
    delivery_sequence: int | None = None
    context: tuple[tuple[str, str | int], ...] = ()

    def context_dict(self) -> dict[str, str | int]:
        return dict(self.context)


@dataclass(slots=True, frozen=True)
class InningsPartnershipReconstruction:
    """
    Complete pure-domain partnership reconstruction and reconciliation result.

    ``reconciliation_difference`` compares expected innings runs (or observed
    delivery runs when ``expected_innings_runs`` is omitted) against
    ``total_partnership_runs + observed_penalty_runs``. Callers should rely on
    ``reconciled`` rather than ``reconciliation_difference == 0`` alone, as a
    delivery component mismatch keeps ``reconciled=False`` even when
    ``expected_innings_runs`` happens to equal reconstructed runs.
    """

    innings_id: int | None
    partnerships: tuple[WicketPartnership, ...]
    stints: tuple[BatterPairStint, ...]
    observed_delivery_runs: int
    observed_penalty_runs: int
    total_partnership_runs: int
    expected_innings_runs: int | None
    reconciled: bool
    reconciliation_difference: int
    total_wickets: int
    retired_hurt_count: int
    completion_state: InningsCompletionState
    completeness: PartnershipCompleteness
    reliability: ReconstructionReliability
    is_complete_innings: bool
    warnings: tuple[PartnershipWarning, ...] = ()
    calculation_version: str = CALCULATION_VERSION


@dataclass(slots=True)
class _StintBuilder:
    stint_index: int
    partnership_index: int
    batter_ids: tuple[int, int]
    pair_key: tuple[int, int]
    start_delivery_sequence: int
    last_delivery_sequence: int
    batter_runs_by_player: dict[int, int]
    balls_faced_by_player: dict[int, int]
    runs: int = 0
    batter_runs: int = 0
    extras_runs: int = 0
    penalty_runs_excluded: int = 0
    deliveries_count: int = 0
    legal_balls: int = 0
    balls_faced: int = 0

    @classmethod
    def start(
        cls,
        *,
        stint_index: int,
        partnership_index: int,
        delivery: DeliveryEvent,
    ) -> _StintBuilder:
        pair_key = (
            min(delivery.batter_id, delivery.non_striker_id),
            max(delivery.batter_id, delivery.non_striker_id),
        )
        return cls(
            stint_index=stint_index,
            partnership_index=partnership_index,
            batter_ids=(delivery.batter_id, delivery.non_striker_id),
            pair_key=pair_key,
            start_delivery_sequence=delivery.delivery_sequence,
            last_delivery_sequence=delivery.delivery_sequence,
            batter_runs_by_player={pair_key[0]: 0, pair_key[1]: 0},
            balls_faced_by_player={pair_key[0]: 0, pair_key[1]: 0},
        )

    def add_delivery(self, delivery: DeliveryEvent) -> None:
        self.runs += delivery.partnership_runs
        self.batter_runs += delivery.batter_runs
        self.extras_runs += delivery.non_penalty_extras
        self.penalty_runs_excluded += delivery.penalty_runs
        self.deliveries_count += 1
        if delivery.is_legal_delivery:
            self.legal_balls += 1
        if delivery.wide_runs == 0:
            self.balls_faced += 1
            self.balls_faced_by_player[delivery.batter_id] += 1
        self.batter_runs_by_player[delivery.batter_id] += delivery.batter_runs
        self.last_delivery_sequence = delivery.delivery_sequence

    def finalize(
        self,
        *,
        end_reason: StintEndReason,
        dismissals: tuple[RecordedDismissal, ...] = (),
    ) -> BatterPairStint:
        p1, p2 = self.batter_ids
        player_stats = (
            StintBatterStats(
                player_id=p1,
                runs=self.batter_runs_by_player[p1],
                balls_faced=self.balls_faced_by_player[p1],
            ),
            StintBatterStats(
                player_id=p2,
                runs=self.batter_runs_by_player[p2],
                balls_faced=self.balls_faced_by_player[p2],
            ),
        )
        return BatterPairStint(
            stint_index=self.stint_index,
            partnership_index=self.partnership_index,
            batter_ids=self.batter_ids,
            pair_key=self.pair_key,
            player_stats=player_stats,
            runs=self.runs,
            batter_runs=self.batter_runs,
            extras_runs=self.extras_runs,
            penalty_runs_excluded=self.penalty_runs_excluded,
            deliveries_count=self.deliveries_count,
            legal_balls=self.legal_balls,
            balls_faced=self.balls_faced,
            start_delivery_sequence=self.start_delivery_sequence,
            end_delivery_sequence=self.last_delivery_sequence,
            end_reason=end_reason,
            dismissals=dismissals,
        )


@dataclass(slots=True)
class _PartnershipBuilder:
    partnership_index: int
    starting_wickets: int
    start_delivery_sequence: int
    last_delivery_sequence: int
    participant_ids: list[int]
    stints: list[BatterPairStint]
    dismissals: list[RecordedDismissal]
    retired_hurt_events: list[RecordedDismissal]

    @classmethod
    def start(
        cls,
        *,
        partnership_index: int,
        starting_wickets: int,
        delivery: DeliveryEvent,
    ) -> _PartnershipBuilder:
        return cls(
            partnership_index=partnership_index,
            starting_wickets=starting_wickets,
            start_delivery_sequence=delivery.delivery_sequence,
            last_delivery_sequence=delivery.delivery_sequence,
            participant_ids=[delivery.batter_id, delivery.non_striker_id],
            stints=[],
            dismissals=[],
            retired_hurt_events=[],
        )

    def ensure_participants(self, batter_id: int, non_striker_id: int) -> None:
        for player_id in (batter_id, non_striker_id):
            if player_id not in self.participant_ids:
                self.participant_ids.append(player_id)

    def finalize(
        self,
        *,
        end_reason: PartnershipEndReason,
        is_unbroken: bool | None,
    ) -> WicketPartnership:
        wickets_fallen = len(self.dismissals)
        return WicketPartnership(
            partnership_index=self.partnership_index,
            starting_wickets=self.starting_wickets,
            wickets_fallen=wickets_fallen,
            ending_wickets=self.starting_wickets + wickets_fallen,
            participant_ids=tuple(self.participant_ids),
            stints=tuple(self.stints),
            runs=sum(s.runs for s in self.stints),
            batter_runs=sum(s.batter_runs for s in self.stints),
            extras_runs=sum(s.extras_runs for s in self.stints),
            penalty_runs_excluded=sum(s.penalty_runs_excluded for s in self.stints),
            deliveries_count=sum(s.deliveries_count for s in self.stints),
            legal_balls=sum(s.legal_balls for s in self.stints),
            balls_faced=sum(s.balls_faced for s in self.stints),
            start_delivery_sequence=self.start_delivery_sequence,
            end_delivery_sequence=self.last_delivery_sequence,
            end_reason=end_reason,
            is_unbroken=is_unbroken,
            dismissals=tuple(self.dismissals),
            retired_hurt_events=tuple(self.retired_hurt_events),
        )


def _order_delivery_dismissals(
    delivery: DeliveryEvent,
) -> tuple[list[DismissalEvent], bool]:
    """
    Order dismissal events deterministically within a delivery and indicate
    whether source chronology is verified.
    """

    dismissals = list(delivery.dismissals)
    if len(dismissals) <= 1:
        return dismissals, True

    order_verified = all(
        d.event_order is not None and d.order_verified is True
        for d in dismissals
    )
    if order_verified:
        dismissals.sort(key=lambda d: d.event_order if d.event_order is not None else 0)
    return dismissals, order_verified


def _crease_role_for_dismissal(
    delivery: DeliveryEvent,
    player_out_id: int,
) -> DismissalCreaseRole:
    if player_out_id == delivery.batter_id:
        return DismissalCreaseRole.STRIKER
    if player_out_id == delivery.non_striker_id:
        return DismissalCreaseRole.NON_STRIKER
    return DismissalCreaseRole.OFF_CREASE


def reconstruct_innings_partnerships(
    deliveries: Sequence[DeliveryEvent],
    *,
    completion_state: InningsCompletionState = InningsCompletionState.UNKNOWN,
    expected_innings_runs: int | None = None,
    expected_wickets: int | None = None,
    innings_id: int | None = None,
    calculation_version: str = CALCULATION_VERSION,
) -> InningsPartnershipReconstruction:
    """
    Reconstruct ordered WicketPartnerships and BatterPairStints from typed
    delivery events using ADR-013 wicket, retired-hurt, and run-allocation rules.
    """

    if not isinstance(completion_state, InningsCompletionState):
        raise ValueError(
            "completion_state must be an InningsCompletionState member."
        )
    if innings_id is not None:
        _require_positive_int(innings_id, "innings_id")
    if expected_innings_runs is not None:
        _require_non_negative_int(expected_innings_runs, "expected_innings_runs")
    if expected_wickets is not None:
        _require_non_negative_int(expected_wickets, "expected_wickets")
    if not isinstance(calculation_version, str) or not calculation_version.strip():
        raise ValueError("calculation_version must not be empty.")

    warnings: list[PartnershipWarning] = []
    partnerships: list[WicketPartnership] = []
    all_stints: list[BatterPairStint] = []

    permanently_dismissed: set[int] = set()
    just_retired_hurt: set[int] = set()
    prev_pair_set: set[int] = set()
    prev_exited_on_crease: set[int] = set()
    prev_sequence: int | None = None

    active_partnership: _PartnershipBuilder | None = None
    active_stint: _StintBuilder | None = None

    observed_delivery_runs = 0
    observed_penalty_runs = 0
    total_wickets = 0
    retired_hurt_count = 0
    partnership_counter = 0
    stint_counter = 0

    for delivery in deliveries:
        if not isinstance(delivery, DeliveryEvent):
            raise ValueError("All items in deliveries must be DeliveryEvent instances.")

        if (
            prev_sequence is not None
            and delivery.delivery_sequence <= prev_sequence
        ):
            raise ValueError(
                f"Delivery sequence must strictly increase: "
                f"got {delivery.delivery_sequence} after {prev_sequence}."
            )
        prev_sequence = delivery.delivery_sequence

        curr_pair_set = {delivery.batter_id, delivery.non_striker_id}
        curr_pair_key = (
            min(delivery.batter_id, delivery.non_striker_id),
            max(delivery.batter_id, delivery.non_striker_id),
        )

        # Already-dismissed players cannot bat again in the same innings.
        reappeared_out = curr_pair_set & permanently_dismissed
        if reappeared_out:
            raise ValueError(
                f"Dismissed player(s) {sorted(reappeared_out)} cannot return to bat "
                f"on delivery_sequence={delivery.delivery_sequence}."
            )

        # A batter who exited retired hurt on the prior delivery must vacate the crease.
        failed_exit = curr_pair_set & just_retired_hurt
        if failed_exit:
            raise ValueError(
                f"Retired-hurt player(s) {sorted(failed_exit)} remained on crease "
                f"immediately on delivery_sequence={delivery.delivery_sequence}."
            )

        if active_stint is not None:
            if curr_pair_key != active_stint.pair_key:
                prior_stint = active_stint.finalize(
                    end_reason=StintEndReason.UNATTRIBUTED_PAIR_TRANSITION
                )
                assert active_partnership is not None
                active_partnership.stints.append(prior_stint)
                all_stints.append(prior_stint)
                warnings.append(
                    PartnershipWarning(
                        code=PartnershipWarningCode.UNATTRIBUTED_PAIR_TRANSITION,
                        message=(
                            "Batter pair changed without a preceding dismissal or "
                            "retired-hurt event; opened new stint without fabricating a wicket."
                        ),
                        delivery_sequence=delivery.delivery_sequence,
                        context=(
                            ("previous_pair", f"{active_stint.pair_key[0]},{active_stint.pair_key[1]}"),
                            ("new_pair", f"{curr_pair_key[0]},{curr_pair_key[1]}"),
                        ),
                    )
                )
                active_stint = None
        elif prev_pair_set:
            expected_survivors = prev_pair_set - prev_exited_on_crease
            missing_survivors = expected_survivors - curr_pair_set
            if missing_survivors:
                warnings.append(
                    PartnershipWarning(
                        code=PartnershipWarningCode.UNATTRIBUTED_PAIR_TRANSITION,
                        message=(
                            "Non-dismissed batter left the crease without a recorded "
                            "dismissal or retired-hurt event."
                        ),
                        delivery_sequence=delivery.delivery_sequence,
                        context=(
                            (
                                "missing_survivor_ids",
                                ",".join(str(pid) for pid in sorted(missing_survivors)),
                            ),
                        ),
                    )
                )

        if active_partnership is None:
            partnership_counter += 1
            active_partnership = _PartnershipBuilder.start(
                partnership_index=partnership_counter,
                starting_wickets=total_wickets,
                delivery=delivery,
            )
        else:
            active_partnership.ensure_participants(
                delivery.batter_id, delivery.non_striker_id
            )

        if active_stint is None:
            stint_counter += 1
            active_stint = _StintBuilder.start(
                stint_index=stint_counter,
                partnership_index=active_partnership.partnership_index,
                delivery=delivery,
            )

        # Attribute delivery runs and deliveries exactly once before processing wickets.
        active_stint.add_delivery(delivery)
        active_partnership.last_delivery_sequence = delivery.delivery_sequence

        assert delivery.total_runs is not None
        observed_delivery_runs += delivery.total_runs
        observed_penalty_runs += delivery.penalty_runs

        component_sum = delivery.partnership_runs + delivery.penalty_runs
        if delivery.total_runs != component_sum:
            warnings.append(
                PartnershipWarning(
                    code=PartnershipWarningCode.DELIVERY_RUNS_COMPONENT_MISMATCH,
                    message=(
                        "Delivery total_runs does not equal batter_runs + extras + penalty_runs; "
                        "observed values preserved without fabrication."
                    ),
                    delivery_sequence=delivery.delivery_sequence,
                    context=(
                        ("total_runs", delivery.total_runs),
                        ("component_sum", component_sum),
                    ),
                )
            )

        # Reset per-transition exit tracking before processing current delivery dismissals.
        just_retired_hurt = set()
        prev_exited_on_crease = set()
        prev_pair_set = curr_pair_set

        if delivery.dismissals:
            ordered_events, order_verified = _order_delivery_dismissals(delivery)
            if not order_verified:
                warnings.append(
                    PartnershipWarning(
                        code=PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER,
                        message=(
                            "Multiple dismissals occurred on one delivery without "
                            "verified source event order; deterministic input order retained."
                        ),
                        delivery_sequence=delivery.delivery_sequence,
                        context=(("dismissal_count", len(ordered_events)),),
                    )
                )

            recorded_events: list[RecordedDismissal] = []
            has_actual_wicket = False

            for idx, event in enumerate(ordered_events, start=1):
                if event.player_out_id in permanently_dismissed:
                    raise ValueError(
                        f"Player {event.player_out_id} is already dismissed and cannot "
                        f"be dismissed again on delivery_sequence={delivery.delivery_sequence}."
                    )

                crease_role = _crease_role_for_dismissal(delivery, event.player_out_id)
                recorded = RecordedDismissal(
                    delivery_sequence=delivery.delivery_sequence,
                    player_out_id=event.player_out_id,
                    dismissal_kind=event.dismissal_kind,
                    crease_role=crease_role,
                    counts_as_team_wicket=event.counts_as_team_wicket,
                    dismissal_event_order=(
                        event.event_order if event.event_order is not None else idx
                    ),
                    order_verified=order_verified,
                )
                recorded_events.append(recorded)

                if event.player_out_id in curr_pair_set:
                    prev_exited_on_crease.add(event.player_out_id)

                if event.is_retired_hurt:
                    retired_hurt_count += 1
                    just_retired_hurt.add(event.player_out_id)
                    active_partnership.retired_hurt_events.append(recorded)
                else:
                    has_actual_wicket = True
                    total_wickets += 1
                    permanently_dismissed.add(event.player_out_id)
                    active_partnership.dismissals.append(recorded)

            recorded_tuple = tuple(recorded_events)
            stint_reason = (
                StintEndReason.WICKET
                if has_actual_wicket
                else StintEndReason.RETIRED_HURT
            )
            closed_stint = active_stint.finalize(
                end_reason=stint_reason,
                dismissals=recorded_tuple,
            )
            active_partnership.stints.append(closed_stint)
            all_stints.append(closed_stint)
            active_stint = None

            if has_actual_wicket:
                closed_partnership = active_partnership.finalize(
                    end_reason=PartnershipEndReason.WICKET,
                    is_unbroken=False,
                )
                partnerships.append(closed_partnership)
                active_partnership = None

    # Finalize trailing open stint/partnership according to innings completion state.
    if active_stint is not None:
        stint_end_reason = (
            StintEndReason.INNINGS_COMPLETE
            if completion_state == InningsCompletionState.COMPLETED
            else StintEndReason.INCOMPLETE_INPUT
        )
        trailing_stint = active_stint.finalize(end_reason=stint_end_reason)
        assert active_partnership is not None
        active_partnership.stints.append(trailing_stint)
        all_stints.append(trailing_stint)
        active_stint = None

    if active_partnership is not None:
        if completion_state == InningsCompletionState.COMPLETED:
            part_end_reason = PartnershipEndReason.INNINGS_COMPLETE_UNBROKEN
            is_unbroken: bool | None = True
        else:
            part_end_reason = PartnershipEndReason.INCOMPLETE_INPUT
            is_unbroken = None

        trailing_partnership = active_partnership.finalize(
            end_reason=part_end_reason,
            is_unbroken=is_unbroken,
        )
        partnerships.append(trailing_partnership)
        active_partnership = None

    if not deliveries:
        warnings.append(
            PartnershipWarning(
                code=PartnershipWarningCode.EMPTY_DELIVERY_STREAM,
                message="Innings contains no delivery events.",
            )
        )

    if completion_state == InningsCompletionState.COMPLETED:
        completeness = PartnershipCompleteness.COMPLETE
        is_complete_innings = True
    elif completion_state == InningsCompletionState.INCOMPLETE:
        completeness = PartnershipCompleteness.INCOMPLETE
        is_complete_innings = False
        warnings.append(
            PartnershipWarning(
                code=PartnershipWarningCode.INCOMPLETE_INNINGS_INPUT,
                message=(
                    "Innings input is marked incomplete; open partnership cannot be "
                    "treated as a completed unbroken stand."
                ),
            )
        )
    else:
        completeness = PartnershipCompleteness.UNKNOWN
        is_complete_innings = False
        warnings.append(
            PartnershipWarning(
                code=PartnershipWarningCode.UNKNOWN_INNINGS_COMPLETION,
                message=(
                    "Innings completion state is unknown; open stand cannot be "
                    "assumed unbroken at innings end."
                ),
            )
        )

    total_partnership_runs = sum(p.runs for p in partnerships)
    reconstructed_innings_runs = total_partnership_runs + observed_penalty_runs
    target_runs = (
        expected_innings_runs
        if expected_innings_runs is not None
        else observed_delivery_runs
    )
    # Compares target_runs against reconstructed partnership + penalty runs; does
    # not independently establish reconciliation if total_runs != components.
    reconciliation_difference = target_runs - reconstructed_innings_runs

    components_match_observed = observed_delivery_runs == reconstructed_innings_runs
    expected_matches_observed = (
        expected_innings_runs is None
        or expected_innings_runs == observed_delivery_runs
    )
    reconciled = (
        reconciliation_difference == 0
        and components_match_observed
        and expected_matches_observed
    )

    if not reconciled and (
        expected_innings_runs is not None
        and (
            expected_innings_runs != reconstructed_innings_runs
            or expected_innings_runs != observed_delivery_runs
        )
    ):
        warnings.append(
            PartnershipWarning(
                code=PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH,
                message=(
                    "Expected innings runs do not reconcile with partnership runs "
                    "plus penalty runs."
                ),
                context=(
                    ("expected_innings_runs", expected_innings_runs),
                    ("observed_delivery_runs", observed_delivery_runs),
                    ("reconstructed_innings_runs", reconstructed_innings_runs),
                    ("difference", reconciliation_difference),
                ),
            )
        )

    wickets_mismatch = (
        expected_wickets is not None and expected_wickets != total_wickets
    )
    if wickets_mismatch:
        assert expected_wickets is not None
        warnings.append(
            PartnershipWarning(
                code=PartnershipWarningCode.WICKETS_RECONCILIATION_MISMATCH,
                message=(
                    "Expected innings wickets do not match reconstructed actual "
                    "team wickets (excluding retired hurt)."
                ),
                context=(
                    ("expected_wickets", expected_wickets),
                    ("reconstructed_wickets", total_wickets),
                ),
            )
        )

    if not reconciled or wickets_mismatch:
        reliability = ReconstructionReliability.UNRECONCILED
    elif any(
        w.code
        in {
            PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER,
            PartnershipWarningCode.UNATTRIBUTED_PAIR_TRANSITION,
        }
        for w in warnings
    ):
        reliability = ReconstructionReliability.AMBIGUOUS
    else:
        reliability = ReconstructionReliability.EXACT

    return InningsPartnershipReconstruction(
        innings_id=innings_id,
        partnerships=tuple(partnerships),
        stints=tuple(all_stints),
        observed_delivery_runs=observed_delivery_runs,
        observed_penalty_runs=observed_penalty_runs,
        total_partnership_runs=total_partnership_runs,
        expected_innings_runs=expected_innings_runs,
        reconciled=reconciled,
        reconciliation_difference=reconciliation_difference,
        total_wickets=total_wickets,
        retired_hurt_count=retired_hurt_count,
        completion_state=completion_state,
        completeness=completeness,
        reliability=reliability,
        is_complete_innings=is_complete_innings,
        warnings=tuple(warnings),
        calculation_version=calculation_version,
    )
