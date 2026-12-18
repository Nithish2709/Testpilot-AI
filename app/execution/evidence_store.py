"""Controlled local artifact storage with replaceable EvidenceStore backend boundary (Phase 3.5).

Stores screenshots and sanitized DOM snapshots under an isolated per-run directory
using internally generated filenames, atomic file writes, size-limit enforcement,
path-traversal rejection, and read/existence verification without exposing host paths.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import tempfile
from typing import List, Optional
import uuid

DEFAULT_EVIDENCE_ROOT_DIR = Path(tempfile.gettempdir()) / "testpilot_ai_evidence"
DEFAULT_MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024  # 5 MiB
DEFAULT_MAX_DOM_SNAPSHOT_BYTES = 1 * 1024 * 1024  # 1 MiB
_SAFE_TOKEN_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_SAFE_EXT_RE = re.compile(r"^[a-z0-9]{1,8}$")


class EvidenceStorageError(Exception):
    """Base error raised for artifact storage, verification, or policy violations."""


class EvidencePathError(EvidenceStorageError):
    """Raised when an artifact identifier attempts path traversal or escapes storage root."""


class EvidenceSizeLimitError(EvidenceStorageError):
    """Raised when an artifact payload exceeds configured maximum byte limits."""


@dataclass(frozen=True)
class StoredArtifact:
    """Verified artifact descriptor returned by an EvidenceStore backend."""

    evidence_id: str
    storage_path: str
    filename: str
    content_type: str
    file_size_bytes: int
    captured_at: datetime
    backend: str = "local"


class EvidenceStore(ABC):
    """Backend-agnostic storage contract enabling local disk or future S3 object storage."""

    @abstractmethod
    def save_artifact(
        self,
        *,
        test_run_id: uuid.UUID | str,
        artifact_kind: str,
        step_order: int,
        content: bytes,
        extension: str,
        content_type: str,
        max_bytes: Optional[int] = None,
    ) -> StoredArtifact:
        """Persist an artifact atomically and return its verified relative descriptor."""

    @abstractmethod
    def verify_artifact(self, storage_path: str) -> int:
        """Verify an artifact exists and is readable, returning its byte size."""

    @abstractmethod
    def read_artifact(self, storage_path: str) -> bytes:
        """Read an existing artifact safely by relative storage_path."""

    @abstractmethod
    def list_run_artifacts(self, test_run_id: uuid.UUID | str) -> List[str]:
        """Return relative storage_paths for all persisted artifacts belonging to test_run_id."""

    @abstractmethod
    def delete_artifact(self, storage_path: str) -> bool:
        """Safely delete an artifact by relative storage_path. Returns True if deleted."""

    def list_run_ids(self) -> List[uuid.UUID]:
        """Return valid run UUIDs currently present under the storage backend root."""
        return []


class LocalEvidenceStore(EvidenceStore):
    """Filesystem-backed EvidenceStore scoped strictly inside root_dir."""

    def __init__(
        self,
        root_dir: Optional[Path | str] = None,
        default_max_bytes: int = DEFAULT_MAX_SCREENSHOT_BYTES,
    ) -> None:
        raw_root = Path(root_dir) if root_dir is not None else DEFAULT_EVIDENCE_ROOT_DIR
        self._root_dir = raw_root.resolve()
        self._default_max_bytes = max(1, int(default_max_bytes))

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    def resolve_safe_path(self, storage_path: str) -> Path:
        """Resolve a relative storage_path inside root_dir, blocking traversal or absolute paths."""
        if not isinstance(storage_path, str) or not storage_path.strip():
            raise EvidencePathError("Artifact storage_path cannot be empty.")

        normalized = storage_path.strip().replace("\\", "/")
        if "\x00" in normalized or normalized.startswith("/") or ":" in normalized:
            raise EvidencePathError("Absolute paths, drive letters, and NUL bytes are not allowed in storage_path.")

        parts = [p for p in normalized.split("/") if p]
        if not parts or any(p in {".", ".."} for p in parts):
            raise EvidencePathError("Path traversal segments are not allowed in artifact storage_path.")

        candidate = (self._root_dir / Path(*parts)).resolve()
        if not candidate.is_relative_to(self._root_dir) or candidate == self._root_dir:
            raise EvidencePathError("Resolved artifact path escaped configured evidence root.")
        return candidate

    def save_artifact(
        self,
        *,
        test_run_id: uuid.UUID | str,
        artifact_kind: str,
        step_order: int,
        content: bytes,
        extension: str,
        content_type: str,
        max_bytes: Optional[int] = None,
    ) -> StoredArtifact:
        """Write artifact atomically inside a run-isolated directory and verify file readability."""
        try:
            normalized_run_id = str(uuid.UUID(str(test_run_id)))
        except (ValueError, TypeError) as exc:
            raise EvidencePathError("test_run_id must be a valid UUID.") from exc

        kind_clean = (artifact_kind or "").strip().lower()
        ext_clean = (extension or "").strip().lower().lstrip(".")
        if not _SAFE_TOKEN_RE.match(kind_clean):
            raise ValueError(f"Unsupported artifact_kind '{artifact_kind}'.")
        if not _SAFE_EXT_RE.match(ext_clean):
            raise ValueError(f"Unsupported artifact extension '{extension}'.")

        raw_bytes = bytes(content)
        payload_size = len(raw_bytes)
        if payload_size == 0:
            raise EvidenceStorageError("Refusing to store empty 0-byte evidence artifact.")

        effective_limit = self._default_max_bytes if max_bytes is None else max(1, int(max_bytes))
        if payload_size > effective_limit:
            raise EvidenceSizeLimitError(
                f"Artifact size ({payload_size} bytes) exceeds maximum limit ({effective_limit} bytes)."
            )

        run_dir_name = f"run-{normalized_run_id}"
        run_dir = (self._root_dir / run_dir_name).resolve()
        if not run_dir.is_relative_to(self._root_dir):
            raise EvidencePathError("Run directory escaped configured evidence root.")
        run_dir.mkdir(parents=True, exist_ok=True)

        evidence_id = str(uuid.uuid4())
        filename = f"{kind_clean}_s{max(0, int(step_order)):04d}_{evidence_id.replace('-', '')[:12]}.{ext_clean}"
        relative_storage_path = f"{run_dir_name}/{filename}"
        final_path = self.resolve_safe_path(relative_storage_path)
        tmp_path = run_dir / f".tmp_{uuid.uuid4().hex}.{ext_clean}"

        try:
            with tmp_path.open("wb") as fh:
                fh.write(raw_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, final_path)

            verified_size = self.verify_artifact(relative_storage_path)
            if verified_size != payload_size:
                final_path.unlink(missing_ok=True)
                raise EvidenceStorageError(
                    f"Written artifact size mismatch ({verified_size} != {payload_size})."
                )
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        finally:
            tmp_path.unlink(missing_ok=True)

        return StoredArtifact(
            evidence_id=evidence_id,
            storage_path=relative_storage_path,
            filename=filename,
            content_type=content_type,
            file_size_bytes=payload_size,
            captured_at=datetime.now(timezone.utc),
            backend="local",
        )

    def verify_artifact(self, storage_path: str) -> int:
        """Confirm artifact exists within root_dir, is a readable regular file, and return its byte size."""
        resolved = self.resolve_safe_path(storage_path)
        if not resolved.is_file():
            raise EvidenceStorageError(f"Evidence artifact '{storage_path}' does not exist.")
        if not os.access(resolved, os.R_OK):
            raise EvidenceStorageError(f"Evidence artifact '{storage_path}' is not readable.")
        try:
            with resolved.open("rb") as fh:
                first_byte = fh.read(1)
            if len(first_byte) == 0:
                raise EvidenceStorageError(f"Evidence artifact '{storage_path}' is empty.")
            return int(resolved.stat().st_size)
        except OSError as exc:
            raise EvidenceStorageError(f"Evidence artifact '{storage_path}' cannot be read: {type(exc).__name__}") from exc

    def read_artifact(self, storage_path: str) -> bytes:
        """Read verified artifact bytes by relative storage_path."""
        resolved = self.resolve_safe_path(storage_path)
        self.verify_artifact(storage_path)
        return resolved.read_bytes()

    def list_run_artifacts(self, test_run_id: uuid.UUID | str) -> List[str]:
        """List relative artifact identifiers stored under the isolated run-<uuid> directory."""
        try:
            normalized_run_id = str(uuid.UUID(str(test_run_id)))
        except (ValueError, TypeError) as exc:
            raise EvidencePathError("test_run_id must be a valid UUID.") from exc

        run_dir_name = f"run-{normalized_run_id}"
        run_dir = (self._root_dir / run_dir_name).resolve()
        if not run_dir.is_relative_to(self._root_dir) or run_dir == self._root_dir:
            raise EvidencePathError("Run directory escaped configured evidence root.")
        if not run_dir.is_dir():
            return []

        paths: List[str] = []
        for entry in sorted(run_dir.iterdir(), key=lambda p: p.name):
            if entry.is_file() and not entry.name.startswith(".tmp_"):
                rel = f"{run_dir_name}/{entry.name}"
                self.resolve_safe_path(rel)
                paths.append(rel)
        return paths

    def delete_artifact(self, storage_path: str) -> bool:
        """Delete a single artifact strictly inside root_dir by validated relative storage_path."""
        resolved = self.resolve_safe_path(storage_path)
        if not resolved.exists():
            return False
        if not resolved.is_file():
            raise EvidencePathError("Refusing to delete non-file evidence entry.")
        resolved.unlink(missing_ok=True)
        return True

    def list_run_ids(self) -> List[uuid.UUID]:
        """Return sorted valid test_run_ids having isolated run-<uuid> subdirectories."""
        if not self._root_dir.is_dir():
            return []
        run_ids: List[uuid.UUID] = []
        for entry in sorted(self._root_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or not entry.name.startswith("run-"):
                continue
            resolved_dir = entry.resolve()
            if not resolved_dir.is_relative_to(self._root_dir) or resolved_dir == self._root_dir:
                continue
            raw_uuid = entry.name[len("run-"):]
            try:
                run_ids.append(uuid.UUID(raw_uuid))
            except (ValueError, TypeError):
                continue
        return run_ids
