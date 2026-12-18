# Benchmark: design decisions

Binding rules, condensed from the entries moved out of `AGENTS.md` on
2026-09-30. Read before changing `local_benchmark.py`, `benchmark_*.py`,
`scripts/benchmark_local.py` and the Benchmark tab/windows. Entry order is
kept, so "the entry above/below" refers to this file; "Known limitations" is
`docs/agents/known-limitations.md`. History and full measurements:
`docs/learning-log.md` and git history.

Verbatim pre-condensation text: `git show e608f86:docs/agents/benchmark.md` (original AGENTS.md: `df2642a`).

- **Benchmark choices and reports describe the execution** (2026-12-02).
  CLI model downloads require `y` or `yes` and take the shared download
  slot. The benchmark worker measures installed models only. A model
  removed after inventory is reported as missing without downloading it.
  Whisper requires a complete snapshot and passes its absolute path to
  faster-whisper. The GUI launches the worker with `HF_HUB_OFFLINE=1` so a
  tokenizer removed during construction cannot trigger a Hub request.
  The standalone CLI enables the Hub's offline flag for each measured case
  and restores it on exit from that case. The cache inventory can import the
  Hub before measurement begins, so setting the environment then is too late.
  Confirmed downloads and requested model metadata lookups precede the guard.
  Nemotron follows the CLI device choice. Granite uses real automatic
  language detection. Cases measured across devices are labeled mixed and
  cannot choose the automatic device for later dictation. Exports keep
  unavailable values empty (JSON `null`) and confirm an existing path
  when the selected format changes the filename.
  A case that fails before recording a run keeps the request and leaves
  the effective device and compute type empty. An exception without a
  message carries its type. Old case records with a blank error string
  and zero runs read as failed, with a generic reason.

- **Transcripts are compared side by side in a Compare window**
  (2026-12-07, window 2026-12-08). The Transcripts table has a dedicated
  first column for comparison. Its delegate draws the outline and tick
  over the Qt cell, which keeps both visible on a light or selected row.
  A row without visible text shows an inactive box with a dash, and both its
  hover text and Preview give the reason (a missing transcript or the
  failure from the case). The header has a focusable three-state check box
  named "Select all transcripts": click or Space selects from none/some
  and clears from all. Shift-click on a box applies the clicked box's
  new state to the range from the last clicked box. Shift and Ctrl row
  selection use Qt's extended selection, and Space gives all selected
  eligible rows the opposite of the focused row's state. One batch
  updates Compare once, keeping the existing order and adding new ticks
  in table order (2026-12-09).
  "Compare (N)..." (N = ticked rows) sits in the action row of the owner of
  the results: the tab's one action row after Clear Loaded, and a results
  window's row on the left (`add_compare_controls`; the details view owns
  button, hint and window, the owner only places them). It is always there,
  as wide as its widest label (`reserve_button_width_for_texts`, a two-digit
  count, more digits when the run has more rows), disabled below two ticks
  with the reason as tooltip and in the eliding hint beside it, which takes
  the row's spare width in place of its stretch and is empty while the
  button is enabled. The hint names transcripts and the Transcripts tab,
  because in the Settings tab it sits under the History table. So ticking
  moves nothing (a test compares the button's
  and the list's rectangles at 0 to 3 ticks in both places). It opens one
  non-modal `TranscriptCompareWindow` per details view, a child of the view
  (destroyed with it); pressing it again raises that window. Default size
  the smaller of 1520x860 and 85 % of the screen's available area; minimum
  two columns of 30 average characters plus the controls in one row. While
  shown (a minimised window counts) it follows the ticks (below two it
  stays and says what to do); a closed one starts no new comparisons and is
  brought up to date when it opens again. It
  closes when the view shows another run (a live run's own finish is the
  same run), and when the owning window closes or is hidden by the program
  (an event filter on `window()`; a minimise is a spontaneous hide and keeps
  it). Inside, `TranscriptComparePane` shows one column per tick in tick
  order (title, RTF / time / words and a comparison status), with
  Baseline (first tick until changed),
  "Highlight differences" and "Ignore case and punctuation" (both on; the
  three share a row when it is wide enough, else two). The columns area
  takes the remaining height. It fits as many 30-average-character columns
  as the viewport allows and distributes the ticked runs evenly over the
  resulting rows, in tick order. At show time it lays out the rows
  synchronously at the allocated viewport width, since a hidden viewport
  still reports a placeholder width. Resizing reflows the same text views.
  Rows share a height, including enough room for the tallest heading and
  six lines of text. The figures and status share one line where they fit
  and stack at narrower widths. Width alone chooses the arrangement, so a
  status update leaves the transcript in place. A shortened label keeps
  its full text in the tooltip and can be copied. A short window scrolls
  the rows vertically. Within each view, scroll position is a share of
  length, restored across reflow and applied again when Qt updates the
  scroll ranges as it lays out wrapped lines. Slider actions and keys in
  an editor can replace that share during a range update. On Windows at
  9 pt, a 1100 × 720 px window gives eight columns two rows of
  four, each column 264 px wide and 299 px tall including headings. At
  the 601 × 312 px minimum it gives rows of 3, 3 and 2, with a 362 px
  vertical scroll range and zero horizontal range (2026-12-09). The
  comparison was first a pane under the list; measured at the default
  sizes after the second tick, it showed each text 4.5, 3.6 and 3.5 lines
  in the Settings tab (9, 11.25, 13.5 pt; the details area is about 300 px)
  and 8.5, 7.4 and 3.8 lines in the 900x700 results window, even after its
  splitter gave the pane everything but the list's header and three rows.
  A tick survives a rebuild while its row's key and text are unchanged (a
  live run's cases, its finish). The logic is
  `transcript_diff.py` (no Qt): words are NFC-normalised, and unless exact
  case-folded with punctuation removed except between digits ("3,5" stays,
  "Sprach-Erkennung" equals "Spracherkennung", a lone "-" is no word);
  `SequenceMatcher(autojunk=False)` as the agreement entry below. A
  difference costs max(baseline words, other words) of its opcode, and the
  marks add up to it: changed or added words get the strong amber with a
  solid underline, baseline words without a counterpart a `[−N]` marker
  (inserted into the document; `TranscriptTextView` removes it from a copy),
  and the baseline marks what any column changed or dropped in the lighter
  amber with a dotted underline. The legend explains why those baseline
  words are marked. Reset the editor's current character format before
  writing plain text: Qt otherwise applies the format of the previous
  first word to the whole transcript. Preserve the user's selection when
  a result paints by translating its UTF-16 offsets through old and new
  missing-word markers. One colour for "differs", text in
  `dialog_style.DIALOG_TEXT_COLOR` (contrast 11.8 and 13.4 to 1). There was
  no earlier word-difference figure to reuse: "Differs from run 1" is exact
  string equality and stays. Runs carry no reference text, so the reference
  is not offered as a baseline. A pair is keyed by the baseline text,
  compared text and exact mode. A cached result renders immediately, and
  the window retains 64 pairs by recency of use plus the displayed results.
  A cache miss runs on one daemon thread at a time per window and reports
  through `GuiThreadReporter`. Only a pair for the current view can paint
  it. A running pair may finish after a switch or close. Its result can be
  cached, and new work starts only for the current open view. A pending
  column keeps plain text and shows `Comparing...` after 100 ms. Shorter
  waits show only the key figures until the count is ready. If a thread
  cannot start or a comparison raises, the affected column keeps plain
  text and shows `Comparison failed`. On Windows (2026-12-09), a
  constructed 5,000-word text against "und dann" repeated 2,500 times
  produced 9,413 differing words in both versions. The longest gap between
  callbacks of a 10 ms Qt timer fell from 7,589 ms to 359 ms. The result
  still took about 7 s to arrive because the alignment strategy stays the
  same.
- **The Results view is one widget, `BenchmarkResultsPanel`**, in the tab and
  in pop-outs: results table, `_BenchmarkDetailsView`, splitter, row height,
  stylesheet, headers. The tab's `benchmark_results_table`,
  `benchmark_summary_text`, `benchmark_transcripts_table`,
  `benchmark_transcript_text`, `benchmark_results_splitter` are aliases to it
  (no widget twice). The results box is the panel's parent (tests walking up
  from the splitter hit the panel first); the panel is Expanding (Preferred
  pins it to its minimum). `compact_table_row_height` and
  `configure_button_row` live in `settings_dialog_helpers`;
  `SettingsDialog._configure_button_row` is the same function.
- **Separate load time from transcription time in the results** (2026-12-18).
  Explain Load, Avg and RTF on their column headers and keep the sorting
  hint. RTF divides transcription seconds by audio seconds. Lower is faster.
  Best RTF uses the lowest measured case average. Initial model load and
  optional warmup are outside those measurements. A device retry inside
  a measured transcription call counts toward its elapsed time.
- **Results sorting is three-state and hand-written**: ascending, descending,
  run order (the `#` column). Not `QTableWidget.setSortingEnabled` (cannot
  restore run order), not a proxy (tests read `item(row, col)`). Stored cases
  stay in run order, so emptying the table goes through the panel, never
  `setRowCount(0)`. `sorted` is stable (ties keep run order). Unmeasured rows
  stay last both ways: descending negates the value, no `reverse=True`. Run
  order uses indicator section -1 with the indicator left on:
  `setSortIndicatorShown(False)` drops the arrow's space from every header's
  content width, which the content-sized columns are measured from.
- **The results table's columns are the user's: content-sized, resizable,
  movable, none stretching** (2026-12-07, owner: in a maximised window the
  model names sat at the far left and their figures at the far right). Every
  column is `Interactive`; `_fit_result_columns` gives each column the user
  has not dragged the wider of its header (sort arrow included) and its
  widest cell, so spare width lies after the last column and a narrow window
  scrolls sideways instead of eliding. A new run (`show_entry`, `clear`) is
  fitted afresh; a case arriving mid-run (`show_cases`) only widens, so no
  column right of a longer model name shrinks back under the reader. A run's
  start (`begin_run`) fits the Model column to its planned models' names
  (measured in a hidden table with the same stylesheet and font), so with the
  other columns sized to headers wider than their values no finishing case
  moves a column (`test_a_live_case_moves_no_results_column`, 9/11.25/13.5 pt).
  This also settles the stretched column's 13.5 pt cut (250 px at the minimum
  width against the 265 px a long name needs): the column is the name's
  width, and a narrow window scrolls sideways. **Each view owns its column
  widths and order** (2026-12-08 review: a drag in one window changed the
  open tab and every other window at their next sort or live case, because
  all of them read one shared object on every fit). The dialog's one
  `BenchmarkResultsColumnLayout` is a template: a panel copies its widths
  and order once when it is built, and a drag or move updates that panel
  and the template, never another open view, so a view opened later starts
  with the last arrangement
  (`test_a_column_arranged_in_one_view_moves_none_that_is_already_open`).
  The template persists its widths and visual order after the last header
  change in a burst, or when the view closes. A refused write stays pending
  for the next save or close, including a reset. The saved layout must list
  exactly the current column identities in their default order. The
  results header's "Reset columns" menu action clears the saved arrangement
  and fits the table to its content in the default order. With the results
  table focused, Shift+F10 opens the same menu (2026-12-09).
  Before (2026-10-03) Model stretched and the rest were
  `ResizeToContents`. The device header reads "Device" (its tooltip says
  resolved): "Resolved Device" took 54 px.
- **The Details overview never shows the multi-line text summary in a
  cell** (a cell shows its first line: "No benchmark results available."
  for a run that had just started). A start shows the live rows (Running,
  0 completed); a run ending with no case shows `show_without_results`
  (status, "No case finished. Nothing was saved."), written after the
  history refresh, whose empty-history placeholder would replace it.
  `toPlainText()` keeps the summary. "Recorded" uses
  `_benchmark_created_label`, as the History list does (it showed the UTC
  ISO stamp, two hours off the list's local time).
- **No Details value is readable only in a tooltip** (2026-12-07, owner's
  screenshot: "Frameworks" cut with an ellipsis). The overview wraps
  (`ElideNone`, word wrap, rows `ResizeToContents`, so a resize re-wraps),
  values are selectable and copied by Ctrl+C or the context menu
  (`copy_selected_overview`, through `clipboard_copy.copy_text`: a row's
  cells joined by tabs, rows by lines), and cells carry no tooltip.
  A value without spaces wraps too (2026-12-08 review: an 88-character
  Audio path drew one 510 px line in the 218 px a 380 px view's cell has
  for text, and at 13.5 pt in the minimum-width dialog 782 px in 733).
  Qt wraps only at
  break opportunities, so the Value column's `_BreakableTextDelegate` draws
  `_breakable_display_text`: inside a whitespace-delimited token that is
  wider than the cell's text width on a line of its own, a zero-width space
  (U+200B) after each of `\ / _ . - :`, and every 12 characters inside a
  stretch of more than 24 without one. A token that fits stays whole and
  moves to the next line like a word (2026-12-08, lead's review: marking
  every token ended a line with "PySide6 6." and began the next with
  "12.0", and tore "parakeet-tdt-0.6b-v3" after its second hyphen). The
  text width is the style's item text rectangle (stylesheet padding
  included) less the text margin Qt's item drawing keeps on each side
  (`PM_FocusFrameHMargin` + 1); without that margin a token slightly wider
  than the line would stay unmarked and be clipped. Only the drawn
  text and the row height see the marks; the
  item keeps the stored value, so a copy, an export or a screen reader gets
  it unchanged (the review proposed the marked text as the item's text with
  the original in `Qt.UserRole`; the delegate needs no second copy that a
  later writer could forget to fill).
  "Frameworks" is shown as one row per kind, `framework_groups` in
  `benchmark_environment` (it owns the keys `_framework_versions` writes):
  App (version, source revision), Python runtimes, Node.js runtimes, CUDA.
  Any other key is a Python package, so older runs need no migration: runs
  without an environment, with five framework entries and the fourteen of
  stt_app 0.6.0 all open (a test per format). Exports keep the one
  `environment_frameworks` column.
- **A stored run can open in a `BenchmarkResultsWindow`** (`Open in Window`,
  non-modal `Qt.Window` owned by the dialog, several at once, each sorting
  independently).
  - One window per entry, keyed by `BenchmarkHistoryEntry.identity_key()` in
    `_benchmark_result_windows`; reopening raises it. `finished` drops the key
    before scheduling deletion; hiding emits no `finished`.
  - The results, Run Benchmark and Compare windows remember their normal
    sizes and maximization separately. They check the size against the
    opening screen before restoring it, and use each dialog's explicit minimum
    as the lower bound. Qt places the window on
    each launch. Results first opens at up to 1100x870. The Run Benchmark
    first-open calculation still fits the case rows when screen space allows
    (2026-12-09).
  - `_hide_benchmark_window` hides all results windows too.
  - Deleting an entry closes its window, clearing history closes all;
    `_close_benchmark_results_window` forgets the key itself, since
    `QDialog.close()` emits `finished` only for a visible window.
  - Open in Window and pop-out Export stay enabled during a run (they never
    touch `_current_benchmark_cases`); Export calls the dialog's one flow.
  - The action row reads the selection, not `currentRow()`.
  - **The tab has one action row** (2026-10-09, `_build_benchmark_action_row`,
    under the splitter, in no box): Open in Window, Export..., Run Again...,
    Clear Loaded, Compare (N)... with its hint, then History's Delete
    Selected and Clear History. Before, History and
    Results each had a row with their own Open in Window and Export for the
    same run. `_benchmark_subject_entry` is what Open in Window and Export
    act on: the shown run, else the selected row. They differ in three cases:
    a run whose history write failed (shown, in no row; Export is the only
    way to keep it), a Ctrl+click deselect (shown, nothing selected), and a
    running benchmark (nothing stored is shown, so Open in Window takes the
    selected row while Export stays disabled). `_update_benchmark_action_row`
    is the only writer of the five buttons' states. The captions are fixed
    (no state swaps one), so no button changes width.
  - A delete or clear that finds nothing refreshes list and action row (the
    re-read may have quarantined a damaged file).
- **A minimise of the settings dialog is not a dismissal**: its hideEvent,
  seen while still visible and minimised, skips hiding the Run Benchmark
  window and pop-outs (they otherwise vanished for the session).
- **The case list is redrawn only when the plan changes**:
  `_set_benchmark_plan_rows` records `_benchmark_plan_sequence` (model,
  device target, compute type, not statuses) and
  `_refresh_benchmark_plan_from_widgets` skips an equal plan, so rebuilds in
  `_refresh_benchmark_model_list` keep Done/Skipped.
- **A cancel kills the child, then reads its output to EOF.**
  `_stream_benchmark_process` calls `_terminate_process_tree`, then
  `_deliver_reported_cases` reads to EOF within `_CANCEL_DRAIN_SECONDS`;
  anything else lost cases the child had written (a 61 s `large-v3` case read
  Skipped). Cases finished after the kill are gone by design. In the drain:
  an error event wins (`RuntimeError` before `BenchmarkCancelled`); a `case`
  event without a case is logged and skipped (`_case_from_event`,
  `benchmark_case_event_malformed`); a message-less error reads the fallback
  (`text_or_empty`); queued items are read before the deadline check; the
  first error is raised on both roads (`_error_message_to_keep`,
  `benchmark_error_event_after_the_first`); a child surviving the kill is
  logged (`benchmark_worker_survived_termination`).
- **A successful worker run requires a `done` event and exit code zero.**
  EOF alone does not confirm completion. Cases streamed before a failure
  remain available to the history and export paths.
- **A stored run is read by declared type.** `_run_from_dict` coerces each
  `BenchmarkRun` field to its annotation, NaN/0/"" as empty (a `null` broke
  `SettingsDialog.__init__`); a test pins that every annotation is in
  `_RUN_FIELD_EMPTY`. A float-overflowing int is NaN, an int field past
  signed 64-bit (`_INT_FIELD_LIMIT`) is 0. A non-string
  `Win32_Processor.Name` falls back to `platform.processor()`.
  `_benchmark_created_label` catches `OSError` from `astimezone` (Windows
  refuses pre-1970 and from 3001-01-19) and `OverflowError`.
  A case's `error` is text or nothing (`_error_text`; tooltips take strings).
  XLSX writes numbers a `<v>` cannot hold, including ints past 2**53, as text
  (`_fits_a_numeric_cell`). Fastest case and Best RTF use measured cases only
  (`_best_case`).
- **One wrong value in `benchmark_history.json` costs that value, never the
  file** (a `TypeError` made `_load_from_path` quarantine it, and the backup
  held the same value). List fields (`model_names`, `webgpu_devices`,
  `cases`) read via `_text_items`/list checks; an entry whose `cases` is not a
  list is dropped. `safe_int` catches `OverflowError` (`1e400` in
  `environment.logical_cpus`, `options.runs`, `beam_size`, `threads` made
  Settings unopenable) and clamps core counts at 0. All text fields, the
  environment's included, read via `text_or_empty`; both helpers live in the
  leaf module `benchmark_environment` (no import cycle). Booleans are not
  numbers in `safe_int`, `_safe_float`, `_coerce_run_field`.
  `_normalize_limit` keeps the default cap for a non-number (falling back to
  1 let `add_entry` truncate history to one run).
- **A failed export says so on the status line** as well as the warning box
  (during a run the next progress line replaces it).
- **Benchmark tables do not take Tab** (`tabKeyNavigation` off on all five).
- **A run that measured nothing claims no save**: `_on_benchmark_finished`
  shows "Benchmark finished with no cases. Nothing was saved."
- **`planned_benchmark_cases` is the single source of the case sequence**:
  `run_benchmark_cases` iterates it, and the Run Benchmark window's "Cases"
  table asks it and marks `Running...` from the runner's `[Case i/N]` line.
  - **The case table is the window's flexible part** (2026-12-07, owner's
    screenshot: eight cases in a table fixed at six rows, the top row cut,
    the scroll bar beside the column titles). It was fixed at 157 px (six
    20 px rows under a 33 px header at 9 pt) whatever the window's size, so
    eight cases always scrolled. Measured causes: per-pixel scrolling moved
    17 px per wheel step against 20 px rows, so it stopped mid-row; and Qt
    lays a table's vertical bar beside header and rows together, so it began
    33 px above the first row. Now: the Cases group is the only stretching
    item of the scroll content, the table is `Expanding` with a minimum of
    four rows and a preferred height equal to that minimum
    (`_MinimumPreferringTable`; a larger preference would make the content
    scroll before the table gave up a row), it scrolls by whole rows
    (`ScrollPerItem`) and `_keep_vertical_scrollbar_beside_rows` puts a
    header-coloured cap above the bar. The first open sizes the window for
    ten rows from the laid-out content (`_fit_benchmark_window_to_case_rows`,
    bounded by the screen; the model list's height varies with the installed
    models, so a fixed default could not). Checking models changes rows, not
    the table's height, so nothing below moves.
  - Run/Cancel sit in a fixed footer outside the scroll area, under the
    two-line status (2026-10-03): inside it, "Show Run Options" pushed Run
    295 px down out of the 812 px viewport, a 13th model moved it 20 px,
    and with twelve models it needed a scroll at the default size.
  - **"Show Results" sits at the footer's far end** (2026-10-09), disabled
    until a run finished with results and again from the next start or while
    one runs (`_last_finished_benchmark_entry`, set in `_on_benchmark_finished`
    beside `_current_benchmark_entry`, cleared in `_run_local_benchmark`). The
    finish already shows the run and selects its row, but the Run window is an
    owned top-level and Windows keeps it above its owner, so it can cover the
    result; and the user may have changed tab or row since. The click
    (`_show_last_benchmark_results`, revised 2026-12-07) opens the run's
    results window (`_open_benchmark_results_window`, which a window above
    the Run window reaches), puts the dialog on the Benchmark tab and
    selects that run's row if another run is shown (no unsaved-result
    question can arise: an unsaved run is only ever the last finished one,
    which is the one shown). The Run window stays open: it holds the choices
    for the next run, and hiding it was what made the result reachable
    before. A run that left History says "That run is no longer available."
    and disables the button. The caption is fixed, so the footer never moves
    (a test at the 680 px minimum window and 9 / 11.25 / 13.5 pt).
  - **The Run window starts from a stored run, and nothing starts by
    itself** (2026-12-07). The first open of a session fills in the Run
    Options of the newest History entry, and its audio file when the field
    is empty and the file exists (`_prefill_benchmark_window_from_last_run`);
    History is on disk, so that holds across a restart and needs no setting
    of its own (every option a run uses was already stored in
    `BenchmarkOptions`; `threads` 0 and `device` auto have no control). The
    models keep the first fill's every-model default.
    "Run Again..." (tab action row and every results window, disabled
    during a run, which planned from these controls) fills in that run's
    audio, options and exact model selection, expands Run Options and opens
    the window (`_run_benchmark_again`). A stored model the list lacks is
    left out and named on the status line: a retired one with its
    successor, never substituted (the strict-model invariant), one in
    today's roster (`config.VALID_MODEL_SIZES`) as "not installed", any
    other as "no longer offered" (2026-12-08 review: the 0.9.0 run's two
    Granite 4.1 variants read "not installed", which no download could
    fix). A stored choice no combo offers leaves that combo as it is; a
    number outside a spin box's range is set to its nearest bound (beam size
    99 becomes 10, runs 0 becomes 1). The status note of Run Again is the
    one window status that grows to its whole text (`asked_for=True`; the
    0.9.0 run's note needed 80 / 120 / 168 px at 9 / 11.25 / 13.5 pt and
    got the reserved 42 / 50 / 58 px); every other status keeps the reserved two lines, so a long
    failure moves nothing, and carries its whole text as a tooltip. A run
    that measured nothing is not in History, so the first open restores the
    run before it.
  - **Each Run option names the selected models it changes; one that changes
    none is disabled with the reason** (2026-12-07,
    `_refresh_benchmark_option_scopes`, from `_update_benchmark_actions` on
    every tick). Which runtime an option reaches is answered once, in
    `local_benchmark.benchmark_option_applies`, read from the case runners:
    Compute Type and Beam Size reach faster-whisper only (`_run_case`);
    ONNX Device the device-aware models (Cohere, Granite 5.0 2B, Nemotron;
    `benchmark_device_targets`); VAD faster-whisper and Nemotron
    (`use_runtime_vad`); Language every model with more than Auto in
    `language_modes_for_selection` (not Parakeet, Fluid Speech Pro, Granite
    CTC). Runs and Warm-up reach every model and keep a fixed note. ONNX
    Device also says what the other runtimes do with the device
    (`_BenchmarkOptionScope.others`: Whisper picks CUDA or the CPU itself,
    onnx-asr and Granite CTC run on the CPU), both when it reaches none of
    the selected models and when it reaches only some. No option
    had no effect at all, so none was removed. Options the benchmark does not
    offer: CPU threads (always 0, faster-whisper's `cpu_threads`), the
    faster-whisper device (always `auto`), and streaming mode (only batch is
    measured).
  - The audio line is derived from the field on every edit
    (`_update_benchmark_audio_status`: none / "File not found" / "Selected"),
    read through `_benchmark_audio_path`, which strips the double quotes of
    Explorer's "Copy as path" for the line, the Run gate and the run,
    two lines reserved, minimum width 1 px like the window status (a long
    file name otherwise widened the content to 1464 px).
  - A run's plan comes from options snapshotted at its start; the
    refresh-from-widgets path returns early while `_active_benchmark_thread`
    is set.
  - The running row counts its time ("Running... 1:05", 1 s
    `_benchmark_case_timer`, 2026-10-03; a minute-long case otherwise read
    the same as a stuck one) and, since 2026-12-07, names its phase from the
    runner's own lines (`_benchmark_progress_phase`: "Loading model...",
    "Warm-up...", "Run 2 of 3..."; every runtime goes through `_run_case`
    or `_run_onnx_case`, which write the same three). `_stop_benchmark_running_case`
    forgets the case (case delivered, run end, plan redraw) and stops the
    timer only when no run is counted, since the same tick counts the
    whole run on the caption. A case starting is scrolled into view once
    (`scrollToItem`), not on every tick, so a reader who scrolls away
    stays where they went.
  - During a run the Cases caption reads "Case 2 of 5: Warm-up · 3:12
    elapsed" (between cases "1 of 5 cases done · ..."), and a cases bar
    beside it, as high as the caption line, mirrors the tab's
    (`benchmark_window_progress_bar`, written by `_set_benchmark_progress`
    with the tab's). The caption wraps (2026-12-08 review: on one line at
    13.5 pt it pushed the 680 x 560 window's page 49 px sideways); during a run it never gets shorter, so a caption that
    wrapped once does not move the table on every phase change, and it is
    released when the run ends. No remaining-time estimate: a case takes seconds to many
    minutes depending on model, device and recording (load 0.4 s against
    minutes, RTF 0.04 against above 1), so the cases done say nothing honest
    about the rest.
  - What was already shown before 2026-12-07: the raw runner line on both
    status lines, the tab's "%v / %m cases" bar, Pending / Running... m:ss /
    Done (RTF x) / Error / Skipped per case. "Error" is now "Failed:
    <reason>" (one line, whole in the tooltip and the Results Status column).
  - At run end each row without a result reads `Skipped`, including the one
    running at a cancel/failure; tracked by row (`_benchmark_plan_finished_rows`),
    not read back from a cell whose text names a phase. Results go on the
    row the runner announced (`_benchmark_plan_running_index`), not the nth
    delivery.
  - The progress bars keep their space hidden (`setRetainSizeWhenHidden(True)`,
    the tab's height from the header button; total zero = hidden). Single writers:
    `_set_benchmark_progress`, `_set_benchmark_plan_rows` /
    `_mark_benchmark_plan_case`, `_set_benchmark_status`.
    `_clear_benchmark_results` must not touch the plan.
  - The header button's two captions are reserved once, from
    `_reserve_feedback_button_widths` (earlier it is unpolished: 109 vs
    115 px).
- **Exports neutralize what they cannot carry and never write into the
  user's file directly.** `_export_safe_text` replaces exactly the
  characters XML 1.0 forbids (control bytes, lone surrogates) with U+FFFD for
  XLSX, CSV and Markdown; never strip non-ASCII. Sources: `runtime_details`,
  environment strings, remote transcripts. `_cell_xml` is the only entry of
  user text into XML; in `_csv_cell` the type check matters
  (`spreadsheet_safe_cell` passes numbers). All formats build bytes and call
  `atomic_write_bytes` (opening the path truncated the old file). Tests: a
  raising row builder keeps the old bytes; the atomic writer is the only
  thing touching the destination. The app confirms replacement after it
  has resolved the format suffix. For a new name, publication fails if
  another file reaches the destination first. After an explicit overwrite
  confirmation the app rechecks the file identity just before replacement.
- **Benchmark stylesheets are scoped to widget types**
  (`_BENCHMARK_RESULT_SURFACE_STYLESHEET`, `_BENCHMARK_DETAILS_STYLESHEET`:
  `QTableWidget`, `QHeaderView::section`, `QTableCornerButton::section`,
  `QTabWidget::pane`, `QTabBar::tab`); unscoped blocks are inherited by every
  header section. Details views are `NoFrame` with a margin; History and
  Results share the surface stylesheet.
- **Environment metadata is collected only in `benchmark_environment.py`**
  (hardware, OS, Python, Node.js, framework versions) so Settings, exports
  and CLI agree. ONNX cases persist runtime fallback details.
- **The environment records `physical_cores`, `cpu_clock`, `cpu_cache`,
  `memory_modules`** on `BenchmarkEnvironment`: decoders at batch 1 are
  memory-bandwidth bound, encoders compute bound.
  - One PowerShell call, `_HARDWARE_QUERY`, asks `Win32_Processor` and
    `Win32_PhysicalMemory` (the CIM query, ~1.4 s, is the cost, not the
    launch), on the worker thread, never Qt. Both wrapped in `@(...)`;
    `_payload_entries` also accepts a bare object.
  - Best-effort: timeout 6 s, failure or non-Windows leaves fields empty; CPU
    name falls back to `platform.processor()` and `/proc/cpuinfo`; old
    entries load via tolerant `from_dict`. Every external command goes through
    `process_tree.run_bounded` (`_command_lines`), so the timeout holds
    even when a descendant keeps the child's pipes open.
  - Clock label says "nominal" (`MaxClockSpeed` is base clock).
  - Bandwidth is "per channel" (`MT/s * 8 bytes / 1000`), never multiplied.
    The "rated N, running at M" clause rarely fires (with XMP off SMBIOS
    reports JEDEC speed too). `Win32_PhysicalMemory.Speed` is MT/s despite
    Microsoft's docs.
  - Memory type uses `_SMBIOS_MEMORY_TYPES` (DMTF structure 17 offset 12h, as
    `SMBIOSMemoryType`: DDR 18, DDR2 19), not
    `Win32_PhysicalMemory.MemoryType` (DDR 20, DDR2 21). Unknown reads "RAM".
  - Cache sizes are MiB written "MB" (not `_format_bytes`, not
    `MODEL_ESTIMATED_SIZE_MB`); only `physical_cores` sums over sockets.
  - New export columns were inserted after `environment_logical_cpus` and
    `environment_memory` (`environment_memory_modules`) in
    `benchmark_history._export_headers` and `local_benchmark._write_csv`;
    indexes are not stable. Keep `fieldnames` in step with
    `_environment_csv_values` (`csv.DictWriter` raises on unknown keys).
  - An unknown count renders "" never 0: `summary_details()` and both export
    helpers pass core counts through `or ""` (`logical_cpus` falls back to
    `os.cpu_count()`); `_BenchmarkDetailsView.set_entry`,
    `format_benchmark_summary`, `benchmark_history._context_rows` drop only
    empty values; `_print_environment` drops 0 itself.
- **The environment records GPU memory and hybrid CPU topology** (2026-12-09).
  - DXGI 1.1 enumerates hardware adapters and supplies their names and
    shared system memory limits. The bounded `Win32_VideoController` query
    reads the driver version and date and follows the adapter's PnP device
    instance to its driver registry key. It uses
    `HardwareInformation.qwMemorySize` (64-bit) for dedicated capacity when
    available. The DXGI dedicated value is the fallback. The 32-bit
    `AdapterRAM` field cannot represent 4 GiB or more. On the Arc A750, the
    registry value was 8,589,934,592 bytes, and DXGI reported 8,491,368,448
    dedicated bytes and 16,972,445,696 shared bytes. The app displays
    8 GB dedicated and 15.8 GB shared (1 GB of capacity in the display is
    2**30 bytes, as in the RAM details).
  - Match the PnP driver data to the DXGI adapter by PCI hardware ID where
    available. A matching name is a fallback when a PCI ID is missing.
    Omit values when matching driver records disagree. DXGI flags software
    adapters, and the WMI fallback skips Microsoft Basic Render Driver.
    Give the driver calls in DXGI a 1 s wait budget, and WMI its existing
    4 s budget. Unavailable fields are omitted independently.
  - Windows gives no vendor-independent VRAM bandwidth through these
    APIs. The system RAM figure uses the SMBIOS transfer rate surfaced by
    `Win32_PhysicalMemory.ConfiguredClockSpeed` (or `Speed` when absent).
    On the Ryzen 5 7600X, 4,800 MT/s times 8 bytes per 64-bit transfer,
    divided by 1,000, is 38.4 GB/s theoretical per channel. This is separate
    from the CPU clock and from any speed the benchmark measures.
  - `GetLogicalProcessorInformationEx(RelationProcessorCore)` reports one
    record per physical core. Count Windows' efficiency classes and the
    logical processor bits in its group affinity masks. With two classes
    the higher class is shown as performance cores, the lower as
    efficiency cores. With more classes show the numbered classes. One
    class keeps the physical/logical rows. The Ryzen 5 7600X reported six
    cores in class 0 and 12 threads. The native query has its own 1 s wait
    budget, separate from DXGI. The fallback counts remain the WMI physical
    count and Python's logical count.
  - Benchmark Details gives each adapter a wrappable row. Rich GPU data
    and the hybrid CPU label are additive JSON keys, with the old GPU
    labels and numeric core counts still stored for earlier readers.
    CSV, XLSX and Markdown append the same two columns after existing
    columns, and CLI JSON preserves the capacity in bytes.
- **A case records what it was asked for and what really ran it**
  (2026-12-07). `BenchmarkCase.device` / `compute_type` are the runtime's
  answer (CTranslate2's `model.model.device` and `.compute_type`, the Node
  runner's and Nemotron's `runtime_device`, `cpu` for onnx-asr and Granite
  CTC); `requested_device` / `requested_compute_type` are the plan's target,
  stamped by `run_benchmark_cases` on every case, error cases included.
  - The Device and Compute cells show one value, never an arrow (the
    width rule above): after a case ran, what really ran; before a run, the
    expected device or `auto`. "auto -> webgpu" and "int8 -> int8_float32"
    widened both columns as cases arrived and cut the Model column from 228
    to 195 px at 11.25 pt (2026-12-08 review). `benchmark_compute_type_label`
    shows the request's name where the runtime only named it more exactly:
    CTranslate2 4 on this CPU (measured 2026-12-07, Whisper tiny) loads
    `int8` as `int8_float32` (int8 weights, float32 activations) and
    `int8_float16` on a GPU, `default` and `float32` as `float32`, and an
    explicit `float16` refuses to load, so it shows as a failed case.
  - Only an explicit request that was not honoured is said, in words, by
    `benchmark_request_note` ("asked for webgpu, ran on cpu", "asked for
    float16, ran as float32"): in the results Status cell's tooltip (the cell
    stays "OK", the column sizes to its header), the case list's Status
    ("Done (RTF 0.050), asked for ..."), the Transcripts tab's Device cell and
    line, the text summary and the CLI. Resolving `auto` is never a note, nor
    is a `gpu` request that ran on a GPU, nor `mixed`.
  - A case stored before has no request and shows what it stored. The case
    list's device is `PlannedBenchmarkCase.expected_device` from
    `local_runtime_support.expected_device`, the one place that predicts a
    device without loading or importing a runtime (Qt thread): CPU-only
    runtimes are `cpu`; Whisper `auto` is `cpu` without NVIDIA's
    `nvcuda.dll`; Nemotron `auto` is `cpu` when only the CPU build
    `onnxruntime-genai` is installed (no package metadata, as in a frozen
    build, keeps `auto`); the Node runner's `auto` stays `auto` (only loading
    tells WebGPU from DirectML).
  - Exports keep every earlier column where it was: `device` and
    `compute_type` stay the request (`benchmark_export_request`; an old case
    keeps what it stored). Everything new is appended after `error`, in CSV,
    XLSX and Markdown alike (`BENCHMARK_APPENDED_EXPORT_HEADERS`):
    `device_used`, `compute_type_used` (empty for a failed or an old case),
    the clock columns and the five power columns.
- **Every case records the CPU clock it ran at** (2026-12-07,
  `BenchmarkCase.cpu_clock`, a `CpuClockReading` in MHz, 0 = unknown).
  - Source: PDH `\Processor Information(_Total)\% Processor Performance` times
    `Processor Frequency` (`_PdhProcessorClock`, English counter names so a
    German Windows answers too). Measured on the Ryzen 5 7600X (nominal 4701
    MHz): 102-110 % on a busy desktop, 111.4 % (5237 MHz) under an all-core
    load. `CallNtPowerInformation(ProcessorInformation).CurrentMhz` read 4701
    in every phase, so it is not used. WMI `MaxClockSpeed` stays the
    environment's nominal label.
  - `CpuClockMonitor`: one daemon thread primes the counter (that value
    covers the time before the case and is dropped), collects every 1 s
    and takes the final sample when `end` signals it. The average is
    weighted by time over the whole case (load, warm-up and runs), over
    all logical processors. No peak (2026-12-08
    review): the highest one-second mean over all processors read 4.96 GHz
    under a 4.97 GHz average on a 1.47 s case, a failed 0.34 s case set a
    run's peak, and with one busy core at 5.34 GHz it was no core's real
    peak. Opening the query costs 0.3-0.5 s once per run before the first
    case, on a helper thread bounded at 5 s (`open_cpu_clock_monitor`); a
    query that opens after that wait is closed by the helper. Anything
    failing gives an unmeasured reading, never an exception.
  - The case runner waits up to one interval plus `_STOP_JOIN_GRACE_S`
    (2 s) for the initial collection and for the sampler to finish. A
    counter still busy after that is abandoned, like a query that hung on
    open. The case reads unmeasured, the counter is never
    collected on or closed again, `begin` starts no second sampler, and the
    later cases read unmeasured too. A call that returns after the source was
    dropped (it hung in the first case, `end` abandoned the source, and the call
    returned during the next case) records nothing: `sample()` keeps the source it collected on and drops
    the result unless that is still the monitor's. A failed `PdhCollectQueryData` raises
    in `_PdhProcessorClock.collect`; only an unusable counter value is
    `None`. The counter averages since its last successful collection, so a
    raised collection leaves `_last_collected` where it was and the next
    value is weighed by the whole time since then (before, the time since
    the failed attempt, which shortened the case's seconds and weight).
    `None` still moves it: that sample was taken. A failed collection at
    `begin` is not handled: the first sample after it then also covers the
    time between cases (not measured; one case's figure at worst).
  - The short-case limit: a case shorter than one sampling interval
    (`_CPU_CLOCK_MIN_SECONDS`, 1 s, in `benchmark_environment.py`) records no
    clock, and a failed case records none (`run_benchmark_cases`). The run's
    figure, `local_benchmark.benchmark_run_cpu_clock`, averages the finished
    cases weighted by length; when none has a clock, Details shows no row.
  - Overhead: one collection costs 0.1-0.5 ms with the GIL released, once a
    second; opening the query costs 0.3-0.5 s once per run, before the first
    case. An A/B of a multi-threaded numpy matrix workload of about 0.1 s
    (32 repetitions with and 32 without the sampler, in alternating blocks)
    showed no slowdown: medians 0.098 s with and 0.103 s without, which is
    noise; the 8 collections in it took 167 microseconds on average.
  - Shown as "CPU clock during the run: 5.24 GHz average over all cores
    (nominal 4.70 GHz)" beside the nominal "CPU clock" row in Details, the
    text summary, the export context and the CLI. No verdict such as "turbo
    on": the counter cannot say what capped the clock.
  - Exports: per case `cpu_clock_average_mhz` and `cpu_nominal_mhz` (whole
    MHz, empty when unmeasured), appended with the other new columns.
- **The environment records the Windows power settings** (2026-12-07):
  `power_source` (AC / battery, battery saver), `power_plan`, `power_mode`
  (the Settings > Power overlay: none is "Balanced", Microsoft's overlay GUIDs
  for the others; only on a plan of type Balanced, `SUB_NONE PERSONALITY` 2,
  because Windows offers the mode only on Balanced and plans derived from it
  while the overlay call answers the all-zero GUID on any plan; read
  2026-12-08 without switching plans: High performance is type 1, Power saver
  0, the owner's own quiet plan 2, so it keeps the row), and the plan's
  `processor_boost_mode` and
  `maximum_processor_state` for the current power source, read-only through
  `powrprof.dll` (2.6 ms; checked against `powercfg /qh`). Never a `powercfg`
  write. They are the plan's stored values: firmware, Ryzen Master or the
  power mode can still cap the clock, which only the clock row shows. Their
  five export columns (`POWER_EXPORT_FIELDS` with an `environment_` prefix)
  are the last ones.
  The plan's name (`_power_plan_name`) is read for the length
  `PowerReadFriendlyName` reports, into a buffer two bytes larger (a
  terminator the call may not write), and a reported size below 2 bytes is no
  name: `create_string_buffer(0)` made a 1-byte buffer that `wstring_at` read
  two-byte characters from (final review of 2026-12-08).
- **Memory timings are not recorded**: module count, size, type and speed come
  from `Win32_PhysicalMemory` (entry above); CAS latency and the other timings
  are in the modules' SPD EEPROM, which Windows exposes only to a kernel
  driver (the SMBus), so the app does not read them.
- **The Settings benchmark runs out-of-process** (model loads hold the GIL
  and froze the UI in a thread). `benchmark_process.run_benchmark_cases`
  launches `benchmark_worker` (pure `local_benchmark.run_benchmark_cases`),
  streaming `progress`/`case`/`done` as `@@STTBENCH@@` JSON lines back into
  `progress_callback`/`case_callback` and `list[BenchmarkCase]`. The facade
  re-exports it (test seam `stt_app.settings_dialog.run_benchmark_cases`).
  Cancel kills the tree (`taskkill /T`) and raises `BenchmarkCancelled`. CLI
  and worker keep the in-process function. Wire new worker args into
  `main.py` and PyInstaller `hiddenimports`.
- **Every ONNX-device choice must be measurable**:
  `local_benchmark.benchmark_device_targets` is the one map from runtime plus
  `webgpu_device_targets` to cases (case loop and `total_cases`), covering
  every `local_onnx_device` choice. For Nemotron it renames targets to the
  resolved provider (`nemotron_provider_order`) and dedupes (`webgpu`,
  `gpu`, `dml` are one configuration without a WebGPU provider).
- **The language is read once, before the model.** `detected_language` is
  the requested mode. `run_benchmark_cases` strips the language and turns
  blank into `None` (`--language " "` once defeated the guards). The
  English-only guard (an English-only model asked for another language was
  an error case, 2026-09-19) left with the last English-only model,
  `distil-large-v3.5`, on 2026-12-08.
- **Transcripts are first-class results**: every run stores and exports its
  transcript; History compares each run with run 1; keep all runs (GPU
  numerics can change text).
- **The CLI cancels by thread and polls; the app kills the process.** With
  `--no-isolated-case`, `_run_case_threaded` runs the case on a worker while
  the main thread polls and passes Ctrl+C's flag as `cancel_check` (Ctrl+C
  cannot interrupt `InferenceSession.run` on the main thread). The case-level
  `except Exception` must re-raise `BenchmarkCancelled` first. Every wait
  polls at `_CASE_POLL_INTERVAL_S` via `_join_case_worker`, never one long
  join. The parent reads the `--isolated-case` child's queue while it runs
  (`_collect_worker_payload`): a `multiprocessing.Queue` child blocks at exit
  until drained, so waiting first deadlocks once `asdict(case)` outgrows the
  pipe (16 KB hung). The isolated CLI worker waits for permission to start
  model work. Its Windows parent first assigns the worker to an owned Job
  using the process handle, or the POSIX worker confirms its new session.
  Ctrl+C ends the Windows Job or POSIX worker's process group, including its
  Node runtime, before reaping the worker. Poll the sentinel for exit so the
  POSIX process group is still owned when it is signaled.
  If Windows refuses Job assignment, the isolated case fails with the option
  to run in the current process. The app stays on `subprocess` plus a reader
  thread in `benchmark_process.py`; `src/` uses no `multiprocessing`.
- **The report's agreement column cannot rank the leading cluster, and must
  never be quoted as if it could.** It is a `difflib` word-token ratio
  against `large-v3`; with each working transcript as reference Parakeet
  moves between 1st and 8th (one or two tokens of 52 differ, and the
  reference is wrong on the deciding token, `transkriptiere`). Only what
  survives every reference may be used: Plus last of 12, NAR 11th-12th
  (neither transcribed the recording), `tiny` 10th-11th. Between two models
  that both worked it supports nothing (Parakeet vs `small`, 98.1% vs 91.3%,
  reverses under five of thirteen references). Quote it with
  `autojunk=False` and the report's argument order (`difflib` junks popular
  items of the second sequence past 200: 1.4% vs 2.8%).
- **The supportable claim for the default is "the fastest local model that
  transcribed the recording", never "fastest" and never "most accurate".**
  `tiny` is quicker (RTF 0.033 vs 0.043).
- **A retraction is a claim and needs the same search**: check
  `docs/learning-log.md` as well as `benchmark_history.json` before calling a
  figure unsourced; "not comparable" differs from "unsourced".
- **A stored run cannot be loaded into Results while one runs, and a
  finished case does not move the reader.** The selection has a busy gate
  (loading replaces `_current_benchmark_cases`, which
  `_on_benchmark_case_finished` appends to). A double-click or Enter on a
  row opens its results window instead, as Open in Window does
  (2026-12-07): that touches no live state, so it works during a run too.
  `_BenchmarkHistoryTable` accepts Enter itself, because Qt's view passes
  the key on after `activated` and the dialog would press its default
  button. `set_live_results` runs per
  case; `_set_transcript_rows` restores the selection by
  `model / device / run` identity, falling back to row 0.
- **Benchmark History is a master list: the selected row is the run
  Results shows** (2026-10-03; "Load Selected" is gone). Before, selection
  and Results could name two runs, each with its own Export and Open in
  Window. `_on_benchmark_history_selection_changed` loads unless a run is
  active or the row is the run already shown (a finish selects its new
  row; reloading it replaced the finish's status line). A load clears the
  status line and never moves the History/Results splitter (only a run's
  finish resets it: a reset per selection undid every drag on one arrow
  press). A run whose history write failed is in no row, so while it is
  shown (`_benchmark_shown_entry_unsaved`) a selection,
  Clear Loaded or a run's start asks before discarding it
  (`_may_replace_shown_benchmark_result`; No keeps it and deselects with
  signals blocked), and Clear History's question says it goes too. A run's start deselects too: the run
  owns Results, and a row left selected through a refused thread start
  could not be clicked back in. A rebuild re-selects `_current_benchmark_entry`;
  `_clear_benchmark_results` deselects (signals blocked) and is also what
  deleting the shown run and Clear History call (the deleted run stayed on
  screen with its actions disabled). Clear Loaded is enabled only while a
  run is shown. With history and nothing shown, Results says "Select a run
  in Benchmark History...". The History row lost a button, so the page's
  minimum width fell (dialog hint 611 -> 508 px); the tab bar still sets
  the dialog's minimum.
- **The History list's Models cell counts the models the run measured, and
  no column but the last changes width when a row arrives** (2026-10-09,
  revised 2026-10-23). The column
  already existed and joined `options.model_names` whole (1006 px of text for
  twelve models in a 189 px cell, no count). `_benchmark_models_label` now
  writes "12 models: tiny, base, ..." from the distinct models of the stored
  cases in run order (a canceled run does not claim the models it never
  reached; no stored case falls back to the selected names, none is "-"); the
  cell is elided on the right by the table, so the count stays in view, and
  its tooltip lists one model per line. Widths: Recorded, Runs, Best RTF and
  Status were `ResizeToContents`, so the first "Completed with errors" took
  59 px (9 pt) from Audio and Models and the next date 20 px more.
  `_pin_benchmark_history_columns` (called from
  `_reserve_feedback_button_widths`, after polish, because the header padding
  comes from the stylesheet) makes each `Fixed` at the larger of its header
  and its widest possible value: the widest digit in a date, four digits, a
  three-digit RTF, the longest of `BENCHMARK_STATUS_LABELS`. Audio is
  `Interactive` at 24 average characters, Models the one `Stretch` column.
  The vertical bar was `AlwaysOn` (2026-10-09) so that its arrival could not
  narrow a column; the owner reported it as "a scrolling bar that never
  disappears" (2026-10-23), and it was right: the bar sat beside an empty list
  (a disabled bar with no range) and beside six runs, which overflowed the
  147 px viewport by 33 px only because the rows were 30 px tall. The rule
  is now: **a bar exists only while rows overflow, and its arrival moves
  nothing but the end of the Models column.** Three changes make that true.
  The bar's policy is Qt's default, as needed (no `setVerticalScrollBarPolicy`
  call). Models is the last column and the one `Stretch` column (it was
  third), so the bar's 12 px come out of it and the columns left of it keep
  their x and width. The rows are `compact_table_row_height` (20 px at 9 pt, like the
  Results table and the run-plan table of the same tab) instead of
  Qt's 30 px default, so a default-size dialog (860x960, a 147 px viewport)
  shows seven runs, not four, before a bar is needed. Rebuilding an
  overflowing list changes nothing visible: zero Show, Hide or Resize events
  on the bar and the viewport over three consecutive rebuilds.
  Measured with real widgets (not offscreen) at 9 pt, 860x960:

  | Rows | Before (`AlwaysOn`, 30 px rows) | After (as needed, 20 px rows) |
  | ---- | ------------------------------- | ----------------------------- |
  | 0 | bar shown, range 0 | no bar, Models 299 px |
  | 6 | bar shown, range 33 px | no bar, Models 299 px |
  | 20 | bar shown, range 453 px | bar 12 px, Models 287 px |

  After, the other columns sit at x 0 / 95 / 246 / 294 / 364 with widths
  95 / 151 / 48 / 70 / 125 in every row of the table above, at 860x1000 and
  at 1100x1200 too (Models 539 -> 527 px there). Before, they were 94 / 150 /
  Models / 48 / 70 / 124 and Models was 290 px with or without rows (the
  1 px more of Recorded, Audio and Status is the grid-line fix below, a
  separate change).
  The one thing that moves, the end of Models, moves because the reader added
  rows, and it only shows as a shorter elision in cells that elide on the
  right anyway.
  `test_the_history_scrollbar_exists_only_while_rows_overflow`,
  `test_six_runs_need_no_scrollbar_in_a_default_size_dialog` and
  `test_the_bar_arriving_moves_no_history_column_but_models` pin it. Rejected:
  keeping `AlwaysOn` and hiding the bar's track (the reserved 12 px is empty
  space bought for a bar that is not there, which the project's UI rule
  forbids), and `ResizeToContents` on Models (it would make the column as wide
  as its longest model list, 1006 px for twelve models).
  **A pinned width counts the grid line** (2026-10-23).
  `_pin_benchmark_history_columns` sized each column as the widest value plus
  the item's two margins, 1 px short: a table's grid line takes a pixel of every
  column (`QTableView.sizeHintForColumn` adds it when `showGrid()`), so in every
  row the date read "2026-10-06 ..." and the longest status "Completed with ...",
  in the default-size dialog, since the pin was added on 2026-10-09. Measured
  with the delegate's own answer at 9 / 11.25 / 13.5 pt: Recorded needed 95 /
  122 / 150 px and was pinned at 94 / 121 / 149, Status 125 / 155 / 184 against
  124 / 154 / 183. The margin now includes the grid line's pixel, and
  `test_the_pinned_history_columns_show_every_value_whole` asks
  `sizeHintForColumn` of every column against its width (the earlier test
  restated the same 6 px formula as the code, so it could not see this).
- **The Benchmark page fits a 680 px dialog at 9 pt** (2026-10-03; a
  1366x768 screen minus taskbar and `_DIALOG_SCREEN_MARGIN`). Its minimum
  height decides how short a dialog still shows the whole tab without
  scrolling: explicit 210/400 px box minimums, 110 px for
  the results table and 220 px for the details asked for 675 px of page
  (806 px of dialog), and below that the Results action row was cut off.
  Now no box minimum, results table = header + two rows, details 120 px:
  542 px of page, 502 after the two action rows became one (2026-10-09).
  `tests/test_benchmark_tab_layout.py` pins the budget.
- **Below that height the tab scrolls; it does not squeeze further**
  (2026-10-09). The page is a `QScrollArea` from `_create_scroll_tab`, like
  the seven settings tabs, with the horizontal bar `AlwaysOff` (the dialog's
  minimum width covers the page, so a bar could only mean clipping, which the
  width pin already prevents). Measured at the dialog's minimum width: the content
  needs 502 / 526 / 549 px at 9 / 11.25 / 13.5 pt, so the bar appears below a
  dialog height of 633 / 665 / 696 px (chrome 131 / 139 / 147 px); at 680 px
  it shows at 13.5 pt only (16 px of range) and not at 9 or 11.25 pt. Below
  the threshold History keeps 90 px, the results table its header and two
  rows and the details 120 px, and the action row is reachable by scrolling
  (the dialog's own 400 px minimum height leaves a 233 / 265 / 296 px range).
  The splitter still squeezes the boxes down to those minimums before the bar
  appears, so a dialog above the threshold looks as it always did. The
  dialog minimum width stays the tab bar's: 801 / 912 / 1026 px.
