"""Read-only match analytics and partnership endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.analytics.services.match_service import MatchAnalyticsService
from app.api.dependencies import get_analytics_service, get_db
from app.api.errors import ResourceNotFoundError
from app.api.v1.routers._params import MatchIdPath, MatchSourceIdPath
from app.schemas.analytics.v1.common import ErrorResponse
from app.schemas.analytics.v1.requests import (
    MatchAnalyticsQuery,
    MatchPartnershipsQuery,
)
from app.schemas.analytics.v1.responses import (
    MatchAnalyticsResponse,
    MatchPartnershipsResponse,
)

router = APIRouter(prefix="/matches", tags=["matches"])

_COMMON_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Match not found"},
    422: {"model": ErrorResponse, "description": "Validation error"},
    503: {"model": ErrorResponse, "description": "Database unavailable"},
}


def _fetch_match_analytics_or_404(
    db: Session,
    service: MatchAnalyticsService,
    *,
    match_id: int | None = None,
    match_source_id: str | None = None,
    query: MatchAnalyticsQuery,
) -> MatchAnalyticsResponse:
    result = service.get_match_analytics(
        db,
        match_id=match_id,
        match_source_id=match_source_id,
        match_format=query.match_format,
        super_over_filter=query.super_over_filter,
        include_partnerships=query.include_partnerships,
    )
    if result is None:
        message = (
            f"Match with id {match_id} was not found."
            if match_id is not None
            else "Match with the requested source ID was not found."
        )
        raise ResourceNotFoundError(message)
    return MatchAnalyticsResponse.model_validate(result)


def _fetch_match_partnerships_or_404(
    db: Session,
    service: MatchAnalyticsService,
    *,
    match_id: int | None = None,
    match_source_id: str | None = None,
    query: MatchPartnershipsQuery,
) -> MatchPartnershipsResponse:
    result = service.get_match_partnerships(
        db,
        match_id=match_id,
        match_source_id=match_source_id,
        match_format=query.match_format,
        super_over_filter=query.super_over_filter,
    )
    if result is None:
        message = (
            f"Match with id {match_id} was not found."
            if match_id is not None
            else "Match with the requested source ID was not found."
        )
        raise ResourceNotFoundError(message)
    return MatchPartnershipsResponse.model_validate(result)


@router.get(
    "/{match_id}/analytics",
    response_model=MatchAnalyticsResponse,
    status_code=status.HTTP_200_OK,
    responses=_COMMON_ERROR_RESPONSES,
    summary="Get complete match analytics by database match ID",
    description=(
        "Return match-level analytics for `matches.id`, separating regulation and Super Over "
        "innings (default `super_over_filter=include`; `exclude` and `only` supported). "
        "Metrics include explicit `MetricQuality` (`exact`, `estimated`, or `withheld`) and "
        "fail closed (HTTP 200 with withheld official metrics and warnings) on unknown competition rulesets. "
        "API `v1` is independent of analytics `calculation_version` and `ruleset_version`."
    ),
)
def get_match_analytics_by_id(
    match_id: MatchIdPath,
    query: Annotated[MatchAnalyticsQuery, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> MatchAnalyticsResponse:
    """Return match-level analytics, regulation/Super Over innings, and player summaries."""

    return _fetch_match_analytics_or_404(
        db,
        service,
        match_id=match_id,
        query=query,
    )


@router.get(
    "/by-source/{match_source_id}/analytics",
    response_model=MatchAnalyticsResponse,
    status_code=status.HTTP_200_OK,
    responses=_COMMON_ERROR_RESPONSES,
    summary="Get complete match analytics by external match source ID",
    description=(
        "Return match-level analytics resolved by canonical `matches.source_id`, keeping regulation "
        "and Super Over innings separated (default `super_over_filter=include`). "
        "Metrics expose `exact`, `estimated`, or `withheld` quality descriptors and fail closed on unknown rulesets. "
        "API `v1` is independent of analytics `calculation_version` and `ruleset_version`."
    ),
)
def get_match_analytics_by_source(
    match_source_id: MatchSourceIdPath,
    query: Annotated[MatchAnalyticsQuery, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> MatchAnalyticsResponse:
    """Return match-level analytics resolved by canonical ``matches.source_id``."""

    return _fetch_match_analytics_or_404(
        db,
        service,
        match_source_id=match_source_id,
        query=query,
    )


@router.get(
    "/{match_id}/partnerships",
    response_model=MatchPartnershipsResponse,
    status_code=status.HTTP_200_OK,
    responses=_COMMON_ERROR_RESPONSES,
    summary="Get match partnership reconstructions by database match ID",
    description=(
        "Return wicket-to-wicket partnerships and batter-pair stints across match innings, keeping "
        "regulation and Super Over innings distinct (default `super_over_filter=include`). "
        "Retired-hurt transitions open new stints without creating new team-wicket partnerships; "
        "reconciliation, `estimated`/`withheld` quality, and ruleset provenance remain explicit."
    ),
)
def get_match_partnerships_by_id(
    match_id: MatchIdPath,
    query: Annotated[MatchPartnershipsQuery, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> MatchPartnershipsResponse:
    """Return regulation and Super Over wicket partnerships and stints for a match."""

    return _fetch_match_partnerships_or_404(
        db,
        service,
        match_id=match_id,
        query=query,
    )


@router.get(
    "/by-source/{match_source_id}/partnerships",
    response_model=MatchPartnershipsResponse,
    status_code=status.HTTP_200_OK,
    responses=_COMMON_ERROR_RESPONSES,
    summary="Get match partnership reconstructions by external match source ID",
    description=(
        "Return wicket-to-wicket partnerships and batter-pair stints resolved by `matches.source_id`, "
        "keeping regulation and Super Over innings separated (default `super_over_filter=include`). "
        "Exposes reconstruction quality (`exact`, `estimated`, or `withheld`) and fail-closed provenance."
    ),
)
def get_match_partnerships_by_source(
    match_source_id: MatchSourceIdPath,
    query: Annotated[MatchPartnershipsQuery, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> MatchPartnershipsResponse:
    """Return regulation and Super Over partnerships resolved by ``matches.source_id``."""

    return _fetch_match_partnerships_or_404(
        db,
        service,
        match_source_id=match_source_id,
        query=query,
    )
