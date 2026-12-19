# Testing: detailed rules

Condensed from the `Tests` section moved out of `AGENTS.md` on 2026-09-30;
history and full measurements are in `docs/learning-log.md` and git history.
The commands every change needs are in `AGENTS.md`; this file holds the
release-workflow rule, the `scripts/release_check_*.py` contract, the autouse
fixtures in `tests/conftest.py` and the CI-runner rules. Read it before adding
a fixture, a layout test, a subprocess test or a release check.

Verbatim pre-condensation text: `git show e608f86:docs/agents/testing.md` (original AGENTS.md: `df2642a`).

- **Use a separate Windows desktop for local pytest runs** (2026-12-19).
  Native Qt windows appeared over other programs during a 17 min 58 s full
  run. From the repository root, run `.venv\Scripts\python.exe
  scripts\run_tests.py --profile tables`. Use `--profile corrections`,
  `--profile recordings` or `--profile overlay` for the other common areas.
  Repeat the option to combine them. The file and test names in `PROFILES`
  are the single source for the selections. Pass additional files or cases
  after `--` as usual. To run one module, use
  `.venv\Scripts\python.exe scripts\run_tests.py -- tests/test_table_columns.py`.
  - Start with the specific regression. Then exercise the affected area
    and its consumers. The profiles are starting points. Check related callers and files
    when choosing extra tests. A change to a shared store, the controller, Qt fixtures or
    packaging can need broader coverage. Use `-- tests` for a full local
    suite. The default timeout is 2400 seconds, adjustable with `--timeout`.
    CI still collects the full suite on its own interactive Windows desktop
    for main, pull requests and releases.
  - The launcher verifies the child desktop before loading pytest, uses
    the Windows platform plugin and never switches the input desktop.
    On a 2560 x 1392 work area the displayed test widget belonged to the
    new desktop and that desktop differed from the active input desktop.
    The child and descendants share a dedicated Windows job. The launcher
    streams the test log, including any pytest stack dumps, and returns the exit code.
    Failure to isolate the process is a failed launch. Do not silently run
    the same windows on the user's desktop.
  - A separate desktop is not a security boundary or an independent clipboard.
    Keep real clipboard, foreground, hardware, hotkey and tray probes outside
    this launcher. A separate desktop has no Explorer notification area.
    The installed 0.18.1 startup probe logged `tray_icon_add_failed` after
    five attempts there and passed all six checks on the input desktop with
    the same empty offline profile setup. Keep that error visible.
    Use the hosted interactive run for independent coverage and
    schedule necessary on-device interaction when the local user is idle.
    Reproduce unexpected focus or geometry results on an interactive desktop.
  - Before an in-place upgrade, check the application's profile lock as
    well as the executable. A source launch via the top-level Python script
    can own the profile without matching either the packaged process name
    or a module invocation. Never remove the lock to get past a running app.

- **Dispose of test table windows on the GUI thread** (2026-12-19).
  During a comparison, a Windows native stack showed Qt deleting an old
  stacked widget on the main thread while a comparison worker was in
  QObject destruction waiting for Python. The process stopped responding.
  The autouse fixture in `tests/conftest.py` delivers deferred deletion to
  each new ownerless table window at teardown. It leaves pre-existing
  windows alone. No worker should own a widget or collect old test windows.


- **Exercise directory aliases without administrator rights on Windows.**
  Use `create_directory_alias` on sibling test directories with literal
  names. If Windows refuses symbolic links with error 1314, create a
  junction instead and verify that it identifies the same directory.
- **Exercise endpoint routing with real settings.** Azure and custom
  factory tests need the saved destination policy on `AppSettings`. Simulate
  the key store at its API boundary and keep the legacy-key check active.
- **Exercise both the shutdown phase and the transport event.** Fun-ASR
  cancels before the first audio frame. When receiving after upload, it
  reports an interrupted response with any text already available. For the
  Node parent test, signal the reader's EOF with a live process on all
  platforms. Also close the actual descriptor on POSIX. On Windows a Node
  `closeSync(1)` left the pipe open for the full request timeout.
- **Keep transport doubles at the I/O boundary.** Use the real
  `_NodeProcessState` around a simulated Node pipe so its fallback and
  reader state exist. For a simulated HTTP host, set both `NO_PROXY` and
  `no_proxy`. Otherwise urllib can select a proxy and send an absolute URL.
  Check the connection address and reject unknown paths on the socket pair.
- **Wait for the result the test asserts.** Prepare unrelated prerequisites
  directly. When delivery matters, poll or wait for its observable completion
  with a generous deadline that costs a passing test only the time it needed.
  In a deadline test, establish that the slow operation started, then keep
  its simulated duration beyond the wall-clock assertion, with room between
  the configured deadline and that assertion for scheduling and cleanup.
- **The release workflow tests with `quality.yml`'s command on a real
  desktop** (since 2026-09-18): under `QT_QPA_PLATFORM=offscreen` tests marked
  `pixel_exact` / `platform_dependent` skip and unmarked layout tests rotted
  (v0.9.0 dry run: 7 failures; v0.8.0 hung six hours, hence
  `faulthandler_timeout`). A new geometry test still needs a marker for
  headless machines (check: `QT_QPA_PLATFORM=offscreen pytest <file>`); no CI
  gate depends on them. **Before a release tag run
  `gh workflow run windows-release.yml`** (artifact only, publishes nothing):
  the only run of the bundle and installer steps.
- **Four `scripts/release_check_*.py` scripts measure what the suite fakes**,
  run by hand before a release, never by pytest or CI:
  `release_check_file_locks.py` (23 checks, share-mode-0 locks),
  `release_check_clipboard_paste.py` (28: format round trip, Explorer
  cut/copy, no Win+V entry from a dictation (part G, 2026-10-13; it reads
  the history through Windows PowerShell's WinRT projection, deletes only
  its planted picture and names everything else it leaves, and skips with
  fewer than three of the 25 places free unless `--win-v-may-evict`,
  because each entry past 25 pushes the oldest out), WM_PASTE and
  SendInput into a real EDIT, deferred restore,
  foreground guard, the paste target check on an EDIT and on an Edge --app
  textarea and button, WM_PASTE refused for Edge, and the read receipt with
  the real owner window (part H, 2026-11-25: a paste into an EDIT window of
  a child process is reported `read`, and a copy while the owner window
  holds the clipboard returns within 500 ms; a child process because a paste
  into a window of the checking process is written plainly);
  `--idle-wait-limit` bounds the wait for the user to pause),
  `release_check_providers.py` (one batch request per clip for
  every remote engine with a key, realtime for every remote streaming engine, quit
  during the poll last; `--engine` limits a run; the user's regions and the
  Azure/custom endpoints are read from the real `settings.json` read-only;
  selection and skip logic in `scripts/_release_check_provider_plan.py`,
  tested by `tests/test_release_check_provider_plan.py`), `release_check_frozen_bundle.py` (scan
  worker, one model per runtime, GUI 40 s). If a preferred model is missing,
  the check uses a cached model of the same runtime and names it. A runtime
  with no cached model gets a SKIP. A failed scan fails the check (2026-12-18).
  `--model-dir PATH` scans and loads a Model Folder, read-only, instead
  of only the Hugging Face cache; with it the faster-whisper sizes are looked
  for in that folder alone, so on a PC that has the default model only in a
  folder a release runs the check twice, with and without the option, and
  each run's SKIP is covered by the other (v0.15.0: `small` skipped with the
  option, the TurboCTC without it). See `tests/test_release_check_frozen_bundle.py` and
  `scripts/_release_check_common.py`. Contract: one `OK`/`FAIL`/`SKIP` line
  per check; exit 0/1/2, 2 = nothing measured, never a code failure. After
  `Checks` starts, `run_main` records an unmet prerequisite as a skip and an
  uncaught exception or Ctrl+C as a failure, then writes the `SUMMARY` line
  and a fresh `--report`. Initialize it before checking clip and desktop
  availability. A report write failure is itself a failure (exit 1), even
  if all probes passed or skipped. Children that may spawn children run through
  `run_child`, which kills the tree on timeout (`subprocess.run` waits for
  every pipe inheritor); ASCII names and details; a throwaway `APPDATA` set
  before the first `stt_app` import, `HF_HUB_OFFLINE=1`, no machine paths;
  keys only via `KeyringSecretStore`, never printed; the user's clipboard
  captured first, restored in a `finally`, reported as format ids and sizes
  only. All passed 2026-09-18; commands in `docs/windows-distribution.md`.
  The manual Windows release workflow separately exercises a fresh install on
  ARM64. An upgrade over an older installation requires a manual check.
- **Autouse fixtures in `tests/conftest.py`**, each raising a named
  `AssertionError` or resetting state:
  - `_forbid_handing_paths_to_the_desktop_shell` (`QProcess.startDetached`,
    `QDesktopServices.openUrl`) and `_forbid_blocking_modal_dialogs`
    (`QMessageBox` statics, `QFileDialog` getters): an unstubbed modal hangs
    a run silently. A test driving such a path patches it and asserts.
  - `_reset_the_transcription_shutdown_flag`: clears the process-wide flag
    around every test; any process-global state `shutdown()` sets needs the
    same (per-file runs hid 26 suite failures).
  - `_no_benchmark_worker_outlives_its_test`: fails a test leaving the
    `stt_app_local_benchmark` thread running (after 2-4 s of PowerShell it
    calls whatever `run_benchmark_cases` is installed, or the real launcher).
    Run-starting tests patch an immediate thread, the facade function and the
    environment query.
  - `_no_keyboard_modifier_outlives_its_test`: clears a modifier that
    `QTest.keyClick(..., ControlModifier)` on a widget without a native window
    leaves in `QGuiApplication.keyboardModifiers()`, which makes a later
    programmatic `selectRow` toggle. Clears rather than asserts (a real Ctrl
    can leak in). Trap: with `addopts = "-q"`, list ids with
    `-o addopts="" --collect-only -q`.
  - `_empty_local_model_scan_session_cache`: empties
    `_LOCAL_MODEL_SCAN_SESSION_CACHE` and its verified-dirs set (a cached scan
    replaced a later test's model list).
  - `_a_fresh_download_coordinator_per_test`: replaces `_COORDINATOR` (a
    leaked explicit interest `('large-v3', '')`).
  - `_silero_speech_check_unavailable`: makes the Silero speech check answer
    "unmeasurable" (`silero_vad._get_session` -> None), which every gate reads
    as "leave the energy decision standing". The suite drives the energy gates
    with tones and seeded noise that the real graph rightly calls non-speech.
    A test about the speech check takes the `real_silero` fixture, which
    restores the real loader and resets the cached session on both sides.
    Speech for those tests comes from `tests/speech_fixtures.py` (six
    LibriSpeech excerpts, CC BY 4.0, attribution in the `.npz`; kept in this
    public repository by the owner's decision of 2026-10-01, test data only,
    never shipped); never read the `.npz` as text.
  - `copied_texts`: installs a list as the writer behind
    `clipboard_copy.copy_text`, so no Copy action of a test reaches the real
    clipboard (the production writer is installed only in `main.run`). A
    test reads the list, or patches `clipboard_copy._writer` with its own
    fake's `setText`.
  - `_no_overlay_outlives_its_test`: after every test hides each `OverlayUI`
    still shown and stops its reveal timer (`retire_leftover_overlays`). A
    test rarely destroys its overlay, so it lives until the garbage collector
    takes it (39 were alive at one test of `test_overlay_ui.py`, three of them
    shown). One left floating, shown and revealed ends its reveal up to 1.8 s
    later inside another test, calls that test's `SetWindowPos` fake and
    registers its own window in that test's raw-input recorder. That failed
    the release dry run of 2026-11-26 on the slower runner only (run
    45867172072: two registrations instead of one); locally the timer fired
    later, in a test without an exact assertion. An overlay test that needs
    its overlay beyond its own end does not exist and must not be written.
  - `_qt_application` (session scope): creates the one `QApplication` before
    the first test. Qt ends the process on a widget built without one
    ("QWidget: Must construct a QApplication before a QWidget", an `abort()`
    pytest can neither catch nor report), so a test that leaves creating the
    application to an earlier test passes in the suite and, run alone, ends
    with exit code 0xC0000409 and no output at all (four tests on
    2026-12-08). To read such a message: `QT_LOGGING_TO_CONSOLE=1` and
    `-s -o addopts=""`.
  The alphabetical full suite hid the last three leaks; only another file
  order showed them.
- **A test that builds a top-level window without a parent deletes it as the
  app does**: `close()`, `deleteLater()`, then
  `QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)`
  (`_dispose` in `tests/test_benchmark_results_ux.py`). Parentless
  `BenchmarkResultsWindow`s left to the garbage collector after `close()`
  made that file, run alone, end with 0xC0000409 or 0xC0000005 after pytest
  had printed `46 passed` (2026-12-08; the full suite exited 0, and the cause
  inside Qt was not isolated). The app parents these windows to the Settings
  dialog and deletes them with `deleteLater`. A crash code after a green
  `N passed` line is a finding, not noise.
- **`tests/conftest.py` blocks the real `create_transcriber`**: the isolated
  arm of `_acquire_transcriber_runtime` calls it directly, past patches of
  `_get_or_create_transcriber`. Tests patching
  `stt_app.controller.create_transcriber` still win (`monkeypatch` order).
- **`_start_streaming_recording` has two capture-failure arms**; failing
  `_build_audio_capture` reaches only the first. The `AudioCaptureError` arm
  needs a capture that builds and refuses `start()`. The isolated and shared
  branches of `_acquire_transcriber_runtime` need separate tests (only the
  shared one holds `_transcriber_runtime_lock`).
- **Hugging Face isolation lives in `pytest_configure`, not a fixture**:
  `huggingface_hub` freezes `HF_HUB_CACHE` and `HF_HUB_OFFLINE` at import
  (during collection), and `download_model_snapshot` passes no `cache_dir` for
  an empty Model Folder. One session directory (`tmp_path_factory` rescans per
  call). The `_coordinated_download_if_missing` stub is per test;
  `real_model_prefetch` restores it where the pre-fetch is asserted.
- **Gate a push on the printed `N passed` line**, never a pipeline's exit
  code; a chain pushing after a background suite *started* published a red
  suite (2026-09-04).
- **The CI runner (`quality.yml`, `windows-latest`, real desktop) is a fresh
  VM: under an hour of uptime, no microphone, ~1028x749 usable screen.**
  - "long ago" is `-interval`, never 0 (`last_partial_at = 0.0` is recent:
    `time.monotonic()` counts from boot);
  - a controller test that records uses `FakeCapture`;
  - a resizing test asks `screen().availableGeometry()` first, asserts the
    size the window HAS, and skips with the measured room if it cannot fit;
  - a minimum-width assertion includes the screen cap
    (`_available_dialog_size`): the v0.12.0 release build failed on one that
    expected 1026 px where the runner fits 976 (2026-10-10). Check such a test
    locally by patching `SettingsDialog._available_dialog_size` to
    `QSize(976, 720)` (for a whole file: an autouse fixture in a plugin
    passed with `-p`); the patch does not shrink a maximized window, which
    is 1028x718 on the runner (`dialog.resize(1028, 718)` stands in for it);
  - a table-geometry snapshot settles first (`_settle_table`: `QTest.qWait`
    plus a stability loop) at a size where rows do not fit, so a late
    scrollbar is covered;
  - a double-click on an item view is `QTest.mouseClick` and then
    `QTest.mouseDClick` on the same item, the event order Windows delivers:
    `mouseDClick` alone on an unselected History row emitted `pressed` and
    no `doubleClicked` (2026-12-08), so the opening never happened in the test.
    The item's rectangle is measured again between the two calls, because
    the run the click shows can move the row;
  - a row-height assertion compares with `fontMetrics().lineSpacing()`, not a
    multiple of a one-line row, whose padding is no line (33 px for one line,
    51 for two, after other tests in one session);
  - a subprocess timeout bounds a hang, not speed (the Node probe in
    `test_local_webgpu_asr.py` flaked at 10 s; now a minute);
  - BLAS results use a measured tolerance, never `array_equal`: OpenBLAS picks
    kernels per CPU (`OPENBLAS_CORETYPE` moves Granite CTC features 1.19e-7)
    on a mixed fleet; the blockwise test uses 1e-6 (a real bug moves >1.4).
    Bit equality is for copies.

## Starting a suite

- A linked checkout created by WSL can have a Linux-only `gitdir` path.
  Run `git ls-files` in the same shell as pytest. If Windows Git rejects
  the pointer (exit 128 on 2026-12-18), use the Windows path of this
  worktree's own Git directory as `GIT_DIR` and its checkout as `GIT_WORK_TREE`
  for that test process only. Compare the tracked paths with WSL first.
  The writing-system test must scan the same index as the change.
- Use the launcher above on Windows without an extra `-q`. Run
  `uv run python -m pytest` or `python -m pytest` directly elsewhere or
  for an interactive check on a dedicated desktop.
- The Windows launcher enforces its deadline on the test process tree. A
  caller redirecting output to pipes must drain them continuously or use
  `communicate()`. Waiting on the launcher with a full unread pipe blocks
  final log delivery even after the job ends. Set an external wall-clock
  limit for direct pytest runs. Run only one Qt suite per machine at a time.
  After 600 seconds in one test pytest logs all thread stacks. For a shorter
  run, use e.g. `--timeout 120 -- -o faulthandler_timeout=60 tests/test_table_columns.py`.
  This timer restarts for each test. A hang during collection or shutdown,
  or near the overall deadline, can still end without a traceback. For those
  hangs capture native stacks while the process is still alive.
- Do **not** substitute `QT_QPA_PLATFORM=offscreen` for the commands above. It
  shifts widget metrics. The test fixtures skip pixel-exact and platform-dependent
  cases on that platform, so a green offscreen run cannot validate the Windows layout.

## Why a run is never started with `-q`

- `pyproject.toml` already sets `addopts = "-q"`, so passing it again is
  `-qq`, and `-qq` suppresses the final `N passed in Xs` line entirely. That
  is what every run in this repository did until 2026-08-28: a green run
  printed dots and `[100%]` and no count, so a run that collected three tests
  was indistinguishable from one that collected the whole suite, and "the
  suite is green" rested on an exit code alone. Measured on one module: 59
  dots and nothing with the extra `-q`, `59 passed in 0.26s` without it. The
  full suite on 2026-08-28 was `1831 passed, 1 skipped in 102.08s`.
