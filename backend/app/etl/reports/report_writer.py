from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import tempfile
from typing import Any

from app.etl.models.import_report import (
    REPORT_SCHEMA_VERSION,
    RetryManifest,
)

SUPPORTED_MATCH_EXTENSIONS = frozenset({".json", ".yaml", ".yml"})


class ManifestValidationError(ValueError):
    """Raised when a retry manifest fails schema or path security validation."""


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    """
    Atomically write JSON ``payload`` to ``path`` using temp-file + fsync + replace.
    """

    parent = path.parent
    if not parent.exists() or not parent.is_dir():
        raise FileNotFoundError(
            f"Report output directory does not exist: {parent}"
        )

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            delete=False,
            prefix=f".{path.name}.",
            suffix=".tmp",
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            json.dump(payload, tmp_file, indent=2)
            tmp_file.write("\n")
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def validate_manifest_item_path(
    source_directory: Path,
    raw_path: str,
    *,
    expected_filename: str | None = None,
) -> Path:
    """
    Validate that a manifest entry path stays strictly within ``source_directory``.

    Rejects empty paths, null bytes, traversal segments (``..``), symlink escapes,
    unsupported match extensions, and references outside the dataset root.
    """

    if not raw_path or not raw_path.strip():
        raise ManifestValidationError("Manifest item path must not be empty.")
    if "\x00" in raw_path:
        raise ManifestValidationError(
            "Manifest item path contains invalid null byte."
        )

    for parts in (
        PurePosixPath(raw_path).parts,
        PureWindowsPath(raw_path).parts,
        Path(raw_path).parts,
    ):
        if ".." in parts:
            raise ManifestValidationError(
                f"Manifest item path contains traversal segment '..': {raw_path}"
            )

    source_root = source_directory.resolve(strict=True)
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = source_root / candidate

    if candidate.is_symlink():
        raise ManifestValidationError(
            f"Manifest item path must not be a symlink: {raw_path}"
        )

    resolved_candidate = candidate.resolve(strict=False)
    if resolved_candidate == source_root or not resolved_candidate.is_relative_to(
        source_root
    ):
        raise ManifestValidationError(
            f"Manifest item path escapes source directory '{source_directory}': {raw_path}"
        )

    if (
        candidate.suffix.lower() not in SUPPORTED_MATCH_EXTENSIONS
        or resolved_candidate.suffix.lower() not in SUPPORTED_MATCH_EXTENSIONS
    ):
        raise ManifestValidationError(
            f"Manifest item has unsupported match extension: {raw_path}"
        )

    if expected_filename is not None and (
        candidate.name != expected_filename
        or resolved_candidate.name != expected_filename
    ):
        raise ManifestValidationError(
            f"Manifest item filename '{expected_filename}' does not match path '{raw_path}'."
        )

    return resolved_candidate


def load_retry_manifest(manifest_path: Path) -> RetryManifest:
    """
    Read, validate schema/version, and enforce path containment on a retry manifest.
    """

    if not manifest_path.exists():
        raise FileNotFoundError(
            f"Retry manifest does not exist: {manifest_path}"
        )
    if not manifest_path.is_file():
        raise ManifestValidationError(
            f"Retry manifest path is not a file: {manifest_path}"
        )

    with manifest_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    if not isinstance(data, dict):
        raise ManifestValidationError("Retry manifest root must be a JSON object.")

    version = str(data.get("schema_version", ""))
    if version != REPORT_SCHEMA_VERSION:
        raise ManifestValidationError(
            f"Unsupported retry manifest schema_version '{version}'."
        )

    artifact_type = str(data.get("artifact_type", ""))
    if artifact_type != "retry_manifest":
        raise ManifestValidationError(
            f"Unexpected manifest artifact_type '{artifact_type}'."
        )

    raw_source_dir = data.get("source_directory")
    if not isinstance(raw_source_dir, str) or not raw_source_dir.strip():
        raise ManifestValidationError(
            "Retry manifest must specify a valid 'source_directory'."
        )

    source_directory = Path(raw_source_dir)
    if not source_directory.exists() or not source_directory.is_dir():
        raise ManifestValidationError(
            f"Manifest source_directory is invalid or missing: {source_directory}"
        )
    # Probe directory readability during preflight just like directory imports.
    next(source_directory.iterdir(), None)

    try:
        manifest = RetryManifest.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise ManifestValidationError(
            f"Invalid retry manifest structure: {exc}"
        ) from exc

    for item in manifest.items:
        validate_manifest_item_path(
            source_directory,
            item.path,
            expected_filename=item.file,
        )

    return manifest
