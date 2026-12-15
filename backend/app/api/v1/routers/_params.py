"""Shared validated path parameter types for v1 analytics routers."""

from __future__ import annotations

from typing import Annotated

from fastapi import Path
from pydantic import AfterValidator

from app.schemas.analytics.v1.common import MAX_INT32, MAX_MATCH_SOURCE_ID_LENGTH

MAX_POSTGRES_INT32 = MAX_INT32
MAX_SOURCE_ID_LENGTH = MAX_MATCH_SOURCE_ID_LENGTH


def validate_match_source_id(value: str) -> str:
    """Validate and trim a URL-decoded Cricsheet/external match source ID."""

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("match_source_id must not contain control characters.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("match_source_id must not be empty or whitespace.")
    if len(cleaned) > MAX_SOURCE_ID_LENGTH:
        raise ValueError(
            f"match_source_id must not exceed {MAX_SOURCE_ID_LENGTH} characters."
        )
    return cleaned


PositiveResourceId = Annotated[
    int,
    Path(ge=1, le=MAX_POSTGRES_INT32),
]

MatchIdPath = Annotated[
    int,
    Path(
        ge=1,
        le=MAX_POSTGRES_INT32,
        description="Canonical match database primary key (`matches.id`, 1..2147483647).",
    ),
]

InningsIdPath = Annotated[
    int,
    Path(
        ge=1,
        le=MAX_POSTGRES_INT32,
        description="Canonical innings database primary key (`innings.id`, 1..2147483647).",
    ),
]

PlayerIdPath = Annotated[
    int,
    Path(
        ge=1,
        le=MAX_POSTGRES_INT32,
        description="Canonical player database primary key (`players.id`, 1..2147483647).",
    ),
]

MatchSourceIdPath = Annotated[
    str,
    Path(
        min_length=1,
        max_length=256,
        description="External Cricsheet/source match identifier (`matches.source_id`, 1..64 non-blank characters).",
    ),
    AfterValidator(validate_match_source_id),
]
