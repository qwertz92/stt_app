# Streaming: design decisions

Binding rules for `streaming_text.py`, the stream handshake/finalize,
Nemotron local streaming and the remote streaming providers. Read before changing
that area. Condensed on 2026-09-30; measurements, earlier versions and
review history are in `docs/learning-log.md` and git history. Entry order is
kept, so "above/below" refers to this file; "Known limitations" is
`docs/agents/known-limitations.md`.

Verbatim pre-condensation text: `git show e608f86:docs/agents/streaming.md` (original AGENTS.md: `df2642a`).

- **A provider can finish with only part of the recording transcribed**
  (2026-12-02). `IncompleteStreamError` carries the known text separately
  from the failure. The controller saves the text, keeps the full recording
  and reports the incomplete result. A local finalizer's cancellation is
  scoped to its session. It stops before the next decode operation and
  keeps the runtime leased until that worker returns.

- **When a stream ends, rescue the last published partial before resetting
  its state.** Cancel, runtime failure and an empty finalize take the current
  session's partial and retire its token under the publication lock. The
  partial may still be waiting in Qt's event queue. Post-stop text already
  delivered to Qt and then the displayed live text are fallbacks. A nonempty
  final result wins over every partial. Abort (`_abort_streaming_session`):
  history, last transcript for
  Copy, shown, overlay revealed. Dying runtime (`_on_transcription_failed`):
  history with the retained audio path, `_last_transcript`, the Error's
  `copy_text`. Empty finalize (`_on_transcription_ready`; AssemblyAI can
  return "" from `stop_stream()` after a socket error; Deepgram raises after one
  when there is no text and returns "" only for a silent stop, the server's
  normal close being no error): rescued;
  a silent session has no live text and still reads "No speech detected".
  (Keying that on `job.mode` instead of `_active_session_mode` only
  relabelled history and muted the beep.)
- **Shutdown aborts a live stream, never stops it**: `shutdown()` runs on the
  Qt thread (`app.aboutToQuit`) and `stop_stream()` joins without timeout;
  teardowns prefer `abort_stream()`. The finalize worker publishes its ready
  text on the job before runtime cleanup and Qt delivery, through the same
  handoff as batch. Quit closes publication and saves the finished text once
  even if the signal is still queued, including after Cancel. If the worker
  has not published text, Quit saves the latest known live or post-stop partial
  and keeps any unfinished audio for recovery.
  The quit path writes to History without pasting. A canceled finalize's
  late partial can move the shown transcript only when the delivery revision
  is still current. An edit of the shown or last-delivered text advances that
  revision without replacing the queued paste identities.
  The callback keeps the latest nonempty partial with its session token
  until the session ends. An earlier delivery of the same words cannot
  retire a later revision in the Qt queue. When the callback handoff is
  sealed, the job takes ownership of that partial and clears the older Qt
  fallback. Quit and a late finalizer failure keep the sealed text.
- **Only the current session's pending finalize can take its partial.**
  Match the active request and connection generation while that finalize is
  pending. A finished stream can still be in the paste queue when another
  stream starts. The new stream's failure keeps its own partial under its
  recording ID, even while the previous stream's paste waits.
- **Capture and preconnect handoffs stop on Cancel or Quit.**
  The capture callback and the preconnect flush check the shared shutdown
  signal or their session's retirement before each provider handoff.
  Clipboard and recording-store cleanup can run before the provider is
  closed. A push already in progress retains the runtime lease until it
  returns. After a successful handshake, a finalizer checks for Cancel or
  Quit before it starts the provider stop. A provider stop already under
  way can still return text, and a recorded handshake failure stays with
  the finalizer that waited for it.
- **AssemblyAI realtime (v3)**: never reintroduce v2 realtime or
  earlier Universal-Streaming. `assemblyai.streaming.v3.StreamingClient`,
  model `ASSEMBLYAI_STREAMING_MODEL` (`assemblyai-stt-3-7-realtime` since
  2026-11-24: $0.30/h against $0.45/h for `universal-3-6-pro`, 32 languages,
  "for notetakers and ambient transcription"; its `-agent` sibling is the
  voice-agent model and not used; the SDK must be >= 1.10, where the
  streaming `SpeechModel` enum knows it), optional `keyterms_prompt`, no
  `language_detection` / `format_turns`; the batch selector does not affect
  it; the chosen language goes as `language_codes` (`remote-providers.md`,
  "Streaming language"). Turn text keyed by `turn_order`. SDK `disconnect` runs on a helper
  thread with bounded joins; the 8 s budget covers the text-bearing teardown
  (`disconnect(terminate=True)`, `terminate_timeout` pinned to 5 s, two 1 s
  threads) and deliberately not `websockets.sync` `close()`, which waits the
  library's `close_timeout` (10 s; measured 9.02 s). The daemon helper may
  outlive `stop_stream` by ~9 s, holding no app lock. A test pins that the
  SDK leaves `close_timeout` to the library.
- **Provider sends never block the audio callback**: `push_audio_chunk` runs
  on the PortAudio thread and only enqueues.
- **Remote streaming sessions are generation-scoped**: AssemblyAI events and
  Deepgram callbacks must match the generation and the exact client/socket
  before touching state; starting/retiring are explicit states. Deepgram's
  sender queue is bounded: on the callback only `put_nowait` (saturation
  fails the stream); only a caller passing `block_timeout_s` (the preconnect
  flush) waits, with `_stream_lock` released (F09). The bound
  (`_STREAM_AUDIO_QUEUE_MAX_CHUNKS`, 2026-10-10) is the capture's
  `AUDIO_INPUT_BUFFER_S` in blocks plus 32: a starved callback thread
  delivers that whole buffer as one `put_nowait` burst, which the old 32
  rejected on a healthy socket (`docs/agents/audio-capture.md`). Stop drains audio
  through a sender barrier, sends `Finalize`, waits best-effort for
  `from_finalize`, sends `CloseStream`; all bounded, and a failed path
  closes the socket without control frames overtaking audio. The same
  sender thread writes a `KeepAlive` whenever its queue stayed empty for 3 s
  (2026-10-17), so a gap in the audio -- a start stall, a stop's backlog
  wait, both up to 12 s -- does not make Deepgram close the socket at its
  10 s limit; no KeepAlive can overlap an audio frame or follow the barrier.
  A session that has sent no audio at all gets one 0.1 s frame of digital
  silence before its first KeepAlive, never once audio has gone out. One gap
  is bridged for at most 30 s (the capture's 20 s input buffer plus 10 s):
  the sender ends the stream itself at the next wait, 33 s after the last
  block, by recording a `TranscriptionError` through the failure path a
  failed send takes, so a microphone that dies mid-dictation reaches this
  entry's first rule once, with a message that names the cause, instead of
  an overlay that stays on "Listening" -- independent of what Deepgram does
  with the socket (`docs/agents/remote-providers.md` has the vendor facts,
  the reasons, and why the sender and not a timer).
- **ElevenLabs realtime (Scribe v3 Live)** is a fourth streaming engine
  (`elevenlabs_realtime.py`, 2026-11-26; unverified live, protocol in
  `remote-providers.md`). One `ElevenLabsRealtimeSession` per dictation is the
  generation scope: a retired socket's callbacks can only reach their own
  session. The handshake ends on `session_started` and runs on the connect
  worker, never the Qt thread. The sender thread checks `_halted`, not the
  state, because a stop retires the session first and still needs every
  queued chunk written before its final commit (found by the first test). A
  stop is bounded: 2 s drain, 1 s send, up to 3 s for the answer to the final commit (ends after 0.3 s of quiet once
  it came and no partial is pending),
  1 s close; a session that already failed or closed skips the commit and the
  wait. The text is the committed segments plus the current partial, so the
  tail survives a missing answer. Its mode label stays "Streaming
  (Experimental)": nothing was measured.
- **Deepgram streaming language**: the WebSocket rejects `detect_language`;
  auto maps to `language=multi`. Batch keeps `detect_language=true`.
- **Soniox streaming** (2026-11-26, `transcriber/soniox_stream.py`; protocol,
  URLs and what is unverified: `docs/agents/remote-providers.md`): one
  `SonioxStreamSession` object per session, so a callback of an earlier
  session cannot touch a later one; the session is published before the
  handshake so a stop or an abort during it closes the socket and makes
  `start_stream` raise. Final tokens arrive once and are kept, the
  non-final tokens of each message replace the provisional tail. The text
  handed to the controller is the finals plus that tail, so the tail part
  can change from one message to the next; only the finals never change
  (append-only insertion and what it locks is the controller's, as for
  Deepgram).
  `push_audio_chunk` is `put_nowait` on the PortAudio callback; the one
  sender thread writes audio and `{"type": "keepalive"}` (after 5 s of
  silence on the queue, because 20 s without a message ends the stream
  with a 408), and gives up after `AUDIO_INPUT_BUFFER_S + 10` s without
  audio with a message naming the microphone. A stop drains the sender,
  sends the empty text frame and waits at most 10 s for `finished`; the
  text received is returned either way.
- **Streaming availability**: `config.supports_streaming()` is the single
  source. Every local model in `LOCAL_BATCH_ONLY_MODELS` (the Whisper sizes,
  Cohere, Granite ONNX/WebGPU, Parakeet, Fluid Speech Pro, Granite CTC) is
  batch-only; Nemotron alone streams; a local model never disables a cloud
  engine's streaming. A sentence that names what streams uses
  `config.streaming_engines_phrase()`, which names the local engine with its
  one streaming model (`LOCAL_STREAMING_MODEL_NAME`); never a hand-written list.
- **Whisper does not stream** (2026-12-07, owner decision): the rolling-window
  streaming of the faster-whisper sizes was removed. Its live text had 1.7 to
  6 times the word errors of the same model in batch (table under "Which
  streaming is experimental"). A saved choice of the local engine, a Whisper
  model and Streaming is moved once to Batch with the model unchanged
  (`AppSettings.from_dict`, `SettingsStore.load` saves it). The move waits in
  `pending_model_moves` as `settings_store.STREAMING_TO_BATCH_MOVE` (marked
  `"kind": "mode"`), so a start closed before the tray showed it announces it
  at the next start; the notice says what happened, why and what streams
  (`settings_dialog_helpers.model_move_notices`) under the title "Dictation
  mode changed" (`model_move_notice_title`). A remote engine's mode is never
  moved: it does not read `model_size`, and the controller's refusal names
  what streams. An older build that finds the move still pending (a
  downgrade before the tray showed it) drops the `kind` key and shows a
  garbled model line ("streaming is no longer offered, your choice is now
  batch", possibly with "Downloading it now") and downloads nothing; accepted,
  since it needs a downgrade within one start. The streaming code went
  with it: the rolling-window merge, the post-pause speech gates (energy
  run and Silero), the streaming tunables, and the
  `streaming_full_final_transcript` setting with its checkbox. That key is
  dropped from `settings.json` without a warning by the load's own rewrite
  (`settings_store._REMOVED_SETTING_KEYS`): it acted only on Whisper
  streaming, so there is nothing for the user to do. Why the rolling window
  failed: `docs/learning-log.md`, 2026-12-07.
- **In Settings the mode is chosen first and filters the lists below it**
  (2026-11-24, owner's request): the Mode row heads the Transcription tab;
  in Streaming, engines and local models that cannot stream are hidden and
  disabled (`_update_mode_availability`, `_local_model_offered`), and the
  Mode row's hint says "Only engines and models that can stream are
  listed." Streaming itself is always selectable. The current selection is
  never switched: a saved or chosen engine/model that cannot stream stays
  listed and selected and `_streaming_selection_issue` names it in red in
  the reserved note under the Model row; the controller still refuses such
  a dictation with its own message. Why not the other way round (the mode
  follows the model, as before): a greyed-out Streaming entry with its
  reason in a tooltip was a dead end for a user on a batch-only model, the
  user who wants streaming had to find a model that streams by trial, and
  the old `_update_mode_availability` flipped Mode to Batch without a word
  whenever engine or model changed -- including on opening the dialog, so
  the next Save wrote Batch over a stored Streaming.
- **Streaming text state**: reconciliation lives in `streaming_text.py`; the
  controller only orchestrates. Insertion is append-only.
  - Nemotron and the remote providers hand over whole-session text.
    `StreamingTextState.apply_partial_append_only` compares each new
    hypothesis with the previous one at the beginning of the session. A
    repeated phrase can make the previous hypothesis's end match the new
    one's beginning even when the provider retracted the provisional tail.
    Joining them falsely confirmed the retracted words and could block the
    correct final text from reaching the document.
  - **`StreamingTextState` never joins a candidate that lost the
    `committed_text` prefix** (`compute_stream_locked_prefix` then stays
    frozen): joining re-pasted the dictation on a provider revision (86
    words for 48).
  - **"The committed prefix" means the same words, not the same spelling**
    (2026-11-24): `compute_stream_locked_prefix`'s committed-prefix check
    and `append_only_stream_extension_tail` (the finalize's tail) compare
    words with `_same_words_prefix_len`, which ignores case and the marks
    `_stream_word_key` strips; `committed_text` keeps the words as pasted.
    Stability between two partials stays exact (`common_prefix_len`): with
    the word test there too, faster-whisper `small` (its removed rolling
    window) committed words one partial earlier that its later windows
    revised (127 document word errors against history instead of 112).
    The exact test froze live insertion and emptied the finalize's tail
    whenever a pasted word later read with other punctuation -- Nemotron
    attaches a comma or period to the word before it one chunk later, so a
    committed "supper" met a final "supper, which ...". Measured on 11 real
    clips (MLS German, LibriSpeech, the owner's bench recording) at real-time
    pace: Nemotron's document missed 102 words that history held, in 9 of 11
    clips (document WER 34.6 % against 10.5 % for its own final text); with
    the word test, 0 words and 10.5 %. A different word still ends the
    prefix (test `test_a_revised_word_still_freezes_live_insertion`).
  - **The latest hypothesis carries its current punctuation and casing.**
    A mark added to a word before it is inserted goes out with that word.
    Marks added to words already inserted cannot be applied by the
    append-only insertion. `_stream_word_key` strips edge punctuation when
    comparing the committed words to a newer hypothesis.
- **A focus change suspends live insertion, it does not abort**:
  `_on_stream_focus_poll` sets `_stream_insertion_suspended`; the tail past
  `committed_text` is inserted when the target returns or at stop (with
  `insert_target=current_window` into whatever is focused; a final not
  extending `committed_text` stays only in history). Arm the poll timer
  unconditionally; keep updating `live_text` (preferred by
  `_current_streaming_partial_text`). `STREAMING_ABORT_ON_FOCUS_CHANGE`
  still selects the hard abort; its tests opt in. A partial runs the same
  check itself before it pastes (`_on_transcription_partial` calls
  `_on_stream_focus_poll`): with the 25 ms timer alone a partial landing
  between a switch and the next tick pasted into the new window (measured in
  a test with no tick, 2026-10-03). After the clipboard write and modifier
  waits, the inserter rechecks the foreground and the recorded focus and
  caret just before dispatch. It also checks before a zero-event SendInput
  retry or Auto's WM_PASTE fallback. If the live paste is refused, the
  uncommitted words stay available for the next partial or the finalize.
- **Live insertion waits for an earlier result for its own window**
  (2026-10-09, owner's rule: results for one window in recording order).
  `_stream_live_insert_held`, checked before each live insert like the
  focus suspension: while `_earlier_result_waits_for` the stream's window
  (a batch job recorded before it that will still paste, or an earlier
  stream's result waiting in the paste queue, `insertion_deferred`:
  skipped as "streaming", it let the next stream's live words in ahead
  of it when they arrived between the restore window's end and the pace
  timer, 2026-10-09 review), and for the
  first live insert while the previous paste's restore window is open.
  Such a result that is done pastes during the capture as long as nothing
  of the stream is in the document and its window is in front; the partial
  handler retries that flush. `live_text` stays current, so nothing is
  lost: the next allowed insert or the finalize carries it. A finalize with
  nothing inserted (`committed_text` empty) is an ordinary paste and goes
  through the paste queue when an earlier result for its window waits or
  the pace is open (`_deliver_foreground_through_paste_queue(shown=)`); a
  finalize with live text waits when this stream's own ambiguous paste may
  still read its live append. Other tails go directly to the document; an
  earlier result for its window would have held the first live insert.
  Detail and the cases that already held:
  `docs/agents/text-insertion.md`.
- **Inline locale markers are stripped by the app's own codes**
  (`transcriber/base.py:strip_language_tags`; Nemotron emits "<de-DE>",
  "<|en|>"): region = two uppercase letters or three digits, script = four
  letters; never a bare `<xx>` (`<tr>`, `<br>`, `<td>`); "<xx-anything>" ate
  `<my-widget>`, `<el-button>`, `<dom-if>`, `<log-2026>`. Never trim (it runs
  per chunk). Nemotron also strips the accumulated text.
- **A failed live insert gives its words back, unless it may have landed**:
  `apply_partial_append_only` commits on hand-off; on failure call
  `StreamingTextState.rollback_commit(previous)` and retry next partial.
  Post-keystroke failures (short SendInput, WM_PASTE timeout or contention,
  failed restore) raise `TextMayHaveBeenPastedError`: keep the commit and
  leave the clipboard alone through the paste pace before the next append.
  SendInput's deferred restore only logs (`docs/agents/text-insertion.md`). One
  `paste_sent` flag classifies, not per-site classes.
  `STREAMING_LIVE_INSERT_RETRY_LIMIT` = 3 (each try blocks Qt up to 1.5 s).
- **A remote stream handshake never runs on the Qt thread** (Deepgram
  `connected.wait(timeout=8.0)`): `_begin_stream_connect` opens the mic,
  connects on a worker, buffers audio in `_stream_preconnect_chunks`
  (`STREAMING_PRECONNECT_BUFFER_MAX_BYTES`, drops newest when full)
  and flushes it in order (`_flush_preconnect_buffer`) before signalling.
  Overlay: "Connecting to the speech service. You can speak now." once the
  microphone delivers (`_invite_speech`, `docs/agents/overlay.md`); a
  handshake that completes first replaces the held text with "Streaming
  active. ...". Start failures arrive via a queued signal.
  - Each flush push waits up to `STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S`
    (5 s; F09): Deepgram's queue held 32 chunks (now about 23 s, still
    less than the 62.5 s buffer) and a burst of
    `put_nowait` never let the sender run. The flush re-checks the
    generation between chunks.
  - Stop copies the recording's overflow flag to its finalize job. A recovered
    connection can still finalize the audio that reached the service. With text,
    the user sees an incomplete result and History keeps the full recording.
    With no text, Stop reports the overflow and keeps the capture for Retry.
  - The finalize joins the connect thread for at most
    `STREAMING_CONNECT_JOIN_TIMEOUT_S` (15 s); past it
    `_await_stream_connect` answers False, the worker aborts and raises a
    failure naming the bound (recording kept, text saved), never
    `stop_stream()` beside a live flush.
- **Cancel and confirmed Quit cut off queued remote audio at the sender.**
  The controller gives each remote recording its own cancellation. Normal
  Stop hands it to the finalize job, which may drain the buffered audio.
  Cancel marks it before saving the recording, including after Stop handed
  it to a running finalizer. Confirmed Quit marks it in the first transcription
  shutdown hook, before Settings, tray and controller teardown.
  Deepgram, ElevenLabs and Soniox check it at the socket sender. Dropping
  queued audio does not acknowledge a normal drain. If the drain did not
  acknowledge, the finalizer checks the cancellation before reporting a
  timeout. This works when a sender is still blocked in a socket write.
  The finalizer preserves usable text and its recording as an incomplete
  transcript. If it has no text, the interrupted drain completes as a
  cancellation and leaves Retry alone. An actual socket write failure still
  follows the failure path, even when the write began before Cancel and
  reported its error afterwards. Deepgram, ElevenLabs and Soniox keep a
  write failure reported before the app starts closing the socket, even
  after the drain deadline. Recheck that marker at the preconnect handoff,
  after abort and when securing audio for Quit. A write interrupted by the
  app's own close stays a cancellation (2026-12-18).
  The same cancellation rule applies to a preconnect push or join that runs
  out of time after retirement. A recorded handshake failure is still
  reported by its own finalizer.
  A provider error reported before cancellation is recorded under the same
  session generation, even after the buffered handoff. During graceful Stop
  the finalizer owns error reporting. The provider records an observed
  failure on the session's cancellation object while runtime-error callbacks
  are muted. The first stored error counts even if sending the last
  control frame failed or the expected acknowledgement never arrived.
  A failure known to the finalizer is also recorded before runtime cleanup
  or Qt delivery, including for local providers without a sender. The same
  lock excludes errors that follow a cancellation. If Cancel already knows
  of a failure, its recording remains recoverable when another dictation
  replaces the managed WAV and Quit overtakes the worker. If Cancel removes
  a queued finalizer before its provider callback arrives, the recorded
  failure still keeps that recording for Retry. The rule also covers a
  running finalizer that notices cancellation before asking the provider to
  stop. The notification uses the callback's cause when available. If the
  sender already failed, a bounded push
  that finds its queue full reports that error instead of saturation.
  If the finalizer produces no text but the controller has a stashed partial,
  it links the WAV in the unfinished store before releasing the request.
  This also covers a canceled queued finalizer and a Quit before the worker
  returns. Those cancellations leave Retry alone.
  A frame already entering the socket can finish.
  AssemblyAI's public streaming SDK
  owns its writer queue. The app stops offering it audio and starts
  `disconnect(terminate=False)` on a helper as soon as cancellation arrives.
  That call tells the SDK to stop its writer, while normal Stop's
  `terminate=True` drains the queue. Both disconnects use the same SDK stop
  event. If Cancel or Quit wakes the graceful disconnect before Termination
  and there is no real error, the stop reports a cancellation with any usable
  text. The SDK may still send a frame until the helper reaches its disconnect.
  The app cannot interrupt a write already in progress or promise when the
  provider stops metering a session.
- **Stop/abort never race an in-flight handshake** (a stop refused mid
  `start_stream()` left an orphan session: "Streaming session already
  active"): `_submit_stream_finalize` hands the connect thread to the job and
  `_finalize_stream_worker` joins it first. Only abort and capture failure
  (`_teardown_pending_stream_connect`) retire the handshake (bump
  `_stream_connect_generation`, clear the buffer). A stale flush refuses to
  push without clearing the buffer. A live or queued teardown retains the
  runtime lease through any handshake or buffer push already in progress
  and through the provider's abort completion. A new dictation can use
  another runtime while it waits.
- **A normal stop hands the handshake to the finalize, which reports its
  failure** (F03): the stop leaves generation and buffer alone (retiring
  them sent 0 of 20 chunks and deleted the recording as "No speech");
  `_reset_streaming_state` retires them on every terminal path.
  - `_stream_finalize_pending` (set by the submit, cleared by the reset)
    mutes the connect signal's `ok=True` arm while `_streaming_recording` is
    still True, so "Finalizing..." is not overwritten; clear it per session.
  - The connect thread records its failure in `_stream_connect_failures`
    (dict by generation, under `_stream_preconnect_lock`) before emitting.
    A runtime failure from the same generation also goes there before the Qt
    signal. A canceled or timed-out finalize uses that cause when it cannot
    ask the provider. An ordinary finalize still calls `stop_stream()` for a
    runtime failure so the provider can return partial text. The `not ok` arm
    returns while finalization is pending. The worker's read leaves the cause
    available to Cancel, and the next handshake prunes records no registered
    job can read.
  - Cancel and capture failure still retire the handshake
    (`_abort_streaming_session`, `_teardown_pending_stream_connect`; a test
    pins it).
  - Once buffered audio has reached the provider, the finalize owns a runtime
    failure after Stop. `_on_stream_runtime_failed` returns while
    `_stream_finalize_pending` (`stream_runtime_failed_after_stop`, INFO).
    `stop_stream()` returns the text or recorded failure, so it is reported once.
- **Remote stream finalizes have their own worker**
  (`_stream_finalize_executor_for`): `_executor` stays `max_workers=1` for
  local models; a socket drain must not wait behind a local batch. Local
  streaming finalizes on the shared worker.
- **Every arm abandoning a stream start tears down the handshake, not just
  the lease**: all three arms of `_start_streaming_recording` (incl. a
  failing `_build_audio_capture` and `AudioCaptureError`) call
  `_teardown_pending_stream_connect` before releasing, unable to raise past
  it. Nothing in `_build_audio_capture` is known to raise (`AppSettings`
  clamps `vad_energy_threshold`; `EnergyVad` / `AudioCapture` constructors
  assign); the guards are depth.
- **A runtime failure names its session; a retired one is ignored** (F04):
  `stream_runtime_failed` carries `(token, text)`; each `start_stream` gets
  an `on_error` closure capturing its `connect_token`.
  `_on_stream_runtime_failed` drops a token that is not
  `_stream_session_token` before its activity test
  (`_audio_capture is not None or ...`, which a batch recording satisfies).
  `_stream_connect_token` (written only by `_begin_stream_connect`) and
  `_stream_session_token` (cleared by `_reset_streaming_state`,
  `_teardown_pending_stream_connect`) are one object, two lifetimes.
  `_retire_failed_stream_connect` sets `_stream_chunk_error_reported` and
  drops the buffer under one generation check. Nemotron's stream worker
  does not call `on_error` for an aborted run (`run.result.error` keeps it).
- **A swallowed partial callback is logged once per session**
  (AssemblyAI/Deepgram `_stream_partial_callback_failed`, cleared in
  `_reset_stream_state_locked`); still swallowed. Their error callback
  (bounded by `_stream_error_reported`), a raising AssemblyAI `disconnect`
  and a refused Deepgram `ws.close()` are logged; an unparseable Deepgram
  frame has its own latch. No new lock ordering.

## Which streaming is experimental

Rule (2026-11-26): the Settings mode picker and the docs call streaming
"experimental" except local streaming with Nemotron
(`config.streaming_is_experimental`). Why: on 11 clips at real-time pace on CPU
(2026-11-24, table in `docs/learning-log.md`, entry "streaming review: the end of
most Nemotron dictations never reached the document") Nemotron's streaming
document WER is 10.5 % against 10.5 % in its own batch mode, while
faster-whisper's rolling window gave 22.0 to 44.0 % (tiny 30.4, base 22.0,
small 44.0, turbo 26.2) against 4.5 to 15.4 % in batch, which is why it
was removed ("Whisper does not stream" above). AssemblyAI, Deepgram, ElevenLabs and
Soniox streaming were not measured (ElevenLabs' and Soniox's were never even run against the
live service), so they keep the label until someone does.
