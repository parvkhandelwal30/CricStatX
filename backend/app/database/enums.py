from enum import Enum


class TossDecision(str, Enum):
    BAT = "bat"
    FIELD = "field"


class ResultType(str, Enum):
    RUNS = "runs"
    WICKETS = "wickets"
    TIE = "tie"
    NO_RESULT = "no_result"


class DismissalKind(str, Enum):
    BOWLED = "bowled"
    CAUGHT = "caught"
    LBW = "lbw"
    RUN_OUT = "run out"
    STUMPED = "stumped"
    HIT_WICKET = "hit wicket"
    CAUGHT_AND_BOWLED = "caught and bowled"
    RETIRED_HURT = "retired hurt"
    RETIRED_OUT = "retired out"
    HANDLED_THE_BALL = "handled the ball"
    HIT_THE_BALL_TWICE = "hit the ball twice"
    OBSTRUCTING_THE_FIELD = "obstructing the field"
    TIMED_OUT = "timed out"

    @property
    def is_bowler_wicket(self) -> bool:
        """
        Returns True if this dismissal is credited to the bowler.
        """

        return self not in {
            DismissalKind.RUN_OUT,
            DismissalKind.RETIRED_HURT,
            DismissalKind.RETIRED_OUT,
            DismissalKind.OBSTRUCTING_THE_FIELD,
            DismissalKind.TIMED_OUT,
        }

    @property
    def requires_fielder(self) -> bool:
        """
        Returns True if the dismissal involves one or more fielders.
        """

        return self in {
            DismissalKind.CAUGHT,
            DismissalKind.RUN_OUT,
            DismissalKind.STUMPED,
            DismissalKind.CAUGHT_AND_BOWLED,
        }
        
class MatchResult(str, Enum):
    """
    Possible outcomes of a cricket match when there is no winner.
    """

    TIE = "tie"
    DRAW = "draw"
    NO_RESULT = "no result"


class OutcomeMethod(str, Enum):
    """
    Method used to decide the match outcome.
    """

    DLS = "DLS"
    DL = "D/L"
    VJD = "VJD"

class TossDecision(str, Enum):
    """
    Decision taken by the toss-winning team.
    """

    BAT = "bat"
    FIELD = "field"