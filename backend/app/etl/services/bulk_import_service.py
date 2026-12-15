from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any
import uuid

from app.etl.logging.logger import logger
from app.etl.models.import_report import (
    BulkImportReport,
    FileImportEntry,
    FileImportStatus,
    ImportResult,
    ImportStatus,
    REPORT_SCHEMA_VERSION,
    RetryFailureRecord,
    RetryManifest,
    RetryManifestItem,
    RetryProvenance,
    SkipReason,
)
from app.etl.reports.error_classifier import ChangedFileError, classify_exception
from app.etl.reports.report_writer import (
    SUPPORTED_MATCH_EXTENSIONS,
    validate_manifest_item_path,
)
from app.etl.reports.snapshot import create_verified_snapshot
from app.etl.services.import_services import ImportService


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _extract_match_id(match: Any) -> int | None:
    raw_id = getattr(match, "id", None)
    return raw_id if isinstance(raw_id, int) else None


class BulkImportService:
    """
    Imports Cricsheet match files from a directory or retry manifest.

    BulkImportService is responsible only for batch-level orchestration and
    structured reporting. Individual match imports, including idempotency and
    transaction management, are delegated to ImportService using verified
    temporary snapshots.
    """

    SUPPORTED_EXTENSIONS = set(SUPPORTED_MATCH_EXTENSIONS)

    def __init__(
        self,
        import_service: ImportService | None = None,
    ) -> None:
        self._import_service = import_service or ImportService()

    def _invoke_import_service(self, file_path: Path) -> ImportResult:
        if hasattr(self._import_service, "import_match_with_result"):
            return self._import_service.import_match_with_result(file_path)

        legacy_result = self._import_service.import_match(file_path)
        return (
            legacy_result
            if isinstance(legacy_result, ImportResult)
            else ImportResult(
                status=ImportStatus.IMPORTED,
                match=legacy_result,
            )
        )

    def _process_item(
        self,
        *,
        source_path: Path,
        manifest_item: RetryManifestItem | None = None,
        include_permanent: bool = False,
        on_changed_file: str = "fail",
    ) -> tuple[FileImportEntry, Exception | None]:
        started = time.monotonic()

        if manifest_item is not None and not manifest_item.retryable and not include_permanent:
            provenance = RetryProvenance(
                origin_run_id=manifest_item.origin_run_id,
                attempts=manifest_item.attempts,
                original_failure=manifest_item.original_failure,
            )
            return (
                FileImportEntry(
                    file=manifest_item.file,
                    path=manifest_item.path,
                    source_id=manifest_item.source_id,
                    sha256=None,
                    post_sha256=None,
                    integrity_verified=False,
                    status=FileImportStatus.SKIPPED,
                    match_id=None,
                    skip_reason=SkipReason.POLICY_EXCLUDED_PERMANENT,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=None,
                    provenance=provenance,
                ),
                None,
            )

        attempted_provenance = (
            RetryProvenance(
                origin_run_id=manifest_item.origin_run_id,
                attempts=manifest_item.attempts + 1,
                original_failure=manifest_item.original_failure,
            )
            if manifest_item is not None
            else None
        )

        captured_sha256: str | None = None
        integrity_verified = False

        try:
            if not source_path.exists() or not source_path.is_file():
                raise FileNotFoundError(
                    f"Match file does not exist: {source_path}"
                )

            with create_verified_snapshot(source_path) as snapshot:
                captured_sha256 = snapshot.sha256
                integrity_verified = True

                if manifest_item is not None and (
                    manifest_item.sha256 is None
                    or captured_sha256 != manifest_item.sha256
                ):
                    if on_changed_file == "skip":
                        return (
                            FileImportEntry(
                                file=source_path.name,
                                path=str(source_path),
                                source_id=source_path.stem,
                                sha256=captured_sha256,
                                post_sha256=captured_sha256,
                                integrity_verified=True,
                                status=FileImportStatus.SKIPPED,
                                match_id=None,
                                skip_reason=SkipReason.CHANGED_FILE_SKIPPED,
                                duration_ms=int((time.monotonic() - started) * 1000),
                                error=None,
                                provenance=attempted_provenance,
                            ),
                            None,
                        )
                    if on_changed_file != "retry":
                        raise ChangedFileError(
                            f"File changed since manifest "
                            f"(expected_sha256={manifest_item.sha256}, "
                            f"actual_sha256={captured_sha256}): {source_path}"
                        )

                result = self._invoke_import_service(snapshot.snapshot_path)

            duration_ms = int((time.monotonic() - started) * 1000)
            match_id = _extract_match_id(result.match)

            if result.status == ImportStatus.SKIPPED:
                logger.info("Skipped (already exists): %s", source_path.name)
                return (
                    FileImportEntry(
                        file=source_path.name,
                        path=str(source_path),
                        source_id=source_path.stem,
                        sha256=captured_sha256,
                        post_sha256=captured_sha256,
                        integrity_verified=True,
                        status=FileImportStatus.SKIPPED,
                        match_id=match_id,
                        skip_reason=SkipReason.ALREADY_EXISTS_SOURCE_ID,
                        duration_ms=duration_ms,
                        error=None,
                        provenance=attempted_provenance,
                    ),
                    None,
                )

            logger.info("Imported: %s", source_path.name)
            return (
                FileImportEntry(
                    file=source_path.name,
                    path=str(source_path),
                    source_id=source_path.stem,
                    sha256=captured_sha256,
                    post_sha256=captured_sha256,
                    integrity_verified=True,
                    status=FileImportStatus.IMPORTED,
                    match_id=match_id,
                    skip_reason=None,
                    duration_ms=duration_ms,
                    error=None,
                    provenance=attempted_provenance,
                ),
                None,
            )

        except Exception as exc:
            logger.exception("Failed to import %s", source_path.name)
            detail = classify_exception(exc)
            return (
                FileImportEntry(
                    file=source_path.name,
                    path=str(source_path),
                    source_id=source_path.stem,
                    sha256=captured_sha256,
                    post_sha256=captured_sha256,
                    integrity_verified=integrity_verified,
                    status=FileImportStatus.FAILED,
                    match_id=None,
                    skip_reason=None,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=detail,
                    provenance=attempted_provenance,
                ),
                exc,
            )

    def _execute_report_run(
        self,
        *,
        source_directory: Path,
        items: Sequence[tuple[Path, RetryManifestItem | None]],
        manifest_source: str | None = None,
        origin_run_id: str | None = None,
        include_permanent: bool = False,
        on_changed_file: str = "fail",
        progress_callback: Callable[
            [int, int, Path, str, Exception | None],
            None,
        ]
        | None = None,
        partial_report_holder: list[BulkImportReport] | None = None,
    ) -> BulkImportReport:
        run_id = uuid.uuid4().hex
        started_at = _utc_now_iso()
        started_mono = time.monotonic()
        planned_files = len(items)
        entries: list[FileImportEntry] = []

        def _snapshot_report(*, interrupted: bool) -> BulkImportReport:
            return BulkImportReport.build(
                run_id=run_id,
                source_directory=str(source_directory),
                manifest_source=manifest_source,
                origin_run_id=origin_run_id,
                started_at=started_at,
                finished_at=_utc_now_iso(),
                duration_seconds=time.monotonic() - started_mono,
                planned_files=planned_files,
                entries=entries,
                interrupted=interrupted,
            )

        if partial_report_holder is not None:
            partial_report_holder[:] = [_snapshot_report(interrupted=True)]

        try:
            for index, (source_path, manifest_item) in enumerate(items, start=1):
                logger.info(
                    "[%d/%d] Importing %s",
                    index,
                    planned_files,
                    source_path.name,
                )

                entry, raw_error = self._process_item(
                    source_path=source_path,
                    manifest_item=manifest_item,
                    include_permanent=include_permanent,
                    on_changed_file=on_changed_file,
                )
                entries.append(entry)

                if partial_report_holder is not None:
                    partial_report_holder[:] = [_snapshot_report(interrupted=True)]

                if progress_callback is not None:
                    progress_callback(
                        index,
                        planned_files,
                        source_path,
                        entry.status.value,
                        raw_error,
                    )
        except KeyboardInterrupt:
            if partial_report_holder is not None:
                partial_report_holder[:] = [_snapshot_report(interrupted=True)]
            raise

        report = _snapshot_report(interrupted=False)
        if partial_report_holder is not None:
            partial_report_holder[:] = [report]

        logger.info("=" * 60)
        logger.info("Bulk import completed.")
        logger.info("Discovered : %d", report.summary.discovered)
        logger.info("Imported   : %d", report.summary.imported)
        logger.info("Skipped    : %d", report.summary.skipped)
        logger.info("Failed     : %d", report.summary.failed)
        logger.info("=" * 60)

        return report

    def import_directory_with_report(
        self,
        directory: Path,
        *,
        progress_callback: Callable[
            [int, int, Path, str, Exception | None],
            None,
        ]
        | None = None,
        partial_report_holder: list[BulkImportReport] | None = None,
    ) -> BulkImportReport:
        """
        Import supported match files in ``directory`` via verified temporary
        snapshots and return a structured, reconciled ``BulkImportReport``.
        """

        if not directory.exists():
            raise FileNotFoundError(f"Directory does not exist: {directory}")
        if not directory.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {directory}")

        logger.info("=" * 60)
        logger.info("Starting bulk import")
        logger.info("Directory: %s", directory)
        logger.info("=" * 60)

        files = sorted(
            file
            for file in directory.iterdir()
            if file.is_file() and file.suffix.lower() in self.SUPPORTED_EXTENSIONS
        )

        logger.info("Discovered %d supported files.", len(files))

        return self._execute_report_run(
            source_directory=directory,
            items=[(file, None) for file in files],
            progress_callback=progress_callback,
            partial_report_holder=partial_report_holder,
        )

    def import_manifest_with_report(
        self,
        manifest: RetryManifest,
        *,
        manifest_source: Path | None = None,
        include_permanent: bool = False,
        on_changed_file: str = "fail",
        progress_callback: Callable[
            [int, int, Path, str, Exception | None],
            None,
        ]
        | None = None,
        partial_report_holder: list[BulkImportReport] | None = None,
    ) -> BulkImportReport:
        """
        Execute an idempotent retry run against ``manifest.items`` after
        enforcing path containment against ``manifest.source_directory``.
        """

        if on_changed_file not in {"fail", "skip", "retry"}:
            raise ValueError(
                f"Invalid on_changed_file policy '{on_changed_file}'."
            )

        source_directory = Path(manifest.source_directory)
        if not source_directory.exists():
            raise FileNotFoundError(
                f"Manifest source directory does not exist: {source_directory}"
            )
        if not source_directory.is_dir():
            raise NotADirectoryError(
                f"Manifest source directory is not a directory: {source_directory}"
            )

        validated_items: list[tuple[Path, RetryManifestItem | None]] = [
            (
                validate_manifest_item_path(
                    source_directory,
                    item.path,
                    expected_filename=item.file,
                ),
                item,
            )
            for item in manifest.items
        ]

        logger.info("=" * 60)
        logger.info("Starting manifest retry import")
        logger.info("Source Directory : %s", source_directory)
        logger.info("Origin Run ID    : %s", manifest.origin_run_id)
        logger.info("Manifest Items   : %d", len(validated_items))
        logger.info("=" * 60)

        return self._execute_report_run(
            source_directory=source_directory,
            items=validated_items,
            manifest_source=str(manifest_source) if manifest_source is not None else None,
            origin_run_id=manifest.origin_run_id,
            include_permanent=include_permanent,
            on_changed_file=on_changed_file,
            progress_callback=progress_callback,
            partial_report_holder=partial_report_holder,
        )

    def build_retry_manifest(
        self,
        report: BulkImportReport,
    ) -> RetryManifest:
        """
        Build a versioned retry manifest containing every failed entry in
        ``report``, preserving original failure provenance across chained retries.
        """

        items: list[RetryManifestItem] = []

        for entry in report.entries:
            if entry.status != FileImportStatus.FAILED:
                continue

            error = entry.error
            error_type = error.type if error is not None else "Exception"
            error_category = (
                error.category if error is not None else ErrorCategory.UNKNOWN
            )
            retryable = error.retryable if error is not None else False
            error_code = error.code if error is not None else None
            error_message = error.message if error is not None else ""

            latest_failure = RetryFailureRecord(
                run_id=report.run_id,
                error_type=error_type,
                error_category=error_category,
                retryable=retryable,
                error_code=error_code,
                error_message=error_message,
                sha256=entry.sha256,
            )

            if entry.provenance is not None:
                origin_run_id = entry.provenance.origin_run_id
                original_failure = entry.provenance.original_failure
                attempts = entry.provenance.attempts
            else:
                origin_run_id = report.run_id
                original_failure = latest_failure
                attempts = 1

            items.append(
                RetryManifestItem(
                    file=entry.file,
                    path=entry.path,
                    source_id=entry.source_id,
                    sha256=entry.sha256,
                    origin_run_id=origin_run_id,
                    last_run_id=report.run_id,
                    attempts=attempts,
                    error_type=error_type,
                    error_category=error_category,
                    retryable=retryable,
                    error_code=error_code,
                    error_message=error_message,
                    original_failure=original_failure,
                    latest_failure=latest_failure,
                )
            )

        manifest_origin_run_id = report.origin_run_id or report.run_id
        return RetryManifest(
            schema_version=REPORT_SCHEMA_VERSION,
            artifact_type="retry_manifest",
            origin_run_id=manifest_origin_run_id,
            last_run_id=report.run_id,
            created_at=report.finished_at,
            source_directory=report.source_directory,
            items=tuple(items),
        )

    def import_directory(
        self,
        directory: Path,
        progress_callback: Callable[
            [int, int, Path, str, Exception | None],
            None,
        ]
        | None = None,
    ) -> dict[str, object]:
        """
        Import every supported match file in a directory.

        Returns:
            Import summary containing discovered, imported,
            skipped and failed counts.
        """

        report = self.import_directory_with_report(
            directory,
            progress_callback=progress_callback,
        )

        failures = [
            {
                "file": entry.file,
                "path": entry.path,
                "error_type": (
                    entry.error.type if entry.error is not None else "Exception"
                ),
                "error": entry.error.message if entry.error is not None else "",
            }
            for entry in report.entries
            if entry.status == FileImportStatus.FAILED
        ]

        return {
            "discovered": report.summary.discovered,
            "imported": report.summary.imported,
            "skipped": report.summary.skipped,
            "failed": report.summary.failed,
            "failures": failures,
        }