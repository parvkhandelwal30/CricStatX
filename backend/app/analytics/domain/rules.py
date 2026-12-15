from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import Enum

from app.analytics.domain.versioning import RulesetVersionInfo

IPL_CANONICAL_LEAGUE_ID = 1


class TiePolicy(str, Enum):
    """
    Configured handling for tied matches in win-percentage calculations.
    """

    SUPER_OVER_AS_DECIDED = "super_over_as_decided"
    UNRESOLVED_SPLIT_HALF = "unresolved_split_half"


@dataclass(slots=True, frozen=True)
class PhaseDefinition:
    """
    Zero-based over range defining a fixed analytical phase.
    """

    name: str
    start_over: int
    end_over: int

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("Phase name must not be empty.")
        if isinstance(self.start_over, bool) or self.start_over < 0:
            raise ValueError("Phase start_over must be >= 0.")
        if isinstance(self.end_over, bool) or self.end_over < self.start_over:
            raise ValueError("Phase end_over must be >= start_over.")


@dataclass(slots=True, frozen=True)
class CompetitionRuleSet:
    """
    Immutable versioned competition rule configuration keyed by canonical
    ``league_id``, ``match_format``, and effective season/date bounds.
    """

    ruleset_version: str
    league_id: int
    match_format: str
    effective_from_year: int
    effective_to_year: int | None
    balls_per_over: int
    default_max_overs: int | None
    fixed_phases: tuple[PhaseDefinition, ...]
    tie_policy: TiePolicy
    evidence_reference: str
    covers_official_playing_conditions: bool = False
    official_powerplays_verified: bool = False
    effective_from_date: date | None = None
    effective_to_date: date | None = None

    def __post_init__(self) -> None:
        if not self.ruleset_version.strip():
            raise ValueError("ruleset_version must not be empty.")
        if isinstance(self.league_id, bool) or self.league_id <= 0:
            raise ValueError("league_id must be a positive integer.")
        if not self.match_format.strip():
            raise ValueError("match_format must not be empty.")
        if isinstance(self.balls_per_over, bool) or self.balls_per_over <= 0:
            raise ValueError("balls_per_over must be > 0.")
        if self.default_max_overs is not None and (
            isinstance(self.default_max_overs, bool)
            or self.default_max_overs <= 0
        ):
            raise ValueError("default_max_overs must be > 0 when set.")
        if isinstance(self.effective_from_year, bool):
            raise ValueError("effective_from_year must be an integer.")
        if (
            self.effective_to_year is not None
            and (
                isinstance(self.effective_to_year, bool)
                or self.effective_to_year < self.effective_from_year
            )
        ):
            raise ValueError(
                "effective_to_year must be >= effective_from_year."
            )
        if (
            self.effective_from_date is not None
            and self.effective_to_date is not None
            and self.effective_to_date < self.effective_from_date
        ):
            raise ValueError(
                "effective_to_date must be >= effective_from_date."
            )
        if not self.evidence_reference.strip():
            raise ValueError("evidence_reference must not be empty.")

    def covers(
        self,
        season_year: int,
        match_date: date | None = None,
    ) -> bool:
        """
        Return True if this ruleset version is active for the given season/date.
        """

        if season_year < self.effective_from_year:
            return False
        if (
            self.effective_to_year is not None
            and season_year > self.effective_to_year
        ):
            return False
        if match_date is not None:
            if (
                self.effective_from_date is not None
                and match_date < self.effective_from_date
            ):
                return False
            if (
                self.effective_to_date is not None
                and match_date > self.effective_to_date
            ):
                return False
        return True

    def version_info(self) -> RulesetVersionInfo:
        """
        Return structured provenance metadata for this ruleset version.
        """

        return RulesetVersionInfo(
            ruleset_version=self.ruleset_version,
            league_id=self.league_id,
            match_format=self.match_format,
            evidence_reference=self.evidence_reference,
            covers_official_playing_conditions=(
                self.covers_official_playing_conditions
            ),
        )


IPL_T20_STRUCTURAL_RULESET = CompetitionRuleSet(
    ruleset_version="ipl-t20-structural-v1",
    league_id=IPL_CANONICAL_LEAGUE_ID,
    match_format="T20",
    effective_from_year=2008,
    effective_to_year=None,
    balls_per_over=6,
    default_max_overs=20,
    fixed_phases=(
        PhaseDefinition(name="powerplay_fixed", start_over=0, end_over=5),
        PhaseDefinition(name="middle_fixed", start_over=6, end_over=14),
        PhaseDefinition(name="death_fixed", start_over=15, end_over=19),
    ),
    tie_policy=TiePolicy.SUPER_OVER_AS_DECIDED,
    evidence_reference=(
        "Stage 6D verification of all 1,243 IPL Cricsheet JSON files (2008-2026): "
        "info.overs=20 and info.balls_per_over=6; historical season-specific playing "
        "conditions (official powerplays, standings rules, countbacks) remain unverified."
    ),
    covers_official_playing_conditions=False,
    official_powerplays_verified=False,
)

VERIFIED_RULESETS: tuple[CompetitionRuleSet, ...] = (
    IPL_T20_STRUCTURAL_RULESET,
)


def resolve_ruleset(
    league_id: int,
    match_format: str | None,
    season_year: int,
    match_date: date | None = None,
    *,
    rulesets: Sequence[CompetitionRuleSet] | None = None,
) -> CompetitionRuleSet | None:
    """
    Resolve the immutable ``CompetitionRuleSet`` active for a historical match.

    Returns ``None`` when ``league_id`` is unknown, ``match_format`` is missing
    or unsupported, or no verified ruleset covers the season/date. Never falls
    back silently to IPL defaults.
    """

    if league_id <= 0 or match_format is None or not match_format.strip():
        return None

    normalized_format = match_format.strip().upper()
    catalog = VERIFIED_RULESETS if rulesets is None else rulesets

    matches = [
        rule
        for rule in catalog
        if rule.league_id == league_id
        and rule.match_format.upper() == normalized_format
        and rule.covers(season_year=season_year, match_date=match_date)
    ]

    if not matches:
        return None
    if len(matches) > 1:
        versions = ", ".join(r.ruleset_version for r in matches)
        raise ValueError(
            f"Ambiguous overlapping rulesets for league_id={league_id}, "
            f"format={normalized_format}, season={season_year}: {versions}"
        )

    return matches[0]
