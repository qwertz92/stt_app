from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from io import BytesIO
from os import stat_result
from pathlib import Path
from stat import S_ISREG
from typing import Any
from uuid import uuid4

from .app_paths import (
    ARCHIVED_RECORDING_NAME_RE,
    debug_audio_path,
    last_recording_state_path,
)
from .persistence import (
    SOURCE_BACKUP_PRIMARY_UNREADABLE,
    SOURCE_UNREADABLE,
    StoreUnavailableError,
    atomic_write_bytes,
    atomic_write_json,
    backup_path,
    load_json_with_backup,
    lock_for_path,
    note_unreadable_store,
    quarantine_corrupt_file,
    refuse_to_overwrite_unreadable,
    store_unavailable_error,
)
from .unfinished_recordings import recording_audio_matches

_LOGGER = logging.getLogger(__name__)

RECOVERABLE_RECORDING_STATUSES = {
    "captured",
    "transcribing",
    "failed",
    "canceled",
}
SKIPPED_RECORDING_STATUS = "skipped"
SELECTED_RECORDING_UNAVAILABLE = (
    "The selected recording was replaced or removed. Choose an available recording "
    "and try again."
)
_CURRENT_SCHEMA_VERSION = 1


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(slots=True)
class LastRecordingState:
    schema_version: int = _CURRENT_SCHEMA_VERSION
    audio_path: str = ""
    recording_id: str = ""
    created_at: str = ""
    status: str = "captured"
    keep_after_success: bool = False
    engine: str = ""
    model: str = ""
    mode: str = ""
    error: str = ""
    transcription_started_at: str = ""
    completed_at: str = ""
    # The language selection the recording was made under ("auto", "de", ...),
    # so a Retry after a restart transcribes it in that language. "" for a
    # state an earlier version wrote, and for an orphaned file: unknown.
    language_mode: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LastRecordingState:
        status = str(raw.get("status", "captured")).strip().lower() or "captured"
        if status not in RECOVERABLE_RECORDING_STATUSES | {
            "completed",
            SKIPPED_RECORDING_STATUS,
        }:
            status = "captured"
        return cls(
            schema_version=_CURRENT_SCHEMA_VERSION,
            audio_path=str(raw.get("audio_path", "")).strip(),
            recording_id=str(
                raw.get("recording_id", raw.get("created_at", ""))
            ).strip(),
            created_at=str(raw.get("created_at", "")).strip(),
            status=status,
            keep_after_success=bool(raw.get("keep_after_success", False)),
            engine=str(raw.get("engine", "")).strip(),
            model=str(raw.get("model", "")).strip(),
            mode=str(raw.get("mode", "")).strip(),
            error=str(raw.get("error", "")).strip(),
            transcription_started_at=str(
                raw.get("transcription_started_at", "")
            ).strip(),
            completed_at=str(raw.get("completed_at", "")).strip(),
            language_mode=str(raw.get("language_mode", "")).strip().lower(),
        )


@dataclass(frozen=True, slots=True)
class SelectedAudioFile:
    path: Path
    recording_id: str | None = None
    language_mode: str = ""


@dataclass(frozen=True, slots=True)
class ManagedRecordingSnapshot:
    """Immutable audio and identity captured for a managed-file import."""

    audio_bytes: bytes
    recording_id: str
    language_mode: str = ""
    status: str = "captured"
    created_at: str = ""


class LastRecordingStore:
    def __init__(
        self,
        *,
        audio_path: Path | None = None,
        state_path: Path | None = None,
    ) -> None:
        self._audio_path = audio_path or debug_audio_path()
        self._state_path = state_path or last_recording_state_path()
        self._audio_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = lock_for_path(self._state_path)
        self._pending_state_path = self._state_path.with_suffix(
            self._state_path.suffix + ".pending"
        )
        self._staged_audio_path = self._audio_path.with_suffix(
            self._audio_path.suffix + ".pending"
        )
        # Mutations check this under the lock after their own load.
        self._unavailable_path: Path | None = None

    @property
    def audio_path(self) -> Path:
        return self._audio_path

    @property
    def state_path(self) -> Path:
        return self._state_path

    def load(self) -> LastRecordingState | None:
        with self._lock:
            self._unavailable_path = None
            try:
                pending = self._read_pending_state()
            except (OSError, ValueError):
                self._note_unavailable(self._pending_state_path)
                return self._orphaned_audio_state()
            try:
                staged = self._staged_audio_stat()
            except OSError:
                self._note_unavailable(self._staged_audio_path)
                return self._orphaned_audio_state()
            if staged is not None:
                try:
                    self._require_replaceable_audio()
                    self._require_audio_readable(self._staged_audio_path)
                except StoreUnavailableError:
                    return self._orphaned_audio_state()
                try:
                    if pending is None:
                        # The WAV reached disk before its metadata. Recover it as
                        # a new dictation with unknown language and keep its audio.
                        pending = self._new_state(keep_after_success=True)
                        pending.created_at = datetime.fromtimestamp(
                            staged.st_mtime, UTC
                        ).isoformat(timespec="seconds")
                        self._write_pending_state(pending)
                    self._staged_audio_path.replace(self._audio_path)
                except OSError:
                    _LOGGER.exception(
                        "Could not install staged recording %s", self._staged_audio_path
                    )
                    self._unavailable_path = self._staged_audio_path
                    return self._orphaned_audio_state()
            if pending is not None:
                return self._finish_pending(pending)
            return self._load_committed_state()

    def _read_committed_state(self) -> tuple[LastRecordingState | None, str]:
        try:
            payload, source = load_json_with_backup(
                self._state_path, expected_type=dict
            )
        except OSError:
            # Inspecting either file's existence can also be denied.
            payload, source = None, SOURCE_UNREADABLE
        if source in {SOURCE_BACKUP_PRIMARY_UNREADABLE, SOURCE_UNREADABLE}:
            self._note_unavailable(self._state_path)
        if payload is None:
            return None, source
        state = LastRecordingState.from_dict(payload)
        if not state.audio_path:
            state.audio_path = str(self._audio_path)
        return state, source

    def load_for_edit(self) -> LastRecordingState | None:
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            return state

    def _load_committed_state(self) -> LastRecordingState | None:
        state, source = self._read_committed_state()
        if state is None:
            if source != SOURCE_UNREADABLE:
                quarantine_corrupt_file(self._state_path, include_backup=True)
            return self._orphaned_audio_state()
        if source == "backup":
            # A readable backup can answer even when republishing it fails.
            try:
                self._save_state(state)
            except OSError:
                _LOGGER.exception(
                    "Could not republish %s from its backup", self._state_path
                )
        return state

    def _read_pending_state(self) -> LastRecordingState | None:
        try:
            payload = json.loads(self._pending_state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(payload, dict):
            raise ValueError("Invalid pending recording metadata")
        state = LastRecordingState.from_dict(payload)
        if not state.recording_id:
            raise ValueError("Pending recording metadata has no recording ID")
        state.audio_path = str(self._audio_path)
        return state

    def _staged_audio_stat(self) -> stat_result | None:
        try:
            audio_stat = self._staged_audio_path.stat()
        except FileNotFoundError:
            return None
        if not S_ISREG(audio_stat.st_mode):
            raise store_unavailable_error(self._staged_audio_path)
        return audio_stat

    def _write_pending_state(self, state: LastRecordingState) -> None:
        atomic_write_json(self._pending_state_path, asdict(state))

    def _finish_pending(self, pending: LastRecordingState) -> LastRecordingState:
        # The staged WAV has been renamed to the canonical path. A metadata copy
        # for another ID describes the previous WAV. A copy for this ID can carry
        # a later status if removing the pending metadata was blocked.
        committed, source = self._read_committed_state()
        if committed is not None and committed.recording_id == pending.recording_id:
            state = committed
        else:
            state = pending
        if self._unavailable_path is not None:
            return state
        try:
            payload = asdict(state)
            if source != "primary" or state is pending:
                atomic_write_json(self._state_path, payload)
            # Finish only after the backup also identifies the new WAV. A
            # failed backup write must not permit recovery of the previous ID.
            atomic_write_json(backup_path(self._state_path), payload)
            self._pending_state_path.unlink()
        except OSError:
            _LOGGER.exception(
                "Could not finish saving recording metadata %s", self._state_path
            )
        return state

    def _note_unavailable(self, path: Path) -> None:
        self._unavailable_path = path
        note_unreadable_store(path)

    def _refuse_when_unreadable(self) -> None:
        if self._unavailable_path is not None:
            raise store_unavailable_error(self._unavailable_path)

    def _require_replaceable_audio(self) -> None:
        self._read_committed_state()
        self._refuse_when_unreadable()
        self._require_audio_readable(self._audio_path)

    def _require_audio_readable(self, path: Path) -> None:
        try:
            refuse_to_overwrite_unreadable(path)
        except StoreUnavailableError:
            self._unavailable_path = path
            raise

    def _new_state(
        self, *, keep_after_success: bool, language_mode: str = ""
    ) -> LastRecordingState:
        return LastRecordingState(
            audio_path=str(self._audio_path),
            recording_id=uuid4().hex,
            created_at=_utc_now(),
            keep_after_success=bool(keep_after_success),
            language_mode=str(language_mode or "").strip().lower(),
        )

    def save_recording(
        self,
        wav_bytes: bytes,
        *,
        keep_after_success: bool,
        language_mode: str = "",
    ) -> LastRecordingState:
        with self._lock:
            if (
                self._pending_state_path.exists()
                or self._staged_audio_stat() is not None
            ):
                previous = self.load()
                self._refuse_when_unreadable()
                if self._pending_state_path.exists():
                    raise OSError(f"Could not finish saving {self._audio_path.name}")
                if (
                    previous is not None
                    and previous.status in RECOVERABLE_RECORDING_STATUSES
                ):
                    raise OSError(
                        "A recovered recording must be kept before replacing it."
                    )
            self._unavailable_path = None
            self._require_replaceable_audio()
            state = self._new_state(
                keep_after_success=keep_after_success, language_mode=language_mode
            )
            # Publishing the pending metadata first makes the WAV replacement
            # recoverable. The staged file's presence tells recovery whether
            # this atomic rename has happened.
            atomic_write_bytes(self._staged_audio_path, bytes(wav_bytes))
            self._write_pending_state(state)
            self._require_audio_readable(self._staged_audio_path)
            self._staged_audio_path.replace(self._audio_path)
            return self._finish_pending(state)

    def snapshot_managed_recording(
        self,
        path: str | Path,
        *,
        expected_recording_id: str | None = None,
    ) -> ManagedRecordingSnapshot | None:
        """Snapshot managed audio only if it still has the selected ID."""
        if not self.is_managed_audio_path(path):
            return None
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            if state is None or not self._audio_path.is_file():
                return None
            if expected_recording_id is not None and (
                state.recording_id != expected_recording_id
            ):
                return None
            try:
                audio_bytes = self._audio_path.read_bytes()
            except FileNotFoundError:
                return None
            self._ensure_recording_identity(state)
            return ManagedRecordingSnapshot(
                audio_bytes=audio_bytes,
                recording_id=state.recording_id,
                language_mode=state.language_mode,
                status=state.status,
                created_at=state.created_at,
            )

    def _ensure_recording_identity(self, state: LastRecordingState) -> None:
        """Assign an ID to an existing WAV whose old metadata did not have one."""
        if state.recording_id:
            return
        state.recording_id = uuid4().hex
        if not state.created_at:
            state.created_at = datetime.fromtimestamp(
                self._audio_path.stat().st_mtime, UTC
            ).isoformat(timespec="seconds")
        state.audio_path = str(self._audio_path)
        self._save_state(state)

    def mark_transcribing(
        self,
        *,
        engine: str,
        model: str,
        mode: str,
        expected_recording_id: str | None = None,
    ) -> bool:
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            if state is None:
                if expected_recording_id is not None or not self._audio_path.is_file():
                    return False
                state = LastRecordingState(
                    audio_path=str(self._audio_path),
                    recording_id=uuid4().hex,
                    created_at=_utc_now(),
                )
            elif expected_recording_id is not None and (
                state.recording_id != expected_recording_id
            ):
                return False
            elif not state.recording_id:
                state.recording_id = uuid4().hex
            state.status = "transcribing"
            state.engine = str(engine or "").strip()
            state.model = str(model or "").strip()
            state.mode = str(mode or "").strip()
            state.error = ""
            state.transcription_started_at = _utc_now()
            self._save_state(state)
            return True

    def mark_failed(
        self,
        error: str,
        *,
        expected_recording_id: str | None = None,
    ) -> bool:
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            if state is None or (
                expected_recording_id is not None
                and state.recording_id != expected_recording_id
            ):
                return False
            state.status = "failed"
            state.error = str(error or "").strip()
            self._save_state(state)
            return True

    def mark_canceled(
        self,
        detail: str = "",
        *,
        expected_recording_id: str | None = None,
    ) -> bool:
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            if state is None or (
                expected_recording_id is not None
                and state.recording_id != expected_recording_id
            ):
                return False
            state.status = "canceled"
            state.error = str(detail or "").strip()
            self._save_state(state)
            return True

    def mark_completed(
        self,
        *,
        expected_recording_id: str | None = None,
        expected_audio: bytes | None = None,
    ) -> bool:
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            if state is None or (
                expected_recording_id is not None
                and state.recording_id != expected_recording_id
            ):
                return False
            if expected_audio is not None and not recording_audio_matches(
                self._audio_path, BytesIO(expected_audio)
            ):
                return False
            if state.keep_after_success:
                state.status = "completed"
                state.error = ""
                state.completed_at = _utc_now()
                self._save_state(state)
                return True
            return self.clear(expected_recording_id=state.recording_id)

    def mark_skipped(self, *, expected_recording_id: str) -> LastRecordingState | None:
        """Record an intentional skip while retaining the managed WAV."""
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            if (
                state is None
                or not expected_recording_id
                or state.recording_id != expected_recording_id
                or state.status != "captured"
            ):
                return None
            state.status = SKIPPED_RECORDING_STATUS
            self._save_state(state)
            return state

    def selectable_path(
        self,
        archived_recordings_dir: str | Path | None = None,
    ) -> Path | None:
        with self._lock:
            return self._selectable_path(self.load(), archived_recordings_dir)

    def selectable_recording(
        self, archived_recordings_dir: str | Path | None = None
    ) -> SelectedAudioFile | None:
        """Select a file and capture the ID and language if it is managed."""
        with self._lock:
            state = self.load()
            path = self._selectable_path(state, archived_recordings_dir)
            if path is None:
                return None
            if path != self._audio_path:
                return SelectedAudioFile(path)
            return self._select_managed_audio_file(path, state)

    def select_audio_file(self, path: str | Path) -> SelectedAudioFile | None:
        """Bind a chosen managed path to its recording without reading the WAV."""
        path = Path(path)
        with self._lock:
            if not self.is_managed_audio_path(path):
                return SelectedAudioFile(path)
            return self._select_managed_audio_file(path, self.load())

    def _select_managed_audio_file(
        self, path: Path, state: LastRecordingState | None
    ) -> SelectedAudioFile | None:
        self._refuse_when_unreadable()
        if state is None or not self._audio_path.is_file():
            return None
        self._ensure_recording_identity(state)
        return SelectedAudioFile(path, state.recording_id, state.language_mode)

    def _selectable_path(
        self,
        state: LastRecordingState | None,
        archived_recordings_dir: str | Path | None,
    ) -> Path | None:
        candidates: list[Path] = []
        if self._audio_path.is_file():
            if state is not None and state.status in (
                RECOVERABLE_RECORDING_STATUSES | {SKIPPED_RECORDING_STATUS}
            ):
                return self._audio_path
            candidates.append(self._audio_path)
        archived = self._latest_archived_recording(archived_recordings_dir)
        if archived is not None and not self.is_managed_audio_path(archived):
            candidates.append(archived)
        if not candidates:
            return None
        return max(candidates, key=self._recording_sort_key)

    @staticmethod
    def _latest_archived_recording(
        archived_recordings_dir: str | Path | None,
    ) -> Path | None:
        if archived_recordings_dir is None:
            return None
        root = Path(archived_recordings_dir)
        if not root.is_dir():
            return None
        try:
            candidates = [
                path
                for path in root.iterdir()
                if path.is_file() and ARCHIVED_RECORDING_NAME_RE.fullmatch(path.name)
            ]
        except OSError:
            return None
        if not candidates:
            return None
        return max(candidates, key=LastRecordingStore._recording_sort_key)

    @staticmethod
    def _recording_sort_key(path: Path) -> tuple[int, str]:
        try:
            stat = path.stat()
        except OSError:
            return (0, path.name)
        mtime_ns = getattr(
            stat,
            "st_mtime_ns",
            int(stat.st_mtime * 1_000_000_000),
        )
        return (mtime_ns, path.name)

    def has_recoverable_recording(self) -> bool:
        with self._lock:
            state = self.load()
            if state is None:
                return False
            if state.status not in RECOVERABLE_RECORDING_STATUSES:
                return False
            return self._audio_path.is_file()

    def is_managed_audio_path(self, path: str | Path) -> bool:
        try:
            candidate = Path(path).resolve()
        except OSError:
            candidate = Path(path)
        try:
            managed = self._audio_path.resolve()
        except OSError:
            managed = self._audio_path
        return candidate == managed

    def clear(self, *, expected_recording_id: str | None = None) -> bool:
        with self._lock:
            state = self.load()
            self._refuse_when_unreadable()
            if expected_recording_id is not None and (
                state is None or state.recording_id != expected_recording_id
            ):
                return False
            # Removing either side while pending metadata is still needed
            # could resurrect stale metadata or leave a staged WAV hidden.
            if self._pending_state_path.exists():
                return False
            try:
                refuse_to_overwrite_unreadable(self._audio_path)
                self._audio_path.unlink(missing_ok=True)
            except OSError:
                # Preserve the state file so the recording remains discoverable
                # and a later retry can finish the cleanup.
                return False
            # The backup goes first, and it is not optional. `load` falls
            # through to it whenever the primary is missing -- which is exactly
            # what this method has just arranged -- and then republishes it, so
            # deleting only the primary put the cleared state permanently back,
            # pointing at the WAV that was deleted a moment earlier. Removing
            # the backup first also means a failure here leaves the pair intact
            # rather than a primary with no recovery copy.
            try:
                backup_path(self._state_path).unlink(missing_ok=True)
            except OSError:
                return False
            try:
                self._state_path.unlink(missing_ok=True)
            except OSError:
                return False
            return True

    def _save_state(self, state: LastRecordingState) -> None:
        atomic_write_json(
            self._state_path,
            asdict(state),
            ensure_ascii=True,
            keep_backup=True,
        )

    def _orphaned_audio_state(self) -> LastRecordingState | None:
        if not self._audio_path.is_file():
            return None
        return LastRecordingState(
            audio_path=str(self._audio_path),
            recording_id="",
            created_at="",
            status="captured",
        )
