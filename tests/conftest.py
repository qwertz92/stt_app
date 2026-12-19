"""Shared test fakes and fixtures for controller tests.

Both test_controller.py and test_controller_coverage.py use these helper
classes to avoid duplicating ~150 lines of boilerplate.
"""

from __future__ import annotations

import atexit
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets

from stt_app.config import (
    DEFAULT_CANCEL_HOTKEY,
    FALLBACK_HOTKEY,
    OVERLAY_ERROR_ACTION_INSERT,
    OVERLAY_INITIAL_DETAIL,
)
from stt_app.controller import DictationController
from stt_app.settings_store import AppSettings
from stt_app.text_inserter import TextInsertionError


def create_directory_alias(alias: Path, target: Path) -> None:
    """Exercise directory identity even without Windows symlink privileges."""
    try:
        alias.symlink_to(target, target_is_directory=True)
        return
    except OSError as exc:
        if os.name != "nt" or exc.winerror != 1314:
            raise
    # The test creates both directories under one tmp_path. Only fixed
    # filenames reach cmd, even when the parent path has shell metacharacters.
    assert alias.parent == target.parent
    subprocess.run(
        ["cmd", "/d", "/c", "mklink", "/J", alias.name, target.name],
        cwd=target.parent,
        check=True,
        capture_output=True,
        timeout=10,
    )
    assert alias.is_junction() and alias.samefile(target)


@pytest.fixture(autouse=True)
def _isolate_appdata(monkeypatch, tmp_path):
    r"""Point the app's data directory -- and the fallback behind it -- at tmp.

    Setting `APPDATA` alone is not isolation. `app_paths._appdata_base_root`
    falls back to `Path.home() / "AppData" / "Roaming"` when the variable is
    missing, and on Windows that *is* `%APPDATA%`, so a test that does
    `monkeypatch.delenv("APPDATA")` escapes the sandbox entirely and reaches
    the developer's real data folder. `appdata_root` is not a lookup: it
    creates the directory and renames a legacy `tts_app` install onto the
    current name. Reproduced before this fixture was widened -- one test,
    `test_appdata_root_falls_back_to_home_when_APPDATA_unset`, moved a home
    directory's `settings.json`, `transcript_history.json` and recordings.

    It does not fire on a machine that already has `%APPDATA%\stt_app`, which
    is why it went unnoticed here; on a machine with only the legacy folder,
    running the test suite moves the user's data.

    `Path.home()` reads `USERPROFILE` on Windows and `HOME` elsewhere, so both
    are set. Three other `src/` call sites read it -- twice in
    `history_ui_actions.py` and once in `settings_dialog_benchmark.py` -- and
    all three only build a *suggested* path for `QFileDialog.getSaveFileName`,
    which `_forbid_blocking_modal_dialogs` refuses before it can open, so none
    of them can reach the real home either. The two `expanduser("~")` calls
    resolve the default Hugging Face cache, which `pytest_configure` already
    redirects with `HF_HOME`/`HF_HUB_CACHE`.
    """
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture(autouse=True)
def _forbid_handing_paths_to_the_desktop_shell(monkeypatch):
    """No test may open a real file-manager window or launch a process.

    Several dialogs reveal a file or directory in the system file manager. A
    test that reaches one of those paths without stubbing it opened a real
    Explorer window on the developer's desktop and left it there — usually
    pointing at an empty pytest ``tmp_path``, which then looks like a product
    bug ("my recordings folder is empty").

    Failing loudly is deliberate: a test that legitimately exercises such a
    path must stub it and assert on the call, which every current one does.
    A silently inert stub would let the next such test go unnoticed.
    """

    def _blocked_start_detached(*args, **kwargs):
        raise AssertionError(
            "QProcess.startDetached was called in a test. Patch it (and assert "
            "on the call) instead of launching a real process. Args: "
            f"{args!r}"
        )

    def _blocked_open_url(url, *args, **kwargs):
        raise AssertionError(
            "QDesktopServices.openUrl was called in a test. Patch it (and "
            "assert on the call) instead of handing the path to the shell. "
            f"URL: {url!r}"
        )

    monkeypatch.setattr(
        QtCore.QProcess,
        "startDetached",
        staticmethod(_blocked_start_detached),
        raising=False,
    )
    monkeypatch.setattr(
        QtGui.QDesktopServices,
        "openUrl",
        staticmethod(_blocked_open_url),
        raising=False,
    )

    def _blocked_shell_call(*args, **kwargs):
        raise AssertionError(
            "A shell call that opens Explorer was made in a test. Patch it "
            f"(and assert on the call) instead. Args: {args!r}"
        )

    # Selecting several files goes through the shell, not QProcess.
    monkeypatch.setattr(
        "stt_app.history_audio.select_items_in_folder", _blocked_shell_call
    )
    monkeypatch.setattr(os, "startfile", _blocked_shell_call, raising=False)


@pytest.fixture(autouse=True)
def _forbid_blocking_modal_dialogs(monkeypatch):
    """No test may open a modal dialog that waits for a human click.

    ``QMessageBox.information`` and the ``QFileDialog`` getters run their own
    event loop until someone clicks. A test that reaches one unstubbed does not
    fail — it hangs the whole run forever, with no output naming the cause.
    Turning that into an immediate, named failure is the difference between a
    five-second fix and bisecting a twenty-minute suite.

    Every test that legitimately drives one of these already patches it, so
    this only catches the ones that would otherwise hang.
    """

    def _blocker(kind: str):
        def _blocked(*args, **kwargs):
            raise AssertionError(
                f"{kind} was called in a test and would block until a human "
                "clicks it. Patch it (and assert on the call) instead."
            )

        return _blocked

    for name in ("information", "warning", "critical", "question", "about"):
        monkeypatch.setattr(
            QtWidgets.QMessageBox,
            name,
            staticmethod(_blocker(f"QMessageBox.{name}")),
            raising=False,
        )
    for name in (
        "getExistingDirectory",
        "getOpenFileName",
        "getOpenFileNames",
        "getSaveFileName",
    ):
        monkeypatch.setattr(
            QtWidgets.QFileDialog,
            name,
            staticmethod(_blocker(f"QFileDialog.{name}")),
            raising=False,
        )


class FakeSettingsStore:
    def __init__(self, settings):
        self._settings = settings
        self.saved = None

    def load(self):
        return self._settings

    def save(self, settings):
        self.saved = settings


class FakeHotkeyManager:
    def __init__(self):
        self.calls = []

    def register(self, hotkey):
        self.calls.append(hotkey)
        if hotkey not in {FALLBACK_HOTKEY, DEFAULT_CANCEL_HOTKEY}:
            raise ValueError("blocked")

    def unregister(self):
        pass


class FakeHotkeyManagerAllFail(FakeHotkeyManager):
    def register(self, hotkey):
        self.calls.append(hotkey)
        raise ValueError("blocked")


class FakeCancelHotkeyManager(FakeHotkeyManager):
    pass


class FakeOverlay:
    retry_retired = False

    def retire_retry_offer(self):
        self.retry_retired = True

    def __init__(self):
        self.states = []
        self.state_kwargs = []
        self.opacity_values = []
        self.compact_calls = 0
        self.always_on_top_values = []
        self.language_options = []
        # ``(entries, selected, default_name)`` per `set_microphone_options`.
        self.microphone_options = []
        self.reveal_calls = 0
        self.reveal_durations = []
        self.queue_updates = []
        # The kind of each row, parallel to `queue_updates` (the real overlay
        # takes `(token, label)` or `(token, label, kind)`).
        self.queue_kinds = []
        # Mirrors `OverlayUI.detail_is_being_read`; a test sets it.
        self.detail_is_being_read = False
        # `(text, tooltip)` per `set_not_inserted_badge`; "" hides the badge.
        self.badges = []
        self.paint_calls = 0

    def set_state(self, state, detail="", **kwargs):
        # The real overlay paints the red Error for an Insert offer unless told
        # it is a warning: the offer's transcript exists, so it is not an
        # error unless something else failed meanwhile (owner's decision
        # 2026-10-17; severity wins, lead's decision the same day). Every
        # writer goes through `DictationController._paint_not_inserted`,
        # which always passes `warning` -- a word, or None for that red
        # Error. A writer that leaves it out fails here, in every test that
        # reaches it.
        offers_insert = kwargs.get("error_action") == OVERLAY_ERROR_ACTION_INSERT
        assert not offers_insert or "warning" in kwargs, (
            "an Insert offer painted without deciding its warning: "
            f"{state!r} {detail!r}"
        )
        self.states.append((state, detail))
        self.state_kwargs.append(dict(kwargs))

    def paint_now(self):
        self.paint_calls += 1

    @property
    def state(self) -> str:
        """What the real overlay reports: the state name last written."""
        return self.states[-1][0] if self.states else "Idle"

    @property
    def detail(self) -> str:
        """The detail text last written, like the real overlay.

        Before any write the real overlay already shows the constructor's
        `OVERLAY_INITIAL_DETAIL`; answering "" here diverged from it.
        """
        return self.states[-1][1] if self.states else OVERLAY_INITIAL_DETAIL

    @property
    def copy_text(self) -> str | None:
        """What the overlay's Copy yields beyond the detail, like the real one."""
        return self.state_kwargs[-1].get("copy_text") if self.state_kwargs else None

    def set_transcription_queue(self, items):
        rows = [tuple(item) for item in items]
        self.queue_updates.append([(int(row[0]), str(row[1])) for row in rows])
        self.queue_kinds.append(
            [str(row[2]) if len(row) > 2 else "transcription" for row in rows]
        )

    def set_not_inserted_badge(self, text, tooltip=""):
        self.badges.append((str(text), str(tooltip)))

    @property
    def badge(self) -> str:
        """The badge text the real overlay would show now."""
        return self.badges[-1][0] if self.badges else ""

    def set_opacity_percent(self, value: int):
        self.opacity_values.append(int(value))

    def set_always_on_top(self, value: bool):
        self.always_on_top_values.append(bool(value))

    def set_language_options(self, modes, selected_mode):
        self.language_options.append((tuple(modes), str(selected_mode)))

    def set_microphone_options(self, entries, selected, default_name=""):
        self.microphone_options.append(
            (tuple(entries), str(selected), str(default_name))
        )

    def reveal_temporarily(self, duration_ms=1800):
        self.reveal_calls += 1
        self.reveal_durations.append(int(duration_ms))

    def ensure_compact_size(self):
        self.compact_calls += 1
        return


class FakeTextInserter:
    def __init__(self, should_fail=False):
        self.should_fail = should_fail
        self.calls = []
        self.restore_flags = []
        self.expected_foregrounds = []

    def insert_text(self, text, target_hwnd=None):
        self.calls.append((text, target_hwnd))
        if self.should_fail:
            raise TextInsertionError("failed insert")
        return True

    def insert_text_with_options(
        self,
        text,
        target_hwnd=None,
        paste_mode="auto",
        restore_clipboard=True,
        *,
        expected_foreground_hwnd=None,
        focus_guard=None,
    ):
        self.calls.append((text, target_hwnd, paste_mode))
        self.restore_flags.append(restore_clipboard)
        self.expected_foregrounds.append(expected_foreground_hwnd)
        if self.should_fail:
            raise TextInsertionError("failed insert")
        return True


class FakeWindowFocusHelper:
    def __init__(self):
        self.captured = 987
        self.captured_focus = 654
        self.captured_caret = 321
        self.current = 987
        self.current_focus = 654
        self.current_caret = 321
        self.restore_calls = []
        self._captured_children = {
            self.captured: (self.captured_focus, self.captured_caret)
        }

    def capture_target_window(self):
        return self.captured

    def capture_target_signature(self):
        focus = self.captured_focus or self.captured
        caret = self.captured_caret or focus
        if self.captured is not None:
            self._captured_children[self.captured] = (focus, caret)
        return (self.captured, focus, caret)

    def get_foreground_window(self):
        return self.current

    def get_focus_signature(self):
        focus = self.current_focus or self.current
        caret = self.current_caret or focus
        return (self.current, focus, caret)

    def restore_target_window(self, hwnd):
        self.restore_calls.append(hwnd)
        # Raising the current window leaves the user's actual field focused.
        if self.current == hwnd:
            return True
        self.current = hwnd
        if hwnd == self.captured:
            self.current_focus = self.captured_focus
            self.current_caret = self.captured_caret
        else:
            self.current_focus, self.current_caret = self._captured_children.get(
                hwnd, (hwnd, hwnd)
            )
        return True


class ImmediateExecutor:
    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)
        return

    def shutdown(self, wait=False, cancel_futures=False):
        pass


class FailSubmitExecutor:
    def submit(self, fn, *args, **kwargs):
        raise AssertionError("submit() should not be called on this executor")

    def shutdown(self, wait=False, cancel_futures=False):
        pass


class FakeStreamingTranscriber:
    def __init__(self, *, stop_raises=None, push_raises=None):
        self.started = False
        self.stopped = False
        self.aborted = False
        self.chunks = []
        self.push_timeouts = []
        self.on_partial = None
        self.on_error = None
        self._stop_raises = stop_raises
        self._push_raises = push_raises

    def transcribe_batch(self, audio_source):
        return "batch"

    def start_stream(self, on_partial=None, on_error=None):
        self.started = True
        self.on_partial = on_partial
        self.on_error = on_error

    def push_audio_chunk(self, chunk: bytes, *, block_timeout_s: float | None = None):
        # `block_timeout_s` mirrors `ITranscriber.push_audio_chunk`: the
        # preconnect flush passes a wait budget, and a fake without the
        # keyword turns that into a TypeError the controller reports as a
        # failed flush.
        self.push_timeouts.append(block_timeout_s)
        if self._push_raises:
            raise self._push_raises
        self.chunks.append(chunk)
        if self.on_partial is not None:
            self.on_partial("stream")

    def stop_stream(self):
        self.stopped = True
        if self._stop_raises:
            raise self._stop_raises
        return "stream final"

    def abort_stream(self):
        self.aborted = True


class FakeCapture:
    instances: list[FakeCapture] = []

    def __init__(self, *args, **kwargs):
        self.chunk_callback = kwargs.get("chunk_callback")
        self.first_audio_callback = kwargs.get("first_audio_callback")
        # A warm stream that was delivering at the attach, so the overlay
        # invites speech at once. A capture still waiting for its first block
        # sets this False and calls `deliver_first_block`.
        self.is_delivering_audio = True
        self.started = False
        self.stopped = False
        self._wav_bytes = b"RIFF"
        self.last_saved_path = None
        self.last_saved_bytes = None
        # The keyword arguments of every `stop` call.
        self.stop_calls: list[dict] = []
        FakeCapture.instances.append(self)

    def start(self):
        self.started = True

    def backlog_wait_expected(self):
        return False

    # What `AudioCapture.health` and `stream_is_active` answer: a healthy,
    # delivering microphone with signal unless a test says otherwise.
    silent_s: float | None = 0.0
    no_signal_s = 0.0
    signal_seen = False
    stream_active: bool | None = None

    def health(self):
        from stt_app.audio_capture import CaptureHealth

        return CaptureHealth(
            silent_s=self.silent_s,
            no_signal_s=self.no_signal_s,
            signal_seen=self.signal_seen,
        )

    def stream_is_active(self):
        return self.stream_active

    def deliver_first_block(self):
        """The microphone's first block, as `AudioCapture` announces it."""
        self.is_delivering_audio = True
        if self.first_audio_callback is not None:
            self.first_audio_callback()

    def stop(self, *, drain=True):
        self.stopped = True
        self.stop_calls.append({"drain": drain})
        return self._wav_bytes

    def seal_for_shutdown(self):
        pass

    def take_buffered_wav(self):
        wav_bytes, self._wav_bytes = self._wav_bytes, b""
        return wav_bytes

    def save_wav(self, path, wav_bytes):
        self.last_saved_path = path
        self.last_saved_bytes = wav_bytes


class FakeCaptureFails(FakeCapture):
    def start(self):
        from stt_app.audio_capture import AudioCaptureError

        raise AudioCaptureError("no mic")


class FakeLastRecordingStore:
    """The store's surface the controller uses, recording every mark with the
    id it was keyed by. A save hands back a state carrying a fresh id and
    `load()` answers the slot, as the real store does: the recording roads
    register their job under the id the persist handed back, and a save that
    answered nothing made every such job mark nothing."""

    def __init__(self, path: str = "/tmp/last_recording.wav"):
        self.path = Path(path)
        self.state_path = self.path.with_suffix(".json")
        self.recording_id = ""
        self.saved: list[tuple[bytes, bool]] = []
        # The language selection each saved recording was made under.
        self.saved_languages: list[str] = []
        self.transcribing: list[tuple[str, str, str]] = []
        self.transcribing_ids: list[str | None] = []
        self.failed: list[str] = []
        self.failed_ids: list[str | None] = []
        self.canceled: list[str] = []
        self.canceled_ids: list[str | None] = []
        self.skipped_ids: list[str] = []
        self.completed = 0
        self.completed_ids: list[str | None] = []
        self._available = False

    def _assign_recording_id(self) -> None:
        self.recording_id = f"rec-{len(self.saved)}"

    def save_recording(
        self, wav_bytes: bytes, *, keep_after_success: bool, language_mode: str = ""
    ):
        self.saved.append((bytes(wav_bytes), bool(keep_after_success)))
        self.saved_languages.append(language_mode)
        self._available = bool(wav_bytes)
        self._assign_recording_id()
        return SimpleNamespace(recording_id=self.recording_id)

    def load(self):
        if not self.recording_id:
            return None
        return SimpleNamespace(recording_id=self.recording_id)

    def mark_transcribing(
        self, *, engine: str, model: str, mode: str, expected_recording_id=None
    ) -> None:
        self.transcribing.append((engine, model, mode))
        self.transcribing_ids.append(expected_recording_id)

    def mark_failed(self, error: str, *, expected_recording_id=None) -> bool:
        """True like the real store's mark that took: this fake keeps no
        per-recording state, so it never refuses a foreign id."""
        self.failed.append(str(error))
        self.failed_ids.append(expected_recording_id)
        self._available = True
        return True

    def mark_canceled(self, detail: str = "", *, expected_recording_id=None) -> None:
        self.canceled.append(str(detail))
        self.canceled_ids.append(expected_recording_id)
        self._available = True

    def mark_completed(self, *, expected_recording_id=None) -> None:
        self.completed += 1
        self.completed_ids.append(expected_recording_id)
        self._available = False

    def mark_skipped(self, *, expected_recording_id: str):
        self.skipped_ids.append(expected_recording_id)
        return SimpleNamespace(created_at=datetime.now(UTC).isoformat())

    def selectable_path(self, archived_recordings_dir=None):
        if not self._available:
            return None
        return self.path

    def is_managed_audio_path(self, path: str | Path) -> bool:
        return Path(path) == self.path

    def has_recoverable_recording(self) -> bool:
        return self._available


def make_controller(**kwargs):
    """Create a DictationController with sensible defaults for testing."""
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    defaults = {
        "settings_store": FakeSettingsStore(
            AppSettings(hotkey=FALLBACK_HOTKEY, keep_transcript_in_clipboard=False)
        ),
        "hotkey_manager": FakeHotkeyManager(),
        "cancel_hotkey_manager": FakeCancelHotkeyManager(),
        "overlay": FakeOverlay(),
        "text_inserter": FakeTextInserter(),
        "logger": logging.getLogger("test.controller"),
        "window_focus_helper": FakeWindowFocusHelper(),
    }
    defaults.update(kwargs)
    return DictationController(**defaults), app


@pytest.fixture(scope="session", autouse=True)
def _qt_application():
    """One `QApplication` for the whole run, made before the first test.

    Qt ends the process on a widget built without an application ("QWidget:
    Must construct a QApplication before a QWidget", an `abort()` that pytest
    cannot catch or report). A test that builds a widget and leaves creating
    the application to an earlier test passes in the suite and, run alone,
    ends with exit code 0xC0000409 and no output at all: measured 2026-12-08
    for one test in `test_benchmark_results_ux.py` and three in
    `test_benchmark_transcript_compare.py`. Tests keep their own
    `QApplication.instance() or QApplication([])`; both now find this one.
    """
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def _dispose_table_windows_on_the_gui_thread(_qt_application):
    """Do not leave a test window for cyclic GC on a later comparison thread.

    A worker finalizing an old QObject held the lock that the GUI needed
    to delete its parent while that worker waited for the Python GIL.
    Only dispose windows created by this test, after its fixtures finish.
    """
    from stt_app.table_columns import TableColumns

    before = set(_qt_application.topLevelWidgets())
    yield
    for window in set(_qt_application.topLevelWidgets()) - before:
        if (
            shiboken6.isValid(window)
            and window.parentWidget() is None
            and window.findChild(TableColumns) is not None
        ):
            window.deleteLater()
            QtCore.QCoreApplication.sendPostedEvents(
                window, QtCore.QEvent.DeferredDelete
            )


@pytest.fixture(scope="session")
def _download_lock_root(tmp_path_factory):
    """One lock root for the whole run; tests get a child of it.

    The root is session-scoped because `mktemp(numbered=True)` scans the
    parent directory to choose an index, which is O(n^2) across ~1000
    tests. Each test still gets its own child path so a lock one test
    leaves held cannot block the next -- acquiring waits with no timeout by
    design, so that would hang the run rather than fail it. The child
    directory is never created here; `CrossProcessLock` makes it only if a
    test actually takes a lock, so the tmp root stays clean.
    """
    return tmp_path_factory.mktemp("download-locks")


@pytest.fixture(autouse=True)
def _keep_download_locks_out_of_the_real_appdata(
    _download_lock_root, request, monkeypatch
):
    r"""Give every test its own directory for cross-process download locks.

    The coordinator takes a real OS lock before downloading, and its default
    location is the user's `%APPDATA%\stt_app\locks`. Left alone, the suite
    writes lock files into the real profile, and -- worse -- a test that leaves
    one held can block an unrelated later test forever, because acquiring the
    lock waits with no timeout by design.
    """
    from stt_app import model_download_coordinator

    lock_dir = (
        _download_lock_root
        / hashlib.sha1(request.node.nodeid.encode("utf-8")).hexdigest()[:16]
    )
    monkeypatch.setattr(
        model_download_coordinator,
        "_download_lock_dir",
        lambda: lock_dir,
    )


@pytest.fixture(autouse=True)
def _a_fresh_download_coordinator_per_test(monkeypatch):
    """Give every test its own download slot.

    The coordinator is one object for the life of the process, and a test
    that patches out the step which gives an explicit interest back
    (`_download_local_model_in_subprocess`) left `('large-v3', '')`
    registered for every later test -- whose cleanup would then keep partial
    files it should remove. Every production caller asks
    `model_download_coordinator()` at the moment it needs the slot, so
    replacing the object reaches them all.
    """
    from stt_app import model_download_coordinator

    monkeypatch.setattr(
        model_download_coordinator,
        "_COORDINATOR",
        model_download_coordinator.ModelDownloadCoordinator(),
    )


def _isolate_the_hugging_face_environment() -> None:
    """Point Hugging Face at a throwaway cache, before anything reads it.

    This has to run in `pytest_configure`, not in a fixture. `huggingface_hub`
    computes `constants.HF_HUB_CACHE` and `constants.HF_HUB_OFFLINE` **at
    import**, and `test_modelscope_mirror.py` imports it at module scope --
    which pytest does during collection, before any fixture has run. Setting
    these from a function-scoped fixture therefore changed nothing at all:
    measured after collection, `constants.HF_HUB_CACHE` was still the
    developer's real `~/.cache/huggingface/hub` and `HF_HUB_OFFLINE` was False.

    That mattered because `download_model_snapshot` passes no `cache_dir` when
    `model_dir` is empty, so those frozen constants decide where a download
    lands. Any path that escapes the `_coordinated_download_if_missing` stub
    was writing into the real cache over the network.

    One directory for the whole session, not one per test: `tmp_path_factory`
    scans its base directory on every `mktemp`, so a per-test directory cost
    the suite ~1750 extra directories and several seconds of pure scanning for
    isolation that nothing needs to be per-test.
    """
    cache_root = Path(tempfile.mkdtemp(prefix="stt-hf-cache-"))
    os.environ["HF_HOME"] = str(cache_root)
    os.environ["HF_HUB_CACHE"] = str(cache_root / "hub")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["STT_APP_DISABLE_MODELSCOPE"] = "1"
    # `download_model_snapshot` settles hub's symlink probe for real, and on a
    # Windows account without the symlink privilege hub answers with a
    # UserWarning per test that reaches it. That is a fact about the account
    # running the suite, not about the code, and it is read at import like
    # the constants above. The download child sets the same variable.
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    atexit.register(shutil.rmtree, cache_root, True)


def pytest_configure(config):
    _isolate_the_hugging_face_environment()
    config.addinivalue_line(
        "markers",
        "pixel_exact: asserts exact widget geometry; skipped on the offscreen "
        "Qt platform, where metrics are 1-4 px off and failures are artifacts",
    )
    config.addinivalue_line(
        "markers",
        "platform_dependent: asserts behaviour of the real Qt platform plugin "
        "(defaults, native styling); skipped on the offscreen platform",
    )


@pytest.fixture(autouse=True)
def _skip_pixel_exact_tests_on_the_offscreen_platform(request):
    """Turn the known offscreen metric drift into a skip, not a false failure.

    AGENTS.md already says an offscreen run's layout failures are artifacts, but
    saying so did not stop it: both CI workflows once set
    `QT_QPA_PLATFORM=offscreen`, and v0.8.0 was tagged and never published.
    Neither workflow sets it any more (`quality.yml` since 2026-08-23,
    `windows-release.yml` since 2026-09-18, when seven unmarked layout tests
    failed its dry run for v0.9.0), so no CI gate depends on this fixture.
    What it still serves is a run on a machine without a desktop -- a cloud
    container, a headless agent -- where the metric-dependent assertions skip
    instead of reporting failures that say nothing about the code. A new test
    that compares widget geometry needs one of the two markers; the quick check
    is `QT_QPA_PLATFORM=offscreen pytest` on that one file.
    """
    markers = ("pixel_exact", "platform_dependent")
    if all(request.node.get_closest_marker(name) is None for name in markers):
        return
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        pytest.skip(
            "This assertion is meaningless on the offscreen Qt platform "
            "(metrics shift 1-4 px and widget defaults differ); run it on a "
            "real platform plugin."
        )


# Captured at import, before any test can stub it.
from stt_app.transcriber.local_faster_whisper import (  # noqa: E402
    LocalFasterWhisperTranscriber as _LocalFasterWhisperTranscriber,
)

_REAL_COORDINATED_DOWNLOAD = (
    _LocalFasterWhisperTranscriber._coordinated_download_if_missing
)


@pytest.fixture(autouse=True)
def _isolate_the_hugging_face_cache(monkeypatch):
    """Point the default model cache at an empty directory for every test.

    `find_cached_models` and the ONNX inventory search the default Hugging
    Face cache as well as a configured Model Dir, so on a developer machine
    they see whatever models are really downloaded there. A test that writes
    one model into `tmp_path` and asserts the inventory equals `[that model]`
    then passes or fails depending on the machine -- and the same tests are
    what a release build runs on a clean CI image, where the cache is empty.

    `default_hf_cache_dir` answers with `huggingface_hub`'s own
    `constants.HF_HUB_CACHE`, which the library computes when it is first
    imported -- after `pytest_configure` has set these variables, which is
    what makes setting them enough. Nothing imported in this file pulls
    `huggingface_hub` in (measured: not in `sys.modules` when the first test
    runs), and collection happens after `pytest_configure` too.

    The rest of this fixture is what keeps an empty cache from being worse
    than a shared one. An empty cache is not inert: `_ensure_model`
    pre-fetches through the download slot whenever the destination holds no
    valid snapshot, so pointing the cache at an empty directory turned an
    offline unit test into a real `snapshot_download` against huggingface.co
    -- measured at 42 s for one test, and it would have written 486 MB if the
    request had succeeded. That is also what a clean CI runner was doing
    before this fixture existed, silently, on every run.

    So the pre-fetch itself is disabled by default. Deliberately that method
    and not the `_has_valid_model_snapshot` predicate underneath it: the
    predicate is also what `find_cached_models` detects with, so stubbing it
    made every Whisper model look installed. `test_download_coordination_
    wiring.py` restores the real method, which is the file that exists to
    assert the pre-fetch happens.

    The environment half of the isolation lives in
    `_isolate_the_hugging_face_environment`, which runs in `pytest_configure`
    because `huggingface_hub` freezes those constants at import -- see its
    docstring. This fixture is the half that has to be per-test.
    """
    from stt_app.transcriber import local_faster_whisper

    monkeypatch.setattr(
        local_faster_whisper.LocalFasterWhisperTranscriber,
        "_coordinated_download_if_missing",
        lambda self: None,
    )


@pytest.fixture
def real_model_prefetch(monkeypatch):
    """Undo the suite-wide pre-fetch stub, for files that test the pre-fetch.

    `_isolate_the_hugging_face_cache` disables
    `_coordinated_download_if_missing` because an empty cache otherwise turns
    every faster-whisper unit test into a real `snapshot_download`. The two
    files that exist to assert that call happens -- the coordination wiring
    and the download-cancel suite -- request this and get the real method back.

    Autouse fixtures are set up before explicitly requested ones at the same
    scope, so the stub is always in place by the time this restores it.
    """
    from stt_app.transcriber import local_faster_whisper

    monkeypatch.setattr(
        local_faster_whisper.LocalFasterWhisperTranscriber,
        "_coordinated_download_if_missing",
        _REAL_COORDINATED_DOWNLOAD,
    )


_REAL_SILERO = {}


@pytest.fixture(autouse=True)
def _silero_speech_check_unavailable(monkeypatch):
    """Every test runs with the Silero speech check answering "unmeasurable".

    The rest of the suite drives the energy gates with sine tones and seeded
    noise, which a speech model rightly scores as non-speech: with the real
    graph loaded, the post-pause and silence-gate tests would all be refused
    by a check they are not about. "Unmeasurable" is the answer both gates
    must read as "leave the energy decision standing", so this stub is also
    what the app does when the graph cannot be loaded. `real_silero` gives a
    test the real graph back.

    The original is saved on every run rather than once at import:
    monkeypatch restores it after each test, so what is here before the patch
    is always the real function, and importing the module lazily keeps this
    file importable on its own.
    """
    from stt_app import silero_vad

    _REAL_SILERO["get_session"] = silero_vad._get_session
    monkeypatch.setattr(silero_vad, "_get_session", lambda: None)


@pytest.fixture
def real_silero(monkeypatch):
    """The real Silero graph, loaded fresh for this test and forgotten after.

    The detector caches its session and remembers a failed load for
    SILERO_LOAD_RETRY_S; a test that simulates a failure would otherwise
    leave the detector off for the tests after it, so the cache is reset on
    both sides.
    """
    from stt_app import silero_vad

    monkeypatch.setattr(silero_vad, "_get_session", _REAL_SILERO["get_session"])
    silero_vad.reset_silero_for_tests()
    yield
    silero_vad.reset_silero_for_tests()


class FakeRawInputUser32:
    """Records mouse raw-input registrations instead of making them."""

    def __init__(self) -> None:
        # (dwFlags, hwndTarget) per RegisterRawInputDevices call.
        self.registrations: list[tuple[int, int | None]] = []

    def RegisterRawInputDevices(self, devices, _count, _size):
        device = devices._obj  # the structure behind `ctypes.byref`
        self.registrations.append((int(device.dwFlags), device.hwndTarget))
        return 1

    def GetRawInputData(self, *_args):
        return 0xFFFFFFFF


@pytest.fixture(autouse=True)
def raw_mouse_input_calls(monkeypatch):
    """No test registers real raw mouse input; a test may read the recorder.

    A floating overlay that is shown watches mouse presses through a
    process-wide `RIDEV_INPUTSINK` registration (`stt_app.raw_mouse_input`).
    Made for real, every movement of the developer's mouse during the run
    would reach whichever overlay a test left behind and could move it. A
    test about the module itself replaces `_user32` again with its own fake.
    """
    from stt_app import raw_mouse_input

    fake = FakeRawInputUser32()
    monkeypatch.setattr(raw_mouse_input, "_user32", lambda: fake)
    return fake


def retire_leftover_overlays() -> None:
    """Hide every overlay still on screen and stop its reveal timer.

    A test rarely destroys its `OverlayUI`, so the widget lives on until the
    garbage collector takes it. Hidden and idle it does nothing; shown, or with
    `reveal_temporarily`'s timer still running, it acts in a later test: the
    timer ends the reveal through `_apply_window_flags`, which calls
    `SetWindowPos` on whatever `_overlay_user32` that test installed and
    registers the leftover's own window for mouse raw input.
    """
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    from stt_app.overlay_ui import OverlayUI

    for widget in app.topLevelWidgets():
        if isinstance(widget, OverlayUI):
            widget._temporary_foreground_timer.stop()
            if widget.isVisible():
                widget.hide()


@pytest.fixture(autouse=True)
def _no_overlay_outlives_its_test(raw_mouse_input_calls):
    """An overlay a test left shown does not act in the tests after it.

    The release dry run of 2026-11-26 failed on exactly that: an overlay of an
    earlier test, floating, shown and revealed, had 0.8 s left on its reveal
    timer when `test_a_click_into_the_active_window_puts_the_floating_overlay
    _behind_it` started (39 overlays were still alive, three of them shown).
    Locally the test is over after 30 ms; on the slower runner the timer fired
    inside it and the recorder held two registrations instead of one.

    Takes `raw_mouse_input_calls` so that it is torn down first: the hide
    removes the mouse watch, and that call has to reach the fake.
    """
    yield
    retire_leftover_overlays()


@pytest.fixture(autouse=True)
def copied_texts(monkeypatch):
    """No test writes the real clipboard through a Copy action.

    Every Copy button, the tray's copy actions and the copy-on-error fallback
    go through `stt_app.clipboard_copy.copy_text`, whose writer is installed
    once at startup. Here it is a list a test may read; a test with its own
    fake clipboard patches `clipboard_copy._writer` again.
    """
    from stt_app import clipboard_copy

    texts: list[str] = []
    monkeypatch.setattr(clipboard_copy, "_writer", texts.append)
    return texts


class RealTranscriberRefused(BaseException):
    """Deliberately not an `Exception`, and that is the whole point.

    Every controller error path catches `Exception`, so an `AssertionError`
    raised here is caught by the very arm under test: the test then passes
    without executing one line of what it names. Two tests for the streaming
    capture-failure arms did exactly that, and three mutations of those arms
    survived a full run because of it.
    """


@pytest.fixture(autouse=True)
def _forbid_building_a_real_transcriber(monkeypatch):
    """No test may construct a real provider or local runtime by accident.

    `_acquire_transcriber_runtime` has two arms. The shared one goes through
    `_get_or_create_transcriber`, which 27 patch sites in this suite replace.
    The isolated one -- taken whenever `_transcriber_runtime_lock` is already
    held -- calls the module-level `create_transcriber` instead, so those
    patches do not apply to it. That fallback is silent by design, and the
    consequence in a test is not a clean failure: it builds a real OpenAI
    client, or a real Parakeet transcriber that tries to download its model.
    (Observed once in a contended full-suite run, then not reproducible; the
    mechanism is real whether or not that particular run was.)

    So the module-level name is blocked unless a test replaces it, which 64
    of them already do. `monkeypatch` applies the test's own patch after this
    fixture's, so opting in needs no change.

    It raises rather than returning a stub: a stub would let the test pass
    while exercising something other than what it names. For the same reason
    it raises a `BaseException`, not an `AssertionError` -- see
    `RealTranscriberRefused`.
    """
    from stt_app import controller as controller_module

    def _refuse(*_args, **_kwargs):
        raise RealTranscriberRefused(
            "A test reached the real `create_transcriber`. This is the "
            "isolated arm of `_acquire_transcriber_runtime`, which does not "
            "go through `_get_or_create_transcriber` -- patch "
            "`stt_app.controller.create_transcriber` instead, or find out why "
            "the shared runtime lock was already held."
        )

    monkeypatch.setattr(controller_module, "create_transcriber", _refuse)


@pytest.fixture(autouse=True)
def _reset_the_transcription_shutdown_flag():
    """`DictationController.shutdown()` sets a process-wide flag that every
    remote wait reads (`transcriber.base.request_transcription_shutdown`), and
    nearly every controller test ends in `shutdown()`. The flag is once-per-
    process by design -- a quit is -- so nothing in `src/` clears it, and it
    leaked into every later test's provider loop, which then gave up at once:
    26 failures in the full suite that no single-file run could show, because
    a single file never runs a controller test before a provider test."""
    from stt_app.transcriber.base import reset_transcription_shutdown_for_tests

    reset_transcription_shutdown_for_tests()
    yield
    reset_transcription_shutdown_for_tests()


@pytest.fixture(autouse=True)
def _empty_local_model_scan_session_cache():
    """The settings dialog keeps every finished inventory scan in two
    module-level containers for the life of the process, so a dialog built
    later paints its model lists from them at once. In the suite that is
    another test's scan: one that patched the scan to answer `["small"]` left
    it for the Model Dir every test uses, and a later dialog's deferred
    inventory render replaced the model list a test had just set up with that
    one model. Ten `test_benchmark_run_progress.py` tests failed whenever
    `test_settings_dialog_thread_start.py` ran first -- not in the full suite,
    whose alphabetical order runs them the other way round."""
    from stt_app.settings_dialog_helpers import (
        _LOCAL_MODEL_SCAN_SESSION_CACHE,
        _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS,
    )

    _LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.clear()
    yield
    _LOCAL_MODEL_SCAN_SESSION_CACHE.clear()
    _LOCAL_MODEL_SCAN_SESSION_VERIFIED_DIRS.clear()


@pytest.fixture(autouse=True)
def _no_benchmark_worker_outlives_its_test():
    """The dialog's benchmark worker (`stt_app_local_benchmark`) collects the
    environment first -- 2-4 s of PowerShell -- and only then calls the
    facade's `run_benchmark_cases`: whichever fake the test running by then
    has installed, or the real process launcher when none is. A test that
    left one running therefore drove a later file's fake: measured once in
    a run of 415 tests, a Canary-refusal test's worker fed
    `test_starting_a_run_arms_the_case_list_and_the_progress_bar` three
    extra entries, and in every other run it launched a real benchmark
    worker child through the facade. The wait lets the leaked worker end
    before the next test starts; the test that leaked it fails either way."""
    yield
    leaked = [
        thread
        for thread in threading.enumerate()
        if thread.name == "stt_app_local_benchmark" and thread.is_alive()
    ]
    for thread in leaked:
        thread.join(timeout=8.0)
    assert not leaked, (
        "the test left the benchmark worker thread running; patch "
        "`stt_app.settings_dialog.threading.Thread` with an immediate thread "
        "or wait for `_active_benchmark_thread` before returning"
    )


@pytest.fixture(autouse=True)
def _no_keyboard_modifier_outlives_its_test():
    """`QTest.keyClick(widget, key, ControlModifier)` on a widget that has no
    native window leaves `QGuiApplication.keyboardModifiers()` at Ctrl for the
    rest of the process (measured on PySide6 6.11.1: NoModifier before, Ctrl
    after one click, still Ctrl after the widget is deleted, NoModifier again
    only after a later modifier-free key event). Item views read that state
    for a programmatic `selectRow`, so under a leaked Ctrl it *toggles*: the
    History dialog selects its first row on open, `selectRow(0)` then
    deselected it, and two tests of `test_history_dialog.py` failed whenever
    `test_settings_dialog_general_ux.py` ran before them. The full suite runs
    the files alphabetically and therefore never showed it.

    Cleared rather than asserted: on a real desktop the person at the keyboard
    can put a genuine Ctrl into Qt's state while a test window has the focus,
    and a test must not fail for that.
    """
    yield
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    if QtGui.QGuiApplication.keyboardModifiers() == QtCore.Qt.NoModifier:
        return
    from PySide6 import QtTest

    # Any modifier-free key event resets the state; a throwaway widget keeps
    # it away from whatever the test left on screen.
    sink = QtWidgets.QWidget()
    QtTest.QTest.keyRelease(sink, QtCore.Qt.Key_Control, QtCore.Qt.NoModifier)
    sink.deleteLater()


@pytest.fixture
def files_no_read_gets_past():
    """Make named files raise `PermissionError` when they are opened.

    The fault an antivirus scan, a backup tool or a sync client produces: the
    file is there, `stat` answers, and `CreateFile` fails while the other
    program holds the handle. Patched on `Path.open` rather than on
    `Path.read_text`, because the latter opens through the former (`pathlib`
    3.12: `with self.open(mode='r', ...) as f`), so one fault covers both
    `persistence.load_json_with_backup` and the readability probe
    `SettingsStore.save` runs before it writes.

    Used by the store, controller and dialog tests, which all need the same
    fault at different layers::

        with files_no_read_gets_past(path, backup_path(path)):
            ...
    """

    @contextmanager
    def fault(*paths: Path):
        targets = set(paths)
        real_open = Path.open

        def refuse_to_open(self, *args, **kwargs):
            if self in targets:
                raise PermissionError(
                    13, "Permission denied (simulated antivirus/sync lock)", str(self)
                )
            return real_open(self, *args, **kwargs)

        Path.open = refuse_to_open  # type: ignore[method-assign]
        try:
            yield
        finally:
            Path.open = real_open  # type: ignore[method-assign]

    return fault
