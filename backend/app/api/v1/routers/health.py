"""Liveness and database readiness endpoints for CricStatX."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_app_settings, get_db
from app.api.errors import ServiceUnavailableError
from app.core.database import check_database_readiness
from app.core.logging import API_LOGGER_NAME
from app.core.settings import Settings
from app.schemas.analytics.v1.common import ErrorResponse

_logger = logging.getLogger(API_LOGGER_NAME)

router = APIRouter(tags=["health"])


class LivenessResponse(BaseModel):
    """Process liveness payload kept separate from analytics provenance."""

    model_config = ConfigDict(frozen=True)

    status: str
    service: str
    version: str


class ReadinessResponse(BaseModel):
    """Database readiness payload reporting PostgreSQL/DB reachability."""

    model_config = ConfigDict(frozen=True)

    status: str
    database: str


@router.get(
    "/health",
    response_model=LivenessResponse,
    status_code=status.HTTP_200_OK,
    summary="API liveness probe",
    description=(
        "Confirm the API process is alive without querying the database. "
        "Liveness responses remain separate from analytics provenance and ruleset metadata."
    ),
)
def get_liveness(
    app_settings: Settings = Depends(get_app_settings),
) -> LivenessResponse:
    """Confirm the API process is alive without touching the database."""

    return LivenessResponse(
        status="ok",
        service="cricstatx-api",
        version=app_settings.app_version,
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    status_code=status.HTTP_200_OK,
    responses={
        503: {
            "model": ErrorResponse,
            "description": "Database service is unavailable or readiness query failed.",
        }
    },
    summary="API database readiness probe",
    description=(
        "Verify read-only database connectivity via `SELECT 1`. "
        "Returns HTTP 200 when reachable and sanitized HTTP 503 (`DATABASE_UNAVAILABLE`) when unavailable."
    ),
)
def get_readiness(
    db: Session = Depends(get_db),
) -> ReadinessResponse:
    """Verify read-only database connectivity using ``SELECT 1``."""

    try:
        check_database_readiness(db)
    except SQLAlchemyError as exc:
        _logger.warning(
            "Readiness probe database check failed",
            exc_info=exc,
            extra={
                "event": "readiness_check_failed",
                "error_code": "DATABASE_UNAVAILABLE",
                "status_code": status.HTTP_503_SERVICE_UNAVAILABLE,
            },
        )
        raise ServiceUnavailableError(
            "Database service is currently unavailable.",
            code="DATABASE_UNAVAILABLE",
        ) from exc

    return ReadinessResponse(
        status="ready",
        database="reachable",
    )
