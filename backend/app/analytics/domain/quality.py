from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
import math
from typing import Any

from app.analytics.domain.versioning import CALCULATION_VERSION


def _require_non_negative_int(value: int, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")


class MetricAccuracy(str, Enum):
    """Accuracy classification of a computed or withheld metric output."""

    EXACT = "exact"
    ESTIMATED = "estimated"
    WITHHELD = "withheld"


class SourceCompleteness(str, Enum):
    """Completeness of the eligible source-data population for the metric."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    MISSING = "missing"


@dataclass(slots=True, frozen=True)
class MetricQuality:
    """
    Metric-level quality descriptor separating calculation accuracy from
    eligible source-data completeness, coverage, and scope exclusions.

    Population definitions (within the requested analytical scope):
        ``included_count``:
            Eligible-scope source records observed and usable for this metric
            (either included in a computed result or observed in source data
            while a dependent calculation is ``withheld``).
        ``excluded_count``:
            Eligible-scope records omitted due to missing or incomplete source
            data (never intentional analytical scope filters).
        ``sample_coverage``:
            Fraction ``[0.0, 1.0]`` of the eligible-scope population covered by
            ``included_count`` relative to ``included_count + excluded_count``.
        ``scope_excluded_count``:
            Records outside the requested analytical scope excluded
            intentionally by rule or filter (for example, Super Over innings
            excluded from standard regulation statistics). Intentional scope
            exclusions do not degrade ``source_completeness`` or
            ``sample_coverage``.
    """

    accuracy: MetricAccuracy
    source_completeness: SourceCompleteness
    sample_coverage: float
    included_count: int
    excluded_count: int
    scope_excluded_count: int = 0
    exclusion_reasons: tuple[str, ...] = ()
    calculation_version: str = CALCULATION_VERSION
    ruleset_version: str | tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if isinstance(self.exclusion_reasons, list):
            object.__setattr__(
                self, "exclusion_reasons", tuple(self.exclusion_reasons)
            )
        _require_non_negative_int(self.included_count, "included_count")
        _require_non_negative_int(self.excluded_count, "excluded_count")
        _require_non_negative_int(
            self.scope_excluded_count, "scope_excluded_count"
        )

        if (
            isinstance(self.sample_coverage, bool)
            or math.isnan(self.sample_coverage)
            or not (0.0 <= self.sample_coverage <= 1.0)
        ):
            raise ValueError(
                "sample_coverage must be a finite float within [0.0, 1.0]."
            )
        if not self.calculation_version.strip():
            raise ValueError("calculation_version must not be empty.")

        if self.accuracy == MetricAccuracy.WITHHELD:
            if not self.exclusion_reasons or any(
                not r.strip() for r in self.exclusion_reasons
            ):
                raise ValueError(
                    "Withheld metric must provide at least one non-empty exclusion_reason."
                )

        if self.source_completeness == SourceCompleteness.COMPLETE:
            if self.excluded_count > 0:
                raise ValueError(
                    "source_completeness='complete' requires eligible excluded_count=0."
                )
            if self.sample_coverage < 1.0:
                raise ValueError(
                    "source_completeness='complete' requires sample_coverage=1.0."
                )

        if self.source_completeness == SourceCompleteness.MISSING:
            if self.accuracy == MetricAccuracy.EXACT:
                raise ValueError(
                    "accuracy='exact' is invalid when source_completeness='missing'."
                )
            if self.sample_coverage != 0.0 or self.included_count != 0:
                raise ValueError(
                    "source_completeness='missing' requires included_count=0 and sample_coverage=0.0."
                )

    @classmethod
    def withheld(
        cls,
        *,
        exclusion_reasons: Sequence[str],
        source_completeness: SourceCompleteness = SourceCompleteness.MISSING,
        sample_coverage: float = 0.0,
        included_count: int = 0,
        excluded_count: int = 0,
        scope_excluded_count: int = 0,
        ruleset_version: str | tuple[str, ...] | None = None,
        calculation_version: str = CALCULATION_VERSION,
    ) -> MetricQuality:
        """
        Construct a standardized ``MetricQuality`` descriptor for a withheld
        metric, preserving observed eligible source counts where available.
        """

        return cls(
            accuracy=MetricAccuracy.WITHHELD,
            source_completeness=source_completeness,
            sample_coverage=sample_coverage,
            included_count=included_count,
            excluded_count=excluded_count,
            scope_excluded_count=scope_excluded_count,
            exclusion_reasons=tuple(exclusion_reasons),
            calculation_version=calculation_version,
            ruleset_version=ruleset_version,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "accuracy": self.accuracy.value,
            "source_completeness": self.source_completeness.value,
            "sample_coverage": self.sample_coverage,
            "included_count": self.included_count,
            "excluded_count": self.excluded_count,
            "scope_excluded_count": self.scope_excluded_count,
            "exclusion_reasons": list(self.exclusion_reasons),
            "calculation_version": self.calculation_version,
            "ruleset_version": (
                list(self.ruleset_version)
                if isinstance(self.ruleset_version, tuple)
                else self.ruleset_version
            ),
        }
