# stt_app

Windows 11 dictation in Python, PySide6 and Win32. All project content (code,
comments, docs, commits, messages, UI and logs) is English except legacy
`stt-dictation-spec.md`. Requests may be mistranscribed; clarify ambiguous intent
before changing behavior. Quality first: take the time, no duplicate logic or
constants, dead code or unused imports. Every change must pass all existing tests.

## Open upstream bugs and awaited support -- check them at the start of a session

When either check is over seven days old, run the matching
[upstream checks](docs/agents/upstream-watch.md) before other work, update dates
here and findings there, and tell Thomas what changed in one or two sentences.
Always check before changing the pin. Remove items only after verifying and
adopting a release; remove this section and watch file when empty.

- Keep `onnxruntime-node` at 1.29.0 until a release matches or beats both WebGPU
  benchmarks.
- Keep the vendored Transformers.js build for Cohere Transcribe 2 and Nano
  until its replacement passes the watch checklist.

While the onnxruntime-node pin exists, every final report to Thomas says in one line
whether it still holds and why (asked for on 2026-12-09).

Last checked: 2026-12-19 (onnxruntime regressions), 2026-12-19 (Cohere Transcribe 2).

## Sibling project

`../meeting-notes-recorder` is read-only and shares providers, runtimes and pins.
Before changing providers, model rosters or runtime versions read
`guides/sprachprojekte-gemeinsamer-stand.md` via the personal-wiki skill;
update it in the same task when the change lands.

## Design decisions by area

Read every applicable binding guide **before editing**. Update decisions in
the same commit (rule, why, measurements). Keep only universal rules here;
use the [module map](docs/agents/architecture.md) and
[file index](docs/agents/architecture.md#file-to-guide-index)
to locate code. Record history in the [learning log](docs/learning-log.md)
and later ideas in the [roadmap](docs/ROADMAP.md).

- UI: [settings and saves](docs/agents/settings-dialog.md),
  [overlay and controller painting](docs/agents/overlay.md),
  [clipboard, focus and inserts](docs/agents/text-insertion.md).
- Recording: [devices, capture and watchdog](docs/agents/audio-capture.md),
  [streaming and finalization](docs/agents/streaming.md),
  [jobs, retry, runtime leases and quit](docs/agents/controller-and-jobs.md).
- [Stores, secrets, transcript history and recovery](docs/agents/persistence-and-history.md);
  [Windows, tray, hotkey, installer and updates](docs/agents/windows-platform.md).
- Models: [engine and roster rules](docs/agents/architecture.md#engines),
  [local runtimes, dependencies, node_modules and downloads](docs/agents/local-models-and-downloads.md),
  [cloud providers, splitting and errors](docs/agents/remote-providers.md),
  [benchmark code, UI and claims](docs/agents/benchmark.md).
- Delivery: [packaging, CI, ruff, diagnostics and scripts](docs/agents/build-release-and-testing.md),
  [fixtures, layout, subprocess and release checks](docs/agents/testing.md),
  [accepted defects](docs/agents/known-limitations.md).

## Cross-cutting invariants

- Never discard a finished transcript. Surface failures including background
  jobs and failed inserts in the tray. Key last-recording marks by the job's
  own recording ID. Delayed writers recheck the session; never overwrite a
  live overlay or finished Done/Error.
- Keep model loads, download waits, remote handshakes and unbounded polling
  off the Qt thread. Workers never hold widgets; use `gui_thread.GuiThreadReporter`.
- Streaming inserts only append. Never retry or re-offer a paste if its
  keystroke may have gone out. Restore the clipboard.
- Never close an in-use runtime; evict before closing. Honor the selected
  local model without substituting or saving a fallback. Use one download slot.
- Never treat an unreadable store as empty or corrupt or overwrite it.
  Recover from `.bak` when appropriate. When a clear deletes the primary file,
  delete the backup first. If that fails, leave the primary in place. A history
  cleared to `[]` is valid and takes precedence over any older backup. Refresh
  its backup with `[]` when possible. Apply settings edits relative to
  `_populated_settings` to a fresh `load()`.

## Tests

Run one suite at a time with a hard wall-clock timeout. Start with the
affected tests. On Windows run `.venv\Scripts\python.exe scripts\run_tests.py`
with `--profile tables` or `-- tests/test_recording_signal.py` for example.
This keeps native test windows on a separate desktop. Use `-- tests` for
a full local suite. Keep full coverage for releases and cross-cutting changes.
Elsewhere use `uv run python -m pytest` or `python -m pytest` where supported.
No extra `-q` (hides count). Never substitute
`QT_QPA_PLATFORM=offscreen` for desktop layout verification. The 600 s faulthandler dumps
traces, not a timeout. See [test details](docs/agents/testing.md).

## Commit and handoff

- Commit only your validated changes in logical units and push unless told otherwise.
  Repository-wide improvements require merging and pushing `main` unless the
  user requested review first or PR only. Follow [commit format](docs/agents/commits.md).
- State the branch and whether work is in `main` at every handoff. If not merged,
  put **NOT MERGED TO MAIN** at both start and end. Preserve and report all
  unmerged branches; delete local or remote branches only after proving full
  containment in pushed `main`.
