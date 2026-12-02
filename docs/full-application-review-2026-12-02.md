# Full application review, 2026-12-02

The review starts from `d0b680f`, the source tree after the 0.15.0 release.
It covers the Windows application, the command-line tools, packaging, and
the release workflow. The baseline has 105 tracked files in the application
package, 164 in the tests, 25 in the scripts and two workflow definitions.
The priorities describe the consequence when the
trigger occurs. Timing-dependent P1 findings include genuine loss of audio,
transcripts, clipboard content, settings, or an existing file.

## Confirmed defects addressed

| Priority | Observed failure | Correction and regression evidence |
|---|---|---|
| P1 | A stop replaced the WAV before securing its recording ID. Startup could delete the new audio as a copy of the previous ID, or replace the previous WAV while its metadata was locked. | Pending metadata links the exact audio to its own ID across interruption. Recovery checks the two WAVs and committed metadata before replacing anything. Tests cover failed writes, blocked reads and a stale completion. A WSL probe interrupted the process at five transaction boundaries. |
| P1 | Startup could complete the wrong ID after a read recovered, or complete audio from an out-of-date History backup. A new stop could supersede a previously invisible recording or one whose WAV denied access. | Startup uses a locked identity snapshot, authoritative History reads and keyed completion. Before replacing the slot, the controller preserves unfinished audio even without a current job. |
| P1 | A quiet but nonzero recording promised as kept could disappear at the next stop. A failed manual import of the previous slot had the same outcome after a new capture replaced it. | The unfinished store keeps those bytes with recording ID and language. Tests exercise the next stop and a failed provider call after replacement. |
| P1 | An incomplete remote stream returned its prefix as a successful result. With the default retention, completion could delete the only copy of unsent audio. | The failure carries the partial text. The GUI reports early termination and History links the retained full recording. |
| P1 | Undoing a refused clipboard write or restore could adopt the sequence number of a newer foreign copy and overwrite it. Two equivalent gaps existed on successful capture and restore validation. | Mutations compare the sequence obtained in the same clipboard access as their verification. Tests inject copies between access operations on successful and failed stores. |
| P1 | A transcript whose History write failed could overwrite the previous transcript when the user chose Edit. | Visible text and its saved entry are updated together, including the case where there is no entry. Tests restore History access before invoking Edit. |
| P1 | Audio import used a draft or stale History limit. JSON import could trim existing rows when a dictation filled a slot during the prompt. A future-dated resident entry could exclude a new result that was reported saved. | Ordinary appends read committed retention under the History lock and report whether it kept the result. JSON import fills only the confirmed number of slots available under that lock. |
| P1 | A momentary Settings read failure could turn a one-field edit into a reset of the entire settings file and backup. | Writers require a readable merge base. Overlay actions change one field under the store lock. Tests deny and restore access between operations. |
| P1 | PortAudio could remain uninitialized for the rest of the session after a single failed reinitialization. | The next refresh retries initialization following completed termination. A probe used real PortAudio under WSL and injected the first initialization failure. |
| P1 | Changing the extension after the benchmark file dialog could overwrite a different existing file. | The export checks the actual destination and asks before replacing it. The regression uses a fresh TXT path with a preexisting CSV beside it. |
| P1 | The benchmark CLI started a multi-gigabyte download on Enter or an unrecognized response. | Only an explicit `y` or `yes` starts a download. The test substitutes transfer and checks every choice. |
| P1 | Default HTTP and WebSocket clients could forward an authenticated speech operation to another origin when a service or proxy returned a redirect. | Fixed-host WebSockets refuse redirection or verify the connected origin before audio. Groq disables redirects and automatic upload retries. SDK behavior was inspected directly and transport configuration is tested without service calls. |
| P2 | A retired microphone callback could feed a new physical stream. A callback during attachment could hide backlog, shortening the final WAV. | Physical streams carry their own callback identity. The controller reads the attach clock and backlog together. Forced schedules use the real capture code. |
| P2 | A picker could read a native device pointer during PortAudio termination. The Settings list could stay stale after a delayed refresh. | Native inventory access is serialized without blocking the GUI. Settings refreshes after the worker finishes, keeping a draft selection. |
| P2 | A late stream partial could appear in another dictation and be pasted when that dictation ended empty. | The queued Qt message carries the original session identity and checks it on receipt. |
| P2 | A zero-event paste retry could use a different window. A missing recording window could silently paste into the newly active app, or WM_PASTE could choose the earlier child. | Retry rechecks focus, modifiers and clipboard. A missing target leaves an Insert offer. WM_PASTE refreshes the focused child after foreground restoration. |
| P2 | Pressing Cancel during local stream finalization left the next request waiting for every remaining native decode. | Both local engines check cancellation between native operations. Tests hold native inference and verify that the queued job proceeds after the in-flight call finishes. |
| P2 | Valid MP3 and several other offered formats failed before local ONNX inference. The benchmark could omit their durations. | Local decoding accepts the offered formats through PyAV. Real PCM, MP3, Vorbis, Opus, FLAC, AAC, and float WAV fixtures exercise conversion and preserve the original source path. |
| P2 | Archive retention could remove the just-written file while an older one was in use. A failed startup recovery could already have pruned the old archive and moved the source. | The newest quota stays protected. Startup recovery stages the retained file before writing History and removes the original and prunes only after acceptance. |
| P2 | History and the file picker could change the apparent file underneath an active import. Quit could skip its prompt for a file job or a startup recovery series. | The active selection stays bound to its job. Shutdown counts work through History commit and across a recovery batch. |
| P2 | A History selection referring to the managed WAV could transcribe a later recording after another hotkey press. | The selected ID is checked before reading the managed WAV. Four selection paths are tested with a replacement before Start. |
| P2 | An unrelated Settings save could revert the Overlay language. A late model list could alter another URL, or a stale key test could validate a newly edited configuration. | Save preserves the logical language of the untouched combo. Discovery and test results are attributed to the settings that started them. |
| P2 | Editing a repeated identical History row could modify another row and its pending paste. | The store refuses an ambiguous edit and lets the user resolve it by removing the duplicate. |
| P2 | Several providers accepted an HTTP 200 login page as a successful key test. Azure appended the path after the query instead of before it. | The key tests validate provider-specific response structures. The Azure URL builder preserves the query. A null phrase produces no text. |
| P2 | AssemblyAI could close without notifying the controller. Deepgram could stop before the service acknowledged the final audio. | The app observes an early AssemblyAI close. Deepgram requires final Metadata in response to CloseStream. The pinned clients are exercised with local protocol events. |
| P2 | Fun-ASR offered a Start button for compressed audio that the provider rejects before upload. | Import checks the supported WAV extension and explains the limitation at selection. |
| P2 | An old audio buffer could enter the next dictation if a live stream was canceled, failed, or lost its microphone while connecting. A missing abort wait could allow native decodes to overlap on a cached provider. | The old provider stays reserved until the handshake or audio push and any native abort work finish. An immediate new dictation can use a separate provider. Tests pause and resume the old operations at the affected boundaries. |
| P2 | Local model provisioning could bypass the shared download slot, fail through a directory alias or mistake empty/LFS files for an installed model. A relative path could become a Transformers.js repository ID. Model deletion could race a download or delete a folder that appeared after confirmation. | Load an explicit complete Whisper snapshot, verify ONNX artifacts, and pass an absolute Node path. Cache aliases share a lock. The CLI cleans its target inside the lock. Deletion locks both cache roots and rechecks the confirmed list. |
| P2 | Benchmark CLI could measure DirectML while reporting CPU. Granite Auto forced German. A mean across two devices was attributed to the last device. | Dispatch follows the selected provider and language. Mixed-device timings cannot decide the automatic device. Strict JSON uses null for unavailable values. |
| P2 | A canceled installer download and a retry could remove each other's partial file. | Each attempt owns its temporary file and verifies size and SHA-256 before publication. |
| P2 | A failed tag push blocked a same-version retry. A manual run on a tag could publish. A stale local EXE could be packaged under today's version. | Resume validates the signed tag against the push destination. Publication requires a tag push and a live matching tag. The installer checks a version and hash manifest from the bundle build. |
| P2 | The documented pip-only installation received update instructions for uv. | The app detects how the environment was created and displays a PowerShell command for its interpreter. |
| P3 | A VAD stop queued for a prior capture could stop the next. | The Qt message names the original capture. The receiver checks the object against the active capture. |
| P3 | Soniox progress messages could erase the latest interim transcript. A failed clipboard-owner write could count as a successful read receipt. | Retain interim text on progress-only messages, and count a clipboard read only after the write succeeds. |
| P3 | Older benchmark records with nonfinite times could block exports. A fresh empty result looked like a legacy entry. | Statistics ignore unavailable values, and the transcript view describes that it has no text. |
| P3 | A locked rotated log could stop diagnostics copy even when the current log was readable. | The diagnostics contain every readable part and identify the file that could not be opened. |
| P4 | The background Settings prebuild could survive its tray's shutdown and create a dialog on the next Qt event-loop turn. | The tray owns and cancels its timer. The regression retires one tray and keeps a second active on the same event loop. |

## Findings from the follow-up

| Priority | Observed failure | Correction and regression evidence |
|---|---|---|
| P2 | Periodic bytes could keep an HTTP transcription call waiting past its nominal timeout. | The REST and SDK transports bound the elapsed time for one request. Loopback tests hold connection setup, TLS, upload and response reads at different stages, preserve HTTP errors and confirm that the SDKs send audio once. The existing Fun-ASR batch deadline now applies to incomplete frames after the WebSocket connects. |
| P2 | A Fun-ASR server sending WebSocket pings could keep the app process alive after Quit. The SDK answered them internally while the app waited for the next transcript frame. | The socket guard interrupts the established connection on shutdown and reports the partial transcript. With a 1.55-second batch deadline, a real WebSocket regression had waited the full deadline. It now requires exit within 0.7 seconds of the shutdown request while the pings continue. |
| P2 | The Fun-ASR worker could keep waiting during DNS or the HTTP Upgrade after Quit. The SDK's initial timeout measured socket inactivity. | Start the deadline before the SDK opens a connection. Regressions with the pinned SDK hold the resolver and send a slow Upgrade response, then check the elapsed time and ensure a late connection sends no authorization or task. Up to four daemon workers can still wait for the OS without holding application exit. |
| P2 | An x64 Windows bundle could start ARM64 Node when it needed to load an x64 native add-on. | Runtime selection checks the executable architecture, searches for compatible Node and explains an incompatible explicit override. A native x64 test imports the installed Node modules. The release dry run includes installation and a packaged worker probe on the Windows ARM64 runner. |
| P2 | An audio import could apply personal correction rules before the user saved them, or stop applying saved rules after an unsaved deletion. | Import takes the saved correction rules and keeps the selected import engine, model and language. The regression starts a real import from Settings with a stub recognizer and checks the result and History before and after Save. |
| P3 | A queue refresh could destroy the Cancel or Dismiss button between pressing and releasing it. | Update the existing button when unrelated queue rows change. The Qt regression delivers a press and a release on either side of a queue refresh. |
| P3 | Benchmark export could replace an existing file after its path changed or during confirmation. | Confirm against the actual destination path and check changes to an authorized target. Publish newly created destinations with an atomic no-overwrite operation. |
| P3 | A process on POSIX that ignored termination could remain after its parent and process group were stopped. | Cleanup forces the group to exit and bounds the subprocess wait. A real child that ignores the first signal exercises the failure. |
| P3 | A provider-test status file could lose its valid backup. A legacy credential read could revive a removed key. | Read a valid fallback before writing status. Serialize legacy key migration with removal and updates, and let diagnostics read without migration. |
| P4 | The live diagnostic could report poll interruption after an earlier upload failure. An offline bundled smoke test could trigger a startup update check. | Verify that polling started and actually reported interruption. The diagnostic can skip its extra paid job, and an explicit flag makes the offline startup probe skip the update check. |
| P4 | Windows could report an elapsed connection timeout through a generic `urllib` error when the wait returned just before the monotonic deadline. | Unwrap the timeout consistently. A deterministic test forces the same exception chain with time left on the clock, as observed in the full Windows run. |
| P4 | The first Windows ARM64 release run found both installed architectures and concatenated all Node executable paths as one argument. | Capture the first application found after each runtime setup. A Windows PowerShell probe reproduces the combined invalid path and verifies selection in both PATH orders. |

## Remaining limits

- **Provider verification.** The HomeBase live check used a 7.29-second
  public LibriSpeech fixture. AssemblyAI completed one batch call and one
  streaming session. Groq completed one batch call. The other eleven providers
  lacked a key in Windows Credential Manager. The fixture contains two exact
  copies of its spoken passages. AssemblyAI returned both copies in both
  modes, and Groq returned one. The probe checks completion and non-empty
  text. It does not measure recognition accuracy. An abandoned Fun-ASR
  opening worker can still wait for the SDK's operating system setup and
  closes any late socket before Upgrade. OS certificate checks and
  synchronous local upload reads in HTTP transports can delay timeout
  reporting.
- **P3, Fun-ASR proxy setup.** The SDK reads an HTTP proxy's CONNECT reply
  before handing over the socket. Four outstanding setup workers can
  temporarily exhaust the opening slots while that proxy or the OS is still
  holding them. Each caller can time out or quit. Recovering the slots
  without waiting would require taking over the SDK's connection setup.
- **P3, application focus and clipboard timing.** Win32 foreground checks,
  keystroke delivery and reading the clipboard are separate operations.
  An app can change focus or content during that final interval. A
  successful simulated guard test cannot remove that boundary.
- **P3, microphone identity.** Windows can reorder same-name devices. An
  existing label must not be reassigned to fix a collision with a real
  name. A stable identity would require an explicit settings migration.
- **P3, overwriting an existing export.** The application compares the
  destination's file metadata after confirmation. Another writer can still
  change an existing file between the comparison and its replacement.
- **P3, existing UI friction.** History can reset detail scroll on
  activation. Long model IDs can dominate the History columns. These were
  observed in Qt with an offscreen desktop.
- **P3, environment and maintenance.** Running external model consumers
  can still hold a cache the app does not own. Native ONNX runtime calls
  that never return cannot be safely interrupted from Python.
- **P4, SDK diagnostic.** The pinned AssemblyAI SDK reads the deprecated
  WebSockets `ConnectionClosed.code` property when logging an abnormal
  close. The application still receives the failure. The upstream warning
  remains visible in the integration test.

## Product opportunities

The recurring dictation workflow is mature enough to focus new work on
discoverability and recovery. A voluntary first dictation into an exercise
field would check the actual hotkey, microphone, initial model setup and
insertion path before the user switches applications. The two additions in
this release are full-text, local search in both History views and optional
literal spelling corrections for completed batch results. Corrections can
work with the default local model and do not send a vocabulary to any
provider. The separate custom vocabulary setting remains available to
recognizers that accept it.

The public repository currently has no reuse license. The owner's license
decision is separate from application stability.

## Verification

The Windows desktop clipboard probe reported 25 successful checks and
three skipped checks. It exercised normal paste, WM_PASTE, and Edge with
clipboard restoration. Windows clipboard history did not have enough
free entries for the three Win+V probes. The Windows file-lock diagnostic
exercised actual exclusive handles on History, Settings and the last
recording. Regressions with controlled timing test the narrower
concurrency failures. The follow-up ran the provider transport tests on
native Windows and exercised the live responses described above.
