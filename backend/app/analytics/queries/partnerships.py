from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.analytics.domain.partnerships import (
    DeliveryEvent,
    DismissalEvent,
    InningsCompletionState,
    InningsPartnershipReconstruction,
    reconstruct_innings_partnerships,
)
from app.analytics.queries.aggregations import (
    InningsAggregateRow,
    fetch_innings_aggregates,
)
from app.analytics.queries.scope import (
    AnalyticsScope,
    InningsScopeRow,
    SuperOverFilter,
    _require_positive_int,
    fetch_innings_scope,
)
from app.database.enums import DismissalKind
from app.database.models.delivery import Delivery
from app.database.models.delivery_fielder import DeliveryFielder
from app.database.models.delivery_wicket import DeliveryWicket
from app.database.models.innings import Innings
from app.database.models.match import Match
from app.database.models.season import Season
from app.database.models.team import Team


@dataclass(slots=True, frozen=True)
class PersistedFielderRow:
    """Fielder participation row keyed to its DeliveryWicket."""

    delivery_fielder_id: int
    delivery_wicket_id: int
    fielder_id: int


@dataclass(slots=True, frozen=True)
class PersistedWicketRow:
    """Wicket row ordered deterministically by ``DeliveryWicket.id``."""

    delivery_wicket_id: int
    delivery_id: int
    player_out_id: int
    dismissal_kind: DismissalKind
    is_bowler_wicket: bool
    fielders: tuple[PersistedFielderRow, ...] = ()


@dataclass(slots=True, frozen=True)
class PersistedDeliveryRow:
    """Delivery row paired with independently fetched 0..N wicket events."""

    delivery_id: int
    innings_id: int
    ball_number: int
    over_number: int
    ball_in_over: int
    batter_id: int
    bowler_id: int
    non_striker_id: int
    batter_runs: int
    wide_runs: int
    noball_runs: int
    bye_runs: int
    legbye_runs: int
    penalty_runs: int
    total_runs: int
    is_legal_delivery: bool
    wickets: tuple[PersistedWicketRow, ...] = ()


@dataclass(slots=True, frozen=True)
class PreparedInningsPartnershipInput:
    """
    Validated P0.2 domain input bundle prepared from persisted database rows.

    Preserves multi-wicket chronology ambiguity (`order_verified=False` whenever
    a delivery has 2+ persisted ``DeliveryWicket`` rows) and passes persisted
    ``Innings.runs`` and ``Innings.wickets`` as reconciliation expectations
    without modifying values to force reconciliation.
    """

    innings: InningsScopeRow
    deliveries: tuple[DeliveryEvent, ...]
    completion_state: InningsCompletionState
    expected_innings_runs: int
    expected_wickets: int
    has_empty_delivery_stream: bool
    has_unverified_multi_wicket_order: bool
    multi_wicket_deliveries_count: int
    component_mismatch_deliveries_count: int
    actual_team_wickets_observed: int
    retired_hurt_events_observed: int
    persisted_wickets_reflects_retired_hurt: bool

    def reconstruct(self) -> InningsPartnershipReconstruction:
        """Run pure P0.2 partnership reconstruction on this prepared input."""

        return reconstruct_innings_partnerships(
            self.deliveries,
            completion_state=self.completion_state,
            expected_innings_runs=self.expected_innings_runs,
            expected_wickets=self.expected_wickets,
            innings_id=self.innings.innings_id,
        )


@dataclass(slots=True, frozen=True)
class PersistedPartnershipBundle:
    """Combined prepared P0.3 DB input and pure P0.2 reconstruction output."""

    prepared_input: PreparedInningsPartnershipInput
    reconstruction: InningsPartnershipReconstruction


@dataclass(slots=True, frozen=True)
class InningsDataQualitySummary:
    """
    Source-completeness and integrity observations for a persisted innings.
    """

    innings_id: int
    match_id: int
    match_source_id: str
    innings_number: int
    is_super_over: bool
    has_empty_delivery_stream: bool
    runs_match_persisted: bool
    balls_match_persisted: bool
    wickets_match_actual_team: bool
    wickets_match_total_rows: bool
    persisted_wickets_reflects_retired_hurt: bool
    multi_wicket_deliveries_count: int
    component_mismatch_deliveries_count: int
    caught_without_fielder_rows: int

    @classmethod
    def from_aggregate(
        cls,
        agg: InningsAggregateRow,
    ) -> InningsDataQualitySummary:
        if not agg.persisted_reconciliation_applicable:
            raise ValueError(
                "InningsDataQualitySummary requires un-windowed whole-innings aggregates."
            )
        assert agg.runs_match_persisted is not None
        assert agg.balls_match_persisted is not None
        assert agg.wickets_match_actual_team is not None
        assert agg.wickets_match_total_rows is not None
        assert agg.persisted_wickets_reflects_retired_hurt is not None

        return cls(
            innings_id=agg.innings_id,
            match_id=agg.match_id,
            match_source_id=agg.match_source_id,
            innings_number=agg.innings_number,
            is_super_over=agg.is_super_over,
            has_empty_delivery_stream=agg.has_empty_delivery_stream,
            runs_match_persisted=agg.runs_match_persisted,
            balls_match_persisted=agg.balls_match_persisted,
            wickets_match_actual_team=agg.wickets_match_actual_team,
            wickets_match_total_rows=agg.wickets_match_total_rows,
            persisted_wickets_reflects_retired_hurt=(
                agg.persisted_wickets_reflects_retired_hurt
            ),
            multi_wicket_deliveries_count=agg.multi_wicket_deliveries_count,
            component_mismatch_deliveries_count=(
                agg.component_mismatch_deliveries_count
            ),
            caught_without_fielder_rows=agg.caught_without_fielder_rows,
        )


def _map_persisted_deliveries_by_innings(
    delivery_rows: Sequence[object],
    wicket_rows: Sequence[object],
    fielder_rows: Sequence[object],
) -> dict[int, tuple[PersistedDeliveryRow, ...]]:
    """
    Assemble persisted delivery, wicket, and fielder rows grouped by ``innings_id``
    preserving deterministic delivery and wicket ordering.
    """

    fielders_by_wicket_id: dict[int, list[PersistedFielderRow]] = defaultdict(list)
    for f in fielder_rows:
        fielders_by_wicket_id[f.delivery_wicket_id].append(
            PersistedFielderRow(
                delivery_fielder_id=f.id,
                delivery_wicket_id=f.delivery_wicket_id,
                fielder_id=f.fielder_id,
            )
        )

    wickets_by_delivery_id: dict[int, list[PersistedWicketRow]] = defaultdict(list)
    for w in wicket_rows:
        wickets_by_delivery_id[w.delivery_id].append(
            PersistedWicketRow(
                delivery_wicket_id=w.id,
                delivery_id=w.delivery_id,
                player_out_id=w.player_out_id,
                dismissal_kind=w.dismissal_kind,
                is_bowler_wicket=w.is_bowler_wicket,
                fielders=tuple(fielders_by_wicket_id.get(w.id, ())),
            )
        )

    deliveries_by_innings: dict[int, list[PersistedDeliveryRow]] = defaultdict(list)
    for d in delivery_rows:
        deliveries_by_innings[d.innings_id].append(
            PersistedDeliveryRow(
                delivery_id=d.id,
                innings_id=d.innings_id,
                ball_number=d.ball_number,
                over_number=d.over_number,
                ball_in_over=d.ball_in_over,
                batter_id=d.batter_id,
                bowler_id=d.bowler_id,
                non_striker_id=d.non_striker_id,
                batter_runs=d.batter_runs,
                wide_runs=d.wide_runs,
                noball_runs=d.noball_runs,
                bye_runs=d.bye_runs,
                legbye_runs=d.legbye_runs,
                penalty_runs=d.penalty_runs,
                total_runs=d.total_runs,
                is_legal_delivery=d.is_legal_delivery,
                wickets=tuple(wickets_by_delivery_id.get(d.id, ())),
            )
        )

    return {iid: tuple(items) for iid, items in deliveries_by_innings.items()}


def _fetch_deliveries_and_wickets_chunk(
    session: Session,
    chunk_innings_ids: Sequence[int],
    *,
    include_fielders: bool,
) -> dict[int, tuple[PersistedDeliveryRow, ...]]:
    delivery_rows = session.execute(
        select(
            Delivery.id,
            Delivery.innings_id,
            Delivery.ball_number,
            Delivery.over_number,
            Delivery.ball_in_over,
            Delivery.batter_id,
            Delivery.bowler_id,
            Delivery.non_striker_id,
            Delivery.batter_runs,
            Delivery.wide_runs,
            Delivery.noball_runs,
            Delivery.bye_runs,
            Delivery.legbye_runs,
            Delivery.penalty_runs,
            Delivery.total_runs,
            Delivery.is_legal_delivery,
        )
        .where(Delivery.innings_id.in_(chunk_innings_ids))
        .order_by(
            Delivery.innings_id.asc(),
            Delivery.ball_number.asc(),
            Delivery.id.asc(),
        )
    ).all()

    if not delivery_rows:
        return {iid: () for iid in chunk_innings_ids}

    wicket_rows = session.execute(
        select(
            DeliveryWicket.id,
            DeliveryWicket.delivery_id,
            DeliveryWicket.player_out_id,
            DeliveryWicket.dismissal_kind,
            DeliveryWicket.is_bowler_wicket,
        )
        .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
        .where(Delivery.innings_id.in_(chunk_innings_ids))
        .order_by(
            Delivery.innings_id.asc(),
            Delivery.ball_number.asc(),
            DeliveryWicket.id.asc(),
        )
    ).all()

    fielder_rows: Sequence[object] = ()
    if include_fielders and wicket_rows:
        fielder_rows = session.execute(
            select(
                DeliveryFielder.id,
                DeliveryFielder.delivery_wicket_id,
                DeliveryFielder.fielder_id,
            )
            .join(
                DeliveryWicket,
                DeliveryFielder.delivery_wicket_id == DeliveryWicket.id,
            )
            .join(Delivery, DeliveryWicket.delivery_id == Delivery.id)
            .where(Delivery.innings_id.in_(chunk_innings_ids))
            .order_by(DeliveryWicket.id.asc(), DeliveryFielder.id.asc())
        ).all()

    grouped = _map_persisted_deliveries_by_innings(
        delivery_rows, wicket_rows, fielder_rows
    )
    return {iid: grouped.get(iid, ()) for iid in chunk_innings_ids}


def fetch_deliveries_and_wickets_for_innings_ids(
    session: Session,
    innings_ids: Sequence[int],
    *,
    include_fielders: bool = False,
    batch_size: int = 50,
) -> dict[int, tuple[PersistedDeliveryRow, ...]]:
    """
    Fetch deliveries, 0..N wickets per delivery, and optional fielders for
    multiple ``innings_ids`` in bounded SQL batches using independent grain queries.

    Nonexistent ``innings_ids`` are omitted from the returned mapping, while
    existing innings with zero deliveries map to ``()``.
    """

    _require_positive_int(batch_size, "batch_size")
    unique_ids = sorted(set(innings_ids))
    for iid in unique_ids:
        _require_positive_int(iid, "innings_id")
    if not unique_ids:
        return {}

    result: dict[int, tuple[PersistedDeliveryRow, ...]] = {}
    for start in range(0, len(unique_ids), batch_size):
        chunk = unique_ids[start : start + batch_size]
        existing_ids = sorted(
            session.scalars(
                select(Innings.id)
                .where(Innings.id.in_(chunk))
                .order_by(Innings.id.asc())
            ).all()
        )
        if not existing_ids:
            continue
        result.update(
            _fetch_deliveries_and_wickets_chunk(
                session,
                existing_ids,
                include_fielders=include_fielders,
            )
        )
    return result


def fetch_innings_deliveries_and_wickets(
    session: Session,
    innings_id: int,
    *,
    include_fielders: bool = False,
    verify_innings_exists: bool = True,
) -> tuple[PersistedDeliveryRow, ...] | None:
    """
    Fetch deliveries, 0..N wickets per delivery, and optional fielders for one
    ``innings_id`` using independent grain queries to prevent row multiplication.

    Returns ``None`` if ``innings_id`` does not exist when
    ``verify_innings_exists=True``.
    """

    _require_positive_int(innings_id, "innings_id")

    if verify_innings_exists:
        innings_exists = session.scalar(
            select(Innings.id).where(Innings.id == innings_id).limit(1)
        )
        if innings_exists is None:
            return None

    grouped = _fetch_deliveries_and_wickets_chunk(
        session,
        (innings_id,),
        include_fielders=include_fielders,
    )
    return grouped.get(innings_id, ())


def _derive_completion_state(
    innings: InningsScopeRow,
    deliveries: tuple[PersistedDeliveryRow, ...],
    *,
    actual_team_wickets: int,
    retired_hurt_events: int,
) -> InningsCompletionState:
    """
    Conservatively derive completion state from persisted evidence.

    Never infers ``COMPLETED`` merely because an ``innings`` row exists or from
    an empty delivery stream, because the current schema lacks an explicit
    innings-completion/curtailment flag.
    """

    if not deliveries:
        if (
            innings.persisted_runs > 0
            or innings.persisted_wickets > 0
            or innings.persisted_balls > 0
        ):
            return InningsCompletionState.INCOMPLETE
        return InningsCompletionState.UNKNOWN

    delivery_runs = sum(d.total_runs for d in deliveries)
    legal_balls = sum(1 for d in deliveries if d.is_legal_delivery)
    total_wicket_rows = actual_team_wickets + retired_hurt_events

    if (
        delivery_runs != innings.persisted_runs
        or legal_balls != innings.persisted_balls
        or (
            actual_team_wickets != innings.persisted_wickets
            and total_wicket_rows != innings.persisted_wickets
        )
    ):
        return InningsCompletionState.INCOMPLETE

    return InningsCompletionState.UNKNOWN


def _build_prepared_partnership_input(
    innings_row: InningsScopeRow,
    persisted_deliveries: tuple[PersistedDeliveryRow, ...],
    *,
    completion_state: InningsCompletionState | None = None,
) -> PreparedInningsPartnershipInput:
    """
    Map persisted innings metadata and delivery rows into a pure P0.2 domain
    input bundle, marking multi-wicket deliveries ``order_verified=False``.
    """

    domain_deliveries: list[DeliveryEvent] = []
    multi_wicket_deliveries_count = 0
    component_mismatch_count = 0
    actual_team_wickets = 0
    retired_hurt_events = 0

    for d in persisted_deliveries:
        component_sum = (
            d.batter_runs
            + d.wide_runs
            + d.noball_runs
            + d.bye_runs
            + d.legbye_runs
            + d.penalty_runs
        )
        if d.total_runs != component_sum:
            component_mismatch_count += 1

        is_multi_wicket = len(d.wickets) >= 2
        if is_multi_wicket:
            multi_wicket_deliveries_count += 1

        dismissal_events: list[DismissalEvent] = []
        for w in d.wickets:
            if w.dismissal_kind == DismissalKind.RETIRED_HURT:
                retired_hurt_events += 1
            else:
                actual_team_wickets += 1

            dismissal_events.append(
                DismissalEvent(
                    player_out_id=w.player_out_id,
                    dismissal_kind=w.dismissal_kind.value,
                    event_order=None,
                    order_verified=False if is_multi_wicket else None,
                )
            )

        domain_deliveries.append(
            DeliveryEvent(
                delivery_sequence=d.ball_number,
                batter_id=d.batter_id,
                non_striker_id=d.non_striker_id,
                batter_runs=d.batter_runs,
                wide_runs=d.wide_runs,
                noball_runs=d.noball_runs,
                bye_runs=d.bye_runs,
                legbye_runs=d.legbye_runs,
                penalty_runs=d.penalty_runs,
                total_runs=d.total_runs,
                is_legal_delivery=d.is_legal_delivery,
                dismissals=tuple(dismissal_events),
            )
        )

    effective_completion = (
        completion_state
        if completion_state is not None
        else _derive_completion_state(
            innings_row,
            persisted_deliveries,
            actual_team_wickets=actual_team_wickets,
            retired_hurt_events=retired_hurt_events,
        )
    )

    persisted_reflects_rh = (
        retired_hurt_events > 0
        and innings_row.persisted_wickets
        == actual_team_wickets + retired_hurt_events
    )

    return PreparedInningsPartnershipInput(
        innings=innings_row,
        deliveries=tuple(domain_deliveries),
        completion_state=effective_completion,
        expected_innings_runs=innings_row.persisted_runs,
        expected_wickets=innings_row.persisted_wickets,
        has_empty_delivery_stream=(len(persisted_deliveries) == 0),
        has_unverified_multi_wicket_order=(multi_wicket_deliveries_count > 0),
        multi_wicket_deliveries_count=multi_wicket_deliveries_count,
        component_mismatch_deliveries_count=component_mismatch_count,
        actual_team_wickets_observed=actual_team_wickets,
        retired_hurt_events_observed=retired_hurt_events,
        persisted_wickets_reflects_retired_hurt=persisted_reflects_rh,
    )


def _fetch_innings_scope_rows_for_chunk(
    session: Session,
    chunk_innings_ids: Sequence[int],
) -> tuple[InningsScopeRow, ...]:
    batting_team = aliased(Team)
    bowling_team = aliased(Team)

    rows = session.execute(
        select(
            Innings.id.label("innings_id"),
            Match.id.label("match_id"),
            Match.source_id.label("match_source_id"),
            Season.league_id.label("league_id"),
            Season.id.label("season_id"),
            Season.year.label("season_year"),
            Match.match_date.label("match_date"),
            Match.venue_id.label("venue_id"),
            Innings.innings_number.label("innings_number"),
            Innings.is_super_over.label("is_super_over"),
            Innings.batting_team_id.label("batting_team_id"),
            batting_team.full_name.label("batting_team_name"),
            Innings.bowling_team_id.label("bowling_team_id"),
            bowling_team.full_name.label("bowling_team_name"),
            Innings.runs.label("persisted_runs"),
            Innings.wickets.label("persisted_wickets"),
            Innings.balls.label("persisted_balls"),
        )
        .join(Match, Innings.match_id == Match.id)
        .join(Season, Match.season_id == Season.id)
        .join(batting_team, Innings.batting_team_id == batting_team.id)
        .join(bowling_team, Innings.bowling_team_id == bowling_team.id)
        .where(Innings.id.in_(chunk_innings_ids))
        .order_by(
            Match.match_date.asc(),
            Match.id.asc(),
            Innings.innings_number.asc(),
        )
    ).all()

    return tuple(
        InningsScopeRow(
            innings_id=row.innings_id,
            match_id=row.match_id,
            match_source_id=row.match_source_id,
            league_id=row.league_id,
            season_id=row.season_id,
            season_year=row.season_year,
            match_date=row.match_date,
            venue_id=row.venue_id,
            innings_number=row.innings_number,
            is_super_over=row.is_super_over,
            batting_team_id=row.batting_team_id,
            batting_team_name=row.batting_team_name,
            bowling_team_id=row.bowling_team_id,
            bowling_team_name=row.bowling_team_name,
            persisted_runs=row.persisted_runs,
            persisted_wickets=row.persisted_wickets,
            persisted_balls=row.persisted_balls,
        )
        for row in rows
    )


def _validate_completion_overrides(
    completion_overrides: Mapping[int, InningsCompletionState] | None,
) -> None:
    if completion_overrides is not None:
        for ov_id, ov_state in completion_overrides.items():
            _require_positive_int(ov_id, "completion_overrides key")
            if not isinstance(ov_state, InningsCompletionState):
                raise ValueError(
                    "completion_overrides values must be InningsCompletionState members."
                )


def _index_innings_scope_rows(
    innings_rows: Sequence[InningsScopeRow],
) -> dict[int, InningsScopeRow]:
    by_id: dict[int, InningsScopeRow] = {}
    for row in innings_rows:
        if not isinstance(row, InningsScopeRow):
            raise ValueError("innings_rows must contain InningsScopeRow instances.")
        _require_positive_int(row.innings_id, "innings_id")
        existing = by_id.get(row.innings_id)
        if existing is not None and existing != row:
            raise ValueError(
                f"Conflicting InningsScopeRow entries provided for innings_id={row.innings_id}."
            )
        by_id[row.innings_id] = row
    return by_id


def _prepare_batch_chunk_from_scope_rows(
    session: Session,
    scope_rows: Sequence[InningsScopeRow],
    *,
    completion_overrides: Mapping[int, InningsCompletionState] | None,
) -> dict[int, PreparedInningsPartnershipInput]:
    existing_ids = [row.innings_id for row in scope_rows]
    deliveries_map = _fetch_deliveries_and_wickets_chunk(
        session,
        existing_ids,
        include_fielders=False,
    )
    chunk_result: dict[int, PreparedInningsPartnershipInput] = {}
    for innings_row in scope_rows:
        override = (
            completion_overrides.get(innings_row.innings_id)
            if completion_overrides is not None
            else None
        )
        chunk_result[innings_row.innings_id] = _build_prepared_partnership_input(
            innings_row,
            deliveries_map.get(innings_row.innings_id, ()),
            completion_state=override,
        )
    return chunk_result


def prepare_batch_innings_partnership_inputs_for_rows(
    session: Session,
    innings_rows: Sequence[InningsScopeRow],
    *,
    completion_overrides: Mapping[int, InningsCompletionState] | None = None,
    batch_size: int = 50,
) -> dict[int, PreparedInningsPartnershipInput]:
    """
    Prepare pure P0.2 partnership reconstruction inputs from already-fetched
    ``InningsScopeRow`` instances in bounded SQL batches without repeating
    innings-scope queries.
    """

    _require_positive_int(batch_size, "batch_size")
    _validate_completion_overrides(completion_overrides)
    rows_by_id = _index_innings_scope_rows(innings_rows)
    if not rows_by_id:
        return {}

    ordered_rows = [rows_by_id[iid] for iid in sorted(rows_by_id)]
    prepared: dict[int, PreparedInningsPartnershipInput] = {}
    for start in range(0, len(ordered_rows), batch_size):
        chunk_rows = ordered_rows[start : start + batch_size]
        prepared.update(
            _prepare_batch_chunk_from_scope_rows(
                session,
                chunk_rows,
                completion_overrides=completion_overrides,
            )
        )
    return prepared


def prepare_batch_innings_partnership_inputs(
    session: Session,
    innings_ids: Sequence[int],
    *,
    completion_overrides: Mapping[int, InningsCompletionState] | None = None,
    batch_size: int = 50,
    innings_rows: Sequence[InningsScopeRow] | None = None,
) -> dict[int, PreparedInningsPartnershipInput]:
    """
    Prepare pure P0.2 partnership reconstruction inputs for multiple
    ``innings_ids`` in bounded SQL batches, keeping query count constant per batch.

    When ``innings_rows`` are supplied, already-fetched ``InningsScopeRow``
    entries are reused directly to avoid repeating ``fetch_innings_scope`` queries.
    Nonexistent ``innings_ids`` are omitted from the returned mapping.
    """

    _require_positive_int(batch_size, "batch_size")
    unique_ids = sorted(set(innings_ids))
    for iid in unique_ids:
        _require_positive_int(iid, "innings_id")
    _validate_completion_overrides(completion_overrides)
    provided_by_id = (
        _index_innings_scope_rows(innings_rows)
        if innings_rows is not None
        else None
    )

    if not unique_ids:
        return {}

    prepared: dict[int, PreparedInningsPartnershipInput] = {}
    for start in range(0, len(unique_ids), batch_size):
        chunk = unique_ids[start : start + batch_size]
        if provided_by_id is not None and all(iid in provided_by_id for iid in chunk):
            scope_rows: Sequence[InningsScopeRow] = tuple(
                provided_by_id[iid] for iid in chunk
            )
        elif provided_by_id is not None:
            missing_ids = [iid for iid in chunk if iid not in provided_by_id]
            fetched = (
                _fetch_innings_scope_rows_for_chunk(session, missing_ids)
                if missing_ids
                else ()
            )
            fetched_by_id = {row.innings_id: row for row in fetched}
            scope_rows = tuple(
                provided_by_id[iid] if iid in provided_by_id else fetched_by_id[iid]
                for iid in chunk
                if iid in provided_by_id or iid in fetched_by_id
            )
        else:
            scope_rows = _fetch_innings_scope_rows_for_chunk(session, chunk)

        if not scope_rows:
            continue

        prepared.update(
            _prepare_batch_chunk_from_scope_rows(
                session,
                scope_rows,
                completion_overrides=completion_overrides,
            )
        )

    return prepared


def prepare_innings_partnership_input_for_row(
    session: Session,
    innings_row: InningsScopeRow,
    *,
    completion_state: InningsCompletionState | None = None,
) -> PreparedInningsPartnershipInput:
    """
    Prepare P0.2 partnership reconstruction inputs from an already-fetched
    ``InningsScopeRow`` without repeating the ``fetch_innings_scope`` query.
    """

    if completion_state is not None and not isinstance(
        completion_state, InningsCompletionState
    ):
        raise ValueError(
            "completion_state must be an InningsCompletionState member."
        )

    persisted_deliveries = fetch_innings_deliveries_and_wickets(
        session,
        innings_row.innings_id,
        include_fielders=False,
        verify_innings_exists=False,
    )
    assert persisted_deliveries is not None

    return _build_prepared_partnership_input(
        innings_row,
        persisted_deliveries,
        completion_state=completion_state,
    )


def prepare_innings_partnership_input(
    session: Session,
    innings_id: int,
    *,
    completion_state: InningsCompletionState | None = None,
) -> PreparedInningsPartnershipInput | None:
    """
    Prepare pure P0.2 partnership reconstruction inputs from persisted rows for
    one ``innings_id``.

    Multi-wicket deliveries are explicitly marked ``order_verified=False`` (with
    ``event_order=None``) so ``DeliveryWicket.id`` insertion order is never
    mistaken for verified source chronology.
    """

    _require_positive_int(innings_id, "innings_id")
    if completion_state is not None and not isinstance(
        completion_state, InningsCompletionState
    ):
        raise ValueError(
            "completion_state must be an InningsCompletionState member."
        )

    scoped_rows = fetch_innings_scope(
        session,
        AnalyticsScope(
            innings_id=innings_id,
            super_over_filter=SuperOverFilter.INCLUDE,
        ),
    )
    if not scoped_rows:
        return None
    innings_row = scoped_rows[0]

    persisted_deliveries = fetch_innings_deliveries_and_wickets(
        session,
        innings_id,
        include_fielders=False,
        verify_innings_exists=False,
    )
    assert persisted_deliveries is not None

    return _build_prepared_partnership_input(
        innings_row,
        persisted_deliveries,
        completion_state=completion_state,
    )


def reconstruct_persisted_innings_partnerships(
    session: Session,
    innings_id: int,
    *,
    completion_state: InningsCompletionState | None = None,
) -> PersistedPartnershipBundle | None:
    """
    Convenience read-only bridge loading persisted innings deliveries/wickets
    and executing pure P0.2 partnership reconstruction.
    """

    prepared = prepare_innings_partnership_input(
        session,
        innings_id,
        completion_state=completion_state,
    )
    if prepared is None:
        return None
    return PersistedPartnershipBundle(
        prepared_input=prepared,
        reconstruction=prepared.reconstruct(),
    )


def fetch_innings_quality_observations(
    session: Session,
    scope: AnalyticsScope = AnalyticsScope(),
) -> tuple[InningsDataQualitySummary, ...]:
    """
    Retrieve grain-safe data-quality and reconciliation observations per innings.
    """

    if scope.over_start is not None or scope.over_end is not None:
        raise ValueError(
            "Innings data-quality observations cannot be computed with phase over filters."
        )
    aggregates = fetch_innings_aggregates(session, scope)
    return tuple(
        InningsDataQualitySummary.from_aggregate(agg) for agg in aggregates
    )
