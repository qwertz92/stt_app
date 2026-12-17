# AGENTS.md

## Purpose

Running project memory for `stt_app`. Agents: read this first before making changes.
This file is loaded into every agent session, so it holds only the rules every
change needs plus an index. The binding per-area design decisions live in
`docs/agents/` (see "Design decisions by area" below) and must be read before
changing that area. Detailed history is in `docs/learning-log.md`; ideas kept
for later are in `docs/ROADMAP.md`; accepted defects are in
`docs/agents/known-limitations.md`.

## Open upstream bugs and awaited support -- check them at the start of a session

[`docs/agents/upstream-watch.md`](docs/agents/upstream-watch.md) lists what the project waits
for upstream, the command that checks each item and the figures measured so far:

- two WebGPU regressions that keep onnxruntime-node pinned at 1.29.0 (`package.json`;
  microsoft/onnxruntime#33855 and #33856, same pin in the sibling repository
  meeting-notes-recorder). Keep the pin until a released build matches or beats
  1.29.0 in both WebGPU benchmarks;
- a Transformers.js release that loads Cohere Transcribe 2 and 2 Nano
  (huggingface/transformers.js#1995); until then the app installs its own build (`vendor/`).

When a date below is more than 7 days old, run that file's checks before other work, update
the date here and the findings there, and tell Thomas in one or two sentences what changed.
Follow the linked checks before changing the pin. Remove resolved entries only after the
release has been verified and adopted. Remove this section and that file when none remain.

While the onnxruntime-node pin exists, every final report to Thomas says in one line
whether it still holds and why (asked for on 2026-12-09).

Last checked: 2026-12-17 (onnxruntime regressions), 2026-12-17 (Cohere Transcribe 2).

## Sibling project

`../meeting-notes-recorder` (read-only from here) shares cloud providers, local runtimes
and both runtime pins with this app. Before changing a provider, a model roster or a
runtime version, read the wiki page `guides/sprachprojekte-gemeinsamer-stand.md`
(`personal-wiki` skill: newest model per vendor, what each project adopted, open items),
and update it in the same task when such a change lands here.

## Quality principle

Quality has the highest priority. Take as much time as needed.

- No duplicated logic: every function/constant should exist in exactly one place.
- No dead code or unused imports.
- Every change must pass all existing tests.
- Document decisions in the matching `docs/agents/<area>.md` file (a rule every
  change needs goes here instead); document history in `docs/learning-log.md`.
- Keep this file small: it is loaded into every session. An entry here states
  the rule and points to its area file; the measurements, rejected
  alternatives and history behind it belong in that file or the learning log.
- User requests may come through speech-to-text and can contain mistranscribed words or malformed phrases.
- If the intent is unclear, ask for clarification before making a change that may not match the user's actual goal.

## Commit style

- After validated code changes, commit the agent's own changes and push the
  commit unless the user explicitly asks not to.
- Repository-wide improvement work is not complete while it exists only on a
  feature/review branch. Unless the user requested a PR-only or review-first
  workflow, merge validated work into `main` and push `main` before reporting
  completion.
- Every final handoff must state the current branch and whether the work is in
  `main`. If it is intentionally not merged, place a conspicuous
  **NOT MERGED TO MAIN** warning at both the beginning and end of the final
  response so the publication state cannot be overlooked.
- Delete local and remote branches only after proving they are fully contained
  in the pushed `main`; preserve and explicitly report every unmerged branch.
- Use logical commits for distinct bugfix/feature/refactor units.
- Match the existing history: short conventional subject line, blank line, then concise `-` bullet points.
- Hard-wrap every commit body line at a maximum of 100 characters.
- Never include literal escape sequences such as `\n` in commit messages; use real newlines.
- For shell-driven commits, prefer a message file or stdin with real line breaks, then verify with `git log -1 --format=%B`.
- Do not include validation blocks or lists of executed test commands in commit messages.
- It is fine to mention newly added or updated tests as part of the change summary.

## Language rule

**All project content must be in English.** Code, comments, docs, commits, error messages, UI labels, logs.
Exception: `stt-dictation-spec.md` (legacy bilingual).

## Architecture

Windows 11 dictation app using Python, PySide6, Win32 and local or remote speech
engines. For the runtime inventory or to locate a module, consult the
[runtime and module map](docs/agents/architecture.md). Read the applicable design
rules below before changing behavior.

## Design decisions by area

Each file below is binding. Before touching an area, read its file; when a
change creates, corrects or retires a decision, update that file in the same
commit. Entries are written as "rule, then why, then what was measured".

| Area file | Read before changing |
| --------- | -------------------- |
| [`docs/agents/settings-dialog.md`](docs/agents/settings-dialog.md) | any `settings_dialog*.py` module: tabs, sizing and minimum width, status lines, save/merge baseline, unsaved-changes prompt |
| [`docs/agents/overlay.md`](docs/agents/overlay.md) | `overlay_ui.py`, overlay sizing/centering/reveal, any controller code that paints the overlay |
| [`docs/agents/text-insertion.md`](docs/agents/text-insertion.md) | `text_inserter.py`, `window_focus.py`, clipboard capture/restore, deferred/queued inserts, the Insert offer, re-paste |
| [`docs/agents/audio-capture.md`](docs/agents/audio-capture.md) | `audio_capture.py`, `audio_devices.py`, `audio_device_listener.py`, the warm stream, the watchdog, the silence gate |
| [`docs/agents/streaming.md`](docs/agents/streaming.md) | `streaming_text.py`, which models stream, stream handshake, finalize and runtime failures |
| [`docs/agents/controller-and-jobs.md`](docs/agents/controller-and-jobs.md) | `controller.py` job delivery, cancel, retry slot, last-recording marks, preload, runtime lease and cache identity, `quit_dialog.py` |
| [`docs/agents/persistence-and-history.md`](docs/agents/persistence-and-history.md) | `persistence.py`, any JSON store, `secret_store.py`, transcript history and its audio linkage, `unfinished_recordings*.py` |
| [`docs/agents/local-models-and-downloads.md`](docs/agents/local-models-and-downloads.md) | local runtimes (faster-whisper, onnx-asr, Granite CTC, Nemotron, Node/ONNX), ONNX device policy, model inventory, download slot and progress, dependency versions, a checkout's `node_modules` update |
| [`docs/agents/remote-providers.md`](docs/agents/remote-providers.md) | `transcriber/*_provider.py`, remote model rosters, batch splitting, provider error text |
| [`docs/agents/benchmark.md`](docs/agents/benchmark.md) | `local_benchmark.py`, `benchmark_*.py`, the Benchmark tab and windows, benchmark claims in docs |
| [`docs/agents/windows-platform.md`](docs/agents/windows-platform.md) | `hotkey.py`, `win_tray_icon.py`, update checks/installer, taskbar identity, Win32 `WinDLL` handles |
| [`docs/agents/build-release-and-testing.md`](docs/agents/build-release-and-testing.md) | packaging, release scripts, CI, ruff config, diagnostic scripts, script output |
| [`docs/agents/testing.md`](docs/agents/testing.md) | `tests/conftest.py` fixtures, layout/pixel tests, subprocess tests, `scripts/release_check_*.py` |
| [`docs/agents/known-limitations.md`](docs/agents/known-limitations.md) | recording or fixing an accepted defect |

### Cross-cutting invariants

Short forms of rules that recur across areas; the area files hold the detail.

- A finished transcription is never discarded, and a failure is never silent:
  background failures and failed inserts reach the tray (controller, overlay).
- Nothing waits on the Qt thread for a model load, a download slot, a remote
  handshake or an unbounded remote poll (controller, streaming, providers).
- Streaming insertion is append-only; a paste whose keystroke may have gone out
  is never retried or re-offered (streaming, text insertion).
- Never close a transcriber runtime that is in use; evict a cached object
  before closing it (controller).
- A delayed overlay writer re-checks the session and never paints over a live
  session or a finished Done/Error result (overlay).
- Every last-recording mark is keyed by the job's own recording id (controller).
- A store that cannot be read is neither empty nor damaged and is never written
  over; stores recover from, and delete, their `.bak` too (persistence).
- A selected local model is strict: never substitute or persist a fallback
  model (controller, local models).
- Every download goes through the single download slot (local models).
- Every settings save applies the user's edits, diffed against
  `_populated_settings`, onto a fresh `load()` (settings dialog).
- A worker thread never holds a Qt widget: a closed `exec()`ed dialog died
  with the worker's last reference, on the worker thread (crash). Workers
  report through `gui_thread.GuiThreadReporter` (persistence and history).

## Core flow

1. Global hotkey toggles recording.
2. Overlay: `Idle → Listening → Processing → Done/Error`.
3. Batch mode: recorded WAV transcribed on stop.
4. Streaming mode (local Nemotron, AssemblyAI, Deepgram, ElevenLabs, Soniox): live chunks with
   partial text and append-only stable insertion. Nemotron local streaming is cache-aware;
   every other local model, Whisper included since 2026-12-07, is batch-only.
5. Text inserted at caret via clipboard-safe paste; clipboard restored.

## Engines

- **VALID_ENGINES**: local, assemblyai, openai, groq, deepgram, elevenlabs,
  azure, funasr, speechmatics, mistral, meta, openrouter, soniox, gemini, custom
- **STREAMING_ENGINES**: local (Nemotron only), assemblyai, deepgram, elevenlabs, soniox
  (others are batch-only); sentences naming them use `config.streaming_engines_phrase()`
- Per-engine facts (models, keys, endpoints, part limits) are in
  `docs/agents/remote-providers.md`, "Engine quick reference".
- **Regions**: `assemblyai_region` (`auto` default, `us`, `eu`),
  `deepgram_region` (`global` default, `eu`), `speechmatics_region` and
  `soniox_region` are picked on the Providers tab; a label claims only what the vendor
  guarantees (`docs/agents/remote-providers.md`); the field map is
  `settings_store._REMOTE_REGION_FIELDS`.
- **Local roster changes** follow one pattern: a retired model is listed in
  `config.RETIRED_LOCAL_MODEL_SUCCESSORS`, a saved choice moves once to its
  successor (`AppSettings.from_dict`) with the shared "Speech model updated"
  notice (`retired_model_moves`, cleared once shown), and the retired
  model's files are never deleted by the app; the Models tab lists them as
  "No longer offered" rows with Delete only (`config.RETIRED_LOCAL_MODEL_REPOS`,
  `docs/models.md`, "Reclaiming disk from retired models").
- **Typed cloud model ids**: every roster engine also takes a hand-typed id,
  sent with the default model's request shape. Preserve unknown IDs as typed
  after trimming. For case variants of known IDs and retired IDs, use
  `remote_model_choice` as described in [remote providers](docs/agents/remote-providers.md).
  Refresh lists the vendor's models where one is documented
  (`config.REMOTE_MODEL_LIST_ENGINES`, saved as `discovered_models`) and
  never selects one (`docs/agents/remote-providers.md`).
- All engine/model constants defined in `config.py`

## Tests

- Preferred on Windows: `.venv\Scripts\pytest.exe` -- **without `-q`**.
  `pyproject.toml` already sets `addopts = "-q"`; a second `-q` suppresses the final
  `N passed in Xs` line, and a green run then says nothing about how many tests ran
  (history: `docs/agents/testing.md`, "Why a run is never started with `-q`").
- Alternate when the environment supports it: `uv run python -m pytest` or `python -m pytest`
- Note: the project uses a uv-managed Windows `.venv`; `pytest.exe` may be available even when `python -m pytest` or `python -m pip` is not.
- Always bound a run with a hard wall-clock limit (`timeout <secs> ...`), and
  never start a second suite while one is running: Qt suites open real windows
  on one desktop. `pyproject.toml` sets `faulthandler_timeout = 600`, so a test
  still running after ten minutes gets every thread's traceback written to the
  log (it is not killed); pass `-o faulthandler_timeout=<secs>` for a shorter
  one.
- Do **not** substitute `QT_QPA_PLATFORM=offscreen` for the commands above. It
  shifts widget metrics. The test fixtures skip pixel-exact and platform-dependent
  cases on that platform, so a green offscreen run cannot validate the Windows layout.
- Detailed test rules (autouse fixtures, CI-runner assumptions, release
  workflow and the `scripts/release_check_*.py` contract) are in
  `docs/agents/testing.md`; read it before adding a fixture, a layout test or a
  release check.

## Known limitations

Accepted defects are recorded in `docs/agents/known-limitations.md`.
