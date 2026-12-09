# Streaming Mode Implementation Notes

This document explains how streaming mode is implemented in this project, how it differs from batch mode, and when to prefer each mode.

## 1) Current implementation status

- `Batch` mode: stable default.
- `Streaming` mode: implemented for the local engine with NVIDIA Nemotron 3.5
  (the only local model that streams), AssemblyAI (STT-3.7-Realtime v3
  `StreamingClient`), Deepgram (WebSocket API), ElevenLabs (Scribe v3 Live
  realtime WebSocket) and Soniox (realtime WebSocket).
- Supported streaming engines are defined in `config.py` as `STREAMING_ENGINES`,
  the local models that cannot stream in `LOCAL_BATCH_ONLY_MODELS`.
- The Whisper sizes (faster-whisper) are batch-only since 2026-12-07: their
  rolling-window streaming had 1.7 to 6 times the word errors of batch and
  was removed (`docs/agents/streaming.md`, "Whisper does not stream").
- The other cloud engines are batch-only in this app.

## 2) Batch vs Streaming: behavioral difference

### Batch mode

Flow:

1. Record the full utterance until the stop hotkey or energy-based auto-stop ends recording.
2. Run one transcription pass on the final WAV.
3. Insert final text once.

Characteristics:

- lower CPU load during recording,
- usually highest consistency for a final sentence,
- higher perceived latency (you get text at the end).

### Streaming mode

Flow:

1. Start stream session in transcriber.
2. Audio callback pushes PCM chunks continuously.
3. The selected transcriber processes new audio on a worker and emits partial text.
4. Nemotron and the remote providers emit incremental whole-session results.
5. Controller inserts only stable append-only text deltas at the current caret.
6. When the stop hotkey or energy-based auto-stop ends recording, the stream is finalized and only a safe remaining tail is appended.
7. If the target window loses focus during streaming, the session keeps recording but stops pasting; everything captured meanwhile is inserted into the original window when the recording stops.

Implementation detail:

- In the Audio tab, **Skip silence inside the recording (Whisper, Nemotron)** controls Nemotron's speech detection while it transcribes. **Enable energy-based auto-stop** controls when microphone capture ends.
- focus guard uses a focus signature `(foreground_window, focused_child_control, caret_window)` captured at stream start.
- a 25ms poll timer checks for focus/cursor drift even between audio chunk callbacks.
- abort beep is triggered immediately when abort is requested; teardown continues right after.

Characteristics:

- live partial feedback and append-only live insertion during dictation,
- higher CPU usage during recording than batch (Nemotron decodes as you
  speak),
- partial text can be revised in the overlay, but already inserted text is not
  rewritten.

## 3) Technical architecture in this repo

### Controller

- `DictationController.start_recording()` branches by `settings.mode`.
- For `streaming`, it calls `transcriber.start_stream(...)` and starts capture with a chunk callback.
- Partial updates are emitted via `transcription_partial` Qt signal, shown in
  overlay, and appended at caret only after text is stable enough.
- Runtime stream/provider errors now fail fast: the controller stops capture, aborts the active stream, preserves the current recording for retry, and surfaces an error immediately instead of waiting for the user to press Stop.
- Live insertion is append-only. The controller may delay insertion until a
  stable prefix is observed, but it must not select, replace, or delete text
  already inserted into the target application.
- Stop action triggers `transcriber.stop_stream()` in background worker and
  only appends a remaining safe text delta.
- Focus-signature guard suspends live insertion when the target focus or cursor changes; the recording continues and the rest is delivered at stop.
- Abort path uses fast stream cancellation to keep the abort beep low-latency.

### AudioCapture

- `AudioCapture` now supports optional `chunk_callback`.
- Each incoming audio block is converted to PCM16 bytes and forwarded to the streaming transcriber.

### Local transcriber

`LocalNemotronTranscriber` is the one local streaming transcriber:

- ONNX Runtime GenAI keeps the FastConformer/RNNT encoder state between chunks,
- each published INT4 ONNX chunk contains 8,960 samples, or 560 ms at 16 kHz,
- audio callback work remains lightweight because inference runs on a queue
  worker,
- tokens are emitted incrementally; no audio is transcribed twice,
- the same cache-aware core processes imported/batch WAV files.

### AssemblyAI transcriber

- `AssemblyAITranscriber` implements streaming via AssemblyAI-STT-3.7-Realtime
  (`speech_model="assemblyai-stt-3-7-realtime"`, `ASSEMBLYAI_STREAMING_MODEL`) in
  `assemblyai.streaming.v3.StreamingClient`; the legacy v2 realtime API was
  retired by AssemblyAI.
- `start_stream()` uses native 32-language code switching and automatic
  language detection. Formatting is built into the streaming model rather than
  enabled with the legacy `format_turns` parameter.
- Transcription-tab vocabulary is sent through the streaming model's
  `keyterms_prompt` (up to 100 app terms); a multi-word phrase remains one
  keyterm.
- `push_audio_chunk()` enqueues raw PCM16 through `client.stream()` (the SDK
  sends from its own writer thread).
- Turn events carry the finalized words of one turn; text is keyed by
  `turn_order` because the formatted end-of-turn transcript arrives as a
  second event for the same turn.
- Accumulated text = all turns joined in order, delivered to `on_partial`.
- SDK events are generation-scoped and must match the exact active client, so
  delayed callbacks from a retired connection cannot alter a replacement
  session.
- `stop_stream()` terminates the session (bounded join) and returns the full
  accumulated text; `abort_stream()` terminates and discards all text.

### Deepgram transcriber

- `DeepgramTranscriber` supports streaming via Deepgram's WebSocket `listen` endpoint.
- Audio chunks are queued by `push_audio_chunk` and sent as binary
  `linear16` from a dedicated sender thread, so the PortAudio callback never
  blocks on socket writes.
- The queue is bounded. Saturation fails the stream explicitly instead of
  blocking PortAudio or silently dropping audio.
- With language `auto`, streaming uses `language=multi` (multilingual
  code-switching); the live API does not support `detect_language`.
- On stop, a sender barrier drains queued audio before `Finalize`. The client
  waits within a bounded budget for the optional final response, then sends
  `CloseStream`. If the barrier or a control send fails, it closes the socket
  without allowing control frames to overtake audio.
- WebSocket callbacks are generation-scoped and must match the exact active
  socket, so late events from an old connection are ignored.

## 4) Quality impact

Streaming does not necessarily mean lower final quality, but in this implementation:

- partial text may be less stable in the overlay,
- inserted text is append-only and is not revised in place,
- finalization uses the final transcript as source of truth when present and
  never deletes previously inserted target text,
- CPU contention on slower machines can indirectly affect responsiveness,
- final text quality is typically close to batch for the same model when enough context is captured.

## 5) Recommended default

Keep `Batch` as default unless live feedback is required.

Recommended:

- `Batch` for reliability and lower CPU.
- `Streaming` for interactive dictation UX where partial text visibility matters.

## 6) Models in streaming mode

Every local model except Nemotron is batch-only in this app: the Whisper sizes
(faster-whisper), Cohere, the Granite models, Parakeet and Fluid Speech Pro.

Nemotron `nemotron-3.5-asr-streaming-0.6b-int4` provides true cache-aware local
streaming. Its current ONNX export is fixed to 560 ms latency. The app's normal
dependency lock currently provides CPU execution; DirectML is attempted when a
compatible runtime becomes available.

AssemblyAI streaming always uses AssemblyAI-STT-3.7-Realtime. The batch selector
controls only pre-recorded requests and sends exactly the selected model:
`assemblyai-stt-3-7` for the highest accuracy across its 32 languages or
`universal-2` for lower-cost 99-language coverage. The app does not silently
request a second fallback model.
Deepgram streaming uses the selected Deepgram model.

## 7) Tuning points

Streaming behavior can be tuned via config:

- `STREAMING_STABLE_WORD_GUARD`
- `STREAMING_REVISION_WORD_WINDOW`
- `STREAMING_FOCUS_POLL_MS`
- `STREAMING_ABORT_BEEP_HZ`
- `STREAMING_ABORT_BEEP_DURATION_MS`
- `STREAMING_OVERLAY_MAX_CHARS`
- `STREAMING_LIVE_INSERT_ENABLED`
- `STREAMING_ABORT_ON_FOCUS_CHANGE`
- `STREAMING_BEEP_ON_ABORT`

These defaults are set in `src/stt_app/config.py`.
