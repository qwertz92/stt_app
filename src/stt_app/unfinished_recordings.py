"""Recordings an earlier session did not transcribe, kept for the next start.

The managed last recording (`last_recording_store`) is one slot that every new
recording overwrites, so it can carry the newest unfinished recording at most.
A quit with several recordings in the queue, or with failed recordings waiting
for Retry, used to drop all the others: their audio lived only in memory.

This store is a directory of WAV files and nothing else. Each file name
carries the recording's time, id and, when it is known, the language it was
made in; the duration and size come from the file itself, so there is no index
file that could be unreadable, damaged or out of step with the directory. A save
always writes a new file and never replaces one, so nothing written earlier can
be lost to a later write.
"""

from __future__ import annotations

import re
import shutil
import threading
import wave
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from .app_paths import (
    KEPT_RECORDING_NAME_RE,
    KEPT_RECORDING_PREFIX,
    unfinished_recordings_dir,
)
from .persistence import atomic_write_bytes, publish_new_file

_STAMP_FORMAT = "%Y%m%d_%H%M%S"
# `unfinished_<stamp>_<id>[.<language>].wav`: neither the id nor the language can
# hold a dot, so the optional middle part is unambiguous, and a file the
# previous version wrote (no language) matches as before.
_NAME_RE = re.compile(
    r"^unfinished_(?P<stamp>[0-9]{8}_[0-9]{6})_(?P<id>[A-Za-z0-9-]+)"
    r"(?:\.(?P<language>[A-Za-z0-9-]+))?\.wav$",
    re.IGNORECASE,
)
_ID_UNSAFE_RE = re.compile(r"[^A-Za-z0-9-]+")


@dataclass(frozen=True, slots=True)
class UnfinishedRecording:
    path: Path
    recording_id: str
    # Local wall-clock time the recording ended, as the queue rows show it.
    recorded_at: datetime | None
    duration_s: float | None
    size_bytes: int | None
    # The language selection the recording was made under; "" when unknown.
    language_mode: str = ""
    # When listed beside another WAV with the same ID, only the path identifies it.
    id_conflict: bool = False


def safe_recording_id(recording_id: str) -> str:
    """The id as it can stand in a file name ("" when nothing is left)."""
    return _ID_UNSAFE_RE.sub("-", str(recording_id or "").strip()).strip("-")


def recording_audio_matches(path: Path, original: BinaryIO) -> bool:
    """Compare a file and an audio stream byte for byte without another full copy."""
    with path.open("rb") as selected:
        for chunk in iter(partial(selected.read, 1024 * 1024), b""):
            if original.read(len(chunk)) != chunk:
                return False
    return not original.read(1)


def recording_files_match(path: Path, original: Path) -> bool:
    """Compare two audio files without loading either into memory."""
    with original.open("rb") as audio:
        return recording_audio_matches(path, audio)


def _recording_file_name(
    prefix: str, recorded_at: datetime, recording_id: str, language_mode: str
) -> str:
    stamp = recorded_at.strftime(_STAMP_FORMAT)
    language = safe_recording_id(language_mode).lower()
    suffix = f".{language}" if language else ""
    return f"{prefix}{stamp}_{recording_id}{suffix}.wav"


def save_kept_recording(
    directory: Path,
    wav_bytes: bytes,
    *,
    recording_id: str,
    recorded_at: datetime,
    language_mode: str,
    previous_directory: Path | None = None,
) -> Path:
    """Preserve audio outside the unfinished list and the archive quota."""
    name = _recording_file_name(
        KEPT_RECORDING_PREFIX,
        recorded_at,
        safe_recording_id(recording_id),
        language_mode,
    )
    if previous_directory is not None and previous_directory != directory:
        # The configured archive may have become available since Stop.
        try:
            previous, found = _recording_destination(
                previous_directory / name, match=wav_bytes
            )
        except OSError:
            # Checking for a duplicate is optional. The intended archive
            # can still be writable when the local fallback is inaccessible.
            pass
        else:
            if found:
                return previous
    target, found = _recording_destination(directory / name, match=wav_bytes)
    if not found:
        atomic_write_bytes(target, wav_bytes, publish=publish_new_file)
    return target


def _recording_destination(
    target: Path, *, match: bytes | None = None
) -> tuple[Path, bool]:
    """Choose a free name or identify an existing byte-for-byte match."""
    base = target
    counter = 1
    # A symlink can point back to the slot that is about to rotate.
    # Treat even a dangling link as an occupied name, never as a backup.
    while target.is_symlink() or target.exists():
        if match is not None and not target.is_symlink():
            try:
                if recording_audio_matches(target, BytesIO(match)):
                    return target, True
            except OSError:
                # An unreadable file still occupies its name.
                pass
        counter += 1
        target = base.with_stem(f"{base.stem}_{counter}")
    return target, False


def wav_duration_seconds(path: Path) -> float | None:
    """The WAV header's length, or None for a file that is not a readable WAV."""
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
    except (OSError, EOFError, wave.Error):
        return None
    if rate <= 0:
        return None
    return frames / float(rate)


class UnfinishedRecordingStore:
    def __init__(self, directory: Path | None = None) -> None:
        # Resolved lazily: building a controller must not create folders.
        self._directory = directory
        self._save_lock = threading.Lock()

    @property
    def directory(self) -> Path:
        if self._directory is None:
            self._directory = unfinished_recordings_dir()
        return self._directory

    def save(
        self,
        wav_bytes: bytes,
        *,
        recording_id: str,
        recorded_at: datetime,
        language_mode: str = "",
        verify_existing: bool = False,
        allow_new_id_on_scan_error: bool = False,
    ) -> Path | None:
        """Keep one recording; None when the same recording is already kept.

        `language_mode` is the language selection it was made under, kept in
        the file name so that its transcription can use it; "" when unknown.
        When `verify_existing` is set, return an existing path only after its
        bytes match. A conflicting WAV stays under its ID and the verified save
        uses the next free suffix. Use this before releasing any other source.
        Raises `OSError` when the file cannot be written.
        """
        if not wav_bytes:
            return None
        safe_id = safe_recording_id(recording_id)
        if not safe_id:
            raise ValueError("a recording id is required")
        with self._save_lock:
            if verify_existing:
                try:
                    candidate_id, verified = self._verified_save_destination(
                        safe_id, wav_bytes
                    )
                except OSError:
                    if not allow_new_id_on_scan_error:
                        raise
                    # At Quit there is no later write. A folder may still
                    # allow exclusive creation even when it cannot be listed.
                    candidate_id = uuid4().hex
                else:
                    if verified is not None:
                        return verified
            elif self.find(safe_id) is not None:
                return None
            else:
                candidate_id = safe_id
            path = self.directory / _recording_file_name(
                "unfinished_", recorded_at, candidate_id, language_mode
            )
            atomic_write_bytes(path, bytes(wav_bytes), publish=publish_new_file)
            return path

    def _verified_save_destination(
        self, recording_id: str, wav_bytes: bytes
    ) -> tuple[str, Path | None]:
        recordings: dict[str, list[Path]] = {}
        for recording in self.find_all(recording_id, include_suffixed=True):
            recordings.setdefault(recording.recording_id, []).append(recording.path)
        for candidate_id in sorted(recordings, key=lambda value: value != recording_id):
            paths = recordings[candidate_id]
            for path in paths:
                try:
                    if recording_audio_matches(path, BytesIO(wav_bytes)):
                        return candidate_id, path
                except OSError:
                    # A locked file still occupies its ID, but cannot stand in
                    # for this recording.
                    pass
        counter = 1
        candidate_id = recording_id
        while candidate_id in recordings:
            counter += 1
            candidate_id = f"{recording_id}-{counter}"
        return candidate_id, None

    def find(self, recording_id: str) -> UnfinishedRecording | None:
        """The oldest recording with this ID. Raises if the scan fails."""
        return next(iter(self.find_all(recording_id)), None)

    def find_all(
        self, recording_id: str, *, include_suffixed: bool = False
    ) -> list[UnfinishedRecording]:
        """List all matches; optionally include IDs assigned during a conflicting save."""
        safe_id = safe_recording_id(recording_id)
        if not safe_id:
            return []
        suffix_pattern = (
            re.compile(rf"{re.escape(safe_id)}-(?:[2-9]|[1-9][0-9]+)")
            if include_suffixed
            else None
        )
        return [
            recording
            for recording in self.list_recordings()
            if recording.recording_id == safe_id
            or (
                suffix_pattern is not None
                and suffix_pattern.fullmatch(recording.recording_id) is not None
            )
        ]

    def list_recordings(
        self, *, problems: list[str] | None = None
    ) -> list[UnfinishedRecording]:
        """Every kept recording, oldest first.

        An absent directory is an empty store; one that exists and cannot be
        listed raises `OSError`, because "nothing kept" would be a wrong answer.
        """
        directory = self.directory
        try:
            paths = list(directory.iterdir())
        except FileNotFoundError:
            return []
        recordings = []
        counts: Counter[str] = Counter()
        for path in paths:
            match = _NAME_RE.fullmatch(path.name)
            if match is None:
                continue
            try:
                if not path.is_file():
                    continue
            except OSError as exc:
                if problems is None:
                    raise
                # A notice can show the other files, but a hidden namesake
                # still blocks ID-based cleanup. Writes always scan strictly.
                problems.append(f"Could not inspect {path.name} ({exc}).")
                counts[match.group("id")] += 1
                continue
            recordings.append(_describe(path, match))
            counts[match.group("id")] += 1
        recordings.sort(key=lambda item: item.path.name.lower())
        return [
            replace(item, id_conflict=True) if counts[item.recording_id] > 1 else item
            for item in recordings
        ]

    def discard(self, recording: UnfinishedRecording) -> None:
        """Delete one kept recording. Raises `OSError` when that fails."""
        recording.path.unlink(missing_ok=True)

    def move_to(
        self,
        recording: UnfinishedRecording,
        directory: Path,
        *,
        as_kept_copy: bool = False,
    ) -> Path:
        """Move one kept recording out of the store, never over another file.

        `as_kept_copy` names it `kept_...` instead of `unfinished_...`: the
        audio of a transcript History links
        (`app_paths.KEPT_RECORDING_NAME_RE`). Without it the name stays -- for
        a recording nobody transcribed. No retention count deletes either.
        Returns where it went. Raises `OSError` when the move fails; the file
        then stays where it was.
        """
        target = self._retained_path(recording, directory, as_kept_copy=as_kept_copy)
        return Path(shutil.move(str(recording.path), str(target)))

    def copy_to(self, recording: UnfinishedRecording, directory: Path) -> Path:
        """Publish a kept copy while the original is still recoverable."""
        target = self._retained_path(recording, directory, as_kept_copy=True)
        atomic_write_bytes(target, recording.path.read_bytes())
        return target

    @staticmethod
    def _retained_path(
        recording: UnfinishedRecording, directory: Path, *, as_kept_copy: bool
    ) -> Path:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        stem = recording.path.stem
        if as_kept_copy and stem.lower().startswith("unfinished_"):
            stem = KEPT_RECORDING_PREFIX + stem[len("unfinished_") :]
        return _recording_destination(directory / f"{stem}.wav")[0]

    def take_back(self, path: Path) -> Path:
        """Return a kept copy (`kept_<stamp>_<id>[.<language>][_<n>].wav`)
        to this store as `unfinished_<stamp>_<id>[.<language>].wav`, so that
        the next start offers it: its transcript reached no History entry.

        Also in this store's own folder (the recordings folder set to it),
        where a `kept_` name is never listed. A taken name gets `-<n>` on the
        id, which the listing still reads. A file of another name stays where
        it is and its path is answered. Raises `OSError` when the move fails;
        the file then stays where it was.
        """
        path = Path(path)
        match = KEPT_RECORDING_NAME_RE.fullmatch(path.name)
        if match is None:
            return path
        self.directory.mkdir(parents=True, exist_ok=True)
        identity, dot, language = match["rest"].partition(".")
        suffix = f"{dot}{language}"
        target = self.directory / f"unfinished_{match['stamp']}_{identity}{suffix}.wav"
        counter = 1
        while target.exists():
            counter += 1
            target = (
                self.directory
                / f"unfinished_{match['stamp']}_{identity}-{counter}{suffix}.wav"
            )
        return Path(shutil.move(str(path), str(target)))


def _describe(path: Path, match: re.Match[str]) -> UnfinishedRecording:
    try:
        recorded_at = datetime.strptime(  # noqa: DTZ007 (local time on purpose: the name is the user's wall clock, like the archive's)
            match.group("stamp"), _STAMP_FORMAT
        )
    except ValueError:
        recorded_at = None
    try:
        size_bytes = path.stat().st_size
    except OSError:
        size_bytes = None
    return UnfinishedRecording(
        path=path,
        recording_id=match.group("id"),
        recorded_at=recorded_at,
        duration_s=wav_duration_seconds(path),
        size_bytes=size_bytes,
        language_mode=(match.group("language") or "").lower(),
    )
