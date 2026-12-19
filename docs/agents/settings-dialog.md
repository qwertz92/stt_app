# Settings dialog: design decisions

Binding rules, condensed from the entries moved out of `AGENTS.md` on
2026-09-30. Read before changing the `settings_dialog*.py` modules, their
tabs, sizing, save/merge and unsaved-changes logic. Entry order is kept, so
"the entry above/below" refers to this file; "Known limitations" is
`docs/agents/known-limitations.md`. History and full measurements:
`docs/learning-log.md` and git history.

Verbatim pre-condensation text: `git show e608f86:docs/agents/settings-dialog.md` (original AGENTS.md: `df2642a`).

- **Test All Configured reports an excluded Custom endpoint** (2026-12-18).
  Remember the blocked Key Command when the test starts. Show the skip
  with the result for the other providers, without executing the command or
  storing a connection result for the changed endpoint. If settings change
  in flight, show failures of the still-current providers alongside the
  retest notice. Exclude stale results from the summary.

- **An unavailable recordings folder must remain editable.** The default path
  preview, settings comparison and Browse initial location resolve the path
  without creating the archive. Open Folder reports creation errors. The
  Import Audio and Benchmark file pickers fall back to the profile directory
  if neither their chosen archive nor the default archive can be created.
- **The Import Audio file picker binds the managed recording at selection.**
  Choosing the managed WAV, including through an alias, captures its ID under
  the slot lock. Start still checks that ID before using the audio. If the
  selected recording has been replaced, the user can choose a file again.

- **Round 41: wording and enabled states** (2026-12-08; labels, hints and
  enabled states only: no key, default or behaviour changed).
  - **A greyed-out control says why in text beside it, not in a tooltip.**
    "Keep Recordings" is greyed while archiving is off, with the reason in its
    hint. A disabled control keeps its value; the unsaved-changes fingerprint
    and the save baseline never see the state.
  - **"Keep ONNX model loaded" is never greyed out** (tried first, rejected in
    review the same day). It is read by Cohere and Granite Speech 5.0 2B
    (`LOCAL_WEBGPU_MODEL_SIZES`) in dictation, in an import and in a History
    retranscription alike (`controller._get_or_create_transcriber`, through
    `transcribe_audio_file`). The Import Audio tab and a retranscription pick
    their own engine and model and build their settings from the dialog's
    current values (`_build_current_settings`), so greying the checkbox because
    another model is selected on the Transcription tab left a Cohere import
    running with a value the user could not change. One static hint says which
    models and which uses; it no longer changes with the selection, so it
    needs no reserved height. A control that a reader outside the selection can
    still use is not greyed out by the selection. (The ONNX Device picker next
    to it is greyed by the selection as before; that predates round 41.)
  - **The silence threshold stays editable whenever a reader is active.** It
    has two readers: the batch silence gate (`controller`) and the splitter
    that sends a long recording to a cloud service in parts and skips a part
    that holds no sound (`transcriber/_audio_parts.py`, through
    `factory._part_silence_threshold`), which runs with the gate off too.
    Linking it to the gate checkbox would grey a value the splitter still
    uses. Its hint says what it is used for and its default. Same for the VAD
    threshold: the default is in the hint.
  - **Defaults are marked on the entry, not only in a hint.** Every combo
    whose default is the same on every machine ends its default entry with
    "(default)" (`mark_default_choice`; engine, language, remote model, mode,
    paste mode, insert target, concurrent mode, overlay corner, ONNX device,
    local model, timezone, tones). Logic stays data-based (`currentData`);
    the editable remote model combo compares typed text with the marked
    caption, so the mark is part of it. Skipped: combos whose default depends
    on the machine (Microphone, the Import tab's copies of the engine and model
    pickers, the custom endpoint's API Style) and the Benchmark tab. Hotkey and
    number fields name their default in the hint ("off by default" where
    that is the default).
  - **One label case: Title Case**, the majority of the existing form labels
    ("Recording Hotkey", "Model Folder", "History Limit"); a test
    (`test_settings_dialog_polish.py`) pins it for the form rows.
  - **Names.** "Offline mode" is now "Never download models" (a constant,
    `config.NEVER_DOWNLOAD_LABEL`, shared by the checkbox and every message
    that quotes it) because it only stops downloads: a cloud engine still
    uploads the recording and the update check still runs, which its hint
    says. "Model Dir" is "Model Folder", the placeholder shows the real default
    path (`config.MODEL_FOLDER_LABEL`). Every rule and message names them as
    they are today; only the learning log's dated entries keep the old words
    ("Offline mode", "Model Dir"), and they mean these two. The History tab has a hint under the limit
    controls. "While Busy" moved into the Text insertion group, because it
    governs what happens to the paste.
  - **The mark is the only statement of "default" in a caption, and it never
    widens a picker.** A roster caption no longer says "current default"
    (`_REMOTE_MODEL_LABELS`); "recommended by OpenAI" stays where it is
    information. Typing a default entry's caption without the mark into the
    editable model field selects that entry (`without_default_mark`), it is
    not saved as a model id. A combo's minimum width follows its longest entry,
    so the mark on that entry raised the Transcription tab's content minimum
    width (909 to 982 px at 13.5 pt, 6 px before a sideways scroll bar next to
    a vertical one); `keep_minimum_width_without_mark` pins the minimum to what
    the entries need without the mark, called after every fill or relabel.
    Width given when there is room is unchanged.
  - **Auto-stop, model speech detection, silence gate and personal corrections**
    each say what they do in the hint. Auto-stop ends recording after speech
    and a quiet pause. The checkbox immediately below it, "Skip silence inside
    the recording (Whisper, Nemotron)", enables those models' own speech
    detection during transcription. It stays editable for other selections
    because imports and history retranscriptions can pick their own model.
    The silence gate applies to batch recordings only and skips
    those that are too quiet or in which the Silero check hears no speech,
    keeping them for a manual retry unless the microphone sent no signal at all
    (`controller._silence_gate_blocks`); "Keep Recordings" says nothing is
    deleted while archiving is off and that files archived earlier stay. The
    corrections button counts the rules `apply_personal_corrections` would
    apply, from its parser (`parse_corrections`: a file edited outside the app
    with a line the parser rejects applies none, so the button says 0), and
    the button's hint and the editor dialog say the same scope
    (`CORRECTIONS_SCOPE`: batch results, imports and
    retranscriptions; not while streaming).
    The Hotkeys & Display tab points to the overlay's header button and
    opacity slider, where always-on-top and opacity are changed.
  - **Measured** (9 / 11.25 / 13.5 pt, main 3a99e43 against round 41, same
    harness): the dialog's minimum width stays 842 / 923 / 1026 px and no tab
    scrolls sideways. Content minimum widths of the tabs that changed, main to
    now: Transcription 639 / 772 / 909 to 641 / 775 / 912 px (before the
    picker fix 689 / 836 / 982: the "(default)" mark on the longest entry of a
    picker), Hotkeys & Display +2 / +2 / +3 and Audio +2 / +3 / +3 (the shared
    label column is 2-3 px wider in Title Case); Models, Providers, History,
    Import Audio, Benchmark are unchanged. Content minimum height of the Models
    tab at 13.5 pt: 615 to 663 px (720 with the three-line keep-loaded note);
    no tab that fitted before scrolls vertically now. The Audio tab already
    scrolled at 11.25 and 13.5 pt (54 and 164 px) and now scrolls 92 and 256
    px there: its hints grew by the reasons and defaults above. That is a
    known cost, not fixed here; the Audio tab's reorganisation is its own task.

- **Async reports update the inputs that started them** (2026-12-02).
  Provider test results match the provider configuration and the model
  discovery callback matches its base URL. A pending import keeps its own
  chosen file. Microphone choices refresh after the controller's actual
  re-enumeration and retain an uncommitted selection. A language fallback
  stands for the saved language until the user explicitly picks another.

- **Owner's clarification of the stability rules (2026-11-24)**: "nothing may
  jump" was never meant strictly. The goal is best-practice UI/UX: prevent
  UNEXPECTED movement; small shifts and movement the user caused are fine;
  stability is never bought with empty reserved space or with forced
  over-engineering; when stability and usability pull apart, usability wins
  and the trade-off is named. Read every "never moves", "reserves" and
  "retains" rule below in that light. Reservations that exist today stay until
  the code around them is touched for another reason; when one is touched,
  first ask whether what appears is below what the user is pointing at (then
  it needs no reserved room) and whether the reserved area is visible empty
  space on every visit (then it is paid for more often than the shift it
  prevents). The Models tab's group was the first one measured against this.
- **The Models tab's group is as tall as its content** (2026-11-24, owner:
  "there is a scrollbar although everything would fit; the 'Local models' area
  is too tall and has empty space"). Measured on a copy of his data at the
  default 860 x 960: the page scrolled (content 864 px, viewport 829) and the
  group, 577 px, had about 100 px of empty space under its buttons. Cause: the
  group had `Expanding` policy and stretch 1 and the list stretched inside it,
  and the status line (two reserved lines), the progress bar and the queue line
  kept their size while hidden. Now: the three status widgets take no room while
  hidden; the group (`ContentCappedGroupBox`) is no taller than its content (its
  maximum is its preferred height with the list at all its rows, recomputed on
  every layout request); and **the list is the flexible part**
  (`MinimumHeightHintListWidget`): minimum three rows (`_LOCAL_LIST_MIN_ROWS`;
  six until 2026-11-26, five until 2026-12-07, four until 2026-12-08; fewer if
  the roster is shorter), maximum all rows, preferred height = the minimum, stretch 1 in the
  page. The preferred height has to be the minimum because a settings page is
  a `QScrollArea` whose content never gets less than its layout's preferred
  height (wrapped labels make the layout height-for-width): a list preferring
  all rows made the page scroll before the list gave up any. Its minimum
  size hint is the minimum too: a layout prefers the larger of the two
  hints, and Qt's own list minimum hint (76 px here) above a three-row
  minimum (66 px) made the group's height cap 10 px too tall, so a label
  above the buttons took them and the buttons moved when a download started
  (2026-12-08, `test_nothing_clickable_moves_when_the_download_area_comes_and_goes`).
  Measured on his
  data: idle at 860 x 960 the group is 481 px with no page scroll bar; a
  download's status line, bar and queue line (+47 px) and a four-line error path
  (+63 px) shrink the list instead (860 x 900: 306 -> 260 -> 244 px, the list
  scrolls inside itself) and create no page scroll bar, so the page keeps its
  834 px width; only below the minimum does the page scroll (860 x 700: 822 px
  wide). Nothing depends on 15 rows. The floor follows the roster: the list
  must be able to give up more rows than the download area takes. When Canary
  was retired (2026-11-26) six minimum rows left too few and the floor became
  five; when Whisper `small` was retired (2026-12-07, nine models listed) five
  left too few as well. Measured 2026-12-08 on the real nine-row list with the
  page exactly as tall as the idle group, download area with a four-line
  error shown, at 9 / 11.25 / 13.5 pt: a five-row floor scrolled the page at
  every size (the list stopped at 106 / 126 / 146 px); with four the page
  did not scroll and the list kept 102 / 122 / 144 px, about five of its
  nine rows. When `distil-large-v3.5` was retired (2026-12-08, eight models
  listed) four left too few too: the same measurement scrolled the page at
  every size with a four-row floor (the list stopped at 86 / 102 / 118 px);
  with three it does not scroll and the list keeps 92 / 98 / 116 px, about
  four of its eight rows (166 / 198 / 230 px with all of them), scrolling
  inside itself. So the minimum is three: a short page still shows three
  model rows, enough to see the selected row and its neighbours (test
  `test_a_download_gives_the_list_the_height_it_needs_not_the_page_a_scroll_bar`,
  at all three sizes). **The button row (Refresh, Download
  Selected, Download All Missing, Cancel Downloads, Delete Selected) sits above
  the list** (2026-11-25): the status line, bar and queue line below the list take
  their height from the list, so only the list's lower edge moves and nothing
  clickable does. With the buttons below the list they moved 25-111 px under a
  resting pointer (860 x 960: 788 -> 738 with a four-line error; 40 rows: 849 ->
  802 -> 738; back when the area collapsed). Measured after, in idle, download,
  four-line-error and collapsed states (15 and 40 rows at 860 x 960, 15 rows at
  1600 x 1200): button row at y = 478 / 478 / 448 in every state, the Local
  runtime group at 174 in every state. Arrow keys on a page too short for the list
  also scroll the page to the current row (`_keep_current_model_row_in_the_page`;
  without it the selection moved out of sight at 801 x 400). Tests:
  `test_a_download_gives_the_list_the_height_it_needs_not_the_page_a_scroll_bar`,
  `test_arrow_keys_keep_the_current_model_row_in_view_on_a_short_page`,
  `test_the_download_area_moves_nothing_above_it_from_start_to_finish`. The first
  version (list fixed at all its rows) scrolled the page as soon as a download
  started in a dialog with little spare height: a page scroll bar narrows the
  page and reflows it sideways, which is the movement worth preventing. To
  revert the whole group: `git revert` the commits "fix(settings): size the
  Models tab's group to its content" and its follow-up.

- **`SettingsDialog` is a mixin facade** composed in `settings_dialog.py` from
  `_GeneralTabMixin`, `_AudioTabMixin`, `_LocalModelsMixin`, `_BenchmarkMixin`,
  `_RemoteProvidersMixin`, `_HistoryTabMixin`, `_ImportTabMixin`,
  `_PersistenceMixin` plus `settings_dialog_helpers.py`. Qt `Signal`s stay on
  `SettingsDialog`; mixins use `self` for everything. Public names stay
  patchable as `stt_app.settings_dialog.<name>` (re-exported under
  `__all__`). The five patched externals (`run_benchmark_cases`,
  `_scan_cached_models`, `start_model_download_process`,
  `delete_cached_model`,
  `cleanup_incomplete_model_download`) are called as `_facade().<name>(...)`;
  `_facade()` imports lazily to avoid a cycle.
- **The Transcription tab holds only daily-use settings** (it scrolled at
  1342 px; 654 px at 9 pt now). Capture groups live on Audio
  (`settings_dialog_audio.py`), Hotkeys and Display on Hotkeys && Display
  (`settings_dialog_hotkeys.py`), ONNX Device and "Keep ONNX model loaded" in
  the Models tab's "Local runtime" group, "History Time" in the History tab
  ("Time Zone", whose entry count is an `ElidingLabel`). Widget attribute
  names are unchanged. Build order `_build_general_tab`,
  `_build_hotkeys_tab`, `_build_audio_tab`; the last applies the shared label
  column over `_general_forms`, `_hotkeys_forms` and its own. Eight tabs use
  775 of 840 px at 9 pt (pinned by `tests/test_settings_dialog_general_ux.py`);
  a ninth needs scroll arrows.
- **Tab titles say what the tab is for** (2026-09-20): Transcription, Hotkeys
  && Display, Audio, Models, Providers, History, Import Audio, Benchmark
  ("API Keys" became "Providers" on 2026-10-03: the tab also holds regions,
  Azure's endpoint and the custom endpoint). Module/attribute names keep the
  old ones (`settings_dialog_general.py`, `settings_dialog_remote.py`,
  `_local_tab_index`). Notes point to "the Models tab" / "the Providers tab",
  and every provider's missing-key error says "Settings -> Providers";
  `settings_timing` logs visible titles (`tab=Models`). A test pins the tab
  bar width.
- **The vocabulary note says when the model ignores it** (2026-09-20):
  `config.supports_custom_vocabulary(engine, model)` (from
  `LOCAL_MODEL_RUNTIME`, `CUSTOM_VOCABULARY_ENGINES`) is the one answer,
  pinned by a test that it equals "the constructor received
  `custom_vocabulary`" for every engine and local model. The note is reserved
  (42 px), amber when ignored; the field stays editable.
- **Personal corrections run after completed batch recognition.** The
  Transcription tab edits a draft in `PersonalCorrectionsDialog`. One
  case-sensitive whole phrase per row, Replace requires a target and Remove
  is explicit. Trim outside spaces on input. The editor explains that
  Remove cleans up the adjoining spaces. Preserve unrelated whitespace.
  Never infer deletion from a broken legacy rule. Read existing
  replacements as before and keep the original string on an unchanged edit.
  The v2 list of pairs can express removal and a literal arrow in the source.
  Treat combining marks as parts of words at both boundaries. Match the
  longest eligible rule once, preserve adjacent sentence boundaries and
  clean only punctuation or paired wrappers left by a removal. If an empty
  wrapper directly separated words, restore a space for recognized
  space-delimited scripts. Preserve continuous scripts such as Chinese or Thai.
  A closing quote before a filler between quotations must survive, even when
  it could also serve as an opening quote in a different context.
  The button counts applicable rules through `parse_corrections`. Rules run
  after Settings Save. The vocabulary sent to supporting providers and
  the words delivered during streaming have their own behavior.
- **`_configure_combo_popups` runs after the root layout is built** (before,
  `findChildren` missed most combos). Every combo gets `maxVisibleItems(12)`
  and `ScrollPerPixel`; with defaults a separator left a blank strip of up to
  28 px. Not `setUniformItemSizes(True)` (separator becomes a full row).
- **An Audio-tab value read only while its checkbox is on is disabled while
  off** (Auto-Stop Level, start and completion tone): `toggled` -> `setEnabled`,
  synced once at build (`setChecked(False)` emits nothing). **The
  silence-gate threshold is not linked** (rewritten 2026-12-08; the reader
  the old sentence named, Whisper streaming, is gone): see "Round 41" above
  for its two readers. The reason is on screen (2026-11-24): the Auto-Stop Level hint turns
  into "Used only while auto-stop is on." Each tone picker sits beside its
  checkbox. In the 2026-11-24 layout this reduced the scroll range from 41 px
  at 860x960 and 71 px at 801 px wide to 0 at both sizes. "Keep Recordings"
  joined them on 2026-12-08, with the same reason in its hint. With the new
  speech detection row (2026-12-09), the default-height dialog still had a
  vertical scroll range of 0 px at 9 pt. At 11.25 and 13.5 pt the new ranges
  were 109 and 268 px, versus 73 and 233 px before the row was added. The
  Audio tab had zero horizontal scroll at its minimum width at all three
  font sizes, and the threshold rows stayed in place when toggled.
- **Notes say facts in the neutral grey, problems in red** (2026-11-24): the
  Transcription tab's model note is red only for the `unavailable_reason`
  branch; "Batch mode only ..." (WebGPU) and the Nemotron chunk note are
  information. The Providers tab says in visible text what "Save API Keys"
  stores (keys, endpoints, regions of that tab) and that the other tabs still
  need Save. The Import Audio tab says once, under Language, that service,
  model and language apply to the imported file only; the local engine note
  is hidden, and the tab's content is top-aligned so the note's coming
  and going moves only what lies below it. The benchmark case caption names what Run Benchmark still waits
  for ("choose an audio file", "tick a model").
- **One name for the history limit, one empty state** (2026-11-24): "History
  Limit" ("History limit" until 2026-12-08, see "Round 41") on both History
  surfaces (`HISTORY_LIMIT_LABEL`); an empty list shows
  `HISTORY_EMPTY_TEXT` through `ui_feedback.EmptyListNotice`, a label on the
  view's viewport, not a row or span the refresh logic must know about.
- **Let the view decide where a transcript preview ends** (2026-12-19).
  Both History views and benchmark transcripts share `transcript_preview`.
  Preserve the full text for search, actions and details. The single-line
  preview takes up to 4096 characters after leading whitespace. Qt elides
  to the visible width. The compact settings list uses no horizontal bar.
  In the separate History window Text takes spare width until dragged.
  Releasing the manual width returns it to automatic sizing.
- **Every data table uses `TableColumns`** (2026-12-19). Keep all data
  sections interactive and movable. Only the comparison checkbox stays
  first at a fixed width. The recovery dialog can widen, and includes the
  actual horizontal scrollbar height when it appears so that it cannot
  cover the last visible row. Do not reserve an unused strip.
- **Search both History views against all stored transcript text.** Use
  the loaded history snapshot and compare case-insensitively with Unicode
  normalization. Filtering uses exact entry identity for visible actions,
  including the audio path. Export and Clear history explicitly address the
  full store.
- **Mode is the first row of "Engine && Mode" and filters Engine and Model**
  (2026-11-24): in Streaming, engines and local models that cannot stream
  are hidden (`QListView.setRowHidden`) and disabled (a hidden row is still
  reached by the arrow keys on a closed combo), except the current
  selection, which stays and is flagged in red in the Model row's reserved
  note. Never flip the mode or the model to make a combination valid. The
  Mode hint's two texts (`_MODE_HINTS`) are kept about as long so a switch
  does not change the row height. Rule and reasons:
  `docs/agents/streaming.md`, "In Settings the mode is chosen first".
- **The Mode picker says "Experimental" only where it is true** (2026-11-26):
  `config.streaming_is_experimental(engine, model)` is the one decision (not
  experimental only for local + Nemotron, whose streaming reached its batch
  word error rate on 2026-11-25), `settings_dialog_helpers.mode_label` turns it
  into the picker text and `_update_mode_labels` re-applies it on every engine,
  model or mode change and on populate. Only the text changes; the stored
  value stays `streaming`. The combo is as wide as its form column (673 px in
  the test dialog in both states), so a text change moves nothing.
  Figures: `docs/agents/streaming.md`, "Which streaming is experimental".
- **Model selection is on the Transcription tab; Models only manages.** One
  "Model" row hosts `model_selector_stack`: page 0 `model_combo` +
  `local_model_runtime_warning_label`, page 1 `remote_model_combo` /
  `remote_model_note_label`, flipped by
  `_update_remote_model_selector` via `_update_model_selector_page`. The
  stack's size hint is its largest page, so rows below never shift.
- **Dialog feedback and refresh state**:
  - Transient button captions reserve width for all states (`ui_feedback.py`);
    refreshes preserve selection, current item and scroll (shared helper).
  - Session-stable default size and `QScrollArea` `AdjustIgnored` avoid
    tab-switch jitter. Tab selection changes colour/border, never font weight
    or width. Action rows use explicit spacing.
  - Inline field buttons use `_match_field_button_height`, which sets the
    `inlineFieldButton` property so the base QPushButton QSS box cannot beat
    the fixed height.
  - Transcription, Hotkeys && Display and Audio share one label column
    (applied by `_build_audio_tab`).
  - Save with no effective setting or key change must not emit
    `settings_changed` (it reloads models).
  - The Benchmark tab is the viewing side: header row ("Run Benchmark..." and
    a fixed-height status label) over the History/Results splitter. The run
    side lives only in the non-modal `benchmark_window` (860x880, made taller
    on its first open until ten case rows fit, bounded to the screen; owned
    by the dialog; see `docs/agents/benchmark.md`); `_open_benchmark_window` raises an
    existing one and refreshes its model list. `_set_benchmark_status` feeds
    both status labels. Completed and partial canceled runs save to History
    automatically; Export only shares. faster-whisper results store
    CTranslate2's resolved device, not `auto`.
- **The minimum width is the widest of tab bar and every page (the Benchmark
  page included, a scroll area like the rest since 2026-10-09), measured on the
  tab widget, never on the dialog, never past the screen.** `_pin_content_minimum_width` runs at construction and 0 ms
  after every show and tab switch, only raising the minimum: the Benchmark
  page reported 555 px until painted and 585 after, less since its History
  row lost "Load Selected" on 2026-10-03 (layout caches refresh only
  via a visible parent), and `QTabWidget.minimumSizeHint` covers all pages.
  - A `QScrollArea` reports a fixed 58 px minimum, so
    `_content_minimum_width` adds each page's content minimum plus scrollbar
    and frame, and the tab bar hint: below 771 px at 9 pt the bar hides tabs
    behind scroll arrows, and the tab a note sends the user to may be the
    hidden one. 2026-09-27: dialog minimum 797 px at 9 pt, 907 at 11.25, 1020
    at 13.5; 2026-10-03, with the longer "Providers" title: 801 / 912 / 1026
    (still the tab bar; the Providers page needed 583 / 674 / 757 since the
  fields below the key column were narrowed to it). **2026-11-26: 842 px at
  9 pt, now set by the Providers page** (page minimum 750 px): the four region
  pickers share their provider's row with the key field and all have the
  width of the widest entry (165 px, Deepgram's "Global region (default)"),
  see the Providers entry. At 11.25 pt the Providers page sets it too (923 px,
  the tab bar alone needs 912); at 13.5 pt it is still the tab bar's 1026.
  `test_a_short_dialog_scrolls_the_benchmark_tab_instead_of_squeezing_it`
  asserted "the tab bar's" until the merge and now computes both.
  - The tab widget's pane frame is asked of the style
    (`sizeFromContents(CT_TabWidget)`: 6 px), not derived as the tab widget's
    minimum minus the page stack's. That difference was 6 only while a
    non-scroll page (the Benchmark page) made the stack wide; once every page
    scrolled it read 61 px (the scrolling bar's 133 px minus the stack's 72)
    and pinned the dialog 55 px too wide.
  - It reads `self.tabs.minimumSizeHint()` plus root margins, never the
    dialog hint: a long failed-save message on the root status line once
    pinned 3077 px for the app's life (test: 400-character text on the status
    and engine lines leaves the pin unmoved).
  - It stops at `_available_dialog_size().width()`, lowering a minimum a
    wider screen allowed (`_apply_initial_dialog_size` runs first).
  - The Benchmark test's 740 px budget is a 9 pt number; at other fonts the
    test skips and reports the need. It was 640 px until "Compare (N)..."
    joined the tab's action row as its seventh button (2026-12-08).
  - `_let_wrapped_labels_narrow` (right after `_build_ui`) gives every
    wrapped label a 1 px minimum width, since a wrapped `QLabel` reports its
    longest word (a long path gave 1538 px). The Import path line and the
    `WrappedStatusLabel`s (Models action line, key-storage line,
    connection-test result) carry their text as tooltip. Labels built after
    `_build_ui` are not covered.
- **The Benchmark header's status label and progress bar take the button's
  rendered height**: `_pin_benchmark_header_row_height`, called from
  `_reserve_feedback_button_widths`, because an unpolished
  `open_benchmark_window_button.sizeHint()` is 26 px against 34 rendered.
- **Unsaved changes are tracked by a fingerprint; a close asks** (2026-09-27,
  `settings_dialog_unsaved.py`). It covers every settings input, pending
  remote models and key removals, the custom endpoint's listed models
  (`custom_models`, keyed by name, not `id()`: the tuple is replaced on every
  Refresh), and two History inputs. Save is enabled
  and "Unsaved changes" shows in amber only while it differs from the clean
  state. Close, Esc, title-bar X ask Save / Discard / Cancel; programmatic
  close and quit never ask. Clean state is recorded after `_populate` and
  every successful or no-change save; a key-only save cleans what it saved;
  the History import moving the limit spin box is no edit. It decides only
  prompt and Save button; the save baseline is `_populated_settings`.
  - No slider is an input (scroll bars and combo popups are sliders).
  - A save that writes no settings still moves `_populated_settings`.
  - A busy Discard (`_discard_unsaved_edits_while_busy`) runs
    `_populate_setting_widgets` from `_populated_settings`, since
    `reload_from_store` waits during work; `_populate_views` (connection-test
    target, Import pickers, local inventory views, history lists) runs only
    on a full reload. A restored Model Folder is set with signals blocked, then
    `_on_model_dir_changed` runs.
  - Discarding typed keys refreshes the Import tab's credential note.
- **An inventory scan must not keep the dialog alive** (2026-12-19).
  A Windows stack showed Qt creating a table while a scan worker waited
  for the GIL inside QObject destruction at thread exit. A blocked scan
  retained the Python wrapper after Qt had deleted the window. Create a
  `GuiThreadReporter` on the GUI thread so the worker holds no widget.
  Even an immediate test worker posts its result for a later event pass.
  Use the same ownership rule for new workers. Migrating existing jobs
  with durable results also requires an explicit shutdown delivery path.
  The dialog's final `sendPostedEvents(self)` cannot drain the reporter's
  application-level dispatcher. See [known limitations](known-limitations.md).
- **The dialog persists for the app lifetime**; closing hides it, since it
  owns downloads, benchmarks, imports, scans and checks. Reopening reloads
  settings into the same object (dropping unsaved key edits), deferred while
  dialog-owned work runs. Every hide path, `QDialog.reject()` included,
  hides the benchmark `Qt.Window`s. Shutdown calls `SettingsDialog.shutdown()`
  before the controller's (children canceled, bounded cleanup), then
  `QCoreApplication.sendPostedEvents(self)` on the main thread so a run
  cancelled by quitting is saved (`aboutToQuit` runs after `exec()`). That
  delivery must start and show nothing: `_request_local_model_scan` and
  `_start_local_model_download` refuse after `_shutdown_started`, and
  `_on_update_check_finished` shows no modal then.
  - **Cancel Downloads** signals the worker and changes the status immediately.
    The worker terminates and reaps the child. It removes staged bytes after
    an explicit cancel unless another download waits to resume them. App
    quit discards the queue and joins the worker with a bounded wait, keeping
    staged bytes unless the user already pressed Cancel. The exit of the child
    decides the outcome of one that ended on its own: a worker that exited
    with an error is "failed" and shows its error even when Cancel lands while
    that error text is read (up to 2 s); only a child this worker terminated
    itself counts as "canceled" (`_run_download_worker`, since 2026-12-09, test
    `test_a_worker_that_failed_is_not_reported_as_canceled_by_a_late_cancel`).
  - The terminal Models status can grow to fit a bulk success or failure.
    While progress is active the caption keeps its bounded height.
  - It is built ahead, `main._SETTINGS_PREBUILD_DELAY_MS` (2.5 s) after the
    tray, on the Qt thread: `build_ui` took 2.4-3.3 s in the owner's log
    (0.9 s once), during which a hotkey press, a finished transcription and
    its paste wait. Since 2026-11-24 the prebuild waits, 2.5 s at a time,
    while `controller.has_active_session()` (a recording or its foreground
    transcription). Opening Settings meanwhile still builds at once. The
    tray owns that timer and stops it when Settings shuts down. Building
    tabs over several event-loop turns would remove the pause altogether
    (~3-4 h, every tab mixin's build order).
- **No settings-dialog stylesheet sets `font-size`** (ignores Windows' "Text
  size"); hints use `settings_dialog_helpers.hint_font()` (0.92 of the app
  font).
- **Field hints have explicit ownership**: `_field_with_hint`, 2 px gap,
  10 px row gap; model/language notes reserve two lines so engine
  switches never move fields; delayed paint/prewarm uses dialog-owned
  `QTimer`s.
- **A changing status line is reserved or elided, never left to grow**
  (growing lines moved buttons under the cursor). Exception since 2026-11-24: a
  line below the controls it reports on (the Models tab's status line) takes no
  room while empty (`CollapsingStatusLabel`), because nothing above it moves
  when it appears.
  - Wrapping lines (the Providers tab's shared connection-test line, the
    Run Benchmark window status) use the two-line
    `_reserve_dynamic_hint_height` with the message as tooltip.
  - Non-wrapping lines (Benchmark tab label, the bottom status line) are
    `settings_dialog_helpers.ElidingLabel`: horizontal policy `Ignored`,
    re-elided on resize, `text()` and tooltip keep the full message, shown as
    one line (whitespace folded). The bottom line takes leftover row space
    with stretch 1 (not beside an `addStretch(1)`), right-aligned. Ctrl+C and
    the context-menu Copy go through `copy_message`, yielding the full
    message unless a part is selected.
  - The History tab uses the free part of the management row after Clear
    history for its selectable `ElidingLabel` (2026-12-17). No line below
    the entry buttons is reserved. The splitter keeps the extra space even
    when a long export path or an error is shown.
  - The Retranscribe dialog's status line is such an `ElidingLabel` **in the
    button row**, between Copy result and Retranscribe, with stretch 1
    (2026-12-07). It used to be a reserved fixed-height line of its own above
    the buttons: a blank 24 px strip (16 px label, 8 px spacing at 9 pt) on
    every open. In the row it costs no height, since the row is as tall as its
    buttons, and no button moves whatever the text says. Measured at 9, 11.25
    and 13.5 pt by `test_the_retranscribe_status_line_costs_no_height_and_moves_no_button`.
    Trade-off: the row's free width is what is left of the dialog after three
    buttons, so a long provider error is shortened with an ellipsis (tooltip,
    Ctrl+C and the context menu hold the whole text); the label is
    536 px wide at the 560 px minimum width at 9 pt and at 13.5 pt (measured
    2026-12-08), which holds the dialog's four standard messages ("Transcribing...
    (123s)", "Done. Saved to history as a new entry.", "The audio file is no longer
    available.", "Failed: connection timed out") but not a longer provider error
    (`known-limitations.md`).
  - **`ElidingLabel` and `WrappedStatusLabel` show plain text** (2026-12-08):
    both set `Qt.PlainText` and escape a tooltip that looks like HTML. Left on
    `Qt.AutoText`, a provider error such as `<h1>502 Bad Gateway</h1>` drew a
    heading in the retranscribe status line and `<br>` tags made it taller than
    the buttons beside it. No caller sets rich text. Tests:
    `test_a_provider_error_with_markup_is_shown_as_text_and_moves_nothing`.
- **A widget that appears mid-interaction keeps its space while hidden only
  when its appearance would move something the user is pointing at**
  (`retainSizeWhenHidden`). The Models tab's download bar, queue line and
  status line are below the buttons and no longer keep any (2026-11-24, see
  "The Models tab's group is as tall as its content" at the top).
- **Multi-select lists use ExtendedSelection**, never `MultiSelection`.
  Exception: the Run Benchmark model list has checkboxes and no selection;
  Space toggles; a rebuild keeps check states (first fill all checked, later
  models unchecked). A click anywhere on a row toggles it
  (`_RowToggleListWidget`, 2026-10-03): the delegate toggles only on the
  check indicator, so the list toggles when press and release both lie off
  the indicator rectangle and leaves an on-indicator click to the delegate,
  or it would toggle twice and change nothing.
- **A setting without a widget is a defect waiting for a Save** (2026-10-01).
  `_construct_settings_from_widgets` builds a whole `AppSettings`, so a field
  it does not name takes the dataclass default, differs from the baseline,
  counts as an edit and is written over the stored value: the region and
  Speechmatics/Mistral fields added without UI reset a hand-set
  `"deepgram_region": "eu"` on an untouched Save. Every field is built from
  a widget or carried from `_populated_settings` (`schema_version`,
  `onnx_auto_preferred_devices`); the field guard in
  `tests/test_settings_dialog_connection.py` fails for a new one, and
  `tests/test_settings_dialog_regions.py` pins the round trip.
- **The Providers tab is one compact grid per group** (2026-10-03, UX
  review item 5). Columns: name, key field (the only stretch, minimum
  140 px), Test, Remove, a fixed-width last-test mark, the key-source badge.
  "Cloud providers" holds the thirteen key providers (Meta and OpenRouter
  joined 2026-11-26, then Soniox, and Google Gemini on 2026-12-08; the
  OpenRouter row's tooltip says that audio goes to OpenRouter, which forwards
  it to the model's vendor, and the Gemini row's what Google's terms say about
  the audio per tier). **The Gemini row (2026-12-08), measured on the real
  platform plugin at the 860 x 1010 default** (scratch script of the
  `gemini-engine` agent, not kept), before -> after: dialog minimum width
  842 / 923 / 1026 px at 9 / 11.25 / 13.5 pt, unchanged; page content
  minimum height 817 -> 847, 913 -> 947 and 1006 -> 1044 px; cloud group 453
  -> 483, 513 -> 547, 572 -> 610 px. At 9 pt the page plus chrome needs 978 of
  the 1010 px (948 before), so the tab still shows without a scroll bar; at
  11.25 and 13.5 pt it scrolled before (42 and 166 px) and now scrolls 76 and
  204 px. No horizontal scrolling at the minimum width at any size. **A
  provider's region picker sits in its own row, right of the key field,
  inside the key column** (`_REMOTE_REGION_CHOICES`, each choice's vendor
  guarantee as an item tooltip; since 2026-11-26, it was an indented
  "Region" sub-row under the row before); Azure's endpoint is still an
  indented sub-row.
  **One width rule (2026-10-03): a field in a grid starts and ends where the
  key fields do** -- Azure's endpoint and the custom endpoint's Base URL,
  API Style and Key Command take the key field's column only (they used to
  span to the badge: 622 px against the key field's 342 at the minimum
  width, 9 pt; now 342 / 390 / 447 px at 9 / 11.25 / 13.5 pt, the
  longest placeholder needs 252 / 310 / 372). The API Style combo's minimum
  contents length is 8, not 24, or it would raise the column. The region
  combo is always visible and enabled, so a pick moves nothing; its row
  is key field plus combo, so the key field is narrower than OpenAI's
  (which spans the column) by the combo's width, and the combo ends where
  the column does (`test_every_field_beside_a_provider_label_ends_at_the_key_fields_edge`).
  **One width for the four pickers, and they say what they are**
  (2026-11-26, layout review): `_equalize_region_combo_widths` gives every
  picker the width of the widest, taken from the combos' own size hints (they
  follow the longest entry at the current font), so the key fields of the
  region rows end at one x position and the pickers form a column. Measured
  on the real platform plugin, 9 pt, 860 x 1010 (dialog 860 wide, tab
  without a scroll bar): pickers 150 / 128 / 107 / 144 px (AssemblyAI,
  Deepgram, Speechmatics, Soniox), key fields on those rows ending at
  380 / 402 / 423 / 386 against 542 on rows without a picker (the review's
  figures); after: all four 165 px, all four key fields ending at 367
  against 544. The "Region" caption went with the sub-rows, so each picker
  has an accessible name ("AssemblyAI region", ...) and every entry says
  "region" in one form: Auto region (default), US region only, EU region
  only (AssemblyAI); Global region (default), EU region (Deepgram); EU
  region (default), US region, Australia region (Speechmatics); US region
  (default), EU region, Japan region, India region (Soniox). The claims are
  those of before ("only" stays where AssemblyAI guarantees it); stored
  values did not change. "Automatic region (default)" was tried first and
  made the picker 187 px and the dialog minimum 864 px, above the 860 px
  default, so it is "Auto region (default)". **Dialog minimum: 801 px
  before Soniox, 827 with the first inline pickers, 842 now** (9 pt, page
  minimum 750 px): key field minimum 140 px plus the 165 px picker plus the
  Test, Remove, mark and badge columns. The default 860 x 1010 shows the
  tab without a scroll bar and without clipped text (the longest entry is
  119 px in a 165 px picker). Pinned by
  `test_the_region_pickers_share_one_width_and_the_key_fields_one_right_edge`
  and `test_the_region_pickers_are_named_and_every_entry_says_region`. "Custom
  endpoint (OpenAI-compatible)" holds Base URL, API Style, Key Command and
  the endpoint's own key row; both groups use `_new_provider_grid` and the
  same captions, so their columns line up (a test pins it). Test is enabled
  only with something to test (a typed key, a usable stored key not marked
  for removal, or the custom key command) and no test running; Remove only
  with something to remove; placeholders say "Stored; type a new key to
  replace it" / "API key" / "Removed on Save". The former connection-target
  combo is gone (a row's Test, or "Test All Configured"). The former visible
  hints (region note, Azure endpoint, "status badges") moved into tooltips.
  Measured: content height 1338 -> 818 px at 9 pt (the tab scrolled 219 px,
  now not at all; 1764 -> 1016 px at 13.5 pt). With Meta and OpenRouter the
  content is 877 px (9 pt) against the 829 px viewport of a 960 px dialog, so
  the tab scrolled 48 px and cut the Save API Keys row; **the default dialog
  height is now 1010 px** (`_DEFAULT_SETTINGS_DIALOG_SIZE`, bounded by the
  screen as before; on a screen with under about 1060 px of available height
  the tab scrolls a little; the nine-row version did so below about 950 px).
  Measured on the real platform plugin (not offscreen) on 2026-11-26, 2560 x
  1392 screen, Segoe UI 9 pt: at 960 px content 877 against viewport 829
  (scroll 48 px); at 1010 px content and viewport are both 879 px, no
  scrollbar. Pinned by
  `test_providers_tab_fits_the_default_dialog_height_without_scrolling`.
  **Soniox (2026-11-26) forced the move of the region pickers into the
  provider rows.** With a twelfth row and its picker as a sub-row the page
  would have been about 29 px taller. Measured on the real platform plugin,
  9 pt, 860 x 1010 dialog, viewport 879 px (a script after the session's
  `measure.py` of the lead, not kept): before Soniox, content 879 px, minimum
  hint 877 px, no scroll (cloud group 513 px); Soniox row with its picker
  inline and the other three pickers still sub-rows, content 907 px, scroll range 28 px, scroll bar
  visible (cloud group 543 px); **every picker inline: content 879 px, no
  scroll bar, minimum hint 817 px, 62 px spare** (cloud group 453 px, 90 px
  less). The default stays 1010 px: the 62 px spare would allow about 950
  px on this tab, but the other tabs were not measured at a smaller
  default, so that is a candidate, not a decision.
- **Connection test results persist in `provider_connection_tests.json`**,
  not `settings.json`; restored on open, overwritten only for tested
  providers, cleared when that provider's key is saved or deleted. Each row
  shows its result as a mark (the text in its tooltip); the one shared line
  under the groups (`test_conn_result`, two lines reserved) reports the test
  just run, or -- on opening and after a clear -- the most recent stored
  result, naming the provider. The per-row "Last test" lines it replaced
  reserved two lines each. The summary of a multi-provider test names only
  the failures, by short row titles (`0/12 provider tests passed. Failed:
  AssemblyAI, ...`); the old `Name: Fail | ...` over the long labels needed
  three lines against the two reserved. Twelve failures (the ten above plus
  Meta and OpenRouter) need 42 of 42 px at 9 pt at the minimum width
  (measured 2026-11-26; the 11.25 / 13.5 pt figures were not re-measured).
  Soniox makes it thirteen names; the test of the summary's two reserved
  lines passes with it (its figure in px was not re-measured).
- **One model-list fetch serves the custom endpoint and OpenRouter**
  (2026-11-26). The Transcription tab's Refresh button (`fetch_models_button`,
  worker `_list_models_in_background`, which gets plain data and a
  `GuiThreadReporter`, never the dialog) asks the selected engine's list
  endpoint; the result is
  kept per engine (`custom_models` / `openrouter_models`, `listed_models`) and
  the status note per engine (`_model_list_notes`). OpenRouter's list is
  public, so its Refresh needs no key (`listing_only`). **OpenRouter's model
  note starts with where the audio goes** ("Audio is sent to OpenRouter, which
  forwards it to the vendor of the model you pick.",
  `OPENROUTER_AUDIO_NOTE`, also the first sentence of the Providers row's
  tooltip), so it is read where the engine is chosen and not only on hover
  (2026-11-26, review). It stays inside the note's two reserved lines at the
  minimum width and the row has the height of any other engine's, so nothing
  below it moves and the tab gets no scrollbar (pinned by
  `test_the_openrouter_note_says_where_the_audio_goes`). A Refresh result or
  error replaces the model text but keeps the sentence; a red setup issue
  (no key) replaces everything, as for every engine.
- **Every cloud engine's Model row is editable; Refresh only where the
  vendor lists models** (2026-12-07; rules in `remote-providers.md`, "A
  typed model id" and "Model lists per vendor"). The same fetch path serves
  the roster engines of `config.REMOTE_MODEL_LIST_ENGINES`
  (`_on_roster_models_fetched`, list kept in `_discovered_models`, saved as
  `discovered_models`, in the unsaved-changes fingerprint). Decisions:
  - **The field shows the caption of a listed entry and the id of a typed
    one**; text equal to an entry's caption or id means that entry
    (`_on_model_text_edited`), anything else is a typed id. Inline
    completion is off for roster engines, because it would complete a typed
    id into a caption; the free-text engines keep it (their entries are ids).
  - **Not editable while a fixed streaming model is shown** (AssemblyAI and
    ElevenLabs in Streaming), so the row keeps naming that model.
  - **The note under the row, never a tooltip, carries the state**: a
    Refresh result (until the choice changes), else the typed-id sentence,
    else the engine's description. An engine without a vendor list starts
    its description with "<vendor> publishes no model list; a new model id
    can be typed." in place of a button. To keep the two reserved lines at
    the minimum width, the Azure, Fun-ASR and ElevenLabs descriptions were
    shortened (Fun-ASR no longer names its East-Asian focus, Azure no longer
    says MAI-Transcribe 2 has the most languages) and the typed-id sentence
    drops the key pointer (`test_the_typed_id_note_fits_its_two_lines_at_the_minimum_width`).
  - **A Refresh never selects**: the ids `config.offered_listed_model` lets
    through are added as "(from the vendor's list, not tested with this app
    version)" -- never "new", which the app cannot know -- and the choice
    stays; a failure or an empty answer is red under the row and leaves the
    saved list and the unsaved-changes state untouched. A saved id that the
    stored list still holds keeps that label after a reopen; only an id
    found nowhere is "(not tested with this app version)".
  - When the typed OpenRouter ID has a known successor, show the replacement
    immediately, even after a failed Refresh. Preserve the forwarding notice.
    Show a red failure summary in the same two lines. Keep the full error
    in the tooltip and on the focusable Refresh button (accessible
    description and Shift+F1). Restore the earlier list result when the
    user types another ID.
  - **A list belongs to the key and region used to fetch it** (2026-12-09).
    When either changes, the previous list and its note disappear. A late
    result for the previous configuration is ignored. The normal Refresh
    button becomes available when the request ends. Save API Keys removes
    the previous list from settings. A new list fetched with the new key
    remains available in the dialog and is written by the main Save.
    For a custom endpoint the key command is also part of this comparison.
    A key already saved before a settings write fails still invalidates
    its old list on reopening Settings and on retry. Saving a late Custom
    Refresh preserves a newer URL or key command and its saved list if
    the merge keeps that route and credential. A merge that combines
    routing edits from two writers clears the list for the resulting route.
    A Base URL saved through Save API Keys settles the visible list against
    the saved list for that URL. A list from the earlier URL stays cached
    under its own URL, including after an unrelated Save while that list is
    still cached. A fresh list for the new URL still needs Save. When merging
    concurrent settings edits, write the list and its source URL together.
    Track remote model choices through the same map Save uses. A combo can
    have a current entry even when its edit field still shows no choice.
  - **A typed retired id is named at once**: "'whisper-1' was retired;
    gpt-transcribe will be used instead." replaces the description, because
    Save writes the successor (review of 2026-12-08: it saved silently). The
    successor is named by its id: the picker's caption with its description
    did not read as a name. It fits the two reserved lines at the minimum
    width (same test as the typed-id sentence). A typed id quoted in any note
    is cut to 80 characters and stripped of control characters
    (`config.shown_model_id`).
- **A remote engine that cannot dictate says so on the Transcription tab**
  (2026-10-03, UX review item 6d). `_remote_engine_setup_issue` (remote
  mixin) names the first gap: the custom endpoint's base URL, then the key
  (typed, or stored with a usable source and not marked for removal; a
  plain-text key is usable while the insecure-fallback checkbox is
  **checked, saved or not** -- `_key_source_after_save`, which the
  key-source badge shares, since the store hands the key out only once Save
  has applied the box. The Test button differs on purpose: a test runs now,
  against the store's present state. For the custom endpoint a key command counts, as
  `CustomEndpointTranscriber` requires one of the two), then Azure's
  endpoint (Speechmatics Melia 1 had a region rule until 2026-11-24, now
  removed). `_update_remote_model_note` shows it in red in place of the
  model note, inside the same two reserved lines, so nothing moves; it is
  re-run on an engine/mode/model change, every key-row refresh of the
  selected engine, a region change, and edits of the Azure endpoint, base
  URL and key command.
  Measured at the dialog minimum: the longest warning needs 30 of 40 px at
  9 pt and 45 of 56 px at 13.5 pt.
- **Saves are explicit and failure-safe**: the insecure-storage checkbox is
  pending until Save/Save API Keys; a failed key operation keeps the typed
  value or pending delete and stops unrelated mutations; a provider changed
  before a later failure still emits `provider_keys_changed` and
  `settings_changed` (backends are not transactional). When a store reports
  that a write or delete took effect before cleanup failed, the dialog also
  invalidates that provider's runtime, connection test and model list while
  keeping the failed edit available for retry. A pending fallback choice is
  scoped to credential operations on the saving thread under the store's
  lock. Other threads use the committed mode, and an untouched checkbox in
  a stale dialog uses that mode for any key writes. Keys newly eligible for
  plaintext are staged in memory while the opt-in alone commits, including
  invalidation of model lists affected by newly usable existing keys. The
  remaining settings commit after the staged keys reach storage. A failed
  key write preserves pending edits and never trims history. An unverified
  secure write invalidates the cached runtime even if the opt-in fails.
  A notification after a partial key change preserves the running controller
  and overlay settings when the current settings cannot be read. Either Save
  path publishes the committed fallback mode to the shared credential store.
  New remote leases use that mode even when the settings notification cannot
  reload the file, including when the opt-in commits before a staged key
  fails to publish. Settings are persisted before history is trimmed.
- **Azure and custom endpoint keys use the address shown when saving.** Both
  Save buttons reject a key edit on an untouched endpoint field when another
  dialog has since saved a different destination. Availability metadata uses
  the endpoint the settings merge will keep. A stored key for another address
  gets its own badge and can still be removed. Connection tests and custom
  model listings use an explicitly typed key or a saved key available at the
  widget's address. A legacy raw key is available for the saved address.
- **Custom Key Command belongs with the Base URL.** The configured command
  stays usable at the same normalized destination. To use a command at a
  different destination, enter it again after changing the URL. Re-entry
  requires a change to the command text after trimming surrounding spaces.
  Clear the command to switch to a static key. Test, Test All Configured,
  Refresh, and Import use this rule before starting work. Both Save paths
  check the draft, then reject any concurrent merge that pairs a command with
  a destination from a different configuration. The model-list save test
  checks that a rejected route change preserves the saved list and that
  entering the command for the new URL clears the old list on Save.
- **Error text must be selectable.** One app-wide event filter,
  `dialog_style.install_selectable_message_text`, is the only way to reach
  the `QMessageBox.critical`-style statics; keep it unless every static is
  migrated. Inline labels use `dialog_style.make_label_selectable`. OR the
  flags onto existing ones (keeps `LinksAccessibleByMouse`). The body of
  `make_message_text_selectable` is guarded (runs in an event filter).
- **A reservation is measured, not predicted**: `retranscribe_dialog`
  reserves `heightForWidth` by measuring every candidate through the polished
  label at the width in question; neither `key=len` nor
  `key=horizontalAdvance` orders wrapped height (the latter under-reserved
  15 px for `granite-speech-4.1-2b-nar`). Do not measure before polish.
- **`QLabel.heightForWidth` is floored by `minimumHeight()`** (and the
  argument by `minimumWidth()`), so `_reserve_note_height` clears the floor
  before measuring, or it only ever grows. Any test measuring a reservation
  must remove the previous one first, or it reads it back.
- **A dialog worker thread that will not start rolls back its busy marker**
  (seven `Thread.start()` sites, each catching `_THREAD_START_ERRORS` --
  `RuntimeError` and `MemoryError`, reported through `exception_reason`
  because `str(MemoryError())` is empty; otherwise
  `_background_work_active()` stayed
  true and `reload_from_store()` was deferred forever). Each arm undoes its
  own site and reports the user's own action: connection test and update
  check re-enable controls; the scan routes through
  `_on_local_model_scan_finished` with a non-list payload (pops
  `_local_model_scan_started_at_by_token`, writes its own line, never
  `_set_local_models_action_text`); the benchmark drops its cancel event and
  restores the Details overview; the import calls
  `_finish_import_transcription`; the download queue reuses its crash-arm
  teardown (returns the coordinator's explicit interest).
- **A save checks whether the file would change and applies only the user's
  edits onto it.** The overlay (`overlay_opacity_percent`,
  `overlay_always_on_top`, `language_mode`, `input_device_name`) and
  `history_dialog._persist_limit` (`history_max_items`) write to the store
  while Settings is open. The change check compares with
  `self._settings_store.load_for_edit()`; `_dialog_edits_over_stored` applies only
  fields differing from the baseline onto a fresh load, in both save paths;
  the trim uses the limit actually saved (writing the snapshot back once
  deleted 201 transcripts). A key replacement leaves `AppSettings` (and
  `has_*_key`) unchanged, writes nothing, but emits `provider_keys_changed`.
  **The baseline answers "what did the user change", the file "what is true
  now"; never put one question to the other.** A field that holds one value
  per engine and is changed one engine at a time (`discovered_models`) is
  merged per engine the same way (`_merged_lists`): only the engines whose
  list differs from the baseline replace the stored ones, so a list another
  instance saved for another engine survives (review of 2026-12-08: the
  whole dict went back and overwrote it).
- **Benchmark window sizes and result columns are UI state** (2026-12-09).
  `BenchmarkUIStateStore` writes `benchmark_ui_state.json` independently of
  Settings. Resizing, closing and arranging columns leave the settings
  baseline and unsaved indicator alone. The UI uses defaults when it
  cannot read the file. Verified damage is set aside before saving fresh
  state, and an unreadable file stays in place.
- **That baseline is `_populated_settings`, not `_loaded_settings`** (which
  absorbed merged values, so the next save wrote stale widget values).
  Written only by `_populate`, the History tab's programmatic spin-box move,
  and the end of each save (including no-write saves); the save must
  re-record it or an edit cannot be undone (`tray_middle_click_toggle`
  test). Only `_save` resets `language_mode` to the combo's value when
  recording (the one field `_construct_settings_from_widgets` reads from
  disk); the key-save path must not. `_language_mode_for_save`'s own read is
  masked by the diff (see its docstring). The key path uses one object for
  write and baseline.
- **Finish key-store work and capture widget values before merging**
  (2026-12-09). Save and Save API Keys hold the settings path lock across
  one readable load, the edit merge and any write. The lock does not cover
  the key store, UI updates, or other processes.
- **"Use last recording" starts the Import language from the recording's own**
  (owner decision 2026-10-17: correcting a wrong language is "open Import,
  change the language, transcribe"). `_preselect_recorded_import_language`
  reads `LastRecordingStore.load().language_mode` and, when the selected
  import engine and model offer it (`_import_language_scope`, the one place
  that asks `language_modes_for_selection(engine, model, "batch")` for the
  tab), sets the picker through `_update_import_language_selector(preferred_mode=)`;
  the status line says which language, or that the model does not offer it
  and the choice stands. It does nothing for an archived file (its name
  carries no language), a state without a language, or after the user picked a
  language on this tab: `_import_language_chosen` is set by
  `_on_import_language_changed`, which only the user's own pick reaches
  (the selector blocks its signals), and cleared by `_populate_views`, so a
  reopened dialog is a new visit. It acts at the click only: changing the
  Import service or model afterwards rebuilds the picker as before, from what
  was last used for that pair or the Transcription tab's language. Tests:
  `test_use_last_recording_*` and `test_a_preselected_language_*` in
  `tests/test_settings_dialog_mode.py`.

- **ElevenLabs in Streaming shows only its live model** (2026-11-26): like AssemblyAI the
  engine streams with one fixed model, but the Model row lists that model ("Scribe v3 Live",
  disabled) instead of the stored batch choice, and the note under it says so. The combo's signals
  are blocked while it is rebuilt, so the stored `elevenlabs_model` stays the batch model and the
  Batch view lists `scribe_v3` only (`_elevenlabs_streaming_selected`).
