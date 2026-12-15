from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from pathlib import Path
import tempfile

from app.etl.reports.error_classifier import FileModifiedDuringImportError

_CHUNK_SIZE = 65536


@dataclass(slots=True, frozen=True)
class VerifiedSnapshot:
    """Immutable temporary file copy paired with its verified SHA-256 digest."""

    snapshot_path: Path
    sha256: str


def compute_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of ``path``."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def create_verified_snapshot(source_path: Path) -> Iterator[VerifiedSnapshot]:
    """
    Create a temporary immutable snapshot of ``source_path`` preserving its
    filename and extension, verifying SHA-256 stability before yielding.

    The temporary directory is removed cleanly on normal exit, exceptions, or
    ``KeyboardInterrupt``.
    """

    pre_sha256 = compute_sha256(source_path)

    with tempfile.TemporaryDirectory(prefix="cricstatx_snap_") as tmp_dir:
        snapshot_path = Path(tmp_dir) / source_path.name
        snap_digest = hashlib.sha256()

        with (
            source_path.open("rb") as src_handle,
            snapshot_path.open("wb") as dst_handle,
        ):
            while chunk := src_handle.read(_CHUNK_SIZE):
                snap_digest.update(chunk)
                dst_handle.write(chunk)

        snap_sha256 = snap_digest.hexdigest()
        if snap_sha256 != pre_sha256:
            raise FileModifiedDuringImportError(
                f"Source file changed while creating verified snapshot: {source_path}"
            )

        yield VerifiedSnapshot(
            snapshot_path=snapshot_path,
            sha256=snap_sha256,
        )
