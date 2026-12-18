from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .app_paths import transcript_history_path
from .persistence import (
    SOURCE_BACKUP_PRIMARY_UNREADABLE,
    SOURCE_UNREADABLE,
    StoreUnavailableError,
    atomic_write_json,
    backup_path,
    load_json_with_backup,
    lock_for_path,
    note_unreadable_store,
    publish_after_retiring_backup,
    quarantine_corrupt_file,
    store_unavailable_error,
)
from .unfinished_recordings import safe_recording_id

_LOGGER = logging.getLogger(__name__)
_SOURCE_PARTIAL = "partial"

HistoryStorageSignature = tuple[int, int] | None
DISPLAY_TIMEZONE_LOCAL = "local"
DISPLAY_TIMEZONE_UTC = "utc"
VALID_HISTORY_DISPLAY_TIMEZONES = (DISPLAY_TIMEZONE_LOCAL, DISPLAY_TIMEZONE_UTC)
# Separates a failure's reason from the transcript it carries when the
# transcript could not be written to history (`unsaved_transcript_failure`).
_UNSAVED_TRANSCRIPT_LABEL = " Transcript: "


def unsaved_transcript_failure(reason: str, transcript: str) -> str:
    """The failure message of a transcription history could not take.

    It carries the transcript, so the dialog that shows the failure still
    offers the text: it is in no entry. Logs and notifications show only
    `failure_reason`; a dialog shows the two parts apart
    (`split_unsaved_transcript`).
    """
    return f"{reason}{_UNSAVED_TRANSCRIPT_LABEL}{transcript}"


def split_unsaved_transcript(message: str) -> tuple[str, str]:
    """A failure message's reason and the transcript it carries ("" if none)."""
    reason, _label, transcript = message.partition(_UNSAVED_TRANSCRIPT_LABEL)
    return reason, transcript


def failure_reason(message: str) -> str:
    """A transcription failure message without a transcript it carries."""
    return split_unsaved_transcript(message)[0]


def recording_audio_path_key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _resolved_recording_audio_key(path: Path | str) -> str:
    try:
        return recording_audio_path_key(Path(path).resolve(strict=True))
    except (RuntimeError, ValueError) as exc:
        raise StoreUnavailableError(
            f"The audio path could not be checked: {path}"
        ) from exc


class RecoveryAudioLinkedError(StoreUnavailableError):
    """History already owns the audio of a stale recovery row."""

    def __init__(self) -> None:
        super().__init__("A transcript in History is linked to this recording.")


class RecoveryAlreadyTranscribedError(StoreUnavailableError):
    """An Import already saved a transcript for this recovery row."""

    def __init__(self) -> None:
        super().__init__("A transcript for this recording is already in History.")


class RecoveryAudioLinks:
    """Look up recovery audio while avoiding unrelated History filesystem paths."""

    def __init__(self, paths: Iterable[str]) -> None:
        self._paths_by_name: dict[str, set[str]] = {}
        self._short_paths: set[str] = set()
        for path in paths:
            if not path:
                continue
            key = recording_audio_path_key(path)
            name = os.path.basename(key)
            self._paths_by_name.setdefault(name, set()).add(key)
            if os.name == "nt" and re.fullmatch(r"[^~]+~[0-9]+\.wav", name):
                self._short_paths.add(key)

    def contains(self, path: Path) -> bool:
        key = recording_audio_path_key(path)
        named = self._paths_by_name.get(os.path.basename(key), ())
        if key in named:
            return True
        # Reveal resolves the recovery path before opening Explorer. A History
        # import of that path can spell a junction or a file link differently.
        resolved = _resolved_recording_audio_key(path)
        real_named = self._paths_by_name.get(os.path.basename(resolved), ())
        if resolved in real_named:
            return True
        for candidate in {*named, *real_named, *self._short_paths}:
            try:
                if _resolved_recording_audio_key(candidate) == resolved:
                    return True
            except (FileNotFoundError, NotADirectoryError):
                # History can retain entries whose audio was removed.
                continue
        return False


@dataclass(slots=True)
class _AudioReservation:
    exclusive: bool
    count: int = 1


@dataclass(frozen=True, slots=True)
class HistoryEntryListChange:
    kind: str
    previous_start: int
    previous_stop: int
    current_start: int
    current_stop: int


@dataclass(slots=True)
class TranscriptHistoryEntry:
    created_at: str
    text: str
    engine: str
    model: str
    mode: str
    source_recording_id: str = ""
    source_audio_path: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TranscriptHistoryEntry:
        text = raw.get("text")
        return cls(
            created_at=str(raw.get("created_at", "")),
            text=text if isinstance(text, str) else "",
            engine=str(raw.get("engine", "")),
            model=str(raw.get("model", "")),
            mode=str(raw.get("mode", "")),
            source_recording_id=str(raw.get("source_recording_id", "")).strip(),
            source_audio_path=str(raw.get("source_audio_path", "")).strip(),
        )

    @classmethod
    def new(
        cls,
        *,
        text: str,
        engine: str,
        model: str,
        mode: str,
        source_recording_id: str = "",
        source_audio_path: str = "",
    ) -> TranscriptHistoryEntry:
        timestamp = datetime.now(UTC).isoformat(timespec="seconds")
        return cls(
            created_at=timestamp,
            text=str(text or ""),
            engine=str(engine or ""),
            model=str(model or ""),
            mode=str(mode or ""),
            source_recording_id=str(source_recording_id or "").strip(),
            source_audio_path=str(source_audio_path or "").strip(),
        )


def imported_recording_id(entry: TranscriptHistoryEntry) -> str:
    """Return an Import's recording ID in the unfinished WAV's spelling."""
    return (
        safe_recording_id(entry.source_recording_id) if entry.mode == "import" else ""
    )


def edited_entry(entry: TranscriptHistoryEntry, text: str) -> TranscriptHistoryEntry:
    """``entry`` with the edited ``text``, exactly as `update_entry_text`
    stores it, so a caller can tell the controller what the entry is now."""
    return replace(entry, text=str(text or "").strip())


_UNDATED_SORTS_OLDEST = datetime.min.replace(tzinfo=UTC)


def _chronological_sort_key(
    entry: TranscriptHistoryEntry,
) -> tuple[int, datetime]:
    """Sort by the recorded time, with anything undatable treated as oldest.

    The app always writes `datetime.now(UTC).isoformat(timespec="seconds")`, so
    only an imported or hand-edited file can carry something else. Such an entry
    sorting oldest means a trim removes it before it removes a real dictation,
    which is the safer of the two directions. Parsed rather than compared as a
    string so a file written with a different UTC offset still orders correctly.
    """
    raw = str(entry.created_at or "").strip()
    if not raw:
        return (0, _UNDATED_SORTS_OLDEST)
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return (0, _UNDATED_SORTS_OLDEST)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return (1, parsed)


_ClearSnapshot = tuple[
    tuple[TranscriptHistoryEntry, ...], tuple[TranscriptHistoryEntry, ...]
]


class TranscriptHistoryStore:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or transcript_history_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = lock_for_path(self._path)
        self._audio_reservations: dict[tuple[str, str], _AudioReservation] = {}
        self._audio_reservation_lock = threading.Lock()
        self._append_trim_listener: (
            Callable[[tuple[TranscriptHistoryEntry, ...]], None] | None
        ) = None
        # Read-modify-write callers hold the path lock across both steps.
        self._last_read_source = "missing"

    @property
    def path(self) -> Path:
        return self._path

    def storage_signature(self) -> HistoryStorageSignature:
        try:
            stat = self._path.stat()
        except FileNotFoundError:
            return None
        except OSError:
            return (time.monotonic_ns(), -1)
        return (int(stat.st_mtime_ns), int(stat.st_size))

    def load(self) -> list[TranscriptHistoryEntry]:
        with self._lock:
            entries, self._last_read_source = self._load_from_path(self._path)
            return entries

    def load_for_edit(self) -> list[TranscriptHistoryEntry]:
        """Load a complete snapshot before a write or a decision that leads to one."""
        with self._lock:
            entries = self.load()
            self._refuse_after_read()
            return entries

    def load_for_recording_recovery(self) -> tuple[list[TranscriptHistoryEntry], bool]:
        """Return rows used to protect audio and whether they can authorize cleanup."""
        with self._lock:
            entries = self.load()
            if self._last_read_source in (
                _SOURCE_PARTIAL,
                SOURCE_BACKUP_PRIMARY_UNREADABLE,
            ):
                return entries, False
            self._refuse_after_read()
            return entries, True

    @contextmanager
    def reserve_recording_audio(
        self, path: Path | str, *, recovery: bool = False
    ) -> Iterator[None]:
        """Keep Import and recovery from acting on the same WAV at once."""
        resolved = _resolved_recording_audio_key(path)
        with self._reserve_audio(("path", resolved), exclusive=recovery):
            # A move can win between resolution and reservation. Once we hold
            # it, another app action cannot remove the file before we use it.
            Path(resolved).stat()
            yield

    def reserve_retry(self, recording_id: str) -> AbstractContextManager[None]:
        """Exclude an import while allowing a Retry to replace another Retry."""
        return self._reserve_audio(
            ("recording", safe_recording_id(recording_id)), exclusive=False
        )

    def reserve_recovery_recording(
        self, recording_id: str
    ) -> AbstractContextManager[None]:
        """Serialize recovery and managed Import even when they use different WAVs."""
        return self._reserve_audio(
            ("recording", safe_recording_id(recording_id)), exclusive=True
        )

    @contextmanager
    def _reserve_audio(
        self, key: tuple[str, str], *, exclusive: bool
    ) -> Iterator[None]:
        with self._audio_reservation_lock:
            reservation = self._audio_reservations.get(key)
            if reservation is None:
                reservation = _AudioReservation(exclusive)
                self._audio_reservations[key] = reservation
            elif exclusive or reservation.exclusive:
                raise StoreUnavailableError(
                    "This recording is in use by another transcription or recovery action."
                )
            else:
                reservation.count += 1
        try:
            yield
        finally:
            with self._audio_reservation_lock:
                reservation.count -= 1
                if reservation.count == 0:
                    del self._audio_reservations[key]

    @contextmanager
    def change_recovery_audio(
        self, path: Path, *, recording_id: str = ""
    ) -> Iterator[None]:
        """Reserve a recovery WAV and prevent new links during a move or delete."""
        with (
            self.reserve_recording_audio(path, recovery=True),
            self.guard_recovery_audio(path, recording_id=recording_id),
        ):
            yield

    @contextmanager
    def guard_recovery_audio(
        self, path: Path, *, recording_id: str = ""
    ) -> Iterator[None]:
        """Prevent a recovery action from removing or moving linked audio."""
        with self._lock:
            entries = self.load_for_edit()
            links = RecoveryAudioLinks(entry.source_audio_path for entry in entries)
            if links.contains(path):
                raise RecoveryAudioLinkedError()
            recording_key = safe_recording_id(recording_id)
            if recording_key and any(
                imported_recording_id(entry) == recording_key for entry in entries
            ):
                raise RecoveryAlreadyTranscribedError()
            # A different app worker cannot link the path until the action ends.
            yield

    @contextmanager
    def guard_recording_audio_link(self, path: Path) -> Iterator[None]:
        """Check an original still exists under the same lock as its removal."""
        with self._lock:
            path.stat()
            yield

    def _refuse_after_read(self) -> None:
        self._require_writable_source(self._last_read_source)

    def _require_writable_source(self, source: str) -> None:
        if source == _SOURCE_PARTIAL:
            raise StoreUnavailableError(
                "Transcript history is partially damaged. Its history files were "
                "left unchanged. Keep both copies before restoring an intact snapshot."
            )
        if source in (SOURCE_UNREADABLE, SOURCE_BACKUP_PRIMARY_UNREADABLE):
            raise store_unavailable_error(self._path)

    def count(self) -> int:
        return len(self.load())

    @classmethod
    def snapshot_count(cls, path: Path) -> int | None:
        """Count a readable snapshot without locking or repairing the history.

        Settings recovery already holds the settings lock. History appends take
        these locks in the opposite order, so only inspect the atomic files.
        """
        try:
            entries, source = cls._read_payload(path)
        except OSError:
            return None
        if source in (
            SOURCE_UNREADABLE,
            SOURCE_BACKUP_PRIMARY_UNREADABLE,
            _SOURCE_PARTIAL,
        ):
            return None
        return len(entries) if entries is not None else 0

    def save(self, entries: list[TranscriptHistoryEntry]) -> None:
        with self._lock:
            _, source = self._read_payload(self._path)
            self._require_writable_source(source)
            self._write(entries)

    def _write(
        self,
        entries: list[TranscriptHistoryEntry],
        *,
        publish: Callable[[Path, Path], None] | None = None,
    ) -> None:
        atomic_write_json(
            self._path,
            [asdict(item) for item in entries],
            ensure_ascii=True,
            keep_backup=True,
            publish=publish,
        )

    def _write_without_stale_backup(
        self, entries: list[TranscriptHistoryEntry]
    ) -> None:
        """Publish a deletion or edit only when the old backup can be removed."""
        # Recovery normally republishes the primary. If it could not, the
        # backup may still be the only copy, so it cannot be removed first.
        _, source = self._read_payload(self._path)
        self._require_writable_source(source)
        if source != "primary":
            raise store_unavailable_error(self._path)
        self._write(entries, publish=publish_after_retiring_backup)

    def add_entry(
        self, entry: TranscriptHistoryEntry, max_items: int | Callable[[], int]
    ) -> bool:
        return bool(self.append_entries([entry], max_items=max_items))

    def set_append_trim_listener(
        self, listener: Callable[[tuple[TranscriptHistoryEntry, ...]], None]
    ) -> None:
        """Report committed append evictions in write order under the store lock.

        The listener must only hand off data. Explicit edits and deletions
        do not emit this notification.
        """
        with self._lock:
            self._append_trim_listener = listener

    def append_entries(
        self,
        entries: list[TranscriptHistoryEntry],
        *,
        max_items: int | Callable[[], int],
    ) -> int:
        incoming = [item for item in entries if item.text.strip()]
        if not incoming:
            return 0
        with self._lock:
            current = self.load()
            self._refuse_after_read()
            # A queued file import must not trim with the former limit after
            # another history operation changed the committed retention.
            limit = _normalize_limit(max_items() if callable(max_items) else max_items)
            merged = self._trim_entries(current + incoming, max_items=limit)
            retained_ids = {id(item) for item in merged}
            retained = sum(id(item) in retained_ids for item in incoming)
            if retained:
                # An append can be the first writer to apply a lower limit
                # after settings commit. Retire the pre-reduction backup too.
                if 0 < limit < len(current):
                    self._write_without_stale_backup(merged)
                else:
                    self._write(merged)
                listener = self._append_trim_listener
                if listener is not None and len(merged) < len(current) + retained:
                    evicted = tuple(
                        item for item in current if id(item) not in retained_ids
                    )
                    try:
                        listener(evicted)
                    except Exception:
                        _LOGGER.exception(
                            "Could not report transcript history retention"
                        )
            return retained

    def append_import_entries(
        self,
        entries: list[TranscriptHistoryEntry],
        *,
        max_items: int,
        confirmed_count: int,
    ) -> int:
        """Fill current free slots with the newest confirmed imports.

        Recount and write under the same lock as dictation saves. Even when
        a confirmation was shown with more space or history is already above
        its limit, this operation never uses retention to remove stored entries.
        """
        incoming = [item for item in entries if item.text.strip()]
        limit = _normalize_limit(max_items)
        with self._lock:
            current = self.load_for_edit()
            available = min(confirmed_count, len(incoming))
            if limit:
                available = min(available, limit - len(current))
            if available <= 0:
                return 0
            if available < len(incoming):
                incoming = select_newest_entries(incoming, max_items=available)
            self._write(self._trim_entries(current + incoming, max_items=0))
        return len(incoming)

    def apply_max_items(self, max_items: int) -> int:
        """Delete entries after the user explicitly changes the history limit."""
        with self._lock:
            entries = self.load()
            self._refuse_after_read()
            trimmed = self._trim_entries(entries, max_items=max_items)
            removed = len(entries) - len(trimmed)
            if removed > 0:
                self._write_without_stale_backup(trimmed)
            return removed

    def snapshot_for_clear(self) -> _ClearSnapshot:
        """Capture exactly the entries covered by a clear confirmation."""
        with self._lock:
            rows = tuple(self.load_for_edit())
            backup = (
                self._backup_rows()
                if not rows and self._last_read_source == "primary"
                else ()
            )
            return rows, backup

    def clear(self, *, expected_snapshot: _ClearSnapshot | None = None) -> int:
        with self._lock:
            current = self.snapshot_for_clear()
            if expected_snapshot is not None and current != expected_snapshot:
                raise StoreUnavailableError("History changed. Review it and try again.")
            rows, backup = current
            if rows or backup:
                self._write_without_stale_backup([])
            return len(rows)

    def _backup_rows(self) -> tuple[TranscriptHistoryEntry, ...]:
        """Check whether losing an already cleared primary could restore entries."""
        try:
            payload = json.loads(backup_path(self._path).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, RecursionError):
            return ()
        return (
            tuple(self._entries_from_payload(payload))
            if isinstance(payload, list)
            else ()
        )

    def delete_entry(self, entry: TranscriptHistoryEntry) -> int:
        return self.delete_entries([entry])

    def delete_entries(self, entries: list[TranscriptHistoryEntry]) -> int:
        """Remove ``entries`` from history; their audio files stay.

        A retranscription links the same file as the entry it repeats, so a
        file can belong to several entries, and the archive's own retention
        (`recordings_max_count`) is what removes recordings. Logged without
        text, so a log shows that a delete happened (owner's crash report of
        2026-10-23 had none).
        """
        if not entries:
            return 0
        with self._lock:
            current = self.load()
            self._refuse_after_read()
            removed = 0
            for entry in entries:
                try:
                    index = current.index(entry)
                except ValueError:
                    continue
                current.pop(index)
                removed += 1
            if removed > 0:
                self._write_without_stale_backup(current)
                _LOGGER.info("history_entries_deleted count=%d", removed)
            return removed

    def update_entry_text(self, entry: TranscriptHistoryEntry, text: str) -> int:
        updated = edited_entry(entry, text)
        if not updated.text:
            return 0
        return self.update_entry(entry, updated)

    def update_entry(
        self,
        original: TranscriptHistoryEntry,
        updated: TranscriptHistoryEntry,
    ) -> int:
        if not updated.text.strip():
            return 0
        with self._lock:
            current = self.load()
            self._refuse_after_read()
            if current.count(original) > 1:
                raise ValueError(
                    "This transcript has identical copies in History. "
                    "Remove a duplicate before editing it."
                )
            try:
                index = current.index(original)
            except ValueError:
                return 0
            current[index] = updated
            self._write_without_stale_backup(current)
            return 1

    def recent_entries(self, limit: int = 10) -> list[TranscriptHistoryEntry]:
        entries = self.load()
        return self._recent_entries_from(entries, limit)

    def recent_entries_with_count(
        self,
        limit: int = 10,
    ) -> tuple[list[TranscriptHistoryEntry], int]:
        entries = self.load()
        return self._recent_entries_from(entries, limit), len(entries)

    @staticmethod
    def _recent_entries_from(
        entries: list[TranscriptHistoryEntry],
        limit: int,
    ) -> list[TranscriptHistoryEntry]:
        keep = _normalize_limit(limit)
        selected = entries if keep == 0 else entries[-keep:]
        return list(reversed(selected))

    def export_to_file(self, path: Path) -> int:
        if path.resolve() in {self._path.resolve(), backup_path(self._path).resolve()}:
            raise ValueError(
                "Choose a different destination. This file is used by transcript history."
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            # The destination is a file the user picked in a Save dialog, and
            # routinely a previous export. Reading the history as empty here
            # loses no transcript, but it replaces that file with `[]` and
            # reports "Exported 0 entries" -- a successful-looking export that
            # destroyed the copy it was supposed to duplicate. The refusal
            # reaches `run_history_export`'s existing "Export failed" box.
            entries = self.load()
            self._refuse_after_read()
        payload = [asdict(item) for item in entries]
        atomic_write_json(path, payload, ensure_ascii=True, keep_backup=False)
        return len(entries)

    def import_from_file(self, path: Path) -> list[TranscriptHistoryEntry]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            # Only recordings handled by this profile establish audio links.
            return [
                replace(entry, source_recording_id="", source_audio_path="")
                for entry in self._entries_from_payload(payload)
            ]
        except OSError as exc:
            raise ValueError(f"Failed to read import file: {exc}") from exc
        except UnicodeDecodeError as exc:
            # Raised by `read_text` above, before `json.loads` is ever reached,
            # and it is not a `json.JSONDecodeError` -- the two are siblings
            # under `ValueError`, so clause order decides nothing here and the
            # arm below would never catch it. Without this arm it escapes
            # uncaught and the caller, which shows the message verbatim, reads
            # a codec offset instead of what to do.
            raise ValueError(
                "Selected file is not UTF-8 text. Re-export it, or save it as "
                "UTF-8, and try again."
            ) from exc
        except json.JSONDecodeError as exc:
            raise ValueError("Selected file is not valid JSON.") from exc
        except RecursionError as exc:
            raise ValueError("Selected file contains JSON nested too deeply.") from exc

    def _trim_entries(
        self,
        entries: list[TranscriptHistoryEntry],
        *,
        max_items: int,
    ) -> list[TranscriptHistoryEntry]:
        """Order chronologically, then keep the newest ``max_items``.

        Position used to stand in for time, and an import breaks that: the
        imported entries are appended at the end whatever their timestamps say,
        so the front of the list -- what this deletes -- is no longer the
        oldest. Measured: twelve August-2026 dictations, a 40-entry export from
        March 2024 imported back, then the limit lowered to 40. **All twelve
        dictations were deleted and all forty imports kept**, while both
        confirmation prompts said "will delete N oldest entries".
        `recent_entries` had the same defect from the same cause and reported
        the 2024 entries as the newest.

        The sort runs before the early returns on purpose: "import all and set
        unlimited" is exactly the flow that produces a mis-ordered store, and
        it lands here with ``max_items == 0``, so returning early would leave
        the file out of order for the *next* limit change to trim wrongly. It
        is stable, so entries sharing a timestamp -- the app stamps whole
        seconds -- keep their insertion order.
        """
        return select_newest_entries(entries, max_items=max_items)

    @staticmethod
    def _entries_from_payload(payload: Any) -> list[TranscriptHistoryEntry]:
        if isinstance(payload, dict):
            payload = payload.get("entries", None)
        if not isinstance(payload, list):
            raise ValueError("Expected a JSON array of transcript entries.")

        entries: list[TranscriptHistoryEntry] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            entry = TranscriptHistoryEntry.from_dict(item)
            if entry.text.strip():
                entries.append(entry)
        return entries

    @classmethod
    def _read_payload(
        cls, path: Path
    ) -> tuple[list[TranscriptHistoryEntry] | None, str]:
        entries: list[TranscriptHistoryEntry] = []

        def has_history(payload: list[Any]) -> bool:
            nonlocal entries
            entries = cls._entries_from_payload(payload)
            # An empty list is a cleared history. A nonempty list with no
            # readable rows is unusable and lets the loader try the backup.
            return not payload or bool(entries)

        payload, source = load_json_with_backup(
            path, expected_type=list, is_usable=has_history
        )
        if payload is None:
            return None, source
        if source != SOURCE_BACKUP_PRIMARY_UNREADABLE and len(entries) != len(payload):
            # The good rows may be newer than the backup. Neither replacing
            # one snapshot with the other nor merging them is safe.
            source = _SOURCE_PARTIAL
        return entries, source

    @classmethod
    def _load_from_path(
        cls,
        path: Path,
    ) -> tuple[list[TranscriptHistoryEntry], str]:
        """Return readable rows and their snapshot's state for later writes."""
        if not path.exists() and not backup_path(path).exists():
            return [], "missing"
        entries, source = cls._read_payload(path)
        # The backup answered and the primary is there, unopened. Its content
        # is unknown, so the recovery below must not run: the quarantine would
        # rename the primary out from under the name the next load reads and
        # the republish would put the backup over it, and nothing here can
        # tell which of the two copies is the newer one. The data is answered
        # from the backup in memory, and the unreadable flag keeps every
        # read-modify-write off the file until it can be read again.
        if source in (SOURCE_UNREADABLE, SOURCE_BACKUP_PRIMARY_UNREADABLE):
            note_unreadable_store(path)
            return entries or [], source
        if source == _SOURCE_PARTIAL:
            _LOGGER.warning("history_store_partially_damaged path=%s", path.name)
        if entries is None:
            quarantine_corrupt_file(path, include_backup=True)
            return [], source
        if source == "backup":
            # Whatever is in the primary lost to the backup, so it is unusable
            # by definition; keep it under a `.corrupt.` name instead of having
            # the republish below overwrite it. A *missing* primary is the other
            # way to reach this branch and quarantining one is a no-op.
            quarantine_corrupt_file(path)
            # A republish is a convenience: the entries are already in hand,
            # recovered from the backup. Letting its write escape threw them
            # away along with it -- measured with the primary gone and the
            # directory unwritable (an antivirus quarantine plus a locked-down
            # profile), `load()` raised `PermissionError` and returned nothing,
            # and `SettingsDialog.__init__` calls these readers with no guard.
            # The data stays only in the `.bak` until a later write succeeds,
            # which is exactly the state this recovery already handles.
            try:
                cls(path=path).save(entries)
            except OSError:
                _LOGGER.exception("Could not republish %s from its backup", path)
        return entries, source


def select_newest_entries(
    entries: list[TranscriptHistoryEntry],
    *,
    max_items: int,
) -> list[TranscriptHistoryEntry]:
    """Order chronologically and keep the newest ``max_items`` (0 = all).

    The one definition of "which entries a limit keeps". The import flow needs
    the same answer as the trim: it used `imported_entries[:free_slots]`, the
    *front* of the file, and an export is written oldest-first -- so "Import
    only N" kept the oldest N and dropped the newest, the opposite of what the
    limit means everywhere else. Measured on a six-month export with two free
    slots: the import kept January and February while `apply_max_items(2)` on
    the same entries keeps May and June.

    By timestamp rather than by position, for the reason `_trim_entries`
    records: position is only a proxy for time, and an imported or
    hand-assembled file is exactly where that proxy fails.
    """
    ordered = sorted(entries, key=_chronological_sort_key)
    keep = _normalize_limit(max_items)
    if keep == 0 or len(ordered) <= keep:
        return ordered
    return ordered[-keep:]


def _normalize_limit(value: int) -> int:
    try:
        keep = int(value)
    except (TypeError, ValueError):
        return 1
    if keep < 0:
        return 0
    return keep


def join_recent_entries_for_clipboard(
    entries_newest_first: Iterable[TranscriptHistoryEntry],
) -> str:
    """Join selected recent-history entries in chronological paste order."""
    texts: list[str] = []
    for entry in reversed(list(entries_newest_first)):
        text = str(getattr(entry, "text", "") or "")
        if text:
            texts.append(text)
    return "\n\n".join(texts)


def recent_entries_change_plan(
    previous_newest_first: Iterable[TranscriptHistoryEntry],
    current_newest_first: Iterable[TranscriptHistoryEntry],
    *,
    allow_text_updates: bool = True,
) -> list[HistoryEntryListChange]:
    previous = list(previous_newest_first)
    current = list(current_newest_first)
    matcher = SequenceMatcher(
        None,
        [_history_entry_full_key(entry) for entry in previous],
        [_history_entry_full_key(entry) for entry in current],
        autojunk=False,
    )
    changes: list[HistoryEntryListChange] = []
    for (
        tag,
        previous_start,
        previous_stop,
        current_start,
        current_stop,
    ) in matcher.get_opcodes():
        if tag == "equal":
            continue
        kind = str(tag)
        if (
            allow_text_updates
            and tag == "replace"
            and previous_stop - previous_start == current_stop - current_start
            and [
                _history_entry_identity_key(entry)
                for entry in previous[previous_start:previous_stop]
            ]
            == [
                _history_entry_identity_key(entry)
                for entry in current[current_start:current_stop]
            ]
        ):
            kind = "update"
        changes.append(
            HistoryEntryListChange(
                kind=kind,
                previous_start=previous_start,
                previous_stop=previous_stop,
                current_start=current_start,
                current_stop=current_stop,
            )
        )
    return changes


def map_recent_entry_rows(
    changes: Iterable[HistoryEntryListChange],
    previous_rows: Iterable[int],
) -> list[int]:
    ordered_changes = list(changes)
    mapped_rows: list[int] = []
    for row in previous_rows:
        current_row = _map_recent_entry_row(ordered_changes, row)
        if current_row is not None and current_row not in mapped_rows:
            mapped_rows.append(current_row)
    return mapped_rows


def _map_recent_entry_row(
    changes: list[HistoryEntryListChange],
    row: int,
) -> int | None:
    offset = 0
    for change in changes:
        if row < change.previous_start:
            break
        if row >= change.previous_stop:
            offset += (change.current_stop - change.current_start) - (
                change.previous_stop - change.previous_start
            )
            continue
        if change.kind == "update":
            return change.current_start + (row - change.previous_start)
        return None
    return row + offset


def _history_entry_identity_key(
    entry: TranscriptHistoryEntry,
) -> tuple[str, str, str, str, str, str]:
    return (
        entry.created_at,
        entry.engine,
        entry.model,
        entry.mode,
        entry.source_recording_id,
        entry.source_audio_path,
    )


def _history_entry_full_key(
    entry: TranscriptHistoryEntry,
) -> tuple[str, str, str, str, str, str, str]:
    return (*_history_entry_identity_key(entry), entry.text)


def format_history_timestamp(value: str, display_timezone: str = "local") -> str:
    try:
        dt = datetime.fromisoformat(value)
    except Exception:
        return value

    mode = str(display_timezone or DISPLAY_TIMEZONE_LOCAL).strip().lower()
    if mode not in VALID_HISTORY_DISPLAY_TIMEZONES:
        mode = DISPLAY_TIMEZONE_LOCAL
    try:
        if dt.tzinfo is None:
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        if mode == DISPLAY_TIMEZONE_UTC:
            return f"{dt.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')} UTC"
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return value
