# Known limitations

Accepted, recorded defects and gaps, condensed from the list moved out of
`AGENTS.md` on 2026-09-30; the measurements and history behind each entry are
in `docs/learning-log.md` and git history. Record a new one here, not in
`docs/ROADMAP.md`.

Verbatim pre-condensation text: `git show e608f86:docs/agents/known-limitations.md` (original AGENTS.md: `df2642a`).

The December whole-application review records the current follow-up limits
for Windows paste timing, device identity, existing export targets,
Fun-ASR proxy setup and other programs sharing the runtime cache in its
[remaining limits section](../full-application-review-2026-12-02.md#remaining-limits).

Additional limits from the December 19 desktop review:

- P3, hypothetical, medium effort. Download, benchmark, import, connection and update workers can retain Settings after a test disposes it. Releasing the last reference on a worker could hang Qt. The running app normally keeps Settings alive. Preserve the final delivery of results during shutdown before moving those workers to weak receivers.
- P3, real, medium effort. Quiet clips with signal can accumulate as kept WAVs outside the archive quota even with archiving off. The user can remove them via the recordings folder. A management view could show age and size and let users delete selected files without automatically deleting untranscribed speech.
- P4, hypothetical, low effort. Some users may have trouble distinguishing teal Done from green Listening by color alone. The visible state name and microphone activity remain distinct. Test with affected users before choosing another hue.

Additional limits from the December 18 continuation, tracked against the same review:

- P3, hypothetical, high effort. A file replaced and restored between native WAV identity checks could feed a different segment to a device retry. Preventing this requires an immutable snapshot for the full input.
- P3, identified by inspection on a locked recovery store, medium effort. If a partial stream's durable audio copy fails, its History link can be unavailable after the managed slot rotates. A later recovery WAV is offered separately.
- P3, hypothetical, high effort. After a canceled SDK generation has retired, events arriving beyond the bounded disconnect wait cannot change that session's result. Reusing them could mislabel a later dictation.
- P3, hypothetical, high effort. External replacement of a user-managed archive at or after the History commit can change what its path plays. Recheck against the snapshot before cleanup of any secured WAV. Only an immutable History copy could preserve every original beyond import and archive rotation.
- P4, reproducible, low effort. An all-removed background result ends without its own success notice while a newer recording owns the overlay. The newer recording stays visible.
- P4, reproduced, medium effort. Removing a filler from mismatched quotation styles or nested guillemets with spaces on both sides of the inner marks can leave an empty pair, as in `»Eine « äh » Frage«`. A spaced inner opener can also be the outer closing mark. Keep that ambiguous pair to avoid joining unrelated quotations.
- P4, reproduced, medium effort. In languages without spaces between words, removing a quoted filler immediately after a word can leave empty quotes. A mark attached to a word can denote inches or possession. Treating every such mark as an opener can join separate words later in the transcript.

- **A roll-back that could not finish can leave a model listed as installed
  with set-aside copies on disk** (2026-12-08, final review of round 41, P4,
  recorded only). When a ModelScope publication fails and its undo cannot
  put every file back, `PublishBlocked` says the model is incomplete until
  the next download, which repairs the folder first. If the only file still
  missing at its final name is not one of the layout's required files
  (`NOTICE`, `LICENSE`), the Models tab lists the model as installed (the
  inventory checks only the required files), so no download follows by
  itself, the text's "until the next download" never arrives, and the
  set-aside `.ms-old` copies (hundreds of MB for the weights) stay on disk
  until that model is downloaded again or deleted. The model itself loads
  and runs. Fix sketch: let the inventory, or the start of a load, run
  `restore_interrupted_publication` when a `.ms-old` file sits in a pinned
  model's folder, under the download slot.
- **A killed publication can leave verified files with optional files missing**
  (2026-12-09, P3). If publication finishes replacing existing files, then
  stops while adding files that had no old version, the next repair treats
  the replacements as committed and discards their set-aside copies. The
  remaining new files can still be installed on retry. If Cancel removed
  the staged files, that retry needs a reachable source. Reproduced with
  Cohere's file layout by keeping the new config and generation config
  while the tokenizer config was still absent. The runtime-required files
  remained present in the probe. A journal of the files in the publication
  and whether each had an old version would let recovery finish or undo
  the whole operation, about half a day including crash tests.
- **A signal between "resource held" and "flag set" can strand it.**
  `incremented = True` in `_acquire_transcriber_runtime`, `acquired = True` in
  `_download_local_model_in_subprocess`, and the `try:` after
  `coordinator.acquire(...)` in `_download_model_for_preload` /
  `run_coordinated_download`. Only a `KeyboardInterrupt` hits it, and the GUI app
  cannot raise one (its download script `scripts/download_model.py` and a
  download worker child may): `main._install_signal_handlers` replaces Python's SIGINT
  handler with one that only calls `app.quit()`, and nothing else raises
  asynchronously (checked 2026-10-03). Kept as depth: every fix reshapes
  locking and moves the window (~3 h, no gain). Only the cross-process
  download lock was closed (its loser is every other process).
- **`_teardown_pending_stream_connect` swallows a `KeyboardInterrupt`**
  (`except BaseException` by design, best-effort cleanup). Unreachable for the
  reason above. Kept 2026-10-03: the swallow is what keeps the arms'
  `_reset_streaming_state` reachable; re-raising after each arm finishes is
  ~2 h over three call sites for no user-visible gain.
- **The download slot is not enforced across Windows user accounts**: the lock
  lives under each user's `%APPDATA%` (`appdata_root() / "locks"`); two
  accounts sharing one Model Folder can corrupt it. Not an offered configuration;
  `_download_lock_dir`'s docstring says why the lock is not in the cache.
  Kept (2026-10-03, owner decision needed): a machine-wide lock location
  (`%PROGRAMDATA%`) needs a permissions design for a configuration nobody
  uses; about 2 h plus the decision.
- **With a custom Model Folder, a faster-whisper copy only in the default HF
  cache cannot be deleted from the Models tab**: the inventory answers
  "loadable from Model Folder" (`WhisperModel(download_root=...)` reads one
  root). `cached_model_paths` / `delete_cached_model` still reach it. Fix needs
  per-model paths in the scan subprocess protocol. Kept (2026-10-03): the
  scan side is about an hour, but the Models tab needs a row state "in the
  default cache, not used" (`settings_dialog_local.py`, another owner's file),
  about 3 h with its layout tests.
- **The batch speech check lets much noise through, by design.** With its
  amplified second scan, the SYNTHETIC calibration skips a knock 1 time in
  50, typing at 160 wpm never, a fan rarely, a thump 32 times and room tone
  just over the gate about 40 times in 50; the second scan is the price of
  never skipping quiet speech. A speechless recording longer than
  `SILERO_BATCH_MAX_SCAN_S` (30 s) is never skipped (incomplete scan).
- **In a noisy room the batch speech check can skip one short quiet word**
  (P3, accepted by the owner 2026-10-01). With fan-like noise at 0 dB SNR, a
  single word of 140 ms near the lowest settable threshold (0.0005) scored
  0.072 as recorded and 0.135 amplified -- under the 0.15 cut -- and was
  skipped in 1 of 50 seeds (review of 4298c8a). The calibration holds no
  noisy-room speech, so the cut was never set against it. Lowering the cut
  lets more noise through; a noisy-room speech set is what would settle it.
- **The batch speech check is off for a stop that comes before its model
  loaded**: the stop is transcribed as before (`silero_speech_seconds=loading`)
  rather than waiting on the Qt thread. Only the first second or so after
  start, or after turning the gate on, is affected. Kept (2026-10-03, by
  design): a stop inside that window needs a recording shorter than the
  graph's load (0.1-0.3 s); waiting for it would freeze the Qt thread.
- **The energy gate's numbers are synthetic; the speech check's noise side
  is too**: `samples/benchmark_sample.wav` (from
  `scripts/generate_sample_audio.py`) is sine tones, so do not move the
  energy threshold on synthetic evidence. The Silero cuts were calibrated on
  real speech (six LibriSpeech excerpts in `tests/data`, 25 clips and the
  owner's recordings, aggregates only) but on SYNTHETIC non-speech only: no
  recorded cough, fan, room or keyboard was measured. Kept (2026-10-03,
  needs the owner's recordings): nothing here can be fixed without them.
- **Remote batch parts are independent**: a sentence across a cut is split,
  language detection runs per part, no previous-part prompt (vocabulary goes
  with every part). A cancel between parts discards finished parts (audio
  stays reachable via Import/recovery, not Retry). Cancel and Quit can stop a
  new upload after connection setup. An HTTP request whose body has started
  runs on until its socket bound. For Google Gemini
  that bound is 120 s plus the part's length (`_REQUEST_BASE_TIMEOUT_S`, the
  request is synchronous), so up to about 32 minutes for a 30-minute part.
  By design: a previous-part prompt differs per provider and is not offered
  by all of them; the cut sits at the quietest point to keep splits rare.
- **A gap marker can still stand for a stretch without words.** An empty
  part is judged by its loudest 100 ms window against the user's silence-gate
  threshold, then by the Silero check; noise the batch speech check lets
  through (see above) -- room tone, a thump -- leaves
  `[no text returned for ...]` if the provider answers the part with nothing.
  Deliberate: the error direction is a marker to delete, not lost speech
  (docs/agents/remote-providers.md).
- **Windows on ARM64 runs the app, but not the faster-whisper models.**
  CTranslate2 has no `win_arm64` wheel in any release (and no sdist for 4.8.2),
  so the two Whisper models (`large-v3` and `large-v3-turbo`) cannot run in a
  native ARM64 Python; the picker marks them `[unavailable]`, the Models tab
  skips them in every download, and a transcription refuses with the reason
  before fetching anything (`local_runtime_support.py`). Everything else has an
  ARM64 build: Parakeet, Fluid Speech Pro, Granite CTC, Nemotron, Cohere/Granite via
  Node, the Silero speech check and every cloud engine. The earlier wording
  "CTranslate2 requires x86 AVX/SSE" was wrong: its x86-64 wheels need SSE4.1
  and pick AVX/AVX2/AVX512 at run time. The x64 installer already installs on
  Windows 11 ARM64 (Inno Setup `x64compatible`) and runs the whole app,
  Whisper included, under Prism emulation. Nothing here has run on ARM64
  hardware (2026-10-09, none was available); see `docs/learning-log.md`
  (2026-10-09) for what was checked and what stays unverified. No native
  ARM64 installer is built.
- **Clipboard restore is not lossless.** Every HGLOBAL format is restored, but
  not: GDI-handle/owner-drawn formats (`CF_BITMAP` is resynthesized from
  `CF_DIB`; `CF_METAFILEPICT`, `CF_PALETTE`, `CF_ENHMETAFILE`,
  `CF_OWNERDISPLAY`, `CF_DSPBITMAP`, `CF_DSPMETAFILEPICT`, `CF_DSPENHMETAFILE`
  are lost); `CF_PRIVATEFIRST..CF_PRIVATELAST`, `CF_GDIOBJFIRST..CF_GDIOBJLAST`;
  `DataObject` / `Ole Private Data`; unrendered delayed formats; clipboards
  over the size caps (text only); unreadable blocks; the owner window.
  `CF_DSPTEXT` comes back without its `CF_OWNERDISPLAY` (harmless).
  Kept 2026-10-03 (by design, cost vs effect): a GDI handle is not bytes;
  duplicating the metafile and palette handles (`CopyEnhMetaFile` and kin)
  would help vector copies from Office or Visio only, ~4 h, measurable only
  on the owner's own clipboard.
- The NVIDIA *NeMo* runtime is intentionally unimplemented (Parakeet via
  onnx-asr, Nemotron via ORT GenAI); see
  `docs/local-asr-model-candidates-2026.md`. By design.
- **One insert offer at a time; a later failure replaces an earlier one.** In
  a flush, an earlier pre-keystroke failure (Insert useful) is replaced by a
  later post-keystroke one (Insert withheld); the earlier text is in history
  and the tray, and since 2026-10-01 stays listed as a queue-panel row that
  the re-paste inserts. A tray re-paste of the whole dictation failing before
  its keystroke replaces a streaming tail's offer, whose Insert then re-pastes
  the already-streamed prefix.
  Kept 2026-10-03 (by design): the rows keep the earlier text listed and the
  re-paste inserts it; and the failed whole-dictation re-paste is the paste
  the user asked for, so its Insert retries exactly that. Keeping the tail's
  Insert instead is ~1 h if the owner prefers it.
- **Live insertion can distinguish native controls by HWND.** A field switch
  inside Chromium or Electron can keep the same foreground, focus and caret
  HWNDs. The live insert guard then has no native change to detect. This also
  applies to other applications that share a native control across fields, and
  to moving the selection within one control. A Windows test with two editable
  fields in the same browser window is needed to verify element-level detection.
- **The paste target check sees only Chromium windows and Win32 carets**
  (2026-10-03). A paste into a non-text element of any other application
  -- a Win32 button, a Qt or Java window, a terminal that draws its own
  cursor -- is "unknown" and still reported as inserted: "no caret" there
  does not mean "no text field" (Windows Terminal answers exactly that while
  its prompt takes the paste). Since 2026-11-25 such a paste is reported as
  not inserted when no program fetched the transcript (the read receipt),
  and a window of this app is asked before the paste; an application that
  fetches the text and then discards it is still "inserted". Inside
  Chromium a page that edits through
  EditContext without reporting selection bounds may read as "not a text
  field" (two of four runs of a bare EditContext div did, 2026-10-03), so
  its pastes are reported as doubtful; real editors report bounds (the
  bounds variant read as a text field every time). VS Code and the new
  Notepad were not measured (VS Code refused a second instance while an
  update was pending; the new Notepad would have opened a tab in the
  owner's own window); the new Notepad is not a Chromium window, so it
  cannot be reported as doubtful. Streaming live inserts and the finalize
  tail are not checked. An Electron app's prompt may read as "not a text
  field": a review's read-only probe got that verdict 20 of 20 times on a
  foreground `Chrome_WidgetWin_1` window, most likely the Claude desktop
  app, focus location unknown; its pastes would then be reported as
  doubtful. Unmeasured until the owner runs `scripts/diagnose_paste_target.py`
  in the apps he dictates into. 2026-11-25, from the owner's log instead:
  of 1040 pastes between 2026-10-24 and 2026-11-24, 1018 went to
  `Chrome_WidgetWin_1` windows (those still open belonged to `claude.exe`)
  and three checks in all read "not a text field", so the Claude desktop
  app's prompt is not such a window. Kept 2026-10-03 (owner measurement needed):
  widening the check beyond Chromium needs per-application evidence (UI
  Automation was rejected, Windows Terminal answers wrongly); ~2-3 h per
  application family once the data exists.
- **The read receipt is blind inside Chrome and Edge, not inside Electron**
  (2026-11-25, measured; `docs/agents/text-insertion.md`, "A restoring
  paste has a read receipt"). In Chrome and Edge something fetches the
  clipboard text a few milliseconds after every Ctrl+V (a median 4-8 ms),
  with the focus on a text field, a button or the page body alike, and
  names no window when it opens the clipboard. So a paste onto a non-text
  element of a web page in those browsers still reads "fetched by an
  unidentified program" and is reported as Done unless the caret check
  calls it doubtful, and the later read that feeds the paste cannot be
  seen. There the receipt reports only a keystroke that reached nobody. An
  Electron window (a throwaway VS Code, Electron 43.8.9) made no request
  with the focus on a button or the page body (5 + 5), so such a paste is
  `unread` and reported, and one request for a paste that landed (13 of
  13). The Claude desktop app is an Electron app but was not driven itself
  (it is the owner's running app): its `paste_receipt` lines of real use
  show which kind it is (`verdict=unread` for a paste that reached
  nothing; `reason=unidentified_reader` with a `read_ms` that follows the
  window's load for one that landed). An Electron page whose own paste
  handler reads the clipboard for any element would fetch without
  inserting; none was measured. Closing the gap in the browsers by
  refusing their first fetch was tried and rejected (same entry in
  `docs/agents/text-insertion.md`): it works in Edge, half in Chrome, and
  empties every text field paste in Electron.
- **Quitting through "Wait and insert" cuts the read receipt short**
  (2026-11-25, review, recorded only). The quit puts the clipboard back at
  once (`TextInserter.close`), so the last paste's transcript does not stay
  for the 3 s an unfetched one normally gets, and its receipt is taken as it
  stands at that moment and shown to nobody: a last paste that reached no
  program is neither reported nor offered again. Its text is in History.
- **A process killed while a transcript is announced takes the text with
  it** (2026-11-25, review P3). For the 1.5-3 s after a paste the
  clipboard holds a promise this process answers (`clipboard_owner`), not
  the text. A quit, an exception out of `main.run` and a normal
  interpreter exit write the text out or restore the clipboard
  (`TextInserter.close` on `aboutToQuit` and `atexit`). Task Manager's
  End task, a crash in native code and the quit watchdog's forced exit
  run neither: `CF_UNICODETEXT` is then gone, where v0.13.0 left the
  transcript on the clipboard. The clipboard the user had before the
  paste is lost either way, as before; the transcript is in History.
- **Work that begins after an announced paste can delay a late reader**
  (2026-11-25, review P3, accepted). A transcript is not announced while an
  in-process ONNX runtime is in use (`docs/agents/text-insertion.md`, "No
  transcript is announced while an in-process ONNX runtime is in use"),
  but that is decided when the paste is made. A model load that starts in
  the 1.5-3 s the announcement lives (1.0-1.9 s without the interpreter,
  measured), Nemotron's decoding (up to 0.8 s) or the Settings dialog being
  built on the Qt thread (0.2 s) makes a program that fetches the text in
  that moment wait that long for its paste. The targets measured fetched
  within 18 ms of the keystroke, before any of this can begin; a target
  that is itself slow to react is the one exposed. Not built: replacing
  the announcement by the plain text as soon as such work starts, because
  it ends the receipt for that paste and no delayed paste was observed.
  An owner window in a process of its own would remove the whole class
  (the reviewer measured 120 ms for the Qt write with the owner in
  another process); it was not asked for and is not built.
- **Two WSLg instances and the read receipt (hypothesis, 2026-11-25).** A
  request from `msrdc.exe` counts as the paste's reader only when that
  process owns the target window (`CLIPBOARD_SYNC_PROGRAMS`); otherwise it
  is WSLg's clipboard sync and is refused. With two WSLg instances running
  there are two `msrdc.exe` processes, and the one that carries the
  clipboard into Linux may not be the one that owns the target window: a
  paste into a Linux window of the other instance would then be refused its
  text and reported `unread`. Not reproduced (one instance on the
  development machine). Settle it with two distributions open, one paste
  into a window of each, and the `paste_receipt` lines of both.
- **A true-miss "not in a text field" row ends with the paste of the next
  dictation** (2026-10-03, deliberate; narrowed 2026-11-25). A paste of a
  dictation whose recording started after the doubtful paste went out --
  into any window
  -- and every re-paste, Insert or live streaming insert drops the row
  (`_drop_superseded_doubtful_rows`), so a paste that really missed is no
  longer listed or reachable by F10 once the user dictated again.
  Accepted because the report was shown when it was made (overlay with
  Insert, or the tray) and the text stays in history. Since 2026-11-25
  (lead's decision) results that were already recorded when the doubt
  arose no longer drop it: the owner reported on 2026-11-24 that the
  notice vanished when several results were queued, and the paste of the
  next queued result is not something he did after seeing it. Rejected
  again: keeping the row until dismissed. The reason given in 2026-10-03
  -- a window that always reads doubtful (an Electron prompt may be one)
  would collect a row per dictation -- carries less weight than it did:
  his log of 2026-10-24..11-24 has three doubtful verdicts in 1040
  pastes. But each of those rows may be a false alarm whose text is in
  the document, and F10 pastes doubtful rows when no failed row waits, so
  stale ones would be pasted a second time long after. A paste with an
  `unread` receipt is a failed row and stays whatever the caret said,
  which covers a miss in an Electron window; in Chrome and Edge the
  receipt cannot confirm a miss (entry above).
- **A hung paste target holds the check's one worker**: the MSAA call is a
  cross-process `WM_GETOBJECT`; while it waits, later pastes are not
  checked (refused at once, "unknown") and the completion tone of the
  timed-out one plays after `PASTE_TARGET_CHECK_TIMEOUT_MS` (1 s). Kept
  2026-10-03 (cost vs effect): a second worker would block on the same hung
  target, and the refusal ("unknown", behaves as before the check existed) is
  the designed fallback; ~2 h for a capped second worker, effect nil.
- **The paste pace is target-agnostic**: a queued paste into another window
  also waits up to `CLIPBOARD_RESTORE_DELAY_S` after the previous keystroke
  (one clipboard). Only the last SendInput keystroke is tracked. Kept
  2026-10-03 (by design): a late reader of the previous paste reads whatever
  the one clipboard holds then, whichever window the next paste is aimed at.
- **Not-inserted rows are not carried into the next session** (2026-10-09):
  the tray's Quit now asks first and can wait for held pastes
  (`quit_dialog.py`). It distinguishes saved and unsaved rows. A row
  itself is gone after quitting. Only text saved in History remains. A quit
  that skips the window (SIGINT/SIGTERM, Windows ending the session -- the
  latter not checked) drops held pastes as before; unfinished recordings
  are still kept by `shutdown`. A definite foreground streaming tail
  refusal gets an Insert offer without a row, so the badge does not count
  it and the next recording retires the offer. An uncertain paced send,
  a delayed negative check or a refusal behind a newer overlay does leave
  a row. Such rows preserve the tail's separator and follow delivery order.
  The owner chose the quit window over persisting rows (2026-10-09).
- **Rare gaps of the quit window** (2026-10-09, review of 3ee1e23, P3/P4):
  since 2026-12-18, Quit now asks before dropping known unsaved text.
  A recording that cannot be written to the unfinished store after retry
  (disk full, locked folder) is
  only logged (`unfinished_recordings_kept ... failed=N`), because nothing
  is left on screen to report it; the failure count behind "N
  transcriptions failed" is the Retry slot plus at most two older failures,
  so a failure that pushes out the oldest is not named in the wait's last
  message (the tray still reports it, the audio is kept); the quit after
  launching an update installer (`update_ui.py`) skips the window. A
  transcript with a gap marker leaves its file in the unfinished folder,
  linked from its history entry, and nothing lists or cleans those files;
  the same holds for a transcribed unfinished recording whose move to the
  recordings folder failed. Kept: each needs a store or history failure, or
  is cosmetic.
- **Kept copies are never deleted automatically** (accepted 2026-11-25,
  lead's decision; `persistence-and-history.md`, D3). The `kept_*.wav` files
  in the recordings folder (a gap or fallback transcript's audio, a
  transcribed unfinished recording with only "Keep last recording" on) and
  the `unfinished_*.wav` ones written before 2026-11-24 are outside "Keep
  Recordings", so they pile up until the user deletes them by hand: about
  2 MB per minute of audio. Accepted because part of a gap's recording
  returned no text, and counting them deleted that audio with the next
  recording at a limit of 1. Idea for later in `docs/ROADMAP.md`: remove a
  kept copy together with its History entry.
- **A benchmark that re-reads an archived recording per case is not
  protected from the prune** (unchanged old behaviour, noted 2026-11-25):
  `_audio_file_in_use` covers `transcribe_audio_file` (Import, History's
  Retranscribe), not the benchmark worker, so a dictation ending during a
  benchmark over archive files can prune one before a later case reads it;
  that case fails with a missing file.
- **What a crash can still lose** (2026-10-09; narrowed 2026-11-24, D4):
  every recording without a transcript is written to the unfinished store
  when the managed slot moves on, so a crash keeps the slot plus every
  older pending recording. Still lost to a crash or a killed process: the
  recording being made at that moment (its audio is in memory until the
  stop), and a pending recording whose bytes the store never received (no
  recording id: the slot write had failed, so it was never in the slot
  either). A transcription the Import tab or the startup notice runs when
  the app quits is not tracked as a job: the quit window does not count it,
  and its file stays where it was (offered again at the next start for the
  notice).
- **The 1418 race is survived, not closed**: pywin32 opens the clipboard with
  a NULL owner, so a clipboard manager can still close it under us; three
  reopens cost up to about 0.33 s on the Qt thread per clipboard operation,
  and one paste runs up to four (capture, write, read-back, changed-after-set
  read), so about 1.3 s before it reports contention. Kept 2026-10-03 (by
  design): an owner window would close it but blocks every other program's
  `EmptyClipboard` without a message pump (rejected in
  `docs/agents/text-insertion.md`). 2026-11-25: the transcript write of a
  restoring paste now opens the clipboard for the owner window of the read
  receipt, which has a pump; the capture, the restore and the plain write
  still open it for nobody. Whether the owner-window open ends 1418 for
  that write was not measured.
- **A close lost between the text write and the Win+V exclusion formats
  publishes the transcript without them**: a clipboard manager that closes
  our open right after `SetClipboardText` sees the clipboard with the text
  alone, and Windows may list it in Win+V history; the exclusion sets that
  follow fail and log `clipboard_history_exclusion_partial`. Not closed, and
  the race is the 1418 one above. Kept 2026-10-03 (cost vs effect): setting
  the formats between `EmptyClipboard` and the text is possible, but a close
  lost after them then leaves our own formats on the clipboard, which
  `_refuse_if_written_since_our_empty` would read as a foreign write and
  refuse the retried paste -- trading a cosmetic Win+V entry for a failed
  paste; teaching that check our own formats is ~3 h. The restore has the
  same gap since it is marked (2026-10-13): its markers follow the content
  inside one open, so a close lost before them lets Windows list the
  restored copy once more, as every restore did before. Separately and on purpose, the
  `copy_on_error` fallback (`QGuiApplication.clipboard().setText`) leaves a
  failed paste's transcript on the clipboard as an ordinary copy, so it is
  in Win+V: the user is meant to paste it by hand.
- **A streaming tail behind an unrelated paste can overtake it** (2026-10-09; the order
  part of the old entry is resolved, `docs/agents/text-insertion.md`). A
  finalize whose dictation already inserted live text can paste its tail at
  once, inside the restore window of a paste the finalize's own flush
  just made for another window's queued result, or of a re-paste the user
  sent into another window during the stream (2026-10-09; the stream's live
  inserts wait for that one, the tail does not); a late reader of that paste
  can then read the tail. For the stream's own window no earlier result can
  be waiting at that point (it would have held the first live insert), so
  order is not affected. Kept (cost vs effect): pacing the tail means
  holding the rest of a streamed dictation behind another window's paste,
  through the paste queue's coalescing, for a race only a renderer that
  reads the clipboard late loses; about 2 h.
- **A streaming dictation shows no live text while an earlier result for
  its window is still transcribing** (2026-10-09, by design: the owner's
  order rule). A slow remote batch job keeps the stream's words off the
  window until it is pasted, fails or is stopped; the overlay still shows
  them live and nothing is lost. When that result is pasted during the
  stream, its completion tone (if enabled) plays into the stream's
  microphone, as for an immediate-mode paste during a batch recording.
- **A transcript left on the clipboard after an abandoned restore**
  (`abandoned_busy`) is not in Win+V history, though it is on the clipboard
  (a restore that does run is marked the same way since 2026-10-13, so it
  does not list the user's copy again, short of the lost-close race above).
  Kept 2026-10-03: writing it again
  without the exclusion formats
  empties the clipboard first, so the late read by the busy target that the
  abandon protects could see an empty clipboard; ~1 h, and it raises the
  risk the abandon exists to avoid.
- **Two benchmark runs saved within one second share
  `BenchmarkHistoryEntry.identity_key()`** (`created_at` has second
  resolution) and open one pop-out. Only with equal status and summary too,
  and every Settings run spends the environment query (median 2.2 s) before
  it can save, so two saves within a second do not come from the app.
  Since 2026-10-03 the History selection also skips reloading an equal key.
- **The benchmark environment (median 2.2 s PowerShell) runs before the first
  cancel check**; a shutdown joins for 2.5 s: a worker it outlasts saves
  nothing, one it ends is saved as canceled.
- **Two recorded properties of the partial-removal retry** (measured, not
  changed; the per-file pause and the writable leftover were fixed 2026-10-03):
  `removed_bytes` credits the size read before the first attempt; two
  concurrent cleanups over one tree over-count `removed_files` (84 of 4,000),
  because Windows accepts a second delete of a file whose delete is in flight.
  Both only skew a count in a message; the second needs two cleanups at once.
- **A minimised Run Benchmark window or pop-out returns with the settings
  dialog** (Windows restores `Qt.Window` owned windows with their owner; the
  owner relation keeps them above it).
- **A model leaving the inventory mid-run resets the plan to Pending at the
  next Run Benchmark click**: `_refresh_benchmark_plan_from_widgets` returns
  before recording the sequence while a run owns the plan. Results stay in
  Results and History.
- **`benchmark_history.json` holds literal `NaN`** for unknown numbers
  (`json.dumps`); not RFC 8259, but the file is the app's, not an export.
- **After a cancel the benchmark stdout drain stops at
  `_CANCEL_DRAIN_SECONDS`** if a grandchild keeps the pipe open. A child
  surviving every kill arm is logged (`benchmark_worker_survived_termination`)
  and left running.
- **The readiness probe cannot see a browser renderer's delay**: for
  `Chrome_RenderWidgetHostHWND` the `WM_NULL` round trip answers for the UI
  thread, not the renderer. `CLIPBOARD_RESTORE_DELAY_S` (1.5 s) bounds it;
  `keep_transcript_in_clipboard` closes it for a retained single paste.
  Keeping a full streamed transcript after live appends has a bounded
  three-second wait before replacing the last append. A healthy window
  with a renderer still blocked after that can still fetch the full text.
  Measured 2026-11-25 on Edge
  and Chrome with a page whose main thread was busy for 2.2 s when the
  keystroke arrived: the textarea received the *previous* clipboard text
  after the 1.5 s restore -- the transcript was reported as inserted and
  something else was pasted, or nothing where the previous clipboard held
  no text. In those two browsers the read receipt does not see it (their
  early fetch comes within milliseconds; entry above). In an Electron
  window it does, and closes the case up to `PASTE_READ_RECEIPT_WAIT_S`
  (3 s): the same busy page in a throwaway VS Code fetched the text 2.04 s
  after the keystroke and received the *transcript*, because a transcript
  nobody has fetched is not replaced at 1.5 s. A renderer late by more than
  3 s still gets the old clipboard, and the paste is then reported as not
  inserted. If a second queued transcript has already replaced it when
  the renderer resumes, both keystrokes can paste the second transcript and
  the first can be lost from the target. The owner's log has pastes into the
  Claude desktop app whose caret check took 754 ms instead of the usual
  28 ms, or found the caret only at its third reading, followed by a
  hand-made re-paste seconds later. A renderer late by more than 1.5 s
  was not observed directly.
  Open for Chrome and Edge: a longer restore delay (costs the pace between
  queued pastes), or "Keep transcript in clipboard". Kept 2026-10-03: no
  API says a renderer read the clipboard.
- **Retry reaches the newest failed recording first, and only three are held**
  (2026-10-03): a failure pushes the slot's holder behind it
  (`_older_failed_audio`, `RETRY_OLDER_FAILURES_MAX`), the oldest of more than
  three leaves the list (`retry_failure_dropped` in the log; since
  2026-11-24 its audio is written to the unfinished store, and the next
  start offers it), and the overlay and tray offer no way to pick an older one: it
  comes forward once the newer is resolved. A second Retry while W's retry
  runs still stops it (W's late result is kept in history), so W stays
  behind the slot until a Retry resolves it.
- **A Retry with changed settings can write two history entries**: the
  second press stops the running retry and starts one with the new request;
  a remote provider runs the stopped one to completion and its result is kept
  in history (a finished transcription is never discarded). Local engines
  cancel cooperatively. By design (lead's decision for the owner, 2026-11-24):
  the restart is how a hung request is re-run with changed settings. A second
  press with an unchanged request is ignored since 2026-10-17
  (`_running_retry_of_the_slot`, notice on the tray;
  `controller-and-jobs.md`); a press after the running retry finished or
  failed retries again. Corrected 2026-11-24: this entry still called the
  unchanged-settings case an open owner decision.
- **Two recordings the store never received are told apart by bytes alone**:
  with `source_recording_id` "" on both, identical audio cross-retires the
  retry slot. Needs two refused writes and byte-identical audio. Kept
  2026-10-03 (cost vs effect): closing it needs a per-failure identity on the
  jobs (~3 h, about 80 references to the slot in the tests); the trigger does not
  occur with microphone audio.
- **A benchmark's device decision is per run, with no "forget" button**:
  `measured_fastest_devices` reads one run; fewer than two measured devices
  keeps the old entry. Remove an entry by re-running, pinning a device, or
  deleting `onnx_auto_preferred_devices` from `%APPDATA%\stt_app\settings.json`
  with the app closed. A stale entry costs speed, never correctness
  (2026-09-19).
- **Custom endpoint trade-offs kept after the 2026-10-03 review** (all P4):
  - A gateway that masks the key itself (LiteLLM-style "sk-...1234" plus a
    key hash in a 401 reason) is shown as sent: only the full stored key and
    the key command's token are recognised and scrubbed. Kept: mask formats
    differ per gateway, what shows is the key's first and last few characters,
    not the key, and a guessed pattern would give false assurance.
  - Scrubbing replaces every occurrence of a credential of 8+ characters, so
    a placeholder key that is an ordinary word (`localhost`) would cut that
    word out of an error message. Kept on purpose: a cut word is cosmetic, a
    real key that happens to be alphabetic and left in a log is not; a
    "dictionary word" test could not tell the two apart.
  - Arguments to a `.cmd`/`.bat` key command containing `& | < > ^ %` are
    refused, because cmd.exe interprets them whatever the quoting (e.g. an
    `az --query "accessToken | [0]"`); put such a call into a script. By
    design: no quoting from the caller is safe against cmd.exe.
- **Touch, pen and precision-touchpad taps may not reach the floating
  overlay's click watch** (2026-10-10, unmeasured): it registers mouse raw
  input only (`raw_mouse_input`), and such taps may arrive from another device
  class, so a tap into the active editor can leave the overlay above it.
- **A slow editor may end above the floating overlay after an overlay menu
  closes** (2026-10-10, unmeasured): `_after_menu_closed` re-raises the overlay
  one event-loop turn after `aboutToHide`; an editor process that handles its
  re-activation later than that (a laptop at 100% CPU) raises itself above the
  overlay again although the user never clicked into it.
- **Audio capture under a starved callback thread** (2026-10-10,
  `docs/agents/audio-capture.md`):
  - A stall longer than the buffer still loses audio -- on WASAPI about
    18 s of the 20 s request, the rest (24 s stall: 6.0 s lost); MME then
    drops the whole stall, not just the overflow (measured: 10 s stall with
    the 0.18 s default, 10.1 s lost).
  - A warm stream whose callback thread is stalled when the hotkey comes
    puts the audio from its last block up to the attach into the recording
    (up to 20 s of what was said before the hotkey). PortAudio's timestamps
    cannot place it, and cutting by the attach time would cut words spoken
    between the hotkey and the attach. Recognisable by
    `warm_attach_gap_ms` in `audio_capture_stats`. Fixing it needs the
    hotkey's own message time (`MSG.time`) carried to the capture (~2-3 h).
  - A starved stream that never delivers waits 12 s (the hard limit), not
    2 s, before its Error, unless PortAudio reports it inactive.
  - A stop during a stall can hold the Qt thread for at least 3 s and until
    12 s after the stall began (the watchdog's hard limit, also for a stop
    before the first block), and while blocks keep coming up to 12 s after the stop.
    A stall longer than that still loses what was said between its start
    and the stop: the stop gives up before the burst comes. Not waiting loses the recording; not blocking would need a
    two-phase stop in the controller (~4-6 h with its re-entrancy cases).
  - A click on the overlay's record button or the tray during a stop's
    backlog wait is handled after the wait and starts a new recording; only
    record-hotkey presses carry a message time to drop them by. Fixing it
    means comparing Qt's input-event timestamps the same way (~1-2 h).
  - A cancel, an abort (a stream runtime failure included) or a quit
    during a stall does not wait for the backlog, so the audio kept for
    the canceled recording, Retry or the unfinished store lacks the
    seconds still in PortAudio's buffer. Waiting would hold the Qt thread
    up to 12 s on paths the user did not ask to wait on.
  - Loss and backlog are told apart by a steady second of real-time
    arrivals plus evidence of a loss (an overflow flag, or a deficit above
    the requested buffer). A stop within that second after a permanent loss
    waits until it passes; streaming already forwarded the blocks such a
    wait drops again (at most about a second spoken after the stop).
  - A driver that drops audio without the overflow flag after a stall
    shorter than 0.85 of the 20 s request (17 s) leaves a deficit that
    never settles: a stop then waits while blocks come (up to the deficit,
    at most 12 s) and keeps up to that much said after the stop -- the
    review F2 defect, for such drivers only. WASAPI drops without the flag,
    but only beyond about 18 s (measured), where the gap counts as evidence.
  - A stall of 17-18 s on WASAPI counts as evidence of a loss although
    WASAPI still holds nearly all of it (an 18 s stall lost 0.10 s): a stop
    in the second after that stall, before its backlog arrives, can cut the
    backlog off. MME drops the whole of a stall longer than its buffer
    (measured), so nothing of it is on its way later.
  - Unverified live (2026-10-17): Deepgram closes a streaming socket that
    receives nothing for 10 s, and Deepgram's Audio Keep Alive page says a
    KeepAlive every 3-5 s prevents it, so the sender writes one every 3 s in
    which it had no audio to send (`docs/agents/remote-providers.md`).
    Deepgram's troubleshooting page contradicts that page for a stream that
    has sent no audio yet: under 1011 `NET-0001` it says KeepAlive messages
    "alone will not prevent closure; you must send at least one audio
    message". The fallback is in place: such a session gets one 0.1 s frame
    of digital silence before its first KeepAlive (about 3 kB, billed as
    0.1 s of audio, once per start stall), which satisfies both readings, so
    a start stall of up to 12 s (the watchdog's limit) should not lose the
    session. What stays unverified is the whole mechanism against the real
    service: no Deepgram key was available. Live runs with a key show it
    holds (or open a stream and send nothing but the sender's frames, which
    needs no microphone):
    1. Before any audio: start a streaming dictation and make the microphone
       deliver nothing for 12 s, then speak. The same run with the silence
       frame removed would show whether KeepAlive alone suffices there, and
       the frame could then be dropped.
    2. After audio: speak, then 12 s of nothing (the callback thread
       stalled), then speak again. The vendor's NET-0002 sentence ("KeepAlive
       messages do reset this timeout") says this holds with KeepAlives alone
       but gives no window length. If it fails, the cover would be silence
       frames in the gap.

    If the session dies, the user sees "Deepgram streaming failed: WebSocket
    connection closed unexpectedly." and the audio is kept as the first entry
    of `docs/agents/streaming.md` describes.
  - A microphone that stops delivering after its first block is noticed by
    the capture health poll since 2026-11-24 (`audio-capture.md`): the
    overlay warns after 2 s, and the recording ends and is transcribed at
    once when PortAudio reports the stream stopped, else after 12 s.
    Whether an unplugged device makes PortAudio report its stream stopped
    (the fast path) was not measured: no device was unplugged during a
    recording here. What was said between the stall and the end is lost
    whatever the path, and a starved callback thread that stays silent past
    12 s ends the recording although its audio would still have come (the
    first-callback watchdog's hard limit has the same cost). Deepgram's
    sender still ends its stream about 33 s after the last block when the
    capture somehow does not stop first.
- **A source checkout's JavaScript package update** (2026-10-17,
  `transcriber/_node_packages.py`, see `local-models-and-downloads.md`):
  - A failure of npm or of what it installed waits 24 h before npm runs
    again for the same lock (`UPDATE_BACK_OFF_S`), so a network problem
    that passed within minutes, or a proxy fixed in `.npmrc`, still leaves
    the old packages in use until the first start after the day or the next
    `git pull` that changes the lock. Deleting
    `%APPDATA%\stt_app\node_packages_update.json` and restarting tries at
    once; nothing in the app offers that. That is the price of not delaying
    every start by npm's failure time (71 s measured, up to the 600 s
    bound). The record holds the last failure only: a failure in a second
    checkout replaces the first one's, which then retries at its next start.
  - Reasoned, not measured (review of 75fc685): the lock change whose
    install failed can be the one the pulled runner needs. The old tree
    still passes the probe, which only imports Transformers.js, so it is not
    forced to update, and Cohere/Granite can then fail at transcription
    time for up to the day, while the tray notice says both models keep
    working on the previous packages. Before the back-off the next start
    retried. A probe that runs the pulled runner against the tree would
    catch it, at the cost of starting it on every check; not estimated.
  - The update cannot be cancelled, and a quit during it ends only by the
    15 s quit watchdog; npm then keeps running in its job until it finishes,
    and the next start removes `.node_modules_update` (or, while npm still
    writes there, reports "a folder left by an earlier update could not be
    removed" once and tries again a start later). `run_bounded` has no
    cancel hook; adding one is ~2 h. Reasoned, not measured: should that
    removal succeed between two of the orphan's writes, a second npm runs
    in the same folder beside it; the staged checks and Windows refusing
    to rename a folder with an open file in it are what keep a mixed tree
    out of `node_modules` then.
  - The benchmark worker is a process of its own; if its first runner start
    is the one that finds the drift, that case's load time includes npm.
  - A rename that keeps failing for its 30 s (a file inside held open for
    good) throws the staged tree away although it was verified, and the
    next start runs npm again (a folder held open is a cause on this PC, so
    it does not wait the day); keeping it for a later swap is
    ~1 h. While
    the second rename retries, `node_modules` is absent for up to 30 s
    (60 s if the way back retries too); Cohere/Granite starts in this
    process wait on `_JS_RUNTIME_LOCK` meanwhile, and the overlay keeps
    the "Updating the JavaScript packages" line. A stranded
    `node_modules.previous` that can never be moved back costs three
    30 s restore attempts per runner start -- 88.5 s measured in review
    with every rename refused -- and is not cached, so each Cohere/Granite
    dictation repeats it. Renaming the staged tree once inside the staging
    folder before moving the live one, and a per-session retry budget,
    would bound both (~1-2 h with tests). Rare: it needs a rename Windows
    refuses for good.
  - A runner of an older build (or of a crashed app) holds no presence and
    is seen only by its loaded DLLs, so in the fraction of a second between
    its start and its import of Transformers.js an update can still swap
    the tree; that runner then loads the new tree, or, inside the two
    renames' milliseconds, fails to start once with "runtime failed to
    load". Not reproduced; closing it needs the old build's cooperation.
- **A refused History write plus a failed *queued* paste still completes the
  slot** (P4, found 2026-10-23 while fixing the direct-paste case,
  `controller-and-jobs.md`, "A plain dictation completes its slot because its
  text reached the user"). A foreground result that joins the paste queue
  (`_deliver_foreground_through_paste_queue`: an earlier result for the same
  window waits, or the previous paste's restore window is still open) completes
  the managed slot when it is queued, before its deferred paste runs. If the
  History write was refused and that paste then fails, the text exists only in
  the not-inserted rows and the slot is already completed -- with "keep last
  recording" off, its audio is gone. It needs three things at once: a
  refused History write (a read-only or locked `transcript_history.json`),
  two dictations close together in one window, and a failing paste. Fix: on
  that road mark the slot failed instead of completing it while
  `job.history_refused` is set (about 1 h with a test); the cost is that a paste
  that then succeeds also leaves the audio kept until the next dictation.
  Kept: the direct road, which is the common one, is fixed, and a refused
  History write is already an error state the user can see in the log only.
- **Audio retention residuals** (2026-11-24, after D1-D5,
  `persistence-and-history.md`):
  - A pending recording's durable copy is written on the Qt thread at the
    next stop (11-21 ms for 10 s to 5 min of audio, about 40 ms for one
    10-minute recording, 206 ms for five pending at once); a disk that
    refuses it tells the tray (again at each further unsaved recording), and
    the audio then lives in memory and, until that same stop, the slot: a
    crash before the transcript loses it.
  - With the unfinished folder unwritable for a whole session, failures
    whose write fails stay in memory (`_older_failed_audio`) past
    `RETRY_OLDER_FAILURES_MAX`, bounded only by the session (about 2 MB per
    minute of audio each); the tray names each one.
  - A secured copy whose delete fails after delivery, or one of a recording
    cancelled by a path that does not end in `_on_transcription_canceled_result`
    (for example a job stopped by the concurrent mode "cancel" while it was
    still queued), stays in the unfinished folder and is offered at the next
    start: a second transcript if the user takes it. Safe side; not chased.
  - With the silence gate off, a recording of digital silence is still sent
    to the engine (and archived only when it has signal): the device text of
    the gate's `no_signal` skip needs the gate on.
  - The live "No signal" hint repaints the overlay every 500 ms while it
    holds; in streaming a partial painted meanwhile shows until the next
    tick, and the live text comes back when sound returns.
- **A native file dialog opened from an own window leaves the overlay topmost
  above it** (2026-11-25, `docs/agents/overlay.md`, "The overlay steps behind
  the application's own window"). A `QFileDialog` that uses the Windows dialog
  is not a Qt window, so `QGuiApplication.focusWindow()` is None while it is
  open and the overlay counts as "another application is active". It is the
  behaviour of every earlier version; the overlay can cover the part of the
  dialog under it, and moving the overlay or the dialog clears it. Not fixed:
  recognising the foreground window's process instead of Qt's focus window
  would cover it (about 1-2 h with a real-window check).
- **The post-resume model load can run twice for one wake, or keep a runtime
  from before a second sleep** (P3, review of the 2026-11-24 resume load;
  `controller-and-jobs.md`). `QtPowerResumeEventFilter` (`hotkey.py`) calls
  `handle_system_resume` for both PBT_APMRESUMEAUTOMATIC and
  PBT_APMRESUMESUSPEND, coalesced only within 750 ms (`main.py`). After a
  timer or maintenance wake Windows sends RESUMESUSPEND when the user first
  touches the PC, so the model loaded after the first event is closed and
  loaded again, and a dictation in those seconds pays the load. And a real
  second sleep while an attempt is loading closes nothing (the attempt holds
  the runtime lock), so the attempt caches a runtime built before that sleep
  (`test_a_second_resume_during_the_load_starts_no_second_load` pins it).
  Both need a "suspend seen since" signal (PBT_APMSUSPEND, which the filter
  does not read today); skipping a GPU reset on a signal Windows may not
  deliver risks a stale runtime that only real hardware can show. Kept
  2026-11-24: about 1-2 h with tests, plus a real sleep/wake check.
- **Three P4s from the same review**, recorded only: `windows_started_since`
  (boot time = now minus `GetTickCount64`) is wrong after a large clock
  correction; the "already reported" check in `dictation.log` is fooled only
  by another session with the same start second, pid and version. The
  Settings prebuild may run during "Wait and insert" before shutdown starts.
- **Deepgram keyterm budget for CJK text (hypothesis, 2026-11-25).** `deepgram_provider.fit_keyterms` estimates one token per three characters of a word plus one per term; Deepgram's tokenizer is not public, and Chinese, Japanese or Korean terms (no spaces, often about one token per character) may cost more than estimated, so a long CJK vocabulary could still pass the 400-token budget and reach the 500-token limit. Unmeasured; a Deepgram error would then name the keyterm limit.
- **Streaming insertion never edits punctuation that is already in the
  document** (2026-11-25, P4, by the append-only rule in
  `docs/agents/streaming.md`): a mark the model adds to a word after that
  word was inserted is missing from the document (history has it); a mark
  the model later removes stays; a "." later changed to "?" stays "."; and
  a lone mark token counts as the same word as another lone mark, so such a
  revision is not noticed either. Fixing any of these means deleting text
  in the target window, which streaming never does. Kept: measured on 11
  real clips, Nemotron loses none of the final's 32 marks, because a mark
  arrives one chunk after its word, before the word is inserted.
- **Edge cases of the word comparison in streaming insertion** (2026-11-25,
  P4, `streaming_text.py`):
  - A word whose mark arrives one chunk late is typed about one partial
    later than before: the new partial becomes the candidate and exact
    stability (`compute_stream_locked_prefix`) counts the word as changed.
    The final catches up; nothing is lost (partials `["", "und a? the",
    "und a? the!"]` typed "und" live before, nothing now).
  - Constructed, not seen from a real model: a mark that flickers on an
    early word in every chunk keeps live typing at zero words until the
    final, which then inserts everything.
- **Edge cases of the move from a retired local model to its successor**
  (accepted 2026-11-26 after five review rounds, P3/P4, `controller.py`,
  `settings_dialog_local.py`):
  - The successor's download is started once, at the start that shows the
    notice. A user who quits during that download and has "Keep ONNX model
    loaded" off gets no second start: the first dictation downloads the
    model. A half-downloaded model never counts as present.
  - Two Settings saves within about 0.2 s, away from the successor and back
    to it, while its download runs with "Keep ONNX model loaded" off: the
    model picked in between (1.62 GB for Whisper large-v3-turbo) is downloaded although
    nothing selects it, and the successor is fetched by the first dictation
    (`_retirement_download` is cleared by the ending worker, one poll late).
  - A Nemotron stream whose connect thread finds the model missing in
    "Never download models" shows the runtime's own text with the model id; every other
    path names the model as the pickers do.
  - A retired model's folder that is itself a junction cannot be deleted
    from the Models tab (`shutil.rmtree` refuses it; the row stays), and when
    the second of a model's two folders cannot be deleted the message does
    not say that the first one is already gone.
- **Gaps of the remote answer guards** (accepted 2026-11-26, P3/P4,
  `transcriber/_http_utils.py`, `groq_provider.py`, `speechmatics_provider.py`):
  - A dictation that starts with one of the tag names `<html`, `<head`, `<body`,
    `<title` or `<!doctype html` and also holds a closing tag ("<html> and
    </html> wrap a page") is refused as a proxy's HTML page at the Speechmatics
    text fetch and at Groq; the user reads that an HTML page came and loses the
    text (the audio is kept for Retry). Hypothetical today: no speech model has
    been seen writing angle brackets. Closing it would need a second signal
    (a content type, or the page's `<title>`); about an hour, with a real key.
  - On Groq a 200 answer that is plain text but not a transcript (a proxy's
    one-line message) is still pasted, because the app asks Groq for plain text
    and cannot tell the two apart. Hypothetical today (proxies answer with
    pages). Closing it means asking for JSON (`response_format="json"` and
    treating a string answer as an error), which changes a request shape that
    could not be tested here without a key; about 30 lines and a live check.
  - A redirect whose target path contains the API key shows the key in the
    refusal text, because `_display_url` drops only the query. A server would
    have to write the key into its own `Location` header. Hypothetical; the
    fix is one scrub of the shown address (about 5 lines).
- **The Models-tab download bar after Xet deduplication** (2026-12-08, P3,
  accepted). Xet downloads fewer bytes than a file holds when it repeats
  content inside the file, and the bar follows the network count held at 99 %
  of the total, so the file's last step (the deduplicated bytes appearing at
  once) is a jump to 100 %. Measured with the real model: Granite TurboCTC
  505.3 of 553.0 MB (0.914, a 91 to 100 % jump), faster-whisper `small` 485.5
  of 486.2 MB (0.9986, no visible jump). The reviewer's replay at a ratio of
  0.6 jumps from 57 to 100 %; no real model has been found with a ratio near
  that, and only a recorded transfer of one could show it. Closing it would
  need the final size before the transfer, which neither bar carries.
  Second, a file partly served from Xet's local chunk cache: the cached
  bytes appear in the file count at once and never in the network count, so
  the percentage stands at the cached share until the bytes that really cross
  the network have caught up with that jump (the reviewer's replay: 200 MB
  from the cache of 553 MB, 36 % for 15 s at 7 MB/s). The rate is not
  affected since 2026-12-08: it is measured on the network count alone. The
  percentage plateau was only simulated. A download served
  wholly from the chunk cache counts no network bytes at all, so since the
  same change its line reads "measuring speed", with no rate and no time
  left, until it ends (before, it showed the file rate); such a download runs
  at disk speed, so it ends within seconds, and nobody observed one here. The
  plateau was never measured: a second download of
  the same 78 MB model into the same `HF_HOME` left only 36 KB in `xet/` and
  went over the network again, so the cache did not serve it; it needs a
  download of a model whose chunks are already cached. Plain HTTP (a repository
  without Xet) also steps once per 10 MiB in the hub itself, which no reading of the
  transfer can refine (`docs/agents/local-models-and-downloads.md`).
- **The History Model column is capped by characters, not pixels** (accepted
  2026-12-08, review of the small-limits branch, P4). `history_model_column_label`
  keeps at most `HISTORY_MODEL_LABEL_MAX_CHARS` (32) characters of a model id,
  and the History dialog sizes the column to its content, so the cap bounds the
  width only for typical ids: 32 wide letters ("W" and "M") took 452 to 547 px
  in the review's measurement, ordinary lowercase ids 237 to 279 px. A custom
  endpoint's id of 32 capitals is not realistic, so the Text column is squeezed
  only for such an id. Closing it means eliding by pixel width
  (`QFontMetrics.elidedText` per row, redone on a font change) or a fixed-width
  column with the tooltip as it is now; about an hour for a case no real id
  reaches.
- **The retranscribe dialog's status line elides a long message** (accepted
  2026-12-08, review of the small-limits branch, P4). The line shares the button
  row, so at the 560 px minimum width its label is 536 px wide at 9 pt and at
  13.5 pt (measured), whatever the font size. A message longer than that, in
  practice a provider error ("Failed: <reason>"), is shortened with an ellipsis;
  the whole text is the tooltip and Ctrl+C / the context menu's Copy yield it.
  The review reported that the dialog's own standard messages elide at 13.5 pt
  and that width; the four measured here ("Transcribing... (123s)", "Done. Saved
  to history as a new entry.", "The audio file is no longer available.",
  "Failed: connection timed out") fit at both sizes, so that part is **not
  reproduced** (another font or display scale may differ). Giving the line its
  own row again would bring back the 24 px blank band the move removed.
- **A move notice repeats at every start while `settings.json` cannot be
  written** (recorded 2026-12-07, review of the Whisper streaming removal,
  P4). Retired-model moves and the Streaming-to-Batch mode move wait in
  `pending_model_moves` until the tray has shown them;
  `SettingsStore.clear_model_notice` then writes the file, and when that
  write fails (a read-only file, a folder the user cannot write) it logs a
  warning and leaves the move pending, so the same "Speech model updated" or
  "Dictation mode changed" balloon appears at every start. The settings
  themselves are right either way. Kept: a repeated notice is the safe side
  of "never silent", and a file the app cannot write already breaks every
  Save; a fix would need a second store of what was shown.
- **One "Speech model updated" notice can list Azure twice** (recorded
  2026-12-09, review of the MAI-Transcribe-2.5 move, P4; read from the code
  by the reviewer, not reproduced). A settings file that still holds an
  unshown move from `mai-transcribe-1.5` or `-1` to `mai-transcribe-2` gets a
  second move, 2 to 2.5, at the next start, and the balloon lists both. The
  model that is set is right. Hypothetical today: it needs a notice from
  November that was never shown. A fix would merge the moves of one engine
  in `retired_model_moves` (about an hour).

- **Cohere Transcribe 2 (2B) can omit repeated speech within a part**
  (2026-12-09, P3). On WebGPU in Auto, a 318.6-second test alternating
  German and English yielded 575 of 705 reference words. The model
  omitted one 26-word German repetition in each of five groups.
  The first 30.9-second part contained all three German copies
  byte-for-byte, and 2B still returned only two when the app received that
  part by itself. The loss is in recognition before the parts are joined.
  Nano returned all 705 words with the same input and runner. On
  2026-12-18, the [isolated check](local-models-and-downloads.md#cohere-2b-repetition-check)
  reproduced early end-of-text with the original PyTorch weights as well.
  Recheck on a new model revision. Low effort to retest. Forcing a
  continuation invented a fourth copy on a control clip.
- **Repeated German speech can collapse to one or two sentences** (2026-12-18, P3, reproduced on synthetic input, low effort to retest). Cohere 03-2026, Parakeet v3 and Whisper large-v3-turbo each missed at least one of three copies at both tested pause lengths. The [comparison](local-models-and-downloads.md#german-repetition-comparison) measures output only. No cause was isolated for these three.
- **Granite Speech 5.0 2B can append an extra sentence ending** (2026-12-18, P3, reproduced on synthetic input, medium effort to investigate). Its [two split recordings](local-models-and-downloads.md#german-repetition-comparison) both ended with seven extra words after two or three copies. Dropping every repeated ending would remove genuine speech.
- **Cohere Transcribe 2 (2B) can return read literature without punctuation**
  (2026-12-09, P3). On WebGPU, 60 seconds of a public-domain German
  audiobook came back as 111 words without one punctuation mark, in Auto
  and with German selected; Nano returned 116 words with 11 marks from the
  same file through the same runner. Both models get the same prompt
  (`<|pnc|>`, verbatim style). The owner's 28.6-second dictation was
  punctuated by both models (4 marks each), so dictation is not affected
  as far as measured; an imported reading may be. Recheck with a newer
  model export.
- **On a screen under about 1046 px wide with text at 150 %, the Benchmark
  tab cuts the end of its action row** (2026-12-09, P4). The screen caps the
  dialog at its usable width minus 52 px; at 13.5 pt the row's seven buttons
  need 966 px and a 976 px dialog leaves the page 950 (938 with its vertical
  scroll bar), so the last 16 to 28 px of "Clear History" are outside the
  page, which has no horizontal scroll bar. The button stays clickable. Found
  by the release dry run for v0.17.0 on the CI runner's 1028 px desktop; the
  two layout tests skip there with the measured widths. Wrapping the row
  into two when the page is narrower than it: about one hour with tests.
- **A long download result can move "Delete Selected" by a scroll bar's
  width** (2026-12-09, P4). In a window under about 745 px high the Models
  tab has no spare height: a three-line result ("Downloaded: ..." naming ten
  models with their mirror) makes the page scroll, the 12 px bar narrows the
  row, and the one right-aligned button moves left by 12 px. Measured at
  1028x718 (891 to 879). Nothing is cut; hypothetical outside a bulk
  download of the whole roster on a small screen.
- **Three gaps in the layout tests changed for v0.17.0** (2026-12-09, from
  the review of that change; nothing a user sees). (1) P3: on a screen that
  caps the dialog, the two Benchmark action-row tests skip whenever the page
  needs more width than it has, whichever widget asks for it, so a row that
  grows further is caught only on a large screen. (2) P4:
  `test_dynamic_notes_fit_their_reserved_area` measures the vocabulary note
  for the default local model only; all nine local names fit two lines
  today (measured: 30 px of the 40 reserved), a longer future name would
  pass unseen. Looping over the local models: about 20 minutes. (3) P4: the
  bulk-download test accepts the right-aligned button moving by a scroll
  bar's width whenever a bar appears, also one that another change caused.
- **Going back to 0.16.0 with a mode move still pending shows it as a model
  move** (recorded 2026-12-07, P4). The older build drops the move's
  `"kind": "mode"` key and words it with its model template: "streaming is
  no longer offered, your choice is now batch", possibly followed by
  "Downloading it now". Nothing crashes, nothing downloads and no setting is
  lost. It needs a downgrade before the tray of the newer build showed the
  notice; `docs/agents/streaming.md`, "Whisper does not stream", has the
  design.
- **The Run Benchmark window on a short screen has two vertical scroll bars**
  (2026-12-08 review, P3, accepted). The window is sized for ten case rows
  but bounded by the screen's work area, so on a 1366x768 screen (work area
  minus taskbar) it opens 680 px tall and on 1280x720 632 px. In both, the
  Cases table shows 4 of 8 cases, and the page scrolls too: the table's own
  bar and the window's bar are both present, and the wheel moves whichever is
  under the pointer. Run Benchmark stays reachable, because it sits in the
  fixed footer outside the scrolling page. Measured by the reviewer with a
  patched available screen size; no real small screen was tested. The fix,
  not built: one vertical scroller, where the page scrolls and the Cases
  table always shows all its rows; about half a day with its layout tests.
- **Recorded by the review of everything since 0.16.0** (2026-12-09, three
  reviewers over `2a84b23..d5828ab` and the fix sessions' own reviewers; none
  is fixed, each was reproduced with synthetic input only):
  - **A damaged weight file counts as installed** (P3). A zero-byte Whisper
    weight or one-byte Fluid weights pass discovery, because discovery checks
    that the files exist and not their size or hash; a legacy Hub snapshot can
    also win over a verified flat download of the same model. The user sees
    the model as installed and gets a load error at the first dictation;
    Delete, then Download repairs it. The fix: record the verified revision
    and file sizes at install and check them at discovery; about one day.
  - **A publication error can lose the SSL help link** (P3). When Hugging Face
    fails with a certificate error, ModelScope delivers the verified files and
    the final rename then fails on a locked destination, the error names the
    rename and not the certificate hint. About 30 minutes.
  - **`HF_ENDPOINT` may name an `http://` address** (P4). The Hub client then
    downloads without TLS and follows redirects; size and SHA-256 still decide
    whether a file is installed. An HTTPS-only policy for the Hub route: about
    half a day with tests.
  - **A model list saved before 2026-12-09 is not re-checked for an echoed
    key** (P3, narrowed 2026-12-09: a saved connection-test status already is,
    because `_restore_provider_connection_test_labels` redacts it with the
    stored key when it is shown, test
    `test_a_status_saved_by_an_older_build_is_redacted_when_it_is_restored`).
    The redaction runs when a list arrives; a list in `settings.json` written
    by an older build stays as it is, and after a failed settings write a
    restart can show the old list again. Needs a provider that returns the
    caller's key in its answer, which none of the supported ones was seen to
    do. Filtering the lists when the dialog loads them (with the stored key) is
    not enough alone: `_populated_settings` holds the unfiltered lists, so the
    unsaved-changes check would read the filter as an edit at every open; the
    baseline and a durable invalidation mark need a decision: about two hours.
  - **A static key shorter than eight characters is not masked** (P3, kept as
    decided: the HTML-escaped half of this entry was fixed on 2026-12-09). The
    masker treats very short values as placeholders, because the app itself
    tells a user of a server without authentication to type a placeholder such
    as `none`, and as a word `none` would be cut out of every message
    (`test_a_short_placeholder_key_is_not_scrubbed`). A whole-word match was
    tried and breaks exactly that test ("none of the backends answered").
    Real vendor keys are longer; a custom endpoint's real 4-7 character
    password that its server echoes would show. Needs a decision between that
    and a list of placeholders left alone.
  - **The Providers tab's Test thread holds the Settings dialog** (P4). Its
    thread target is a bound method of the dialog, against the rule that a
    worker never holds a widget. Harmless today, because the tray keeps the
    dialog alive until exit and Close only hides it; converting Test to
    `GuiThreadReporter` takes about 45 minutes.
  - **Four HTTP deadline tests would pass with a doubled deadline** (P4).
    `tests/test_provider_http_deadline.py` asserts "under 8 s" for a 2 s
    deadline, so a regression to 4 s stays green. A deterministic assertion
    on the deadline handed to the socket: about 45 minutes.
  - **The Compare window can be larger than a very small work area** (P4). At
    13.5 pt text on an 800x550 work area the fallback size was 819x467. The
    fix is stacked controls and one column below the two-column minimum;
    about two hours with layout tests.
  - **Two graphics adapters with the same PCI id can show the wrong memory**
    (P4). Both were listed with 8 GiB although DXGI reported 8 and 4 GiB,
    because the driver record is matched by id alone. About one hour.
  - **The default comparison ignores a changed sign** (P4). "-3" against "3"
    counts as equal unless "exact" is ticked, because punctuation is dropped
    before words are compared. Keeping a unary sign without treating list
    dashes and ranges as signs: about two hours.
  - **A retried save can keep a model list fetched with the old key** (P4,
    same review). It needs a first save that stored a new key and then failed
    to write `settings.json`, and another writer changing that engine's
    region or endpoint and its list in the file before the retry. The retry
    then keeps the list on disk. About one hour.
  - **A redirect can show part of a replaced key-command token** (P4, re-read
    of the fixes). A custom endpoint that answers 401, gets the refreshed
    token and then redirects to an address containing the first token is
    reported with that address; the redirect text is clipped at 200
    characters before the tokens are masked, and a percent-encoded or
    lower-cased token is not matched. No such server is known. Masking every
    sent token in the redirect guard before clipping: about one hour.
  - **A refreshed list of another custom endpoint is dropped by an unrelated
    save** (P4, same re-read). Saved endpoint A with a list; Refresh on A,
    change the Base URL to B, Save API Keys, then save any other setting: A's
    stored list is removed, and going back to A needs one Refresh. About one
    hour.
  - **The Compare window's rows may regroup once at a threshold width**
    (P4, hypothesis). The columns per row follow the viewport width, which
    shrinks by the 12 px scroll bar. Measured with seven transcripts at 9,
    11.25 and 13.5 pt, the grouping held at every threshold. With ten or more
    transcripts, a width less than 12 px above a threshold and a height at
    which Highlight differences toggles the bar, the rows could change from
    4+3+3 to 3+3+2+2 and stay so; not reproduced. Deciding the columns per
    row from the width without the bar: about one hour with layout tests.
