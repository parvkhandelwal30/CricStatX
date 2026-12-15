from __future__ import annotations

import inspect
import unittest

from app.analytics.domain import (
    CALCULATION_VERSION,
    DeliveryEvent,
    DismissalCreaseRole,
    DismissalEvent,
    InningsCompletionState,
    PartnershipCompleteness,
    PartnershipEndReason,
    PartnershipWarningCode,
    RETIRED_HURT_KIND,
    RETIRED_OUT_KIND,
    ReconstructionReliability,
    StintEndReason,
    partnerships as partnerships_module,
    reconstruct_innings_partnerships,
)
from app.database.enums import DismissalKind


class StageP02PartnershipDomainTests(unittest.TestCase):
    """Comprehensive pure-domain unit tests for Milestone 2 Stage P0.2."""

    def test_module_has_no_sqlalchemy_or_fastapi_dependencies(self) -> None:
        source = inspect.getsource(partnerships_module)
        self.assertNotIn("sqlalchemy", source)
        self.assertNotIn("fastapi", source)
        self.assertNotIn("app.database", source)

    def test_normal_completed_innings_with_multiple_partnerships_and_extras(self) -> None:
        deliveries = [
            # Over/stand 1: batters 1 & 2, includes dot, wide, no-ball, bye, legbye, penalty
            DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=0),
            DeliveryEvent(2, batter_id=1, non_striker_id=2, batter_runs=4),
            DeliveryEvent(3, batter_id=2, non_striker_id=1, wide_runs=1, total_runs=1),
            DeliveryEvent(4, batter_id=2, non_striker_id=1, noball_runs=1, batter_runs=2),
            DeliveryEvent(5, batter_id=1, non_striker_id=2, bye_runs=4),
            DeliveryEvent(6, batter_id=2, non_striker_id=1, legbye_runs=1),
            DeliveryEvent(7, batter_id=1, non_striker_id=2, penalty_runs=5, batter_runs=1),
            DeliveryEvent(
                8,
                batter_id=1,
                non_striker_id=2,
                batter_runs=0,
                dismissals=(DismissalEvent(player_out_id=1, dismissal_kind=DismissalKind.BOWLED),),
            ),
            # Stand 2: batters 2 & 3 unbroken until innings completion
            DeliveryEvent(9, batter_id=3, non_striker_id=2, batter_runs=6),
            DeliveryEvent(10, batter_id=2, non_striker_id=3, batter_runs=1),
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=26,
            expected_wickets=1,
        )

        self.assertEqual(result.calculation_version, CALCULATION_VERSION)
        self.assertTrue(result.is_complete_innings)
        self.assertEqual(result.completeness, PartnershipCompleteness.COMPLETE)
        self.assertEqual(result.reliability, ReconstructionReliability.EXACT)
        self.assertTrue(result.reconciled)
        self.assertEqual(result.reconciliation_difference, 0)
        self.assertEqual(result.warnings, ())
        self.assertEqual(result.observed_delivery_runs, 26)
        self.assertEqual(result.observed_penalty_runs, 5)
        self.assertEqual(result.total_partnership_runs, 21)
        self.assertEqual(
            result.total_partnership_runs + result.observed_penalty_runs,
            result.observed_delivery_runs,
        )
        self.assertEqual(result.total_wickets, 1)
        self.assertEqual(result.retired_hurt_count, 0)
        self.assertEqual(len(result.partnerships), 2)
        self.assertEqual(len(result.stints), 2)

        p1, p2 = result.partnerships
        self.assertEqual(p1.partnership_index, 1)
        self.assertEqual(p1.starting_wickets, 0)
        self.assertEqual(p1.wickets_fallen, 1)
        self.assertEqual(p1.ending_wickets, 1)
        self.assertEqual(p1.participant_ids, (1, 2))
        self.assertEqual(p1.runs, 14)  # 4 + 1(w) + (1+2)(nb) + 4(b) + 1(lb) + 1(bat); excludes 5 pen
        self.assertEqual(p1.batter_runs, 7)
        self.assertEqual(p1.extras_runs, 7)
        self.assertEqual(p1.penalty_runs_excluded, 5)
        self.assertEqual(p1.deliveries_count, 8)
        self.assertEqual(p1.legal_balls, 6)  # 8 deliveries - 1 wide - 1 no-ball
        self.assertEqual(p1.balls_faced, 7)  # 8 deliveries - 1 wide (no-ball counts as faced)
        self.assertEqual(p1.end_reason, PartnershipEndReason.WICKET)
        self.assertFalse(p1.is_unbroken)
        self.assertEqual(p1.dismissals[0].crease_role, DismissalCreaseRole.STRIKER)

        # Verify individual batter stats inside Stint 1 never absorb extras or penalty runs.
        s1_stats = {s.player_id: s for s in p1.stints[0].player_stats}
        self.assertEqual((s1_stats[1].runs, s1_stats[1].balls_faced), (5, 5))
        self.assertEqual((s1_stats[2].runs, s1_stats[2].balls_faced), (2, 2))

        self.assertEqual(p2.partnership_index, 2)
        self.assertEqual(p2.starting_wickets, 1)
        self.assertEqual(p2.wickets_fallen, 0)
        self.assertEqual(p2.participant_ids, (3, 2))
        self.assertEqual(p2.runs, 7)
        self.assertEqual(p2.end_reason, PartnershipEndReason.INNINGS_COMPLETE_UNBROKEN)
        self.assertTrue(p2.is_unbroken)

    def test_single_wicket_closed_on_final_ball_creates_no_phantom_stand(self) -> None:
        deliveries = [
            DeliveryEvent(1, batter_id=10, non_striker_id=11, batter_runs=2),
            DeliveryEvent(
                2,
                batter_id=10,
                non_striker_id=11,
                batter_runs=0,
                dismissals=(DismissalEvent(player_out_id=10, dismissal_kind="caught"),),
            ),
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=2,
            expected_wickets=1,
        )

        self.assertEqual(len(result.partnerships), 1)
        self.assertEqual(len(result.stints), 1)
        self.assertEqual(result.partnerships[0].runs, 2)
        self.assertEqual(result.partnerships[0].end_reason, PartnershipEndReason.WICKET)
        self.assertFalse(result.partnerships[0].is_unbroken)
        self.assertTrue(result.is_complete_innings)
        self.assertTrue(result.reconciled)

    def test_no_wicket_and_incomplete_innings_never_marked_complete_or_unbroken(self) -> None:
        deliveries = [
            DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=0),
            DeliveryEvent(2, batter_id=1, non_striker_id=2, batter_runs=3),
        ]

        for completion_state, expected_code in (
            (InningsCompletionState.INCOMPLETE, PartnershipWarningCode.INCOMPLETE_INNINGS_INPUT),
            (InningsCompletionState.UNKNOWN, PartnershipWarningCode.UNKNOWN_INNINGS_COMPLETION),
        ):
            result = reconstruct_innings_partnerships(
                deliveries,
                completion_state=completion_state,
            )
            self.assertFalse(result.is_complete_innings)
            self.assertEqual(result.total_wickets, 0)
            self.assertEqual(len(result.partnerships), 1)
            self.assertEqual(
                result.partnerships[0].end_reason,
                PartnershipEndReason.INCOMPLETE_INPUT,
            )
            self.assertIsNone(result.partnerships[0].is_unbroken)
            self.assertEqual(
                result.stints[0].end_reason,
                StintEndReason.INCOMPLETE_INPUT,
            )
            self.assertTrue(any(w.code == expected_code for w in result.warnings))

    def test_retired_hurt_followed_by_replacement_and_later_return_to_same_partnership(self) -> None:
        deliveries = [
            # Stint 1 in P1: (1, 2), 1 retires hurt
            DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=4),
            DeliveryEvent(
                2,
                batter_id=1,
                non_striker_id=2,
                batter_runs=0,
                dismissals=(DismissalEvent(player_out_id=1, dismissal_kind=RETIRED_HURT_KIND),),
            ),
            # Stint 2 in P1 (same partnership!): (2, 3), 3 retires hurt
            DeliveryEvent(3, batter_id=3, non_striker_id=2, batter_runs=1),
            DeliveryEvent(
                4,
                batter_id=3,
                non_striker_id=2,
                batter_runs=0,
                dismissals=(DismissalEvent(player_out_id=3, dismissal_kind=RETIRED_HURT_KIND),),
            ),
            # Stint 3 STILL in P1: batter 1 returns to bat with 2 -> MUST stay a distinct stint!
            DeliveryEvent(5, batter_id=1, non_striker_id=2, batter_runs=6),
            # Multiple retire/return cycle: 2 retires hurt, 3 returns -> P1 still open!
            DeliveryEvent(
                6,
                batter_id=2,
                non_striker_id=1,
                batter_runs=0,
                dismissals=(DismissalEvent(player_out_id=2, dismissal_kind=RETIRED_HURT_KIND),),
            ),
            # Stint 4 STILL in P1: (3, 1), 1 dismissed bowled -> closes P1!
            DeliveryEvent(
                7,
                batter_id=1,
                non_striker_id=3,
                batter_runs=0,
                dismissals=(DismissalEvent(player_out_id=1, dismissal_kind="bowled"),),
            ),
            # P2: 2 returns alongside 3, unbroken at innings end
            DeliveryEvent(8, batter_id=2, non_striker_id=3, batter_runs=2),
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=13,
            expected_wickets=1,
        )

        self.assertTrue(result.reconciled)
        self.assertEqual(result.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(result.warnings, ())
        self.assertEqual(result.total_wickets, 1)
        self.assertEqual(result.retired_hurt_count, 3)
        self.assertEqual(len(result.partnerships), 2)
        self.assertEqual(len(result.stints), 5)

        p1, p2 = result.partnerships
        self.assertEqual(p1.partnership_index, 1)
        self.assertEqual(p1.wickets_fallen, 1)
        self.assertEqual(p1.participant_ids, (1, 2, 3))
        self.assertEqual(p1.runs, 11)
        self.assertEqual(len(p1.stints), 4)
        self.assertEqual(len(p1.retired_hurt_events), 3)
        self.assertEqual(len(p1.dismissals), 1)

        # Stint 1 and Stint 3 both have pair (1, 2) in P1 and must NOT be merged.
        self.assertEqual(p1.stints[0].pair_key, (1, 2))
        self.assertEqual(p1.stints[0].runs, 4)
        self.assertEqual(p1.stints[0].end_reason, StintEndReason.RETIRED_HURT)

        self.assertEqual(p1.stints[1].pair_key, (2, 3))
        self.assertEqual(p1.stints[1].runs, 1)
        self.assertEqual(p1.stints[1].end_reason, StintEndReason.RETIRED_HURT)

        self.assertEqual(p1.stints[2].pair_key, (1, 2))
        self.assertEqual(p1.stints[2].runs, 6)
        self.assertEqual(p1.stints[2].end_reason, StintEndReason.RETIRED_HURT)

        self.assertEqual(p1.stints[3].pair_key, (1, 3))
        self.assertEqual(p1.stints[3].runs, 0)
        self.assertEqual(p1.stints[3].end_reason, StintEndReason.WICKET)

        self.assertEqual(p2.partnership_index, 2)
        self.assertEqual(p2.starting_wickets, 1)
        self.assertEqual(p2.runs, 2)

    def test_retired_hurt_on_final_delivery_of_completed_innings_finalizes_cleanly(self) -> None:
        deliveries = [
            DeliveryEvent(
                1,
                batter_id=1,
                non_striker_id=2,
                batter_runs=4,
                dismissals=(DismissalEvent(player_out_id=1, dismissal_kind=RETIRED_HURT_KIND),),
            )
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
        )

        self.assertEqual(len(result.partnerships), 1)
        self.assertEqual(len(result.stints), 1)
        self.assertEqual(result.stints[0].end_reason, StintEndReason.RETIRED_HURT)
        self.assertEqual(
            result.partnerships[0].end_reason,
            PartnershipEndReason.INNINGS_COMPLETE_UNBROKEN,
        )
        self.assertTrue(result.partnerships[0].is_unbroken)
        self.assertEqual(result.total_wickets, 0)
        self.assertEqual(result.retired_hurt_count, 1)

    def test_retired_out_ends_partnership_and_counts_as_team_wicket(self) -> None:
        deliveries = [
            DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=10),
            DeliveryEvent(
                2,
                batter_id=2,
                non_striker_id=1,
                batter_runs=0,
                dismissals=(DismissalEvent(player_out_id=2, dismissal_kind=RETIRED_OUT_KIND),),
            ),
            DeliveryEvent(3, batter_id=3, non_striker_id=1, batter_runs=5),
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=15,
            expected_wickets=1,
        )

        self.assertEqual(result.total_wickets, 1)
        self.assertEqual(result.retired_hurt_count, 0)
        self.assertEqual(len(result.partnerships), 2)
        self.assertEqual(result.partnerships[0].end_reason, PartnershipEndReason.WICKET)
        self.assertEqual(result.partnerships[0].wickets_fallen, 1)
        self.assertEqual(
            result.partnerships[0].dismissals[0].crease_role,
            DismissalCreaseRole.STRIKER,
        )
        self.assertEqual(result.partnerships[1].starting_wickets, 1)

    def test_non_striker_run_out_distinguished_from_striker_dismissal(self) -> None:
        deliveries = [
            DeliveryEvent(
                1,
                batter_id=1,
                non_striker_id=2,
                batter_runs=1,
                dismissals=(DismissalEvent(player_out_id=2, dismissal_kind="run out"),),
            ),
            DeliveryEvent(2, batter_id=1, non_striker_id=3, batter_runs=4),
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
        )

        self.assertEqual(result.warnings, ())
        self.assertEqual(result.reliability, ReconstructionReliability.EXACT)
        dismissal = result.partnerships[0].dismissals[0]
        self.assertEqual(dismissal.player_out_id, 2)
        self.assertEqual(dismissal.crease_role, DismissalCreaseRole.NON_STRIKER)
        self.assertTrue(dismissal.counts_as_team_wicket)
        self.assertEqual(result.partnerships[0].runs, 1)
        self.assertEqual(result.partnerships[1].runs, 4)

    def test_multiple_wickets_on_one_delivery_with_known_order(self) -> None:
        deliveries = [
            DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=3),
            # Both batters dismissed sequentially on delivery 2 with explicit order;
            # 1 run on delivery 2 must be attributed ONCE, never duplicated, and no
            # artificial zero-run stand is fabricated between events 1 and 2.
            DeliveryEvent(
                2,
                batter_id=1,
                non_striker_id=2,
                batter_runs=1,
                dismissals=(
                    DismissalEvent(
                        player_out_id=2,
                        dismissal_kind="run out",
                        event_order=2,
                        order_verified=True,
                    ),
                    DismissalEvent(
                        player_out_id=1,
                        dismissal_kind="run out",
                        event_order=1,
                        order_verified=True,
                    ),
                ),
            ),
            DeliveryEvent(3, batter_id=3, non_striker_id=4, batter_runs=6),
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=10,
            expected_wickets=2,
        )

        self.assertTrue(result.reconciled)
        self.assertEqual(result.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(result.warnings, ())
        self.assertEqual(result.total_wickets, 2)
        # Exactly 2 partnerships (no fabricated intermediate 0-run stand).
        self.assertEqual(len(result.partnerships), 2)
        self.assertEqual(len(result.stints), 2)

        p1, p2 = result.partnerships
        self.assertEqual(p1.runs, 4)  # 3 + 1 counted once
        self.assertEqual(p1.wickets_fallen, 2)
        self.assertEqual(p1.starting_wickets, 0)
        self.assertEqual(p1.ending_wickets, 2)
        self.assertEqual([d.player_out_id for d in p1.dismissals], [1, 2])
        self.assertEqual([d.dismissal_event_order for d in p1.dismissals], [1, 2])
        self.assertTrue(all(d.order_verified for d in p1.dismissals))
        self.assertEqual(
            [d.crease_role for d in p1.dismissals],
            [DismissalCreaseRole.STRIKER, DismissalCreaseRole.NON_STRIKER],
        )

        self.assertEqual(p2.partnership_index, 2)
        self.assertEqual(p2.starting_wickets, 2)
        self.assertEqual(p2.runs, 6)

    def test_multiple_wickets_on_one_delivery_with_ambiguous_order(self) -> None:
        for dismissals, expected_player_order in (
            (
                (
                    DismissalEvent(player_out_id=1, dismissal_kind="run out"),
                    DismissalEvent(player_out_id=2, dismissal_kind="run out"),
                ),
                [1, 2],
            ),
            (
                # DB-style event_order without explicit order_verified=True must be ambiguous
                # and retain deterministic input order rather than sorting by event_order.
                (
                    DismissalEvent(player_out_id=2, dismissal_kind="run out", event_order=2),
                    DismissalEvent(player_out_id=1, dismissal_kind="run out", event_order=1),
                ),
                [2, 1],
            ),
            (
                (
                    DismissalEvent(
                        player_out_id=2,
                        dismissal_kind="run out",
                        event_order=2,
                        order_verified=False,
                    ),
                    DismissalEvent(
                        player_out_id=1,
                        dismissal_kind="run out",
                        event_order=1,
                        order_verified=False,
                    ),
                ),
                [2, 1],
            ),
        ):
            deliveries = [
                DeliveryEvent(
                    1,
                    batter_id=1,
                    non_striker_id=2,
                    batter_runs=2,
                    dismissals=dismissals,
                )
            ]
            result = reconstruct_innings_partnerships(
                deliveries,
                completion_state=InningsCompletionState.COMPLETED,
                expected_innings_runs=2,
                expected_wickets=2,
            )

            self.assertTrue(result.reconciled)
            self.assertEqual(result.reliability, ReconstructionReliability.AMBIGUOUS)
            self.assertEqual(result.total_wickets, 2)
            self.assertEqual(result.total_partnership_runs, 2)
            self.assertEqual(len(result.partnerships), 1)
            self.assertEqual(
                [d.player_out_id for d in result.partnerships[0].dismissals],
                expected_player_order,
            )
            self.assertTrue(all(not d.order_verified for d in result.partnerships[0].dismissals))
            self.assertTrue(
                any(
                    w.code == PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER
                    and w.delivery_sequence == 1
                    for w in result.warnings
                )
            )

    def test_unattributed_pair_transition_splits_stint_with_warning_without_fabricating_wicket(self) -> None:
        deliveries = [
            DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=4),
            # Pair changes to (1, 3) with no dismissal or retired hurt on delivery 1
            DeliveryEvent(2, batter_id=1, non_striker_id=3, batter_runs=2),
        ]

        result = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
        )

        self.assertEqual(result.reliability, ReconstructionReliability.AMBIGUOUS)
        self.assertEqual(result.total_wickets, 0)
        self.assertEqual(len(result.partnerships), 1)
        self.assertEqual(len(result.stints), 2)
        self.assertEqual(
            result.stints[0].end_reason,
            StintEndReason.UNATTRIBUTED_PAIR_TRANSITION,
        )
        self.assertEqual(result.partnerships[0].participant_ids, (1, 2, 3))
        self.assertTrue(
            any(
                w.code == PartnershipWarningCode.UNATTRIBUTED_PAIR_TRANSITION
                and w.delivery_sequence == 2
                for w in result.warnings
            )
        )

    def test_reconciliation_success_and_mismatch_scenarios(self) -> None:
        # Table-driven exact reconciliation cases
        clean_cases = [
            (
                [
                    DeliveryEvent(1, 1, 2, batter_runs=4, penalty_runs=0),
                    DeliveryEvent(2, 1, 2, wide_runs=2, penalty_runs=5),
                ],
                11,
                6,
                5,
            ),
            (
                [
                    DeliveryEvent(1, 1, 2, noball_runs=1, bye_runs=4, total_runs=5),
                    DeliveryEvent(2, 1, 2, legbye_runs=2, penalty_runs=5, total_runs=7),
                ],
                12,
                7,
                5,
            ),
        ]
        for deliveries, expected_total, expected_part, expected_pen in clean_cases:
            res = reconstruct_innings_partnerships(
                deliveries,
                completion_state=InningsCompletionState.COMPLETED,
                expected_innings_runs=expected_total,
            )
            self.assertTrue(res.reconciled)
            self.assertEqual(res.reconciliation_difference, 0)
            self.assertEqual(res.total_partnership_runs, expected_part)
            self.assertEqual(res.observed_penalty_runs, expected_pen)

        # Case A: expected_innings_runs exceeds observed delivery runs -> mismatch preserved
        mismatch_expected = reconstruct_innings_partnerships(
            [DeliveryEvent(1, 1, 2, batter_runs=4, penalty_runs=5, total_runs=9)],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=15,
            expected_wickets=1,
        )
        self.assertFalse(mismatch_expected.reconciled)
        self.assertEqual(mismatch_expected.reconciliation_difference, 6)
        self.assertEqual(mismatch_expected.total_partnership_runs, 4)
        self.assertEqual(mismatch_expected.observed_penalty_runs, 5)
        self.assertEqual(mismatch_expected.reliability, ReconstructionReliability.UNRECONCILED)
        codes = {w.code for w in mismatch_expected.warnings}
        self.assertIn(PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH, codes)
        self.assertIn(PartnershipWarningCode.WICKETS_RECONCILIATION_MISMATCH, codes)

        # Case B: delivery total_runs differs from components -> component mismatch preserved
        mismatch_component = reconstruct_innings_partnerships(
            [DeliveryEvent(1, 1, 2, batter_runs=4, total_runs=6)],
            completion_state=InningsCompletionState.COMPLETED,
        )
        self.assertFalse(mismatch_component.reconciled)
        self.assertEqual(mismatch_component.reconciliation_difference, 2)
        self.assertEqual(mismatch_component.total_partnership_runs, 4)
        self.assertEqual(mismatch_component.observed_delivery_runs, 6)
        self.assertEqual(mismatch_component.reliability, ReconstructionReliability.UNRECONCILED)
        self.assertTrue(
            any(
                w.code == PartnershipWarningCode.DELIVERY_RUNS_COMPONENT_MISMATCH
                for w in mismatch_component.warnings
            )
        )

    def test_invalid_inputs_and_sequence_order_rejected(self) -> None:
        invalid_events = [
            lambda: DeliveryEvent(0, 1, 2),
            lambda: DeliveryEvent(True, 1, 2),
            lambda: DeliveryEvent(1, 0, 2),
            lambda: DeliveryEvent(1, True, 2),
            lambda: DeliveryEvent(1, 1, 0),
            lambda: DeliveryEvent(1, 1, 1),  # same batter at both ends
            lambda: DeliveryEvent(1, 1, 2, batter_runs=-1),
            lambda: DeliveryEvent(1, 1, 2, wide_runs=-1),
            lambda: DeliveryEvent(1, 1, 2, noball_runs=-1),
            lambda: DeliveryEvent(1, 1, 2, bye_runs=-1),
            lambda: DeliveryEvent(1, 1, 2, legbye_runs=-1),
            lambda: DeliveryEvent(1, 1, 2, penalty_runs=-1),
            lambda: DeliveryEvent(1, 1, 2, total_runs=-1),
            lambda: DeliveryEvent(1, 1, 2, batter_runs=True),
            lambda: DeliveryEvent(1, 1, 2, wide_runs=1, is_legal_delivery=True),
            lambda: DeliveryEvent(1, 1, 2, noball_runs=1, is_legal_delivery=True),
            lambda: DismissalEvent(player_out_id=0, dismissal_kind="bowled"),
            lambda: DismissalEvent(player_out_id=True, dismissal_kind="bowled"),
            lambda: DismissalEvent(player_out_id=1, dismissal_kind=""),
            lambda: DismissalEvent(player_out_id=1, dismissal_kind="unknown kind"),
            lambda: DismissalEvent(player_out_id=1, dismissal_kind="bowled", event_order=True),
            lambda: DismissalEvent(player_out_id=1, dismissal_kind="bowled", order_verified=True),
            lambda: DeliveryEvent(
                1,
                1,
                2,
                dismissals=(DismissalEvent(player_out_id=99, dismissal_kind="bowled"),),
            ),
            lambda: DeliveryEvent(
                1,
                1,
                2,
                dismissals=(DismissalEvent(player_out_id=2, dismissal_kind="lbw"),),
            ),
            lambda: DeliveryEvent(
                1,
                1,
                2,
                dismissals=(
                    DismissalEvent(player_out_id=1, dismissal_kind="bowled"),
                    DismissalEvent(player_out_id=1, dismissal_kind="run out"),
                ),
            ),
            lambda: DeliveryEvent(
                1,
                1,
                2,
                dismissals=(
                    DismissalEvent(player_out_id=1, dismissal_kind="run out", event_order=1),
                    DismissalEvent(player_out_id=2, dismissal_kind="run out", event_order=1),
                ),
            ),
        ]
        for factory in invalid_events:
            with self.assertRaises(ValueError):
                factory()

        # Duplicate sequence rejected
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships(
                [DeliveryEvent(1, 1, 2), DeliveryEvent(1, 1, 2)],
                completion_state=InningsCompletionState.COMPLETED,
            )

        # Decreasing sequence rejected
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships(
                [DeliveryEvent(2, 1, 2), DeliveryEvent(1, 1, 2)],
                completion_state=InningsCompletionState.COMPLETED,
            )

        # Invalid top-level bounds rejected
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships([], expected_innings_runs=-1)
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships([], expected_wickets=True)
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships([], innings_id=0)

    def test_invalid_batter_occupancy_transitions_rejected(self) -> None:
        # Permanently dismissed player cannot return to bat later in innings
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships(
                [
                    DeliveryEvent(
                        1,
                        1,
                        2,
                        dismissals=(DismissalEvent(player_out_id=1, dismissal_kind="bowled"),),
                    ),
                    DeliveryEvent(2, 3, 2, batter_runs=1),
                    DeliveryEvent(3, 1, 3, batter_runs=1),
                ],
                completion_state=InningsCompletionState.COMPLETED,
            )

        # Retired-out player cannot return to bat later in innings
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships(
                [
                    DeliveryEvent(
                        1,
                        1,
                        2,
                        dismissals=(DismissalEvent(player_out_id=1, dismissal_kind=RETIRED_OUT_KIND),),
                    ),
                    DeliveryEvent(2, 1, 2, batter_runs=1),
                ],
                completion_state=InningsCompletionState.COMPLETED,
            )

        # Retired-hurt player must leave the crease before returning
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships(
                [
                    DeliveryEvent(
                        1,
                        1,
                        2,
                        dismissals=(DismissalEvent(player_out_id=1, dismissal_kind=RETIRED_HURT_KIND),),
                    ),
                    DeliveryEvent(2, 1, 2, batter_runs=1),
                ],
                completion_state=InningsCompletionState.COMPLETED,
            )

        # Already-dismissed player cannot be dismissed off-crease later via timed out
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships(
                [
                    DeliveryEvent(
                        1,
                        1,
                        2,
                        dismissals=(DismissalEvent(player_out_id=1, dismissal_kind="caught"),),
                    ),
                    DeliveryEvent(
                        2,
                        3,
                        2,
                        dismissals=(DismissalEvent(player_out_id=1, dismissal_kind="timed out"),),
                    ),
                ],
                completion_state=InningsCompletionState.COMPLETED,
            )

    def test_empty_stream_and_db_id_independence(self) -> None:
        empty_res = reconstruct_innings_partnerships(
            [],
            completion_state=InningsCompletionState.INCOMPLETE,
        )
        self.assertEqual(empty_res.partnerships, ())
        self.assertEqual(empty_res.stints, ())
        self.assertFalse(empty_res.is_complete_innings)
        self.assertIn(
            PartnershipWarningCode.EMPTY_DELIVERY_STREAM,
            {w.code for w in empty_res.warnings},
        )

        deliveries = [DeliveryEvent(1, 10, 20, batter_runs=4)]
        without_id = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
        )
        with_id = reconstruct_innings_partnerships(
            deliveries,
            completion_state=InningsCompletionState.COMPLETED,
            innings_id=99999,
        )
        self.assertEqual(without_id.partnerships, with_id.partnerships)
        self.assertEqual(without_id.stints, with_id.stints)
        self.assertEqual(without_id.total_partnership_runs, with_id.total_partnership_runs)

    def test_mixed_wicket_and_retired_hurt_on_same_delivery_known_and_ambiguous(self) -> None:
        # Known ordering: actual wicket + retired hurt on delivery 1
        known = reconstruct_innings_partnerships(
            [
                DeliveryEvent(
                    1,
                    batter_id=1,
                    non_striker_id=2,
                    batter_runs=2,
                    dismissals=(
                        DismissalEvent(
                            player_out_id=2,
                            dismissal_kind=RETIRED_HURT_KIND,
                            event_order=2,
                            order_verified=True,
                        ),
                        DismissalEvent(
                            player_out_id=1,
                            dismissal_kind="run out",
                            event_order=1,
                            order_verified=True,
                        ),
                    ),
                ),
                DeliveryEvent(2, batter_id=3, non_striker_id=4, batter_runs=4),
            ],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=6,
            expected_wickets=1,
        )
        self.assertTrue(known.reconciled)
        self.assertEqual(known.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(known.warnings, ())
        self.assertEqual(known.total_wickets, 1)
        self.assertEqual(known.retired_hurt_count, 1)
        self.assertEqual(len(known.partnerships), 2)
        p1, p2 = known.partnerships
        self.assertEqual(p1.runs, 2)
        self.assertEqual(p1.wickets_fallen, 1)
        self.assertEqual(p1.participant_ids, (1, 2))
        self.assertEqual(len(p1.dismissals), 1)
        self.assertEqual(len(p1.retired_hurt_events), 1)
        self.assertEqual([d.player_out_id for d in p1.stints[0].dismissals], [1, 2])
        self.assertEqual(p2.starting_wickets, 1)
        self.assertEqual(p2.participant_ids, (3, 4))
        self.assertEqual(p2.runs, 4)

        # Ambiguous ordering (None and False) preserves counts but flags ambiguity
        for order_verified in (None, False):
            ambiguous = reconstruct_innings_partnerships(
                [
                    DeliveryEvent(
                        1,
                        batter_id=1,
                        non_striker_id=2,
                        batter_runs=2,
                        dismissals=(
                            DismissalEvent(
                                player_out_id=1,
                                dismissal_kind="run out",
                                event_order=1,
                                order_verified=order_verified,
                            ),
                            DismissalEvent(
                                player_out_id=2,
                                dismissal_kind=RETIRED_HURT_KIND,
                                event_order=2,
                                order_verified=order_verified,
                            ),
                        ),
                    ),
                    DeliveryEvent(2, batter_id=3, non_striker_id=4, batter_runs=4),
                ],
                completion_state=InningsCompletionState.COMPLETED,
                expected_innings_runs=6,
                expected_wickets=1,
            )
            self.assertTrue(ambiguous.reconciled)
            self.assertEqual(ambiguous.reliability, ReconstructionReliability.AMBIGUOUS)
            self.assertEqual(ambiguous.total_wickets, 1)
            self.assertEqual(ambiguous.retired_hurt_count, 1)
            self.assertEqual(ambiguous.total_partnership_runs, 6)
            self.assertIn(
                PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER,
                {w.code for w in ambiguous.warnings},
            )

    def test_off_crease_timed_out_standalone_and_alongside_wicket(self) -> None:
        # Standalone off-crease timed out
        standalone = reconstruct_innings_partnerships(
            [
                DeliveryEvent(
                    1,
                    batter_id=1,
                    non_striker_id=2,
                    batter_runs=1,
                    dismissals=(DismissalEvent(player_out_id=3, dismissal_kind="timed out"),),
                ),
                DeliveryEvent(2, batter_id=1, non_striker_id=2, batter_runs=4),
            ],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=5,
            expected_wickets=1,
        )
        self.assertTrue(standalone.reconciled)
        self.assertEqual(standalone.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(standalone.total_wickets, 1)
        self.assertEqual(len(standalone.partnerships), 2)
        self.assertEqual(standalone.partnerships[0].participant_ids, (1, 2))
        self.assertEqual(standalone.partnerships[0].dismissals[0].player_out_id, 3)
        self.assertEqual(
            standalone.partnerships[0].dismissals[0].crease_role,
            DismissalCreaseRole.OFF_CREASE,
        )
        self.assertEqual(standalone.partnerships[1].starting_wickets, 1)

        # Timed-out batter cannot appear later in the innings
        with self.assertRaises(ValueError):
            reconstruct_innings_partnerships(
                [
                    DeliveryEvent(
                        1,
                        batter_id=1,
                        non_striker_id=2,
                        dismissals=(DismissalEvent(player_out_id=3, dismissal_kind="timed out"),),
                    ),
                    DeliveryEvent(2, batter_id=3, non_striker_id=2, batter_runs=1),
                ],
                completion_state=InningsCompletionState.COMPLETED,
            )

        # Alongside another wicket on the same delivery
        combined = reconstruct_innings_partnerships(
            [
                DeliveryEvent(
                    1,
                    batter_id=1,
                    non_striker_id=2,
                    batter_runs=1,
                    dismissals=(
                        DismissalEvent(
                            player_out_id=1,
                            dismissal_kind="bowled",
                            event_order=1,
                            order_verified=True,
                        ),
                        DismissalEvent(
                            player_out_id=3,
                            dismissal_kind="timed out",
                            event_order=2,
                            order_verified=True,
                        ),
                    ),
                ),
                DeliveryEvent(2, batter_id=4, non_striker_id=2, batter_runs=3),
            ],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=4,
            expected_wickets=2,
        )
        self.assertTrue(combined.reconciled)
        self.assertEqual(combined.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(combined.total_wickets, 2)
        self.assertEqual(combined.partnerships[0].participant_ids, (1, 2))
        self.assertEqual(combined.partnerships[0].wickets_fallen, 2)
        self.assertEqual(
            [d.crease_role for d in combined.partnerships[0].dismissals],
            [DismissalCreaseRole.STRIKER, DismissalCreaseRole.OFF_CREASE],
        )
        self.assertEqual(combined.partnerships[1].starting_wickets, 2)
        self.assertEqual(combined.partnerships[1].participant_ids, (4, 2))
        self.assertEqual(combined.partnerships[1].runs, 3)

    def test_missing_non_exiting_survivor_after_ordinary_wicket_emits_warning(self) -> None:
        result = reconstruct_innings_partnerships(
            [
                DeliveryEvent(
                    1,
                    batter_id=1,
                    non_striker_id=2,
                    batter_runs=4,
                    dismissals=(DismissalEvent(player_out_id=1, dismissal_kind="caught"),),
                ),
                # Non-exiting survivor 2 vanishes without a dismissal or retired hurt
                DeliveryEvent(2, batter_id=3, non_striker_id=4, batter_runs=2),
            ],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=6,
            expected_wickets=1,
        )

        self.assertTrue(result.reconciled)
        self.assertEqual(result.reliability, ReconstructionReliability.AMBIGUOUS)
        self.assertEqual(result.total_wickets, 1)
        self.assertEqual(len(result.partnerships), 2)
        self.assertEqual(result.partnerships[0].participant_ids, (1, 2))
        self.assertEqual(result.partnerships[1].participant_ids, (3, 4))
        self.assertEqual(result.partnerships[1].starting_wickets, 1)
        transition_warnings = [
            w
            for w in result.warnings
            if w.code == PartnershipWarningCode.UNATTRIBUTED_PAIR_TRANSITION
        ]
        self.assertEqual(len(transition_warnings), 1)
        self.assertEqual(transition_warnings[0].delivery_sequence, 2)
        self.assertEqual(
            transition_warnings[0].context_dict(),
            {"missing_survivor_ids": "2"},
        )

    def test_negative_reconciliation_difference_and_zero_diff_component_mismatch(self) -> None:
        # Negative reconciliation_difference: reconstructed exceeds expected_innings_runs
        negative_diff = reconstruct_innings_partnerships(
            [DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=6)],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=4,
        )
        self.assertFalse(negative_diff.reconciled)
        self.assertEqual(negative_diff.reconciliation_difference, -2)
        self.assertEqual(negative_diff.observed_delivery_runs, 6)
        self.assertEqual(negative_diff.total_partnership_runs, 6)
        self.assertEqual(negative_diff.reliability, ReconstructionReliability.UNRECONCILED)
        self.assertIn(
            PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH,
            {w.code for w in negative_diff.warnings},
        )

        # Component mismatch keeps reconciled=False and UNRECONCILED even if
        # expected_innings_runs happens to equal reconstructed_innings_runs (diff=0).
        zero_diff_mismatch = reconstruct_innings_partnerships(
            [DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=4, total_runs=6)],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=4,
        )
        self.assertFalse(zero_diff_mismatch.reconciled)
        self.assertEqual(zero_diff_mismatch.reconciliation_difference, 0)
        self.assertEqual(zero_diff_mismatch.observed_delivery_runs, 6)
        self.assertEqual(zero_diff_mismatch.total_partnership_runs, 4)
        self.assertEqual(
            zero_diff_mismatch.reliability,
            ReconstructionReliability.UNRECONCILED,
        )
        codes = {w.code for w in zero_diff_mismatch.warnings}
        self.assertIn(PartnershipWarningCode.DELIVERY_RUNS_COMPONENT_MISMATCH, codes)
        self.assertIn(PartnershipWarningCode.INNINGS_RUNS_RECONCILIATION_MISMATCH, codes)

    def test_retired_hurt_batter_returns_after_partner_dismissal_into_next_partnership(self) -> None:
        result = reconstruct_innings_partnerships(
            [
                DeliveryEvent(1, batter_id=1, non_striker_id=2, batter_runs=4),
                DeliveryEvent(
                    2,
                    batter_id=1,
                    non_striker_id=2,
                    batter_runs=0,
                    dismissals=(DismissalEvent(player_out_id=1, dismissal_kind=RETIRED_HURT_KIND),),
                ),
                DeliveryEvent(3, batter_id=3, non_striker_id=2, batter_runs=5),
                DeliveryEvent(
                    4,
                    batter_id=2,
                    non_striker_id=3,
                    batter_runs=0,
                    dismissals=(DismissalEvent(player_out_id=2, dismissal_kind="bowled"),),
                ),
                # Batter 1 returns cleanly after partner 2 is dismissed, entering P2
                DeliveryEvent(5, batter_id=1, non_striker_id=3, batter_runs=7),
            ],
            completion_state=InningsCompletionState.COMPLETED,
            expected_innings_runs=16,
            expected_wickets=1,
        )

        self.assertTrue(result.reconciled)
        self.assertEqual(result.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(result.warnings, ())
        self.assertEqual(result.total_wickets, 1)
        self.assertEqual(result.retired_hurt_count, 1)
        self.assertEqual(len(result.partnerships), 2)
        self.assertEqual(len(result.stints), 3)

        p1, p2 = result.partnerships
        self.assertEqual(p1.partnership_index, 1)
        self.assertEqual(p1.runs, 9)
        self.assertEqual(p1.wickets_fallen, 1)
        self.assertEqual(p1.participant_ids, (1, 2, 3))
        self.assertEqual(len(p1.stints), 2)

        self.assertEqual(p2.partnership_index, 2)
        self.assertEqual(p2.starting_wickets, 1)
        self.assertEqual(p2.participant_ids, (1, 3))
        self.assertEqual(p2.runs, 7)
        self.assertTrue(p2.is_unbroken)

    def test_empty_completed_innings_stream_documents_current_behavior(self) -> None:
        empty_completed = reconstruct_innings_partnerships(
            [],
            completion_state=InningsCompletionState.COMPLETED,
        )
        self.assertEqual(empty_completed.partnerships, ())
        self.assertEqual(empty_completed.stints, ())
        self.assertEqual(empty_completed.observed_delivery_runs, 0)
        self.assertEqual(empty_completed.total_wickets, 0)
        self.assertTrue(empty_completed.reconciled)
        self.assertTrue(empty_completed.is_complete_innings)
        self.assertEqual(empty_completed.completeness, PartnershipCompleteness.COMPLETE)
        self.assertEqual(empty_completed.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(
            [w.code for w in empty_completed.warnings],
            [PartnershipWarningCode.EMPTY_DELIVERY_STREAM],
        )

    def test_consecutive_independent_innings_reconstructions_remain_isolated(self) -> None:
        # Simulates a batch adapter feeding multiple innings independently into P0.2,
        # ensuring dismissed/retired state from innings 1 never leaks into innings 2.
        inn1 = [
            DeliveryEvent(
                1,
                batter_id=10,
                non_striker_id=20,
                batter_runs=4,
                dismissals=(
                    DismissalEvent(
                        player_out_id=10,
                        dismissal_kind="run out",
                        event_order=None,
                        order_verified=False,
                    ),
                    DismissalEvent(
                        player_out_id=20,
                        dismissal_kind="run out",
                        event_order=None,
                        order_verified=False,
                    ),
                ),
            ),
        ]
        # Same players 10 & 20 bat again in innings 2 (e.g., Super Over / next innings)
        inn2 = [
            DeliveryEvent(1, batter_id=10, non_striker_id=20, batter_runs=6),
        ]

        res1 = reconstruct_innings_partnerships(
            inn1,
            completion_state=InningsCompletionState.UNKNOWN,
            innings_id=1,
        )
        res2 = reconstruct_innings_partnerships(
            inn2,
            completion_state=InningsCompletionState.UNKNOWN,
            innings_id=2,
        )

        self.assertEqual(res1.reliability, ReconstructionReliability.AMBIGUOUS)
        self.assertIn(
            PartnershipWarningCode.AMBIGUOUS_MULTI_WICKET_ORDER,
            {w.code for w in res1.warnings},
        )
        self.assertEqual(res1.total_wickets, 2)

        self.assertEqual(res2.reliability, ReconstructionReliability.EXACT)
        self.assertEqual(res2.total_wickets, 0)
        self.assertEqual(res2.total_partnership_runs, 6)


if __name__ == "__main__":
    unittest.main()
