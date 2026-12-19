"""Run pytest on an inactive Windows desktop using the normal Qt backend."""

from __future__ import annotations

import argparse
import io
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from threading import TIMEOUT_MAX, Timer, get_native_id
from typing import BinaryIO
from uuid import uuid4

_DESKTOP_PREFIX = "stt-pytest-"
_REAP_SECONDS = 5

# Targeted development runs only. CI and releases still collect the full suite.
PROFILES = {
    "corrections": [
        "tests/test_settings_dialog_general_ux.py::test_personal_corrections_focus_on_overlong_replacement",
        "tests/test_settings_dialog_general_ux.py::test_personal_corrections_validate_and_save_as_a_settings_edit",
        "tests/test_settings_dialog_general_ux.py::test_corrections_editor_adds_fillers_once_and_keeps_existing_rules",
        "tests/test_settings_dialog_general_ux.py::test_corrections_editor_fits_and_keeps_controls_still",
        "tests/test_personal_corrections.py",
        "tests/test_settings_dialog_mode.py::test_import_only_applies_saved_personal_corrections",
    ],
    "recordings": [
        "tests/test_settings_dialog_general_ux.py::test_recordings_retention_offers_unlimited_at_zero",
        "tests/test_settings_dialog_general_ux.py::test_a_saved_unlimited_recordings_count_reloads_as_unlimited",
        "tests/test_settings_dialog_general_ux.py::test_the_recordings_retention_spin_box_never_changes_width",
        "tests/test_recording_signal.py",
        "tests/test_recording_retention.py",
        "tests/test_last_recording_store.py",
        "tests/test_unfinished_recordings.py",
        "tests/test_unfinished_recordings_notice.py",
        "tests/test_history_audio.py",
        "tests/test_history_dialog_audio_actions.py",
        "tests/test_settings_dialog_mode.py::test_import_audio_picker_starts_in_recordings_dir",
        "tests/test_settings_dialog_mode.py::test_import_folder_lookup_failure_is_visible_and_still_allows_browsing",
    ],
    "tables": [
        "tests/test_table_columns.py",
        "tests/test_history_dialog.py",
        "tests/test_benchmark_ui_state.py",
        "tests/test_benchmark_results_ux.py",
        "tests/test_benchmark_tab_layout.py",
        "tests/test_settings_dialog_mode.py::test_settings_history_search_reloads_and_retranscribes_the_filtered_entry",
        "tests/test_benchmark_details_states.py",
        "tests/test_benchmark_history_selection.py",
        "tests/test_unfinished_recordings_notice.py",
    ],
    "overlay": ["tests/test_overlay_ui.py"],
}


def _selected_tests(profiles: list[str]) -> list[str]:
    return list(dict.fromkeys(case for name in profiles for case in PROFILES[name]))


def _require_desktop(expected: str) -> None:
    import win32con
    import win32gui
    import win32service

    # Establish the USER32 connection before inspecting the thread's desktop.
    win32gui.GetDesktopWindow()
    desktop = win32service.GetThreadDesktop(get_native_id()).Detach()
    actual = win32service.GetUserObjectInformation(desktop, win32con.UOI_NAME)
    if not expected.startswith(_DESKTOP_PREFIX) or actual != expected:
        raise RuntimeError(f"Expected desktop {expected!a}, found {actual!a}")


def _run_pytest(desktop: str, pytest_args: list[str]) -> int:
    # Match python -m pytest. A script launch otherwise puts scripts/ ahead
    # of the project root and may shadow dependencies used by the tests.
    if (
        not sys.flags.safe_path
        and sys.path
        and Path(sys.path[0]).resolve() == Path(__file__).resolve().parent
    ):
        sys.path[0] = os.getcwd()
    _require_desktop(desktop)
    import pytest

    print(f"Running pytest on desktop {desktop}.", flush=True)
    return int(pytest.main(pytest_args))


def _child(desktop: str, log_path: Path, pytest_args: list[str]) -> int:
    # Redirect both the Python streams and the file descriptors used by pytest
    # capture and native libraries. The parent passes no inheritable handles.
    with log_path.open("ab") as log, open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), 0)
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)

    def stream(fd: int, mode: str) -> io.TextIOWrapper:
        return io.TextIOWrapper(
            io.FileIO(fd, mode, closefd=False),
            encoding="utf-8",
            errors="backslashreplace",
            line_buffering=True,
        )

    sys.stdin = sys.__stdin__ = stream(0, "rb")
    sys.stdout = sys.__stdout__ = stream(1, "wb")
    sys.stderr = sys.__stderr__ = stream(2, "wb")
    os.environ["QT_QPA_PLATFORM"] = "windows"
    return _run_pytest(desktop, pytest_args)


def _reap_job(job) -> None:
    import win32job

    def active() -> int:
        return win32job.QueryInformationJobObject(
            job, win32job.JobObjectBasicAccountingInformation
        )["ActiveProcesses"]

    if active():
        win32job.TerminateJobObject(job, 1)
        deadline = time.monotonic() + _REAP_SECONDS
        while active():
            if time.monotonic() >= deadline:
                raise RuntimeError("Timed out waiting for the test job to terminate")
            time.sleep(0.05)


def _relay_output(log: BinaryIO, *, final: bool = False) -> None:
    # Each call continues at the last byte read. Emit faulthandler dumps
    # immediately even if the child later has to be terminated.
    if final:
        shutil.copyfileobj(log, sys.stdout.buffer)
    else:
        # Keep checking the deadline even if a test writes continuously.
        sys.stdout.buffer.write(log.read(128 * 1024))
    sys.stdout.flush()


def _run_isolated(
    command: list[str], desktop_name: str, timeout: float, log: BinaryIO
) -> int:
    import win32api
    import win32con
    import win32event
    import win32gui
    import win32job
    import win32process
    import win32service

    interrupted = False

    def interrupt(_signum, _frame) -> None:
        nonlocal interrupted
        interrupted = True

    with ExitStack() as cleanup:
        # Defer Ctrl+C until we own the new process and can reliably reap it.
        previous_handler = signal.signal(signal.SIGINT, interrupt)
        cleanup.callback(signal.signal, signal.SIGINT, previous_handler)
        win32gui.GetDesktopWindow()
        original = win32service.GetThreadDesktop(get_native_id())
        cleanup.callback(original.Detach)
        access = (
            win32con.DESKTOP_READOBJECTS
            | win32con.DESKTOP_CREATEWINDOW
            | win32con.DESKTOP_CREATEMENU
            | win32con.DESKTOP_WRITEOBJECTS
        )
        desktop = win32service.CreateDesktop(desktop_name, 0, access, None)
        cleanup.callback(desktop.Detach)
        cleanup.callback(desktop.CloseDesktop)
        cleanup.callback(original.SetThreadDesktop)

        # pywin32 requires a string. An empty name creates a new unnamed job.
        job = win32job.CreateJobObject(None, "")
        cleanup.callback(job.Close)
        limits = win32job.QueryInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation
        )
        limits["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        win32job.SetInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation, limits
        )

        startup = win32process.STARTUPINFO()
        startup.lpDesktop = desktop_name
        deadline = time.monotonic() + timeout
        process, thread, _, _ = win32process.CreateProcess(
            command[0],
            subprocess.list2cmdline(command),
            None,
            None,
            False,
            win32con.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW,
            None,
            None,
            startup,
        )
        cleanup.callback(process.Close)
        cleanup.callback(thread.Close)
        try:
            win32job.AssignProcessToJobObject(job, process)
        except BaseException:
            # It is still suspended and could not have started any children.
            win32api.TerminateProcess(process, 1)
            if (
                win32event.WaitForSingleObject(process, _REAP_SECONDS * 1000)
                != win32event.WAIT_OBJECT_0
            ):
                raise RuntimeError(
                    "Could not reap the suspended test process"
                ) from None
            raise

        cleanup.callback(_reap_job, job)
        # A caller that stops reading stdout can block the relay. The job
        # must still expire while the main thread waits for that reader.
        watchdog = Timer(timeout, win32job.TerminateJobObject, args=(job, 124))
        watchdog.start()
        cleanup.callback(watchdog.join)
        cleanup.callback(watchdog.cancel)
        if interrupted:
            raise KeyboardInterrupt
        if win32process.ResumeThread(thread) != 1:
            raise RuntimeError("Unexpected suspend count for the test process")
        while not interrupted:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            result = win32event.WaitForSingleObject(
                process, math.ceil(min(remaining, 0.25) * 1000)
            )
            _relay_output(log)
            if result == win32event.WAIT_OBJECT_0:
                code = win32process.GetExitCodeProcess(process)
                if code == 124:  # The independent watchdog expired during this wait.
                    break
                # Pass a signed 32-bit value to sys.exit, including Windows NTSTATUS.
                return code - (1 << 32) if code >= (1 << 31) else code
            if result != win32event.WAIT_TIMEOUT:
                raise RuntimeError(f"Unexpected test process wait result {result}")
        if interrupted:
            raise KeyboardInterrupt
        raise TimeoutError(f"pytest exceeded the {timeout:g}s desktop timeout")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if sys.platform == "win32" and argv[:1] == ["--desktop-child"]:
        desktop, log_path, *pytest_args = argv[1:]
        return _child(desktop, Path(log_path), pytest_args)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        action="append",
        choices=PROFILES,
        default=[],
        help="focus on one area (repeat to combine profiles)",
    )
    parser.add_argument(
        "--timeout", type=float, default=2400, help="timeout in seconds"
    )
    parser.add_argument(
        "pytest_args",
        nargs=argparse.REMAINDER,
        help="pytest options and paths after --",
    )
    options = parser.parse_args(argv)
    if not 0 < options.timeout <= TIMEOUT_MAX:
        parser.error("--timeout must be a positive, finite number of seconds")
    if sys.platform != "win32":
        parser.error("a Win32 desktop requires Windows Python")
    pytest_args = options.pytest_args
    if pytest_args[:1] == ["--"]:
        pytest_args = pytest_args[1:]

    pytest_args = [*_selected_tests(options.profile), *pytest_args]
    if not pytest_args:
        parser.error(
            "select --profile, pass a test path after -- or use -- tests for all"
        )

    desktop = _DESKTOP_PREFIX + uuid4().hex
    with tempfile.TemporaryDirectory(prefix="stt-pytest-") as temp_dir:
        log_path = Path(temp_dir) / "pytest.log"
        command = [
            sys.executable,
            *(["-P"] if sys.flags.safe_path else []),
            str(Path(__file__).resolve()),
            "--desktop-child",
            desktop,
            str(log_path),
            *pytest_args,
        ]
        with log_path.open("x+b") as log:
            try:
                exit_code = _run_isolated(command, desktop, options.timeout, log)
            except TimeoutError as error:
                print(error, file=sys.stderr, flush=True)
                exit_code = 124
            except KeyboardInterrupt:
                print("Interrupted the desktop test run.", file=sys.stderr, flush=True)
                exit_code = 130
            finally:
                _relay_output(log, final=True)
            if not log.tell():
                print("The test process produced no output.", file=sys.stderr)
                return exit_code or 1
        return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
