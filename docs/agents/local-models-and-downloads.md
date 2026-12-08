# Local models and downloads: design decisions

Binding project rules, condensed from the entries moved out of `AGENTS.md` on
2026-09-30. Read before changing local runtimes (faster-whisper, onnx-asr,
Granite CTC, Nemotron, Node/ONNX), the model inventory, the download slot or
download progress. Each entry gives the rule, the reason and the decisive
evidence; earlier versions and full measurements are in `docs/learning-log.md`
and git history. Entry order is kept ("above/below" refers to this file);
"Known limitations" is `docs/agents/known-limitations.md`.

- **Use the verified model and audio path at runtime** (2026-12-02).
  Whisper opens the complete cached snapshot directly. ONNX models must
  have real artifact files and the Node runner receives an absolute
  model path. Canonical cache paths share the download lock, including
  directory aliases. Interrupted CLI downloads clean their own target
  under the same lock. Local ONNX file import keeps native PCM support
  and decodes the other offered formats in bounded PyAV blocks.
- **Match Node architecture to the frozen bundle.** The Windows x64 bundle
  carries npm add-ons installed with x64 Node. It checks executable PE
  headers before choosing Node from PATH, the installation directory, or
  `STT_APP_NODE_PATH`. Building the bundle checks the tool architectures
  and exercises the Transformers.js import after npm install. Source
  checkouts can use native ARM64 and prefer npm beside their selected Node.

Verbatim pre-condensation text: `git show e608f86:docs/agents/local-models-and-downloads.md` (original AGENTS.md: `df2642a`).

- **Windows ARM64 drops CTranslate2 and nothing else**
  (2026-10-09). CTranslate2 has no `win_arm64` wheel, so `pyproject.toml`'s
  `[tool.uv] override-dependencies` re-states faster-whisper's own
  `ctranslate2>=4.0` for every platform except Windows ARM64; `uv sync` there
  then installs faster-whisper without it, on purpose: the Silero speech
  check reads `faster_whisper/assets/silero_vad_v6.onnx` through
  `find_spec`, and faster-whisper carries `tokenizers` (Granite CTC), `av` and
  `huggingface-hub`. `uv sync --frozen --dry-run --python-platform
  aarch64-pc-windows-msvc` is the check; without the override it stops at
  ctranslate2. `local_runtime_support.unavailable_reason(model)` is the one
  answer, from `find_spec` of `ctranslate2` and `faster_whisper` (no import:
  CTranslate2 loads a large native library, and pickers ask per row). It is
  asked by the transcriber (before the download in `_ensure_model`, and only
  for the default model factory), the benchmark `_run_case`, the picker label
  (`[unavailable]`), the note under the model picker, the Models tab (row
  status, "Download selected", "Download all missing"). The model stays in
  every picker instead of being hidden: a stored selection must keep showing as
  itself (a selected local model is strict, never substituted or rewritten).
  A failing `find_spec` answers "available", so a quirk of the lookup never
  locks the user out of a working runtime. Do not add `faster-whisper` to a
  platform marker: that would also drop the Silero graph. Unverified: that
  the app starts and these paths behave on real ARM64 hardware.
- **Temp files for audio**: `transcribe_batch` writes a temp WAV because
  `WhisperModel.transcribe()` is most reliable with file paths.
- **Inventories live in their own JSON cache, not `settings.json`**, so the
  Models/Benchmark tabs render at once without mutating settings; disk
  verification follows after paint and at startup. The scan runs in a
  subprocess so it cannot stall Qt. Timings are logged as `settings_timing`;
  the lists keep `AdjustToContents` (check the log before changing that).
  The tray prepares a hidden settings dialog after startup; it reloads
  settings before showing.
- **Every caller parked in the download slot is registered**
  (`ModelDownloadCoordinator.has_waiting_download`), and a cancelled Local-tab
  download keeps partials while one exists: `has_explicit_interest` cannot see
  a parked preload, whose resume bytes a cancel otherwise deleted. Register
  unconditionally, give back in a `finally`; counting only when the slot looks
  busy races with `release` clearing `_active`.
- **A preload queued behind another download says so**
  (`_preload_waits_for_another_model`): `_download_model_for_preload` sets
  phase `download` before blocking in `acquire`, so detail and phase word must
  both ask, or the overlay shows a frozen percentage of an idle directory.
- **Local download queue**: one worker process, serial (predictable cache
  writes, safe kill). Waiting rows show `Queued, 2 of 3`. No parallel
  downloads: same bandwidth, more processes and cleanup bookkeeping. Cancel
  clears the queue and removes unusable `*.incomplete`, keeping complete files.
  - A Download pressed while the worker drains a cancel runs (it was queued
    after the cancel): the worker consumes the event and continues, exiting
    only on an empty queue.
  - A drain that saw a Cancel reports it: `_cancel_local_model_downloads`
    records discards in `_local_model_download_removed_by_cancel`, consumed
    with the event by `_consume_cancel_locked`; `_canceled_drain_summary`
    renders ordered groups (downloaded, failed, canceled, removed), later ones
    starting "Then". "Download canceled." only when something was killed or
    removed. A drain that ran nothing says "No downloads ran." (success False,
    warning colour), never "Downloaded: ".
  - `_start_local_model_download` refuses after `_shutdown_started`, or the
    `aboutToQuit` drain starts a fresh download.
  - The cleanup sentence reports a state: `_CleanupOutcome` carries
    `_CLEANUP_NONE` / `_CLEANUP_RAN` / `_CLEANUP_KEPT` / `_CLEANUP_SKIPPED`
    through `_run_download_worker`, because zero counts also arise from
    `_cleanup_unless_awaited` keeping partials for a waiter, the
    `ModelDownloadCanceled` arm of `_download_local_model_in_subprocess`, and
    a Cancel that interrupted nothing. Sentences name their model (`cleanups`
    holds `(model, outcome)`); "No incomplete files remained." speaks only
    when nothing else does.
  - `cleanup_incomplete_model_download` counts after a successful unlink and
    returns `IncompleteCleanup(removed_files, removed_bytes, left_files)`;
    `_CleanupOutcome.left_files` yields "could not be removed: still in use"
    (`scripts/download_model.py` has its own). `_remove_partials_under` tries
    every partial once (`_unlink_once`), clears read-only on the refused ones,
    pauses 10 ms once for the whole sweep, then retries them
    (`_retry_unlink`) and asks `exists()`: a file another program is deleting
    refuses, then vanishes. A file that stays gets its read-only attribute
    back.
  - `_model_cache_dirs` dedupes roots by `_same_directory_key` (`realpath`
    with an extended-length `\\?\` prefix folded away), not `normpath` (8.3
    short names and the prefixed spelling counted a held partial twice);
    returned paths keep user spelling.
  - Preloads report it too: `_note_preload_cleanup` (by generation), appended
    by `_on_model_preload_done` for an explicit cancel and for a save leaving
    the local engine (no `_preload_cancel_requested`; failure arm).
  - The crash arm clears `_local_model_download_removed_by_cancel` too.
- **Download progress is the downloader's own byte count, not directory
  growth** (2026-09-20). `estimate_cached_model_bytes` sums `st_size`, the
  highest offset, and Xet writes up to 60 ranges out of order (36.4% claimed,
  12.1% present). The worker (`local_model_download_worker.py`) installs
  `snapshot_download(tqdm_class=hub_progress_tqdm_class(...))` and streams
  `@@STTDL@@{"event":"bytes",...}`; a daemon reader
  (`local_model_download._pump_progress`) must drain it or the child blocks in
  hf_xet's callback. `model_download_process_error` uses `wait()`, not
  `communicate()` (second reader).
  - **Read two bars, by exact name, never by `unit`** (2026-12-07). The
    aggregate `huggingface_hub.snapshot_download` counts bytes hf_xet has
    written to the file in order, and moves in blocks: measured with the real
    Granite TurboCTC model (553 MB, one Xet file, 14 MB/s, hub 1.33.0, hf_xet
    1.6.0, through the app's worker) it read 2.5 MB for 12 to 14 s, then 113,
    202, 317 and 553 MB in single steps, so the Models tab showed 0, 18, 27, 36,
    54 and 100 % with gaps of up to 14 s and a rate between 0.0 and 27 MB/s on
    a line that never left 13 MB/s (faster-whisper `small`, 486 MB, the same:
    0, 14, 28, 56 %, a 21.6 s gap). `...snapshot_download.transfer` counts the
    bytes as they arrive (every 0.1 s, equal to the WiFi adapter's receive
    counter within 4 %), but ends below the file's size because Xet
    deduplicates inside it (505 of 553 MB), and carries no total of its own.
    `hub_progress_tqdm_class` therefore reports `(done, total, transferred)`:
    `done` is the larger of the file count and the network count (the latter
    held at 99 % of the total, so only the file's count can say 100 %), `total`
    is the file bar's, `transferred` is the network count (the file count
    only when the hub has no transfer bar, before 1.32.0; a file served from
    the local chunk cache adds nothing to it; so a download served wholly from
    the chunk cache has no rate and no time left, see
    `docs/agents/known-limitations.md`). Never add the two counts. The thread-pool files
    bar and anything unnamed are ignored. The last step of a deduplicating
    file (91 % to 100 %) is the file catching up and is real.
  - **Plain HTTP (a repository without Xet, hub 1.33) steps once per 10 MiB**
    (2026-12-08). `http_get` calls `progress.update(len(chunk))` and
    `update_transfer` together, once per `DOWNLOAD_CHUNK_SIZE` (10 MiB), so
    both bars carry the same count and the `.incomplete` file grows in the same
    steps (checked on disk: it is not a finer reading, so adding it changes
    nothing). At 4 MB/s a step is 2.6 s, 1.9 points on a 553 MB model; the
    percentage staircase is the hub's granularity and is accepted. The rate is
    not: a staircase read as a series of samples looks like a stall between
    steps and drifted 4.19 to 1.9 MB/s. `measure(reading_at=)` takes the
    parent's `DownloadBytesSample.measured_at`, the moment the reader saw the
    count change, and the tracker keeps one point per change of the count and
    takes the slope between change points. A count that stops is believed
    only after 1.5 times the last step's length (at least 1 s), so a real stall
    still pulls the rate to 0 and a smooth series (Xet, 0.1 s) is unaffected.
    Final review (2026-12-08): the last gap is kept apart from the samples,
    because the 5 s window evicts the older point of a step longer than 5 s
    (10 MiB every 6 s, 1.75 MB/s) and the grace then shrank to 1 s, so every
    step read 0.0 B/s for its last second (reproduced: polls at 11.0 and
    11.5 s of each step). A series that starts at a source switch starts at
    the moment its count changed, not at the poll that saw it (a rate twice
    too high for the first step: 5.0 against 2.5 MB/s). A JSON `true` is not
    a byte count. The gap the grace is computed from is capped at
    `_MAX_STEP_GAP_SECONDS` (105 s, the spacing of 10 MiB steps at 100 KB/s,
    the slowest download that should still read a rate): without the cap one
    late chunk after a 580 s stall kept a rate of about 18 KB/s alive for
    about 14 minutes (1.5 times the gap) before a real stop read 0 B/s; now it
    reaches 0 about 160 s after that chunk.
  - **The percentage can fall when a download fetches bytes the baseline already
    counts, and then it can fall repeatedly** (2026-12-08, final review, left as
    is). The shown total is `max(baseline + the hub's total, table)`, and the hub
    adds each file's size to its total only when that file starts. A fresh
    download (baseline 0) and a resume of missing files (the files left are known
    at once) never fall. A download that re-fetches files whose old versions are
    already in the baseline does: every starting file adds to the denominator
    while the baseline is in the numerator. Real tracker and offset hook,
    `granite-speech-5.0-2b` (table 1,730 MB), files of 400, 300 and 1,000 MB
    starting one after another: baseline 1,730 MB shows 81, 71, 88, 62, 71, 100 %
    (three falls of 10 to 26 points; the directory reading before the first
    worker event shows 100 %); baseline 1,000 MB shows 58, 58, 81, 52, 63, 100 %;
    baseline 0 shows 0, 0, 23, 23, 40, 98 %; a resume with 1,330 MB present and
    400 MB left shows 77, 100 %. So the condition is not `baseline >= table`
    alone but overlap between the baseline and the files fetched again. No
    normal flow reaches it: it takes replaced or damaged files over an existing
    folder, for example a release that changes a model's pin while the hub cache
    still holds the earlier revision's blobs (`completed_download_bytes` caps the
    baseline at the table for exactly that reason). Not seen live. Without a
    baseline the same mechanism can lower the percentage once, when the reported
    total passes the table (synthetic: 92 % to 79 % for `large-v3-turbo`, 1.5 GB
    done, 1.9 GB reported against 1,622 MB); that cannot happen for a roster model
    in the real order, because the totals arrive in the first 1.4 s before bytes
    count (Granite: 4 KB to 551 MB at 1.4 s, 553.0 MB at 2.2 s, table 552 MB) and
    every roster model has a table size. There is no percentage floor: with the
    baseline at the table it would show 100 % for the whole download.
  - The tracker's first reading of a model starts the rate series from the
    downloader's figures like a source switch does (`reset(rate_bytes=,
    reading_at=)`, 2026-12-08, final review): it used to start from the poll's
    time and without the network flag, so the second reading looked like a
    switch, dropped the first and showed "measuring speed" once more (reader's
    two calls: 10 MB at 8 s seen at 10 s, 20 MB at 12 s: no rate, now 2.5 MB/s).
    The app's own tracker is reset with the directory's size first and reaches
    that second reading through the real switch, which was always right.
  - **The mirror takes over mid-download** (2026-12-08). The mirror's reading
    is directory growth, which starts again from what the failed Hub download
    left on disk and is below the high-water mark. The tracker restarts its
    rate series and, when the new reading is below the peak, the peak
    (`ModelDownloadProgress.restarted`): the bar goes back to the mirror's real
    figure, not backwards in silence, the rate is measured afresh, and the
    status line says "Hugging Face failed, retrying from the ModelScope mirror";
    once the worker has named the host that holds the copy (its `mirror`
    event, `model_download_process_mirror_host`), it says "Hugging Face
    failed, downloading from modelscope.ai" and the finished line reads
    "Downloaded: <model> (from modelscope.ai)".
    The percentage may therefore step back once, only at this switch.
    Losing the downloader with a reading at or above the peak (a download
    that finished, or a mirror that already holds more than the Hub did) is
    not a restart: the peak stands and only the rate series is cleared. The
    restart text stays until the next download of the model starts (`reset`).
    Why the figure falls instead of being held: held at the old peak, the bar
    stood still with rate 0.0 and no ETA for the minutes the mirror needs to
    catch up (reproduced: 51 % and 0.0 B/s for 28 s). Not proven live: only
    a fake switch is tested; a real Hub failure midway was not provoked.
  - The percentage text is at most 99 until the download is complete
    (`ModelDownloadProgress.percent`): 99.6 % rounds to 100 and would say done
    while the file is still being written.
  - **The hub 2.6.0 upgrade leaves the two bars unchanged** (2026-12-07, real
    downloads into a throwaway `HF_HOME` through `hub_progress_tqdm_class`,
    huggingface-hub 1.33.0 and 2.6.0 side by side): the 78.2 MB faster-whisper
    `tiny` gave 14 progress events on both, the nine small files of the Granite TurboCTC repository 20
    on both, every sequence monotonic and ending at the full size, no
    `*.incomplete` left. The large-model staircase and the plain-HTTP 10 MiB
    step above were not re-measured on 2.6.0.
  - **Two real downloads through the app's worker on 2.6.0 and hf-xet 1.8.0**
    (2026-12-08, faster-whisper `tiny`, 78.2 MB, Xet, throwaway `HF_HOME`;
    the real `ProgressReporter`, parser and tracker, the retired model mapped
    back to its repository for the run): 42 and 39 events, `done` and
    `transferred` monotonic, last event 78,203,619 of 78,203,619 with 77,845,049
    network bytes, the percentage monotonic and 100 at the end, no
    `*.incomplete`. The first 11.0 s, the second 9.0 s; the network count ran
    9.0 and 10.4 MB/s from its first to its last event; replaying the recorded
    events at the tab's 0.5 s polls, the shown rate had a median of 7.7 and
    9.3 MB/s (a maximum of 11.6 and 12.3) and the first 3 to 4 s read
    "measuring speed" (8 and 6 of 24 and 20 polls: the metadata files, then
    the 1 s minimum span). The second run
    reused the first one's `HF_HOME` after the snapshot was deleted: the Xet
    chunk cache held 36 KB and the file went over the network again, so a
    cache-served download was not observed.
  - Total is `max(reported, MODEL_ESTIMATED_SIZE_MB)` (the Hub grows totals
    per file; an early 1.1 MB total read 99%); "approx." drops once reported
    reaches the table. Percent is monotonic (except at the Hub-to-mirror switch). Rates need a >= 1 s span and are
    measured on `transferred` (`ModelDownloadSpeedTracker.measure(rate_bytes=)`;
    the worker's event carries it as `"transferred"`, absent from a worker of an
    older build, then the file bytes are used), because the file count
    catches up in one step at the end and read 23 MB/s for a 14 MB/s line.
  - Unrecognised input is ignored and the parent falls back to directory
    growth, logged once as `model_download_progress_absent`. The ModelScope
    mirror has no hook; the worker sends `DOWNLOAD_PROGRESS_UNKNOWN` so the
    display does not freeze. That mark retires the worker's `ProgressReporter`
    (2026-12-08, final review): the pending publication timer is cancelled,
    the counts are dropped, later reports from the failed Hub download are
    ignored, and every write happens under the reporter's lock. Before, the
    timer, a hook thread that had taken its sample before the mark, and
    `main()`'s final `flush()` could each write Hugging Face's last sample
    after the mark, so the parent showed the old percentage and 0 B/s for the
    whole mirror download.
  - Progress bar and "Next: ..." line take no room while hidden (2026-11-24;
    until then `setRetainSizeWhenHidden`, because the stretching list above
    them moved the buttons 25 px). They sit below the buttons and the list gives
    way instead of the page, so appearing moves nothing above them
    (`docs/agents/settings-dialog.md`, "The Models tab's group").
  - Already-complete files are invisible to the hook:
    `completed_download_bytes` measures a baseline first and
    `offset_progress_hook` adds it, excluding `*.incomplete`, `*.ms-part`
    (reported via `initial=`), symlinks and `<local_dir>/.cache`, capped at
    `MODEL_ESTIMATED_SIZE_MB`. A blob hub copied into `snapshots/` (no
    symlinks, `_create_symlink(..., new_blob=False)`) counts once: a same-size
    real file there is that blob's copy. A source switch keeps the high-water
    mark and clears only the rate samples, except the Hub-to-mirror switch
    above.
  - A reader that outlives its join owns the pipe: on Windows closing a pipe
    under a blocked read blocks (16.56 s with a grandchild holding stdout).
    `_close_progress_reader` logs `model_download_progress_reader_still_reading`
    and leaves the close to the reader. `release_model_download_process` waits
    for nothing (mostly Qt-thread callers); the spooled error log holds a lock
    across read-and-close and release, or the only error text read as "". The
    malformed-event latch lives on the child's `_ProgressState`.
  - huggingface_hub 1.32.0 never resumes partials (upstream PR #4228:
    process-unique `<etag>.<8 hex>.incomplete`, deleted in a `finally` a
    killed child never runs); still true on 2.6.0 (2026-12-07: `tiny`
    killed at 67 MB left one `<etag>.<8 hex>.incomplete`, the next
    `snapshot_download` re-fetched the whole 75.5 MB file in 8.4 s and left
    that partial behind, exactly as 1.33.0 did in 9.5 s). `remove_orphaned_hub_partials` clears
    `*.incomplete` (never `*.ms-part`, which the mirror resumes) under
    `download_destination_dir` only, not following junctions or symlinks
    (`_partials_below`), never raising; it runs in
    `start_model_download_process` before the child starts and in both
    snapshot functions (`scripts/download_model.py` bypasses the launcher).
    A cancelled large file restarts from zero; stay on
    the newest hub anyway (Xet repos never resumed).
  - Settle hub's symlink probe before threads start (`_settle_symlink_probe`,
    keyed by the `commonpath` of blob and pointer): `are_symlinks_supported`
    caches `True` before testing, so without the privilege a second thread
    dies with `OSError [WinError 1314]`, not the `PermissionError`
    `_create_symlink` catches (11 of 12 cold runs failed, 0 after). Only
    `models--<repo>` layouts; guarded by `except Exception`.
  - The child runs with `HF_HUB_DISABLE_SYMLINKS_WARNING=1`, or the warning's
    `warnings.warn(message)` line becomes a failed download's reason.
  Verified against a local stand-in only, not Xet or the real Hub; such probes
  must set `STT_APP_DISABLE_MODELSCOPE=1` or they fall back to the mirror.
- **Exactly one download slot, across every process of one Windows user**
  (`model_download_coordinator`), because separate preload and queue workers
  on one cache caused hidden downloads, 0%-forever bars and deleted partials.
  - Every download goes through it, including load-path downloads
    (`_ensure_snapshot` / `_resolve_model_path` via `run_coordinated_download`;
    the only download Cohere/Granite have with `keep_onnx_model_loaded` off).
    A load-path download runs in the same worker process as the Local tab's
    (`local_model_download.download_model_via_worker_process`, polling
    `cancel_check` and the shutdown flag every 0.1 s, terminating the child):
    `snapshot_download` has no cancel hook, so in the calling thread a Cancel
    reached it only while it waited for the slot (2026-10-03). The preload
    path's rules apply: a cancel is not honored while `has_explicit_interest`
    (the Local-tab request joins the finished download instead of restarting
    from zero), and an honored one calls `cleanup_incomplete_model_download`
    unless `has_waiting_download` (leftovers are logged as
    `model_download_canceled_partials_left`; the controller's tray note is not
    reachable from here). A shutdown keeps the partials for the orphan sweep.
    Progress is not displayed there; the failure text is the child's last
    stderr line.
    `WhisperModel(...)` downloads in its constructor, so `_ensure_model`
    fetches via the slot first, gated on `download_destination_dir` +
    `_has_valid_model_snapshot`; `find_cached_models` is too broad.
  - `acquire()` returns `ACQUIRE_JOINED` if the same model finished while it
    waited (idempotent).
  - Explicit (Local-tab) interest registers at enqueue; the preload checks
    `has_explicit_interest` before deleting partials. Abandoning the queue
    gives claims back (`_discard_queued_downloads_locked`); every exit from
    `_download_local_model_in_subprocess` clears
    `_local_model_download_claimed`, or the model is stranded for the session.
  - `claimed` is not `active`: list, pending set and duplicate check see a
    claimed entry; the bar reads `_local_model_download_active` only.
  - `_poll_preload_download_state` drives
    `_refresh_local_model_download_progress`; the bar tracks its own
    shown-state (children of the hidden dialog report invisible).
  - Nothing waits for the slot on the Qt thread (Nemotron loads in its stream
    worker, not `start_stream`). `main` connects `request_download_shutdown`
    to `aboutToQuit` before teardown, or a waiter starts a download the
    interpreter joins at exit. The queue worker is wrapped in
    `try/except BaseException`.
  - Two layers: an in-process `threading.Condition` (join, interest) and a
    kernel lock (`file_lock.CrossProcessLock`: `msvcrt.locking` /
    `fcntl.flock`) for the benchmark worker and `scripts/download_model.py`
    (a second app is refused by the single-instance guard in `main.py`). A
    kernel lock, not a PID file: the OS drops it on any exit. It does not
    reach another Windows user (`appdata_root() / "locks"`; Known
    limitations).
  - Keyed on the cache directory, not the model (shared blob/ref trees); an
    empty Model Folder is one identity. Taken after the in-process slot and
    outside the condition (waits can take minutes); every exit hands the slot
    back; a filesystem that cannot lock warns and degrades to process-local.
  - The gap between holding the OS lock and storing it in `self._cache_lock`
    (read by `_release_cache_lock`) must not raise: publication releases and
    re-raises; `CrossProcessLock.release()` is idempotent, swallows `OSError`.
  - The app's own download subprocess takes no lock (the parent holds the slot
    for `_run_download_worker`); `scripts/download_model.py` takes it.
- **Progress measures the download destination, never a candidate copy**:
  `local_faster_whisper.download_destination_dir` is the single source (ONNX:
  `local_webgpu_asr.webgpu_download_destination`, the flat `local_dir` of
  `download_webgpu_model_snapshot`; faster-whisper: `models--<repo>` under
  `cache_dir`). No `max()` over `_model_cache_dirs`, which exists for
  detection/delete/cleanup (a foreign 9.4 GB fp32 copy pinned a download at
  100%). A parametrized test pins `webgpu_download_destination` to the real
  `local_dir`; symlinked snapshot entries are skipped. One fallback: while the
  destination is absent, `_complete_cached_model_root` may size a root with a
  complete, loadable snapshot (`resolve_cached_webgpu_model_root`,
  `_has_valid_model_snapshot`), so a legacy copy the loader uses (Cohere here)
  is not shown at 0%.
- **A folder the hub returns incomplete is a failed Hugging Face download**
  (2026-12-08). huggingface_hub 2.6.0 does not raise when it cannot reach the
  Hub and the folder already holds something: `_snapshot_download.py` enters
  its "return what is on disk" branch with `if tree_entries is None or
  local_files_only`, so a non-empty `local_dir` (a ModelScope `.ms-part`, an
  old install) or the hub-cache snapshot `refs/main` names comes back as it
  is unless a cached file listing proves it incomplete. 1.33.0 entered that
  branch with `if commit_hash is None or local_files_only`, so for a pinned
  model it went on, failed and raised; for a branch revision (unpinned) it
  already returned the folder. After the hub returns, both download paths
  check the folder with the inventory's own test (`_files_not_installed`:
  the layout's required files, not empty, no Git LFS pointer; Whisper:
  `_snapshot_missing`) and raise `HubFolderIncomplete` inside the same `try`,
  so the mirrors are asked, kept partials resumed and the progress figure
  retired exactly as after a raised error. Its text says the hub returned the
  folder without N required files "as it does when it cannot reach
  huggingface.co", never that a download ran and came out incomplete.
  Measured with `hubgate.py` against the real 2.6.0 behind a refused
  `huggingface.co`: kept partials only and a Whisper snapshot holding only
  `config.json` installed nothing and asked no ModelScope host before, and
  installed from the mirror after; the hub leaves nothing in an empty folder
  when it raises. An old complete install of a pinned model whose table
  changed is returned as it is and stays the old, usable model: the Models
  tab lists it as downloaded and never queues it, and with Hugging Face
  reachable the hub fetches the pinned commit itself. The test fixture
  `blocked_hub` runs every fallback test against both forms, because a stub
  that only raised kept the suite green while the app never reached the
  mirror.
- **ModelScope mirror downloads are transactional and path-contained**:
  listing paths are untrusted; only normalized POSIX-relative paths inside the
  destination (no absolute, drive, traversal or backslash paths); HTTPS
  endpoint and redirects. Write only to `*.incomplete`; resume only on a
  matching HTTP 206 and `Content-Range`, else restart. Publish after flush,
  sync, exact-size check and atomic replace; never a partial at a final name.
- **modelscope.ai is asked only for a hash-checked model; every other model
  asks modelscope.cn only** (2026-12-08, review of round 41). One function
  decides: `modelscope_mirror.modelscope_endpoints(hash_checked=)`. A model
  with an entry in `config.PINNED_MODEL_FILES` (Parakeet v3, Fluid Speech Pro,
  TurboCTC, Granite 2B) asks `UPSTREAM_MIRROR_ENDPOINT` (`.cn`), then
  `OWNER_COPIES_ENDPOINT` (`.ai`); Whisper large-v3, large-v3-turbo, Cohere
  and Nemotron ask `.cn` only (`find_repo`), whether `.cn` misses, errors,
  answers 429 or times out. Why: an unpinned model is trusted on the host's
  own listing and checksum, so every extra host is one more namespace whose
  owner could serve other bytes; on `.ai` none of the upstream repositories
  (Systran, mobiuslabsgmbh, nvidia, CohereLabs) exists today, so whoever
  creates one there would be the source. A pinned model's bytes are checked against the repository's
  table, so a second host adds availability and no trust.
  - The sites have separate accounts and catalogues: `.cn` mirrors upstream
    repositories under their Hugging Face names (Systran, mobiuslabsgmbh,
    Cohere, Nemotron, FluidVoice, IBM Granite 2B on 2026-12-08), `.ai` holds
    the owner's own copies (`qwertz92/...`) and none of the upstream names.
    The order is host-major (every candidate repository on `.cn`, then on
    `.ai`); `.cn` first because it holds the upstream repositories under
    their own names and served every download so far.
  - `STT_APP_MODELSCOPE_ENDPOINT`, when set, is the ONLY host asked, for every
    model, pinned or not: it is the user's own choice (a company mirror, a
    test, keeping the app off one site). An endpoint that is not plain HTTPS
    is refused before any request and the error says so instead of "was
    asked". `STT_APP_DISABLE_MODELSCOPE` turns the fallback off, and the error
    names that switch (`SWITCHED_OFF_TEXT`) instead of blaming a host; that
    shared sentence ends with the pointer to `docs/models.md` for every
    model, Whisper included.
  - The host that served the files is in the log line, the error text, the
    status line and the "Downloaded: X (from host)" line.
- **A host failure is told apart from a missing copy** (2026-12-08). A 404 or
  `Success: false` is "does not exist" (`RepoMissing`); a listing that came
  but cannot be used (a bad path or size) is "failed: <why>"; any other HTTP status, a network error,
  a malformed answer and `http.client.HTTPException` (IncompleteRead,
  BadStatusLine: not an `OSError`, so it escaped the old catch and ended the
  whole lookup) raise `HostUnreachable`, the host's remaining repository names
  are skipped, the next host is asked, and the text says "could not be
  reached (<error>)". When no host answered, the error adds "No ModelScope
  host could be checked for a copy."
- **A pinned model takes a mirror copy only when every file's locally
  computed SHA-256 equals `config.PINNED_MODEL_FILES`** (2026-12-08). Why: a
  mirror copy is a re-upload by someone else, and the pin promises the bytes
  of one Hugging Face commit. Why a table in the repository: it is the only
  record of those bytes that a mirror cannot change; ModelScope's listing
  reports a `Sha256` per file, but that number comes from the same server as
  the bytes, so it can rule a copy out (a listed size or hash that differs, a
  missing file) and never vouch for one. Why local hashing: the bytes that
  get installed are the bytes hashed, after they reached the disk, so a
  truncated, altered or swapped transfer fails. The table holds size and
  SHA-256 per file, generated from the Hub's tree API (`lfs.oid`; a plain git
  file is downloaded and checked against its git blob SHA-1) by
  `scripts/pinned_model_files.py`, and its keys are the layout's allow
  patterns (`_pinned_allow_patterns`), so the Hub path and the mirror path
  download the same file set. `install_verified_copy` walks the candidates
  (per host: the model's own repository name, then
  `config.MODELSCOPE_EXTRA_REPOS`); a candidate whose listing lacks a file or
  lists another size or SHA-256 is passed over before a byte is fetched; the
  first that fits is downloaded to the `.ms-part` names, each file hashed,
  and none moved to its final name until all matched. Files a listing has
  beyond the table are never downloaded. Hashing runs in the download worker
  process, so it never blocks the Qt thread and Cancel (killing the worker)
  stops it.
  - **Any failure of a copy moves on to the next copy, keeping what
    arrived** (2026-12-08, lead's decision after the second review of round
    41). A transfer that fails on the way (any HTTP error status, a network
    error, `http.client.HTTPException`, fewer bytes than announced) records
    an "interrupted" `CopyAttempt`, a wrong file a "failed" one, and the next
    copy is tried in the same run. Why keep the partials: every copy of a
    hash-checked file must be the same bytes, so a file verified from one
    copy, or a prefix one copy delivered before it was cut off, is valid for
    the next, and the SHA-256 of the finished file against the table decides.
    Why move on after a mere interruption: the first version stopped there so
    the next run would resume the same copy, and a modelscope.cn whose
    weights answer 403 or 429, or redirect to a CDN host
    (`cdn-lfs-cn-1.modelscope.cn`) a proxy blocks, then stranded the user for
    good with a good copy on modelscope.ai never asked (the reviewer's
    probe_e, three runs in a row). Only a wrong file loses its partial, where
    it is detected. When none succeeds, `NoVerifiedCopy` names every copy and
    why ("lists other files than the commit", "was interrupted: ...",
    "failed: ModelScope checksum mismatch for ...", "could not be reached",
    "does not exist"), the error says "Nothing was installed", and it adds
    "What arrived of '<file>', ... is kept, so downloading again resumes it
    where it stopped" only when a `.ms-part` of the model really remains,
    naming those files, the ones cut off on the way first, three at most
    (`NoVerifiedCopy.kept_partials`).
  - **Interrupted is fewer bytes than the answer announced**
    (`_fetch_and_finish`). Python 3.12's `HTTPResponse.read(amt)` returns
    b"" without raising when a connection closes mid-body after a
    Content-Length (a FIN, or over TLS an RST, since `ssl` suppresses ragged
    EOFs), so "the read ended" says nothing. The bytes received are compared
    with the Content-Length, or the span of a 206's Content-Range. What each
    answer does to the file's `.ms-part`, exactly:
    - Kept for a resume (the copy is "interrupted", the next copy or the
      next run resumes it): fewer bytes than announced (a 200 or a 206 cut
      off), any HTTP error status but 404 and, on a resume, 416, a network
      error, `http.client.HTTPException` (except the one case under
      "Deleted, still interrupted" below). Also kept: a 404 for the file
      (the copy "failed"; the prefix is still the commit's bytes).
    - Deleted, still "interrupted": a 200 without a Content-Length that a
      network error (or a broken HTTP answer) cuts off, for a file without
      a checksum (`sha256` None: an unpinned model whose listing gives
      none). Nothing can vouch for those bytes: no length tells a cut from
      the whole, and no hash would catch a wrong prefix once a resume
      appended to it, so the glued file would be installed unchecked
      (2026-12-08, external review of round 41). With a checksum the
      partial is kept, because the final SHA-256 decides.
    - Replaced by a fetch from byte 0 on the same copy, in the same attempt:
      a resume answered with a 416, or with a 206 whose Content-Range cannot
      be read, does not start at the byte asked for, has the total `*` or
      another total than the file's size, or ends anywhere but the file's
      last byte (`_ResumeRefused`; nothing of
      that answer is written, log `modelscope_partial_resume_refused`).
      Until the third review of round 41 this kept the partial and failed
      the copy, so a host that always answers resumes that way left the
      download stuck for good: every run asked both copies and kept the
      partial (reviewer's `probe3 badseed`). A 206 that starts at the right
      byte and ends short of the last one was a wrong file until the final
      review (2026-12-08): its partial was deleted and the copy failed, so a
      good partial on a host that answers every resume that way cost the copy
      instead of one fetch. The fetch from byte 0 asks no range, so it cannot
      be answered that way again, and `MAX_FETCHES_PER_COPY` (2) bounds the
      file at two fetches per copy either way.
    - Deleted (a wrong file, "failed"): a 200 announcing another length than
      the file's, also when it answers a resume request (a proxy's page); all
      announced bytes received but the final size is wrong; more
      bytes than the file has; an answer with no length that ends short (it
      cannot be told from a cut one, and this is the side on which nothing
      is glued); a finished file whose SHA-256 differs (if it was resumed,
      it is fetched once more from byte 0 in the same attempt, log
      `modelscope_partial_rejected`).
    - No request at all: a file of size 0 is created empty at its
      `.ms-part` name and verified like any other (2026-12-08, external
      review of round 41). It used to count as "already complete" and the
      verification then found no partial: a `FileNotFoundError`, no
      `ModelScopeError`, so the search for a copy ended instead of moving
      on. For the same reason a listing whose `Size` is missing, null or not
      a JSON integer is unusable (it used to read as 0; real listings send
      integers, checked on modelscope.cn 2026-12-08), and an `OSError` from
      the disk after the transfer (size check, hash, publication) is a
      `ModelScopeError` naming the file.
    The same rules apply to the unchecked models on modelscope.cn, which
    keep the resume they had before this branch; they use one repository
    name, so no partial crosses names.
  - **The work is bounded** (`MAX_FETCHES_PER_COPY` = 2, the bound of
    `_download_file`'s loop): per copy, one request that resumes and one
    from byte 0, over a finite list of copies walked once (two hosts times
    at most two names), so at most 8 requests for one file in one attempt.
    Measured with four lying copies and a stale partial: 5 (one resume, four
    whole fetches).
  - **Publication changes all files or none** (`_publish_all`). An older
    file at a final name is first set aside as `.ms-old`, all of them before
    any new file moves; on Windows a file a loaded model holds open cannot be
    renamed, and finding that out first keeps the folder from mixing two
    downloads. Then the verified files move in and the set-aside ones are
    deleted. If a rename fails, what moved is put back (the undo below), and
    `PublishBlocked` ends the attempt (the next copy would end the same way)
    and says which file and to close what uses the model; the verified files
    stay staged, so the next run publishes without fetching. It says the
    installed files were not changed only when the undo put every file back;
    otherwise it says the model is incomplete until the next download, which
    repairs the folder first. Measured on Windows: a file
    held open by `open()` blocks the publication and leaves the folder
    unchanged (test and the reviewer's `lockprobe`); a file mapped the way
    a runtime maps weights, with its handle closed, did not block it, and
    the publication succeeded (reviewer, round 41). A model really loaded
    by ONNX Runtime was not tried.
  - **A publication killed midway is repaired at the start of the next
    download** (`restore_interrupted_publication`). If any set-aside file's
    name is empty, the new files had not all moved in: every new file beside
    a set-aside copy returns to its `.ms-part` name, then every set-aside
    file goes back (in that order, next bullet), so the folder is the old
    install again. If every name holds its
    new file, the crash came while the old copies were deleted, and they are
    deleted now. The first version only deleted the set-aside copy of a
    replaced file; once the repair ran before any request, a run in which no
    host answered left every name filled, one with the new file and the
    rest with the old ones (the reviewer's `pubprobe`, crash at the 10th
    rename, run in round 4).
    The repair knows only the set-aside files, so `_publish_all` moves a new
    file whose name the folder lacked in after every replacement. Moved in
    first, it stayed beside the restored old files: an old install without
    its `NOTICE`, killed at each of 15 renames and followed by a run in
    which no host answered, ended with old files and the new `NOTICE` for
    renames 9 to 15, and with either the old folder or only new files once
    the order was changed (2026-12-08).
    `download_webgpu_model_snapshot` runs it for every pinned model before
    any request, whether Hugging Face or ModelScope then serves the run, so
    a run in which no host answers still restores the old files and a
    Hugging Face download leaves no `.ms-old`. It runs only there, under the
    download slot; never from the inventory scan or any path outside the
    slot, because another process may be publishing at that moment.
    **No source is asked while the repair left an undo unfinished**
    (`restore_before_download` raises `UndoUnfinished` when a set-aside
    copy's final name is still empty; 2026-12-08, final reviewer's re-read).
    Why: Hugging Face writes into the same folder and knows nothing of
    set-aside copies. A repair that put `config.json` back but failed at the
    weights let the run go on to Hugging Face, which wrote the new
    `config.json` and was cut; the next repair put the old weights back
    beside it, no `.ms-old` was left, and with the Hub unreachable the
    folder of two installs counted as complete (the ModelScope path was
    already guarded by `_clear_earlier_set_asides`). A set-aside copy beside
    its file (a finished publication whose deletion failed) blocks nothing.
    The text shares its sentences with the publication's block
    (`_set_aside_in_use`). `download_webgpu_model_snapshot` is the only
    caller: every pinned model is an ONNX model, and faster-whisper models
    have no pinned table and no repair. Tests:
    `test_an_unfinished_undo_stops_the_download_before_any_source_is_asked`,
    `test_once_the_old_file_can_return_the_next_download_repairs_and_installs`,
    `test_a_stale_set_aside_copy_beside_its_file_does_not_stop_the_download`.
  - **Undoing a publication survives a failure of its own**
    (`_undo_publication`, the one undo for the roll-back in `_publish_all`
    and for the repair; 2026-12-08, external review of round 41). Two
    phases, in this order: every new file at a final name returns to its
    `.ms-part` name, and only when none is left does any set-aside file
    return. A new file that cannot be moved (a failed rename, a file held
    open) stops the undo before any old file returns; a set-aside file that
    cannot return is skipped and the others still return. Why: while a
    set-aside file exists, its final name holds the new file or nothing, and
    the repair recognises a new file only by the set-aside copy beside it.
    The first repair put the files back one after the other, so a crash or
    a failed rename between two files left old files restored beside a new
    one that still had its set-aside copy; the next repair saw every
    set-aside name filled, took the publication for finished and deleted
    the old copy, leaving old and new files side by side for good. The
    roll-back went on putting set-aside files back after a new file refused
    to leave, which a file held open turned into the same state. Now an undo
    cut short leaves a set-aside file whose name is empty, so the next repair
    continues it (idempotent), and no set-aside copy is deleted while an old
    file stands at a final name. The roll-back moves the files that moved
    in last out first, so a new file at a name the folder lacked that
    cannot leave stops the undo with every replaced file still new: the next
    repair settles that as a finished publication instead of restoring old
    files beside it. Tested by killing, failing once and holding open every
    rename of the publication, the roll-back and the repair
    (`test_a_repair_cut_short_is_finished_by_the_next_without_mixing`,
    `test_a_roll_back_cut_short_is_finished_by_the_next_repair`) and probed
    with real processes against the fake mirror (learning log).
  - **No publication sets anything aside while a set-aside copy of an
    earlier one exists** (`_clear_earlier_set_asides`, 2026-12-08, final
    review of round 41). Before the first rename, every `.ms-old` file at any
    of the model's names (staged or kept) is deleted; when one cannot be
    deleted, or its final name is empty (an undo that did not finish), the
    publication raises `PublishBlocked` with nothing changed. Two passes:
    every copy is looked at first, and when any has an empty final name
    nothing is deleted, so the repair still finds the whole unfinished
    publication and puts the old folder back (a pinned-table change between
    a killed publication and the next download staged a file whose
    set-aside copy was deleted before the block; the repair then left the
    killed publication's new file beside a restored old one, the reviewer's
    `pinchange_probe.py`). Every deletion of a set-aside copy (here, at the
    end of a publication and in the repair) goes through `_delete_set_aside`:
    a deletion Windows refuses because the file carries the read-only
    attribute (old files `scripts/import_model.py` copied with
    `shutil.copy2`, which keeps it; a rename sets them aside, `unlink` fails
    with WinError 5) clears the attribute and tries once more. Without that,
    the copy stayed after the first publication and blocked every later
    download of that model (`readonly_probe.py`: 3 of 3 attempts blocked on
    8f4d7db); a copy held open still blocks. Tests:
    `test_read_only_old_files_leave_no_set_aside_copy_and_block_nothing`,
    `test_a_block_at_an_empty_name_deletes_no_set_aside_copy`. Why: the repair
    knows a publication's files only by the set-aside copies, so a stale one
    (its publication's deletion and the next repair's both failed) was taken
    for part of a later publication cut short: the repair moved that file's
    current copy to `.ms-part` and put the stale one back (reviewer's
    `orphan_probe.py`: two failed deletions and a crash).
    `test_a_set_aside_copy_of_an_earlier_publication_is_never_put_back`,
    `test_a_set_aside_copy_that_cannot_be_deleted_blocks_the_publication`.
  - **Texts name only the hosts really asked, by host name only**.
    `CopyAttempt.host` is `host_label(endpoint)`, never the endpoint as
    given, so an override's credentials, query or fragment never reach a
    text or log line; `find_repo` records its attempts too, so an unchecked
    model with a refused override says so instead of "has no copy", and the
    TurboCTC text names the override it asked instead of modelscope.cn and
    modelscope.ai (`format_model_download_error(mirror_note=)`). An override
    that cannot be split (`https://[x`) or whose port is not a number is
    refused like any other address that is not a URL (`_validated_endpoint`).
    So is one holding a space, a control character (tab, CR, LF), a
    character outside ASCII, `?` or `#`, even an empty query or fragment
    (2026-12-08, external review of round 41): `urlsplit` accepts all of
    them (it even drops a tab, CR or LF), and then `http.client` raised
    `InvalidURL` quoting the path into the error text and the log (or
    `UnicodeEncodeError` for a path outside ASCII), and `https://host?` built
    the request paths after the `?`. A host name outside ASCII could be
    carried (urllib encodes it as IDNA, and 79271b7 accepted it), but one
    rule for the whole string is simpler: such a host is written in its
    ASCII (punycode) form, `xn--bcher-kva.example` for `bücher.example`, and
    the refusal says so. Measured with the reviewer's `probe_l` variants over
    a real TLS connection: on 79271b7 the path leaked for Fluid Speech Pro
    with a space, a tab and CR/LF, and `?`/`#` contacted the host; after the
    change no variant is looked up or leaks.
  - **A refused override shows nothing of its value** (2026-12-08, final
    review of round 41). Not even its `host_label`: what `urlsplit` reads as
    the host of a refused value can be a user name
    (`https://alice:SEC/RET@mirror.corp` gives `alice`), hold a space or a
    line separator. The text names the variable and the rule, and the log
    line `modelscope_endpoint_refused` names only the variable
    (`_refused_override`).
  - **No double full stop, and every sentence about a partial names its
    file.** An error's own text that ends in a full stop loses it where a
    sentence goes on (`without_full_stop`: `CopyAttempt.describe`, the
    Hugging Face error in the ModelScope texts). "The partial was deleted"
    always sits in the sentence naming the file, and the resume sentence
    names the files kept, so a copy whose wrong file was deleted and another
    whose cut transfer was kept do not read as a contradiction.
  - Not in the table, and so not downloaded from either source: README.md
    (the owner's copies replace it with their own and keep the upstream one
    as README.upstream.md), `.gitattributes` (ModelScope rewrites it on
    every repository checked), and Parakeet's `nemo128.onnx` (onnx-asr loads
    its mel graph from its own package data; the repository's copy is never
    read). LICENSE and NOTICE stay where a repository has them.
  - Regenerate after moving a pin: `uv run python scripts/pinned_model_files.py`
    prints the entries; `--check` exits 1 when the table differs from the Hub,
    `--mirrors` compares every host's copy with the table.
- **Manual imports are transactional**: `scripts/import_model.py` hashes
  files, stages a complete snapshot under a temporary name, repairs legacy
  partials, renames atomically, then updates `refs/main`; a failed copy leaves
  no final snapshot and no reference to it.
- **Local ONNX ASR (Node)**: Cohere Transcribe and Granite Speech 5.0 2B via
  `transcriber/local_webgpu_asr.py`, batch-only, Node.js required; supported
  daily-use models, never "experimental". Granite is q4 through the
  Transformers.js `GraniteSpeechForConditionalGeneration` pipeline; the 2B is
  IBM's own `ibm-granite/granite-speech-5.0-2b-ONNX` (Apache-2.0): encoder
  `audio_encoder_q4`, `embed_tokens` and decoder `q4f16` (the runner's
  `graniteDtype`), 1,730 MB.
  - **Granite prompt** (`granitePrompt` in `webgpu_asr_runner.mjs`): IBM's
    punctuation instruction "transcribe the speech with proper punctuation
    and capitalization", with "The speech is in <Language>. Transcribe it
    exactly; do not translate." in front when a language is chosen. The
    4.x-era instruction ("transcribe the speech into a written format") made
    5.0-2b switch language and paraphrase (German WER 15.0 against 3.5).
    Measured 2026-11-25 on 25 FLEURS clips per language: legacy prompt de
    15.04 / en 6.20; language-ID prefix only (raw lower case) 4.88 / 5.45;
    punctuation prompt 3.46 / 4.89; both 3.46 / 5.26.
  - Granite 4.0 1B and 4.1 2B were retired 2026-11-25 (owner decision: 5.0
    exists). On the same set, as shipped, 4.0-1b scored de 10.37 / en 11.47
    and 4.1-2b 10.57 / 13.53.
  - Granite 4.1 Plus and NAR were retired 2026-08-26 with the raw
    `onnxruntime-node` graph runtime (RTF 0.447 / 4.149 on CPU vs 0.099 for
    base on WebGPU; broken output). Cause in
    `docs/granite-speech-4.1-onnx-variants.md` (5-D `Einsum` and `MatMul`
    nodes). Before re-adding a raw-graph model read it and check every
    required file against the real repo listing (a test covers the
    allow-patterns); never relabel a Plus build as `granite_speech`.
  - Quote RTF as the mean of a case's runs.
  - `keep_onnx_model_loaded` defaults on (else every dictation pays the Node +
    ONNX load); off means no preload and close after each batch.
  - `DEFAULT_MODEL_SIZE` was `parakeet-tdt-0.6b-v3` (2026-08-27): RTF 0.043 vs
    `small` 0.154 on a 24.3 s German clip (Ryzen 5 7600X CPU), 25 languages,
    pure Python. Since 2026-11-26 it is the multilingual TurboCTC ("Default
    model of 2026-11-26" below). Batch-only, matching `DEFAULT_MODE` `batch`.
    First-run only (`SettingsStore.load` defaults absent keys).
    `DEFAULT_FASTER_WHISPER_MODEL_SIZE` stays the in-runtime default
    (`LocalFasterWhisperTranscriber`, benchmark CLI); `large-v3-turbo` since
    `small` was retired (2026-12-07).
  - The roster of 2026-11-25 is the next top-level entry below.
- **Roster of 2026-11-25** (owner rule: only the newest generation; measured
  on 25 + 25 FLEURS clips, `docs/benchmarks/local-model-roster-2026-11-25.md`,
  figures in the learning log). A saved choice of a removed model
  moves once to its successor through
  `config.RETIRED_LOCAL_MODEL_SUCCESSORS` (applied in
  `AppSettings.from_dict`, which `SettingsStore.load` writes back), and the
  one "Speech model updated" tray notice says so once
  (`settings_store.retired_model_moves` -> `AppSettings.pending_model_moves`,
  shared with the remote retirements; a local and a remote line arrive in one
  notice). The moves stay in the settings file until the tray has shown the
  balloon (`SettingsStore.clear_model_notice`, called by `main` right after
  `showMessage`), because the balloon appears 2 to 27 s after the load that
  rewrote the file and a start closed in between would otherwise never tell.
  The local line names both models as the pickers do and says what the app
  does next (`settings_dialog_helpers.model_move_notice`, decided when the
  balloon is built): successor not on this PC and downloads allowed, "Downloading
  it now (size); dictation works when it is done"; "Never download models", where to
  download it; successor already on disk, nothing more. A notice never names
  a docs path: an installer user cannot open it.
  - "Downloading it now" is true even with Keep ONNX model loaded off:
    `controller._start_retirement_download` fetches the successor (download
    only, no load) through the one slot. It is queued on the single preload
    worker and belongs to the choice, not to a preload generation: while the
    current settings select the same local engine, model and model directory
    with "Never download models" off, only the quit ends it
    (`_retirement_download_wanted`). A Settings save that changes none of
    those, whatever it does to "Keep ONNX model loaded", leaves the running
    download untouched instead of restarting it from zero:
    `_stop_running_preload` skips the old generation's load instead of
    cancelling it, `_terminate_preload_download_process` spares this download
    (`force=True` is for the user's cancel and for a download ending itself),
    and the preload the save starts queues behind it, finds the model on disk
    and loads it. A save that changes one of the four ends it. A dictation without a preload with "Never download models" on gets the same
    readable "not on this PC" text as the preload path: the transcribers raise
    `ModelNotCachedError`, the controller maps it
    (`_transcription_error_text`) and logs the raw wording.
  - Removed: Granite 4.0 1B and 4.1 2B (owner decision) -> Granite 5.0 2B;
    Parakeet Ultra -> Fluid Speech Pro; Whisper `tiny` and `base` -> `small`,
    `medium` -> `large-v3-turbo`; the English-only TurboCTC export ->
    the multilingual one (2026-11-26, below in the TurboCTC entry).
  - Added: Granite 5.0 2B (de 3.46 against 10.57 for 4.1 2B as shipped) and
    Fluid Speech Pro (de 3.25 / en 3.57 against Parakeet v3's 6.50 / 4.89,
    about three times slower at RTF 0.2).
  - Kept then: Whisper `small` (the one Whisper that kept the rolling-window
    streaming usable on a CPU-only laptop, RTF about 0.19 against 0.55 to 0.6
    for the large ones), `large-v3`, `large-v3-turbo`, `distil-large-v3.5`
    (retired 2026-12-08, below).
  - **Whisper `small` retired (2026-12-07, owner decision)** -> `large-v3-turbo`;
    `tiny` and `base` now point at `large-v3-turbo` directly (no chains: every
    successor is an offered model, which the parametrized move test checks).
    Its one reason to stay was the faster-whisper streaming, removed the same
    day (`docs/agents/streaming.md`); in batch it measured 6.10 / 5.64 % WER
    (de / en) against 2.64 / 3.38 % for `large-v3-turbo` on the roster test.
    The successor is the same family with the same languages; a smaller one
    (Granite TurboCTC, 7 languages; Parakeet, 25) would drop languages. The
    cost: a 1.62 GB download instead of 486 MB and RTF 0.48 / 0.73 instead of
    0.18 / 0.38 on the same CPU. `scripts/release_check_frozen_bundle.py` checks the CTranslate2
    runtime with `large-v3-turbo` now.
  - **`distil-large-v3.5` retired (2026-12-08, owner decision)** ->
    `large-v3-turbo`. It is English only, a 1.52 GB download, and neither
    more accurate nor faster than a model that also covers German; casing
    and punctuation do not differ. Measured 2026-12-08 on this PC: 25 English
    FLEURS clips (234 s, 542 reference words), app defaults (int8, beam 5,
    VAD off), normaliser NFKC + lower case + punctuation removed; with ~540
    words a difference under 1 point is noise. WER and RTF:
    `distil-large-v3.5` 5.72 %, 0.62-0.65; `large-v3-turbo` 5.17 %,
    0.65-0.70 (same session); Fluid Speech Pro 4.98 %, 0.14; Parakeet v3
    6.09 %, 0.032; Granite TurboCTC multilingual 6.46 %, 0.014. The RTFs were
    taken while other work ran on the machine, so they compare models of
    that session only. With it the last English-only local model left, and
    with it the English-only mechanism (`LOCAL_ENGLISH_ONLY_MODELS`: the
    language picker's Auto/English restriction, its note, the Models-tab and
    benchmark "English only" marks and the benchmark runner's refusal of
    another language); a future English-only model brings it back with a
    test. Its saved choice moves whatever its language was: German stays
    German on the successor.
  - Files of a removed model are never touched by the app. The Models tab
    lists each removed model whose folder still exists as a grey row "No
    longer offered, still on disk", after the offered models, with Delete as
    its only action: the scan (`local_model_scan_worker.scan_cached_models`)
    appends `find_retired_models_on_disk` to the runnable models, the dialog
    splits the two (`_apply_local_model_scan_result`) so a retired model is
    never "downloaded" for the label's count, a picker or a benchmark list,
    and the row reads as downloaded to the action logic, so Download and
    Download All Missing never queue it. The folders are named exactly by
    `config.RETIRED_LOCAL_MODEL_REPOS` (`_model_cache_dirs`), so a delete
    takes that model's folder and not a neighbour (`granite-speech-5.0-2b-ONNX`,
    `faster-whisper-medium.en`). Add a model to that map when it is retired.
- **Nemotron 3.5 true streaming**: `nemotron-3.5-asr-streaming-0.6b-int4`
  (793 MB ORT GenAI export, `transcriber/local_nemotron.py`) reuses the
  encoder cache and emits RNNT tokens per fixed 560 ms chunk. The CPU ORT
  GenAI package ships; DirectML is tried first when present (its GenAI package
  needed an unpublished `onnxruntime-directml>=1.26.0` as of 2026-06-08). RTF
  0.21, 1.78 s cold load (CPU, 2026-08-25); never quote figures from the
  synthetic `samples/benchmark_sample.wav`. Stays preloaded. The language UI
  shows only transcription-ready and broad-coverage official prompt IDs.
- **Model speech detection** (`model_speech_detection_enabled`) feeds
  faster-whisper's `vad_filter` and Nemotron's `use_runtime_vad` through the
  factory. The setting is part of the cached runtime's identity for those
  two runtimes only. The benchmark supplies its own "VAD filter" value.
- **`onnxruntime-node` is not a direct dependency; do not add it back.** A
  second declaration puts two native ORTs in one Node process. The pipeline
  uses Transformers.js's pinned copy, replaced by an `overrides` entry;
  `npm ls onnxruntime-node` must show one entry under
  `@huggingface/transformers`, marked `overridden`. A blocked `postinstall`
  (npm 12 script policy) is harmless: binaries are bundled
  (`bin/napi-v6/win32/x64`), `listSupportedBackends()` reports cpu/dml/webgpu.
- **Transformers.js 4.3.2 (2026-12-07; 4.3.1 from 2026-10-10, 4.3.0 from
  2026-09-18); the one `overrides` entry pins `onnxruntime-node` 1.29.0
  because it is faster** (2026-09-27; re-checked 2026-12-07: no build newer
  than 1.33.0-dev.20261112 exists on npm, `AGENTS.md`, "Open upstream
  bugs"). Its own `sharp: ^0.35.4` (locked at 0.35.6 since 2026-12-07; 0.35.5
  was the fix for GHSA-wq5f-xc86-pv6w, 2026-10-10) and patched `adm-zip` 0.6.1
  retired the old overrides;
  `npm audit --omit=dev --package-lock-only` is clean. `npm install
  --package-lock-only` keeps a lock entry that still fits a range; `npm audit
  fix --package-lock-only` moves it.
  - Evidence: installs differing only in the override, through
    `LocalOnnxWebGpuTranscriber` (`runner_path`), Arc A750: 1.29.0 faster on
    WebGPU for every model and clip (Granite 4.1 2B 1.69 vs 3.01 s), same
    transcripts. 1.27.0 needs a vulnerable `adm-zip ^0.5.16`. Re-measure and
    drop the override when Transformers.js pins a newer ORT or 1.31 ships.
  - Owner preference: newest release with fewest known vulnerabilities; pin
    lower only with a measured reason recorded here.
  - The override used to nest the package under
    `node_modules/@huggingface/transformers/node_modules/`, which Node
    resolves first, and `benchmark_environment._node_package_version` still
    reads there first. The 2026-12-07 lock (4.3.2) has it at the top level,
    `node_modules/onnxruntime-node`: npm placed it there when it re-resolved
    the tree (why was not investigated). Node resolves it from there just
    the same (the measurement below ran on that tree) and `npm ls
    onnxruntime-node` still shows exactly one entry under
    `@huggingface/transformers`, marked `overridden`.
  - A running source-tree app holds its Node child's native DLLs; a manual
    `npm ci --omit=dev` belongs with the app closed. The app keeps its own
    checkout in step without one (next entry).
- **A source checkout keeps `node_modules` in step with `package-lock.json`
  by itself; the installed app never runs npm** (2026-10-17, owner
  complaint: after `git pull` brought the 2026-10-10 lock, the work PC's
  checkout needed an npm command he should not have to know).
  `transcriber/_node_packages.py`, called from
  `local_webgpu_asr._ensure_js_runtime_available` before each runner start
  (once per session for the probe cache key).
  - Source run only: `_find_source_package_root` answers None when
    `sys.frozen` is set (a `dist/` build inside a checkout must not replace
    the checkout's tree), and needs `package.json` named `stt-app` next to
    `package-lock.json` and `.git` (a wheel in a foreign project's tree never
    runs npm there). The bundle gets its tree from `stt_app.spec`.
  - Drift is the lock against npm's own record,
    `node_modules/.package-lock.json`, by version and integrity, not
    `resolved` (a registry mirror records its own URL), skipping `dev` and
    absent `optional` entries (sharp's other-platform binaries are in the
    lock, never installed: counting them would run npm at every start).
    Two JSON reads, 0.02 s; no npm, no network while in step.
  - The update never touches the tree in use until it is complete: `npm ci
    --omit=dev --no-audit --no-fund --no-update-notifier` in
    `.node_modules_update` (beside `node_modules`, same volume, git-ignored)
    through `run_bounded` (600 s, tree kill, no console window), then the
    staged tree must pass `lock_drift`, must hold every package the tree in
    use has that the lock still lists (`_dropped_packages`), and must pass
    the import probe from the staging folder; then two renames swap it in
    and the old tree is deleted. The second check exists because npm exits
    0 when it could not fetch an optional package: without
    `@img/sharp-win32-x64` the staged tree passed `lock_drift` (it cannot
    tell this platform's binary from another's) and the probe, which
    resolved the binary from the old tree one folder up, and the swap
    deleted the only tree sharp loaded from (review of d8a394c; reproduced
    on HomeBase with an `.npmrc` saying `optional=false`). `dev` packages a
    developer's full install has are not counted: `--omit=dev` leaves them
    out on purpose. And the refusal applies only while the tree in use
    loads (`_loads(probe, root)`): a tree installed for another platform
    (from WSL, or copied from x64 to ARM64) holds binaries npm here rightly
    skips, does not load, and protects nothing -- refusing for it failed
    every update, the repair included (review of 9a09c99). A rename
    retries 60 x 0.5 s: Windows refuses to rename a
    folder while any file in it is open (WinError 5, measured in review
    with one file open three levels down), virus scanners open freshly
    extracted files, and giving up throws the verified staged tree away. A
    failed second rename moves the old tree back, and `_discard_staging`
    never deletes a stranded `node_modules.previous` while `node_modules`
    is missing. In place, a failed `npm ci` (registry unreachable, 71 s)
    left a half-deleted tree.
  - Never under a live runner, in any process of the user: every runner
    child holds a `RunnerPresence` (an OS lock file under
    `locks/node-runners`, `file_lock.is_lock_held` reads it) from before its
    `Popen` until `_terminate_process` sees it exit; an update with a held
    presence is deferred to the next start. Registration and the update
    both run under `package_root_lock` (cross-process) inside
    `_JS_RUNTIME_LOCK` (in-process), so neither can slip between the
    other's check and act. Measured: Windows renames `node_modules` while a
    node child has five DLLs mapped from it (onnxruntime binding and DLL,
    sharp, two libvips) -- a mapped DLL is no open file handle -- so the
    rename protects nothing; the benchmark worker is a second process that
    starts runners.
  - A runner without a presence -- started by an older build that still
    runs after `git pull` while the benchmark worker already runs the new
    code, or left by a crashed app -- is caught by its loaded DLLs:
    Windows refuses a write-open of exactly the files a live child maps
    (measured: those five, none after it exited), so
    `loaded_native_modules` (a 0.45 s walk, only when an update is due)
    defers the update before npm and again right before the renames.
  - A failure keeps the old tree, logs `node_modules_update_failed` with
    npm's output, and, once the old tree has loaded, sends one tray notice
    per session (`node_packages_notice_text`, via
    `set_node_packages_notice_handler` ->
    `DictationController.node_packages_not_updated`). The text fits
    `config.TRAY_MESSAGE_MAX_CHARS` whole -- the reason is shortened, never
    the sentence that the models still work -- and a notice raised before
    `main` registers the handler (the startup preload runs from
    `controller.initialize()`, and "npm was not found" fails in
    milliseconds) waits and is delivered at registration; success logs
    `node_modules_updated` with the version changes. A tree that does not
    load although the record says in step is reinstalled once the same
    staged way (this replaced the in-place `npm install` repair, which
    could also rewrite the checkout's lock). An update that was tried is not
    repeated in the session.
  - **A failed update waits 24 h before npm runs again for the same lock**
    (lead's decision on the owner's behalf, 2026-10-17: his work PC is slow,
    Cohere is his main model there, and whether its network reaches the
    registry is unknown; each retry cost a start up to npm's failure time,
    71 s measured, 600 s bound). `_record_back_off` writes the checkout
    root, the lock's SHA-256, the time and the reason to
    `app_paths.node_packages_back_off_path()` when npm or what it installed
    failed (`_UpdateFailed.back_off`: an npm error or timeout, a staged tree
    that does not match the lock, lacks a package or does not load) -- what a
    network that cannot reach the registry causes and the next start would
    only repeat. A cause on this PC records nothing and the next start tries
    again: no npm, npm that cannot be started, a folder held open by an
    editor or a virus scanner (review of 75fc685: recording those made a
    user who had fixed the cause wait a day). `_back_off` holds npm back
    while root and hash match and the failure is less than a day old. A
    changed lock (the next `git pull`) tries at once; a success deletes the
    record, unless it is another checkout's. To try again at once (a proxy
    fixed in `.npmrc` does not change the lock), delete the file and
    restart. The record only saves a retry, so it is disposable: anything
    unreadable or untrustworthy -- damaged JSON, JSON the parser cannot
    descend into (`RecursionError`), wrong types, a number no float holds, a
    failure time in the future after the clock was set back -- counts as
    none and is written over by the next failure (the persistence rule
    against writing over an unreadable store protects user data, which this
    is not). The back-off applies only while the tree in use loads:
    `_check_js_runtime` probes the runner after a backed-off sync, looks a
    second time if that fails (a slow, loaded PC can time a working tree's
    probe out once), and only then runs `sync(force=True)`, which ignores
    the back-off -- such a tree leaves the models unusable, so waiting a
    day would only add a day without them. Each session on old packages
    gets its one notice, also a backed-off one (no npm ran, the reason is
    the stored one), ending "the app tries again after <local time>"
    (`node_packages_notice_text(reason, retry_after)`; "at its next start"
    for a cause on this PC or when the record could not be saved).
  - **The startup preload shows the update.** `_preload_model_worker` gives
    the transcriber a progress callback (`_note_preload_progress` keeps the
    latest line with its generation under `_preload_result_lock`, and a
    retired worker's line neither shows nor replaces the current one's; the
    worker's `finally` clears the callback after the cancel check, each in
    its own `try`, since the runtime is shared and cached). In the load
    phase `_preload_progress_detail` shows
    `config.NODE_PACKAGES_UPDATING_TEXT` -- the same line a dictation start
    shows -- plus "You can start recording now; transcription waits for
    this model." while that is the runtime's latest line, and goes back to
    "Loading ... into memory" with the next line (packages updated, or
    "Starting ONNX runtime" after a failure). No Cancel sentence: npm
    cannot be aborted. Only the 600 ms poll paints it, so its rules -- no
    paint over a live session, Done or Error, or a line being read -- hold.
  - **4.3.1 -> 4.3.2 (2026-12-07), measured through
    `LocalOnnxWebGpuTranscriber` with `runner_path` pointing at two
    scratch package roots (`npm ci --omit=dev` of the old and the new
    lock), WebGPU on the Arc A750, interleaved new, old, old, new, 8
    FLEURS clips per language (103.1 s German, 70.0 s English), one
    uncounted warm-up clip per pass.** Transcripts byte-identical in all
    four passes (16 of 16 clips each, both models). Real-time factor
    (processing seconds per audio second) old against new: Cohere
    Transcribe German 0.0437 against 0.0445 and English 0.0459 against
    0.0467 (+1.8 and +1.7 %, the four German passes span 0.0427 to 0.0450),
    Granite Speech 5.0 2B German 0.0812 against 0.0809 and English 0.0768
    against 0.0766 (-0.4 and -0.2 %). The other bumps of the lock are
    `@huggingface/jinja` 0.5.10 -> 0.5.13, sharp and libvips patch releases
    and `global-agent` 4.1.3 -> 4.1.8; `npm audit --package-lock-only`: 0
    vulnerabilities.
  - Measured on HomeBase, 4.3.0 -> 4.3.1 lock in a throwaway copy: 11-13 s
    in all with a warm npm cache (npm 9.2-9.3 s, staged probe 0.24-0.41 s,
    renames 0.01 s, deleting the old 466 MB tree 1.5-1.9 s); first install
    with an empty cache (151 MB downloaded) 17.8 s; failure with an
    unreachable registry 72.7 s, old tree kept and importing; a live node
    child without a presence deferred it in 0.83 s with no npm run.
- **Python dependencies are exact pins, updated 2026-12-07 and measured
  through their code** (locked: onnxruntime 1.32.0, onnxruntime-genai 0.20.0,
  huggingface-hub 2.6.0, hf-xet 1.8.0, ctranslate2 4.9.2, numpy 2.5.5,
  tokenizers 0.23.3, av 18.1.1; direct pins are in `pyproject.toml`).
  `uv lock --upgrade` moves only transitive packages; `uv tree --outdated
  --depth 1` shows stale direct pins; `requirements-win.txt` /
  `requirements-dev-win.txt` mirror them (a test compares). Evidence: suite,
  `scripts/release_check_providers.py`, one real model per runtime. A new lock
  is tested without touching the `.venv` a running source checkout uses:
  `UV_PROJECT_ENVIRONMENT=<folder outside the repository> uv sync --frozen`,
  then that environment's `pytest.exe` from the repository root (2026-11-27:
  5791 passed, 3 skipped on the three new runtimes; 2026-12-08: 6117 passed,
  5 skipped on this round's lock, 605 s, the pre-existing `websockets`
  deprecation warning of the AssemblyAI SDK aside);
  Windows cannot replace a runtime's DLLs while the app has them loaded.
  `uv audit` and `pip-audit` report no known vulnerability on the lock
  (2026-12-07; earlier 2026-11-26, after certifi 2026.11.20, filelock 4.3.1
  and the build-only setuptools 84.2.1 replaced versions with advisories;
  audit the export of the lock, not `requirements-win.txt`, which holds only
  the 14 direct pins: `uv export --frozen --no-hashes --no-emit-project
  --all-groups -o <file>`, then `uvx pip-audit -r <file> --disable-pip
  --no-deps`). `ASSEMBLYAI_MIN_SDK_VERSION` in `config.py` is a second place
  that names the `assemblyai` pin (`tests/test_assemblyai_stale_sdk.py` fails
  until it follows).
  - **`av` is a direct pin on the last 18.x, below the newest (19.0.2),
    because faster-whisper 1.2.1 breaks on 19.** It requires only `av>=11` but
    calls `av.open(..., metadata_errors="ignore")`, which av 19 rejects with
    `TypeError`; every file-path transcription through faster-whisper then
    fails. Re-measured 2026-12-07: faster-whisper 1.2.1 is still the newest
    release on PyPI (no pre-release either) and `faster_whisper.audio.
    decode_audio` on av 19.0.2 still raises `TypeError: open() got an
    unexpected keyword argument 'metadata_errors'` (earlier: 19.0.1 on
    2026-10-03; fine on 18.1.1).
    **2026-11-26: 18.1.0 was withdrawn from PyPI ("Memory corruption (double
    free) when decoding audio with custom channel layouts"), so the pin is
    18.1.1, the fixed 18.x; `uv lock` printed the warning, `pip-audit` did
    not**; `test_installed_av_decodes_a_file_the_way_faster_whisper_opens_it`
    fails on 19. Lift the pin when a faster-whisper release newer than 1.2.1
    supports av 19, and re-run that test.
  - **`huggingface-hub` moved to 2.x on 2026-12-07** (1.33.0 to 2.6.0, with
    hf-xet 1.6.0 to 1.8.0): `tokenizers` 0.23.3 no longer requires `<2.0`
    (0.23.2 did, which was the hold). 2.x brings `httpx2`, `httpcore2` and
    `httpx2-jsfetch` as new transitive packages; the app's own `httpx` pin is
    a different package and stays. The code that depends on the hub's
    internals was checked against real downloads into a throwaway `HF_HOME`,
    1.33.0 and 2.6.0 side by side: the progress seam
    (`hub_progress_tqdm_class`) and the partial-file behaviour are unchanged
    (figures in the two entries of "Download progress" above), and the
    suite, which stubs the hub, passes. Not covered: a download through
    the ModelScope mirror on 2.x beyond the stubbed suite, and a download with
    a proxy or a blocked `huggingface.co`.
  - **Native-runtime group of 2026-12-07** (numpy 2.5.3 to 2.5.5, ctranslate2
    4.9.1 to 4.9.2, tokenizers 0.23.2 to 0.23.3, huggingface-hub and hf-xet as
    above; onnxruntime 1.32.0, onnxruntime-genai 0.20.0, onnx-asr 0.12.0 and
    faster-whisper 1.2.1 are already the newest). Measured through the app's
    transcribers on the CPU, old and new environment interleaved (new, old,
    old, new), 25 German and 25 English FLEURS clips (379.0 s and 234.0 s,
    573 and 542 reference words; large-v3-turbo the first 12 per language),
    one uncounted warm-up clip per pass: **every transcript byte-identical
    across all passes, so the word error rates are unchanged.** Real-time
    factor (processing seconds per audio second), mean of the old pair
    against the mean of the new pair, German / English: Granite TurboCTC
    0.0137 / 0.0143 against 0.0138 / 0.0148, Parakeet v3 0.0321 / 0.0315
    against 0.0329 / 0.0319, Fluid Speech Pro 0.1211 / 0.1409 against
    0.1204 / 0.1404, Nemotron batch 0.2208 / 0.2237 against 0.2193 / 0.2269,
    large-v3-turbo 0.3364 / 0.4976 against 0.3341 / 0.4953; changes between
    -0.7 and +3.1 %, none outside the spread of the passes of one side
    (the four Granite English passes alone span 0.0138 to 0.0157). Whisper
    `small` (retired the same day, `Removed:` above; the measurement stays as
    one) was measured twice because the first sequence read +2.5 / +10.5 %
    (the two new English passes 0.1491 and 0.1415 against the old 0.1312 and
    0.1319, on a PC other agents were using); the reverse-order sequence
    (old, new, new, old) read -3.5 / -3.8 %, and all eight passes together
    give 0.1071 against 0.1066 German (-0.5 %) and 0.1326 against 0.1369
    English (+3.2 %), which is noise (the 16 passes span 0.1014 to 0.1491).
    Not measured: Nemotron streaming (onnxruntime-genai unchanged, numpy
    only), the GPU path of genai, the packaged build. The earlier run of
    2026-11-26 is below.
  - **Packages off the transcription path, 2026-12-07** (comtypes 1.4.17 to
    1.5.0, truststore 0.10.4 to 0.10.5, httpx 0.28.1 to 0.29.0, assemblyai
    1.10.11 to 1.10.15, PySide6 6.12.0 to 6.12.1, pytest 9.2.0, pytest-mock
    3.17.0, ruff 0.17.6, hatchling 1.33.0). The suite fakes most of what they
    do, so a script made real calls through the new environment: a real
    `IMMNotificationClient` registered and unregistered on the Windows
    MMDevice enumerator through `AudioDeviceChangeListener` (comtypes), the
    system trust store injected through `inject_system_trust_store` and one
    HTTPS request answered 200 through both `urllib` and `httpx` (httpx 0.29.0
    negotiated HTTP/1.1), an `assemblyai.Transcriber` and a `groq.Groq` client
    built (no request, no key), and a loopback WebSocket handshake and frame
    through `websocket-client`. PySide6 6.12.1 moved no pixel: both
    pixel-exact layout tests of `AGENTS.md` pass in the full suite. `ruff
    0.17.6` reports nothing on `src tests scripts` and formats them
    unchanged. Not run: a remote provider call (no keys used, by rule).
  - **The three native runtimes moved together on 2026-11-26** (onnxruntime
    1.30.0 to 1.32.0, onnxruntime-genai 0.17.1 to 0.20.0, ctranslate2 4.8.2
    to 4.9.1; released v0.15.0 still ships the old three). Measured through
    the app's transcribers on the CPU, old and new environment interleaved
    (new, old, old, new), 5 German clips of Multilingual LibriSpeech and 5
    English clips of LibriSpeech (the cross-check set of docs/models.md),
    146.0 audio seconds: every transcript byte-identical, so the word error rates are
    unchanged. Real-time factor old against new (processing seconds per
    audio second): Parakeet v3 0.0513 against 0.0377 (26 % faster, both new
    runs below both old ones), Granite TurboCTC 0.0140 against 0.0147 and
    Fluid Speech Pro 0.1480 against 0.1532 (5 and 3.5 % slower on a PC in
    use, inside the run spread), Whisper small 0.1433 against 0.1440 and
    large-v3-turbo 0.4087 against 0.4096 (quiet PC, +0.5 and +0.2 %),
    Nemotron batch 0.2516 against 0.2606 (+3.6 %, the old pair alone spread
    9.3 %). Nemotron streaming at real-time pace on 11 clips: final text,
    simulated document and every partial identical in 11 of 11. Nemotron
    ran on the CPU in both: the PyPI wheel has no DirectML build ("the
    installed GenAI has not been built with DML support"), old and new
    alike. Not measured: the GPU path of genai (another distribution).
    The packaged build of this commit passed the frozen bundle check on
    every runtime (2026-11-27); Parakeet's real-time factor on its one clip
    was 0.037 there against 0.052 in the v0.15.0 build.
- **onnx-asr engine (Parakeet TDT 0.6B v3, Fluid Speech Pro; Canary 1B v2 until 2026-11-26)** in
  `transcriber/local_onnx_asr.py`: pure Python, no Node.js, no extra ORT
  (`onnx-asr[cpu,hub]`). Download, detection, sizing and deletion reuse
  `_OnnxModelLayout` in `local_webgpu_asr` (int8 allow-patterns only).
  - History of the 2026-08 benchmark recording: Parakeet was "the fastest
    local model that transcribed the recording" (RTF 0.043, 1.9x faster than
    the best GPU case `cohere-transcribe-03-2026`, 0.083), never "fastest"
    flat (`tiny` 0.033) or "most accurate". On the FLEURS clips of 2026-11-25
    Parakeet v3 measured 0.085, a different recording on a shared PC; the
    TurboCTC (0.023) is the fastest local model of that test.
  - Never add `onnxruntime-directml`: it overwrites the `onnxruntime/`
    package (620 of 625 files, `pip check` silent) and breaks
    `onnxruntime-genai` ("The requested API version [26] is not available"),
    losing Nemotron. `onnxruntime-webgpu==1.27.0` coexists but was slower
    than CPU. A GPU path needs an isolated subprocess environment.
  - Parakeet and Fluid Speech Pro ignore `language=`, so they offer only
    `auto` and send none (`_normalize_language_mode` maps any stored language
    to `auto`). Canary, retired 2026-11-26, was the one model here that could
    not take `auto` (onnx-asr hardcodes `<|en|>` and translates); that rule
    went with it.
  - Both batch-only, excluded from the ONNX Device picker (CPU-only).
  - PyInstaller needs `collect_all('onnx_asr')` (mel/resampler graphs are
    package data via `importlib.resources`).
- **Fluid Speech Pro is a pinned official export** (2026-11-25):
  `FluidVoice-Labs/fluid-speech-pro-onnx` (CC-BY-4.0, FluidVoice Labs'
  post-train of Parakeet TDT 0.6B v3), run by onnx-asr 0.12.0 as
  `nemo-conformer-tdt` straight from the snapshot root, Auto only. It replaced
  the community Ultra export (`Olicorne/parakeet-tdt-0.6b-v3-ultra-onnx`),
  which needed a copy of `vocab.txt` and `config.json` into `int8/`
  (`prepare_onnx_inference_dir`, removed).
  - Pinned (`config.PINNED_MODEL_FILES`, commit `fa588e9`), because the
    repository is days old and `main` can change under one name; a pinned
    model takes a ModelScope copy only when every file's SHA-256 matches the
    table (above); `scripts/download_model.py` gives the commit. **Parakeet
    v3 is pinned too since 2026-12-08** (`istupakov/parakeet-tdt-0.6b-v3-onnx`,
    commit `8f23f0c`, the Hub's head since 2026-02-17), so that its mirror copy
    can be checked against named bytes. **Granite 5.0 2B is pinned for the same reason**
    (`ibm-granite/granite-speech-5.0-2b-ONNX`, commit `a9cf1d1`, the
    repository's head and second commit on 2026-11-25, verified against the
    Hub API): both repositories are young, and the size table and the
    measurements describe exactly these commits, so a later push must not
    change what a user downloads. An unpinned model (the others) follows its
    repository's default branch. Moving a pin means re-measuring size and
    accuracy first. The pin governs what is DOWNLOADED: a snapshot of another
    commit that is already on disk and has the required files is used as it
    is (`local_webgpu_asr._valid_snapshot_path`), so a user who downloaded
    before the pin keeps working without a new download.
  - Allow-patterns name the six files exactly (config, vocab, int8 encoder and
    decoder_joint with their `.data`) plus LICENSE and NOTICE (README since
    2026-12-08 no longer, see the hash-table rule): the
    repository also holds fp32 copies (2.67 GB), clean-mode graphs and
    sherpa-onnx's decoder and joiner, 3.6 GB in all against 801 MB here.
  - Measured against Parakeet v3 on the same 25 + 25 FLEURS clips: WER de 3.25
    vs 6.50, en 3.57 vs 4.89. Slower: RTF about 0.2 against 0.05 to 0.09 (PC
    shared with tests, so noisy). v3 stays the default for speed and size; the
    label offers Fluid for accuracy. Ultra was never measured directly (no
    official export); fluid-speech-pro has the same lineage, and the project's
    own earlier measurement had Ultra behind v3 on WER.
- **Granite Speech 5.0 470M TurboCTC: one INT8 graph on the CPU in pure
  Python** (`transcriber/local_granite_ctc.py`, 2026-09-19), fifth runtime
  (`LOCAL_MODEL_RUNTIME` `granite-ctc`), owning its `InferenceSession`:
  `input_features` float32 `[1, frames, 320]` -> `logits`
  `[1, frames // 4, 16384]`, numpy log-mel, greedy CTC (blank 0),
  `tokenizers` decode; no new dependency. Since 2026-11-25 the multilingual
  revision (IBM `91dcb06`, 2026-10-21; en, fr, de, es, pt, it, ja; punctuated,
  capitalised, language detected by the model): weights
  `qwertz92/granite-speech-5.0-470m-turboctc-multilingual-onnx`
  (our own INT8 export, public since 2026-11-26, Apache-2.0, pinned to commit
  `208430c2b4f47a7211e6984fbee9f790fac92e60`: `onnx/model_int8.onnx`
  551,294,349 bytes, sha256 `373123d8...1110f`; IBM publishes no ONNX of it).
  The model stays in `MODELS_WITHOUT_MODELSCOPE_MIRROR` until its copy
  `qwertz92/granite-speech-5.0-470m-turboctc-multilingual-onnx` is on
  modelscope.ai and `scripts/pinned_model_files.py --mirrors` shows every
  file equal (on 2026-12-08 it was on neither site): with Hugging Face
  unreachable the user reads `format_model_download_error`'s "no ModelScope
  mirror yet ... point 'Model Folder' at it" text (`config.MODEL_FOLDER_LABEL`). The path is already wired: the
  table holds its seven files, so as a pinned model it asks modelscope.cn and
  modelscope.ai for a matching copy even now; the set decides only that error text, so removing the model from
  it (and from the docs' table) is the whole change after the upload. `onnx/model_int8.onnx` only (`onnx/*.onnx` would add fp32
  and fp16 if a repository held them).
  - **The English-only export is retired (2026-11-26, owner decision)**:
    `qwertz92/granite-speech-5.0-470m-turboctc-onnx` (rev `e6e3b4d`, nine files,
    552,442,697 bytes) is no longer offered. On 25 English FLEURS clips the
    multilingual INT8 graph had 4.14 % WER against 5.83 % for the English-only
    export, so the English one has no advantage. The model id changed with the
    repository: `granite-speech-5.0-470m-turboctc` (English) moves once to
    `granite-5.0-470m-turboctc-multi` through
    `RETIRED_LOCAL_MODEL_SUCCESSORS`, and the English folder is the "No longer
    offered, still on disk" row (`RETIRED_LOCAL_MODEL_REPOS`). A new id, not a
    new repository under the old id, because the move, its one notice, the
    download at start (`_start_retirement_download`) and the Models row all key
    on a retired id; with the id kept, a user who selected the model and has
    only the English files would have got no notice and a download only inside
    the first dictation. `tests/test_pending_model_notice.py`
    (`test_a_user_of_the_english_only_turboctc_is_never_left_with_a_silent_failure`)
    runs the sequence online and offline.
  - No GPU path: DirectML saves 0.10-0.18 s per 29.4 s clip over INT8 CPU
    for a 1-2 GB download and a raw-graph Node runtime. Not built.
  - The extractor is a numpy port of `GraniteSpeech5FeatureExtractor` (which
    needs torch): 80 HTK mels, hop 160, `n_fft` 512, deltas, two frames
    stacked to 320. `tests/data/granite_ctc_reference.npz` holds real
    processor output; the test bounds 1e-4 (measured 5.1e-6).
  - `preprocessor_config.json` is required and compared with the hard-coded
    parameters at load, so a different re-export fails instead of emitting
    garbage.
  - Passes of at most `_MAX_PASS_SECONDS` (180 s), cut at the quietest 20 ms
    frame of each window's last 15 s (one pass of 563 s peaked at 2.39 GB).
  - Punctuated and capitalised output is the model; do not post-process.
  - No language input: Auto only (`MODEL_LANGUAGE_MODES`), so a saved
    language of an earlier build is not offered and falls back to Auto.
    `<|nospeech|>` (id 1) is a special token the decode skips: silence is an
    empty string. Blank is id 0 (`<unk>`).
  - Measured 2026-11-25 (25 + 25 FLEURS clips): INT8 de 4.27 / en 4.14, fp32
    de 3.46 / en 4.70, RTF 0.023 against 0.068; the English-only INT8 export
    en 5.83.
  - The Settings language note for it says it detects the language itself
    (`_language_constraint_note`); the picker offers Auto only.
  - Cancel reuses `_RunAbortHandle` / `_CancelWatchdog` from `local_onnx_asr`
    with its own `RunOptions`, checked before load, between passes and
    mid-run (0.46 s). The load itself (tokenizer, `InferenceSession`, ~1.4 s)
    is not interruptible; same for onnx-asr.
  - Shared, not copied: `resolve_or_download_onnx_model` (module level,
    imports inside so monkeypatch targets resolve), `_read_wav_float32`
    (refuses header rate 0) and `read_local_audio`.
  - `_read_wav_float32` decodes block-wise (`_WAV_BLOCK_FRAMES`) straight into
    one preallocated mono float32 buffer sized by what the file can hold, not
    by the header's frame count. Peak is the result plus one block: 1.01x the
    file for a 480 MB stereo 48 kHz WAV, where decoding the whole data chunk
    and converting it twice peaked at 5.0x (measured 2026-10-03 with
    tracemalloc). The output is byte-identical to the whole-file decode. A
    block is also capped at `_WAV_BLOCK_MAX_BYTES` (the bytes six channels
    take), so a header declaring thousands of channels reads fewer frames per
    block instead of a block that many times larger.
  - **One resampler for every import** (2026-12-07). `read_local_audio(...,
    normalize_rate=True)`, which Granite CTC and Nemotron call, sends a PCM WAV
    whose header rate is not the target (16 kHz) through
    `_audio_decode.decode_normalized_audio`, PyAV's `AudioResampler` with its
    anti-aliasing filter, the path MP3, M4A, FLAC, Ogg and WebM already took.
    The fast reader refuses such a file from its header (`required_rate`), so
    nothing is read twice, and a WAV already at 16 kHz (every recording the app
    makes) keeps it. The decoder resamples in the file's own channel layout and
    takes the **mean** of the channels (`_normalized_blocks`, 2026-12-08): asking
    PyAV for layout `mono` mixes at 0.707 * (L + R), which turned two identical
    channels at 0.9 into 1.27, clipped (6,600 of 16,000 samples at +-1.0 in a
    44.1 kHz test), where the former reader's mean kept 0.9. WAV, FLAC, MP3, M4A,
    Ogg, WebM, the Meta provider and the Node runner's converted WAV all go
    through that one place, so they mix alike; a file with one silent channel
    comes out at half amplitude (that is the mean). `_wav_for_meta` converts through the same decoder. The
    former `_pcm_audio.resample_linear` (linear interpolation, no filter, 8 kHz
    floor, block-wise) had these three callers and no other: nothing resamples
    microphone chunks, which arrive at 16 kHz, so it was deleted. The 8 kHz
    floor lives in `_audio_decode` (`_MIN_SOURCE_SAMPLE_RATE_HZ`, also
    onnx-asr's `WrongSampleRateError` limit): a 1 Hz header turned 3 KB into
    25.6 M samples with the linear resampler. onnx-asr (Parakeet, Fluid Speech
    Pro) keeps getting the file's own rate, because it resamples inside its own
    runtime with a graph of its own. `transcribe_batch` wraps the decode so an
    oversized recording is not a raw `MemoryError`. Evidence: see the learning
    log of 2026-12-07.
  - Not device-aware (absent from `DEVICE_AWARE_LOCAL_MODELS`): the ONNX
    Device row is disabled, `benchmark_device_targets` yields one `auto` case,
    `onnx_auto_preferred_devices` never reaches it, identity reads onnx-asr's
    four fields.
  - Models tab row suffix is one rule (`LOCAL_ONNX_MODEL_RUNTIME_LABELS` +
    `supports_streaming`); every row has its full text as tooltip (rows elide
    past the 788 px viewport).
  - Sentences name models as the screen does (`local_model_short_label`).
  - Measured on the English-only revision: RTF 0.0135 vs `tiny` 0.0245.
  `scripts/release_check_frozen_bundle.py --model-dir` prefers this model;
  the real 552 MB transfer and non-English audio are unverified.
- **Default model of 2026-11-26 (owner's wish, lead's decision): the
  multilingual TurboCTC, for NEW installs only.** `config.DEFAULT_MODEL_SIZE`
  was Parakeet v3. 25 + 25 FLEURS clips (2026-11-25, about 500 words per
  language, so differences under 1 point are noise): de 4.27 / en 4.14 against
  Parakeet's 6.50 / 4.89, RTF 0.023 against 0.085, 552 MB against 670 MB.
  The cost, said where the model is picked (the Transcription tab's model
  note and the two picker labels): seven languages against Parakeet's 25.
  - Every place that encodes the default reads `DEFAULT_MODEL_SIZE`:
    `AppSettings.model_size`, `DEFAULT_SETTINGS`, the damage fallback in
    `AppSettings.from_dict`, `scripts/download_model.py --model`,
    `scripts/smoke_test.py`, the settings dialog's fallback. A saved choice is
    never changed: the default applies only to an absent key (a fresh install
    or a file without `model_size`: every save writes it, so that means a
    hand-edited file); the damage fallback is unchanged.
  - First start with the default not on the PC: the start's preload
    (`_start_local_model_preload`, Keep ONNX loaded on, as it is by default)
    downloads exactly that model through the one slot
    (`_download_model_for_preload`) and then loads it, with the overlay's
    "Loading selected model..." line; "Never download models" downloads nothing and a
    dictation is refused with the "not on this PC" text, naming the model and
    its size. No other model is substituted
    (`test_a_fresh_install_downloads_the_default_model_and_never_substitutes`).
    A recording made during the download follows the usual path (kept for
    Retry).
- **Canary 1B v2 retired (2026-11-26, owner decision), successor Fluid
  Speech Pro.** Reasons: Fluid Speech Pro is better in both languages (de
  3.25 / en 3.57 against Canary's 3.66 / 5.45), the TurboCTC is about six times
  faster at 4.27 / 4.14, and Parakeet v3 covers the same 25 languages faster.
  Canary had no capability the roster lacks: its translation was an accident
  of onnx-asr hardcoding `<|en|>` (the app only guarded against it), and
  explicit language choice remains with Cohere. Through the existing pattern
  (`RETIRED_LOCAL_MODEL_SUCCESSORS` / `RETIRED_LOCAL_MODEL_REPOS`, one move
  with the shared notice, files stay as a "No longer offered" row for
  `canary-1b-v2-onnx`). Gone with it: its layout, `CANARY_LANGUAGE_MODES`, the
  no-Auto guards in the onnx-asr transcriber, the benchmark, the Retranscribe
  dialog's warning and the Settings notes; every onnx-asr model now offers
  Auto only and is never sent a language. A history entry made with Canary
  re-runs through the retired-model substitution of the Retranscribe dialog.
  The Models tab's minimum list height went from six to five rows (four since 2026-12-07, three since 2026-12-08)
  (`settings-dialog.md`).
- **Local ONNX device (`local_onnx_device`, default `auto`, schema 23)**: the
  "ONNX Device" row (Models tab, "Local runtime" group) feeds
  `LOCAL_WEBGPU_DEVICE_POLICIES` into `LocalOnnxWebGpuTranscriber` with the
  benchmark's wording (before, `factory.py` passed none). Re-add
  `LOCAL_ONNX_AUTO_CPU_MODELS` only for a model that loads on GPU and fails
  at inference. The device is in the transcriber cache key and the preload
  key (unlike `language_mode`); unknown values fall back via
  `normalize_local_onnx_device`. Nemotron gets the policy through
  `config.nemotron_provider_order` (factory and benchmark; GPU policies mean
  DirectML). The row is never hidden, only disabled (a test pins the next
  checkbox's y-position).
- **`auto` starts with the benchmark's fastest device**
  (`onnx_auto_preferred_devices`, 2026-09-18, no schema bump): a finished run
  measuring a Cohere, Granite or Nemotron model on two or more devices stores
  the device to try first. `settings_store.preferred_onnx_device(settings)` is
  the single reader.
  - It lives in `AppSettings` so `reload_settings`' `_transcriber_identity`
    comparison sees it; never mutate it in place (`dataclasses.replace`).
  - `normalize_onnx_auto_preferred_devices` keeps keys in
    `DEVICE_AWARE_LOCAL_MODELS` with values in `ONNX_MEASURABLE_DEVICES`; an
    older build drops the key (costs only the measurement).
  - The save path carries it from `_populated_settings` (like
    `schema_version`), not from `_construct_settings_from_widgets`: a
    widgetless default counts as an edit in `_dialog_edits_over_stored` and
    erased it. Any widgetless field needs this.
  - The benchmark writes the store, then both dialog snapshots, then emits
    `settings_changed`, or controller setters write the old map back. Only
    `completed` / `completed_with_errors` runs decide; an unchanged map writes
    nothing.
  - `measured_fastest_devices`: error-free cases, finite positive mean RTF,
    resolved device in `onnx_auto_device_order`; at least two devices; a
    challenger must beat the incumbent (the device `auto` starts with today)
    by `MEASURED_DEVICE_MIN_GAIN` (10%; runs differ by a median 4%).
  - `effective_preferred_device` answers "" for a pinned policy, an
    unreachable or already-leading device, so
    `_TranscriberIdentity.onnx_preferred_device` (and a reload) moves only on
    a real change; `auto_first_onnx_device` before/after picks "keeps WebGPU
    first" vs "now starts with".
  - The Node runner keeps policy `auto` plus an optional `--prefer`, sent only
    when non-empty; `webgpu_asr_runner.mjs` must accept no `--prefer`.
    `resolveDevice(requested, preferred, platform)` rotates a known device
    first for `auto` only; `transcribeWithFallback` unchanged; Nemotron uses
    `nemotron_provider_order(policy, preferred)`. The benchmark never applies
    the preference.
  - A measured CPU is not a fallback: `runtime_status_text` names the
    benchmark, `_set_runtime_status` clears `runtime_warning`,
    `_should_restart_after_cpu_fallback` stays False.
  - A one-device comparison says so (`uncomparable_device_models`); never
    store "cpu" from it (one GPU failure would pin CPU).
  - Notes say "your benchmark" (the map merges runs) and never restate the
    device order, which the ONNX Device row owns.
  Not measured: Nemotron on DirectML, a machine where the CPU wins.
- **`MODEL_ESTIMATED_SIZE_MB` is measured decimal megabytes**: verify entries
  against the repo with allow-patterns applied (the retired `distil-large-v3.5` was 756 vs
  a real 1513 MB). `model_download_progress` multiplies by `1_000_000`;
  renderers divide by 1000, and tests must not share a wrong unit (past
  offenders: `scripts/benchmark_local.py` `_bytes_to_human`, `update_ui.py`).
- **Download parallelism is a non-lever**: `snapshot_download` `max_workers`
  splits by file and each ONNX model is one dominant file (2 vs 8 workers
  identical). No change without a measurement; no parallel model downloads.
- **`stt_app/transcriber/__init__.py` resolves names lazily (PEP 562)** so
  workers importing one submodule skip the providers (0.232 s -> 0.114 s).
  `__getattr__` caches in `globals()`, `__all__` comes from the map, and a
  test pins the surface and the `TYPE_CHECKING` / `_LAZY_ATTRIBUTES`
  agreement. Keep the `if TYPE_CHECKING` block: it is PyInstaller's only
  static link to `factory`, the providers and `local_granite_ctc`
  (modulegraph reads `IMPORT_NAME` opcodes, not strings). Submodules are not
  attributes until resolved (`stt_app.transcriber.base` raises
  `AttributeError` fresh; mocks use `import_module`); never `getattr` one.
- **Picker labels never hand-write sizes**: `LOCAL_MODEL_LABELS` derives them
  from `MODEL_ESTIMATED_SIZE_MB`; a test rejects labels more than 5% off.
- **The delete confirmation names every folder it removes** (a row can mean
  the Model Folder or the shared default cache).
- **An extensible WAV is decoded by its SubFormat, not its format tag** (F08):
  `decodeWavFile` in `webgpu_asr_runner.mjs` read 0xFFFE
  (`WAVE_FORMAT_EXTENSIBLE`) as PCM, so float files decoded as int32.
  `readExtensibleFormatCode` requires a 40-byte `fmt` chunk and `cbSize` >=
  22, reads the SubFormat GUID's first four bytes (1 PCM, 3 float; tail
  `0000-0010-8000-00AA00389B71`), and rejects anything else as "Invalid WAV
  file". `cbSize` is not checked against the chunk size (Windows accepts
  that). Fixtures are synthetic.
- **Record a temp file's path before writing it**:
  `NamedTemporaryFile(delete=False)` creates the file, so faster-whisper,
  Cohere/Granite ONNX, AssemblyAI and Groq leaked it when the write failed
  with `temp_path` still `None`.
- **A CPU fallback triggers at most one restart**: `resolveDevice("auto")`
  returns `["webgpu", "dml", "cpu"]`, so GPU-less machines always report
  `fallbackErrors` and reloaded per dictation. `_MAX_CPU_FALLBACK_RESTARTS`
  bounds it; the counter resets when an accelerated device comes up.
- **The ONNX child's stdout queue is bounded and drops the oldest line**
  (`_push_bounded`): only `_read_json_message` drains it, so a chatty or
  discarded child parked the reader in `Queue.put`, leaking `Popen` and pipes
  per restart. A lost response surfaces as the request timeout.
- **The inventory answers from the directory the loader resolves**: for
  faster-whisper `download_destination_dir(name, model_dir)` only
  (`WhisperModel` uses `snapshot_download(repo_id, cache_dir=download_root)`),
  the same gate as `_coordinated_download_if_missing`; searching other roots
  claimed "cached" for models re-fetched on dictation. `_snapshot_is_complete`
  requires every file `WhisperModel` reads: `config.json`, `model.bin`,
  `tokenizer.json`, a `vocabulary.*` file, and `preprocessor_config.json` for
  `PREPROCESSOR_CONFIG_MODELS` (large-v3, large-v3-turbo),
  else the constructor fetches past the slot or keeps 80 mel bins where 128
  are needed. `scripts/import_model.py` validates the same set. ONNX stays in
  `find_cached_webgpu_models`, which accepts other roots and the legacy layout
  because `resolve_cached_webgpu_model_root` loads from them.
- **The default Hugging Face cache is the library's answer, in one place**
  (F13): `local_webgpu_asr.default_hf_cache_dir()` returns
  `huggingface_hub.constants.HF_HUB_CACHE` (imported inside the function).
  Inventory, `download_destination_dir`, the ModelScope fallback, the lock
  identity in `model_download_coordinator` and `scripts/import_model.py` use
  it. Hand-rolled copies got the precedence wrong (`HF_HUB_CACHE`, then
  `HUGGINGFACE_HUB_CACHE`, then `HF_HOME` or `XDG_CACHE_HOME` plus `hub`), so
  downloads and lookups disagreed. `local_faster_whisper` imports it at module
  scope, so `stt_app.transcriber.local_faster_whisper.default_hf_cache_dir`
  is a separate patch target from the webgpu module's. The value is fixed at
  hub's first import; `tests/conftest.py` sets the variables in
  `pytest_configure` first.
  `tests/test_hf_cache_dir.py` compares app and library per environment in a
  fresh child interpreter.
