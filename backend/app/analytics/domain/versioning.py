from __future__ import annotations

from dataclasses import dataclass

INITIAL_CALCULATION_VERSION = "0.1.0"
CALCULATION_VERSION = INITIAL_CALCULATION_VERSION


@dataclass(slots=True, frozen=True)
class CalculationVersionInfo:
    """
    Semantic version identifying the analytics calculation implementation.
    """

    version: str
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, raw_version: str) -> CalculationVersionInfo:
        parts = raw_version.strip().split(".")
        if len(parts) != 3:
            raise ValueError(
                f"Invalid semantic calculation version '{raw_version}'."
            )
        try:
            major, minor, patch = (int(p) for p in parts)
        except ValueError as exc:
            raise ValueError(
                f"Invalid semantic calculation version '{raw_version}'."
            ) from exc

        if major < 0 or minor < 0 or patch < 0:
            raise ValueError(
                f"Calculation version components must be non-negative: '{raw_version}'."
            )

        return cls(
            version=f"{major}.{minor}.{patch}",
            major=major,
            minor=minor,
            patch=patch,
        )


@dataclass(slots=True, frozen=True)
class RulesetVersionInfo:
    """
    Immutable provenance descriptor for a competition playing-conditions ruleset.
    """

    ruleset_version: str
    league_id: int
    match_format: str
    evidence_reference: str
    covers_official_playing_conditions: bool = False


CURRENT_CALCULATION_VERSION = CalculationVersionInfo.parse(CALCULATION_VERSION)


def get_calculation_version() -> str:
    """
    Return the authoritative analytics calculation implementation version.
    """

    return CALCULATION_VERSION
