# Controller, jobs and runtime lifecycle: design decisions

Binding rules for `controller.py`: job delivery, cancel, retry,
last-recording marks, preload and the transcriber runtime lease. Read before
changing that area. Condensed on 2026-09-30; measurements, earlier versions
and review history are in `docs/learning-log.md` and git history. Entry
order is kept, so "above/below" refers to this file; "Known limitations" is
`docs/agents/known-limitations.md`.

Verbatim pre-condensation text: `git show e608f86:docs/agents/controller-and-jobs.md` (original AGENTS.md: `df2642a`).

- **Startup reports lock contention separately from profile errors.**
  Only `QLockFile.LockFailedError` indicates another instance. If creating
  the profile, opening its lock or opening the startup log fails, surface
  the location and return a failure code. After a legacy lock attempt,
  check whether a concurrent launch moved the profile and take the lock at
  its current location before starting services.
- **A failed submit cannot run later.** All three controller executors
  publish a callable to their worker only after the pool accepts it. A
  refused thread start can leave a queue entry behind. A later successful
  submission may drain it, after the UI has offered Retry or given a
  provider back. Keep the empty entry free of audio and provider references.
- **Associate queued microphone and transcription events with their owner**
  (2026-12-02). VAD stops carry the capture object and streaming partials
  carry their session token. The Qt receiver checks that identity. A failed
  history append presents the result without an Edit target.
- **Keep audio until a durable transcript exists.** Quiet captured audio
  and a managed file import can outlive the last-recording slot. A deliberate
  silence-gate skip uses the managed slot and a kept copy outside the active
  archive quota. The unfinished store holds recordings that still need recovery.
  Startup recovery keeps the original until the history append succeeds.
  The archive can temporarily exceed its quota while an older file is in use.
- **A recovery WAV has one owner during transcription or a file action.**
  The History store coordinates access between the modeless recovery
  notice and Import. Its short reservation lock is released before file I/O,
  History operations and provider work. Recovery holds its reservation from
  preflight through commit; a stale row with a confirmed History link never
  submits another provider call. See `persistence-and-history.md` for alias
  handling and cleanup.
- **File jobs count towards Quit.** An audio import or retranscription
  stays pending through the history save. The startup notice accounts for
  its entire selected recovery batch, including gaps between rows.
- **Before quitting, distinguish saved and unsaved results** (2026-12-18).
  A delayed paste, a missing stream ending, a partial held during Cancel,
  or a copy-only result can still be the only copy of the exact words.
  Check committed retention changes before presenting the choice. Wait stops
  on unsaved text. Require a second, Cancel-default confirmation for Quit
  while text is at risk. A late history-only result whose save failed gets
  a nonmodal Copy window and a tray notice. Never insert it into another
  target. Retry a transient recovery publication error once with the same ID.
- **Save dictation work before teardown can block.** After confirmed Quit,
  close the result handoff and stop capturing microphone blocks. Write
  known transcripts and recovery WAVs before restoring the clipboard,
  stopping microphone handles or waiting for Settings workers. Link the
  audio of an incomplete result from the unfinished store at Quit, since
  a configured archive may be unavailable. The later teardown still stops
  the capture and closes the warm handle.
- **Personal corrections run before a completed batch result is delivered.**
  Use the job's settings snapshot for dictation, retry, and audio import.
  Store and insert the same resulting text. Preserve gap markers and
  streaming output because they determine recovery and append-only delivery.
  If explicit rules remove the entire dictation, finish without a paste or an
  empty History row. A file import must explain why there is no transcript
  and leave recovery audio available. A blank model response remains an error.
  Publish an intentional empty result under the same lock as text. It
  releases an older paste for the same target and retires only its own
  temporary recording, even if Quit wins before Qt delivery (2026-12-18).
- **History describes the job that produced the result.** Use that job's
  settings and mode on foreground delivery too. A failed live stream can
  clear the overlay's settings while an earlier batch request is still
  running. That batch result keeps the engine and model it used.

- **Empty model text after the silence gate is a failure, not "no speech"**:
  Error, keep the WAV for Retry, leave `_last_transcript`, log `chars=0
  outcome=empty_transcript`. Parakeet TDT returns blank on some 1-2 s clips
  with clear speech. Streaming finalization may legitimately be empty.
- **Background failures are reported, never silent**: a queued job failing
  under a newer session emits `background_transcription_failed` (tray, in
  `main.py`) naming the recording and whether audio was kept, and paints the
  overlay when no session owns it. Its end marks its own recording via the
  keyed helpers (success completes, deleting audio with `save_last_wav`
  off; failure marks failed). Exceptions: a canceled job keeps the cancel's
  mark; a success whose history write was refused is not completed (audio is
  the only copy); a demoted streaming finalize returning nothing marks
  nothing (`_finish_transcription_job` writes its stash).
- **Clear queue stops every job before delivering anything**:
  `cancel_queued_transcription` flushes deferred inserts on purpose, so a
  loop of per-row cancels pasted or dropped finished transcripts by loop
  order.
- **A worker that cannot be scheduled is reported**: both `Executor.submit`
  sites route a raise (pool shut down, no thread) through
  `_on_transcription_failed`; else the row stays "Processing" and a
  streaming lease holds `_transcriber_runtime_lock` forever. The preload
  submit (`_start_local_model_preload`) records the failure against the
  key via `_on_model_preload_done` (next dictation raises it, next save
  retries), after dropping the previous worker's future, which
  `_matching_model_preload_running` and `_preload_owns_overlay` read.
- **`_get_or_create_transcriber` evicts, and clears the key, before it
  closes**: `create_transcriber` can raise, and a dead runtime left under its
  old key was reused; a stale key makes `_local_model_preload_needed` answer
  "already loaded".
- **Custom vocabulary** (`custom_vocabulary`): `config.parse_custom_vocabulary`
  (newline/comma/semicolon split, case-insensitive dedupe, 100-term cap).
  Wired to faster-whisper `initial_prompt` (batch),
  OpenAI/Groq `prompt`, AssemblyAI `keyterms_prompt` (batch STT-3.7,
  streaming STT-3.7-Realtime), Deepgram repeated `keyterm` with `doseq`.
  ElevenLabs, Azure, Fun-ASR, Nemotron, Cohere/Granite ONNX: no input.
- **Managed audio imports snapshot bytes plus `recording_id`** before
  submitting; completion/failure are compare-and-set, so an old import cannot
  relabel a newer recording. A background/import result never replaces the
  on-screen transcript's Edit target. VAD auto-stop reaches controller/UI
  state via a Qt signal. `save_recording` and `snapshot_managed_recording`
  share one `lock_for_path` lock over an atomic write
  (`tests/test_store_concurrency.py`).
- **Copy/Edit pair, Edit target and last-recording identity** (F05/F06,
  2026-09-12 review):
  - `_last_transcript` (Copy, re-paste) and `_last_history_entry` (Edit)
    change only together, via `_set_last_transcript(text, entry)` (also in
    `_save_stashed_streaming_partial` and
    `_report_background_insertion_failure`). A job keeps its appended entry
    (`_TranscriptionJob.history_entry`); a coalesced multi-transcript paste
    has none, so Edit refuses ("No saved history entry").
  - `_last_transcript` is a property over `_shown_transcript`; writing it
    clears `_delivered_after_shown` (2026-10-01). A background success sets
    only `_delivered_after_shown` (text, entry or None when coalesced), which
    the re-paste reads; Copy and Edit stay on the shown pair.
  - A canceled streaming finalize keeps its partial in History. It takes
    the Copy/Edit and re-paste target only if the overlay has no active
    session and the transcript delivery revision is still its submission's
    revision. A newly shown transcript or newer background delivery advances
    that revision, even after its job ends.
  - `edit_last_transcript` reads the entry with the text before
    `TranscriptEditDialog.get_text`, whose modal `exec()` keeps delivering
    results; if the pair moved on, the edit goes to history only
    (`transcript_edit_saved_behind_newer_result`), plus whatever of that
    entry still waits to be inserted.
  - **An edit is followed by what was not inserted** (2026-10-09):
    `_follow_transcript_edit`, from the overlay's Edit and from both history
    editors (`on_history_entry_edited`), rewrites waiting rows, queued
    results, the last background delivery, the shown pair and the offer
    for the edited entry; it writes `_shown_transcript` past the setter so
    the shown transcript keeps its row and queued token. The overlay Edit
    still clears `_delivered_after_shown` (the edited text is what F10
    re-pastes) and paints its confirmation only with no session active.
    Detail: `docs/agents/text-insertion.md`.
  - Every mark is keyed by the job's `source_recording_id`
    (`LastRecordingStore.mark_completed()` etc. get `expected_recording_id`;
    `_persist_last_recording_audio` runs before the silence gate):
    `_mark_last_recording_completed` (takes the job),
    `_mark_last_recording_transcribing`,
    `_mark_last_recording_failed(..., session_recording_id=)`. Unkeyed, an
    older job completed a newer silence-gated recording and, with
    `keep_after_success` off, deleted its audio. Only a mark with no job
    writes unkeyed.
  - The id is the one the job's own persist handed back
    (`_last_persisted_recording_id`), never a re-read of the slot (a refused
    read answered ""). `stop_recording` passes it, or "" when the persist did
    not write; `_submit_stream_finalize(source_recording_id=)` forwards it;
    `_submit_batch_transcription` / `_register_transcription_job` take it
    explicitly; no production road passes `None`. "" means the store never
    got the bytes: `marks_last_recording=False`, no marks, no recording in
    the history entry.
  - A retry (`retry_last_transcription`) resubmits under
    `_last_failed_recording_id`, kept beside `_last_failed_wav_bytes` on
    every road that keeps audio for Retry (the job's own id, or the
    persist's id for the watchdog abort and a dying stream, "" if that write
    failed). With no failed audio, `show_overlay_error` sends the refusal to
    the tray while a live session owns the overlay.
  - The silence gate submits nothing, so `_is_foreground_transcription`
    keeps a demoted history-only job in the background (else its text was
    pasted in `history` mode).
  - **The retry slot is retired only by its own recording**:
    `_retire_retry_audio_delivered_by` retires it only when the delivered
    job's bytes *and* `source_recording_id` match (a later success had
    emptied a queued failure's only copy; "" vs "" with identical bytes
    remains, Known limitations). The finalize registers its audio
    (`_submit_stream_finalize(wav_bytes=...)`) so its failure is promoted
    like a batch failure.
  - **Every writer of the slot goes through `_hold_failed_audio_for_retry`**
    (2026-10-03): a failure used to replace the slot, so a queued dictation
    failing while another failure waited for Retry (or while its retry ran)
    took that one's only in-memory copy. The replaced failure now waits in
    `_older_failed_audio` (oldest first, at most `RETRY_OLDER_FAILURES_MAX`
    = 2, then the oldest is dropped with a `retry_failure_dropped` warning);
    the same failure promoted again (a failed retry) is the slot already and
    is not stacked. `_retire_retry_audio_delivered_by` clears the slot and
    brings the newest older failure forward, and drops an older entry that
    is itself the delivered recording; the background delivery of a result
    runs it too, so a retry delivered behind a newer recording resolves its
    failure. Retry still takes the slot only.
  - **A second Retry is ignored while the first retry of the same recording
    still runs with the same request** (owner decision 2026-10-17:
    the same audio to the same provider twice costs money twice and returns
    the same text twice; before, the second press stopped the first job and
    started another, and a remote request already sent still finished into
    history, so the provider was billed twice and history got two entries).
    `_running_retry_of_the_slot(settings)` scans `_jobs` for a job that is not
    aborting and not a finished result waiting for its paste, whose request
    equals the one the new retry would send and whose request audio and
    `source_recording_id` equal the slot's own -- the identity
    `_retire_retry_audio_delivered_by` uses, so the same bytes under another
    recording id are another recording. Being derived from `_jobs`, the block
    ends with the job: delivered, failed or cancelled, it leaves the registry
    and Retry works again (a failed retry is promoted to the slot again; after a
    success the slot is retired and the older failure behind it comes forward).
  - **"The same request" is `_request_identity`, not engine and model alone**
    (review 2026-10-17; the first version compared only those two, so a retry
    after the user changed the vocabulary, a region, an endpoint or the key was
    refused as a duplicate although the running request had gone out with the
    old values). It is `_transcriber_identity(settings)` -- everything
    `create_transcriber` bakes into the runtime, per engine, so engine, model,
    custom vocabulary where the model takes one, Azure endpoint, region, the
    custom endpoint's URL, API style and key command, silence-gate threshold,
    key presence -- plus `language_mode` (the identity leaves it out on purpose,
    but the request carries it) plus `_credentials_generation`. A key value is
    in no settings field, so `invalidate_transcriber_credentials` (the Settings
    dialog's report of a replaced key) counts up a generation and each job
    remembers the one it was submitted under; any provider's key change counts,
    which can only allow a retry, never block one. Settings that no provider
    receives (opacity, history size, hotkeys) stay out of it: such a retry is
    still a duplicate. A changed request is another request: it replaces the
    running one (next bullet). A job being stopped does not count, so Cancel,
    then Retry, works; a retry that went behind a newer dictation still counts.
  - **A Retry stops the jobs working on its own recording, and nothing else**
    (owner decision 2026-10-17, review round 2). `_live_jobs_of_the_slot()` --
    not aborting, not a finished result waiting for its paste, request audio and
    `source_recording_id` equal to the slot's, the filter
    `_running_retry_of_the_slot` applies before it compares requests -- are
    each stopped with `_request_job_stop(delivery=history)`; a late result of
    theirs goes to history only. It used to stop `_active_request_token`'s job,
    which was wrong both ways: a retry R1 that had lost the token (a newer
    dictation was recorded and cancelled, or is still in flight) kept running
    beside a changed retry R2, and both delivered -- two history entries, two
    pastes of one text -- and a Retry of an older failure stopped whatever held
    the token, which could be the newest dictation: diverted to history only,
    never pasted. Now the newest dictation is left alone and keeps its
    `insert` delivery. The retry takes the overlay's token as every submit
    does: it paints and keeps its "Processing", Cancel on the overlay cancels
    it (`cancel_current_action` stops the token's job), and the newer job
    becomes a queued one that delivers by the normal order rules (its paste
    waits while a foreground job is active, and goes to its own window).
    The one cost: `_executor` has a single worker, so the retry starts only when
    the running job has ended -- behind a long local transcription that can be
    minutes, which the old stop cut short for the newest dictation at the price
    of discarding its paste. Cancel on that job's queue row frees the worker.
    **One job cannot be left running: a pending streaming finalize**
    (`_streaming_recording` with the microphone closed). It owns the session
    and only its own foreground result clears it; with the token moved to the
    retry its result would be a background one and the session would stay open,
    refusing every new recording ("Streaming transcript is still finalizing").
    Stopping it would be the diversion again, so the Retry is refused with a
    tray note ("The streaming transcript is still finalizing. Retry the last
    failed transcription when it has finished.") and works a few seconds later.
    Before this the comment at the guard said a pending finalize "is stopped by
    design". Tests: `test_a_retry_never_stops_a_job_of_another_recording`,
    `test_a_changed_request_retry_stops_the_running_retry_without_the_overlay_token`,
    `test_a_changed_retry_beside_a_newer_dictation_replaces_only_its_own_job`,
    `test_a_retry_waits_for_a_streaming_finalize_instead_of_stopping_it`. Two
    older tests had pinned the diversion and were rewritten to the new rule:
    `test_retry_last_transcription_proceeds_beside_another_recordings_job_when_the_microphone_is_closed`
    (`tests/test_controller_coverage.py`, a job in flight is no longer stopped)
    and `test_c_a_retry_of_an_older_failure_never_touches_a_newer_recording_in_the_store`
    (`tests/test_controller.py`: the newer recording keeps running, its state
    stays `transcribing` through the retry and its own completion deletes its
    audio).
  - **The ignored press is answered on the tray, never on the overlay**: it
    logs `retry_ignored_duplicate`, returns `False` and emits
    `busy_overlay_error` -- "A retry of this recording is already running with
    the same settings; cancel it first to retry again." -- the second half says
    what to do, since the first alone leaves the user with a button that does
    nothing. It does not go through `show_overlay_error`: that paints a red
    Error with a Retry button whenever `_overlay_session_active()` is false,
    which happens while the retry runs (`_active_request_token` is None after a
    newer dictation was cancelled), and that button is the press just refused.
    Tests: `test_a_second_retry_is_ignored_while_the_first_runs_with_the_same_engine_and_model`,
    `test_a_retry_with_other_request_settings_is_allowed_while_the_first_runs`,
    `test_the_duplicate_notice_never_repaints_an_overlay_no_session_owns` and
    their neighbours in `tests/test_controller_queue.py`.
  - **An Error without retry audio of its own offers no Retry**:
    `_on_transcription_failed` starts at `preserved_audio = False`, promotes
    only the job's own or the dying stream's bytes, else paints
    `error_action=OVERLAY_ERROR_ACTION_NONE` (also for aborted streams,
    unkept background reports, watchdog aborts without late bytes); the tray
    "Retry transcription" still reaches the slot.
    `_retry_guidance(owns_last_recording=)` says "this recording" only when
    the caller's persist wrote it.
  - Roads persist their own audio and key their marks by that id, skipping
    the mark when the write failed: the failure arm (a dying stream;
    `_teardown_active_stream_runtime()` returns the bytes, no
    `preserve_audio`), the abort, `cancel_current_action`'s batch branch
    (`_stop_active_capture` has no `persist_audio`), and the watchdog abort,
    which writes the slot only for late bytes.
  - `FakeLastRecordingStore` returns an id per save and answers `load()`.
- **Model-aware language selection**: `config.language_modes_for_selection()`
  feeds the Transcription tab, the overlay selector (persists for the next
  recording and stays usable while a recording or job runs; disabled
  `Lang: Auto` when auto is the only mode) and provider validation. Cohere never exposes Auto. The controller asks
  it through `_offered_language_modes()` -- the active engine's own model
  (`_selected_model_name`), never `model_size`, which is the local model:
  asked with it, every remote model with a list of its own (as of 2026-10-17: Deepgram
  nova-2 and nova-3, AssemblyAI, Speechmatics Enhanced and Standard; nova-2 and
  Standard were removed on 2026-11-24) showed, and `set_language_mode` accepted,
  the engine's default list (2026-10-17;
  `test_overlay_language_list_is_the_remote_models_own`).
- **Concurrent mode + cooperative cancel: a finished transcription is never
  discarded.** `concurrent_transcription_mode` (`insert` default /
  `history` / `cancel`): on a new recording the in-flight job inserts into
  its own captured window plus history / history only / is stopped, a late
  result kept in history.
  - Batch jobs share the `max_workers=1` executor and run in FIFO; a
    foreground result flushes the deferred older ones before pasting its own.
    The mode changes only delivery. A remote stream finalize has its own worker
    (`_stream_finalize_executor_for`) unless an older job is still working
    (`_has_undelivered_older_job`), else it could paste the later dictation
    first. A streaming dictation's live inserts wait for an earlier result
    for their window (`_stream_live_insert_held`, 2026-10-09); the order
    rule and every case it covers: `docs/agents/text-insertion.md`.
  - **The mode applies to every transcription in flight, not only the job the
    overlay shows** (review round 3, 2026-10-17).
    `_apply_concurrent_mode_to_jobs_in_flight` runs when a recording starts
    and acts on every job still computing -- not aborting, not
    `insertion_deferred` (a finished result waiting for its paste is not in
    flight, and its delivery is decided by its own rules). It used to act on
    `_active_request_token` only. Every older job had met the mode when a
    later recording started while it held the token, until a Retry took the
    token without a recording: the dictation that was in flight before it
    never met the mode (history-only: it still pasted; cancel: the retry was
    stopped instead of it). A running retry is covered too, deliberately: the
    mode is about what happens to transcriptions in flight when the user
    starts dictating again, not about which one the overlay shows, and
    leaving the retry out would let it paste into its old window during the
    new dictation in history-only mode, or run on in cancel mode. In cancel
    mode a retry is stopped like any job (`_request_job_stop`, delivery
    History): until a result arrives, its failed recording is still the retry
    slot and another Retry can run it; a result that still arrives goes to
    History only and resolves the failure as any delivery does
    (`_retire_retry_audio_delivered_by`), so the slot is empty afterwards.
    Tests: `test_a_new_recording_applies_history_only_to_every_job_in_flight`,
    `test_a_new_recording_in_cancel_mode_stops_the_dictation_and_the_retry`,
    `test_in_cancel_mode_a_stopped_retry_keeps_its_audio_until_a_result_arrives`,
    the `insert` control and `test_a_new_recording_does_not_touch_a_result_that_is_already_waiting`.
    The mode is applied once the microphone is open, for batch and streaming
    (`start_recording`, review round 4, 2026-10-23): a start the model's
    refusal, an unavailable streaming engine or a failed microphone open
    stops leaves every job in flight alone
    (`test_a_start_that_does_not_happen_leaves_the_jobs_in_flight_alone`,
    and the side that applies,
    `test_a_recording_that_started_applies_the_mode_batch_or_streaming`).
    Applied at the top of the method it demoted or stopped jobs for a
    recording that never began. What it costs: the Qt thread is blocked while
    the microphone opens, so the only moment a result can be delivered between
    the key press and the mode is the 25 ms event drain
    (`processEvents`) before the open; that result is held as waiting for its
    paste (a recording start is in progress), and a waiting result is not in
    flight, so it counts as finished before the recording started and the mode
    does not touch it.
  - **A finished result waits for a dictation, not for a retry**
    (`_should_defer_background_insertion`, round 3). The wait for the
    overlay's job keeps the live session coherent and delivers older results
    together with the newer one in token order. A retry holding the token
    (`_TranscriptionJob.is_retry`, set by `retry_last_transcription`) is an
    older recording's text, not that session: a dictation that finished
    before it used to sit as "Pending insert" until the retry ended, minutes
    with a local model. It now pastes at once, and the retry pastes when it
    is done (the same-window order rules still apply: the finished dictation
    is older than the retry in token order anyway). Behind a newer dictation
    nothing changes. Tests: `test_a_finished_dictation_pastes_at_once_while_a_retry_holds_the_overlay`
    and the control `test_a_finished_dictation_still_waits_for_a_newer_dictation`.
  - **Canceling a retry says "Retry canceled."** (`_canceled_text`, used by
    `cancel_current_action` and `cancel_queued_transcription`): the dictation
    behind it may still be transcribing, and "Transcription canceled." read
    as if that one had stopped. Clearing the whole queue keeps the general
    text, since everything stopped. Tests: `test_canceling_a_retry_says_it_was_the_retry`
    and `test_canceling_a_dictation_still_says_transcription_canceled`.
  - A `_TranscriptionJob` holds the target window, `background_delivery`
    and `aborting`. Foreground = token active, no newer recording, not
    aborting; `_new_recording_active()` excludes `_streaming_recording`.
    Progress/ready/failed use the same check; background progress never
    shows Processing; background handlers
    (`_handle_background_transcription_ready`) never reset foreground state.
  - Explicit cancel (row ✕, Clear queue, Cancel) goes through
    `_request_job_stop` (delivery `history`): sets `aborting`, cancels an
    unstarted future, marks the job's recording canceled
    (`_mark_job_recording_canceled`, keyed; unknown id only while
    foreground). Stopping the pending finalize clears the session so the
    next recording is not blocked. Remote batch providers skip each audio
    request whose body has not started. The same check observes Quit before
    shutdown marks individual jobs as aborting, including for audio-file
    workers that have no dictation job.
  - Queue rows scroll in `_queue_scroll` past `OVERLAY_QUEUE_MAX_HEIGHT`;
    `_apply_queue_scroll_height` keeps `OVERLAY_DETAIL_MIN_HEIGHT` using the
    *layout* sizeHint; `set_transcription_queue` re-asserts size after the
    loop drains (`_refresh_size_after_queue_change`), and hiding the queue
    returns the overlay to the normal compact size.
  - Clear the cancel hook after each batch run (cached transcriber).
  - Flush `_deferred_background_results` on every path clearing the blocking
    session: recording start/stop, stream abort and runtime failure (after
    teardown), `cancel_current_action`, `cancel_queued_transcription`.
    `_should_defer_background_insertion` / `_flush_deferred_background_results`
    take `ignore_active_transcription`: capture or start/stop always blocks;
    True on explicit cancel (`cancel_current_action` incl. "nothing to
    cancel", `cancel_queued_transcription`, `_abort_streaming_session`),
    otherwise the `_active_request_token` guard holds. Deferred tokens are
    always older than the active one, so delivering them first keeps token
    order; the running transcription delivers itself later, no duplicate.
    (Exception: while a retry holds the token nothing is deferred for it,
    see "A finished result waits for a dictation, not for a retry".)
    A `paste_paced` job (held by the restore-window pace, see
    `docs/agents/text-insertion.md`) passes the active-transcription guard
    (a capture still blocks unless immediate mode) and is flushed by the
    single-shot `_paste_pace_timer`, stopped in `shutdown`; a held group is
    put back with the wait it still owes. While the pace is all that holds
    it (`pace_held`), `_update_queue_overlay` leaves it out and
    `clear_transcription_queue` / `cancel_queued_transcription` skip it; a
    flush that defers it for a recording or a window clears the flag. The
    same timer runs a re-paste held by the pace (`_pending_repaste`) after
    the flush.
- **Every local engine cancels mid-run** via `set_cancel_check`, raising
  `TranscriptionCanceled`; else a canceled job holds the worker, its model
  and the shared lease: the next dictation queues behind it, and a later
  preload waits on that shared lease, so the overlay says "still loading"
  forever while each dictation quietly pays for its own isolated runtime.
  - `faster-whisper`: between segments. `Nemotron`: per 560 ms chunk.
    Cohere/Granite Node: reader polls per 0.25 s and kills the child (the
    request is already in flight); discarding the loaded model is the point,
    since freeing CPU and memory is what Cancel is for.
  - `onnx-asr`: `_install_cancel_hooks` wraps each `InferenceSession.run`
    with a per-call app-owned `RunOptions` (ORT never clears `terminate`); a
    watchdog polls every `_CANCEL_POLL_INTERVAL_S` (0.66 s to cancel a 4.46 s
    run). ORT's generic `Fail` maps to `TranscriptionCanceled` only when we
    asked; `transcribe_batch` serializes on `_inference_lock`; `close()`
    unwraps under `_model_lock` and `_inference_lock`: removing the wrappers
    mid-`recognize()` makes the watchdog set `terminate` on a `RunOptions`
    nobody passes, so the run finishes in full with no log line.
  - Check before the model load, not only before the run.
  - The check lives on `ITranscriber` (`transcriber/base.py`:
    `set_cancel_check`, `_is_cancel_requested` logs a raising check once,
    `_raise_if_canceled`); an overriding setter must call `super()`.
  - `base.canceled_download_is_a_cancel()` maps `ModelDownloadCanceled` to
    `TranscriptionCanceled`; `_preload_model_worker` reports it as a cancel,
    `run_benchmark_cases` raises `BenchmarkCancelled`.
- **The preload names its phase**: `_preload_phase` = `(generation, phase)`,
  phases download / load / `queued`; `_preload_phase_word` feeds the
  recording-start notice and streaming refusal. Clear it in both
  `_on_model_preload_done` and the `on_settings_changed` remote-engine
  cancel branch, or `_current_preload_phase()` answers for a finished one.
  The worker also keeps the runtime's latest progress line with its
  generation (`_note_preload_progress`); the load phase shows only the
  JavaScript package update's line (`local-models-and-downloads.md`), and
  the worker's `finally` clears the progress callback after the cancel
  check, each in its own `try`.
- **A preload must not hide a failed hotkey registration**: the
  `_preload_owns_overlay()` early return in `show_idle_status` sits below
  the four hotkey-error branches (`reload_settings` relies on them).
- **Cohere Transcribe 2 executes the language shown in the app** (2026-12-09).
  A saved language that a new model does not offer remains the user's
  preference. The recording, import, retry and runtime snapshots use Auto,
  which is the fallback shown by the app. The direct transcriber still rejects
  an unsupported explicit language before loading. This keeps the saved
  language available when switching back to a model that supports it.
- **A language change never reloads a runtime**: `language_mode` is in
  neither the cache key nor the preload key; `ITranscriber.set_language_mode`
  applies it when a job acquires the runtime. Restricting providers override
  `_normalize_language_mode`. `controller.set_language_mode` only persists
  and syncs UI. Guard: `tests/test_factory.py`.
  - **A queued recording keeps the settings it was recorded under**
    (owner wish and verified state, 2026-10-09). The snapshot is taken when the
    recording starts (`_start_batch_recording(replace(self._settings))` ->
    `_active_batch_settings`; streaming `_active_stream_settings`), is the
    `_TranscriptionJob.settings` and the `settings` argument of the worker, and
    covers language, engine, model and custom vocabulary alike. The worker takes
    the language from that snapshot when it acquires the runtime
    (`_get_or_create_transcriber`); acquisition is serialized by the runtime
    lease, so recording 1 in English and recording 2 in German run with their
    own language one after the other on one cached runtime. A switch while a job
    runs changes nothing for it, and it neither cancels nor reloads anything
    (the Cohere Node runner takes `language` per request, `local_webgpu_asr.py`
    `_language_arg`; it is a fresh runtime per job unless Keep ONNX model loaded
    is on, whatever the language). Delivery-time preferences -- paste mode,
    insert target, clipboard keeping, completion tone -- stay the current ones on
    purpose: they describe where text goes now, not how audio was made.
    Tests: `test_each_queued_recording_is_transcribed_in_the_language_it_was_recorded_in`
    and `test_a_language_switch_never_changes_or_reloads_queued_work`.
  - **A pick during a recording is for the next one** (2026-10-23, the overlay
    no longer locks its Lang button; `overlay.md`). The running recording's
    settings are the snapshot above (`_active_batch_settings` /
    `_active_stream_settings`), so neither its job nor a live stream sees the
    pick: the stream's runtime was told its language once, when the session
    started, and `set_language_mode` never touches a runtime. Pinned for batch
    and streaming by `test_a_language_pick_during_a_recording_applies_to_the_next_one`;
    reading `self._settings` at the stop instead of the snapshot fails both.
  - **Retry transcribes in the language the recording was made in; engine and
    model stay the current ones** (owner decision 2026-10-17, replacing the
    2026-10-09 rule that Retry used what is selected now; a user switches
    provider after a provider failure and retries, but the audio was spoken in
    one language). `retry_last_transcription` resubmits the kept bytes under
    `_retry_settings()`: `replace(self._settings)` with `language_mode` set to
    `_recorded_language_by_recording_id[_last_failed_recording_id]`, which
    `_persist_last_recording_audio(wav_bytes, language_mode)` fills where a
    recording's id is born -- the stop (batch and streaming), the watchdog abort,
    a dying stream, a cancel -- from the recording's own snapshot
    (`_open_recording_language`; the stream's `_active_stream_settings`).
    A streaming session is retried as a batch job in its stream's language. The
    overlay says "(recorded language: X)". Two cases keep the language selected
    now, as before, and the overlay says which applied: a recording this process
    has no language for (the store refused the write, an id from an earlier
    run), and a language the current engine and model do not offer
    (`language_modes_for_selection(engine, model, "batch")`, logged as
    `retry_recorded_language_not_offered`). The second is not passed on to the
    provider because each provider's own `_normalize_language_mode` then picks a
    stand-in -- Cohere forces German for `auto` (Canary, retired 2026-11-26,
    fell back to the first language of its list and translated) -- while the selection is one the user picked for the engine in use.
    A saved selection the engine does not offer either (it stays saved when the
    engine is switched, and the overlay's menu shows the engine's first language
    instead) is clamped to that first language, the overlay's own rule
    (`OverlayUI.set_language_options`), so the language named in the overlay
    text, the log (`using=`) and the startup notice is the one the provider
    receives. Before the review of 2026-10-17 (round 2) the selection was named
    as it stood: a stale Afrikaans on Deepgram nova-2 was reported while the
    provider's own normalization ran Auto.
    **One helper decides it for both roads**: `_pin_recorded_language(settings,
    recorded, recording_id)` returns the pinned settings and `True`, or the
    settings with the language that runs and `False` (the decision is
    `_language_a_retry_runs_in`; `_pin_recorded_language` writes the log line
    once); `_retry_settings` words the overlay text from it and
    `transcribe_unfinished_recording` uses it too. The restart road had its own
    unchecked pin until the review of 2026-10-17: a recording made in Auto and
    retried after a restart under a model without Auto (then Canary, now
    Cohere) was sent as `auto` and came out translated, and with recordings retention off the WAV was deleted after the
    wrong transcript was saved.
    **A fallback retry keeps its audio in the recordings folder, links it from
    its History entry and tells the tray** (review rounds 2 and 3,
    2026-10-17). The overlay's "do not offer the recorded language" line is
    overwritten by the first provider progress line, History stores no
    language, and the managed WAV was deleted after the success with "keep last
    recording" off, so the audio could not be redone in the right language.
    Round 2 kept the managed recording itself (marked failed, as a gap
    transcript's is); that was no copy at all: it is one slot, the next
    dictation replaces it, and the next start completes it -- deleting the WAV
    -- as soon as a History entry with its id exists (`main._complete_unless_gap`
    spares only a gap marker), so the tray promised audio that was gone by the
    next start (reproduced by the round-3 review with real futures). Now the
    job carries `language_fallback_from` (the recorded language; `_retry_settings`
    returns it as its third value and `retry_last_transcription` passes it on),
    and `_on_transcription_ready` calls `_keep_audio_of_a_delivery` (one method
    for this and for a gap transcript, below) before either road writes its
    History entry: the audio is saved as an
    unfinished recording and moved to the recordings folder under its own
    name (`UnfinishedRecordingStore.save` and `move_to`, the pair
    `_retain_unfinished_audio` uses), a name no recordings count prunes
    (`app_paths.ARCHIVED_RECORDING_NAME_RE` does not match it), and
    `job.source_audio_path` carries the path into the entry, which is what
    History's Retranscribe resolves (`history_audio.resolve_history_audio_path`).
    The managed slot then completes as for any success -- except where the
    copy could not be written (review round 4, 2026-10-23): completing it then
    deleted the only audio, so the recording is marked failed instead
    (`_LANGUAGE_FALLBACK_KEPT_RECORDING_MESSAGE`), kept until the next
    dictation or restart, as for a gap. The same holds where the History write
    was refused (`job.history_refused`, set by `_after_the_history_write` right
    after the write, on both roads): no entry links the copy, so nothing in the
    app leads to it except the managed recording (final review, 2026-10-23).
    What then becomes of the copy is decided by the store's answer to that
    failed mark (`_drop_unlinked_audio_copy`, follow-up review 2026-10-23): where
    the store took it the slot holds the audio and the copy -- a file no entry
    names and no count prunes -- is deleted, as `_return_unfinished_audio` undoes
    the unfinished-recordings road's copy; where it did not (the retry finished
    behind a newer dictation, whose recording replaced the retried one in the
    slot, or the job has no recording id) the copy is the only audio, stays, and
    the log names its path. The background road never completes a slot whose
    entry is missing. Recordings that fell back nowhere are
    kept or not as the retention settings say, unchanged. One
    `busy_overlay_error` tray notice names the language that ran, sent by
    `_announce_language_fallback` after the History write was tried (both
    roads), because only an existing entry makes "Retranscribe... in History"
    true: with the entry it points there; with the copy but no entry
    (`_append_transcript_history` answered None) it says the audio is kept and
    the transcript could not be saved, naming the folder the file really sits
    in -- the recordings folder, or the unfinished recordings folder when the
    move failed too (the file is then linked at the unfinished path, below);
    that wording is reached only where the slot could not hold the audio, since
    a copy the slot makes redundant is deleted; with no copy (never made, or
    deleted for that reason) it marks the managed recording failed itself and
    takes the store's answer (`_mark_last_recording_failed` returns it), and
    the entry decides the first half of the line. With an entry: "The audio
    could not be copied (see the log)" and that the last recording is kept only
    until the next dictation or restart where the slot took the mark, but "The
    audio could not be kept (see the log)." where it did not -- the retry
    finished behind a newer dictation, whose recording replaced the retried one
    in the slot, and the delivery retired the retry's own bytes, so no audio of
    it is kept anywhere (final review P3-1; the line used to promise the newer
    dictation's recording). Without an entry: "The transcript could not be
    saved to History (see the log)", then the same sentence about the last
    recording, or ", and the audio could not be kept." where the slot did not
    take the mark. The copy never
    takes the transcript down: `_keep_audio_with_transcript` catches
    whatever the store or the folder raises (`Exception`, logged with its
    traceback), since it runs before the History write; a saved file that
    `find` cannot answer for is logged as a warning (it may sit unlinked in
    the unfinished folder). A move that fails leaves the file in the
    unfinished folder and links that path (the next start offers it there, a
    second transcript at worst).
    After a restart `transcribe_unfinished_recording` keeps the file as the
    settings keep any recording (`_retain_unfinished_audio`) and, where they
    would delete it, in place the way a gap transcript's file stays, so
    History's Retranscribe offers it again with a language to pick; the startup
    notice's row is the surface there (no tray notice per row, on top of a
    dialog that already names the language). Tests:
    `test_a_fallback_retry_keeps_its_audio_in_the_recordings_folder_and_links_it`,
    `test_the_kept_audio_survives_the_next_start_and_the_next_dictation`,
    `test_a_fallback_retry_says_so_when_its_audio_could_not_be_kept`,
    `test_the_no_copy_notice_does_not_promise_a_recording_a_newer_dictation_replaced`,
    `test_the_fallback_notice_does_not_promise_history_when_the_entry_was_refused`
    (both folders), the
    negative control `test_a_retry_in_the_recorded_language_keeps_no_extra_copy`
    and, for the restart road, `test_a_fallback_language_keeps_the_recording_like_a_gap_does`.
    The language also travels to disk, so the same holds after a restart:
    `LastRecordingStore.language_mode` and the unfinished recording's file name
    (`docs/agents/persistence-and-history.md`), which the quit writes
    (`_keep_unfinished_recordings`) and the startup notice transcribes with
    (`transcribe_unfinished_recording`). The file names the language the
    recording was **made** in, never the one a fallback retry ran under: a job's
    own snapshot is used only for a recording this process never named
    (`_recorded_language_by_recording_id` wins), or the next start would pin the
    fallback for good. Where the fallback applied after a restart the startup
    notice's row says so -- `Transcribed in English, in History (Auto is not
    offered by this model)`: the language that ran, then the one the engine did
    not offer; its tooltip adds that the recording is kept and that
    Retranscribe in History can redo it in another language. The words come
    from `unfinished_recording_language_note(recording)`, which answers the
    pair of labels `("English", "Auto")` or `None` (the same
    `_language_a_retry_runs_in` decision, no second log line), handed to
    `UnfinishedRecordingsDialog(language_note=)` and asked right before each
    row's transcription -- outside the transcription's own `try`, through
    `_language_fallback`, which logs a note that fails and leaves it out (the
    exception used to become the row's failure, with the audio never sent);
    the dialog's `(ok, text)` contract is unchanged because many callers
    unpack it. History retranscribe and the Import tab
    take their settings from their own pickers at the click; that is where a
    wrong language is now corrected, no longer by switching and pressing Retry
    (the Import tab's "Use last recording" starts its language picker from the
    recording's own, `docs/agents/settings-dialog.md`). Tests in
    `tests/test_controller_queue.py` (`test_retry_uses_the_language_the_recording_was_made_in`,
    the streaming, dying-stream, failed-retry and unknown-language cases, and
    `test_retry_names_the_language_that_runs_when_the_selection_is_not_offered_either`),
    `tests/test_controller_quit.py` (the restart road for Cohere and
    Granite CTC, the note, a quit during a fallback retry, a stale selection
    named as what ran),
    `tests/test_unfinished_recordings_notice.py` (the row text, that the
    longest wording fits the status column, and a failing note).
  - **A transcript with a gap marker keeps its audio the same way** (follow-up
    of the round-3 review, 2026-10-23). `[no text returned for m:ss-m:ss]`
    (`transcript_has_gap`, `docs/agents/remote-providers.md`) names a stretch
    the user may need to listen to or transcribe again. Its audio was the
    managed last recording, kept by marking it failed -- the same single slot
    the fallback retry's audio had, which the next dictation replaces, so the
    stretch was gone as soon as the user dictated again (the next start
    already spared it: `main._complete_unless_gap`). `_on_transcription_ready`
    now also calls `_keep_audio_of_a_delivery` before either road writes its
    History entry (the one method the fallback retry uses too, so a transcript
    with both reasons gets one copy, not two): the same copy into the
    recordings folder (`_keep_audio_with_transcript`; the file's
    language tag is the recording's own, from
    `_recorded_language_by_recording_id`, else the job's own selection, as the
    quit road tags it), linked by `job.source_audio_path`, so History's
    Retranscribe offers it. `_mark_last_recording_completed` then completes
    the managed slot as for any success, unless the job links no copy, which
    is where the copy could not be written (or the job has no audio, or the
    copy raised anything at all, not only `OSError`; review round 4), or the
    foreground road's History write was refused (`job.history_refused`): there
    the managed recording is marked failed as before, the only copy until the
    next dictation. "Linked" is `job.audio_copied`, set only when the copy
    really exists, never a non-empty `job.source_audio_path`: with "Archive
    every recording" the job carries the archive's file from the start, and a
    failed copy left that path in place, so the slot completed and the audio was
    gone once a count pruned the archive file (follow-up review, 2026-10-23).
    The copy is made **even with "Archive every recording"**
    (final review P4-1, 2026-10-23; owner's decision to copy anyway): the
    archive's file is deleted by `_prune_recordings` after the count of newer
    recordings, while a recordings-folder copy under another name never was, so
    the entry links the copy and the gap's audio outlived the archive. Since
    2026-11-24 the copy is named `kept_*.wav`; the count never deletes it
    (D3 taken back 2026-11-25: part of its recording returned no text;
    `docs/agents/persistence-and-history.md`, audio retention). A job
    **with no recording id** (the store refused its bytes, so it marks nothing
    and its audio exists only in memory) gets `uuid4().hex` for the copy, as
    the quit road's copies do: `UnfinishedRecordingStore.save` refuses an
    empty id, which used to leave such a gap with no copy at all (final review
    P3-2). Without a gap nothing changes, and
    a gap raises no tray notice of its own: the marker is in the pasted text and
    in History, and the overlay stays Done. The import of the managed last
    recording (`transcribe_audio_file`, Import tab) does the same
    (`_keep_audio_of_an_imported_last_recording`: the import's own bytes, or
    the slot's file, through the same `_keep_audio_with_transcript`), and
    marks the slot failed where that copy failed. On a refused History write
    every managed import is reported as a failure and marks the slot failed
    (`_TRANSCRIPT_NOT_SAVED_REASON`, from the History retranscription review),
    and the gap's copy, which no entry links, follows the rule of the dictation
    roads: deleted when the store took the mark, kept with its path in the log
    when it did not (`_drop_unlinked_audio_copy`; before 2026-10-23 it stayed as
    an unlinked file, and a later import of the same recording added a second
    one under a numbered name). A managed import's `kept_path` is that copy or
    empty, so the user's own file is never what gets deleted. An import of any
    other file links the file itself, as before. Tests in
    `tests/test_controller_queue.py`:
    `test_a_gap_transcript_keeps_its_audio_in_the_recordings_folder_and_links_it`,
    `test_the_gap_audio_survives_the_next_dictation_and_the_next_start`, the
    background road, the archive case
    (`test_a_gap_transcript_whose_audio_is_archived_still_keeps_its_own_copy`,
    which runs the archive's pruning), the no-id case
    (`test_a_job_without_a_recording_id_still_gets_a_copy_of_its_gap_audio`),
    the copy-failed case, the archive-on copy-failed case
    (`test_a_gap_transcript_whose_archive_copy_failed_keeps_the_managed_recording`),
    the refused-History cases
    (`test_a_gap_transcript_whose_history_write_was_refused_keeps_the_managed_recording`,
    `test_a_refused_history_write_keeps_a_gap_copy_the_slot_cannot_hold`, the
    two fallback twins `test_a_refused_history_write_leaves_a_fallback_retrys_audio_to_the_managed_recording`
    and `test_a_refused_history_write_keeps_a_fallback_retrys_copy_the_slot_cannot_hold`,
    `test_a_refused_history_write_and_a_failed_copy_say_that_nothing_is_kept`
    and the negative control
    `test_a_plain_transcript_with_a_refused_history_write_still_completes_the_recording`),
    `test_a_fallback_retry_with_a_gap_keeps_one_copy` and the negative
    control `test_a_transcript_without_a_gap_keeps_no_copy`; in
    `tests/test_controller_coverage.py` the import cases
    (`test_an_imported_last_recording_with_a_gap_is_kept` and its copy-failed
    twin, the refused-entry pair
    `test_an_imported_last_recording_whose_entry_was_refused_leaves_its_audio_to_the_slot`
    and `..._keeps_the_copy_the_slot_refused`, and the control
    `test_an_imported_file_whose_entry_was_refused_leaves_the_users_file_alone`).
    `main._complete_unless_gap` still spares a gap transcript's recording at
    the next start, but only for what the controller kept on purpose (no
    linked copy) or a completion a crash cut off.
  - **A plain dictation completes its slot because its text reached the user**
    (corrected 2026-10-23). The earlier wording -- "a plain dictation whose
    History write is refused still completes its slot: its text was pasted" --
    was true only while the paste succeeded. With the History write refused
    **and** the paste failed (`_insert_text_at_target` returned False) the text
    exists only in memory, in `_undelivered_inserts` (the not-inserted rows),
    and completing the slot deleted the only audio it could be made again from
    with "keep last recording" off. The two failed-insert sites of
    `_on_transcription_ready` (the streaming tail and the batch text) now pass
    `delivered=False` to `_mark_last_recording_completed`, which then marks the
    slot failed (`_UNSAVED_AND_UNDELIVERED_KEPT_RECORDING_MESSAGE`) when
    `job.history_refused` is set. A refused write with a successful paste still
    completes (negative control above); so does a failed paste whose entry
    exists, since the text is in History. Tests:
    `test_a_transcript_neither_saved_nor_pasted_keeps_the_managed_recording`
    and `test_a_streaming_tail_neither_saved_nor_pasted_keeps_the_managed_recording`.
    Not covered: a result that joined the paste queue
    (`_deliver_foreground_through_paste_queue`) completes the slot before its
    deferred paste runs, so a refused write followed by a failed queued paste
    still ends with the text only in memory and the slot completed
    (`docs/agents/known-limitations.md`).
  - Model, engine or vocabulary changed between two queued recordings do reload
    the cached runtime when the second job acquires it (their identity differs);
    only language never does.
- **A save reloads the model only when the model changed**:
  `_transcriber_identity(settings)` describes what `create_transcriber`
  bakes in; reset only when it differs, preload
  (`_local_model_preload_needed`) only when the cache lacks it (a failed
  preload retries every save).
  - The preload overlay starts at zero and takes download progress from the
    worker. A finished worker's error keeps every attempted source's reason.
    Completion checks the outcome the worker recorded. A source's own
    cancellation message stays an error, as does a failure already reported
    before Settings requests a stop.
    During quit the worker stops without removing its staged files, even as
    the Settings download queue gives up its interest in them.
  - It lists every constructor argument and only those, per engine and for
    `local` per runtime, mirroring `_create_local_transcriber` (e.g.
    `silence_gate_threshold` is an argument only of a remote engine that
    splits a recording into parts, and of no local runtime since Whisper
    stopped streaming (2026-12-07); `keep_onnx_model_loaded` only the Node
    runtime's, `model_speech_detection_enabled` only Whisper's and Nemotron's).
    Auto-stop (`vad_enabled`) only builds the recording's energy detector,
    so changing it keeps the cached runtime.
    `_LOCAL_RUNTIME_FIELDS` in `tests/test_controller.py` covers reload and
    reuse with non-default values. Remote:
    `_ENGINE_MODEL_FIELDS[engine]`, `_ENGINE_KEY_FLAGS[engine]` indexed
    strictly, both covered for every engine by a test.
  - Keys are not in `AppSettings` (`has_*_key` flips only on add/remove;
    a changed provider shows in `settings.engine`): both save paths (incl.
    the key-failure arm) emit `provider_keys_changed` with the provider
    names before `settings_changed`; `main` routes it to
    `controller.invalidate_transcriber_credentials`, scoped to those
    providers. Emit order, not `connect` order, orders them. The identity is
    a `NamedTuple` (`_TranscriberIdentity.engine`).
  - A new remote lease checks the credential store's revision for the
    committed fallback mode before reusing or building a runtime. The
    settings snapshot may predate the save, or the settings file may be
    unreadable during notification. A mode change during construction
    invalidates that cached runtime for the next lease even if the mode
    returns to its earlier value. An overlapping lease builds its own runtime
    with the current credential store. A local cache and a runtime already
    leased to a job stay in use.
- **Worker `finally` bookkeeping cannot skip the release**
  (`_transcribe_worker`: logged bookkeeping, release in an inner `finally`).
- **Evict the cached transcriber before closing it**
  (`_reset_transcriber_cache_locked`,
  `_reset_resume_sensitive_transcriber_cache`), so a raising `close()`
  leaves nothing dead cached.
- **Never close an in-use runtime** while `_transcription_runtime_active()`
  (breaks a keep-loaded ONNX subprocess or a live Nemotron stream);
  `reload_settings` defers via `_pending_transcriber_cache_reset`. Work
  acquires a `_TranscriberRuntimeLease`: one owns the shared cache,
  overlapping work gets an isolated close-on-release runtime so Qt never
  waits behind inference; preload waits off-thread for the shared lease;
  only a shared owner applies deferred reset/close. Canceled workers count
  as active until released. Terminal signals follow hook clearing and lease
  release. Shutdown marks closed first, ignores late signals, lets the final
  owner close. Resume uses the same admission lock.
- **A wake from sleep loads the kept ONNX model again** (2026-11-24, owner's
  log: 12 resumes in a month, the next dictation 7.8-13.1 s for short clips
  against a median of 0.74 s, the load hidden in `transcribe_ms`).
  `handle_system_resume` closes an idle Cohere/Granite runtime (its WebGPU
  device does not survive the suspend) and then, only if it closed one (so a
  model whose download was canceled or failed is never fetched because the
  PC woke up), and when the engine is local, the model is a WebGPU one and
  "Keep ONNX model loaded" is on (`_resume_preload_wanted`), starts
  `_resume_preload_timer`:
  - First attempt after `RESUME_PRELOAD_DELAY_MS` (3 s; the GPU driver may
    not be back at once), then `_run_resume_preload` starts an ordinary
    preload (`_start_local_model_preload(after_resume=True)`) only if
    `_local_model_preload_needed` -- so a dictation that came first and
    loaded at first use, or a second resume while the runtime is in use
    (kept by the in-use rule above), loads nothing twice. A matching
    preload already running is left alone and keeps the attempt budget.
  - A dictation during the load waits for that preload
    (`_wait_for_selected_model_preload`), as after startup: no second load,
    and the lease rules above apply unchanged.
  - A failed attempt is not recorded against the key (`record_failure=False`
    in the worker; recorded, the next dictation would raise "could not be
    loaded" instead of loading), is not painted as an Error, and is retried
    after `RESUME_PRELOAD_RETRY_DELAY_MS` (10 s), `RESUME_PRELOAD_MAX_ATTEMPTS`
    (3) attempts in all; then `resume_preload_gave_up` is logged and the next
    dictation loads at first use, as before 2026-11-24. Several resume
    notifications that each close a runtime restart the timer and the
    budget. The failure handler drops `_preload_future` before returning to
    the idle line: the worker reports before its `finally` releases (and, for
    a failed load, closes) the runtime, so the future is not done yet and
    `show_idle_status` would refuse while the progress poll is already
    stopped (review finding: the "Loading" line stayed for good).
  - It paints only where a delayed writer may (`_preload_line_may_paint`,
    shared with the 600 ms progress poll): never over a session, a Done or
    an Error result, or a detail being read. A successful load whose line
    the user is reading returns to the idle line once the reader lets go
    (`_return_to_idle_after_preload_line`, rechecked every 1 s).
  - Not changed: the runtime is still closed on every resume (recreating
    the GPU backends is why), so a wake costs one background load (2-8 s of
    GPU work) whether or not the user dictates.
  - The log separates a load that still happens inside a transcription:
    `transcription_timing ... load_ms=N transcribe_ms=M`, N from the
    Cohere/Granite runtime's `runtime_start_ms_total` before and after
    (spawn to "ready"), M without it; `load_ms=n/a` for runtimes that do not
    count their starts.
- **A quit is bounded by a native watchdog** (2026-10-03): `main` arms
  `faulthandler.dump_traceback_later(QUIT_WATCHDOG_TIMEOUT_S, exit=True)`
  into the session's `crash.log` (below; until 2026-10-23 a second handle
  on `dictation.log`, which made a log rotation during the quit fail and the
  handler drop every later line) before teardown in `aboutToQuit`, and logs
  `app_exec_returned` with every non-daemon thread still alive. Why: a quit
  once removed the tray icon and kept the process alive until Ctrl+C, with
  nothing in the log; Ctrl+C cannot reach a thread blocked in native code,
  and no Python thread runs once finalization starts. Measured: a thread
  that never ends now exits the process after 15 s with its stack logged.
  The hang's own cause is still unknown; the next one names it in the log.
  The tray's Quit reaches `app.quit` only after the quit window below is
  done, so a deliberate wait is never cut short by this watchdog.
- **The first `aboutToQuit` handler stops new transcription uploads.**
  The tray and Settings shut down before the controller, and Settings can
  wait for a worker. Publish the shared transcription shutdown flag before
  either begins. The controller also publishes it on direct shutdown.
- **Every crash leaves a trace, and the next start says how the last session
  ended** (owner's report 2026-10-23: after a crash and a restart the log
  seemed to hold only post-restart lines). `logger.start_crash_reporting`,
  called by `main` right after the session marker:
  - `faulthandler.enable(crash.log, all_threads=True)` for the process
    lifetime (`logs\crash.log`, held open; `CRASH_LOG_MAX_BYTES` 1 MB, then
    `crash.log.1` at the next start, one kept). Python logging never sees an
    access violation in Qt or a C extension. Each session writes a start
    line, the quit watchdog (`_arm_quit_watchdog`) a "quit
    started" line, and `main` an end line after `app_exec_returned`. When
    faulthandler cannot be enabled after the start line, an "unavailable"
    line follows it and the next start says nothing about that session:
    nothing watched it and its end line would never come.
  - At start, before the crash log is opened (so a log that cannot be
    opened still gets the report), the previous section is read back, up to
    `CRASH_LOG_MAX_BYTES` from the end (a longer section is read from its
    end; until 2026-10-23 only 256 kB were read, and a section with longer
    dumps went unreported). Three outcomes:
    - Ended cleanly with no faulthandler output: nothing is logged.
    - Quit started, no end line, no output: INFO
      `previous_session_stopped_during_quit` ("for example by a Windows
      shutdown or restart"). Qt emits `aboutToQuit` from inside
      WM_ENDSESSION and calls `quit()` (measured 2026-10-23 with both
      messages sent to a Qt window; WM_QUERYENDSESSION emits
      `commitDataRequest` and answers 1), and Windows may end the process
      once WM_ENDSESSION returns, before `app.exec()` does -- so a shutdown
      looks like this. Reported as a crash, every reboot logged a warning and
      doubled the next "Copy diagnostics"; the marker name deliberately does
      not contain `previous_session_end`, so the copy does not reach back.
      Not tested on a real shutdown; a kill during a quit looks the same.
    - Anything else (no end line and no quit line -- a crash, a kill, a
      power loss --, or any faulthandler output): WARNING
      `previous_session_end clean_quit=yes|no quit_started=yes|no
      native_trace_lines=N crash_log=... session_started=<time> pid=<pid>
      version=<v>` (copied from the section's start line, both reports)
      with an excerpt, so
      `dictation.log` alone tells the story; "Copy diagnostics" then starts at
      the previous session's marker instead of the current one. The excerpt
      is the last dump (from its "Fatal Python error" / "Windows fatal
      exception" / "Timeout (" header; earlier ones are counted): whole up to
      `CRASH_TRACE_MAX_LINES` (300), otherwise its first 20 and last 280
      lines. faulthandler writes the header first and the crashing thread
      ("Current thread") last, after every other thread (measured
      2026-10-23), so keeping only the tail lost the fault's name.
  - `install_exception_logging` logs `sys.excepthook` (PySide6 reports a
    slot's exception there), `threading.excepthook` and `sys.unraisablehook`
    (ctypes callbacks, `__del__`) with the traceback, then calls the replaced
    hook even when logging raises; idempotent. They went to a stderr the
    windowed build lacks.
  - `install_qt_message_logging` installs Qt's message handler: each
    message as `qt_message category=... text` at its type's level (debug
    below INFO is dropped, critical as ERROR, fatal as CRITICAL), at most 20
    times per session per text with numbers and `0x` pointers ignored (a
    warning on every window move cannot fill the log; the count starts over
    past 500 different texts, so it stays bounded), and a message raised
    while logging is dropped instead of recursing. Qt's warnings went to
    stderr too: the "Timers cannot be stopped from another thread" before the
    retranscription crash was written nowhere. Consequence: they no longer
    reach the console (`QT_FORCE_STDERR_LOGGING`) and debug output enabled by
    `QT_LOGGING_RULES` is dropped (`docs/advanced-setup.md`). Qt's default
    handler is put back by `atexit`: a Qt message from a finalizer in the
    interpreter's last collection, into the Python handler, crashed the
    process with an access violation (reproduced 2026-10-23, 0xC0000005).
  - **Handled exceptions are not presented as a crash** (2026-11-24; the
    owner's log held three dumps `Windows fatal exception: code 0x8001010d`
    in sessions that ran on for hours or days, and a WARNING
    `clean_quit=yes` with 37 trace lines). faulthandler on Windows dumps
    every exception whose code has the top bit set, also one caught a
    moment later (only C++ and CLR codes are skipped), and Python 3.12
    offers no switch for it: `faulthandler.enable` takes only `file` and
    `all_threads`. So the reading side filters
    (`_split_handled_exceptions`): a Windows-exception dump is handled when
    it comes before the clean-exit line of a session that quit cleanly (it
    survived it; `main` writes that line before the interpreter joins threads
    and tears Qt down, so a dump after it is a crash in that teardown and is
    reported as one) or its code is an
    RPC/COM HRESULT `0x8001xxxx`, which Windows' RPC runtime raises and
    catches inside one call. Handled dumps are left out of
    `native_trace_lines` and the excerpt and counted as
    `handled_exceptions=N`; a clean quit with only handled dumps logs INFO
    `previous_session_handled_exceptions count=N exceptions=...` (the name
    avoids `previous_session_end`, so "Copy diagnostics" does not reach
    back). Not filtering at write time: the alternative, no faulthandler on
    Windows, would lose the real crashes' stacks.
    0x8001010d is RPC_E_CANTCALLBACK_INPUTSYNC: an outgoing COM call made
    while the thread handles an input-synchronous message (a `SendMessage`
    from another thread or process). All three dumps name the Qt thread in
    `app.exec()` with no Python frame above it, so the call came from native
    code inside Qt's event loop (accessibility/UI Automation, OLE clipboard
    or text services are the candidates; not narrowed further in the
    30 minutes spent). The call fails with that HRESULT and its caller goes
    on; the sessions kept running, so it is harmless for the app.
  - A section with no quit mark and no trace names a Windows start since
    the session began (`windows_started_since=<time>`, boot time from
    `GetTickCount64`): the owner's three such sessions (2026-10-25,
    2026-11-04 twice) each ended with an unexpected Windows shutdown
    (Kernel-Power 41 / EventLog 6008 in the System log), not an app crash.
    The app cannot tell that from a kill or an untraced death, so it stays
    a WARNING; the field only says Windows has started since.
  - A start that cannot open `crash.log` reports the previous session but
    writes no start line, so the next start finds the same section; it is
    not reported twice since 2026-11-24: `_already_reported` looks for the
    session's `session_started=<time> pid=<pid> version=<v>` in
    `dictation.log` and `dictation.log.1` first.
  - The session of 2026-11-08 logged `app_quit_started` at 2026-11-15
    03:03:20 and nothing after: Windows' System log has a restart chosen from
    the Start menu at 03:03:18 (User32 1074), so Windows ended the process
    inside WM_ENDSESSION, as described above; the next start reported it
    correctly as `previous_session_stopped_during_quit`. A hang during that
    quit would have left the watchdog's "Timeout (" dump; there is none.
  - Not changed, and why: `dictation.log` stays `RotatingFileHandler`
    (append, 1 MB x 3 backups). Verified 2026-10-23 that a restart never
    truncates it (the owner's file held the sessions of 17 and 22 October);
    the "outdated" `dictation.log.1` is a size backup. Per-session files would
    only rename the problem. The size bound applies at each start, so dumps
    of handled exceptions cannot pile up across sessions.
  - `install_qt_message_logging` writes Qt warnings that describe the system,
    not the app, at INFO (`_QT_INFORMATIONAL_WARNINGS`: "monitorData: Unable
    to obtain handle for monitor ..., defaulting to 96 DPI.", seen around
    display wakes).
- **The tray's Quit asks first when work is pending** (owner decision
  2026-10-09; `quit_dialog.QuitCoordinator`). `quit_pending_work()`
  (`PendingQuitWork`) counts an open recording, jobs still transcribing,
  finished results held for their paste (window, recording, pace, a held
  re-paste) and the not-inserted rows. A canceled job with known text
  awaiting a final callback still counts. With nothing pending, quit as
  before. Otherwise a fixed-size tool window offers Wait and insert /
  Quit now, keep the
  recordings / Don't quit. Wait calls `hold_for_quit()` on every 250 ms
  poll: it stops the open recording (transcribed and inserted as usual). A
  new recording during the wait calls the quit off (owner decision
  2026-10-09; it was refused until "Don't quit" before): `start_recording`,
  past its capture and finalize guards, clears the hold first -- so the next
  poll cannot stop the new recording --, emits `quit_canceled_by_recording`
  (the coordinator closes the window as for "Don't quit") and sends "Quit
  canceled by the request to record" to the tray (worded so it stays true
  when the start is refused); a start refused further down leaves the quit called
  off as well. The coordinator quits once `can_wait` is
  false -- which includes `paste_settling`: the last paste's restore window
  (`_paste_pace_wait_s`) and its target check must be over, or the quit
  flushes the restore under a late-reading target (review of 3ee1e23); a
  settling paste alone does not make Quit ask. A failure during the wait
  or remaining unsaved text stops automatic exit. The dialog reports
  the problem and waits for Quit or Don't quit. Don't quit, Esc and the
  title bar's close call `release_quit_hold()`. A tool window, because
  `window_focus` never picks one of ours as a paste target: a wait's paste
  into "the current window" reaches the user's window, not the dialog.
  SIGINT/SIGTERM still quit at once.
- **A quit keeps every recording that has no transcript**
  (`_keep_unfinished_recordings`, from `shutdown` before the jobs are marked
  aborting): the open capture, each job still transcribing (its request
  audio), the Retry slot and `_older_failed_audio`, written to the
  `UnfinishedRecordingStore` under the job's recording id ("" gets a fresh
  uuid) and its `created_at` (Retry entries through
  `_recorded_at_by_recording_id`, filled at job registration). Left out: a
  finished result waiting for its paste (its text is in history) and an
  aborting job (the user stopped it). One recording reached twice (a retry
  of the slot's bytes) is written once. Why: the managed last recording is
  one slot, so a quit with a queue lost every older recording. The set is
  `_recordings_without_transcript`, which the stop's securing uses too
  (since 2026-11-24 every such recording is written when the slot moves on,
  `_secure_recordings_without_transcript`; the quit's save skips those ids).
  Batch and streaming workers publish completed text on their job before
  runtime cleanup and the Qt signal. Quit closes publication and writes any
  such result already available to History, including a late result of a
  canceled job. Qt takes ownership on normal delivery. Quit adds no paste or
  notification. It retires the matching Retry audio only after History took
  the result and, when required, the job retained its audio copy. A refused
  History write leaves that recording available at the next start. The
  streaming partial path is described in [streaming.md](streaming.md).
- **The WebGPU runner exits on `shutdown` and stdin EOF**
  (`webgpu_asr_runner.mjs`). ONNX Runtime's native WebGPU handles can keep
  Node alive after the request loop, holding resources after the parent
  crashes. Await the stdout write callback before exiting so the last
  response also reaches a reader on POSIX, where pipes are asynchronous.
  The explicit shutdown changed quit with a loaded Cohere runtime from
  2.2 s to 0.4 s (2026-10-03).
- **`LastRecordingStore.selectable_path()` alone picks "Use last
  recording"**: the newest of the managed WAV and the newest *archived
  recording* in the recordings folder; a recoverable managed one wins. An
  archived recording is a file named by `app_paths.ARCHIVED_RECORDING_NAME_RE`,
  the rule the retention count prunes by (one definition, shared; it used to live
  in `controller.py`). The folder also holds copies that History entries link
  (gap and fallback transcripts, kept unfinished recordings: `kept_*` since
  2026-11-24, `unfinished_*` before) and untranscribed `unfinished_*` files:
  taking the newest `.wav` of any name could answer one of those instead of the
  newest dictation's archive file whenever it was newer (2026-10-23).
- **Selected local models are strict**: transcription waits off the Qt
  thread for the exact snapshot's preload; never use a fallback model.
  Preload results and cancel are generation-scoped. A user cancel discards
  finished Hub staging for that generation unless a download still needs it.
  Settings-driven preload replacement leaves finished Hub files resumable.
  Batch may use an
  isolated same-settings runtime while a stream leases the shared one.
- **`_TranscriberRuntimeLease.release()` always hands back, swallowing
  (incl. `BaseException`) a failed close and a failed deferred reset**:
  `_close_cached_transcriber` catches only `Exception` and `_released` is
  set first, so an escape stranded `_transcriber_runtime_lock` and the
  terminal signals of `_transcribe_worker`, `_finalize_stream_worker` and
  `_preload_model_worker`. `_release_transcriber_runtime`'s `finally`
  returns the lock and use count; a failed reset leaves
  `_pending_transcriber_cache_reset` for the next release.
- **A lease of an in-process ONNX runtime is also what holds back a paste's
  read receipt** (2026-11-25; `_runtime_holds_interpreter`,
  `_TranscriberRuntimeLease.may_hold_interpreter`,
  `_paste_may_be_announced`). Such a lease registers itself in
  `_interpreter_holding_leases` in its constructor -- the last statement of
  an acquisition, so no failure path of `_acquire_transcriber_runtime` has
  to undo it -- and leaves that list in `release()`'s `finally`, after the
  hand-back. Why, the measurements and which runtimes count:
  `docs/agents/text-insertion.md`, "No transcript is announced while an
  in-process ONNX runtime is in use". A runtime that starts keeping the
  interpreter lock for long stretches belongs in
  `config.LOCAL_INTERPRETER_HOLDING_*_MODEL_SIZES`.
- **Clear an owner flag before disposing** (`orphan = None` before the close
  in `_acquire_transcriber_runtime`'s shutdown branch; else a double close
  replaces `TranscriptionCanceled`).
- **Workers emitting after `finally` need a last-resort `except
  BaseException`** that reports, not re-raises (`_transcribe_worker`,
  `_finalize_stream_worker`, `_preload_model_worker`); else the overlay
  sticks in Processing, `_streaming_recording` stays True, or
  `_preload_phase` goes stale. `_acquire_transcriber_runtime`'s two cleanup
  arms are `BaseException` but re-raise (the lease is still `None`).
- **Error-path cleanup must not raise, nor precede its release**:
  `_teardown_pending_stream_connect` is exception-tight and both arms
  release in a `finally` (`Thread.start` once skipped
  `runtime_lease.release()`). Re-derive an arm's guarantees when adding to it.
- **Copying an exception arm copies its preconditions**: the preload's
  `except BaseException` starts with `_preload_generation_was_canceled`,
  or a cancel lands in `_preload_results` and `toggle_recording` re-raises it.
- **Transcription stays threaded, not a subprocess** (CTranslate2/ORT
  release the GIL; a subprocess breaks preload latency and streaming).
- **Local streaming/runtime state is generation-scoped**: workers own
  immutable sessions; Nemotron keeps native objects until retired workers
  exit. The ONNX Node parent serializes lifecycle/stdin with bounded reader
  state and absolute deadlines and kills a timed-out or poisoned child; the
  JS server serializes requests and rejects oversized lines/bad WAVs early.
- **Completion tone** (`completion_beep_enabled`, `completion_beep_tone`,
  default off/chime): after a successful insert (foreground, queued
  background, re-paste) via `_play_tone` on a short-lived thread (only the
  start beep is synchronous). Never for streaming appends, history-only or
  failed inserts. `Thread.start` is guarded (any `Exception`, so a `MemoryError` too): a
  `RuntimeError` there once reported a landed paste as failed and armed a
  duplicate Insert. One tone
  per coalesced paste, and one for a re-paste during a session. With a
  paste target check configured the tone waits for its answer
  (`_on_paste_target_checked`, at most `PASTE_TARGET_CHECK_TIMEOUT_MS`) and
  is not played when it says "not a text field"
  (`docs/agents/text-insertion.md`); a check that cannot start plays it at
  once. It is skipped when a recording other than the one open at the
  paste started before the answer (`_recording_started_since`, 2026-10-03
  review): the delayed tone would reach that recording's microphone. A
  queued paste mid-recording keeps its tone, as before the check.
- **A microphone that stops delivering mid-recording ends the recording
  through the normal stop** (2026-11-24, `_end_stalled_recording`, called by
  the capture health poll, `docs/agents/audio-capture.md`):
  `stop_recording(drain=False)` -- the stall outlasted the hard limit or
  PortAudio reports the stream stopped, so no backlog is owed and nothing
  waits on the Qt thread -- persists, archives, gates and submits the audio
  captured so far like any stop (streaming: the finalize), and
  `busy_overlay_error` sends the tray line. Every last-recording mark is the
  stop's own, keyed by the id its persist returned.
