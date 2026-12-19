# Persistence, secrets and history: design decisions

Binding rules, condensed from the entries moved out of `AGENTS.md` on
2026-09-30; history and full measurements are in `docs/learning-log.md` and
git history. Read before changing `persistence.py`, the JSON stores,
`secret_store.py`, transcript history or history audio. "Above/below" refers
to this file; "Known limitations" is `docs/agents/known-limitations.md`.

Verbatim pre-condensation text: `git show e608f86:docs/agents/persistence-and-history.md` (original AGENTS.md: `df2642a`).

- **A recovery ID with an audio link must agree with the file** (2026-12-18).
  Compare the bytes before retiring a managed slot or an unfinished file.
  A second copy can use a numeric suffix. Keep conflicting WAVs independently
  actionable by path, including after a namesake disappears. A failed
  directory listing cannot establish absence. Publish new files exclusively
  and verify earlier copies again at Quit. If listing alone fails then, try
  exclusive creation under a fresh ID. A complete import whose verified
  archive changed keeps its transcript without claiming the changed file.
- **History mutations require a complete read** (2026-12-18). Check again
  after the import prompt and report any committed change to unlimited
  retention if the final write fails. A cleared primary can still have an
  older backup. Ask before clearing that backup and compare the actual rows
  under the lock. A new transcript can replace an old one without changing
  the count.

- **Connection marks recover only valid snapshots.** A usable provider
  status document contains a `results` object, which can be empty. An
  invalid primary does not supersede a usable backup.
- **Legacy credential migration is ordered with edits in the same profile.**
  Reading and migrating a legacy key completes under the same process lock
  as saving or deleting a key. Migration requires a successful empty read
  from each higher-priority keyring entry. A read error falls through
  without moving the key. The app's single-instance guard protects regular
  app sessions. Separately launched keyring consumers have their own
  lifecycle.
- **Azure and custom endpoint keys belong to their destination.** The
  existing keyring slot or fallback entry holds one versioned value containing
  the key and a digest of the provider's normalized destination. One write
  replaces both. Runtime and widget requests ask for the key at the endpoint
  they will use. Read precedence still applies when the first record belongs
  to a different endpoint. An unchanged legacy profile can use its raw key
  at its saved route. The first endpoint change pins raw keys to the previous
  destination's digest in the same settings write, independent of whether
  the credential stores can be read. An invalid previous destination blocks
  unbound keys. Raw keys stay in their original format. The new records
  contain a newline, which older versions reject as an HTTP header. Re-enter
  a key when downgrading. Credential Manager's size limit also applies to the
  record metadata, and a refused write leaves the typed value available for
  retry.
- **The fallback mode revision advances only on a committed mode change.**
  `KeyringSecretStore` increments it under the credential lock. The temporary
  mode used by a save to stage or inspect credentials leaves this revision
  alone. Remote runtime leases use it to retire clients built under a prior
  policy.
- **Disabling plaintext fallback retires the backup that could grant it.**
  Settings require a usable primary and use the same protected publish as
  an explicit history deletion. A refused backup removal leaves the primary
  unchanged. A refused primary replacement restores the previous backup when
  possible. If the new primary commits while the backup cannot be refreshed,
  the previous opt-in cannot be recovered from that backup on startup.

- **Publish last-recording audio and identity together** (2026-12-02).
  Stage the WAV, publish pending metadata containing its recording ID, then
  install the WAV. Recovery retains the pending ID until both metadata
  copies identify the audio. Recovery checks the committed metadata and
  both WAVs for readability before installing a pending WAV. A fresh save
  checks the committed files before staging. Startup snapshots bytes,
  status, language and ID under the slot lock. Completion always matches
  that ID. A later capture secures unfinished audio already in the slot
  before replacement.
- **History imports fill free slots under the history lock.** The overflow
  dialog sets an upper bound on the import count. Every resident entry
  stays if a dictation fills a slot during the prompt. Ordinary dictation
  and audio import read the committed retention when ready to write under
  that same lock. Unreadable settings let a finished transcript be saved
  without trimming until the actual limit can be read.
- **A lower history limit requires a readable history count.** Both history
  controls compare the requested value with the committed limit. A partial
  or unreadable history blocks a reduction before the setting is published,
  so a later dictation cannot apply an unconfirmed trim after recovery.
  They recheck the committed limit and count under the history lock before
  saving, in case a background job completed during the confirmation.
  Raising the limit or switching to unlimited does not trim existing rows.
- **An empty settings object cannot supersede a usable backup.** The app
  always writes fields. Normalizing `{}` to defaults would replace both
  copies, resetting unlimited history to the default limit. Partial legacy
  settings and fields from other builds remain valid. If a readable primary
  explicitly contains an invalid history limit, recover that field from a
  usable backup under the backup's own schema. Keep the primary's other
  choices. A missing field continues to use the legacy defaults. If the
  backup cannot be opened, startup uses the readable settings in memory
  and leaves both files intact. Edit reads raise an error so completed
  transcripts can be saved without trimming while the limit is unknown.
- **A settings reset preserves full or unreadable history.** When neither
  settings copy supplies a usable snapshot, or an explicitly malformed
  limit cannot be recovered, check the history in that same profile.
  Use unlimited retention if history already has at least 500 entries or
  its current contents cannot be read. Below that count, use the default.
  A recovered finite backup limit or a legacy schema default also needs
  room for the first append. At or above that limit, recover as unlimited.
  If History cannot be inspected, leave the original settings on disk and
  refuse edits until the count is available (2026-12-18).
  The check reads primary and backup without repairing either
  file or acquiring the history lock, since history appends already hold
  that lock when reading the committed setting. A later finite limit
  selected in History or Settings uses the usual deletion confirmation.
- **Settings writes require the current readable settings.** Startup may
  show defaults or a readable backup when current settings are unavailable.
  Settings, both history surfaces and benchmark device updates require a
  readable merge base. Overlay setters write only their edited field under
  the settings lock. Both Settings save buttons use the same path lock
  from the fresh merge read through the write, after credential store work.
- **Split audio settings on load** (2026-12-09). When an older settings file
  contains `vad_enabled` and lacks `model_speech_detection_enabled`, seed the
  latter from the parsed auto-stop value. Store normalization writes the new
  key. An explicit value wins, and both settings default off for a fresh
  install. The schema version stays the same. The previous store ignores
  the extra key when building app settings and preserves it when saving.

- **`recordings_max_count` 0 means unlimited**
  (`RECORDINGS_MAX_COUNT_UNLIMITED`, ceiling `RECORDINGS_MAX_COUNT_CEILING`,
  default 10); no schema bump, since older `from_dict` clamped to >= 1. A
  negative value falls back to the default, never to unlimited. **Integer
  settings read through `_exact_int_or_none`**, which refuses bools and
  non-integral floats (NaN/inf too) before `_int_or_none`, because `int()`
  truncates `-0.5`/`0.9`/`False` to 0; for `history_max_items`, `True` once
  meant limit 1 and deleted all but one transcript.
- **A store's existence check covers the backup too**: a bare exists-check on
  the primary made a deleted primary read as empty and the next write destroy
  the `.bak` written by `atomic_write_json(keep_backup=True)` and read by
  `load_json_with_backup`. With neither file present, return the empty
  default without quarantining; a store recovering from the backup
  republishes the primary. `tests/test_store_backup_recovery.py`.
- **A store file that cannot be opened is neither damage nor empty and is
  never written over** (2026-09-16; a scanner-held file used to load empty
  and be overwritten):
  - **Three loader states.** `"missing"`: nothing there, or unusable content
    (start empty, quarantine). `SOURCE_UNREADABLE`: the read raised; move and
    write nothing, log `store_unreadable path=` once per load, answer the
    default in memory (`SettingsStore.load` does not save it).
    `SOURCE_BACKUP_PRIMARY_UNREADABLE`: answer the backup, but no republish
    and no history quarantine (the primary may be newer). Non-UTF-8 and
    JSON nesting beyond the decoder's limit count as damage.
  - **Every read-modify-write refuses while the last read failed**:
    `_last_read_unreadable` (set by `load()`), checked by
    `_refuse_when_unreadable()` under the path lock, raises
    `persistence.StoreUnavailableError` (an `OSError`, names the file).
    `SettingsStore.save` probes itself (`refuse_to_overwrite_unreadable`),
    since the overlay setters save through stores that never loaded;
    `TranscriptHistoryStore.export_to_file` refuses after its load;
    `LastRecordingStore.mark_completed` must not fall back to the
    orphaned-audio state (`keep_after_success=False` deleted kept audio).
  - **Thirteen Qt call sites report the refusal with `str(exc)` in their own
    presentation**: `_paint_status_keeping_offer` (Edit; via
    `show_overlay_error` for the opacity slider, pin button, Lang menu and
    microphone menu),
    the History dialog box, the Settings History and Benchmark status lines,
    and `history_ui_actions`' import/clear/export boxes. PySide6 prints slot
    exceptions to a stderr a windowed build lacks, so unguarded means a dead
    button. Any UI action that asks `count()` and then writes has this shape.
  Tests use the `files_no_read_gets_past` fixture (`Path.open` raises
  `PermissionError`; `exists()` unpatched). Verified 2026-09-18 with real
  share-mode-0 `CreateFileW` locks (23 checks).
- **Deleting a store's primary deletes its backup first**, or `load`
  republishes it: `LastRecordingStore.clear()` brought back a state pointing
  at a deleted WAV (`_orphaned_audio_state()` unreachable). An undeletable
  backup refuses the clear.
- **Clear History, selected transcript deletion, transcript edits and an explicit
  reduction of the history limit retire the old backup before publishing the new
  primary.** This keeps text removed in an edit from returning during recovery.
  If the resident count already exceeds the committed positive limit, an
  append uses the same protected write. A background audio import can apply
  the newly saved limit before the dialog trims, or after its trim was refused.
  Ordinary appends at or below the limit keep the old backup if its refresh
  fails. A protected write requires a readable and usable primary. Stage the
  update, remove the readable backup, and replace the primary. A refused backup
  removal leaves the original primary in place and follows the normal history
  write failure path, which keeps the completed transcript available to copy.
  A refused primary replacement keeps the live history and attempts to
  restore the old backup. A failed backup refresh after a successful deletion
  leaves no stale copy to restore. History accepts only nonblank string
  transcripts, so a list containing nulls or other non-text values cannot
  replace a usable backup. A snapshot containing both valid and invalid
  rows shows its valid rows and refuses writes. It leaves both snapshots
  intact because the valid primary rows can be newer and backup-only rows
  can represent edits or deletions. Settings recovery treats the count as
  unknown. Startup preserves audio explicitly linked from readable rows and
  keeps the last recording of a matching gap transcript in its slot. These
  protections also use readable backup rows when the primary cannot be opened.
  Automatic cleanup by recording ID requires complete history. An imported
  timestamp outside the display timezone's supported range is shown as stored.
- **`quarantine_corrupt_file(include_backup=True)` only for a backup known
  unusable** (the `payload is None` arm); a parsed payload of the wrong shape
  quarantines only its `source` file (`ProviderConnectionTestStore` lost both).
- **JSON read-modify-write is path-serialized** through
  `persistence.lock_for_path`, the single in-process lock registry every store
  reuses. Keep writes atomic.
- **Benchmark UI state recovers from damaged JSON** (2026-12-09).
  Quarantine invalid content under the path lock and allow a fresh write
  only after the move succeeds. A read error leaves the file intact and
  refuses writes until it can be read again.
- **Non-UTF-8 must reach recovery**: it raises `UnicodeDecodeError`, not
  `JSONDecodeError`, and killed the app at startup. `persistence` and
  `local_model_scan` catch `(OSError, ValueError)`;
  `transcript_history.import_from_file` has user-facing messages for its decoding
  errors and excessive JSON nesting.
- **History exports require a separate destination.** The export releases the
  history lock before writing its snapshot. Reject destinations that resolve to
  the history primary or backup, even through an alias, so the export cannot
  overwrite a subsequent append or restore text that was removed.
- **An unreadable insecure key file is not empty**: `_load_insecure_payload`
  returns `(payload, damaged)`; `_save_insecure_api_keys` and
  `delete_api_key(provider, strict=True)` raise `RuntimeError` naming the path
  rather than overwrite every other key. The stale-copy cleanup after a
  successful keyring write stays tolerant.
- **A refused keyring write is never spilled into the fallback while the
  keyring still holds another key**, which `get_api_key` would keep using.
  After `set_api_key`'s keyring write raises,
  `_refuse_a_fallback_the_keyring_would_shadow` re-reads the primary and each
  legacy service name and raises `RuntimeError` for any value other than
  `None` or the new key; a read that raises proceeds (no evidence). Read
  precedence (`get_api_key`, `get_api_key_source`) and `delete_api_key`
  unchanged. The dialog keeps the typed value
  and appends the message. **A blank keyring answer is nothing stored**:
  `_get_keyring_value` answers `None` for "", so `has_api_key` and the guard
  treat it like a failed read.
- **History retention**: default 500 (legacy 20 migrates up). A transcript is
  saved before insertion; the model name comes from the job's settings
  snapshot. Both views multi-select copy/delete; edit is single-entry. Limit
  spin boxes disable keyboard tracking (no trim prompt at an intermediate
  `3`). Re-clicking History re-presents the dialog with `reload(force=True)`,
  keeping selection and scroll; never a second dialog.
- **History texts exist once, in `history_ui_actions.py`** (2026-11-24): the
  count label ("1 entry stored (limit 3000)", singular and plural right), the
  limit's name, the empty-state text and the engine/model names the lists show
  (`history_engine_label`, `history_model_label`: the pickers' names, not the
  stored ids; the stored entry keeps its ids).
- **A History row's model id is capped, and the detail pane keeps its place**
  (2026-12-07, one implementation for both views in `history_ui_actions.py`).
  `history_model_column_label` shortens an id to `HISTORY_MODEL_LABEL_MAX_CHARS`
  (32) characters with its middle cut ("mistralai/...-q4_k_m"), because a custom
  or OpenRouter id of 60 characters widened the History dialog's Model column
  (sized to its content) and squeezed the Text column, and pushed the preview
  out of the Settings list row. The whole id is the tooltip of the row's cells
  (`history_entry_tooltip`: "Engine / model"); the detail pane shows the
  transcript only, so the tooltip is the one place the full id is read.
  `HistoryDetailPane` (the pane of both views) decides by the entry it shows,
  not by its text (2026-12-08; the first version compared texts). `setPlainText`
  scrolls to the top even for identical text, and switching back to the window, a
  refresh, or an edit or delete elsewhere re-selects the same entry, so the
  reader lost their place in a long transcript. The key is
  `history_entry_key(entries, row)`: the entry with its text blanked (an edit
  changes only the text) plus the count of rows above it with the same other
  fields, so two dictations of one second with one engine and model stay two
  entries. The same entry keeps its scroll, also after its own text was edited
  (clamped to the new text's length); another entry starts at the top, also when
  its text is identical. `clear()` forgets the entry. The ordinal counts the
  rows of the list as displayed, so a search that hides one of two identical
  entries can make the other look like its twin; both are indistinguishable
  entries anyway.
- **History export/import/clear exists once, in `history_ui_actions.py`**,
  for both views (incl. "import only free slots" vs "import all and set
  unlimited"). The Settings tab persists a switch to unlimited at once (via
  `_settings_store` and `dataclasses.replace` on `_loaded_settings`), so Save
  sees no phantom change.
- **History JSON imports are text records.** Import strips the recording
  ID and audio path before saving and showing entries. Automatic selection
  in History must never inspect a path supplied by an imported document.
  Native profile reads, history edits and exports keep their recording
  links.
- **History audio linkage is shared; the retranscribe paths differ on
  purpose.** `history_audio.py` resolves audio (`source_audio_path`, else the
  managed last recording only while it describes that entry) and
  reveals/opens it; `app_paths.resolve_recordings_dir` is the one
  recordings-dir rule. `retranscribe_dialog.py` preselects the entry's engine
  and model and the *configured* language (entries store none), all
  changeable; the language note (`_LANGUAGE_SUBSTITUTION_NOTE`, also the
  height reservation's worst case) says when any model lacks the previous
  language. Pickers follow
  `config.language_modes_for_selection`; shared helpers
  `settings_dialog_helpers.model_choices_for_engine`, `local_model_label`,
  `settings_store.apply_engine_model_selection`. Settings > History >
  Retranscribe... prefills Import Audio instead. Both write a new entry.
  `reveal_paths_in_file_manager` selects several files at once through
  `SHOpenFolderAndSelectItems` on a short-lived thread (Explorer's
  `/select,` takes one file), opening the folder when that fails; the test
  guard in `conftest.py` blocks that call and `os.startfile`.
- **History reports a folder it cannot open.** The recordings shortcut
  rereads the saved folder on each click and creates the default archive
  when possible. A blocked directory or file-manager failure is reported
  in History with a pointer to Settings > Audio.
- **A retranscription's worker never holds a Qt widget; closing its dialog
  does not stop it, and its transcript always reaches history** (owner's
  crash, 2026-10-23: History > Retranscribe, the dialog closed during the
  run, then the other entry of that recording deleted). Measured cause:
  PySide6's `QDialog.exec()` hands a dialog back to Python ownership even
  with a parent (measured with a probe: a parented, exec'ed dialog died with
  its last Python reference, a merely shown one did not). The run's thread captured the dialog, so once it was
  closed the worker held that last reference, and the end of the run
  destroyed the dialog on the worker thread -- "Timers cannot be stopped from
  another thread" (its running elapsed timer), then an abort or access
  violation in 2 of 4 probe runs. A second mode: progress emitted on a dialog
  while History's `WA_DeleteOnClose` deleted it raised a `TypeError` past the
  `RuntimeError` guard and aborted (2 of 4 at 1 ms progress). Now the worker
  gets a `gui_thread.GuiThreadReporter` (weak reference, one app-owned
  dispatcher, the call runs on the GUI thread or is dropped) and a
  module-level transcribe callable holding the controller, never a dialog.
  Deleting an entry never touches audio
  (`TranscriptHistoryStore.delete_entries`, logs `history_entries_deleted`):
  a retranscription links the same file as the entry it repeats, and only the
  recordings count removes recordings (it skips files a queued run still
  needs since 2026-11-24, D2 in the last entry of this file). Tests:
  `test_a_closed_retranscribe_dialog_is_not_kept_alive_by_its_run`,
  `test_a_retranscription_closed_mid_run_reaches_history_and_its_list`,
  `tests/test_gui_thread.py`. Any other worker that captures a dialog which
  is `exec()`ed or deleted on close has the same defect: hand it a reporter.
- **A retranscription's end reaches whichever History is open, and its
  failure always reaches someone** (review of the fix above, 2026-10-23):
  - The run's end calls `refresh_after_retranscription` on the dialog's
    `run_end_receiver`: `main`'s `_HistoryDialogPresenter`, which reloads the
    History open at that moment (the dialog itself when constructed without
    one). Bound to the History it started from, a History reopened during the
    run had loaded its list before the save and never refreshed.
  - A failure is logged as WARNING `history_retranscription_failed
    reason=...` (it was INFO `ok=False chars=0`). When the Retranscribe
    dialog is gone by the time its failure report arrives on the GUI thread
    (`GuiThreadReporter.post(..., if_gone=...)`, decided there, so no race
    with a close), `on_unseen_failure` sends "Retranscription from History
    failed: ..." through the controller's `background_transcription_failed`,
    the tray notification of a failed queued transcription. An open dialog
    shows the failure itself and nothing is sent twice. A dialog that is
    closed but not yet destroyed (`done()` hides it before its last
    reference goes) receives the report itself; `_on_finished` then sends
    the failure on when the dialog is not visible (review: 26-64 of 300
    failures were lost in that window).
  - `transcribe_audio_file` ignored a refused history write and returned
    success, so the dialog said "Saved to history" for a transcript in no
    entry. It now returns the failure `_TRANSCRIPT_NOT_SAVED_REASON` with the
    transcript after it (`transcript_history.unsaved_transcript_failure`, as
    the unfinished-recordings path already did), and marks a managed last
    recording failed rather than completed (a completion can delete its
    audio); a failure mark that raises too is logged and does not cost the
    message its transcript. Logs and the tray get `failure_reason(...)`,
    which leaves the transcript out. The Retranscribe dialog and the Import
    tab split the message (`split_unsaved_transcript`): the transcript goes
    into the result area with Copy enabled, the status line keeps the
    reason, and the Import tab no longer adds "Fix the settings and try
    again." -- no setting caused it.
  Tests: `test_a_history_reopened_during_a_run_shows_its_entry_when_the_run_ends`,
  `test_a_failure_whose_dialog_was_closed_reaches_the_tray_and_the_log`,
  `test_a_failure_arriving_while_the_dialog_closes_still_reaches_someone`,
  `test_a_failure_the_open_dialog_shows_is_not_reported_again`,
  `test_a_transcript_history_refused_is_shown_where_it_can_be_copied`,
  `test_a_transcribed_file_history_refused_is_a_failure_that_keeps_the_text`,
  `test_a_refused_history_write_keeps_the_text_when_the_failure_mark_fails`,
  `test_an_import_history_refused_shows_its_transcript_and_no_settings_advice`.
- **Unfinished recordings are a directory of WAV files, not an index**
  (2026-10-09; `unfinished_recordings.py`,
  `%APPDATA%\stt_app\unfinished_recordings`). The name
  `unfinished_<local YYYYmmdd_HHMMSS>_<recording id>.wav` carries time and
  id; length and size come from the file. No index means no unreadable or
  stale index; a save writes a new file and skips an id already kept; a
  folder that exists but cannot be listed raises instead of answering
  empty. The startup notice (`main._offer_unfinished_recordings`) first
  adopts a recoverable managed last recording not yet in history: copy,
  then `mark_completed` keyed by its id. A readable orphan is assigned an
  ID based on its newly stored metadata. Temporarily inaccessible metadata
  prevents adoption until it can be read. Only an import's history entry
  (mode "import") says a kept
  recording was transcribed, and the slot check ignores mode "streaming"
  entries (`main._is_partial_transcript`): a dying stream writes its partial
  text under the recording's id and keeps the whole audio for Retry, and
  reading that entry as "transcribed" deleted the only complete audio
  (review of 3ee1e23). A kept recording whose import entry exists is not
  offered and
  its file is deleted, unless that transcript has a gap marker or the entry
  links to that very file (`source_audio_path`; kept, the only audio); an
  history with no readable copy offers everything and deletes nothing. With
  only a partial history or a backup of a locked primary, explicit links
  still hide their audio from the notice and matches by ID alone never delete it.
  A listed row might still be linked by a transcript absent from that snapshot.
  Delete, Keep files and the recovery worker check the current complete History
  before touching audio, and recovery checks again under the History lock at its
  commit. A confirmed link retires a stale row and leaves Show in folder
  available. A failed check leaves the original untouched. Check lexical and
  resolved paths, since Show in folder resolves the WAV before opening Explorer
  and Import can save that spelling of a junction path. Startup limits physical
  lookup to the recovery WAV and plausible History links, and uncertainty
  prevents automatic removal by recording ID. Import and recovery also reserve
  the resolved WAV through the History commit, so an in-progress Import cannot
  link a file that recovery just moved or deleted. A busy refusal is retryable.
  Managed Import and recovery also reserve the recording ID before provider
  work, including when startup has completed the managed slot but retained its
  WAV. Managed Import verifies and reserves any existing unfinished WAV too.
  It asks the user to resolve the unfinished recording before provider work
  when its contents differ or cannot be read. A stale row
  with an Import entry for the same ID stops before provider work, even when
  History associates the transcript with the managed slot instead of linking
  the unfinished path. Recovery reservations and History lookups use the
  unfinished file's spelling of the ID, including legacy timestamp IDs.
  Conditional updates to the managed slot use the original stored ID.
  Dictation completion, rollback and quit check both
  reservations and existing History links before moving or deleting a shared
  WAV. If a move is refused, a gap transcript can link the original. History
  checks that an unfinished path exists through its commit. Managed Import
  can reconstruct a missing recovery copy from the original slot snapshot.
  A WAV archived when a capture ends carries the UUID returned by its own
  managed write, including when a streaming provider fails while recording
  or while Stop collects the last microphone blocks. If the write fails or
  the path does not persist audio, the archive uses the timestamp alone.
  The archive picker and retention count still recognize older names. Import
  claims a recovery identity only when the file is in the configured archive,
  has the UUID of the managed recording or a current unfinished recording,
  and matches its WAV byte for byte. A match with the managed recording
  uses the verified snapshot bytes and reserves its UUID. Any matching
  unfinished WAV is reserved as well, including while the managed slot still
  holds the audio after startup recovery. Delete and Keep files then report
  that the recording is in use. A stale recovery row sees the
  successful Import entry, even when the user picked the archive before Quit
  put the original in the unfinished store. After a successful import of
  a verified managed or Retry snapshot, retire the in-memory failure with that same
  ID and those same bytes. Drain worker notifications before Quit or the
  next capture can save the already imported recording again. Keep the
  failure if History refused the transcript or a gap has no audio copy.
  Reserve the ID before checking the archive and also while a Retry is
  queued or running. A second Retry may replace one with different settings.
  Retire the button for a resolved recording even if another failure waits.
  If a newer capture made a safety copy during Import, check the current
  registry and compare the archive and the secured bytes again before
  deletion. Skip that archive access on Quit. A partial's linked audio
  never shares the recovery action's identity.
  A verified archive import completes the matching managed slot before
  rotation can make a new copy. Compare both ID and WAV under the slot lock.
  A gap in an archive import links audio outside the archive count. If Import matched the managed snapshot,
  its verified bytes can be kept under their original ID. If that ID already
  names audio that differs or cannot be read, a gap gets a new copy of the
  snapshot. For either result, History links the imported audio without the
  shared ID, so the other WAV remains available for recovery after a restart.
  A successful conflict import releases the matching managed slot only while
  the saved History link still matches its snapshot bytes. Startup adoption
  and the last-slot overwrite likewise require a byte-verified recovery copy.
  If the ID is already held by a different or unreadable WAV, write the
  managed bytes under a free ID suffix and keep the existing WAV. Verify and
  reuse that suffix if a prior attempt saved the copy but could not complete
  the managed slot.
  Without a match, a gap gets a new copy with a fresh identity before writing
  History.
  This also preserves gaps from older archive names. A refusal to keep the
  copy carries the gap text back to the dialog. Complete archive imports and
  unrelated files link their selected audio. An explicit Import can still
  retranscribe a recording already in History.
  Startup resolves the archive destination without opening or creating it. Keep
  files reports an unavailable archive if chosen, while the notice can still
  show or transcribe the original recordings.
  `transcribe_unfinished_recording` keeps the file as the recording settings
  keep a dictation's audio (owner's request 2026-10-09): with "Archive every
  recording" it copies to the archive as
  `recording_<recorded stamp>_<NNNNNN>.wav` before the History append and
  retains the original until the append succeeds. The retention count
  (`_prune_recordings`, run after a successful append) counts it as the
  newest file and does not delete it under its new entry; with only "Keep
  last recording after successful transcription", or when a recovery used a
  fallback language and either retention option is on, it is kept under
  `kept_<stamp>_<id>[.<language>].wav` in the recordings folder
  since 2026-11-24 (never deleted by "Keep Recordings"; the managed slot holds the newest
  dictation and is never overwritten by an older recording); otherwise it
  is deleted, only after the entry exists. The entry points at the kept
  file. A gap transcript, or a language fallback with retention off, leaves
  its file in the unfinished folder. A failed copy leaves the
  file in place with the entry pointing at it. When a History write fails,
  any staged audio copy is removed and the original remains available for
  recovery. A transcript it saved is also listed as
  waiting to be inserted (owner's idea 2026-10-09): nothing is pasted on its own, but the
  controller's Qt thread (`unfinished_transcript_saved`, queued from the
  notice's worker) records an `_UndeliveredInsert` row with the entry and
  the recording's time, which the re-paste pastes at the current caret and
  the not-inserted count includes (`docs/agents/text-insertion.md`). Its
  row says "From earlier session", not "Not inserted" (owner's decision
  2026-10-17: no insert was ever attempted), and the notice's text and
  final status say so. "Keep without asking again"
  moves files to the recordings folder under their own name, which the
  recordings count (`recording_*` only,
  `app_paths.ARCHIVED_RECORDING_NAME_RE`) never deletes -- they are
  untranscribed -- and "Use last recording" never picks (it goes by
  `app_paths.ARCHIVED_RECORDING_NAME_RE`,
  `LastRecordingStore.selectable_path`; 2026-10-23: a newer `unfinished_*` file
  was answered instead of the newest dictation's archive file); a move never
  replaces an existing file.
- **Ask about unresolved audio without implying that the app crashed**
  (2026-12-18). An ordinary `skipped` recording stays in the managed slot
  outside the startup notice. Previously saved WAVs and statuses retain
  their existing recovery behavior. For one file, Transcribe and Discard
  recording need no selection.
  With several, Discard selected acts only on actionable rows. Require a
  default-No confirmation before deleting recovery files. Ask again next
  start changes nothing. A failed History write offers Copy transcript and
  warns at Quit while the notice is open. Size the table for one to six
  rows at open and keep geometry stable during the run. At 9 pt on Windows
  the single-file dialog was 680 by 288 px and six rows used 680 by 438 px.
  Size the data columns for full timestamps and units in the final font.
  Show bytes below 1 KB and switch to MB when the rounded KB value reaches
  1024. A concurrent Retry refusing an archive import is a normal busy
  result. Report it to the caller without logging a provider failure.
  A live stream partial needs a persistent WAV even if ordinary archiving
  is disabled or fails. A rotating archive alone is insufficient. Use
  a distinct ID for its History link, so a failed stream remains actionable
  on restart and discarding the retry cannot break the partial's audio.
- **A recording carries the language it was made in** (owner decision
  2026-10-17; Retry transcribes in that language, `docs/agents/controller-and-jobs.md`).
  `LastRecordingState.language_mode` is written by
  `save_recording(language_mode=)` from the recording's own settings snapshot and
  rides every later mark of the state (`asdict` writes it back). An additive
  field, so no schema bump: a file the previous version wrote reads as `""`
  (unknown, as does orphaned audio without a state), which Retry answers with the
  language selected now; an older version reading a newer file ignores it.
  The unfinished-recordings directory has no index, so its copy of that language
  is in the file name, `unfinished_<stamp>_<id>[.<language>].wav` (neither part
  can hold a dot; a file without one is as before and reads as unknown), and the
  startup adoption of the managed slot copies it. The name always holds the
  language the recording was *made* in, also when a retry of it ran under the
  selected language, and the startup transcription uses it only where the
  engine and model selected then offer it (`_pin_recorded_language`; the notice
  row says when it did not, and the file is kept outside the pruned archive
  with its history entry pointing at it, so
  Retranscribe can redo it in another language). Tests:
  `tests/test_last_recording_store.py`, `tests/test_unfinished_recordings.py`,
  `tests/test_unfinished_recordings_notice.py`.
- **Ctrl+C in either history view copies the whole selection** (explicit
  `QKeySequence.Copy` shortcut; the default copies one cell).
- **Nothing that only reads may call `appdata_root`** (it creates the folder
  and migrates a legacy `tts_app` install). Use `existing_appdata_root` /
  `existing_settings_path`. `SettingsStore` is the one legitimate caller.
- **Concurrent launches use the migrated profile once it exists.** If
  renaming the legacy folder fails, recheck the current folder before
  falling back. The fallback never recreates the legacy folder. Startup
  checks the profile again after attempting the legacy lock because another
  launch may have moved the data and taken the current lock in the meantime.
- **`file_lock` writes `_held_key` before registering in `_HELD_RESOURCES`,
  and every exit goes through `_close_handle`** (the only remover, also from
  `release()`'s early return); the reverse order stranded the key, so every
  `acquire` raised `LockHeldInThisProcess` until restart.
- **Audio retention: the count deletes archived recordings only, and
  nothing deletes audio that is not fully transcribed** (lead's decisions
  D1-D5 of 2026-11-24, corrected 2026-11-25, after the owner's "never delete
  a recording that has not been transcribed, above all one that was just
  made"):
  - **D1 -- no signal, no archive file**: `_save_recording_artifacts` skips a
    recording whose loudest 100 ms is below `AUDIO_NO_SIGNAL_LEVEL` (muted
    or dead microphone, `docs/agents/audio-capture.md`), logged
    `recording_not_archived reason=no_signal`. A recording with signal that
    the silence gate rejects is retained in the managed slot. With archiving
    on, save a kept copy outside the quota because the gate can be wrong
    about quiet speech.
    Cost: one more level scan at the stop with the archive on (0.7 / 5.6 /
    26 ms for 10 s / 60 s / 5 min, measured 2026-11-24 on HomeBase).
  - **D2 -- the count never deletes a file still needed**:
    `_prune_recordings` skips a path in `_audio_paths_still_needed()` -- the
    files `transcribe_audio_file` holds for its whole run
    (`_audio_file_in_use`, a counted, locked registry: History's
    Retranscribe and Import wait in the one lane, and a dictation ending
    meanwhile pruned the file they were about to read) and the
    `source_audio_path` of every live job. The registry and prune compare
    resolved paths so an Import from Explorer's physical directory is still
    protected when the configured archive uses a junction. The folder can
    temporarily exceed the count while an older file is in use.
  - **D3 -- kept copies are never counted or pruned** (taken back
    2026-11-25; the 2026-11-24 version counted them): the audio of a gap or
    fallback transcript and of a transcribed unfinished recording ("Keep
    last recording" only) is moved into the recordings folder as
    `kept_*.wav` (`UnfinishedRecordingStore.move_to(as_kept_copy=True)`,
    `app_paths.KEPT_RECORDING_NAME_RE`), and `_prune_recordings` counts and
    deletes only `recording_*.wav`, as before 2026-11-24, keeping D2's
    protection; a file it cannot remove (open in another program) is
    skipped and logged `recording_prune_failed`, and the next oldest goes
    instead (it used to stop the whole prune). Why: part of a gap's recording returned no text, and the
    review showed that with the limit at 1 the next recording deleted a gap
    copy and that lowering the limit wiped all of them -- the deletion of
    not fully transcribed audio the owner forbade. `unfinished_*` files are
    never pruned either. Audio whose History write was refused while the
    slot had moved on is no kept copy: `_drop_unlinked_audio_copy` returns it
    to the unfinished store under its `unfinished_` name
    (`UnfinishedRecordingStore.take_back`), and the next start offers it. A
    History entry whose archived audio was pruned stays; it can no longer be
    retranscribed (the "Keep Recordings" hint says so, and that kept copies
    and untranscribed recordings are never deleted automatically).
    Accepted cost: kept copies pile up (`known-limitations.md`; idea in
    `docs/ROADMAP.md`).
  - **D4 -- a recording without a transcript is in a durable file before the
    slot is overwritten**: `_persist_last_recording_audio` first calls
    `_secure_recordings_without_transcript`, which writes every job still
    transcribing and every failure held for Retry
    (`_recordings_without_transcript`, shared with the quit's
    `_keep_unfinished_recordings`) to the unfinished store once per session
    (`_secured_recordings`). A secured file is deleted only once its audio
    demonstrably exists elsewhere or its complete text is in History with no
    audio needed: `_after_the_history_write` releases it only for an entry
    without a gap marker or language fallback whose job linked no audio copy
    (a gap transcript whose copy failed keeps it: it may be the only audio),
    never the file the entry links (`linked_path`), and a refused write
    keeps it (the text is only in memory). A gap or fallback copy that takes the secured file
    over removes it from the registry, moved or not: the review of
    2026-11-25 reproduced a move that failed (recordings folder not
    writable), History linking the file in the unfinished folder, and the
    release then unlinking it. A Cancel keeps the file if Retry or another
    job still needs it (`_recording_still_pending`), the streaming finalizer
    left a usable partial, or Cancel already knew of a streaming failure.
    A known failure remains recoverable through the next recording or Quit
    while the finalizer and its terminal signal are still pending. The
    partial's History entry links the
    file in the unfinished store even if Cancel retired a queued worker or
    Quit arrived before the worker returned. Quit can release an aborting
    job's secured file once its audio is no longer needed. A failure pushed
    out of the in-memory Retry list
    (`RETRY_OLDER_FAILURES_MAX`) is written there instead of dropped
    (`_keep_dropped_failure`, logged `retry_failure_dropped ... kept=<path>`)
    and leaves the registry, so nothing in the session deletes it; when that
    write fails it stays in memory past the limit instead of being dropped.
    A secure write or a dropped failure's write that fails tells the tray,
    naming the unfinished recordings folder and the count, at every stop or
    failure that leaves a recording unsaved: each is a new failure (five
    recordings into an unwritable folder give four notices; `busy_overlay_error`,
    the generic tray warning: the "Transcription failed" title of
    `background_transcription_failed` would be wrong). A crash
    now leaves the slot plus every older pending recording; the next start's
    notice offers them. A result whose History write was refused counts as
    without a transcript and is secured too, also while its paste waits
    (review 2026-11-25: such a gap transcript was pasted with no audio left
    anywhere). The startup notice never offers, deletes or moves a file
    that any History entry links, whatever the entry's mode
    (`main._without_transcribed_recordings`; it matched only import entries,
    so a dictation's gap copy whose move failed was offered and its Delete
    removed the entry's only audio). `take_back` renames a kept copy also
    in the store's own folder (the recordings folder set to it) and picks a
    free name (`<id>-<n>`) when the name is taken. A gap or fallback copy of the same recording takes
    the secured file over (`_keep_audio_with_transcript` asks `find`
    first, so it needs no write: a full disk that refused the fresh copy
    left the retry's audio unkept before). At Quit, the transcript links
    the unfinished file directly to avoid opening a potentially unavailable
    archive. Cost: one
    WAV write on the Qt thread per pending recording, once, only when a
    previous recording is still pending at the stop: 11 / 15 / 21 ms for
    10 s / 60 s / 5 min (median of 5 on HomeBase's SSD, my 2026-11-24
    measurement), and about 40 ms for one 10-minute recording (19.2 MB) or
    206 ms for five of them through `atomic_write_bytes` (reviewer,
    2026-11-25). Kept on the Qt thread: five 10-minute recordings pending at
    once is rare, and a write off the thread would race the slot write it
    must precede.
    A quiet recording with signal intentionally skipped by the gate can be
    transcribed through Use last recording while it occupies the slot. It
    takes priority over an archive with a newer modification time. With
    archiving on, try to write `kept_*.wav` even if saving the skip status
    fails. On rotation, verify the kept copy by bytes or write it if needed.
    It records the recording time and language and stays outside the startup
    notice and archive count. Use the profile's default recordings folder
    when archiving is off or its configured folder refuses a copy. If the
    kept copy cannot be written, verify or write an unfinished recovery copy
    before replacing the old slot. If neither copy works, preserve the old
    slot. If the new gated capture cannot be saved to the slot or as a kept
    WAV, attempt recovery immediately under its own ID and offer Retry. If
    recovery also fails, tell the tray that the new audio is held in memory.
    A gated interruption with signal whose slot save failed takes that same immediate
    recovery path with its recording time and language.
    Reuse a byte-identical local fallback even if the configured folder is
    writable again. A symlink can point to the slot being rotated and never
    proves that an independent kept copy exists. The Import Audio folder
    button and the initial file picker open the local folder while automatic
    archiving is disabled. A previously selected file still takes priority.
    Starting an explicit import from either the default or the configured
    folder can resolve a matching capture even if archiving has since been
    switched off. Verify ID and bytes as for a prunable archive. The kept
    file itself stays outside pruning, including after a partial import.
  - **D5 -- the startup slot check matches by recording id only**
    (`main._last_recording_already_transcribed`). The 0-180 s timestamp
    guess (from 2026-03-29, when entries began carrying the id) completed a
    slot whose recording stopped while the previous transcript was written,
    then a crash: with "keep last recording" off its audio was deleted
    untranscribed. A slot without an id match is now adopted into the
    unfinished notice: the user may see a recording offered whose
    transcript is in History under no id (entries written before
    2026-03-29, or a write the store refused), and transcribing it again
    costs a second entry.
