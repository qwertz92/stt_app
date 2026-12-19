# Audio capture and devices: design decisions

Binding project rules, condensed from the entries moved out of `AGENTS.md` on
2026-09-30. Read this file before changing `audio_capture.py`,
`audio_devices.py`, `audio_device_listener.py`, the warm stream and the
silence gate. Entries keep their order, so "the entry above/below" refers to
this file; "Known limitations" is `docs/agents/known-limitations.md`.
Measurements, forced schedules and history are in `docs/learning-log.md` and
git history.

Verbatim pre-condensation text: `git show e608f86:docs/agents/audio-capture.md` (original AGENTS.md: `df2642a`).

- **On confirmed Quit, save the captured audio before native teardown.**
  `AudioCapture.seal_for_shutdown` stops accepting blocks. The controller
  saves buffered WAVs without waiting for backlog, before restoring the
  clipboard. `shutdown` then stops the capture and closes the warm microphone.
  The recovery WAV remains available if clipboard restore or native close
  outlasts the quit watchdog.
- **Warm microphone stream (`keep_microphone_warm`, default off)**: one shared
  PortAudio stream (`WarmMicrophoneStream`) stays open and recordings attach
  as consumers, so capture start is instant on EDR/GPO-hooked stacks where an
  open takes seconds. The controller owns its lifecycle; a capture falls back
  to a cold stream when it is not running. `recording_start_timing` warns
  at `RECORDING_START_SLOW_MS` (500 ms) for a slow open and, since
  2026-10-23, for a record-hotkey press that waited that long for the
  running capture: `press_to_handle_ms` (the press's `MSG.time` to the start
  of its handling, i.e. the press queued behind other Qt work) and
  `press_to_capture_ms` (to the capture running; `n/a` for a start from the
  tray, the overlay or a queued toggle). A warm stream drops every block
  until the attach, so speech in that span is not recorded, warm or cold;
  without the figure a slow Qt thread looked like a healthy start. Warm
  opening happens outside the state lock; callbacks are
  generation-scoped (a retained one cannot feed the next recording); cleanup
  always attempts `close()` even when `stop()` fails. The ready-to-speak text
  waits until the microphone is known to deliver
  (`AudioCapture.is_delivering_audio`, 2026-10-23): a block has arrived for
  this capture, or the warm stream called back within
  `AUDIO_STEADY_MAX_GAP_BLOCKS` (2.5) block lengths before the attach. Until
  then the overlay stays "Starting" and the capture's first block
  (`first_audio_callback`, called outside the capture's lock, ->
  `capture_audio_started` -> `_on_capture_audio_started`) paints it.
  `capture.start()` returning proved nothing: a cold stream's first block
  came 103-175 ms later on HomeBase, a late device or a starved callback
  thread sends nothing for seconds, and a warm stream silent at the attach is
  stalled or dead. A streaming session is published before `start()` so a
  first callback inside it is kept.
  A refused warm-open helper is logged and settings initialization continues
  through hotkey registration. The microphone opens on demand until the next
  successful warm open. A settings reload can retry the idle warm stream.
- **Device selection and changes**:
  - `input_device_name` (empty = default) resolves to an index only at open
    (`audio_devices.resolve_input_device`); a missing selected microphone
    fails the recording -- never record from another device. Devices sharing
    a name are listed as `Name`, `Name (#2)`, `Name (#3)` in PortAudio's
    enumeration order (`_distinct_name`; the first keeps the plain name so
    old selections still resolve). An earlier assigned label can match a
    later device's native name. The later device then gets its own unique
    label. Changing this order would redirect an already saved selection.
    The numbers follow enumeration order, which Windows does not keep: after
    a reboot or a replug the twins can swap. A stored `Name (#k)` that no
    longer exists resolves to the remaining `Name` device and logs
    `audio_input_twin_fallback` (an exact listed label wins), so
    recording continues on the same model instead of failing. Windows usually
    makes endpoint names unique itself, so this is for the rare twin.
  - **Every `sd.InputStream` open passes
    `audio_devices.input_stream_extra_settings(device_index)`**
    (`WasapiSettings(auto_convert=True)`): WASAPI shared mode rejects 16 kHz
    with paInvalidSampleRate (-9997) on a 48 kHz endpoint.
  - `audio_devices.try_refresh_input_devices` re-initializes PortAudio; an
    open-lock plus live-stream registry refuses it while any stream is open.
    If termination succeeds but initialization fails, the next refresh
    retries initialization directly. PortAudio cannot terminate twice at
    initialization count zero.
  - `audio_device_listener.py` (comtypes `IMMNotificationClient`, no polling)
    triggers the coalesced close-idle / re-enumerate / reopen; during a
    recording it defers to stop/abort. Without COM: Settings "Refresh" and
    the watchdog self-heal.
  - A Windows default-input notification immediately makes an earlier warm
    default open ineligible for new recordings, including an open still
    finishing when the notification arrives. The listener publishes a new
    epoch before it queues the Qt slot. A notification during the blocking
    start tone therefore takes effect before the warm attach. Publishing
    the epoch does not wait on the warm stream's lock or call PortAudio.
    The existing capture keeps its stream. A new capture during the settle
    window opens cold through the Windows default sound mapper. A named
    microphone is still eligible.
    If the settle timer fires during a start that then fails, the controller
    schedules the deferred refresh as soon as that start returns.
  - **Only capture endpoints start that refresh.** A default-device change
    refreshes only for `eCapture` (the callback's `flow`); an endpoint
    added, removed or changing state is looked up (`GetDevice`, then
    `IMMEndpoint::GetDataFlow`). An `eRender` one, and a new default output,
    is reported as kind `output` (logged at DEBUG `audio_device_change_output
    event=... endpoint=...` for the former). A monitor, HDMI/DisplayPort
    audio, a dock or headphones used to close the idle warm microphone for
    nothing: 114-190 ms not running and 246-323 ms without a block per
    refresh on HomeBase (a slow machine is not measured), after the 600 ms
    settle -- a hotkey press in that window started cold.
  - **An `output` event pushes a pending refresh back but never starts
    one** (`_on_audio_devices_changed`): every added/removed/state event
    used to restart the settle timer, so a burst changing both sides
    (assumed, not measured: a Bluetooth headset switching profiles) was
    refreshed once, after the whole burst. A flapping output keeps pushing
    a pending refresh back, as it did before.
  - **A flow that cannot be read counts as capture** (a missed refresh hides
    a hot-plugged microphone; an extra one costs one reopen), logged
    `audio_device_change_flow_unknown event=... endpoint=...`. A deleted
    endpoint (a virtual or unpaired device) may no longer be found when its
    removal arrives, so flows read earlier in the session are kept per
    endpoint ID; a deleted output with no earlier event this session still
    refreshes once (not verified whether Windows always sends a state
    change first).
  - **The lookup runs on the listener's own thread, never in the callback**
    (`_EndpointLookup`): Microsoft's callback rules forbid blocking and
    releasing the last reference to an MMDevice object, and the callback
    thread's COM state is not ours. The callback only puts the ID on a
    `SimpleQueue`; the thread enters its own MTA, keeps one enumerator
    (replaced after a failed lookup, a precaution against a stale one) and
    is ended by `stop()` after unregistering (bounded 1 s, then
    `audio_endpoint_lookup_busy`). A lookup costs about 0.08 ms. No render
    event is needed by anything else: the tones are `winsound`, not
    PortAudio, and the pickers list inputs only.
  - `request_restart` / `request_close` defer while a consumer is attached.
  - **`attach` checks `opened_device_key` inside `attach`, under the lock
    that publishes the stream**; `expected_device_key` is required and the
    default is `SYSTEM_DEFAULT_INPUT_DEVICE` (""), not `None`.
- **`close_if_idle` waits for any open or close in flight, then closes the
  stream itself; only an attached consumer makes it answer False.** Its caller
  `_refresh_audio_devices_worker` then runs `try_refresh_input_devices`, which
  refuses while a stream is registered (retried only at the next stop). A
  stream is registered with `_stream` None during an open (`_starting`,
  holding `portaudio_guard()`) and during a helper's close
  (`request_restart`, `request_close`, deferred `detach` -- routine).
  - It bumps the generation **before** waiting on a `Condition` for
    `_starting` / `_closes_in_flight` (bounded by `_CLOSE_WAIT_S`), so a
    helper's `ensure_started(generation=...)` is refused; a timeout answers
    False and logs `warm_microphone_stream_busy`. It clears
    `_pending_restart` with the bump.
  - It closes via `_close_retiring` inside `_closes_in_flight`, re-reads
    `_stream` after each close, and answers True only with nothing in flight
    after its own closes. `_CLOSE_WAIT_S` bounds waits on *other threads*;
    its own closes run to completion and re-arm the budget only when
    `_close_retiring` reports it closed something. A restart issued after the
    bump is closed by this call too, but at most `_MAX_OWN_CLOSES` (4) streams
    in all: past that it answers False and logs `warm_microphone_stream_busy
    restarts_after_close=N`, and the deferred refresh reopens (measured before
    the cap: 25 restarts kept it closing for 3.14 s against a 0.4 s budget).
  - **`close` also waits for a helper's close in flight**, bounded by
    `_CLOSE_JOIN_S` (2.5 s, not `_CLOSE_WAIT_S`: `shutdown()` calls it on the Qt
    thread), so the live-stream registry is clear when it returns; a wait that
    runs out logs `warm_microphone_stream_close_unfinished`.
- **A retired stream stays reachable until closed** (`_retiring`, drained by
  `_close_retiring`, first comer closes; a superseded open's stream too).
  `_spawn_or_run` closes on the calling thread when no helper can start and
  never reopens there (a raising `Thread.start` in `detach` lost a whole
  recording). `close` drains `_retiring` and bumps the generation, cancelling
  a helper's reopen.
- **A microphone change saved during a warm open restarts it only if the
  device differs** (`WarmMicrophoneStream.is_opening`, `opening_device_key`
  = selected key while `_starting`): otherwise the open finished on the old
  device and `attach` refused it all session. `opening_device_key` comes from
  `selected_key_provider` before the device is resolved; the controller reads
  `device_state()` (one lock hold). Tested with the real stream in
  `tests/test_controller_audio_devices.py`.
- **`AudioCapture.start()` re-arms `_callback_failed`** (log once per
  capture). A first-callback watchdog timeout on a warm capture restarts the
  warm stream.
- A warm stream that PortAudio already reports inactive refuses attachment.
  The capture opens cold, and the warm stream retries after the cold stop
  or a failed cold open. If the warm reopen also fails, the next successful
  cold stop retries it while the warm stream is idle. Device refresh and
  shutdown own their subsequent open decision.
- **Cancel during recording start belongs to the new recording.** The
  start's Qt event drain can dispatch Cancel while the microphone has not
  opened and an earlier transcription is still pending. The controller
  latches the request, skips opening the microphone, and leaves the earlier
  work alone. If startup has already published a capture, the controller
  cancels that capture as soon as the startup unwinds.
- **A warm open queues behind the device refresh**:
  - **`ensure_started` takes the PortAudio guard before its gate** (opens on
    the fresh list).
  - **The refresh worker must not hold the guard across the close**: a cold
    start takes it on the Qt thread and hung the UI for the close (`d5e4f2a`).
  - **The worker runs a second `close_if_idle` + re-enumeration round, not
    gated on `is_running`**: the save's retry and the worker's reopen carry no
    generation, and `_stream` is None in exactly the in-flight states.
  - Workers serialize on `_audio_device_refresh_lock`.
  - **`_pending_audio_device_refresh` is discharged by the worker as it
    starts and re-armed by its refusals** (cleared by
    `_maybe_resume_pending_audio_device_refresh` too). A worker whose
    `Thread.start` raises re-arms and logs it. If the recording released the
    microphone during a refresh that later refused, the worker asks Qt to
    check for a retry, covering a refusal published after the stop's check.
    A live streaming provider failure that stops the capture counts as a
    release even if it produces no text. A failure with no intervening
    recording release waits for another trigger.
  - **`close` is terminal** (`_closed`, checked in the gate under the lock),
    or an open parked behind the guard opened an unreferenced microphone.
  - **`detach` does the restart bookkeeping under the hold that released the
    consumer** (`_restart_locked`, shared with `request_restart`).
- **Nothing may escape the PortAudio callback**: sounddevice catches only
  `CallbackStop`/`CallbackAbort`; anything else hits cffi `error=paAbort` and
  silently ends a cold stream. `_process_audio` wraps its body, logs once.
  **`_auto_stop_fired` is reset when the auto-stop `Thread(...).start()`
  raises**, so the next block retries.
- **Both microphone pickers offer `audio_devices.input_device_choices`**
  (2026-10-03): the Settings Audio combo and the overlay's microphone menu.
  The default entry names Windows' device
  (`audio_devices.system_default_input_name`), else "System default (follow
  Windows)".
- **A picker says "(device list unavailable)" when PortAudio did not
  answer**, "(not connected)" only when it did. The default name and
  inventory are read together under a nonblocking `portaudio_guard` so
  termination cannot invalidate a native device-info pointer during the
  read. A busy guard leaves the selection intact.
- **Every physical warm stream has a distinct callback identity.** Retiring
  a stream invalidates its callbacks even if the native stream is still
  closing. The attach captures the last callback time and input buffer
  size before exposing the new consumer. A burst arriving during attach
  cannot erase the backlog the stop must count.
- **The overlay's microphone menu writes the setting like the Lang menu**
  (2026-10-03, `controller.set_input_device_name`): saved straight to the
  store (a refusal reported through `_report_unsaved_overlay_setting`), then
  `_sync_warm_microphone_stream` retargets a warm stream on another device
  (deferred while attached, as for a settings save). Refused while a
  recording starts, runs or stops (`_capture_owns_the_microphone`, shared
  with the device-change deferral): the overlay disables the button while
  Listening, and this covers a menu left open when the hotkey started one.
  The controller refreshes the menu's choices on every settings load, when
  the menu is about to open (`microphone_menu_requested`) and after a
  successful re-enumeration (`audio_devices_refreshed`, emitted by the
  refresh worker, queued to the Qt thread), so the caption names today's
  default device. A Settings save does not undo an overlay pick: the
  dialog's combo is diffed against `_populated_settings`.
- **First audio callback watchdog** (two stages since 2026-10-10): a Qt timer
  armed at capture start. At `AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS` (2 s)
  with no block, a stream PortAudio does not report stopped
  (`AudioCapture.stream_is_active() is not False`) is starved, not dead: it
  logs `audio_capture_callback_slow` and re-arms up to
  `AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS` (12 s, below the input
  buffer, so a burst just before it still holds everything). The 2 s abort
  was the field report "a recording stops on its own right away and a red
  error appears" on a laptop at 100% CPU. A stream reported inactive aborts
  at once. An overlay that has not invited speech yet stays "Starting" and
  its detail becomes "No audio from the microphone yet. Wait for 'Speak
  now'." (2026-10-23; the overlay is 470x144 / 503x144 / 558x154 px at 9 /
  11.25 / 13.5 pt with either Starting text, measured); one that said
  "Speak now" (a warm stream delivering at the attach, stalled since) keeps
  it, as that stream's audio waits in the buffer. Until 2026-10-23 every
  start said "Speak now" here, on the grounds that the audio is buffered --
  true for a starved callback thread, false for a device that starts late
  or a stream that is dead but reported running. The abort
  keeps any bytes that reached the capture between the last callback check
  and `capture.stop(drain=False)`, in batch and streaming. Streaming uses
  the runtime failure path to save the recording for Retry and abort the
  provider without finalizing it. The retry slot changes only when this
  capture supplied audio. The persisted recording is marked failed by its
  own id, and the timeout offers Retry only for this capture's bytes.
  Snapshot diagnostics before stopping the capture.
- **Every microphone stream asks for a 20 s PortAudio input buffer**
  (`AUDIO_INPUT_BUFFER_S`, passed as `latency` by `_open_input_stream`, the
  one constructor both the cold capture and the warm stream use;
  2026-10-10). While the callback thread is not scheduled (CPU load, an
  endpoint scanner, the GIL held elsewhere) the device keeps capturing into
  this buffer, and what does not fit is lost. Measured on HomeBase with the
  callback blocked for 10 s: the device default ("high": 0.18 s MME, 0.01 s
  WASAPI) lost 10.1 s (MME) / 9.9 s (WASAPI -- with no overflow flag at
  all); 12 s lost nothing. Unstalled, "high" through 30 s gave identical
  frames and first-callback delays (110-175 ms) on all ten MME/WASAPI inputs
  there; MME open/start/close cost +4/+5/+8 ms at 20 s. A driver that
  refuses the buffer is reopened with its default (`audio_input_buffer_refused`).
  Consumers of the chunk callback must take a 20 s burst: Deepgram's send
  queue is sized for it (`docs/agents/streaming.md`); AssemblyAI's SDK queue
  and the local streaming queues are unbounded. The gap before such a burst
  (up to 12 s of no blocks) is bridged on Deepgram's socket by KeepAlive
  frames from its sender thread (`docs/agents/remote-providers.md`).
- **`stop` collects a backlog the callback thread still owes** (2026-10-10):
  stopping the stream discards what PortAudio buffered but has not delivered
  (measured: a stop 2 s in, during a 3 s stall, kept 1.1 s; with the wait,
  as much as an unstalled run). When the captured audio is behind the wall
  clock (since the warm attach, or since a cold `start()` returned) by more
  than `AUDIO_BACKLOG_TOLERANCE_S` + `AUDIO_BACKLOG_DRIFT_PER_S` x length,
  `stop` waits on `_audio_arrived` until the audio reaches the stop moment
  within one block, at most `AUDIO_STOP_DRAIN_MAX_S` (3 s, on the Qt thread)
  -- longer, up to the 12 s hard limit, while blocks keep coming (one
  within the last 2.5 block lengths, or the last second's audio at over
  1.25x real time, `AUDIO_STOP_DRAIN_CATCH_UP_RATE`; review round 2: under
  contention MME drains a burst at about 2x, under CPU load plus a busy
  Python thread it first sent seconds at only real time, and a loss not yet
  settled needs its steady second); on a stream PortAudio reports running,
  up to the 12 s hard limit counted from the stall's start (the last
  block), like the zero-block case below (review round 3 F2: a 10 s stall
  from 1 s in, stop at 4 s, gave up 3 s after the stop and kept 1.0 of
  4.0 s on the real MME and WASAPI microphone) -- or until PortAudio
  reports the stream stopped; blocks past the stop moment
  are refused (`_drain_cutoff_frames`). No "silent for a while" exit: a
  starved thread delivers nothing for seconds, then everything. A capture
  with zero blocks is waited for only while the first-callback watchdog would
  wait -- PortAudio reports the stream active and the 12 s hard limit has not
  passed -- and then until that limit (review F1: a 4-10 s start stall and a
  3.5 s dictation kept nothing, and streaming then finalized an empty stream
  as "No speech detected"). A streaming stop with no audio and no live text
  is now an Error ("No audio captured"), never a finalize. The frame count
  cannot place the stop moment after a permanent loss (stall longer than the
  buffer, a refused buffer, WASAPI's silent drop): the audio stays behind
  while the stream is back to real time, and every stop waited 3 s and kept
  ~3 s said after it (review F2, real MME microphone, 0.01 s buffer, 5 s
  stall). The **settled deficit** separates loss from backlog
  (`_CaptureTiming.settled_deficit_s`, review round 2): the deficit (audio
  the wall clock owes minus audio received) is measured once the last
  `AUDIO_STEADY_PACE_GAPS` (10) gaps between blocks spanned the audio they
  carried within 0.9-1.1, none longer than 2.5 blocks, and taken as loss
  (plus the stream's own latency) only **with evidence** (`_settle`): a
  lower deficit always (the stream caught up); a higher one after evidence
  since it last rose -- an input-overflow flag (MME raises one when it drops
  audio: the 0.01 s-buffer runs had `overflows=1`) or a gap between blocks
  of at least `AUDIO_BUFFER_EVIDENCE_RATIO` (0.85) of the buffer (review
  round 3 F1: WASAPI drops without the flag) -- otherwise only the part the
  buffer cannot hold (all of it when the 20 s buffer was refused --
  `_open_input_stream` reports 0.0).
  Pace alone is no evidence: on the real MME microphone under 16 CPU
  burners plus a busy Python thread, a 4 s stall was followed by 1-2 s of
  blocks at exactly real-time pace, the deficit flat at 4 s, before the
  backlog came as a burst (timeline probe, 4/4 runs); settled on pace, 4 of
  5 stops kept 1.0-1.1 of 3.0 s. PortAudio does not report the buffer it
  gave (`stream.latency` 0.100 s for every request on MME, 20.1 on
  WASAPI), and what it gives can be less than requested: WASAPI on the
  real HyperX microphone held about 18 s of the 20 s request (an 18 s stall
  lost 0.10 s, a 24 s stall 6.0 s, no flag; review round 3). So the buffer
  is relied on for 0.85 of what was requested (`effective_buffer_s`), which
  also caps the pre-attach audio counted towards a stop. Without the gap
  evidence a 24 s WASAPI stall never settled, and a stop at 29 s waited
  5.99 s and kept 6 s said after it. The stop waits only for the deficit beyond it,
  and its stop moment is the audio owed minus it; when the deficit settles
  during the wait (the stream caught up and runs on in real time), blocks
  taken past the new stop moment are dropped again
  (`_keep_first_frames_locked`). A single gap decides nothing: the first
  design ended the wait on one gap of 0.5-1.5 block lengths, and under CPU
  load or a busy Python thread a burst's blocks come 46-130 ms apart (31 ms
  idle, real MME microphone), so it refused the rest of the burst -- stall
  1-5 s, stop at 3 s: 1.1-1.7 s kept of 3.0 (5/5 runs); a 100 ms pause
  mid-burst kept 2.00 of 3.00 s. Judged over ten gaps, a device delivering
  blocks in pairs (gaps ~0 and ~200 ms, review P4) settles like any other
  (`test_a_device_delivering_blocks_in_pairs_settles_a_permanent_loss`).
  Cost: a stop within a second after a loss waits until it settles. For a warm capture the
  audio owed includes `warm_attach_gap` (`_CaptureTiming.pre_attach_s`): the
  burst of a stall spanning hotkey and stop carries the seconds before the
  attach too, and a cutoff counted from the attach refused the last ones
  before the stop (review F3: 4.0 of 5.0 s kept). The blocks the wait
  collects in streaming reach the transcriber: `stop_recording` keeps the
  capture in `_stopping_capture` across `capture.stop()`, which
  `_on_stream_audio_chunk` accepts. Publish that reference before clearing
  `_audio_capture` so a callback arriving during the handoff reaches the
  provider as well as the WAV. If a provider rejects a chunk during Stop,
  the callback records the cause before queuing its failure signal. Stop
  passes the collected WAV and any archive path to the streaming failure
  handler, which keeps the WAV for Retry, links any partial to its recording,
  and retires the queued signal. A healthy stream is behind
  by the first-callback delay plus one block (about 0.1-0.3 s), so its stop
  never waits (`test_stop_on_a_healthy_stream_neither_waits_nor_changes_the_audio`).
  A stop that will wait (`AudioCapture.backlog_wait_expected`, the same
  decision as the wait's) first paints "Processing" -- "Collecting the
  microphone's delayed audio..." -- with `OverlayUI.paint_now` (a direct
  repaint; `processEvents` would deliver queued signals such as a stream
  abort into the stop), and record-hotkey presses made during the wait are
  dropped (`docs/agents/windows-platform.md`; review round 2 P2: the overlay
  said "Speak now" through the wait, and a second press started a new
  recording once it ended).
  Only the user's stop (`stop_recording`) waits: a cancel, an abort
  (`_abort_streaming_session`, `_stop_active_capture`) and the quit call
  `stop(drain=False)` and keep what arrived -- for the canceled recording,
  the Retry slot or the unfinished store -- without holding the Qt thread
  (review round 2 P3).
- **`audio_capture_stats`, one line per recording** (logged by
  `AudioCapture.stop`; WARNING when the audio fell behind, a gap exceeded
  0.5 s or an overflow flag came): first-callback delay, callbacks, audio
  against wall seconds and the deficit (counting a warm burst's pre-attach
  audio, as the stop does), the settled deficit, longest gap, overflow and status
  counts, audio arrived by 1/2/3 s wall (`audio_by_1s_2s_3s`, about
  0.9/1.9/2.9 when healthy), the RMS level of each of the first three
  seconds of the recording (`level_dbfs_by_second`, by audio position;
  `zero` for a second of digital zeros only, which a driver inserts and a
  microphone never produces; `invalid` for one with a NaN or infinite
  sample, which must not raise inside `stop()` -- invalid samples become
  silence in the WAV; added 2026-10-23 so "my voice
  starts 2 s in" reads from the log: quiet seconds that arrived, against
  seconds that did not -- the deficit), `warm_attach_gap_ms` (time since
  the warm
  stream's previous callback at attach) and the stop's wait. The per-block
  "Audio stream status" warning is written once per recording: it runs on
  the PortAudio thread. A refused warm attach logs
  `warm_microphone_attach_refused reason=...` (the recording cold-opens).
  WASAPI never sets the overflow flag for a starved callback (measured), so
  the deficit and the gaps are the evidence, not `overflows`.
- **No pre-roll and no trim at a warm attach** (2026-10-10). PortAudio's
  per-block timestamps cannot place audio in time (MME reports 0, WASAPI
  times in the future, measured after a stall), so audio before the attach
  cannot be told from audio after it. A callback thread stalled across the
  hotkey therefore delivers the seconds since its last block, the part before
  the attach included; they are kept (cutting at the attach would also cut
  what was said between the hotkey and the attach) and `warm_attach_gap_ms` records
  it (`docs/agents/known-limitations.md`). The gap is the current stream's:
  `_last_callback_at` is cleared when a warm stream is retired or accepted
  (review round 2 P3: kept across a reopen, an attach before the new
  stream's first callback read a 60 s gap, counted 20 s of pre-attach audio
  towards the stop moment and kept up to 20 s said after the stop). A deliberate pre-roll is not
  added: on a healthy stream the warm path loses only the short "Starting"
  phase (a 25 ms event drain, plus the start tone when it is on), and a
  pre-roll would record that tone, which plays right before the attach.
- **Auto-stop (`vad_enabled`, default off)** uses `vad_energy_threshold`
  to detect speech and ends a dictation after `VAD_MAX_SILENCE_MS` of quiet.
  Whisper and Nemotron have a separate option for skipping silent stretches
  during transcription. The silence gate has its own check and threshold.
- **Silence gate (`silence_gate_enabled` + `silence_gate_threshold`, default
  on/0.004)**: a batch recording whose loudest 100 ms window
  (`measure_peak_windowed_rms`, ~-48 dBFS) stays below the threshold is not
  transcribed. The gate is on by default and guards batch transcription
  with every engine.
  Evidence: 26 silent/hallucinated recordings 0.0006-0.0034, 7
  utterances 0.0075-0.0290, so 0.0040 sits 1.2x above the loudest silent one
  and the quietest utterance is 1.9x above it; a -40 dBFS whisper measures
  0.0071 (passes), room tone at -54 dBFS is blocked. Logs
  `recording_peak_level`. An ordinary recording with signal rejected by the
  gate is marked `skipped` under the ID returned by that stop's persist.
  The overlay says transcription was skipped and points to Settings ->
  Import Audio -> Use last recording when the slot holds its audio. If capture
  stalled, gated audio with a signal remains available for Retry and startup
  recovery. Below the no-signal floor even a stall gets the device hint and
  no retry. An interrupted capture with signal whose slot write failed gets its own recovery ID and
  an immediate save attempt. Unmeasurable audio (`None`) is never gated. Schema
  22 turns the gate on once for older files; "off" saved at >= 22 is kept.
- **Behind the level gate, a speech check (2026-10-01, `silero_vad.py`)**: the
  Silero VAD v6 graph faster-whisper ships (MIT; found by `find_spec`, never
  imported; `stt_app.spec` collects it -- no PyInstaller hook does) runs on
  the CPU, one thread. It runs only when the gate is on and the level gate has
  passed the recording -- otherwise its answer could not skip anything and
  would only cost a scan on the Qt thread (about 8 ms warm for a speechless 3
  s stop, both scans; measured 2026-10-01). The session (123-275 ms cold,
  mostly importing ONNX Runtime) is built on a daemon thread at controller
  start and on a settings reload with the gate on; a stop that finds it not
  yet built answers unmeasured (`loading`), never builds it and never waits
  for a build in progress: `start_loading` takes its own `_loader_lock`, not
  the lock the build holds (a stop that waited on it froze the Qt thread for
  the whole build). A failed load is retried after `SILERO_LOAD_RETRY_S` (60
  s), so a file a scanner holds for a moment does not switch the check off
  until restart. A recording the level gate admits is skipped (reason
  `speech_check`, same skipped mark and overlay shape) only when the gate is
  on and `SpeechCheck.no_speech` holds: a COMPLETE scan as recorded AND a
  complete scan of a copy amplified by `SILERO_BATCH_QUIET_SPEECH_GAIN` (8,
  clipped) both stay below `SILERO_BATCH_MIN_PROBABILITY` (0.15). The
  amplified scan is not optional: Silero scores by level, and speech at the
  lowest settable threshold that a keystroke lifted over the level gate scored
  as low as 0.025 as recorded and 0.246 or more amplified, while
  faster-whisper still transcribed it. A scan cut by `SILERO_BATCH_MAX_SCAN_S`
  or stopped by `SILERO_BATCH_STOP_AFTER_SPEECH_S` is incomplete and never
  skips; a graph that will not load, a scan that raises and audio that is not
  16 kHz 16-bit mono answer `None` and never skip. Every stop that ran the
  check logs both scores on `recording_peak_level`
  (`silero_amplified_max_probability=not_run` when the first scan settled it);
  otherwise the line says `silero_speech_seconds=not_run`, `loading` or
  `unavailable`. No setting of its own: it follows `silence_gate_enabled`. Its
  figures, ranges over seeds and grid offsets because non-speech scores move
  with both, are in the `config.py` comment; do not quote one value for a
  noise. `silero_vad.check_speech_pcm16` / `check_speech_wav` are the one
  answer to "does this audio hold no speech" for any other caller.
- **A running recording's capture health is polled; a dead or silent
  microphone is said at once** (2026-11-24; `_on_capture_health_tick`, a
  `AUDIO_CAPTURE_HEALTH_POLL_MS` (500 ms) Qt timer armed and disarmed with
  the first-callback watchdog; `AudioCapture.health()` is one short hold of
  the capture's lock). Every engine, batch and streaming:
  - **No block mid-recording** (device unplugged, driver stalled, stream
    died; the first-callback watchdog covers only the first block): past
    `AUDIO_CAPTURE_FIRST_CALLBACK_TIMEOUT_MS` (2 s) the overlay paints the
    Listening state as the "No signal" warning (`OVERLAY_WARNING_NO_SIGNAL`,
    burnt orange, Stop and Cancel unchanged); a stream PortAudio reports
    stopped ends the recording at once, any other at
    `AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS` (12 s, below the 0.85 x
    20 s the buffer holds, so a starved thread's burst before it loses
    nothing and clears the warning). The end is the normal stop with
    `drain=False` (`_end_stalled_recording`): the audio captured so far is
    persisted, archived, transcribed and delivered, or kept for Retry, like
    any recording; the tray says "The microphone stopped sending audio
    during the recording ... What was recorded until then is being
    transcribed." (`busy_overlay_error`); a warm stream is restarted after.
    Ending was chosen over reopening and continuing: a reopen during a
    recording would have to splice two streams' audio and would open the
    same dead endpoint when Windows did not switch the default (no evidence
    that it helps); ending is the path every stop already takes. Deepgram's
    own 30 s cap (`docs/agents/remote-providers.md`) stays as the backstop;
    this fires first.
  - **Thresholds from the owner's log** (1029 recordings, 2026-10..11): the
    longest gap between blocks was 358 ms, 99.5 % at most 104 ms with 100 ms
    blocks, so 2 s is 5.6x the worst. Silence still delivers callbacks; a
    stall does not, so a silent user never triggers it.
  - **System sleep is not a stall**: a tick that comes more than
    `AUDIO_CAPTURE_HEALTH_SUSPEND_S` (2 s) late restarts the stall clock
    (logged `audio_capture_health_resumed`), so a dead stream after a resume
    is caught 2 s / 12 s after the resume, not at once.
  - **Digital silence, at any time** (owner's log, review of 2026-11-24:
    six recordings of exact zeros, 31-221 s after an
    `audio_device_change_output` event, one of them 21 s of speech; one
    rule since 2026-11-25): consecutive blocks below `AUDIO_NO_SIGNAL_LEVEL`
    (0.0001 RMS, -80 dBFS; `CaptureHealth.no_signal_s` counts from the last
    block that rose to it) for `AUDIO_NO_SIGNAL_HINT_S` (1.5 s) from the
    start, or for `AUDIO_NO_SIGNAL_AFTER_SOUND_S` (3 s) once sound had been
    seen, paint the same warning with "No sound is arriving from the
    microphone. Check that it is not muted." The line is true whatever the
    cause (muted, a dead endpoint, a headset whose noise gate sends exact
    zeros in a pause), so it claims no lost speech and says nothing about
    stopping; the recording runs on, and the first block with signal clears
    it -- in streaming the live text comes back, otherwise "The microphone
    delivers audio again. Speak now." Until 2026-11-25 signal once seen
    stayed seen, so a microphone that died after the first sound was never
    reported, and the line said "What you say is not recorded: stop ...",
    false for a noise gate before the first word. Why 3 s after sound: a
    live microphone in a pause sends room tone (0.0006-0.0034 in the
    owner's measurements, never below 0.0009 for a whole recording), not
    exact zeros; 3 s is twice the start threshold, so an ordinary pause
    between sentences on a noise-gated headset does not flash the line, and
    a longer one gets a line that is true and only paints. No per-block log
    of mid-recording zero runs exists to measure this against. Level: the
    dead recordings measured below 0.00005 (about -97 dBFS per second,
    sub-LSB noise the 16-bit WAV turns into zeros). Two live recordings had a
    first second at -96/-97 dBFS and signal in the second; the hint shows
    briefly there, which is true. Non-finite samples are counted as silence
    by the live signal check, energy VAD, recorded WAV and streaming PCM.
    Capture statistics retain the invalid energy diagnostic.
  - **No reopen on no signal** (judged 2026-11-24): the owner's dead
    endpoint had no input-topology event and the default device did not
    change, so a reopen would open the same endpoint; nothing measured shows
    it would recover. Not built. An output-endpoint event still restarts
    nothing (entry above).
  - The warning is repainted on every tick while it holds (a streaming
    partial could otherwise hide it); the tick never paints after the stop
    began or for a capture that is no longer `_audio_capture`.
- **A recording that is digital silence throughout is reported as a device
  problem** (2026-11-24, `_silence_gate_blocks`): with the gate on, a
  recording whose loudest 100 ms is below `AUDIO_NO_SIGNAL_LEVEL` is skipped
  with reason `no_signal` and the text "The microphone delivered no signal
  (digital silence) ... Check that the microphone is connected, not muted,
  and selected ...", never the advice to lower the silence gate, which
  cannot help with zeros. `silence_gate_skipped` now logs
  `silero_max_probability=not_run` when the level gate decided (it said
  `unavailable`, which read as a broken speech model). With the gate off
  such a recording is transcribed as before.
