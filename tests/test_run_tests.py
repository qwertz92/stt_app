from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

_path = Path(__file__).resolve().parents[1] / "scripts" / "run_tests.py"
_spec = importlib.util.spec_from_file_location("desktop_test_launcher", _path)
assert _spec is not None and _spec.loader is not None
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


@pytest.fixture
def win32(monkeypatch):
    calls = Mock()
    process, thread, job = calls.process, calls.thread, calls.job
    con = SimpleNamespace(
        CREATE_SUSPENDED=4,
        DESKTOP_READOBJECTS=1,
        DESKTOP_CREATEWINDOW=2,
        DESKTOP_CREATEMENU=4,
        DESKTOP_WRITEOBJECTS=128,
        UOI_NAME=2,
    )
    for name in ("api", "event", "gui", "job", "process", "service"):
        monkeypatch.setitem(sys.modules, f"win32{name}", getattr(calls, f"win32{name}"))
    monkeypatch.setitem(sys.modules, "win32con", con)
    monkeypatch.setattr(
        launcher.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False
    )
    calls.win32process.STARTUPINFO.side_effect = SimpleNamespace
    calls.win32process.CreateProcess.return_value = (process, thread, 1, 2)
    calls.win32process.ResumeThread.return_value = 1
    calls.win32process.GetExitCodeProcess.return_value = 0
    calls.win32event.WAIT_OBJECT_0 = 0
    calls.win32event.WAIT_TIMEOUT = 258
    calls.win32event.WaitForSingleObject.return_value = 0
    calls.win32job.CreateJobObject.return_value = job
    calls.win32job.JobObjectExtendedLimitInformation = 9
    calls.win32job.JobObjectBasicAccountingInformation = 1
    calls.win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    calls.win32job.QueryInformationJobObject.side_effect = [
        {"BasicLimitInformation": {"LimitFlags": 0}},
        {"ActiveProcesses": 0},
    ]
    return calls


def test_wrong_desktop_refuses_to_start_pytest(win32, monkeypatch):
    win32.win32service.GetUserObjectInformation.return_value = "Default"
    pytest_main = Mock()
    monkeypatch.setattr(pytest, "main", pytest_main)

    with pytest.raises(RuntimeError, match="found 'Default'"):
        launcher._run_pytest("stt-pytest-example", ["tests"])

    pytest_main.assert_not_called()


def test_verified_child_preserves_pytest_arguments_and_failure(win32, monkeypatch):
    win32.win32service.GetUserObjectInformation.return_value = "stt-pytest-example"
    pytest_main = Mock(return_value=pytest.ExitCode.TESTS_FAILED)
    monkeypatch.setattr(pytest, "main", pytest_main)
    args = ["tests/test name.py", "-k", "one or two"]

    assert launcher._run_pytest("stt-pytest-example", args) == 1
    pytest_main.assert_called_once_with(args)


@pytest.mark.parametrize("safe_path", [False, True])
def test_child_matches_python_module_import_path(monkeypatch, safe_path):
    scripts = str(Path(launcher.__file__).resolve().parent)
    inherited = [scripts, "other"]
    monkeypatch.setattr(launcher, "_require_desktop", lambda _: None)
    monkeypatch.setattr(
        launcher,
        "sys",
        SimpleNamespace(flags=SimpleNamespace(safe_path=safe_path), path=inherited),
    )
    expected = [scripts if safe_path else str(Path.cwd()), "other"]

    def run(_args):
        assert launcher.sys.path == expected
        return 0

    monkeypatch.setattr(pytest, "main", run)
    assert launcher._run_pytest("stt-pytest-test", ["tests"]) == 0


def test_process_is_adopted_before_resume_and_own_tree_is_reaped_on_exit(win32):
    win32.win32process.GetExitCodeProcess.return_value = 5
    win32.win32job.QueryInformationJobObject.side_effect = [
        {"BasicLimitInformation": {"LimitFlags": 0}},
        {"ActiveProcesses": 1},
        {"ActiveProcesses": 0},
    ]

    assert (
        launcher._run_isolated(
            ["python.exe", "a b"], "stt-pytest-example", 1, io.BytesIO()
        )
        == 5
    )

    win32.win32service.CreateDesktop.assert_called_once_with(
        "stt-pytest-example", 0, 0x87, None
    )
    win32.win32job.CreateJobObject.assert_called_once_with(None, "")
    win32.win32job.SetInformationJobObject.assert_called_once_with(
        win32.job, 9, {"BasicLimitInformation": {"LimitFlags": 0x2000}}
    )
    win32.win32process.CreateProcess.assert_called_once_with(
        "python.exe",
        'python.exe "a b"',
        None,
        None,
        False,
        0x08000004,
        None,
        None,
        SimpleNamespace(lpDesktop="stt-pytest-example"),
    )
    call_names = [call[0] for call in win32.mock_calls]
    assert call_names.index("win32job.AssignProcessToJobObject") < call_names.index(
        "win32process.ResumeThread"
    )
    win32.win32job.TerminateJobObject.assert_called_once_with(win32.job, 1)
    win32.job.Close.assert_called_once_with()


def test_failed_job_assignment_terminates_only_the_suspended_child(win32):
    win32.win32job.AssignProcessToJobObject.side_effect = OSError("job refused")

    with pytest.raises(OSError, match="job refused"):
        launcher._run_isolated(["python.exe"], "stt-pytest-example", 1, io.BytesIO())

    win32.win32process.ResumeThread.assert_not_called()
    win32.win32job.TerminateJobObject.assert_not_called()
    win32.win32api.TerminateProcess.assert_called_once_with(win32.process, 1)
    win32.win32event.WaitForSingleObject.assert_called_once_with(win32.process, 5000)
    win32.job.Close.assert_called_once_with()


def test_timeout_kills_the_job_and_fails_the_run(win32, monkeypatch):
    monkeypatch.setattr(
        launcher, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 2, 2]))
    )
    win32.win32job.QueryInformationJobObject.side_effect = [
        {"BasicLimitInformation": {"LimitFlags": 0}},
        {"ActiveProcesses": 2},
        {"ActiveProcesses": 0},
    ]

    with pytest.raises(TimeoutError, match="exceeded the 1s desktop timeout"):
        launcher._run_isolated(["python.exe"], "stt-pytest-example", 1, io.BytesIO())

    win32.win32job.TerminateJobObject.assert_called_once_with(win32.job, 1)
    win32.job.Close.assert_called_once_with()


def test_profile_selection_includes_adjacent_behaviors_and_named_cases():
    profiles = launcher.PROFILES
    assert "tests/test_history_audio.py" in profiles["recordings"]
    assert "tests/test_table_columns.py" in profiles["tables"]
    assert any(
        "::test_import_only_applies_saved_personal_corrections" in t
        for t in profiles["corrections"]
    )
    assert "tests/test_overlay_ui.py" in profiles["overlay"]


def test_repeated_profiles_form_a_union_without_repeating_whole_modules():
    selected = launcher._selected_tests(["tables", "recordings", "tables"])
    assert selected.count("tests/test_unfinished_recordings_notice.py") == 1
    assert len(set(selected)) == len(selected)
    assert set(selected) == set(
        launcher.PROFILES["tables"] + launcher.PROFILES["recordings"]
    )


def test_output_reaches_the_caller_while_the_process_is_still_running(
    win32, capsysbinary
):
    log = io.BytesIO(b"starting tests")
    calls = 0

    def wait(process, _timeout):
        nonlocal calls
        calls += 1
        if calls == 1:
            return win32.win32event.WAIT_TIMEOUT
        assert capsysbinary.readouterr().out == b"starting tests"
        return win32.win32event.WAIT_OBJECT_0

    win32.win32event.WaitForSingleObject.side_effect = wait
    assert launcher._run_isolated(["python.exe"], "stt-pytest-example", 1, log) == 0
    assert capsysbinary.readouterr().out == b""


def test_profiles_include_editor_and_retention_settings():
    assert any(
        "editor_adds_fillers" in case for case in launcher.PROFILES["corrections"]
    )
    assert any(
        "retention_offers_unlimited" in case for case in launcher.PROFILES["recordings"]
    )


def test_watchdog_stops_the_job_even_when_the_output_consumer_blocks(
    win32, monkeypatch
):
    terminated = Event()
    win32.win32job.TerminateJobObject.side_effect = lambda *_: terminated.set()
    win32.win32event.WaitForSingleObject.return_value = win32.win32event.WAIT_TIMEOUT

    def blocked_output(_log):
        assert terminated.wait(timeout=2)

    monkeypatch.setattr(launcher, "_relay_output", blocked_output)
    with pytest.raises(TimeoutError):
        launcher._run_isolated(["python.exe"], "stt-pytest-example", 0.1, io.BytesIO())
    win32.win32job.TerminateJobObject.assert_called_once_with(win32.job, 124)


def test_watchdog_exit_during_a_wait_still_reports_the_timeout(win32):
    win32.win32process.GetExitCodeProcess.return_value = 124
    with pytest.raises(TimeoutError, match="exceeded the 1s desktop timeout"):
        launcher._run_isolated(["python.exe"], "stt-pytest-example", 1, io.BytesIO())


@pytest.mark.parametrize(
    ("outcome", "output", "expected", "diagnostic"),
    [
        (0, b"passed", 0, b""),
        (5, b"no matching tests", 5, b""),
        (0, b"", 1, b"produced no output"),
        (3, b"", 3, b"produced no output"),
        (TimeoutError("exceeded deadline"), b"last trace", 124, b"exceeded deadline"),
        (KeyboardInterrupt(), b"last line", 130, b"Interrupted"),
    ],
)
def test_cli_combines_selections_and_preserves_output_and_status(
    monkeypatch, capsysbinary, outcome, output, expected, diagnostic
):
    def run(command, desktop, timeout, log):
        start = command.index("--desktop-child")
        assert command[1 : start - 1] == (["-P"] if sys.flags.safe_path else [])
        assert command[start + 1 : start + 3] == [desktop, log.name]
        assert command[start + 3 :] == [
            *launcher.PROFILES["tables"],
            "tests/case name.py",
            "-rs",
        ]
        assert "tests/test_benchmark_tab_layout.py" in command
        assert timeout == 60
        with Path(log.name).open("ab") as child_log:
            child_log.write(output)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.setattr(launcher, "_run_isolated", run)
    args = ["--timeout", "60", "--profile", "tables", "--", "tests/case name.py", "-rs"]
    assert launcher.main(args) == expected
    captured = capsysbinary.readouterr()
    assert captured.out == output
    if diagnostic:
        assert diagnostic in captured.err
    else:
        assert captured.err == b""


def test_safe_path_is_forwarded_to_the_child(monkeypatch):
    def run(command, _desktop, _timeout, log):
        assert command[:2] == [sys.executable, "-P"]
        log.write(b"ok")
        log.seek(0)
        return 0

    monkeypatch.setattr(
        launcher,
        "sys",
        SimpleNamespace(
            flags=SimpleNamespace(safe_path=True),
            platform="win32",
            stdout=sys.stdout,
            executable=sys.executable,
        ),
    )
    monkeypatch.setattr(launcher, "_run_isolated", run)
    assert launcher.main(["--", "tests"]) == 0


@pytest.mark.parametrize("seconds", ["0", "-1", "inf", "nan", "1e50"])
def test_cli_rejects_bad_timeouts_before_launch(monkeypatch, seconds):
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    run = Mock()
    monkeypatch.setattr(launcher, "_run_isolated", run)
    with pytest.raises(SystemExit) as exc:
        launcher.main(["--timeout", seconds, "--", "tests"])
    assert exc.value.code == 2
    run.assert_not_called()
