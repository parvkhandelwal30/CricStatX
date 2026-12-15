"""Read-only single-innings analytics endpoint."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.analytics.services.match_service import MatchAnalyticsService
from app.api.dependencies import get_analytics_service, get_db
from app.api.errors import ResourceNotFoundError
from app.api.v1.routers._params import InningsIdPath
from app.schemas.analytics.v1.common import ErrorResponse
from app.schemas.analytics.v1.requests import SingleInningsAnalyticsQuery
from app.schemas.analytics.v1.responses import InningsAnalyticsResponse

router = APIRouter(prefix="/innings", tags=["innings"])

_COMMON_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Innings not found"},
    422: {"model": ErrorResponse, "description": "Validation error"},
    503: {"model": ErrorResponse, "description": "Database unavailable"},
}


@router.get(
    "/{innings_id}/analytics",
    response_model=InningsAnalyticsResponse,
    status_code=status.HTTP_200_OK,
    responses=_COMMON_ERROR_RESPONSES,
    summary="Get single-innings analytics by innings ID",
    description=(
        "Return atomic-delivery innings totals, wicket reconciliation, quality descriptors "
        "(`exact`, `estimated`, or `withheld`), and optional pure-domain wicket partnership reconstruction. "
        "Supports single-innings `completion_state` override; fails closed on unknown competition rulesets. "
        "API `v1` is independent of analytics `calculation_version` and `ruleset_version`."
    ),
)
def get_innings_analytics(
    innings_id: InningsIdPath,
    query: Annotated[SingleInningsAnalyticsQuery, Query()],
    db: Session = Depends(get_db),
    service: MatchAnalyticsService = Depends(get_analytics_service),
) -> InningsAnalyticsResponse:
    """Return single-innings totals, reconciliation, quality metadata, and partnerships."""

    result = service.get_innings_analytics(
        db,
        innings_id,
        match_format=query.match_format,
        include_partnerships=query.include_partnerships,
        completion_state=query.completion_state,
    )
    if result is None:
        raise ResourceNotFoundError(f"Innings with id {innings_id} was not found.")
    return InningsAnalyticsResponse.model_validate(result)
