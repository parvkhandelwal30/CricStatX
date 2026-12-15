"""Shared Pydantic v2 validation helpers, quality/provenance contracts, and error envelopes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from app.analytics.domain.quality import MetricAccuracy, SourceCompleteness
from app.analytics.domain.versioning import CALCULATION_VERSION

_INT_STRING_PATTERN = re.compile(r"^[+-]?\d+$")

MAX_INT32 = 2_147_483_647
MAX_MATCH_SOURCE_ID_LENGTH = 64
MAX_MATCH_FORMAT_LENGTH = 64

STRICT_REQUEST_CONFIG = ConfigDict(
    extra="forbid",
    frozen=True,
    str_strip_whitespace=True,
)

IMMUTABLE_RESPONSE_CONFIG = ConfigDict(
    from_attributes=True,
    frozen=True,
)


def parse_strict_non_bool_int(value: Any) -> int:
    """Parse integers while strictly rejecting booleans, floats, and invalid text."""

    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid integer parameters.")
    if isinstance(value, float):
        raise ValueError("Floating-point values are not valid integer parameters.")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or not _INT_STRING_PATTERN.match(stripped):
            raise ValueError("Value must be a valid integer.")
        return int(stripped)
    raise ValueError("Value must be a valid integer.")


def parse_optional_strict_non_bool_int(value: Any) -> int | None:
    """Parse optional integers while rejecting booleans, floats, and invalid text."""

    if value is None:
        return None
    return parse_strict_non_bool_int(value)


def parse_optional_non_blank_str(value: Any) -> str | None:
    """Normalize optional text inputs while rejecting empty or whitespace-only values."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Value must be a string.")
    stripped = value.strip()
    if not stripped:
        raise ValueError("Value must not be empty or whitespace.")
    return stripped


def parse_optional_source_id_str(value: Any) -> str | None:
    """Parse optional match source IDs while rejecting control characters and blanks."""

    stripped = parse_optional_non_blank_str(value)
    if stripped is None:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        raise ValueError("match_source_id must not contain control characters.")
    return stripped


def normalize_warning_context(
    value: Any,
) -> dict[str, str | int | bool]:
    """
    Convert ``ServiceWarning``/``PartnershipWarning`` context tuples or mappings
    into a fresh JSON-object dictionary while preserving value types.
    """

    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        normalized: dict[str, str | int | bool] = {}
        for entry in value:
            if not isinstance(entry, Sequence) or len(entry) != 2:
                raise ValueError(
                    "Warning context sequence entries must be (key, value) pairs."
                )
            key, val = entry
            normalized[str(key)] = val
        return normalized
    raise ValueError("Warning context must be a mapping or sequence of pairs.")


BoundedPositiveInt = Annotated[
    int,
    Field(ge=1, le=MAX_INT32),
]

BoundedNonNegativeInt = Annotated[
    int,
    Field(ge=0, le=MAX_INT32),
]

BoundedSourceIdStr = Annotated[
    str,
    Field(min_length=1, max_length=MAX_MATCH_SOURCE_ID_LENGTH),
]

BoundedMatchFormatStr = Annotated[
    str,
    Field(min_length=1, max_length=MAX_MATCH_FORMAT_LENGTH),
]

BoundedHttpStatusInt = Annotated[
    int,
    Field(ge=100, le=599),
]

PositiveIntParam = Annotated[
    BoundedPositiveInt,
    BeforeValidator(parse_strict_non_bool_int),
]

OptionalPositiveIntParam = Annotated[
    BoundedPositiveInt | None,
    BeforeValidator(parse_optional_strict_non_bool_int),
]

OptionalNonNegativeIntParam = Annotated[
    BoundedNonNegativeInt | None,
    BeforeValidator(parse_optional_strict_non_bool_int),
]

OptionalNonBlankStrParam = Annotated[
    str | None,
    BeforeValidator(parse_optional_non_blank_str),
]

OptionalSourceIdStrParam = Annotated[
    BoundedSourceIdStr | None,
    BeforeValidator(parse_optional_source_id_str),
]

OptionalMatchFormatStrParam = Annotated[
    BoundedMatchFormatStr | None,
    BeforeValidator(parse_optional_non_blank_str),
]

HttpStatusParam = Annotated[
    BoundedHttpStatusInt,
    BeforeValidator(parse_strict_non_bool_int),
]


class ErrorDetail(BaseModel):
    """Granular validation or domain failure context item for API errors."""

    model_config = STRICT_REQUEST_CONFIG

    field: str | None = None
    reason: str = Field(min_length=1)
    code: str | None = None


class ErrorResponse(BaseModel):
    """Consistent structured API error envelope for v1 analytics endpoints."""

    model_config = STRICT_REQUEST_CONFIG

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    status: HttpStatusParam
    request_id: str | None = None
    details: tuple[ErrorDetail, ...] = ()


class AnalyticsProvenanceResponse(BaseModel):
    """Immutable calculation and ruleset provenance attached to analytics outputs."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    calculation_version: str
    ruleset_versions: tuple[str, ...]
    covers_official_playing_conditions: bool
    official_powerplays_verified: bool
    league_ids: tuple[int, ...]
    match_format: str | None = None


class ServiceWarningResponse(BaseModel):
    """Structured service-level data-quality or ruleset-applicability warning."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    code: str
    message: str
    innings_id: int | None = None
    match_id: int | None = None
    context: dict[str, str | int | bool] = Field(default_factory=dict)

    @field_validator("context", mode="before")
    @classmethod
    def _coerce_context(cls, value: Any) -> dict[str, str | int | bool]:
        return normalize_warning_context(value)


class MetricQualityResponse(BaseModel):
    """
    Metric-level quality descriptor separating calculation accuracy from
    source-data completeness, coverage, and intentional scope exclusions.
    """

    model_config = IMMUTABLE_RESPONSE_CONFIG

    accuracy: MetricAccuracy
    source_completeness: SourceCompleteness
    sample_coverage: float = Field(ge=0.0, le=1.0)
    included_count: int = Field(ge=0)
    excluded_count: int = Field(ge=0)
    scope_excluded_count: int = Field(default=0, ge=0)
    exclusion_reasons: tuple[str, ...] = ()
    calculation_version: str = CALCULATION_VERSION
    ruleset_version: str | tuple[str, ...] | None = None


class PageInfoResponse(BaseModel):
    """SQL-level pagination metadata returned alongside leaderboard/report pages."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    limit: int | None
    offset: int = Field(ge=0)
    total_count: int = Field(ge=0)


class InningsReconciliationStatusResponse(BaseModel):
    """Innings reconciliation flags comparing persisted headers against atomic deliveries."""

    model_config = IMMUTABLE_RESPONSE_CONFIG

    runs_match_persisted: bool | None
    balls_match_persisted: bool | None
    wickets_match_actual_team: bool | None
    wickets_match_total_rows: bool | None
    persisted_wickets_reflects_retired_hurt: bool | None
    has_empty_delivery_stream: bool
    component_mismatch_deliveries_count: int = Field(ge=0)
    multi_wicket_deliveries_count: int = Field(ge=0)
    caught_without_fielder_rows: int = Field(ge=0)
