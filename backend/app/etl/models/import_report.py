from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from app.database.models.match import Match

REPORT_SCHEMA_VERSION = "1.0"


class ImportStatus(str, Enum):
    """
    Outcome status for a single match load or import operation.
    """

    IMPORTED = "imported"
    SKIPPED = "skipped"


@dataclass(slots=True, frozen=True)
class ImportResult:
    """
    Explicit result contract distinguishing newly imported matches from
    matches skipped due to an existing ``source_id``.
    """

    status: ImportStatus
    match: Match


class FileImportStatus(str, Enum):
    """Per-file outcome status recorded in structured bulk import reports."""

    IMPORTED = "imported"
    SKIPPED = "skipped"
    FAILED = "failed"


class ErrorCategory(str, Enum):
    """Conservative failure classifications governing retry eligibility."""

    VALIDATION = "validation"
    MALFORMED = "malformed"
    INTEGRITY = "integrity"
    CONFIGURATION = "configuration"
    DATABASE = "database"
    TRANSIENT = "transient"
    IO = "io"
    UNKNOWN = "unknown"


class SkipReason(str, Enum):
    """Explicit machine-readable reason why a file or item was skipped."""

    ALREADY_EXISTS_SOURCE_ID = "already_exists_source_id"
    POLICY_EXCLUDED_PERMANENT = "policy_excluded_permanent"
    CHANGED_FILE_SKIPPED = "changed_file_skipped"


@dataclass(slots=True, frozen=True)
class ImportErrorDetail:
    """Structured error information persisted on failed entries."""

    type: str
    category: ErrorCategory
    retryable: bool
    code: str | None = None
    field: str | None = None
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "category": self.category.value,
            "retryable": self.retryable,
            "code": self.code,
            "field": self.field,
            "message": self.message,
        }


def _require_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"Manifest field '{field}' must be a boolean.")
    return value


def _require_str(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Manifest field '{field}' must be a string.")
    return value


def _require_optional_str(value: Any, field: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(
            f"Manifest field '{field}' must be a string or null."
        )
    return value


def _require_positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(
            f"Manifest field '{field}' must be an integer >= 1."
        )
    return value


@dataclass(slots=True, frozen=True)
class RetryFailureRecord:
    """Snapshot of a failure from a specific run for retry provenance."""

    run_id: str
    error_type: str
    error_category: ErrorCategory
    retryable: bool
    error_code: str | None
    error_message: str
    sha256: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "error_type": self.error_type,
            "error_category": self.error_category.value,
            "retryable": self.retryable,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RetryFailureRecord:
        if not isinstance(data, dict):
            raise ValueError("Manifest failure record must be an object.")
        return cls(
            run_id=_require_str(data["run_id"], "run_id"),
            error_type=_require_str(data["error_type"], "error_type"),
            error_category=ErrorCategory(
                _require_str(data["error_category"], "error_category")
            ),
            retryable=_require_bool(data["retryable"], "retryable"),
            error_code=_require_optional_str(data.get("error_code"), "error_code"),
            error_message=_require_str(
                data.get("error_message", ""), "error_message"
            ),
            sha256=_require_optional_str(data.get("sha256"), "sha256"),
        )


@dataclass(slots=True, frozen=True)
class RetryProvenance:
    """Original run/failure context carried across retry executions."""

    origin_run_id: str
    attempts: int
    original_failure: RetryFailureRecord

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_run_id": self.origin_run_id,
            "attempts": self.attempts,
            "original_failure": self.original_failure.to_dict(),
        }


@dataclass(slots=True, frozen=True)
class FileImportEntry:
    """
    Structured per-file outcome entry.

    Retains only scalar ``match_id`` so report structures never hold ORM
    ``Match`` instances or database session state.
    """

    file: str
    path: str
    source_id: str
    sha256: str | None
    post_sha256: str | None
    integrity_verified: bool
    status: FileImportStatus
    match_id: int | None = None
    skip_reason: SkipReason | None = None
    duration_ms: int = 0
    error: ImportErrorDetail | None = None
    provenance: RetryProvenance | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "path": self.path,
            "source_id": self.source_id,
            "sha256": self.sha256,
            "post_sha256": self.post_sha256,
            "integrity_verified": self.integrity_verified,
            "status": self.status.value,
            "match_id": self.match_id,
            "skip_reason": (
                self.skip_reason.value if self.skip_reason is not None else None
            ),
            "duration_ms": self.duration_ms,
            "error": self.error.to_dict() if self.error is not None else None,
            "provenance": (
                self.provenance.to_dict() if self.provenance is not None else None
            ),
        }


@dataclass(slots=True, frozen=True)
class BulkImportSummary:
    """Reconciled aggregate counts for a bulk import or retry run."""

    discovered: int
    imported: int
    skipped: int
    failed: int
    reconciled: bool
    skip_reasons: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "discovered": self.discovered,
            "imported": self.imported,
            "skipped": self.skipped,
            "failed": self.failed,
            "reconciled": self.reconciled,
            "skip_reasons": dict(self.skip_reasons),
        }


@dataclass(slots=True, frozen=True)
class BulkImportReport:
    """Versioned JSON report for a directory or retry-manifest import run."""

    schema_version: str
    artifact_type: str
    run_id: str
    source_directory: str
    manifest_source: str | None
    origin_run_id: str | None
    started_at: str
    finished_at: str
    duration_seconds: float
    interrupted: bool
    planned_files: int
    summary: BulkImportSummary
    entries: tuple[FileImportEntry, ...]

    @classmethod
    def build(
        cls,
        *,
        run_id: str,
        source_directory: str,
        started_at: str,
        finished_at: str,
        duration_seconds: float,
        planned_files: int,
        entries: list[FileImportEntry] | tuple[FileImportEntry, ...],
        manifest_source: str | None = None,
        origin_run_id: str | None = None,
        interrupted: bool = False,
    ) -> BulkImportReport:
        entry_tuple = tuple(entries)
        imported = sum(
            1 for e in entry_tuple if e.status == FileImportStatus.IMPORTED
        )
        skipped = sum(
            1 for e in entry_tuple if e.status == FileImportStatus.SKIPPED
        )
        failed = sum(
            1 for e in entry_tuple if e.status == FileImportStatus.FAILED
        )
        discovered = len(entry_tuple)

        skip_reasons: dict[str, int] = {}
        for entry in entry_tuple:
            if entry.skip_reason is not None:
                key = entry.skip_reason.value
                skip_reasons[key] = skip_reasons.get(key, 0) + 1

        reconciled = discovered == (imported + skipped + failed)
        if not reconciled:
            raise ValueError(
                "Report summary counts failed reconciliation."
            )

        return cls(
            schema_version=REPORT_SCHEMA_VERSION,
            artifact_type="bulk_import_report",
            run_id=run_id,
            source_directory=source_directory,
            manifest_source=manifest_source,
            origin_run_id=origin_run_id,
            started_at=started_at,
            finished_at=finished_at,
            duration_seconds=round(duration_seconds, 6),
            interrupted=interrupted,
            planned_files=planned_files,
            summary=BulkImportSummary(
                discovered=discovered,
                imported=imported,
                skipped=skipped,
                failed=failed,
                reconciled=reconciled,
                skip_reasons=skip_reasons,
            ),
            entries=entry_tuple,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "artifact_type": self.artifact_type,
            "run_id": self.run_id,
            "source_directory": self.source_directory,
            "manifest_source": self.manifest_source,
            "origin_run_id": self.origin_run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": self.duration_seconds,
            "interrupted": self.interrupted,
            "planned_files": self.planned_files,
            "summary": self.summary.to_dict(),
            "entries": [entry.to_dict() for entry in self.entries],
        }


@dataclass(slots=True, frozen=True)
class RetryManifestItem:
    """Failed entry persisted in a retry manifest with provenance."""

    file: str
    path: str
    source_id: str
    sha256: str | None
    origin_run_id: str
    last_run_id: str
    attempts: int
    error_type: str
    error_category: ErrorCategory
    retryable: bool
    error_code: str | None
    error_message: str
    original_failure: RetryFailureRecord
    latest_failure: RetryFailureRecord

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "path": self.path,
            "source_id": self.source_id,
            "sha256": self.sha256,
            "origin_run_id": self.origin_run_id,
            "last_run_id": self.last_run_id,
            "attempts": self.attempts,
            "error_type": self.error_type,
            "error_category": self.error_category.value,
            "retryable": self.retryable,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "original_failure": self.original_failure.to_dict(),
            "latest_failure": self.latest_failure.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RetryManifestItem:
        if not isinstance(data, dict):
            raise ValueError("Manifest item must be an object.")
        return cls(
            file=_require_str(data["file"], "file"),
            path=_require_str(data["path"], "path"),
            source_id=_require_str(data["source_id"], "source_id"),
            sha256=_require_optional_str(data.get("sha256"), "sha256"),
            origin_run_id=_require_str(data["origin_run_id"], "origin_run_id"),
            last_run_id=_require_str(data["last_run_id"], "last_run_id"),
            attempts=_require_positive_int(data["attempts"], "attempts"),
            error_type=_require_str(data["error_type"], "error_type"),
            error_category=ErrorCategory(
                _require_str(data["error_category"], "error_category")
            ),
            retryable=_require_bool(data["retryable"], "retryable"),
            error_code=_require_optional_str(data.get("error_code"), "error_code"),
            error_message=_require_str(
                data.get("error_message", ""), "error_message"
            ),
            original_failure=RetryFailureRecord.from_dict(
                data["original_failure"]
            ),
            latest_failure=RetryFailureRecord.from_dict(
                data["latest_failure"]
            ),
        )


@dataclass(slots=True, frozen=True)
class RetryManifest:
    """Versioned manifest of failed match files eligible for controlled retry."""

    schema_version: str
    artifact_type: str
    origin_run_id: str
    last_run_id: str
    created_at: str
    source_directory: str
    items: tuple[RetryManifestItem, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "artifact_type": self.artifact_type,
            "origin_run_id": self.origin_run_id,
            "last_run_id": self.last_run_id,
            "created_at": self.created_at,
            "source_directory": self.source_directory,
            "items": [item.to_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RetryManifest:
        raw_items = data["items"]
        if not isinstance(raw_items, list):
            raise ValueError("Manifest 'items' must be a list.")

        return cls(
            schema_version=str(data["schema_version"]),
            artifact_type=str(data["artifact_type"]),
            origin_run_id=str(data["origin_run_id"]),
            last_run_id=str(data["last_run_id"]),
            created_at=str(data["created_at"]),
            source_directory=str(data["source_directory"]),
            items=tuple(RetryManifestItem.from_dict(item) for item in raw_items),
        )
