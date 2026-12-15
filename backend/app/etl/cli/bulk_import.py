from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import json
import logging
from pathlib import Path
import sys
from typing import TextIO

from sqlalchemy.orm import Session

from app.etl.logging.logger import logger as etl_logger
from app.etl.models.import_report import (
    BulkImportReport,
    FileImportStatus,
    RetryManifest,
)
from app.etl.reports.report_writer import (
    ManifestValidationError,
    load_retry_manifest,
    write_json_atomic,
)
from app.etl.services.bulk_import_service import BulkImportService
from app.etl.services.import_services import ImportService

EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_INVALID_INPUT = 2
EXIT_INTERRUPTED = 130

_LARGE_BATCH_THRESHOLD = 25
_LARGE_BATCH_PROGRESS_INTERVAL = 50


def build_parser() -> argparse.ArgumentParser:
    """
    Build the command-line parser for bulk Cricsheet directory and manifest imports.
    """

    parser = argparse.ArgumentParser(
        prog="cricstatx-bulk-import",
        description=(
            "Import a directory of Cricsheet match files or retry failed entries "
            "from a retry manifest into CricStatX."
        ),
    )
    parser.add_argument(
        "directory",
        nargs="?",
        type=Path,
        default=None,
        help="Path to a directory containing Cricsheet match files (.json, .yaml, .yml).",
    )
    parser.add_argument(
        "--from-manifest",
        type=Path,
        default=None,
        help="Path to a retry_manifest JSON file to retry failed files.",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Write a structured versioned JSON report to PATH.",
    )
    parser.add_argument(
        "--retry-manifest",
        type=Path,
        default=None,
        help="Write a retry_manifest JSON file for failed entries to PATH.",
    )
    parser.add_argument(
        "--include-permanent",
        action="store_true",
        help="Include non-retryable permanent failures when executing --from-manifest.",
    )
    parser.add_argument(
        "--on-changed-file",
        choices=("fail", "skip", "retry"),
        default="fail",
        help="Policy when a retried file's SHA-256 differs from the manifest (default: fail).",
    )

    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show full INFO-level per-match ETL logs.",
    )
    verbosity.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress progress and summary output while retaining errors.",
    )
    return parser


def _single_line_message(error: BaseException | str) -> str:
    """Collapse multi-line exception text into a single console-safe line."""

    return " ".join(str(error).split())


def validate_input_directory(directory: Path) -> None:
    """
    Verify that ``directory`` exists, is a directory, and can be read.

    Raises:
        FileNotFoundError: When the path does not exist.
        NotADirectoryError: When the path is not a directory.
        OSError: When the directory cannot be listed.
    """

    if not directory.exists():
        raise FileNotFoundError(f"Directory does not exist: {directory}")
    if not directory.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {directory}")

    # Probe directory readability before invoking ETL services.
    next(directory.iterdir(), None)


@contextmanager
def _configured_etl_logging(
    *,
    verbose: bool,
    stdout: TextIO,
) -> Iterator[None]:
    """
    Adjust ``cricstatx.etl`` verbosity for the CLI run and always restore it.
    """

    previous_level = etl_logger.level
    redirected_handlers: list[tuple[logging.StreamHandler[TextIO], TextIO]] = []

    if verbose:
        etl_logger.setLevel(logging.INFO)
        if stdout is not sys.stdout:
            for handler in etl_logger.handlers:
                if (
                    isinstance(handler, logging.StreamHandler)
                    and getattr(handler, "stream", None) is sys.stdout
                ):
                    redirected_handlers.append((handler, handler.stream))
                    handler.setStream(stdout)
    else:
        etl_logger.setLevel(logging.CRITICAL + 1)

    try:
        yield
    finally:
        for handler, original_stream in redirected_handlers:
            handler.setStream(original_stream)
        etl_logger.setLevel(previous_level)


def _create_bulk_service(
    bulk_service: BulkImportService | None,
    session_factory: Callable[[], Session] | None,
) -> BulkImportService:
    if bulk_service is not None:
        return bulk_service
    if session_factory is not None:
        return BulkImportService(
            import_service=ImportService(session_factory=session_factory)
        )
    return BulkImportService()


def _summary_from_report(report: BulkImportReport) -> dict[str, object]:
    failures = [
        {
            "file": entry.file,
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


def _print_summary(
    summary: dict[str, object],
    source_label: Path,
    *,
    empty_warning: str,
    verbose: bool,
    quiet: bool,
    stdout: TextIO,
    stderr: TextIO,
) -> None:
    discovered = int(summary["discovered"])
    imported = int(summary["imported"])
    skipped = int(summary["skipped"])
    failed = int(summary["failed"])
    failures = summary.get("failures", [])

    if discovered == 0:
        print(
            f"WARNING: {empty_warning} ({source_label})",
            file=stderr,
        )

    if not quiet and not verbose:
        print("Bulk import summary", file=stdout)
        print(f"Directory  : {source_label}", file=stdout)
        print(f"Discovered : {discovered}", file=stdout)
        print(f"Imported   : {imported}", file=stdout)
        print(f"Skipped    : {skipped}", file=stdout)
        print(f"Failed     : {failed}", file=stdout)

    if failed > 0:
        if quiet:
            print(
                f"Bulk import completed with {failed} failed file(s) "
                f"(discovered={discovered}, imported={imported}, "
                f"skipped={skipped}, failed={failed}).",
                file=stderr,
            )
        if isinstance(failures, list):
            for entry in failures:
                if not isinstance(entry, dict):
                    continue
                file_name = entry.get("file", "<unknown>")
                error_type = entry.get("error_type", "Exception")
                error_msg = _single_line_message(entry.get("error", ""))
                print(
                    f"Failure detail: {file_name} ({error_type}): {error_msg}",
                    file=stderr,
                )


def _persist_json_artifact(
    target_path: Path,
    payload: dict[str, object],
    *,
    label: str,
    stderr: TextIO,
) -> bool:
    try:
        write_json_atomic(target_path, payload)
        return True
    except OSError as exc:
        print(
            f"ERROR: Failed to write {label} to {target_path} "
            f"({type(exc).__name__}): {_single_line_message(exc)}",
            file=stderr,
        )
        return False


def run_bulk_import(
    directory: Path | None = None,
    *,
    from_manifest: Path | None = None,
    report_json: Path | None = None,
    retry_manifest: Path | None = None,
    include_permanent: bool = False,
    on_changed_file: str = "fail",
    verbose: bool = False,
    quiet: bool = False,
    bulk_service: BulkImportService | None = None,
    session_factory: Callable[[], Session] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """
    Validate inputs and run a directory or manifest-retry ETL import.
    """

    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr

    if (directory is None and from_manifest is None) or (
        directory is not None and from_manifest is not None
    ):
        print(
            "ERROR: Specify either a directory path or --from-manifest, not both.",
            file=err,
        )
        return EXIT_INVALID_INPUT

    loaded_manifest: RetryManifest | None = None
    source_label: Path

    if from_manifest is not None:
        try:
            loaded_manifest = load_retry_manifest(from_manifest)
        except KeyboardInterrupt:
            print("ERROR: Bulk import interrupted by user.", file=err)
            return EXIT_INTERRUPTED
        except (ManifestValidationError, json.JSONDecodeError, OSError) as exc:
            print(
                f"ERROR: {_single_line_message(exc)}",
                file=err,
            )
            return EXIT_INVALID_INPUT
        source_label = Path(loaded_manifest.source_directory)
    else:
        assert directory is not None
        try:
            validate_input_directory(directory)
        except KeyboardInterrupt:
            print("ERROR: Bulk import interrupted by user.", file=err)
            return EXIT_INTERRUPTED
        except OSError as exc:
            print(
                f"ERROR: {_single_line_message(exc)}",
                file=err,
            )
            return EXIT_INVALID_INPUT
        source_label = directory

    service = _create_bulk_service(bulk_service, session_factory)

    counts = {"imported": 0, "skipped": 0, "failed": 0}

    def _on_progress(
        index: int,
        total: int,
        file_path: Path,
        outcome: str,
        error: Exception | None,
    ) -> None:
        counts[outcome] = counts.get(outcome, 0) + 1

        if outcome == "failed" and not verbose:
            err_type = type(error).__name__ if error is not None else "Exception"
            err_msg = _single_line_message(error) if error is not None else ""
            print(
                f"ERROR [{index}/{total}] {file_path.name} ({err_type}): {err_msg}",
                file=err,
            )

        if verbose or quiet:
            return

        interval = (
            1 if total <= _LARGE_BATCH_THRESHOLD else _LARGE_BATCH_PROGRESS_INTERVAL
        )
        if index == 1 or index % interval == 0 or index == total:
            print(
                f"[{index}/{total}] imported={counts['imported']} "
                f"skipped={counts['skipped']} failed={counts['failed']} "
                f"({file_path.name})",
                file=out,
            )

    partial_report_holder: list[BulkImportReport] = []
    report: BulkImportReport | None = None
    summary: dict[str, object]

    try:
        with _configured_etl_logging(verbose=verbose, stdout=out):
            if loaded_manifest is not None:
                report = service.import_manifest_with_report(
                    loaded_manifest,
                    manifest_source=from_manifest,
                    include_permanent=include_permanent,
                    on_changed_file=on_changed_file,
                    progress_callback=_on_progress,
                    partial_report_holder=partial_report_holder,
                )
                summary = _summary_from_report(report)
            elif report_json is not None or retry_manifest is not None:
                assert directory is not None
                report = service.import_directory_with_report(
                    directory,
                    progress_callback=_on_progress,
                    partial_report_holder=partial_report_holder,
                )
                summary = _summary_from_report(report)
            else:
                assert directory is not None
                summary = service.import_directory(
                    directory,
                    progress_callback=_on_progress,
                )
    except KeyboardInterrupt:
        print("ERROR: Bulk import interrupted by user.", file=err)
        if report_json is not None and partial_report_holder:
            _persist_json_artifact(
                report_json,
                partial_report_holder[0].to_dict(),
                label="partial report",
                stderr=err,
            )
        return EXIT_INTERRUPTED
    except (ManifestValidationError, ValueError) as exc:
        print(
            f"ERROR: {_single_line_message(exc)}",
            file=err,
        )
        return EXIT_INVALID_INPUT
    except OSError as exc:
        print(
            f"ERROR: Directory access failed ({type(exc).__name__}): "
            f"{_single_line_message(exc)}",
            file=err,
        )
        return EXIT_INVALID_INPUT
    except Exception as exc:
        print(
            f"ERROR: Bulk import failed ({type(exc).__name__}): "
            f"{_single_line_message(exc)}",
            file=err,
        )
        return EXIT_FAILURE

    empty_warning = (
        "No retry items found in manifest"
        if loaded_manifest is not None
        else "No supported match files found in directory"
    )
    try:
        _print_summary(
            summary,
            source_label,
            empty_warning=empty_warning,
            verbose=verbose,
            quiet=quiet,
            stdout=out,
            stderr=err,
        )

        artifact_ok = True
        if report_json is not None and report is not None:
            if not _persist_json_artifact(
                report_json,
                report.to_dict(),
                label="report JSON",
                stderr=err,
            ):
                artifact_ok = False

        if retry_manifest is not None and report is not None:
            manifest_payload = service.build_retry_manifest(report).to_dict()
            if not _persist_json_artifact(
                retry_manifest,
                manifest_payload,
                label="retry manifest",
                stderr=err,
            ):
                artifact_ok = False
    except KeyboardInterrupt:
        print("ERROR: Bulk import interrupted by user.", file=err)
        return EXIT_INTERRUPTED

    if int(summary["failed"]) > 0 or not artifact_ok:
        return EXIT_FAILURE
    return EXIT_SUCCESS


def main(
    argv: Sequence[str] | None = None,
    *,
    bulk_service: BulkImportService | None = None,
    session_factory: Callable[[], Session] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """
    CLI entry point for directory and manifest-retry bulk match imports.
    """

    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    parser = build_parser()

    try:
        with redirect_stdout(out), redirect_stderr(err):
            args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else EXIT_INVALID_INPUT

    return run_bulk_import(
        args.directory,
        from_manifest=args.from_manifest,
        report_json=args.report_json,
        retry_manifest=args.retry_manifest,
        include_permanent=args.include_permanent,
        on_changed_file=args.on_changed_file,
        verbose=args.verbose,
        quiet=args.quiet,
        bulk_service=bulk_service,
        session_factory=session_factory,
        stdout=out,
        stderr=err,
    )


if __name__ == "__main__":
    raise SystemExit(main())
