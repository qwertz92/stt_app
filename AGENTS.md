# AGENTS.md

## Purpose

Running project memory for `stt_app`. Agents: read this first before making changes.
This file is loaded into every agent session, so it holds only the rules every
change needs plus an index. The binding per-area design decisions live in
`docs/agents/` (see "Design decisions by area" below) and must be read before
changing that area. Detailed history is in `docs/learning-log.md`; ideas kept
for later are in `docs/ROADMAP.md`; accepted defects are in
`docs/agents/known-limitations.md`.

## Open upstream bugs -- check them at the start of a session

onnxruntime-node stays pinned at 1.29.0 (`package.json`) because of two regressions on WebGPU,
reported by Thomas on 2026-11-04. When "Last checked" below is more than 7 days old, check both
issues and the two pull requests before other work (`gh issue view 33855 --repo microsoft/onnxruntime --comments`,
the same for 33856, `gh pr view 34074 --repo microsoft/onnxruntime`, the same for 33913), update
the date and tell Thomas in one or two sentences what changed. When a fix is released: re-measure (method and figures: docs/05_provider_notes.md in the sibling repository meeting-notes-recorder),
upgrade if it is at least as fast as 1.29.0, and delete that entry. Delete the whole section once
no entry is left, in this repository and in meeting-notes-recorder (same pin).

Last checked: 2026-12-07 (all of it read that day; `microsoft/onnxruntime` answers again, the 404
of 2026-11-24 to 2026-11-26 is gone). `npm view onnxruntime-node dist-tags` still says latest 1.31.1
and dev 1.33.0-dev.20261112-74f861c52, last published 2026-11-12: no build newer than the one
measured on 2026-11-15 exists, so nothing was re-measured and the pin stays. ONNX Runtime 1.32.0
(GitHub release 2026-11-13) is still not on npm; no later release exists.

- microsoft/onnxruntime#33855: LLM decoding on WebGPU 14-17 % slower from 1.30.0-dev.20260819,
  most likely PR #32063 (merged 2026-08-18: reused GPU buffers are zero-filled). No workaround in
  any released build: 1.31.1 refuses `enableZeroBuffer` as an unrecognized WebGPU option
  (2026-11-05, Arc A750: LFM3 q8 12 % and LFM2 q4 15 % fewer tokens/s than 1.29.0). 2026-12-07:
  still open, labelled `stale` (the bot's only comment, 30 days without activity), no maintainer
  comment, no linked pull request. 1.32.0 lists "Retained Node.js WebGPU output resources across
  session execution" (#33741), which may or may not touch this; re-measure once 1.32.0 is on npm.
  Measured 2026-11-15 on 1.33.0-dev.20261112-74f861c52 (newest npm build, contains #33741): still
  present, LFM3 q8 9 % and LFM2 q4 18 % fewer tokens/s than 1.29.0; prompt processing is 2 to 3
  times faster (docs/05_provider_notes.md).
- microsoft/onnxruntime#33856: the Cohere speech encoder 2.1x slower from 1.30.0-dev.20260909
  (PR #32304). Workaround `preferredLayout: "NCHW"` recovers most of it, not all (1.31.1 on
  2026-11-05: 2.66 s per audio minute with it, 3.75 without, 2.31 on 1.29.0). 2026-12-07: still
  open, labelled `stale`, five comments, the last one the bot's. Intel is fixing it: PR #34074
  ("[WebGPU] Add a subgroup-size-16 MatMul/Gemm kernel", open since 2026-11-10, "Fixes #33856",
  mergeable, one commit, last activity 2026-11-11, review still required, no check results
  reported) adds a subgroup-size-16 kernel tuned on an Arc A770: the issue's pointwise convolution
  goes from 7,043 to 343 microseconds, faster than the old kernel's 543. The cause they found: the
  kernel was compiled for subgroup size 32 on Alchemist cards and ran out of registers. PR #33913
  (disable the kernel on Alchemist, draft, approved 2026-11-06, last activity 2026-11-10, not
  merged) is the fallback its author now calls unnecessary. Neither is in 1.32.0 or in any npm
  build. Measured 2026-11-15 on 1.33.0-dev.20261112: unchanged, 3.61 s per audio minute, 2.61 with
  NCHW, 2.45 on 1.29.0.
- PR microsoft/onnxruntime#32148 (made `enableZeroBuffer` an environment option, not reachable from
  Node.js as written) was closed without merging on 2026-11-17: its author wants to rework the
  environment-option design for several GPUs first and "will revisit this pr" later. So nothing
  offers a way to switch the zero fill off any more, released or pending; #33855 can only be fixed
  upstream in the allocator itself.

## Upstream support we wait for -- check it together with the bugs above

- **Cohere Transcribe 2 and 2 Nano** (`CohereLabs/cohere-transcribe-2.0`, `-2.0-nano`; released
  2026-12-07, Apache-2.0), the successors of `cohere-transcribe-03-2026`. Not offered yet:
  Transformers.js has no class for their model type `cohere_asr_v2` (4.3.2 and 4.4.0-next.1) and
  `onnx-community` has no export; third-party exports are not used. huggingface/transformers.js#1995
  (open since 2026-12-08, 30 files) adds the class. Check: `gh pr view 1995 --repo
  huggingface/transformers.js`, `npm view @huggingface/transformers dist-tags`,
  https://huggingface.co/onnx-community?search=cohere. Once a released Transformers.js loads them
  and an `onnx-community` export exists: add both, measure them against 03-2026 on the owner's
  GPU and CPU, then retire 03-2026 by the roster pattern ("Local roster changes" below). Detail:
  `docs/ROADMAP.md`. Last checked: 2026-12-08.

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

## Runtime stack

- Python 3.12, PySide6 UI/tray/overlay
- Win32 RegisterHotKey + SendInput (Windows 11 only; Linux/WSL for dev tooling)
- sounddevice for mic capture
- faster-whisper (CTranslate2) for local transcription
- ONNX Runtime GenAI for Nemotron 3.5 cache-aware local streaming
- onnx-asr (pure Python) for NVIDIA Parakeet TDT and FluidVoice's
  Fluid Speech Pro, CPU only
- numpy + ONNX Runtime (CPU provider) + `tokenizers` for IBM Granite Speech 5.0
  470M TurboCTC (INT8, multilingual, batch only)
- Remote providers: AssemblyAI (SDK batch AssemblyAI-STT-3.7 + STT-3.7-Realtime),
  OpenAI (REST API), Groq (SDK), Deepgram (REST + WebSocket),
  ElevenLabs (REST batch + Scribe v3 Live WebSocket streaming), Azure LLM Speech / MAI-Transcribe (REST, batch-only),
  Fun-ASR / Alibaba (DashScope WebSocket, batch-only),
  Speechmatics (REST batch jobs, polled; EU/US/AU regions),
  Mistral Voxtral (REST, batch-only),
  Meta Muse Voice Transcribe (REST, batch-only),
  Soniox (REST batch jobs, polled, and a realtime WebSocket; US/EU/JP/IN regions),
  OpenRouter transcription endpoint (REST, batch-only),
  Google Gemini 3.5 Transcribe (Interactions REST API, batch-only),
  Custom endpoint (any OpenAI-compatible REST API, batch-only)
- keyring for secret storage
- comtypes for MMDevice audio endpoint change notifications (Windows)

## Architecture

### Module responsibilities

| Module | Purpose |
| ------ | ------- |
| `config.py` | All tunables/constants; `MODEL_REPO_MAP` (single source of truth) |
| `controller.py` | Main orchestrator/state machine; hotkey, audio, transcriber, overlay, inserter, history, preload |
| `streaming_text.py` | Pure streaming text normalization, locked-prefix, live-tail, and finalization logic |
| `audio_capture.py` | sounddevice mic recording + VAD auto-stop + streaming chunk callback; `WarmMicrophoneStream` with deferred restart/close and device-keyed attach; a stall-sized input buffer, the stop's backlog wait and the per-recording `audio_capture_stats` line |
| `audio_devices.py` | Input-device inventory and name→index resolution (WASAPI-first); the microphone picker choices both pickers offer; PortAudio re-enumeration guarded by a shared open-lock plus live-stream registry |
| `audio_device_listener.py` | Event-driven MMDevice endpoint notifications (default capture switch, hot-plug) via a comtypes `IMMNotificationClient`; output endpoints, told apart by a data-flow lookup on its own thread, never start a refresh; inert without COM |
| `local_runtime_support.py` | Which local runtimes this environment can run (`unavailable_reason(model)`): on Windows ARM64 CTranslate2 is absent, so faster-whisper models are marked, never downloaded and refuse to transcribe with the reason; `expected_device(model, target)`, the device a case will run on when known before loading (benchmark case list) |
| `transcriber/local_faster_whisper.py` | Batch via faster-whisper (Whisper does not stream); `find_cached_models`; `preload_model`; cooperative batch cancel via `set_cancel_check` |
| `transcriber/local_nemotron.py` | Batch + true cache-aware streaming for Nemotron 3.5 INT4 via ONNX Runtime GenAI |
| `transcriber/local_onnx_asr.py` | Batch-only NeMo-family models (Parakeet TDT, Fluid Speech Pro) via the pure-Python `onnx-asr` runtime; CPU only, no Node.js; mid-run cancel via ONNX Runtime `RunOptions.terminate`; also home of the WAV reader, the abort handle and `resolve_or_download_onnx_model`, which the Granite CTC runtime shares |
| `transcriber/local_granite_ctc.py` | Batch-only IBM Granite Speech 5.0 470M TurboCTC: numpy log-mel features, the INT8 CTC graph on ONNX Runtime's CPU provider, greedy CTC and `tokenizers` decode; seven languages detected by the model (Auto only), passes of at most 180 s, mid-run cancel via `RunOptions.terminate` |
| `transcriber/_pcm_audio.py` | The quiet-point splitter (Granite CTC passes, remote batch parts) and the 16-bit mono WAV encoder |
| `transcriber/_audio_decode.py` | PyAV decoding and the one resampler: every import format (and a PCM WAV not at 16 kHz for Granite CTC, Nemotron and Meta) is decoded to mono float32 at the target rate with PyAV's filtered `AudioResampler`; also the Node runner's normalized WAV |
| `transcriber/_audio_parts.py` | Sends a remote batch recording past its engine's limit (`config.remote_batch_part_limit`) as consecutive WAV parts through the provider's own single-request code (OpenAI, Groq, Azure) |
| `transcriber/local_webgpu_asr.py` | Shared local ONNX inventory/download helpers plus the batch-only Cohere/Granite Node.js runtime (supported daily-use GPU models); cancel kills the child |
| `transcriber/_node_packages.py` | A source checkout's `node_modules` kept in step with `package-lock.json` before the first runner start: drift check against npm's record, staged `npm ci` and swap, never while a runner child of any process holds its presence lock; a failure of npm waits 24 h for the same lock (`app_paths.node_packages_back_off_path`) |
| `transcriber/assemblyai_provider.py` | Batch + streaming via AssemblyAI SDK |
| `transcriber/openai_provider.py` | Batch via OpenAI API |
| `transcriber/groq_provider.py` | Batch via Groq SDK |
| `transcriber/deepgram_provider.py` | Batch via REST + streaming via WebSocket |
| `transcriber/elevenlabs_provider.py` | Batch via ElevenLabs REST API; streaming delegated to `elevenlabs_realtime.py` |
| `transcriber/elevenlabs_realtime.py` | One Scribe v3 Live WebSocket session per dictation: `session_started` handshake, base64 PCM chunks, VAD commits, bounded stop with a final commit |
| `transcriber/azure_provider.py` | Batch via Azure LLM Speech fast-transcription REST (enhanced mode / MAI-Transcribe); needs endpoint + key |
| `transcriber/funasr_provider.py` | Batch via Alibaba Fun-ASR over the DashScope realtime WebSocket (key-only) |
| `transcriber/speechmatics_provider.py` | Batch via Speechmatics' job API: upload, poll, fetch the text transcript; Melia 1 (default, Auto), Enhanced; region `eu1`/`us1`/`au1` |
| `transcriber/mistral_provider.py` | Batch via Mistral's `/v1/audio/transcriptions` (Voxtral Transcribe 3); custom vocabulary as `context_bias` |
| `transcriber/meta_provider.py` | Batch via Meta's `/v1/asr/transcribe` (Muse Voice Transcribe): a JSON `request` part (`languageBias`, `keywords`) and a WAV `audio` part; imports converted to 16 kHz mono |
| `transcriber/openrouter_provider.py` | Batch via OpenRouter's `/audio/transcriptions`: `CustomEndpointTranscriber` with a fixed base URL, transcription style only, its own key, model list from `/models?output_modalities=transcription`, key check through `GET /key` |
| `transcriber/soniox_stream.py` | One Soniox realtime session: WebSocket with the key in the handshake header, a start message, a sender thread (audio, keepalive), final tokens kept and the provisional tail replaced, bounded wait for `finished` at stop |
| `transcriber/soniox_provider.py` | Batch via Soniox's async API: upload a file, create a transcription, poll, fetch the text, then delete both; custom vocabulary as `context.terms`; region `us`/`eu`/`jp`/`in` |
| `transcriber/gemini_provider.py` | Batch via Google's Interactions API (`gemini-3.5-transcribe`): the WAV inline as base64 in one JSON request, `store: false`, `verbatim` mode, BCP-47 language code, custom vocabulary as `custom_vocabulary` (1,000 terms); key in `x-goog-api-key`, key check through the model list |
| `transcriber/model_listing.py` | `list_engine_models`: one vendor's speech-to-text model list for Settings' Refresh and the release check (Groq, OpenAI, Deepgram, Mistral, Meta, Soniox), bounded, key redacted, only when asked |
| `transcriber/_job_poll.py` | Bounded polling of a remote batch job (`poll_job`) and retried result fetch (`fetch_with_retries`): total budget, shutdown flag, job id in every error |
| `transcriber/custom_endpoint_provider.py` | Batch via a bring-your-own OpenAI-compatible endpoint: `/audio/transcriptions` or chat completions with audio input, static key or a key command, `/models` listing |
| `process_tree.py` | `run_bounded` (a subprocess with a hard timeout that kills the whole process tree -- a job object on Windows -- and returns once the child exited even if a grandchild holds its pipes) and `kill_process_tree`, shared by the custom endpoint's key command and the benchmark worker |
| `transcriber/factory.py` | Creates transcriber from settings; routes engine to provider |
| `text_inserter.py` | Clipboard-safe paste: save > set > paste > restore with contention guard; reports each restoring paste's read receipt once |
| `clipboard_owner.py` | Message-only clipboard owner window on its own thread: the transcript is announced (delayed rendering) and the request for it is the paste's read receipt (`read` / `unread` / `unknown`); refuses clipboard sync programs that are not the target |
| `clipboard_copy.py` | `copy_text`: the one way the app copies text outside a paste (Copy buttons, tray, copy-on-error); written through the clipboard backend, never through `QClipboard` from Python (a test scans the package for it) |
| `own_window_focus.py` | Whether a window of this app would take a pasted transcript (only an editable text widget), asked before the clipboard is touched |
| `overlay_ui.py` | Always-on-top frameless overlay with state colors, controls, microphone menu and opacity slider in the footer, transcription queue panel |
| `settings_dialog.py` | Facade: composes the `SettingsDialog` from tab mixins and keeps dialog lifecycle/shared-UI code; re-exports the module API |
| `settings_dialog_helpers.py` | Shared settings-dialog widgets, constants, and pure helpers (hotkey conversion, benchmark labels) |
| `settings_dialog_general.py` | Transcription tab: engine/model/language/mode selection and text-insertion mixin (owns `model_combo` for local models and `remote_model_combo` for remote models, unified in one stacked "Model" row) |
| `settings_dialog_hotkeys.py` | Hotkeys & Display tab: the four global hotkeys, overlay corner, and tray middle-click toggle mixin (split from the Transcription tab) |
| `settings_dialog_audio.py` | Audio tab: microphone picker, warm stream, VAD, silence gate, start/completion tones, and recordings retention mixin (split from the Transcription tab) |
| `settings_dialog_local.py` | Models tab: local-model management mixin (inventory, scan, download queue, delete; model selection lives on the Transcription tab) plus the "Local runtime" group (ONNX Device, Keep ONNX model loaded) |
| `settings_dialog_benchmark.py` | Benchmark tab (history + results + live status) plus the pop-out Run Benchmark window (model selection, options, run controls) mixin |
| `settings_dialog_remote.py` | Providers tab: one compact row per cloud provider (key, Test, Remove, last-test mark, key-source badge) with region and Azure endpoint sub-rows, the custom endpoint group, the shared connection-test line, key storage |
| `settings_dialog_history.py` | History tab: transcript list, edit, copy, delete, retained-audio reveal/retranscription mixin |
| `settings_dialog_import.py` | Import Audio tab and recordings-directory helpers mixin |
| `settings_dialog_persistence.py` | Settings load/populate/build/save and key persistence mixin |
| `settings_dialog_unsaved.py` | Unsaved-changes tracking: a fingerprint of the settings inputs, the Save button's enabled state and the Save / Discard / Cancel prompt on close |
| `settings_store.py` | JSON settings persistence (`%APPDATA%\stt_app\settings.json`) |
| `persistence.py` | Atomic file writes, strict JSON booleans, recovery helpers, and shared path-scoped locks |
| `csv_safety.py` | Spreadsheet-formula neutralization for user-controlled CSV cells |
| `benchmark_history.py` | Persistent benchmark run history (JSON) with export |
| `transcript_diff.py` | Pure (no Qt) word comparison of two transcripts: words ignoring case and punctuation (or exact), `SequenceMatcher(autojunk=False)` alignment, the character ranges to mark and the differing-word count |
| `benchmark_transcript_compare.py` | The Compare transcripts window: the Transcripts tab's ticked runs side by side with baseline, highlight and exact-comparison controls; a copy leaves the `[−N]` markers out |
| `ui_feedback.py` | Shared Qt button feedback styles, stable feedback widths, scroll restoration helpers |
| `dialog_style.py` | Shared message-box/dialog colours plus the app-wide filter that makes error text selectable |
| `local_model_inventory_store.py` | Persistent cache of last-known local model inventories keyed by `model_dir` |
| `local_model_download.py` | Cancellable source/packaged worker-process launcher for local model downloads |
| `model_download_coordinator.py` | The single download slot; serializes every download path — in-process and, via `file_lock`, across processes |
| `file_lock.py` | OS-level cross-process advisory lock (`msvcrt.locking` / `fcntl.flock`) that makes the download slot hold across every process of one Windows user; `is_lock_held` tells whether a lock's owner is alive (Node runner presence) |
| `model_download_progress.py` | Shared approximate model download percent and transfer-rate calculation |
| `local_model_download_worker.py` | Subprocess entry point that downloads one model |
| `local_model_scan.py` | Local model inventory scan shared by the app and its worker |
| `local_model_scan_worker.py` | Subprocess entry point for the inventory scan |
| `secret_store.py` | keyring wrapper for API keys with optional insecure plain-text fallback for restricted environments |
| `provider_connection_test_store.py` | Persistent last-known remote-provider connection test status keyed by provider |
| `update_checker.py` | GitHub Releases update check and version comparison helpers |
| `update_ui.py` | Shared Qt dialogs/actions for presenting update-check results |
| `update_installer.py` | Verified download and launch of a release installer |
| `dependency_check.py` | A source checkout's installed packages against `requirements-win.txt` at start: one WARNING and one tray notice naming `uv sync` or `pip install -r`; installs nothing |
| `transcript_history.py` | Persistent transcript history store (JSON) with import/export |
| `history_dialog.py` | History dialog with table view, copy, export/import, clear, limit control, per-entry audio reveal and retranscription, recordings-folder shortcut |
| `transcript_edit_dialog.py` | Edit one history entry's transcript |
| `history_ui_actions.py` | Shared export/import/clear flows and stored-count label formatting for the History dialog and Settings History tab |
| `history_audio.py` | Shared history-entry-to-audio resolution plus file-manager reveal/open helpers for both history views |
| `retranscribe_dialog.py` | Compact language-only retranscription of one history entry's retained audio |
| `app_paths.py` | Centralized app data/config path helpers |
| `last_recording_store.py` | Managed last-recording state (path, status, recovery, the language it was made in) for Retry and Import |
| `unfinished_recordings.py` | Recordings a quit left untranscribed: a directory of WAV files named by time, recording id and language, no index |
| `unfinished_recordings_dialog.py` | Startup notice listing those recordings: transcribe all/selected into history, show in folder, delete, keep files |
| `quit_dialog.py` | The tray's Quit: quits at once, or asks (wait and insert / quit now / don't quit) while work is pending |
| `app_icon.py` | Shared app icon path/loader for the app, tray, and dialog window icons |
| `gui_thread.py` | `GuiThreadReporter`: a worker thread's reports run on the GUI thread through one app-owned dispatcher, only while the receiver still exists; a worker must never hold a widget |
| `logger.py` | Application logging setup and diagnostics text; `crash.log` (faulthandler for the process lifetime, quit and end marks, previous-session report at start), the uncaught-exception hooks and Qt's message handler |
| `ssl_utils.py` | System trust store injection and CA bundle resolution |
| `vad.py` | Energy-based voice activity detection with configurable threshold |
| `silero_vad.py` | Silero VAD v6 speech check (the graph faster-whisper ships, ONNX Runtime CPU, one thread, built on a background thread with a 60 s retry after a failed load): `check_speech_*` for the batch silence gate (one scan each: `measure_speech_pcm16`); `None` = unmeasured, never gates |
| `window_focus.py` | Win32 foreground/focus/caret window tracking for text insertion |
| `paste_target_check.py` | Report-only check after a paste whether the focus showed a caret (Win32 caret, MSAA `OBJID_CARET` in Chromium windows) on one MTA worker thread; "not a text field" makes the controller report the paste as doubtful |
| `raw_mouse_input.py` | Mouse raw input (`RIDEV_INPUTSINK`) delivered as `WM_INPUT` to one window: registration, removal and the button-press test; the floating overlay's watch for a click into the active window |
| `win_tray_icon.py` | Hand-registered Windows notification icon (`Shell_NotifyIcon` + native menu) with a `QSystemTrayIcon` fallback |
| `hotkey.py` | Global hotkey registration via Win32 RegisterHotKey |
| `benchmark_environment.py` | Best-effort benchmark system metadata, Windows power settings, and `CpuClockMonitor` (effective CPU clock per case from the PDH counter) |
| `local_benchmark.py` | Pure benchmark runner (`run_benchmark_cases`) + result models; used by the CLI and the out-of-process worker |
| `benchmark_worker.py` | Subprocess entry point: runs `run_benchmark_cases` and streams progress/case/done events as prefixed JSON lines |
| `benchmark_process.py` | Launches/streams the benchmark worker; re-exports `run_benchmark_cases` (same signature) for the settings dialog so the UI never freezes |
| `transcriber/_http_utils.py` | Safe multipart construction, audio MIME inference, HTTP error detail and the JSON transcript reader (`transcript_from_json`, `is_markup_page`) shared by REST providers |
| `scripts/import_model.py` | Import manually downloaded models; validates for Git LFS pointers |
| `scripts/download_model.py` | Automated model download for offline/corporate use |
| `transcriber/pinned_model_download.py` | Shared local model download: stage and verify Hugging Face files, fall back to verified ModelScope copies, and report pinned file bytes and network bytes |
| `scripts/pinned_model_files.py` | Prints `config.PINNED_MODEL_FILES` from the Hub (size, SHA-256 per file at the pinned commit); `--check` against the table, `--mirrors` against every ModelScope copy |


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
- **OpenAI** offers `gpt-transcribe` only; `whisper-1`, `gpt-4o-transcribe` and
  `gpt-4o-mini-transcribe` (removed by OpenAI 2027-02-26) are retired and moved.
- **Azure LLM Speech** needs two settings: `azure_endpoint` (per-resource, e.g.
  `https://<resource>.cognitiveservices.azure.com`) and the `azure` key in the
  secret store. The only model is `mai-transcribe-2`
  (1.5 and the deprecated 1 are retired and moved). "Azure LLM
  Speech" is the service and MAI-Transcribe the model behind it: one engine,
  not two.
- **Fun-ASR (Alibaba)** is key-only (`funasr` key, Singapore-region DashScope),
  driven over the realtime WebSocket in batch mode. It covers 30 languages,
  German included (vendor docs read 2026-11-24; unverified live).
- **Speechmatics** (`speechmatics`): `speechmatics_model` `melia-1`
  (default; the only one with Auto), `enhanced` (`standard` is retired and
  moves to Melia 1); `speechmatics_region` `eu1` (default), `us1`, `au1`.
- **Mistral** (`mistral`): `voxtral-mini-transcribe-3-0` (default) or
  `voxtral-small-transcribe-3`, no region choice.
- **Meta** (`meta`): `muse-voice-transcribe-1.0` only, key-only, no region;
  WAV audio only, parts of at most 590 s (`docs/agents/remote-providers.md`).
- **OpenRouter** (`openrouter`): fixed base URL `https://openrouter.ai/api/v1`,
  transcription style only, own key, model free text (default `openai/gpt-transcribe`)
  with a Refresh list (`openrouter_models`, `listed_models`); parts of at most 300 s
  (`docs/agents/remote-providers.md`). The custom endpoint stays free for another service.
- **Soniox** (`soniox`): key-only; `stt-async-v6` for batch (`soniox_model`, the
  only one), `stt-rt-v6` fixed for streaming. A batch job is upload, create,
  poll, fetch, then both objects are deleted (kept when the wait gave up);
  `soniox_region` `us` (default), `eu`, `jp`, `in`, picked inside the Soniox row
  (`docs/agents/remote-providers.md`; unverified live).
- **Google Gemini** (`gemini`): `gemini-3.5-transcribe` only, key-only, no region,
  no Refresh (Google's model list marks no transcription model); sent with
  `store: false` and `verbatim` mode; parts of at most 1,800 s
  (`docs/agents/remote-providers.md`). The free tier's audio feeds Google's
  products outside the EEA, Switzerland and the UK; the dialog says so.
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
  kept and sent as typed with the default model's request shape and never
  moved; Refresh lists the vendor's models where one is documented
  (`config.REMOTE_MODEL_LIST_ENGINES`, saved as `discovered_models`) and
  never selects one (`docs/agents/remote-providers.md`).
- **Custom endpoint** (`custom`): base URL, free-text model, API style
  (`transcriptions` or `chat`) and an optional key command that prints a
  short-lived Bearer token; the `custom` key is the static fallback.
- All engine/model constants defined in `config.py`

## Tests

- Preferred on Windows: `.venv\Scripts\pytest.exe` -- **without `-q`**.
  `pyproject.toml` already sets `addopts = "-q"`, so passing it again is
  `-qq`, and `-qq` suppresses the final `N passed in Xs` line entirely. That
  is what every run in this repository did until 2026-08-28: a green run
  printed dots and `[100%]` and no count, so a run that collected three tests
  was indistinguishable from one that collected the whole suite, and "the
  suite is green" rested on an exit code alone. Measured on one module: 59
  dots and nothing with the extra `-q`, `59 passed in 0.26s` without it. The
  full suite on 2026-08-28 was `1831 passed, 1 skipped in 102.08s`.
- Alternate when the environment supports it: `uv run python -m pytest` or `python -m pytest`
- Note: the project uses a uv-managed Windows `.venv`; `pytest.exe` may be available even when `python -m pytest` or `python -m pip` is not.
- Always bound a run with a hard wall-clock limit (`timeout <secs> ...`), and
  never start a second suite while one is running: Qt suites open real windows
  on one desktop. `pyproject.toml` sets `faulthandler_timeout = 600`, so a test
  still running after ten minutes gets every thread's traceback written to the
  log (it is not killed); pass `-o faulthandler_timeout=<secs>` for a shorter
  one.
- Do **not** substitute `QT_QPA_PLATFORM=offscreen` for the commands above. It
  shifts widget metrics by 1-4 px and makes the two pixel-exact layout tests
  (`test_overlay_record_button_indicator_stays_centered_in_both_states`,
  `test_bottom_status_does_not_move_the_save_and_close_buttons`) fail. Failures
  from an offscreen run are artifacts, not repository problems.
- Detailed test rules (autouse fixtures, CI-runner assumptions, release
  workflow and the `scripts/release_check_*.py` contract) are in
  `docs/agents/testing.md`; read it before adding a fixture, a layout test or a
  release check.

## Known limitations

Accepted defects are recorded in `docs/agents/known-limitations.md`.
