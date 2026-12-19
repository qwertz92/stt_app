# Learning Log

Project history, decisions, and operational learnings. Referenced by `AGENTS.md` and `docs/agents/`.

## 2026-12-19. Check window ownership and compact layouts on Windows

The model inventory worker captured the dialog even after it closed. A native stack from a stalled run showed Qt waiting while that worker finished. Post the inventory through a weak receiver and parent column timers to their GUI owners. Even a synchronous test worker now delivers its result at the next event loop turn.

Both hosted Windows checks found a model name clipped at 13.5 pt. A wide monitor let the dialog expand beyond the test's requested width. Cap the available space in the compact case and leave room for the model by reducing the default audio width.

## 2026-12-19. Keep development tests off the active Windows desktop

A native Qt run of 8,195 cases took nearly 18 minutes and repeatedly interrupted other work. Windows can give a child process its own desktop without switching the one receiving input. Verify the child desktop before loading pytest, keep the native platform plugin and stream the output while the child runs. A real timeout pilot stopped both the test and its sleeping descendant after seven seconds. Keep independent interactive Windows coverage for releases.

## 2026-12-19. Separate detection from recovery and verify rendered widths

A normal stop below the speech threshold used the same recovery route as a failed capture. That made quiet background noise look like an interrupted job at the next launch. Record a deliberate skip separately, keep possible speech available and resolve only the same recording after import. A path alias back to the managed slot cannot serve as its backup.

On Windows the column hint for a date could fit the text in theory while the visible clock still ended with an ellipsis. Use the actual cell insets, check the rendering across supported font sizes and account for a scrollbar only when it appears. A native stack from a stalled test also showed why each test must dispose of the table windows it creates on the GUI thread before comparison workers start in a later test.

## 2026-12-19. Test model migrations at the point of selection

A replacement persisted correctly but a typed OpenRouter ID left its old
description on screen. Exercise the text edit, list refresh, re-transcription
and next launch separately. A direct provider and an aggregator can offer
different model generations and prices. Keep the aggregator's mapping scoped
to its own catalog.

An interrupted release check previously left a successful report from the
last run. Start the report before checking the clip, the saved routes and
clipboard access. Treat an unwritable destination as an explicit failure.
For an installer upgrade, let Inno Setup rediscover a non-default directory
and verify the installed executable against the portable build.

## 2026-12-18. Count whole sentences separately from word errors

The [local model comparison](agents/local-models-and-downloads.md#german-repetition-comparison)
found both missing copies and extra words. Check a single copy and two
gap lengths against the same source. Count ordered reference matches
before drawing conclusions from transcript length or generalizing a
decoder diagnosis from one model to another.

## 2026-12-18. Check the decoder before blaming transcript assembly

The [Cohere 2B reproduction](agents/local-models-and-downloads.md#cohere-2b-repetition-check)
matched all 121 token IDs across the original weights, the app package and
the upstream PR on one 30.9 s clip. The decoder chose end-of-text after
two of three copies. Blocking that decision also added a fourth sentence
on a correct control. Keep both cases together when evaluating a remedy.

## 2026-12-18. Check transcript parity before comparing inference time

On the Arc A750, the unmodified Transformers.js PR f8caabee matched all
12 corresponding Nano and 2B outputs from the installed package in two
orders. The [GPU retest](agents/upstream-watch.md#arc-a750-retest-on-2026-12-18)
also records memory peaks and clip timings. In a separate 03-2026 reference
run, omitting the app's `max_new_tokens: 1024` yielded only 63 words
instead of 635 on the same 300 s reading. Reject its deceptively low RTF.
Mirror the runner's exact generation options per model, including the
absence of a custom limit for v2. Match the transcript before using a time.

## 2026-12-18. Follow a transcript beyond its first successful save

An append can evict a transcript between completion and paste, including from
an audio import on another thread. Test retention at a limit of one, at
the commit boundary, before queued notifications and before asking to quit.
Clear History has the same pitfall. Rechecking counts alone cannot detect
an intervening append. Compare the rows covered by the confirmation.

The startup recovery list also contains quiet audio skipped by the silence
gate. A file in that list alone does not establish a crash. Explain the
choices, offer discard directly for a single recording and keep an explicit
confirmation. A failed save can leave the words available only for copying.
An archive import can precede both Quit and a newer recording. Resolve
the original Retry and managed copy by ID and bytes after History saves.
Exercise two identical WAVs under different IDs and hold the Qt event
until after the user acts, so a stale Retry never submits the other WAV.

AssemblyAI 1.10.15 can hand a failed send to a reader that has already
exited. Exercise the real SDK writer and reader against a local socket double,
including both thread orders, clean and abnormal closes, and Termination.

## 2026-12-18. Edit corrections as individual rules

A blank replacement was ambiguous in the old multiline editor. A separate
Remove action makes omissions deliberate. Test consecutive fillers beside
punctuation and replacements, the empty-result path and Save versus Cancel.
A new row must scroll into view after Qt updates the scroll range.
Keep both sets of quotes when removing a filler between quoted phrases.
Trimming both sides first made two separate quotes look like an empty pair
and joined the quoted words. Cover straight quotes and both guillemet styles.

## 2026-12-17. Use the existing History toolbar for feedback

The empty two-line status area left 60 px below the last button at 9 pt on
Windows. Moving feedback into the management row leaves just the 12 px
margin and frame. Tests at 9, 11.25 and 13.5 pt check that the splitter
and buttons stay still and Copy preserves the full multiline message.

## 2026-12-12. Verify the recovery copy before releasing the managed slot

Startup treated an existing recovery ID as proof of a successful copy and
could delete the managed WAV, even after Import refused the same conflict.
The next dictation could replace the slot on the same false premise. These
paths now compare the bytes, retaining conflicting or unreadable WAVs under
their original IDs and writing the slot bytes under a free ID suffix. A
failed slot update reuses a previously verified copy. An archive import that
leaves the shared ID out of History can release its managed slot when its
saved audio link still matches the imported snapshot.
Agents and developers: use this as a knowledge base for past issues and solutions.

## 2026-12-12. Share the recovery row when a refused F10 gets a late receipt

F10 could be refused before the unread receipt from the preceding paste
arrived. The refusal offered Insert while the receipt added a separate
queue row for the same whole result. A retry could succeed from either
action and leave the other ready to paste the same text again. The row
now backs the matching offer and an already requested Insert. The tests
cover both retry actions, withdrawal by Clear or Dismiss, and a separate
dictation with identical words whose receipt must keep its own row.

## 2026-12-12. Keep unrelated recovery audio with a conflicting recording ID

An archive import could verify its managed snapshot and find different WAV
bytes under the same ID in the unfinished store. The recovery notice trusted
the import's History ID: it hid that WAV after a gap and deleted it after a
complete result. A mismatch or unreadable WAV now leaves the shared ID out
of History while linking the imported archive audio. Direct Import of the
managed slot asks the user to resolve the unverified recovery copy first.
The Settings regressions check that the other WAV survives a restart and
can be transcribed from the recovery notice.

## 2026-12-12. Preserve an ElevenLabs send failure until the socket starts closing

An in-flight ElevenLabs write could fail independently after a canceled
drain reached its deadline and before socket teardown began. The finalizer
read that failure after teardown but returned cancellation, dropping the
recording from Retry. It now reports failures recorded before the app starts
closing the socket and ignores a write broken by its own close. The fake
socket regressions exercise both orderings without extending the wait.

## 2026-12-12. Keep a recovery row tied to the result that produced it

A background paste could report an unread receipt or a doubtful caret,
then send its recovery text once on an uncertain retry and again through
F10's background fallback. The recovery row now marks its own result and
any results included in the same retry as possibly pasted. The same identity
lets a delayed receipt attach its row to an already requested F10 for a
joined result without a History entry. That retry removes the new row when
it sends, and dismissing the row cancels the pending retry. The regressions
exercise those paths alongside a later dictation with the same words. An
uncertain retry of an earlier stream's suffix also leaves such a later
dictation available if History could not save either result.

## 2026-12-12. Reserve both copies of an archived recording during Import

Startup can offer a recording in the recovery notice while Keep last recording
leaves the same WAV in the managed slot. An archive import using that snapshot
reserved the ID alone, so the notice let the user delete or move the unfinished
WAV during Import and a gap result could recreate it. Import now reserves a
matching unfinished WAV through the History save as well. A gap links the
verified original or creates its own copy if the existing WAV holds different
bytes. The regressions exercise Delete, Keep files and Transcribe with the
archive import paused inside the provider call.

## 2026-12-12. Preserve known failures when a queued streaming finalizer is canceled

The provider records a failure before calling the controller. Cancel could
remove a queued finalizer during that handoff, after the failure was recorded
but before the callback ran. A finalizer that had just started could lose
the same recording. Both paths now promote the audio for Retry even if the
callback had no time to supply the detailed cause. The regression holds
the provider's error callback across Cancel and checks that only one
failure is reported.

## 2026-12-12. Match archive imports before Quit

After a live failure, the Settings file picker can open the new archive
while the managed slot still holds the recording and no unfinished WAV
exists. The old lookup saved the import without the capture's ID, so the
next launch offered the same recording for recovery. Import now checks the
ID and exact bytes against a managed snapshot and transcribes those bytes.
The Settings regression covers the next launch, explicit re-import, a
gap with a replaced archive, changed bytes, an external copy, and a
legacy archive name.

## 2026-12-12. Distinguish a canceled drain from a real send error

A socket write already in flight can still fail after Cancel. Treating every
such exception as a cancellation suppressed the existing ElevenLabs failure
report and Retry. A provider can identify a canceled drain explicitly.
A real failed send still reports its cause and preserves the recording or
an incomplete result. Tests now cover both outcomes across the three socket
senders. The cancellation token separately determines what must survive
when Quit overtakes a finalizer before it can report a known failure.

## 2026-12-12. Remember an uncertain whole-transcript re-paste

An F10 that dispatched its keystroke before failing could still send the
same text on the next press. The rowless fallback now remembers that
outcome for its own result, through the paste wait and after clearing the
warning. Insert after a definite F10 refusal retains the same protection.
A delayed receipt for an earlier send of that result can no
longer offer another attempt. Equal words in a separate dictation still
work, including when History refused both entries.

## 2026-12-12. Protect archived audio opened through a directory alias

Explorer can show an archived WAV under its physical directory while the
archive setting uses a junction. The next recording pruned that WAV after
Import's provider had read it but before a gap result could keep a copy.
Import, live jobs and pruning now resolve paths before comparing them. The
regression runs Stop during an Import through both path spellings and checks
that History still has the gap's audio after the archive limit takes effect.

## 2026-12-12. Retire old receipts after a successful joined retry

When F10 joined multiple doubtful rows, an old unread receipt could
arrive during the joined paste and list one of its parts as missing
again. A successful retry now retires the old receipts attached to the
rows it sent. The new paste has its own receipt for the joined text, and
an older row superseded by unrelated text can still recover on an unread
receipt. The controller regression queues the old receipt from inside
the new clipboard write and checks both outcomes of the new paste.

## 2026-12-12. Identify archived audio after a streaming failure

A live provider failure or a failed audio push during Stop could archive a
WAV before the managed store assigned its ID. Once the app restarted, Import
and the unfinished-recordings notice could transcribe the same capture twice.
Both paths now persist the stopped audio before naming its archive, through
the same code as an ordinary Stop. The regressions drive Use last recording
and the Settings file picker against a real recovery notice and count
submissions to a simulated provider.

## 2026-12-12. Preserve the audio of incomplete archive imports

An archived recording could be the only audio left after a successful
dictation. Importing it with a gap linked the prunable WAV when there was
no matching unfinished recording. At a limit of one, the next Stop removed
the gap transcript's audio. Gap imports now keep a copy outside the count
before linking the row, including files with the older archive name shape.
The regression also checks that complete archive imports still expire and
that files outside the configured archive retain their original link.

## 2026-12-12. Record the first streaming failure before teardown

The provider's Stop can encounter a failure after callback delivery ends.
Storing an error and notifying the UI are separate decisions. Tests pause
teardown after a failed control frame, a sender timeout, an early SDK
termination and a failed finalizer. Cancel, a second dictation and Quit
lost the original audio on every path. All now preserve the failed audio.
A normal cancellation without an earlier failure still leaves no extra WAV.

## 2026-12-12. Retire Insert when a later paste supersedes its doubtful row

F10 recovered a definite refusal and removed an older doubtful row from
the queue, but the overlay's Insert could still send that older text a
second time. Automatic supersession now updates the same offer as Dismiss.
An unread receipt can still recover the transcript if the earlier paste
missed its window. The regression covers both possible receipt outcomes
after the paced F10.

## 2026-12-12. Preserve capture order when retrying a paste

A manual paste that went unread during a later transcription used the
time of the retry for its new warning. If the later transcript also failed
to reach its window, F10 reversed their original capture order. Manual
retries now keep the capture time of the result they send. A joined retry
keeps its parts together and uses the first capture's time. The regressions
cover a shown result, a waiting row and joined waiting rows.

## 2026-12-12. Keep queued window activation out of manual paste targeting

An immediate F10 or Insert now replaces an older held manual request. During
the normal clipboard wait a queued paste can raise its recording window. If
that field is still focused at dispatch, the held request uses the previous
focus. A later user focus change and focus at the end of a streaming hold still
guide the requested paste. The controller tests drive automatic foreground
changes with the real queue and a simulated Windows focus helper.

## 2026-12-12. Keep the overlay's Edit target with the paste it shows

A held F10 could display its original transcript while Edit still selected
the newer result that finished during the wait. Install the requested text
and its History entry together when the paste takes the overlay. A queued
paste with identical words can no longer acquire another result's Done
screen for a late read failure. The regressions cover distinct and equal
texts and the ordering of separate targets inside the paste pace.

## 2026-12-12. Update the visible Insert button when its row is dismissed

Only the status refresh tracked a pending button. Dismissing a first
warning or one displayed with a separate failure could leave a clickable
Insert with no matching text. Track the actual display independently of
the poll, keep a separate error visible and send older whole results first
when their clipboard receipt arrives late.

## 2026-12-12. Apply dismissal before sending a held Insert

Both manual entry points now select the rows still eligible when the
clipboard becomes available. Previously Insert built its text first and
could send a dismissed row. Clear withdraws the matching held Insert.
Dismissing a doubtful row also retires its unread receipt. An earlier
receipt no longer displaces a later Done screen with identical words,
and a joined Insert no longer inherits that screen's Edit target.

## 2026-12-12. Preserve the outcome when a stream is canceled after Stop

The AssemblyAI SDK's immediate disconnect wakes an in-flight graceful Stop
without a Termination frame. Treat the interrupted stop as a cancellation,
preserve usable partial text with its WAV and report an actual provider error
when one was recorded. Once the buffered handoff finished, a provider error
could also be lost if the user canceled a queued finalizer before it could ask
the provider. Preserve its first reported cause for the same session so its
own WAV remains retryable. Regression tests use the installed AssemblyAI SDK
with a synthetic WebSocket and a queued Deepgram finalizer. They cover Cancel,
Quit and the normal Stop paths without contacting either provider.

A streaming service error can arrive during graceful Stop while the socket
or sender still closes. The four remote providers latch a genuine failure
on the session's cancellation object at that point. The finalizer still
owns the notification. Cancel can preserve the WAV if a second dictation
replaces the managed recording and Quit arrives before the worker returns.
The regression holds the AssemblyAI SDK close or a direct provider's sender
across that sequence and checks the WAV on disk, the older Retry and the
ordinary cancellation without an error.

## 2026-12-12. Keep a live ending separate across manual recovery

A combined F10 could place a failed batch between the live words and their
ending. If the joined paste failed again, a History edit could then put the
entire live transcript in place of the suffix. Recover each append alone,
track the original prefix through refusals and check delivery identity even
when no warning could take the overlay. A held F10 now follows its original
entry through edits and late receipts. Clear cannot turn an uncertain retry
into permission to send the entire dictation again.

## 2026-12-12. Report recordings folder failures from History

The History shortcut could raise in its Qt slot when a file occupied the
default archive path. It now reports the failure and points to the Audio
settings. A usable default is still created on request, and a changed
directory is used on the next click. Tests cover both paths and a file
manager that declines the request or raises an error.

## 2026-12-12. Follow the actual live paste even without a History entry

An unread receipt can arrive after F10 was pressed but before it runs.
Bind the request to the new recovery row at once, even if the History save
failed, so dismissing that row cannot cause a whole-transcript fallback.
An edit of just the displayed ending remains an append after the provider
revises the live punctuation. After a successful Insert of a background
offer, Edit follows its History entry even if a previous result read the
same. A joined result does not inherit an unrelated edit target.

## 2026-12-12. Check settings links at the point of fallback

The diagnostic profile check rejected an unavailable settings link but the
JSON reader could treat the same failure moments later as a missing file.
Use the same strict path check during backup selection for the provider
diagnostic. Other JSON stores keep their existing read behavior.

## 2026-12-12. Keep the audio of stashed streaming text

Cancel can leave the controller with usable live text even when the provider
returns none. The cancellation now links its WAV from History before
releasing the request, including a queued finalizer or a Quit while the
worker is still blocked. This keeps an older Retry target intact. If the
provider reports a socket failure while buffered audio is still being
handed over, that failure survives the canceled queue wait and retains
the recording for Retry. Regression tests control the handoff and shutdown
order with synthetic audio.

## 2026-12-12. Keep provider checks on the profile they read

Replacing a reachable profile directory during the route lookup could leave
the same path pointing to different settings. The diagnostic could then
send a clip to the old region. It now reads through the resolved directory
and checks its filesystem identity before accessing the credential manager.
Regression tests replace the directory under the same name and redirect a
symlink or Windows junction to a second readable profile during the read.

## 2026-12-12. Recheck History before changing unfinished audio

The recovery notice can list a linked WAV when a partial History or a stale
backup hides its row. Delete, Keep files and Transcribe now check complete
History at the point they could change the original. A refused change leaves
the original available through Show in folder. A recovery in a fallback
language also retains its WAV outside archive pruning. Tests cover
releasing a primary lock, repairing a partial History, a link created during
transcription, and fallback recovery with archiving enabled. Startup leaves
the archive unopened, so a blocked default archive cannot hide recoverable
recordings or prevent adopting the latest WAV. Settings also resolves the
default without creating it, so the Audio tab can point to a different folder.

## 2026-12-12: Protect retained audio when only the history backup is readable

A locked history primary left the startup notice ignoring readable backup
rows. The notice could offer the only WAV linked by a transcript for deletion
and move the managed recording of a gap transcript out of its slot. The
backup now protects those recordings while automated cleanup by recording ID
awaits a readable primary. Regression tests simulate the primary read lock
for both recovery paths and check that a backup match by ID alone keeps its WAV.

## 2026-12-12. Keep canceled sender drains out of Retry

Cancel during a running WebSocket finalizer can discard queued audio before
the provider has produced any text. A drain interrupted by cancellation saves
any partial text and its WAV. An interruption with no text leaves any earlier
Retry recording in place. The first version waited for the sender to record
the cancellation. A blocked socket write could outlast the drain deadline and
let a timeout replace the Retry target with the canceled recording. The
Deepgram, Soniox and ElevenLabs finalizers now check cancellation at the
unacknowledged drain boundary. A transport error already recorded stays visible.
The same cancellation check covers a preconnect push or connect join that
runs out of time after the job was retired. Simulated sockets keep the writer
blocked through the deadline and exercise Stop, Cancel, Quit, partial text
and a genuine provider error. Separate tests exercise both preconnect waits.

## 2026-12-12. Follow a delayed stream append through the read receipt

A delayed append can report a successful keystroke even when no window
reads it. The controller now follows its receipt and caret verdict. A missed
append keeps its leading space for manual recovery, while Copy and Edit
keep the full entry. An ambiguous send blocks a duplicate F10. Editing uses
the exact original prefix, which can differ from the provider's final case
or punctuation. Tests include a late receipt behind a newer result, edits
on both sides of the receipt, a removed suffix and a short retry.

## 2026-12-12. Keep a paced live tail separate from the whole dictation

An edit could replace a waiting suffix with the whole transcript and paste
the prefix twice. A subsequent F10 could paste just the suffix. The queue
now treats the suffix as an append, independent of whole results even for
the same window. A refused tail uses the streaming Insert offer, including
its leading separator. Saving an edit cannot overwrite an in-flight paste.
The guarded replacement follows the latest edit while an explicit copy
wins. Tests exercise both editors before and after dispatch, F10, refusal,
removed or changed prefixes, and a later batch in the same field.

## 2026-12-12. Keep a waiting Insert tied to its own offer

Insert on a refused streaming tail could wait behind another paste. During
that wait, editing or clearing the row-less offer changed the overlay but
left the old suffix in the scheduled request. The request now follows edits
to its original offer and drops it if that offer is gone. A new offer with
the same text requires its own Insert. The controller tests cover edits that
replace or remove the suffix, Clear, and replacement by a same-text offer.

## 2026-12-12. Carry edits through retained clipboard writes

An overlay edit of a batch transcript during the read window preserved the
original paste but left the old text on the clipboard. The guarded update now
follows a single retained batch paste or the live paste of a retired tail.
The guarded write records its own clipboard sequence so a History edit that
races the timer can update the retained text without replacing another copy.

Manual F10 and Insert now bind a single saved transcript to the clipboard
write of that retry. Editing without a matching write leaves the clipboard
alone, including after a joined retry or a newer explicit Copy. Regression
tests cover a repeat of an already delivered transcript, both retry actions
after a refusal, a same-text Copy during the read window, a Copy after the
window ends, identical text in two distinct history entries, and an edit
of the overlay's entry after a joined F10.

## 2026-12-12. Preserve recordings when the streaming buffer overflows

A provider that caught up before Stop could return text for only the audio it
received. Stop now carries the overflow into the finalize job, reports an
incomplete result and retains the full microphone recording. A service that
returns no text leaves the full recording available for Retry. The regression
test blocks the preconnect flush until the buffer drops a block and verifies
that the following recording completes normally.

## 2026-12-12: Keep recordings before restoring the clipboard or closing the microphone at Quit

Quit used to close the cold or warm microphone before writing completed
transcripts, streaming partials and unfinished recordings. A native close can
outlast the quit watchdog. After Quit is confirmed, the controller seals the
result handoff and stops accepting microphone blocks. It saves text and
buffered WAVs before restoring the clipboard, waiting for Settings or
closing microphone handles. Clipboard restoration can wait for another
program to render clipboard data. Tests check the history and recovery
files when clipboard restoration begins and while the native close is
waiting. They also send a late microphone block during clipboard restoration.
For incomplete results, Quit links the WAV in the unfinished store without
opening the configured archive. The restart test protects the WAV when
History saves the link and offers the tagged WAV when History refuses it.

## 2026-12-12: Recheck release destination and provider routes

An interrupted tag push retried with the first snapshot of the destination
even if `main` or a release tag changed during the audit. It now compares a
fresh snapshot before pushing. The provider diagnostic uses the active
profile's settings backup when the primary is missing or damaged. A locked
primary may have newer routes, so the diagnostic stops before it reads keys
or uploads audio. It also stops if neither saved snapshot is usable. A
leftover legacy profile cannot supply routes for a current profile.
The diagnostic rechecks the selected profile before reading keys. If app
startup moves the legacy directory during lookup or a first save arrives
while both files are being checked, the diagnostic stops before it can
upload to default regions. An unresolved directory or file entry also
stops the check.

An unavailable profile redirect can make both `stat` and `lstat` report
that its descendants are missing. The check now examines the ancestors of
a missing `APPDATA` base before accepting defaults. The CLI regression makes
an existing redirect unavailable and verifies that the check stops before it
reads the credential store.

## 2026-12-12: Match shutdown tests to the observed transport phase

The Windows suite exposed a stale Fun-ASR expectation. A shutdown on
`task-started` now cancels before any audio goes out. A second case checks
interruption after upload and preserves the partial result. The live Node
EOF test on Windows waited the ten-minute inference timeout because
`closeSync(1)` did not deliver EOF. Simulate the reader event on a live
runner, check process retirement and keep the actual descriptor close as a
second POSIX case. The test now bounds each request to eight seconds.

## 2026-12-12: Confirm history retention changes against a complete count

Both history controls could save a lower limit while a partial or locked
history hid the entries that needed a deletion prompt. A later append could
then discard transcripts as soon as the history was restored. Both controls
now check the readable history before saving a reduction and repeat the
check after confirmation in case a job added rows. Raising the limit or
switching to unlimited can still be saved while the history is unavailable.
Startup also protects audio explicitly linked from readable history rows
and keeps a matching gap transcript's last recording in its slot. Automatic
cleanup waits for complete history.

## 2026-12-12: Validate model names in scan results

Blank and unknown names passed the worker output check and could overwrite
the verified inventory with an empty list. The scanner and frozen build
check now reject such a result. A real empty list remains valid and retired
names still reach the Models tab for cleanup.

## 2026-12-12: Clarify release recovery and diagnostic coverage

An interrupted tag push can finish remotely before the operator retries.
After a newer release lands, the retry now confirms an identical remote tag
once its signature, ancestry and metadata are verified. A missing older tag
still fails the version gate. The provider check names a missing Azure or
custom endpoint before testing whether a key is available for that route.
The distribution instructions now account for the manual release workflow's
fresh install on Windows ARM64.

## 2026-12-12. Protect recording links and partially damaged History

An imported History file could make the standalone dialog inspect its audio
path as soon as it selected a row. Imports now retain the transcript metadata
and discard the recording ID and path. Selecting and editing a native entry
still use its recording links.

A History snapshot with one readable transcript also won when other rows
were damaged. The next write could replace both the damaged primary and its
intact backup with a filtered subset. The store now displays the readable
rows from such a snapshot and preserves both files until repair. An intact
backup may be older than the surviving primary rows, so the store avoids
guessing which backup-only rows belong to the current history.

## 2026-12-12: Keep hotkeys working when the warm microphone helper cannot start

A refused warm-open thread stopped settings initialization before the
recording and Cancel hotkeys could register. The controller logs this
failure and lets initialization finish. A hotkey recording can open the
microphone on demand, and a settings reload can retry the warm open.
The regression test forces both thread-start errors and checks hotkey
registration, cold capture, and the later warm open.

## 2026-12-12: Exercise Azure routing with the saved credential policy

Two factory tests passed a settings stub without the legacy credential
check. Both now exercise the real settings policy, including the case of a
missing model. A separate test fails if the factory asks a raw key store for
a credential after the endpoint changes.

## 2026-12-12. Keep a Custom Key Command with its authorized endpoint

Changing the Base URL left the old token helper in the draft. Test and Refresh
could then send its output to that address. The saved static key already had
a destination check. A concurrent settings merge could also form a new route
and command pair from two separate edits. The app now
requires entering the helper again at the new URL, or clearing it to switch
authentication. Both Save paths validate the merged pair against a complete
configuration. Existing profiles keep their command on the same destination.
Tests use synthetic helpers and cover the Settings actions and saved runtime.
Leading or trailing whitespace alone previously approved a command for the
new URL. Approval now follows changes to the trimmed command, so clearing
and re-entering the same helper still works.
The model-list regression now checks the rejected move before entering the
command at the new URL. After the approved save it checks that the old list
was removed.

## 2026-12-12: Drop queued cloud audio after cancel or quit

Cloud sender queues were still live while Cancel saved the microphone
recording and Quit shut down Settings. AssemblyAI also drained its SDK
queue on abort because the adapter requested graceful termination. Give
each remote stream its own cancellation, carry it into normal Stop's
finalizer and publish it before cleanup. Direct socket senders drop their
backlog. The AssemblyAI adapter requests the SDK's public non-graceful
disconnect promptly and keeps graceful termination for normal Stop. The
SDK owns its writer queue and can send until it receives that disconnect.
Fakes cover an in-flight first frame followed by a queued frame at Quit,
Cancel after a normal Stop starts, and both AssemblyAI disconnect paths.
A canceled sender never acknowledges a normal drain. A quit during the
drain keeps partial text with the WAV, and a complete result ready before
Quit still goes to History. The Azure Test button now checks for Quit
before uploading its silent WAV.

## 2026-12-12: Keep Ctrl+V in its selected native field

The foreground HWND stayed the same when focus moved between native fields
during a clipboard transaction. Auto and SendInput could then paste a batch
result into the newer field despite having selected the earlier one. A
non-live paste now snapshots focus after activating its window and uses the
live paste's dispatch and retry guard with that snapshot. Synthetic tests
switch fields at the clipboard settle and after a zero-event SendInput.
They also verify that a field selected before the transaction still takes
the paste.

## 2026-12-12: Keep History attached to the recording that produced it

A finished stream waiting to paste could take the partial of a new stream
that failed. The earlier request wrote both texts under its own recording
ID. Select the pending finalize by active request and connection generation,
and carry that token through teardown. A pending batch result also keeps
its own engine and model if a newer stream fails before it returns. The
regression tests check a socket failure, a push failure during Stop, and
an OpenAI batch result after a Soniox stream fails.

## 2026-12-12: Keep refused tasks out of the next worker's queue

A real thread pool with one refused thread start ran its rejected work
on the following submission. This replayed batch audio after offering
Retry, stopped an already released stream and ran a stale preload. The
controller queues a wrapper that receives the task only when submission
succeeds. The worker waits for that decision before calling the task.
All three lanes now reject the old work while the next job runs normally.
Pending-finalize cancellation tests now wait for the worker to enter its
join, since canceling before it starts intentionally skips that join.

## 2026-12-12: Stop the isolated benchmark's runtime on Ctrl+C

The CLI ended its Python case worker but could leave an active Cohere or
Granite Node process running, holding its model and device until the inference
finished. The worker now waits for its Windows Job or POSIX session before
loading the model. The parent ends that tree before reaping the worker. A
synthetic POSIX subprocess reproduced the surviving child before the fix.
Windows Job assignment and refusal are covered with test doubles.

## 2026-12-12: Check failed microphone startup across the handshake

A runtime test intermittently saw the lease still in use after a capture
construction error. A handshake in progress must keep its lease until it
returns. Hold the handshake deliberately, verify that ownership, then
release it and require both an abort and a free lock within the deadline.

## 2026-12-12. Keep raw provider keys with their original destination

Changing an Azure or custom endpoint without re-entering the key used to
authorize the raw key at the newly saved destination. The first change now
writes the previous destination digest with the route. Dictation, Import,
provider tests, model discovery and release checks respect the binding.
Profiles that keep their original endpoint require no migration write.
A transient Credential Manager read failure also used to let a legacy copy
replace an unseen newer key. A failed read now permits fallback reads while
preventing the migration write. Synthetic cases exercise both Save buttons,
restored fallback access, and a read failure followed by a successful write.

## 2026-12-12: Bound native WAV decoding in the ONNX runner

The native RIFF route bypasses the Python resampler's 8 kHz rate check. A
low sample rate could therefore expand a small file into a large float
buffer. The Node reader now checks the minimum rate and both frame counts
before decoding. It measures the open file before allocating its read buffer
and allows 16 MiB of container overhead on top of the 512 MiB data limit.
Small synthetic WAVs with a stub runtime verify the errors and reuse the
same child for a valid 8 kHz file.

## 2026-12-12: Preserve the recording when a streaming push fails during Stop

If the provider rejects a chunk while Stop collects delayed microphone
audio, the failure can reach the Qt queue while Stop is still running. Stop
used to see only an abort flag and discard the provider's error. It now
passes the cause and the WAV from Stop through the normal streaming failure
path, preserving Retry even if the managed write fails. Any queued partial
uses the WAV's own recording identity and archive path. The synthetic test
queues the failure from a callback thread during Stop and checks the message,
the History link and the WAV and id delivered by Retry.

## 2026-12-12: Identify startup failures before logging is available

A profile with restricted write access could produce either an uncaught
directory creation error or an "already running" message and a successful
exit. Startup now shows the affected location and exits with an error.
The normal second-launch path stays informational.

## 2026-12-12: Distinguish an empty inventory and keep CLI measurement local

The model scan treated a nonempty response containing only invalid elements
as a verified empty cache. The shared reader now rejects that response,
preserving the previous inventory and failing the frozen scan check. A valid
empty list and the valid entries of a mixed response are still usable.

The cached-only benchmark CLI could reach the Hub if a Whisper tokenizer
vanished after the snapshot check. The CLI now sets and restores the Hub's
offline flag around a measurement. Model inventory can import the Hub first,
so the environment alone cannot set the flag at that point. Optional metadata
checks and explicitly confirmed model downloads happen outside this scope.
The regression exercises Tokenizers' actual Hub call with a synthetic callback
and verifies restoration on success and failure, without network access.

## 2026-12-12: Preserve completed batch text at the quit handoff

A batch worker could finish transcribing before Quit while diagnostics or
runtime cleanup still held the result, or while its signal waited for Qt.
Quit kept the recording as unfinished even though its transcript was ready.
Batch and streaming now publish ready text through the same cutoff. Quit
saves the result under the job's recording ID, preserves audio if History
refuses the write, and retires a successful retry's matching audio. Synthetic
workers exercised cleanup, queued and delivered signals, both Cancel
orderings, a refused write, and a result after the cutoff.

## 2026-12-12: Preserve the clipboard and recheck native paste controls

A failed initial clipboard open during capture or write reached the automatic
copy fallback. If the other program released the clipboard by then, the fallback
overwrote the contents even though the paste had been refused. The busy paste
now leaves the transcript in the Insert offer. An explicit Copy can write it
once the clipboard is available again.

WM_PASTE sends directly to the selected child, so a foreground check alone
cannot catch a switch between two fields in the same window. The focused native
child is checked again at dispatch, including Auto's WM_PASTE fallback. A field
change refuses the paste and preserves the Insert offer. Live focus checks use
native handles, which some applications share between different fields.

## 2026-12-12: Keep streaming audio that arrives at the watchdog deadline

The first-callback watchdog can time out while the PortAudio callback
is already delivering its first block. The streaming branch aborted the
provider and only saved that late WAV when recording archival was enabled.
It now uses the existing streaming failure path, which aborts the provider,
preserves the capture for Retry, and marks the recording by its own id.
With no audio, the older failure still belongs to the tray's Retry and the
watchdog error offers no Retry. The synthetic timeout test reproduces the
handoff with a nonzero WAV and checks which WAV an explicit Retry submits.
The normal Stop publishes its stopping capture before clearing the active
capture. A synthetic callback during the handoff now reaches the provider
once, like every block the capture keeps until it closes.

Clicking the tray's Retry while the app was recording and had no failed
audio replaced Listening with Error while capture continued. The refusal
uses `show_overlay_error`, which routes it to the tray during the session.

## 2026-12-12: Retire streaming audio before cleanup

Quitting during clipboard cleanup let a later microphone frame reach the
provider. Quitting or canceling during recording cleanup also let a released
preconnect worker forward the rest of its buffer. The capture and flush check
retirement at the audio handoff. A finalizer waiting for a successful
handshake checks again before its provider stop so it cannot start draining
after Cancel or Quit. Tests hold the live or stopped session at these
boundaries using synthetic audio and a fake provider.
The entry point publishes transcription shutdown before removing the tray
icon or waiting for Settings workers. Opening the quit question still lets
transcription run while the user decides or waits.

## 2026-12-12: Keep custom and Azure credentials with their request destination

Either Settings Save could publish a replacement static key before writing
the new endpoint. A delayed or overlapping job could also still hold the
previous endpoint after a successful save. Across both providers and both
buttons, 12 synthetic checks reproduced creation of a client for the previous
destination after changing the key. Both factory paths now read a versioned
credential against the job's endpoint, and an already leased client keeps
its original pairing. The same rule applies to connection tests and custom
model listings. Synthetic checks exercise a refused settings write, staged
fallback, a fresh credential store, and edits from a stale Settings window.

## 2026-12-12: Use the committed credential storage mode for new jobs

After either Save button committed plaintext fallback opt-out, a locked
settings file could prevent the controller from reloading it. The credential
store already refused the fallback key, but a new job could still get the
client cached under the earlier mode. The remote lease checks the shared
store's committed mode revision when matching the cache. Comparing the mode
alone was insufficient: a mode change between the check and the factory's
key read could leave a client built under a brief opt-in cached under the
disabled setting. A committed opt-in can also affect the cache when
publishing a staged key later fails. Synthetic tests exercise both buttons,
the failed settings write, the local cache, and overlap with a job that
already holds a lease.

Settings backup refresh is best-effort. An opt-out could therefore succeed
with an opted-in backup still on disk, and startup would use that backup
when a scanner held the primary or the primary disappeared. Both Save
buttons now use the protected publish already required for history
deletions when they disable fallback. Tests simulate backup and primary
failures, recover with a fresh credential store, and check that a refused
commit preserves unrelated settings and the only usable copy.

## 2026-12-12: Preserve history edits and protect import and export

A transcript edit now retires stale backups like a deletion, so recovery
cannot restore text removed by the user. The import reader turns excessive
JSON nesting into the existing Import failed warning. The export writer
rejects the managed history paths after resolution, preventing an export from
overwriting the store or its backup with an earlier snapshot.

## 2026-12-12: Retain the right dictation across device and session changes

- A live whole-session hypothesis can retract a repeated phrase. Inferring
  a rolling window from an overlap inserted withdrawn words. Only the stable
  prefix of consecutive hypotheses advances live typing.
- A canceled finalizer preserves text without replacing a newer Copy, Edit
  or re-paste target. A completed result or the last partial can still be
  waiting in the Qt queue, so the worker publishes it before signalling.
  Cancel, provider error and an empty finalize also rescue that partial before
  its token is retired. A provider failure that closed the microphone now
  re-arms a deferred device refresh, including a refusal published after it
  closed.
- Quit and finalizer failure could both overwrite the partial sealed at
  Cancel with an older Qt delivery. The handoff now moves the text to the
  job's terminal fallback and clears the older snapshot. A completed final
  still takes precedence and gets one history entry.
- Clipboard verification can fail after a successful write. The restore must
  retry without repeating a paste. A failed Copy needs the snapshot from the
  same clipboard opening, and SendInput needs the selected top-level window
  as well as the caret child used by WM_PASTE.
- A focus change between foreground and caret reads can pair the selected
  window with a child of another window on the same GUI thread. WM_PASTE and
  Auto's fallback now verify the child's root just before sending.
- A live partial could paste into a different edit field under the same
  top-level window if focus changed during the clipboard wait. The final
  dispatch and zero-event retries now check the recording's focus and caret.
- Refusing a paste into a non-text control in the app's own window also
  refuses the copy-on-error fallback. The transcript stays in History and
  the failed insertion offer without replacing the user's clipboard.
- A failed explicit Copy can be followed by a rich-text copy with the same
  plain text. Its restore uses the sequence verified inside the original write,
  both on the timer and when a later paste takes over.
- Match each hotkey message against the active chord. Until Explorer accepts
  version four, handle the tray icon's legacy mouse releases.
- A warm default microphone can be active and stale at the same time. Invalidate
  it on notification, before Qt's refresh debounce. Cancel during the start
  event drain belongs to that start. Nonfinite samples count as silence.

## 2026-12-12: Preserve work across storage and runtime failures

- Losing both settings copies applied the default history limit at the next
  dictation, deleting two entries from a 501-entry history. The recovered
  limit is unlimited when an append at the default would delete an entry or
  history cannot be read. This also covers an explicit malformed limit
  without a recoverable setting. A subsequent finite reduction still asks
  for confirmation. An in-process read of the atomic history snapshot avoids
  taking its lock while the settings lock is held.
- A simultaneous launch could finish moving the legacy profile while the
  first launch was about to rename it. The failed rename now checks the
  current folder again so both launches find the same instance lock.
- A migration could also finish after that recheck. A failed rename no longer
  recreates the legacy directory. Startup checks the current folder again
  after trying the legacy lock, and reports a failed log open before exiting.
- An ambiguous send kept the transcript but dropped the pending receipt pace.
  Its released clipboard offer now keeps the full unread window for the next
  queued paste without scheduling a restore.
- Streaming now holds the next partial or final tail behind its own ambiguous
  live paste. With Keep transcript enabled, finalization also waits before
  replacing an outstanding Ctrl+V append with the full text. A newer clipboard
  write, including a copy of identical text, wins over that scheduled write.
  Native-call fakes reproduced the early overwrite and exercise finalization
  both with a tail and after the full dictation already went out live.
- Explicit history deletion must retire the old backup before publishing the
  new history. This includes deletions confirmed when reducing the history
  limit. An empty settings object must not override unlimited retention.
- A background audio import could apply the saved lower limit before the
  dialog trimmed, then leave deleted transcripts in a backup it could not
  refresh. An append to a history already over its committed limit now retires
  that backup before publishing. If retirement is blocked, the original
  history stays intact and the user can copy the completed transcript from
  the failure message. Appends at the existing limit still accept a failed
  backup refresh.
- A readable settings file can have a damaged limit, too. With 501 entries,
  a null limit over an unlimited backup lost two entries on the next
  dictation. Recover the limit from the backup under its schema and retain
  the other settings from the primary. A temporary backup read error used
  to trigger the same loss. Leave both settings files intact and bypass
  trimming until the limit can be recovered. Treat decoder nesting errors
  as damaged JSON so the normal recovery path can continue.
- Stage new plaintext credentials until consent is persisted. A failed key
  publication leaves unrelated edits pending. Invalidate clients after an
  uncertain keyring mutation and keep running settings on a failed reload.
- Check cancellation at the last upload boundary, including after a token
  refresh and between Fun-ASR frames. Report filtered partial replies as errors.
- A cancel during SDK connection setup could still send the recording.
  AssemblyAI and Groq now check again before the first body chunk at the
  HTTPX transport. AssemblyAI still completes jobs whose upload began.
- A failed native load may leave a graph with no disposable handle. Advance
  to the next device only after that child exits. The stdout reader can still
  hold its last reply afterwards. Only accelerated inference resets the GPU
  retry budget. The vendored Cohere decoder cache patch remains in place.
- The vendored generation loop disposes its GPU cache after successful
  generation. A throw in a later decoder step bypasses that code, and model
  disposal releases only the sessions. Each attempted device now has its
  own process. A Node stub keeps a simulated output alive after releasing
  the model and exercises fallback for Nano and 2B.
- A failed decoder could wait for the whole request timeout on a pending
  release promise. Limit asynchronous cleanup so the parent can retire
  that process and use the remaining budget for fallback.
- A device retry reopened the package lock inside a running request. Keep
  the package presence while handing over to the next child and account
  for the startup time of rejected devices as well as the successful one.
- A native crash bypassed the runner's failure reply and the parent never
  reached the next device. An opt-in announcement gives the parent the
  runner's actual device and whether it has a successor. The parent advances
  only after a confirmed abnormal exit with no awaited reply. Synthetic Node
  children cover crashes while loading and transcribing, a pinned device and
  a live runner that closed its output.
- Even a check immediately before a REST call left the connection setup
  window open. All eleven REST engines now check again before handing the
  audio body to the socket. A transport double cancels during the handshake
  and checks that only headers can have left the process.
- Quit during the handshake still let a dictation and an import send their
  audio. The shared batch upload check now sees the shutdown signal before
  unfinished-recording saves and job cancellation, including on the file
  paths without a dictation job. Existing uploads and job waits keep their
  provider-specific shutdown behavior.
- The GUI benchmark stays offline after inventory. The frozen check reports
  missing device cases separately and requires a completed worker protocol.
- The frozen check now uses another cached model from the same runtime
  when its preferred model is absent. The app and frozen check share the
  scan result reader, which distinguishes a valid empty cache from a
  malformed worker result. The regressions use synthetic inventories.
- The import tests caught an incomplete Node state double after the fallback
  change. They now exercise the real state around the simulated pipe. A host
  proxy also changed the HTTP deadline tests' request paths when a lowercase
  override took precedence over the test's uppercase setting.

## 2026-12-12: Bind a release to the metadata checked before publication

- A second writer could change a version file during the local gates and get
  the extra edit into the release. A concurrent amend could also change the
  candidate tree without changing its parent. The release now prepares the
  bump and lock in isolation, compares the candidate's tree with its original
  base and the prepared metadata, and verifies the signature of the tag object
  for that exact commit before pushing it.
- An editor could replace a version file between the check and the write
  while installing or rolling back the bump. Preparing, testing and
  committing in a temporary detached Git worktree leaves the operator's
  files in place even when a save lands at publication or cleanup. After a
  metadata bump reaches remote `main`, the operator fetches and fast-forwards
  the clean checkout before retrying a tag push.
- A lockfile edit after the retry's clean-check could pass an audit for a
  different tree. A retry now verifies metadata and audits the signed commit
  in a detached worktree. Git's UTF-8 path is decoded explicitly so an
  accented Windows temporary path can pass the worktree identity check.
- After an interrupted tag push, updating main could bring in an unrelated
  follow-up commit. Retry accepts a verified signed ancestor and still
  tests its own metadata and lockfile. An ordinary release continues to
  require the exact checked commit.
- The GitHub workflow's tag comparison is a point-in-time check. Server
  rules must prevent tag moves and deletions to protect the interval before
  publication.

## 2026-12-09: Cohere Transcribe 2 and Nano join the local roster

- Both pinned q4 exports use the existing Node.js runner. The 2B inventory
  requires its second encoder data shard. Auto omits the language argument,
  and the pipeline uses the export's verbatim style and per-part token limit.
- Both models ran on WebGPU and CPU through the app and restarted after a
  canceled request. In the 318.6-second repeated-clip test, Nano preserved
  all 705 normalized words. 2B omitted five complete German repetitions.
- The model-switch review found that Settings showed Auto while the runtime
  received a remembered unsupported language. The controller now runs the
  displayed Auto choice without overwriting the preference. Direct explicit
  language arguments still validate before loading.
- Cohere Transcribe 03-2026 stays selectable with its existing saved choices.

## 2026-12-09: A temporary Transformers.js package for Cohere Transcribe 2

- Backported the new recognition class onto 4.3.2 and kept ONNX Runtime 1.29.0.
  npm resolves the vendored tarball relative to its staged manifest, so the
  source updater copies the archive in with the manifest and lock.
- Eight interleaved WebGPU blocks for Cohere 03-2026 showed warm median
  differences of +2.39% and -1.66% on the owner and public German clips.
  Every compared transcript matched. The first-pass timings varied more.
- The lead's own measurement on natural speech found what the short clips hid:
  300 s took 37 s with Nano and 165 s with 2B (13 s with 03-2026), and the same
  60 s clip was four to five times slower afterwards. The v2 decoders return the
  encoder cache in full at every step and the library dropped those GPU buffers
  unfreed, 15 to 31 GB for five minutes of speech. A small patch in the
  vendored build frees them: 11 s and 21 s, nothing slower afterwards, all
  transcripts unchanged. Lesson: a speed check of a new runtime needs one long
  recording and a repeat of the first clip after it, not only short clips.
- The full suite on merged `main` found two places the branch's focused runs had
  not reached: `docs/models.md`'s offline clone list lacked both repositories, and
  the Run Benchmark layout test counted eight local models (at ten, the model list
  asks for 822 px before the case table grows, so the test now measures at 900 and
  1100 px). The second Gemini 4 Neon review found no P1 or P2; a benchmark run from
  the command line with a language Cohere 2 lacks reports that case as failed with
  the reason, which is intended (the window offers only Auto, German and English).

## 2026-12-09: Round 43 fixes recorded defects

- A ModelScope file now has a deadline (300 s plus its remaining bytes at 50 kB/s) and the body
  is read with `read1`: `read(1 MiB)` waits for all of it, so a host that drips one byte per
  second never let the planned between-reads check run. A real local server dripping a byte per
  0.25 s was ended in under 2 s against a 0.6 s test deadline, the partial kept for the resume.
- A reply that writes the key HTML-escaped (`&amp;`, `&quot;`) is now hidden like the JSON
  form. A key under eight characters stays unhidden on purpose: the app tells users of a server
  without authentication to type `none`, and hiding that word as a word broke
  `test_a_short_placeholder_key_is_not_scrubbed` ("none of the backends answered").
- The custom endpoint's model-list errors no longer chain the raw error (`from None`). A full
  cache drive at the final rename asks for free space instead of a closed program. A Gemini
  text block without text no longer hides the text of its neighbours: the error names it. A
  download worker that failed is shown as failed, not canceled, when Cancel lands while its
  error text is read.
- The review of these fixes (Gemini 4 Neon) found no P1 or P2 and four smaller points, fixed
  the same day: a host that answers a resume with the whole file (HTTP 200) kept the time
  budget of the rest, so a 2 GB file with 1 MB missing would have been cut off after 320 s on
  every run (`_transfer_budget_s`); the key is now also hidden with `&#39;`, `&apos;` or only
  `"` escaped; the transport-error test passed without its fix, because the scrubbed message
  already dropped the cause (its new "Invalid header" case does not); and a worker that
  exits inside the 0.1 s Cancel wait is no longer stopped and called canceled.
- Left recorded, with reasons in `known-limitations.md`: the damaged-weight-file check (needs a
  record of the verified files at install and touches `local_webgpu_asr.py`), the model lists
  saved by older builds (a filter at load would read as an unsaved edit; the saved connection
  status needed no change, a test now pins it) and the native file dialog under the overlay (the
  change is small, but a real foreground window cannot be forced reliably on a shared desktop).

## 2026-12-09: A canceled load-path download keeps its finished staged files

- The re-read of the cancel fix found that `_remove_canceled_partials` discarded finished
  Hugging Face files too. A load-path download is also ended by a settings change, so saving any
  setting during such a download deleted them and the next attempt started from zero. It now
  removes partial files only; the Models tab's Cancel Downloads, the tray's preload cancel and
  Ctrl+C in `scripts/download_model.py` or `scripts/benchmark_local.py` still discard everything
  unpublished.

## 2026-12-09: Follow-up fixes from the Round 42 review

- Cancel Downloads now counts finished Hub staging files with partial files
  and removes both. The Windows tests measured 230 of 1,230 bytes removed
  before the fix in each layout, then all 1,230 bytes. Quit keeps the files.
  Windows junctions are skipped during both file cleanup and directory pruning.
  A Settings change that ends a preload keeps finished staged files for retry.
- Save API Keys settles the Custom model list for the saved Base URL. The
  Settings change indicator reads the model choice Save uses, even if the
  combo has a current entry while its edit field is blank. Saving an unrelated
  setting preserves the cached list for its original URL. A merge writes
  the model IDs and source URL together to keep them scoped correctly.
- Both Custom transcription styles now redact the first token after a 401
  refresh. The same token tracking serves model listing and remains scoped
  to one transcription, including its audio parts. A chat refusal part
  and a failed refresh's stderr are redacted before shortening their text.

## 2026-12-09: Keep provider results and Settings saves scoped to their inputs

- Provider Test output can echo a credential even in a nominal success.
  Redact successes and failures before publishing the result, and discard
  model IDs that contain any credential used by the listing request.
- The overlay's pin edit was lost when written during key storage. Assemble
  the widget edits first, then read and merge under the settings path lock.
  A Refresh result also needs its request's credential and region before it
  can update the model choices.
- Loading a Gemini profile in v0.16.0 rewrote the engine to `local`, which
  remained selected after reopening in the current version. The Windows
  distribution guide describes backing up and restoring the settings file.

## 2026-12-09: Preserve local model download reasons and resumable files

- The parent reads a tagged worker error message, preserving each source's
  reason in the Models tooltip, log, preload overlay and Whisper batch failure.
  The preload reads cancellation state separately from error text. If Hugging
  Face reports a transport error and leaves a wrong file, both reasons appear.
- Cancel Downloads signals the worker and leaves process termination to that
  thread. Normal quit retains staged bytes for retry, including when a preload
  owns the download. The overlay and Models tab both use the same reported
  byte counts and reserve 100% for publication.
- Shared download preparation sweeps only the selected layout's orphaned Hub
  partials. Whisper discovery skips the manual import's staging directories.
  At 13.5 pt and 1,026 px dialog width, bulk success uses the 96 px it needs
  instead of the previous 58 px. The row of buttons stays in place.

## 2026-12-09: Settle the Compare grid before the window opens

- The hidden 636 px viewport selected three or four rows even when the
  1080 px viewport shown to the reader needed two. In the loaded Windows
  test sequence, the timer that corrected the layout ran 62–63 ms after
  the show event. The pane now lays out the final rows during that event.
- At 1520x860 the tested 2, 4, 6 and 8 transcripts always filled equal
  rows, and all 12 font and transcript-count combinations showed more
  full lines than at either 1100x720 or 1520x720. Wrapping and synchronized
  scrolling tests now set their own 1100x720 geometry.
- A benchmark exception with no message became a success when its empty
  text crossed the worker boundary. Cases now preserve the exception
  type and keep effective values empty when no run was recorded. A
  stalled CPU counter is also bounded at the first and last collection.
- Corrupt benchmark UI preferences used to disable all future saves.
  They are quarantined. A failed column write stays pending through the
  next save or window close.

## 2026-12-09: Cohere Transcribe 2 runs on the owner's GPU before Transformers.js supports it

- The official `onnx-community` exports of Cohere Transcribe 2 and 2 Nano were run with the head of
  huggingface/transformers.js#1995 built locally: both load and transcribe on the Arc A750 (WebGPU)
  and on CPU with the app's onnxruntime-node 1.29.0. On a 28.6 s German clip the Nano needed 0.83 to
  1.01 s, the 2B model 1.90 to 2.80 s and the shipped 03-2026 0.95 to 1.58 s of compute.
- No own ONNX conversion is needed; what is missing is a released Transformers.js with the model
  class. The figures and the integration notes are in `docs/agents/upstream-watch.md`.

## 2026-12-09: Make benchmark transcript comparison checkboxes readable and usable in groups

- The Windows item delegate drew a low-contrast check indicator inside the
  Model cell, and missing transcripts had no indicator. The Transcripts
  table now draws a distinct check and an inactive dash in a dedicated
  column. Its header and row shortcuts use the same check states, and a
  batch adds newly checked runs to Compare in table order.
- The transcript geometry test at 13.5 pt twice stalled in Qt's event wait
  while the dialog was scanning installed models on a worker thread. The
  test supplies a fixed local inventory and still checks the same window,
  table and button rectangles on the Windows desktop.

## 2026-12-09: Remember benchmark window sizes and column arrangement

- When the font is enlarged, the results table's content-sized columns
  need more room. At 13.5 pt the original 900x700 results window clipped
  150 px of the sample results table horizontally. The 1100x870 default
  fits it. With six transcripts, the 1100x720 Compare window needed 40 px
  of horizontal scrolling at 9 pt and 400 px at 13.5 pt. The new
  1520x720 window needed none. These measurements used the Windows Qt
  style and the available size of a 1920x1080 display with a 48 px taskbar.
- Window sizes and the last results-column arrangement now live in their
  own JSON file. Fit-checking the restored normal size also guards restored
  maximization when reopening on a smaller screen. Reset removes the
  arrangement immediately, including any pending save from a header drag.
- Qt's layout hint can exceed a dialog's explicit minimum. The results
  window can be resized to 560x400, so the restore uses that explicit
  minimum too. Comparison treats a whitespace-only historical transcript
  as empty in both the check column and the preview.
- On Qt shutdown the results panel can receive its final hide event
  after Qt destroys the pending-save timer. Flush checks that the timer
  still exists before asking if a save is pending.

## 2026-12-09: Compare transcripts wraps columns and computes missing pairs off the Qt thread

- The word format at the editor cursor survived a render and could color all
  the plain text in a later render. Reset the format before inserting plain
  text, and explain dotted baseline marks in the legend.
- The Compare window distributes ticked runs evenly across rows at the
  viewport's width. Pending pairs show plain text while a daemon thread
  computes the differences. The view checks the text pair and mode before
  painting a result.
- Review caught three behaviors while reading or copying. A completed
  comparison now preserves selected text, changes to the status leave the
  view in place, and reflow keeps the last scroll share even if Qt adjusts
  the scrollbar range later. A refused worker start shows a failure in
  its column.
- A PageDown in a plain text editor can change its scrollbar range before
  reporting the new value. The editor reports scroll movement from a key
  press directly, so the pending range restore uses the newer position.

## 2026-12-09: Timing checks under Windows load

- The Models delete-feedback test supplied a synchronous inventory fake but
  waited up to 15 s for the deferred tab timer. It now prepares the downloaded
  row through an explicit refresh. The tab-selection test waits for the
  deferred refresh and scan to finish, then checks one call and the rendered
  model. Download queue, cancellation and paint-log checks wait for delivery
  of their result.
- The custom key-command timeout included the start of cmd.exe and two Python
  processes in its 6 s budget. An empty heartbeat could also result from
  truncating the file just before Windows ended the writer. Both timeout tests
  now allow up to 15 s to observe a complete heartbeat and then measure the
  real 2 s pipe wait with a 12 s wall-clock ceiling. The children can hold the
  pipes for 60 s, and Windows checks the grandchild's process handle for exit.
- The HTTP suite had reported the expected timeout after 4.328 s against a
  1.3 s wall-clock assertion. The shared loopback fixture now takes at least
  12.6 s to finish the drip. The request budget is 2 s and the ceiling is 8 s.
  The header and body cases measure the request first and then wait for the
  server to report which prefix it sent. A 2.5 s pause after the send reproduced
  a false failure when the test checked the confirmation immediately. Asking
  for the slow body instead of the slow headers now fails the header test.

## 2026-12-09: Auto-stop and model speech detection are independent

- The Audio tab formerly used `vad_enabled` both to end a dictation after
  700 ms of silence and to turn on Whisper's or Nemotron's speech detection.
  Switching auto-stop also evicted an already loaded instance of either
  runtime. The checkbox for skipping silent stretches now has its own setting
  and only this setting changes the runtime identity. Auto-stop still owns
  its threshold and uses the same pause length.
- An older settings file starts the new option at its saved auto-stop value.
  Both options start off on a fresh install. A new settings file leaves the
  old reader with the auto-stop value it knows, and its normal saves preserve
  the new key. The benchmark still uses its own checkbox.
- The first caption, "Auto-Stop Threshold", widened the label column shared
  with the Transcription tab. At a dialog width of 842 px, the vocabulary
  note needed 45 px of height and had 40 px. "Auto-Stop Level" fits the shared
  column. Its hint explains how the threshold affects quiet speech.

## 2026-12-09: All local model downloads verify pinned bytes

- Whisper large-v3 and large-v3-turbo, Cohere Transcribe and Nemotron 3.5 now
  pin the Hugging Face revisions that shipped the measured files. The tables
  exclude README and Git attributes, as the runtimes do not use them.
- Both sources publish through the same file replacement code. Hugging Face
  stages files away from runtime filenames and shares verified files with the
  mirror fallback. A complete folder from a previous version still loads
  through the existing inventory checks.
- The owner's new ModelScope TurboCTC copy lists all seven files with the
  pinned sizes and hashes. All eight models now have a matching listing on
  at least one mirror host.
- The Models tab uses the sum of the pinned sizes throughout the download.
  Its starting figure counts verified completed files. It tracks incoming
  bytes separately from the transfer rate. A source change can pause the
  displayed percentage while the new transfer catches up.
- The Hub can seed a staged download with a corrupt legacy cache file.
  Staged downloads use a private Hub cache to avoid repeating that failure.
  An error publishing verified mirror files retains the preceding attempts.

## 2026-12-09: Benchmark graphics capacity and hybrid CPU counts

- On the Intel Arc A750, DXGI returned 8,491,368,448 dedicated bytes. The
  adapter's Windows driver registry key returned 8,589,934,592 bytes in
  `HardwareInformation.qwMemorySize`, the installed 8 GiB. Keep that value
  when the driver provides it and use DXGI for shared memory (15.8 GB on
  this machine). The new rows also carry the driver version and date.
- Windows' processor records identify efficiency classes directly. The
  AMD Ryzen 5 7600X returned six cores of one class and 12 threads. A
  synthetic hybrid CPU now displays both class counts and the thread
  total, with the same details in the copied text and exports.
- The review reproduced a topology query holding benchmark startup for the
  full 1.25 s of an injected stall. CPU topology and DXGI now each give up
  waiting after 1 s. The CPU and GPU queries use separate locks so one
  stalled query cannot suppress either the other query or the benchmark.

## 2026-12-09: `AGENTS.md` was longer than Codex reads

- Codex loads at most 32,768 bytes of a project's `AGENTS.md` and says so only in
  a start-up event ("Loaded only 32768 of 37272 bytes ... under the 32768-byte
  project instruction budget"), seen on 2026-12-09 in a `codex exec` run. The file
  was 37,272 bytes, so every Codex session had worked without its last 4.5 KB: the
  end of "Engines", all of "Tests" and "Known limitations".
- Moved out, the rule and a pointer kept in `AGENTS.md`: the upstream bugs and the
  awaited Cohere Transcribe 2 support with their measurements
  (`docs/agents/upstream-watch.md`, new), the per-engine facts
  (`docs/agents/remote-providers.md`, "Engine quick reference") and the history of
  the doubled `-q` (`docs/agents/testing.md`). 30,795 bytes now.
- `tests/test_agents_md_budget.py` fails when the file, counted with CRLF line
  endings, passes the limit again.

## 2026-12-08: An unreachable Hugging Face no longer raises, and a stub hid it

- huggingface_hub 2.6.0 (since the 2026-12-07 dependency refresh) returns a
  non-empty `local_dir`, or the hub-cache snapshot `refs/main` names, as it
  is when it cannot reach the Hub and no cached listing says the folder is
  incomplete; 1.33.0 did that only for a branch revision and raised for a
  pinned commit. The app's ModelScope fallback ran only on a raised error,
  so a folder holding kept `.ms-part` partials ended in "downloaded
  incompletely" with no ModelScope host asked, and a Whisper snapshot with
  only `config.json` was returned as a finished download. Found by a crash
  probe whose blocked hub was the real one; reproduced with `hubgate.py`
  (real 2.6.0, `huggingface.co` refused). Both paths now check the returned
  folder with the inventory's own test and fall back as after an error.
- Every fallback test used a hub stub that raised, so the suite stayed
  green through the upgrade. A stub of a third-party function has to cover
  each way the real one reports the failure, and a dependency upgrade is a
  reason to re-read the branch the stub stands in for.

## 2026-12-08: ModelScope final review: undoing a publication survives its own failure

- The repair of a killed publication put the files back one after the
  other: a new file to its `.ms-part` name, then its set-aside copy to its
  name, file by file. A crash, or a rename that failed (logged and skipped),
  between two files left restored old files beside a new one that still had
  its set-aside copy; the next repair saw every set-aside name filled, took
  the publication for finished and deleted the old copy, so old and new
  files stood side by side for good (external review, trigger A). The
  roll-back in `_publish_all` had the same flaw once a new file refused to
  leave and its set-aside copy then could not return onto it either (a file
  held open, trigger B). Both now use one undo in two phases: every new file
  leaves first, and only when none is left does any old file return; a new
  file that cannot leave stops the undo, and the next repair continues it.
  `PublishBlocked` no longer says the installed files were not changed when
  the undo could not put every file back.
- Measured with real processes against the local fake mirror (an old
  install of 7 files lacking `NOTICE`, 8 verified files staged; Hugging Face
  blocked; the last run with no host answering). Publication killed at each
  of its renames, then the repair killed or failed once at each of its
  renames, then one more repair: 182 cases, old and new files side by side
  in 23 on 79271b7 and in none after the change. Publication failing at
  each rename on a held file, its roll-back killed, failed once or held at
  each of its own renames, then a repair: 315 cases, 28 mixed (and 28 new
  files lost, to be fetched again) on 79271b7, none of either after.
- The final reviewer's fuzz of the publication and its repair found nothing,
  and its five P4 items were settled: a refused override now shows nothing
  of its value (`urlsplit`'s host of a refused value can be a user name or
  hold a line separator); the rule says a non-ASCII host is written as
  punycode; a set-aside copy left by an earlier publication is deleted
  before a new one sets anything aside, or the new one is blocked; the
  Whisper switched-off text points to `docs/models.md` like the ONNX one;
  a roll-back that could not finish behind a model listed as installed is
  recorded in `known-limitations.md`.
- The lead's re-check of that settlement found two follow-ups in the new
  guard. Old files with the Windows read-only attribute (imports keep it)
  are set aside by a rename but their deletion fails with WinError 5, which
  was only logged until the guard made every later download of that model
  stop at `PublishBlocked`; every deletion of a set-aside copy now clears
  the attribute and tries once more. And the guard deleted copies one by
  one before it blocked at one whose name was empty, so after a pinned-table
  change the repair missed part of an unfinished publication; it now looks
  at all of them before it deletes any. A file attribute is a way for a
  deletion to fail that no fault injection at `unlink` reproduces: probe it
  on the real file system.
- The final reviewer's re-read found that guard on the ModelScope path only.
  A repair whose undo stopped at a failed rename returned nothing, so the
  download went on to Hugging Face, which wrote the new `config.json` and
  was cut; the next repair put the old weights back beside it and left no
  `.ms-old`, so an unreachable Hub accepted the mixed folder. The repair now
  reports the set-aside copy whose name is still empty, and the download
  stops before any source is asked (`UndoUnfinished`); a stale copy beside
  its file blocks nothing. A guard placed inside one source's code protects
  only that source: a state that every writer into the folder must respect
  belongs before the first of them.
- A 206 that starts at the byte asked for and ends short of the last one is
  now a refused resume (one fetch from byte 0 on the same copy), not a wrong
  file: it used to delete a good partial and fail the copy.
- A crash probe seeded at the start of a step cannot show what a crash
  inside the undo of that step leaves. Break every rename of the undo too,
  with a kill, a single failure and a file held open (a failure that sticks
  to its file is what Windows produces, and the old roll-back survived the
  single failure but not the held file).
- An override endpoint is checked character by character now, not only by
  what `urlsplit` makes of it: `urlsplit` accepts a space and non-ASCII and
  silently drops a tab, CR or LF, so a check of its parts passed an endpoint
  that `http.client` then refused with an error quoting the path. Validate
  the string that will be sent, not the parsed view of it.
- A file of size 0 was "already complete" before anything was written, and
  the verification then raised `FileNotFoundError`, which no caller treats
  as a failed copy. It is now created empty and verified. Making 0 a valid
  size meant a missing size could no longer default to 0: an edge-case fix
  can turn a harmless default into a wrong install, so check every place
  that produces the value the fix now trusts.
- A lengthless answer cut by a network error kept its partial even for a
  file nothing hash-checks, although a lengthless answer that ended cleanly
  short was already deleted for exactly that reason. It is deleted in that
  one case now. When a rule rests on "nothing can vouch for these bytes",
  apply it to every way the same bytes can end, not only the first found.

## 2026-12-08: final review (another model family): seven small findings, all reproduced

- Seven hypotheses of an external read-only review, each written as a test that failed first.
  Gemini returned "" for a completed reply that carried an `error` object and dropped the
  object's message from a `failed` one. `key_redactor` knew only the key as stored, not the
  form a proxy echoes after trimming header whitespace. Gemini and the model list chained
  their redacted error `from` the raw `HTTPError`, so `logger.exception` printed the
  server's status phrase with the key; a refused redirect showed a percent-encoded key.
  Refresh blamed the key for a proxy's 401/403 page. `is_html_page` missed a page that
  opens with a comment. A CPU clock sampler stuck in `PdhCollectQueryData` was raced by
  `end` and `close`. `_power_plan_name` read a wide string from a 1-byte buffer.
- The review said to bring the chaining in line with the other providers; they do not
  differ: every REST engine chains `from exc`. A first fix put `from None` on two modules
  and left a split convention. The cause was one place: `open_request` rebuilt the
  `HTTPError` with the server's reason phrase. It now sets the standard phrase of the
  status, which closes the exposure for every engine while the log keeps its frames.
  Fix the source of the text, not each reader of it. A malformed status line reached
  the log the same way through `http.client.BadStatusLine(line)` and `UnknownProtocol`;
  `open_request` now hands out the same classes with fixed text.
- The finding that a failed collection advanced the clock timestamp was true only for a
  collection that took no sample; an unusable value still moves the counter's interval. The
  fix needed the source to tell the two apart (a raise against `None`), not a flag in the
  monitor. Read a reviewer's one-line "should not advance" against what the library does.
- A test of a race needs the stuck party to be real: the stuck-sampler test blocks the
  fake counter on an event and counts calls, which failed on the old code with a measured
  reading instead of an unmeasured one.
- A reviewer of the fixes found five more small things. Raising the replacement error
  inside the `except` that caught the raw one leaves the raw error as `__context__`
  (hidden from a printed traceback by `from None`, still reachable by code and by a
  deadline check that raises first): build it in the handler, raise it after. An
  abandoned sampler can still return later: check at the point of writing that the
  source collected on is still the monitor's. An `error` member without text was still
  silence. One web-page sentence blamed the network for a vendor's own 5xx outage page; it
  is now one helper with a 4xx and a 5xx wording.
- The final reviewer's re-read found two more. A Gemini answer the parser did not understand
  (a step that is no object, a string where `content` should be a list) was skipped and
  read as silence, and an error with only a numeric code and no `steps` showed only "no
  'steps' field". A refused redirect's URL showed a key encoded twice or written into the
  host. Skipping what a parser does not know is right for new types and wrong for a
  shape that breaks the schema; a decode that runs once is not a decode: run it to a
  fixed point with a bound and treat a text that never settles as hidden.
- The new "unreadable answer" error dropped text found beside the unreadable step, while the
  two older error branches of the same function name it. A new raise in a parser that
  already collected text needs the same "received before the failure" suffix as its
  neighbours: read the branches beside the one you add.

## 2026-12-08: the final review of the download progress code

- Two findings of a reader from another model family, each reproduced with
  numbers before a change. (1) After "progress unknown" (Hugging Face gave up,
  a ModelScope copy takes over) the worker could still write Hugging Face's last
  sample: the armed timer of the previous fix, a hook thread that had taken its
  sample before the mark, and the final `flush()` each did. The reporter now
  retires at the mark and writes under its lock. The timer that publishes a
  held-back sample was the new path: every new asynchronous path needs the
  question "what does it write after the state it belongs to has ended".
  (2) Four sub-items of one finding: a step longer than the 5 s window lost its
  gap with the evicted sample (0.0 B/s for the last second of every 6 s step),
  a series started at a source switch used the poll's time instead of the
  count's, bytes served from Xet's chunk cache were counted as transferred, and
  `true` read as one byte. Fixed. Not changed: the percentage that can fall
  (once without a baseline, repeatedly when a download re-fetches bytes the
  baseline already counts; no normal flow reaches either, figures in the area
  file). A second read of the fixes found that the first reading of a model
  started its rate series without the downloader's figures, so the second
  reading was taken for a source switch (fixed). Real downloads of the 78 MB
  faster-whisper `tiny` on huggingface-hub 2.6.0 through the app's worker: see
  the area file.

## 2026-12-08: ModelScope third review: a resume a host cannot serve starts over

- Keeping the partial whenever a resume was answered wrongly (a 206 for
  another range, one without a readable range, a 416) left a download stuck
  for good when a host always answers that way: every run asked both copies,
  wrote nothing and promised a resume. Such an answer now means this copy
  cannot resume the file, and the same copy sends it once from byte 0,
  inside the existing bound of two fetches per file per copy, which the
  fetch loop now reads instead of only the docs.
- Five mechanisms of the second round (the repair of a killed publication,
  putting back files already moved in, the set-aside step, the "resumes"
  sentence only when a partial remains, a blocked publication ending the
  attempt) had no test that failed without them; the reviewer's mutants all
  passed. Each now has one. Write the test that a mutant of the mechanism
  fails, not only the one the bug report describes.
- The repair of a killed publication ran only when a ModelScope copy got as
  far as fetching; it now runs first in every download of a pinned model,
  under the download slot and before any request, whatever the source.
  Moving it earlier exposed a flaw the old place hid: the repair deleted the
  set-aside copy of every file already replaced, which was harmless while a
  publication followed at once, but a run in which no host answered then
  left old and new files side by side (the reviewer's `pubprobe`). An
  unfinished publication is now undone as a whole. Moving a step changes
  what runs after it: rerun the probes that cover the step's neighbours.
- `urlsplit` raises for `https://[x` and reading `.port` for a port that is
  not a number; both now refuse the override like any other non-URL instead
  of leaking a bare `ValueError` or the port into a text. Error texts lose a
  detail's closing full stop where the sentence goes on, and the resume
  sentence names the files it keeps.
- Reading the repair once more before the merge showed a case no probe had
  seeded: an old install that lacks one file. The repair puts set-aside
  files back and cannot know that a file without a set-aside copy is new,
  so after a crash it stayed beside the restored old ones. New files at
  names the folder lacked now move in last. A crash probe seeded only with
  a complete old install cannot show this; seed the incomplete one too.

## 2026-12-08: ModelScope second review: a cut is a short read, and a failed copy moves on

- The first fix round broke resume for every mirrored model. Python 3.12's
  `HTTPResponse.read(amt)` returns b"" without raising when the connection
  closes mid-body after a Content-Length (a FIN; over TLS an RST too, since
  `ssl` suppresses ragged EOFs), so a cut looked like a short wrong file and
  its partial was deleted. The unit test passed because its fake raised
  `IncompleteRead`, which `http.client` does not do here. Now the bytes
  received are compared with what the answer announced; the fake behaves
  like the real class, and one test runs over a real local socket.
- "An interruption stops the search" (my decision in the first round) was
  refuted: a modelscope.cn whose weights answer 403/429 or redirect to a
  blocked CDN host stranded the user for good with a good copy on
  modelscope.ai never asked. The lead decided instead: for a hash-checked
  model any failure of a copy moves on and keeps what arrived, because every
  copy must hold the same bytes and the hash decides. Bounded at two
  requests per file per copy.
- A refused override echoed `user:token@` into the text and the log; labels
  are now the host name only. Two texts named hosts that were never asked;
  they now come from the attempt records. Publication sets old files aside
  first and rolls back, so a file held open fails cleanly with nothing
  changed and the next run publishes without fetching.

## 2026-12-08: ModelScope review fixes: modelscope.ai only for hash-checked models

- The first version asked modelscope.ai for every model after a miss on
  modelscope.cn. For Whisper, Cohere and Nemotron the app has no hash table,
  whoever creates a repository under an upstream name on `.ai` (Systran,
  nvidia, CohereLabs; none of those repositories exists there today) could
  have served them. `modelscope_endpoints(
  hash_checked=)` now decides alone: pinned models ask `.cn` then `.ai`, the
  rest `.cn` only, even when `.cn` errors, answers 429 or times out; the user's
  `STT_APP_MODELSCOPE_ENDPOINT` is still asked for everything.
- A pinned copy that passed the listing but failed the hash ended the search;
  the next copy (the owner's on `.ai`) was never tried. `install_verified_copy`
  now discards the failed candidate's partials and tries the next, and the
  error names every copy and why it failed.
- `http.client.IncompleteRead` and `BadStatusLine` are not `OSError`, so they
  escaped the host-failure catch and ended the lookup; they now count as a
  host that could not be reached. The texts tell "could not be reached" from
  "does not exist", name a refused override instead of saying it "was asked",
  and name `STT_APP_DISABLE_MODELSCOPE` instead of blaming the hosts.
- A file that ended short kept its `.ms-part`, and the next attempt resumed
  from the wrong bytes. A size or hash failure now deletes it; only an
  interrupted transfer keeps it for resuming, and a resumed file whose hash
  fails is fetched once more from byte 0.
- Found by the reviewer's mutation `ignore_listed_size`, which passed all 65
  tests: no test noticed when the listed-size check was gone. One now does.
- Recorded, not built: no overall deadline on a mirror transfer, and the
  unpinned models' trust in modelscope.cn's checksum
  (`docs/agents/known-limitations.md`).

## 2026-12-08: ModelScope fallback asks modelscope.ai too, and pinned models are hash-checked

- ModelScope runs two sites with separate accounts and catalogues. The owner's
  copies of Parakeet v3 and Fluid Speech Pro exist on modelscope.ai only, and
  the app asked modelscope.cn alone, so a blocked network got "no mirror" for
  both. The fallback now asks `.cn`, then `.ai` (for pinned models only since
  the review fixes above); a 404 is a normal miss. The
  host that served the files is named in the log, the error, the status line
  ("Hugging Face failed, downloading from modelscope.ai", through a new
  `mirror` worker event) and the finished line ("Downloaded: X (from host)").
- A pinned model used to skip the mirror entirely, because a mirror serves a
  name, not a commit. It now takes a copy only when every downloaded file's
  locally computed SHA-256 equals `config.PINNED_MODEL_FILES` (generated from
  the Hub by `scripts/pinned_model_files.py`); the files stay at `.ms-part`
  names until all matched. The hash ModelScope's listing reports is used only
  to pass a copy over, never to accept one. Parakeet v3 was pinned for this
  (head `8f23f0c`, unchanged since 2026-02-17).
- Found while comparing copies file by file: the owner's copies replace
  README.md (the upstream one is kept as README.upstream.md), ModelScope
  rewrites `.gitattributes` on every repository, and the owner's Parakeet copy
  lacks `nemo128.onnx`, which onnx-asr never reads (it ships its own). All
  three left the pinned layouts' file lists, on the Hub path too, so both
  paths install the same files.
- Verified 2026-12-08: the listings of Parakeet (`.ai`), Fluid (`.cn` and
  `.ai`) and Granite 5.0 2B (`.cn`) match the table file for file; TurboCTC is
  on neither site, so it stays in `MODELS_WITHOUT_MODELSCOPE_MIRROR`. One real
  download of Parakeet through the download worker with Hugging Face refused
  (`HF_ENDPOINT` at a closed port): modelscope.ai served it in 68 s for
  670 MB including the hashing, the four files equalled the table (checked
  again with `sha256sum`), the inventory found the folder, and no `.ms-part`
  was left. Hashing the 652 MB encoder took 0.72 s from a warm file cache.
- A test that stubbed only `repo_available` reached the real modelscope.cn
  once Granite 5.0 2B became a pinned model (the pinned path lists files
  instead), and installed its 1.73 GB copy into the test's temp folder: every
  file passed the hash check, an unplanned second end-to-end proof. The test
  now stubs both lookups, and `tests/test_unmirrored_models.py` fails any
  test that reaches `modelscope_mirror._open`. The suite's
  `STT_APP_DISABLE_MODELSCOPE=1` does not protect a test that switches the
  fallback back on.

## 2026-12-08: a test file that passed and still ended with a crash code

- `tests/test_benchmark_results_ux.py`, run alone, printed `46 passed` and
  ended with exit code 0xC0000409 (sometimes 0xC0000005). The full suite
  exited 0, so nothing showed it until a package author ran the file by
  itself. Two separate causes, both in the tests:
  - Parentless `BenchmarkResultsWindow`s that a test closed and left to the
    garbage collector. Deleting them as the app does (`deleteLater` and
    processing the deferred deletes) ended it; the same run on the commit
    that introduced the window crashed too, so the comparison window was not
    the cause. What exactly Qt does wrong at exit was not isolated.
  - Four tests built a widget without creating the `QApplication` and relied
    on an earlier test having done so. Alone, each ended with 0xC0000409 and
    no output: Qt's fatal "QWidget: Must construct a QApplication before a
    QWidget" calls `abort()`, and the message reaches the console only with
    `QT_LOGGING_TO_CONSOLE=1`. A session fixture now creates the application
    before the first test.
- The app itself was checked for both: it keeps one application for its
  lifetime, parents every results window to the Settings dialog and deletes
  it with `deleteLater` (`_forget_benchmark_results_window`).
- Bisecting needed `-o addopts=""`: `pyproject.toml` already passes `-q`, and
  `--collect-only -q` on top of it is `-qq`, which lists files, not tests.
- Rules: `docs/agents/testing.md` (`_qt_application`, and the rule on
  parentless windows).

## 2026-12-08: benchmark transcripts compared side by side

- The brief assumed a word-difference figure and a reference text already
  existed. Neither did: the Transcripts tab only compared each run with run
  1 by exact string equality, and a run stores no reference. The comparison
  therefore has its own normalisation (`transcript_diff.py`), and the
  baseline is always one of the ticked runs.
- A first timing of `SequenceMatcher(autojunk=False)` on 5,000 words looked
  like minutes; it had been waiting for the shared test lock. Measured
  directly it was 0.16 s, 0.56 s at worst, so the anchored two-pass
  alignment written against it was removed again. Check what a slow
  command is waiting for before optimising it. Correction from the review:
  "at worst" covered only the inputs tried. A natural text against "und
  dann" repeated 2,500 times takes 6.6 to 12.0 s, the shape of a looping
  transcript, which is the case the anchoring would have helped; recorded
  in `known-limitations.md`. Try the degenerate input a real model produces
  before calling a figure the worst case.
- A marker inserted into a `QPlainTextEdit` is part of what Qt copies.
  `QTextCursor.selectedText()` has one character per document position
  (paragraph breaks as U+2029), so recording the markers' document ranges
  and cutting them out of the selection in `createMimeDataFromSelection` is
  enough -- once both are counted in UTF-16 code units. A document position
  is one UTF-16 unit, and Python's `str` counts code points, so slicing the
  selection as `str` cut one character too far per emoji before a marker
  ("eins [rei vier"). The review found it.
- A cache keyed by run and emptied whenever the ticks changed compared every
  pair again on each tick. A window nobody saw also recomputed on every
  tick, 0.5 to 1.2 s each. Key a cache by what the result depends on (the
  two texts and the mode), and do no work for a closed window.
- A test that closes a Settings dialog and leaves it to the garbage
  collector let a later test in the same module abort the run ("Fatal
  Python error: Aborted" during a collection, while the dialog's model
  scan thread ran). The cause was not isolated: four smaller selections of
  the module did not abort. Since the test deletes the dialog itself
  (`deleteLater()` and processing events), the two runs after it did not
  abort either.
- The comparison first lived in a pane under the Transcripts list. Measure
  the room before designing into it: the Settings tab's details area is
  about 300 px, which left 3.5 to 4.5 lines per text even with the list
  reduced to three rows, so it moved into a window of its own.

## 2026-12-08: Gemini texts that were not true, after the engine's review

- A proxy's block page with a 403 read "the key may not use this model or
  the project is restricted"; the owner works behind a company proxy, so
  that sentence would have sent him to Google's key settings for a network
  block. An HTML body now leads with "a proxy or firewall answered instead
  of Google", its status and its title, at any status.
- The Test (a model list) said "transcription failed" and "this model";
  the Transcription tab said Google "publishes no model list" (it lists
  them; none is marked as transcribing); the vocabulary note repeated its
  own name. Each now says what is true. The text of an `incomplete` answer
  is redacted like other server text. The model-list sentence had to be
  short: a longer wording took a third line at the 842 px minimum width.

## 2026-12-08: two places where a server could put the key into a message

- Found by the review of the Gemini engine with a local fake server, fixed in
  `_http_utils` for every REST engine. An error with an empty body fell back
  to the HTTP status phrase unredacted, so `HTTP/1.1 400 Bad key <key>`
  showed the key in the error and in the Test's result. A refused redirect
  quoted its target's path, so a `Location` with the key in its path or
  query did the same. The phrase now goes through the engine's redaction;
  the refusal drops the query and hides every credential header value of
  the request from the shown URL. The path stays, against the review's
  "scheme and host only": the custom endpoint asks the user to enter the
  URL the server redirects to, and its own test is a redirect that adds
  only a trailing slash. A first version also hid the `Host` header's value
  and with it the origin; the focused run caught it.
- The same review found that only the HTTP error reader unwrapped Google's
  one-element error list: an error in a 200 reply showed "no 'steps' field
  (it holds: list)". Both readers now share one helper.

## 2026-12-08: Google Gemini 3.5 Transcribe added as the `gemini` engine

- A batch engine of its own on Google's Interactions API (design and pages
  read: `docs/agents/remote-providers.md`, "Google Gemini"). The API is newer
  than the agents' training data; every request and answer shape was taken
  from the documentation and from live answers.
- Live, with the owner's free-tier key, 56 requests in all (14 raw shape
  probes, 42 through the app's factory and `GeminiTranscriber`, 8 of which
  Google refused with 429). Seconds are the whole `transcribe_batch` call
  from this PC; the clips are 12.4 s German and 4.1 s English:

  | Case | Runs | Median | Range |
  | --- | --- | --- | --- |
  | de, Auto, verbatim | 5 | 1.72 s | 1.34-4.27 s |
  | de, `de-DE`, verbatim | 5 | 1.94 s | 1.58-2.88 s |
  | de, Auto, smart | 5 | 2.12 s | 1.56-7.66 s |
  | en, Auto, verbatim | 5 | 1.19 s | 1.14-2.06 s |
  | en, `en-US`, verbatim | 5 | 2.41 s | 1.78-7.47 s |
  | en, Auto, smart | 6 | 1.25 s | 1.19-10.05 s |
  | en, Auto, verbatim, vocabulary | 3 | 1.64 s | 1.52-1.95 s |

  The runs came in two sessions: Google stopped the key after 25 requests on
  the first day ("limit: 25 requests per day on Free Tier", on top of the 3
  per minute it had reported earlier), and the quota came back at 09:00
  Vienna time (midnight Pacific). The second session's runs were the slower
  ones; single answers took up to 10 s for a 4 s clip, so a free-tier delay
  of several seconds is normal.
- German: every run, Auto or `de-DE`, verbatim or smart, returned the same
  text, word for word the reference (only casing and punctuation added).
  English: "Then, like a singer to lead in singing the bhajans." (Auto,
  verbatim, every run), "Then, like a singer to the lead and singing the
  bhajans." (`en-US`), "Then like a thing to delete and singing the
  bhajans." (smart, every run); the reference is "then lakkha singh took the
  lead in singing the bhajans". Every case returned the same text in every
  run. The vocabulary fixed the name and nothing else: through the app with
  "Lakkha Singh" all three runs read "Then Lakkha Singh to delete and singing
  the bhajans."; a raw probe with "Lakkha Singh, bhajans" read "Then Lakkha
  Singh started leading in singing the bhajans." Smart made the English clip
  worse and the German one no different; the clips hold no fillers, so its
  gain was not measurable here. `verbatim` stays, see the area file.
- Found live and fixed in the shared reader: the Interactions route sends its
  error object inside a one-element list; `read_http_error_detail` showed it
  as raw JSON. A bare `de` and an invalid `xx-YY` language code were accepted
  with HTTP 200, so the app's table is the only check of a code.

## 2026-12-08: Settings wording and enabled states (round 41)

- Thirteen label, hint and enabled-state changes, no key, default or
  behaviour changed; the decisions are in `docs/agents/settings-dialog.md`,
  "Round 41".
- "Offline mode" is now "Never download models" and "Model Dir" is "Model
  Folder": older entries of this log that use the old names mean these two.
  The first name suggested a machine without network; it only stops model
  downloads, and a cloud engine still uploads recordings.
- Greying "Keep ONNX model loaded" for models that do not use it was built,
  and a review found its flaw: an import and a History retranscription pick
  their own engine and model and read the checkbox as it stands, so the
  greyed box stranded a Cohere import on a value nobody could change. It is
  always enabled now, with one static hint naming the models and the three
  uses. The first version's changing note also moved the checkbox above it in
  the Models tab's bottom-anchored group (the "device row never moves the
  fields below" test caught it).
- A picker's minimum width follows its longest entry, so the "(default)" mark
  on that entry raised the Transcription tab's content minimum from 909 to
  982 px at 13.5 pt and left 6 px before a sideways scroll bar appears next to
  a vertical one. `keep_minimum_width_without_mark` pins it back (912 px). A
  caption that already said "current default" read "nova-3 (current default)
  (default)"; the mark is the only statement now.
- The silence threshold's readers were found by searching for its settings
  key, not by trusting the old sentence in the docs: the gate and the
  part-splitter for long cloud recordings read it, so it stays editable.

## 2026-12-08: Details wrap marks only what cannot fit

- A break opportunity is used whenever it is the last one that fits, so
  marking every separator tore version numbers and model ids that would
  have moved to the next line whole. Extra opportunities belong only in a
  token wider than the line (what `WrapAtWordBoundaryOrAnywhere` means),
  decided from the width the style really lays the text out in.

## 2026-12-08: benchmark window review fixes

- Word wrap does not help a value without spaces: Qt breaks a line only at a
  break opportunity, so a file path stayed one line past its cell. A
  delegate that draws the value with zero-width spaces after path
  separators (and every 12 characters inside a long unbroken stretch) wraps
  it; the item keeps the stored text, so nothing that copies or exports the
  value can pick up the marks.
- A shared "remembered" layout that every view reads on every fit is not a
  memory but a remote control: a drag in one results window changed the
  columns of every open view at its next sort or live case. Each view now
  copies the remembered arrangement once when it is built and writes its own
  changes back for views opened later.
- A fixed two-line status area is right for messages the reader did not ask
  for (a long failure must not move the page) and wrong for the one they
  did: Run Again's note listing what it left out was cut to two lines. Only
  that note grows to its whole text.
- "Not installed" claims a download would fix it; for a model today's roster
  no longer lists, it said something false. The roster in `config` decides.

## 2026-12-08: `distil-large-v3.5` retired, and the English-only rule with it

- Owner decision after a fresh measurement on this PC (25 English FLEURS
  clips, 234 s, 542 words, app defaults int8 / beam 5 / VAD off): WER 5.72 %
  at RTF 0.62-0.65 against `large-v3-turbo`'s 5.17 % at 0.65-0.70 in the
  same session, a difference within the noise of ~540 words. It is English
  only and a 1.52 GB download; casing and punctuation do not differ. The
  RTFs were taken while other work ran. Figures and the other three models
  measured: `docs/agents/local-models-and-downloads.md`.
- A saved choice moves once to `large-v3-turbo` with the shared notice,
  whatever its language; its folder becomes a "No longer offered" row.
- It was the only member of `LOCAL_ENGLISH_ONLY_MODELS`, so the constant and
  every branch that existed for it went too: the language picker's
  Auto/English restriction and note, the "English only" marks on the Models
  tab and in the benchmark list, the Run Benchmark window's German refusal,
  the runner's refusal of another language, and the language column of
  `download_model.py --list` (all offered models are multilingual).
- With eight models listed the Models tab's four-row floor scrolled the page
  again during a download at 9 / 11.25 / 13.5 pt (list stopped at 86 / 102 /
  118 px); three rows fit (92 / 98 / 116 px kept, no page scroll bar).
  Three rows (66 px) are less than a list's own minimum size hint (76 px),
  which a layout takes as the preferred height when it is larger: the group's
  height cap came out 10 px too tall, a label above the buttons took them and
  the buttons moved 6-10 px when a download started (three layout tests
  caught it). `MinimumHeightHintListWidget` now reports its minimum as both
  hints.
- A new test scans `src` and `scripts` for a hyphenated retired id written as
  a string literal outside the retired tables, so a half-done retirement
  (an id left in a size table, a mirror list or a script) fails.

## 2026-12-08: retiring Whisper `small` met tests written for it on main

- The branch that retired `small` was rebased onto main, which had meanwhile
  added download-progress and benchmark-device tests built on `small` and
  `tiny`. Git merged them without a conflict; ruff found the one leftover that
  broke (`_SMALL_TABLE_BYTES`), but the benchmark ones would have passed or
  failed for the wrong reason: `expected_device` looks the model up in
  `LOCAL_MODEL_RUNTIME`, where a retired id has no runtime. They now use
  `large-v3-turbo` and `large-v3`. Lesson: after rebasing a roster change,
  grep the other side's new lines for the removed ids, not only the conflicts.
- Main's cloud retirements (ids matched without case) and this branch's
  pending moves share one list: a test loads a file with a retired OpenAI id
  and a Whisper Streaming choice and expects the model and mode lines in one
  notice list and one clear.

## 2026-12-08: review fixes for the small-limits branch

Structurally: four defects an independent review found in the three fixes of 2026-12-07 are fixed on
the same branch, each with a test that fails without it.

- **The stereo mix clipped.** Moving non-16 kHz WAV imports onto PyAV's resampler (the "one
  resampler" entry below) asked it for layout `mono`, which mixes at 0.707 * (L + R); the reader it
  replaced took the mean. Two identical channels at 0.9 in a 44.1 kHz file came out at 1.27 and
  6,600 of 16,000 samples sat at +-1.0 (the review's figure). `_normalized_blocks` now resamples in
  the file's own layout as planar float and averages the channels, in the one place every container
  and the Meta provider share, so FLAC and MP3 are covered by the same code (a stereo FLAC has its
  own test; MP3 shares the decoder path and has no separate test). A file with one silent channel
  comes out at half amplitude, as the mean says.
- **A status line drew HTML.** `ElidingLabel` kept `Qt.AutoText`, so a provider's
  `<h1>502 Bad Gateway</h1>` was a heading in the retranscribe status line and `<br><br><br>` made
  it taller than its buttons. Both `ElidingLabel` and `WrappedStatusLabel` (the Providers tab's
  connection-test line, the same risk) are plain text now, and a tooltip that looks like HTML is
  escaped, because Qt reads a tooltip as HTML too. No caller set rich text (checked in `src`).
- **The detail pane's scroll followed the text, not the entry.** The first version kept the place
  when the text was equal, so an Edit of the shown entry jumped to the top and another entry with the
  same text kept the previous entry's place. `HistoryDetailPane` now keys on the entry (all fields
  but the text, plus its ordinal among rows with the same fields).
- **The Meta error for a header below 8 kHz** said "the local models need 8000 Hz or more", the
  decoder's shared message; it now names the decoder's own limit and fits a cloud provider.

Left as is (the review's call): a WAV of 0 to 10 frames now raises "contains no decodable audio". Two limits are newly recorded in `known-limitations.md`: the
retranscribe status line elides its own messages at 13.5 pt and the minimum width, and the History
Model column is capped by characters, not pixels.

## 2026-12-07: the duplicate-History-entry limitation was already fixed

The known-limitations entry ("two history entries equal in every field are one entry to Edit and
Delete") described an Edit that landed on the first of two identical rows. Checked in the code:
`TranscriptHistoryStore.update_entry` refuses when `current.count(original) > 1` ("This transcript
has identical copies in History. Remove a duplicate before editing it."), all three callers (the
History dialog, the Settings History tab and the controller's Edit offer) show the refusal, and
`test_edit_refuses_identical_history_entries_without_an_unambiguous_target` pins the store. What is
left is a Delete of either row, which leaves the same list, so it is no defect. Added
`test_an_edit_of_one_of_two_identical_entries_is_refused_with_the_reason` for the dialog's side and
removed the entry. Lesson: an entry that says "fixing needs a schema field" should be re-read when a
cheaper guard is added; this one went stale unnoticed.

## 2026-12-07: one resampler for every import format

Structurally: a PCM WAV whose rate is not 16 kHz now goes through PyAV's `AudioResampler`
(`decode_normalized_audio`) for Granite CTC, Nemotron and the Meta provider, the path MP3, M4A and
FLAC imports already took; `_pcm_audio.resample_linear` (linear interpolation, no filter) is deleted.
Its callers were exactly those three and no streaming or microphone path (microphone chunks arrive
at 16 kHz and are never resampled). onnx-asr (Parakeet, Fluid Speech Pro) keeps the file's own rate,
because it resamples inside its own runtime. The 2026-10-03 reason for waiting (a filter changes
every imported file, with no word-error-rate measurement) no longer held: only non-16 kHz WAV
changes, and the other formats already had the filter. A 12 kHz tone in a 48 kHz WAV came out of the
linear resampler as a full-strength 4 kHz tone (RMS 0.21) and comes out below 0.01 now.
Transcription check (LibriSpeech dev-clean 1272-141231-0022, 10 s, from Hugging Face
`hf-internal-testing/librispeech_asr_dummy`, Granite CTC on the CPU, offline): the 16 kHz original,
the clip upsampled to 48 kHz and the clip with synthetic noise above 9 kHz at -30 dB all gave "There
appeared to be an immediate association with the death drama, as if the two were inextricably linked
into one." (word error rate 0.05 against the reference, "trauma" heard as "drama") before and after,
except that the noisy variant lost its comma before the change. So the gain is
not measurable in words on a clean clip; it is the removal of a known aliasing path and of a second
resampler. Not measured: wideband real recordings with fricative-heavy speech.

## 2026-12-07: History rows cap the model id, and the detail pane keeps its place

Structurally: both History views share `history_model_column_label`, `history_entry_tooltip` and
`show_history_detail_text` from `history_ui_actions.py`. A 60-character custom or OpenRouter model id
widened the dialog's content-sized Model column and squeezed the Text column (and pushed the preview
out of the Settings list row); it is now at most 32 characters with the middle cut and the whole id
in the row's tooltip. The detail pane does not show the model, so the tooltip is the only place the
whole id is read. The detail pane used to jump to the top whenever the same entry was selected again
(window activation, refresh, Edit, Delete); two causes, found only by running the dialog test: the
Settings tab called `setPlainText` with identical text, and the History dialog's `_select_rows`
called `clearSelection()` with signals live, which announced "nothing selected" and cleared the pane
before the rows were selected again. Both now leave the pane alone when the text is unchanged.

## 2026-12-07: the retranscribe dialog's status line moved into the button row

Structurally: `_status_label` is an `ElidingLabel` in the button row in place of the stretch, not a
reserved line of its own above it. The 2026-11-26 entry (accepted as a known limitation) estimated
150 lines and many tests; the change is a dozen lines, because no test pinned the layout. Before: a
blank 24 px strip above the buttons on every open (16 px label plus 8 px spacing at 9 pt). After:
the transcript panes end one layout spacing above the buttons, and no button rectangle changes when
the text changes, at 9, 11.25 and 13.5 pt (`test_the_retranscribe_status_line_costs_no_height_and_moves_no_button`).
The cost is width: a long provider error is shortened with an ellipsis (tooltip, Ctrl+C and the
context menu keep the whole text); the dialog's own messages fit at the default width at all three
sizes. Lesson: a limitation estimated from the shape of the code ("moving the widgets below it")
should be re-estimated before it is accepted; the cheaper layout was one row up.

## 2026-12-08: the first live model list was refused as python-urllib

- Groq's "Refresh list" passed every test and two reviews and failed on the
  first real call: HTTP 403 in 0.11 s, reported as a refused API key. The
  cause was not the key: Groq's edge (Cloudflare, error 1010) refuses
  urllib's own `Python-urllib/3.x`. `open_request` now sends
  `stt_app/<version>` for every REST request. Lesson: a request shape that no
  fake server would refuse still needs one real call per vendor; here only
  Groq and AssemblyAI have a key, so the other listings stay unverified live.

## 2026-12-08: review of typed cloud model ids

- "Keep any unknown id" turns every forgotten old roster id into the user's
  own: `universal` and `voxtral-small-transcribe-3-0` were preselected and
  sent on retranscribing old History. The fix is a test that lists every id
  the git history of `config.py` ever offered and requires each to be
  current or retired with a successor.
- Attaching a "your model was refused" hint by status class or by finding
  the id in the text blamed the model for an audio-too-short 400, a poll
  404, an upload refusal and a timeout. The hint is now attached where the
  one request that carries the id is sent, and only for 400/404/422 whose
  vendor detail is about a model.
- A vendor's model list is mostly old families, dated snapshots and
  aliases; calling everything outside the roster "new" was wrong in most
  cases. One prefix tuple per vendor next to the roster filters the old
  families; the label says where the id came from instead.
- A dict saved as one value under the dialog's diff-onto-fresh-load rule
  still lets two instances overwrite each other: a per-engine field needs
  a per-engine merge.

## 2026-12-07: typed cloud model ids and vendor model lists

- A roster that rejects unknown ids makes every new vendor model wait for a
  release. Keeping a typed id as typed, and sending it with the default
  model's request shape, lets it work at once without the app guessing a
  new model's options; the cost is that a refusal must name the id, or the
  user cannot tell a bad id from a bad key.
- Only three of eleven vendors mark speech-to-text models in their list
  (Deepgram, Mistral, Soniox); OpenAI, Groq and Meta list every model with
  no field and no documented naming rule, so the app's filter there is a
  name pattern inferred from the ids their speech-to-text pages name. The
  release check's "default model is in the list" verdict is what notices
  when such a pattern stops matching.
- Five vendors have no usable list (AssemblyAI, ElevenLabs, Azure, Fun-ASR,
  Speechmatics); the row says so in one line instead of a button that could
  only fail. Details: `docs/agents/remote-providers.md`.

## 2026-12-08: benchmark windows rebased onto the resolved-device work

- Two branches each kept "no live case moves a column" their own way: one
  by a stretched Model column, the other by content-sized columns the user
  arranges. Combined, the run's start sizes the Model column for its planned
  models' names, which also ends the 13.5 pt cut a stretched column had
  (250 px against a 265 px name). Run Again repeats a run's options, which
  are its request, never a case's resolved device or compute type.

## 2026-12-08: benchmark review follow-up

- A cell that grows with what it explains breaks a table whose columns size
  to their headers: "auto -> webgpu" and "int8 -> int8_float32" widened
  Device and Compute mid-run and cut model names. One value per cell; the
  exception (an explicit request the runtime did not honour) is said in
  words where there is room, the tooltip and the Status text.
- A new export column goes at the end, and an existing column keeps its
  meaning: inserting the power columns moved `row_type` from index 27 to 32.
- A per-interval peak of an all-processor counter is not a peak: it fell
  below the average on a 1.47 s case and read one busy core's 5.34 GHz as
  lower. Only the time-weighted average is kept, and only for finished cases
  of at least one sampling interval.
- `PowerGetEffectiveOverlayScheme` answers the all-zero GUID ("Balanced") on
  any plan; Windows offers the power mode only on plans of type Balanced
  (`SUB_NONE PERSONALITY` 2), which the plan's own setting tells without
  switching plans.

## 2026-12-07: benchmark records the resolved device, CPU clock and power settings

- Windows' `CallNtPowerInformation(ProcessorInformation).CurrentMhz` is
  not a live clock: on the Ryzen 5 7600X it read the nominal 4701 MHz while
  the cores ran at 5.2 GHz. The PDH counters `% Processor Performance` times
  `Processor Frequency` move with load: 102-110 % on a busy desktop, 107-109 %
  with one busy thread, 111-112.5 % (5233-5288 MHz) with all 12 logical CPUs
  busy. Opening the query takes 0.3-0.5 s; a collection 0.1-0.6 ms.
- Sampling once a second did not slow a multi-threaded numpy workload:
  medians 0.098 s with and 0.103 s without the sampler over 32 repetitions
  each, alternating blocks, within noise.
- CTranslate2 4.9.1 without NVIDIA's `nvcuda.dll` reports 0 CUDA devices and
  CPU compute types float32, int8 and int8_float32. `auto` resolves to `cpu`;
  `int8` loads as `int8_float32`, `default` as `float32`, and an explicit
  `float16` refuses to load on the CPU. The loaded model's `device` and
  `compute_type` attributes are the reliable record of what ran.
- The power settings come from read-only `powrprof` calls (active scheme,
  overlay, processor boost mode, maximum processor state); this PC reported
  AC power without a battery, Balanced, power mode Balanced, boost
  Aggressive, 100 %, matching `powercfg /qh`, in 2.6 ms. (The peak and the
  power-mode rule were corrected on 2026-12-08, entry above.)

## 2026-12-07: the model download bar followed the file, not the transfer

- Reported: downloading "Granite 5.0 470M" (553 MB) the bar went 0, 20, 25, 30
  %, stood still for a long time and then read 100 %; the rate was wrong at
  times. Reproduced through the app's own worker (`start_model_download_process`)
  with a throwaway `HF_HOME`, one trace row per 0.25 s next to the WiFi
  adapter's receive counter (14 MB/s, 45 s): the bar read 0, 18, 27, 36, 54,
  100 % with gaps of up to 14 s, and the rate anywhere from 0.0 to 27 MB/s.
  faster-whisper `small` (486 MB) did the same (0, 14, 28, 56 %, gap 21.6 s).
- Cause: the worker read only the aggregate `huggingface_hub.snapshot_download`
  bar, which in hub 1.33.0 with hf_xet 1.6.0 counts bytes hf_xet has written to
  the file *in order*. It stayed at 2.5 MB for 12 to 14 s while 150 MB had arrived
  and then jumped by a block of 50 to 250 MB; the rate was that jump divided by the
  window. The sibling bar `...snapshot_download.transfer` counts the bytes as
  they arrive and followed the adapter within 4 %. An earlier entry (2026-09-20)
  had blamed the directory size; the real count was block-wise as well.
- Fix: both bars are read (`model_download_progress.hub_progress_tqdm_class`).
  Progress is the larger of the file count and the network count (held at 99 %
  of the total); the rate is measured on the network count, which the worker
  sends as `transferred` and the tracker takes as `rate_bytes`. After: the bar
  moves every poll once bytes flow (largest gap 2.0 s after the first percent),
  the shown rate is within 3 to 4 % (median) of the adapter's, 13 % at worst, and the one
  jump above 5 points is the last (91 to 100 %: Xet deduplicated 48 MB inside
  the file, so they never cross the network and appear in the file at once).
- A fake transfer shaped like that trace (`tests/test_model_download_trace.py`)
  replays hub's bars through the worker, the parent's reader and the tracker.
- Measure a progress display against an independent counter (the adapter's
  bytes), not against the number it shows; the old tests compared the display
  with itself.
- Review follow-up (2026-12-08). Three findings, each reproduced first. (1) After
  a Hub failure midway the ModelScope mirror's reading is below the old peak;
  the tracker held the peak with rate 0.0 and no ETA (51 %, 0.0 B/s for 28 s).
  Now the peak and the rate series restart at that switch and the status line
  says so. (2) Plain HTTP (hub 1.33 without Xet) updates both bars once per
  10 MiB, and the rate read the gaps between steps as stalls (4.19 falling to
  1.9 MB/s at a true 4). The suggested fix, adding the `.incomplete` file's size,
  does not help: it grows in the same 10 MiB steps (checked on disk). The tracker
  now times each step by when the reader saw it (`reading_at`) and takes the
  slope between change points; the percentage staircase (1.9 points per step on
  a 553 MB model) is the hub's granularity. (3) The text rounded 99.6 % to 100;
  it is capped at 99 until completion. Lesson: check the premise of a suggested
  fix against the data before building on it.

## 2026-12-07: the rolling-window streaming code is removed

- Why it produced so many errors: Whisper is a batch model, so streaming
  meant re-transcribing the last 8 s every 350 ms and stitching overlapping
  windows by word alignment. Each window is decoded without the context
  before it, so its first and last words differ from the previous window's
  reading of the same audio; a revision inside the part already pasted froze
  append-only insertion, and only the final text carried the rest. `small`
  and `turbo` decoded an 8 s window more slowly than real time on the test
  CPU, so windows stopped overlapping and the speech between them was lost.
  A window with no alignable overlap had to replace or append; appending
  pasted 896 invented words during two minutes of silence, so a stack of
  energy and Silero gates, segment floors and seam scoring grew around the
  merge, each calibrated on synthetic noise.
- Removed: `merge_rolling_window*` and its seam helpers in
  `streaming_text.py`, every streaming method of
  `LocalFasterWhisperTranscriber`, `vad.measure_longest_speech_run_s`, the
  tunables `STREAMING_PARTIAL_INTERVAL_S` / `_MIN_AUDIO_S` / `_WINDOW_S`,
  `STREAMING_SPEECH_RUN_WINDOW_MS`, `STREAMING_NEW_SEGMENT_MIN_SPEECH_S`,
  `SILERO_STREAM_MIN_PROBABILITY`, and the `streaming_full_final_transcript`
  setting with its Transcription-tab checkbox: about 1,400 source lines and
  2,700 test lines; the one cancel test that covered both local stream runtimes now
  covers Nemotron alone.
- The removed setting is listed in `settings_store._REMOVED_SETTING_KEYS`:
  without that, the load's unknown-key carry-over (meant for a newer build's
  keys) would have kept it in `settings.json` forever. It is dropped without
  a warning because it acted only on Whisper streaming and leaves the user
  nothing to do.
- faster-whisper's runtime identity no longer includes the silence gate's
  switch and threshold: only the stream read them. A save that changes either
  keeps the loaded Whisper model now; the batch gate runs in the controller
  before the transcriber.

## 2026-12-07: Whisper no longer streams; saved Streaming choices move to Batch

- Owner decision: the faster-whisper rolling-window streaming goes. Its live
  text had 1.7 to 6 times the word errors of the same model in batch (base
  22.0 against 12.6 %, small 44.0 against 7.3 %, turbo 26.2 against 4.5 %;
  table in the entry "streaming review: the end of most Nemotron dictations
  never reached the document").
- A saved local + Whisper + Streaming choice moves to Batch once, model
  unchanged, through the pending-moves list the retired-model notices use,
  marked `"kind": "mode"`. Reusing that list rather than a second flag kept
  the "announce at the next start if the tray never showed it" guarantee
  without a second store field and a second clear path.
- `streaming_engines_phrase()` said "Local (on this PC)", which after the
  change promised every local model; the local entry now names Nemotron.
  Every hand-written "faster-whisper ... streaming" sentence (the controller's
  refusal, three Transcription-tab notes, the Groq stub) was found by grepping
  `src` for "stream" next to a model or engine name.

## 2026-12-07: Whisper `small` retired

- Owner decision: `small` leaves the roster and a saved choice moves once to
  `large-v3-turbo`, the same family with the same languages. On the roster
  test of 2026-11-25 `small` measured 6.10 / 5.64 % WER (German / English)
  against 2.64 / 3.38 % for `large-v3-turbo`; its one reason to stay was the
  faster-whisper streaming, which is removed in the same round.
- `tiny` and `base` pointed at `small`. Retiring a model that is itself a
  successor means rewriting its predecessors' entries too, or their saved
  choice lands on a model the app no longer offers; the parametrized move
  test catches that (`new in VALID_MODEL_SIZES`).
- The frozen-bundle release check ran CTranslate2 only through `small`; a
  retired model is no longer listed by the scan, so the check would have
  skipped that runtime without a failure. A test now pins every preferred
  model of the check to the offered roster.

## 2026-12-07: Benchmark windows, from the owner's screenshots

- A table fixed at a row count only looks right for that count: the Run
  Benchmark case table held six rows in any window, so eight cases always
  scrolled. Per-pixel scrolling with a step that is not the row height
  (17 against 20 px) stops mid-row; Qt lays a table's vertical bar beside
  the header too. Measure the bar's rectangle, not a screenshot.
- A stretching middle column splits a row in a wide window: the Results
  table's Model column pushed the figures to the far right. Size columns
  by content and leave the spare width after the last one.
- A tooltip is not a way to read a value: the Details "Frameworks" row was
  one line of fourteen entries. Wrap, split by kind, make it copyable.
- `QAbstractItemView` emits `activated` on Enter and then ignores the key,
  so a dialog's default button fires as well; the view must accept it.
- An owned window covers its owner on Windows, so "show the result" from
  the Run window means a window of its own, not the tab behind it.
- A store that already persists every choice is the memory for "start
  where I left off"; a second copy in the settings would need its own
  save, merge and migration for nothing.
- State kept in a cell's text is lost when the text gets richer: the
  Skipped sweep matched "Running..." and would have missed "Warm-up...";
  track it by row.
- A note that describes a runtime ("for faster-whisper") is right and still
  misleads when no such model is selected; say which selected models it
  changes, and disable the control when that is none.

## 2026-12-07: dependency refresh (round 41)

- Every Python package that `uv lock --upgrade` and `uv tree --outdated --depth 1`
  showed was raised, and each documented hold was re-measured instead of
  trusted. Two holds fell and two stood. `huggingface-hub` went from 1.33.0 to
  2.6.0 because `tokenizers` 0.23.3 dropped its `<2.0` requirement. `av` stays
  18.1.1: faster-whisper 1.2.1 is still the newest release and av 19.0.2 still
  rejects its `metadata_errors="ignore"` call. `onnxruntime-node` stays 1.29.0
  because npm has no build newer than the 1.33.0-dev one measured on
  2026-11-15 (`AGENTS.md`, "Open upstream bugs", read in full on 2026-12-07; the
  404 of `microsoft/onnxruntime` is gone). The ARM64 `ctranslate2` override
  stays: no release has a `win_arm64` wheel (1834 files on PyPI, 2026-12-07).
- The numbers and the method are in `docs/agents/local-models-and-downloads.md`
  ("Python dependencies" and "Transformers.js"). What the round taught:
  a speed comparison on a shared PC needs a second sequence in the opposite
  order before a gap is called real (Whisper `small`, retired the next day, read +10.5 % in
  the first sequence and -3.8 % in the reverse one); a new `huggingface-hub` major
  is checked with a real download through the app's own progress class and a
  download killed halfway, because the suite stubs the hub; and a constant
  that mirrors a pin (`ASSEMBLYAI_MIN_SDK_VERSION`) fails its test the moment
  the pin moves, which is the intended signal.
- The one `onnxruntime-node` override now lands at the top level of
  `package-lock.json` instead of under `@huggingface/transformers` (npm's
  choice when it re-resolved for Transformers.js 4.3.2); it still resolves
  and runs, and the docs that named the nested path say both.

## 2026-12-02: release follow-up verification

- Test an elapsed network deadline with actual loopback TLS, incomplete
  reads and the pinned SDKs. A guard that works on a plain socket can still
  fail because `SSLSocket.dup()` is unsupported.
- When a sorted or filtered History row starts an action, resolve the exact
  selected entry and associated audio. A table row number is a position and
  can change when a search narrows the list.
- Live speech probes check completion and non-empty text. Before treating
  repeated text as a regression, check whether the input repeats the same
  PCM samples. Real recognition accuracy needs an annotated fixture.

## 2026-12-02: whole-application review

- Check recovery decisions against readable authoritative metadata. An
  older backup can be useful for display while failing to establish that
  it is safe to remove a recording. File and transcript identities need
  to travel through every delayed callback and selection.
- Test file replacement and asynchronous callbacks at boundaries where
  another writer or a new dictation can intervene. Tests that inject the
  failure before the first call miss changes between two successful reads.
- The [review report](full-application-review-2026-12-02.md) records the
  observed defects, product opportunities and remaining limits.

## 2026-12-02: audio callback and device-inventory findings

- Device inventory reads share a nonblocking PortAudio guard with
  re-enumeration. A failed initialization can be retried after a successful
  termination. Existing numbered labels keep their meaning on upgrade.
- Warm capture rejects blocks from a retired stream and snapshots callback
  timing as it attaches. In the forced backlog regression the old path
  kept 1.00 of 5.00 seconds. The corrected test requires 4.9 to 5.1 seconds.

## 2026-11-26: two branches each added a streaming engine

Structurally: the two sentences that tell a user which engines stream are built from
`STREAMING_ENGINES` and `ENGINE_LABELS` (`config.streaming_engines_phrase`), not written by hand.

- The ElevenLabs branch left both sentences at "Local, AssemblyAI or Deepgram"; the Soniox branch
  added Soniox to them. Merged, ElevenLabs was still missing. No test read either sentence; two
  do now. Seven batch-only providers' `start_stream` stubs carried the same list; they say "an
  engine that streams" now.
- Both branches imported a test fake named `_FakeModule` into `test_sdk_key_scrub.py`. Git merged
  the two import lines without a conflict and the second silently replaced the first, so the
  ElevenLabs cases would have run against the Soniox fake. Only the linter's F811 showed it.
- A Soniox test read the log before the cleanup thread had written to it and failed under load.

## 2026-11-26: Deepgram streaming reported the server's normal close as an error

Structurally: `_on_error` now reads the close code of a server's close frame, ignores a normal
close (1000/1001) once the session is retiring, and words any other close as "the connection was
closed by the service (code N)".

- websocket-client 1.9.2 calls `on_error` before `on_close` for every close frame of the server,
  a normal one included (`status_code` is the close code). The gate lets "retiring" through, so
  the server's normal close after CloseStream was stored as the stream's error and `stop_stream`
  raised "Connection closed normally (code 1000)" for a dictation without text (3 of 3 against a
  local server). A close by the server in the middle of a dictation read the same way.
- A real failure during the stop (connection reset, a close code other than 1000/1001) is still
  stored: without text it raises, with text the text is returned.
- The fake socket's server close now delivers the library's order; two tests that called the
  app's own `close()` as the server's close use `server_close()`.
- `streaming.md` said Deepgram can return "" after a socket error; it raises without text, and
  returns "" only for a silent stop. Corrected there.

## 2026-11-26: review round on the ElevenLabs realtime stop

Structurally: the final wait of a stop is now "answered, no partial pending, 0.3 s of quiet", not
"the first committed message".

- A VAD commit for earlier audio landing before the answer to the final commit ended the wait early
  and cut off the last words (reproduced with a 0.2 s late answer; fixed, three tests).
- websocket-client 1.9.2 reports a server close frame to `on_error` first, with the close code as
  `status_code`; that read as "refused the connection (HTTP 1011)", and an error during a stop turned
  silence into an error. Socket errors and closes while stopping are now ignored, a close code is
  described as such, and `on_close` always ends the final wait. The fake socket now delivers the
  library's order.
- Second round: ignoring every socket error once the stop began also swallowed a real
  connection reset during the final wait, so `finish()` returned "" and the controller dropped an
  untranscribed dictation as "no speech". Errors are ignored only after the session itself began
  closing the socket (`_closing`); before that a normal close (1000/1001) ends the wait and anything
  else is recorded for the stop. The quiet gap is still not a proof of the final answer (listed as
  unverified).
- The key was scrubbed after the text was cut, so a key crossing the cut survived as a prefix; it is
  scrubbed first now.
- "Silence is billed" was not on the pricing page (per second, no minimum, nothing on silence);
  reworded. A failure at the stop that leaves text is logged and recorded as a limitation of both
  WebSocket engines (`docs/agents/known-limitations.md`).

## 2026-11-26: ElevenLabs streams (Scribe v3 Live), built from the documentation only

Structurally: `elevenlabs` joined `STREAMING_ENGINES`; the WebSocket session lives in its own module
(`transcriber/elevenlabs_realtime.py`) and `ElevenLabsTranscriber` delegates the four streaming
methods to it. The protocol and the vendor pages are in `docs/agents/remote-providers.md`.

- No key was available, so nothing ran against the live service. The tests drive a fake socket that
  speaks the documented messages; the paid release check covers the real call because
  `release_check_providers.py` already runs every engine in `STREAMING_ENGINES`.
- The first test of a stop found a real bug: the sender thread quit when the session was retired, so
  the chunks still queued behind the stop were never written and the final commit went out first. The
  sender now stops only when the session failed or was aborted.
- The vendor documents no end-of-session message. The built stop (drain, an empty chunk with
  `commit: true`, wait at most 3 s for the last committed segment, close) follows its example script;
  whether an empty commit is answered when nothing is pending is a guess.

## 2026-11-26: review cleanup of the model roster branch

Structurally: stale Canary, English-only and "default is Parakeet" statements were rewritten or marked as
history; the frozen-bundle check now names every preferred model it could not cover.

- A second data point for the default decision (lead's cross-check, 2026-11-26): 5 German clips of
  Multilingual LibriSpeech and 5 English clips of LibriSpeech (148 and 196 reference words, read
  books, same normaliser, CPU). TurboCTC multilingual 7.43 % German / 0.51 % English WER, RTF 0.014 /
  0.016; Parakeet v3 14.19 % / 2.55 %, RTF 0.054 / 0.063; Fluid Speech Pro 9.46 % / 2.04 %, RTF 0.16 /
  0.18. One point of WER is one to two words and the books may be in the models' training data, so only
  the direction counts: it agrees with FLEURS.
- The move notice for the English TurboCTC now says "(seven languages)" after the new model's name,
  because both display names read the same.
- `scripts/release_check_frozen_bundle.py` printed nothing for a preferred model that was not cached
  unless none was. The owner's Hugging Face cache lacks the new default, so the check would have stopped
  covering it silently; every missing preferred model now gets a `SKIP ... is not on this PC` check.
  `--model-dir PATH` (already there) points the scan and the benchmark at a folder instead.
- "551 MB" is the weight file `onnx/model_int8.onnx` (551,294,349 bytes); "~552 MB" is the whole download
  (552,442,697 bytes with config and tokenizer files).
- The English-user test's fake folder now holds every required file, so it fails when the new id
  resolves to the English repository (checked by pointing `MODEL_REPO_MAP` at it).

## 2026-11-26: Canary 1B v2 retired, successor Fluid Speech Pro

Structurally: `canary-1b-v2` moved from the roster into `RETIRED_LOCAL_MODEL_SUCCESSORS` /
`RETIRED_LOCAL_MODEL_REPOS`; the Canary-only code went with it (language list, no-Auto guards, layout,
warnings), so every onnx-asr model is now Auto-only.

- Why (owner's decision): Fluid Speech Pro is better in both languages (3.25 / 3.57 against 3.66 /
  5.45), the TurboCTC is about six times faster at 4.27 / 4.14, and Parakeet v3 covers the same 25
  languages faster. No capability was lost: Canary's "translation" was the failure mode of onnx-asr's
  hardcoded `<|en|>` token, which the app only guarded against.
- Side effect found by the layout test: with nine offered models the Models tab's list kept only three
  rows to give up when a download's status area appeared, and a four-line error path made the page
  scroll. The list's minimum is five rows now.
- Tests that used Canary as "the model without Auto" (retry language rule, retranscribe note) use
  Cohere, which is the same in the respect they test.

## 2026-11-26: the multilingual TurboCTC is the default model of new installs

Structurally: `config.DEFAULT_MODEL_SIZE` is `GRANITE_CTC_MODEL_SIZE` (declared next to it now); every
other place reads that constant, so no second copy had to change.

- Why (owner's wish, lead's decision): German 4.27 % and English 4.14 % WER against Parakeet v3's 6.50
  and 4.89, real-time factor 0.023 against 0.085, 552 MB against 670 MB (25 + 25 FLEURS clips,
  2026-11-25, about 500 words per language, so differences under 1 point are noise).
- The cost is shown where the model is picked: the Transcription tab's model note for the TurboCTC says
  "seven languages" and names Parakeet v3 (25 European languages) as the way out, the Parakeet note and
  both picker labels carry the counts.
- A saved choice is never changed (test: Parakeet and `small` survive a reload). A fresh install
  downloads exactly the default through the one slot at start, offline it is refused with the readable
  text, nothing is substituted.

## 2026-11-26: one Granite TurboCTC model, the multilingual one, under a new id

Structurally: `GRANITE_CTC_MODEL_SIZE` is now `granite-5.0-470m-turboctc-multi`, and the
old id `granite-speech-5.0-470m-turboctc` is a retired model like Ultra (successor, repository, label).

- Owner's decision with the reason: on 25 English FLEURS clips the multilingual INT8 graph had 4.14 %
  WER against 5.83 % for the English-only export, so the English export has no advantage.
- The repository `qwertz92/granite-speech-5.0-470m-turboctc-multilingual-onnx` went public on
  2026-11-26 and is pinned to commit `208430c` (the layout's `revision`, so no ModelScope fallback;
  the model stays in `MODELS_WITHOUT_MODELSCOPE_MIRROR`).
- Why a new id instead of keeping the id (as the branch `turboctc-multilingual` did): the move, its one
  notice, the download at start and the "No longer offered" row all key on a retired id. With the id
  kept, a user who selected the model and had only the English files got no notice and a download only
  inside the first dictation. With the new id the existing flow serves them unchanged
  (`test_a_user_of_the_english_only_turboctc_is_never_left_with_a_silent_failure`).
- Real download through the app's own code into a scratch model dir: 9 files in 44 s, `model_int8.onnx`
  551,294,349 bytes, SHA-256 `373123d8...1110f` as expected; German and English clips transcribed.
- The id is short on purpose: the long form (`...-turboctc-multilingual`, 258 px) no longer fit the
  benchmark results table's Model column at the default dialog width (the layout test caught it); the
  retired English id was 183 px, this one fits.
- The frozen-bundle check had a pass for English-only models in `PREFERRED`; with this model gone from
  the English-only set nothing could reach it, so it was removed.

## 2026-11-26: Soniox review round: a normal close read as a failure, deletes in the paste path

Structurally: the Soniox stream treats a close frame by when it comes, the batch deletes run after
the text is returned, and the region pickers are one width with names.

- **A stop without speech ended in an error.** websocket-client 1.9.2 calls `on_error` for every
  close frame of the server, a normal one (code 1000) included, with a close exception that has
  `status_code` and `reason`, and only then `on_close`. The vendor closes the socket itself after
  `finished`, so every stop met it: the session stored it as its error and `stop()` raised for a
  dictation with no text. Found by running the session against a local server with the real
  library (3 of 3); my fake socket only called `on_close`, so no test could see it. The fake now
  delivers what the library delivers. A lost connection is the same exception class without
  `status_code`, which is how a reset is told from a normal close.
- **The deletes delayed the paste.** Two DELETE round trips ran before the text was returned; a
  server that answered them slowly held a 0.2 s dictation back by 30 s. They run on a daemon
  thread now; a quit while it runs leaves what it had not deleted on Soniox for up to 30 days.
- **A refused handshake showed the library's header dump**; it is a sentence by HTTP status now.
- **`language_hints_strict` is undocumented for v6.** A 400 naming the flag is repeated once
  without it in batch. Streaming cannot repeat a start (the audio sent is gone by then), so it
  sends the hint without the flag: a refusal would fail every dictation with a chosen language.
- **Region pickers**: one width (the widest entry, 165 px), an accessible name each, "region" in
  every entry; the first wording ("Automatic region (default)") pushed the dialog minimum to 864 px,
  over the 860 px default, so it is "Auto region (default)". Minimum 801, then 827, now 842 px.

## 2026-11-26: Soniox as the `soniox` engine (batch, then realtime)

Structurally: a new cloud engine, `soniox`, built to Soniox's own documentation and OpenAPI schema
(`https://docs.soniox.com/openapi.yaml`, read that day), not to the research of 2026-11-24. Batch
is committed first and stands alone; realtime streaming (`soniox_stream.py`) is a separate
commit.

- **Where the documentation and the research differed**: the research said `stt-async-v6`,
  `stt-rt-v6`, about $0.10 and $0.12 per hour, 60+ languages. All four held (the pricing page
  quotes the two prices), and the research's "EU region not stated" was wrong: the data-residency
  page lists US, EU, Japan and India hosts, but a region needs a project created in it with its own
  key, and region access is requested in the Console, so the default is US and the picker says
  what each other region needs.
- **The vendor's own pages disagree on one word**: the OpenAPI enum for a job's status is
  `queued`, `processing`, `completed`, `error`; the error-handling reference says a failed job
  has `status: "failed"`. Both end the wait.
- **Data hygiene is part of the protocol**: Soniox keeps an upload and a transcription until they
  are deleted (30 days at the latest), and "deleting the file earlier fails the transcription".
  The provider deletes both after the text arrived, and deliberately deletes nothing when the wait
  gave up (the job may still complete). A quit in between leaves that recording on Soniox for up
  to 30 days; the docs say so.
- **Live, without a key**: `GET /v1/models` without a key answered 401 on all four REST hosts.
  A real transcript has never been seen.
- **Providers tab**: one more row made the tab scroll 28 px at the default 860 x 1010 dialog
  (measured numbers in `docs/agents/settings-dialog.md`); every region picker (AssemblyAI,
  Deepgram, Speechmatics, Soniox) therefore sits inside its provider's row beside the key
  field, which won the height back with 62 px to spare.
- **Realtime**: the key goes in the handshake header (the start message's `api_key` field is
  deprecated). Final tokens arrive once and the non-final ones are the whole provisional tail,
  replaced by each message, so the live text is finals plus tail. `{"type": "keepalive"}`
  every 5 s of silence on the queue, because 20 s without a message ends the stream and the
  vendor bills the stream's whole duration. Never run against the live service; the tests use
  a fake `websocket` module, and the key-scrub test for the socket path failed when the
  scrubbing was removed from the error text (checked by hand once).

## 2026-11-26: an overlay left by an earlier test failed the release dry run

The dry run for v0.14.0 (run 45867172072) failed on one test of 5570,
`test_a_click_into_the_active_window_puts_the_floating_overlay_behind_it`: the raw-input recorder
held two registrations, the first for a window that was not the test's overlay. The dry run of the
same afternoon on a4c00c1, without the provider tests added since, had passed.

- Measured locally with a probe in the test: 39 `OverlayUI` objects of earlier tests were still
  alive, three of them shown, and one (floating, revealed) had 812 ms left on its reveal timer.
  When that timer fires, `_clear_temporary_foreground` runs `_apply_window_flags`, which registers
  the leftover's window for mouse raw input in whatever recorder the current test has. Locally the
  test is over after about 30 ms, so the timer fired in a later test that asserts nothing exact.
- Reproduced on purpose: a test that leaves a floating overlay revealed for 5 ms, placed in front,
  makes the test fail with the runner's message; with the new autouse fixture it passes.
- Fix in the suite, not in the product (the app has one overlay): `_no_overlay_outlives_its_test`
  hides every overlay still shown after each test and stops its reveal timer
  (`docs/agents/testing.md`).
- For the release procedure: bumping the version on `main` before the dry run made the failed run
  cost nothing but time, because no tag existed yet.

## 2026-11-26: six small fixes in the cloud-provider code (review of the last round)

Structurally: `_http_utils.json_from_reply` / `missing_field_error` are the one reader of a JSON
answer, and `_refresh_import_start_button` the one setter of the Import tab's Start.

- OpenAI and ElevenLabs returned a proxy's HTML page (status 200) as the transcript; Deepgram and
  Azure read JSON without a transcript as silence; Speechmatics' `format=txt` took the page or a JSON
  object as the text. One parametrized test over ten engine paths found these five open and Mistral,
  Meta, the custom endpoint (both styles) and OpenRouter safe.
- With `truststore` active Windows' own text for an untrusted root ("A certificate chain processed,
  but terminated in a root certificate which is not trusted by the trust provider.") matched none of
  `is_ssl_error`'s words, so the SSL guidance never showed on the owner's machine; the exception's
  type is now tested first.
- Meta: a float WAVE_FORMAT_EXTENSIBLE file was called "not a WAV file that can be read"; a key check
  that timed out said "transcription failed: <urlopen error ...>". Import tab: a finished import or a
  credential failure re-enabled Start for Meta plus an mp3. Speechmatics: a refused redirect while
  polling lacked the job id.
- Azure (follow-up review): a transcription result without text is silence, because Microsoft
  marks no member as required and does not say what a silent recording returns; the reply counts
  as a result when `combinedPhrases` is a list, `text` is a string (a null or wrong-typed member
  counts as absent), or `durationMilliseconds` or `phrases` is present at all. `{}`, `[]`,
  `{"status": "ok"}`, `{"error": {...}}`, `{"combinedPhrases": null}` and `{"text": 5}` are
  errors (deliberate, unverified live; before the guard they all returned an empty transcript).
- Details and the decisions: `docs/agents/remote-providers.md`.

## 2026-11-26: no REST engine follows a redirect with its API key

Structurally: one `_http_utils.open_request` (the custom endpoint's redirect guard, moved) is how
every REST provider opens a request that carries a key.

- **The defect** (review of the Meta engine): `urllib.request.urlopen` follows a 301, 302, 303, 307
  or 308 to another host and copies `Authorization` / `xi-api-key` with it. A fake vendor redirecting
  to a second localhost port got the key in all six cases and its JSON came back as the transcript. A
  TLS-intercepting proxy that redirects to its sign-in page is the realistic trigger. The custom
  endpoint had been guarded since 2026-10-01; OpenAI, Mistral, Deepgram, ElevenLabs, Azure,
  Speechmatics, AssemblyAI's key check and the new Meta engine had not.
- **Policy**: an upload is never redirected; a GET only inside its origin; the refusal names the
  engine and the target host. A key with a line break or a non-ASCII character is refused before
  the request without being printed (Meta showed `Invalid header value b'Bearer <key>...'`).
- SDK-based engines (AssemblyAI batch, Groq) were not changed or checked.

## 2026-11-26: OpenRouter as the `openrouter` engine

Structurally: a second engine on the custom endpoint's code, with its own key and a fixed URL, so the
user's "Custom endpoint" stays free; the model fetch behind the Refresh button now serves both.

- **Why not a preset of the custom endpoint** (the research's recommendation of 2026-11-24): the lead
  decided on an engine of its own. `OpenRouterTranscriber` subclasses `CustomEndpointTranscriber`;
  the first commit moved the custom endpoint's literals into class attributes (no behaviour change),
  the second added the engine.
- **The model list's query string** (`?output_modalities=transcription`, 30 models against 469) was
  the research's blocker, because the custom endpoint's base-URL validation refuses a query; it is
  part of the subclass's route instead, and the base class keeps the validation.
- **A trap avoided**: the filtered model list is public, so using it as the connection test would
  have passed every key, a wrong one included. The test asks `GET /key`.
- **Refresh needs no key** (public list): the dialog builds a `listing_only` instance that sends no
  `Authorization` header unless a key was typed.
- **Checked live without a key**: the list (200, 30 models, `openai/gpt-transcribe` in it) and an
  unauthenticated POST of a one-second WAV to `/audio/transcriptions` (401, `{"error": {"message":
  "No cookie auth credentials found", "code": 401}}`). Never seen: a transcript, `/key`.
- **Page versus research**: all the figures held (25 MB, 60 s upstream timeout); the create page lists
  `prompt` ("Context to guide transcription on providers that support contextual prompting"), so the
  vocabulary is sent, with a note that only some models honour it.
- **Side effect on the dialog**: Meta and OpenRouter made two more Providers rows, so the tab needs
  877 px (818 with nine rows) against the 829 px viewport of a 960 px dialog and scrolled 48 px. The
  default dialog height is now 1010 px (measured offscreen at 9 pt and confirmed on the real platform plugin, 2026-11-26; the
  12-failure summary line still fits its two reserved lines, 42 of 42 px).

## 2026-11-26: Meta Muse Voice Transcribe as the `meta` engine

Structurally: a new batch-only remote engine, `meta`, built to Meta's own docs page
(https://dev.meta.ai/docs/speech-to-text, read that day) rather than to the research of 2026-11-24.

- **Where the page and the research differed**: the page gives `languageBias` as a list of English
  language names (the research had no format) and lists a `keywords` field (the research did not), so
  the custom vocabulary is wired. It names no ISO codes, no region and no retention rule.
- **Live, no key**: one unauthenticated POST of a one-second WAV to `https://api.meta.ai/v1/asr/
  transcribe` answered 401 with `{"sessionId", "error": {"code": "invalid_api_key", "message":
  "Unauthorized"}}`: the host and path exist. A real transcript has never been seen (no key).
- **Consequences built in**: WAV imports in other formats are converted to 16 kHz mono (Meta takes
  nothing else); the connection test sends one second of silence because no key-check endpoint is
  documented; parts are 590 s, not 600, because the page does not say whether its 10 minutes is
  inclusive. `multipart_form_data` gained fields that carry their own `Content-Type` (the JSON part).
- Streaming is on the roadmap with the protocol the page documents.

## 2026-11-26: the retranscribe dialog's empty status band is accepted

Checked that the band still exists: the status label is 16 px high (24 px with
the layout spacing) and empty until a run starts. Removal was estimated at about
150 lines plus layout tests for a dialog open for seconds; recorded in
`docs/agents/known-limitations.md` instead of built.

## 2026-11-26: AssemblyAI streaming now receives the chosen language

Structurally: in Streaming the language picker offers the 32 languages of
STT-3.7-Realtime (it was locked to Auto) and `start_stream` sends the choice as
`language_codes=[code]`. Found by reading the streaming WebSocket spec: the
realtime model has no `language` parameter but takes `language_codes` as
steering, unset it code-switches by itself. Before, a German dictation could not
tell the model it was German. A saved language outside the 32 streams in Auto,
logs a warning and is named in the picker's note. An existing user notices one
change: a language that was already saved (used only by batch until now, because
streaming was locked to Auto) steers streaming too and shows in the picker;
choosing Auto brings the model's own code-switching back. Not verified against
the live service (no key). Tests pin the offered list, the request field and the fallback.

## 2026-11-26: "Experimental" only where streaming still is

Structurally: the Mode picker reads "Streaming" for local + Nemotron and
"Streaming (Experimental)" for faster-whisper, AssemblyAI and Deepgram, decided
by `config.streaming_is_experimental` and following the selection. The reason
is the 2026-11-25 measurement (11 clips, CPU): Nemotron streaming 10.5 % WER
equal to its batch mode, faster-whisper rolling window 22.0 to 44.0 % against
4.5 to 15.4 % in batch; the cloud engines were not measured. README (feature
list, settings table, status table), quick-start and models.md say which
streaming is experimental. The picker is as wide as its form column (673 px in
both states), so the text change moves nothing.

## 2026-11-26: a queued job counts from its recording's start, not from its submission

Second review of the doubtful-row rule (the 2026-11-25 entry below).
`_TranscriptionJob.recorded_after_paste` was read from `_paste_serial` in
`_register_transcription_job`, and a job is registered at the stop.
Reproduced in immediate-insert mode: record A and stop, start B, A is pasted
and reported as "not in a text field" (row listed), stop B, B is pasted --
the row was gone, although B's dictation began before the report and the
overlay showed Listening at that moment. The serial is now taken in
`start_recording`, next to the target window, and carried to the job; a
Retry has no recording of its own and still counts from its submission.
Lesson: "when was this dictated" has two candidate moments, and the one the
code reads most conveniently (the submission) is the wrong one whenever a
recording overlaps a delivery.
`test_one_doubtful_paste_among_queued_results_in_every_completion_order`
walks 180 cases: 3 and 4 queued results, every completion order, the doubt
on the first, second or third paste, both delivery modes.

## 2026-11-25: the read receipt's owner window needs the interpreter -- what the review found

Structurally: every copy the app makes goes through one function
(`clipboard_copy.copy_text`) and the Win32 backend; a transcript is announced
only when its reader cannot be made to wait for Python (not for a window of
this app, not while an in-process ONNX runtime is in use); a doubtful row is
dropped by the paste of a later dictation instead of by any paste. Details in
`docs/agents/text-insertion.md` and `docs/agents/known-limitations.md`.

The receipt of the entry below answers a clipboard request from a Python
callback on its own thread. The review of that change showed what this costs
whenever another thread keeps the interpreter lock in one piece:

- **A Copy button froze the app for five seconds.** `QClipboard.setText`
  called from Python keeps the lock, and its `EmptyClipboard` sends the owner
  window a message only the callback can answer. Reproduced: 5012 ms through
  Qt, 1.1 ms through `TextInserter.copy_text`
  (`scripts/diagnose_clipboard_copy_stall.py`). A test now parses the package
  and fails on any Python-level use of the Qt clipboard.
- **A paste into an own text field can freeze it too**, when the field's key
  handling runs through a Python override: 35.2 s without the text arriving
  in a probe field, 25 ms once such a paste is written plainly
  (`scripts/diagnose_own_window_paste.py`). The app has no such field; the
  rule keeps a future one from finding out.
- **Creating an ONNX session keeps the lock for 1.0-1.9 s**, Nemotron's
  decoding for up to 0.8 s; faster-whisper stayed at 62 ms
  (`scripts/diagnose_interpreter_stall.py`, table in the area file). A paste
  made while such a runtime is leased has no receipt.
- **The lesson about the method.** `ctypes` and pywin32 calls release the
  interpreter lock, PySide calls into Qt mostly do not, and a ctypes callback
  takes it. A window procedure written in Python is therefore only as
  responsive as the least cooperative native call in the process. The first
  round measured the receipt from scripts whose main thread sat in ctypes
  calls, which is the one situation where this cannot show. Measure such a
  design inside a Qt event loop, with a second thread doing real work.
- **A probe target must be another process.** The release check's new part H
  pastes into an EDIT window of a child process: one in the checking process
  would now get a plain write and prove nothing about the receipt.
- **Heredocs through the agent's shell lose a backslash level.** A Python
  patch fed through `python - <<'EOF'` had `\\n` turned into a newline and a
  lone surrogate escape turned into the character, and `write_text` then
  emptied a test file before it failed to encode. Patch scripts with escapes
  are written as files.

Also changed: the doubtful row rule (the owner's report of 2026-11-24 that the
notice vanished with several results queued), `TextInserter.close` at
interpreter exit, and the owner's text payload for a lone surrogate.

## 2026-11-25: "inserted" without evidence -- two causes closed, a read receipt, and what Chrome and Edge hide

Structurally: a new module `clipboard_owner.py` owns the clipboard for the
length of a restoring paste (the transcript is announced, and the request for
it is a read receipt); a new module `own_window_focus.py` answers for this
app's own windows before a paste; `TextInserter` reads the modifier keys a
second time right before the keystroke. Details in
`docs/agents/text-insertion.md` and `docs/agents/known-limitations.md`.

The owner's report (2026-11-24): the overlay says inserted, nothing arrived;
with several results queued, the one that missed is no longer shown once the
next one landed. His log of 2026-10-24..11-24 holds 1040 pastes, every one
`outcome=pasted`, and about fifteen whose text was pasted again by hand within
a minute.

- **Proved and closed: a dictation aimed at our own Settings window.** One of
  the fifteen (2026-11-24 22:48, target class `Qt6120QWindowIcon`). The focus
  sat on a widget that takes no text. Qt is now asked before the clipboard is
  touched; the result is the ordinary "Not inserted" report with Insert.
- **Closed by reading the code: a modifier pressed in the 25 ms before the
  keystroke.** The modifier wait ran before the clipboard write; a Ctrl+Alt
  pressed afterwards turned the injected Ctrl+V into Ctrl+Alt+V. The keys are
  now read again right before the keystroke. No incident in the log could be
  pinned on it; the log does show hotkeys held while results arrive.
- **New evidence: nobody fetched the transcript.** With delayed rendering the
  app learns whether any program asked for the text. "Nobody" is a failed
  paste whose row stays listed across later pastes. Measured with real
  windows: one true miss in 20 EDIT pastes caught, and every one of 114
  landed pastes had a fetch (no false alarm).
- **Measured, and it limits the receipt in two browsers: Chrome and Edge
  fetch the text on every Ctrl+V.** A few milliseconds after the keystroke
  with the focus on a textarea, a button or the page body, without naming a
  window. Two earlier assumptions fell with that: that a fetch by the target
  means the paste landed, and that the receipt would show a late renderer
  there. An overrule of the caret check by a "read" receipt was written and
  removed the same night: it would have silenced true reports.
- **The first conclusion was too wide: Electron is not Chrome.** The entry
  first said "blind in Chromium and Electron", from two browsers. A
  throwaway VS Code window (Electron 43.8.9) made no request at all with the
  focus on a button or the page body, and one request per paste that landed:
  there the receipt is evidence. The owner pastes into an Electron app (the
  Claude desktop app), which could not be driven itself. Measure the kind of
  window the claim is about before writing the claim.
- **Tried and rejected: refusing the browsers' first fetch.** Edge then
  pasted through a second request and asked nothing for a button; Chrome
  asked again 220-267 ms later even for the page body; Electron's text field
  stayed empty in 8 of 8, because its only request is the paste.
- **Measured for the first time: a busy page pastes the old clipboard.** In
  Chrome and Edge a page busy for 2.2 s received the previous clipboard text
  after the 1.5 s restore. With an empty clipboard before the dictation (the
  owner's was empty during the first probes) that reads as "nothing
  arrived". In the Electron window the same page fetched the text after 2.04
  s and received the transcript, because an unfetched transcript now waits
  up to 3 s. In the owner's log the Claude window once answered its target
  check only after 754 ms (about 28 ms ordinarily); a stall of 1.5 s cannot
  be read from the log at all, so this stays a possible cause, not a proved
  one.
- **The second symptom**: in v0.13.0 a failed paste keeps its row (cf1a37a,
  v0.11.0); the only row a later paste removes is the doubtful "not in a text
  field" one (the rule of 2026-10-03, 04da05e). Which of the two the owner
  saw cannot be told. An `unread` paste is now a failed row that stays.
- **Three things the probes taught about probing.** (1) Edge's launcher
  process exits and the browser lives on: `kill_process_tree(launcher)` left
  an instance running, and the next run attached to its DevTools port and
  measured the old window. (2) A page focused with JavaScript has no keyboard
  focus until the window does (`document.hasFocus()`; `Page.bringToFront`
  gave it). (3) Windows calls a window procedure from inside
  `CreateWindowEx`: the first real owner window was never created because
  the procedure needed a field set only after the call; the unit tests'
  scripted Windows sent no creation message until one was added.

## 2026-11-25: local roster revised on measurements (Granite 5.0, Fluid Speech Pro)

Structurally: `config.RETIRED_LOCAL_MODEL_SUCCESSORS` maps every removed local
model to its successor, `AppSettings.from_dict` applies it (the file is written
back by `load`, so it happens once) and the remote-model mechanism's
`retired_model_moves` / `pending_model_moves` / "Speech model updated" tray
notice tells the user (local and remote lines share one notice). The Parakeet Ultra support code is gone with the
model: `prepare_onnx_inference_dir` and `_OnnxModelLayout.inference_subdir`
existed only because the community export kept its graphs in `int8/` and
`vocab.txt` at the root, and the official repository of its replacement is flat.
Rules and per-model decisions: `docs/agents/local-models-and-downloads.md`
("Roster of 2026-11-25").
- **Method.** 25 German and 25 English clips of FLEURS test (CC-BY-4.0, 349.5 s
  and 233.9 s, 490 and 532 reference words), one text normaliser for every
  model, CPU or WebGPU as the app runs each, on a PC shared with test runs, so
  the real-time factors are noisy and WER decided. One point of WER is about
  five words, so differences below a point are not findings.
- **Removed.** Granite 4.0 1B and 4.1 2B (owner decision; they also scored 10.4
  and 10.6 % German, 11.5 and 13.5 % English as shipped), Parakeet Ultra
  (replaced, never measured directly: no official export), Whisper `tiny`,
  `base` and `medium`.
- **Added.** Granite 5.0 2B: German 3.46, English 4.89 in Auto (punctuation prompt
  only) and 5.26 with a language chosen (language sentence plus punctuation, which is
  what the app sends then). Fluid Speech Pro: German
  3.25, English 3.57, against Parakeet v3's 6.50 and 4.89, about three times
  slower (RTF 0.2 against 0.05 to 0.09).
- **Kept.** Canary (German 3.66, better than v3's 6.50, so the rule keeps it,
  though Fluid measured 3.25 / 3.57 against Canary's 3.66 / 5.45, a German
  difference inside the noise), Whisper `small` (German 6.10, English
  5.64; the one Whisper that streams on a CPU-only laptop) and the three large
  Whisper models.
- **Multilingual TurboCTC (code ready, hosted file pending).** IBM's 2026-10-21
  revision (`91dcb06`) covers en, fr, de, es, pt, it and ja with punctuation;
  IBM publishes no ONNX of it, so the owner's export scripts were rerun on it
  (INT8 551,294,349 bytes). On the same 25 + 25 clips: INT8 de 4.27 / en 4.14,
  fp32 3.46 / 4.70, the shipped English-only INT8 en 5.83, RTF 0.023. The
  app's extractor, greedy CTC and `tokenizers` decode needed no change (the
  `<|nospeech|>` token, id 1, is special and decodes to nothing); what changed
  is metadata: Auto only, no longer in `LOCAL_ENGLISH_ONLY_MODELS`, labels, and
  `MODEL_REPO_MAP` pointing at the new repository
  `qwertz92/granite-speech-5.0-470m-turboctc-multilingual-onnx`. Until that
  repository exists the model cannot be downloaded; after the upload its
  commit goes into `_GRANITE_CTC_INT8_LAYOUT.revision`.
- **Lesson: a model's own prompt belongs to its generation.** The 4.x
  instruction ("transcribe the speech into a written format") made Granite 5.0 2B
  answer German clips in English (German WER 15.0). IBM's punctuation
  instruction gave 3.46; naming the language first gave 4.88 when used alone.
  Ship the generation's own instruction and measure it.
- **Lesson: Parakeet v3 in Auto mode drifts to English.** About 3 of 25 German
  clips came back partly or wholly English, which is most of its 6.5 % German
  WER; the other models did not.
- **Lesson: a retired model's files become invisible.** The Models tab listed
  offered models only, so the files of the six removed models stayed on disk
  and could not be deleted from the app. Fixed the same day: the tab now lists
  each retired model whose folder still exists as a grey "No longer offered"
  row with Delete as its only action (`config.RETIRED_LOCAL_MODEL_REPOS`,
  `find_retired_models_on_disk`).

## 2026-11-25: review corrections to the retention and no-signal work

Structurally: kept copies left the "Keep Recordings" count again, a secured
copy is never released while History links it, and the live no-signal line
counts consecutive digital silence at any time.

- **P2 reproduced by the reviewer**: A secured when B was recorded, A's gap
  transcript delivered while the recordings folder could not be written; the
  move failed, History linked the secured file in the unfinished folder, and
  the release after the History write unlinked it. Rule now: a secured file
  goes only when its audio exists elsewhere or the complete text is in
  History with no audio needed; a taken-over file leaves the registry.
- **D3 taken back** (lead): counting `kept_*` copies deleted a gap's audio
  with the next recording at a limit of 1. The count is the archive's alone
  again; audio whose History write was refused goes back to the unfinished
  store under its `unfinished_` name.
- **Failures of the secure write and of a dropped failure's write reach the
  tray**; a dropped failure that cannot be written stays in memory.
- **No-signal line**: signal once seen used to stay seen, so a microphone
  that died after the first sound was never reported, and the text told a
  noise-gated user before the first word to stop. Now 1.5 s of zeros from
  the start or 3 s after sound, with a line that claims nothing false.
- **Cost figure corrected**: 11-32 ms covered 10 s to 5 min; one 10-minute
  recording is about 40 ms and five pending ones 206 ms (reviewer).

## 2026-11-25: review round 2 of the overlay and Models tab changes

Structurally: the Models tab's button row moved above the list, and the overlay's "may step behind an own window" test also asks whether anything in it waits for the user.
- **Stacking gap:** an idle pinned overlay with a queue row (a transcription in flight, a "Not inserted" row with its Insert/Dismiss button) or the not-inserted badge stepped behind Settings or History, and nothing else on screen shows those. Both now keep it topmost; `set_transcription_queue` and `set_not_inserted_badge` re-place it when the last waiting item goes away.
- **Movement the user did not cause:** with the buttons under the list, a download's area (or a four-line error) pulled them up 25-111 px and back when it collapsed. With the buttons above the list only the list's lower edge moves. Measured before and after in idle / download / error / collapsed states at 860 x 960 (15 and 40 rows) and 1600 x 1200 (15 rows); the numbers are in `docs/agents/settings-dialog.md`.
- **Tests that pinned nothing** were rewritten to assert what differs from the old code and were run against it: the pinned-reveal test against 669a3a7, the two Models tests against 358d55a (the fixed-height list).

## 2026-11-25: review round on the overlay and Models tab changes

Structurally: the overlay yields to an own window only while it is pinned and idle; the Models tab's list became the flexible part of its page.
- **P2, test order:** `test_dropping_topmost_keeps_a_floating_overlay...` failed after `tests/test_main_signals.py` because a real `SettingsDialog` (opened by a tray test) and a fake history dialog stayed open and held the process's focus window, which the overlay now reads. `tests/test_overlay_ui.py` has an autouse fixture answering "no own window active"; both leaking tests close their windows.
- **Rule change (lead):** a live session (Listening, Starting, Processing, Done, Error) and any temporary reveal keep the overlay topmost over own windows; only pinned and idle steps behind. A pinned overlay's reveal now runs the timer too, and opening an own window after it ends the reveal (the tray double-click must leave Settings in front).
- **Stale reference:** a refused "behind own window" call falls back to plain topmost for that call and returns its result, so it cannot turn on the Qt window-flag fallback (permanent topmost).
- **Models tab:** the first version fixed the list at all its rows; a download (+47 px, a long error +63 px) then scrolled the page and narrowed it by 12 px. A `QScrollArea` page never gets less than its layout's preferred height, so the list now prefers its minimum (six rows) and expands to all rows; the group is capped at its content. Arrow keys also scroll the page to the current row (they moved out of sight at 801 x 400).
- **Recorded, not fixed:** a native file dialog from an own window leaves the overlay topmost over it (known-limitations.md).

## 2026-11-25: streaming review, round 2: the marks a model adds one chunk late

Structurally: `append_only_stream_partial_candidate` takes whole-session text
whose words equal the previous text's as it stands, and `_stream_word_key`
strips a wider set of edge marks (`_WORD_EDGE_MARKS`). A reviewer found what
the WER with marks removed could not show: a partial that only added a comma
or period failed the exact prefix test, took the overlap branch, and that
branch kept the previous text, so the mark was dropped before its word was
inserted. Counted on the 11 recorded clips: Nemotron's document carries 32 of
the final's 32 marks (11 before either fix, 17 after round 1) and equals the
final in 11 of 11 clips (2 before). An ellipsis, a quotation mark, an opening
bracket or an inverted ? or ! at a word's edge froze insertion like a comma
used to. A test now pins that stability between two partials stays exact; the
streaming refusal for a remote engine names it ("OpenAI").

## 2026-11-24: owner's clarification of the UI stability rules

The owner clarified that "nothing may jump" was never meant strictly: the goal is
best-practice UI/UX, preventing UNEXPECTED movement. Small shifts and movement
the user caused are fine; stability is never bought with empty reserved space or
forced over-engineering; when stability and usability pull apart, usability wins
and the trade-off is named. Written as one dated entry at the top of
`docs/agents/settings-dialog.md` and a short pointer entry in
`docs/agents/overlay.md`; no existing rule was rewritten. The first rule measured
against it was the Models tab's reserved download area (entry above).

## 2026-11-24: overlay steps behind the application's own windows

Structurally: `OverlayUI._apply_native_z_order` now places a topmost overlay directly
behind the application's own active window (`SetWindowPos` with that window as
`hWndInsertAfter`, no activate, no move, no size) instead of `HWND_TOPMOST`, and
`focusWindowChanged` plus a 250 ms re-check re-place it when activation moves. Owner
report: the pinned overlay covered Settings where they overlap.
- **Real-window measurement** (pinned overlay, a dialog and another process's window
  overlapping it, real z-order and `WS_EX_TOPMOST`): own dialog active -> not topmost,
  behind the dialog; reveal while it is active -> shown, behind it; another
  application active -> topmost, above both; dialog closed -> topmost again.
- **The first measurement found a bug the unit tests could not**: with only the focus
  signal the overlay stayed non-topmost after the dialog closed. The periodic
  comparison of the live answer with the last placement fixed it (second
  measurement above); the state is asked, never counted.
- **Rejected:** dialogs made topmost (Settings would cover the browser the user copies
  a key from); the overlay as the dialogs' owner (owned windows of a topmost owner
  become topmost and lose their taskbar button); `WindowStaysOnTopHint` toggling
  (recreates the native window).
- **Revert:** `git revert` the commit "feat(overlay): step behind the application's own
  active window".

## 2026-11-24: Models tab group sized to its content

Structurally: the "Local Models" group no longer stretches; its list is as tall
as its rows, and the status line, progress bar and queue line take no room while
hidden. Owner report: a scrollbar although everything would fit, and empty space
in the group. Reproduced on a copy of his `settings.json` and
`local_model_inventory.json` in a throwaway APPDATA at 860 x 960 (the default; he
stores no size): content 864 px against a 829 px viewport, group 577 px with about
100 px empty under the buttons. Cause: `Expanding` policy plus stretch 1 on the
group and the list, and three widgets keeping their size while hidden (the
2026-10 "nothing may move" rules). After: group 481 px, no scroll bar; at
860 x 600 the page scrolls once instead of a five-row list scrolling inside a
scrolling page. The owner's clarification of the same day (docs/agents/
settings-dialog.md) replaces the rule that forced the empty space. Tests that
encoded the old rule were rewritten to the new one (nothing above the bar moves;
the idle group keeps no room for a download that is not running).
- **Revert:** `git revert` the commit "fix(settings): size the Models tab's group
  to its content".

## 2026-11-24: tray single click acts at once

Structurally: `main._create_tray_icon` lost its single-shot timer. A left click
(`Trigger`) now calls `controller.bring_overlay_to_front` on the first click; only
the `Trigger` that trails a `DoubleClick` is still dropped (for one double-click
interval). Both tray implementations share this code, so the `QSystemTrayIcon`
fallback is covered too.
- **Why:** Microsoft's notification-area guidance asks a single click to show
  something immediately and a double-click to run the default command. The 500 ms
  wait made the icon feel unresponsive.
- **Why it is safe:** the reveal is idempotent (`reveal_temporarily` raises and
  restarts a timer, it does not toggle), so a double-click, which the shell sends
  as `Trigger`, `DoubleClick`, `Trigger`, ends in one single click's state plus
  Settings open. Keeping the overlay from covering Settings is the job of the activation
  rule in the same-day entry "overlay steps behind the application's own windows".
- **Tests** (`tests/test_main_signals.py`) fail on the old code: the single click
  asserted zero calls right after the click; the double-click sequence asserted
  zero calls in total.
- **Revert:** `git revert` the commit "fix(tray): act on the first click of the tray
  icon at once".

## 2026-11-24: a microphone that dies or sends zeros, and audio retention

Structurally: the controller got a capture health poll
(`_on_capture_health_tick`, 500 ms, armed with the first-callback watchdog)
reading `AudioCapture.health()`, a "No signal" warning for the Listening
state, and a registry of recordings written to the unfinished store before
the managed slot moves on (`_secured_recordings`); the recordings count
now prunes `kept_*` copies with the archive and skips files a queued run
needs; the startup slot check lost its timestamp guess.

- **The owner's evidence.** His log (2026-10-25..11-24, 1067 recordings) had
  six recordings of exact digital silence (`level=0.0000`, about -97 dBFS in
  every logged second), all 31-221 s after an `audio_device_change_output`
  event, four in a row on 11-02, the first 21 s long. Each was answered with
  "lower the silence gate", which cannot help with zeros. Unproven
  hypothesis (lead's reviewer): the default capture endpoint stays dead for
  about a minute after an output-endpoint change. The overlay now says "No
  signal" after 1.5 s of digital silence and the stop says the microphone
  delivered nothing. A reopen was judged and not built: no input event fired
  and the default did not change, so it would open the same endpoint.
- **Thresholds measured, not chosen**: gaps between blocks never exceeded
  358 ms in 1029 recordings (99.5 % at most 104 ms), so the 2 s / 12 s
  limits of the first-callback watchdog serve mid-recording too; the
  no-signal level 0.0001 sits between the dead recordings (below 0.00005)
  and the quietest live one (0.0009; room tone 0.0006-0.0034).
- **End, do not reopen, a stalled stream**: the stop path already persists,
  archives, transcribes and keeps for Retry; a reopen would splice two
  streams. `stop_recording(drain=False)`.
- **Retention**: D1 a recording without signal is not archived; D2 the
  count skips files Import or History's Retranscribe will read (closes the
  2026-10-23 known limitation); D3 kept copies are `kept_*.wav` and counted;
  D4 every pending recording is written to the unfinished store before the
  slot is overwritten (11-32 ms per recording on the Qt thread), deleted
  once its transcript is in History, and a failure pushed out of the Retry
  list is written instead of dropped; D5 the startup check matches by
  recording id only (the 0-180 s guess deleted a recording stopped while the
  previous transcript was written, then a crash); D6 the "Keep Recordings"
  hint says it limits audio files only.
- Also fixed: `silence_gate_skipped` logged `silero_max_probability=unavailable`
  whenever the level gate decided; it is `not_run`.

## 2026-11-24: streaming review: the end of most Nemotron dictations never reached the document

Structurally: `StreamingTextState`'s "is the pasted text still the start of
this one" test (`compute_stream_locked_prefix`'s committed check and the
finalize's `append_only_stream_extension_tail`) compares words, ignoring case
and trailing marks (`_same_words_prefix_len`); stability between two partials
stays exact. Found by measuring, not by reading: the transcribers' streaming
APIs were fed real speech at real-time pace (100 ms blocks, 0.5 s silence
before and 0.7 s after each clip) and the controller's live insertion was
replayed over the recorded partials. Nemotron attaches a comma or period to
the word before it one 560 ms chunk later, so a committed "supper" met a final
"supper, which was to be given the next day" and the exact test returned no
tail: the overlay and history showed the whole text, the document lacked the
last words. 11 clips (5 MLS German test, 5 LibriSpeech test-clean, the owner's
28.6 s bench recording with a hand-made reference), CPU, other agents' test
runs in parallel (latencies noisy, WER not):

| Model | WER document, old / new | WER history (final) | WER batch, same model | Document word errors vs history, old / new | First text after audio start | Stop to final |
|---|---|---|---|---|---|---|
| Nemotron 3.5 INT4 | 33.5 % / 10.5 % | 10.5 % | 10.5 % | 102 / 0 | 1.41 s | 0.16 s |
| faster-whisper tiny | 31.7 % / 30.4 % | 23.0 % | 15.4 % | 92 / 87 | 1.68 s | 0.54 s |
| faster-whisper base | 24.6 % / 22.0 % | 21.2 % | 12.6 % | 24 / 11 | 2.50 s | 1.18 s |
| faster-whisper small | 44.0 % / 44.0 % | 17.5 % | 7.3 % | 112 / 112 | 4.68 s | 3.46 s |
| faster-whisper large-v3-turbo | 26.2 % / 26.2 % | 26.2 % | 4.5 % | 0 / 0 | 6.67 s | 7.23 s |

(medians for the times; WER over all words, lower-cased, marks removed). The
faster-whisper rows' remaining gap is not this defect: their rolling windows
revise real words inside the pasted region (a revision freezes insertion by
design), and on this CPU `small` and `turbo` decode an 8 s window more slowly
than 8 s, so windows stop overlapping and speech between them is lost
(`streaming_decode_slower_than_window` in 4 of 22 runs). Using the word test for
stability too was measured and rejected (`small` 127 instead of 112).

## 2026-11-24: streaming review: the mode filters the engine and model lists

Structurally: the Mode row moved to the top of the Transcription tab's "Engine &&
Mode" group, and in Streaming the Engine and Model lists show only what can
stream. Before, the mode followed the model: with a batch-only model (the
default Parakeet, the owner's Cohere) the Streaming entry was greyed out and
its reason was a tooltip, so a user who wanted streaming had to find a model
that streams by trying them; and `_update_mode_availability` flipped Mode to
Batch without a word whenever engine or model changed -- on opening the dialog
too, so the next Save wrote Batch over a stored Streaming. Now Streaming is
always selectable; engines and local models that cannot stream are hidden and
disabled while it is selected; the Mode hint says "Only engines and models that
can stream are listed."; a current selection that cannot stream is never
switched but stays listed and is named in red in the Model row's reserved note.
Measured on the owner's settings copy (offscreen, 900 px): the tab height is
unchanged; Streaming lists 8 of 15 local models (the seven faster-whisper sizes
and Nemotron) and 3 of 11 engines. Tests:
`test_streaming_mode_lists_only_local_models_that_can_stream`,
`test_streaming_mode_hides_engines_that_cannot_stream`,
`test_a_saved_*_that_cannot_stream_is_kept_and_flagged` in
`tests/test_settings_dialog_mode.py` (9 of them failed on the old code).

## 2026-11-24: findings from a month of the owner's log (runtime, crash log, noise)

Source: `%APPDATA%\stt_app\logs`, 2026-10-25 to 2026-11-24, 6 sessions, 1067
recordings, all local Cohere on WebGPU. Details in
`docs/agents/controller-and-jobs.md`.
- **The first dictation after every wake took 8-13 s.** 12 lines `System resume
  detected; closing cached ONNX/WebGPU runtime`, and the next transcription took
  7.8-13.1 s for short clips (median 0.74 s), with `init_ms` 1-2: the Node runner
  started inside `transcribe_batch`. Nothing loaded the model again, because the
  preload ran only at start and after a save. A resume now starts a background
  preload after 3 s, retried twice after 10 s, never recorded as a failure (a
  recorded failure would refuse the next dictation), never painted over a
  session or a result. The log line gained `load_ms` so such a load no longer
  reads as transcription time.
- **`crash.log` showed handled exceptions as crashes.** Three dumps
  `Windows fatal exception: code 0x8001010d` (RPC_E_CANTCALLBACK_INPUTSYNC,
  raised and caught inside a COM call on the Qt thread) in sessions that ran on
  for days, and one `previous_session_end clean_quit=yes` WARNING with 37 trace
  lines. Python 3.12's faulthandler has no switch for Windows exceptions, so
  the next start now filters: every dump of a clean session, and RPC/COM codes
  in any session, count as `handled_exceptions`. A start that could not open
  `crash.log` no longer makes the next one report the same session again (a
  known limitation, removed).
- **The three sessions that ended without any mark** were Windows going down
  (Kernel-Power 41 and EventLog 6008 in the System log at each time), not the
  app; the one that stopped during its quit was a restart chosen from the Start
  menu two seconds before. The report now names a Windows start since the
  session began (`windows_started_since`).
- **Log noise:** `audio_device_change_output` (352 lines in 143 bursts, 3.5 % of
  the log) moved to DEBUG; Qt's "monitorData: Unable to obtain handle for
  monitor" around display wakes is INFO.
- **A duplicate Retry press was already ignored.** The lead decided that a
  second Retry with unchanged settings should be ignored while the first runs;
  v0.13.0 does exactly that since 2026-10-17 (`_running_retry_of_the_slot`
  compares the whole request, the notice goes to the tray, a finished or
  failed retry can be pressed again, all pinned in
  `tests/test_controller_queue.py`). Only the known-limitations entry was
  stale; it now describes the remaining, intended case (a changed request
  restarts, and a remote provider's stopped retry still lands in history).
- **The Settings prebuild** (2.4-3.3 s on the Qt thread, 2.5 s after start) now
  waits while a recording or its transcription runs; one session had started a
  recording 1 s after launch, whose stop press would have waited behind it.

## 2026-11-24: remote model rosters brought up to the vendors' newest generation

Structurally: a generic "retired remote model" mechanism now carries every
roster change (`config.RETIRED_REMOTE_MODELS`, `settings_store._current_remote_model`,
`SettingsStore.take_model_notice()`, a tray notice "Speech model updated" from
`main.py`). A saved removed id moves to its successor once, because `load()`
already rewrites normalised settings, and the notice names the engine and both
ids; it is shown only for the selected engine or one with a stored key. An
unknown or damaged id still falls to the default silently. The earlier
one-off Azure and OpenAI schema-adoption blocks were folded into it.

Per provider (vendor pages and OpenAPI files were fetched raw on 2026-11-24;
no API key was read and no authenticated request was sent, so every request
shape below is pinned by tests against the documented shape and is **unverified
against the live services**):

- AssemblyAI: `universal-3-5-pro` -> `assemblyai-stt-3-7` (batch), realtime
  `universal-3-6-pro` -> `assemblyai-stt-3-7-realtime`; `disfluencies=false`
  and `format_text=true` are sent; 32 languages; SDK 1.10.11 (the first with
  the realtime enum value).
- ElevenLabs: `scribe_v2` -> `scribe_v3`.
- OpenAI: `gpt-transcribe` only; whisper-1, gpt-4o-transcribe and
  gpt-4o-mini-transcribe removed (the mini model was only a third cheaper and
  its price is no longer published).
- Azure: `mai-transcribe-2` only; the $0.10/h price is a promotion to the end
  of 2026 (recorded in the docs, not coded).
- Mistral: `voxtral-mini-2602` -> `voxtral-mini-transcribe-3-0`, plus
  `voxtral-small-transcribe-3`; 53 languages; regional endpoints recorded,
  no picker.
- Speechmatics: `standard` removed (dearer, equal accuracy); Melia 1 now runs
  in every region, so the au1 refusal is gone.
- Fun-ASR: German is on the vendor's current `language_hints` list; the list
  is the vendor's 30 codes (7 old ones dropped).
- Deepgram: `nova-2` removed, nova-3 covers all its languages. Groq: nothing
  newer is sold; unchanged.

Learned: a roster change touches far more than the constant. Tests that used a
removed model as "the model with a narrower language list" (Deepgram nova-2,
Azure MAI 1, Speechmatics Standard) needed other examples (Speechmatics
Enhanced for Auto, Fun-ASR for no Afrikaans). Still to do for the owner: the
Meta "Muse Voice Transcribe" provider and the OpenRouter preset were out of
scope.

## 2026-11-24: screen-by-screen review of the settings and dialogs: small UI fixes

Structurally: the History wording (count label, limit name, empty text, engine
and model names) now lives in `history_ui_actions.py` for both History
surfaces, and `ui_feedback.EmptyListNotice` is the one empty-state label.
- A disabled primary button was painted blue: `QPushButton[primary="true"]` is
  more specific than `QPushButton:disabled`, so it needs its own disabled rule
  after it (pinned by a pixel test).
- Facts about a model were painted in the error red; only an unavailable
  runtime is red now.
- The unfinished-recordings notice no longer prints two paths; they are tooltips
  of the buttons that decide where the audio stays.
- Not real: the overlay did not grow for "Check window". The review script
  omitted `error_action`, which shows Retry; the app passes NONE (470 px).
- Not done: the retranscribe dialog's reserved note band (a measured
  reservation with many tests); needs the owner's go.

## 2026-10-23: kept audio, review of the final fixes: four small findings

Structurally: the archive's file-name rule moved out of `controller.py`
(`_ARCHIVED_RECORDING_NAME_RE`) into `app_paths.ARCHIVED_RECORDING_NAME_RE`, so
the retention count and "Use last recording" read one definition; the job got a
second audio field, `audio_copied`, beside `source_audio_path`; and the three
lines that followed each road's History write became one method,
`_after_the_history_write`. An independent review of the six fixes above found no
P1/P2; these are its four P3/P4 findings. Details in
`docs/agents/controller-and-jobs.md`.
- **P3: an ordinary transcript could lose its audio with its text.** History
  refused the entry and the paste failed too (a read-only history file, a window
  that refuses the keystroke): the text then lives only in
  `_undelivered_inserts`, yet `_mark_last_recording_completed` completed the slot
  and, with "keep last recording" off, deleted the only audio. The two failed-insert
  sites of `_on_transcription_ready` now pass `delivered=False`, and a refused
  write then marks the slot failed. The learning-log sentence of the round before
  -- "a plain dictation completes because its text was pasted" -- was true only
  while the paste worked; it is corrected in the area file. A refused write with a
  working paste still completes (a negative control pins it).
- **P4: with the archive on and the copy failing, the slot completed anyway.** The
  check was `not job.source_audio_path`, but with "Archive every recording" the job
  already carries the archive's file, which a count prunes; so a failed copy
  looked like a linked one. `job.audio_copied` is set only when the copy exists.
  This is the "second flag" the previous round declined to add.
- **P4: a refused write left an orphan copy no entry links.** On both dictation
  roads and on the import road the copy stayed in the recordings folder, never
  pruned and known to nothing (the import road even made a numbered second one on
  the next import). After a refused write the slot is marked failed, and the copy
  is deleted only when the store took that mark -- the audio then lives in the
  slot, offered again by the next start; where the store did not (a newer
  recording replaced the slot, the job has no id) the copy is the only audio, stays
  and its path is logged. The fallback notice changed with it: it names the folder
  only where a copy remains, and says "The transcript could not be saved to
  History" where the slot holds the audio. The price of deleting: the audio of such
  a transcript then lives until the next dictation instead of indefinitely. This
  round's brief chose that; the alternative, keeping the copy and naming it, would
  keep an unlinked file for every refusal.
- **P4: "Use last recording" could answer a kept copy.** With the archive on,
  `selectable_path` took the newest `.wav` of any name in the recordings folder;
  an `unfinished_*` copy newer than the newest dictation's archive file won. It now
  considers only archived-recording names.
- **Not done.** The reviewer's wording point ("could not be kept" is pessimistic)
  stays as it was. Two narrow gaps are recorded in
  `docs/agents/known-limitations.md` instead of fixed: a refused write followed by
  a failed *queued* paste still completes the slot, and a raising failed mark on the
  import road leaves the copy's path out of the log. The second was closed in the
  merge with the parallel retranscription fix, which had wrapped that same mark in
  its own `try`: a raising mark now counts as not taken, so the copy stays and
  `_drop_unlinked_audio_copy` names it.
- **Evidence.** Thirteen new or changed tests fail against the controller before
  the change, each for its reason (a surviving copy, a missing path in the log, a
  cleared slot, a wrong file selected), and pass after it; the controls (a plain
  dictation with a refused entry and a working paste, the user's own file in a
  refused import) pass both ways. The seven modules named in the brief: 889 passed.
  The full suite was not run, and no second reviewer saw these fixes (all P3/P4).

## 2026-10-23: second review of the crash and retranscription follow-ups

The independent review of `bceea09` and `d200c9e` found no P1/P2. Fixed:
- **A failure could still reach no one** when its report landed while the
  Retranscribe dialog was closing: `done()` hides the dialog before its last
  reference goes, so the report found it alive (no `if_gone`) and painted a
  hidden dialog -- 26 to 64 of 300 in the reviewer's sweep. `_on_finished`
  now sends a failure on when the dialog is not visible. The test hits that
  window deterministically: the worker is joined, so the failure is posted,
  then the dialog is closed before the GUI thread delivers it.
- **The carried transcript is readable and copyable**: it sat in the
  one-line status (about 600 px for thousands of pixels of text). The
  Retranscribe dialog and the Import tab split the message: transcript into
  the result area with Copy, reason in the status line. The Import tab no
  longer tells the user to "Fix the settings" after a refused history write.
- **A failing failure mark no longer costs the transcript**:
  `mark_failed` raising (same volume as `history.json`) went to the generic
  handler, which returned only the error.
- **A Qt message from a finalizer at exit crashed the process** with the
  Python message handler installed: 0xC0000005 in 3 of 3 runs on Windows
  (the reviewer saw exit 139 6 of 6). `atexit` puts Qt's default handler
  back; the subprocess test passes 3 of 3.
- The Qt message count merges `0x` pointers and starts over past 500
  different texts. With the handler, Qt's messages no longer reach stderr
  and debug output is dropped; `docs/advanced-setup.md` says so.
- **Recorded, not fixed**: a start that cannot open `crash.log` makes the
  next start report the same crash again. Both reports now carry the
  section's `session_started=<time> pid=<pid> version=<v>`, so they read as
  one session (`docs/agents/known-limitations.md`).

## 2026-10-23: the v0.13.0 dry run caught two screen-size assumptions

The `workflow_dispatch` dry run of "Windows Release" on `d673448` (run
39887299031) failed two of the Benchmark History scrollbar tests added the
same day: `test_six_runs_need_no_scrollbar_in_a_default_size_dialog` asked for
the 860x960 default dialog and `test_the_history_scrollbar_exists_only_while_rows_overflow[13.5]`
for a 1000x900 one, and the runner's ~749 px screen capped both, so six runs
overflowed and the 13.5 pt table held fewer than two rows. The app was not
wrong; the tests broke the rule in `docs/agents/testing.md` (a resizing test
asserts the size the window has and skips with the measured room). Both now
skip with the measured height when the screen cannot show what they claim
about; a temporary probe drove both skip paths locally (a 330 px dialog: a
47 px viewport, one 28 px row; a 5000 px request: 1421 px). This is the
failure class the dry run exists for: no local run sees the runner's screen.


## 2026-10-23: kept audio of the Retry work, final review: six small fixes

Structurally: the two methods that kept a gap transcript's audio and a fallback
retry's audio, and the helper under them (`_keep_audio_of_a_gap_transcript`,
`_keep_audio_of_a_fallback_retry`, `_keep_audio_of_a_job`), are now one,
`_keep_audio_of_a_delivery`, called once from `_on_transcription_ready` when the
job is a fallback retry or its text has a gap. The final read-only review over
the three kept-audio commits found no P1/P2; the owner wanted its easy P3/P4
findings fixed before v0.13.0. Details in `docs/agents/controller-and-jobs.md`.
- **P3: the "no copy" tray line could be false.** A fallback retry of recording
  R that finishes behind a newer dictation D2 (the background road) with a
  failing copy marked R failed -- keyed to R, so a no-op, because the slot
  already held D2 -- while the delivery retired the retry's own bytes of R.
  The line still said "the last recording is kept only until the next
  dictation or restart": it described D2's recording, and R's audio was gone.
  `_mark_last_recording_failed` now answers whether the store took the mark,
  and `_announce_language_fallback` makes that mark itself and words the line
  from the answer: "The audio could not be kept (see the log)." when it did
  not.
- **P3: a job with no recording id never got a copy.** The store refusing a
  recording (a full disk) leaves the job with id "" and its audio only in
  memory; `UnfinishedRecordingStore.save` raises on an empty id and the copy
  step swallowed it, so a gap or fallback transcript of such a job kept
  nothing. The copy now gets `uuid4().hex` as the quit road's copies do, and
  the file's language tag is the recorded one, else the job's own selection
  (the quit road's order).
- **P4 (owner's decision: copy anyway): the archive's file was not a copy.**
  With "Archive every recording" the gap step was skipped because the job
  already linked the archive's file, but `_prune_recordings` deletes archive
  files once enough newer recordings exist, while recordings-folder copies
  under another name are never pruned. The skip is gone; the entry links the
  copy. The fallback road already copied unconditionally, and with the skip
  removed a transcript with both reasons would have made two copies, so the two
  steps became one method.
- **P4: a refused History write left the copy unlinked and the slot cleared.**
  On the foreground road a gap or fallback transcript whose entry could not
  be written still completed the managed slot (deleted with `save_last_wav`
  off), so nothing in the app led to the copy. The job now records the
  refusal (`history_refused`) and the slot is marked failed instead, as for a
  failed copy. A plain dictation with a refused entry still completes: its
  text was pasted, and the scope of this round was gap and fallback only (a
  negative control pins it). The Import tab's road for the managed last
  recording had the same hole; the History retranscription review, merged
  into `main` while this round ran, closed it for every managed import (a
  refused entry is a failure and marks the slot failed,
  `_TRANSCRIPT_NOT_SAVED_REASON`), so the check and the test written for it
  here were dropped after the merge as unreachable and redundant.
- **P4: the entry-less notice named the wrong folder.** When the move to the
  recordings folder failed too, the file sits in the unfinished recordings
  folder and the line now says that.
- **P4: `main._complete_unless_gap`'s docstring** said gap recordings are kept
  "marked failed"; that is now true only where no linked copy could be made, or
  after a crash between the History write and the completion.
- **Not done, with reasons.** The review's `shutil.move` duplicate point (a
  move across volumes copies and then deletes the source, so a failed delete
  can leave the file in both folders) was left out of this round. The
  trade-off documented earlier and a speculative finding stay as they were.
  With the archive on **and** the copy failing, the entry still links the
  archive's file (which a count can prune later): that is the pre-existing
  behaviour for the fallback road, and the gap road now matches it; closing it
  needs a second flag for "a copy was made" and a failure of the disk on top of
  a rare setting.
- **Evidence.** The six new or changed tests fail against the controller
  before the change (each for its intended reason: the wording, a cleared
  slot, a missing or prunable copy) and pass after it; the same selection also
  holds the controls that passed before (a plain dictation with a refused
  entry, a transcript without a gap, a retry in the recorded language).
  Affected modules after merging `main`: `test_controller_queue.py`,
  `test_controller_coverage.py`, `test_controller.py` and
  `test_main_signals.py` 842 passed; the other controller modules and the
  unfinished-recording, last-recording, History audio, History dialog,
  transcript-history and `gui_thread` tests 289 passed. The full suite was not
  run, and no independent reviewer saw these fixes (the rule stops reviews
  once no P1/P2 is left, and these are P3/P4 fixes of a review that found
  none).

## 2026-10-23: an output device no longer closes the warm microphone

Follow-up to the missing-first-words report below: one of the options
listed to the lead for it, now built.
- **What happened**: `audio_device_listener` turned every endpoint added,
  removed or changing state into a "topology" change, whatever its data
  flow -- the 2026-07-18 comment called the reaction cheap and not worth a
  COM call. It is not cheap: after the 600 ms settle the worker closes the
  idle warm stream, re-initializes PortAudio and reopens it. Measured on
  HomeBase (6 rounds, real microphone, no audio kept): the stream was not
  running for 114-190 ms and delivered its first block again 246-323 ms
  after the close; the slow work laptop is not measured. A hotkey press in
  that window started cold (or after an attach refusal). Output endpoints
  change far more often than microphones: a monitor waking or sleeping
  (HDMI/DisplayPort audio), a dock, headphones. Whether that hit the
  owner's recordings is not known; `audio_device_change_output` now
  shows how often it would have.
- **Now** each such endpoint is looked up (`GetDevice`, then
  `IMMEndpoint::GetDataFlow`; IID, vtable order and `EDataFlow` checked
  against `mmdeviceapi.h`); an `eRender` one, like a new default output,
  is reported as kind `output`, which never starts a refresh; capture and
  unreadable flows refresh as before. The default-device change already
  refreshed for capture only.
- **Not inside the callback.** Microsoft's rules for `IMMNotificationClient`
  forbid blocking and releasing the last reference to an MMDevice object
  in a callback, and the callback thread's COM apartment belongs to the
  audio stack. A first draft did the lookup in the callback with a fresh
  enumerator per call and a guarded `CoInitializeEx` -- it worked in the
  measurement, but released MMDevice objects in the callback (Microsoft's
  own sample does that for devices, never for its enumerator). Now the
  callback only queues the ID; `_EndpointLookup`, a thread of the listener,
  enters its own MTA, keeps one enumerator, and is ended by `stop()`.
  A lookup costs 0.08 ms median, 0.24 ms worst (50 calls each on real
  endpoints).
- **Tests on the real endpoints** (skipped where a machine has none): the
  default render endpoint's added/removed/state-changed and default change
  leave the controller's refresh timer idle while the capture endpoint's
  state change starts it, and all four capture events are delivered; a
  negative control with the filter switched off (run once, not kept)
  started the timer on the render event, as before this change. Also: an
  unreadable flow refreshes and is logged, a failing receiver neither
  crosses the COM boundary nor ends the lookup thread, a failed lookup
  gets a fresh enumerator, and `stop()` ends the thread.
- **Review round 1 (Sonnet, read-only): no P1/P2.** Fixed: a deleted output
  (virtual or unpaired device) may not be found at its removal and still
  refreshed -- flows read earlier in the session are now kept per endpoint
  ID (one never seen before still refreshes once), and an unreadable flow
  is logged with its endpoint ID; every added/removed/state event used to
  restart the 600 ms settle, so a burst changing both sides (assumed, not
  measured: a Bluetooth headset switching profiles) was refreshed after
  the whole burst -- an `output` event now pushes a pending refresh back
  without ever starting one (a negative control with the controller blind
  to outputs started the timer); the failing-receiver test now also fails
  on the lookup thread; doc wording. Not fixed: a thread that cannot start
  makes `start()` fail as a whole (only an interpreter that cannot create
  threads at app start; the watchdog self-heal and Settings "Refresh"
  remain).
- **Review round 2 (Sonnet, read-only, over the round-1 fixes): no P1/P2;
  stop.** Fixed on the spot: a new default output now also pushes a
  pending refresh back; the log line is `audio_device_change_output` (it
  said `ignored`) and both lines carry the endpoint ID; one test also stubs
  the enumerator; every test client is closed by a fixture; docs no longer
  overstate the cache or the Bluetooth case.

## 2026-10-23 (five P4s the review found in the three overlay/tray/benchmark fixes)

- A stale "disabled while busy" in `controller-and-jobs.md` contradicted the
  unlocked Language button; the overlay's caption can differ from the snapshot
  when the saved language is not offered, and now says so (`overlay.md`); the
  tray's two edge cases are written down (`windows-platform.md`); the History
  column order lives only in `_BENCHMARK_HISTORY_COLUMNS`, the indexes and the
  row values derived from it; the two tray double-click tests use a 400 ms
  interval, since an 80 ms one failed on any stall past 80 ms between two emits.
  The caption claim is narrower than the review's wording: it names the first
  offered language while the provider sends its own stand-in, the same language
  only where the stand-in leads the list (Canary: German; checked, not for every
  provider).


## 2026-10-23: History retranscription review follow-ups

The independent review of the retranscription crash fix (entry further
down) found no P1/P2; its P3 findings on this path, fixed before v0.13.0:
- **A History reopened during a run never showed the new entry.** The run's
  refresh was bound to the History it was started from. Retranscribe, close
  it, close History, reopen History: the new one loaded its list before the
  save, and the refresh went to the closed one. The refresh now goes to
  `main`'s History presenter, which reloads whichever History is open when
  the run ends.
- **A failed run whose dialog was closed was silent**: the log said INFO
  `ok=False chars=0`. Now a WARNING with the reason, and when the dialog is
  gone by the time the failure arrives -- decided on the GUI thread, so a
  close at that moment cannot lose it -- the tray shows "Retranscription
  from History failed: ..." through the existing notification for a failed
  queued transcription. An open dialog shows the failure and nothing else
  does.
- **"Saved to history" after a refused history write** (pre-existing):
  `transcribe_audio_file` ignored `_append_transcript_history` returning
  None. It now fails with the reason and the transcript after it, as the
  unfinished-recordings path did, so the dialog still shows the text; a
  managed last recording is marked failed, not completed. The log and the
  tray never get the transcript (`transcript_history.failure_reason`).
- **Recorded, not fixed**: archive retention can delete the WAV of a queued
  retranscription (`docs/agents/known-limitations.md`, about 1 h).

## 2026-10-23: crash reporting review follow-ups

Same review, `logger.start_crash_reporting` and the quit:
- **Every Windows restart looked like a crash.** Measured with both
  messages sent to a Qt window: WM_QUERYENDSESSION emits
  `commitDataRequest` and answers 1; WM_ENDSESSION emits `aboutToQuit`
  synchronously and calls `quit()`. Windows may end the process once
  WM_ENDSESSION returns, before `app.exec()` returns, so the session never
  wrote its end line and the next start logged `previous_session_end
  clean_quit=no` and doubled the diagnostics copy. The first `aboutToQuit`
  handler now writes "quit started" into `crash.log`; with it and no trace
  the next start logs INFO `previous_session_stopped_during_quit` and the
  copy stays with the current session. A real shutdown was not tested.
- **A long dump lost the fault's name.** The excerpt kept the last 300
  lines, but faulthandler writes the header ("Windows fatal exception:
  access violation") first and the crashing thread last, after all others
  (measured; the review assumed the crashing thread came first). The
  excerpt is now the last dump, its first 20 and last 280 lines when longer.
- Smaller ones: the whole crash log is read (up to its 1 MB bound, not the
  last 256 kB, which missed a section with long dumps); the previous session
  is reported before `crash.log` is opened, so an open that fails no longer
  drops it; a session whose faulthandler could not be enabled is marked and
  not reported as a crash; the exception hooks call the hook they replaced
  even when logging raises; `CrashLog.path` was unused and is gone.
- **Qt's own messages reach the log** (`install_qt_message_logging`), at
  their type's level, at most 20 times per text with numbers ignored, and
  never recursing. "Timers cannot be stopped from another thread", printed
  right before the retranscription crash, had gone to a stderr the windowed
  build lacks.

## 2026-10-23: "Speak now" waits for the microphone's first block

Second half of the same report (entry below): the green said "Speak now"
once `capture.start()` returned, which proves nothing about the microphone.
- **What the green claimed and what held.** Painted after the attach or the
  cold `start()`, it was true for a healthy stream and for a starved callback
  thread (the audio waits in the 20 s buffer), and false for a device that
  delivers late or a stream that is dead but reported running: the overlay
  was green and nothing was recorded, for up to the watchdog's 12 s.
- **Now** `_invite_speech` holds the text under "Starting" until
  `AudioCapture.is_delivering_audio` -- a block arrived for this capture, or
  the warm stream called back within 2.5 block lengths before the attach --
  and the first block paints it. A delivering warm stream (the owner's
  setting) is green at once, as before; a healthy cold start about
  0.1-0.2 s later; a starved start stays slate until its burst, and its
  watchdog stage says "No audio from the microphone yet". Same overlay size
  for both Starting texts at 9 / 11.25 / 13.5 pt (measured with real
  widgets).
- **The announcement runs outside the capture's lock**: the slot reads
  `is_delivering_audio`, which takes it, and a signal emitted on the
  receiver's own thread runs the slot directly -- under the lock that was a
  deadlock (the regression test hangs without the change; verified by
  moving the call back).
- **A trade-off taken here, for the owner to confirm or reverse**: the
  2026-10-10 fix (an agent's choice, not the owner's) kept "Speak now"
  through a starved start because the audio is buffered. That is still
  true for a starved thread; this change trades a slower invitation in that
  case for never showing green while nothing records. If starts on the work
  laptop now sit on "Starting" for seconds, the log shows which case it is
  (`audio_capture_callback_slow`, `first_callback_ms`).
- **Review round 1 (Sonnet, read-only): no P1/P2.** Fixed on the spot: a
  NaN or infinite sample made the new level field raise inside `stop()`
  (P3: the recording never reached the controller, and a warm stream kept
  the dead capture attached) -- it now reads `invalid`, and the int16
  conversion maps non-finite samples to silence/full scale instead of an
  undefined cast; a test now announces the first block from another thread
  (every other test did it on the Qt thread, where the connection is
  direct, so a `DirectConnection` would have passed them all); the
  stopped-capture case of the announcement test now stops before any block,
  the only case the generation guard decides. Each new test failed against
  the code without its fix.

## 2026-10-23: first words missing with the warm stream: what the log could not say

Owner report from the slow work laptop (Defender XDR, often 100% CPU, run
from source, warm stream on): the first words of a recording are missing,
also from the saved WAV ("I only hear my voice after about 2 s"), and he
believes the overlay was green. Investigated from code and measured on
HomeBase; the laptop itself was not available.
- **No path paints "Speak now" before the capture runs.** Both start paths
  paint it after `capture.start()` returned, i.e. after the warm attach or
  the cold `start()`; before that the overlay is Idle (the press not yet
  handled) or the slate "Starting". What the green does not cover: a warm
  stream drops every block while no recording is attached, so whatever is
  said between the hotkey press and the attach is gone. Nothing bridges
  that gap on a healthy stream; only a callback thread stalled across the
  press brings the pre-attach seconds along in its burst (the 2026-10-10
  limitation, which adds audio rather than losing it).
- **Measured on HomeBase**: the start path from a press to the attach, with
  the real overlay and the real warm stream, took 0-16 ms idle (the message
  clock's resolution) and 0-62 ms under 16 CPU burners, 10 starts each. A
  main Python thread busy for 2 s delayed the running stream's callbacks by
  at most 19 ms idle and 102 ms under the burners (largest gap 168 ms), so a
  busy Qt thread alone does not starve the microphone. Cold starts on seven
  inputs (MME and WASAPI, 3 runs each): first block 103-175 ms after
  `start()`, everything since `start()` captured (deficit 0.10 s at the end,
  one block in flight), no leading digital silence -- but the onboard
  Realtek input ramps up: first block -96 to -107 dBFS, second -64 to -82,
  settled near -45 from the third to sixth (0.3-0.5 s). So at home nothing
  loses two seconds; on the laptop the cause is not known.
- **The log could not tell the candidates apart**, so it now can:
  `recording_start_timing` carries `press_to_handle_ms` and
  `press_to_capture_ms` (from the record hotkey's `MSG.time`; a warning at
  500 ms, `RECORDING_START_SLOW_MS`, shared with the slow-open warning), and
  `audio_capture_stats` carries `level_dbfs_by_second` (the level of the
  first three seconds of the recording; `zero` for digital zeros). A late
  attach shows as a large `press_to_capture_ms`; seconds that arrived quiet
  (a device ramp, a headset switching profile, the user starting late) as a
  low first level with no deficit; seconds that never arrived as a deficit.
- Not changed by this entry: no pre-roll (the 2026-10-10 decision rests on
  the start path being short, which the new field now measures in the
  field).

## 2026-10-23 (Benchmark History: a scroll bar that never went away)

- **Owner: "Benchmark tab first field has a scrolling bar that never
  disappears".** The first field is the Benchmark History list. Cause:
  `settings_dialog_benchmark._build_benchmark_history_box` set the vertical
  bar `AlwaysOn` (2026-10-09), so that the bar arriving with the row that
  outgrew the list could not take 12 px from a column and move it. Cost, never
  weighed against that gain: a bar with no range beside an empty list, and
  beside the owner's six runs, where the style's 30 px rows overflowed the
  147 px viewport of a 860x960 dialog by 33 px (measured with real widgets,
  not offscreen).
- **Fix, three parts that only work together.** The policy is Qt's default, as
  needed. Models moved from the third to the last column, so the 12 px come out
  of the one stretching column and nothing left of it moves (columns at x
  0 / 95 / 246 / 294 / 364 with and without the bar). The rows use
  `compact_table_row_height` (20 px), so six runs need no bar and seven fit.
  A bar that appeared without the first part would shift four columns by 12 px;
  one without the second would still show for six runs. Rejected: keep
  `AlwaysOn` and hide the track (reserved empty space), `ResizeToContents` on
  Models (as wide as the longest model list).
- Measured, 860x960: 0 and 6 rows no bar; 20 rows bar 12 px and Models 302 ->
  290 px, nothing else moved; zero Show, Hide or Resize events on the bar over
  three rebuilds of an overflowing list. `benchmark.md` has the table.
- An existing test encoded the old trade-off:
  `test_no_history_column_changes_width_when_rows_arrive` asserted that no
  column moves, which is exactly what `AlwaysOn` bought, so it was rewritten
  with the new rule (only the last column may move, by the bar's width).
- **Found on the way, fixed in its own commit: every Recorded and Status cell
  was elided by one pixel.** The screenshot taken to check the fix above showed
  "2026-10-06 ..." and "Completed with ..." in a default-size dialog, in the
  state before the fix too (checked with the old module in a scratch copy).
  The pinned widths counted the item's two margins but not the pixel the grid
  line takes from each column; the delegate's own `sizeHintForColumn` needed
  95 / 125 px where the columns were 94 / 124. The old width test used the same
  formula as the code, so it passed. The new test compares `sizeHintForColumn`
  with the width, failing at 9, 11.25 and 13.5 pt before the fix.

## 2026-10-23 (opening Settings from the tray double-click surfaced the overlay)

- **Owner: "overlay always comes to the front when I open the settings, why?"**
  Nothing in the settings open path touches the overlay (`open_settings_dialog`
  and `_present_dialog` in `main.py` were read, as were the dialog's
  `showEvent` and `reload_from_store`; `settings_dialog*.py` has no overlay
  call, only comments and hotkey labels). The only caller
  is the tray's `Trigger` handler (`main._create_tray_icon`,
  `on_tray_activated`), which calls `controller.bring_overlay_to_front` ->
  `OverlayUI.reveal_temporarily(OVERLAY_ERROR_REVEAL_MS)`. The question was
  whether a double-click ever delivers a `Trigger`: it does. Measured with the
  app's own `WindowsTrayIcon` in a throwaway process, found through
  `Shell_NotifyIconGetRect` (the hidden-icons chevron's rectangle while the
  icon is hidden) and the flyout's UI Automation tree, then a real mouse
  double-click: `Trigger`, `DoubleClick`, `Trigger` at 0, 93 and 94 ms. The
  first click revealed the overlay before Settings opened, the trailing one
  right after, over the dialog.
- **A `Trigger` now waits out the double-click interval** and a `DoubleClick`
  cancels it; the `Trigger` that trails a `DoubleClick` is dropped. Cost: a
  single click shows the overlay 500 ms late (system setting). Kept, not
  removed: the single-click reveal is deliberate (keyboard-free dictation,
  `windows-platform.md`). Measured with real widgets, a floating overlay below
  a normal window: before, overlay topmost above the dialog and the window
  after two reveals; after, dialog, window, overlay with no reveal.
- **Not changed, and why it matters for the owner:** his stored overlay is
  Pinned (`overlay_always_on_top` true in his `settings.json`), and a pinned
  overlay is topmost: above any normal window, the Settings dialog included,
  with or without a reveal (measured). If the overlay covers Settings while
  Pinned, no click handling changes that; it is an open design question
  whether Pinned should step behind a dialog he just opened.
- Not verified: the fixed handler under a real shell double-click (the second
  run of the experiment found the taskbar's UI Automation tree empty and was
  abandoned); the fixed code was driven with the measured sequence in-process.

## 2026-10-23 (overlay: the Language button stayed locked while jobs ran)

- **Owner: "cannot change the language in the overlay when a transcription is
  active (have to wait for the queue to empty)".** Cause, verified in the code:
  `OverlayUI.set_state` set `_language_change_blocked` for Listening and
  Processing, which disabled the button and made `_select_language` return.
  The lock dates from 2026-07-06, when a pick reset the cached transcriber;
  since 2026-08-02 the language is a per-request parameter and every job keeps
  the snapshot taken when its recording started. The 2026-10-09 entry below
  ("a queued recording keeps the language it was recorded in") verified the
  controller and concluded that nothing needed changing -- it never looked at
  the overlay, whose button was greyed for exactly the time the owner needed
  it (Processing lasts while any job runs).
- **The lock is gone; a pick always applies to the next recording** (batch and
  streaming alike, tested for both at the controller). While a recording is
  Listening the button reads `Next: German` instead of `Lang: German` when the
  selection differs from the language the recording began under, with a
  tooltip naming both; it is pinned at the widest of the two captions, so
  nothing moves (real widgets: overlay 470x144, button 152x22 at (303, 39) in
  every state). Decision and rejected alternatives: `docs/agents/overlay.md`.
- Negative control: letting the stop read `self._settings` instead of the
  start-of-recording snapshot fails both new controller tests.
- Rechecked after merging main (3c7ffd5): the model-aware list
  (`_offered_language_modes`) and `set_language_mode`'s validation change
  nothing here, since the overlay only offers what the controller sends and a
  list that shrinks mid-recording leaves the recording's own language in the
  `Next:` tooltip; Retry now pins the recorded language, which the tooltip
  already promised ("recordings already made ... keep theirs"). Real widgets
  with the new `Not inserted` / `Check window` warning words: overlay 470x144,
  button 152x22 at (303, 39) in all nine states measured.

## 2026-10-23 (the update download had the retranscription's crash on Cancel)

Searched every `threading.Thread` started by a Qt object for the shape of the
History retranscription crash (a worker capturing a dialog that is `exec()`ed
or deleted on close). One more had it: `UpdateDownloadDialog` is `exec()`ed by
`show_update_available_dialog` and its worker captured `self`, so Cancel during
a download left the worker holding the dialog's last reference until the
download noticed the cancel, then destroyed it on the worker thread. Same fix:
plain values and a `GuiThreadReporter`; `_DownloadSignals` went. The test fails
without the fix (the cancelled dialog stayed alive). The others are safe as
they stand: the Settings dialog and the unfinished-recordings notice are held
for the whole session and never deleted on close, so no worker can hold their
last reference or emit into a deleted one.

## 2026-10-23 (the History retranscription crash: a worker held the closed dialog)

Owner's report: History (from the overlay) > Retranscribe, the dialog closed
during the run, then another entry of the same recording deleted -- crash.
Reproduced with a probe driving the real `HistoryDialog` and
`RetranscribeDialog` with a fake controller, the app kept alive on last-window
close as in `main.py` (`docs/agents/persistence-and-history.md`):
- **Cause 1 (the owner's sequence):** PySide6's `QDialog.exec()` hands the
  dialog back to Python ownership, so it dies with its last Python reference
  although it has a parent. The worker closure captured `self`; after Close it
  held the last reference, and the end of the run destroyed the dialog on the
  worker thread: "QObject::killTimer: Timers cannot be stopped from another
  thread" (its elapsed timer still ran), then "Fatal Python error: Aborted" or
  an access violation (2 of 4 runs; every run printed the warnings). History
  staying open is what makes the worker the last owner; closing History first
  deletes the child on the GUI thread instead.
- **Cause 2:** a progress emit on the dialog while History's
  `WA_DeleteOnClose` deleted it raised `TypeError(' only accepts 0
  argument(s), 1 given!')`, which `_emit`'s `RuntimeError` guard let through,
  and the process aborted (2 of 4 runs at one progress line per ms).
- **Not a cause:** deleting the other entry. `delete_entries` never touched
  audio and still does not (now logged, and documented); the transcript was
  always saved by the controller on the worker thread.
- A first probe version reported a "starved" worker after History closed; that
  was the probe's own app quitting on last-window close. Probes of Qt
  lifetime must set `setQuitOnLastWindowClosed(False)` like `main.py`.
- **Fix:** `gui_thread.GuiThreadReporter` (weak reference, one dispatcher owned
  by the application, call queued to the GUI thread and dropped for a dead
  receiver); `RetranscribeDialog` hands the worker only the reporter, History
  a module-level callable with the controller and its own reporter, which
  refreshes the list when the run ends (`produced_transcript` and the post-exec
  reload went, the refresh covers both cases). A failed `Thread.start` now
  ends the run with a message instead of a dialog stuck in "Transcribing...".
  Both ends of a History retranscription and every history delete are logged.
  After the fix: 6/6 and 8/8 probe runs clean, entry saved, 963 progress
  reports to the deleted dialog dropped.
- Tests fail without the fix for the stated reason (the closed dialog is kept
  alive by the run): the dialog-level test and the History-level test of the
  owner's sequence; the latter first used `findChild`, which (measured) kept
  the child alive through its parent and failed even with the fix, so it looks
  the dialog up through `topLevelWidgets()`.

## 2026-10-23 (a crash leaves a trace: crash.log, exception hooks, the previous session in diagnostics)

Owner's report: after a crash and a restart only post-restart logs existed,
and `dictation.log.1` was "completely outdated". Checked in the code and with a
probe that crashed a session natively and restarted it (throwaway folder):
- **The log is not overwritten on restart.** `RotatingFileHandler` appends,
  flushes every record, and rotates only by size (1 MB, three backups). The
  owner's own `dictation.log` held the sessions of 17 and 22 October, so
  `dictation.log.1` is simply an older 1 MB chunk. Explorer also shows a stale
  size and date for the file the running app holds open (measured: the listing
  said 18 October and 565 kB until a handle was closed, then 23 October and
  639 kB), which makes the live log look outdated too.
- **What was really missing:** nothing records a crash in native code (an
  access violation ends the process before any Python handler runs; the probe's
  log simply stopped), uncaught exceptions went to a stderr the windowed build
  does not have, the History retranscription and delete paths log nothing, and
  "Copy diagnostics" copies only the current session -- after a restart, exactly
  "only logs after the restart".
- **Changed** (`docs/agents/controller-and-jobs.md`): `logger.start_crash_reporting`
  enables faulthandler into `logs\crash.log` for the process lifetime with a
  start and an end line per session; the next start logs `previous_session_end`
  with the trace when the previous session did not quit cleanly or left one,
  and "Copy diagnostics" then starts one session earlier. Uncaught exceptions
  from any thread, Qt slots and unraisable contexts are logged with their
  traceback. The quit watchdog writes into `crash.log` instead of a second
  handle on `dictation.log`, whose rename Windows refuses while that handle is
  open (a rotation during the quit dropped every later line).
- Tests: a restart keeps the previous session's lines; a subprocess crashed by
  `faulthandler._sigsegv()` leaves its stack in `crash.log`, the next start
  logs it and the diagnostics copy reaches the crashed session; only a session
  without its end line is reported; the size bound; the three hooks log and
  hand on.

## 2026-10-23 (review round 4 of the Retry work: the mode waits for the microphone, the copy may fail)

Round 4 over `d009937` found no P1 or P2 (the Retry strand meets the stop rule);
its P3/P4 findings, fixed with tests that failed against the committed
controller for the stated reason (18 of the 24 new or changed cases; the rest
are controls, and one test only pins what the docs now say),
`docs/agents/controller-and-jobs.md`:
- **P3: the concurrent mode was applied before the start was known to
  succeed.** `_apply_concurrent_mode_to_jobs_in_flight` ran near the top of
  `start_recording`, before the refusals (a model still loading, streaming
  unavailable, a preload failure) and before the microphone opened, so a refused
  start or a failed open still demoted (history) or stopped (cancel) every job
  in flight for a recording that never began. It is applied after
  `_start_streaming_recording` / `_start_batch_recording` return with the capture
  set, which both starters do only on success. Reasoned rather than assumed: the
  Qt thread is blocked while the microphone opens, so the only delivery that can
  slip in before the mode is during the 25 ms event drain, and a result held then
  counts as finished before the recording started. Checked for the same pattern
  in the gap and import roads: they run after the mode, no change.
- **P4: a failed copy completed the managed slot.** For a fallback retry whose
  copy could not be written, `_mark_last_recording_completed` completed the slot
  and deleted the only audio; the gap and import roads already kept it (failed
  mark), the fallback road now does too
  (`_LANGUAGE_FALLBACK_KEPT_RECORDING_MESSAGE`). A fallback that is kept this
  way lives until the next dictation or restart; the tray says so.
- **P4: the fallback notice could promise History that did not exist.** It was
  sent before the History write; with `_append_transcript_history` answering
  None it still pointed to Retranscribe in History. It is sent by
  `_announce_language_fallback` after the write on both roads, with three
  wordings (entry, copy without entry, no copy). `find` answering None after a
  save is now logged as a warning.
- **P4: the copy could take a finished transcript down.** The keep call ran
  before the History write and caught only `OSError` and `ValueError`; anything
  else escaped `_on_transcription_ready`. `_keep_audio_in_recordings_folder`
  now catches `Exception` at its two steps (logged with the traceback) and never
  raises; the import road's file read too.
- **Docs that had gone stale:** `docs/agents/text-insertion.md` said a pending
  streaming finalize is stopped by a retry (it is refused); the comment in
  `_on_transcription_failed` said the deferral "ends in is the token set"
  (it defers unless the token names a registered retry); the claim that a
  cancel-mode retry's recording stays for another Retry holds only until a
  result arrives, and a late result resolves it
  (`test_in_cancel_mode_a_stopped_retry_keeps_its_audio_until_a_result_arrives`).

## 2026-10-23 (a transcript with a gap marker keeps its audio in a copy, not in the one slot)

The round-3 entry below says a gap transcript has the same hole as the fallback
retry's audio had, which I had taken as precedent in round 2 without checking
it. It does: the gap's audio was the managed last recording, kept by marking it
failed, and that slot is replaced by the next dictation, so the stretch the
marker names was gone as soon as the user dictated again (the next start already
spared it, `main._complete_unless_gap`). Closed the way the fallback retry's was
(`docs/agents/controller-and-jobs.md`, `docs/agents/remote-providers.md`):
- **A dictation or retry whose transcript has a gap keeps a copy.**
  `_on_transcription_ready` calls `_keep_audio_of_a_gap_transcript` before
  either road writes the History entry, for a job that links no file yet. The
  copy goes into the recordings folder through
  `_keep_audio_in_recordings_folder` (now shared with the fallback retry and
  taking the recording's id, time and language instead of a job), the entry
  links it, and `_mark_last_recording_completed` completes the slot unless no
  file is linked. With "Archive every recording" the entry already links the
  archive's file: no second copy, and the slot completes as well. Where the copy
  cannot be written the managed recording stays marked failed, as before.
- **The import of the managed last recording does the same**
  (`_keep_audio_of_an_imported_last_recording`), so the Import tab's gap result
  is no exception. A fallback retry that also has a gap makes one copy.
- **Decided not to add a tray notice for a gap.** The marker is in the pasted
  text and in History, a gap had none before, and a Warning toast per gap is a
  new surface for the owner to decide; adding it is about ten lines
  (`busy_overlay_error`, like the fallback retry's). The cost of not having it
  is that the user does not learn that Retranscribe in History now reaches the
  audio, and that a copy sits in the recordings folder (no count prunes it,
  like every file kept there) although "keep last recording" is off.
- Tests failed before the fix for the stated reason (the entry linked no file;
  the slot stayed failed): in `tests/test_controller_queue.py` the copy and the
  link, the next dictation and the next start, the background road, the archive
  case, the failed copy and the negative controls; in
  `tests/test_controller_coverage.py` the import road and its failed copy. The
  older `test_an_imported_last_recording_with_a_gap_is_kept` asserted the
  opposite (slot failed, nothing linked) and was rewritten.

## 2026-10-23 (third review of the Deepgram cap: three test gaps, two doc slips)

The review of `ed5db71` found no P1/P2; test and documentation only, no change
to `deepgram_provider.py`.
- **P3: nothing pinned that real audio restarts the idle count** (`idle_s = 0.0`
  in the sender's audio arm). Replacing it with `pass` kept all 91 other tests
  green, because the test that resumed audio after the cap went away with the
  old behaviour. New test `test_real_audio_restarts_the_count_of_a_gap`: a block,
  7 empty waits, a block, 7 empty waits, a block, the sentinel -> 14 KeepAlives
  and no error; without the restart the second gap hits the cap at the 11th
  wait in total. With the mutation it is the only test that fails (the sender
  ends the stream at the fourth wait of the second gap, so 5 of the 17 expected
  frames never go out).
- **P4: the stop-after-the-cap test did not say what the stop must not do or
  how fast it must be.** It now asserts that no `Finalize` or `CloseStream`
  follows the sender's last frame and bounds the stop at 1 s instead of 3 s.
  Mutations on the real source: `if not drained:` -> `if False:` in
  `_finalize_stream_control` fails the new frame assertion (the socket got
  Finalize and CloseStream); removing `not send_thread.is_alive()` from the
  second loop of `_drain_stream_sender` fails the 1 s bound (the stop waits the
  2 s drain timeout). The old 3 s bound would not have caught the second one: 2 s
  fits inside it (reasoned, not run).
- **P4 docs**: the entry "2026-10-17 (second review of the Deepgram cap: the
  sender ends the stream itself)" said an abort makes the cap find no matching
  session. `_stream_session_matches_locked` is true for every state but idle, so
  it stays true while retiring; what silences the cap is `abort_stream`
  clearing `_stream_on_error` and setting `_stream_send_queue` to `None` (the
  sender returns at its top-of-loop check). Corrected there. The older entry
  "2026-10-17 (review of the Deepgram KeepAlive: it must not hide a dead
  microphone)" now carries a line saying the second review supersedes its fix.

## 2026-10-17 (review round 3 of the Retry work: the kept recording, the mode, the wait)

Round 3 of the independent review (main `5b4ac4a`) found one P2 and three
smaller points in my round-2 commits, each reproduced by the reviewer with real
futures and again by a test here that failed for the stated reason before its
fix (`docs/agents/controller-and-jobs.md`).
- **P2: the "kept" recording of a fallback retry survived neither the next
  start nor the next dictation, although the tray promised it.** Round 2 kept
  the managed recording itself, marked failed like a gap transcript's. That is
  one slot: the next dictation replaces its WAV, and the next start finds the
  failed recording recoverable, finds the retry's History entry by its
  recording id (`main._last_recording_already_transcribed`) and completes it --
  `_complete_unless_gap` spares only a gap marker -- which deletes the WAV with
  "keep last recording" and "save all recordings" off, their defaults. My
  tests checked the state right after the delivery and never the next start,
  and I took the gap transcript as precedent without checking that it has the
  same hole for the next dictation. The fix is the one the restart road
  already uses: at delivery the audio is saved as an unfinished recording and
  moved to the recordings folder under its own name (`save` and `move_to` of
  `UnfinishedRecordingStore`, the pair `_retain_unfinished_audio` uses), a
  name that no recordings count prunes, and `job.source_audio_path` links it
  from the History entry, which is what Retranscribe resolves. The managed
  slot completes as for any success, so `mark_failed`, the slot-matching check
  and the "newer recording replaced it" wording are gone. The notice is one
  sentence pointing to Retranscribe in History, and says the audio could not
  be kept where the write failed. Tests cover the entry's link and the
  copy's bytes, the next start (`_offer_unfinished_recordings` offers nothing
  and the link still resolves), the next dictation, the failed write, and a
  recording that fell back nowhere (no copy, no link, no notice).
- **P3: a new recording applied the concurrent mode to the retry instead of
  the dictation in flight.** `_apply_concurrent_mode_to_active_job` acted on
  `_active_request_token` only. Until the Retry work every older job had met the
  mode when a later recording started while it held the token; a Retry takes
  the token without a recording, so the dictation that was in flight before it
  (N2) was skipped: history-only, N2 still pasted; cancel, the retry was
  stopped instead of N2. It is now `_apply_concurrent_mode_to_jobs_in_flight`
  and acts on every job that is computing (not aborting, not waiting for its
  paste). Decision, with its reason: the running retry is covered too. The mode
  is about transcriptions in flight when the user starts dictating again, not
  about which one the overlay shows, so a retry left out would paste into its
  old window during the new dictation in history-only mode, or keep running in
  cancel mode. Alternative: exempt the retry, which would keep it pasting; say
  so if you want that. A cancel-mode retry's late result still goes to History
  and its recording stays for another Retry.
- **P3: a dictation that finished before a running retry waited for it.**
  `_should_defer_background_insertion` held every finished result while any
  job held the overlay's token. For a normal newer dictation that is right
  (the live session, token order, one coalesced paste), but a retry is an
  older recording's text: N2 sat as "Pending insert" until the retry ended,
  minutes with a local model. A job now carries `is_retry`; while a retry holds
  the token nothing is deferred for it, N2 pastes at once and the retry pastes
  when it is done. Behind a newer dictation nothing changes (the control test
  pins it). This needed no design change; one field and one condition.
- **P4: after Cancel on a queued retry the overlay said "Transcription
  canceled." while the dictation behind it kept transcribing.** The text is now
  "Retry canceled." for a retry (`_canceled_text`, in `cancel_current_action` and
  `cancel_queued_transcription`); clearing the whole queue keeps the general
  text, since everything stopped.

## 2026-10-17: review of the package back-off and the preload line

One review round (Sonnet) over the two entries below found no P1 or P2; the
P3/P4 findings fixed on the spot:
- **Only a failure of npm or of what it installed backs off**
  (`_UpdateFailed.back_off`). The first version recorded every failure, so a
  user who closed the editor holding `node_modules` open, or installed npm,
  still waited a day. A cause on this PC now retries at the next start, and its
  notice says so ("at its next start"). This narrows the lead's wording ("after
  a failed update") to the failures a retry within the day would only repeat.
- **One failed probe no longer overrides the back-off.** A slow, loaded PC can
  time a working tree's import probe out once, which then forced the npm run
  the back-off exists to spare; `_check_js_runtime` now looks twice before it
  forces.
- **A record that crashed the sync now counts as none**: a failure time with
  more than ~309 digits (`OverflowError` in `float()`) and JSON nested deeper
  than the parser descends (`RecursionError`, which `except ValueError` does not
  catch). Both crashed every Cohere/Granite start until someone deleted the
  file -- the opposite of "a damaged record never blocks an update".
- The preload worker clears its cancel hook and its progress callback in two
  separate `try` blocks, so a failing first clear no longer skips the second.
- Untested guards got tests: a retired preload's update line neither shows nor
  replaces the current one's, and another checkout's record neither holds this
  one back nor is deleted by its success.
- The tests for the first three fixes failed first (7 failures), then passed.
  The guard tests passed from the start, since the guards existed; removing
  the generation check on write, on read, or the record's root comparison
  each made its test fail.
- Left as they are: an old tree that passes the import probe but no longer
  suits a pulled runner can fail Cohere/Granite at transcription time for up
  to the day (reasoned, recorded in `known-limitations.md`); after an npm
  failure the update line stays until the runner's next line, about a second;
  a first install that fails retries at every preload (no tree to fall back
  on, by design); Cancel during npm takes effect only once npm ends.

## 2026-10-17: the startup preload shows the JavaScript package update

The second open question of the source-checkout package update, decided by the
lead on the owner's behalf together with the back-off below.
- **The startup preload shows "Updating the JavaScript packages ..."** instead
  of "Loading '<model>' into memory." while npm runs. With "Keep ONNX model
  loaded" on (the default) the first runner starts in the preload, and the
  preload worker gave the transcriber no progress callback, so the update was
  invisible there for 11 s to over a minute.
- The worker now records the runtime's progress lines per generation
  (`_note_preload_progress`); the 600 ms poll, the only writer of the preload
  line, shows the update line while it is the latest one and falls back to the
  load line with the next one (packages updated, or "Starting ONNX runtime"
  after a failure). Nothing new paints the overlay, so the poll's rules -- no
  paint over a live session, Done, Error or a line being read -- hold
  unchanged. No Cancel sentence on that line: npm cannot be aborted. The text
  is one constant (`config.NODE_PACKAGES_UPDATING_TEXT`) for the dictation
  start and the preload, and the worker's `finally` clears the progress
  callback with the cancel check, because the runtime is shared and cached.
- The test drives `_preload_model_worker` with a transcriber that reports the
  update; before the change it saw "Loading 'cohere-transcribe-03-2026' into
  memory." while the update ran. An existing test caught the first draft's
  renamed log line ("Failed to clear the preload transcriber hooks"): it
  checks that a failed clear is logged as a cancel-hook failure, so the line
  names both hooks.

## 2026-10-17: a failed JavaScript package update backs off for a day

One of the open questions left by the source-checkout package update (entry
"a source checkout updates its JavaScript packages by itself", further down)
was decided by the lead on the owner's behalf: his work PC is slow, Cohere is
his main model there, and whether its network reaches the npm registry is
unknown. Quitting during an update stays as it is (npm finishes on its own,
`docs/agents/known-limitations.md`).
- **A failed update waits 24 h before npm runs again for the same lock.**
  Before, every start retried, and each retry delayed that session's first
  Cohere start by as long as npm takes to fail -- 71 s measured against an
  unreachable registry, up to the 600 s bound for a connection that hangs.
  The record (`app_paths.node_packages_back_off_path()`) names the checkout,
  the lock's SHA-256, the time and the reason. A changed lock tries at once,
  since the next `git pull` may be the fix. Every failure records, the cheap
  ones too (npm not found): one rule to explain instead of a list of
  exceptions, and a tree that does not load is never held back anyway --
  `_check_js_runtime` probes after a backed-off sync and runs the update
  regardless when the import fails, because such a tree leaves the models
  unusable whatever happens. A damaged record, a record from another lock or
  checkout, or a failure time in the future (a clock set back would otherwise
  stretch the wait) counts as none; the record is disposable, so the next
  failure writes over it.
- **The tray notice says when the next try comes** ("the app tries again
  after 2026-10-18 14:05", local time), and a session that is held back still
  gets its one notice with the stored reason: the user learns once per
  session that the models run on old packages, not only on the day of the
  failure.
- Tests were written first and failed for the stated reason: 14 failures for
  the back-off (the API did not exist, a second start ran npm again, a
  damaged record path, the notice text). A real run on HomeBase, in a
  throwaway checkout with a working 4.3.0 tree, the current lock and an npm
  that could reach no registry: the first start failed in 1.9 s, wrote the
  record and notified "... tries again after 2026-10-18 19:58"; the second
  ran no npm (0.2 s), notified again with the stored reason, and 4.3.0 stayed
  in use.

## 2026-10-17 (review round 2 of the Retry work: what a retry stops, the fallback language, the double click)

Round 2 of the independent review (main `35cd764`) found no P1 or P2 and five
smaller points; each was reproduced by a test that failed for the stated reason
before its fix (`docs/agents/controller-and-jobs.md`, `docs/agents/overlay.md`).
- **P3: a Retry stopped whatever held the overlay's token, not the jobs of its
  own recording.** (a) A changed-request retry R2 left R1 running when R1 had
  lost the token (a newer dictation was recorded and cancelled, or is still in
  flight): both delivered, two history entries and two pastes of one text.
  (b) Older than the Retry work: a Retry for an old failure stopped the newest
  dictation when that held the token, which then went to history only and was
  never pasted. Reproduced with the three sequences (R1 `aborting` stayed False;
  the newest job's `aborting` became True). A Retry now stops every non-aborting
  job working on the slot's recording (`_live_jobs_of_the_slot`, the filter
  `_running_retry_of_the_slot` already had) and no other. The retry takes the
  overlay's token as every submit does, so it keeps its Processing and Cancel
  cancels it; the newer job becomes a queued one. What it costs: one worker, so
  the retry starts when the running job ends. One job cannot be left running,
  a pending streaming finalize: only its foreground result clears
  `_streaming_recording`, so with the token moved away the session would stay
  open and refuse every new recording. The Retry is refused with a tray note
  until the finalize has ended instead (before, it stopped the finalize, which
  is the diversion again). Not tested on a real stream: the refusal is shown
  with the fake streaming transcriber. Two older tests had pinned the
  diversion as intended behaviour ("a retry stops the transcription in flight";
  "the newer recording is marked canceled by the retry") and failed once the
  rule changed; I only found them when the wider test files ran after the
  merge, so they were rewritten in a follow-up commit rather than with the
  change.
- **P3: a fallback retry left no lasting trace.** The recorded language was not
  offered, so the transcript came out in another language than the speech; the
  Processing line that said so was overwritten by the first provider progress
  line, History stores no language, and with "keep last recording" off the WAV
  was deleted after the success, so Import's "Use last recording" could not
  redo it in the right language. Reproduced on both roads (the managed state
  was gone after the delivery; no notice; the unfinished file was deleted).
  Fix with the gap transcript's own mechanism, no new one: the job carries
  `language_fallback_from`, its delivery marks the recording failed instead of
  completed (which keeps the file) while the managed slot still holds it, and
  one `busy_overlay_error` tray notice names the language that ran and where
  the audio can be redone. Where a newer recording took the slot the notice
  says the audio is no longer offered instead of promising it. After a restart
  the file is kept as the settings keep any recording, and in place where they
  would delete it, so History's Retranscribe still offers it. Decision: the
  restart road has no tray notice per row, because the dialog row already
  names the language (see the row-wording bullet below) and a toast per row on
  top of an open window would be noise; say so if a toast there is wanted too.
  (Superseded for the in-process road by round 3, entry above: marking the
  managed recording failed kept nothing past the next start; the audio is now
  copied to the recordings folder and linked from the History entry.)
- **P4, reproduced: the fallback named a language that did not run.** When the
  recorded language was not offered, a retry used "the selected language" as it
  stood in the settings. A selection the engine does not offer either stays
  saved when the engine is switched (the overlay's menu only shows the engine's
  first language instead), so a stale Afrikaans on Deepgram nova-2 was named in
  the overlay text and the startup notice while the provider's own
  normalization ran Auto. Reproduced on both roads (`'af' == 'auto'` failed).
  One decision now serves both: `_language_a_retry_runs_in` returns the language
  that runs and whether it is the recorded one -- the recorded language where
  offered, else the selection, else the engine's first language, the overlay's
  own rule -- so the language named is the language the provider receives.
  `_recorded_language_offered` is gone (it was the first half of this).
  The overlay text for the clamped case reads "the selected language (Afrikaans)
  is not offered either, so using Auto"; the log line says `using=`.
- **P4, reproduced: the startup notice computed the language note inside the
  transcription's `try`, and its row did not say which language ran.** A note
  that raised (the settings could not be read) became the row's failure and the
  recording was never sent; the dialog's worker now asks through
  `_language_fallback`, which logs a failing note and leaves it out. The note
  is a pair of labels (`("English", "Auto")` or `None`) and the row words it:
  `Transcribed in English, in History (Auto is not offered by this model)`,
  where it used to say `(English; Auto not offered)`. Measured on the real
  desktop widgets: the wording is 357 px in the 455 px status column for
  English/Auto, and 443 px for the longest language label twice (Haitian
  Creole), so it is not elided; a test pins that against the column's width.
  The tooltip adds that the recording is kept and where to redo it.
- **P4, reproduced: the Cancel guard armed on every exit of the slot from
  Retry.** Round 1 armed `_cancel_ignored_until` in `_sync_action_slot` when
  the slot stopped showing Retry, to drop the second click of a double click.
  Pressing the record hotkey from an Error with Retry (-> Listening, Cancel
  where Retry was) armed it too, so a real Cancel click within 500 ms was
  dropped; the test paints that and failed with `[] == [True]`. The guard is
  now armed by the click itself (`_retry_button.clicked` ->
  `_on_retry_clicked`), the `_retry_in_slot` flag is gone, and a refused Retry
  needs no special case (the overlay stays on Error). The test also patched
  the global `time.monotonic`, which every other reader of the clock in the
  process saw; it now patches the module-local `overlay_ui.monotonic`
  (`from time import monotonic`).

## 2026-10-17 (round 2 on the not-inserted warning: three P4s)

The second review of the severity rule (`d507947`) found no P1 to P3 and three
P4s. Each was reproduced first by a test that failed for the stated reason
(`tests/test_controller_not_inserted_warning.py`; `docs/agents/overlay.md`,
`docs/agents/text-insertion.md`).
- **The preload progress poll turned a red failure orange again.** The poll
  refreshes an Error on screen only when it is the offer the painter itself
  wrote, which it knows from `_offer_painted = ("Error", painted)`. The red
  variant of the severity rule set the same record, so a failure painted over
  a pending offer (a refused start, a setting that was not saved, a hotkey
  that did not register) looked like an offer to refresh: while a preload ran,
  the next poll, at most 600 ms later, repainted the progress line in orange
  over it and the failure text was gone before it could be read. Reproduced
  with a running preload and three failures: all three were repainted, three
  times in three polls. Fix: `_paint_status_keeping_offer` records the paint
  only when it is informational (`None` for a failure), so the poll treats a
  failure like any other result it must not paint over. The preload's start
  line is informational, so it is still refreshed, and so is the progress
  line after a failure is replaced; a test pins both. Not a flag next to the
  tuple: the record has exactly one reader (`_offer_painted_is_on_screen`)
  and "nothing recorded" already means "not the painter's to refresh".
- **The single-writer guard could not see `warning=None`.** `FakeOverlay`
  refuses an Insert offer painted without the `warning` key, which stopped a
  writer that forgot it, but since the red variant passes `warning=None` a
  second writer that passed `None` itself satisfied the check. A source-level
  test (`test_only_the_one_writer_names_the_insert_action`) parses
  `controller.py` and requires `OVERLAY_ERROR_ACTION_INSERT` to be named in
  `_paint_not_inserted` and nowhere else. Negative control: one extra
  reference at module level made it fail with the message naming the helper;
  removed again.
- **A background failure hid a pending offer** (older than the warning work).
  `_report_background_failure` painted a plain Error when no session owned the
  overlay, with no transcript and no Insert. A queued job failing while an
  earlier job's insert offer was pending (an offer stays pending until a new
  recording starts, an insert succeeds or Clear is pressed) took Copy and
  Insert off the screen, and the "Still not inserted" text came back only
  with the next status writer. It now goes
  through `_paint_status_keeping_offer("Error", ...)` when an offer is
  pending: red, the offer kept, like every other failure over an offer. The
  trade-off is the overlay's single action slot: Insert and Retry cannot both
  show, so the failure's Retry button gives way to Insert. Its text says
  "use Retry transcription in the tray menu" instead of "use Retry", since
  the audio is kept and the tray's entry reaches it; the tray notification
  keeps the old wording because it names no button. Chosen over keeping Retry
  because the offered text is the user's own pending words, while Retry has
  the tray as a second road. With no offer pending nothing changed (the
  existing test for that case still passes).

## 2026-10-17 (second review of the Deepgram cap: the sender ends the stream itself)

Structural change first: the sender no longer logs and keeps waiting at the cap;
it ends the stream, through the failure path a failed send already takes, and
returns. Supersedes the "Past it, it writes neither KeepAlive nor silence frame
... Deepgram closes after its own 10 s" part of the entry "2026-10-17 (review of
the Deepgram KeepAlive: it must not hide a dead microphone)".
- **The finding (P3, reproduced by the lead on a fake server)**: at the cap the
  sender only logged and `continue`d, so the dead-microphone error still
  depended on Deepgram closing the socket. A vendor window longer than 10 s
  after audio (the NET-0002 window has no documented length), or a proxy that
  holds the TCP connection, would leave the overlay on "Listening" until the
  hotkey; and when the socket did close, the user read the vendor's close
  reason ("WebSocket connection closed unexpectedly.") although the app knew
  the cause.
- **The fix**: the first wait past `_STREAM_KEEPALIVE_MAX_GAP_S` (the 11th 3 s
  wait, 33 s after the last block; ten KeepAlives went out before it) logs a
  WARNING, records a `TranscriptionError` through
  `_record_stream_error(..., notify=True)` and returns. The user reads
  "Deepgram streaming failed: The microphone delivered no audio for more than
  30 seconds, so the stream was ended." -- the number is `int` of the constant,
  and "Deepgram streaming failed:" is the prefix `_format_stream_error` puts on
  every streaming failure, so the lead's suggested "... so the Deepgram stream
  was ended" would have said Deepgram twice. There is no resuming after the cap
  (the earlier "audio after the cap restarts the count" behaviour is gone): the
  stream is over and the recording is kept for Retry.
- **Checked end to end, not assumed.** Reading: the provider's callback is the
  controller's `_on_runtime_error`, which emits `stream_runtime_failed`; the
  slot `_on_stream_runtime_failed` ignores a retired session's token and a
  failure after the stop (the finalize reports that one), otherwise runs
  `_on_transcription_failed` (capture stopped, audio persisted and held for
  Retry, recording marked failed, red Error with the Retry guidance). Exactly
  once because `_stream_error_reported` latches per session, `_on_close` only
  notifies when no error was recorded yet, and the controller clears the
  session token on teardown. A stop that begins first clears the callback
  (`stop_stream` does it before anything else), so a cap landing during a stop
  is recorded but not reported, and the stop raises it when it has no text; the
  drain finds the sender thread dead (`_drain_stream_sender` checks
  `send_thread.is_alive()`) and gives up without waiting for it, so the stop
  does not hang (the test bounds it at 1 s since the third review, which tells
  it from the 2 s drain timeout a live sender would cost). An abort does not
  make the session stop matching: `_stream_session_matches_locked` is true
  for every state but idle, retiring included. The cap stays quiet for two
  other reasons: `abort_stream` clears `_stream_on_error` first, so
  `_notify_stream_error` finds no callback, and it sets `_stream_send_queue` to
  `None`, so the sender returns at its top-of-loop check
  (`self._stream_send_queue is not send_queue`) before it reaches the cap
  branch at all. Run for real: a controller test
  (`test_a_dead_microphone_ends_a_deepgram_stream_once_and_keeps_the_recording`)
  with the real `DeepgramTranscriber` on its fake socket and the real sender
  thread (the socket stays open and silent, a cap of 120 ms) sees one
  `stream_runtime_failed`, the capture stopped, the audio saved for Retry with
  one failure mark, one red Error carrying the message, the socket closed by
  the teardown, and no second report after the socket's own close. It was
  written after the fix, so its red state is shown by mutation instead: with
  the cap recording the error but not notifying (what the old log-and-continue
  amounted to for the controller) it waits its 10 s for the Error and fails.
  Calling Retry in that test would send the RIFF stub to the real Deepgram
  batch endpoint through the patched factory, so it asserts the kept audio
  (`_last_failed_wav_bytes`, the store's save and failure mark) instead.
- **Tests that pin the number (P4)**: the old boundary test measured
  `keepalive_times[-1] - 0.1` against the module's own constant, which passes
  for a cap of 40 s and (by exact arithmetic only) for `>=`. The new one counts:
  exactly ten KeepAlives, the end at the 11th wait, and the bound written as
  `AUDIO_INPUT_BUFFER_S + 10.0` in the test, not read from the constant. Whole
  multiples of 3.0 are exact in floating point, so no tolerance decides it. The
  real-thread tests use a cap of 0.12 s on a 0.05 s interval (no float tie) and
  hold the first block inside its send until the interval is shortened, so a
  late test thread cannot let the sender write its silence frame first. Mutation
  checks on the real source, each restored byte for byte afterwards: `>=` for
  `>` fails the boundary test and the cap-during-stop test (the end comes at the
  10th wait); a cap of `AUDIO_INPUT_BUFFER_S + 20.0` fails the same two (the end
  comes at 42 s); `notify=False` fails the boundary test, both real-thread tests
  and the controller test; `continue` for `return` at the cap fails all four
  provider tests (the sender keeps waiting and the loop reaches the sentinel at
  300 s).
- **Doc claim corrected (P4)**: `remote-providers.md` said the silence frame
  "stops with the cap", and commit `cacca52` said the cap stops "the silence
  frame". Both are vacuous: the silence frame goes out only at the first empty
  wait of a session that has sent no audio, never again, so a cap cannot stop
  something that is already over. The entry now says that, and that the frame
  does not reset the count (a session that never got a block would hit the same
  cap 33 s after its sender started; the first-callback watchdog aborts such a
  start at 12 s, long before).

## 2026-10-17 (review of the Retry commits: restart road, duplicate guard, double click)

An independent review of the Retry work (`308e1d2`..`9528e87`) found one P2 and
four smaller points. Each was reproduced first, by a test that failed for the
stated reason, and then fixed (`docs/agents/controller-and-jobs.md`,
`docs/agents/overlay.md`).
- **P2: the Retry after a restart sent a language its engine does not offer.**
  `transcribe_unfinished_recording` pinned `recording.language_mode` without the
  "does the engine offer it" check `_retry_settings` has. Reproduced with the
  restart's three realistic cases, the worker saw the recorded language: Canary
  with a recording made in `auto` (its `_normalize_language_mode` falls back to
  the first language of its list, `de`, so English speech is translated into
  German), Cohere with `auto` (`_language_arg` forces `de`) and Granite CTC
  (English only) with `de`. With recordings retention off the WAV is deleted
  once the transcript is in History, so the wrong transcript was all that was
  left. Fix: `_pin_recorded_language` is the one rule both roads use; where the
  language is not offered the selected one runs and the log line is the same
  `retry_recorded_language_not_offered`. The notice reported only "Transcribed,
  in History" per row, so the row now says which language ran: `Transcribed, in
  History (English; Auto not offered)`, from `unfinished_recording_language_note`
  through `UnfinishedRecordingsDialog(language_note=)`. Not a changed return
  value of `transcribe_unfinished_recording`: it is unpacked as `(ok, text)` by
  the dialog's worker and a dozen tests.
- **P4: a quit during a fallback retry wrote the fallback language into the
  unfinished file's name.** `_keep_unfinished_recordings` took the job's
  snapshot, which for a fallback retry is the selected language, and the next
  start would have pinned that for good. It writes the recorded language where
  the process knows it and the job's snapshot only for a recording it never
  named.
- **P3: the duplicate guard compared engine and model only.** A retry after
  the user changed the custom vocabulary, a region, an endpoint or the key was
  refused as "the same audio to the same provider", although the running
  request had gone out with the old values: four cases (vocabulary, Deepgram
  region, Azure endpoint, custom endpoint) answered `False` before the fix, as
  did a replaced key and a changed selected language for a recording with no
  known language. The comparison is now the request: `_transcriber_identity`
  (what the provider's runtime is built from) plus the language plus a
  credentials generation, because a replaced key is in no settings field. Not
  over-triggered: a changed opacity and history size still count as a
  duplicate (own test). The key part over-counts on purpose -- any provider's
  key change allows a retry -- since a missed key change refuses the retry the
  user needs, while an extra allowed one costs a request the user chose.
  The notice now says what to do: "A retry of this recording is already
  running with the same settings; cancel it first to retry again."
- **P4: the duplicate notice painted a red Error over the running retry.**
  `show_overlay_error` paints when no session owns the overlay, which is the
  case while the retry runs if a newer dictation was cancelled meanwhile
  (`_active_request_token` is None). The Error carries a Retry button, the very
  press just refused. Reproduced with that sequence (the tray got nothing, the
  overlay got an Error). The notice is now `busy_overlay_error` always -- the
  tray -- and the overlay is untouched.
- **P3 (older than the Retry work): a double click on Retry cancelled the
  retry.** Retry and Cancel share one overlay slot at identical geometry, so
  the second click of a double click landed on the Cancel that the first click's
  Processing had put there. Reproduced with a real `OverlayUI`: Retry click,
  `set_state("Processing")`, Cancel click 0.2 s later emitted `cancel_requested`.
  A Cancel click within `QApplication.doubleClickInterval()` after the slot left
  Retry is now dropped (logged); a later one works, and so does a Cancel that
  did not follow Retry (negative control). The test fakes the clock and the
  interval, so it does not depend on how fast the machine is. An existing test
  (`test_overlay_control_signals_are_emitted`) clicked Retry and then Cancel
  at once; it now clicks Cancel first, since that sequence is exactly what the
  guard drops. Also checked once with real mouse events routed by position
  through the shown overlay (a throwaway test, not kept: two left clicks 60 ms
  apart at the Retry button's centre, then one after the interval): Retry's and
  Cancel's centres are the same point (120, 49) at the default font; without the
  guard the second click emitted `cancel_requested`, with it only the later
  click did. Not done: the same on a real desktop with a mouse, at other font
  sizes.

## 2026-10-17: severity wins over the not-inserted warning

Review finding on ad546f7 (P3, reproduced by the reviewer), lead's decision.
- **The defect.** `_paint_status_keeping_offer` painted every status over a
  pending Insert offer through `_paint_not_inserted`, so a failure that has
  nothing to do with the insert -- a hotkey that did not register (the idle
  line), a model preload that failed, a setting that was not saved
  (`show_overlay_error`), a refused recording start -- came out as orange
  "Not inserted" with the failure's text as the first line of the detail.
  The orange read as the offer and the failure looked like a footnote.
  Reproduced first with eight new tests (four failures, each with and
  without a keystroke that may have gone out) plus an end-to-end test on
  the real overlay: all nine failed, the "about the offer" ones passed.
- **The rule.** What is painted over the offer decides its colour. State
  "Error" is a real failure: red "Error" label and colour, and the offer
  rides along unchanged (the "Still not inserted" / "Possibly inserted
  already" detail, the transcript, Copy, Edit, Insert unless the keystroke
  may have gone out): `_paint_not_inserted(failure=True)` passes
  `warning=None`. Informational states (Idle, Done, Processing) keep the
  orange, and so do errors about the insert itself, which the insert path
  marks with `show_overlay_error(..., about_insert=True)` (seven sites in
  the re-paste code: no window, waiting rows gone, may already be inserted,
  no transcript, recording start/stop in the way, held for the stream, the
  insert's own error text).
- **Why red is the default and the marked sites are the exceptions.** The
  insert path is a short, known list; the sources of failures are open-ended
  (every new settings save, hotkey or preload line). A default of orange
  would hide the next one; a default of red shows an unmarked insert refusal
  as a red Error over its working offer, which is merely loud. A refused
  Retry and a failed Edit are red under the default too: they report on
  Retry and Edit, not on the insert. Say so if they should be orange.
- **The guard still bites.** `FakeOverlay` used to demand a truthy
  `warning` on an Insert offer, which red cannot give. It now demands that
  the key is present: the one writer always passes it (a word, or None for
  red), a writer that bypasses the helper leaves it out and fails every test
  that reaches it.
- **Nothing moved, controls unchanged.** Red plus Insert is the plain Error
  state the overlay always had. The overlay test that compares the controls
  with and without `warning` covers it, and the three-size header geometry
  test (9, 11.25, 13.5 pt) now includes the red+Insert case: one label
  rectangle, one overlay width. 1,082 tests of the controller and overlay
  files pass.
- **Docs drift fixed.** `overlay.md` and `text-insertion.md` said the helper
  has five callers and named "both arms of `_paint_status_keeping_offer`";
  it has four call sites (the status painter is one call with two wordings).

## 2026-10-17 (review of the Deepgram KeepAlive: it must not hide a dead microphone)

Superseded in part by the entry "2026-10-17 (second review of the Deepgram cap:
the sender ends the stream itself)": at the cap the sender now ends the stream
itself, where "The fix" below stops writing frames and waits for Deepgram's
close, and the cap no longer resumes when audio returns.

- **The finding (P3, the lead's review of 20703c0..99970e1)**: before the
  KeepAlive, a microphone whose callback thread stopped delivering after the
  first block (a driver wedge) made Deepgram close the socket after ~10 s,
  and the user saw the red streaming error. With a KeepAlive that never
  stops, the sender bridged forever and the overlay stayed on "Listening"
  until the hotkey. Checked before accepting it: nothing else in the app
  notices such a microphone. The first-callback watchdog in `controller.py`
  watches only the first block, `audio_capture.py` registers no
  stream-finished callback, and the device listener only defers its refresh
  while a recording runs. So Deepgram's close was the detector, and the
  KeepAlive had silently removed it.
- **The fix**: the sender bridges one gap for at most
  `_STREAM_KEEPALIVE_MAX_GAP_S` = `AUDIO_INPUT_BUFFER_S` + 10 s (30 s), counted
  in whole 3 s waits since the last real audio frame. Past it, it writes
  neither KeepAlive nor silence frame and logs one WARNING per gap; Deepgram
  closes after its own 10 s (about 40 s after the last block instead of ~10 s)
  and the streaming-failure path runs. The sender keeps waiting, so real audio
  after the cap on a still-open socket is sent normally and starts a fresh
  30 s. Why 30 s: the capture holds 20 s for a starved callback thread and
  delivers it as a burst, so a shorter gap can be a slow microphone; the
  longest wait the app creates itself is 12 s; past the buffer the audio is
  lost anyway. The detection delay is recorded in `known-limitations.md`.
- **Doc follow-up**: the troubleshooting page's NET-0002 checklist ("Unlike
  NET-0001, KeepAlive messages do reset this timeout") is now cited as the
  vendor evidence that a KeepAlive-only gap after audio holds, with the note
  that the page gives no window length (re-read the same day, no number). The
  live-check description has its second case: speak, 12 s of nothing, speak.
- **Two test follow-ups**: the overlap and Finalize-ordering tests used a
  50 ms interval and failed whenever the main thread was 50 ms late between
  `start_stream()` and the first push, because the sender then wrote its
  idle frame first (reproduced with an inserted `sleep(0.12)`). They now
  start with a 30 s first wait and shrink it while the audio is held inside
  the send, so no delay of the main thread matters (re-run with the 0.12 s
  sleep inserted: all 89 pass). And the release test's fake `subprocess.run`
  now honours `check=True` like the real one, so an audit call that stops
  passing `check=False` fails the failing-audit test with a
  `CalledProcessError`.

## 2026-10-17: a transcript that was not inserted is a warning, not an error

Two owner decisions on the overlay's wording (`docs/agents/overlay.md`,
`docs/agents/text-insertion.md`).
- **A transcript that exists but was not (or maybe not) inserted is no
  longer the red Error.** The Insert offer -- a failed paste, a queued paste
  that failed, a paste into something that is no text field -- and the
  "possibly inserted, check the window" report were `set_state("Error")`
  in red under the word "Error", although nothing failed that Retry could
  redo and the text is in history. `set_state(..., warning=...)` now paints
  such an Error burnt orange (`#9a4d00`) under "Not inserted" (Insert
  offered) or "Check window" (the keystroke went out, no Insert). It is an
  appearance like "Starting", not a new state: the state stays Error, so the
  controls, the scroll-to-top, the preload poll's and the paste check's
  "is this still the offer" tests and every test that reads `state ==
  "Error"` are untouched. Failures with no transcript stay red.
- **One writer, enforced.** Five places painted the offer with their own
  `set_state("Error", ...)` (`_paint_insert_offer`, two arms of
  `_paint_status_keeping_offer`, two arms of the failed paste in
  `_insert_text_at_target`). They go through `_paint_not_inserted`, which
  derives the word and the action from one flag so they cannot disagree.
  `FakeOverlay` in `tests/conftest.py` refuses an Insert offer without the
  warning: with it in place all 1,044 tests of the controller and overlay
  files passed, so none of them reaches a sixth writer.
- **Measured, not guessed.** The label reserves the widest word, and both
  new words are wider than "Processing" (59 / 75 / 91 px at 9 / 11.25 /
  13.5 pt): "Not inserted" is 70 / 88 / 107, "Check window" 81 / 100 / 122.
  Reserving them moves the header's `sizeHint` from 387 / 411 / 459 to
  409 / 436 / 490 px, still inside the controls row (440 / 473 / 528), which
  alone sets the overlay's width -- so the overlay stays 470 / 503 / 558 px
  and the label rectangle 112 / 137 / 160 px in every state. "Not inserted"
  fits, so the shorter fallback word was not needed. White text on the new
  fill is 6.11:1, the amber queue-row text 4.52:1, and the not-inserted
  badge's amber against it 3.41:1 (luminance, from painted pixels; the red
  scored 6.57 / 4.86 / 3.66). The badge has the least room: 3:1 needs a
  background of relative luminance 0.145 or less. Negative controls: a
  lighter orange (`#b35900`) fails the row-label check, `#d98200` the white
  text, and dropping the words from the reservation fails the three-size
  header test.
- **Rows made by the startup notice read "From earlier session".** A
  transcript saved by the notice of unfinished recordings was listed as
  "Not inserted" (bf89a24) although no insert was ever attempted. The row
  now has `from_earlier_session`; its status is the first words of the row
  as before, the recording's time follows, it counts in the badge and
  F10 pastes it. A status the row earns later wins (a failed re-paste whose
  keystroke went out: "Possibly inserted, check the window"). The row never
  held a language code or model -- an unfinished recording has neither, and
  every undelivered row quotes time and text only -- so none was added. The
  notice's own text and final status said "not inserted"; they say what the
  row says now.
- **Not done.** A failed streaming session that keeps its partial text in
  history ("Partial transcript (saved to history)") stays red: it is a
  failed session, not an insert that did not land. Whether it should be a
  warning is the owner's call.

## 2026-10-17 (the release script audits npm before it tags)

- **What went wrong on 2026-10-10**: `create_release.py --version 0.12.1`
  pushed `main` and the tag, and then the "Windows Release" workflow failed
  at `npm audit --omit=dev --package-lock-only --audit-level=moderate` on a
  new sharp advisory (GHSA-wq5f-xc86-pv6w; `dc998a9` bumped sharp). The tag
  stayed, without a release. The audit reads npm's live advisory database,
  so the same lockfile passes one day and fails the next; the script's own
  pytest run and a green `quality.yml` push run could not have seen it.
- **Fix**: the script runs that exact command before the version bump (so
  nothing needs restoring), also under `--skip-tests`, and stops with a
  plain message when it fails or when `npm` is not on PATH. A test compares
  the three copies of the command (script, `windows-release.yml`,
  `quality.yml`) and the flow is tested with every subprocess faked.
  Checked for real: `npm audit` through the script's own function answered
  0 vulnerabilities on this lockfile, an absent npm and a failing npm
  (a folder without `package-lock.json`) both stopped with the message.
- **Second lesson, from v0.12.0**: its tag build failed at a test that
  expected a 1026 px dialog on the runner's 976 px screen. No local check
  reproduces a fresh runner's screen, so the order of a release is now
  written down: dry run (`workflow_dispatch`) on `main`, green, then the
  script. The YAML was read to say exactly what the dispatch run does: every
  gate and build step, no tag verification, no publish, an uploaded
  three-day artifact; and a dispatch started on a tag ref would publish.
  The order is procedure; the script does not check that a dry run
  happened.

## 2026-10-17 (Deepgram streaming: KeepAlive while no audio goes out)

- **Why**: since 2026-10-10 the capture watchdog waits up to 12 s for audio a
  starved machine delivers late, and a stop during a stall can wait as long.
  The Deepgram socket is open and sends nothing for that time, and the
  review of the starved-capture fix (F5) had left "Deepgram drops the socket
  after about 10 s and the app sends no KeepAlive" as an unchecked entry in
  `docs/agents/known-limitations.md`.
- **Checked against Deepgram's own pages (read 2026-10-17, raw `.md` of each
  page, not a summary)**: the Audio Keep Alive page confirms the 10 s limit
  (`NET-0001`), the message (text frame `{"type": "KeepAlive"}`, no reply)
  and "every 3-5 seconds". The Finalize and CloseStream pages do not mention
  KeepAlive, and no page says whether a KeepAlive may be sent while audio
  flows. The troubleshooting page adds a newer `NET-0002` no-audio timeout
  that KeepAlive does reset -- and, under `NET-0001`, a sentence that
  contradicts the Audio Keep Alive page ("KeepAlive messages alone will not
  prevent closure; you must send at least one audio message"). Quotations
  and URLs are in the comment above `_STREAM_KEEPALIVE_INTERVAL_S` and in
  `docs/agents/remote-providers.md`.
- **Implemented in the sender thread**, not a timer: the queue read waits at
  most 3 s, and an empty wait writes the KeepAlive. No clock is needed, no
  KeepAlive can overlap an audio frame (one writer), and the sentinel that
  ends the loop precedes `Finalize`/`CloseStream`, so none follows them. The
  tests drive the real loop with a queue that carries a fake clock (a 14 s
  gap costs no real time), and the overlap and ordering cases with real
  threads and a 50 ms interval.
- **Follow-up the same day (lead's decision)**: since nobody could check the
  contradicting sentence without a key and the cover costs about 0.1 s of
  billed audio per start stall, the sender covers both readings. When its
  first 3 s wait runs out in a session that has sent no audio at all, it
  writes one 0.1 s frame of PCM16 zeros (built from the same sample rate,
  channel count and linear16 sample width as the connection URL, and a test
  reads those from the URL) as a binary frame instead of the first
  KeepAlive, then KeepAlives. Once audio has gone out it never writes
  silence, so a gap inside a dictation still gets KeepAlives only.
- **Still open, needs a Deepgram key**: whether the contradicting sentence is
  right, i.e. whether the silence frame is needed at all. Kept as an
  "unverified live" entry in `docs/agents/known-limitations.md` with the
  one-run check. Lesson: a vendor's own pages can disagree; read the
  troubleshooting page and not only the feature page before calling a
  protocol question answered, and when two readings cannot be told apart,
  prefer the cheap behaviour that satisfies both.

## 2026-10-17 (Retry keeps the recording's language and is never sent twice)

- **Two owner decisions.** Retry transcribes in the language the recording was
  made in, with the current engine and model (before: the language selected at
  the moment of the press, a rule written down on 2026-10-09 and pinned by
  `test_retry_uses_the_language_selected_now`, now rewritten). And a second
  Retry is ignored while the first retry of the same recording still runs with
  the same engine and model: before, the second press stopped the first job
  and submitted another, and a remote request already sent still finished into
  history, so the provider was billed twice and history got two entries. The
  four duplicate-press tests failed before the change for exactly that reason.
- **Where the language lives, and why in three places.** `Retry` itself has no
  restart path: `_last_failed_wav_bytes` is memory, so after a restart it
  answers "No failed transcription to retry". The Retry after a restart is the
  startup notice of unfinished recordings, which gets its files from a quit
  (`_keep_unfinished_recordings`) or from the managed last recording
  (`_adopt_recoverable_last_recording`). So the language is (1) in memory,
  `_recorded_language_by_recording_id`, filled in `_persist_last_recording_audio`
  where a recording's id is born, which is what lets a failed retry, an older
  failure and a streaming dictation keep it; (2) in `last_recording.json`
  (`language_mode`, additive, old files read as unknown); (3) in the unfinished
  recording's file name, `unfinished_<stamp>_<id>[.<language>].wav`, because
  that directory has no index by design. Reading the language off the job or the
  retry job's settings was rejected: the retry job's settings are the pinned
  ones and the first job is gone by then.
- **A language the new engine lacks is not passed on.** Read in the providers,
  not guessed: their `_normalize_language_mode` replaces an unsupported
  language with a stand-in, and for Canary that stand-in is the first language
  of its list, which makes it translate into that language instead of
  transcribing. A recording made on Auto and retried on Canary with German
  selected would have come back in English. `_retry_settings` therefore pins
  the recorded language only where `language_modes_for_selection(engine, model,
  "batch")` offers it, else keeps the selected one and says so in the overlay
  text and the log (`retry_recorded_language_not_offered`).
- **Not changed, on purpose.** History retranscribe and the Import tab take
  language, engine and model from their own visible pickers at the click; that
  is now the way to correct a wrongly chosen language, since switching and
  pressing Retry no longer does. The Error text after a failure says so
  ("...with another service or language"). An older version cannot list an
  unfinished file whose name carries a language (its name pattern ends at the
  id); this matters only for a downgrade.
- **Follow-up, same day (owner's answer to the open question): the Import tab's
  "Use last recording" starts its language picker from the recording's own.**
  Without it the correction path began from the Transcription tab's language,
  which is the wrong one in exactly the case the owner is correcting.
  `_preselect_recorded_import_language` acts at the click, only for a managed
  recording that stored a language, only when the selected import engine and
  model offer it (the status line says which language was selected, or that the
  model does not offer it and the choice stands), and never over a language the
  user picked on the tab since the dialog was populated
  (`_import_language_chosen`; the selector blocks its signals, so only a real
  pick sets it, and reopening the dialog clears it). Changing the Import
  service afterwards rebuilds the picker as before: it is a preselection, not a
  pin.
- **Follow-up, same day: the overlay's language list for a remote model was
  the engine's default list, a real defect (verified, then fixed).** What I
  had only read in the code was checked by running it: `controller.set_language_mode`
  and `_sync_overlay_language_options` asked `language_modes_for_selection`
  with `settings.model_size`, the local model, so a remote engine fell through
  to its engine-wide list. Measured against the model's own list: Deepgram
  nova-3 51 languages offered 118, nova-2 34 offered 118, AssemblyAI Universal
  3.5 Pro 19 offered 100, Azure MAI-Transcribe 1.5 44 offered 61 and MAI-Transcribe 1
  25 offered 61, and Speechmatics Enhanced and Standard offered Auto, which only
  Melia 1 has. The overlay menu showed them and `set_language_mode` accepted
  them; the provider then replaced the language with its own stand-in
  (`_normalize_language_mode`, Auto for most) without telling the user. The
  Settings dialog was already right (it asks with the selected remote model,
  `_language_modes_for_current_selection`; the Import tab's
  `_import_language_scope` and the retranscribe dialog likewise); only the
  overlay was too permissive. Fixed in one place, `_offered_language_modes()`,
  which both controller paths now use. The six model cases fail before and
  pass after. **Residue, not migrated:** a language someone picked in the
  overlay from the too-wide list and that the model does not offer is still in
  `settings.json`; until the next pick the overlay shows the first entry of
  the model's list while the provider sends its own stand-in for it (Auto for
  most), and the Settings dialog already shows the first entry when opened (it
  normalizes its combo). It needs an obscure language on a restricted remote
  model, so nothing rewrites the setting unasked.

## 2026-10-13 (every clipboard restore was a new Win+V entry)

- **Owner: Win+V full of screenshots he did not remember taking, while he
  dictates all the time.** Cause, verified: `restore_clipboard_state` wrote
  the user's content back as an ordinary clipboard write, and Windows'
  clipboard history lists every write. Of the 23 entries in his history,
  16 coincided to the second with a `clipboard_restore ... outcome=restored`
  log line, 10 of them pictures of one screenshot; at 25 entries the history
  then drops its oldest, so real entries were pushed out. Windows skipped a
  restored text equal to the newest entry, but listed a restored picture
  every time -- which is why he saw pictures. The transcript itself was
  never listed (its write has carried the three exclusion formats since
  2026-10-01).
- **The 2026-10-01 decision "the restore never adds the formats" rested on a
  wrong premise** -- that marking the restore would hide the user's own copy
  from Win+V. The copy is listed from when the user made it; the restore
  only duplicated it. Measured on the real history before changing code: a
  plain picture copy added 1 entry (the control), today's capture ->
  transcript -> restore added 1 more Bitmap entry, the same restore with
  the three formats set inside its open added none and the picture was back
  on the clipboard.
- **Now the restore marks what it wrote** with each exclusion format the
  restored content does not already carry (a password manager's own marking
  keeps its payload), only when it wrote something, and its reattempt guard
  accepts those markers. `release_check_clipboard_paste.py` gained part G,
  which repeats the measurement and deletes its own entries; with the
  restore unmarked it fails with one new Bitmap entry. Duplicates already in
  a history stay until the user deletes them in Win+V.
- **Review round 1 found that the markers came back as "content".** After
  one marked restore the next capture keeps our markers as formats, and
  three decisions counted them: a restore whose screenshot could not be
  set passed as done (silent loss instead of retry and tray report), the
  reattempt guard took a password manager's equally marked secret for our
  own partial restore and emptied it, and an unreadable marker of ours
  refused a complete restore. All three reproduced against the fakes and
  fixed by one rule: the exclusion formats are markers, never content.
  Part G could delete a copy the user made while it ran, and on a full
  history its planted copy evicts the user's oldest entry for good; it now
  deletes only what is certainly its own and skips a full history unless
  `--win-v-may-evict`. A clipboard that stood for milliseconds (parts A
  and B) was never listed, so part G also lets the transcript stand for
  the restore delay -- back to back, its "no entry" proved nothing about
  the transcript. Pasted-from-Win+V content was measured by hand on the
  newest existing entry (no new entry, history unchanged).
- **Review round 2: a clipboard of markers alone is as good as empty.** With
  markers never the match, a reattempt that found only markers on the
  clipboard -- a partial restore whose markers landed before the failed
  content, or the round-1 screenshot case with a lost close -- was refused
  as a foreign write and ended `skipped_changed`: content gone, no retry,
  no report. Now such a clipboard is ours, as an empty one is. Part G
  deleted a "regression" entry that could just as well be a picture the
  user copied during its wait, and its full-history skip ignored the up to
  two entries a regression adds; it now deletes only the planted picture,
  skips with fewer than three free places, and names every entry still new
  when it ends, crash included.
- **Release checks for v0.12.3.** The frozen-bundle check failed its Granite
  CTC case by construction with the runbook's own `--language de`: the
  benchmark worker rightly refuses an English-only model for any other
  language, and the check handed the clip's language to every model. An
  English-only model now runs in a pass of its own on `auto`, which still
  exercises its frozen runtime (22/22 on the dry-run build). The clipboard
  check's one failure, the Explorer cut control that runs no app code,
  coincided with the owner dictating (three pastes inside its window, one
  restore `skipped_changed`); rerun while the desktop was idle, it passed.

## 2026-10-10 (overlay: "Starting" is no longer green)

- **Owner: "the overlay was already green" while the first ~10 s were not
  recorded (work PC under 100% CPU).** The wait before the microphone opens
  was painted as Listening, so its colour invited speech that was lost. It
  now reads "Starting" in the Idle slate; green comes with "Speak now". The
  capture side of the same report (starved callback thread) is its own entry.

## 2026-10-09 (a queued recording keeps the language it was recorded in)

- **Owner's wish: switch the language between recordings while a queue waits
  (recording 1 English, recording 2 German) and have each transcribed in its
  own.** Checked before changing anything, because the code already looked
  right: every batch and streaming job is registered with
  `replace(settings)` taken when the recording *starts*, the worker receives
  that snapshot, and `_get_or_create_transcriber` applies its `language_mode`
  to the leased runtime (`language_mode` is not in the cache key, and the
  Cohere Node runner takes `language` per request). A scenario test with real
  workers run in queue order confirmed it: both jobs saw their own language
  on one cached runtime, and a switch during a running job changed nothing
  for it and reloaded nothing (Cohere with Keep ONNX model loaded off builds
  a runtime per job regardless of language: 2 runtimes, languages en, de).
  Negative control: letting the worker read `self._settings` instead of its
  snapshot fails 4 of the 6 new tests.
- **So no behaviour change was needed; the tests pin it, and one thing was
  added: each queue row shows its recording's language** (`EN`, `DE`,
  `Auto`, right after the time; one elided line, no size change). Without it
  the owner could not tell which queued row was which language.
- **Not changed on purpose:** Retry and re-transcription use what is selected
  now (the way to fix a wrong language); paste mode, insert target, clipboard
  keeping and the completion tone are read at delivery. There is no tray
  language menu; the language is changed in the overlay or the Settings
  dialog. Detail: `docs/agents/controller-and-jobs.md`.

## 2026-10-10 (overlay: a floating overlay stays above the editor until it is clicked)

- **"Directly behind the foreground window" overshot.** The 2026-10-09 fix
  below placed a floating overlay behind the foreground window whenever
  topmost was dropped, so with Floating it was gone at once -- after the
  Floating click and ~1.8 s after every recording start. The owner's rule
  (2026-10-09): on top of the normal band, as before, until he clicks
  another window, including the one that is already active. Measured
  before the change (real overlay, foreign-process EDIT window, SendInput):
  directly below the editor right after the Floating click and after a
  reveal ended.
- **Nothing reports a click into the active window.** A WinEvent probe saw
  no event at all for a click into an active plain window, and only
  `EVENT_SYSTEM_CAPTURESTART` (the control's own `SetCapture`) for an EDIT
  control. A `WH_MOUSE_LL` hook would see it but runs a Python callback in
  every click's path. Mouse raw input with `RIDEV_INPUTSINK` delivers a
  posted `WM_INPUT` copy of every mouse event to the overlay's window, which
  `nativeEvent` already receives; the watch exists only while the overlay
  waits. After the change: directly above the editor after the Floating
  click and a reveal, still above after a click on the overlay, directly
  below after a left or right click into the active editor, ~6 ms after the
  press; no `WM_INPUT` once it went behind.
- A test of the raw-input parser writes the bytes at the SDK offsets: the
  first draft spelled the `ulButtons` union as two USHORTs, which put
  `usButtonFlags` at offset 26 instead of 28 (the union's ULONG aligns it).
- **The overlay's own menus let the editor in front** (review of the
  change above). The Language menu popup becomes the foreground window; when
  it closed (Esc, an item, a click on its button) the editor was re-activated
  and raised, and the overlay sat below it while still waiting -- measured on
  the desktop, already at `aboutToHide`. A zero-timer after `aboutToHide`
  puts it back; a press during the popup is judged after it, so a click into
  the editor that closes the menu still counts. The first version used
  `HWND_NOTOPMOST`, which the desktop showed doing nothing: it "has no effect
  if the window is already a non-topmost window"; `HWND_TOP` works. A test that
  patched `QMenu.exec` on the class ran the real modal popup and hung the
  run; replacing `QtWidgets.QMenu` with a subclass reaches the call.

## 2026-10-09 (overlay: the Pinned/Floating blink and a floating overlay that stayed in front)

- **Toggling Pinned/Floating recreated the native window.** `_apply_window_flags`
  switched `WindowStaysOnTopHint` with `setWindowFlags`, which destroys and
  recreates the window: measured with a real overlay, one click produced
  `Hide`, two `WinIdChange` and `Show`. Qt 6.11 touches the topmost bit only
  when it creates a window (`WindowCreationData::initialize`; `raise_sys` is
  `HWND_TOP`), so on Windows the Qt flag set is now constant and topmost is
  SetWindowPos alone; `showEvent` sets it for a pinned overlay. After the fix:
  no events on either click, and topmost survived hide/show, `raise_()`, state
  changes, a move and a stylesheet re-apply.
- **A floating overlay sat above the window the user was typing in.** Dropping
  topmost used `HWND_NOTOPMOST`, which "places the window above all
  non-topmost windows" (SetWindowPos docs) -- above the foreground editor --
  and the overlay never activates, so the editor stayed active and nothing
  raised it again until minimise/restore re-activated it. Measured against a
  foreground window in another process: after the Floating click and after a
  reveal ended, the overlay was 4 and 7 windows *above* it (the ones between
  were invisible helper windows). The overlay now goes
  directly behind the foreground window (one SetWindowPos with that window as
  `hWndInsertAfter`, which also clears topmost); measured: directly below it,
  not topmost. Not when that window is topmost, minimised, the desktop or the
  taskbar, or the overlay is not shown yet -- then `HWND_NOTOPMOST` as before.
  The click into the editor itself was not reproduced (no input was sent to
  the desktop); the z-order was read with `GetWindow(GW_HWNDNEXT/PREV)`.

## 2026-08-30 (rounds thirteen to sixteen)

Everything below was re-verified by running it, not by reading an agent's
report. Where a claim could not be measured, it says so.

### Round thirteen to fifteen

- **`os.replace` onto an existing directory does not raise `FileExistsError`.**
  `scripts/import_model.py` published a staged snapshot with
  `staging_dir.replace(snapshot_dir)` and caught `FileExistsError` to handle a
  second importer that had published the same content first. Measured on this
  machine: Windows raises `PermissionError` (WinError 5) for that call, both
  when the destination is empty and when it is not, and POSIX raises `OSError`
  with `ENOTEMPTY` -- `FileExistsError` never appears. So the guard was
  unreachable and a concurrent import failed with an access-denied traceback.
  The arm is now `except OSError` with an `is_dir()` re-check, and the comment
  says which exception each platform really raises so the next reader does not
  "simplify" it back.

- **A WM_PASTE that times out may still paste.** `_send_wm_paste` treated a
  `SendMessageTimeoutW` failure as a clean "nothing happened" and let the
  caller restore the clipboard, so a busy target processed the message
  afterwards and pasted the *restored old* clipboard. Measured against a real
  Win32 window whose WM_PASTE handler sleeps one second: `GetLastError()` is
  `ERROR_TIMEOUT` (1460) both when the target never received the message and
  when it is mid-handler, so the two are indistinguishable and the safe reading
  is "it may have landed". An invalid handle is 1400 and stays a clean failure.
  The timeout now raises `TextMayHaveBeenPastedError`, the same class the
  SendInput path already uses for exactly this ambiguity.

- **A rolling window that cannot be aligned threw away the part of the floor it
  re-emitted.** `merge_rolling_window_transcript`'s floor fallback appended the
  whole unalignable window after `protected_prefix`, duplicating the words the
  window shared with the floor. The seam search the normal path uses
  (`_join_at_seam`, extracted for this) is now tried against the floor as well
  before falling back to a plain join.

- **The remote providers swallowed every callback failure.** Six bare
  `except Exception: pass` arms across the AssemblyAI and Deepgram providers.
  The worst is the partial callback: it is what puts live text on screen and
  into the document, so a dead one was indistinguishable from a user who had
  stopped talking. Swallowing is still right -- the next partial carries the
  whole combined text again -- so the fix is a log, latched per session the
  same way `partial_callback_failed` already is in the local faster-whisper
  path, because it runs on every turn revision. The error callback needs no
  latch (`_stream_error_reported` already bounds it) but needs the log most: it
  is the only path a stream failure takes to the user. Two teardown arms matter
  for a reason that is not obvious -- a `disconnect` that raises leaves the
  SDK's reader threads running against a dead socket, and a refused
  `ws.close()` leaves a Deepgram connection open and billed, and the bounded
  joins around them cannot tell either apart from a clean shutdown.
  Mutation testing left two survivors, both equivalent mutants: removing the
  latch reset from `start_stream` changes nothing because every write of
  `_stream_state = "idle"` is in `__init__` or `_reset_stream_state_locked`
  (checked by grepping every writer), and `start_stream` refuses to run in any
  other state. The redundant re-initialization is kept because the five
  neighbouring assignments are redundant for the same reason.

- **`HTTPError.reason` is the status phrase, and four providers reported only
  that.** "API returned HTTP 400: Bad Request" throws away the one part that
  says what to change. Azure alone read the body; its private reader is now the
  shared `read_http_error_detail` in `_http_utils`, used by OpenAI, ElevenLabs,
  Deepgram and AssemblyAI too. Capped at 300 characters so a provider cannot
  push an HTML error page into a dialog, and it falls back to the status phrase
  when the body is empty or its read raises.

- **AssemblyAI's connection test was the only REST call in the app without a
  TLS context.** Behind a TLS-intercepting proxy it therefore failed while
  transcription itself worked: the SDK goes through `requests`, which reads
  `REQUESTS_CA_BUNDLE`, and `urllib` does not. Both of its hand-written SSL
  messages told the user to set `REQUESTS_CA_BUNDLE`, which could not fix the
  urllib call that had just failed; they now use the shared
  `format_ssl_error_message`, which names `SSL_CERT_FILE` as well.

- **The AssemblyAI SDK's `wait_for_completion` is `while True:` with no bound of
  any kind.** A job the service leaves in `queued` therefore held the app's
  single `max_workers=1` transcription worker for the rest of the session --
  and blocked process exit with it. That second half is worth stating precisely
  because it is not obvious from the shutdown code: `ThreadPoolExecutor`
  registers an exit handler (`threading._register_atexit`) that *joins* its
  worker threads, and
  `shutdown(wait=False, cancel_futures=True)` does not release one that has
  already started. Measured with a throwaway script: the interpreter never
  exited. In the app that leaves a process holding the single-instance lock, so
  the user cannot even restart it. The provider now submits and polls itself
  against `ASSEMBLYAI_BATCH_MAX_WAIT_S`. Terminal status is the positive test
  rather than `queued`/`processing`, so a status this SDK version does not know
  is waited out instead of mistaken for a finished job; and a submit that comes
  back without a transcript id fails at once rather than spending the whole
  budget on `get_by_id("")`.

- **A `finally` runs before the code after the statement it belongs to.** My own
  fix for the benchmark's terminal signal put the success emit after the whole
  `try/except/finally`, so the `finally`'s last-resort failure emit fired first
  on every successful run. Caught by reading back the applied patch rather than
  by the tests, which is the lesson: the success path belongs in `else:`.

- **A test whose two branches happen to agree tests nothing.** The
  language-mode regression test picked "the first non-`auto` option", which for
  the `small` model is `de` -- exactly the value already in the store -- so the
  mutant and the correct code returned the same answer. It now uses two
  distinct picks.

### Round sixteen

- **A thread that will not start left Settings busy for the rest of the
  session.** Six `Thread.start()` calls in the settings dialog sat outside any
  guard. `RuntimeError` from a starved interpreter arrives *after* the busy
  marker is written, and nothing clears that marker but the completion signal
  the thread will never send -- so the control stayed disabled and, because
  `_background_work_active()` reads those same markers, `reload_from_store()`
  was deferred silently and permanently. The dialog is never recreated, so
  "permanently" means until the app is restarted. Each site now rolls back what
  it had already set; the download queue reuses the teardown its own crash arm
  performs, which is what hands the coordinator's explicit interest back so the
  model's partial files stay cleanable. Two of the six arms in the first draft
  called methods that do not exist (`_abandon_local_model_download_queue`,
  `_on_import_transcription_finished`) -- caught by grepping every name in the
  patch against the source, not by the tests, which never reached those arms.
  Thirteen mutations, all detected.

- **The inventory called a faster-whisper model cached where it cannot be
  loaded.** `find_cached_models(model_dir)` searched the configured Model Dir
  *and* the default Hugging Face cache, and accepted both the `models--<repo>`
  and a flat layout. The app always passes a size name, so `WhisperModel` calls
  `snapshot_download(repo_id, cache_dir=download_root)` -- one cache root, one
  layout. Measured: with `tiny` present only in the default cache and a custom
  Model Dir configured, `find_cached_models` returned `['tiny']` while the
  download destination held no snapshot; the same for a flat folder. The Local
  tab therefore showed the model as installed and disabled its Download button
  while the next dictation silently fetched it again, and offline mode could
  not load it at all. The inventory now answers from
  `download_destination_dir`, which is what the load path's own pre-fetch
  already gates on, so the two cannot disagree. The ONNX half is unchanged and
  deliberately still accepts the other roots -- those models really do load
  from them. Two existing tests pinned the old behaviour and were rewritten;
  four mutations, all detected.

- **Double-clicking a benchmark history row during a run merged the two.**
  `Load Selected` is disabled while `_active_benchmark_thread` is set; the
  table's double-click was not, and loading replaces `_current_benchmark_cases`
  -- the list the next finished case appends to. So the stored run's cases and
  the live one's ended up in one results table and one live summary, and the
  stored entry's environment could reach the saved history entry of the live
  run whenever the worker had none of its own. The handler now carries the same
  gate and says why.

- **Every finished case threw the reader back to run 1.** `set_live_results`
  runs once per completed case and `_set_transcript_rows` ended in
  `selectRow(0)`. Measured with the real widget: reading run 3 of the first
  model, a second case finishing moved the selection to row 0 and replaced the
  transcript pane. The selection is now restored by the row's
  `model / device / run` identity -- not by index, because a finished case can
  insert rows above the selected one -- with row 0 as the fallback when the
  opened row is gone.

- **An overlay change made an untouched Save look like a real one.** The
  overlay writes `overlay_opacity_percent`, `overlay_always_on_top` and
  `language_mode` straight to the store while Settings is open, and the save
  deliberately reads exactly those three back from the store -- but compared
  the result against `_loaded_settings`, the dialog-open snapshot. Measured:
  moving the overlay's opacity slider and then pressing Save without touching
  anything wrote the file with the bytes already in it, reported
  "Settings saved", and emitted `settings_changed`, which costs four global
  hotkey unregister/re-register cycles. Both save paths now compare against
  what is on disk. The two existing tests for this asserted that a write had
  happened *carrying* the overlay's value; they now assert the property itself
  -- that the store still holds it -- which is satisfied by writing nothing.
  One mutation survived: a line adopting the fresh settings as the new snapshot
  after a no-op save. Nothing reads `_loaded_settings` for an overlay-owned
  field (the History tab's own write path already loads fresh), so the line
  defended against nothing and was removed rather than given a test.

### Earlier in the same day, before the rounds above

- **A failed temp-file write leaked the file it had already created.**
  `NamedTemporaryFile(delete=False)` creates the file before it returns, and
  all four batch paths that spool audio to `%TEMP%` recorded the path *after*
  the write -- so a write that failed on a full disk or a quota left the path
  variable `None` and the cleanup skipped a real file, once per failed
  dictation. faster-whisper, the Cohere/Granite ONNX runtime, AssemblyAI and
  Groq all had it.

- **A CPU fallback restarted the Node child on every batch.** The ONNX runtime
  reports `fallbackErrors` plus `device: cpu` on any machine without a usable
  GPU, which is the *normal* answer there, and the restart-on-fallback path
  therefore paid a full model load per dictation forever.
  `_MAX_CPU_FALLBACK_RESTARTS` bounds it to one.

- **The download lock's in-process registration could be stranded.**
  `_close_handle` is the only place that removes a key from
  `_HELD_RESOURCES`, and it finds the key through `self._held_key` -- which
  was assigned *after* the registration. An exception in between left the key
  registered with nothing able to remove it, so every later `acquire` for that
  resource raised `LockHeldInThisProcess` and no download could start again
  until the app restarted. The assignment moved first (the reverse order is
  harmless: `discard` ignores a key that was never added), and `release()`'s
  early return for an already-closed handle now goes through `_close_handle`
  too, since a bare `return` there is one more way to leave a key behind.

- **A delayed writer painted over a finished result.** The preload progress
  poll rewrites the overlay every 600 ms and did not check what was already
  there, so a `Done` carrying the transcript or an `Error` carrying the reason
  plus its Retry or Insert action could be replaced by a loading line. The poll
  now reads `OverlayUI.state`, and the test doubles mirror it.

## 2026-08-30 (twelfth round: three ways a dictation disappeared)

Every defect below was proved before it was fixed, by running the real code
and printing what it produced. Two of the three had already been reported as
"a known gap" in `AGENTS.md`, which is not the same as being harmless.

### A decode as slow as the window replaced the whole transcript

Streaming with faster-whisper decodes the trailing `stream_partial_window_s`
(8 s) of audio on every partial. When the decode itself takes about as long as
that window -- a large model on a slow machine, RTF near 1 -- the buffer
advances further than the window is wide, so two consecutive windows share no
audio at all. `merge_rolling_window` then finds no seam, falls through to its
replace branch, and with continuous speech `silent_seconds` never accumulates,
so no pause has ever pinned `segment_floor` and the replace is unbounded.

Measured with an 8 s window and 9 s between decodes: `'erster teil der
nachricht'` became `'und dann kam etwas ganz anderes'`. Whatever the length of
the dictation, only the last window survived. The fast finalizer had the same
seam and lost everything in one step at the moment the text is handed over.

The decode now reports the byte range it covered (`last_window_start` /
`last_window_end`), and a window that starts at or after the previous window's
end is treated as a new segment: the floor is pinned and the text is appended.
That is provably correct rather than heuristic -- nothing already transcribed
can be revised by a window that shares none of its audio. The speech in the
gap was never decoded and is lost either way; a warning says so once per
session.

Writing the test taught something the fix did not: the first pair of fake
transcripts shared three trailing words, and the merge's re-anchor search
found a seam the audio says cannot exist, so the window was silently swallowed
instead of replacing anything. A different loss, and one that would have made
the test pass for the wrong reason.

### The stream worker could die without saying anything

Only the decode inside `_maybe_emit_partial` and the finalization were
guarded. The energy meters, the merge and the buffer append were not, so an
exception in any of them simply ended the thread. `stop_stream` then joined a
dead worker, found no error and an empty `final_text`, and reported the whole
dictation as "No speech detected". A windowed build has no stderr, so
`threading.excepthook` printed the traceback nowhere at all. Proved by making
`_stream_slice_is_quiet` raise on the worker thread: the worker died and
`stop_stream` returned `''` with no exception.

### An empty finalize threw away the live transcript

An explicit abort and a dying stream runtime both rescue the best-known live
text before the reset wipes it. A finalize that returned nothing did not: the
overlay said "No speech detected", history got no entry, and the dictation
survived only as the part already pasted into the document. Both AssemblyAI
and Deepgram can return an empty string from `stop_stream` after a socket
problem, which is exactly when the live text is the only copy left.

### Clear queue pasted the queue it was clearing

`clear_transcription_queue` cancelled the rows one at a time, and a single
row's cancel deliberately flushes the deferred inserts beside it -- otherwise
the X on one row would strand the finished transcripts on the others. On the
first iteration those others are exactly what is about to be cancelled.
Measured with two finished transcripts and one running job: `transcript B.`
was typed into the focused window, while `transcript A.`, reached before the
flush, was discarded. Which ones survived depended purely on the loop order.
Every job is now stopped before anything is delivered.

### Three smaller ones in the same pass

- `Executor.submit` raises once the pool is shut down and when a worker thread
  cannot be started. Neither submit site handled it, so the exception escaped
  into the Qt slot, the queue row sat at "Processing" for the rest of the
  session, and the streaming job's runtime lease -- which only its worker's
  `finally` releases -- held the shared runtime lock for the process lifetime.
- `_get_or_create_transcriber` closed the cached runtime while it was still
  installed as the cache. `create_transcriber` raises for a missing API key or
  an absent model, and the closed runtime then stayed under its old key, so
  switching the settings back handed it to the next dictation. AGENTS.md
  already stated this rule for two other sites; this was the third.
- A cancelled Local-tab download deleted the partial files a *preload* was
  parked to resume from, because the preload registers implicit interest and
  the guard checked explicit interest only. Downloads now register every
  parked caller.

### The overlay clipped its own buttons above 9 pt

Windows' Accessibility > "Text size" raises the application font's point size
without changing the DPI, so Qt's device-pixel-ratio does not scale a pixel
constant with it. Measured: at 11.2 pt the Record button needs 82 px against
its pinned 78 and Reset Pos 80 against 74; at 13.5 pt nine buttons clip and
every one of them is 4 px too short; at 18 pt Record needs 108x34 against
78x24. At the default 9 pt everything already fits.

The sizes are now measured from every caption a button can show. Two details
mattered: the pass has to run *after* the first `set_state`, because only then
does the container carry the stylesheet whose padding and border a button's
`sizeHint` includes -- measuring in the constructor came out 1-2 px short at
every scale -- and the header flanks have to be balanced from the resulting
sizes rather than before them.

### Four claims that did not survive being checked

- The Parakeet entry in the model picker said "CPU, fastest". This repository
  formally retracted that superlative: `tiny` measured 0.033 RTF against
  Parakeet's 0.043 in the same run.
- A comment said that clearing the orphaned runtime before closing it restores
  the `TranscriptionCanceled` the branch exists to deliver. It does not -- a
  close that raises skips that `raise` either way. What it prevents is the
  double close and the loss of the first failure.
- A comment said the history import catches `UnicodeDecodeError` "before
  `json.JSONDecodeError` would be". It comes from `read_text`, before
  `json.loads` runs at all, and the two are siblings under `ValueError`, so
  clause order decides nothing.
- The smoke test said its loop reaches the backup "precisely when the primary
  raised `OSError`". It also reaches it when the primary is missing, is not
  valid UTF-8 or JSON, or is a JSON value that is not an object -- and in the
  last two cases copying the primary would hand the diagnostic exactly the
  file the app is about to discard.

The 953,446-probe measurement was recorded with three different provenances in
four places. Re-measured: a pure-Python stub of the probe runs the loop at
15.6 M iterations/s, 33x too fast to have produced it, while the real
`SendMessageTimeoutW` against a non-window handle gives 0.99-1.01 M probes in
2.000 s -- the same shape as the recorded 478 k/s. The number is real; the
"fake that always reports hung" sentence around it was not.

### Two tests that could not fail

- `test_a_deleted_primary_does_not_get_the_backup_overwritten` asserted
  `backup unchanged OR read() == saved`, and the recovery its sibling test
  already pins makes the second half true every time. Restated as surviving
  the loss twice.
- A new assertion that a cleared cache key forces a preload passed with or
  without the fix, because `_local_model_preload_needed` returns True on its
  own when no preload result has been recorded yet. The test now records one
  first.

Both were caught by mutation testing, which also found that a test for the
partials cleanup was satisfied by the real cleanup returning `(0, 0)` for a
model with nothing on disk -- it never observed whether the guard held.

## 2026-08-28 (tenth and eleventh rounds: two silent data losses, and a hang)

Two of the four defects in this pair of rounds destroyed user data with no
error message anywhere. Neither was found by reviewing a diff: both were found
by reading a file end to end and asking what happens to each branch when the
input is hostile.

### An unreadable key file was rewritten as an empty one

`KeyringSecretStore`'s insecure fallback (used where the Windows credential
store is blocked by policy) read its JSON through one `try/except` that
returned `{}` for *every* failure. A file that could not be read -- a
permission error, a lock held by a backup tool, a truncated write after a
power loss -- was therefore indistinguishable from a file that does not exist
yet. The next `set_api_key` then took that `{}` as the current contents, added
the one new key, and wrote the result back: every other provider's key gone,
silently, with the UI reporting success.

The reader now returns `(payload, damaged)`. `_set_insecure_api_key` raises a
`RuntimeError` naming the path rather than writing over a damaged file, and
`delete_api_key(provider, strict=True)` does the same; the stale-copy cleanup
that runs after a successful keyring write stays deliberately tolerant,
because failing there would undo a save that already succeeded.

### A settings file that is not UTF-8 killed the app at startup

`persistence.read_json_with_recovery` caught `json.JSONDecodeError` when
reading its backup candidates. `Path.read_text(encoding="utf-8")` does not
raise that -- it raises `UnicodeDecodeError`. Both are `ValueError`s, and only
the JSON one was named, so a settings, history or inventory file containing a
single non-UTF-8 byte propagated out of the store constructor and the app died
before its first window. The recovery path that exists precisely for a damaged
file could not run, because the damage was of the wrong kind.

Widened to `except (OSError, ValueError)` with a comment saying why both
members are meant, in `persistence.py` and in
`local_model_scan.load_scan_cached_models_payload`.
`transcript_history.import_from_file` got its own `UnicodeDecodeError` arm
with a message the user can act on, since there the file is one they chose.

The test fixture for this was itself wrong on the first attempt:
`json.dumps` defaults to `ensure_ascii=True`, so the "non-UTF-8" payload was
pure ASCII and the test passed against the unfixed code. `ensure_ascii=False`
was the difference between a test and a decoration.

### A hung target application froze the app at 100% CPU

`wait_for_paste_target_ready` polls the target window with
`SendMessageTimeoutW(..., SMTO_ABORTIFHUNG, ...)` before restoring the
clipboard. `SMTO_ABORTIFHUNG` makes that call return **immediately** for a
hung target rather than waiting out the timeout -- so the loop had no delay in
it at all. Measured with the real Win32 probe against a handle that names no
window, which returns just as fast: 953,446 probes in one budget window, one
core pinned, the Qt thread unavailable for the whole time. A `poll_interval_s`
(default 10 ms) and an `_is_window` early-out fixed it.

That provenance was recorded here as "a fake that always reports hung", which
does not survive being checked. Re-measured on 2026-08-30 on the same machine:
a pure-Python stub of the probe runs the loop at 15.6 M iterations/s, 33x too
fast to produce 953,446 in a 2 s budget, while the real
`SendMessageTimeoutW` against a non-window handle gives 0.99-1.01 M probes in
2.000 s (494-507 k/s) -- the same shape as the recorded 478 k/s. The number is
real; only the sentence about where it came from was not.

The same file had a second defect one layer down. `SendInput` can return a
short count, and the paste batch is `[Ctrl down, V down, V up, Ctrl up]`:
applications paste on the **key-down**, so two delivered events already mean
the text was pasted. A short send was treated as a clean failure, so
`send_paste_with_mode`'s auto path fell through to `WM_PASTE` and pasted a
second time, and the clipboard restore ran as if nothing had happened.
`_send_input_batch` now takes `committed_after` and raises
`TextMayHaveBeenPastedError` past that point, which the auto path re-raises
instead of retrying and which suppresses the restore.

### Every runtime hand-back is now unskippable

`_transcribe_worker`'s `finally` cleared diagnostics and cancel hooks *before*
releasing the runtime lease, because `AGENTS.md` requires exactly that order.
Anything raising in that bookkeeping therefore skipped the release and
stranded `_transcriber_runtime_lock` for the process lifetime -- after which
every dictation loads its own isolated runtime and a preload waits forever.
The order is kept; the bookkeeping is now wrapped so that its own failure is
logged and the release still runs from an inner `finally`.

Related, same commit: `_reset_transcriber_cache_locked` detaches the cached
transcriber before closing it. Closing first meant a `close()` that raises
left the dead runtime still installed as the cache, and the next dictation
used it.

### The tray menu handed back our own window as the paste target

`get_foreground_window` ended in `return self._remembered_foreign_window() or
hwnd`. The `or hwnd` fires exactly when one of our own tool windows is in
front and nothing foreign has been remembered yet -- which on a fresh session
is every path before the first recording. Starting the first dictation from
the tray menu hits it, because the notification-icon contract requires
`SetForegroundWindow` on the hidden 0x0 host window before `TrackPopupMenu`.

The transcript then went to a window that cannot take text. Worse than the
lost paste: `restore_target_window` calls `ShowWindow(SW_SHOW)` on the target,
which makes that helper window *visible*, so it passes the own-non-target
predicate from then on and is cached as the last foreign window for the rest
of the session.

Returning `None` is the fix -- the insert path reports "no target" rather than
pasting into nothing. The tray's `activated` signal, which fires before the
menu takes the foreground, now calls a new best-effort
`note_foreground_window()` so the window the user was actually working in is
remembered first.

### Two findings were reviewed and deliberately not changed

- The post-paste clipboard-contention warning is still raised with
  `keep_transcript_in_clipboard` enabled. It looks redundant -- nothing is
  restored in that mode -- but a user copy landing inside the window can still
  make the target paste the wrong text, and that is worth reporting.
- `allow_clipboard_fallback` is not honoured on the
  `TextMayHaveBeenPastedError` re-raise. Currently unreachable: no caller
  combines the two. Recorded rather than closed, so the next person to add
  such a caller finds it written down.

### Method notes

Every fix in these two rounds was mutation-checked: the fixed line is reverted
to its broken form and the test suite must go red. Three survivors were found
this way and each was closed with an additional test before moving on -- the
resume-path eviction order, the `single_group` coalescing key, and the two
gaps in the retranscribe reservation guard. A mutation that survives is not a
verdict on the code; it is a verdict on the test that was supposed to protect
it.

One survivor turned out to be an artifact of the harness rather than a gap:
the `-k` selector chosen for the run did not include the test that does catch
the mutation. Widening the selector to the whole file settled it. Check the
selector before believing a survivor.

## 2026-08-28 (ninth round: the measuring instruments were wrong)

Two of this round's findings were not about the code at all. They were about
the tools used to check the code, and both had been quietly producing wrong
answers for several rounds.

### The bytecode cache made mutation testing report random survivors

A batch of four mutations, run one after another, reported exactly one
"SURVIVED" -- and a different one on every run. The mutations were fine. The
harness was not: `spec_from_file_location` and ordinary imports use
`__pycache__`, and a `.pyc` counts as current when the source's mtime **in
whole seconds** and its size both match. Two mutations of one file that happen
to produce the same byte count, written inside the same second, make the second
run execute the *first* one's bytecode.

Measured: the four mutations produced exactly two colliding pairs, 10018 and
10015 bytes. So the run was not flaky in the usual sense -- it was
deterministic given the second boundary, which is why re-running "fixed" it and
moved the bogus result somewhere else.

Every mutation check in this project now runs with `PYTHONDONTWRITEBYTECODE=1`
and deletes the target's `.pyc` first. The direction of the error matters: a
false SURVIVED wastes an investigation, but a false DETECTED -- stale bytecode
from the *previous* mutation breaking the test -- would have signed off a test
that checks nothing. Both were possible.

The harness also has to survive being killed. A two-minute command timeout
killed it mid-case and left a mutated `controller.py` in the working tree with
nothing saying so; it was caught by `git status` before it could be committed.
It now writes a sentinel naming the file it is about to mutate and refuses to
start while one exists -- which promptly earned its keep on the next kill.

Two smaller harness rules came out of the same afternoon. A revert has to be
**one atomic replacement**: splitting the "lease built outside the guard" revert
into two cases produced an `_acquire_transcriber_runtime` that fell through
still holding the shared lock, so the run hung rather than reporting anything.
And scratch filenames need a namespace -- the review subagents share this
session's scratch directory, and one of them wrote its own `mutate.py` over the
harness between two runs.

### `QLabel.heightForWidth(w)` is not a function of `w`

The retranscribe note's reservation was justified by a measured pixel pair:
`IBM Granite Speech 4.1 2B Plus` (159 px) wrapping to 45 px while the narrower
`NVIDIA Nemotron 3.5 ASR 0.6B` (157 px) wrapped to 60. A reviewer could not
reproduce it. Neither could I -- three times, in three different ways, each
disagreeing with the last:

- A bare `QLabel` carrying the same stylesheet: reproduced the 45/60 split, but
  for different names than the real dialog does.
- The real dialog's label, sweeping the *argument* to `heightForWidth`: found a
  15 px shortfall at one width.
- The real dialog's label, **resized to each width before measuring**: found no
  shortfall at any width from 200 to 1100.

The third is the correct one, and the difference is the point:
`heightForWidth(476)` returned 60 px with the label 556 px wide and 90 px with
it 476 px wide. The same call, the same argument, two answers. A sweep that
varies only the argument is reading a cache.

So the comment, its test docstring and the `AGENTS.md` entry had all been
carrying a number produced by an instrument that does not measure what it looks
like it measures. They now say what reproduces, including the part that is
uncomfortable: **no under-reservation from the `horizontalAdvance` shortcut can
be produced at any reachable width with today's names.** The reason to measure
every candidate is not that the shortcut has been caught failing -- it is that
measuring all fifteen costs 1.26 ms on a cache miss and cannot be wrong.

A related correction in the same commit: the delete-prompt comment blamed
dialog *width* ("a long absolute path does not wrap at a space, so the dialog
grows to the longest path"). Measured, the width is constant at 502 px whether
8 folders are listed or 80. The height is what grows -- about 16 px per folder,
931 px at the realistic worst case of 52, crossing a 1080p usable height at 60.
The bound was right; the stated reason was not.

### What actually was a code defect

- A cancel that surfaces as a plain exception (the Cohere/Granite Node runtime
  kills its child, which raises `TranscriptionError`) returned from the preload
  arm *above* the runtime condemnation, so a half-loaded runtime stayed cached
  and was recorded with the success sentinel. The next dictation used it and
  never retried the load. The two arms on either side both condemn.
- The isolated branch of `_acquire_transcriber_runtime` created a transcriber
  and, if the lease constructor raised, dropped it -- a Node child process or
  ONNX session with nothing left able to close it.
- `_start_streaming_recording`'s outer guard still caught only `Exception`,
  one frame above two guards that had been widened to `BaseException` for
  exactly that reason.
- `model_download_coordinator._acquire_cache_lock` holds the machine-wide OS
  lock before storing it. A raise in between strands a real kernel lock with no
  reference, and unlike the in-process slot that blocks *other processes* --
  the benchmark worker, `scripts/download_model.py`, a second user of the same
  Model Dir -- until this process exits.
- The label-size tolerance introduced last round, `max(5 MB, 0.5%)`, accepted
  the very drift its docstring cited as its reason (`tiny` at 75 against 78)
  and was looser than 5 MB for every GB model, reaching 15.5 MB on `large-v3`.

Two of the previous round's fixes also turned out to be untested, found by
re-running its mutations through the corrected harness.
`_start_streaming_recording`
has **two** capture-failure arms and they were widened together, but the test
fails `_build_audio_capture`, which returns before `capture.start()` is ever
reached -- so reverting the second arm's guard left the whole suite green.
Reaching it needs a capture that builds and then refuses to start, which is
what a microphone held by another application actually does. The shared branch
of `_acquire_transcriber_runtime` had the same gap: the isolated branch has a
test for a raising lease constructor, the branch that actually holds the lock
did not.

### The same two statements, four frames apart

A reviewer of the round-9 controller work found that the guard I had just
added to `_acquire_transcriber_runtime` was missing one frame further out, in
`_TranscriberRuntimeLease.release()` -- close, then hand back, no `finally`.
Measured: `lock_reacquired_after_release = False`, and because `_released` is
set before either statement, the retry is a no-op.

That one omission was the root of three separate symptoms, which is what makes
it worth recording. All three workers -- `_transcribe_worker`,
`_finalize_stream_worker`, `_preload_model_worker` -- call `release()` from a
`finally` that sits *outside* their own `except BaseException` arm and emit
their terminal signal *after* it. So a close that raised did not merely fail to
close: it took the transcript with it. Measured on `_transcribe_worker`:
`ready = []`, `failed = []`, exception escaped, overlay stuck in Processing
with no error and no Retry. On `_finalize_stream_worker`: nothing emitted, so
`_streaming_recording` stays True and every later hotkey press is refused.

The fix is one `try/except BaseException/finally` in `release()`, and it makes
that method a true cleanup primitive: it always hands back and never raises.

Three smaller ones from the same review, each a placement rather than a
mechanism:

- the shutdown branch of `_acquire_transcriber_runtime` cleared its `orphan`
  marker *after* the close, so a close that raised let the outer arm close the
  same runtime a second time and the second raise replaced the first;
- the `BaseException` arm added to `_start_streaming_recording` released the
  lease but did not tear the handshake down, which its two sibling arms do
  precisely because `start_stream` otherwise publishes a session nobody owns;
- the justification I wrote beside the preload fix was wrong. It named the
  Cohere/Granite child-kill as the case that reaches the `except Exception`
  arm. Checked: that raises `TranscriptionCanceled`, handled by the arm above,
  and it lives in `transcribe_batch` -- that runtime's `preload_model` is
  `_ensure_process()` with no cancel check at all. The fix is right; the
  sentence next to it was not, which is the third time this session that a
  correct change shipped with unreproducible reasoning attached.

### Escaping is not validating

The XLSX export runs every cell through `saxutils.escape`, which is the right
call and looks like the whole job. It rewrites `&`, `<` and `>`. XML 1.0 also
forbids most control characters outright -- they cannot be escaped, they
simply may not appear -- so a single NUL, BEL or vertical tab produced a
worksheet that will not parse, packed into a `.xlsx` that was written with no
error at all and that Excel refuses to open.

Nothing a user types reaches those cells. What does is `runtime_details` built
from a runtime's own error output, the environment strings read off the
system, and transcripts returned by remote providers, which is why it had not
been seen.

The fix had to be narrow in both directions. Replacing only the forbidden code
points keeps a German transcript and an emoji intact; stripping non-ASCII
"to be safe" would have traded a file that cannot be opened for one that is
quietly wrong, which is worse. The test therefore compares the round-tripped
cell text against an exact expectation rather than asserting that the file
parses -- and the mutation that strips everything above ASCII is caught by the
umlaut case, not by the control-character ones.

### A backup nothing ever reads

Every persisted store here writes a `.bak` beside itself, and
`load_json_with_backup` prefers the primary and falls back to it. Five of them
then opened their load with `if not path.exists(): return <empty>` -- so the
fallback covered a primary that would not *parse* and not a primary that was
*gone*, which is the more likely of the two.

The consequence is not that the data is invisible; it is that the data is
destroyed. Measured on the transcript history: five entries, delete the
primary, load returns 0, and the next dictation saves that empty list over the
backup, leaving 1. `settings_store` does it inside the load itself -- a
missing primary writes defaults and refreshes the `.bak` in the same call.

Nothing was wrong with the backup mechanism, the atomic writes, or the
recovery path; each was correct and tested. The defect was one guard placed
in front of all of it, and it read as an obvious fast path.

Worth noticing about how it was found: not by reviewing a diff. It came from
reading a module nobody had changed, asking what the `.bak` is actually for,
and then testing that instead of testing the code that was in front of me.
Nine rounds of review over recent changes had not touched it, because it was
not a recent change.

### The instrument was the reservation itself

Four versions of one comment, three of them wrong, and every wrong version
came from the same unexamined assumption: that reading
`note.heightForWidth(w)` tells you how tall the text wraps.

`QLabelPrivate::sizeForWidth` ends in `.expandedTo(minimumSize())`. The result
is floored by the label's own minimum height -- which is exactly what the
reservation installs. Measured on a bare label, one identical call: 15 px at
`minimumHeight() == 0`, 400 px at 400, 15 px again back at 0.

So every measurement taken through that label was reading the reservation
back:

- "the identical call returned 60 px at label width 556 and 90 px at 476" was
  the dialog's own reservation at those two widths, published as proof that
  `heightForWidth` is impure;
- the sweep that replaced it, reporting all 15 candidates producing the same
  height at all 841 reachable widths, was one installed floor read 841 times.
  With the floor genuinely cleared the candidates differ at 134 of those
  widths and the advance-key shortcut under-reserves by 15 px at dialog widths
  678-690 -- inside the shipped minimum, on a shipped model name;
- the test asserting `needed <= reserved` was comparing `reserved` with
  itself, which is why an advance-key mutant survived it.

And the code had the same defect as the measurements. `max(...)` over readings
that cannot fall below the installed floor can only grow, so
`_reserve_note_height` was a one-way ratchet: narrowing the dialog and widening
it again kept the taller note (6 px for `small`, 30 px for a 63-char imported
id), taken off the transcript view, while `resizeEvent`'s docstring promised
the reservation was correct at every size.

My second correction of this entry was itself refuted the same way. I cleared
the floor -- and then ran the resize loop that collects the reachable widths,
which fires `resizeEvent`, which puts the floor straight back, before taking a
single reading. Clearing a confound and then re-establishing it before
measuring looks exactly like clearing it.

What generalises: when a measurement and the code under test share a
mechanism, agreement between them is not evidence. Three separate wrong
conclusions here were each internally consistent, reproducible, and confirmed
by a passing test.

### Varying two things and calling the result impurity

For three rounds the retranscribe reservation carried a claim that
`QLabel.heightForWidth(w)` is not a pure function of `w`, "measured" as 60 px
at label width 556 and 90 px at 476. A reviewer could not reproduce it in
4440 comparisons and named the real mechanism instead. Re-measured here with
the argument held fixed while only the label's width moved:
`heightForWidth(500)` returns 60 at every reachable width from 476 to 1316.
Pure.

The original measurement had changed the argument *and* the width together
and attributed the difference to the width. What does move the answer without
the argument changing is `minimumWidth()`, which Qt clamps the argument up to
-- `heightForWidth(200)` returns 120 at `minimumWidth() == 0` and 60 at 600 --
and the dialog reserves a minimum *height*, so it never applies here.

Two neighbouring claims in the same comment were checked at the same time and
both were partly wrong. "No under-reservation at any width" is true only
because the dialog's own 560 px minimum keeps the label at 476 or wider; below
that, at 415-419, both candidate keys under-reserve by 15 px. And "the
unpolished label reports 9 pt, which flips the choice between two shipped
labels" is right in its first half -- `setStyleSheet` alone leaves the label
at 9 pt and a 16 px line height until it is polished -- and wrong in its
second: the winner is the same either way, only the ordering below it differs.

The practical rule survived all three versions and is the only part worth
keeping: measure through the real, polished widget. What did not survive is
any of the mechanisms offered for *why* -- including the one this section
offers. See the section above: the real mechanism is `minimumHeight`, and
this correction was refuted the same day it was written.

### The fix moved the defect one level out, and made it likelier

`smoke_test.py` was rewritten so that asking where the settings live could not
migrate a legacy `tts_app` install. The same commit added a fresh-install
branch that reaches the model check, and loading a model calls
`preload_model` -> `_coordinated_download_if_missing` ->
`run_coordinated_download` -> `acquire` -> `_acquire_cache_lock` ->
`_download_lock_dir` -> `appdata_root()`. Which migrates. So the commit that
closed the side effect reopened it through a call chain that contains none of
the words a reader would grep for, and the new branch made it reachable in
cases where the old code had returned early.

Nothing in the script's own text is wrong about this; the help even says the
check "initializes the app data directory the same way starting the app
would". "Initializes" is the word doing the hiding: it names creation, and the
call also renames.

Two smaller ones from the same review, both in code written to be careful:
the settings reader falls through to the `.bak` when the primary raises
`OSError`, then copied *the primary* -- reading again the file that had just
refused, so the one failure the backup exists for became a crash; and the
"settings are unusable" branch skipped the model check although
`SettingsStore.load` quarantines that file and runs on defaults, which the
script's own message says.

### Three numbers that no build ever printed

The entry above about deriving a size from the wrong table gave the regression
as `2.13 -> 2.08`, `1.84 -> 1.80`, `1.03 -> 1.00`. The buggy formatter was
`f"~{megabytes / 1024:.1f} GB"` -- one decimal -- so it printed `~2.1`, `~1.8`
and `~1.0`. The three "after" values were computed from the description of the
bug rather than read off the code, in an entry whose subject is exactly that.
The source comment beside the fixed code had the opposite half wrong: it still
said six labels and named `large-v3`, which the log had already corrected to
four. Recomputing both formatters over the real table settles it in one
command, and the two texts now say the same thing.

### The second door

The `release()` fix above was checked by mutation, documented, and wrong by
half. Reviewing my own change afterwards -- reading every one of the 14 lease
release sites rather than the one I had edited -- showed that the guarded
statement was only the first of two. `release()` hands back through
`_release_transcriber_runtime`, which applies the deferred cache reset, which
closes the *cached* transcriber through the same `_close_cached_transcriber`
that swallows `Exception` but not `BaseException`. So the exact failure the
new `try` was added to survive still escaped, to the same worker, with the
same symptom.

Two things made it easy to miss. The mutation test proved the guard I wrote
was load-bearing, which is a different claim from "the method now holds", and
I had written the stronger claim into `AGENTS.md` as "never raises" without
reading what the call inside the `finally` does. The invariant is now stated
as what is actually guaranteed -- always hands back, swallows a failed close
and a failed deferred reset -- and explicitly not as "cannot raise", because a
logging handler that throws still escapes and no failure mode stands behind
chasing that.

The generalisable part: after fixing a call, read the callee. A guard placed
around statement A is worth nothing if statement B, one frame down, reaches
the same failure.

### Every run in this repo was hiding its test count

`pyproject.toml` sets `addopts = "-q"` and `AGENTS.md` told every agent to
pass `-q` as well. That is `-qq`, which suppresses pytest's final
`N passed in Xs` line entirely, so a green run printed dots, `[100%]`, and no
count at all. Measured on one module: 59 dots and nothing with the extra
`-q`, `59 passed in 0.26s` without it.

Nothing was broken by it, which is the point -- a run that collected three
tests looked exactly like one that collected the whole suite, and every
"the suite is green" this session rested on an exit code. The documented
command now omits the redundant flag, and the first run under it recorded
`1831 passed, 1 skipped in 102.08s`.

### Two of my own mutations were the thing that was wrong

Both survivors in the first mutation run were harness errors, not surviving
defects. One test used a `close()` that succeeded, so the ordering it existed
to pin could not matter. The other revert was split across two edits again --
the same mistake as the hung run earlier the same day -- leaving `transcriber`
bound to `None` so the mutation was a no-op.

Re-run properly, the second one *still* survives, and that is the honest
result: the teardown's own `except BaseException` catches the
`UnboundLocalError` from evaluating its argument, so pre-binding `transcriber`
changes no observable behaviour. It is kept because without it every such
failure logs a "Failed to tear down the stream connect" traceback that is
really our own unbound local. The comment and the test docstring now say that
rather than implying the line is load-bearing.

### What these say about the process

- **Check the instrument before publishing the measurement.** Three rounds
  quoted numbers from a `heightForWidth` sweep that was reading a cache.
- **A reviewer who contradicts you may still be wrong.** The round-8 reviewer's
  three central numbers for the note reservation disagreed with my first
  re-measurement; it took a third method to find that the reviewer's
  conclusion was right and both of our first measurements were not.
- **Prefer "I could not reproduce a failure" to inventing a justification.**
  The honest version of the reservation comment is weaker than the one it
  replaced, and it is the one that will still be true next year.

## 2026-08-28 (seventh and eighth adversarial rounds: the fixes were the bugs)

Two more rounds of three reviewers each, over the previous round's commits.
Every round so far has found defects in the round before it; these two found
them almost exclusively *in the fixes*, including two cases where a fix made
something reachable that had not been reachable before, and one where a
correction was itself wrong in the same way as the thing it corrected.

### A guard that created the failure it was written to prevent

Round 6 added a teardown call to the streaming capture-failure arm, because
the arm released the runtime lease but left the provider handshake running.
Correct diagnosis, wrong placement: the new call went *in front of*
`runtime_lease.release()`, and it is not exception-tight. It reaches provider
code and starts a thread, and `Thread.start` raises `RuntimeError` when the
process cannot create one -- so a plain `Exception` now stranded
`_transcriber_runtime_lock` for the process lifetime, which the old ordering
made impossible. The escaping exception also left the overlay on "Listening",
i.e. it destroyed the error report the arm exists to produce.

Before the fix that arm could not strand the lock. After it, it could. The
reviewer measured it: `LOCK ACQUIRABLE: False`.

The same round's `except BaseException` on the preload was copied from the
`except Exception` above it without the cancel check that arm *starts* with,
so pressing Cancel persisted "could not be loaded" for that model and the next
dictation re-raised it instead of retrying -- the exact failure the
`TranscriptionCanceled` arm three lines up documents and avoids.

### Deriving a value from the wrong table

The picker labels were changed from hand-written sizes to derived ones,
correctly, and then divided by 1024 and labelled "GB". `MODEL_ESTIMATED_SIZE_MB`
says in its own comment that it is decimal megabytes, and
`model_download_progress` converts it with `* 1_000_000` -- so the fix took the
four labels that were already correct two-decimal decimal GB and made every one
of them wrong. The formatter it introduced was `f"~{megabytes / 1024:.1f} GB"`,
i.e. binary *and* one decimal, so the four went
`cohere-transcribe-03-2026` `~2.13 GB` -> `~2.1 GB`, `granite-4.0-1b-speech`
and `granite-speech-4.1-2b` `~1.84 GB` -> `~1.8 GB`, `canary-1b-v2`
`~1.03 GB` -> `~1.0 GB`. The test could not see it because the test divided by
1024 too: it agreed with the code and the pair was self-consistent.

(A later version of this entry gave those results as 2.08, 1.80 and 1.00.
Those are what a *two*-decimal binary divisor would print, and no build ever
had one -- the numbers were derived from the arithmetic rather than read off
the code, in an entry whose whole subject is deriving a value from the wrong
table. Recomputed from `MODEL_ESTIMATED_SIZE_MB` through both formatters, and
the current `f"~{megabytes / 1000:.2f} GB"` restores all four to their
original strings exactly.)

(The first version of this entry said "six labels" and offered `large-v3` at
"~3.0 GB" as the most visible case. Both are wrong, and checking cost one
command -- `git show 3901440^` lists the pre-derivation labels. `large-v3` read
`~3 GB` before the derivation, so it was never one of the correct entries the
divisor regressed; it was under-stated already and the divisor merely
under-stated it differently.)

Its tolerance was 5%, which would also have accepted the 3.8% drift on `tiny`
that motivated it. Replacing it with `max(5 MB, 0.5%)` was still wrong in both
directions: it *also* accepts `tiny` at 75 against 78, and for every GB model it
is looser than the 5 MB it was meant to express, reaching 15.5 MB on
`large-v3`. The bound now follows the format the label uses -- exact below
1000 MB, where the label restates the table's integer, and 5 MB above it, which
is all two decimals of GB can move. Measured against the current table: every
MB label is exact and the worst GB label is 4 MB out, so both halves bind.

### A diagnostic that moved the user's data folder

Round 6 stopped `smoke_test.py` rewriting the settings file. Round 7 found the
same failure one level up: `settings_path()` goes through `appdata_root()`,
which creates the folder and, when only the legacy `tts_app` one exists,
renames the user's entire data directory onto the current name. So *asking
where the settings live* migrated settings, history and recordings. Measured
with a scratch `APPDATA`; the round-6 verification missed it because it
compared directory contents in states where the directory already existed.

`app_paths` now has read-only resolvers, and the script reports a settings file
that will not parse instead of silently loading defaults from the repaired copy
and calling the default model "the configured local model".

### One glyph at a time is the wrong shape

`import_model.py --validate-only` printed U+2713 on success. `sys.stdout`
becomes cp1252 the moment output is redirected on Windows, so a *complete,
valid* model crashed the script with `UnicodeEncodeError` and exit 1 -- while
19 passing tests said it was fine, because `capsys` swaps in a UTF-8 buffer and
the encoder never runs.

Fixing those two glyphs left three em dashes in the same file, which encode in
cp1252 (0x97) and therefore only *look* wrong -- U+FFFD in any UTF-8 editor,
which is where a captured log gets opened. And a sweep then found
`download_model.py` drawing its SSL-error box with 63 U+2550 characters:
stderr's error handler is `backslashreplace` rather than strict, so that one
never crashed either, it just wrapped the corporate-proxy guidance -- the text
a Zscaler user pastes into a ticket -- in two walls of literal `\u2550`.

Three files, three symptoms, one cause. The assertion is now on the cause: no
non-ASCII in any string literal any script evaluates. Writing that test
immediately found a fourth thing, that two scripts hand `__doc__` to argparse,
so their module docstrings *are* printed and could not be exempt.

### The correction that repeated the mistake

Round 7 corrected "Parakeet is the fastest local model by a wide margin" --
`tiny` measured 0.033 against 0.043 -- and, to justify the default anyway,
computed a word-sequence agreement against `large-v3` from the transcripts the
benchmark already stores. Parakeet came out at 98.1%, the highest in the run,
and that went into the report, `AGENTS.md`, the README and `docs/models.md` as
"the highest of any model measured".

Round 8 took the same data apart. Re-run with each of the 13 working
transcripts as the reference in turn, Parakeet's rank moves between 1st and
8th; it is 1st under `large-v3` and `medium`, 3rd under `large-v3-turbo` and
Cohere, 5th under Granite 4.1. The whole gap is **one token out of 52** -- and
on that token the reference is the one that is wrong, writing `transkriptiere`,
which is not a German word, where Parakeet, turbo and Cohere all write
`transkribiere`. Parakeet's lead came from also reproducing the reference's
doubled "richtig".

So an unsourced superlative had been replaced with a sourced number that did
not mean what the sentence around it claimed. What the measure *does* support
is robust under every reference and is what it is now used for: Plus is last of
12 every time and NAR 11th or 12th -- neither transcribed the recording -- and
`tiny` is 10th or 11th every time.

The published value for Plus was also not reproducible from the published
method: `difflib` discards popular elements of its *second* sequence once it
exceeds 200 items, so the 378-token transcript scored 1.4% in one argument
order and 2.8% in the other. The report now gives the exact call, including
`autojunk=False`.

And the retraction in `granite-speech-4.1-onnx-variants.md` was wrong in the
same way: it withdrew Plus's 0.81 and NAR's 0.49 as having "no source" after
checking only `benchmark_history.json`. Both are in this log, from a manual
session on a 16.9 s English / 13.4 s German clip pair. They are not
unsourced -- they are not comparable, which is a different sentence.

A third pass was still needed after that. The rewritten report said the
Parakeet-versus-`small` comparison "does survive every choice of reference" --
repeated from the reviewer's summary without being checked. It does not: it
reverses under five of the thirteen, including `small` itself. Between two
models that both worked, this measure supports nothing, and the fourth version
of the paragraph says so.

### What these two rounds say about the process

- **A fix inherits the burden of the thing it fixed, and then some.** Round 7
  fixed round 6; round 8 fixed round 7. Two fixes made a failure *newly*
  reachable, which no amount of testing the original bug would have caught.
- **Mutation-test the assertion, and check the test is not short-circuited.**
  Three tests written this round passed under their own mutation. The preload
  one passed because the worker's *pre-acquire* cancel check returned before
  the code under test ran -- the same shape as the round-6 watchdog test, which
  the log already records. The note-height pair each passed under the other's
  mutation, which is why both are kept.
- **A retraction is a claim.** "This figure has no source" needs the same
  search a positive claim needs, and it did not get one.
- **Check a superlative against the thing that would overturn it.** Both
  versions of the Parakeet claim were reached by finding a number that
  supported the conclusion, not by asking what would refute it. Re-running the
  same measure under a different reference took one command.

## 2026-08-28 (sixth adversarial round: a deadlock, an inert fixture, and a destructive smoke test)

Three reviewers again, over the fifth round's commits, plus my own pass over
the two commits no reviewer had been given. The pattern held for the sixth
time, and this round was the largest yet: three HIGH defects in the previous
round's fixes, two HIGH defects in code I had written and mutation-checked,
and roughly thirty documentation claims that were wrong or unsourced.

### The one I found myself: the CLI hung forever above 8 KB

`scripts/benchmark_local.py --isolated-case` -- the default -- waited for the
child process to exit and only then drained its result queue. A
`multiprocessing.Queue.put` returns immediately and a feeder thread writes the
pickled payload into an OS pipe, so the child blocks at exit until the parent
reads it. Waiting for the exit first is therefore a deadlock as soon as the
payload outgrows the pipe buffer. Measured with the real classes: 8 KB
completed, 16 KB hung forever. The payload is `asdict(case)`, i.e. every run's
full transcript, so a few minutes of audio or a short clip at `--runs 3`
reaches it -- the repository's own 24 s sample is why nobody hit it. And the
wait had no budget at all, so the CLI just stopped with no output.

The shipped app was never affected and the contrast is worth keeping:
`benchmark_process.py` uses `subprocess` with a dedicated stdout reader thread
that drains the pipe concurrently, and `src/` uses no `multiprocessing`.

The same function's cancel branch still had the single long `join(2.0)` that
the rest of the file had just removed. Measured: `Process.join(6.0)` held an
interrupt raised at 0.5 s until 6.01 s, the poll loop delivered it at 0.62 s --
the identical deferred-signal defect as the thread case, so `_join_case_thread`
became `_join_case_worker` and serves both.

### The smoke test could carry away the user's configuration

`smoke_test.py --check-model` called `SettingsStore().load()` on the real
settings path. That is not a read: it creates the file and a `.bak` when none
exists, rewrites it whenever the stored payload differs from the normalized
one, and renames both the file and its backup to `*.corrupt.<timestamp>` when
the JSON will not parse. A diagnostic script quarantining a user's settings is
the worst outcome in this session. It now loads a throwaway copy, verified to
leave the directory byte-identical in all four states.

The same step also ran for remote engines, where the transcriber is built
without a secret store and dies with "API key is missing" -- so `--strict`
returned 1 on a perfectly healthy install -- and where no provider implements
`preload_model` at all.

### The suite's cache isolation was inert

The fifth round added a fixture setting `HF_HOME`, `HF_HUB_CACHE` and
`HF_HUB_OFFLINE` to stop the suite downloading models. It did nothing.
`huggingface_hub` computes those constants **at import**, and a test module
imports it at module scope, which pytest does during collection -- before any
fixture runs. Measured after collection: the constants still pointed at the
developer's real `~/.cache/huggingface/hub` with offline False. The only thing
actually preventing downloads was the other half of the fixture, the
`_coordinated_download_if_missing` stub.

It moved to `pytest_configure`, which runs before test modules are imported,
and the isolation is now verified live after collection. That also replaced one
temp directory per test with one per session: `tmp_path_factory` rescans its
base directory on every call, so the per-test version cost ~1750 extra
directories and seconds of pure scanning.

### Rekeying a test dropped the coverage it was rekeyed away from

The fifth round rekeyed the faster-whisper between-segments cancel test from a
call count to decoding progress, for a good reason. But the call count had been
the only thing pinning the check *above* the model load, and the new key cannot
see it: deleting that check passed the entire suite. A job cancelled while it
waited in the single-worker queue would pull a multi-gigabyte model into memory
to throw the result away, holding the shared runtime lease while doing it. A
dedicated test now asserts the model is never constructed.

The lesson generalises: when a test's key changes, ask what the *old* key was
covering that the new one cannot.

### Three workers could never resolve

The fifth round added an `except BaseException` arm to `_transcribe_worker`
because the terminal signal sits after the `finally`. Three sibling workers had
the identical shape and were left alone. Measured consequences:

- `_finalize_stream_worker`: no terminal signal, `_streaming_recording` stays
  True, and every later hotkey press is refused with "Streaming transcript is
  still finalizing" until Cancel or a restart.
- `_preload_model_worker`: no `model_preload_done`, so `_preload_phase` keeps
  describing a preload that ended.
- `_start_batch_recording` built its capture outside any `try`: Qt prints the
  traceback and continues, so the overlay sat on "Listening" forever with no
  error text and every retry reproduced it.

And the headline fix itself was incomplete twice over. Its guard released the
runtime lease but left the handshake running, so `start_stream` published a
session nobody owned and the *next* dictation failed with "Streaming session
already active". Meanwhile `_acquire_transcriber_runtime` -- one frame deeper --
still cleaned up under `except Exception`, so the exact stranded-lock failure
the commit message described was fully reachable through it.

Worth recording plainly: the trigger that commit named,
`float(vad_energy_threshold)` on a corrupt stored value, **cannot happen**.
`AppSettings.from_dict` already coerces and clamps it. The guards are defensive
depth and the comments now say so.

### Sizes drift when they are written twice

The picker labels hand-wrote a download size next to each model name,
duplicating `MODEL_ESTIMATED_SIZE_MB`. That table gets corrected whenever a real
download disagrees with it; the label did not follow. `distil-large-v3.5` read
"~756 MB" against a measured 1516 and `large-v3-turbo` "~809 MB" against 1622 --
the two models a user picks between by size, both understating themselves by
half, and AGENTS.md already recorded the 756 MB figure as a *fixed* defect.
Almost every other entry was a few percent out from dividing by 1000. The label
is now derived, and a test rejects any stated size more than 5% from the table.

### The measurement that justified the default was not in the repository

Every published Parakeet, Canary and Nemotron figure cited a benchmark run that
existed only in `benchmark_history.json` on one machine. It is now committed as
`docs/benchmarks/amd-ryzen-7600x-intel-arc-a750-2026-08-25.md`, without the
private German recording or any transcript.

Checking it against the history retired two more numbers. Nemotron's
long-published "0.229 RTF and 0.81 s cold load on the repository sample"
matches no run: the two real runs are 0.21 with a 1.78 s load and 0.24 with a
1.90 s load, and that sample is 2.1 s of synthetic sine tones no run used.
Canary's "RTF 0.134 / 0.135" has no source at all -- its only benchmark case
errored with "Canary cannot detect the language".

### What this round says about the process

Six rounds, and every one has found defects in the round before it. Three
specific habits earned their keep here:

- **Mutation-check the assertion, not just the fix.** Three tests I wrote this
  round passed under the mutation they were written for. One took three
  attempts: the pre-run cancel check consumed the single raise before the
  watchdog ever polled, and `TranscriptionCanceled` was raised by the post-run
  check either way, so only asserting on the *exit path* discriminated.
- **A fix inherits the burden of the thing it fixed.** Five of this round's
  findings were in fixes made one round earlier, three of them mine.
- **Restart dead agents.** Two of the three round-6 reviewers died on a session
  limit having produced nothing. Both were relaunched; between them they
  produced five of this round's HIGH findings.

## 2026-08-28 (fifth adversarial round: a stranded lock, and a suite that downloaded models)

Three reviewers over the previous round's commits. The pattern held for the
fifth time: the round found defects in the fixes the round before it made,
including two of mine that had been committed with a mutation check.

### The HIGH one: a lease nobody owned

`_build_audio_capture` sat after the block whose three `except` arms release
the streaming runtime lease and before the lease is stored in
`_active_stream_runtime_lease`. Nothing owned it in that window, and the call
can raise -- `float(vad_energy_threshold)` on a corrupt stored value, or the
`AudioCapture` constructor. Measured on a real controller with the call
patched to raise: `runtime_in_use` True, `active_count` 1,
`_active_stream_runtime_lease` None, and a later shared acquire returning
False. That is the process-lifetime failure the *previous* round had written
four lines of comment about while hardening a statement that cannot raise
(`set_cancel_check` assigns two attributes). Every later preload and audio
import would block forever, every dictation would build its own isolated
runtime, and `_transcription_runtime_active()` would stay True so no deferred
cache reset could ever run.

### Both of the previous round's UI fixes were incomplete

- **The retranscribe note's worst case was bounded by the wrong set.** It
  measured the longest entry in `LOCAL_MODEL_LABELS`, but the note interpolates
  `local_model_short_label(self._entry_model)`, which returns an unrecognised
  id verbatim -- and `_entry_model` comes from a history entry, so a History
  import can carry anything. Measured with a 63-character id at the dialog's
  own minimum width: 60 px reserved for a note that takes 75. The reservation
  now takes the longer of the widest known label and this entry's own.
  Rewriting the test around it corrected the invariant too: it had compared
  heights *across* dialogs, which is wrong once each dialog's worst case
  depends on its own entry. What must not change is the height *within* one
  dialog as the user works the model picker, so the test now drives every
  entry in the combo at four widths.
- **The caption tuples were right and untied.** Nothing linked
  `RECORD_BUTTON_CAPTIONS` and friends to the captions the code actually sets,
  and the commit that introduced the constants left the literals in place at
  three call sites. Both fixed, with a test that drives every runtime caption
  path and asserts each observed caption is in the tuple that sizes its button.

### A vacuous assertion that a mutation check had passed

The assertion added to `test_a_download_canceled_during_a_preload_is_not_a_broken_model`
was answered by the cache-key branch, not the condemned-runtime branch its
comment described: `_preloading_controller` never sets
`_transcriber_cache_key`, so the final `cached_key != identity` comparison
already returns True. My earlier mutation run had reported it detected --
because a *different* test I had added in the same batch covers that branch.
Two tests, one mutation, and the attribution was wrong. The fixture now sets
the cache key, and the mutation is detected by the test that claims it.

### My own CLI cancel fix reintroduced the defect it removed

The wind-down after Ctrl+C was one `worker.join(timeout=10.0)`. On Windows
CPython's lock acquire ignores the interrupt flag, so no signal is delivered
until the call returns. Measured on this machine:

| call | interrupt sent | KeyboardInterrupt raised |
| ---- | -------------- | ------------------------ |
| `while alive: join(0.15)` | 0.500 s | 0.630 s |
| `join(6.0)` | 0.500 s | 6.011 s |
| `join()` | 0.500 s | 8.000 s (thread's full life) |

So it is the *timeout* that makes the interrupt arrive, not the join -- the
timeout returns to bytecode, where the pending signal fires. The docstring
had credited the join. Every wait is now a poll against a deadline, and four
smaller holes in the same handler are closed: the worker starts inside the
`try` (an interrupt in the few bytecodes after `start()` escaped without ever
setting the cancel flag), a case that finished in the instant of the interrupt
is kept rather than discarded, a case outliving the wind-down budget is
reported (the thread is a daemon, so `transcriber.close()` never runs and the
Cohere/Granite `node.exe` is orphaned), and the isolated worker no longer
records a `BenchmarkCancelled` as a failed benchmark case.

### The test suite was downloading models

Isolating the Hugging Face cache per test -- so the inventory tests stop
depending on which models the developer happens to have -- immediately turned
one faster-whisper unit test into a real `snapshot_download` that ran for 42 s
and would have written 486 MB. It injects a fake model factory and never
wanted a download; it was only fast because the cache was warm. **That is what
a clean CI runner has been doing on every run.** The fixture now points
`HF_HOME`/`HF_HUB_CACHE` at an empty directory, forces `HF_HUB_OFFLINE`,
disables the ModelScope fallback (plain urllib, it does not read
`HF_HUB_OFFLINE`), and stubs out the pre-fetch itself.

Two attempts before that one were wrong and are worth recording:

- Gating the pre-fetch on "the caller supplied its own model factory" looked
  clean and broke the two tests that exist to assert the pre-fetch happens --
  they inject a factory precisely to observe the ordering.
- Stubbing `_has_valid_model_snapshot` instead of the method above it made
  every Whisper model look installed, because that predicate is also what
  `find_cached_models` detects with.

The files that test the download path take the real method back through a
shared fixture, which is the same seam used deliberately rather than by
accident.

### One cache root on one side, two on the other

The ONNX inventory and loader searched a single root while `delete_cached_model`
always spanned both the Model Dir and the default cache. So a model fetched by
`scripts/download_model.py`, which writes into the default cache, went
invisible the moment a Model Dir was set: the Local tab reported it missing,
the preload downloaded it again, and Delete would then remove the copy the scan
had never listed. Now symmetric. `webgpu_download_destination` is untouched, so
download progress still measures the one directory a download writes into.

### Documentation that contradicted the code, and numbers that were not sourced

Changing the default model reached further than the commit did. `quick-start.md`
still told a new user the first dictation downloads "the `small` Whisper model
(~486 MB)"; `models.md` marked `small` as the default nine lines above the table
that marks Parakeet as the default; `README.md`'s settings table said `small`;
and the candidate evaluation's headline paragraph still said Parakeet "is not
implemented". All corrected.

The numbers were worse, and the fix was to go back to the source.
`benchmark_history.json` holds one run measuring both models on the *same* 24.3 s
German recording at `device=cpu`: Parakeet 0.0428/0.0423, `small` 0.152/0.1553.
So the honest figures are **0.042 against 0.152, a 3.6x difference on one clip**.
What had been published instead was "RTF 0.046 EN / 0.043 DE against 0.151":
0.043 is the German number this repository had corrected to 0.042 two days
earlier and written down as a misquote; 0.151 comes from an older run on a
different clip; and no English Parakeet measurement exists in the history at
all. The "25 European languages" claim turned out to be true and unsourced --
the model card in the downloaded snapshot lists exactly 25 codes -- so it is
now attributed rather than asserted.

Three offline paths had also lost the default model: it has no ModelScope
mirror (the script's docstring promised one for everything), it was missing
from the git-clone list, and the SSL help box matched a substring only the
mirrored error message carries, so an unmirrored model got a bare "Download
failed" where `--model small` got the CA-bundle guidance. `import_model.py`
was the worst of them: it validated files before checking the model, so a
Parakeet folder was told to download `model.bin`, `tokenizer.json` and
`vocabulary.txt` from a repository that contains none of them, and the
accurate "this script imports CTranslate2 models only" message was
unreachable.

## 2026-08-27 (third and fourth adversarial rounds, and the default model)

Two more review rounds over the previous rounds' commits. The pattern from
round two held again: every round found defects in the round before it, and
several of them were in code written to fix a defect.

### Cancel was installed everywhere except where it mattered most

- **The preload never installed a cancel check at all.** Overlay Cancel could
  stop a transcription but not a preload, and a preload's *own* download --
  the one a transcriber starts from its load path while waiting on the
  machine-wide slot -- had nothing to poll. Fixed by installing a
  generation-scoped check on the shared transcriber before `preload_model()`.
- **A canceled preload was recorded as a successful one.**
  `_record_model_preload_result(key, generation, None)` is the *success*
  sentinel, so the cancel branch marked the half-loaded runtime as preloaded
  and the cached key still matched the settings snapshot. Nothing would ever
  retry it. The branch now condemns the runtime
  (`_pending_transcriber_cache_reset`), which `_local_model_preload_needed`
  reads before the cache-key comparison.
- **`self._cancel_check` was passed raw into the download coordinator.** The
  base class has `_is_cancel_requested`, which never raises, logs once and
  latches; the raw attribute does none of that, and the coordinator re-raises
  whatever escapes a check -- so a user check that raised would have failed
  the download instead of the cancel. All four local engines now pass the
  base method.
- **`close()` between the two locks raises `TranscriptionError`, not a
  cancel.** `transcribe_batch` takes `_model_lock` and `_inference_lock`
  sequentially, so a `close()` in the gap unwraps the sessions the run is
  about to use. It is not a user cancel: a settings save and a resume-driven
  reset take that path too, and the controller renders a cancel as a bare
  "canceled" with no text and no Retry -- which would present a runtime the
  user did not stop as one they did, and drop the recording.

### Two of my own fixes were verified wrong, and one report was wrong

- **A precondition assertion that could not fail.** I asserted the four header
  buttons are fixed-width *after* `_balance_header_flanks` ran -- which is the
  function that calls `setFixedWidth`. The mutation check returned VACUOUS.
  Replaced by a `sizeHint()` fallback plus a test that drives the real header
  shape: two buttons per group, one of them unpinned.
- **An invalid mutation, reported as a pass.** To check the retranscribe
  note's `heightForWidth`, I mutated by *adding* `setFixedHeight` rather than
  by reverting the flag, and reported "detected". Challenged, the honest
  mutation came back VACUOUS: `QLabel.setText()` internally restores
  `sizePolicy().setHeightForWidth(wordWrap)`, so the explicit call changes
  nothing. Measured sequence on this label:
  `setWordWrap=False setSizePolicy=False setAlignment=False setText=True`.
  The reviewer's stated mechanism was wrong and their conclusion was right.
- **A pixel test that measured the rectangle instead of the text.**
  `QWidget.render()` defaults include `DrawWindowBackground`, so every pixel
  in the label came back opaque: 1792/1792. Centred and left-aligned both
  reported the span `(0, 111)`. Rendering with `DrawChildren` only, plus an
  assertion that not every pixel is opaque, makes the test detect a
  left-aligned label.
- **A dead `layout().activate()`.** The note reservation called it before
  reading `note.width()`, with a comment asserting that `resizeEvent` fires
  before the layout runs. Instrumented: across five observed calls at dialog
  widths 640/640/600/560/320 the width was identical before and after the
  call. Removed, and the comment replaced with what was measured.

### The status text was never centred, and the flanks are why

The header is `[Record][Pinned] <label> [Clear][Copy]` and the label is the
only stretching item, so Qt gives it the span the four fixed-width buttons
leave over -- whose midpoint is the header's midpoint only while the two
groups are equally wide. They were 158 px against 134 px, putting every status
word 12.0 px right of centre in every state. It had been 7 px until the 78 px
Record button replaced the 68 px History button as the first item, so it was
never centred and got worse. Balancing the flanks at construction measures
0.0 px offset in every state, both pin modes, with and without the queue, and
the overlay is still 470 px wide because the controls row, not the header,
sets the width.

### Round four: what the tests were not testing

- **Three "identity" tests compared a tuple instead of observing an
  outcome.** Converting them to drive `on_settings_changed` and assert on the
  closed runtime and the preload immediately surfaced a real distinction the
  tuple comparison hid: a *remote* runtime change must close the cached
  transcriber and must **not** preload, because there is no model to load.
- **The cancel-check source scan was porous in four ways.** It only looked at
  classes whose bases literally name `ITranscriber`, so a base imported under
  an alias, a subclass of a subclass, an annotated assignment and
  `setattr(self, "_cancel_check", ...)` all walked past it. Replaced by the
  conservative inverse: flag every `self._cancel_check` assignment in the
  package, with a named allow-list for the one helper that legitimately owns a
  field of that name. Each of the four shapes is now a test case.
- **`_local_model_preload_needed`'s condemned-runtime branch was unpinned.** A
  mutation replacing its `return True` with `pass` passed the whole suite,
  because the outcome assertion I had just added was satisfied by a different
  branch. Pinned directly.

### Two performance findings, one of which was not what it looked like

- **`import stt_app.local_benchmark` pulled numpy and 352 modules** because of
  a module-level `TranscriptionCanceled` import; moving it into the function
  took it to 176 and 0.081 s. A round-four reviewer then showed the win does
  not reach the worker subprocesses, which import
  `transcriber.local_faster_whisper` themselves. The real driver was the
  transcriber package's eager provider imports.
- **`stt_app/transcriber/__init__.py` now resolves its names lazily**
  (PEP 562). Importing any submodule runs the package first, so the download
  and inventory-scan workers were each paying for the AssemblyAI, Azure,
  Deepgram, ElevenLabs, Fun-ASR, Groq and OpenAI modules at every launch.
  Measured on the download worker: 0.232 s / 330 modules down to 0.114 s /
  234. What remains is `stt_app.vad` importing numpy at 61 ms, which is a real
  dependency of a module that is actually used.
- **The benchmark CLI could not be interrupted in its non-default mode.**
  `--isolated-case` (the default) terminates the child process, which is why
  the `cancel_check` parameter of `run_benchmark_cases` had no production
  caller at all. `--no-isolated-case` ran the case on the main thread, where
  Python cannot run a signal handler while the process sits inside
  `InferenceSession.run` -- so Ctrl+C was invisible until the call returned,
  4.46 s for one Canary run times `--runs`. The case now runs on a worker
  thread with the main thread in `join()`, and the flag Ctrl+C sets is handed
  to the model as `cancel_check`.

### The default model is now Parakeet

`DEFAULT_MODEL_SIZE` was faster-whisper `small`. The note in `AGENTS.md` said
to keep it "until real target-hardware benchmarks justify switching"; those
benchmarks exist now and say the opposite. On a Ryzen 5 7600X,
`parakeet-tdt-0.6b-v3` measures RTF 0.046 EN / 0.043 DE against 0.151 for
`small` -- about 3.3x faster on the same CPU -- for 670 MB against 484 MB,
over 25 European languages with its own language detection, and it keeps every
property that made `small` the zero-setup choice: pure Python, CPU only, no
GPU, no Node.js.

What it gives up is streaming, because onnx-asr is batch-only. `DEFAULT_MODE`
is `batch`, so the out-of-the-box combination is consistent, and switching to
streaming mode already tells the user to pick a streaming model.
`DEFAULT_FASTER_WHISPER_MODEL_SIZE` (`small`) was added for the default
*within* that runtime, which `LocalFasterWhisperTranscriber` and the benchmark
CLI use -- without it, faster-whisper's own default argument would have become
an onnx-asr model id. Changing the constant does not touch an existing
install: `SettingsStore.load` falls back to the default only when the key is
absent, which is now a test rather than an assumption.

The change broke 26 tests, all of which had been relying on the default being
a streaming-capable, language-selectable Whisper model without saying so.
Naming a model explicitly in those tests is the fix and also documents what
each of them actually needs.

## 2026-08-27 (second adversarial round: the fixes reviewed, and their own defects)

The rule from the previous round -- a fix is a change and inherits the same
burden -- paid for itself: two agents reviewing only the *previous round's
commits* found ten further defects, one of them HIGH.

- **The cancel fix stopped short of the preload.** Every local engine now maps
  a canceled model download onto `TranscriptionCanceled`, but
  `_preload_model_worker` still caught it in its generic branch: it told the
  user the model "could not be loaded" *and persisted that failure for the
  key*, so the next dictation re-raised a stored error for something the user
  had chosen to stop. `run_benchmark_cases` had the same shape one level down,
  where the consequence is a permanent `error` row in benchmark history. Both
  now treat it as the cancel it is.
- **A per-engine cache key that was still too coarse.** Scoping
  `_TranscriberIdentity` per engine fixed the "every save reloads the model"
  defect, but `local` is four runtimes with four constructor signatures. The
  flat local branch made Parakeet reload its 670 MB model when the user typed
  a custom-vocabulary term onnx-asr never receives. Splitting it per runtime
  needed a test that pins *both* directions per field, or the split would be
  the next silent over-scope.
- **A `.get(engine, "")` that could only fail silently.** Reading the API-key
  flag through a defaulted lookup meant a future engine missing from
  `_ENGINE_KEY_FLAGS` would read *no key at all* and quietly share one identity
  with itself. Strict indexing plus a test that both engine maps cover every
  remote engine turns that into a suite failure at the moment the map is
  incomplete.
- **A guard clause in the wrong order.** `show_idle_status` returns early while
  a preload owns the overlay, which is right -- but it sat above the four
  hotkey-registration error branches, so a running preload swallowed the one
  message a user must see. Order matters in a chain of early returns; place a
  cosmetic gate below the error ones.
- **A subclass override that skipped the base setter.** faster-whisper assigned
  `self._cancel_check` directly instead of calling `super().set_cancel_check`,
  so it never re-armed the once-per-check failure log. Because the runtime is
  cached for the app's lifetime, "once per installed check" silently became
  once per process.
- **A lock the class did not depend on -- yet.** `close()` unwrapped the cancel
  hooks under `_model_lock` only. No caller can reach it mid-run today, but a
  class whose correctness rests on its callers' scheduling is one refactor from
  a silent regression, and the failure mode here is the cancel quietly doing
  nothing. Both locks now, in the order `transcribe_batch` acquires them.
- **A reserved height measured against the wrong worst case.** The retranscribe
  language note reserved two dialog lines; the note can carry a retired-model
  substitution *and* the Canary warning at once, which measures 45 px against
  38 px reserved, so the buttons below moved by 7 px. Measured rather than
  estimated, then pinned by a layout test.
- **A vacuous test scanner.** The check that the Node runner's imports match
  `package.json` matched only `from "..."`. A side-effect import, a multi-line
  named import, a re-export and a dynamic `import()` all read as "no
  dependency", so the check passed by finding nothing. All five forms now, with
  the scanner itself under test.
- **Nine of the round's ten fixes were mutation-checked** (revert the fix,
  confirm the paired test fails, restore). The tenth -- strict engine-map
  indexing -- has no mutation because its guard is the map-completeness test
  rather than a behavioural assertion; recorded here rather than left implied.

## 2026-08-26 (adversarial round on the cancel, preload-phase and retirement work)

A review round over the three preceding commits found nine defects worth
recording, several of them in the *fixes themselves* rather than in the code
they touched.

- **A cancel that frees nothing.** `LocalOnnxAsrTranscriber` wraps every ONNX
  session's `run` so `RunOptions.terminate` becomes reachable. The wrapper is
  stored in the session's own `__dict__` and holds the original *bound*
  method, whose `__self__` is that session -- a reference cycle, so `close()`
  freed nothing until a generation-2 collection happened to run. The whole
  point of the cancel was to release the CPU *and the model*. Fixed by
  restoring each session's `run` in `close()`.
  - The first attempt still failed its own test: `_install_cancel_hooks`
    walked the model with a **recursive local function**, and a closure that
    calls itself is a second cycle through its own cell -- which also held the
    list of collected sessions. An explicit work list fixed it. Lesson: when a
    test asserts an object is freed, disable the cyclic collector
    (`gc.disable()`), or refcount-only bugs pass.
- **Pressing Cancel during a download reported a failure.** All four local
  engines surfaced `ModelDownloadCanceled` as "Failed to download ..." -- an
  error dialog for the thing the user had just asked to stop. It is also what
  shutdown raises. One shared context manager in `ITranscriber` now maps it to
  `TranscriptionCanceled`.
- **A cancel check that raises logged a traceback every 0.25 s.** The
  ONNX/WebGPU reader polls it for the whole transcription. Latched to once per
  installed check.
- **A preload key that was not the runtime identity.** `_model_preload_key`
  described fewer fields than `_transcriber_identity`, so a successful preload
  could be credited to a runtime built from different settings. They are now
  the same function.
- **An identity that read fields its engine never touches.** Listing every
  provider's model field unconditionally meant pasting an Azure endpoint
  unloaded a multi-gigabyte *local* model. The identity is now built per
  engine -- and building it that way exposed two fields that had been missing
  entirely (`has_api_key`, `allow_insecure_key_storage`).
- **`invalidate_transcriber_credentials("groq")` invalidated nothing.** A
  string is iterable, so the membership test compared `"groq"` against
  `{"g", "r", "o", "q"}`. Every caller happened to pass a list, but the
  signature accepted the string form.
- **The JavaScript probe outlived its packages.** After the raw Granite paths
  were deleted, `_run_transformers_import_probe` still imported
  `@huggingface/tokenizers` and `onnxruntime-node`. Both resolve today only
  because npm hoists them out of `@huggingface/transformers`; neither is
  declared. Had that hoist changed, the probe would fail, its own `npm
  install` repair could not have fixed it, and every ONNX dictation would end
  in "run npm install" forever. Two tests now pin the probe to the runner's
  imports and to `package.json`.
- **A published number that was never counted.** The retirement write-up said
  the NAR/Plus encoders carry **48 `Einsum` nodes**; that came from
  `grep -c -o`, which counts *lines*, not occurrences. Re-counted three ways
  against the actual graphs -- protobuf `op_type` fields, distinct exporter
  node names, and `equation` attributes -- the answer is **16**, matching the
  repository's own 2026-06-24 record. The raw byte string appears 80 times.
  Corrected in four places. Also corrected: DirectML does not fail on
  `Einsum`. The benchmark's own error text names
  `/encoder/layers.0/attn/MatMul/MatMulScaleFusion/` -- the fused 5-D MatMul.
  Two different nodes, two unrelated reasons, one wrong sentence repeated
  everywhere.
- **Benchmark figures quoted from memory instead of from the file.** Re-read
  from `benchmark_history.json` (2026-08-25, a real 24.3 s German dictation,
  best of two runs): base 2B **0.098** on WebGPU, NAR **0.434**, Plus
  **4.138**, Parakeet **0.042**. The write-up had 0.100/0.460/4.161/0.043 and
  called NAR's output "word salad" -- an overstatement; the transcript is
  degraded German with words merged and dropped, not unrelated to the audio.
  Plus's 4.138 is a *consequence* of a degenerate loop (it repeated one clause
  to the 1024-token cap), not an independent speed measurement, which is what
  reconciles it with the earlier 0.81 on a clip where it terminated normally.
  The retirement decision does not depend on any of this: both encoders are
  GPU-incapable here at the graph level, both are slower than the base model
  even in their most favourable measurement, and Parakeet beats all of them on
  plain CPU. But "roughly six times faster than Granite 2B" in `AGENTS.md` was
  wrong for the same reason and is now **2.3x** (0.042 against 0.098).
- **Retirement leftovers.** The removal missed: `_run_transformers_import_probe`
  (above), a stale `GRANITE_4_1_MODEL_SIZES` used only by a test, present-tense
  prose naming the deleted `loadGranite41NarRuntime`, a "publish to Hugging
  Face" plan that ended, "every selectable ONNX model uses the pipeline" (two
  of the three local ONNX runtimes do not), and two `LOCAL_MODEL_LABELS`
  entries. The labels were **kept on purpose** so a history row recorded with
  a retired model still reads as a name, and are now marked "(removed)"; a
  test pins that split. Two user-visible gaps also came out of it: a stored
  model that no longer exists fell back to the default with no log line, and
  the Retranscribe dialog silently substituted another model for an entry
  recorded with a retired one. Both now say so.
- **~9 GB of orphaned cache with no way to reclaim it.** The Local tab lists
  only models the app currently offers, so a retired model's snapshot becomes
  invisible rather than deletable. Documented with the exact directories and
  measured sizes in `docs/models.md` rather than building an orphan-scanner
  for a one-off.

## 2026-08-23 (rounds five to eight: what repeated review actually caught)

Eight adversarial rounds ran over the streaming work. Every one found a real
defect in the previous round's fixes. The pattern is worth recording, because
it is not "the reviewer was thorough" but a specific, repeatable way of being
wrong.

- **Fixing a theoretical case and breaking the real one.** Round 7 replaced a
  raw prefix check with a word-based one, to handle a re-cased transcript and
  a partial-word match. Neither can occur in the only code path that calls
  the function. What does occur is a window starting with punctuation, which
  `stream_join_text` welds onto the previous word -- so the floor broke on the
  very call that created it, and the whole dictation was replaced by one
  hallucinated sentence. The check now accepts either comparison.
- **Deriving a number from a measurement the code never performs.** Round 6
  set the post-pause threshold from 300 ms excerpts. Production measures the
  longest run in the whole 8 s window, so every excerpt truncated its run at
  the edge and the statistic was an artifact of the slicing.
- **Measuring the wrong file entirely.** `samples/benchmark_sample.wav` is
  generated by `scripts/generate_sample_audio.py` and contains sine tones. A
  threshold was derived from it and read the generator's own duration
  parameters back as speech statistics; a test was even named
  `test_real_recorded_speech_...`. The repository has no recorded audio.
- **Guards that can never fire.** A generation counter re-checked after a
  join, while the caller bumped the same counter one statement later, so the
  stream abort was skipped every time it was needed. Two `segment_floor`
  guards were added against text that only ever grows, so neither could ever
  be false. All three looked protective and did nothing.
- **Fixtures too weak to reach the branch.** A test asserting that typing is
  rejected used undecayed 5 ms clicks measuring 0.020 s, four times below the
  cut. A duplication test used a `previous` shorter than the floor, so the
  merge resolved on the alignment path and never reached the code under test.
  Both were green and both proved nothing.

**Substantive outcome.** An energy gate cannot separate a keystroke from a
short word: "Bitte." measures 0.085 s and a mechanical key clack 0.080 s.
Four thresholds were set as if it could and three of them deleted real words.
The gate now claims only what it delivers -- it blocks silence -- and the
residual risk is handled by bounding the damage: a measured pause closes off
the text before it, so a bad window costs one segment rather than the whole
dictation. Separating the two classes needs spectral features, i.e. a real
VAD.

**Method note.** Reverting a fix and confirming its test fails caught six
tests of my own that proved nothing. A test written alongside a fix is not
evidence until the fix has been taken away -- and the fixture has to be large
enough to reach the branch, which is a separate check.
## 2026-08-23 (four adversarial rounds on the streaming and download work)

The entry below records the fixes. This one records what reviewing them
found, because three separate rounds each turned up defects in the previous
round's fixes -- twice a fix was worse than the bug it replaced.

- **A fix that deleted text.** The post-pause append was gated on 0.35 s of
  measured speech to stop a keyboard click appending an invented sentence.
  Measured afterwards: the meter buckets at 100 ms, so a 5-50 ms click
  reports 0.10 s and a real 150 ms word reports 0.20 s. 0.35 s therefore
  deleted short answers spoken after a pause -- "Ja.", "Stop." -- silently.
  The cut was set to 0.15 s at the time. It moved three times more afterwards (0.08, 0.18, 0.08) and
  now sits at 0.08 -- see the table in AGENTS.md, and treat `config.py` as
  authoritative. A log entry records what was believed on the day; do not
  read a value out of one of these entries and act on it.
- **A fix that pasted twice.** Rolling a failed live insert back is right
  only while the paste keystroke has not gone out. Two failure paths run
  after it, and the first attempt tagged them one exception class at a time
  -- missing the likeliest one of all, a clipboard verification read failing
  because a clipboard manager holds the clipboard open. Classification is
  now driven by a single `paste_sent` flag.
- **A fix that moved a threshold instead of removing it.** Capturing the
  overlay baseline after a *short* line instead of the real initial detail
  looked correct at 9-16 pt and reproduced the bug above 20 pt, because the
  detail minimum is a fixed 42 px. The baseline is now computed structurally
  after the stylesheet is applied, and the test asserts baseline ==
  structural height at five font sizes -- it catches the original bug and
  the incomplete fix.
- **A fix that could leave no hotkey at all.** `HotkeyManager.register`
  unregisters the current binding before trying the new one and does not
  restore it, so the reclaim timer could destroy a working fallback 30 s
  after startup while the overlay still advertised it.
- **A claim that was simply false.** "Silence tracking survives switching
  the gate off" -- the counter was incremented and zeroed on the same call,
  so the pause handling was dead whenever the gate was off.
- **A release that never happened.** v0.8.0 is tagged and has no GitHub
  release: both workflows ran the suite under `QT_QPA_PLATFORM=offscreen`,
  which the project itself documents as producing false layout failures, and
  that gate runs before the build step. The release gate now runs under
  offscreen deliberately with those assertions skipping themselves, quality
  runs without it on pushes, PRs and now tags, and both configurations were
  verified by running the complete suite twice.

**Method note.** Every fix was checked by reverting it and confirming its
test fails. That caught four tests of my own that proved nothing: the
merged-text assertion (the fake windows were nested, so the raw window
passed too), the finalize-executor test (it exercised the selector, not the
submit site), the new_segment "counterpart" (it asserted the unchanged
default path), and the first baseline test (it compared two overlays that
were both wrong). A test written alongside a fix is not evidence until the
fix has been taken away.
## 2026-08-23 (streaming data loss, the Qt-thread freeze, machine-wide download lock)

Five defects in the streaming path, all of which end in the user losing text,
plus the download lock finally made real.

- **Silence overwrote finished dictation, at both ends of the stream.**
  faster-whisper invents words from silence. In the rolling-window path an
  invented window can never be aligned against the accumulated text, so
  `merge_rolling_window_transcript` fell through to its replace fallback and the
  whole transcript became the hallucination. Both the partial path and the fast
  finalizer now measure the audio they are about to decode
  (`measure_peak_windowed_rms_pcm`, the same meter as the batch silence gate)
  and skip it below the threshold. **The finalizer was the worse half**: a
  dictation that simply ended with a few quiet seconds decoded one last
  hallucinated trailing window and lost everything. Reproduced end to end
  through the real worker: speech, then 12 s of near-silence the fake model
  "transcribes" anyway -> before, `stop_stream()` returned
  `"hallucinated subtitle"`; now it returns the real speech and the silence is
  never decoded at all.
- **Speaking again after a pause replaced everything before it.** A window
  arriving after more than one window's worth of silence shares no audio with
  the accumulated text, so the overlap search cannot find a seam and the same
  replace fallback fired. `_StreamResult.silent_seconds` now counts the skipped
  audio and marks such a window `new_segment=True`, which appends instead.
  The append has to stay driven by *measured* silence -- an unconditional
  append is exactly what produced 896 junk words during two minutes of an open
  microphone in the previous round.
- **Live insertion froze silently.** The transcriber emitted the raw rolling
  window to `on_partial`, but the controller's locked prefix compares against
  what it has already pasted, and a raw window does not contain that text. Once
  the window rolled past the committed prefix, `compute_stream_locked_prefix`
  could never advance again: insertion stopped for the rest of the session while
  the overlay kept reporting progress. The transcriber now emits
  `session.result.merged_text` and owns the merge; the controller no longer
  duplicates it.
- **A failed live paste threw its words away.** `apply_partial_append_only`
  commits text the moment it hands it to the inserter, so a paste failure lost
  it permanently -- the locked prefix would never offer it again. Added
  `StreamingTextState.rollback_commit()`; the controller rolls back and retries,
  and aborts the session after `STREAMING_LIVE_INSERT_RETRY_LIMIT` consecutive
  failures rather than dictating into a window that refuses text.
- **The remote handshake froze the whole UI.** Deepgram's `start_stream` waits
  up to 8 s on `connected.wait(timeout=8.0)` and the AssemblyAI SDK connects
  synchronously; both ran on the Qt thread from `_start_streaming_recording`.
  Pressing the hotkey therefore froze the overlay, tray and settings for the
  entire handshake -- at the exact moment the user wanted to start talking.
  Now the microphone is opened first and the handshake runs on a worker thread;
  audio recorded meanwhile is buffered and flushed in order before the
  completion signal, so nothing is lost (it used to be lost anyway, just with a
  frozen window on top). Measured in a test with a blocked fake handshake:
  `start_recording()` returns in well under 2 s instead of holding the thread.
- **Remote stop waited behind unrelated model work.** The single transcription
  worker exists so two local models never load at once, but a remote finalize
  loads nothing -- it drains a socket. Pressing stop on a Deepgram dictation
  while a local batch job was running left it "Processing" until that job
  finished. Remote finalizes got their own single worker; local streaming still
  uses the shared one because it genuinely re-transcribes audio.
- **The download lock is now machine-wide.** The coordinator only ever
  serialized callers inside one process, which says nothing about the
  out-of-process benchmark worker, `scripts/download_model.py`, or a second copy
  of the app -- all of which can write the same Hugging Face cache. Added
  `file_lock.CrossProcessLock` (`msvcrt.locking` on Windows, `fcntl.flock`
  elsewhere), taken after the in-process slot and outside the condition so
  observers are not frozen while waiting. A real kernel lock rather than a PID
  file on purpose: the OS drops it when the owner dies, so there is no stale
  state, no heartbeat, and no liveness timeout to get wrong. Verified with two
  real OS processes: same cache dir serializes strictly, different cache dirs
  still run in parallel, and `kill -9` on the holder frees it instantly.
- **Method note.** Every fix was checked for vacuity by reverting it and
  confirming its test fails. That caught one test of my own that proved nothing:
  the merged-text assertion passed with the raw window too, because the second
  fake window happened to contain the first. Making the windows genuinely
  overlapping rather than nested fixed it.

## 2026-08-18 (empty Parakeet result looked like a skipped queue item)

- **The queued WAV was transcribed.** `recording_20260818_211317_907096.wav`
  (token 11, 1.8 s, peak 0.1178) was submitted and finished with
  `outcome=success` in 1188 ms. Nothing was inserted and nothing was written
  to history because Parakeet returned `""`. The next clip 28 s later was the
  same sentence spoken longer (`Gib mir hierzu bitte noch eine Auskunft.`) and
  worked. Whisper recovers the short clip; Parakeet does not.
- **"No speech detected" as Done hid the miss.** The silence gate had already
  passed. The empty-result path then showed a brief Done state, saved no
  history, cleared retry audio, and overwrote `_last_transcript`. In a queue
  that looks exactly like "this recording was skipped".
- **Do not pad short Parakeet audio.** 0.5 s lead + 1.0 s tail recovered a
  truncated sentence; 6 s of pad invented words. Treat empty batch text as
  `empty_transcript` / Error + Retry instead. Import/retranscribe of the same
  empty result must return failure, not success plus a fake
  "No speech detected." history save.

## 2026-08-03 (tray flyout solved)

- **Solved by replacing the icon registration, not by anything at menu time.**
  Two standalone experiments settled it: an icon registered by hand
  (Electron-style bare `WS_POPUP` host window, `NOTIFYICON_VERSION_4`, native
  `TrackPopupMenu`) keeps the Windows 11 hidden-icons flyout open, and of two
  such icons differing *only* in the menu, only the native menu keeps it open —
  a Qt `QMenu` closes the flyout even on a correctly registered icon. So both
  halves are required. `win_tray_icon.py` implements it with a
  `QSystemTrayIcon`-compatible surface and a fallback, and the context menu
  stays a `QMenu` that is merely rendered natively, so all menu wiring and its
  tests are untouched.
- **Two bugs the unit tests could not have caught, both found by running the
  real thing:**
  - Registering the window class per instance crashed the process: a window
    class is process-wide and keeps the procedure it was registered with, so
    later windows ran the first instance's trampoline and dangled once it was
    collected. One class, one dispatcher, per-HWND handler lookup.
  - `ctypes` without `argtypes`/`restype` assumes `c_int`: the first large
    `LPARAM` raised "int too long to convert" inside the window procedure, and
    window handles would have been truncated on 64-bit. Every call is declared
    now.
- Things Qt used to do for us that a hand-rolled icon must do itself: re-add
  the icon on `TaskbarCreated` after an Explorer restart, and delete it before
  destroying its window (otherwise a dead icon stays until hovered).
- **Native menu width is `longest label + 70 px`, and the 70 px is not ours.**
  Measured by opening the real menu, reading its window rect and comparing it
  with `GetTextExtentPoint32W` in the system menu font: the chrome is exactly
  70 px for a one-word menu and for the full one alike, so it is Windows'
  padding, not something the app reserves. Two levers exist: `MNS_NOCHECK`
  removes the check-mark column while nothing is checkable (233 -> 205 px wide,
  257 -> 224 px tall — the column drives the row height too), and shorter
  labels move the width 1:1 (dropping the redundant "last" from three entries:
  205 -> 184 px). Anything beyond that needs owner-drawn items, i.e. drawing
  hover, disabled and dark-mode states by hand.
- **Removing the icon must be the first shutdown step.** `aboutToQuit` runs its
  slots in connection order, and the controller's shutdown joins worker threads
  and child processes, so with the tray close registered after it the icon
  lingered for a second or two after the windows were gone.

## 2026-08-03 (silence gate field data)

- **Flipping a default is not enough — old settings files keep the old value.**
  After the gate defaulted to on, a real session still logged
  `silence_gate_enabled=False` because the stored `settings.json` carried the
  previous default. Schema 22 adopts the new default once for files below it;
  an "off" saved at schema >= 22 is a real choice and is kept.
- **The threshold is confirmed by field data, not by synthetic tones.** One
  session produced 26 silent recordings that were transcribed into invented
  subtitle-style text ("Herr Präsident", "Vielen Dank", "... Musik ...") and 7
  real utterances. Measured peak levels: hallucinations 0.0006-0.0034, real
  speech 0.0075-0.0290. The 0.0040 gate separates them cleanly — every
  hallucination blocked, every real utterance kept, 1.9x margin to the quietest
  real recording. The invented phrases correlated with music playing on the
  machine, but the levels do not: those recordings were *quieter* than the
  silent ones without music, so it is decoder behaviour, not audio bleed.

## 2026-08-03 (tray flyout measurement)

- **Measured on the affected machine, with the app's own tray menu vs. an
  Electron app's:** both menus become the foreground window, and only ours
  makes the Windows 11 overflow flyout close — about 1.0-1.3 s later, not
  immediately. Timeline excerpt: our popup takes the foreground at 10.196 s,
  flyout hides at 11.462 s; the Electron menu takes the foreground at 15.206 s
  and the flyout stays visible until the user dismisses it at 17.886 s. This
  **refutes** the foreground-steal explanation (and with it the earlier
  `SetForegroundWindow` hypotheses, in both directions). Remaining candidate
  differences, still unverified: our popup has no owner window while a
  Chromium menu widget is owned, and the two windows' extended styles differ.
  `scripts/diagnose_tray_flyout.py` now logs style/exstyle/owner so one more
  run compares the two windows directly.
- **Not resolved after all — the fix was reverted.** With the activation in
  place the app logged `tray_menu_activation hwnd=6291618 accepted=True
  foreground=6291618`, i.e. Windows granted the foreground to our icon window
  exactly as it does for Electron, and the flyout still closed. A 50 ms gap
  before showing the menu (matching the reference app's timing) changed nothing
  either. Both the manual popup and the activation were removed: they carried a
  real cost (a Qt-drawn menu, and moving the foreground on every tray click)
  for no measured benefit. Only the untestable candidate remains — how Qt
  registers the icon (`NOTIFYICONDATA` version/flags; Qt's host window is a
  `WS_CAPTION` overlapped window, Electron's a bare `WS_POPUP`) — which would
  mean replacing `QSystemTrayIcon` with a hand-rolled `Shell_NotifyIcon`
  implementation. Not worth it for a cosmetic issue with a one-click
  workaround (pin the icon).
- **What the second run did show:** the foreground going
  to `Electron_NotifyIconHostWindow` at 14.109 s and only 38 ms later to their
  menu widget — the app activates the window that owns the notification icon
  *before* showing the menu, exactly the documented Q135788 pattern. Our menu
  jumped straight from the flyout to the popup. Both menu windows are
  otherwise identical (`ex=0x88` vs `ex=0x200088`, i.e. toolwindow + topmost,
  no owner in either case), so this ordering is the whole difference.
  That ordering was implemented and measured — and it did not help (see
  above), so activation order is not the trigger either.
- **Consequence handled either way:** a dictation started from the tray menu
  used to capture our own menu as the insert target, because
  `get_foreground_window` returned the raw foreground. It now remembers the
  last foreign window and skips our own tool windows.

## 2026-08-03 (later)

- **Hallucinated text from silent recordings had no guard at all in practice.**
  The user dictates with Cohere Transcribe, whose Node/ONNX runtime exposes no
  VAD, no no-speech probability and no confidence signal — its request carries
  only `id/command/audioPath/language/maxNewTokens`, so a silent recording is
  decoded into fluent invented text ("Hallo Herr Präsident"). faster-whisper's
  `vad_filter` would help there but is wired to the *auto-stop* checkbox, which
  is off by default, and `no_speech_threshold` & friends are left at library
  defaults. The app-level silence gate was the only engine-independent guard
  and was also off. It now defaults to on. Measured against synthetic levels:
  digital silence, mic self-noise (-66 dBFS) and room tone (-54 dBFS) are
  blocked, a faint whisper (-40 dBFS → 0.0071) passes the 0.0040 gate with
  ~1.8x headroom, a normal whisper with 5x. Gated audio stays recoverable.
- **`peak_windowed_rms_from_wav` reported unreadable audio as 0.0**, which was
  harmless while the gate was opt-in and became a silent data-loss path the
  moment it defaulted to on. Split into `measure_peak_windowed_rms` returning
  `None` for undecodable audio; the gate only acts on a real measurement. An
  existing test had been passing for the wrong reason (it fed `b"RIFF"` as
  "silence") and now uses a real silent WAV.
- **Record button indicator:** "●"/"■" in a caption are baseline-aligned, so
  the dot sat 1.5 px below the button's middle, the square 1 px, and the
  indicator jumped between states. Painting it in a reserved zone (like the
  language button's chevron) fixes all three. Measured, not eyeballed: the
  button's border is 1 px on every side for every button — only its brightness
  differs (luminance 194 vs. 122), which is what reads as "thicker".

## 2026-08-03

- **The overlay stuttered because one event caused two resizes.** Finishing a
  transcription clears the queue row and then publishes the transcript;
  measured with a `resizeEvent` trace, the window went 183 → 137 → 269 px, and
  the frame in between showed the old content at the new size (a screenshot
  from the user showed the queue text cut off). `OverlayUI.batched_update()`
  now collects the geometry work of one event, resizes with painting
  suppressed and repaints once: 183 → 269 in a single step. Note for future
  measurements: instrumenting `resize()` is misleading, because activating a
  layout also resizes the window through its minimum size — only `resizeEvent`
  shows the real changes.
- **A delayed "Idle" could stop a running dictation.** `_on_model_preload_done`
  evaluates "is a session active" when it *arms* `singleShot(1800,
  show_idle_status)`. If the user starts dictating inside that window the timer
  fires anyway and the overlay claims Idle while the microphone is recording —
  and pressing the hotkey again to "start" really stopped the capture.
  `show_idle_status` now re-checks at fire time. The repeating preload-progress
  poll already did this correctly; the one-shot did not.
- **Qt's tray menu does not steal the foreground.** Measured on Windows 11:
  `QMenu.popup()` leaves `GetForegroundWindow()` at `Shell_TrayWnd` (Qt shows
  popups with `SW_SHOWNOACTIVATE`), so the earlier hypothesis that our menu
  closes the hidden-icons flyout is wrong — bypassing Qt's `setContextMenu`
  (and its `SetForegroundWindow` call) did not change the behavior for the
  user. Remaining explanation: Explorer dismisses its own overflow flyout when
  a hidden icon is clicked. Practical workaround: pin the icon to the
  always-visible tray area.
- **`diagnostics_text()` only saw the live log file** and only its last 300
  lines, so a copied diagnostic could start minutes after the interesting
  events. It now reads the rotated backups oldest-first, keeps 3000 lines and
  prefixes the log path. A fixed line budget turned out to be the wrong knob
  (300 cut the session, 3000 made the clipboard unusable): the text now starts
  at the last `app_session_started` marker, so it covers exactly the current
  run, with 800 lines only as a safety net. Transcripts are still never
  logged.
- **Cohere/Granite defaults:** `keep_onnx_model_loaded` defaults to on. It only
  applies when such a model is selected, and the previous default made every
  dictation reload several GB while the other local engines stayed warm.

## 2026-08-02

- **Overlay refused to shrink because `resize()` clamps to a stale minimum.**
  After a long transcript the overlay stayed at its expanded height even when
  the state switched to a short error message. Root cause: `QWidget.resize()`
  clamps the requested size to the widget's *current* minimum size, and that
  minimum is only recomputed when the layout is activated (normally deferred to
  the next event-loop pass). Immediately after shrinking the detail area the
  window still carried the previous state's larger minimum, so the resize was
  silently swallowed — growing always worked, shrinking never did. Fix:
  `_resize_window` activates both layouts before resizing. Activating the
  layout also exposed a second, older inaccuracy: the container's stylesheet
  border adds 1 px contents margin per side, which no size formula counted, so
  every computed target was 2 px below the real layout minimum and
  `OVERLAY_MAX_HEIGHT` was quietly exceeded. `set_state` now applies the state
  stylesheet before measuring and all formulas add `_container_frame_margins()`.
- **A language switch used to unload the model.** `language_mode` was part of
  both the transcriber cache key and the preload key, so choosing another
  language tore the loaded runtime down and reloaded it — even though no local
  runtime depends on the language: faster-whisper passes it per
  `transcribe()` call, Nemotron sets `lang_id` per session, the Cohere/Granite
  Node process takes it as a JSON request field, and the remote providers put
  it into request parameters. Consequences in daily use: a mis-clicked language
  blocked the correction behind a full model load (the overlay's language
  button is disabled while "Processing"), and transcribing one import in
  another language evicted the model the next dictation needed. The language is
  now applied to the live instance through `ITranscriber.set_language_mode`
  when a job acquires the runtime; the cache and preload keys ignore it.
- **Retry was the wrong offer after a failed insertion.** A successful
  transcription clears `_last_failed_wav_bytes`, so the Retry button shown in
  the Error state after a failed paste could only answer "No failed
  transcription to retry". The Error state now shows the transcript itself
  (it was invisible exactly when the user needed to read it) and offers Insert
  instead, wired to the existing re-paste path.
- **Qt closes the Windows 11 hidden-icons flyout when the tray menu opens.**
  Qt's Windows tray backend calls `SetForegroundWindow` on its hidden helper
  window before tracking a menu registered via `setContextMenu`, so Explorer's
  overflow flyout loses the foreground and light-dismisses itself. Popping the
  `QMenu` up ourselves from `activated(Context)` skips that call — Qt still
  emits `Context` when no platform menu is set. Note that Electron's tray code
  calls `SetForegroundWindow` too, so the comparison with ChatGPT/Claude
  desktop does not prove a framework-level difference; this needs a real-world
  check on the target machine.
- **No fallback model exists (wording only).** The startup notice
  "Model 'X' is ready. Next transcription uses it." read as if something else
  had been used before. There is no fallback: preload is strict about the
  selected model and a recording waits for it. The message is now plain
  "Model 'X' is ready."

## 2026-07-21

- **Runtime upgrade check: mostly current; no measurable perf win available.**
  Benchmarked on HomeBase (Ryzen 5 7600X, Arc A750, 199 s German dictation,
  runs=2 + warmup, fixed language): Transformers.js 4.1.0 -> 4.2.0 changed
  Cohere/Granite WebGPU inference by -0.4 %/-4 % (within noise, transcripts
  bit-identical); CTranslate2 4.7.1 -> 4.8.1 looked ~6 % slower on
  large-v3-turbo until an A/B/A counter-run showed the machine itself had
  drifted ~8 % slower over the session — verdict: no measurable difference.
  CTranslate2 4.8.0's advertised int8 speedup (PACKED_GEMM, ~+22 %) applies
  only to Intel-MKL CPUs; AMD runs oneDNN and is unaffected. faster-whisper
  1.2.1 and onnxruntime-genai 0.14.1 are the latest releases.
  **Key structural finding:** Transformers.js hard-pins an exact
  `onnxruntime-node` version (1.24.3 across 4.0/4.1/4.2 and main), so bumping
  the top-level `onnxruntime-node` cannot speed up the Cohere/Granite
  pipeline models — npm then nests a private 1.24.3 for Transformers.js and
  two different native ORT runtimes coexist in one Node process (observed
  "requested API version [27] is not available" warning). Only the raw
  Granite Plus/NAR `InferenceSession` paths would use a newer top-level
  runtime. DirectML for GenAI remains blocked upstream
  (`onnxruntime-genai-directml` 0.14.1 requires `onnxruntime-directml>=1.26`;
  PyPI still tops out at 1.24.4). Worthwhile low-risk maintenance for a
  future release: ctranslate2 4.8.1 (model-load heap-overflow security fix)
  and Transformers.js 4.2.0 (verified compatible); neither is urgent.
- **Explicitly selected microphones failed with PortAudio -9997.** Work-machine
  diagnostics showed every warm and cold `sd.InputStream` open failing with
  "Invalid sample rate [PaErrorCode -9997]" as soon as a specific microphone
  was selected, while "System default" kept working. Root cause: explicit
  selections resolve to WASAPI device indices (untruncated names, one entry
  per endpoint), and PortAudio's WASAPI backend opens shared-mode streams
  only at the endpoint's shared mix format (typically 48 kHz) — the app
  captures at 16 kHz. The default path goes through the MME sound mapper,
  which resamples transparently. Fix: `input_stream_extra_settings` returns
  `WasapiSettings(auto_convert=True)` for WASAPI devices and both stream-open
  sites pass it, enabling PortAudio's own sample-rate conversion.
- **Release v0.7.0 never published: npm audit gate.** The tag build failed in
  "Run release quality gates" because a fresh advisory (GHSA-xcpc-8h2w-3j85,
  adm-zip < 0.6.0, high) reaches the production tree via onnxruntime-node ->
  @huggingface/transformers; the Quality workflow's Linux audit went red for
  the same reason. onnxruntime-node uses adm-zip only in its install script
  to unzip vendor archives, and adm-zip 0.6.0 is the API-compatible fix
  release, so a package.json `overrides` entry pins adm-zip to ^0.6.0
  (lockfile-only change). The v0.7.0 tag exists without a GitHub release;
  v0.7.1 ships the fixed tree.

## 2026-07-20

- **Optional show-overlay hotkey.** New `show_overlay_hotkey` setting
  (schema 20, empty default = disabled; e.g. Ctrl+Alt+F11) registers a third
  global hotkey whose only action is `bring_overlay_to_front` — the same
  reveal as the tray "Show overlay" — so a floating overlay can be brought up
  to check the last transcript without the mouse. Empty stays empty (no
  default combo is ever substituted, nothing is registered by default), the
  Save flow validates the combo and rejects conflicts with the recording and
  cancel hotkeys, and registration mirrors the cancel-hotkey model including
  the resume-path refresh and disabled-state unregistration.
- **Inline field buttons rendered taller than their fields or clipped.** The
  reported symptom was the microphone Refresh button "slightly cut off at the
  bottom" and field-adjacent buttons visibly taller than their inputs. Root
  cause: the dialog-level `BUTTON_FEEDBACK_STYLESHEET` gives every QPushButton
  a QSS box of min-height 24 px + 4 px vertical padding + 1 px borders
  (~34 px), while `_match_field_button_height` fixes heights to the native
  input hint (~24 px) *before* the widgets are reparented into the styled
  dialog; after reparenting, the QSS minimum beats the fixed height (button
  taller than its combo) or the style draws past the allocated rect (clipped
  bottom), depending on layout context. Fix: matched buttons are tagged with
  an `inlineFieldButton` stylesheet property whose rule shrinks the QSS box
  (min-height 0, 1 px vertical padding) so the field's native height wins.
  Verified with an offscreen windows11-style rendering; a regression test
  asserts equal actual heights and that the QSS minimum fits the matched
  height for all matched rows.
- **Run Benchmark window opens larger.** 820x720 -> 860x880, bounded to the
  available screen at build time, so expanding "Show Run Options" no longer
  squeezes the installed-models list until the window is resized manually.
- **General tab split: new Audio & Recording tab.** The General tab had grown
  to six group boxes (~25 rows). The set-and-forget capture setup ("Audio &&
  Voice Detection" and "Recordings") moved to a dedicated tab directly after
  General (`settings_dialog_audio.py` mixin); General keeps Hotkeys, Display,
  Engine && Mode, and Text Insertion. Widget attribute names are unchanged so
  persistence, controller wiring, and the test seams kept working; the shared
  form label column now spans both tabs and is applied by `_build_audio_tab`.
- **Overlay hotkey now ships preset (schema 21).** `show_overlay_hotkey`
  defaults to Ctrl+Alt+F11 for an out-of-the-box experience but stays
  clearable: the new `_normalize_optional_hotkey` keeps a stored "" as a
  deliberate disable (only invalid non-empty values fall back to the
  default), and a schema<21 empty value migrates to the default once because
  schema 20 briefly used "" for "never configured".
- **Re-paste last transcript.** `controller.repaste_last_transcript` inserts
  the last transcript into the currently focused window via the normal
  insertion path; reachable from the tray ("Insert last transcript again")
  and an optional `repaste_hotkey` (default empty — a global paste combo is
  riskier than an overlay reveal). Blocked while a recording/stream is
  active; no new history entry.
- **Completion tone.** `completion_beep_enabled`/`completion_beep_tone`
  (default off/chime, shares the start-tone table) plays after successful
  foreground-batch, queued-background, and re-paste inserts on a worker
  thread; streaming appends and history-only delivery stay silent. The
  recording-start beep remains synchronous on purpose (keeps the tone out of
  the microphone).
- **Tray middle-click toggles dictation.** `tray_middle_click_toggle`
  (default on, Display group) makes a middle-click on the tray icon act like
  the recording hotkey; the guard reads live controller settings so the
  checkbox applies without restart.

## 2026-07-18

- **The warm microphone stream now follows device changes.** Root cause of
  "I switched the Windows input device but the new microphone never became
  active": the warm stream binds the default endpoint once at open and was
  only ever reopened on settings toggle, system resume, or app restart — a
  device switch kept recording from the old endpoint (or from a dead stream
  that `is_running` still reported as healthy). New `audio_device_listener.py`
  registers an MMDevice `IMMNotificationClient` via comtypes (event-driven, no
  polling); default-capture switches and hot-plug events funnel into a
  coalesced controller reaction that closes the idle warm stream,
  re-initializes PortAudio (its device list is frozen at init), and reopens
  the warm stream on the fresh list. A first-callback watchdog timeout on a
  warm capture triggers the same refresh as a self-heal.
- **Warm-stream lifecycle races closed.** Disabling `keep_microphone_warm`
  during a recording used to hard-close the stream under the attached capture
  (silent audio loss, since the watchdog had long passed); the resume restart
  checked `_audio_capture` on the Qt thread but closed later on a worker,
  racing a just-starting recording. `WarmMicrophoneStream.request_close` /
  `request_restart` now defer under the stream's own lock while a consumer is
  attached and execute on detach, which removes both races at the source.
- **Microphone picker with strict resolution.** New `input_device_name`
  setting (General tab; default "System default" follows Windows via the
  PortAudio/MME sound mapper). Names are listed WASAPI-first (untruncated, one
  entry per endpoint) and resolved to a PortAudio index only at stream open;
  re-enumeration is guarded by a shared open-lock plus live-stream registry so
  `Pa_Terminate` can never invalidate an open stream. A stored-but-missing
  device stays visible as "(not connected)", and recording with it selected
  fails with an actionable error instead of silently using another device.
  The warm attach path is device-keyed so a stale warm stream on the wrong
  device is bypassed with a cold open on the right one.

## 2026-07-14

- **Persistent history views refresh on activation, not only on navigation.** A
  settings/history dialog can remain open while transcripts arrive elsewhere,
  so switching to its tab was insufficient. Both history surfaces now force a
  reconciliation when the window becomes active; the existing refresh path
  retains the selected entry and scroll position whenever that entry remains.
- **Audio-import choices form an independent job snapshot.** Import now owns a
  model-aware batch-language selector and passes its value through the GUI-thread
  settings snapshot. It never implicitly uses or mutates the General-tab
  language, and constrained models only offer their supported import languages.
- **Capture readiness and the first-callback watchdog are race-safe.** The
  overlay previously said "Speak now" before a slow microphone or streaming
  session had started, which could lose every word spoken during device open.
  It now shows an explicit wait message and publishes the ready-to-speak detail
  only after capture succeeds. Streaming session references are installed
  before `capture.start()` so an immediate callback is forwarded. A callback
  timeout aborts instead of entering the normal transcription path; bytes that
  arrive at the timeout boundary stay available for Retry without producing a
  simultaneous transcript and Error. Stop diagnostics snapshot the warm-stream
  state before capture teardown resets it.
- **Overlay start and reveal preserve visibility without hiding readiness.**
  The explicit wait and ready-to-speak messages share the same state color, so
  changing between them no longer reapplies the full stylesheet. Compact size
  is reasserted after the bounded Qt event drain, because deferred layout work
  could otherwise leave the previous expanded result geometry visible.
  Floating overlays first use a typed native
  `SetWindowPos(HWND_TOPMOST)` call; when Windows rejects that call, a temporary
  `WindowStaysOnTopHint` fallback keeps the overlay visible instead of hidden.
- **The overlay Language control owns its centered chevron.** The native
  `QPushButton.setMenu()` indicator remained visibly misaligned in the target
  Windows overlay. The button now opens its menu explicitly and paints an
  antialiased chevron in a dedicated right-hand zone; Qt applies normal device
  scaling to those logical painter coordinates. Its regression renders the
  button, verifies the arrow pixels stay in that zone and centered, and checks
  the explicit popup. Settings comboboxes retain their native appearance.
- **The Local Models inventory consumes available vertical space.** Changing
  its group to a preferred fixed height left most of a resized Settings window
  blank while the useful model list stayed short. The expanding policy and
  stretch were restored so resizing exposes more inventory rows.

- **Granite Speech 4.1 NAR now prefers its verified CPU path.** The normal
  `auto` policy previously retried WebGPU and DirectML even though the NAR
  encoder is known to fail on both providers, then discarded the CPU fallback
  so the same attempts could recur on the next dictation. NAR now resolves
  `auto` directly to CPU. Explicit WebGPU/DirectML benchmark targets still
  bypass the preference so future runtime or graph improvements remain testable.
  The General-tab note and runtime diagnostics explain this model-specific
  behavior instead of claiming that a GPU fallback failed. Explicit CPU policy
  selections are likewise reported as intentional, not as unavailable GPUs.

## 2026-07-10

- **Benchmark layout inverted after user feedback (design lesson).** The
  slim-launcher tab shipped earlier today had the usage backwards: viewing
  results/history is the frequent action, running a benchmark is rare. The tab
  now hosts history + results directly (with a live status label next to a
  "Run Benchmark..." button), and the pop-out window contains only the run
  side; the model-list actions were compacted into one row of small buttons.
  Lesson: derive UI structure from action frequency, not from "which parts are
  heavy".
- **Immediate insert folded into the "While transcribing" combo and the
  mid-recording rule loosened.** The separate checkbox plus "Queue &" wording
  confused more than it explained — the queue always exists; the options only
  differ in what happens to the older transcription and when results insert.
  The combo now offers finish-insert-when-idle / finish-insert-immediately /
  finish-history-only / cancel (UI value `insert_immediate` maps back to the
  unchanged settings keys). Immediate delivery also pastes during an active
  batch recording again, restoring focus to the job's target — the original
  queue behavior. The user correctly pushed back on the foreground-window
  restriction added a day earlier: the historical "insert near a hotkey press
  fails" bug was the held-modifier Ctrl+V corruption (now fixed at the root),
  not the mid-recording insert itself. Streaming captures still block.
- **Streaming abort no longer loses the partial transcript.** A focus-change
  or cancel abort dropped everything already transcribed from UI and history
  (only the text pasted so far survived in the target window). The abort now
  saves the live transcript to history, keeps it for the overlay Copy action,
  and shows it in the abort message.
- **Custom vocabulary biasing added across providers.**
  `custom_vocabulary` (General tab) is parsed once
  (`config.parse_custom_vocabulary`) and wired per provider: faster-whisper
  `initial_prompt` (batch + rolling-window streaming), OpenAI/Groq `prompt`,
  AssemblyAI batch `word_boost` (the installed streaming v3 SDK exposes no
  biasing parameter), Deepgram repeated `keyterm` (nova-3) / `keywords`
  (nova-2) query params (batch + streaming, `doseq=True`). ElevenLabs, Azure,
  Fun-ASR, Nemotron, and Cohere/Granite ONNX expose no biasing input.
- **Multi-select lists switched to ExtendedSelection** (Shift ranges, Ctrl
  toggles) for Local and Benchmark model lists, matching the History lists
  and the file explorer.
- **Stacked Model row spacing fixed.** The shorter stack page absorbed the
  extra height into its word-wrapped note label, which centers text
  vertically — producing equal empty bands above and below the note. Notes
  are now top-aligned with a trailing stretch and a two-line reserve.

- **Mid-recording insert + insert-target setting.** With
  `immediate_background_insert`, a finished queued result now pastes during an
  active *batch* recording when its captured target is already the foreground
  window — the paste lands where the user is dictating anyway and needs no
  focus steal. A streaming recording never allows it (live inserts + focus
  abort), and a result targeting another window stays deferred (never steal
  focus mid-recording); deferral is decided per job in the flush. The new
  `insert_target` setting chooses between the recording-start window snapshot
  (default) and the window focused when the transcript is ready; the caret
  position inside the target is always the position at insert time because
  Windows cannot paste at a remembered caret offset.
- **Cut-off first words on locked-down machines = slow microphone open.** On a
  GPO/EDR-heavy work PC, `sd.InputStream(...).start()` can take seconds and
  everything spoken before the stream runs is silently lost; the overlay only
  shows "Speak now" after the open finishes, so the app was honest but slow.
  Fix: opt-in `keep_microphone_warm` keeps one shared PortAudio stream open
  (`WarmMicrophoneStream`) and a recording merely attaches as consumer —
  effectively instant start. Detach must compare bound methods with `==`
  (each `self._on_audio` access creates a new object; an `is` check silently
  failed to detach — caught by a test). `recording_start_timing` logs beep +
  capture-start durations and warns above 500 ms.
- **Silence gate against hallucinated words.** Whisper-family models
  hallucinate text from pure silence. Opt-in gate: if the loudest 100 ms
  window of a batch recording stays below a tunable RMS threshold
  (default 0.004, deliberately below whisper level), transcription is skipped
  and the overlay reports the measured level. Windowed peak measurement keeps
  short whispers detectable that full-recording averaging would dilute;
  `recording_peak_level` is logged on every batch stop for tuning.
- **Two real overlay layout-shift bugs fixed.** (1) The transcript label's
  wrap width came from the live scroll viewport, which changes after the
  deferred queue resize and with scrollbar visibility — the same text
  re-wrapped a moment after "Done" and visibly jumped. It now wraps at a
  width derived from the target window width and pre-measures whether the
  scrollbar will appear. (2) `_apply_window_flags` called `setWindowFlags`
  unconditionally; that recreates the native window and blinked the overlay
  on every hotkey reveal. It now only rebuilds when the flags actually
  change. Also, the Local-tab model runtime note keeps a reserved three-line
  area (neutral gray note for faster-whisper models) instead of toggling
  visibility, so model switches no longer shift the widgets below.

- **Unified model selection on the General tab ("General = choose, Local/Remote
  = manage").** The Local tab's "Model Size" row (`model_combo` plus the
  reserved-height `local_model_runtime_warning_label`) moved into the General
  tab's "Engine && Mode" group box, physically joining the existing remote
  model widget under one "Model" form row. Both pages live in a
  `model_selector_stack` `QStackedWidget` (page 0 = local, page 1 = remote);
  `_update_remote_model_selector` now also calls `_update_model_selector_page`
  to flip the page whenever the engine changes. `QStackedWidget.sizeHint()`
  already returns the max size across all of its pages regardless of the
  current index, so the row never resizes on an engine switch without any
  extra padding tricks — the remote note label's minimum height was simply
  raised to match the local page's three-line reserved height. Widget
  attribute names (`model_combo`, `local_model_runtime_warning_label`,
  `remote_model_combo`, etc.) were kept unchanged; only their parent/placement
  moved. The Local tab is now local-model management only (Model Dir,
  inventory, download queue, delete) with a short gray note pointing users to
  the General tab for the active model.

- **Redesigned the Benchmark tab into a slim launcher + pop-out window.** The
  tab was overloaded (model selection, run options, run controls, status,
  results tables, and history all stacked in one scrolling tab), leaving each
  pane tiny. The tab is now a short, non-scrolling page: an explanation label,
  a most-recent-run summary line ("Last run: ... - N models" or "No benchmarks
  yet"), and an "Open Benchmark Window" button. The full benchmark UI (the
  existing History/Results/Run-controls vertical splitter, unchanged) moved
  into a resizable, non-modal `benchmark_window` (~980x720, owned by the
  settings dialog) built by `_build_benchmark_window`; `_open_benchmark_window`
  raises/activates the existing window instead of creating a second one and
  refreshes the history list on open. The window hides together with the
  settings dialog via a new `closeEvent` override. All `_BenchmarkMixin`
  widget attribute names, the `_facade()` patch seam, and the splitter/list
  `AdjustToContents`/per-pixel-scroll conventions were kept unchanged — only
  the container moved from the tab to the window.

## 2026-07-09

- **Root-caused the long-standing intermittent paste failures (wrong clipboard
  content pasted; queued transcripts landing "only in history").** Two distinct
  races, both in the clipboard paste path, explained every reported symptom:
  1. *Held hotkey modifiers corrupt the injected Ctrl+V.* The recording hotkey
     is `Ctrl+Alt+Space` and cancel is `Ctrl+Alt+F12`; every insert triggered
     synchronously from the WM_HOTKEY press (stop, cancel, deferred-queue
     flush) ran while the user still physically held Ctrl+Alt. SendInput adds
     its own Ctrl+V *on top of* the real keyboard state, so the target app
     received Ctrl+Alt+V — AltGr+V on a German layout — which is not a paste
     in most apps. Nothing was inserted, no error was raised anywhere (the
     injection itself succeeds), and the transcript existed only in history.
     With a multi-item queue flush (~230 ms per item) the first ~2-3 items were
     corrupted until the keys were released, matching "only 3 of 6 inserted".
     Fix: `Win32ClipboardBackend.wait_for_modifier_release` polls
     GetAsyncKeyState for Ctrl/Alt/Shift/Win before the clipboard is touched
     (bounded by `PASTE_MODIFIER_RELEASE_TIMEOUT_S`); WM_PASTE mode skips it.
     This was also why "pressing the hotkey while an insert ran" used to break
     insertion — the historical reason immediate queue delivery was removed.
  2. *Late clipboard read loses against the fixed 160 ms restore.* The injected
     Ctrl+V is processed asynchronously by the target's message loop; under
     transcription CPU load (local Whisper pegging all cores — i.e. exactly
     when a queue exists) the target can read the clipboard after
     `SENDINPUT_RESTORE_DELAY_S`, receiving the already-restored *previous*
     clipboard content instead of the transcript. Fix: before starting the
     restore delay, `wait_for_paste_target_ready` waits until the target
     thread answers WM_NULL again (SendMessageTimeout); if it stays
     unresponsive past `PASTE_TARGET_RESPONSIVE_TIMEOUT_S`, the restore is
     skipped so the eventual late paste still reads the transcript. With
     `keep_transcript_in_clipboard` enabled the restore is skipped entirely,
     eliminating this race for that configuration.
  Windows offers no "clipboard was read" signal (delayed rendering exists but
  clipboard history/managers request the data immediately, defeating it), so
  a heuristic delay remains after the responsiveness gate — accepted as
  practically irrelevant after the gates.
- **Deferred queue-insert flush is now coalesced per target window.** Six
  queued results used to flush as six separate set/paste/restore cycles, each
  its own race window (and ~230 ms of Qt-thread blocking each). Same-target
  results are now joined (space-separated, unless a boundary already has
  whitespace) and pasted in one cycle; different targets stay separate pastes.
- **Continuous queue delivery is back as an opt-in setting**
  (`immediate_background_insert`, General tab, default off): a finished queued
  transcription inserts as soon as it completes even while another
  transcription runs. It had been removed because inserts coinciding with a
  hotkey press failed mysteriously — that was race 1 above, now fixed at the
  root. An active recording still always blocks insertion, and the serial
  worker keeps insert order equal to recording order.

## 2026-07-06

- **The overlay now has a model-aware language quick selector.** It uses
  `config.language_modes_for_selection()` like the General settings tab, saves
  changes immediately for the next recording, and safely resets or defers the
  cached transcriber so the new language takes effect. Language changes are
  blocked while listening/processing. Engines or modes with only automatic
  detection show a disabled `Lang: Auto` button instead of a meaningless
  menu. Cohere exposes its 14 explicit languages and no Auto option, matching
  its official model card: the model does not perform automatic language
  detection and performs best with one pre-specified language.

## 2026-07-05

- **Cancel (Ctrl+Alt+F12) left completed pending inserts stuck behind an
  unrelated transcription.** Scenario: msg1 finished and is deferred as
  "Insert Pending", msg2 is still transcribing (`_active_request_token` set),
  and the user cancels the active recording with the cancel hotkey. The cancel
  paths already flushed deferred inserts, but the flush guard
  (`_should_defer_background_insertion`) treated *any* in-flight transcription
  as a blocker, so msg1 was not delivered until msg2 finished — up to a minute
  later, which reads as "deleted, only in history" (the transcript is appended
  to history the moment it is deferred, so it shows in history but is not yet
  pasted). Fix: the guard and `_flush_deferred_background_results` gained an
  `ignore_active_transcription` flag. An active recording/capture (or
  in-progress start/stop) stays a hard blocker — never insert mid-recording —
  but explicit user cancels (`cancel_current_action` incl. its "nothing to
  cancel" fall-through, `cancel_queued_transcription`, `_abort_streaming_session`)
  now flush with `ignore_active_transcription=True`, delivering every completed
  deferred insert immediately into its own captured window. Deferred tokens are
  always older than the active one, so order stays intact and the running
  transcription still delivers itself later with no duplicate. Normal
  (non-cancel) flow is unchanged. This is distinct from the queue-row cancel fix
  below (which only closed the flush gap for `cancel_queued_transcription`);
  here the completed result was being *delayed*, not dropped. Regression test:
  `test_cancel_recording_delivers_deferred_insert_despite_active_transcription`.
- **Canceling the newest queued job dropped earlier finished transcripts.**
  With several recordings pending and insert mode, a transcript that finished
  while a newer recording was still live is deferred behind the blocking
  session (`_deferred_background_results`). Canceling the newest/foreground job
  from the overlay queue row (or Clear queue) went through
  `cancel_queued_transcription` → `_request_job_stop`, which clears
  `_active_request_token` (a blocking condition) but — unlike
  `cancel_current_action` — never flushed the deferred inserts. Result: nothing
  was inserted at all, not even the earlier recordings that had completed and
  should have been pasted. `cancel_queued_transcription` now flushes deferred
  background inserts after the stop; the flush no-ops while anything is still
  blocking, so Clear queue still drops each deferred job to history via its own
  per-row cancel (order-independent because `_jobs` is insertion-ordered and
  every deferred job is canceled in the loop). Regression test:
  `test_cancel_newest_queued_flushes_earlier_deferred_insert`.
- **Overlay now surfaces on the hotkey stop, not only after the transcript.**
  A floating overlay could sit behind other windows, so pressing the hotkey to
  stop gave no visible feedback until the transcript finished — masking the case
  where the stop was fumbled and the recording actually kept running.
  `stop_recording` now reveals the overlay the moment the stop is processed
  (and a hotkey press during a pending streaming finalize reveals the
  "still finalizing" state too), mirroring the existing reveal on
  `start_recording`. The reveal is non-activating (`reveal_temporarily`:
  `WS_EX_NOACTIVATE` / `SWP_NOACTIVATE` / `MA_NOACTIVATE` /
  `WindowDoesNotAcceptFocus`) and the insertion path restores focus to the
  captured target window, so it never steals focus from the app receiving the
  paste. Regression test: `test_stop_recording_reveals_overlay_on_hotkey_press`.

## 2026-07-04

- **Benchmark no longer freezes the app (process isolation).** Running a
  benchmark loads faster-whisper/ONNX models back-to-back; the benchmark already
  ran in a background `threading.Thread`, yet the whole Qt UI still froze (no tab
  switching, no actions) because model loading does not release the Python GIL
  reliably. The benchmark now runs in a dedicated child process:
  `benchmark_worker.py` runs the pure `local_benchmark.run_benchmark_cases` and
  streams `progress`/`case`/`done` events as `@@STTBENCH@@`-prefixed JSON lines
  on stdout; `benchmark_process.py` launches it (source and frozen), translates
  the events back into the same `progress_callback`/`case_callback`, and returns
  the same `list[BenchmarkCase]`. The settings-dialog facade re-exports this
  under the name `run_benchmark_cases`, so the Qt code and the test seam are
  unchanged; the pure in-process function stays for the CLI and the worker.
  Cancel terminates the child process tree (`taskkill /T` on Windows) and raises
  `BenchmarkCancelled`, keeping already-streamed partial cases. A dedicated
  stderr pump avoids a full-pipe deadlock. Normal transcription was checked and
  intentionally left threaded (not isolated): models are preloaded and
  CTranslate2/ONNX release the GIL during inference, and the Cohere/Granite Node
  path is already its own subprocess, so dictation does not freeze the UI.
- **Overlay comes to the front after a result.** A floating (non-pinned) overlay
  is a tool window (not in Alt+Tab) and could hide behind other windows, so a
  finished transcript — or, worse, an insertion failure — could stay invisible
  with no easy way to see/copy it. The controller now reveals the overlay after
  a result: briefly on success (`OVERLAY_RESULT_REVEAL_MS`) and longer on
  errors/insertion failures (`OVERLAY_ERROR_REVEAL_MS`). A tray "Show overlay"
  action (`controller.bring_overlay_to_front`) is the manual escape hatch.
- **Settings dialog shows the app icon on the Windows taskbar.** Without an
  explicit AppUserModelID, Windows groups our windows under python.exe and shows
  its generic icon on the taskbar (most visibly for the Settings dialog).
  `main._set_windows_app_user_model_id` now sets a stable `APP_USER_MODEL_ID`
  before the first window is created.
- **Transcription queue scrolls and resets its size.** With the queue visible the
  overlay grew toward full screen height to render all rows, and after the queue
  emptied it could stay large when the final result was short (a regression of an
  old pre-queue bug). The queue rows now live in a scroll area, so the overlay
  grows only up to `OVERLAY_QUEUE_MAX_HEIGHT` (bounded by the screen) and scrolls
  beyond that, like long transcript text. Two subtleties: the rows are measured
  via the *layout* sizeHint (the widget sizeHint is inflated by the minimum
  height we set to keep the rows from being compressed by `widgetResizable`,
  which would be self-reinforcing), and `set_transcription_queue` re-asserts the
  size after the event loop drains (deferred `_refresh_size_after_queue_change`)
  because switching between very different queue sizes otherwise leaves a stale
  pending resize from the previous state.

## 2026-07-01

- **`settings_dialog.py` split from ~6.4k lines into a mixin facade.** The
  monolithic `SettingsDialog` god-class is now composed from per-tab mixins
  (`settings_dialog_general/local/benchmark/remote/history/import/persistence.py`)
  plus `settings_dialog_helpers.py` for shared widgets/constants/pure helpers.
  `settings_dialog.py` keeps the dialog lifecycle, shared-UI helpers, the Qt
  `Signal`s, and re-exports the module's public API. Method bodies moved
  verbatim (same `self`), so behavior is unchanged — the full suite passes with
  only the one pre-existing offscreen width test failing. Two constraints drove
  the shape: Qt signals must stay on the `QObject`-derived class (mixins are
  plain classes and only touch `self.<signal>`), and the test suite monkeypatches
  ~40 names on `stt_app.settings_dialog`, so those names must remain resolvable
  there. Global patches (`threading.Thread`, `time.monotonic`,
  `TranscriptEditDialog.get_text`) survive the split because they mutate shared
  module/class objects; the six patched *function* bindings are reached through
  a lazy `_facade()` accessor in the local/benchmark mixins so the facade stays
  the resolution point without a module-scope import cycle (a mixin can be
  imported directly; `test_settings_dialog_modules.py` guards this). The split
  was done with an AST tool that
  asserts every one of the 203 methods lands in exactly one module, then `ruff`
  pruned the import supersets.
- **Canceling an active recording now flushes deferred background inserts.**
  A queued insert-mode transcript that finished while a newer recording was
  active is held in `_deferred_background_results` until the blocking session
  ends. `start_recording`/`stop_recording` already flushed on completion, but
  `cancel_current_action` did not: canceling the blocking recording (or the
  active transcription) left the completed transcript pending in the queue
  overlay until some later, unrelated recording. Both cancel branches now call
  `_flush_deferred_background_results()` so the transcript is delivered as soon
  as nothing is blocking it. The transcript was always safe in history; this
  only fixes the delayed paste.
- **Settings reloads defer closing an in-use transcriber runtime.** A non-modal
  settings Save runs `reload_settings` on the Qt thread even while a batch
  worker or a live stream still holds the cached transcriber. Unconditionally
  closing it there could break that in-flight run — a keep-loaded ONNX
  subprocess shares one stdin with the worker (its `close()` does not take the
  batch lock), and a live Nemotron stream would be torn down mid-utterance.
  faster-whisper (the default) has no `close()`, so it was only a reference
  drop, but the advanced local engines were exposed. `reload_settings` now sets
  `_pending_transcriber_cache_reset` when `_transcription_runtime_active()`
  instead of closing immediately; `_get_or_create_transcriber` applies the
  deferred reset before building the next transcriber, once the serial worker
  has finished, so changed settings and API keys still take effect on the next
  run. Mirrors the existing resume-path guard and shares its condition via the
  new `_transcription_runtime_active()` helper.

## 2026-06-24

- **Queued background inserts stay visible until paste delivery completes.**
  A background transcription result that must wait for the active recording to
  stop now remains registered in `_jobs` with a "Pending insert" queue label.
  The row is removed only after the deferred paste flushes, so the overlay no
  longer hides a transcript that still has delivery work pending.
- **Deferred inserts now wait for the current transcription to finish.**
  Pending background inserts are no longer flushed immediately when the next
  recording stops while that recording's transcription is still running. The
  queue remains visible through Processing, then completed transcripts are
  delivered in token order once the current transcription resolves. Foreground
  failure/cancel paths also flush older pending inserts so they cannot hang.
- **Rapid hotkey toggles during recording startup are serialized.** If the
  recording hotkey arrives while `start_recording()` is still initializing the
  microphone, the controller queues the toggle and applies it after startup
  completes instead of re-entering `start_recording()`. This prevents nested
  captures and closes the gap where a WAV could be saved without a matching
  transcription worker submission.
- **Import Audio file picking no longer uses a blocking native dialog.** The
  Import Audio tab opens a non-modal Qt file dialog so global recording hotkeys
  can still be processed while the picker is open.
- **History timestamps are display-configurable.** History entries continue to
  be stored in UTC, but Settings now has a General > Display time selector that
  defaults to local time and can be switched to UTC for diagnostics.
- **Benchmark layout gives Run Benchmark room to breathe.** The Benchmark tab
  keeps a taller history list and reserves substantially more height for the
  Run Benchmark panel, especially when Run Options is expanded, instead of
  squeezing those controls under an oversized Results area.
- **Clipboard restore race hardened again after rare stale paste reports.**
  The previous 160 ms SendInput restore window remains unchanged; the stronger
  fix is to defer queued/background result insertion until the active recording
  has stopped when an old transcription result arrives during the next
  recording. The history entry is still saved immediately, but the paste is
  played back later in token order. This avoids pasting in fragile focus and
  clipboard handoff windows while rapid short recordings are being started and
  stopped.
- **ONNX/WebGPU GPU fallback is no longer sticky after sleep/resume.** Windows
  resume now closes cached Cohere/Granite ONNX/WebGPU runtimes so the next
  transcription recreates the graphics backend. If an `auto`/`gpu` ONNX runtime
  falls back to CPU during a request, the result is still returned, then the
  Node runtime is closed so the following request retries WebGPU/DirectML
  instead of staying on CPU until the app restarts. Transcription timing logs now
  include `runtime_device`, `gpu_available`, and fallback details for future
  diagnostics.
- **Clipboard contention now checks text after sequence-only changes.** Windows
  clipboard sequence bumps with the expected transcript still present no longer
  abort insertion as a false user-copy race.
- **Background queue insert failures no longer silently copy transcripts.** If a
  queued/background insertion fails while another recording is active, the
  transcript stays in history and the user's clipboard is left alone.
- **Queue rows now include rank and time.** In-flight rows show oldest/newest
  markers and a submission timestamp so multiple queued recordings are easier
  to distinguish before canceling one.

## 2026-06-22

- **Clipboard paste delivery is guarded against user-copy races.**
  `TextInserter` now serializes app-initiated paste operations and verifies the
  Win32 clipboard sequence/content after setting the transcript, before sending
  paste, and before restoring the previous clipboard. If the user changes the
  clipboard during that narrow SendInput window, the app leaves the user's new
  clipboard untouched and reports a contention error instead of fallback-copying
  the transcript over it.
- **Recording start snapshots the target before draining pending events.** A
  queued transcription result can arrive while `start_recording()` is painting
  the "Starting recording" state. The controller now captures the new target
  window/signature before that `processEvents()` window and restores it if an
  old background delivery briefly moves focus back to its own target.

## 2026-06-21

- **History refreshes now avoid full Qt rebuilds when possible:**
  - Transcript history views use the history file mtime/size as a cheap reload
    signature and return immediately when Refresh sees no storage change.
  - When new transcript entries were only appended, the newest-first History
    dialog and Settings History tab prepend just the new visible rows/items and
    keep existing Qt items, selection, and scroll state instead of clearing and
    rebuilding the whole view.
  - Follow-up: refreshes now reconcile inserts, deletes, limit trims/expansions,
    row replacements, and in-place text edits through one shared diff plan.
    Selection/current-row restore is mapped through that diff instead of relying
    on non-unique timestamps, so same-second entries remain distinct.
- **History multi-select copy now pastes oldest selected transcript first:**
  - Both the overlay History dialog and the Settings History tab still display
    recent entries newest-first, but `Copy selected` reverses the selected
    recent entries before joining them so pasted text is chronological.
  - Batch transcription queue delivery remains serialized through the single
    controller transcription executor; local and remote jobs are not currently
    uploaded or transcribed in parallel.

## 2026-06-19

- **Release and dialog polish after 0.4.1.** The Windows release workflow now
  writes release notes with a literal PowerShell here-string so Markdown
  backticks around asset names survive GitHub Actions. The published History
  dialog default size was increased and the native maximize button restored.
  The Remote settings provider grid now keeps provider labels, key fields,
  Azure Endpoint, Clear buttons, and status badges on shared columns with
  fixed status-badge widths; "Last test" rows reserve the same bottom padding
  before and after a connection test. General-tab form labels now share a
  measured minimum width, and Settings tab selection no longer changes text
  weight, preventing one-pixel tab jitter while preserving a visible selected
  state.
- **Settings follow-up polish after the first post-release pass.** The Benchmark
  Results box now uses a vertical splitter between the table and summary and
  gets more vertical stretch inside the tab. Settings Save now detects true
  no-op saves and avoids emitting `settings_changed`, preventing unnecessary
  controller reloads/model preloads. Remote provider connection test results are
  persisted in a separate diagnostic JSON store and restored when Settings is
  reopened. Saving a replacement key or deleting a provider key now invalidates
  that provider's saved connection-test result so the Remote tab cannot show a
  stale "OK" for a missing or changed credential.
- **GitHub Releases update checks were added without an updater framework.** The
  app now has a Settings and tray "Check for updates" action backed by
  `update_checker.py`, and startup schedules one delayed background check that
  only notifies through the tray when a newer release exists. This deliberately
  stops at discovery/opening the release page; automatic installer download and
  execution remains out of scope until it is reviewed separately.
- **Benchmark tab layout now prioritizes reading results.** The Benchmark tab
  order is History, Results, then Run Benchmark. Results and the run controls are
  separated by a vertical splitter, Run Options start collapsed, and the Results
  table scrolls per pixel horizontally and vertically instead of jumping by
  table item.
- **Settings and overlay UI polish before 0.4.1.** The Settings dialog now opens
  larger by default, keeps one stable size while switching tabs, and ignores
  scroll-area size-hint changes that previously caused small resize jitter. The
  Remote API key rows use a compact grid with calculated status-badge widths,
  and inline field buttons share the corresponding input height. Local ONNX model
  labels now show consistent precision tags (`Q4`, `INT8`, `INT4`), while the
  red Local runtime note is shorter and sits directly under the model selector.
  The overlay queue's per-item cancel action now uses a visible `Cancel` label
  instead of a symbol that could render ambiguously.
- **Fixed two queue/history UI regressions before cutting another release.**
  The standalone History dialog and Settings History size spin boxes now disable
  keyboard tracking, so typing an increased limit (for example `224` → `300`)
  does not apply the temporary `3` and show a trim-confirmation dialog. The
  overlay transcription queue now renders every in-flight row, recomputes its
  layout before measuring height, can temporarily grow beyond the normal
  transcript-text height cap when the queue needs room, and returns to the normal
  non-queue size as soon as the queue is empty.
- **Review hardening for queued transcription progress.** Progress events now
  use the same foreground-job check as ready/failed results, so a background or
  aborting transcription cannot switch the overlay back to Processing while a
  newer recording owns the live UI or after the user canceled the job.
- **Standalone History now matches Settings History.** The overlay History
  dialog now supports multi-select copy/delete with single-entry-only editing.
  Its first load can be deferred until after the window is shown, and repeated
  History clicks now present the existing window instead of stacking reloads.
- **Settings import and history refresh polish.** The Import Audio tab now has a
  copy button for transcription results and uses a vertical splitter so long
  transcripts can take more space without hiding provider controls. Dialog copy
  buttons reserve enough width for both normal and "Copied" states, and shared
  button feedback styling gives hover/pressed/copy states clearer visual
  feedback. Refreshes for Settings History, local model lists, benchmark model
  lists, and the standalone History dialog now preserve selection, current item,
  and scroll position when the same entry still exists.
- **Transcription queue branch was never merged into main.** Ported the queue
  implementation from `claude/transcription-queue-history`: Settings now expose
  `concurrent_transcription_mode` (`insert` default, `history`, `cancel`), the
  overlay renders in-flight transcription jobs with per-item cancel and Clear
  queue, and the controller tracks each recording as a `_TranscriptionJob` with
  captured target window/signature. A finished transcription is never discarded:
  background results are inserted into their captured target or saved to history
  depending on mode. Cancel requests cooperative stop where supported; local
  faster-whisper polls `set_cancel_check` between segments and raises
  `TranscriptionCanceled`, while engines without a cancel hook may still finish
  and are then kept in history.
- **Settings History multi-select was also still only on the queue branch.**
  Ported the desired History-tab multi-select behavior: multiple selected
  transcripts can be copied as blank-line-separated text, deleted together after
  one confirmation, and editing remains limited to a single selected entry.
- **Granite Speech 4.1 NAR was completely broken in the app — root-caused and
  fixed.** NAR emitted token-garbage at **every** precision, including the shipped
  INT8. The bug was host-side in `webgpu_asr_runner.mjs` (`ctcDraftTokenIds`): the
  encoder's BPE/CTC head emits **100353** classes (vocab 100352 **+1**) with the
  **blank prepended at index 0**, and non-blank class `c` maps to LLM token `c−1`.
  The app stripped the wrong blank (`100257`, the LLM eos), skipped the `−1`
  offset, and did a non-reference decode→re-encode round-trip that corrupted the
  editor's `[blank, t0, blank, t1, …]` slots. Fix: argmax→collapse→drop blank
  `0`→subtract `1`→feed ids directly. Verified: English verbatim-correct, German
  good (CPU). Lesson: gate the baseline through the real pipeline before trusting
  it — INT8 was "shipped" but never end-to-end verified. Note
  `config.blank_token_id=100257` is the *editor/slot* blank, NOT the *CTC* blank
  (`0`) in smcleod's ONNX export.
- **Self-converted a q4 (INT4) NAR build; not worth shipping on current hardware.**
  New `scripts/convert_granite_nar_q4.py` re-quantises smcleod's FP32 editor to
  4-bit `MatMulNBits` (HQQ default, RTN fallback), keeping encoder INT8 (a q4
  encoder is *larger*: Convs stay FP32) and embed_tokens fp16w. Vs INT8 on a
  7600X: q4 is **slower on CPU** (RTF 0.62–0.70 vs 0.53), only **~9–16 % smaller**
  (not half), quality comparable. q4 is a GPU/bandwidth optimisation; on a VNNI
  CPU, native INT8 GEMM beats q4's dequant overhead. **INT8 stays the NAR default.**
- **NAR has no working GPU path here (separate from q4).** DirectML fails at the
  conformer encoder's first attention (5-D batched MatMul unsupported by the DML
  EP) — identically for INT8 and q4. WebGPU has the Einsum bug. AR models run on
  GPU via the Transformers.js WebGPU pipeline, not this raw `onnxruntime-node`
  conformer path — so it's the encoder ops, not autoregression.
- **GPU benchmarked (Arc A750):** the q4 editor runs on DirectML (~2–3× faster
  than INT8-CPU *in isolation* at N≥256), but the conformer encoder is ~90 % of the
  runtime and is CPU-locked, so GPU gives **no end-to-end win** (slightly slower);
  q4-HQQ is broken on DirectML (use RTN). Making NAR GPU-fast needs an encoder
  re-export — separate R&D, not part of the q4 publication pass. A 2026-06-24
  graph check found 32 high-rank attention `MatMul` nodes plus 16 `Einsum` nodes,
  so this is a repeated conformer-layer export problem, not a one-node patch.
  Full write-up + HF-card source: `docs/granite-speech-4.1-nar-q4.md`. Plan:
  publish the RTN q4 artifact to HF (`qwertz92`) with a prominent
  INT8-preferred warning; keep HQQ local/documented because DirectML breaks it.
- **SSL CA bundle validation should reject existing-but-invalid files.** The SSL
  env sync helper previously treated any existing file as a usable CA bundle.
  Test placeholders such as `cert` could leak through `REQUESTS_CA_BUNDLE`, then
  provider tests failed while creating `ssl.SSLContext` before mocked network
  calls. Centralized validation now loads the bundle with `ssl.create_default_context`;
  nonexistent or unparsable bundles are ignored/removed, and tests use real PEMs
  when they expect a valid bundle.

## 2026-06-18

- **Standalone History dialog matched Settings History resizing.** The overlay
  History button's dialog now uses a vertical splitter between the transcript
  table and selected text detail, just like the Settings History tab. The import
  file picker starts in the active transcript-history store directory instead of
  an empty/default folder. Limit changes now update the count label with the
  configured limit, avoid rebuilding the table when the visible row count would
  not change, and keep full transcript text out of table cells by rendering only
  a preview there; the detail pane remains the full text source.
- **Tightened the 0.4 release path and final docs drift.** Clarified that the
  current q4 `~2 GB` explanation applies to 1B/2B-class speech models, not every
  possible quantized model size. Fixed stale Granite 4.1 wording in
  `scripts/download_model.py`, the Settings streaming tooltip, and `models.md`
  so DirectML fallback is described consistently with `webgpu_asr_runner.mjs`.
  GitHub release notes now explain the installer vs portable ZIP and warn that
  GitHub's automatic source archives are developer snapshots, not app builds.
  `scripts/create_release.py` now proposes the already-bumped current project
  version when it is newer than the latest release tag and can tag that state
  without creating a dummy release-metadata commit.

## 2026-06-17

- **Documentation refresh across the docs set.** Reframed the model docs so the
  GPU/ONNX models (Cohere, Granite, Nemotron) read as first-class, recommended
  options instead of Whisper-centric afterthoughts: README and `models.md` lead
  with them, cite the Open ASR Leaderboard (Granite 4.1 2B is #1) and the Arc
  A750 benchmark RTF numbers, and explain real-time factor. Removed leftover
  "experimental" wording for the shipped local models (kept only for streaming
  and the AGENTS policy note), described what the WebGPU `Einsum` shader bug is,
  and brought the Cohere / Granite / local-candidates evaluation docs to the
  current state. Standard: describe what each model is now, consistently, without
  status labels that other models don't get.
- **Added Alibaba Fun-ASR as a remote batch provider (`funasr`).** Decided to
  implement the hosted path after all: the app is general-purpose, and Fun-ASR
  adds SOTA accuracy for Chinese (incl. dialects) and East/SE-Asian languages
  the other engines don't cover as well. Key facts: Fun-ASR's hosted preview
  tops the Artificial Analysis leaderboard (~1.7% WER), but it supports **31
  languages and NOT German** (so `FUNASR_LANGUAGE_MODES` excludes `de`). The
  batch "recording file recognition" API requires a public OSS URL (rejects
  local files/base64), so the provider drives the **realtime WebSocket API in a
  batch fashion** (`funasr_provider.py`): `run-task` → stream PCM → `finish-task`
  → collect `result-generated` sentences → `task-finished`. Key-only (Singapore
  `wss://dashscope-intl.aliyuncs.com`), batch mode only. Local weights NOT
  implemented (7.7B too big; 0.8B nano has no ONNX export + different runtime +
  no German). Tests mock the WebSocket (`tests/test_funasr_provider.py`). Updated
  `docs/funasr-and-fleurs-evaluation.md` from "deferred" to "implemented".
- **FLEURS is a benchmark, not a model.** Clarified that it cannot be
  implemented as a transcription engine; "leads on FLEURS" is a property of a
  model measured against the FLEURS test set. See
  `docs/funasr-and-fleurs-evaluation.md`.
- **Added Azure LLM Speech (MAI-Transcribe) as a remote batch provider.**
  Research finding first: the Azure "LLM Speech" / "Speech 05 2026" model is a
  **remote, cloud-only** service (Microsoft Foundry), not a local/ONNX model.
  Enhanced mode is backed by the Microsoft AI (MAI) team's `mai-transcribe-1.5`
  / `mai-transcribe-1` models. Microsoft does **not** publish the parameter
  count. Pricing is ~$0.36/hour pay-as-you-go with a Free (F0) tier of 5 audio
  hours/month (hard cap). Quality: 2.4% WER on Artificial Analysis (#3 there)
  and best-in-class FLEURS multilingual; it is *not* the current #1 on the
  Hugging Face Open ASR Leaderboard (that is led by open models). The model is
  in public preview (no SLA). Because it is cloud-only, the "run via ONNX
  runtime" option does not apply.
  - Implemented `transcriber/azure_provider.py` as a batch-only REST provider on
    the `:transcribe` fast-transcription endpoint with `enhancedMode` enabled,
    mirroring the ElevenLabs/Deepgram pattern (urllib + shared `_http_utils`
    multipart helper). It posts `audio` + a `definition` JSON and reads
    `combinedPhrases[].text`.
  - Unlike every other provider, Azure needs **two** inputs: the resource key
    (stored in the secret store under `azure`) *and* a per-resource endpoint.
    Added a dedicated, non-secret `azure_endpoint` setting plus a text field in
    the Settings "Remote Provider API Keys" box. `normalize_azure_endpoint`
    accepts a full URL, bare host, or resource name.
  - Connection test posts a tiny in-memory silent WAV to validate
    endpoint + key + region support without needing a list endpoint.
  - Wiring: `config.py` (engine, models, API version, 42/24-language maps,
    `nb` locale override for app code `no`), `settings_store.py`
    (`has_azure_key`, `azure_speech_model`, `azure_endpoint`; schema 16 -> 17),
    `factory.py`, `controller.py` (model-name display + transcriber cache key),
    and `settings_dialog.py` (engine/import combos, model selector, language
    hints, connection target, key states, settings build). Tests in
    `tests/test_azure_provider.py`; updated `tests/test_factory.py` and
    `tests/test_settings_dialog_connection.py` which had encoded "azure not
    implemented". Costs/quality captured in `docs/provider-costs.md`.
  - Validation: `QT_QPA_PLATFORM=offscreen uv run --extra dev pytest -q` (all
    green) and `uv run --extra dev ruff check` (clean).
- **Granite Speech 4.1 2B moved to the q4 WebGPU pipeline path.** A faithful q4
  Transformers.js package now exists at
  `onnx-community/granite-speech-4.1-2b-ONNX` (created 2026-05-13), in the exact
  Granite 4.0 layout (`audio_encoder`/`embed_tokens`/`decoder_model_merged` q4).
  This supersedes the 2026-06-16 note below that "none exists yet": that check ran
  in a sandbox without Hugging Face access and used web search only. The base 2B
  config is dimension-for-dimension identical to Granite 4.0, so it loads through
  the same `GraniteSpeechForConditionalGeneration` pipeline.
  - Verified on the Windows / Intel Arc A750 dev machine: loads on **WebGPU**
    with no `Einsum` shader crash, transcribes German, English, and French
    correctly, ~0.13–0.19 real-time factor — materially faster than the raw CPU
    path. German was spot-checked with a Windows SAPI (Hedda) TTS clip.
  - Code: `config.py` points `granite-speech-4.1-2b` at the onnx-community repo,
    precision `q4`, label `ONNX/WebGPU q4`, size ~1.84 GB; `local_webgpu_asr.py`
    adds `_GRANITE_4_1_AR_Q4_LAYOUT` (reuses the 4.0 q4 required-file set);
    `webgpu_asr_runner.mjs` adds a `GRANITE_PIPELINE_MODELS` set so 2B routes
    through the same branch as Granite 4.0. Tests updated in
    `tests/test_local_webgpu_asr.py`.
- **Plus and NAR deliberately NOT moved to the pipeline path.** Investigated and
  documented in the new `docs/granite-speech-4.1-onnx-variants.md`. Summary:
  Plus is `granite_speech_plus` (distinct projector that consumes intermediate
  encoder hidden states, plus speaker/timestamp features); the only public q4
  build (valoomba) is a base-architecture mis-export and produces broken English
  (`<unk>` spam / empty), Transformers.js has no `granite_speech_plus` class, and
  optimum has no `granite_speech`/`granite_speech_plus` ONNX export config. NAR is
  `granite_speech_nar` (non-autoregressive; no JS class, no q4). Both stay on the
  raw INT8 `onnxruntime-node` path. The doc records exactly what would have to
  change to enable them and the scope of a custom conversion.
- **Added `docs/local-onnx-q4-conversion.md`** — a neutral, user-friendly
  explainer of ONNX export + q4 quantization (what q4 is, q4 vs int4, why
  downloads are ~2 GB, why the conversion is deterministic so re-converting adds
  no value), with a glossary. `models.md` and `local-onnx-runtime.md` updated for
  the 2B q4/WebGPU status.

## 2026-06-16

- Re-checked HuggingFace for a Transformers.js-packaged Granite Speech 4.1
  export (q4/ONNX-web layout like `onnx-community/granite-4.0-1b-ONNX-web`).
  None exists yet: only raw multi-graph INT8 community exports (`smcleod/*`)
  and an `onnx-internal-testing/tiny-random-GraniteSpeechForConditionalGeneration`
  CI fixture. `GraniteSpeechForConditionalGeneration` is supported by
  Transformers.js (the app already uses it for Granite 4.0), so a proper q4
  ONNX-web export of 4.1 should load through the same pipeline path and is the
  cleaner GPU route than the hand-written raw-graph runtime. Producing it needs
  an Optimum/Transformers.js ONNX export + quantization run on a machine that
  can load the 2B model; it cannot be done in this repo's sandbox (HF is not in
  the network allowlist, no GPU).
- Reconciled the docs with the lifted DirectML block: `models.md` and
  `local-onnx-runtime.md` now state honestly that Granite 4.1 GPU is
  unverified and often still runs on CPU (WebGPU `Einsum` shader bug, DirectML
  operator gaps), rather than implying GPU acceleration works.

## 2026-06-15

- Bumped to 0.4.0 (minor): the work since 0.3.1 includes new features (opt-in
  streaming finalize, app icon, larger settings dialog, DirectML GPU path for
  Granite 4.1) beyond pure bugfixes, so a minor bump fits the project's 0.x
  scheme. The 0.3.2 metadata commit was superseded; tag v0.4.0 from a normal
  clone (this environment cannot push tags).
- Granite 4.1 raw ONNX graphs can now use the GPU: `onnxruntime-node` ships the
  DirectML execution provider on Windows, so `ortExecutionProviders` returns
  `dml` instead of throwing, and auto/gpu mode tries WebGPU -> DirectML -> CPU.
  This only affects the raw-graph Granite 4.1 path, not the Cohere/Granite 4.0
  Transformers.js pipeline. Needs verification on real Windows GPU hardware.
- No public q4/int4 ONNX export for Granite Speech 4.1 was found (HF is not in
  this environment's network allowlist, so the check used web search only;
  community ONNX repos still ship INT8 as the smallest tier). Granite 4.0 has
  q4; Granite 4.1 stays INT8 until a verified q4/int4 export appears.
- Removed "experimental" framing from the local ONNX models (Cohere/Granite)
  in UI labels and user-facing model docs; they are supported daily-use models.
  Streaming mode keeps its experimental label.

## 2026-06-11

- Released v0.3.2 with the streaming provider fixes. Note: the remote
  execution environment used for the work could push branches but not tags,
  so the `v0.3.2` tag itself must be created and pushed from a normal clone.
- Stopping a local faster-whisper streaming session no longer re-transcribes
  the whole recording by default. The full final pass is now the opt-in
  `streaming_full_final_transcript` setting; the fast path merges a trailing
  window transcription into the provider-tracked live transcript by word
  overlap.
- Saving settings moved a manually dragged overlay back to the configured
  corner because the save handler always called `move_to_corner`. The new
  `OverlayUI.apply_corner_setting` repositions only when the corner setting
  actually changed.
- The app got a custom microphone icon generated by a committed QPainter
  script (`scripts/generate_app_icon.py`); it replaces the Qt standard tray
  icon and is wired into the wheel, PyInstaller EXE/bundle, and installer.
- The initial settings dialog size grew from 680x720 to 680x860; it is still
  bounded to the available screen geometry.

## 2026-06-10

- Deepgram streaming with the default auto language never connected: the
  live WebSocket API rejects `detect_language` (HTTP 400 during the
  handshake), unlike the pre-recorded API. Streaming auto now sends
  `language=multi`, which nova-2 and nova-3 support for live multilingual
  code-switching; batch keeps `detect_language=true`.
- Deepgram streaming previously called `ws.send` directly from the PortAudio
  callback thread. Blocking socket writes there can stall real-time capture,
  so chunks are now queued and sent by a dedicated sender thread that drains
  before Finalize on stop and reports send failures via the error callback.
- AssemblyAI retired the legacy v2 realtime API (`RealtimeTranscriber`);
  sessions fail with a model-deprecated error. Streaming now uses the
  Universal-Streaming v3 `StreamingClient` with the
  `universal-streaming-multilingual` model, language detection, and formatted
  turns. Transcript text is keyed by `turn_order` because the formatted
  end-of-turn transcript arrives as a second event for the same turn. SDK
  `disconnect` joins are bounded by a helper thread because they can hang on
  dead connections.
- Local-tab settings tests that select models after `qWait(250)` were flaky
  under full-suite load because the verified inventory scan had not flagged
  items as cached yet; they now poll for the expected models and cached
  state with a bounded helper.

## 2026-06-09

- Download transfer rates now use a short rolling cache-growth window instead
  of one poll interval, so bursty Hugging Face writes no longer make the UI
  flash immediately between a real rate and `0.0`.
- Settings and startup model downloads use a cancellable worker process that
  works in source and packaged runs. Canceling clears queued downloads and
  removes unusable `*.incomplete` files while preserving completed files for a
  later retry. The command-line downloader applies the same cleanup on
  `Ctrl+C`.
- The non-`uv` Windows requirements are checked against `pyproject.toml` and
  now include the Nemotron `onnxruntime-genai` runtime.
- Background model scan/download workers no longer emit Qt signals after a
  Settings dialog has already been deleted.
- The Windows release workflow uses Node.js 24-compatible major versions of
  checkout, setup-python, setup-uv, and upload-artifact after GitHub announced
  that hosted runners will force Node.js 24 for actions on 2026-06-16.
  setup-uv v8.1.0 is pinned to its published commit because its moving `v8`
  major tag is not currently resolvable by GitHub Actions.
- Local benchmark routing now uses `LOCAL_MODEL_RUNTIME` instead of treating
  every non-WebGPU model as faster-whisper. This prevents a newly added local
  runtime from reaching `WhisperModel` and failing with an invalid model-size
  error. A running app must still be restarted after its source files change.
- ONNX benchmark cases now retain concise provider fallback reasons in
  summaries, history, CLI output, and exports. CPU results therefore explain
  which WebGPU or DirectML attempt failed.
- A real Intel Arc A750 benchmark showed that Granite Speech 4.1 INT8 can load
  on WebGPU but fails on its first inference because ONNX Runtime Web cannot
  create the `Einsum` shader pipeline. Granite 4.0 q4 remains functional on
  WebGPU because it uses a different graph/runtime path. Granite 4.1 `auto`
  correctly falls back to CPU because DirectML is not exposed for its raw
  `onnxruntime-node` graph sessions.
- Nemotron benchmark routing was verified on current `main`: the repository
  sample ran on CPU at 0.224 RTF. DirectML fallback reported that the installed
  ORT GenAI package was not built with DML support.
- Benchmark system details now include app/source revision, GPU driver, Python
  ONNX Runtime variants, ORT GenAI provider capability, Transformers.js,
  Tokenizers.js, ONNX Runtime Node/Web, and detected CUDA driver/toolkit
  versions.

## 2026-06-08

- Overlay visibility and compact sizing were hardened. `Clear` restores the
  cached startup size again after the button event completes, every recording
  start re-presents the overlay regardless of pinned/floating mode, and Windows
  resume events reassert native z-order, visibility, screen bounds, and global
  hotkey registrations.
- Opening the recordings folder now schedules a global hotkey refresh. Explorer
  still becomes the foreground target, so recording works but text cannot be
  meaningfully inserted into the Explorer folder view.
- The embedded Settings History tab now uses a vertical splitter between the
  transcript list and selected transcript text while preserving the previous
  2:1 initial layout.
- General-tab language choices are rebuilt from centralized model-aware
  metadata. Whisper families expose the full Whisper language set; OpenAI,
  AssemblyAI, Deepgram, Cohere, and Granite use their documented subsets; Auto
  remains the default where the runtime supports it. ElevenLabs converts the
  app's canonical language codes to its documented Scribe codes.
- Groq now reuses its cached SDK/HTTP client instead of creating one for every
  transcription. Transcription workers log `transcription_timing` phase data so
  first-request delays can be separated into app initialization versus the
  provider/network request.
- A Granite Speech 4.1 2B Q4_K GGUF is now public, but it targets a separate
  CrispASR/GGUF runtime. The current Granite 4.1 ONNX repositories still expose
  INT8 as their smallest compatible graph tier, so the app remains on INT8.
- NVIDIA Nemotron 3.5 ASR Streaming 0.6B is selectable through its official
  multilingual INT4 ONNX Runtime GenAI export. Unlike faster-whisper rolling
  windows, it keeps cache-aware FastConformer/RNNT state and emits incremental
  tokens for each fixed 560 ms chunk.
- The Nemotron language list uses Microsoft's official prompt-ID mapping and
  exposes only transcription-ready and broad-coverage languages.
  Adaptation-ready languages remain hidden because the model card requires
  fine-tuning.
- The app ships the installable CPU ORT GenAI package and attempts DirectML
  before CPU. Microsoft's current DirectML GenAI package cannot yet be locked
  because its required `onnxruntime-directml>=1.26.0` wheel is unpublished.
- A real Ryzen 5 7600X run loaded Nemotron in 0.81 seconds and transcribed the
  repository benchmark sample at 0.229 RTF in automatic-language CPU mode.
- Local-model downloads started from Settings now use a serial, deduplicated
  queue. The model list remains selectable during an active download so more
  models can be queued, while cache refresh, deletion, and model-directory
  changes stay disabled until the queue finishes.
- Settings model downloads now show active/queued states plus an approximate
  progress bar and transfer rate in MB/s and Mbit/s. The shared progress helper
  also keeps startup preload reporting consistent; values are estimated from
  cache growth and `MODEL_ESTIMATED_SIZE_MB`.

## 2026-05-31

- Granite Speech 4.1 ONNX exports are selectable local models. The public 4.1
  exports currently provide INT8/fp16w/fp32 raw ONNX graph bundles rather than
  q4/int4 Transformers.js packages, so the app uses the INT8 tier by default
  and labels it separately from q4 Cohere/Granite 4.0.
- `local_webgpu_asr.py` now keeps layout-aware download and required-file
  metadata for selectable Cohere q4, Granite 4.0 q4, Granite 4.1 AR INT8, and
  Granite 4.1 NAR INT8. The Node helper has separate raw-ONNX runtime paths for
  4.1 AR and NAR because their graph contracts are different. Granite 4.0
  remains selectable as the smaller q4 Granite option.

## 2026-05-06

- Benchmark runs are now persisted separately from transcript history. The
  Settings Benchmark tab can load previous runs, export current or selected
  runs as CSV/XLSX, cancel a benchmark between measurable steps, and update the
  result table incrementally after each completed case.
- Benchmark summaries now include the benchmark context, including audio file,
  selected models, device targets, compute type, run count, beam size, language,
  VAD, warmup, thread count, model directory, and run status. This makes
  historical results comparable without relying on memory of the UI settings.
- Benchmark summaries and exports also include best-effort system context:
  OS, CPU, logical cores, memory, GPU names on Windows, Python, Node.js, and
  local runtime/framework versions. The same metadata is persisted in benchmark
  history so old results remain self-contained.
- Transcript history entries can be edited in both the standalone History dialog
  and the Settings History tab. Edits preserve the original metadata and update
  the persisted history record in place.
- Remote API keys have their own `Save API Keys` action so key updates can be
  stored without applying all settings or emitting the full settings refresh
  signal. Key badges now distinguish secure keyring storage from insecure
  fallback storage with non-red warning colors.
- Controller tests previously fell back to the real `%APPDATA%\stt_app`
  transcript history when no explicit test history store was passed. That could
  pollute a developer's real History tab with fixture texts and provider/model
  combinations such as Deepgram `nova-2`. The test suite now isolates `APPDATA`
  per test by default so production history is never touched by tests.
- The overlay now exposes transcript editing through an `Edit` button. It opens
  the shared transcript edit dialog, updates the last saved history entry, and
  refreshes the overlay text without making the no-activate overlay itself a
  text editor.
- Overlay buttons were rebalanced after adding transcript editing: stable
  status/navigation buttons stay in the header, while Retry/Cancel/Edit/Reset
  live in the action row so the overlay width does not expand just because Edit
  exists.
- Benchmark exports now use one flat result schema across CSV, XLSX, and
  Markdown. Keeping the same columns in every format avoids drift between
  spreadsheet and text exports and keeps per-run details visible everywhere.
- The transcript edit dialog keeps the validation label hidden until it is
  needed. This removes the empty vertical gap between the editor and action
  buttons while still showing the error inline when the user tries to save an
  empty transcript.

## 2026-05-03

- Release metadata was advanced to `0.2.1` before tagging so Python package
  metadata, the app `__version__`, and the installer fallback version match the
  GitHub release tag.
- Streaming text reconciliation moved from the controller into
  `streaming_text.py`. The controller now keeps only the Qt/audio/focus/insertion
  orchestration while the locked-prefix, live-tail, and finalization behavior is
  covered by pure unit tests.
- Release version handling now has an explicit helper script for bumping and
  verifying metadata. Tag-triggered release builds also compare against existing
  numeric release tags so older accidental releases fail before artifacts are
  published.
- `scripts/create_release.py` is the standard guarded release entry point. It
  runs only from clean, up-to-date `main`, prompts for the next release version,
  requires explicit confirmation, then bumps metadata, runs checks, commits,
  pushes, tags, and pushes the release tag.
- Settings presentation no longer applies an extra active-window state after
  showing the dialog. The Local and Benchmark tabs also render from the
  last-known local model inventory first, then automatically verify disk state
  after the tab has had a chance to paint. App startup also refreshes the
  persistent inventory in the background. Source-tree and packaged runs perform
  that scan in a subprocess so Python filesystem work cannot stall the Qt UI
  thread. Settings dialog lifecycle, tab paint, inventory render, and inventory
  scan timings are logged as `settings_timing` diagnostics. Local/Benchmark
  list widgets keep `AdjustToContents`; use timing diagnostics before changing
  that policy again. The tray schedules a hidden settings-dialog preparation
  after startup so first visible open and first Local tab paint avoid lazy Qt
  layout work. A hidden prepared dialog reloads settings from disk before it is
  shown.

## 2026-05-02

- Streaming availability now uses a shared `config.supports_streaming()` helper
  instead of duplicating partial checks in the settings UI and controller.
  This fixes a case where selecting a batch-only local ONNX/WebGPU model could
  incorrectly disable streaming for remote providers that do support it.
- The controller now rejects invalid local ONNX/WebGPU streaming settings before
  creating a transcriber, so corrupt or stale settings fail with a clear
  batch-mode-only message.
- Streaming finalization now snapshots the stream settings before submitting
  the background stop worker. Queued final results keep the model/engine that
  actually produced the transcript even if active stream state is cleared before
  the Qt result signal is handled.
- Quick-start and streaming docs were aligned with the current UI: Import Audio
  no longer has a confirmation prompt, and ONNX/WebGPU local models are
  documented as batch-only.
- Release builds now fail fast when a `v*` tag does not match the version in
  `pyproject.toml`, and tests keep `stt_app.__version__` aligned with that
  project metadata.

## 2026-04-29

- Local/Benchmark tab model inventory refresh is now deferred briefly after tab
  selection. This lets the tab paint immediately and then starts the background
  availability scan, while any cached model inventory stays visible.
- The Local tab "Download Selected" action now disables itself when every
  selected model is already downloaded. Mixed selections still allow downloading
  the missing models, and downloaded selections can still be deleted.
- Transcript history retention was raised from 20 to 500 entries by default.
  Existing settings files that still carry the old 20-entry default are migrated
  upward so normal daily dictation does not silently prune most entries.
- Successful transcriptions are now appended to history before text insertion.
  If focus or paste insertion fails, the transcript remains available in history
  and the last recording is finalized instead of being left in a transcribing
  state.
- History model names are covered by a snapshot regression test so entries keep
  the model that actually produced the transcript, even if current settings
  change before the result is handled.
- Windows release docs now distinguish the local portable-bundle build script
  from the installer build script. The GitHub Action runs both scripts and then
  uploads the ZIP, installer, and expanded bundle as one workflow artifact.

## 2026-04-28

- Settings density was tightened again after the tab layout grew too loose:
  history, local-model, benchmark-model, benchmark-result, and standalone
  history rows now use explicit compact row heights instead of relying on
  platform style defaults.
- The embedded Settings -> History transcript box now expands with the dialog
  instead of keeping a small fixed-feeling scroll area and leaving blank space
  below it.
- Settings dialog first-show sizing is computed before the window is shown.
  This avoids the visible show-resize-present sequence that looked like the
  dialog briefly disappeared on first open from the tray.
- Combo popup animation effects are disabled for the settings dialog to reduce
  flicker when opening dropdowns on Windows.
- Local ONNX/WebGPU transcription now reports the actual resolved runtime
  device through progress messages. Normal dictation shows it in the overlay;
  Import Audio shows it in the import progress label.
- "Use last recording" now considers the configured archived recordings folder
  when recording archival is enabled, while still preferring a recoverable
  managed last recording so retry/recovery state is not lost.

## 2026-04-21

- Benchmark audio selection now starts in the effective recordings directory,
  matching the folder used for archived normal recordings.
- Opening Settings from the tray now presents the dialog immediately after
  creation. On Windows, a newly shown tray-launched window can otherwise stay
  behind other windows until the next activation path raises it.
- AssemblyAI pre-recorded import now uses the current `speech_models` request
  parameter. The old `speech_model` parameter caused API failures for legacy
  "best"/"nano" selections after AssemblyAI deprecated that field.
- The Import Audio tab now starts transcription immediately without a
  confirmation prompt, shows remote-provider progress, and puts failures in
  the selectable result text area so errors can be copied.
- Windows reports AltGr as Ctrl+Alt. The hotkey manager now ignores Ctrl+Alt
  hotkey messages while right Alt is down so AltGr combinations do not start
  dictation accidentally.

## 2026-04-18

- **Local ASR candidates were re-evaluated against the app's Windows/Intel GPU
  goals:**
  - Added `docs/local-asr-model-candidates-2026.md` as the canonical evaluation
    for Cohere Transcribe, NVIDIA Parakeet, IBM Granite Speech, and adjacent
    2026 ASR candidates.
  - Updated the older Cohere and Parakeet notes to point at the canonical
    evaluation instead of duplicating model/runtime analysis.
  - Key conclusion: keep `faster-whisper`/CTranslate2 as the production local
    engine for now. Cohere and Granite are worth an isolated ONNX/WebGPU
    benchmark on the user's Intel GPU, but they are not drop-in CTranslate2
    models.
  - Official Parakeet through NeMo remains out of scope because its strongest
    path is NVIDIA-centered and does not solve the Intel GPU requirement.
- **Experimental Cohere/Granite local ASR was integrated behind the local model
  selector:**
  - Added `cohere-transcribe-03-2026` and `granite-4.0-1b-speech` to the local
    model catalog with a separate q4 ONNX/WebGPU runtime.
  - Added a persistent Transformers.js helper process for batch transcription,
    automatic GPU selection, and CPU fallback warnings.
  - Kept these models batch-only and disabled Auto language mode because the
    app currently sends explicit German/English language hints to this runtime.
  - Left NVIDIA Parakeet unimplemented because the practical local path remains
    NeMo/PyTorch and would add a heavier, NVIDIA-oriented runtime.
- **Local model UX now distinguishes runtime classes:**
  - The Settings dialog labels Cohere/Granite as ONNX/WebGPU models, disables
    streaming for them, and shows a red CPU fallback warning under the
    model selector.
  - Local model scanning and downloads now include both CTranslate2 and q4
    ONNX/WebGPU snapshots while keeping manual import CTranslate2-only.
  - ONNX/WebGPU downloads use a symlink-free local folder layout so Windows
    systems without Developer Mode/admin symlink privileges do not fail with
    `WinError 1314`.
  - Experimental ONNX/WebGPU models are not preloaded at app startup to avoid
    surprise CPU load on machines where a GPU runtime is not selected.
  - Transformers.js v4 on Node does not accept `wasm` as a device. Auto device
    selection now tries WebGPU, then Windows DirectML, then CPU.
  - WebGPU is attempted even when Node's `navigator.gpu` adapter probe returns
    false; explicit WebGPU can still work through the Transformers.js backend.
  - ONNX helper processes are not cached after normal dictation, so they cannot
    keep consuming CPU while idle after one experimental transcription.
  - An expert keep-loaded setting can keep the last ONNX helper warm after
    dictation, and shutdown/settings changes close the cached helper.
  - Benchmark startup and preload failures close their ONNX helper process to
    avoid orphaned Node processes holding RAM or GPU memory.
  - Benchmarking can run Cohere/Granite on Auto, GPU-only, CPU-only, DirectML,
    WebGPU, or GPU+CPU comparison targets and now shows the resolved device.
  - The ONNX runner decodes WAV input directly because Transformers.js cannot
    use browser `AudioContext` path loading in Node.
  - Cohere's Transformers.js ASR pipeline chunks long audio internally. Granite
    now gets app-side quiet-boundary chunking before generation to avoid one
    giant prompt/audio feature block for long recordings.
  - `auto` can fall back from a GPU runtime to CPU during transcription if an
    ONNX operator fails after the model loaded successfully.
  - `gpu` can fall back between GPU runtimes during transcription, but never
    falls back to CPU.
  - Granite keeps automatic language mode generic; Cohere maps Auto to German
    because its ONNX path requires an explicit language.
  - Qwen3-ASR 0.6B/1.7B community ONNX and GGUF packages exist, but were not
    implemented because they require custom runtime code and do not currently
    show a clear app-specific quality/speed win over Cohere/Granite.
  - App startup now uses a single-instance lock to avoid duplicate tray/overlay
    processes competing for hotkeys and background work.
- **Runtime packaging hooks were added:**
  - Added `package.json`/`package-lock.json` for `@huggingface/transformers`.
  - Included the JavaScript runner in wheel/PyInstaller data files and include
    `node_modules` in packaged builds when available.
  - Source checkouts try to install missing JavaScript dependencies on first
    ONNX use instead of requiring a manual `npm install` upfront.
- **Test coverage was added for the new path:**
  - Factory routing, settings persistence, Settings dialog model constraints,
    WebGPU snapshot detection, q4 download filters, and provider request/cleanup
    behavior now have regression tests.

## 2026-02-08

- `faster-whisper` model/runtime path can fail with `ModuleNotFoundError: requests` on some environments.
- Fix: add pinned `requests` dependency and improve transcription error message with explicit `uv sync --group dev` guidance.
- Win key combos can fail to register depending on reserved shortcuts. Runtime fallback to a safe hotkey significantly improves startup robustness.
- Hotkey validation in settings dialog prevents storing invalid combinations that would break registration at next launch.
- `Ctrl+Win+LShift` works as configurable hotkey format with RegisterHotKey parsing, but availability still depends on OS shortcut reservations.
- Added stronger hotkey error handling: conflict/registration failures are now surfaced instead of being hidden by idle-state overwrite.
- `huggingface_hub` may warn on Windows if symlinks are not available. This is non-fatal; enabling Windows Developer Mode improves cache efficiency.
- Unit tests with mocks do not reveal OS-level failures like UIPI/SendInput blocking; smoke/runtime checks are required for those paths.
- Existing user settings can preserve old defaults; schema migrations must explicitly rewrite old default values when behavior should change globally.
- `uv run stt-app` executes the installed package entrypoint; after code edits, run `uv sync --group dev` to ensure entrypoint uses latest code.
- Controller now keeps hotkey registration errors visible (no immediate idle overwrite), so registration issues are surfaced to users.
- Hotkey registration errors now include Win32 error details (e.g., 1409 already registered).
- Default hotkey reverted to `Ctrl+Alt+Space` on user request.
- Hotkey assignment changed to key-capture UI (`QKeySequenceEdit`) to avoid manual typing errors.
- Root cause for `SendInput` WinError 87 found: `INPUT` union structure was incomplete, causing wrong struct size (32 instead of 40 on x64).
- Fixed by adding full Win32 `INPUT` union (`MOUSEINPUT`, `KEYBDINPUT`, `HARDWAREINPUT`) and regression test for struct size.
- Before paste, app now attempts best-effort restore of the originally focused target window.
- On insertion failure, transcript is copied to clipboard automatically.
- Overlay detail text is selectable and supports right-click copy; tray menu now has `Copy last transcript`.
- Root cause for stale paste identified: immediate clipboard restore can race with asynchronous paste handling.
- Text inserter auto mode tries `SendInput` (Ctrl+V) first, falling back to `WM_PASTE` if it fails. A short restore delay is applied after `SendInput` to prevent stale clipboard paste races.
- Added setting `paste_mode` (`auto`, `wm_paste`, `send_input`) and wired it through controller/text inserter.
- Added setting `keep_transcript_in_clipboard` to keep recognized text available for manual paste after each successful transcription.
- In corporate environments, `uv.exe` can be blocked by Group Policy/AppLocker; native Python + pip setup is required as fallback.
- Added `requirements-win.txt` and `requirements-dev-win.txt` for no-uv installation flow.
- Added `pywin32` platform marker in `pyproject.toml`, so non-Windows environments (e.g. WSL Linux) can resolve dependencies without failing on Windows-only wheels.
- WSL can help development tooling, but the full app runtime (hotkey/input insertion) must run on native Windows.

## 2026-02-09

- Added detailed enterprise deployment runbook at `docs/enterprise-deployment-guide.md` (no-uv setup, wheelhouse/offline flow, PyInstaller distribution notes).
- For locked corporate environments, safest practice is pinning pip inside the project venv (e.g. `pip<26`) instead of updating globally.
- Added local benchmarking script `scripts/benchmark_local.py` with per-model/device/compute-type timing, RTF output, and optional JSON report.
- Added model and benchmarking documentation at `docs/local-models-and-benchmark.md` (wheels, model choices, Intel iGPU behavior, upstream benchmark links).
- Implemented local streaming mode (experimental): controller now starts/stops transcriber streams, pushes audio chunks, and shows partial overlay text during recording.
- Added audio chunk callback plumbing in `AudioCapture` and local transcriber stream buffering/finalization in `LocalFasterWhisperTranscriber`.
- Added benchmark improvements: CSV export (`--csv-out`) and console comparison view for best latency/RTF.
- Added sample benchmark audio generation script `scripts/generate_sample_audio.py` and committed `samples/benchmark_sample.wav`.
- Added benchmark-model error-rate references from upstream sources (Whisper paper tables + faster-whisper benchmark WER snippet) in docs.
- Added implementation note doc `docs/streaming-mode.md` describing architecture, tradeoffs, and default-mode recommendation.
- Test stability learning: mixing `QCoreApplication` and widget tests can crash on Windows; use `QApplication` consistently for controller tests when widget dialogs are also tested.

## 2026-02-10

- Streaming mode now performs incremental live insertion at caret while speaking and only inserts remaining tail on finalize.
- Streaming session now auto-aborts when target foreground window changes and triggers a short alert beep.
- Benchmark script now supports isolated per-case execution (`--isolated-case`, default on) for better Ctrl+C interruption behavior on Windows.
- Fixed streaming finalization logic to avoid "mismatch -> copy full transcript to clipboard" behavior; finalization now appends only detected tail.
- Added fast stream abort path (`abort_stream`) so focus-change abort and beep are immediate and not blocked by expensive final re-transcription.
- Improved streaming delta detection with word-overlap fallback, reducing cases where partial inserts were dropped due strict prefix mismatch.
- Streaming live insertion now uses stable-prefix commit with trailing-word guard and suffix/prefix overlap reconciliation to avoid "stops after first inserts" behavior.
- Final streaming tail now scores candidates (`final`, `last_partial`) and prefers the one that best extends committed text, reducing bad corrections at finalize.
- Streaming partial decoding now uses a trailing audio window (`STREAMING_PARTIAL_WINDOW_S`) so partial latency does not grow linearly with utterance length.
- Root cause of corporate machine transcription failure: `huggingface_hub` cannot reach the Hub to download the model and no local cache snapshot exists.
- Fixed streaming abort race condition: worker thread now checks `_stream_abort_requested` inside the main loop under lock before processing each queue item.
- Removed Win32 focus-change check from `_on_stream_audio_chunk` (PortAudio callback thread); Win32 API calls from a real-time audio thread violate constraints.
- Added `offline_mode` setting with UI checkbox, wired through settings_store → factory → transcriber.
- Replaced `HF_HUB_OFFLINE=1` env var hack with WhisperModel's native `local_files_only=True` parameter for offline mode.
- Added `model_dir` setting (config → settings_store → dialog with Browse button → factory → transcriber).
- Created `scripts/download_model.py` — automated model download script using `huggingface_hub.snapshot_download()`.
- Key root cause of user's failed offline setup: the old README told users to place files in a flat folder, but `faster-whisper` expects HF's internal `models--<org>--<name>/snapshots/<hash>/` structure.

## 2026-02-11

- Added `large-v3-turbo` and `distil-large-v3.5` to VALID_MODEL_SIZES.
- Removed `distil-large-v3` — superseded by `distil-large-v3.5` (strictly better).
- Researched `nvidia/parakeet-tdt-0.6b-v3`: NOT compatible with faster-whisper (FastConformer-TDT, NeMo framework).
- **Implemented AssemblyAI as first working remote provider:**
  - New module `transcriber/assemblyai_provider.py`: batch transcription via `assemblyai` SDK.
  - Factory routing, settings store, settings dialog updates, 27 new tests.
- Split background executors in `controller.py`: preload now runs on dedicated `_preload_executor`.
- Added transcriber cache lock to avoid race conditions during concurrent preload/transcription.
- Fallback model chosen during preload is now persisted to `settings.json`.
- Made `_ensure_model()` thread-safe via `_model_lock`.

## 2026-02-12

- **SSL/Zscaler error detection added:** `ssl_utils.py` shared helper, used in local transcriber, AssemblyAI, download script.
- Root cause: corporate proxies (Zscaler) intercept HTTPS → `[SSL: CERTIFICATE_VERIFY_FAILED]`.
- Created `docs/offline-usage-guide.md` with SSL troubleshooting.
- Added `find_cached_models()` to scan for locally available models.
- Added model preloading at startup with fallback to any cached model.
- Added `test_connection()` for AssemblyAI provider.
- Settings dialog: "Test Connection" button, "Local Models" info box.

## 2026-02-13

- **Code quality review and deduplication:**
  - Extracted `_is_ssl_error()` into shared `ssl_utils.py` (was 3 copies → 1).
  - Moved `MODEL_REPO_MAP` to `config.py` (was 2 copies → 1).
  - Fixed bug in `_print_ssl_help()`: hardcoded repo path for all models.
  - Fixed `factory.py` fallback branch: was missing `offline_mode` and `model_dir`.

## 2026-02-16

- **Documentation overhaul:** English-only language rule, translated enterprise guide, created quick-start.md.
- Created `scripts/import_model.py` for importing manually downloaded models.
- **Test coverage overhaul (74% → 80%):** 52 new tests across 6 files.

## 2026-02-17

- **Git LFS pointer detection in `import_model.py`:**
  - Root cause: `git clone` without `git-lfs` produces small (~135 bytes) LFS pointer files → CTranslate2 error `Unsupported model binary version v1936876918`.
  - Added `is_lfs_pointer(path)` function and minimum size check (`_MODEL_BIN_MIN_BYTES = 10 MB`).
- **Benchmark script improvements:** Separated download time from load time via `_ensure_models_available()`.
- **Settings dialog model picker:** Downloaded models (✓) above separator, undownloaded below.
- Git LFS requirement warning added to `docs/models.md`.

## 2026-02-20

- **AGENTS.md refactored:** Extracted learning log to `docs/learning-log.md` to reduce context window usage.
- **Groq provider implemented:** `transcriber/groq_provider.py` with whisper-large-v3 and whisper-large-v3-turbo models.
- **Git LFS documentation improved:** Installation instructions for Ubuntu and Windows, manual download alternatives.

## 2026-04-08

- Optimized `find_cached_models()` to probe only the known faster-whisper cache paths instead of enumerating the entire HuggingFace cache root.
- Added `local_model_inventory_store.py`, a dedicated JSON cache for last-known local model inventories keyed by `model_dir`.
- Settings dialog Local and Benchmark model views now use cached inventory immediately when available, then verify in the background and refresh automatically.
- Empty cached inventories are treated as valid cached state, so the "no local models found" view can also render immediately instead of falling back to a fresh scanning placeholder.
- Added a low-impact startup prewarm for the local model inventory cache: on app start, a background thread refreshes the inventory only when no cached entry exists yet for the active `model_dir`.
- **Benchmark download confirmation:** User is now asked before downloading uncached models.
- **Settings dialog overhaul:** Tabs for Local/Remote, save confirmation status bar, provider activation/testing dialog.

## 2026-04-12

- Local model inventory refresh is now demand-driven by the Local/Benchmark tabs instead of being kicked off during every settings-dialog initialization.
- The Local tab now renders either cached inventory or a neutral "not yet verified" placeholder immediately, then refreshes in the background after the tab is visible.
- `model_dir` changes are now debounced before re-scanning, which avoids stacking repeated cache probes while the user edits the path.
- Removed the startup local-model inventory prewarm because it could race with the dialog's own refresh path and contribute to first-open UI stalls.

## 2026-04-13

- The settings dialog now computes its initial size from the widest tab, bounded by the available screen size, so it opens without unnecessary horizontal scrolling on normal displays.
- The Local Models group now expands with the dialog height, while its list keeps a small minimum height so inner scrolling only appears when the available space is genuinely limited.
- Compact list-item padding is shared across the Local and History views to reduce wasted vertical space without changing their overall structure.

## 2026-02-21

- **AssemblyAI streaming implemented:** Real-time transcription via `aai.RealtimeTranscriber` (WebSocket).
  - `start_stream` connects to AssemblyAI's real-time API and registers data/error callbacks.
  - `push_audio_chunk` forwards raw PCM16 audio to the WebSocket.
  - `stop_stream` closes connection and returns accumulated final + partial text.
  - `abort_stream` closes connection immediately and discards all text.
  - Accumulated text: all `FinalTranscript` segments + current `PartialTranscript`, combined for on_partial callback.
- **`STREAMING_ENGINES` constant added to `config.py`:** `("local", "assemblyai")` — engines that support streaming mode.
- Controller streaming guard updated: was `engine != DEFAULT_ENGINE` → now `engine not in STREAMING_ENGINES`.
- **Code review finding:** Groq integration pattern (config → settings → factory → provider → UI) is the correct abstraction level. Each provider touches ~5 predictable locations — a registry/base pattern would add complexity without reducing touchpoints. Not recommended to refactor.
- 15 new streaming tests in `test_assemblyai_provider.py` (replaced 4 stub tests).
- Total tests: ~240 (Linux: all pass except 3 Windows-only ctypes/windll tests).
- Removed unimplemented OpenAI/Azure runtime placeholders and hid them from settings UI; `VALID_ENGINES` now includes only implemented engines (`local`, `assemblyai`, `groq`, `deepgram`).
- Settings dialog connection tests now run asynchronously in a background thread to keep UI responsive during network checks.
- Added settings migration cleanup for legacy `has_openai_key` / `has_azure_key` flags and legacy unimplemented engine values.
- Added focused settings-dialog tests for async connection behavior and stale-result handling.
- Implemented `OpenAITranscriber` with batch transcription (`/v1/audio/transcriptions`), connection test (`/v1/models/{model}`), and chunked streaming support via the existing provider streaming interface.
- Re-enabled OpenAI in runtime config/UI/settings (`VALID_ENGINES`, OpenAI API key storage, OpenAI model selection).
- Implemented Deepgram provider-native streaming via WebSocket (`wss://api.deepgram.com/v1/listen`) with partial/final transcript merging.
- Expanded provider test coverage (`test_openai_provider.py`, deepgram streaming tests, settings-store OpenAI model migration/validation tests).
- Removed NeMo/Parakeet provider and optional dependencies after final product decision against NVIDIA-only runtime paths.
- Simplified settings persistence: removed legacy migration code and old compatibility rewrites; settings now use direct validation + normalization.
- Removed OpenAI chunked pseudo-streaming; OpenAI is now batch-only while streaming remains local, AssemblyAI, and Deepgram.
- Improved controller transcriber cache invalidation on settings reload and expanded cache key to include provider model selections.
- Synced project docs to current runtime behavior (no roadmap-only features in user-facing docs).
- Restored `docs/parakeet-evaluation.md` as an explicit architecture decision record (kept out of runtime scope but retained for future context).
- Added `docs/provider-costs.md` with cross-provider pricing comparison and billing caveats.
- Added `ruff` to dev requirements for non-`uv` environments (`requirements-dev-win.txt`) to keep lint tooling available everywhere.

## 2026-02-22

- **Comprehensive code review** of entire repository (all source files, tests, scripts, docs).
- **Bug fix: `import_model.py` partial matching** — `detect_model_name()` now sorts `_FOLDER_HINTS` longest-first to prevent "large-v3" matching before "large-v3-turbo".
- **Bug fix: `local_faster_whisper.py` thread safety** — `_maybe_emit_partial()` now holds `_stream_lock` when setting `_stream_error`.
- **Bug fix: `settings_dialog.py` save behavior** — `_save()` now calls `self.accept()` to close the dialog, ensuring controller reloads settings. Removed unused `save_status` label and timer.
- **Naming fix:** `APP_DISPLAY_NAME` changed from "TTS Dictation App" to "Voice Dictation App" in `config.py`.
- **Test refactoring:** Extracted shared controller test fakes/fixtures into `tests/conftest.py` (~150 lines deduplication). Moved misplaced benchmark tests from `test_import_model.py` to `test_benchmark_script.py`.
- **Fixed 2 Linux test failures:** Added missing `window_focus_helper=FakeWindowFocusHelper()` to two controller tests.
- **Dependency cleanup:** Removed unused `requests` from `pyproject.toml` (transitive via assemblyai SDK). Added `pytest-cov` to `[project.optional-dependencies]`.
- **Documentation updates:** Engine tables in README, quick-start, streaming-mode now list all 5 engines.
- **AGENTS.md trimmed:** Removed sections obvious from code (Text insertion details, Configuration defaults, per-module `test_connection` notes, trivial modules). Updated test count to 305 (1 Windows-only failure on Linux, down from 3).

## 2026-02-24

- **Copy button freeze fix:** Root cause was `_restore_external_foreground_window()` after clipboard copy — calling `SetForegroundWindow` on Windows with `WS_EX_NOACTIVATE` overlay makes the overlay lose all mouse input. Removed focus restoration from `copy_detail_text()` and all related dead code (`_remember_external_foreground_window`, `_restore_external_foreground_window`, `_get_foreground_window`, `_set_foreground_window`). Added try/except around clipboard operations.
- **Local model switch fix:** Added `on_settings_changed()` method to controller that re-triggers model preload when switching back to local engine. Updated `open_settings_dialog()` in main.py to call it. Previously, switching from remote to local didn't preload the model, causing delayed first transcription.
- **SSL/Zscaler documentation overhaul:** Expanded `docs/advanced-setup.md` SSL section with step-by-step combined CA bundle creation, DER-to-PEM conversion, permanent env var setup, and clear scope notes (all remote providers affected, not just model download).
- 5 new tests: `test_overlay_copy_button_stays_functional_after_repeated_clicks`, `test_overlay_copy_button_survives_clipboard_error`, `test_on_settings_changed_preloads_for_local_engine`, `test_on_settings_changed_skips_preload_for_remote_engine`. Total: 310.

### Session 3

- **Clipboard default fix:** Changed `DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD` from `True` to `False` in `config.py`. The transcript was always ending up in the clipboard because the default was opt-out instead of opt-in.
- **Settings dialog stays open on save:** Removed `self.accept()` from `_save()`. Save now shows a "✓ Settings saved" status label (auto-clears after 3 seconds) and emits a `settings_changed` signal. Button label changed from "Cancel" to "Close". `main.py` connects `settings_changed` signal to `controller.on_settings_changed()` instead of checking for `Accepted` result.
- **Tray icon double-click opens settings:** Connected `tray_icon.activated` signal — double-click opens the Settings dialog.
- **Tab styling improvement:** Added QTabBar stylesheet to settings dialog with distinct `::tab:selected` (white background, blue bottom border, bold font) vs `::tab:hover:!selected` (light blue) states.
- **Overlay single-click copy fix:** Added `nativeEvent` override to `OverlayUI` that intercepts `WM_MOUSEACTIVATE` on Windows and returns `MA_NOACTIVATE`. This prevents the OS from activating the overlay window on first click, allowing the copy button to respond immediately.
- 6 new tests: `test_save_emits_settings_changed_signal`, `test_save_shows_status_feedback`, `test_settings_dialog_has_tab_stylesheet`, `test_overlay_has_native_event_override`, `test_tray_double_click_connected`, `test_keep_transcript_in_clipboard_defaults_to_false`. Total: 316.

### Session 3b — SSL fix

- **Root cause of SSL/Zscaler failure:** The Groq SDK uses `httpx` (not `requests`). `httpx` does **not** read `REQUESTS_CA_BUNDLE` and does not reliably honour `SSL_CERT_FILE`. Similarly, OpenAI/Deepgram providers use `urllib.request` which only reads `SSL_CERT_FILE` via Python's `ssl` module.
- **Fix:** Added `resolve_ca_bundle()` and `create_ssl_context()` to `ssl_utils.py`. These check both `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` env vars and return an explicit SSL context.
- **Groq provider:** `_build_client()` now passes `httpx.Client(verify=<SSLContext>)` when a custom CA bundle is detected.
- **OpenAI provider:** All `urlopen()` calls now pass `context=create_ssl_context()` explicitly.
- **Deepgram provider:** Same as OpenAI — all `urlopen()` calls pass `context=create_ssl_context()`.
- **AssemblyAI provider:** Already worked because the `assemblyai` SDK uses `requests` internally, which reads `REQUESTS_CA_BUNDLE`.
- 10 new tests: `TestResolveCABundle` (6 tests), `TestCreateSSLContext` (2 tests), `TestGroqSSLBundle` (2 tests). Total: 326.

### Session 4 — Windows testing fixes

- **AssemblyAI SpeechModel fix:** SDK 0.50.0 does not have `SpeechModel.universal_3_pro` or `SpeechModel.universal_2`. Changed `_build_config()` to use `speech_model=aai.SpeechModel.best` (singular key, single value). This auto-selects the best available model.
- **Groq dependency fix:** `groq` package was missing from `requirements-win.txt`, causing `[Errno 2] No such file or directory` when Groq SDK wasn't installed. Added `groq>=0.9.0`. Also tightened `except Exception: pass` to `except ImportError: pass` in `_build_client()` to avoid swallowing real errors.
- **Settings dialog non-modal:** Changed `setModal(True)` to `setModal(False)` so the overlay Copy button and text selection remain interactive while the Settings dialog is open. Added `_active_settings_dialog` tracking in `main.py` to prevent duplicate dialogs.
- **Preload guard in `start_recording()`:** If `_preload_future` is still running when hotkey is pressed, show "Model is still loading. Please wait a moment." error and return early instead of attempting transcription with no model loaded.
- Test count unchanged at 326 (fixed FakeSpeechModel in `test_assemblyai_provider.py` and `test_ssl_and_preload.py` to match new `best` model).

### Session 4b — SSL truststore, overlay activation, dialog lifecycle

- **`truststore` integration:** Added `truststore>=0.9.1` dependency. `inject_system_trust_store()` calls `truststore.inject_into_ssl()` at startup, making Python use the OS certificate store. On Windows, this automatically trusts corporate proxy CAs (Zscaler, BlueCoat) without any manual env-var setup, because IT installs the proxy CA into the Windows cert store.
- **`sync_ca_bundle_env_vars()`:** If the user has set only `SSL_CERT_FILE` or only `REQUESTS_CA_BUNDLE`, the other is now auto-populated. Different HTTP libraries read different vars (`requests` reads `REQUESTS_CA_BUNDLE`, `httpx`/`urllib` read `SSL_CERT_FILE`). Syncing ensures one setting covers all providers.
- **Copy-button two-click fix:** Added `showEvent` override + `_apply_noactivate_style()` that sets `WS_EX_NOACTIVATE` directly via Win32 `SetWindowLongW`. Qt's `WindowDoesNotAcceptFocus` flag is not always honoured by Windows. Direct `WS_EX_NOACTIVATE` is more reliable. Re-applied on every show because Qt may reset extended styles.
- **Settings dialog no longer blocks event loop:** Changed `dialog.exec()` → `dialog.show()` + `WA_DeleteOnClose` + `finished` signal cleanup. `exec()` created a nested event loop that could starve the main loop, causing overlay unresponsiveness. `show()` keeps everything in the single main event loop.
- **Clipboard setting:** `DEFAULT_KEEP_TRANSCRIPT_IN_CLIPBOARD` is `False` since Session 3, but existing `settings.json` files keep the old `True` value. User must toggle it off in Settings → General tab. No migration added (intentional — users who set it to `True` deliberately should keep their choice).
- 9 new tests: `TestInjectSystemTrustStore` (3), `TestSyncCABundleEnvVars` (5), `test_overlay_has_show_event_override` (1). Total: 335.

## 2026-03-02

- **Settings dialog clarity: debug WAV location shown inline.** Added a persistent hint below `Save last WAV for debugging` that displays the exact file path (`%APPDATA%\\stt_app\\last_recording.wav`) and that it is overwritten on each recording.
- **Engine-aware language control in settings UI.**
  - Added centralized language metadata constants in `config.py` (`LANGUAGE_MODE_LABELS`, `ENGINE_LANGUAGE_MODES`, `LOCAL_ENGLISH_ONLY_MODELS`).
  - Language combo is now rebuilt dynamically based on selected engine/mode/model.
  - AssemblyAI + streaming: language is locked to `Auto` (provider handles realtime language detection).
  - Local + `distil-large-v3.5`: language options reduced to `Auto` + `English` (German disabled because model is English-only).
  - Added explanatory note text in the UI when language choices are constrained.
- Added focused settings-dialog tests for dynamic language availability and visible debug WAV path hint.
- **Local model preload UX upgrade (non-blocking fallback + progress):**
  - Local startup/settings preload now tracks download progress and renders a textual progress bar with MB/s in the overlay while the selected model downloads.
  - Hotkey recording is no longer hard-blocked during local model download if another cached model exists.
  - During preload, batch recording automatically uses the closest smaller cached fallback model for that recording only.
  - After the selected model finishes loading, the app keeps the selected model and uses it automatically for subsequent recordings.
  - Added tests for fallback selection logic, preload-time fallback start behavior, and model-cache byte estimation.
- **Recording archive and discoverability improvements:**
  - Added `Archive every recording to folder` setting with configurable retention count (`Keep Recordings`).
  - Added recordings directory picker plus `Open Folder` action directly in settings.
  - Added dedicated app path helpers for recordings and transcript history files.
- **Transcription history and recovery UX:**
  - Added persistent transcript history store (`transcript_history.json`) with configurable max size.
  - Added overlay `History` button and tray `History` action with a dedicated `HistoryDialog`.
  - Added `Retry` support for failed transcriptions (`Retry` overlay button + tray action), reusing the same failed audio payload.
  - Added settings `History` tab with transcript list/details and direct file-import transcription workflow.
- **Cancellation and control improvements:**
  - Added separate cancel hotkey setting (`DEFAULT_CANCEL_HOTKEY`), independent registration, conflict validation against main hotkey (equal/subset/superset blocked).
  - Added overlay `Cancel` button and tray `Cancel current action` action.
  - Recording cancel now stops active capture immediately; in-flight transcription cancel is best-effort (result suppressed when it returns).
- **Overlay behavior and ergonomics:**
  - Overlay is now draggable by mouse.
  - Added `Reset Pos` button and startup corner selection (`top-right`, `top-left`, `bottom-right`, `bottom-left`).
  - Overlay control strip expanded with `History`, `Retry`, `Cancel`, and position reset.
  - Improved detail rendering robustness (`PlainText` detail + viewport-based width calculation) to avoid visual overlap on long download/progress messages.
- **Whisper quiet-speech tuning:**
  - Added configurable VAD energy threshold in settings (`VAD Threshold`) to make local whispering/quiet speech detection adjustable.
  - Lower threshold increases sensitivity; values are clamped in settings schema validation.
- **Local model lifecycle controls:**
  - Added Local-tab model management list with delete action for already-downloaded models (`Delete Selected`).
  - Added cache deletion helpers in local transcriber module (`cached_model_paths`, `delete_cached_model`).
  - Added preload download cancellation path: pressing cancel while local model preload/download is active requests cancellation and terminates the helper download process.

## 2026-03-03

- **Overlay transparency control added directly in overlay UI:**
  - Added bottom `Opacity` slider in `OverlayUI` with immediate effect (`setWindowOpacity`).
  - Value is clamped to `25..100%` to prevent accidental invisible overlay states.
  - Opacity setting persists via `AppSettings.overlay_opacity_percent` and updates live through controller (`set_overlay_opacity_percent`).
- **History defaults and limits updated:**
  - Increased default history size from `10` to `20`.
  - Added `0 = unlimited` support across config, settings schema, history store, and settings UI spinbox.
- **History dialog upgraded for management workflows:**
  - Added in-dialog history limit control (with persistence).
  - Added confirmation prompt before shrinking limit when it would delete stored entries.
  - Added `Export...`, `Import...`, and `Clear history` actions.
  - Added import overflow decision: import only free slots or import all and switch to unlimited history.
  - Added visual feedback on `Copy selected` action.
- **Settings history save safety improved:**
  - On save, reducing history limit now asks for confirmation before deletion and trims only when the limit actually changed.
  - History copy button in settings tab now shows explicit copied feedback.
- **Transcript history storage API expanded:**
  - Added `count`, `append_entries`, `apply_max_items`, `clear`, `export_to_file`, and `import_from_file` helpers.
  - Centralized trimming logic so all call sites enforce the same retention behavior.
- **Overlay size behavior hardened for active states:**
  - Listening/processing/idle use compact detail mode to reduce stale large overlay height during new dictation cycles.
  - Fallback preload listening message was shortened to avoid oversized overlay growth.
- Added/updated tests for history dialog, history store retention/import-export, overlay opacity behavior, unlimited history settings persistence, and settings schema updates.
- Verification note: full `pytest` run was blocked in the current environment due unavailable dependencies/network; syntax verification completed via `python -m compileall src tests`.

## 2026-03-03 — Session 5: Bug fixes and code review

- **Groq/AssemblyAI `[Errno 2]` fix (keyring robustness):** `secret_store.get_api_key()` now wraps `keyring.get_password()` in `try/except Exception` to prevent `FileNotFoundError` (or any backend error) from propagating. On Windows corporate machines, keyring backends may fall back to file-based storage that fails if the credential directory is missing.
- **Transcriber initialization error isolation:** `_transcribe_worker()` now separates `_get_or_create_transcriber()` from `transcribe_batch()` in distinct `try` blocks. Errors during transcriber creation emit `Transcriber initialization failed: <detail>` instead of the generic `Unexpected transcription error` message, improving diagnostics.
- **Start beep no longer interferes with recording:** Moved `_play_start_beep()` before `capture.start()` in both `_start_batch_recording()` and `_start_streaming_recording()`. `winsound.Beep()` is synchronous/blocking and plays through the audio device. Previously, the beep was captured by the microphone because it played while recording was active, drowning out early speech and causing only the last few words to be transcribed.
- **Overlay expands during model download:** Added optional `compact` keyword argument to `OverlayUI.set_state()` that allows callers to override the default compact-mode behavior. Download progress polling now passes `compact=False` so the overlay expands to fit the progress bar text (model name, percentage, speed, fallback hint).
- **Preload download failure now tries fallback models:** Previously, a download failure in `_download_model_for_preload()` caused `_preload_model_worker()` to exit immediately. Now it logs a warning and continues to the cache-based fallback logic, so a cached smaller model can serve transcription while the desired model is unavailable.
- **Thread-safety fix in settings dialog import:** `_transcribe_import_file()` was called from a background thread but accessed Qt widgets (combo boxes, check boxes, spinboxes) to build `AppSettings`. Widget access from non-GUI threads is undefined behavior in Qt. Extracted `_build_current_settings()` helper that reads all widgets on the GUI thread before the background thread starts.
- **Error-tolerant API key persistence:** `set_api_key()` calls in `_save()` are now wrapped in `try/except` to prevent a failing keyring backend from aborting the entire settings save.
- **Eliminated duplicate `find_cached_models()` scan:** `_refresh_local_model_views()` now scans once and passes the result to both `_refresh_local_models_label()` and `_refresh_cached_models_list()`.
- **Test fixes:** Corrected `test_select_cached_fallback_model_prefers_closest_smaller` expectation (large-v3-turbo is 809 MB, smaller than medium at 1400 MB). Fixed `test_groq_language_note_explains_auto_and_hints` to use `isVisibleTo(dialog)` instead of `isVisible()` (which checks parent-chain visibility on unshown dialogs).
- 381 tests (380 + 1 known Windows-only). All passing on Linux.

## 2026-03-03 — Session 6: ENOENT hardening + key-storage fallback + History UX

- **Remote ENOENT hardening:** AssemblyAI and Groq providers now create temporary WAV files in app-controlled `%APPDATA%\stt_app\temp` instead of relying on system TEMP/TMP defaults. This avoids failures on locked-down corporate machines with broken/missing temp env paths.
- **Clearer missing-file diagnostics:** Added explicit `FileNotFoundError` handling in remote providers and controller worker path so users get actionable messages instead of opaque `Unexpected transcription error`.
- **API key storage fallback option:** Added settings flag `allow_insecure_key_storage` (schema v11). When enabled, `KeyringSecretStore` falls back to plain-text local storage (`insecure_api_keys.json`) if keyring is unavailable.
- **Immediate key storage feedback:** Settings save now validates that key writes succeeded and shows clear status/warning in the Remote tab.
- **Recording persistence hardening:** On transcription failure, if `save_last_wav` is enabled, the failed WAV payload is written again to `last_recording.wav` as a safety net.
- **UI stability improvement:** Language note row now uses fixed height to avoid small layout jumps when switching engine/model/mode constraints.
- **History import workflow upgrade:** Import now uses a two-step flow (select file first, then explicit start with confirmation), plus a quick action to reuse the last recorded file.

## 2026-03-05

- **Overlay Clear behavior aligned with initial onboarding hint:**
  - `OverlayUI.clear_detail_text()` now restores the current idle instruction
    text instead of clearing to an empty detail area.
  - Idle detail is cached when `set_state("Idle", detail)` is called, so
    `Clear` restores either the initial onboarding hint or the current
    hotkey/cancel-hint idle text managed by the controller.
  - Keeps compact overlay sizing behavior after clear so stale expanded size is
    removed immediately.
  - Updated overlay UI test coverage to assert Idle state + restored hint text
    after pressing `Clear`.

## 2026-03-27

- **Overlay compact reset now restores the real startup size:**
  - `OverlayUI` now caches the actual initial compact window size after the
    first idle render.
  - All later compact transitions (`Idle`, `Listening`, `Processing`,
    `Reset Pos`, `Clear`) reuse that cached size instead of recomputing a fresh
    compact height from current layout state.
  - This hardens the overlay against cases where it stayed visually enlarged
    after a long transcript and then only changed state without returning to
    the original startup footprint.
  - Added focused overlay tests that assert exact restoration to the initial
    size after `Clear`, `Reset Pos`, and a retry-style `Processing` transition.

- **Last-recording recovery is now first-class instead of a debug-only side path:**
  - Added `LastRecordingStore` with persisted audio + metadata state
    (`last_recording.wav` + `last_recording.json`).
  - The latest recording is now always preserved until transcription either
    succeeds, fails, or is canceled; `save_last_wav` now means
    "keep after successful transcription".
  - Recovery survives crashes and interrupted transcriptions: startup now
    prompts to reopen Settings -> History with the unfinished recording loaded.
  - `History -> Use last recording` no longer depends on the old debug-WAV
    checkbox; orphaned leftover audio without metadata is still treated as
    recoverable.
  - Failure/cancel messaging was updated to explicitly say when the recording
    remains available for re-transcription.

- **Remote model selection was unified per provider:**
  - Added persisted `deepgram_model` and `assemblyai_model` settings alongside
    the existing Groq/OpenAI model settings.
  - Replaced separate Groq/OpenAI controls with one provider-aware
    `Remote Speech Model` selector that changes with the active remote engine.
  - Deepgram model selection now flows through factory/provider creation.
  - AssemblyAI batch model selection now supports both enum-backed values
    (`best`, `nano`) and named routed models such as `universal-3-pro`.
  - AssemblyAI streaming remains SDK-default-controlled for now; the UI
    disables model switching in streaming mode and explains that the selection
    still applies to batch/import transcription.

- **History deletion and settings-save overlay reset were tightened:**
  - Added `delete_entry` / `delete_entries` helpers in the transcript history
    store and exposed `Delete selected` in both history UIs.
  - Saving settings now explicitly restores the compact overlay size after
    applying the new corner setting, closing a remaining reset gap after
    recordings.

- **Validation note:**
  - Full Windows suite now runs successfully via
    `.venv\Scripts\pytest.exe -q`.
  - The Windows `.venv` is uv-managed; `pytest.exe` is available, but
    `python -m pytest` / `python -m pip` are not reliable entry points there.

- **Dependency baseline was refreshed and re-locked intentionally:**
  - Updated direct app/dev/build dependencies to the latest verified PyPI
    releases in `pyproject.toml`, including PySide6 6.11.0, numpy 2.4.3,
    pywin32 311, AssemblyAI 0.59.0, Groq 1.1.2, pytest 9.0.2, and
    hatchling 1.29.0.
  - Kept `requirements-win.txt` and `requirements-dev-win.txt` aligned with
    the same direct dependency set so the non-`uv` installation path does not
    drift from the `pyproject.toml` source of truth.
  - Rebuilt `uv.lock` with `uv lock --upgrade`, which restored the modern
    `revision = 3` header and refreshed transitive dependencies such as
    PySide6/shiboken, Hugging Face tooling, `onnxruntime`, and `protobuf`.
  - Synced the Windows uv-managed `.venv` via `uv sync --group dev`, then
    re-ran the full Windows suite successfully on the upgraded dependency
    graph.

- **Low-risk lint debt was cleaned up while verifying the new stack:**
  - Removed unused imports and a dead local variable uncovered by `ruff`.
  - Marked the root `main.py` bootstrap import as an intentional post-path
    insertion import, instead of leaving it as a standing E402 violation.
  - Normalized a few no-op f-strings in helper scripts so `ruff check`
    passes cleanly on the current codebase.

## 2026-03-29

- **ElevenLabs was added as a new hosted transcription provider:**
  - Added `ElevenLabsTranscriber` with batch transcription, provider-specific
    HTTP/auth handling, connection testing, and explicit error messages for
    auth, rate limits, SSL interception, and missing files.
  - Added provider constants in `config.py`, persisted
    `has_elevenlabs_key` / `elevenlabs_model` settings, and wired
    provider-specific model selection through the controller/transcriber
    factory.
  - Extended the settings UI with ElevenLabs API key storage, model selection,
    connection testing, import-engine visibility, and provider-aware help text
    that explains the current batch-only app support.
  - Updated user-facing documentation (`README`, quick start, advanced setup,
    streaming mode, provider costs) to include ElevenLabs availability,
    pricing, free-tier details, and the batch-vs-realtime distinction.
  - Added targeted provider/settings tests and re-ran the full Windows suite
    successfully after the integration.

- **Cohere Transcribe was evaluated and documented, but not integrated:**
  - Added `docs/cohere-transcribe-evaluation.md` as a decision record similar
    to the existing Parakeet evaluation.
  - Refined the analysis to distinguish the **local/open-weights** question
    from the **hosted API** question instead of treating Cohere only as another
    cloud provider.
  - Captured the current official product shape: `cohere-transcribe-03-2026`
    is documented by Cohere as an audio transcription model and open source
    research release, the hosted endpoint has a documented 25 MB limit, trial
    API access is publicly available, and self-deployed/open-weights licensing
    is still routed through Cohere's deployment/licensing guidance.
  - Deferred implementation because the current public evidence is still too
    weak for a trustworthy local-engine decision, while hosted pricing and
    speech-specific quality evidence are not explicit enough to justify adding
    another remote provider.
  - Added a separate "researched but not integrated" note in
    `docs/provider-costs.md` so Cohere stays visible for product comparison
    without being misread as a supported engine.

- **Validation note:**
  - `python3 -m compileall src tests`
  - `cmd.exe /d /c ".venv\\Scripts\\python.exe -m pytest -q"`

- **Recovery prompt false-positives and settings/history UI density were tightened:**
  - Successful transcriptions now attach a `source_recording_id` to history
    entries, and `LastRecordingStore` persists a `recording_id` alongside the
    managed WAV state.
  - Startup recovery prompting now suppresses stale prompts when the last
    recording already has a matching successful history entry, with a small
    timestamp fallback for older/orphaned metadata cases.
  - The remote speech model selector was moved next to the engine selection in
    the General tab so provider/model choice is visible where users actually
    switch engines.
  - Settings/history spacing was tightened, the embedded history list now uses
    the same font size as the detail pane, and combo-box popups were switched
    to uniform single-pass list views to avoid the "jumping" popup effect on
    open.

- **Windows distribution now has an explicit end-user release path:**
  - Switched the PyInstaller spec from a bare EXE-oriented setup to a more
    robust `onedir` bundle layout for Windows end-user builds.
  - Added `scripts/build_windows_release.ps1` to produce a repeatable Windows
    release folder/zip without requiring end users to clone the repo or use
    `uv`.
  - Added `PyInstaller` to the dev toolchain and verified that the Windows
    release script can build a real `release\stt_app-win-x64` bundle.
  - Added `docs/windows-distribution.md` and linked it from the main docs so
    the preferred rollout path is now "GitHub Releases first, installer/winget
    later" instead of "repo checkout + terminal".

- **Windows tooltip noise was reduced defensively:**
  - Removed non-essential overlay button tooltips and the Windows tray tooltip
    to reduce transient `QLabel` helper windows that can trigger harmless but
    noisy `QWindowsWindow::setGeometry` warnings on some systems.
- **Windows packaging moved from "spec exists" to a real release pipeline:** The
  repo now treats PyInstaller `onedir` as the portable base artifact, adds an
  Inno Setup wrapper on top of that portable bundle, and introduces a GitHub
  Actions workflow that builds candidate artifacts on manual dispatch and
  publishes official release assets on `v*` tags.
- **Distribution guidance clarified for maintainers and end users:** The docs now
  explain what `onedir` actually means, when to use the ZIP vs the installer,
  and why the release workflow should be manual or tag-driven instead of
  running on every commit.

## 2026-04-02

- **Streaming runtime failures now fail fast instead of lingering until Stop:**
  - Added an explicit streaming runtime error callback path from transcribers to
    the controller.
  - Controller now tears down active streaming capture/transcriber state on
    mid-stream failures, preserves captured audio for retry, and marks the last
    recording as failed.
  - Fixed a cleanup gap where chunk-push failures could leave the microphone
    capture and provider session alive even though the overlay already showed an
    error.
- **Deepgram finalization is now less truncation-prone:** `stop_stream()` sends
  `Finalize`, waits briefly for trailing final transcript messages, and only
  then closes the socket.
- **Provider consistency/testing improved:**
  - Local, AssemblyAI, and Deepgram streaming paths now report runtime errors
    immediately to the controller.
  - Added regression coverage for controller mid-stream failure cleanup,
    AssemblyAI/Deepgram runtime-error callbacks, local streaming runtime-error
    propagation, and delayed Deepgram finalize messages.
- **Streaming live insertion is now revisable instead of append-only:**
  - Controller now keeps a locked prefix plus a mutable live tail, so partial
    revisions can replace or shrink recent inserted text instead of only
    appending more words.
  - Finalization can now replace or delete the remaining live tail in place,
    which reduces duplicated trailing words when the provider shortens or
    rewrites the ending.
  - Added regression coverage for shrinking partials, tail deletion on
    finalize, and the new replacement path in `text_inserter.py`.
- **Streaming live insertion reverted to append-only for safety:**
  - Root cause: local faster-whisper partials are based on a rolling audio
    window, and provider partials are inherently revisable. Treating them as a
    mutable target-text tail meant the app could select/delete text in the
    target editor if the caret moved, an app changed selection behavior, or a
    partial shrank.
  - Controller streaming insertion now only appends stable text. It never calls
    the replacement/delete path for live partials or finalization.
  - Rolling local faster-whisper windows are reconciled by safe word overlap so
    the live text can keep growing without treating the rolling window as a
    full mutable transcript.
  - Removed the unused text replacement wrapper/API so the controller cannot
    accidentally reintroduce Shift+Left/Backspace-based live correction.
  - Finalization uses the final transcript when present and does not re-append
    stale `last_partial` text when final is shorter.
  - General-tab copy now explains local faster-whisper versus ONNX/WebGPU and
    clarifies SendInput versus WM_PASTE behavior.
- **Win32 input structs are now defined with fixed Windows-width ctypes:**
  - Replaced platform-dependent `ctypes.wintypes` fields in `INPUT`-related
    structures with explicit 16/32/64-bit Windows types.
  - This fixed the cross-platform `INPUT` size mismatch in
    `tests/test_text_inserter.py` and makes the low-level input path testable on
    Linux/WSL too.
- **Validation:**
  - `.venv/bin/python -m pytest tests/test_controller.py tests/test_controller_coverage.py tests/test_text_inserter.py tests/test_assemblyai_provider.py tests/test_deepgram_provider.py tests/test_transcriber.py -q`
  - `.venv/bin/python -m pytest -q`

- **Line-ending churn across Windows/WSL was a repository policy gap:**
  - Root cause: tracked text files were stored with LF in Git, but some local
    edits rewrote them to CRLF because the repo had no shared line-ending policy.
  - Added `.gitattributes` to normalize repository text files to LF and mark
    common binary assets explicitly.
  - Added `.editorconfig` so editors save LF consistently on every machine.
  - Renormalized the affected text files so CRLF-only noise no longer appears as
    fake code changes.

## 2026-07-02

- **Settings-dialog thread-safety pass:**
  - The connection-test worker read Qt widgets (`key_field.text()`,
    `language_combo.currentData()`, the Azure endpoint field) from its
    background thread. Widget values are now snapshotted on the GUI thread
    into a frozen `_ConnectionTestSnapshot` per provider before the thread
    starts, and `_build_connection_tester` became a table-driven module
    function keyed by provider name with lazy transcriber imports.
  - Benchmark, import, connection-test, and update-check workers emitted Qt
    signals directly; a dialog destroyed mid-operation raised `RuntimeError`
    in the daemon thread. All of them now go through
    `_emit_background_signal` like the local-models mixin already did.
- **Duplication cleanup:** `_save` and `_build_current_settings` share
  `_construct_settings_from_widgets`; the engine/mode/paste/corner/tone/
  timezone label dicts moved to module-level constants in
  `settings_dialog_helpers.py`; the 7 remote provider names collapsed from
  five hardcoded copies into the `_REMOTE_PROVIDERS` table (key persistence
  now iterates in canonical UI order, which is functionally irrelevant but
  test-visible).
- **History UX parity:** the Settings History tab gained Export/Import/Clear
  and a stored-count label via the new shared `history_ui_actions.py`;
  re-clicking History now force-reloads the open dialog once (selection and
  scroll preserved); double-clicking an entry copies its transcript in both
  surfaces; Settings and History dialogs now set the app window icon through
  the new shared `app_icon.py`.
- **Validation:** ruff plus the full pytest suite (with
  `test_ssl_and_preload.py` run separately) after every task on the Linux
  VPS via xvfb.

- **Concurrent transcription queue validation pass (three defects fixed):**
  - Canceling the pending streaming finalize (Cancel button/hotkey, overlay
    row ✕, Clear queue, or Retry) left `_streaming_recording` True forever:
    the canceled job resolves in the background, which never resets foreground
    session state, so every later `toggle_recording` was blocked with
    "Streaming transcript is still finalizing" and
    `_transcription_runtime_active()` kept deferring transcriber cache resets.
    `_request_job_stop` now clears the streaming session state when it stops
    the active pending finalize; the late transcript stays history-only.
  - Deferred background inserts were not flushed when a live streaming session
    was torn down: `_abort_streaming_session` (cancel during streaming,
    focus-change abort) never flushed, and `_on_transcription_failed` flushed
    *before* tearing down the failed stream's capture, so the deferred result
    stayed "Pending insert" until some later recording. The abort path now
    flushes at the end, and the failure path flushes after the teardown/reset.
  - `clear_transcription_queue` canceled the foreground job without updating
    the overlay, leaving a permanent stale "Processing" state. It now
    delegates to `cancel_queued_transcription` per token, which also removes
    the duplicated stop logic.
  - Added deterministic queue tests for all three defects plus coverage that a
    background failure cannot disturb a live recording session and that a late
    canceled-finalize transcript cannot reset a new live session.

## 2026-07-11

- **ModelScope fallback download hardening:**
  - Mirror endpoints and redirects are HTTPS-only, and all remotely listed
    paths are validated as normalized POSIX-relative paths whose resolved
    destinations remain inside the requested model directory.
  - Downloads now write and resume exclusively through `*.incomplete`. Resume
    responses require a matching HTTP 206 `Content-Range`; a server that ignores
    `Range` safely restarts the incomplete file instead of appending duplicate
    data.
  - Completed data is flushed, synced, checked against the expected byte size,
    and atomically moved to the final filename. Interrupted data remains only as
    a resumable incomplete artifact.
  - Deterministic tests cover POSIX and Windows traversal forms, HTTP endpoint
    rejection, interrupted/resumed transfers, ignored and mismatched ranges,
    legacy partial-file migration, and successful atomic publication.
- **Shared transcriber runtime ownership hardening:**
  - Batch inference, model preload, and live streaming now hold explicit,
    transferable runtime leases for their complete use of a transcriber.
  - One lease owns the shared cache; overlapping normal work uses an isolated
    close-on-release runtime, while preload waits off-thread so a successful
    preload remains cached without blocking the Qt thread.
  - Cache resets and shutdown closes are deferred until the shared owner exits;
    canceled workers remain active until then. Terminal worker signals now emit
    only after callback cleanup and lease release, and shutdown ignores late
    queued results.
  - Added real-thread barrier regressions for overlap isolation, canceled-worker
    reset deferral, shutdown close ordering, and terminal-signal cleanup order.
- **Microphone stream lifecycle hardening:**
  - Warm-stream opening no longer holds the shared state lock while PortAudio
    may spend seconds opening a device, so an attach attempt immediately falls
    back instead of freezing the UI.
  - Capture callbacks now carry a recording generation. A callback retained
    after detach is rejected even if a new recording has already attached.
  - Cold and warm cleanup always attempts `close()` after a failed `stop()`, and
    partially opened streams are closed when startup fails.
  - Added regression tests for stop/start failures, non-blocking attach, and a
    delayed callback crossing a recording boundary.
- **Settings worker ownership now survives window dismissal:**
  - Settings is a single application-lifetime dialog that is hidden and reused
    instead of deleted and recreated. This preserves the busy state for model
    downloads, benchmarks, imports, scans, and remote checks, preventing a
    reopened dialog from starting duplicate work while an orphan worker from
    the previous instance is still active.
  - Reopening while idle still reloads persisted settings and discards unsaved
    provider-key edits before presentation. Reload is deferred while owned work
    is active so operation inputs and disabled/busy controls remain intact.
    Every hide/reject/close path hides the separate Run Benchmark window.
  - Application shutdown explicitly cancels dialog-owned model-download and
    benchmark process work and briefly joins their coordinator threads for
    cleanup.

- **Repository quality gates now run before release time:**
  - Added a read-only GitHub Actions workflow that installs the locked Python
    environment and runs Ruff plus the complete pytest suite on Windows.
  - Added a separate fast JavaScript lockfile audit so vulnerable WebGPU runtime
    dependencies fail review branches and pull requests without downloading
    model assets or executing package install scripts.
- **JavaScript runtime dependency audit:**
  - `npm audit` found high/moderate advisories in the transitive `protobufjs`
    tree used by `onnxruntime-web`.
  - Refreshed the lockfile to patched `protobufjs` 7.6.5 and
    `@protobufjs/utf8` 1.1.2 without changing the direct runtime versions.
  - The three WebGPU runtime imports still load successfully and the production
    dependency audit reports no known vulnerabilities.
- **Portable Node bootstrap supply-chain hardening:**
  - The bootstrap previously trusted any non-empty archive returned by either
    configured mirror and passed it directly to `ZipFile.extractall`.
  - Node versions are now strict numeric semantic versions, archives are
    checked against the release directory's published SHA-256 list, and every
    ZIP member is verified to remain inside the selected installation folder.
  - Regression tests cover valid downloads, checksum mismatch cleanup, version
    path injection, safe archives, and parent-directory traversal attempts.
- **Remote streaming session and backpressure hardening:**
  - AssemblyAI and Deepgram callbacks now carry a session generation and exact
    client identity, so late reader, error, and close events from a retired
    connection cannot mutate a later recording.
  - Both providers explicitly reserve starting and retiring states. AssemblyAI
    cleans up clients whose connect only partially succeeds, including bounded
    disconnect when connect raises or reports an asynchronous error.
  - Deepgram microphone chunks enter a bounded queue through `put_nowait`; a
    saturated sender fails visibly without blocking PortAudio or silently
    dropping speech.
  - Deepgram stop uses a deterministic sender barrier before the documented
    `Finalize` and `CloseStream` messages. Optional `from_finalize` responses,
    server close, sender drain, and control-send waits are all bounded.
  - Barrier, queue-saturation, partial-connect, and stale-callback regressions
    cover the new lifecycle ordering.
- **Provider, export, and update trust boundaries:**
  - Imported audio now retains its real MIME type across OpenAI, Deepgram,
    ElevenLabs, and Azure requests. Multipart boundaries are randomized and
    field/header injection is rejected.
  - Azure credential-bearing endpoints accept only documented HTTPS Azure host
    suffixes with the expected path shape and reject userinfo, custom ports,
    fragments, queries, and foreign hosts.
  - GitHub release responses are size-bounded, tags use strict numeric SemVer,
    and release links are restricted to this repository. Manual checks promote
    an in-progress startup request so the visible result is not lost.
  - Benchmark CSV exports neutralize spreadsheet formula prefixes in every
    user-controlled cell.
- **Controller, input, and import race hardening:**
  - Clipboard insertion now aborts when modifier release or target focus cannot
    be confirmed; partial `SendInput` failure releases injected keys and never
    replays the paste sequence. Recording cleanup matches only managed filename
    patterns.
  - Imports run in the controller's single inference lane and snapshot managed
    recording bytes plus identity. Conditional state transitions prevent an old
    import from clearing a newer recording, and cleanup errors no longer discard
    successful transcripts.
  - VAD auto-stop is marshaled onto the Qt thread. Background/import history no
    longer changes the foreground Edit target.
  - Failed hotkey unregistration preserves the registered state and blocks an
    unsafe replacement.
- **Persistence and credential transaction hardening:**
  - Persisted booleans use strict JSON parsing, preventing strings such as
    `"false"` from enabling security-sensitive options.
  - One normalized path-lock registry serializes read-modify-write operations
    across history, benchmark, settings, diagnostics, model inventory, last
    recording, and insecure-key store instances.
  - Insecure fallback mode applies only on explicit save. Failed key edits stay
    visible, partial credential success invalidates cached clients, and history
    is trimmed only after settings persistence succeeds.
  - Credential deletion surfaces inaccessible backends and stale plaintext
    cleanup failures instead of reporting false success.
- **Local inference process/session hardening:**
  - faster-whisper and Nemotron stream workers now own immutable generation
    state; timed-out old workers cannot consume or publish into a new stream.
  - Nemotron defers native teardown until retired workers exit. The Node parent
    uses per-process queues, bounded stderr, absolute deadlines, and restarts a
    timed-out or poisoned child.
  - The JS runner serializes stdin requests and validates protocol objects plus
    RIFF/chunk/data/block bounds before typed-array allocation.
  - Long-running model downloads spool diagnostics to a temporary file instead
    of risking deadlock on an unread stderr pipe.
- **Release and offline model workflow hardening:**
  - Manual model imports hash complete content, stage snapshots, repair legacy
    partial directories, publish atomically, and update `refs/main` only after
    success.
  - Release builds install locked Python/JavaScript dependencies and run lint,
    full tests, and dependency audit. Release creation rejects untracked files;
    version updates prevalidate all targets and roll back earlier writes after a
    later failure.
  - ElevenLabs `scribe_v1` was removed from runtime/UI after its 2026-07-09 API
    retirement; legacy settings migrate to `scribe_v2`.
- **AssemblyAI Universal-3.5 Pro correction and migration:**
  - Universal-3.5 Pro exists for both async and realtime transcription under
    the current `universal-3-5-pro` model identifier. The earlier review that
    denied the async model was incorrect and resulted from not verifying the
    newly published AssemblyAI release before changing the integration.
  - Batch and realtime now request Universal-3.5 Pro explicitly. Batch no
    longer appends Universal-2 as a silent fallback, and stored Universal-3 Pro
    selections migrate to the current model.
  - Both paths use the current `keyterms_prompt`; realtime relies on native
    18-language code switching and does not send retired legacy parameters.
- **Consecutive insertion boundaries:**
  - Successful transcript inserts remember the captured target control. A
    later transcript into that same control receives one boundary space while
    punctuation continuations, existing whitespace, different controls, and
    live streaming deltas remain untouched.
  - Queue and immediate-delivery regressions confirm that separation also
    applies when transcriptions finish in different controller paths.
- **General and benchmark UX pass:**
  - General-tab hints now sit 2 px below their field and 10 px before the next
    row. Dynamic model and language notes reserve two lines, keeping every
    later row stationary across engine changes.
  - Vocabulary guidance documents all separators, preserved multi-word
    phrases, and the exact supported/unsupported provider and local-model paths.
    The ambiguous "While transcribing" field is now "New Recording" and every
    choice explicitly describes what happens to the previous job.
  - The Benchmark runner defaults to 820x720, loaded-result actions live beside
    Results, and the UI states that completed/partial results are saved to
    history automatically. New faster-whisper cases record CTranslate2's
    resolved device.
  - The retained July 11 four-run Arc A750 benchmark documents a 32-39% first
    WebGPU-run overhead without warm-up. Warm-up occurs after measured model
    loading and primes inference compilation, pipelines, kernels, and caches.
- **Secure in-app update foundation:**
  - Update/no-update dialogs have explicit contrast-safe normal, hover,
    pressed, disabled, and primary-button colors.
  - Release builds publish a post-build SHA-256 companion. In-app downloads
    require exact repository assets, trusted HTTPS redirects, bounded declared
    size, atomic partial publication, and a matching checksum.
  - Installer launch remains disabled until Windows validates Authenticode and
    its full publisher subject matches an explicit pin. GitHub Verified commits
    are source-history signatures and do not satisfy Windows code signing.
  - Settings prewarm/paint callbacks are now owned timers, eliminating delayed
    calls into already-deleted Qt dialog objects found during focused UI tests.
- **Final dependency audit refresh:**
  - A fresh July 11 audit found newly disclosed advisories in the locked
    `cryptography`, `idna`, `pygments`, and `pytest` versions.
  - The lock now resolves `cryptography` 49.0.0, `idna` 3.18, `pygments`
    2.20.0, and `pytest` 9.0.3. The synchronized Python environment reports no
    known vulnerabilities, and the complete 1,063-test suite remains green.
- **Strict selected-model preload semantics:**
  - Local recordings may begin while the selected model loads, but the worker
    waits for that exact immutable settings snapshot and never substitutes or
    persists a faster-whisper fallback.
  - A second review found and closed a stream/batch lease deadlock, three
    cancellation races, and a preload-completion overlay race. Cancellation and
    completion are generation-scoped, and exact-model isolated runtimes remain
    available when a live stream owns the shared runtime.
- **History audio provenance and retranscription:**
  - New history entries can retain an immutable archive/external source path;
    managed last-recording paths continue to be checked by recording ID so an
    overwritten debug WAV is never associated with an older transcript.
  - History refreshes on tab activation. A selected entry can be reopened on
    Import Audio with its original engine/model preselected or revealed in File
    Explorer when the audio still exists.
- **Benchmark output quality is inspectable:**
  - Every measured run now persists and exports its real transcript. Benchmark
    History uses a structured table, and the Transcripts view shows full text
    plus exact-match/difference status against run 1 for each model/device case.
  - Older benchmark entries remain compatible and clearly show that their
    transcript text was not stored.

## 2026-08-11

- **Reported cancel behavior was not a bug:**
  - The report was "cancelling with the shortcut cancels everything in the
    pipeline". `cancel_current_action` targets only the active recording or,
    when none runs, only `_active_request_token`; `clear_transcription_queue`
    ("Clear queue") is the sole path that cancels every job.
  - What the user actually saw was the documented history-only delivery: a
    transcription that finishes despite a cancel is kept, and the session log
    additionally contained a `Paste canceled because a Ctrl, Alt, Shift, or
    Windows key remained held` insertion failure. Both leave the transcript in
    history but not in the target window, which reads as "canceled".
- **A queued transcript that is produced but never pasted is now reported:**
  - `_insert_background_transcription` inserted with `show_overlay_error=False`
    and logged a failure to the log file only. A failed *transcription* already
    raised a tray notification, so the silent case was the one where the text
    existed and was simply lost — indistinguishable from success.
  - Failures now emit `background_insertion_failed` (tray notification) and,
    when nothing newer owns the overlay, show the Error state with the
    transcript and an Insert action, taking over `_last_transcript` so Copy and
    Insert act on exactly what is displayed.
  - Writing the test surfaced a second defect: the deferred flush runs inside
    `_on_transcription_ready` before the foreground result writes its own
    overlay state, so the Error flashed and was overwritten. The new
    `_foreground_delivery_pending` guard suppresses only the overlay part in
    that gap; the notification always fires.
- **History audio actions moved to the overlay's Recent Transcriptions dialog:**
  - Per-entry Retranscribe... and Show audio file (buttons plus a right-click
    menu) and a Recordings-folder shortcut, so a wrong-language dictation can be
    fixed without opening Settings.
  - `history_audio.py` now owns audio resolution and file-manager reveal for
    both history views, `app_paths.resolve_recordings_dir` owns the
    configured-else-default rule, and `settings_store.apply_engine_model_selection`
    owns the engine-to-model-field mapping that the Settings General tab, audio
    imports, and retranscription all need.
  - The overlay retranscribe dialog exposes only the language on purpose;
    changing engine or model stays with Settings > History, which prefills the
    Import Audio tab. Both paths write a new history entry.

## 2026-08-12

- **Dependency refresh to current latest, verified against the new code:**
  - ctranslate2 4.7.1 -> 4.8.1 (model-load heap overflow), onnxruntime-genai
    0.14.1 -> 0.15.2 (heap overflow, OOB write, use-after-free, arbitrary DLL
    load via JSON injection), plus PySide6 6.11.1, numpy 2.5.2, groq 1.6.0,
    assemblyai 0.64.33, pywin32 312, pyinstaller 6.22.0, pytest 9.1.1,
    Transformers.js 4.2.0.
  - `npm audit` surfaced a separate high-severity advisory that already applied
    to `main`: `sharp < 0.35` inherits four libvips CVEs, and npm could not
    resolve past `@huggingface/transformers`' `^0.34.5`. A `sharp: ^0.35.0`
    entry in `package.json`'s existing `overrides` block fixes it; the audit
    now reports zero vulnerabilities.
  - Ruff 0.16.x was deliberately not adopted: its default rule set grows from
    59 to 413 rules and produced 439 findings against a codebase that is clean
    on 0.15.8. That is a separate triage task, not a dependency bump.
  - Verified on the real Windows platform (not `offscreen`) with the upgraded
    packages: Ruff clean, 1225 tests green, `npm ci` clean, and the ONNX Node
    runtime loads reporting cpu/dml/webgpu.
- **Two test-harness lessons, both self-inflicted:**
  - Two full pytest suites were left running concurrently; both froze. Qt suites
    build real windows on one desktop and must not overlap. Every test run now
    carries a hard `timeout`.
  - The full suite froze twice at ~94% (`test_win_tray_icon.py`, after four
    tests) while other load ran, and passed twice when run exclusively. The file
    alone, and large subsets around it, are green in seconds. Treat this as an
    unexplained intermittent hang under load, not a diagnosed defect; run with
    `-o faulthandler_timeout=...` to capture thread tracebacks if it recurs.
- **`QT_QPA_PLATFORM=offscreen` is not a valid substitute for the documented
  test command**: it makes
  `test_overlay_ui.py::test_overlay_record_button_indicator_stays_centered_in_both_states`
  and
  `test_settings_dialog_general_ux.py::test_bottom_status_does_not_move_the_save_and_close_buttons`
  fail with 1-4 px deltas. Both pass under the normal Windows platform. A report
  of "pre-existing pixel failures" from an offscreen run is an artifact.

- **Desktop side effects in tests are now structurally impossible:**
  - Reported symptom was leftover Explorer windows, some showing an empty
    folder named `recordings` — which reads like a product bug but is a pytest
    `tmp_path` directory of that name.
  - Two autouse fixtures now block `QProcess.startDetached`,
    `QDesktopServices.openUrl`, the `QMessageBox` statics, and the
    `QFileDialog` getters, raising a named error instead of no-opping.
  - The full suite passes with both active, so no current test was leaking:
    they are preventive. The modal-dialog half is the valuable one — an
    unstubbed `QMessageBox.information` does not fail a run, it hangs it
    indefinitely with no output naming the cause, which is expensive to bisect.
  - This also disproves the theory that a modal dialog caused the earlier
    ~94% hang. That hang remains unexplained.
  - The real recordings directory resolved correctly throughout (200 WAV files
    under the configured path); the app's own "Show audio file" and "Recordings
    folder" actions open a window per click by design and must not close it.

## 2026-08-15

- **Retranscribe dialog gained a quick engine/model picker and a resizable window:**
  - The entry's own engine, model, and language stay preselected; all three are
    now changeable, and the pickers are dependent (engine -> models ->
    languages), restoring the entry's model when the user returns to its
    engine.
  - `settings_dialog_helpers.model_choices_for_engine` / `local_model_label`
    now hold the model table that the Settings General/Import tabs used to own
    privately, so every picker labels a model identically.
  - The window is resizable with the two transcript views in a splitter. The
    no-layout-shift guarantee still holds: the status line keeps a fixed
    height and an ignored width policy, verified by rendering progress, a long
    provider error, and a long result at a fixed window size.
- **Ctrl+C in the history views copied only one entry:**
  - Selecting three rows and pressing Ctrl+C produced a single transcript,
    while "Copy selected" produced all three. Both views now install an
    explicit `QKeySequence.Copy` shortcut bound to the same handler.
- **Benchmark tab visuals:**
  - `_BENCHMARK_RESULT_SURFACE_STYLESHEET` was an unscoped property block.
    Qt inherits those into every child, so each header section and the table
    corner button drew its own rounded, bordered box — the reported "ugly
    corners and edges". All rules are now scoped to widget types.
  - The details view drew a second frame inside the tab pane. Its views are
    now `NoFrame` with their content wrapped in a small margin, and the tab bar
    matches the main dialog. Benchmark History and Results share one surface.
  - Verified by rendering the tab to a PNG before and after, not by assertion
    alone.
  - Default settings-dialog width 780 -> 860 px.
- **Overlay jumped back to its corner while dragged during startup:**
  - `_manual_positioned` was set on mouse *release*, so every startup overlay
    update (preload progress, "Model loaded", idle status) repositioned the
    still-"automatic" overlay to its configured corner mid-drag. The drag now
    claims the position on first movement, and repositioning is skipped
    entirely while a drag is active.

## 2026-08-17

- **Model download progress measured a foreign directory (reported as
  "10078/2500 MB, approx. 100%" while the model was still downloading):**
  - `estimate_cached_model_bytes` searched every *candidate* cache layout for a
    model (`models--<repo>` and the flat `local_dir`, in the configured model
    dir and the default cache) and returned the largest. Local ONNX models only
    ever download into the flat `local_dir`, so the largest candidate was not
    the download.
  - On this machine `scripts/convert_granite_nar_q4.py` had pulled the NAR
    repo's fp32 weights with `cache_dir=` — 9.4 GB (a 6.5 GB `fp32/editor
    .onnx_data` and a 2.5 GB `fp32/encoder.onnx_data`) in
    `models--smcleod--ibm-granite-speech-4.1-2b-nar-onnx`. Measured: 10 077 625 970
    bytes, exactly the "10078 MB" on screen. That directory never grows during a
    download, so the percentage was pinned at 100% and the speed tracker never
    saw a delta and stayed on "measuring speed" forever.
  - Fixed by introducing `download_destination_dir` as the single source of
    truth for where a download lands, resolving local ONNX models through the
    new `webgpu_download_destination` that `download_webgpu_model_snapshot`
    itself now uses for its `local_dir`. A parametrized test asserts the two
    agree for every local ONNX model so they cannot drift.
  - The same defect was latent for faster-whisper: with a configured model dir,
    a larger copy in the *default* cache would have been reported as progress.
    The destination is now a single directory rather than a `max()` over roots.
  - Symlinked snapshot entries are now skipped when summing. `stat()` follows a
    symlink into the blob that was already counted, which would report 100% at
    half a download on any platform where the hub links instead of copies.
  - Measured sizes corrected the estimates: Plus 4100 -> 4065 MB, NAR
    2500 -> 2522 MB (base 2B's 1843 MB was already exact).
  - Not a bug: a model that is already complete on disk jumps straight to
    ~100%. `granite-speech-4.1-2b` and Plus were fully cached from earlier
    sessions, which is why re-queueing them finished instantly.

- **Granite Speech 4.1 2B Plus had never run end-to-end and was unusable:**
  - `_GRANITE_4_1_AR_INT8_REQUIRED_FILES` was copied from the NAR list and
    demanded `preprocessor_config.json`. The Plus repo does not ship that file;
    it ships `processor_config.json` with the same mel parameters nested under
    `audio_processor`. With 4.0 GB correctly downloaded,
    `resolve_cached_webgpu_model_path` returned `None`, Plus never appeared in
    `find_cached_webgpu_models()`, and selecting it raised "is not cached
    locally. Disable Offline mode or download it first."
  - The failure was self-perpetuating online: the re-download's allow-pattern
    for a file that does not exist matches nothing, so the same check fails
    again and raises "no complete int8 ONNX snapshot was found".
  - `webgpu_asr_runner.mjs` carried the same assumption independently in
    `loadGranite41ArRuntime`, so fixing only the Python gate would have moved
    the failure to an ENOENT in the runner. `Granite41AudioFrontend` already
    accepted both config shapes, so only the filename lookup needed to tolerate
    both (`readGranite41AudioConfig`).
  - After the fix, verified through the real `LocalOnnxWebGpuTranscriber`:
    loads in 15.6 s and returns the reference transcript verbatim.
  - Same lesson as the NAR CTC bug: "the model is shipped" is not "the path is
    verified". Neither variant had a benchmark entry.
- **Plus paid a doomed WebGPU attempt on every dictation:**
  - Plus shares NAR's conformer encoder and fails on the identical
    `/encoder/layers.0/attn/Einsum` node, but only at *inference* — the WebGPU
    session creates successfully, so the load-time probe cannot reject it.
    `_should_restart_after_cpu_fallback` then tore the runtime down after each
    CPU fallback, so the next dictation repeated the whole cycle: measured 75 s
    (EN) and 110 s (DE) wall clock versus 13.6 s for the same clip under an
    explicit CPU policy. Plus joins NAR in `LOCAL_ONNX_AUTO_CPU_MODELS`.
- **Measured model comparison (Ryzen 5 7600X + Arc A750, 16.9 s EN / 13.4 s DE):**

  | model | device | RTF | English | German |
  | --- | --- | --- | --- | --- |
  | `granite-speech-4.1-2b` (q4) | WebGPU | 0.28 | verbatim | best |
  | `granite-speech-4.1-2b-nar` (INT8) | CPU | 0.49 | verbatim | degraded |
  | `granite-speech-4.1-2b-plus` (INT8) | CPU | 0.81 | verbatim | mid |

  The base 2B q4 is both the fastest and the most accurate because it is the
  only one of the three that reaches the GPU; precision is not the lever here.
  NAR corrupts ordinary German words (`geschrenen`, `auchmllaute`, `korkt`)
  that the other two get right.
- **`samples/benchmark_sample.wav` cannot validate transcripts:** it is 2.09 s
  of synthetic sine tones from `scripts/generate_sample_audio.py`, and the
  working base 2B "transcribes" it as *"the city is the capital of the province
  of the same name."* Benchmark timings from it are meaningful; its stored
  transcripts are pure hallucination and must never be read as accuracy.
- **Streaming review: four text-loss and lifecycle defects.**
  - *An empty rolling window wiped the whole transcript.*
    `append_only_stream_partial_candidate("...", "")` returns `""`. At
    `_stream_worker`'s fast finalization the trailing window is merged into the
    accumulated text, so a last window that decoded to nothing (trailing
    silence) produced an **empty final transcript for the entire dictation**.
    The same call during partials wiped `merged_text` mid-session.
  - *A mistranscribed window-boundary word discarded everything before it.*
    `_suffix_prefix_overlap_len` anchors every candidate alignment at the
    window's first word, and the 8 s window boundary routinely cuts a word in
    half. When that fragment came back wrong no alignment matched, the fallback
    returned the window alone, and the accumulated text was gone.
  - Both are fixed by `merge_rolling_window_transcript`, used only by the
    rolling-window paths: an unalignable window is appended, never substituted,
    and an empty one keeps the accumulated text. The revision semantics of
    `append_only_stream_partial_candidate` are unchanged for providers that
    genuinely send full-text revisions, and its existing tests still pin them.
  - *Losing the committed prefix froze insertion permanently.* Once the
    candidate no longer contained `committed_text`,
    `compute_stream_locked_prefix` returned the committed text unchanged for
    every subsequent partial, so nothing more was ever inserted while the
    overlay still finished with `Done`. `StreamingTextState` now joins a
    contradicting candidate onto the committed text instead.
  - *A dying stream runtime discarded the partial transcript*, though
    `_abort_streaming_session` deliberately keeps it. Both paths now read
    `_current_streaming_partial_text()`.
  - *Shutdown froze the UI mid-dictation*: `shutdown()` runs on the Qt thread
    and called `stop_stream()`, which joins the worker with no timeout through
    a final transcription whose result it then throws away. It aborts now.
  - *A result was delivered under the wrong mode.* `_on_transcription_ready`
    read `_active_session_mode`, which a stream runtime failure resets to
    `batch` without retiring the in-flight finalize job; the batch delivery
    then pasted the whole transcript again on top of the streamed text. It
    reads `job.mode`.
  - Reviewed and found clean (recorded so it is not re-reviewed): the
    PortAudio-callback non-blocking invariant for all four providers,
    generation scoping, Nemotron abort/close lifecycle, the Deepgram stop
    sequence, AssemblyAI `turn_order` keying, and the append-only guarantee.
  - Known and deliberately not changed: live partials run the full blocking
    clipboard paste on the Qt thread, so a modifier key held longer than 1.5 s
    aborts the session instead of skipping one delta; remote stream start
    blocks the Qt thread on the network handshake; and a stream finalize queues
    behind unrelated batch jobs on the single-worker executor.
- **Adversarial review of the same day's fixes — three of them were wrong.**
  Two Opus reviewers were pointed at the three commits with instructions to
  break them. Both produced executable proof; the streaming commit did not
  survive and was corrected before pushing.
  - *The rolling-window append fallback was a worse bug than the one it fixed.*
    A silent microphone makes faster-whisper emit a fresh hallucination on
    every 0.35 s partial, and none of them can ever align, so appending grew
    the transcript without bound — measured 79 words after 10 s of silence,
    896 after 120 s, for 8 words of real speech — and finalization *pasted*
    330 of them into the user's document. The old code lost the transcript;
    this typed junk into whatever had focus. Reverted to replacing.
  - What survives, and is strictly better than the baseline: an empty window no
    longer wipes anything, and the overlap search now re-anchors up to three
    words into the window. The reviewer's own 20-word rolling simulation with a
    garbled boundary went from 31 words (15 duplicated) to the exact 20-word
    ground truth.
  - *The committed-prefix join re-pasted whole dictations.* It does unfreeze
    insertion, but an AssemblyAI turn revision inside the already-pasted region
    made it re-emit everything: 86 pasted words for a 48-word truth, scaling
    with session length. Reverted; the freeze is documented as the lesser evil
    and the real fix (gate windows on audio energy) is recorded in AGENTS.md.
  - *Reading `job.mode` instead of `_active_session_mode` was inert.* Every
    writer of `_active_session_mode = "batch"` also resets the streaming text
    state, so `committed_text` is already empty and the delivery is identical;
    it only relabelled history and suppressed the completion beep. Reverted,
    along with the AGENTS.md bullet that asserted it prevented a double paste.
  - *Partial preservation could write two history entries.* AssemblyAI and
    Deepgram record a socket error and still return text from `stop_stream()`,
    so the failure path and the finalize both stored the dictation. Guarded
    with `_has_pending_streaming_job()`.
  - *Measuring only the download destination regressed the user's own model.*
    Cohere is cached in the legacy `models--<repo>` layout, which is still
    resolved and loaded, so its preload bar dropped from 100% to 0%.
    `estimate_cached_model_bytes` now falls back to the largest existing layout
    while the destination does not exist yet.
  - Estimates corrected again from Hub-authoritative listings rather than the
    local directory: NAR 2522 -> 2490 MB (the measured dir held a 31.5 MB
    orphan `.incomplete`), and the pre-existing `large-v3-turbo` 809 -> 1622 MB,
    whose bar had been reading 100% at half a download.
  - The new allow-pattern guard was vacuous — `int8/encoder.onnx_data` was
    being checked against `int8/*.onnx`, so it passed even with
    `int8/*.onnx_data` removed. It now uses `fnmatch` over every layout, which
    is the check that would have caught the original Plus bug.
  - The Settings note still said "NAR uses CPU by default" for Plus; the
    transcriber's own status text was already model-agnostic.
  - Lesson: a fix in a merge/reconciliation path needs a simulation over long
    realistic input, not just unit assertions on two-line examples. Every
    defect above passed the full test suite.
- **Re-verification round: the corrections themselves had two regressions.**
  A third adversarial pass over `b9ba9ce..HEAD` confirmed the streaming-merge
  work (re-anchoring, bounded silence, the reverted join) holds under a
  600-trial fuzz and a 1005-partial silence run, but found two defects the
  correction commit introduced:
  - *The partial-preservation guard also gated the teardown.* Wrapping
    `_teardown_active_stream_runtime` in `not _has_pending_streaming_job()`
    abandoned a live capture, its transcriber and its runtime lease, so the
    microphone kept recording after the overlay said Error and the leaked lease
    defeated `_pending_transcriber_cache_reset`. Only the history write is
    conditional now.
  - *The 0%-preload fallback reintroduced the original download bug.* Falling
    back to `max(_model_cache_dirs)` when the destination is absent let the
    9.4 GB fp32 conversion copy pose as NAR's progress again — the same
    `10078/2490 MB, 100%` string, and it violated the rule this same series had
    just written into `AGENTS.md`. The fallback now requires a *complete,
    loadable* snapshot (`_complete_cached_model_root`), which the fp32 copy can
    never satisfy because it carries no `int8/*` files, and which an in-flight
    download cannot satisfy either, so it correctly starts at 0%.
  - Lesson, again: the fix for a bug in a fallback path needs a fixture with
    *both* conditions true. The two tests written for the fallback each covered
    one branch (destination absent, or foreign copy present) and neither
    covered the combination that actually reproduces the bug.
  - Fuzz evidence worth keeping: over 600 randomized rolling-window trials with
    1-4-word garbles, the re-anchoring merge lost 4158 truth words against the
    baseline's 23581, and where it did worse than baseline (80/600 trials) the
    maximum delta was 3 words, all of them retained garble tokens rather than
    truncated speech. Through the real stream worker, 1005 hallucinated silence
    partials produced at most 8 words.
  - Known and accepted, unchanged from baseline: a finalize that raises or
    returns empty after a runtime failure still loses the partial, and one
    unalignable window still freezes live insertion for the session. Both wait
    on gating streaming windows by audio energy.
- **The ONNX execution device is now selectable for daily dictation:** the
  Benchmark tab has offered Auto/GPU/CPU/DirectML/WebGPU targets all along, but
  `factory.py` never passed a device to `LocalOnnxWebGpuTranscriber`, so real
  dictation always ran on `auto` and a benchmark result could not be acted on.
  `local_onnx_device` (schema 23) closes that, using the same wording as the
  benchmark choices. It belongs in both the transcriber cache key and the
  preload key — unlike the language, the device is baked into the loaded
  runtime — and the row stays permanently visible so switching to
  faster-whisper or a remote engine cannot shift the fields under it.
- **Added NVIDIA Parakeet TDT 0.6B v3 and Canary 1B v2 through `onnx-asr`.**
  - Measured through the app's own transcriber on a Ryzen 5 7600X, CPU only:
    Parakeet **670.6 MB, RTF 0.046 EN / 0.043 DE**; Canary **1029.3 MB, RTF
    0.134 / 0.135**. Parakeet is about ten times faster than Granite NAR (0.49)
    and six times faster than Granite 2B *on the GPU* (0.28) — a 17 s dictation
    comes back in 0.78 s with no GPU involved at all.
  - The graft is unusually light: `onnx-asr[cpu,hub]` resolves the same
    `onnxruntime` 1.28.0 that `onnxruntime-genai` already required, so no new
    native runtime enters the app. Download, cache detection, progress and
    deletion all reuse the existing `_OnnxModelLayout` machinery; only
    inference is new code.
  - **DirectML was measured and rejected.** It is genuinely the fastest
    (Parakeet EN RTF 0.022 vs 0.043) but `onnxruntime-directml` installs beside
    `onnxruntime` without pip noticing — `pip check` reports no broken
    requirements — while overwriting 620 of 625 shared files. `import
    onnxruntime` then reports 1.24.4 and `onnxruntime-genai` dies with "The
    requested API version [26] is not available" plus a DLL init failure. So it
    would silently trade a 1.9x speedup for the entire Nemotron engine.
    `onnxruntime-webgpu==1.27.0` coexists but is slower than CPU here.
  - **Canary's default silently translates.** With no explicit language,
    onnx-asr's hardcoded `<|en|>` made it return *"The automatic speaker
    recognition wandels spoken language reliably into written text"* for German
    audio. It is now in `LOCAL_EXPLICIT_LANGUAGE_MODELS` and can never select
    Auto. Parakeet is the opposite — it ignores the language argument entirely,
    so it exposes only Auto and sends none.
  - The German gate clip turned out to be a weak discriminator: Parakeet,
    Canary and faster-whisper large-v3 all mangle its three isolated umlaut
    showcase words identically, so that failure is the TTS clip, not the
    models. Everything diagnostic — noun capitalisation, `ä`/`ö`/`ü` inside
    real words, `ß` in "Straße", sentence punctuation — is correct in both.
    A real dictated German sample is still needed to rank German accuracy.
  - Canary is kept despite being 3x slower because published FLEURS-de favours
    it (3.43 vs Parakeet's 4.16) and our clip cannot separate them; it is the
    accuracy option, Parakeet the speed option.
- **Adversarial review of the onnx-asr work found four defects, all mine.**
  - *Benchmarking either new model was impossible.* `LOCAL_MODEL_RUNTIME` gained
    the value `"onnx-asr"`, but `run_benchmark_cases` dispatches on that dict
    and only knew three runtimes, so both models hit the `else: raise` with
    "Benchmark runtime ... is unknown. Restart the app..." — advice that could
    never help — and the branch added inside `_run_onnx_case` was unreachable
    dead code. A test now asserts every `LOCAL_MODEL_RUNTIME` value is
    dispatchable.
  - *The benchmark's `"de"` language default would have made Canary translate*
    an English sample and store the German result as the benchmark transcript.
    It now takes the first mode the model itself declares.
  - *The new ONNX Device picker was enabled for Nemotron but the factory never
    passed it a device* — the exact bug the picker was written to fix, one
    branch above the one it fixed, and a violation of the rule the same commit
    added to AGENTS.md. `config.nemotron_provider_order` is now the shared
    mapping for the factory and the benchmark.
  - *Canary's `auto -> de` substitution was silent.* Closing the "no language"
    hole only moved it: a wrong language is equally destructive because the
    model translates into it. Retranscribing an English history entry (recorded
    with the default `auto`) as Canary produced German prose saved as a new
    entry, and the Language hint underneath still read "Granite supports Auto".
    The substitution is now logged, the retranscribe dialog warns and names the
    dropped language, and the constraint note is per-model.
  - Lesson: adding a value to a lookup table is only half the change — every
    dispatcher keyed on that table has to learn it, and a UI that offers a
    setting has to be traced to the code that consumes it.

## 2026-08-18

- **Two independent model downloaders were merged into one slot.** The
  controller's preload path and the Local tab's queue each spawned their own
  worker process against the same Hugging Face cache. Reported symptoms, all
  from one sitting: an uncached model selected and saved downloaded invisibly
  (the Local tab showed no download); starting the same model from the Local
  tab then sat at 0% because progress is directory growth and the other process
  owned the directory; and switching model killed the preload download *and*
  ran `cleanup_incomplete_model_download`, so a multi-gigabyte download
  restarted from ~100 MB.
  `model_download_coordinator` is now the single slot. A second caller waits
  rather than racing, a caller waiting for the *same* model gets
  `ACQUIRE_JOINED` and skips its own download entirely, and explicit user
  requests register interest while still queued so the implicit path stops
  deleting the partial files they are about to resume from. The remote work had
  already made a controller download visible in the model list; the progress
  bar now follows it too, so the two paths are indistinguishable to the user.
- **Error messages could not be selected or copied.** Qt gives a `QMessageBox`
  only `LinksAccessibleByMouse`, so every error dialog in the app could be
  captured only by retyping it or taking a screenshot. Most of the app's boxes
  come from the `QMessageBox.critical`/`warning`/`information`/`question`
  convenience statics, which construct and show the box in one call, so no
  call-site change can configure them; one application-wide event filter that
  marks each box selectable as it is shown covers all of them, plus any box Qt
  raises itself, with no call-site or test churn. Inline status labels in the
  Settings, benchmark, history, remote, retranscribe and transcript-edit
  surfaces are marked selectable too. Verified that a 216-character provider
  error is wrapped and kept whole rather than elided. The overlay's detail
  label already had the flags, and a probe confirmed a drag over it selects
  text rather than moving the window.
- **A registration audit now guards the model tables.** Two defects in this
  session came from a model being added to some tables but not all: Granite
  Plus demanded a file its repo does not ship (invisible and unusable), and the
  onnx-asr models introduced a `LOCAL_MODEL_RUNTIME` value the benchmark
  dispatcher did not know (benchmarking them always failed).
  `tests/test_model_registration.py` parametrizes over `VALID_MODEL_SIZES` and
  fails if a model is missing from the repo map, the runtime map, the label
  table, the size estimates or the language modes, and over
  `LOCAL_ONNX_MODEL_SIZES` for a layout and a download destination.
- The download coordinator is exercised by a 60-thread concurrency test with
  mixed explicit/implicit callers, random failures and random cancels; it
  asserts peak concurrency of exactly 1, no deadlock, no dangling slot and no
  leaked explicit interest. An ad-hoc 200-thread run behaved identically.
- **Adversarial review of the download/selectable work found 14 issues; the
  premise of the coordinator did not hold.**
  - *Three transcriber load paths downloaded outside the slot.*
    `_ensure_snapshot` (Cohere/Granite), Nemotron's loader and the onnx-asr
    loader all fetched in-process on a cache miss. Worse, with
    `keep_onnx_model_loaded` off the Cohere/Granite family never preloads, so
    that uncoordinated path was the *only* one — the original triple failure
    was fully reachable for exactly the family it was reported on. All three now
    go through `run_coordinated_download`.
  - *The progress bar never followed a controller download.* The branch added
    for it was unreachable: `_poll_preload_download_state` refreshed only the
    list, and the progress timer starts solely on this tab's own queue paths.
  - *A queue entry published itself as active before `acquire()` returned*, so
    while queued behind another download the bar measured a directory nothing
    was writing to and read 0% forever — the exact symptom being fixed. It now
    publishes after acquiring and says "Waiting for the current download".
  - *The Canary benchmark-language fix was a no-op*: "the model's first declared
    mode" is `de` for Canary. Defaulting cannot be right when the sample's
    language is unknown, so the benchmark now refuses without an explicit one.
  - *Two of the three new guard suites were vacuous.* The runtime-dispatch guard
    compared the table against a hardcoded copy of itself, and nothing tested
    the coordinator wiring or the filter installation — reverting either fix
    left the suites green. Both are now driven through the real call sites, and
    each was checked by reverting the fix in a scratch tree and confirming a
    failure.
  - Also fixed: explicit interest is registered at enqueue so a queued model
    keeps its partials; `ACQUIRE_JOINED` is idempotent so several waiters on the
    same finished model all skip their download; selectable flags are ORed so
    update-dialog links keep working; the whole filter body is guarded since an
    exception in an event filter escapes `show()`; the unused listener plumbing
    is gone; a mismatched release now logs instead of silently wedging the slot;
    and the Canary warning no longer clips when the dialog is narrowed.
- **Re-verification round: three release blockers, and four regressions from the
  previous round's own fixes.**
  - *The default engine still bypassed the slot.* `WhisperModel(...)` downloads
    inside its own constructor through `huggingface_hub`, so no grep of this
    repo reveals it and the headline "every download goes through the
    coordinator" was false for the engine most users run. `_ensure_model` now
    fetches through the slot first.
  - *A hotkey press could freeze the UI forever.* Nemotron's `start_stream`
    loaded the model on the Qt thread; once that load could queue behind an
    unrelated download, the freeze became unbounded with no progress and no
    cancel. The worker loads instead, and buffered audio means nothing is lost.
  - *The app could outlive its own exit downloading gigabytes.* No transcriber
    path passed a cancel check, and the shutdown sequence releases the slot
    (dialog first) before the controller stops — so a waiter woke up and started
    a fresh download on a non-daemon executor thread that the interpreter joins
    at exit. `request_download_shutdown` is now connected to `aboutToQuit`
    ahead of both teardowns, and `acquire()` refuses to wait once it is set.
  - Regressions from the previous fixes, all mine: publishing the active entry
    only after `acquire()` made a queued model invisible so Download queued it
    twice; the progress bar could never hide again because the hide branch was
    gated on a value tab re-entry resets; the loop-top break leaked enqueue-time
    interest, which then blocked partial cleanup for the process lifetime *and*
    stranded the entry so the model could never be downloaded again that
    session; and the new "Waiting for the current download" line was overwritten
    two lines later by the progress refresh.
  - Four of seven fixes had shipped with no coverage at all. Each new guard was
    checked by reverting its fix in a scratch tree and confirming a failure.
  - Recorded as a known limitation: the lock is process-wide, so the
    out-of-process benchmark worker and `scripts/download_model.py` can still
    write the same cache directory. Both are deliberate developer actions.
- **Round 3: four more defects, three of them introduced by round 2's fixes.**
  - *Cancelling a queued download stranded its entry for the session.* The
    cancel branch returned before the `finally` that clears
    `_local_model_download_claimed`, so the tab showed the model as downloading
    forever and silently refused to queue it again. One `try/finally` now covers
    every exit, and releases the enqueue-time interest when the slot was never
    held. The precondition became far more common in the same commit, because
    the new faster-whisper pre-fetch takes the slot too.
  - *The progress bar measured a model that was only queued.* The snapshot folds
    a claimed entry in for the list and the duplicate check, and the bar was
    reading that same field — inventing a percentage from another model's
    directory growth, and the 500 ms timer overwrote the accurate "Waiting for
    the current download" line with it. The bar now reads
    `_local_model_download_active` only.
  - *faster-whisper still bypassed the slot with a custom Model Dir.* The gate
    used `find_cached_models`, which also accepts the default cache and a flat
    layout, so it answered "cached" for a model `WhisperModel` would still
    download into the custom dir. It now gates on
    `download_destination_dir` + `_has_valid_model_snapshot`, i.e. exactly the
    directory the constructor resolves.
  - *An exception in the download queue wedged the tab permanently.* The worker
    body had no `try/finally`: interest stayed registered (blocking partial
    cleanup for the process lifetime), `_worker_running` stayed True, and the
    Refresh/Delete/Model-Dir controls stayed disabled with no way back.
  - Also: `_hide_local_model_download_progress` asked the widget whether it was
    visible, and Qt answers False for a child of a hidden dialog — this dialog
    persists hidden for the app lifetime, so a download ending while Settings
    was closed never cleared its bar. It tracks the state itself now.
  - Known and accepted: the coordinator is process-wide, so the out-of-process
    benchmark worker and `scripts/download_model.py` can still write the same
    cache directory; `ModelDownloadCanceled` surfaces as a transcription error
    rather than a clean cancel; and the transcriber's own pre-fetch is not
    reported by `preload_downloading_model()`.
- **Round 4 verification (run by hand after the reviewer hit its usage limit).**
  The reviewer died before delivering findings, so its checklist was executed
  directly. All five round-3 fixes verified by reproduction, plus:
  - The narrowed faster-whisper gate agrees with `find_cached_models` on all
    seven models against the real cache, so it does not re-download anything
    already present; with a custom Model Dir it correctly refuses to skip the
    slot, and it correctly recognises an imported `models--<repo>` snapshot
    inside that dir.
  - Explicit-interest refcounting survives over-drops: the counter clamps at
    zero and a later register still takes effect, so the new `finally` cannot
    push another caller's claim negative.
  - Interest returns to zero on every exit of
    `_download_local_model_in_subprocess` — success, worker failure, worker
    exception, cancel-while-queued and joined — with the claim and the slot
    cleared each time.
  - **One of the new guards was vacuous**: the faster-whisper wiring test
    patched `_has_valid_model_snapshot`, so reverting the gate to
    `find_cached_models` left it green. Replaced with two tests that assert the
    behaviour instead — an empty custom Model Dir still takes the slot, and a
    model already in that dir is not refetched — and both were confirmed to
    fail against the reverted gate.
  - The two remaining uncovered fixes (the bar never measuring a merely claimed
    model; the bar hiding while Settings is closed) now have tests, each
    verified against a revert.
- **Round 5 (release-readiness): verdict releasable, with four small fixes.**
  - *The "Downloaded X" / "Download failed: reason" line was wiped a second
    after it appeared.* `_on_local_model_download_finished` hid the bar without
    clearing the shown-flag, so the Local tab's 1 Hz watchdog then ran the full
    hide body — including blanking the label — exactly when the user was
    watching. One line.
  - *The General tab told the user the four Granite models have no automatic
    language detection while the combo beside it offered Auto.* The round-2
    rewrite moved that falsehood rather than removing it: Cohere and Canary have
    their own branches, so only Granite reaches the fall-through. Worse, the
    guard added with it asserted only that the word "Granite" was absent, which
    cannot detect a wrong claim. Replaced with a test that compares every
    model's hint against its actual picker contents, verified against a revert.
  - The Remote tab's connection-test and per-provider "Last test" labels — where
    a 401, SSL or proxy error actually lands — had been missed by the selectable
    sweep, so the AGENTS.md claim about inline error labels was false for them.
  - `acquire()` returned explicit interest it had never registered: the
    increment was guarded by `interest_already_registered`, both decrements only
    by `explicit`, so the production call path went net −2 on the joined and
    cancelled branches. Latent (the counter clamps at zero) but it disarmed the
    partial-file protection early.
  - Two pre-existing bugs the round surfaced were fixed too: Parakeet and Canary
    were never preloaded although the overlay announced "Model loaded" (the
    isinstance tuple omitted their class; it now asks for `preload_model`), and
    deleting a model kept its name in the session's "completed" set, so the row
    still read "Downloaded" and re-downloading was refused until restart.
  - The intermittently red `test_delete_selected_cached_model_updates_feedback`
    was waiting 3 s for an out-of-process inventory scan; raised to 15 s.
  - Reviewer measurements worth keeping: the selectable-text filter costs
    ~0.74 us per dispatched event (~0.07 % CPU at 1000 events/s), and
    `estimate_cached_model_bytes` takes 1.0-8.3 ms across all 14 cached models,
    so the 1 Hz progress timer is not a concern.

## 2026-08-19

- **The fallback hotkey could never fire, and it overwrote the user's choice.**
  Reported as "Claude Code stole my hotkey and afterwards recording did not
  start". Both halves reproduced:
  - `RegisterHotKey(Ctrl+Alt+Space)` really does fail on this machine with
    error 1409 (`ERROR_HOTKEY_ALREADY_REGISTERED`) while a terminal holds it.
  - The app then fell back to `FALLBACK_HOTKEY = "Ctrl+Win+LShift"`, whose key
    is itself a modifier. `RegisterHotKey` matches the modifier state exactly,
    and pressing LShift necessarily raises the SHIFT bit, so the registered
    `Ctrl+Win`+`VK_LSHIFT` can never match the actual `Ctrl+Win+Shift`
    keystroke. Proven by registering `Ctrl+Win`+`VK_LSHIFT` and
    `Ctrl+Win+Shift`+`VK_LSHIFT` simultaneously — Windows accepts them as two
    different hotkeys. Registration *succeeded*, so nothing was reported and
    the app claimed a working hotkey that silently did nothing. `config.py`'s
    own comment three lines above already said the key must not be a modifier.
  - Worse, the fallback was **persisted** into settings, so the temporary
    condition became permanent: after the other program closed, the app had
    already forgotten the user's preference.
  - Fixed at the root: `parse_hotkey` rejects a modifier as the key (which also
    prevents configuring one in Settings), `FALLBACK_HOTKEYS` is a chain of
    real-key combinations tried in order, the preference is never overwritten,
    and a reclaim timer takes the preferred hotkey back once it is free.
    Verified against the live Win32 API which combinations are actually
    available here: `Ctrl+Alt+Space` and `Ctrl+Win+Space` are taken (the latter
    by Windows itself for language switching), `Ctrl+Alt+F9`,
    `Ctrl+Shift+Space` and `Ctrl+Alt+D` are free.
- **The overlay clipped its own hotkey notice.** Compact states pinned the
  detail area to 42 px while that notice needs 48 px, so the text the user most
  needed to read was the text they could not see. Compact now grows to fit up
  to a bounded cap and adds only the overflow to the window, leaving the
  ordinary short idle overlay at exactly its previous size.

## 2026-08-26

- **Every settings save threw the loaded model away.** Reported as "I only
  changed something small and it reloaded the model". Confirmed at the source
  rather than guessed: `reload_settings` reset the transcriber cache
  unconditionally and `on_settings_changed` then preloaded unconditionally, so
  overlay opacity, a hotkey, a beep tone or the history limit each closed a
  multi-gigabyte local runtime and loaded the identical one again. The
  language-mode exemption fixed earlier was one instance of this; the general
  rule is now `_transcriber_identity(settings)` — the single description of
  what `create_transcriber` bakes in — with the reset and the preload both
  conditional on it.
  Two things the unconditional reset had been hiding:
  - **Three constructor arguments were missing from the cache key**
    (`custom_vocabulary`, `silence_gate_enabled`, `silence_gate_threshold`).
    Harmless only because the cache was discarded on every save anyway;
    making the reset conditional without adding them would have kept a runtime
    with the previous biasing prompt or silence gate. This is the general
    hazard when removing a blunt invalidation: it was masking the precise one.
  - **A replaced API key is invisible in `AppSettings`.** `has_*_key` flips
    only on add/remove, so overwriting a key with a different value leaves the
    settings snapshot byte-identical. Needed its own signal
    (`provider_keys_changed`) rather than a settings comparison.
  A test-authoring trap worth remembering: the first parametrized case for
  `keep_onnx_model_loaded` passed `True`, which is already the default, so it
  changed nothing and the test would have passed against a broken
  implementation. Both parametrized tests now assert up front that the
  parameter really is a change.
- **The remote stream finalize lane could paste a later dictation first.** Its
  own worker exists so that stopping a remote dictation does not queue behind
  unrelated local model loading. The cost, found while answering a question
  about it rather than from a report: everything else runs on one shared FIFO
  worker, so delivery order equals recording order, and a foreground result
  additionally flushes older deferred results before pasting its own — but
  neither protects against a result that does not exist yet. A fast remote
  finalize can finish while an older local transcription is still running.
  Reaching it needs an engine switch between two dictations while the first is
  still transcribing, so it is narrow, but it is not theoretical. The fix keeps
  the fast lane only while no older job is pending; otherwise the finalize
  joins the shared queue, exactly as before the lane existed.
- **A repository sweep, after being asked for "a serious list, or fix it".**
  What it found, in descending order of how badly the docs or the gate had
  drifted from the code:
  - **Ruff had no configuration at all**, so the CI gate checked pyflakes plus a
    few pycodestyle errors and nothing else. With an explicit rule set it found,
    among 247 findings, three that were real: the Import Audio elapsed counter
    measured wall-clock time (a DST or NTP correction would jump or reverse it),
    three `zip()` calls silently truncated on a length mismatch they in fact
    cannot have, and a test bound loop variables through closures. This is the
    concrete case for writing the rule set out instead of inheriting defaults.
  - **`distil-large-v3.5` was listed at 756 MB; its `model.bin` is 1513 MB.**
    Because the download percentage is derived from that table, the bar read
    "approx. 100%" halfway through and then kept counting. Every entry is now
    measured against the repository with the download allow-patterns applied;
    `medium`, `tiny`, `base` and `large-v3` were off by 4-9% as well, and the
    same wrong numbers appeared in four documents.
  - **The docs said Parakeet was "not implemented"** in `models.md` 200 lines
    below a table listing it as the fastest local model, in the README's
    document index, and as a "Status" line in its own evaluation note. All three
    were written before the onnx-asr engine existed and were only ever true of
    the *NeMo* path.
  - **The benchmark could not measure a setting the General tab offers.**
    Nemotron takes an ONNX device policy in daily use, but the benchmark
    expanded device targets only for the `onnx-webgpu` runtime, so "All explicit
    targets" ran it once on `auto`.
  - **Canary + language "Auto" failed only when its turn came.** The runner
    refuses that combination for a good reason (it would translate instead of
    transcribe), but with several models selected the whole run finished before
    the user could see why one of them had failed. Reported from a real
    benchmark run on another machine, and reproduced from the code alone.
- **A credential change must not unload a local model.** The provider-key signal
  added earlier that day invalidated the cached runtime unconditionally, so
  saving an OpenAI key threw away a multi-gigabyte faster-whisper model that
  reads no API key at all. Caught by the user asking why that would ever be
  necessary. The signal now carries the affected provider names and the
  invalidation is scoped to the engine that is actually loaded. Worth
  remembering as a pattern: a blunt invalidation looks harmless while the code
  around it is equally blunt, and only becomes visible once the surrounding
  logic gets precise.
- **Download parallelism was measured rather than argued.** The undocumented
  `max_workers=2` for ONNX snapshots looked like a throttle worth raising. It is
  not: every one of these models is one dominant weight file (Parakeet 652 of
  671 MB), so file-level parallelism has nothing to distribute. Four runs on a
  ~70 Mbit/s line, ABBA-ordered against CDN warming: 2 workers 76.7/77.6 s, 8
  workers 76.6/76.4 s. The value stays at 2, now with the measurement written
  next to it so it is not re-litigated.
- **Cancel did nothing for three of the four local engines.** Reported from a
  real session: an accidentally selected Canary run kept a CPU core at ~50 %
  after Cancel, its model stayed in memory, and one transcription sat in the
  queue forever. Confirmed at the source -- only faster-whisper ever polled
  `set_cancel_check` during compute; onnx-asr, Nemotron and the Cohere/Granite
  Node runtime installed the hook and never read it. The consequences went
  further than the one job: the stuck run holds the single `max_workers=1`
  worker *and* the shared runtime lease, so a preload started afterwards blocks
  on that lease, the overlay reports "still loading" for a model that is
  loaded, and each later dictation quietly builds its own isolated Node
  runtime. Two of the three follow-up symptoms the user reported in the same
  message were this one bug seen from a different angle.
  - onnx-asr was the interesting case, because `recognize()` is a single
    blocking call. ONNX Runtime does support aborting a run in flight --
    `RunOptions.terminate` set from another thread -- but onnx-asr never lets a
    caller supply RunOptions. Measured before building anything: with the
    model's sessions wrapped, a terminate set 1.0 s into a 4.6 s encoder pass
    aborted it in 1.01 s, raising a generic `Fail`, and the *same session was
    fully usable afterwards*. That last measurement is what made the design
    viable -- otherwise a cancel would cost a full model reload.
  - The end-to-end numbers on the real models: Canary 0.67 s to cancel against
    a 4.46 s run, Parakeet 0.66 s against 3.21 s, and both transcribed
    correctly immediately afterwards.
  - Three traps, each found by a test rather than by reading: `TranscriptionCanceled`
    is not a `TranscriptionError`, so the two engines whose `transcribe_batch`
    wrapped `except Exception` relabelled the cancel as a failure; the pre-run
    check has to sit before the *model load*, not only before the run, or a job
    cancelled while queued still pulls gigabytes into memory; and the first
    version of the pre-run test was vacuous, because a second check further
    down kept it passing after the first was removed.
- **"Downloading ... approx. 100%" for a model that was already on disk.** The
  same message also invited recording during what was actually a model load.
  A preload does two things -- fetch, then load -- and only the first has
  measurable progress, because the progress bar is directory growth. Both
  halves reported themselves as a download, so a Cohere/Granite load (a Node
  process plus an ONNX graph, tens of seconds) printed a frozen 100 % download.
  The phase is now tracked as `(generation, phase)`, generation-scoped so a
  retired preload worker cannot describe what the current one is doing.
- **The Import Audio / last-recording interference the user asked about does
  not exist -- and now has a test that says so.** The question was whether
  transcribing the managed last recording can be corrupted by dictating over
  it. It cannot: `save_recording` and `snapshot_managed_recording` take the
  same `lock_for_path` lock and the write is atomic, so the snapshot either
  predates the new recording entirely or sees all of it, and the import then
  works on immutable in-memory bytes. Two tests already covered the
  compare-and-set identity half; the interleaving half was only an argument, so
  it is now a test that pauses inside the write and proves the reader blocks.
- **Granite 4.1 Plus and NAR retired; the raw ONNX graph runtime went with
  them.** Asked to remove NAR after a benchmark, and asked what Plus was still
  for. The measurements answered both at once (user's own run, 2026-08-25,
  German dictation, all device targets): base 4.1 2B **RTF 0.100 on WebGPU**
  with correct German; NAR **0.434, CPU only, German with words merged and
  dropped**; Plus **4.138, CPU only, looping one clause to the 1024-token cap**
  -- slower than real time, 42x the base model. For scale, Parakeet does the
  same job at 0.042 on plain CPU. (Figures re-read from
  `benchmark_history.json` on 2026-08-26, best of the two runs; the first write-up
  quoted 0.100/0.460/4.161/0.043 and called NAR's output "word salad", which
  overstated it -- the transcript is degraded, not unrelated to the audio.
  Plus's 4.138 is a consequence of the loop, not an independent speed number:
  its earlier 0.81 on a 16.9 s English clip is what a normally terminating run
  costs. **Corrected 2026-08-28:** that 0.81 is from the manual session
  recorded earlier in this log, on a different recording, so it is not
  comparable with the 24.3 s figures beside it -- and the numbers in this
  paragraph are best-of-two, while the report and `AGENTS.md` now publish
  means, 0.099/0.447/4.149/0.043. The entry is left as written because this
  file is the historical record.)
  - The graph-level cause was confirmed rather than assumed, by reading the
    exports: the two smcleod encoders contain **16 `Einsum` nodes each**, all
    `b m h c d, c r d -> b m h c r`; the `onnx-community` export of the base
    model contains **zero** and writes the same attention as
    Reshape/Transpose/MatMul. So the answer to "why does 2B run on the GPU and
    Plus does not" is the export, not the model.
  - Removing both (rather than only NAR) is what let the whole raw
    `onnxruntime-node` path go: ~670 lines of the JS runner, the INT8 layouts,
    the per-model auto-CPU preference, and the top-level `onnxruntime-node`
    dependency. `npm ls onnxruntime-node` now shows exactly one nested copy --
    the one Transformers.js pins -- which retires the two-native-runtimes
    hazard the pin note was about. Verified afterwards by transcribing with
    Cohere and Granite 4.1 2B on WebGPU.
  - A settings file still naming a retired model needs no migration:
    `settings_store` already falls back to the default for an unknown
    `model_size`. That is now a test rather than an assumption.
- **A patch helper that truncated a file before it knew what to write.** My
  `edit()` wrapper was `io.open(p, "w").write(fn(s))` -- Python opens (and
  truncates) before evaluating `fn`, so when the substitution assertion failed
  the file was left empty. Recovered from git. Compute the new content first,
  then open for writing.
- **Parakeet on DirectML: still impossible, and it is not a pinning problem.**
  Another agent had suggested it as a ~2x speedup blocked by "pip problems".
  Both halves check out, and PyPI metadata settles it without an experiment:
  `onnxruntime-genai-directml` 0.14.1 requires `onnxruntime-directml>=1.26.0`,
  and the latest published `onnxruntime-directml` is **1.24.4** -- the required
  releases do not exist. Meanwhile `onnxruntime-genai` 0.15.2 (Nemotron)
  requires `onnxruntime>=1.28.0`, which the DirectML distribution cannot
  provide since it shares the same `onnxruntime` package directory. That is the
  mechanical reason the earlier mixed install died with "API version [26] is not
  available". A second isolated Python environment would work, and would save
  ~1.3 s per minute of dictation on the already-fastest engine; not worth a
  second venv, a subprocess protocol and a packaging story.
- **ORT 1.28.0 -> 1.29.0 is worth ~4% for Parakeet.** Measured in a throwaway
  venv against the same 62.7 s clip, three runs each: best RTF 0.05523 vs
  0.05774, and every 1.29 run beat every 1.28 run. `onnxruntime-genai` 0.15.2
  loads and runs Nemotron against 1.29 as well. Small but free; kept out of the
  release commit because it changes the native runtime under three engines.

## Round 17-19 (2026-08-30 / 2026-08-31)

Continuation of the adversarial review loop. Nine defects, each re-measured
independently before being accepted, fixed, and mutation-verified.

### Settings: an untouched Save reverted a limit another window had raised

`2361db7` corrected the *comparison* to ask "would the file change" instead of
"does this differ from my snapshot", but the save still *wrote* every field of
that snapshot. `history_dialog._persist_limit` writes `history_max_items`
straight to the store and notifies only the controller, so Settings kept the
old number. Measured through the real dialog: disk 800, spin box 500, 700
entries held, one Save with nothing touched wrote 500 back and the follow-on
trim deleted 201 transcripts. `_dialog_edits_over_stored` now applies only the
fields the user actually changed onto what is on disk.

The regression surfaced through a test the fix broke:
`test_save_persists_repaste_hotkey_and_new_toggles` cleared an optional hotkey
in a second save and saw the first save's value. The cause was the test fake:
`_FakeSettingsStore.load()` returned the constructor's object no matter what
`save()` had written, which no real store does. Corrected in both fake stores,
and the same sequence re-verified against the real `SettingsStore`.

### Hotkey: a punctuation key bound a completely different Windows key

`_KEY_MAP` already holds every letter and digit, so the `ord(key_name)`
fallback could only ever be reached by characters where `ord()` is not the
virtual-key code. Measured through the Settings field: "Ctrl+Alt+." bound
VK_DELETE, "-" VK_INSERT, "#" VK_END, "'" VK_RIGHT, while ";" and "AE" landed
on codes Windows assigns to nothing. One steals a system shortcut silently,
the other registers a hotkey that can never fire. The fallback is gone and the
rejection message is derived from `_KEY_MAP`, with a test that feeds every
name it prints back through the parser -- the first version of that message
advertised Insert, Delete, Home, End, PageUp and PageDown, none of which the
map holds.

### Streaming: the rolling-window merge emitted text twice

Two independent duplication paths, both reproduced deterministically.

`_join_at_seam` returned on the *first* skip whose overlap cleared the
threshold. On a base ending "sechs sieben acht" against a window "x sieben acht
drei vier fuenf sechs sieben acht neun zehn", skip 1 overlaps 2 words and skip
3 overlaps 6; taking skip 1 repeated six words, as `aligned=True`, which is the
flag the caller pins the floor from.

The floor branch's splice used the same three-word bound as the alignment above
it, and past the fourth junk word fell through to a blind weld of the whole
window. On a floor ending "ist noch nicht fertig": 11 words for up to three
junk words, 19 for four.

Both fixed, and measured over 300 randomised sessions per cell: mean extra
words 7.5 -> 2.1, worst case 38 -> 15, mean lost words 21.2 -> 21.3. The first
run of that measurement reported the two as identical, because the
reconstructed "old" `_join_at_seam` honoured the new call site's wider
`max_skip` -- half of what was being measured.

A third, smaller one: `_stream_word_key` strips punctuation, so "...", "!" and
":" all key to the empty string and match each other, and two of them cleared a
two-word threshold with no lexical agreement. `_substantive_word_count` counts
only non-empty keys. Counted rather than refused in `_stream_words_match`,
because a real seam may contain a standalone mark and refusing it breaks the
whole overlap down to nothing.

The first regression test for the seam rule separated it from neither mutant:
`skip + overlap` is the cut point, so every skip that finds one true seam
yields identical text. Both distinguishing inputs were found by searching the
real `merge_rolling_window` with each mutant installed. They show the rule
sits between two opposite failures -- first-passing duplicates, last-passing
loses speech.

### Tray: a notification icon a few hundred milliseconds early killed the app

`Shell_NotifyIcon(NIM_ADD)` raised out of `show()`, whose only caller is `main`
before `app.exec()`. Explorer also broadcasts `TaskbarCreated` before it will
accept icons, so the re-add after a restart routinely fails once -- and the
arm keyed on `_visible`, which is what the shell has accepted, so a restart
during a pending retry read a hidden icon and did nothing. With `_visible`
stuck False, `showMessage` returned early and every later tray notification
was dropped silently. Now: bounded retries, `_wanted_visible` as the intent,
a generation on each retry, a separate class for "added but version not set",
`RegisterWindowMessageW`'s 0 stored as `None` rather than as `WM_NULL`, and a
log line for a notification that cannot be shown.

### text_inserter: a refusal to touch the clipboard was re-raised as permission

Every re-raise builds a new exception, and a new one starts with
`allow_clipboard_fallback=True`. AGENTS.md recorded this as unreachable
"because no caller combines the two" -- both halves wrong: the combination
happens inside `insert_text`, whose handler *constructs* a
`ClipboardContentionError` when a non-contention failure after the paste
keystroke finds the clipboard changed. Measured: cause flag False, re-raised
flag True, and the controller would then have copied the transcript over the
clipboard the user had just filled.

### Three rollback arms that undid the wrong thing

All only reachable when the interpreter cannot create another thread. The
model scan's arm repeated half of its completion slot instead of calling it
(leaking a timing entry and leaving "Checking ... in the background" over a
scan that never began); it also wrote the *download's* label, so a user who
pressed Download was told a model scan had failed; and the benchmark's arm left
the Details overview reading the running summary it had been given a few lines
before the start.

### Corrections to earlier entries

- The "Three separate `settings_store.load()` calls" limitation recorded a race
  that cannot occur: every writer is a direct-connected Qt slot on the main
  thread and nothing between the reads pumps the event loop. Rewritten as the
  invariant that makes it safe, and what would break it.
- The comment in `find_cached_models` still said the ONNX scan works "exactly
  like the Whisper loop above", which `58c3038` made false.
- `window_focus` and `hotkey` declared no ctypes signatures and used the
  process-wide `ctypes.windll.user32`, where a declaration would leak to every
  other caller. Both now take their own handle. Hardening, not a measured
  defect: a real HWND here is 0x30766 and declared and undeclared calls agree.

### Two process notes

- `pytest ... | tail -3` returns *tail's* exit code. One round reported
  "exit code 0" over a real failure. Use `set -o pipefail`, or read the count.
- The Bash heredoc mangles backslashes in Python string literals. It silently
  did nothing to a mutation script this round, and the run that followed looked
  like a clean result for mutations that were never applied.

## Round 20 (2026-08-31) - the audio review

Three findings from the streaming-text/audio review, each re-measured before
being accepted.

### `close_if_idle()` reported success while an open was still in flight

It checked only `_consumer`, so mid-`ensure_started` -- `_starting` True,
`_stream` still None -- it bumped the generation, closed nothing and returned
True. Reproduced with a stubbed `sd.InputStream` whose `start()` blocks. The
caller reads True as "re-enumeration is safe" and calls
`try_refresh_input_devices`, which blocks on the `portaudio_guard()` the open
holds, then finds the stream that was registered while it waited and refuses.
A refused refresh is only retried on the next recording stop or abort, so a
hot-plugged microphone stayed invisible until the user recorded once. It defers
now, and the open is left to complete rather than cancelled, so the stream the
deferred refresh will close is a real one.

### The speech-run measurement defaulted to the bucket it must not use

`measure_longest_speech_run_s(window_ms=SILENCE_GATE_WINDOW_MS)` -- 100 ms,
which AGENTS.md explains at length is wrong for this measurement, because two
keystrokes 100-150 ms apart land in adjacent buckets and typing measures as
1.5 s of speech. The one production caller passes 20 explicitly, so it was
latent. It is a required keyword argument now: this repository has already
carried one threshold across a bucket-size change without rederiving it.

### The device-key check was documented in the wrong function

AGENTS.md said `attach` requires the warm stream's `opened_device_key` to
match. It did not -- `AudioCapture.start` read the property and then called
`attach`, two acquisitions of the same lock. The gap is microseconds against a
device open of milliseconds to seconds, so nothing was observed going through
it. The check moved into `attach`, under the lock that publishes the stream,
rather than the sentence being reworded: an invariant documented as belonging
to a function that does not hold it is the shape a later refactor drops.

### Areas the review found clean

`compute_stream_locked_prefix` / `apply_partial_append_only` / `rollback_commit`
over 300 randomised sessions with revising providers and 15% paste failures: no
document/`committed_text` divergence, no decreasing committed word count, no
word emitted twice. `stream_join_text` / `stream_insertion_text` across quotes,
brackets, hyphens, umlauts, combining accents, NBSP, zero-width space and the
empty string. Floor containment and branch reporting over 4000 randomised
merges: no lost floor, no `aligned=True` that is not a word-extension. `vad.py`
numerics: no sample/byte confusion, no NaN or division by zero on empty, odd,
sub-bucket or zero-rate input, and `None` honoured as unmeasurable by every
caller. `audio_devices.py` registration ordering. The PortAudio callback path:
nothing blocks or allocates unboundedly per callback.

### One more process note

The Bash heredoc's backslash handling bit twice more this round, once
silently: a mutation script's anchors were rewritten to nothing and the run
that followed reported clean results for mutations that had never been
applied. Anything containing a backslash escape now goes through the Write
tool or a real file, never a heredoc.

## Round 21 (2026-08-31) - the settings, streaming and Win32 round

Three lead-verified findings from the previous round's agents, each reproduced
against the real component before being accepted, and five documentation
claims that later measurement falsified.

### The settings merge held for exactly one save

`_dialog_edits_over_stored` exists so that pressing Save writes the user's
edits onto the file rather than the dialog-open snapshot, which is what stops
an untouched Settings window reverting a limit the History dialog raised. It
diffed against `_loaded_settings` -- and `_save` ends by assigning that same
attribute the *merged* object. So the snapshot absorbed the external 800 while
the spin box kept showing 500, and the second save read the 500 as a genuine
edit.

Reproduced against the real `SettingsStore` with 700 entries: save #1 correct
(disk 800), save #2 wrote 500 and trimmed, 200 transcripts deleted behind a
prompt naming a limit nobody chose. Silently, with no prompt at all, whenever
the history was smaller than the limit.

The attribute was doing two incompatible jobs -- "what the widgets were
populated from" and "what was last written" -- which diverge the moment a
merge happens. `_populated_settings` now answers the first.

Two wrong versions on the way to the fix, both caught by measurement rather
than review:

- **A frozen baseline** (written only where widgets are written) fixes the
  revert and breaks the reverse: set a checkbox, save, change your mind, set
  it back, and the second save finds the box agreeing with the dialog-open
  value, calls it no edit, and writes nothing. The probe matrix caught it on
  `tray_middle_click_toggle`; a probe that had only tested the revert
  direction would have shipped it.
- **Recording the merged language on the key-save path** is the same defect
  one level in. That path writes no language -- it reads the value back off
  disk precisely so an overlay pick survives -- so recording what it wrote
  tells the next settings save that the combo has moved, and the untouched
  combo becomes a deliberate choice again.

Nine mutations, eight detected. The survivor is `_language_mode_for_save`'s
own snapshot read: `_dialog_edits_over_stored` compares its answer against the
same baseline afterwards, so an untouched combo produces no edit whichever
snapshot it consults, and the only caller that bypasses that merge (the Import
tab, via `_build_current_settings`) always passes an override. The change was
kept for consistency and the docstring says plainly that it is not
independently observable -- the alternative was a comment implying a fix that
no test can demonstrate.

A tenth mutation settled a claim rather than a fix: the trim reading the spin
box instead of the saved limit was recorded as "an equivalent change today
that mutation testing cannot tell apart". Once the merge holds across saves
the two genuinely disagree, and the substitution now fails two tests.

### The seam rule: two obvious rules, each fixing the other's defect

The previous round replaced "first skip over the threshold wins" with "longest
overlap wins" and widened the floor branch's search past
`_WINDOW_BOUNDARY_SKIP_WORDS`, recording that "widening it is safe there and
not above". It is not. Widening without bounding the discard inverts the
original defect: a deep coincidence beats a shallow real seam. Two measured
cases -- a 3-word match at skip 7 against the real 2-word seam at skip 2 drops
"ein neuer gedanke"; a 2-word match at skip 5 discards an entire window ("und
und und" + "dann dann dann dann dann und und" -> "und und und").

`overlap - skip` -- words explained minus window words discarded -- gets both,
with a non-negative score additionally required past the boundary bound, where
nothing else caps the discard. Inside the bound the cap is the bound itself,
and requiring it there would only raise skip 3's bar; a refused alignment
falls through to a replace, which before the first measured pause loses the
whole dictation.

Five candidate rules were evaluated over 20000 randomised German merges, the
same merges under each: shipped-old 17 words lost / 74129 duplicated,
longest-wins 29 / 16712, `overlap - skip` 2 / 62893. Better than the original
on both axes. (Published first as 62884, which is the figure for a variant
that applies the net requirement at every depth rather than only past the
boundary bound. The scratch harness that produced the original numbers did
not run as saved -- it passed an argument its own builder did not accept --
so re-deriving it was what surfaced the mix-up. A number that cannot be
re-run is not yet a measurement.) What this measures is which candidate
each rule picks on synthetic seams, not accuracy on real audio.

Two lessons about the tests rather than the code:

- The two parametrized seam tests asserted whatever the then-current rule
  produced on strings a search had found. They pinned a rule, not a behaviour,
  and broke the moment the rule was corrected -- which is the only reason the
  correction was noticed to need re-deriving. Every replacement case has an
  unambiguous right answer.
- Two of my first mutation cases survived because I had mis-specified them:
  they changed the tie-break rather than the first-match rule. A mutation that
  does not revert the property under test proves nothing, and "survived" reads
  identically either way.

### The punctuation gate could cause a replace

Counting substantive words *against* the overlap threshold is stricter than
the threshold has ever been. A seam of "praktisch ..." counts one, fails a
threshold of two, and the merge falls through to a replace with no floor to
bound it: a 13-word dictation becomes the 8-word window, so 11 words are
gone and only the two in the overlap survive. The commit message says "13
words lost", which is the size of the dictation rather than the loss. The
rule is the raw token threshold as before, plus at least one real word --
which is all that is needed to rule out a seam made of nothing but marks.

### `use_last_error=True` moves the error, and silenced every hotkey failure

Giving `window_focus` and `hotkey` their own `WinDLL` handle was recorded as
"hardening, not a fix for anything observed". True of `window_focus`; false of
the change as a whole. `use_last_error=True` saves the Windows error into
ctypes' private per-call slot and *restores* the thread's `GetLastError` to
its previous value, so `Win32HotkeyApi.get_last_error`'s
`ctypes.GetLastError()` answered 0 and every failed registration reported
"Unknown Windows hotkey registration error".

Measured against a real double `RegisterHotKey`: thread reader 0, ctypes slot
1409 -- "another program holds this combination", the code the fallback and
reclaim machinery exists for. The user-facing message is now `Failed to
register hotkey: Ctrl+Alt+F12. Windows reported hotkey already registered
(1409).`

The same entry claimed a 64-bit handle "already fails outright" as though the
undeclared call were the safer one. `wintypes.HWND` *is* `c_void_p`, so
declaring it removes that check rather than keeping it: measured with
0x7FF8_1234_5678, undeclared raises `ArgumentError: int too long to convert`
and declared accepts it and returns 0. The overflow was ctypes refusing a
legal handle, not a guard -- the declaration is still the right change, for
the opposite reason to the one written down.

### Withdrawn: the 7.5 -> 2.1 seam figures

"Mean extra words 7.5 -> 2.1, worst case 38 -> 15, while mean lost words moved
21.2 -> 21.3" came from a harness that was never committed and could not be
reproduced. The conclusion drawn from it -- "it does not buy the reduction
with lost speech" -- is false for the rule it described: longest-overlap-wins
loses 29 words where the original loses 17. Replaced with the rule evaluation
above, which is reproducible from the numbers it states.

### Process notes

- Probes must test both directions of a fix. The frozen-baseline version
  passed every revert case and would have shipped a save that silently
  discarded a change of mind.
- Two probe failures this round were artefacts of the probe, not the code:
  `findData("en")` returned -1 because the default model (Parakeet) exposes
  only `auto`, so the combo has one item. A failing assertion is a claim about
  the code and needs the same check as a passing one.
- The mutation harness prints `[lines containing "passed"/"failed"] or
  lines[-1:]`, and the repository's own `-q` makes that `-qq`, which
  suppresses the count line. So a run with several failures shows only the
  last `FAILED` line. It was settled here by re-running with a single-test
  selector; the harness's reporting should be fixed before it misleads.

## Round 22-23 (2026-08-31 / 2026-09-04) - remote providers, the warm stream, and a field report

Round 22 was cut short by the weekly limit and resumed on 2026-09-04 with four
breakers in parallel (concurrency, external facts against the installed SDK
sources, boundaries and hostile input, and a hunt for a field regression). Every
finding below was reproduced by the lead before it was accepted; the refutations
are listed with the reason, so they are not re-raised.

### The AssemblyAI poll was bounded around the wrong thing

`_wait_for_transcript` put a deadline around `Transcript.get_by_id`, which in
SDK 0.64.33 is `cls(transcript_id=...).wait_for_completion()` -- the SDK's own
unbounded `while True:`. The deadline therefore bounded nothing: measured still
blocked after 12.0 s on a 3.0 s budget, 46 polls inside one call. AGENTS.md had
recorded the defect as fixed for a month. The fetch is now
`api.get_transcript(http_client, id)` wrapped by `Transcript.from_response`,
which is the single request the SDK's own loop is built from; one test runs
that fetch against the installed SDK with a stub that raises on a second poll,
so a fetch that waits fails instead of hanging the suite.

Two later findings on the same loop: a status fetch that raised (a read
timeout, a 5xx) aborted the whole wait and the message omitted the transcript
id, the one thing that would let the job be recovered -- it is now retried
across three consecutive failures one interval apart, with the id in the
message; and the fake-clock guard sat inside the patched `time.sleep`, so a
loop that stops sleeping makes the guard unreachable and hangs pytest instead
of failing it (measured: 23.5 million iterations in 2 s, guard never fired).
The pending fake now caps fetches as well, and a test pins the sleep itself.

### The stop budget modelled the teardown wrongly, twice

The first version put the app's 5.0 s join on top of the SDK's 5.0 s
`terminate_timeout`, so the final Turn was dropped and returned as a silently
shortened transcript. The second version's comment modelled the whole of
`disconnect(terminate=True)` as `terminate_timeout + 2 s`. It is not: the call
ends in `websockets.sync`'s `close()`, which waits for the peer's close
handshake up to a `close_timeout` the SDK never passes -- 10 s by default,
measured 9.02 s against a loopback peer that never acknowledges the close
frame. The 8 s budget deliberately stops short of that stage, because nothing
is dispatched once the read thread is joined and the turn is stored before the
joins begin; the comment now says so, and a test pins that the SDK source still
leaves `close_timeout` to the library.

### Fun-ASR: three ways the receive loop lost text, and one it could spin

No total budget (198 receive calls in 4 s, holding the single transcription
worker and blocking process exit through the executor's exit-handler join); a
server
CLOSE frame -- which `websocket-client` returns as `""` -- read as "keep
waiting"; and every exit other than `task-finished` discarding the sentences
already received. Then, from the boundaries breaker: a `result-generated` with
`sentence_end` true and empty `text` reset the pending partial after an
`if text: append` that did nothing, so the transcript came back truncated *as
a clean success* (partial 'Hallo', empty final, task-finished -> ''). The last
partial is now the sentence's text when the final carries none. And the loop
skipped frames that were not events with no bound but the budget: a real
socket blocks in `recv`, so only a flooding peer can make it spin, but it then
pinned a core for thirty minutes (1.37 million receive calls in 0.31 s against
an instant fake). More than 1000 unusable frames in a row now fail the request
with the text received so far.

A duplicate finalized sentence is deliberately not de-duplicated: nothing shows
the service re-delivers one, and a user can say the same sentence twice.

The external-facts breaker read the vendor's client-events page: `heartbeat`
defaults to false, and the documented contract is that the connection is
closed after a period of continuously silent audio -- which a paused recording
uploaded over the realtime protocol is. The run-task now asks for it. This is
the one change this round that could not be verified against the live service
from here, and it is labelled so in AGENTS.md and the commit.

### The overlay's Insert pasted the whole dictation

A streaming finalize inserts only the tail past `committed_text`; the Error
state's Insert was wired to `repaste_last_transcript`, which pastes the last
transcript. Measured: finalize inserted ' zweiter teil', Insert then pasted
'erster teil zweiter teil' on top of the 'erster teil' already in the document.
The text of the failed insert is recorded where the Error is painted and a new
slot pastes exactly it; the overlay wiring was extracted from `main.run` so it
can be pinned by emitting the signal. The background arm must record it too,
even though it sets `_last_transcript` to the same text: the cancel hotkey's
"nothing to cancel" path flushes a queued job's failing insert without a new
recording in between, and Insert then pasted the previous failure's tail while
the overlay displayed the queued transcript.

### The warm microphone stream and its own re-enumeration

`close_if_idle` answered True while a helper thread was still closing the
stream `request_restart` had handed it, and while an open was in flight. The
device refresh then found a live stream, refused, and was only retried at the
next recording stop -- so a hot-plugged microphone stayed invisible until the
user recorded once. Routine: a recording stop runs `detach` (a deferred
restart) and then arms exactly this refresh.

The fix went through two versions. The first waited on a `Condition` for the
open and the close to finish and then bumped the generation. It lost a race:
the helper that finishes its close reaches its reopen on its own lock
acquisition, and the notify does not hand the waiter the lock first -- the
helper reopened, the waiter waited for that open too, closed the new stream,
and the test timed out inside the second close. Bumping the generation
*before* the wait refuses the helper's reopen whichever thread wins.

Three more from the same review, all measured: a helper thread that could not
be started (`Thread.start` raising) left the microphone open and registered for
the process lifetime with nothing able to close it, and through `detach` inside
`AudioCapture.stop` the error escaped before the chunks were drained, losing the
recording; disabling the feature during an in-flight restart let the helper
open a fresh stream after the controller had dropped its reference; and a
microphone change saved while the stream was opening took a retry branch whose
`ensure_started` no-ops on the `_starting` guard, pinning the stream to the
old device for the session. The retired stream now stays reachable until
closed, `close` cancels the reopen through the generation, and the controller
restarts an in-flight open.

Also from that review: anything escaping the PortAudio callback makes
sounddevice abort the stream (its wrapper catches only its own two exception
types), so a cold-stream recording went silently deaf; and the VAD auto-stop
latch was set before the thread that delivers it existed. The callback is now
exception-tight and the latch is reset when the thread cannot start.

### Smaller ones

- The provider error body was read in full before being capped to 300 chars
  (50,000,000 bytes pulled off the socket for a 300-char detail); the read is
  capped at 64 KiB.
- ElevenLabs' documented error shape nests the message under `detail`, and the
  key loop `str()`-ed the dict; nested objects are now unwrapped.
- `_on_transcription_failed`'s background arm never gave the active token back.
- The microphone picker called a plugged-in microphone "(not connected)" while
  PortAudio was being re-initialized; it now distinguishes "did not answer".

### Refuted or deferred, with the reason

- Deepgram's 32-chunk sender queue and 2 s drain: a tuning decision, not a
  defect; still open for a decision before the release.
- A negative `ASSEMBLYAI_BATCH_MAX_WAIT_S` renders "-1 minutes": the constant
  is not user-configurable; unreachable.
- `Authorization: bearer` in lower case against DashScope's documented
  `Bearer`: RFC 7235 makes the scheme token case-insensitive; unverifiable
  without a live call, left as is.
- `_make_fake_aai`'s transcript starts in a terminal status, unlike a real
  `submit(poll=False)`: a test-design observation; the poll loop's own tests use
  the pending fake.
- `_report_background_failure` raising and skipping the token clear: a
  hypothesis with no raise site; not acted on.

### The field report

On a corporate machine the user could record but every transcription failed
at HEAD, with Parakeet selected, and a checkout from 2026-08-28 worked; no
logs. Not reproducible on HomeBase in three configurations, and the hunt
breaker proved the negative for Parakeet three ways: an AST function diff
(`local_onnx_asr`, `factory`, `base`: zero changed functions), a coverage
differential of a complete dictation (HEAD runs three extra functions, all
no-ops on the batch path), and a cache-layout differential (cached in all four
layouts in both trees). The one confirmed HEAD divergence that produces the
symptom -- the inventory answering only from the configured Model Dir, so a
faster-whisper model that lives elsewhere is downloaded at startup and behind
a blocked proxy every dictation waits and then cancels -- cannot apply to
Parakeet, whose inventory still searches every root. The instrument that
settles it is the work machine's `dictation.log`, and the report to the user
names the lines to grep.

### Process notes

- A retraction was avoided this time by writing the claim before the test: the
  `close_if_idle` fix was tested by the sequence that had been measured, and
  the first version failed that test rather than shipping.
- Two breakers reported the same warm-stream defect from different briefs;
  the lead reproduced it once and refuted nothing twice. Deduplicate findings
  across briefs before reproducing.
- The Bash heredoc failed once on a script containing several triple-quoted
  strings; generating patch scripts as files and running them is the reliable
  path, and it leaves the exact edit on disk.

## Round 24 (2026-09-04) - the second wave on the round-22/23 fixes

Four breakers with fresh contexts and distinct briefs -- concurrency, boundaries
and hostile input, external facts, and reachability of the previous round's
fixes -- against the commits of rounds 22-23 and the two still-open warm-stream
items. Every finding below was reproduced by the lead before it was acted on,
every fix was mutation-tested (a fix whose test does not fail on the old code
is not a fix), and the refutations are listed with the reason so they are not
re-raised.

### The warm stream: the previous fix left two ways to the same refusal

`close_if_idle` waited for `_starting` and `_closes_in_flight` and then closed
what was left. Two streams escaped that accounting:

- The open a restart superseded closed its stream on its own thread *after*
  releasing the lock, and nothing counted that close. `close_if_idle` answered
  True with the stream still registered (measured: `close_if_idle() -> True`,
  `live_stream_count() -> 1`), the refresh it arms found the stream and
  refused, and the microphone the refresh was for stayed invisible until the
  next recording stop. The superseded open now hands its stream to `_retiring`
  under the lock and closes it through `_close_retiring`, the same road every
  other retired stream takes.
- A `request_restart` during a capture leaves `_pending_restart` set, and the
  `detach` at the recording stop honours it. `close_if_idle` bumped the
  generation and cleared nothing else, so the detach reopened the stream the
  refresh had just closed and the refresh was refused on the next stop too. It
  clears the flag with the bump.

The first version of the controller half restarted *every* open in flight on
a settings save, which the reachability breaker measured as one extra device
open per unrelated save -- an opacity change during the seconds a locked-down
audio stack takes to open. `opening_device_key` names the device an open is
resolving, and the controller restarts only when it differs from the saved
one. Also from that review: the once-per-capture callback log was latched
once per *process*, because nothing re-armed `_callback_failed` between
recordings.

Refuted on the same code: the reachability breaker's probes for
`close_if_idle` failed on the fixed tree, and both failures were probe
assumptions -- one fake never released the close gate in the order the fixed
code needs, and one stub predated `opening_device_key`. Neither is a defect;
both are recorded so the next round does not rerun them as findings.

### The download queue's drain summary reported its last outcome

The round-23 rule -- a drain that downloaded something after a Cancel says so
-- was implemented as "report what ran", so with `medium` canceled and a later
`small` downloaded the summary read "Downloaded: small" and the canceled row
said nothing; with a Cancel after the first model finished, the run reported
as a plain success. `_canceled_drain_summary` now leads every drain that
consumed a Cancel with "Download canceled." and lists what completed, failed,
was removed and ran afterwards on its own side of the cut, from a counter
snapshot taken where the event is consumed. The headline is dropped only when
the drain has nothing of its own to say. The concurrency breaker's second
finding here was a hardening: an entry queued during shutdown would have
started a fresh download from the `aboutToQuit` handler's own drain, so the
enqueue refuses after `_shutdown_started`.

### Fun-ASR: the frame bound reset once per event

The round-23 bound on unusable frames lived inside `_recv_event`, which the
transcript loop calls once per *event*. A peer alternating one JSON object
that is not an event with any junk therefore reset the counter every call, and
the spin the bound existed to stop was back (an empty object or an unknown
event name counts as unusable as well). The budget is now created per
transcript, spent on every unusable frame, and reset only by the three event
names the loop acts on. From the boundaries breaker's hostile-input file:
`text` was `str.strip`-ed and `sentence_end` `bool()`-ed without a type check,
so a number or a list in either reached the loop; both are typed before they
are trusted.

### AssemblyAI: the poll outlived the app, and a status-less object was "still waiting"

`ThreadPoolExecutor` joins its worker at exit, and the batch poll had no
reason to stop, so a quit during a job the service never finishes kept the
process alive for the rest of the thirty-minute budget -- holding the
single-instance lock, so the app could not even be restarted. An app-wide
shutdown flag in `transcriber/base.py` is set as the first statement of
`DictationController.shutdown`; the poll reads it at the top of its loop and
between the half-second slices its sleep is cut into, and the Fun-ASR receive
loop reads the same flag. Two smaller ones: a fetch returning an object
without a `status` raised `AttributeError` past the whole wait instead of
counting as a failed fetch, and the docstring's bound was the budget alone
while the true bound is the budget plus one request in flight.

### The controller: a refused start retired the Insert offer

The round-23 Insert fix cleared `_insert_action_text` on the statement after
`_recording_start_in_progress`, before any branch that decides whether a
recording starts. A refused start -- "Model is still loading" right after a
dictation, the common case -- therefore retired the tail of a failed
streaming finalize and repainted the overlay without it, leaving only the
whole-dictation re-paste, which pastes on top of the prefix already in the
document. The clear now sits past every refusal, and a refusal painted while
an offer is pending keeps the text on screen with Copy and Insert acting on
exactly it. Two more from the same file: `refresh_hotkey_registration` was the
one writer of the registration state that did not repaint the idle line, so a
resume that substituted a fallback advertised a key that no longer fired; and
the preload's `Executor.submit` was the third unguarded submit site, leaving
the overlay on "Loading" for good when it raised.

### Smaller ones

- A download queued while the old worker was still draining its cancel was
  discarded silently; the worker now consumes the event and continues.
- The update dialog's download label divided by 1024 squared and wrote "MB":
  the third decimal-megabyte instance in this repository.
- The retranscribe dialog's language-substitution note was Canary-only, while
  any model can decline the selected language; the sentence is hoisted and
  the reservation measured for the worst case.
- The download lock lives under the calling user's `%APPDATA%`, so it covers
  one Windows user's processes, not a second account sharing the Model Dir;
  the table row, the coordinator's docstring and one test docstring said
  "machine-wide" and no longer do.
- The nested-status HTTP test asserted a substring and a length, both of
  which the stringified dict also satisfied; it
  now asserts the unwrapped string.

### Refuted or judged, with the reason

- Two identical USB microphones are one picker entry and the first index
  wins: real, and kept -- the name is what makes a selection survive a
  re-enumeration and a reboot. Recorded under Known limitations.
- The update label showing `downloaded > total`: unreachable, because the
  verified download raises before reporting progress past the declared size.
- A Download refused while `_claimed` still names a dying process: transient
  and pre-existing; the refusal is correct while the claim stands.
- The strip mismatch between the background arm's Copy and Insert: no
  observable difference for any text a transcriber returns, unified anyway
  because two readers of one value should read one value.
- Two test observations from the reachability breaker (structural
  `AttributeError` failures in the stub-based tests): verified by mutation to
  fail on the old code; the stubs are deliberate.
- The 9.02 s measured against the 10.00 s `close_timeout`: a different
  measurement stack, not a contradiction of the SDK source.
- A failed `UnregisterHotKey` message naming the wrong key: unreachable, the
  managers are built thread-bound (`hwnd=None`), so the call cannot fail that
  way.
- AltGr suppression dropping a genuine Ctrl+Alt hotkey while the right Alt is
  held: deliberate, and documented.
- Deepgram's 32-chunk sender queue (about 3.2 s of audio at 100 ms blocks) and
  the 2 s stop drain: a tuning decision for the user, not a defect.

### The field report

Still not reproducible: the Parakeet batch path is byte-identical between
HEAD and the 2026-08-28 checkout on three independent measurements (AST
function diff, coverage differential of a complete dictation, cache-layout
differential), and the one HEAD divergence that produces the symptom applies
to faster-whisper with a custom Model Dir, which Parakeet's inventory does
not share. The instrument is the work machine's `dictation.log`; the report
to the user names the lines to grep. The `aug28` worktree stays until the
log arrives.

### Process notes

- A mutant that "survives" can be a no-op edit: adding a redundant line in
  front of the real assignment changes nothing, so the test cannot see it.
  Check that the mutant changes behaviour before reading a survival as a weak
  test.
- A probe that fails on the fixed tree is a finding about the probe until
  the failure is reproduced against the fix's own claim. Two of four probes
  this round encoded the old code's ordering.
- The Bash heredoc failed again on a script with several triple-quoted
  strings; writing the patch script as a file and running it remains the
  reliable path.
- Restaging mixed working-tree changes into logical commits is worth the
  detour: backing the verified files up, reverting, and re-applying stage by
  stage gave three commits that each say one thing, and a byte comparison
  against the backups proved nothing was lost on the way.
- **The suite went red and was pushed red.** Every per-file run this round
  was green; the full suite had 26 failures, all one cause: the new
  process-wide shutdown flag is set by every controller test's `shutdown()`
  and nothing reset it, so every provider loop that ran after a controller
  test gave up at once. No single file runs a controller test before a
  provider test, which is why the per-file runs could not see it. The
  fixture that resets it is in `tests/conftest.py`. The push happened
  because the docs commit sat in a shell chain that did not gate on the
  suite's count, and the pipeline's exit code was `tail`'s. Both halves are
  now rules in AGENTS.md: process-global state set by `shutdown()` gets an
  autouse reset, and a push waits for the printed `N passed` line.

### Wave 3 (2026-09-04) - the second wave on the round-24 fixes

Four read-only breakers with distinct lenses (concurrency, reach, boundaries,
external facts) on the round-24 commits; every finding below was reproduced
by running the breaker's own probe before anything was changed.

**Confirmed and fixed**

- *Warm stream* (`d5e4f2a`): `close_if_idle` closed outside its own
  accounting, so a second `close_if_idle` answered True during the first's
  `stream.close()`; a bare `ensure_started` during that close opened a
  second stream and the re-enumeration was refused (measured: streams
  constructed 2, `try_refresh_input_devices() -> False`,
  `_pending_audio_device_refresh` True); `detach` restarted through
  `request_restart` after releasing its lock (forced schedule only, 0 hits
  in 400 natural trials); and `opening_device_key` was None for the whole
  device query, so a microphone change saved inside it did not restart the
  open (the setting said Mic B, the stream opened Mic A, `attach` refused
  it). The guard now sits before the gate, the worker holds it across close
  and refresh, closes are counted, the restart runs under one hold, and the
  selected key is published before resolution.
- *Insert offer* (`8506509`): the refusal fix of round 24 re-armed an
  Insert button for a paste that had most likely landed (double paste,
  measured through the overlay's Insert and a queued flush); the
  unconditional resume repaint painted "Idle" over Done and over the Error
  carrying the only Insert button; every other non-result status writer
  hid the button. One painter, the may-have-pasted flag deciding, the
  resume repainting only on a changed registration state.
- *Preload* (`cdb3ca9`): the submit-failure arm left the stale future
  installed, so the save meant to fix the problem found "running" and
  nothing to retry.
- *Drain summary* (`60f0b6c`): a Cancel that only emptied the queue printed
  "Downloaded: " in green; removed entries were never named; two Cancels in
  one drain shared one snapshot. Now a timeline.
- *Fun-ASR* (`5407c85`): the budget was spent before classification, so
  exactly the bound of junk followed by a real `task-finished` failed the
  transcription; heartbeat packets (documented by the vendor as ignorable,
  requested by this provider) were read as sentences; the `task-failed`
  detail had no cap.

**Refuted, with the evidence**

- A bare-string AssemblyAI status "is not recognized as terminal": the
  installed SDK's `TranscriptStatus` is a `str` enum, so
  `'completed' in {TranscriptStatus.completed, ...}` is True.
- A NaN `http_timeout` sleeping forever: an SDK global setting, not
  reachable from this code.
- Hostile `_on_progress` calls and a 300-character language code: unreachable
  from any caller.
- The frame bound "evaded by one real event per 1000 frames": inherent to a
  consecutive-frame bound and equal to the pre-fix worst case, and the
  receive loop still ends on the app's shutdown flag.
- `_callback_failed` read outside the lock: one duplicated log line at
  worst, not a finding.

**Process notes**

- The mutation harness takes one test file per case. Two files in one
  argument reach pytest as a path with a space, the run errors, and the
  harness reports DETECTED with an empty failure list -- a false kill. Every
  DETECTED must name a `FAILED ...` line.
- A Bash heredoc handed `b"\x00\x01"` to Python as real NUL and 0x01 bytes
  inside a test file ("source code string cannot contain null bytes"). Byte
  escapes in a patch go through a script file, not a heredoc.
- The first draft of the drain rule headlined *every* consumed Cancel and
  broke the round-24 test for a Cancel that found nothing queued and nothing
  running: that Cancel did nothing the drain has to report, and headlining
  it put a successful later download in the error colour. Substance is
  "removed queued entries"; a killed download reports itself through its
  own status.
- `ThreadPoolExecutor` registers its exit handler through
  `threading._register_atexit`, not `atexit.register`, so a grep for the
  latter finds nothing. Nine files said "atexit hook" or "atexit join";
  `e8b1456` corrected three of them (AGENTS.md, this log, and the
  AssemblyAI provider) and the wave-4 facts review found the other six --
  seven occurrences: three source comments, one source docstring, one test
  comment and two test docstrings -- which the wave-4 wording commit
  corrected. (That commit's message and the first version of this entry
  counted eight, three and five; the wave-5 facts review re-counted.)

### Wave 4 (2026-09-05) - the third wave on the round-24 fixes

Four read-only breakers (concurrency, reach, boundaries, facts) on
`aff5fc4..3360dd2`, i.e. on the wave-3 fixes themselves; every finding below
was reproduced by running the breaker's own probe before anything changed.
The implementation of the boundaries bundle was delegated to an Opus 5 agent
and verified here test-first (git-archive proof against HEAD), by review of
the diff, and by mutation.

**Confirmed and fixed**

- *The wave-3 warm-stream fix introduced two defects, and this wave closed
  both* (`90ff0d5`, `c5b3e7a`). Holding the PortAudio guard across the warm
  stream's close froze the Qt thread for the length of a close that nothing
  bounds -- 3.0 s for a 3 s close, 30.0 s past `_CLOSE_WAIT_S`, after the
  start beep had played -- because a cold recording start takes that guard
  on the Qt thread; the close now runs outside the guard, the gap it covered
  gets one more round, and the workers serialize on a lock of their own.
  And the guard-first gate let an open parked behind the guard reopen a
  stream after `close` had run: `_warm_mic_stream` None, one stream still
  registered after `shutdown()`, every later re-enumeration refused. `close`
  is terminal now.
- *Insert offer* (`911e0cc`): nine status writers still painted plainly over
  the offer -- a queue row's X, Clear queue, the preload's start line, the
  cancel hotkey during a preload, the tray's copy notices, three Edit
  refusals, the Retry refusal -- and the preload progress poll, guarding
  Done/Error results, froze on the offer's Error for the whole download.
- *Fun-ASR* (`b7cbbd2`): a `result-generated` with nothing in it reset the
  frame bound (1.4 million receive calls in 2 s); a flood of usable finals
  grew the transcript without bound (111 MB in 2.5 s); a nested
  `error_message` object was `str()`-ed.
- *Retention parse* (`0ea09e9`): `int()` truncation turned `-0.5`, `0.9`
  and `False` into "keep every recording".
- *Drain summary* (`363b3a4`): "No incomplete files remained." for three
  zeros that never read a disk; an empty "Downloaded: " success; the crash
  arm leaving `_local_model_download_removed_by_cancel` for the next drain.
- *Wording* (`ab666db`, `62b8ebc`): five sentences that described code not
  at HEAD, and a repaint test that the AGENTS entry credited with more
  coverage than it had.

**Refuted, with the evidence**

- "The Local-tab label clips a long summary with no tooltip": the probe set
  the label's text directly. `_set_local_models_action_text` always sets
  the tooltip and lets a terminal message grow.
- "`_last_insert_may_have_pasted` is not reset for a whitespace insert":
  the early return is not an insert, and resetting there would re-arm an
  Insert button for a paste that may already have landed. The claim's
  wording was wrong, not the code.
- Deadlocks in the warm stream: a five-actor stress run (opener, recorder,
  restarter, refresher, closer; 47,226 opens, 6,322 idle closes) found no
  hang and no contract violation, and the lock order is always guard then
  stream lock.
- The `_pending_restart` clear in `close_if_idle` before its second consumer
  check: no reachable schedule, because the flag needs an attached consumer
  or an open in flight and the first check excludes both.

**Process notes**

- The verification loop is real in the uncomfortable direction: the two
  most serious findings of this wave were introduced by the previous
  wave's fix, and neither the wave-3 tests nor the full suite caught them.
  A fix is a change and re-enters the loop; this is why.
- `Path.write_text` on Windows writes CRLF. A patch helper goes through
  bytes; three files were rewritten to CRLF this wave and converted back
  before committing (`.gitattributes` would have normalized them, but a
  diff of every line is not a diff anyone can review).
- A shell chain that gated on `tail -1` committed a red test: the patch's
  anchor occurred twice and its assertion failed, the heredoc's failure did
  not stop the chain, and `tail` hid pytest's exit code. Caught before the
  push and amended. Gate on the exit code of pytest itself, never on a
  pipeline.
- Reversing a patch by swapping old and new is only safe when every anchor
  is unique *after* the patch: a replacement with count 2 became count 3
  once applied (the painter already had one identical call), the reversal
  stopped half-way, and the file had to be repaired by context.
- The mutation harness's failure filter matches any line containing
  "failed", parametrize ids included. Every DETECTED was read for a
  `FAILED ...` line and each `-k` selector checked with `--collect-only`.
- The harness cannot message a running subagent in this session. A scope
  change (drop the docstring item, add the crash-arm reset) had to be
  absorbed by the lead: the agent's docstring edit and the lead's code fix
  landed in the same function and were merged by hand.

### Wave 5 (2026-09-05) - the fourth wave on the round-24 fixes

Four read-only breakers (concurrency, reach, boundaries, facts) on
`3360dd2..7e27aed`, i.e. on the wave-4 fixes themselves. Three of the four
died on a rate limit part-way and were relaunched fresh with the same brief
and their predecessors' probe files (the harness cannot message a running
agent in this session); every finding below was reproduced by running the
breaker's own probe before anything changed, and the three vendor pages the
facts lens cites were read here as well. The fixes were dry-run on a
`git archive` export of HEAD in the scratchpad while the last breaker was
still reading the repository, and applied to the repository only after it
had finished.

**Confirmed and fixed**

- *Warm stream, again* (5f889f7). The refresh worker's second round was
  gated on `is_running`, which is False in exactly the states
  `close_if_idle` waits for (a helper closing the stream, an open in flight,
  a superseded open's retirement), so a save's reopen in the gap was refused
  and the refresh deferred to the next recording stop -- the symptom the
  wave-4 docstring recorded as fixed. `close_if_idle`'s `_CLOSE_WAIT_S`
  deadline was taken once at entry, so an own close of 1.2 s against a
  0.6 s budget left nothing for the wait after it and the log blamed a
  stack that had finished; each own close re-arms the budget. And the owed
  refresh was cleared at the end of the worker, so a refusal by the
  previous worker outlived the next one's success; it is discharged at the
  start and re-armed by a refusal.
- *Insert offer, again* (f0f4a77). The painter read
  `_last_insert_may_have_pasted`, which is per insert attempt: one flush
  pastes several queued transcripts, so a second paste that succeeded
  re-armed the Insert of the first, whose keystroke had gone out -- every
  one of the nine writers routed in wave 4 offered a duplicate paste -- and
  another transcript's post-paste failure hid the button of a tail that had
  never reached a window. The offer carries its own flag now. The overlay's
  Clear wrote Idle without the controller learning of it, so the poll
  brought the offer back 600 ms later; the poll reset the offer's scroll
  position and selection every 600 ms; the progress line said "Use Cancel"
  while the offer held the slot the button lives in; the edit's success
  confirmation painted plainly; and, pre-existing, the poll painted a
  download's progress over "Transcribing audio..." when a model was changed
  mid-transcription.
- *Drain* (5c010d9). Two Cancels in one drain read "Removed 3 incomplete
  files" beside "Incomplete files were left in place" -- both true, of
  different models, which neither sentence named. And "No downloads ran."
  was painted in the failure colour.
- *Fun-ASR* (446b689). The wave-4 gate `text or sentence_end` let an empty
  final with no partial pending, a whitespace-only partial and a flat empty
  `output.text` reset the frame bound, so each of those floods spun for the
  whole budget again (1.0-1.4 million receive calls in 3 s); the transcript
  bound did not count the join's separators (two million one-character
  finals returned 3,999,999 characters); and `error_message or error_code`
  let a blank message hide the code the service sent.
- *Settings* (a731c10). `history_max_items` still read through
  `_int_or_none`: `True` parsed to a limit of 1, and one dictation at that
  limit deleted every transcript but the newest. The sibling field had been
  fixed in wave 4 and this one was not looked at.
- *Cleanup counts* (c911b55). `cleanup_incomplete_model_download` added
  the size before the `unlink` and counted the file after it, so a partial
  another program still held was reported as removed by size and as gone by
  count -- "Removed 1 incomplete file (0.5 MB)" for 1,000 bytes removed and
  500,000 left. It returns `left_files` now and the drain and the download
  script say the file is still there.
- *Test fake* (097ab62). `FakeOverlay.detail` answered "" before any paint
  while the real overlay shows its initial text; a test pins the two.
- *Wording* (5bf29bc). The facts lens measured six claims false: the
  wave-4 orphan schedule was written as "during a slow close" when `close`
  never holds the PortAudio guard (the parked open sits behind a slow
  *open* or the re-enumeration; the probe shows no orphan for the close
  schedule and one for the open schedule on the pre-fix tree); "about 100
  GB over the budget" from 111 MB in 2.5 s is 80 GB; the painter's
  docstring still said "two insert paths" where `ab666db` had corrected
  AGENTS.md to four raise sites (five, counting the `combined_error`
  alias; wave 6); "two tests of its own" was four; the
  atexit correction miscounted itself (nine files, not eight; six left,
  not five); and the Fun-ASR heartbeat aside attributed a `sentence_id`
  field to a vendor page that does not carry it, paraphrased inside
  quotation marks, and did not record that the `heartbeat` run-task
  parameter is documented for Paraformer v2 only and absent from the
  Fun-ASR page -- the last half of which was itself wrong, see wave 6.
  The commit messages that carry the miscounts (`62b8ebc`, `ab666db`)
  cannot be amended, nor can `5bf29bc`'s subject, which says six
  sentences for the five its diff corrects (the sixth, "two tests of its
  own" -> four, landed in 7efcb4c); the log records the corrected
  numbers.

**Refuted, with the evidence**

- I3 (`_offer_painted_is_on_screen`) at every boundary the breaker tried;
  J4: the 31 HTTP error bodies of the corpus read identically before and
  after `b7cbbd2`; `_failure_detail` cannot raise on depth alone
  (`json.dumps` handles 2,000 levels; at 10,000 both raise, `json.loads`
  first, so such a payload never reaches the helper); a whitespace-only offer is unreachable at HEAD; the
  painter dropping `compact` in its offer branch changes nothing visible.
- Every wave-4 measurement re-run by the facts lens matched: 3.014 s /
  30.002 s / 0.000 s for the Qt-thread stall, True after 2.40 s with no busy
  log for the own close, 1,380,601 receive calls in 2 s for the no-payload
  flood, and the warm-stream stress run clean for 60 s (its counters are
  throughput-dependent and not reproducible, which is now said).
- The "each added test fails on its parent" claim held for every wave-4
  commit, with two documented exceptions: `62b8ebc` is a coverage commit
  whose four cases pass on their parent by design, and `363b3a4`'s tests
  import names the commit introduces, so it fails at collection and its two
  observables were checked against the parent source by hand.
- For wave 5's own commits the claim holds with four exceptions the
  wave-6 facts lens found and this section had not recorded: one guard
  test each in `446b689` (an empty final closing a pending partial still
  resets the bound -- the parent's gate admitted it) and `5f889f7` (a
  refresh deferred during the worker stays owed -- pre-existing), the
  own-re-paste test of `f0f4a77` (the parent's per-attempt flag covers
  that one scenario identically), and `6b137b9`, a test-only commit whose
  parent already carries the fix.

**Process notes**

- Six of the breakers' probes could not observe the fix they were written
  against, by construction: one stubs the progress line it measures, two
  drive `set_state` or the fake overlay directly instead of the controller's
  slot, one reimplements the colour rule, and two were written against the
  old cleanup signature. Each is closed by a test on the real objects
  instead, and the report says which.
- A fix dry-run on a `git archive` export: patch scripts take `STT_REPO`,
  tests run with `PYTHONPATH=<tree>/src` (checked by importing
  `stt_app.__file__`), and the probes are repointed at the tree. This is
  what let the fourth breaker keep reading an untouched repository while the
  first three's findings were already fixed and mutation-tested.
- The reach/concurrency/drain fixes were one patch script; a splitter cut
  it into per-unit functions and proved the split byte-identical to the
  original on a second export before anything was committed.
- Two test-shape lessons: a test that measures elapsed time after a
  `join()` measures the join; and a Windows test for a held file needs a
  real open handle (`open("rb")` blocks `unlink` on Windows only, so it
  skips elsewhere).
- A breaker that dies part-way is unstarted work. Its probe files survive,
  so the relaunch is told to reuse them, and the relaunched facts lens
  rebuilt its own parent trees rather than trust its predecessor's, whose
  `trees/p_X` turned out to be the tree *at* X.
- One of 35 mutants survived the first run: dropping the re-arm after an
  own close in `close_if_idle`. The test written for it opened during the
  own close and waited afterwards, which the lazily armed budget covers on
  its own. The sequence the re-arm exists for is a wait first, then an own
  close, then a second wait -- and an open in flight at entry cannot
  produce it, because the bump supersedes that open and it retires its own
  stream on its own thread. A restart helper's close at entry, a
  generation-less open after the bump and a third open during the own
  close do (6b137b9); the mutant is detected now.
- The harness's `set -e` is not honoured by this tool: a chain ran `git
  commit` four times on a clean tree after a patch script had failed to
  parse. Chains are joined with `&&` now. And the tool rewrites backslash
  escapes inside a heredoc, so a quoted `\n` in a Python patch became a
  real newline; patch scripts are written as files.

### Wave 6 (2026-09-05) - the fifth wave, on the wave-5 fixes

Four read-only breakers (concurrency, reach, boundaries, facts) on
`7e27aed..7efcb4c`; all four finished on their first launch. Every finding
was reproduced by running the breaker's own probe before anything changed,
and the two vendor pages the facts lens cites were fetched here as well.
The fixes were dry-run on a `git archive` export while the last two
breakers were still reading the repository, re-measured there with the
breakers' own probes repointed at the tree, and applied only after all four
had finished.

**Confirmed and fixed**

- *Fun-ASR* (1ab1b3d). The frame bound counts consecutive unusable
  frames and any event resets it: the same partial over and over, two
  partials alternating, a real final after each thousand junk frames and
  heartbeats without end all ran to the thirty-minute deadline (0.9-1.3
  million receive calls in 3 s against an instant fake). The commit that
  introduced the gate called it "whatever its shape", and the budget's
  docstring said the heartbeat run was "the one flood it does not bound";
  it was one of four. `_MAX_FRAMES_PER_REQUEST` (1,000,000, counted on
  every frame `_recv_event` reads) bounds the total; the instant fake
  reaches it in 3.5 s, 1,000,002 receive calls. And the transcript cap left out the
  separator before a pending partial, so a session ending on one handed
  back the cap plus one (at cap 40: 41).
- *Partial cleanup* (01adf24). A refused unlink was counted as a
  file still in use, but a file another program is deleting refuses the
  unlink with "access denied" and is gone a moment later -- 343 of them
  "could not be removed" on an empty disk under a racing deleter. A
  refused unlink is retried once after 10 ms: a held file is refused
  again, a file being deleted is not found, a transient lock lets the
  retry remove it, and `exists()` decides what is refused twice. The first
  version checked `exists()` alone and, run under the breaker's probe on
  the tree, still counted two of 2,441 inside the delete-pending moment;
  the retry version measured zero. And `_model_cache_dirs` folds `..`
  before deduplicating: a Model Dir spelled through the default cache with
  one listed the same directory twice and counted a held partial as two.
- *Overlay rest position* (c012ab0). `batched_update` defers the
  geometry, so `set_state` scrolled to a stale maximum and Qt clamped the
  value when the range changed under it: a batched Done showed 392 of
  408 px with its last line hidden and `detail_is_being_read` answered
  True for nothing the user had done; queue rows appearing did the same
  (286 of 302). `rangeChanged` re-asserts the rest position until the
  user scrolls -- `actionTriggered` fires for the wheel, a drag and the
  keys and never for `setValue`, verified with a probe -- and a paint
  supersedes the user's scrolling.
- *Insert offer, third time* (b54a8b6). The offer's own "may have
  pasted" flag was set on exact equality, and the tray's "Insert
  transcript again" pastes the whole dictation, of which a streaming
  tail's offer is the last part: that re-paste failing after its keystroke
  left the flag False and the next repaint armed Insert for words that
  had just reached the window (the tail reached the inserter three
  times). Introduced by `f0f4a77`; its parent read the per-attempt flag
  and got this one sequence right. A paste whose whitespace-folded text
  contains the offer's marks it.
- *Completion tone* (c98f57e). `_play_completion_beep`'s
  `Thread.start` was unguarded; raised out of the deferred flush's success
  arm it reported a pasted transcript as not inserted and armed Insert,
  which pasted it again. Pre-existing, reachable under thread exhaustion.
- *Preload cancel* (d470380). With an offer pending and no cancel
  hotkey registered, the progress line dropped its abort sentence while
  the action slot held Insert: a multi-gigabyte fetch with no way out on
  screen. The line names the tray's "Cancel current action"
  (`TRAY_CANCEL_ACTION_LABEL`, shared with the menu). And the preload's
  cancel ignored the cleanup's `left_files` while the Local tab's drain
  has reported them since `c911b55`, so "Model preload canceled." was
  painted over gigabytes a scanner still held; the note is keyed by
  generation and appended to that line.
- *Close budget* (f27a5b2). `close_if_idle` re-armed its budget
  after every pass through the retiring branch, whether or not the call
  closed anything -- a stream a helper popped first is that helper's
  close, inside the budget. A second actor handing a stream over every
  budget-minus-epsilon kept the call from answering (True after 2.59 s
  against a 0.4 s budget, no busy line; forced schedule, no natural
  producer at HEAD). `_close_retiring` returns how many it closed and only
  an own close re-arms. Its docstring's two scenarios that no longer hold
  at HEAD (the helper's reopen "refused whichever thread wins", the
  second `close_if_idle` from two device notifications) are corrected.
- *Owed refresh* (fd1b50a). `_on_audio_device_change_settled`
  cleared the flag and then called `Thread.start`, which raises when the
  interpreter cannot create another thread: the refresh was discharged
  with no worker, the microphone stayed invisible until the next device
  event, and the exception escaped the Qt slot. Re-armed and logged -- the
  guard the settings dialog's six sites got in round 24.
- *Progress poll* (53e7c22). The scrolled-or-selected gate applied
  only to the offer the painter wrote; with no offer pending -- the
  ordinary download -- the poll repainted Processing every 600 ms over the
  user's selection in its own progress line. The gate covers every repaint.
- *Wording* (this commit). The facts lens refuted eight sentences: the
  Fun-ASR real-time page does document `heartbeat` and recommends it (two
  sections, both fetched here); `text_inserter.py` has five raise sites of
  `TextMayHaveBeenPastedError`, four literal and one through the
  `combined_error` alias; `5bf29bc`'s subject says six sentences for five
  bullets, the sixth landed in `7efcb4c`; the pre-fix owed-refresh flag
  was never "cleared at the end" -- the Qt-thread slot cleared it before
  spawning the worker, and a worker scheduled while its predecessor still
  queued on the lock is what lost the refusal; `_canceled_drain_summary`'s
  docstring said `(model, state)` for `(model, outcome)`; the
  client-events quotation moved the page's "Important" callout to the end
  and dropped two sentences without an ellipsis; `scripts/download_model.py`
  does not print "the same" sentence as the drain; and the depth aside
  described two different depths. The reach lens found the `f0f4a77`
  comments crediting a tray Edit action that does not exist (the
  overlay's Edit button is the only caller; this line said "comment and
  message" until wave 7 -- the message never did, and the second comment
  stayed in `tests/` until wave 7 as well). Four wave-5 tests pass
  on their parents as guards, now recorded above.

**Refuted, with the evidence**

- Concurrency: nothing forced made `close_if_idle` answer True with a
  stream registered, a worker leak a stream, or the flush hand an offer
  another transcript's flag (all nine two-group orderings); O1 and O4 held
  under three forced gap states. Reach: N1, N3, N4 (both halves, through
  the real Clear button), N6 (the named key really aborts), N7 (reachable
  only through the modal edit dialog), N8 and P1-P4 all held on the real
  objects. Facts: `close()` never holds the PortAudio guard, 111 MB * 1800
  / 2.5 = 79.9 GB, "four tests of its own" (the qualifier is what makes it
  true: nine tests reach `_refuse_recording_start`, four are about the
  offer), the atexit counts, the server-events quotation, and every wave-5
  measurement re-run (1.25-1.35 million receive calls in 3 s on the parent
  tree; `True` -> a limit of one on the parent; 34 of 35 mutants, the
  survivor detected by `6b137b9`'s test).

**Recorded, not changed** (Known limitations)

- The flush replaces an earlier unpasted offer with a later post-paste
  one; `WarmMicrophoneStream.close()` does not wait for a helper's close
  in flight (only `shutdown()` calls it); Copy yields the pending offer
  after an edit made while one is pending.

**Process notes**

- The probes were repointed at the scratch tree by rewriting one path
  literal in each lens's `_env.py`, and every fix was re-measured with the
  breaker's own instrument before it was applied, not only with its test.
  That is what caught the first cleanup fix.
- Two probes cannot show their fix by construction: the partial-spin probe
  stops itself after 3 s, below the point where an instant fake reaches
  the 1,000,000-frame bound, and the poll probe prints its verdict line
  unconditionally -- the data lines show the fix, the verdict lines do
  not. Both are read accordingly rather than "fixed".
- Ruff's SIM102 caught a nested `if` the poll fix introduced on the tree,
  before it reached the repository.

### Wave 7 (2026-09-06) - the sixth wave, on the wave-6 fixes

Four read-only breakers (concurrency, reach, boundaries, facts) on
`7efcb4c..6822434`. The first launch lost two of them to the five-hour
rate limit before they had written anything; all four were relaunched
fresh with the same brief and finished. Every finding was reproduced with
the breaker's own probe before anything changed; the fixes were written
test-first on a `git archive` export, re-measured there with the probes
repointed at the tree, applied to the repository, and mutation-verified
(15 of 15 mutants detected, `scratchpad/wave7/lead/mutate_wave7.py`).

**Confirmed and fixed**

- *Insert offer, fourth time* (c27a76e). `_paste_carried_the_offer` was
  a substring test with no word boundary, asked by every insert: a
  queued transcript that merely contained the tail's word ("Milch und
  Brot" for a tail " und", "Wochenende" for " ende") failing after its
  keystroke marked the tail as possibly pasted, and every later repaint
  hid Insert for words that had reached no window -- four of six
  one-word tails on the real painter (boundaries B1, reach F3). Carried
  now means the pasted text is the offer or ends with it at a word
  boundary, and only `_repaste` asks (`may_carry_offer`). The re-paste's
  success arm retired the offer unconditionally as well (reach F2):
  `_last_transcript` moves on when a failed queued streaming job rescues
  its partial, so the tray's re-paste of unrelated text took the tail's
  Insert away while the tail had reached no window, and the overlay's
  Insert then pasted the unrelated text. An offer the paste did not
  carry stays pending under the Done line.
- *Overlay detail hold* (fc518a5). `_detail_user_scrolled` was a one-way
  latch cleared only by the next paint (boundaries B2, reach F6 as a
  hypothesis): a user who paged up and scrolled back to the bottom had
  restored the rest position but disarmed the hold, so the next queue
  relayout clamped the value exactly as before c012ab0 (286 of 302), and
  because `detail_is_being_read` then answered True the preload poll --
  the one writer that would have painted -- stayed away for the rest of
  the download. The action handler reads `sliderPosition()` and clears
  the flag at the rest position. A real drag above the intermediate
  maximum was clamped by the rows and left there (312 of 408 came back
  at 286; reach F5), and while the rows clamp the user's value onto the
  rest position the property answered False for a user still reading
  (concurrency F6): the range handler re-asserts the user's value
  bounded by the range, and the property reads the flag.
- *Preload cancel note* (dd2a41b). `d470380` appended the "N incomplete
  files could not be removed" sentence on the explicit-cancel arm only;
  a Settings save that leaves the local engine cancels the generation
  without bumping it and without `_preload_cancel_requested`, so its
  "Model download canceled." went through the failure arm and dropped
  the note, one flag apart from the road that kept it (boundaries B3,
  reach F1, concurrency F2). A model switched while it downloads retires
  the generation; that completion paints nothing and now logs the count
  as a warning instead of discarding it.
- *Preload phase lines* (d3b4121). Two of the five progress lines carried
  no abort sentence, and with an Insert offer pending the action slot
  holds Insert: minutes behind another model's load, and on every
  preload's load phase, the overlay showed neither a Cancel button nor a
  word about the hotkey or the tray (reach F4). Both go through
  `_preload_abort_hint`.
- *Partial cleanup* (c866c20). A read-only partial was reported as "still
  in use" on every cleanup while nothing held it (boundaries B4): the
  unlink is refused for good, and the write bit is given back before the
  retry. And `normpath` is lexical: `AVERYL~1` beside the long spelling
  listed one directory twice and counted a held partial as two
  (boundaries B5), the observable 01adf24 fixed for `..` reached through
  a spelling no lexical normaliser folds; the dedupe key is `realpath`.
- *Two comments* (d7f4a6c). The Fun-ASR frame budget's comment said one
  budget lives for the request; one `transcribe_batch` builds two and
  the connection test a third, and only the transcript loop's carries
  the total -- the first budget is capped by `_MAX_UNUSABLE_FRAMES` at
  1,001 frames, so the real per-request ceiling is about 1,001,002
  (boundaries B8, facts F5). And the second `f0f4a77` comment still
  called the overlay Edit button's confirmation "the tray's" (facts F2).

**Defects the wave-6 fixes introduced or left, found here.** Two were
introduced by wave 6 -- b54a8b6's substring widening and c012ab0's
one-way latch -- and two were left by it: d470380 reported the count on
one of four cancel roads, and 01adf24 chose a lexical dedupe where the
property wanted is "the same directory on disk".

**Refuted, with the evidence**

- Boundaries: T1 exact (1,000,002 receive calls; 49/50 frames after
  `task-started` OK, 51 raises), T2 (a request completes after 10 frames
  at bound 5, one budget each side of `task-started`), T3 (20 shapes at
  cap 40, none returns more than the cap), U1 (seven edges; 277 of about
  4,000 racing unlinks raise `PermissionError` and the retry turns them
  into `gone`), U2 (Windows itself folds `..` lexically through a real
  junction; UNC and `\\?\` spellings), W2, X1 (24 offer-by-hotkey
  combinations; the tray label has one source), X3, Y2.
- Reach: X1 on the real tray menu (the named entry exists, is enabled,
  and really aborts the download), X3 on the real overlay (a selection
  survives a poll, a scrolled offer stays put), W2 on all three call
  sites against the `b54a8b6` tree, U1's drain and script sentences on a
  real disk, V1's "never for `setValue`" over every routine overlay
  operation, Z4's flush matrix. A wheel event sent to the label scrolls
  nothing because `sendEvent` skips propagation -- the probe's delivery,
  not the overlay.
- Concurrency: Y1 (False after 0.41 s with the busy line; the wave-5
  shape True after 1.30 s; a helper popping the retired stream first is
  the normal case, 59 of 60 rounds; 200 rounds without a True-with-a-
  live-stream), Y2 (five schedules), X3 ("a foreground result landing
  between the checks" is unreachable: the poll and the ready slot are
  both Qt-thread and `transcription_ready` is a queued connection), V1
  re-entrancy (max nesting 1 under a hostile `rangeChanged` listener;
  `set_state` from inside the handler runs six nested paints without a
  `RecursionError`), U1 (80 runs under a racing `rmtree` and a racing
  per-file deleter, `left_files` 0 throughout; the killed download child
  road never even reaches the retry).
- Facts: both vendor quotations verbatim and the callout order exact,
  zero `sentence_id` on the three pages; 392/408 and 286/302 exact on the
  parent tree; the tail reaching the inserter three times on the parent
  and twice at HEAD, and twice on the grandparent, so "introduced by
  f0f4a77" holds; the close budget 2.61 s -> 0.36 s; every added test of
  the range fails on its parent (six of the nine commits with tests
  measured, c012ab0's two assertions proved false on the parent by an
  offscreen probe); the five raise sites, `(model, outcome)`, the
  script's own sentence, the six-versus-five bullets of `5bf29bc`, the
  JSON depths, "four tests of its own", and every arithmetic line.

**Recorded, not changed**

- `close_if_idle` is bounded only against another thread's hand-over
  (concurrency F1, facts F3): a `request_restart` issued after the bump
  reopens with the bumped generation, and each own close re-arms the
  budget -- 25 restarts 0.1 s apart against a 0.4 s budget answered True
  after 3.14 s. Its producers serialize on `_audio_device_refresh_lock`;
  a Known limitation now, and the AGENTS parenthetical that denied a
  producer is corrected.
- Two concurrent cleaners over-count `removed_files` (84 of 4,000 at
  HEAD, 1,170 before 01adf24; concurrency F3); `removed_bytes` credits
  the pre-attempt size across the 10 ms window (F4); the 10 ms is paid
  serially per refused file, off Qt (F5). The tray's re-paste of the
  whole dictation failing before its keystroke replaces a streaming
  tail's offer (reach, secondary). The `Thread.start` guards catch
  `RuntimeError` and not `MemoryError` (boundaries B6). The Fun-ASR cap
  counts the raw length before whitespace collapses, the safe direction
  (B7). A whitespace-only `_insert_action_text` would take the offer
  branch in the painter and fold to empty in the predicate; no writer
  can produce one (X1).
- Hypotheses nobody could reproduce: a root whose `rglob` raises is
  skipped and reports "No incomplete files remained." with files on the
  disk (B9; 320-character paths did not raise here); `Path.exists()`
  re-raising an EACCES stat out of `_unlink_partial` (H1; 2,265 racing
  samples, none raised, and Windows 11 deletes with POSIX semantics).

**Corrections to earlier entries** (the facts lens)

- The `f0f4a77` message never said "the tray's", and no revision of the
  AGENTS entry did; two comments in the diff did, and one of them was
  still in `tests/` -- fixed above, in AGENTS.md and in the wave-6 entry.
- "Nothing else touched" the owed-refresh flag: three sites arm it and
  the resume path clears it; the load-bearing half (nothing cleared it
  at the end of the worker) holds.
- Measurement drift, not error: the heartbeat flood measured 1,437,064
  receive calls in 3 s here, above the "0.9-1.3 million" range (the
  same partial 1,292,501, alternating 1,283,423); the production bound
  is reached in 2.22 s on this machine against the 3.47 s recorded (the
  count, 1,000,002, is exact); "343 files" measured 162 with the same
  probe, and "two of 2,441" measured 0, 1 and 2 over three runs of an
  `exists()`-only build. Run-dependent counts are now marked as such.
- The wave-6 process note that the partial-spin probe "cannot show its
  fix by construction" is machine-specific: here the 1,000,000-frame
  bound is reached at 2.3 s, inside its 3 s window, so it does; its
  verdict text ("ran to my stop signal") is still wrong for a run the
  provider stopped at exactly 1,000,001 frames.
- "The arrows" in the overlay comment named a control this overlay does
  not have (the stylesheet zeroes the step buttons); it says "a click on
  the track" now, and the drag and the keys, which the earlier probe had
  not covered, were verified on the real overlay this time.

**Process notes**

- Planning the mutants showed that the queued-transcript tests could not
  tell the suffix rule from the substring rule once the `may_carry_offer`
  gate was in place -- the gate alone made them pass -- so a re-paste
  test with the tail's words in the middle of `_last_transcript`, and
  inside a compound word, was added before the run.
- Three probes carry verdict strings written for the defect and read
  wrong on the fixed tree: `probe_w1c_success_arm_v2.py` prints
  "<-- retired" beside an offer that is still pending,
  `c4b_model_change_cancel.py` says the arm "does NOT append" under a
  line that now carries the note, and `c6b_poll_gate_scroll.py` puts the
  user "back at rest" with `setValue`, which is not a gesture and cannot
  hand the hold back. The data lines show the fix; the verdict lines do
  not.
- The breakers' final reports exist only as messages; they were copied
  out of the session transcript before the docs were written, so the
  numbers above are quoted from the reports rather than from memory.

### CI on `windows-latest` (2026-09-06) - the gate that was red for 47 days

A read-only audit of the GitHub side (collaborators, branch protection,
rulesets, all 219 workflow runs, the failed-job logs, the billing pages)
answered four questions the owner had, and one of the answers was a
defect in this repository.

**The facts.** The repository is public with exactly one collaborator, the
owner, and no branch protection or ruleset on `main`; read access does not
include push, so nobody else can push anywhere (GitHub's own page:
"Collaborators on a personal repository can pull (read) the contents of the
repository and push (write) changes to the repository"). One push is one
workflow run at the tip commit, whatever the commit count: the ten-commit
push of 2026-09-05 (`7efcb4c..6822434`) produced one run, for `6822434`,
and none for the nine commits under it. Actions minutes are free for public
repositories on standard runners, so `quality.yml`'s 201 runs cost nothing;
the monthly quota the owner ran out of in July and August was consumed by
the seven private repositories that carry workflows. And `Quality` had not
been green since 2026-07-21: 135 runs, 107 failures, 28 cancelled by the
`cancel-in-progress` concurrency group, zero successes -- none of them a
quota block or an infrastructure failure, every one the same ten tests on
the `python-quality` job (`ruff` and the JavaScript audit passed).

**The ten, reproduced.** The runner is a fresh VM: `time.monotonic()`
counts from boot and reads minutes, there is no audio device, and the
window manager grants a top-level window at most about 1028x749 on a
1024x768 screen. Shifting `time.monotonic` to read 100 s on this desktop
(`scratchpad/ci-fix/probe_ci_failures.py`) fails
`test_a_decode_slower_than_the_window_keeps_the_earlier_transcript` with
`AssertionError('')`, the runner's exact failure, and the real clock passes
it: `_emit_partial_now` set `last_partial_at = 0.0` and
`_maybe_emit_partial` needs `now - 0.0 >= 3600`, which a desktop with days
of uptime satisfies and a runner never does. Five streaming-window tests
share that helper. The controller's streaming transcriber-error test built
a real `AudioCapture`, and the microphone opens before the handshake it
fails, so the runner reported "Windows reports no microphone at all". The
four dialog tests: `QSize(900, 800)` came back as 900x749; 1040x812 came
back as 1028x749 and was compared against the request, not the grant; the
Local tab's dialog sits at its 806 px minimum hint, which the screen
already clamps to 749, so 220 px more changed nothing (box 513 px before
and after, measured here at the minimum height too); and the re-elide test
asked a 1400 px dialog to show a message that needs 940 px, where the
widest dialog the runner grants (1028) gives the label 681 px.

**An eleventh, from the benchmark feature.** The run on the benchmark push
(`90e49ae`) failed `test_clicking_the_results_header_moves_nothing` as
well: the last section 132 -> 120 px on the first click of column 0, table
110 px high, four 20 px rows under a 33 px header. Reproduced here at
860x700 (`scratchpad/ci-fix/probe_header_click_small_screen.py`): the rows
do not fit, the vertical scrollbar is not yet visible one event-loop pass
after the fill, the first click's repopulation is when Qt shows it, and the
stretch column loses the scrollbar's 12 px then; with twenty passes before
the first click the scrollbar is already there and every click leaves all
eight sections unchanged. Not a click defect: a scrollbar that the rows
require would have appeared on the next pass with no click at all. The
test now settles the table before its snapshot and measures at 860x700, so
the scrollbar case is checked on every machine rather than only where the
dialog is short.

**A twelfth, a flake.** The run on the first fix (`5a7410c`, run
34026331715) came back with two failures: the header-click test above and
`test_node_wav_and_protocol_parsers_reject_malformed_bounds`, whose `node`
subprocess was killed at its 10 s bound (the `returncode: 1` in the
traceback is the kill, not an error exit). The same probe passed on the two
runs before and takes 0.05 s here; the runner module imports
`@huggingface/transformers` lazily, so the import cannot be what took the
time. A fresh VM's first Node start being scanned is the plausible cause
and is unverified. The bound is a minute now, because a test's subprocess
timeout guards against a hang and says nothing about speed.

**What changed.** Test-side only. The helper writes `-interval`; the
controller test uses `FakeCapture`; the resize tests ask
`screen().availableGeometry()` first, assert the size the window has, and
the Local-tab test skips with the measured room when the screen leaves
fewer than 40 px above the frame; the re-elide test uses a message that
needs about 565 px and a 1000 px dialog (label 653 px), while the 940 px
message stays for the tooltip and two-line reservation tests that need it
to wrap. **Not verified here:** that the runner is green now. The screen
clamp cannot be simulated on this desktop; the next push runs the gate,
and it is free.

**Recommendation given, not applied.** Keep `quality.yml` on every push
(it costs nothing and is the only CI this project runs -- no pull request
has ever been opened here) and add `workflow_dispatch`; a ruleset that
blocks force-push and deletion of `main` protects against the owner's own
mistakes and a leaked token, since outsiders cannot push anyway. Both wait
for the owner's decision.

### Wave 8 (2026-09-06) - the seventh wave, on the benchmark feature

**Range.** `6822434..90e49ae`: the benchmark Results/History rework
(pop-out windows, three-state sorting, the plan table, the progress bar,
the environment facts) plus the wave-7 fixes. Five breakers, each with a
lens: concurrency, reach, boundaries, facts and layout. The facts breaker
died on the session's rate limit while writing its report and was
relaunched from its on-disk outputs; its findings are the next round's.

**Confirmed and fixed (eight commits, one per fix, each test-first on a
`git archive` of `be7351d` and then mutation-checked).**

- *Reach F1.* Minimising the settings dialog hid the Run Benchmark window
  and every pop-out for good: Qt sends a hideEvent for a minimise too, and
  the dialog's hideEvent treated it as a dismissal. Measured inside that
  hideEvent: `isMinimized()=True, isVisible()=True, spontaneous=True` for a
  minimise, `isVisible()=False` for a `hide()` while minimised, so the two
  are separable by exactly that pair.
- *Reach F2 / concurrency F1 / boundaries F1.* `QDialog.close()` on a
  hidden pop-out emits no `finished` (the close event rejects only while
  visible), so Delete Selected and Clear History left the key and the
  window in the registry for the life of the app. The closer forgets the
  key itself now.
- *Reach F3.* The History action row read `currentRow()`, which a
  Ctrl+click deselection leaves in place. It reads the selection.
- *Reach F5 / concurrency F2.* Reopening the Run Benchmark window, and an
  inventory scan landing after a run, both redrew the plan to Pending and
  wiped a finished run's Done/Skipped states. The plan is redrawn only when
  its case sequence changes.
- *Concurrency F3.* A cancel broke out of the worker's event loop without
  draining the queue, discarding a case the child had already reported.
  The cancel branch drains queued case events first.
- *Layout L1.* Open in Window took the Benchmark tab's minimum to 611 px
  while the dialog's explicit minimum stayed 520, so a dialog narrower than
  611 clipped the History captions. Three versions of the fix, each
  measured: a construction-time pin read 581 (the tab bar), because
  `QTabWidget.minimumSizeHint` follows the current page only and every
  page but Benchmark is a scroll area; a page-loop pin at construction
  still read 581, because the Benchmark page reports 555 px until it has
  been painted on screen and 585 afterwards (its group boxes hold
  splitters, which count visible children only). The pin now runs 0 ms
  after every show and every tab switch and only ever raises. (Wave 9
  refuted both Qt mechanisms named here; see its facts paragraph.)
- *Layout L2.* The Benchmark tab's status label and progress bar were
  pinned to the button's unpolished 26 px against the 34 it renders at.
- *Boundaries F2, F5, F6.* A null WMI `Name` recorded the CPU as the word
  None; a null number in a stored run raised `TypeError` in every reader
  and kept the settings dialog from being built; a created stamp at the
  ends of the datetime range raised `OSError` there too. Each from a
  hand-edited or damaged file, each now read as its empty value.

**Corrected in the documentation.** `setSortIndicatorShown(False)` was
recorded as shrinking the `#` column 43 -> 32 px; the shipped table measures
56 -> 32 (layout and facts lenses independently, at HEAD and at the
introducing commit `d4cd3d0`). The facts breaker found where 43 came from:
the same table with its own stylesheet removed, or a bare
`QTableWidget` with the same header labels, measures 43 -> 32 -- the
`QHeaderView::section` padding is the whole difference, so the quoted
number was taken on a table that is not the one shipped. And wave 7's
claim A1 in the breaker brief
described the queued road wrongly: a queued transcript's post-paste failure
*replaces* a pending offer, which is the documented "one offer at a time"
limitation, not a second offer beside it.

**The facts lens, reported after the fixes above were written.** One
code defect: `logical_cpus` is `os.cpu_count() or 0`, so its 0 means
"could not be read", and both export helpers wrote that 0 as a measured
value while passing only `physical_cores` through `or ""` (measured through
the written files: history export cell `0`, CLI CSV cell `'0'`). Fixed with
a test on each export. Five explanations refuted by measurement and
corrected in the comments and in AGENTS.md: "the launch is the expensive
part" (a bare launch is 0.13-0.16 s of a 1.4 s query, about 10 %; the
entry's own two timings refute it, since a launch-dominated cost would make
the two queries roughly equal); the XMP/EXPO rationale for the rated-vs-
configured memory clause, refuted on the very machine that produced the
numbers -- a G.Skill DDR5-6000 kit at 4800 reports SMBIOS `Speed` 4800 as
well, so the clause has no known producer; "four places right" for the
export columns, three for `environment_memory` since the modules column is
inserted after it (every individual index in the entry was right); the
"older PowerShell unwraps a one-element array" reason for the bare-object
tolerance, which neither 5.1 nor 7.6 does for a hashtable property -- the
real producer is dropping the `@()` wrapper; and "two of the four
consumers" of `summary_details()`, which are three. Checked and right: the
SMBIOS type table against DSP0134 3.8.0 and dmidecode, the WMI units
(Microsoft's own page documents `Win32_PhysicalMemory.Speed` in
nanoseconds; the SMBIOS field is MT/s and the code is right), the column
indices, the "109 against 115 px" reservation, the sixteen
`_configure_button_row` call sites. Unverified and labelled so: whether
JEDEC's DDR5 sub-channel makes "per channel" the wrong word, and the
"decoders are memory-bandwidth bound" characterisation in the advanced
setup notes. A process fact for this log: "each commit's added tests fail
on its parent" has two counterexamples in the range -- `1d70960` adds
assertions to an existing test that already passed, and `d4cd3d0`'s
`test_clicking_the_results_header_moves_nothing` passes on its parent
because there a click sorts nothing.

**Refuted or recorded rather than changed.** Layout L4 (a header click at
a non-row-aligned offset snaps the table by at most one row) did not
reproduce; L5 (button widths) is inherent to the captions; concurrency H1
(a grandchild holding the environment query's stdout past its 6 s budget)
has no producer at HEAD; M1-M4 and boundaries F3, F4 and H1 are recorded
under Known limitations with their mechanisms.

**The mutation round.** Twelve mutants, one per fix plus a second on the
plan sequence, two more on the boundaries fixes and a second on the
minimum-width pin (it never raises): eleven detected on the
first run. The survivor was the tab-switch pin of L1 -- the test switched
tabs before the show-time pin had fired, so both roads measured the same
thing. The test now lets the show-time pin fire on the first tab before it
switches, which detects that mutant; the mirror-image mutant (no pin on
show) then survived until a second test opened the dialog with the
Benchmark tab already current, which is the case that road exists for.
Both detected now.

**CI.** The runner fixes of the morning (`5a7410c`, `61ec425`, `be7351d`)
produced the first green `Quality` run since 2026-07-21 (34026893045);
this wave's commits are checked by the runs they trigger.

### Wave 9 (2026-09-07) - the eighth wave, on the wave-8 fixes

**Range.** `be7351d..68154f5`: the ten wave-8 commits (the minimise guard,
the pop-out registry, the selection-based History actions, the plan
sequence, the cancel drain, the declared-type reader, the minimum-width
pin, the header row heights, the empty logical-count cell, the docs).
Five breakers with the same five lenses; the facts and reach breakers died
at the session's rate limit before reporting and were relaunched from
their on-disk probes and outputs, which the relaunched runs re-ran and
reported as their own.

**The wave-8 fixes broke two things, and the loop caught both.**

- *Layout F1 / concurrency F1 / boundaries F4.* The minimum-width pin
  (`d11e1f2`) read the dialog's own `minimumSizeHint`, and the dialog's
  root layout holds the bottom status line -- a plain `QLabel` whose text
  after a failed save is the whole exception message. Measured with a real
  failed save (a 468-character `PermissionError` on the settings file):
  the dialog's hint went to 3077 px on a 2560 px screen, and a tab switch
  or a close-and-reopen inside the three seconds the message showed pinned
  that width for the life of the app; a 172-character `WinError 5` pinned
  1360, a 53-character one 667. The message cleared, the minimum stayed,
  `resize()` could not bring it back, and on a 1366 px laptop Save and
  Close would have sat past the screen edge until a restart. Fixed twice
  over: the pin measures `self.tabs.minimumSizeHint()` plus the root
  margins and stops at `_available_dialog_size()`, and the bottom status
  is an `ElidingLabel` taking the row's leftover space with a stretch
  factor of 1 (an `Ignored` policy beside the `addStretch(1)` it replaced
  gets nothing -- the mutation round showed the text vanishing). The 640 px
  budget in the test was a 9 pt number: 720 at 11.25 pt, 813 at 13.5, 1025
  at 18 (Windows' "Text size", which raises the font without the DPI); the
  test now skips off 9 pt and names what it measured.
- *Boundaries F1 / concurrency probe.* `_coerce_run_field` (`4f1c32f`)
  called `float()` on any int, and `float(10**400)` raises `OverflowError`
  instead of answering inf -- so the reader that was added to survive a
  hand-edited `null` died on a hand-edited 401-digit number, in the
  history reader and in the cancel drain, taking every case after the
  poisoned one with it. NaN for the float, 0 for an int past 64 bits, and
  a test that every `BenchmarkRun` annotation has an entry in the table.

**Confirmed and fixed besides.**

- *Boundaries F2.* A case's `error` reached `QTableWidgetItem.setToolTip`
  as whatever the file held; `42` raised `TypeError` inside `show_entry`,
  which is Load Selected and Open in Window alike. `_error_text`.
- *Boundaries F3.* `_cell_xml` called `math.isfinite` on an int past the
  double range, which raises; a hand-edited core count of that size ended
  the XLSX export (the atomic writer had kept the previous file). Such a
  number goes in as text.
- *Boundaries F5.* `min()` over NaN keeps whichever case comes first: a
  stored run whose first case had no numbers read "-" in the Best RTF
  column and named the wrong case as fastest in the summary. `_best_case`
  and a finite-only column.
- *Boundaries F6.* `item.get("case") or {}` handed a number to the case
  parser, which died on `.get`; a malformed case event is logged and
  skipped.
- *Concurrency F2.* The wave-8 drain read the queue only, so a case the
  child had written but the reader thread had not queued yet was still
  lost: 58-63% of the time at the coincident instant over 400 trials on a
  real pipe, and end to end a `large-v3` case of 61 s read Skipped with its
  RTF gone. The cancel ends the child first, then reads to EOF (bounded by
  `_CANCEL_DRAIN_SECONDS`); the test pins the order through the elapsed
  time, since a drain without the kill waits out its whole bound.
- *Concurrency F3.* An error event queued before the cancel was walked
  past: the dialog showed a clean cancel, stored the run as canceled, and
  the worker's reason was nowhere. The error is raised before the cancel.
- *Concurrency F5.* `shutdown()` runs from `aboutToQuit`, after `exec()`
  returned; the worker it cancels hands its cases and outcome to queued
  signals no loop delivers, so a run cancelled by quitting saved nothing
  (measured: 0 history entries). `sendPostedEvents(self)` after the join.
  Pre-existing, not from the wave-8 range.
- *Dead code.* `_entries_from_payload` unwrapped an `{"entries": [...]}`
  object that no version of the store ever wrote and that the loader's
  `expected_type=list` could never pass it. Removed.

**Recorded rather than changed.** Layout F3 / reach: a pop-out or the Run
Benchmark window the user minimised comes back with the dialog (owned
windows follow their owner's minimise and restore); concurrency F4: a
scan that removes a selected model mid-run leaves the stored plan
sequence and the widgets apart, and the first reopen after the run
redraws the shorter plan to Pending with nobody having changed a
selection; boundaries: `benchmark_history.json` holds the literal `NaN`
where a number is unknown, which is not RFC 8259 JSON. All under Known
limitations.

**Refuted.** Concurrency's `p4b_deletelater.py` reported a superseded
pop-out as still alive: a probe artifact -- bare `processEvents()` outside
a running loop does not deliver `DeferredDelete`, and under the real
`exec()` the window dies on the next pass. Reach's `out_b2.txt` showed a
cancel that never settled; its sibling `out_b2b.txt` settled, and the
difference was the probe, not a road.

**The sentences.** The wave-8 minimum-width entry explained its numbers
wrongly twice in one paragraph: `QTabWidget.minimumSizeHint` is the widest
of all pages whichever is current (a bare tab widget with 100 and 700 px
pages answers 706 on either), so the 581 was the unpainted Benchmark page
plus frame and margins and never "the tab bar"; and the page's 555 -> 585
is not a splitter counting visible children but two stale layout caches,
which the facts paragraph below takes apart. Both corrected in the entry;
the commit message of `d11e1f2` keeps the wrong sentences, as commit
messages do.

**The relaunched reach lens, on the wave-8 fixes.** Three defects, all
from a hand-edited `benchmark_history.json` and each reaching
`SettingsDialog.__init__`, which has no guard. `1e400` -- valid JSON
syntax, read as `inf` -- in `environment.logical_cpus`, `physical_cores`,
`options.runs`, `beam_size` or `threads` raised `OverflowError` from
`int(inf)` past `_safe_int` and past the loader's backstop (measured:
`SettingsDialog()` unbuildable, so Settings could never be opened again
and nothing said why). A `null` where `model_names`, `webgpu_devices` or
an entry's `cases` belongs raised `TypeError`, which the loader answered by
quarantining the file -- every recorded run gone, and for good, because
the backup holds the same entry (measured: three good runs, 0 rows, a
`.corrupt.*` beside the `.bak`). A `null` in a text field rendered as the
word None in the History list's Recorded and Status cells and the results
table's Model column (562 mutations of one file: no crash, "None" on
screen). One reader now: `safe_int` in `benchmark_environment` catches the
overflow, `_text_items` reads a list and nothing else, `text_or_empty` is
the rule for every text field, and the two core counts are clamped at 0.
Two more: a failed export left "Benchmark exported to ..." naming the
previous export's file on the status line after the warning was dismissed;
and `tabKeyNavigation` trapped Tab inside every benchmark table (26 presses
inside the History table, none reaching the five buttons a selection
enables). A methodology note it earned: its predecessor's `out_b2.txt` (a
cancel that "never settled") was a probe artifact -- tight `QTest.qWait`
pumping on the main thread distorts a worker thread's subprocess timing by
an order of magnitude (the environment query 2.13 s bare against over 60 s
while pumping) -- and the real-exec replay settled in 1.69 s. And the
environment collection measured 2.4-3.9 s over its five runs, against
1.8-2.2 s for the facts lens's three and the lead's three, so the 2.5 s
shutdown join is shorter than the query in about half the runs; the
Known-limitations bullet carries the spread.

**The relaunched facts lens, on the wave-8 record.** Fifty-nine sentences
checked: every number in the minimum-width, header-row, export-column,
coercion and tray entries confirmed exactly, all nine wave-8 fix commits'
tests shown to fail on their parents, and all twelve wave-8 mutants
replayed as detected. Refuted, and corrected in AGENTS.md, in two comments
and in the wave-8 record above: (1) "`QTabWidget.minimumSizeHint` follows
the current page only" and "581 -- the tab bar" -- the hint is the widest
of all pages, 581 is the Benchmark page's unpainted 555 plus the 6 px
`CT_TabWidget` frame plus 20 px of root margins, and once that page has
been painted every tab answers 611 (`f05`, `f12`, `f36`); (2) the page's
555 -> 585 is not a splitter counting visible children -- none is ever
hidden -- but two stale caches: the two action rows' `QBoxLayout` minimums
were computed before their buttons were polished and
`QLayout::invalidate()` alone refreshes them with the dialog still hidden
(`f30`: 511 -> 541), and the page layout's `QWidgetItem` for each splitter
caches 535 until the splitter's own `updateGeometry()`, which only a
`LayoutRequest` Qt posts to a visible parent triggers (`f31`, `f32`); (3)
the Known-limitations bullet on a run with no case was wrong in both
halves -- the history arm skips an empty case list, so nothing was saved
while the line said "saved to history" (`f25`: the line painted, 0
entries, no file), and refused models yield error cases, not none -- fixed
in the completion line; (4) "a pop-out's Export paints the completion
status after the dialog closes" -- a modal runs a nested `QEventLoop`,
which delivers the queued `benchmark_finished` at once (`f35`: emitted at
0.300 s, slot at 0.301 s, dialog closed at 0.9 s), bullet removed; (5)
"`astimezone` raises at the ends of the datetime range" -- on this Windows
machine it raises `OSError` for every stamp before 1970 and past 3001
(`f20`), and the OSError/OverflowError split is `time_t` width, not the
operating system; (6) the `@(...)` explanation contradicted itself -- the
wrapper collects a single CIM object into an array, and the hashtable
property is what keeps the array from being enumerated on its way to
`ConvertTo-Json` (`@(1) | ConvertTo-Json` prints `1` with the wrapper;
`f15` on 5.1 and 7.6.5); (7) the PowerShell timings, every one of seven
runs below the stated ranges (launch 0.122-0.135 s, whole query
1.346-1.382 s, the memory question within the noise), now given as the
union of both sessions; (8) the wave-8 record's "the panel's stylesheet"
(the panel has none; the 43 px comes from the table's own) and its mutant
arithmetic (the composition sentence added to eleven for a file of twelve)
-- both corrected in place; and "between the two every caption in that row
was clipped" holds at 520-540 px, with one caption still clipped at 610.
Not checked: the sort indicator's "no arrow painted" image comparison, the
1109 px label anecdote, and the native Windows file dialog for (4), which
was reasoned from Qt's dialog-thread design rather than measured.

**The lead's own repair.** The provisional sentence "so it is the rows'
spacing, resolved through the style" -- written for the min-width entry
before the facts lens reported -- was itself wrong: the rows' spacing is
explicit and unchanged, and the growth is the stale caches above. It never
reached the repository.

**The commits and the mutation round.** Twelve commits, one per unit:
`ab19063` (the pin), `625d952` (the eliding status line), `4250a22` (the
overflow-safe run reader), `69562d5` (the finite best case), `a31d3a6`
(the cancel drain), `6cf8cbd` (the shutdown delivery), `2c43939` (the dead
branch), `7a669d6` (the tolerant history readers), `6f904d3` (the export
status), `6fec8b1` (Tab), `5de7ed2` (the empty run) and this record
(`182c520`, extended by the commit adding this paragraph). Twenty-three
mutants, at least one per fix, all detected on the first run. Before
anything was committed the eleven unit scripts and the three docs scripts
were replayed on a fresh export of `68154f5`, which reproduced the working
tree byte for byte.


### Wave 10 (2026-09-07) - the ninth wave, on the wave-9 fixes

**Range.** `68154f5..45f78a1`: the eleven wave-9 fixes (the pin, the
eliding status line, the run reader, the finite best case, the cancel
drain, the shutdown delivery, the dead branch, the tolerant history
readers, the export status, Tab, the empty run) and the two docs commits.
Five breakers, one per lens, started as Opus 5 -- and all five died at the
usage limit after writing their probes (concurrency had run three of
them). They were relaunched as Sonnet 5 in two batches (boundaries,
concurrency, facts; then reach and layout), each starting from its
predecessor's on-disk scripts, told that nothing the predecessor concluded
exists and to read every inherited probe critically before running it.
The smaller model for the breakers is a deliberate trade: the lead
reproduces every finding with the breaker's own probe before a fix, so a
breaker's job is to find and demonstrate, and five Opus agents in parallel
are what exhausted the limit twice. The first batch came back with seven,
six and two findings; one inherited probe (concurrency's `p5`) was refuted
by its successor, whose "failing" export had started succeeding on the
second run because `atomic_write_bytes` creates missing parents.

**The wave-9 fixes broke two things, and the loop caught both.** (1) The
shutdown delivery (`6cf8cbd`): `sendPostedEvents(self)` hands over every
slot posted to the dialog, not the benchmark's alone. A finished
download's slot refreshes the inventory, and the scan that asked for
started a worker thread and a child process from `aboutToQuit` with
nothing left to join either (`p1`: the scan subprocess launched 0.000 s
after `shutdown()` had returned, on a thread `shutdown()` never joins);
and the update check's slot -- its thread is not one the join covers --
ends in a modal `QMessageBox.exec()`, which held `aboutToQuit` until the
box was closed (`p2`: 0.42 s inside `shutdown()` with a timer closing it;
for a user, the quit waits on a dialog about updates). Fixed by
`_request_local_model_scan` refusing after `_shutdown_started`, as
`_start_local_model_download` already did, and `_on_update_check_finished`
showing no dialog then; two tests post each slot from a worker thread and
call `shutdown()`. (2) The cancel drain's tolerance for a malformed case
event (`a31d3a6`): the parent logs and skips it while the runner's own
`[Case i/N]` numbering moves on, and the case list marked the nth
delivered case on the nth row -- so the next result landed on the dropped
case's row, Done with another model's numbers, and the skip pass, counting
rows past the delivered cases, marked the model that was measured Skipped
(`p9`, on the real dialog with real queued signals: `base` never measured
and reading Done, `small` measured third and reading Skipped). Fixed by
marking a finished case on the row the runner announced
(`_benchmark_plan_running_index`) and by the skip pass reading each row's
status instead of counting. The probe's control run showed the ordering
itself holds: the defect was indexing, not delivery order.

**Confirmed and fixed besides.** Boundaries, seven findings, six units:
the `ElidingLabel` showed a multi-line message on as many lines, and the
Save and Close buttons beside it moved up 7 px at three lines and 8 px per
line after (the row has no stretch factor and a 16 px line against 34 px
buttons) -- it elides the single-line form now, with the message as
written in `text()` and the tooltip; `BenchmarkEnvironment.from_dict`
`str()`-ed its text fields, so a null read as the word None and a list as
its repr in the Details overview and every export -- they read through
`text_or_empty`, which moved beside `safe_int` into `benchmark_environment`
(the leaf module; the reverse import would cycle); `safe_int(True)` was 1
and `_safe_float(True)` 1.0 while `_coerce_run_field` refused a bool, so
`beam_size: true` read as a beam of 1 and `download_seconds: true` as
1.00 s -- both refuse a bool now; a worker error event with a null message
read "None" at both sites, because `str(None)` is a non-empty string the
`or "Benchmark failed."` behind it never saw; `_fits_a_numeric_cell` put
an int between 2**53 and 2**63 into a number cell, which a double reads as
its neighbour (9007199254740993 -> ...992) -- text past 2**53; and
`_normalize_limit` fell back to 1, so a `max_items` of NaN, None or
`True` would have truncated the stored history to one run (measured: 5 ->
1; no caller passes one, closed because the fallback was the destructive
value). Concurrency, two more: two error events resolved to the first in
the drain and the last in the main loop, with neither logging the one it
dropped (`p8`, both roads on the real entry point) -- the first wins on
both now and a later one is logged; and a child that survives every arm of
the kill was invisible, each arm swallowing its failure (`p7`, a kill
stubbed to end nothing: the child, both reader threads and its late case
outlived the call) -- logged as `benchmark_worker_survived_termination`,
with the child's survival itself recorded under Known limitations.

**Refuted or recorded rather than changed.** Concurrency's `p6`: an export
from a pop-out that fails while a benchmark runs shows "Export failed" on
the tab's status line for 63 ms before the run's next progress line
replaces it. The warning box is the failure's report there -- its text is
selectable, as every message box's is -- and the status line belongs to
the run while one runs; the entry says so now, and nothing changed.
Boundaries' seventh finding, the drain checking its deadline before
reading what was already queued, is unreachable through the real call
site (the deadline is set the statement before) and was closed anyway,
because the function's contract is every case the child reported. Held
up under the concurrency lens: `shutdown()` twice (a 0.000 s no-op), from
a worker thread (no crash observed; formally undefined, not proven safe),
25 threads writing one history file through 25 store instances with a
reader polling throughout (25 of 25 recovered, no torn read), a primary
truncated mid-object (recovered from the backup, which was not
quarantined), and 210 tab switches without an event-loop pass (427 pending
0 ms pins, every one fired, the minimum width converging to 611 px with no
timer left behind).

**The facts lens.** Confirmed by measurement: the 581 = 555 + 6 + 20
arithmetic and every tab answering 611 once the Benchmark page has been
painted; the bare tab widget's 706; the two stale caches, this time cited
against Qt 6.11.1's own source (`QWidgetItemV2::updateCacheIfNecessary` in
`qlayoutitem.cpp`, the visibility gate in
`QWidgetPrivate::updateGeometry_helper` that applies only to a parent
without a layout of its own -- the splitter's case, since `qsplitter.cpp`
installs none -- and `QSplitter::refresh` ->
`recalc(true)` -> `updateGeometry()`); the font sweep 720 / 813 / 917 /
1025; `@(1) | ConvertTo-Json` printing `1` on 5.1 and 7.6.5 with the
hashtable property keeping the array; every one of the ten test-bearing
fix commits' added tests failing on its parent (the parent extracted with
`git archive`, the test file overlaid and verified with `git hash-object`;
`2c43939` adds no test because it removes a branch nothing can reach); and
the twenty-three wave-9 mutants replayed on an extracted HEAD tree with a
passing baseline before each, all detected. Refuted: "about eight thousand
of the ten thousand representable years" -- 8968 of 9999 are refused at a
mid-year instant, which is nine thousand, and the boundary is not "past
3001" but 19 January 3001 08:00 UTC (epoch second 32,536,800,000: the
second before is accepted, that one refused), so February to December 3001
are refused too; the lead re-measured both before correcting the entry.
Three provenance gaps, recorded here rather than in the entries: the
byte-for-byte replay of the wave-9 scripts on a fresh export holds through
`182c520` and diverges at `45f78a1`, whose commit-list paragraph was added
by hand and never mirrored into the saved text file -- this record is
generated from files on disk in every part, the commit-list paragraph
included; three of the eleven environment-query timings exist only in the
wave-9 facts report and not on disk (eight recovered, 1.76-3.88 s, the
stated range and median consistent with them but not recomputable); and
the "26 Tab presses" count was not pinned independently (the trap itself
was: with a row current, thirty presses stayed inside the table). And a
scratch-only slip: the lead's claims file said wave 9 added five
Known-limitations bullets where it added four and rewrote one; the commit
message's "recorded ... under Known limitations" holds.

**The lead's own imprecision.** The claims file described the eliding
label's fix as "the label's `minimumSizeHint().width()` does not change";
the test and the entry measure the dialog's hint, which is what the pin
reads. Scratch only; nothing in the repository said it.

**The layout lens.** Nothing moved. The Save/Close row is identical across
single-line messages of 0, 1, 20, 100 and 430 characters at the minimum
width and at 900 px, and the three literal captions ("Settings saved",
"API keys saved", "No settings changes") render whole at both; the width
pin against the parent, same script on both trees: `68154f5` grows to
3553 px on a 460-character status, resizes the window with it and keeps
the minimum after the message clears, HEAD stays at 611; a sweep of 3734
geometry, visibility, text and minimum-size facts across all seven tabs,
the Run Benchmark window and a pop-out differs from `68154f5` in one key,
the status label itself (a near-empty plain label pushed right by the
stretch against the eliding label taking the leftover space), which is
exactly what A2 changed; the results table with a 401-digit run and a
401-character model name across eight columns and three sort states each:
0 moves in 24 operations; and every one of the five benchmark tables
hands Tab on with an empty geometry diff, the fifth (`overview_table`)
covered by a probe the inherited set lacked. Two refutations of wording,
neither a code change: the claims file's "the label's
`minimumSizeHint().width()` does not change" -- measured 6 -> 198 px,
plateauing at the label's own width minus its margins -- while the layout
ignores that value through the `Ignored` policy, which is the guarantee
the entry states; and a message with embedded newlines moving the row
(five lines: Save at y=1123 instead of 1146, identical on the parent) --
boundaries' first finding, closed by unit 1, which also turns the
Benchmark tab's three-line stderr tail, clipped at the label's pinned
34 px, into one elided line with the whole text in the tooltip.

**The reach lens.** Confirmed on the real widgets: Tab leaving every one
of the five benchmark tables in the tab, in the Run Benchmark window with
Run Options collapsed and expanded (11- and 18-widget cycles reaching the
Run button and never the disabled Cancel) and in a pop-out; the export
status through a genuine refusal fired from a pop-out's Export (a
read-only destination -- the inherited probe's "failing" export had been
succeeding, because `atomic_write_bytes` creates missing parents) and the
recovery after it; the history readers through six hostile files opened
from the tray's prepared-hidden state, shown, loaded, opened in a window
and then damaged on disk while open, with the exact fallback numbers
(0 / 0 / 1 / 5 / 0) read at the store and in the Overview table and no
type-hostile file quarantined; the empty run through the real button,
thread and queued signal ("Benchmark finished with no cases. Nothing was
saved.", the warning colour, no file written); and the width pin on this
machine's two monitors and at the four simulated text sizes (720 / 813 /
917 / 1025, the documented numbers exactly), `_available_dialog_size()`
re-resolving after a move to the second screen. Two findings, both closed
here: copying the elided status line -- the failed save's message, the one
text worth pasting into a bug report -- gave its first 37 characters and
an ellipsis, while the tooltip holding the rest cannot be copied (`QLabel`
copies from its own text control); `ElidingLabel` now handles Ctrl+C and
its own context menu's Copy through `copy_message`, which puts the message
as written on the clipboard and a partial selection as selected. And a
delete or a clear that found nothing in the store returned before the
list refresh: the store re-reads the file for either, a file damaged on
disk while Settings is open is quarantined on that read, and the table
kept its rows for the rest of the session under "Selected benchmark entry
was not found." -- both early returns refresh the list now. The lens
caught a defect in an inherited probe itself: `setSelection` past the
text's end clears the selection, so "Ctrl+C copies nothing" was the
probe's doing. Recorded, not changed: after an empty run the Overview
reads "Status: Completed" beside "Nothing was saved"; and logical focus
can sit on a hidden Details page's table after an explicit `setFocus`,
which no sequence of ordinary actions produces (hypothesis). The plan row
of an empty run staying Pending is closed by unit 10's end-of-run pass
(it reads Skipped), and its escalation of the multi-line message -- 199
newlines moving Save by 255 px while the dialog's outer height stays at
1190 -- is boundaries' first finding, closed by unit 1.

**The lead's own verification run found a fourth thing.** The nine touched
test files run together (415 tests) failed once in
`test_starting_a_run_arms_the_case_list_and_the_progress_bar`: its `seen`
list held six entries, the first three recorded with the plan still
Pending. The producer was a test two files earlier:
`test_benchmarking_canary_with_auto_language_is_refused_before_the_run`
stubs the options builder with a recorder and lets the run start on a real
thread, and the dialog's worker collects the environment first -- 2-4 s of
PowerShell -- and only then calls the facade's `run_benchmark_cases`, i.e.
whichever fake the test running by then has installed, or the real process
launcher when none is. So every full-suite run so far launched a real
benchmark worker child through the facade from that test, and this once
the timing landed on a later file's fake instead. Not reproducible on
demand (the pair of files ran green three times, on the tree and on
`45f78a1`), which is what the timing says. Closed by a conftest fixture
that waits for a leaked `stt_app_local_benchmark` thread and fails the
test that left it, and by the Canary test patching an immediate thread,
the facade function and the environment query as the other run-starting
tests do; the detector's before/after is the proof, since the fix is in a
test.

**The full suite found a fifth thing, and could not reproduce a sixth.**
The first full-suite run on the thirteen unit commits (7 September)
failed two tests, both green in isolation and both green in a rerun of
the whole suite the same evening.
`test_hallucinated_windows_cannot_grow_the_transcript_without_bound` read
29 words -- four copies of one invented phrase appended on trust -- where
it bounds 12. The mechanism is the test's own: it called
`_maybe_emit_partial()` from the test thread after every push while the
stream worker, at a partial interval of zero, decoded every appended chunk
on its own, and nothing serializes two callers of that method because the
app has one. Both threads read the same `new_audio` slice before either
advanced `last_partial_size`, so `silent_seconds` counted every quiet
chunk twice, reached the 8 s window at 4 s of quiet, and the pause route
then measured the trailing window with the real speech still inside it and
appended the invented phrase once per decode. Forced with a barrier inside
the fake model: 20 appended windows and 169 words against 9 words with the
worker alone; the same shape as the suite's failure. Seven tests shared
the pattern (two more drive an idle worker's session from the test thread
and are safe). Closed as unit 14, tests only: `_push_and_decode` pushes a
chunk and waits for the worker's partial to have seen it, the seven tests
push through it, and an autouse detector fails a test whose partial
decodes ran on two threads for one session -- under six busy-loop
processes three of three runs of the old tests tripped it, the one idle
run did not, which is the flake reproduced as a named failure. The other
failure, `test_settings_dialog_scans_local_models_once_after_local_tab_is_selected`,
waited 2 s of `QTest.qWait(25)` for a 150 ms single-shot timer that fired
only in the module fixture's `processEvents()` at teardown (the captured
log shows the scan there and nothing during the wait). Not reproduced: ten
runs of the test under the same six busy loops, the suite's rerun and a
later full run all passed. Recorded as a hypothesis for wave 11 -- a
`WM_TIMER` starved by other messages, or a restart of the timer by a path
not found -- rather than changed.

**The record of these runs is partly from memory.** On 16 September the
session's scratchpad had lost every file written on 7 September (a
cleanup of the temporary directory; the directories remained, 232 older
files in deeper trees survived), among them the mutation round's output,
both suite outputs, the probes and the unit scripts. The numbers of the
7 September runs above are quoted from the session's own record; the
mutation round was rerun on 16 September with the two unit-14 mutants
added, and the commit list, that round and the suite run of 16 September
are rendered from disk in the paragraph below. The fourteen commits were
also re-created that day with SSH signatures (the signing setup dates from
14 September), so their hashes differ from the ones the wave-11 breakers
would have read on 7 September; their content is byte-identical.

**The commits and the mutation round.** 14 commits, one per unit:
`9f46ced` (keep the bottom status on one line), `aaae9be` (read the
environment's text fields like the rest, and no bool as a number),
`936635b` (a worker error without a message reads as the fallback text),
`e6fda3c` (write an int a double cannot hold exactly as text), `251dcfd`
(a history cap that is not a number keeps the default cap), `5f9c80c` (the
cancel drain reads what is queued before it looks at the clock), `ed41917`
(shutdown delivers the benchmark's handover and starts nothing else),
`d5388ec` (the first error the child reports is the one raised, on both
roads), `2a24525` (log a worker that survives every arm of the kill),
`81484ed` (mark a finished case on the row the runner announced),
`5265633` (copy an elided status line as the message it holds), `d9501b0`
(refresh the history list when a delete or clear finds nothing), `52f8e8d`
(a benchmark worker may not outlive its test), `672af6f` (the stream
worker is the only decoder of a streaming session), and this record
(`a3132c4`, extended by the commit adding this paragraph). 24 mutants, at
least one per fix, all detected on 16 September (in two invocations: the
runner died printing its 18th verdict -- a cp1252 stdout refused the
ellipsis in a test's assertion text -- so the remaining seven ran again on
their own; the 22 of 7 September were all detected too, per the session's
record). The full suite on the last unit commit, 16 September: 2681
passed, 1 skipped in 164.93 s (the two runs of 7 September: 2 failed and
2678 passed in 238 s, then 2680 passed in 268 s, 1 skipped in each).
Before anything was committed the unit scripts and the docs scripts were
replayed on a fresh export of `45f78a1`, which reproduced the working tree
byte for byte, and this paragraph is rendered by `docs_wave10_log2.py`
from the repository's log and the run outputs on disk.

### The 2026-09-12 external review (2026-09-16) - thirteen findings from another agent

**What it was.** A code review written by another agent (GPT-6 Astra)
against `45f78a1`, handed over as `2026-09-12-code_review.md` (the user's
file, kept out of the repository). Thirteen findings, F01-F13, each with a
proposed fix. Every one was treated as a hypothesis: three read-only
verifiers (groups B, C, D) and the lead (group A) reproduced them against
an export of `672af6f` with probes of their own before anything was
changed, and each verifier ran its probes on the export tree only. All
thirteen reproduced. Two came back sharper than written: F09, because the
Deepgram sender queue saturates at the 33rd buffered chunk with a
zero-cost sender -- 33 pushes finish in 45 us, a hundredth of the 5 ms GIL
switch interval, so the sender thread is never scheduled -- not on a send
timing; and F13, because with both `HF_HOME` and `HF_HUB_CACHE` set the
faster-whisper download (the library's own resolution, no `cache_dir`
passed for an empty Model Dir) and the app's "is it cached" check resolve
to two different directories, so the model is never found and every
dictation re-enters the download path. The units below are in commit
order; the paste rework (F01/F02/F07) has its own paragraph.

**F05/F06 -- the Edit target and the last-recording identity.** Group C
(Opus) drove the real controller through `make_controller` with the real
history and last-recording stores. F05: `edit_last_transcript` read
`_last_transcript` before the modal `TranscriptEditDialog.get_text` and
`_last_history_entry` after it, and `update_entry` locates the row by
value -- so a result B delivered inside the dialog's nested loop (a queued
signal emitted from a worker thread while a real `QEventLoop` spun, as the
probe did) put A's edited text into B's entry and left A's alone; the
recording hotkey is a native event filter, so a whole dictation fits
inside the dialog. The probe also found a second writer that moved the
text without the entry, `_report_background_insertion_failure`, beside the
one the review named (`_save_stashed_streaming_partial`); after either,
Edit offered the shown text and wrote the edit into the previous
dictation's entry, and the overlay's Insert button then paints a plain
Done that re-enables Edit. F06: `_mark_last_recording_completed` called
`mark_completed()` with no `expected_recording_id` while
`_persist_last_recording_audio` runs before the silence gate, so an older
batch job A finishing after a silence-gated recording B cleared B (16044
bytes of audio, the backup and the state file gone, `has_recoverable_recording()`
False); with `save_last_wav` on, B was stamped `completed` instead. And
because the gate submits nothing, A was the active token again and came
back as the live session -- in `history` mode its text was pasted. The
fixes: the entry is read before the dialog and the edit applied to it, a
pair that moved on keeps the newer result on screen; both takeover writers
go through `_set_last_transcript`, the job keeps its background delivery's
entry, and a coalesced paste offers no entry to edit; the completion and
foreground failure marks carry the job's `source_recording_id` (an empty
id keeps the unconditional write -- the store could never match ""); and
`_is_foreground_transcription` keeps a history-demoted job in the
background, which is the one behaviour decision in this unit: the user's
mode declined that paste, and `insert` mode is unchanged. Ten tests in
`tests/test_controller.py`, the gated-recording ones with a transcriber
held on a worker thread and the real stores. The fake store in
`tests/conftest.py` had to learn the keyword, or every controller test
died with a `TypeError` -- the trap group C named in advance.

**F01/F02/F07 -- the paste transaction.** The review proposed raising the
160 ms restore delay; the user declined that in advance, and the measurement
says why it would not have helped. The lead's own probe
(`probe_wm_null_order.py`: a message-only window on its own thread, its
handler kept busy for 300 ms by a posted message, a WM_KEYDOWN posted behind
that, then WM_NULL sent with `SendMessageTimeout`) answered WM_NULL at
0.302 s and dispatched the keystroke only afterwards -- sent messages are
retrieved ahead of posted and input messages, so the readiness gate that
preceded the restore never said anything about the keystroke, and the 160 ms
sleep was the whole barrier. The field log of the same day has the loss:
`text_insertion outcome=success chars=326` 196 ms after the transcription
finished, into an Electron window while pytest pinned the CPU, and the same
326 characters inserted again by hand 4.5 s later (the user's settings: batch,
Cohere, `paste_mode auto`, `keep_transcript_in_clipboard` off,
`immediate_background_insert` on). F02 was confirmed by reading: the counter
was read in a second call after the write. F07 likewise: nothing re-read the
foreground between the transaction start and the keystroke, and the modifier
wait alone is up to 1.5 s. F12 was confirmed on the user's own clipboard,
which held nine formats (`DataObject`, `CF_UNICODETEXT`, `CF_TEXT`,
`HTML Format`, `text/markdown`, an ODT format, `Ole Private Data`,
`CF_LOCALE`, `CF_OEMTEXT`) of which one is restored; it is the next unit. The
design was the lead's (the brief in the session's scratchpad, its content in
the AGENTS.md entry): the restore leaves the call and runs on a timer thread
after 1.5 s, guarded by a content check and a 10 s budget; the marker is read
inside the write; the foreground is snapshotted before the modifier wait and
re-read before the keystroke; one log line per transaction and one per
restore outcome. Rejected on the way: an owner window for delayed rendering
(a pump-less owner blocks other programs' `EmptyClipboard`, and clipboard
history renders every format anyway), a UI Automation read-back, and any
fixed delay on the Qt thread. An Opus implementer built it on an export of
`4416e1c` with 16 tests written first (31 failing-first runs, one per test,
tabled in its notes; twenty of them fail only at the new constructor keyword,
so it probed the four behaviours against the old source directly: the old
code pasted a stranger's content and restored over it when the counter
matched, never read the foreground, and slept `[0.02, 0.16]` on the calling
thread with the restore inside the call). Its own negative control reverted
each of 14 pieces and every one was caught. Six deviations from the brief,
each argued in its notes and accepted by the lead: the record carries the
scheduler handle; the transaction is split into two methods so one `finally`
can write the log line; a scheduler that cannot start a thread leaves the
record pending instead of raising; the post-keystroke contention check stays
on the WM_PASTE road only; `get_foreground_window` declares its `restype` on
the module's own `user32`; and two extra tests pin the default daemon timer.
Measured cost: two content reads per paste where the old fast path read the
counter, i.e. two more clipboard opens, each a chance for a retryable
contention abort under an aggressive clipboard manager. Not measured, and
not measurable from here: whether 1.5 s is enough for a loaded Electron
target (the budget and the content check are the answer to that, not the
delay), the counter's increment point, and anything behind a real
`SendInput`. The lead applied the patch on top of the F05/F06 unit with a
three-way merge (one conflict, both test blocks appended to
`tests/test_controller.py`), read the transaction against the design, and
ran the eight inserter and controller test files (554 passed).

**F08 -- an extensible WAV decoded as integer PCM.** Group D (Sonnet)
built three files from raw bytes -- classic float, extensible float with
`KSDATAFORMAT_SUBTYPE_IEEE_FLOAT`, extensible PCM16 -- and imported the
real `decodeWavFile` into a Node process: classic float exact, extensible
float `0.001 -> 0.4571250081062317` (largest error 0.503), extensible
PCM16 exact, because line 246 read `audioFormat === 1 || audioFormat ===
65534` as PCM and never touched `SubFormat` or `cbSize`. The reach is the
Import Audio tab and the benchmark, both of which hand a user's file path
to the runner as it is; the app's own recordings are classic PCM. The
design was the lead's (fmt >= 40 bytes, cbSize >= 22, the SubFormat's
first u32 as the format code, everything else rejected in the module's
existing wording) and an Opus implementer (unit `small`, with F11 and
F13) wrote the two tests first on the untouched tree: the extensible
float file off by 0.5029140710830688 against the classic one, and the
three malformed headers -- a truncated extension, a short `cbSize`, an
unknown SubFormat -- decoded silently to numbers. Its negative control
reverted the chunk-size check, the `cbSize` check, the SubFormat
whitelist and the dispatch itself, and each was caught by its own
assertion. One thing it deliberately left open, recorded in the AGENTS.md
entry: `cbSize` is not compared with the chunk's real size, because the
22 bytes that are read are present either way and Windows accepts such
files. The fixtures are synthetic; no real recorder's file was decoded.

**F11 -- an API key change reported as saved while the old key stayed
active.** Group D's probe drove `KeyringSecretStore` with a backend whose
read works and whose write raises, the fallback enabled: no exception,
keyring A, fallback file B, `get_api_key -> A`, source `keyring`, and the
same after the keyring recovered. The existing `FailingKeyringBackend`
fails read and write together -- the machine with no credential store at
all -- so no test had ever split the two. The lead's design: re-read the
keyring after the refused write and raise without writing the fallback
while it still holds a different key. The implementer (unit `small`)
wrote four tests first: the refusal failed on the untouched tree with
`DID NOT RAISE`, and three boundary tests -- a write that raised after it
landed, a first key into an empty keyring, a keyring whose read also
fails -- pass on the baseline by construction and earn their place
through its negative control, where removing the `stored is None` arm
fails ten tests, seven of them existing ones, because every
`FailingKeyringBackend` test then raises instead of writing the fallback.
It kept the re-read to the primary service name and reported the gap in
its notes with the concrete sequence: a key living only under a legacy
service name -- an upgraded install whose migration write never
succeeded -- is read before the fallback file too, so the refusal missed
it and the save was reported. The lead widened the re-read to every name
`get_api_key` consults (one more test, `DID NOT RAISE` on the unwidened
code), because the condition of the finding, a keyring that refuses
writes, is the same one that makes the legacy migration fail and the
legacy key permanent. The dialog files were not run by the implementer;
it read the failure arm (the provider is left out of `changed`, the field
is not cleared, the message reaches the status line), and the lead ran the
two dialog files that exercise that line
(`tests/test_settings_dialog_connection.py`,
`tests/test_settings_dialog_mode.py`) after correcting its generic advice,
which told the user to enable a fallback the refusal only happens with.

**F13 -- the Hugging Face cache directory resolved in the wrong order.**
Group D read the installed `huggingface_hub` 1.8.0 (`constants.py`
lines 132-157) as the primary source and ran one child interpreter per
environment combination: the app and the library disagree for "both
set" (app `<HF_HOME>/hub`, library `<HF_HUB_CACHE>`) and for
"XDG_CACHE_HOME only" (the app ignores it), and agree otherwise. The
sharper consequence is the verifier's: with an empty Model Dir the real
download is the library's resolution and the app's "is it cached" check
is its own, so the model is never found where it was written and every
dictation re-enters the download path; the ONNX path is self-consistent
and the download coordinator keys its lock directory off the same
helper. The lead's design: one function returning the library's constant,
imported lazily, both private twins deleted. The implementer (unit
`small`) hosted it in `local_webgpu_asr`, the module the other already
imported from, and had `local_faster_whisper` import it at module scope
so the 29 patch targets in three test files only had to be renamed;
measured the cost as an A/B over three warm runs (importing
`local_faster_whisper` alone: 231 -> 248 modules, 0.119-0.134 s ->
0.130-0.140 s, `huggingface_hub` still not imported by either module);
wrote the six-case subprocess test first ("both set" and "XDG only"
failing on the old resolution, measured through a temporary copy of the
file under the old name, since the new name does not exist on the
baseline); and found the `conftest.py` docstring claiming the old
helper "reads these variables at call time", which it corrected with
the measured reason the isolation still holds. Its negative control put
the old order back, put a twin back into `local_faster_whisper`, and
had the coordinator resolve the cache on its own; each was caught, the
twin by the test asking both modules. It reported a third copy of the
old order in `scripts/import_model.py` as out of scope; the lead folded
it into the unit (the script calls the app's function through the
module, one test patches that function and expects the script's answer
to move, failing first against the script's old body).

**F12 -- the clipboard restore kept the text alone.** Confirmed on the
user's own clipboard (nine formats, one restored; the paste paragraph
above). The lead's design (the brief `CLIPBOARD_FORMATS_DESIGN.md` in
the session's scratchpad, its content in the AGENTS.md entry): every
HGLOBAL format copied as raw bytes inside the one clipboard open, the
GDI-handle formats, the private ranges and the OLE bookkeeping formats
skipped, two size caps, the restore setting every format in order. An
Opus implementer built it on an export of `f20fdbc` with 13 tests
written first -- each failing on the untouched tree on the missing
`formats` attribute, the missing constants, or a restore that set only
the text -- driving the real backend against a fake
`win32clipboard`/`user32`/`kernel32` whose blocks are real ctypes
buffers. Its negative control reverted 21 pieces one at a time and each
was caught, two only after a test was added for it: the repeated-id
guard in the enumeration (the fake cycles forever and gives up after 50
calls, so a missing guard fails instead of hanging the suite) and the
enumeration's own failure guard. It recorded a methodological trap on
the way: a mutation that does not parse makes pytest report a collection
error with no FAILED line, so a control script reads "0 failing" for a
piece nothing tested. Six deviations, each argued and accepted: a failed
enumeration is non-fatal (a text-only capture rather than a failed
paste, on a road that did not exist before); a third log line for the
counted skips; both new lines at WARNING; the text written separately
when its format was not set; the caps read as module globals so a test
can lower them instead of allocating 256 MiB; and the truncation line's
numbers including the format that tripped the cap. Measured: pywin32
build 312 raises error 87 from `GetClipboardFormatName` for every id
below 0xC000, which is why names are asked only from there up; the copy
cost (0.4 / 3.2 / 11.6 / 24.0 ms for the capture at 4 MiB / 32 MiB /
128 MiB / 256 MiB, the restore's write at roughly half). Not measured,
and put to the user as the one hand check before a release: a real
clipboard. The lead applied the patch on top of the F13 unit, ran the
six inserter and controller files, and rewrote the known limitation
from "Unicode text only" to what remains unsupported.

**F03 -- a stop retired the session it was finalizing**
(`_submit_stream_finalize`). The Opus implementer reproduced the review's
claim on the real Deepgram provider with a fake socket: a stop pressed inside
the handshake bumped the generation and cleared the buffer, the connect
thread's flush then failed its generation check, and the finalize worker
joined that thread and stopped a provider that had been handed nothing of the
20 buffered chunks -- 0 binary frames on the socket, an empty transcript, and
because an empty transcript is the silent-success branch, "Done / No speech
detected" with the recording marked completed and deleted at the default
retention. The fix leaves the generation and the buffer to
`_reset_streaming_state` and adds `_stream_finalize_pending` so the late
success signal does not paint "Speak now" over a dictation the user had ended;
four tests (the stop, the abort that must still drop the buffer, the muted
repaint, the next dictation's handshake still reporting connected). The lead's
review checklist asked what a handshake that fails *after* the stop now does,
since the kept generation lets its failure signal through; the implementer
left the `not ok` arm unchanged and flagged the question. The lead wrote that
scenario as a test first, and it failed on the delivered patch with two Error
paints for one dictation: the connect signal's report of the invalid key, then
the finalize worker's `stop_stream()` refusal, "Streaming session is not
active", painted over it with a second `mark_failed`. The fix is one reporter:
the connect thread records the cause under the lock before it emits, the
finalize worker reads it after the join (which orders the two) and raises it
as its own failure after a best-effort abort, and the slot's `not ok` arm
returns while the flag is set. A second lead test covers the flush-failure arm
of the same record, where the provider's session is published and is torn down
before the report. The four controller files: 464 passed.

**F04 -- a retired session's error tore down the live one.**
`stream_runtime_failed` carried only the text, so `_on_stream_runtime_failed`
could ask nothing but "is anything live", which an ordinary batch recording
answers yes to; the implementer measured the real Nemotron worker firing
`on_error` for an aborted run and the controller stopping the microphone of
the batch recording started since. Two parts, delivered together: the signal
carries the session's token (a closure per handshake, and a
`_stream_session_token` cleared by every session end and distinct from the
connect token a detached aborter still reads), the slot drops a stale token
ahead of the activity test it keeps; and the Nemotron `except` arm skips
`on_error` after an abort, as its two normal exits already did. The
implementer's third find on the way: the flag that silences the audio callback
after a failed handshake was written with no generation check while the buffer
drop beside it had one, so a cancelled session's late failure made the next
dictation deaf (`_retire_failed_stream_connect`, one guarded write). The
lead's part: the patch conflicted with the S2 fix at the connect thread's
`except` arm and at the connect signal's `not ok` arm, and both were resolved
by keeping both sides -- the guarded retire, then the recorded cause, then the
emit; the finalize-pending return, then the token-bearing report. Seven tests
across `test_controller_coverage.py`, `test_controller_queue.py` (whose six
call sites now pass the live token) and `test_local_nemotron.py`; the five
files: 484 passed.

**F09 -- the preconnect flush burst through Deepgram's send queue.** The
implementer measured what the review had reasoned: 33 `put_nowait` calls
complete in about 45 us, a hundredth of CPython's 5 ms switch interval, so
during the flush of a handshake's buffered audio the sender thread never ran,
the 32-chunk queue overflowed at chunk 33, and the dictation failed on a
socket that had just connected -- 3.2 s of queue against a buffer that may
hold 62.5 s, i.e. any handshake longer than about three seconds.
`push_audio_chunk(chunk, *, block_timeout_s=None)` on the base class and all
nine implementations: `None` keeps the PortAudio callback's nonblocking path,
a number is a caller on a thread that may wait, and only the flush passes one
(`STREAMING_PRECONNECT_FLUSH_PUT_TIMEOUT_S`, 5 s per chunk). Deepgram waits
with `_stream_lock` released, because `abort_stream` takes that lock from the
Qt thread; the flush re-checks the generation between chunks so a cancelled
session stops within one budget. Three controller tests (a 6 s buffer at the
real bound of 32; only the flush asks the provider to wait; a cancel stops the
flush between chunks) and three Deepgram tests (the wait drains; a drain that
never comes fails after the budget; the wait does not hold the lock -- the
last a false pass on the baseline, as the implementer noted, since the
baseline never waits). The lead corrected one sentence: the patch said whether
AssemblyAI's SDK bounds its writer queue "could not be established offline",
but the SDK is installed -- `assemblyai/streaming/v3/client.py` of 0.64.33
builds an unbounded `queue.Queue()` -- so ignoring the budget there is right,
and the docstring now says why. The seventeen provider and controller files:
1072 passed.

**F10 -- a store held by another program was read as empty and written back.**
`load_json_with_backup` answered "missing" for a read that raised `OSError`,
the same word it uses for a file that is not there, so every store loaded its
empty default and the next read-modify-write put that default plus one entry
over the user's data; the transcript history quarantined both files first. The
Opus implementer measured it: five entries, both files held open, one appended
dictation, and the five survived only as `.corrupt.*` copies. Its patch gave
the loader a third answer, `SOURCE_UNREADABLE`, every store a
`_last_read_unreadable` flag whose read-modify-write paths raise
`StoreUnavailableError` (an `OSError`, so the existing disk guards catch it),
`SettingsStore.save` a probe of its own because the dialog merges onto a fresh
load and the overlay saves without one, and `mark_completed` a refusal in
place of the orphaned-audio fallback that deleted a recording asked to be
kept. The lead's review of its caller table sent it a second round: the Qt
call sites that let the refusal escape into a slot (it found and guarded ten,
three beyond the list, two of them reachable only through the third item),
`export_to_file` refusing so an unreadable history no longer replaces the
user's previous export with `[]`, and a primary that exists but cannot be
opened beside a backup that parses being answered from the backup and never
quarantined or republished (`SOURCE_BACKUP_PRIMARY_UNREADABLE`), because the
two copies were never compared. It measured on the way that PySide6 prints a
slot's exception to stderr and returns, which in a windowed build is a button
that does nothing. The lead applied both patches onto the streaming commits
without conflict, ran the store and controller batch (966 passed) and, one Qt
process at a time, the two dialog files carrying the four tests the workspace
could not run (201 passed).

**The commits and the mutation round.** Eight commits after the two pushed
ones, one per unit: `47bc304` (F08, an extensible WAV decoded by its
SubFormat), `a11ddab` (F11, a refused keyring write over a held key is
refused), `7640563` (F13, one default Hugging Face cache directory), `c52ea82`
(F12, every copyable clipboard format captured and restored), `b556b08` (F03,
a stop no longer retires the stream it finalizes), `86cd4ae` (F04, a retired
session's runtime failure is ignored), `fb28f4c` (F09, the preconnect flush
may wait for Deepgram's queue), `467788f` (F10, an unreadable store file is
never written over), and this record. Mutants, run by the lead against the
real tree with a restore in a `finally`: F08 5 of 5 detected, F11 5 of 6 (the
survivor changes only which exception's wording reaches the user with the
fallback disabled), F13 4 of 4, F12 11 of 11, F03 8 of 10 (the two survivors
remove the generation guards on the recorded connect failure, which no
reachable state distinguishes: the record is cleared at every handshake start
and every session reset, and no handshake can start while a finalize is
pending), F04 6 of 6, F09 4 of 5 (the survivor drops the `_stream_error`
record of a timed put that ran out of budget, which nothing reads because the
finalize aborts the stream on that road), F10 10 of 10 -- 53 of 57. One runner
failure on the way: the restore's `write_bytes` raised `OSError 22` once on
Windows and left the mutant in the tree, caught by the `git status` that
follows every run. The full suite on `467788f`, 16 September: 2804 passed, 1
skipped in 155.26 s.

### Wave 11 (2026-09-16) - the tenth wave, on the review fixes

**Range.** `45f78a1..d992677`: unit 14 of wave 10 (the stream worker as the
only decoder) and the thirteen fixes of the 2026-09-12 external review. Four
Sonnet breakers, one per lens -- boundaries, concurrency, facts, reach; layout
dropped, because no unit in the range changes a widget's geometry -- each on
its own export of `d992677`, against 59 written claims, told nothing of what
was changed or why. Every finding below was reproduced by the lead with the
breaker's own probe on the real tree before anything changed: the two
concurrency probes as pytest files against the real controller, the two
boundaries probes as scripts against the real stores, the reach finding by
reading the three setters the probe named, the two facts findings with the
same name diff and grep the breaker used.

**The concurrency lens: two windows in which the finalize was not the one
reporter.** The F03 fix made the finalize worker the single reporter of a
handshake or a flush that fails after the stop, and left the sibling road
open: a *runtime* failure of the live session -- the provider's `on_error`,
fired by a socket that died -- arriving while the finalize is pending. The
stop does not retire that callback (the provider clears it only when its own
`stop_stream()` takes the lock, and before that the worker is still queued or
still joining the flush), and `_on_stream_runtime_failed` read neither
`_stream_finalize_pending` nor the job: the token was the live session's and
`_streaming_recording` still True, so `_on_transcription_failed` painted
Error, marked the recording failed and ran `_reset_streaming_state` under the
worker, which then delivered its transcript as a second, competing success
(measured: Error, then Done, `mark_failed` and `mark_completed` for one
recording; `test_stray_runtime_failure_race.py`). The slot now returns while a
finalize is pending, because every provider's `stop_stream()` already answers
a dead socket with the text it has or, having none, with the failure it
recorded -- Deepgram and AssemblyAI both end in `if error and not text:
raise`, the two local runtimes read `result.error` at stop. The second window
is the join bound: `_await_stream_connect` waits
`STREAMING_CONNECT_JOIN_TIMEOUT_S` for the connect thread and the worker then
called `stop_stream()` beside a thread still running. Against a sender that
stopped draining the flush was still waiting a budget per chunk, the stop
retired the provider's queue, and the transcript delivered as Done was the
audio handed over before the bound -- measured with the bound patched to 50 ms
and the first push held: `chunk1` delivered, chunks 2 and 3 never sent, not
even after the release, a warning in the log the only trace
(`test_join_bound_exceeded_race.py`). The F09 entry had recorded that bound as
accepted, without the word that mattered: silent. `_await_stream_connect` now
answers whether the thread finished, and the worker aborts the stream when it
did not -- the abort is also what unblocks a Deepgram handshake parked in its
connect wait -- and raises a failure naming the bound, so the recording stays
kept as the last recording, the text so far is saved, and the retired thread
pushes nothing more. On a handshake still running the same road replaces
"Streaming session is not active", which named nothing the user could act on.

**The reach lens: three refusals nobody heard, and a probe that cannot see a
renderer.** The F10 unit guarded ten Qt call sites of the store's refusal and
missed the three the reach lens found by grepping for `_settings_store.save`
in the controller: the overlay's opacity slider, its pin button and its Lang
menu save straight to the store through `set_overlay_opacity_percent`,
`set_overlay_always_on_top` and `set_language_mode`, each of which caught the
refusal with a bare `except Exception` and a log line -- so the session kept
the new value, the file the old one, and the user learned which was real at
the next start (the probe: a real `SettingsStore` under
`files_no_read_gets_past`, in-memory opacity 40, on disk 70, overlay states
unchanged, `logger.exception` called). They report through
`show_overlay_error` now, "<what> was not saved." ahead of the store's own
sentence, keeping the in-memory value as every refused save keeps what the
user chose. The lens's second item is a hypothesis it labelled as one: for a
Chromium or Electron target the focused window is a
`Chrome_RenderWidgetHostHWND` pumped by the browser process's UI thread, so
the deferred restore's `WM_NULL` round trip answers for that thread and not
for the renderer whose paste handler asks for the clipboard later; with a fake
backend that separates the two, a renderer reading 150 ms after a probe that
already answered found the restored content. Nothing in the paste-transaction
entry claimed otherwise -- there is no Windows API for "the target read it" --
and it is recorded under Known limitations with the two facts that bound it:
1.5 s where the predecessor had 160 ms, and `keep_transcript_in_clipboard`
closes it.

**The boundaries lens: a blank answer, and a twin.**
`KeyringSecretStore._get_keyring_value` returned `str(value)` for any
non-`None` answer, and `keyring.get_password` may answer "" for a credential
with an empty blob. Read as a value, "" was returned by `get_api_key` without
a look at the fallback file, counted by `has_api_key`, reported as "keyring"
-- and the F11 guard, whose docstring names `None` and the new key as the two
answers that proceed, took it for a previous key and refused the fallback
write: the probe shows `set_api_key` raising "still holds the previous one"
over a keyring that held nothing, the fallback file empty, `get_api_key`
answering "". A blank answer is `None` now, at the one reader every path goes
through, so the readers and the guard cannot disagree. Whether a shipped
backend answers "" was not measured; the input is legal under the interface's
own type. The twin is outside the range and recorded rather than fixed:
`TranscriptHistoryEntry` compares by value and `update_entry` /
`delete_entries` locate their row with `list.index`, so two rows equal in
every field -- the same second, text, engine, model, mode and an empty
recording id and audio path -- are one row to Edit, and the edit of the second
lands on the first (the probe, on the real store). The rows are equally
indistinguishable to the user, the app never writes such a pair itself since
every recording carries its id, and telling them apart would need an id in the
schema.

**The facts lens: two numbers.** The F05/F06 paragraph above said "Eleven
tests"; the name diff of `b567b3c` and `aadc075` against their parent adds ten
`def test_` lines and removes none (the same diff reproduces every other count
in the review section to the digit). Ten now. And the insert-offer entry said
"five raise sites of `TextMayHaveBeenPastedError` ... four literal and one
through the `combined_error` alias": there are six, because
`_ClipboardContentionAfterPaste` (line 1044, since `d4ccaf3` of 23 August)
inherits from the class and its raise is as invisible to a grep for the name
as the alias is -- and the sentence itself came from `6822434`, the wave-6
docs commit of 5 September (17:17), which replaced the "four raise sites" of
`ab666db`, the wave-4 facts corrections of the same day, thirteen days after
the subclass existed (this paragraph attributed the sentence to `ab666db` for
one round, on the wave-11 facts breaker's word; the wave-12 facts lens ran
`git log -S` on it). The wave's own claim CP.9 had the right sum. AGENTS.md
and the painter's docstring say six.

**Refuted or judged, with the reason.** The concurrency lens traced and held
five: a `_reset_streaming_state` racing `_record_stream_connect_failure` (the
reset's clear is unconditional and lands last in every interleaving -- last
only while nothing cancels: wave 12 found the cancel's reset landing while the
worker is still parked in its join, and closed it), a cancel while the flush
sits in a timed put (the shipped tests, re-run), two flushes of one buffer
(the swap under the lock), the daemon restore timer against `shutdown()` (both
lock orders), and a store read racing a write across two store objects
(`lock_for_path` is one lock per resolved path). The boundaries lens refuted
six by probe: the restore delay and max-wait edges (`abandoned_busy` exactly
at the bound, negative budgets clamped), the `cbSize` and fmt-size edges
against the real Node decoder (40/39, 22/21, 65535 accepted as documented),
the clipboard's private and GDI ranges and both caps at their exact bytes,
`block_timeout_s` of `None`, 0, negative and NaN against the real Deepgram
push, the loader's trichotomy at 0- and 1-byte files, and the empty recording
id at every call site. The reach lens ran 861 existing tests on its export and
held the Settings dialog's own Save (it reports through the status line), the
C05/C06, C03/C04 and C11 claims, a whole paste over a bitmap plus a
private-range companion (the bitmap and the text back byte for byte, the
private format left by design), and the extensible WAV under a real Node. The
facts lens confirmed every constant, log line, message text and library fact
it could reach and could not settle the paste unit's "31 failing-first runs",
which sources itself to notes outside the export. H-150ms was carried and not
exercised: its file is a dialog file.

**The commits and the mutation round.** Four commits, one per unit: `4ed5fd6`
(a runtime failure after the stop is the finalize's to report), `7934c3c` (a
handshake the stop outlives fails the finalize, never shortens it), `2bba644`
(the overlay's own controls report a settings save the store refused),
`070f5cd` (an empty keyring answer is nothing stored), and this record. Eight
mutants, one to three per fix, all detected: the finalize-pending gate removed
and the gate widened to every live failure; the timed-out join answering True,
the abort dropped before the raise, and the abort kept with the stop still
running; the report painting nothing and one setter left silent; and the blank
answer read as a value again. The full suite on `070f5cd`, 16 September: 2813
passed, 1 skipped in 157.87 s.

### Wave 12 (2026-09-16) - the eleventh wave, on the wave-11 fixes

**Range.** `d992677..b51f4a4`: the four wave-11 fixes and their record. Three
Sonnet breakers -- concurrency, reach, facts; boundaries dropped, because the
range adds no input surface -- each on its own export of `b51f4a4`, against 19
written claims, told nothing of what was changed or why. Every finding below
was reproduced by the lead with the breaker's own probe on the real tree
before anything changed: the concurrency probe as a pytest file against the
real controller (2 failed, 1 passed), the reach probe likewise (3 failed, 5
passed), the facts findings with `git log -S` and `git show`.

**The concurrency lens: the record a cancel erased.** The F03 fix made the
finalize worker the one reporter of a handshake that fails after the stop,
through a record the connect thread writes and the worker reads after its
join; wave 11 extended that to runtime failures and to the join bound, and the
wave-11 concurrency lens had traced `_reset_streaming_state` against
`_record_stream_connect_failure` and held it, on the reasoning that the
reset's clear lands last in every interleaving. It lands last only while
nothing cancels. A cancel during the pending finalize -- the hotkey or the
queue row's X, both through `_request_job_stop` -- runs that reset while the
worker is still parked in its join: the reset cleared the record and bumped
the generation the record was gated on, so a failure arriving after the cancel
was refused and one recorded before it was wiped, and either way the worker
found nothing, called `stop_stream()` on a session never published and
delivered "Streaming session is not active" -- as a background failure, since
the cancel had cleared the active token: a tray notification and, with no
session owning the overlay, an Error painted over the clean "Transcription
canceled." -- for a handshake that had failed on an invalid key
(`test_cancel_erases_connect_failure.py`, event-driven, both roads; the lens's
control test shows the sibling road immune, because a `stop_stream()` failure
lives in the provider's own raise). The record is now keyed by the handshake's
generation, written unconditionally, consumed only by the finalize that joined
that handshake, left alone by the reset, and pruned at the next handshake's
begin to what a registered job can still read -- a dict rather than a slot,
because after the cancel the user may dictate again while the first finalize
is still parked and that handshake may fail as well, which one slot answered
with the newer failure alone. Whether a cancelled finalize's failure should be
reported at all was not reopened: a cancelled job that fails is reported as a
background failure by the standing rule, and the cause is what the report is
for.

**The reach lens: a refusal painted over a live recording.** The wave-11
report of the overlay's own controls went through `show_overlay_error`, which
-- unlike `show_idle_status` and `show_overlay_notice` -- had no session
guard, and the opacity slider and the pin button stay enabled while recording
(the Lang button is disabled in Listening and Processing, so its road is the
same and its window closed by the UI). A save refused by a locked
`settings.json` mid-dictation replaced "Listening" with "Error" while the
microphone kept recording underneath, and in batch mode nothing repaints
"Listening" before the stop; over a transcription in flight the same paint
replaced "Processing" for a job that had not failed, and its result overwrote
the Error a moment later (`test_reach_probe_wave12.py`: three of eight
failing, on the real `SettingsStore` under `files_no_read_gets_past`). The
tray's "No transcript available to copy yet." and the re-paste refusals took
the same road. `show_overlay_error` now hands an error raised while
`_overlay_session_active()` to `busy_overlay_error`, shown by
`main._connect_tray_notifications` as a tray notification under the app's name
beside the two reports that already took that road; the wiring moved out of
`run()` so a test pins it by emitting the signals at a fake tray. The lens
confirmed the rest by probe: a pending insert offer survives the refusal
report; a runtime failure suppressed during a pending finalize leaves exactly
one history entry, with the partial rescued and the recording marked failed,
or one entry and one delivery with text; a handshake the stop outlives fails
cleanly and the cached transcriber carries a second dictation. Its own first
version of that last test raised an `IndexError` from an unfaithful double,
refuted by reading `abort_stream` -- an artifact, recorded as one.

**The facts lens: two sentences of the Wave 11 section.** "Eight mutants, two
to three per fix" -- the keyring fix has one; one to three now. And the "five
raise sites" sentence was attributed to `ab666db`, the wave-4 facts
corrections of 5 September, which said "four raise sites"; it came from
`6822434`, the wave-6 docs commit of the same day (17:17), verified with `git
log -S"five raise sites" -- AGENTS.md` and `git show` of both. The lead had
taken the wave-11 facts breaker's attribution without running that command;
both sentences are corrected in place above. Everything else held: the four
fix units against the source, the suite delta of nine tests reconciled to the
four files, every constant and message character for character, and the
thirteen review fixes traced.

**Refuted or judged, with the reason.** The concurrency lens held W1 at two
instants beyond the shipped suite -- the provider's `on_error` while the
finalize worker is still queued behind another job, and racing the worker's
own terminal signal -- and well after the session's teardown (a pure no-op);
W1.4 against the real `DeepgramTranscriber` in three timings (text before the
death returns it, none raises the recorded error, an error on a still-active
session raises at the stop; AssemblyAI by source inspection only); W2.5 with a
fake socket that never opens, including a new dictation started on the same
cached instance while the retired connect thread is still parked (no refusal,
no stray repaint); and W2.4 by re-running the shipped tests on its export. The
reach lens held the pending-offer preservation, the Idle-state paint, the
one-history-entry rule for both dead-socket shapes and the second dictation
after an outlived handshake; W4 it traced through
`settings_dialog_persistence` rather than ran, the dialog files being off
limits to a breaker. Not exercised by either: the local runtimes' equivalent
of W1.4, AssemblyAI's SDK live, a natural rather than event-driven occurrence
of the cancel race, and D.1-D.4 by anyone but the facts lens.

**The commits and the mutation round.** Three commits: `4b8811c` (a cancel
during the pending finalize keeps the handshake's failure), `3e5db5b` (an
overlay error raised during a live session goes to the tray), `27dc9af` (the
re-paste refusal's recording test moved to the tray road), and this record,
which also corrects the two Wave 11 sentences above and the race that section
recorded as held. Seven mutants, all detected: the reset clearing the records,
the record gated on the live generation again, the begin clearing every
record, one slot for every handshake; the session guard removed, the guard
dropping the error silently, the tray wiring left out. **The full suite on
`3e5db5b` was red**, 1 failed, 2822 passed, 1 skipped in 180.74 s:
`test_repaste_last_transcript_blocked_while_recording` pinned the overlay road
for "Finish the current recording before inserting the last transcript
again.", one of the `_repaste` refusals the fix reroutes, and after the fix
the lead re-ran `test_controller.py`, `test_main_signals.py` and
`test_controller_queue.py` but not `test_controller_coverage.py`, where that
test lives; the mutation round could not show it either, since a mutant is
judged by the tests named for it. The test asserts the tray road now. Rule for
the lead: a change that moves a message is followed by a grep of `tests/` for
that message, and every file the grep names is re-run before the commit. The
full suite on `27dc9af`, 16 September: 2823 passed, 1 skipped in 178.38 s.

### Wave 13 (2026-09-16) - the twelfth wave, on the wave-12 fixes

**Range.** `b51f4a4..92c5c50`: the two wave-12 fixes, the test commit that
followed the red suite, and their record. Three Sonnet breakers --
concurrency, reach, facts -- each on its own export of `92c5c50`, against 16
written claims (X1.1-X1.6, X2.1-X2.6, D.1-D.4), told nothing of what was
changed or why. The wave-12 mechanisms held: the concurrency lens drove the
keyed record through both cancel roads in both orders against the real
`DeepgramTranscriber` behind a fake socket, raced the prune against the record
from real threads for 200 rounds, shut the controller down while a finalize
sat in a real `Thread.join`, and combined the join bound with a cancel, and
found nothing; the reach lens re-ran the shipped tests and held X2.1-X2.5 by
probe, including the tray message's title, icon and timeout. Every finding
below was reproduced by the lead with the breaker's own probe on the real tree
before anything changed: the reach probes 2 failed of 2 and 1 failed of 2, the
facts probe 1 failed of 1, the concurrency probes as reported.

**The reach lens: a re-paste during a transcription in flight.** `_repaste`
refused a recording and a stream and not a foreground transcription in flight:
with the microphone closed and the result not yet delivered, the tray's
"Insert transcript again" and the re-paste hotkey passed its guard, pasted the
previous dictation -- `_last_transcript` has not moved on yet -- and painted
"Done" with that older text over "Processing" for a job that had not finished;
a paste that failed there painted "Error" over it through the inserter's own
handler -- of the three `_insert_text_at_target` calls that leave
`show_overlay_error=True`, the only one outside a job's own delivery
(`test_reach_probe1_repaste_clobber.py`, both shapes). The guard now refuses
while `_active_request_token` is set, through the tray road like the other two
refusals; refusing rather than pasting quietly was the lead's call, because
the text the user would get is the previous dictation's and the job's own
result pastes itself a moment later. The lens's third finding was the two
cancel roads leaving the last-recording store in different states: the hotkey
marks the recording canceled and the queue row's X did not, because the job it
stops is background from then on and a background failure marks nothing, so
the store kept "transcribing" for a job that had ended. The consequence the
lens drew -- a recovery prompt at the next start missing its "Last error" line
-- is wrong: the prompt reads the status only for "failed", so neither road
showed one, and the difference lived in the state file alone. Closed anyway,
as a P4 that takes minutes: `_request_job_stop` marks on every road through
`_mark_job_recording_canceled`, keyed by the job's recording id so the X on an
older row never relabels the newest recording, and a job whose id is unknown
is marked only while it is the foreground one, which is what the hotkey always
did.

**The facts lens: a reveal on the tray road.** `_repaste`'s no-window refusal
called `_reveal_overlay_result` on the line after `show_overlay_error`, so
during a session -- where the error went to the tray -- the overlay still came
to the front showing "Listening" (`probe_F1_reveal_leak.py`, reveal count 2 to
3 with no paint). The lens read the pre-fix `show_overlay_error` as one
statement with no reveal; `git show 3e5db5b^` shows the reveal there already,
so outside a session the refusal had revealed twice since before the range.
The extra call is gone; the no-window test counts one reveal. With the
in-flight refusal above the no-window branch is no longer reachable during a
session at all, and the test drives it outside one. The lens also asked
whether the "thirteen Qt call sites" enumeration is complete, since
`run_history_export`'s box reports the refusal too: the thirteen are the ten
the F10 fix guarded plus the three overlay setters of wave 11, and the export
box needed no guard because its `except Exception` predates F10 (`git show
467788f^`); the enumeration says so now. Everything else it counted held: the
three Wave 11 corrections against `git log -S`, the test counts, the named
failing test at `3e5db5b` re-run on an export of that commit.

**The concurrency lens: two findings judged, not fixed.** A second
`cancel_current_action` press while the cancelled finalize is still winding
down paints "Nothing to cancel." over "Transcription canceled.": the first
press cleared the active token and hid the aborting row, so from the user's
side nothing is left to cancel, and the line says so; the worker's result is
history-only either way. And a streaming finalize queued behind an older
parked one (every streaming finalize joins the shared worker while an older
job is undelivered) that is cancelled before its worker starts takes
`_request_job_stop`'s `future.cancel()` road and emits no
`transcription_canceled`: the lens read that as the dictation vanishing
without a trace. It does not vanish -- the road calls
`_finish_transcription_job`, which is all the signal's slot does besides a
flush the cancel road runs itself, and that rescues the job's stashed live
text into history (`streaming_partial_rescued`); the cancel road paints
"Transcription canceled."; the handshake failure of a job that never ran is
not reported, and the older parked finalize reports the same cause. Both
recorded here rather than changed.

**Refuted or judged, with the reason.** X1.1/X1.2 against the real Deepgram
provider in both orders (one report each, the provider's state back at idle);
X1.4's prune under 200 real-thread rounds; shutdown inside a real join (0.000
s, no post-shutdown signal); the join bound with a cancel (one terminal
report, the F-C2 text after the cancel's line -- unchanged, as X1.6 says). The
concurrency lens's P9 diagnostic -- the shipped second-dictation test reusing
its transcriber -- it withdrew itself: the second dictation takes the isolated
runtime while the first finalize holds the lease, and the cache slot it read
held the first object. Its P8 -- the capture-failure road's orphaned record
pruned by a later dictation -- is inconclusive on its side (the probe's second
start raised through the failing capture it had re-patched away) and the
record half held. Not exercised by anyone: the abort road's orphan end to end,
AssemblyAI's SDK live, the overlay's own Insert as its own entry to the
in-flight refusal (the button exists on no session state), the three setters
during a live streaming session, `clear_transcription_queue`'s store mark
beyond the shared code.

**The commits and the mutation round.** Two commits: `8979883` (a re-paste
during a transcription in flight is refused through the tray; the no-window
refusal reveals once), `4627127` (every cancel road marks the job's own
recording canceled), and this record. Tests first: two for the first unit, one
new and one extended, both seen failing before the fix; four for the second --
the wave-12 cancel test now reading the store on both roads, the X on the
foreground row, the X on an older row keyed to its recording or silent for an
unknown id, the hotkey with no job to stop -- four of their eight cases
failing before the fix, the other four (the hotkey road, the unknown id, the
token with no job) pinning what already held. Eight mutants, all detected: the
in-flight refusal removed, painted instead of the tray road, the second reveal
restored; the shared stop marking nothing, the key dropped, an unknown id
marked for a background job, foreground never, the hotkey's no-job mark
removed. The full suite on `4627127`, 16 September: 2828 passed, 1 skipped in
160.18 s.

### Wave 14 (2026-09-16) - the thirteenth wave, on the wave-13 fixes

**Range.** `92c5c50..1a7990e`: the two wave-13 fixes and their record. Three
Sonnet breakers -- reach, concurrency, facts -- each on its own export of
`1a7990e`, against 16 written claims (Y1.1-Y1.6, Y2.1-Y2.6, D.1-D.4), told
nothing of what was changed or why. Every claim of the range held. The reach
lens drove Y1 from the tray action, the hotkey slot and the overlay's Insert
through every state the controller can be in, and Y2 through every cancel road
against the real `LastRecordingStore` on a temp dir -- 18 probes, all passing
on the export, ten shipped tests re-run beside them -- and reported one
observation already in the wave-13 record: the recovery prompt's text is the
same for "canceled" and "transcribing", since `main` reads the status for
"failed" alone. The facts lens verified every number of the Wave 13 section
and the three AGENTS.md changes against the files, the commits and the probe
outputs, re-ran the second unit's tests on an export of `8979883` (4 failed, 4
passed) and of `1a7990e` (8 passed) for "four of their eight cases failing
before the fix", and found nothing to correct.

**The concurrency lens: a retry inherits the newest recording.** Y2 held under
second actors -- a cancel racing the job's own completion and failure marks in
both orders, the X on an older row while the newest recording is saved, Clear
queue over several jobs, the concurrent-mode cancel at a new recording start,
`cancel_current_action` twice on a job with no id, the re-paste in the same
event-loop pass as the result's arrival -- ten probes on the real store. Two
of them found a defect outside the range, reproduced by the lead with the
breaker's own probe on the real tree and on an export of `92c5c50`, so it
predates the range: `retry_last_transcription` resubmits
`_last_failed_wav_bytes`, the bytes of a failed recording W, and
`_register_transcription_job` stamped the job with
`_current_last_recording_id()`, the store's slot at that moment. With a newer
recording A still transcribing when Retry is pressed -- the retry stops it
first, marking A canceled through the wave-13 road -- the retry's job carried
A's id; `_submit_batch_transcription`'s `mark_transcribing`, the one mark
still unkeyed, relabelled A's slot transcribing over that cancel; and when the
retry completed in the foreground, `mark_completed(expected_recording_id=A)`
matched and `clear()` deleted A's WAV and state (`keep_after_success` off),
although A had never completed under its own name -- its text reaches history
only because its cancelled worker still finishes. Measured:
`retry_job.source_recording_id == a_id`, the state file gone, A's WAV gone,
both transcripts in history. Reachable from the tray's "Retry transcription"
and the overlay's Retry; P2, data loss.

**The fix (`7a4d054`).** The identity is retained beside the bytes:
`_last_failed_recording_id` is the failed job's own id when
`_promote_request_audio_for_retry` keeps its audio (the promotion takes the
job), and the id `save_recording` handed back --
`_persist_last_recording_audio` records it as `_last_persisted_recording_id`
-- when the watchdog abort or a dying stream runtime persists what it keeps;
"" when that write failed. The retry passes it to
`_submit_batch_transcription`, which hands it to `_register_transcription_job`
as an explicit `source_recording_id`; the recording roads pass nothing and
keep reading the slot, which is theirs because they persist the statement
before. A retained identity of "" makes a job that marks nothing
(`marks_last_recording`): the store never received those bytes, so the slot
holds someone else's recording, and the unconditional write an empty id means
on the recording roads -- kept there, documented in the F05/F06 entry and
pinned by every controller test whose fake store answers no id -- is exactly
the relabel and the delete. The transcribing mark is keyed like the
completion, failure and cancel marks, through
`_mark_last_recording_transcribing` beside a `_mark_last_recording_failed`,
and `_mark_last_recording_completed` takes the job, so the flag has one reader
per mark. A fresh uuid for the unknown case was considered and rejected: it
would key every mark to an id the store can never hold -- the same effect --
but print an id in `transcription_submitted` that no state file carries, and a
reader correlating the log with the store would suspect a lost write.

**Refuted or judged, with the reason.** The third probe the lens named a
finding -- an older row's keyed cancel mark is a pure no-op against the real
store once the slot has moved on -- is Y2.5 as designed, and it passes on the
fixed tree, one of the eight probes that do there (the two asserting the
defect present fail). The reach observation is in the wave-13 section and
unchanged. The mirror image on the recording road -- a `save_recording` that
fails leaves the slot with the previous recording, whose id the new job then
carries and whose kept audio its completion then clears -- needs a refused
store write beside a kept previous recording, and closing it means giving the
recording roads' "" a third meaning; recorded under Known limitations. Not
exercised by anyone: the retry's roads on a live provider, the tray's Retry
against a real menu, a real refused store write.

**The commit and the mutation round.** One commit, `7a4d054`, and this record.
Tests first, thirteen, all failing on `1a7990e`: the scenario on the real
store (W fails, A held in flight, Retry, both resolve: A's WAV and state
survive, the slot reads canceled, the retry's job names W); the retained
identity on the promote road with the retry's keyed transcribing and
completion marks; the unknown identity beside the known one on the completed,
failed and cancel roads; the watchdog abort and a dying stream runtime with
the store's write succeeding and refused; and the completion-mark test
extended for the job. Fourteen mutants, all detected: the retry handing its
job no identity (twice, through the unit test and the scenario), an unknown
identity still marking, the transcribing mark unkeyed (twice), the promotion,
the watchdog abort, the stream road and the persist recording no identity, the
cancel, failure, completion and transcribing marks ignoring the flag, the
foreground success keeping the identity. The first run left five mutants
uncredited: the four selectors behind them carried a parametrize id with
spaces in it, which `-k` cannot express, so they selected nothing and the
harness reported them as BASELINE -- a selector that selects nothing is not a
detector, and the unmutated baseline run is what said so; one word of the id
selects the three cases, and the round was re-run in full. The full suite on
`7a4d054`, 16 September: 2840 passed, 1 skipped in 164.93 s.

### Wave 15 (2026-09-17) - the fourteenth wave, on the wave-14 fixes

**Range.** `1a7990e..dfc0848`: the wave-14 fix and its record. Three Sonnet
breakers -- reach, concurrency, facts -- each on its own export of `dfc0848`,
against 12 written claims (Z1.1-Z1.8, D.1-D.4), told nothing of what was
changed or why. The round was interrupted: the weekly usage limit ended the
reach and concurrency breakers after 24 and 22 minutes, and the lead's session
with them. Both were resumed the next day through their own transcripts (a
message to the agent id), told only that nothing had moved under them, and
finished from where they had stopped -- a resumed breaker keeps its reasoning
and its probes, a re-briefed one starts without either. The facts lens
verified every number, hash and quoted identifier of the Wave 14 section and
the two AGENTS.md changes against the files, the commits and the probe
outputs, reproduced the thirteen tests failing on a hybrid tree (the code of
`1a7990e`, the tests of `dfc0848`) and passing on `dfc0848`, the fourteen
mutants and the two-of-ten split of the wave-14 concurrency probe, refuted two
hypotheses of its own -- "the third finding-named probe" reads as the
remaining one of three, and "the thirteenth wave" for Wave 14 is this log's
counting since Wave 3 -- and found nothing to correct. The reach lens drove Z1
from both Retry entry points (one zero-argument call, wired directly in `main`
for the tray action and the overlay button) through every state the store can
be in when Retry is pressed: 19 probe runs against the real
`LastRecordingStore`, one of them the wave-14 defect reproduced on an export
of `1a7990e` (A's slot relabelled transcribing and then deleted with its
audio), no failure on `dfc0848`, two informational items (the retry slot is
one slot, not a per-recording history; one cached transcriber serves batch and
streaming calls alike, by design), and one state it named as not exercised:
Retry pressed with the microphone open.

**The concurrency lens: the retry slot is last-writer-wins.** Two findings on
the real controller, store and single-worker executor, both older than the
range. First, a queued job Q failing in the background while a retry of W is
in flight overwrites `_last_failed_wav_bytes` and `_last_failed_recording_id`
with Q's, so a second Retry press stops the retry of W and transcribes Q under
Q's id -- the store stays right throughout, since every mark is keyed. Second,
two Retry presses on one failure write two history entries when the provider
runs the stopped first retry to completion. Its hypothesis: the streaming
finalize's transcribing mark was still written unkeyed. The lead reproduced
both findings with the lens's own probe on the real tree (5 passed) and, from
the first one's shape, asked the question the lens had not: what does a
*different* recording's foreground success do to a promoted failure? Measured
with a probe on the real store (`probe_slot_cleared_by_other_success.py`): Q
fails in the background while X, recorded meanwhile, is queued behind it; the
tray reports "The audio was kept -- use Retry to try again"; X succeeds;
`_last_failed_wav_bytes` is empty, the managed WAV is X's and gone with X's
completion -- Q's audio existed nowhere. The clear dates from the queue's
restoration (`bba580a`, June); the default concurrent mode is `insert`, and a
queued dictation failing while the next one succeeds is Parakeet's empty
transcript on a short clip. P2.

**The fixes (`2f9b7c5`, `3d85feb`, `be96d13`).** The retry slot is retired
only by its own recording: `_retire_retry_audio_delivered_by` drops the
delivered job's request audio and empties the slot only when those bytes are
the slot's own, and a foreground failure with no bytes of its own leaves the
previous failure retryable. For that to be coherent the streaming finalize
registers its session's audio, so a finalize that fails keeps it for Retry
under the job's own id as a batch failure does -- before, its Error offered a
Retry that answered "No failed transcription to retry" while the slot was
emptied underneath. `retry_last_transcription` refuses while the microphone is
open, through the tray, as the re-paste has since wave 13; a pending finalize
keeps `_streaming_recording` with the microphone closed and is a transcription
in flight, which the retry stops by design, so that flag is left out of the
guard. And the finalize's transcribing mark goes through the keyed helper; its
inline copy and log line are gone. Tests: two fake-store tests, the finalize
case and the microphone states in `test_controller_coverage.py`, a real-store
scenario in `test_controller.py` that fails on `dfc0848` exactly as the probe
did, and a positive control that a retry with the microphone closed still
stops the transcription in flight.

**Refuted or judged, with the reason.** The first finding as the lens reported
it -- the swap on a second Retry press -- is recorded under Known limitations,
not fixed: the slot holds one failure, W's recording stays in the store as
canceled, and holding both would need a queue of failures where the tray's
action names one. The second finding is the rule that a finished transcription
is never discarded, applied to a retry the user superseded; a local engine's
cooperative cancel ends the first retry instead. Recorded. The reach lens's
two informational items are the design. Retry during a pending finalize stays
allowed.

**The commits and the mutation round.** Three commits, one per unit, and this
record. Twelve mutants over them (`SP/wave15/lead/mutate_wave15.txt`) -- the
success arm clearing for any recording (caught twice, by the fake-store test
and the real-store scenario), the retry's own success no longer retiring the
slot, the id surviving the retirement, the failure arm clearing again, the
finalize registering no audio and the stop road handing it none, the guard
gone, the guard over-reaching to a transcription in flight, the refusal
painting over the live session or answering True, and the finalize's mark
unkeyed again -- all detected. One shipped assertion moved: the wave-12 test
of a cancel during a pending finalize with a failed handshake pinned the tray
report ending in "failed: Invalid API key."; the finalize now registers its
audio, the report says it was kept, and the test says why. The three
controller files after each unit: 501, 475 and 510 passed. The full suite on
`be96d13`, 17 September: 2849 passed, 1 skipped in 171.57s.

### Wave 16 (2026-09-18) - the fifteenth wave, on the wave-15 fixes

**Range.** `dfc0848..05845a4`: the three wave-15 fixes and their record. Three
Sonnet breakers -- facts, reach, concurrency -- each on its own export of
`05845a4`, against 13 written claims (W1.1-W1.6, W2.1-W2.3, W3.1, D.1-D.3),
told nothing of what was changed or why. The facts lens verified the Wave 15
section and the two AGENTS.md changes against the files, the commits and the
probe outputs, reproduced the first wave-15 mutant and the eight tests failing
on a hybrid tree, regenerated the docs from the lead's script
byte-identically, refuted its one hypothesis from the commit chronology, and
found one thing it could not verify from any file: the "24 and 22 minutes" the
Wave 15 section gives for the two interrupted breakers, which is the user's
report and stands as that. Nothing to correct. The reach lens drove the Retry
button and the tray action through seven probes against the real store
(r1-r7): five confirm W2.1-W2.3 and W3.1 -- the refusal with a real batch
capture open, the retry allowed during a pending finalize, the empty-slot
refusal first, a finalize mark that raises logged with the finalize
proceeding, the mark skipped for `marks_last_recording=False` -- and r2 found
the Retry button on an Error whose failure kept no audio of its own. The
concurrency lens ran five probes on the real store and executor: two broken --
two recordings with identical bytes cross-retiring the slot, and a refused
persist leaving the previous recording's id on the new job, whose retry then
deleted that recording -- and three that held (the W1.4 sequence in both
delivery orders, and two retries in a row).

**The reproduction, and what the first run measured.** The lead runs every
probe against the real tree before a finding counts -- and the first run did
not: a probe file under a lens's export (`SP/wave16/<lens>/tree`) resolves
`stt_app` from the export, because `pyproject.toml`'s `pythonpath = ["src"]`
is relative to pytest's rootdir and the rootdir was the export's own
`pyproject.toml`. For `05845a4` the export equalled the clean tree, so the
findings stood; the run after the fixes then reported the two failures
unchanged, and the traceback paths said why. Run from the repository with `-c
pyproject.toml --rootdir=.`, `PYTHONPATH` naming the real `src` and `tests`,
and a probe beside them that prints and asserts `stt_app.__file__` under
`Projects\stt_app\src`, the two broken probes fail on exactly the assertions
the fixes turn around (`slot_bytes_empty=False`: Q's failure is still
retryable after X's success; `last_failed_recording_id=''`: the job after a
refused persist carries no identity), r2 reads `error_action -> 'none'`, and
the eleven others pass. Recorded because a green probe on the wrong tree is
the shape that passes a review.

**Judged, with the reason.** F1, the identical-bytes retire, is P4 -- two
byte-identical recordings in one session -- and was fixed on the spot, because
the fix is the id check the wave-14 entry already implied. F2 is P2: a refused
persist is a full disk or a locked file, both real, and the consequence is a
deleted recording. The wave-14 entry had recorded it under Known limitations
as blocked on "the unconditional write an empty id means"; that blocker
dissolved when wave 14 made an explicit "" mean "the store never received
these bytes", so the recording roads only had to say so. r2 is P3 and revises
a wave-15 sentence: "the Retry on that Error then transcribes what the slot
holds, which is what the tray's label means" described the overlay's button as
the tray's action; the button is the Error's own, and a button that
transcribes another recording under this Error is wrong however the tray is
labelled. The wave-15 entry is corrected in place and says so. The facts
lens's hypothesis, the reach lens's five confirmations and the concurrency
lens's three passing probes are recorded above; nothing else was refuted.

**The fixes (`6d7ae3c`, `c9a9f65`, `b0dae7f`, `0a0b447`, `4791dee`) and what
the real store added.** The retire requires the id and the bytes (`6d7ae3c`;
`ab35dce` pins the bytes half, which no fake-store test reached after the id
check landed). The stop road passes `source_recording_id=""` when its persist
did not write and `_submit_stream_finalize` forwards it (`c9a9f65`); the
lead's real-store test for that unit then failed on a second shape of the same
class -- the finalize's failure wrote its partial to history under the
previous recording's id, because the failure arm's and the abort road's
partial writers read the slot and the abort's canceled mark was unkeyed -- so
the same commit gives both writers the id their own persist handed back, the
failure arm persisting a dying stream's audio itself and
`_teardown_active_stream_runtime()` handing the bytes back without its
`preserve_audio` parameter. An Error whose failure kept no audio of its own
offers no Retry (`b0dae7f`): `preserved_audio` starts False, the abort road,
the background report on an idle overlay and the no-job road paint
`OVERLAY_ERROR_ACTION_NONE` for it, the no-job failed mark is keyed by the
session's own id and skipped when its persist failed, and
`_retry_guidance(owns_last_recording=)` stops calling a foreign recording
"this recording". Found while reading those roads: the watchdog abort wrote
the slot unconditionally and emptied an older failure's only copy on the
common timeout with no late bytes (`0a0b447`), and `cancel_current_action`'s
batch branch marked the slot canceled unkeyed and called the last recording
file "this recording" whatever its persist did (`4791dee`), which took
`_stop_active_capture`'s `persist_audio` parameter with it. Tests: fifteen
fake-store tests in `test_controller_coverage.py` and a real-store scenario in
`test_controller.py` whose retry after a refused save leaves the previous
recording's state and audio alone.

**The commits and the mutation round.** Six commits, one per unit plus the
bytes test, and this record. Twenty-two mutants over the first four units
(`SP/wave16/lead/mutate_wave16.txt`) and three over the fifth
(`mutate_wave16b.txt`) -- the retire ignoring the id, refusing an unknown
identity or ignoring the bytes; the stop road reading the slot after a refused
write, on the batch road, the finalize and the real store; the finalize
dropping the identity it was handed; the failure arm's and the abort's partial
entries reading the slot; the abort's mark unkeyed; `preserved_audio` starting
from the slot; the failure arm always or never offering Retry; owns ignoring
the job's flag; the no-job mark unconditional; the guidance ignoring owns; the
abort and the background report painting the default action; the watchdog
writing the slot unconditionally, painting the default action or marking
unkeyed; the dying stream owning the store whatever its persist did; the
cancel's mark unkeyed, the cancel ignoring whether its persist wrote and its
text owning the last recording regardless -- all detected. The five controller
files after each unit: 517, 525, 564, 566 and 569 passed. The full suite on
`4791dee`, 18 September: 2872 passed, 1 skipped in 166.05s.

**What remains unverified.** The real overlay widget for the Retry-button
half: every test and probe reads `error_action` off a fake overlay, and nobody
pressed the button on the real one. A real refused store write: the fake
raises `OSError("disk full")` and the real-store scenario makes
`save_recording` raise once; a disk that is full or a file a scanner holds was
not measured. Real providers behind a dying stream: the failure arm was driven
with the fake streaming transcriber. And the residual of F1 -- two recordings
the store never received, with identical bytes -- is recorded under Known
limitations rather than closed.

### Wave 17 (2026-09-18) - the sixteenth wave, on the wave-16 fixes

**Range.** `05845a4..5a3bed0`: the five wave-16 fixes, the bytes test and
their record. Three Sonnet breakers -- reach, concurrency, facts -- each on
its own export of `5a3bed0`, against 20 written claims (W1.1-W1.3, W2.1-W2.6,
W3.1-W3.5, W4.1, W5.1-W5.2, D.1-D.3), told nothing of what was changed or why,
and briefed on the rootdir pitfall of wave 16. The facts lens reproduced every
number, hash and quoted identifier of the Wave 16 section and the AGENTS.md
changes from a file, regenerated the two docs byte for byte from a copy of the
lead's script against an export of `4791dee` (with a negative control that
diverged at the substituted word), and refuted its one hypothesis: "the run
after the fixes then reported the two failures unchanged" reads as a literal
count where `probes_after_fix.txt` says `1 failed, 11 passed`; the two are the
two defects, each reported by its own probe's polarity -- r1 fails on the
unfixed tree, probe1 and probe2 pass while printing the bug -- which is what
that sentence means. The reach lens drove the roads through the public entry
points against the real store with an unrelated recording in it (r1-r5): r2-r5
confirm W2.1, W2.3, W2.4, W3.1, W3.2 and W4.1 -- a `""` job's failure offers
Retry for its own bytes and names no last recording file although one is
selectable, the watchdog's mark matches by id and leaves the unrelated
recording untouched, the dying stream after a partial marks its own id or
nothing, the cancel of an older `""` row touches nothing -- and r1 found the
silence gate's canceled mark unkeyed. It refuted five hypotheses of its own,
named the roads it did not re-probe on a real store (the cancel's batch
branch, the abort road) and did not demonstrate a permanent, as opposed to
transient, relabelling. The concurrency lens ran six probes on the real store,
the real executor and threads of its own (78 checks, all passed): B's refused
persist beside A mid-flight (W2.1: the store keeps A, B's failure marks
nothing, B's bytes go to the slot keyed by `""`, the managed file on disk is
still A's); two `""` jobs with identical bytes cross-retire and with different
bytes are told apart, `_request_audio_by_token` bounded across eight
fail-and-retry cycles (W1.2); a late `on_error` during a pending finalize
resolves nothing, paints nothing and leaves the store alone (W2.4); the
watchdog with and without late bytes, the bytes delivered by a separate thread
racing the handler (W4.1); a cancel racing a background release, and a
background failure beside a foreground success on the shared worker; and
identical bytes under two real ids, the exact pre-fix case of wave 16
constructed rather than found (W1.1). It broke none of W1-W5, refuted five
hypotheses of its own -- the finalize-pending guard holds, the watchdog's
check-then-act has no observable consequence, the request-audio map does not
leak, the cancel race, identical bytes with distinct ids -- and reported two
findings beside the claims: F1, `_handle_background_transcription_ready` never
marks the store, so a success demoted by a newer recording leaves
"transcribing" behind (confirmed on the real store, pre-existing, tangential
to the claims; by reading, the background failure arm marks nothing either),
and F2, the wave-16 mutation harness's m17 names a call U5 removed (tooling).

**The reproduction.** The lens's probe asserts that it imported its own export
(`"wave17" in stt_app.__file__`), so against the real tree it failed at that
assertion, not at the behaviour. A copy with the check relaxed, run beside
`test_where.py` from the repository with `-c pyproject.toml --rootdir=.`,
reproduced R1 on the real tree: recording A transcribing, recording B's
`save_recording` raising, B quiet enough for the gate -- A's state file read
`canceled` with the gate's text and the overlay said "the recording is kept"
about audio the store never received (9 passed; the probe asserts the defect).
After the fix A is untouched, the text says the recording could not be kept,
and the probe fails on its own "is kept" assertion (1 failed, 8 passed). F1 on
the real tree with the fake store: two jobs registered, the older delivered
while the newer owns the token -- `completed_ids` empty after its success and
`failed_ids` empty after its failure, the two new tests red at exactly those
asserts before the fix.

**Judged, with the reason.** R1 is P3: it needs a refused store write while
another recording is transcribing and a recording quiet enough for the gate;
the relabelling is transient in the common case, because A's own completion
re-marks under A's id, which still matches, and the false "kept" is what the
user reads. It is byte-identical on `05845a4`, so pre-existing rather than a
wave-16 regression -- and the wave-16 entry's "the last unkeyed mark" for the
cancel road was wrong, corrected in place. Fixed on the spot, since the fix is
the wave-16 pattern one road further. The facts lens's H1 and the reach lens's
H1-H5 are refuted with the reasons above. F1 is P3: the state file says
"transcribing" for a job that ended and, with `save_last_wav` off, keeps audio
the setting said to delete; the transcript is in history and a failure's audio
is in the retry slot, so nothing is lost. Fixed on the spot: the marks were
left out while they were unkeyed, and they have been keyed since wave 14. F2
is confirmed as tooling: `mutate_wave16.py`'s m17 named
`_stop_active_capture(persist_audio=False)`, which U5 removed, so at HEAD the
harness would refuse that mutant (`old` must occur exactly once); the wave-16
record was taken on `ab35dce`, where it applied. Patched to the U5 shape and
re-run at HEAD (below).

**The fixes (`e4351fa`, `69f5151`).** `_silence_gate_blocks(wav_bytes,
persisted=)` takes the stop road's persist result, keys its canceled mark by
`_last_persisted_recording_id`, skips it when that write did not happen, and
says the recording could not be kept as the last recording then. Test: the
gate with a persist that writes and with one that is refused, in
`test_controller_coverage.py`. `_handle_background_transcription_ready`
completes the job's recording after its history write and the background arm
of `_on_transcription_failed` marks it failed, both keyed. Two roads keep
their mark: a canceled job's late result or failure leaves the cancel's mark,
and a success whose history write was refused is not completed. The first
shape marked unconditionally, and the wave-14 real-store retry test caught
what that did: the retry's stop had marked A canceled, A's provider finished
anyway, and the completion keyed by A's own id deleted A's audio and state
with `save_last_wav` off -- the recording the cancel had kept reachable for
Import. A fix making a reachable state unreachable, closed before it was
committed; each guard has a test and a mutant. Tests: both roads with a known
identity and with none, both roads after the queue row's X, the refused
history write; the wave-15 no-audio failure test now sees the older failure's
own mark, which it pinned as absent.

**The commits and the mutation round.** `e4351fa` closes R1 and `69f5151`
closes F1, both signed. Three mutants over the gate
(`SP/wave17/lead/mutate_wave17.txt`) -- the mark unkeyed again, the mark
issued whatever the persist did, the text saying kept regardless -- and five
over the background roads -- each mark removed, the cancel guard dropped on
either road, the history guard dropped -- all detected: 8 of 8. The wave-16
harness, its m17 patched to the U5 shape, re-run at `69f5151`: 22 of 22
(`SP/wave16/lead/mutate_wave16_head.txt`) and the batch-cancel three 3 of 3,
so the wave-16 record holds at HEAD, which F2 asked. The five controller files
after U6: 571 passed; after U7: 578. The full suite on `69f5151`, 18
September: 2881 passed, 1 skipped in 175.17s.

**Corrections to the Wave 16 section.** Its unverified paragraph says nobody
pressed the Retry button on the real overlay; the widget's half is pinned by
`test_the_no_action_error_state_shows_neither_retry_nor_insert` in
`tests/test_overlay_ui.py` (`OVERLAY_ERROR_ACTION_NONE` hides Retry and
Insert, `None` shows Retry), so what stays unverified is the
controller-to-widget wiring end to end, not the widget. And "the two failures
unchanged" means the two defects, as the facts paragraph says.

**What remains unverified.** A real refused store write, still; the cancel's
batch branch and the abort road against a real store with an unrelated
recording present (the fake-store tests cover them); a permanent relabelling
through the old gate, which needs A's job never to re-mark. The concurrency
lens did not exercise W2.2, W2.4's plain branch with a refused persist, W2.5,
W3.2's wording, W3.3, W3.4's overlay-paint branch, W5.1, W5.2 or repeated
cancels; the fake-store tests cover those. U7 on the real store: the
completion deleting the audio with `save_last_wav` off is read from
`mark_completed`, and the real store is driven only by the wave-14 retry test,
on the canceled road. And one road of the class stays: a streaming finalize
demoted to the background that returns nothing takes the early return before
the mark, so its status stays "transcribing" while `_finish_transcription_job`
writes its stash -- the safe side, since the audio is kept; recorded in the
AGENTS.md entry.

### Wave 18 (2026-09-18) - the seventeenth wave, on the wave-17 fixes

**Range.** `5a3bed0..bab0935`: the two wave-17 fixes and their record. Three
Sonnet breakers -- reach, concurrency, facts -- each on its own export of
`bab0935`, against 11 written claims (W6.1-W6.3, W7.1-W7.5, D.1-D.3,
`SP/wave18/CLAIMS.md`), told nothing of what was changed or why. The reach
lens drove W6 and W7 through the public entry points against the real
`LastRecordingStore` and `TranscriptHistoryStore` on a temp directory, at
`bab0935` and at `5a3bed0` (`SP/wave18/reach/out/`): W6.1's own scenario fixed
(a store refusing the gated recording's write leaves the transcribing one
untouched at `bab0935`, relabels it canceled at `5a3bed0`), W6.3 as claimed,
the W7.1/W7.2 matrix on the correctly keyed road 11 of 11 -- known id with
`keep_after_success` both ways, "" marks nothing, an aborting job keeps the
cancel's mark and still reaches history, a refused history write marks nothing
-- and the five wave-17 tests passing at `bab0935` -- they do not exist at
`5a3bed0` -- plus four pre-existing `test_controller.py` tests
outcome-identical at both revisions. W7.4 it verified by reading only. Its
finding: F1, a `load()` that raises at registration.
`_register_transcription_job(..., source_recording_id=None)` -- what
`stop_recording` passed for every persisted recording -- resolved the id
through `_current_last_recording_id()`, which answers "" for any exception
from `load()`, and `marks_last_recording` stayed `True` on that road; the
job's later background completion or failure then wrote
`expected_recording_id=None`, unkeyed, against whatever recording occupied the
slot by then. On the real store with `keep_after_success` off the unrelated,
still-transcribing recording N lost its audio and state (`n_after=None`, the
file gone, `has_recoverable_recording()` False, `selectable_path()` None: the
recovery prompt at the next start never offers N), with it on N read
`completed`, and on the failure road N read `failed` with the other job's
error text. At `5a3bed0` the same probe leaves N untouched, because no
background road marked anything there: the clobbering is reachable since
`69f5151`, through two functions outside its diff. It refuted one hypothesis
of its own (a silence-gate persist answering no id cannot reach a different
recording within one synchronous `stop_recording`) and named what it did not
run: real races, `cancel_queued_transcription`, `retry_last_transcription` and
`shutdown` as the first entry point, three-deep queues, W7.4 at runtime. The
facts lens (D.1-D.3) reproduced every number, hash and identifier of the Wave
17 section and the four AGENTS.md edits from a file -- the 20 claims, 8 of 8
and 22 + 3 mutants with clean harness files, the 78 concurrency checks as
20+10+13+10+13+12, the reach lens's 9 passed and 1 failed 8 passed, the suite
line, U5's removal of `persist_audio` from the real history behind F2, every
quoted identifier in `controller.py` and the tests, all three commits signed
-- and regenerated both docs of `bab0935` byte for byte from a sandboxed copy
of `docs_wave17.py` against an export of `69f5151`, with a negative control
diverging at the substituted word; nine hypotheses refuted. Its one finding,
F-1: "the five controller files" collect 576 tests over the seven
`test_controller_*.py` files at `bab0935`, not the 578 the section reports,
and no retained file records which five were run.

**The reproduction.** The reach lens's probes assert that they import their
own export; a copy with that check relaxed, run beside `test_where.py` from
the repository with `-c pyproject.toml --rootdir=.`, reproduced F1 on the real
tree on all four of its roads (`SP/wave18/lead/out/reach_f1_real.txt`:
`marks_last_recording=True` for an id of "", N's state `None` and its audio
gone on the success road, `completed` with the audio kept under
`keep_after_success`, `failed` with the foreign error on the failure road, the
recovery prompt's `has_recoverable` from True to False). F-1 reproduced as a
wording defect, not a counting one: the five files are `test_controller.py`,
`test_controller_coverage.py`, `test_controller_background_insert_failure.py`,
`test_controller_queue.py` and `test_main_signals.py` -- four controller files
and the tray-signal file, the set every wave since 14 ran as "the named files"
-- and `--collect-only` over exactly those answers 578 at `bab0935`, the
number the section gives; the three files the lens added
(`test_controller_audio_devices.py`, 22 tests,
`test_controller_hotkey_collision.py`, 5, `test_controller_import_lease.py`,
2) and the one it lacked (`test_main_signals.py`, 31) account for the
difference: 576 - 29 + 31 = 578. The section's phrase named the set wrongly,
and the lens was right that no artifact named it.

**Judged, with the reason.** F1 is P3 in frequency and a data-loss shape in
kind: it needs `last_recording.json` unreadable for the instant between its
write and the job's registration -- a scanner or a sync client holding a file
just written, the class the F10 review entry treats as real -- and then a
recording demoted behind a newer one; what is lost is the on-disk copy of a
recording still in flight, whose bytes the retry slot still holds in memory,
so Retry works and the recovery prompt at the next start does not. Fixed on
the spot, since the persist already hands the id back and the re-read was the
only thing between the two. The foreground road had the same degradation
before wave 17 (an unkeyed completion after the silence gate or the watchdog
abort of a newer recording, under the same refused read); the fix closes both.
F-1 is P4, a docs wording, corrected in this section and not in the Wave 17
one. Nine facts hypotheses and one reach hypothesis are refuted with the
lenses' own reasons, recorded in `SP/wave18/lead/reports/`.

**The fix (`39c9655`).** `stop_recording` passes
`self._last_persisted_recording_id` when its persist wrote and "" otherwise,
and `_submit_stream_finalize` forwards it; `_register_transcription_job` still
resolves `None` from the slot but derives `marks_last_recording` from the
resolved id on that road too, so a job that cannot name its recording marks
nothing, and no production road passes `None` any more. The wave-14 rule "an
empty id keeps the unconditional write" is gone: only a mark with no job at
all is unconditional now. Tests: the stop road with a store that hands back an
id and refuses every read of the slot (the job carries `saved-1` and its
transcribing mark is keyed by it; red at `'' == 'saved-1'` before the fix),
and a job registered from an unreadable or empty slot marking nothing on both
roads (red at `True is False`). What the fix moved in the tests:
`FakeLastRecordingStore` had no `load()` and its save returned nothing, so
every fake-store job registered from the slot had carried "" with the
unconditional write since wave 14 -- the fake now hands back an id per save
and answers `load()`, `_StoreWithIds` keeps the id the test set through a
save, and four tests that registered a job from an empty slot and pinned the
unconditional mark incidentally (the foreground row's X, the cancel hotkey's
mark, the finalize's settings snapshot, the completion mark's id-or-none test)
save a recording first or name the id; the last one now pins that an empty id
marks nothing. After the fix the reach lens's four hazard probes fail on their
own "marks_last_recording stays True" assertions and the other ten pass
unchanged (`reach_probes_after_fix_real.txt`: 4 failed, 10 passed).

**The commits and the mutation round.** `39c9655` closes F1, signed. Three
mutants (`SP/wave18/lead/mutate_wave18.txt`): the stop road registering from
the slot again, a job from an unreadable slot keeping its marks, the slot road
resolving nothing -- 3 of 3 detected. The wave-17 harness re-run at `39c9655`:
8 of 8 (`mutate_wave17_head.txt`). The five named files after U8: 581 passed.
The full suite on `39c9655`, 18 September: 2884 passed, 1 skipped in 187.68s.

**The concurrency lens.** Four probes on the real store, the real
single-worker executor and threads of its own
(`SP/wave18/concurrency/probes/`, outputs beside them), no finding. probe1 (31
of 33; the two fails are its own H1): a demoted job's own completion clears
its audio with `save_last_wav` off and its failure keeps it with the setting
on while its id still matches the slot, the job then sits deferred and the
deferred flush pastes it without touching the store again; a chain Z, A, B,
each demoting the previous while it holds the sole worker, Z's and A's marks
no-ops against the newer slots, B's foreground completion clearing it, all
three transcripts in history, no job leaked. probe2 (19 of 20; the fail is its
H2): a background failure landing during a retry of an older failure -- Retry
stops A, marks it canceled keyed by A's id and resubmits W under W's id; A's
failure marks nothing (`aborting`) and promotes its bytes into the retry slot
regardless (the wave-15 Known limitation, reproduced unchanged), R's
completion is a no-op against the clobbered slot, A stays retryable, R's
transcript is in history under W's id. probe3 (29 of 29): a cancel racing the
late result of the job it cancels on the three cancel roads, real threads -- a
completed job sitting deferred and canceled by the row's X is popped without
its "completed" being overwritten, the cancel hotkey's late success and the
row X's late failure leave "canceled" in the store while the transcript still
reaches history and nothing is pasted, a job canceled before its worker
started never runs. probe4 (128 of 128): 42 synthetic dictations of seven
outcomes through the public API with `_jobs`, `_request_audio_by_token` and
`_deferred_background_results` asserted empty after every one. Its three
hypotheses were its own harness: `_should_defer_background_insertion` defers
behind an in-flight foreground token as well as behind an open capture (H1),
`FakeCapture` yields the same four bytes for every recording so a
bytes-changed check cannot pass (H2), and one executor cannot complete jobs
out of order (H3). Two observations to keep, recorded as P4:
`FakeLastRecordingStore` accepts every mark unconditionally, so a mutant that
only a real rejection would catch is caught by no fake-store test, and five of
the eight wave-17 mutants' tests bypass the worker and the executor and call
the private handlers directly -- the real-store tests of `test_controller.py`
and these probes are what cover that. Not exercised: the remote finalize's own
executor racing the batch worker against one slot, the reverse order of
probe2, W6.2, W6.3, W7.4.

**What remains unverified.** A real refused read of the state file, still (the
probes raise from `load()`); the foreground half of the class -- an unkeyed
completion under a refused read clearing a silence-gated or watchdog-aborted
newer recording -- is closed by the same line and tested by the stop-road test
alone; W7.4 at runtime, as in wave 17; the concurrency lens's own list above.
The breakers' report files were refused by the harness again, so their reports
exist as their final messages, saved by the lead under
`SP/wave18/lead/reports/`; a facts lens that finds no report there is reading
a later day.

### Wave 19 (2026-09-18) - the eighteenth wave, on the wave-18 fix

**Range.** `bab0935..5506fcc`: the wave-18 fix and its record. Three Sonnet
breakers -- reach, tests, facts -- each on its own export of `5506fcc`,
against 8 written claims (W8.1-W8.5, D.1-D.3, `SP/wave19/CLAIMS.md`), told
nothing of what was changed or why. The reach lens drove W8 through the public
entry points against the real `LastRecordingStore` and
`TranscriptHistoryStore` on a temp directory, one probe file run against
exports of `5506fcc` and `bab0935` (`SP/wave19/reach/out/`, 18 fact files).
Its confirmation first: a `load()` refused exactly once, right after the write
-- the mechanism `39c9655` names -- no longer lets an older job A, demoted
behind a silence-gated recording B, delete B's audio at its completion or
relabel B failed at its failure; at `bab0935` the same probe does both
(`facts_load_fails_once_*`). Its finding, A: a store whose `save_recording`
writes the file but hands back a state without a `recording_id`, or with
`created_at` alone, leaves the job with "" on the stop road, batch and
streaming alike, so the job marks nothing -- the audio stays on disk with
`save_last_wav` off, the state reads "captured" for good, the history entry
names no recording, and the recovery prompt at the next start offers a
dictation already in history -- where the `bab0935` road re-read the slot and
found the real id. Its inconclusive probe: three recordings queued with the
middle one canceled before it ran, identical at both revisions, its own
transcriber counter suspected. Not run, reasoned from the unchanged `except
Exception` arms: a `save_recording` raising always, a `load()` raising always
or answering None, marks that raise, a history write that raises. The facts
lens (D.1-D.3) reproduced every number of the Wave 18 section and the three
AGENTS.md edits from a file, read every quoted identifier against the shipped
code and every commit's signature, and regenerated both docs of `5506fcc` byte
for byte from a sandboxed copy of `docs_wave18.py` against an export of
`39c9655`, with a negative control diverging at the substituted word. Its
three findings are in that section's own accounting, all baked into the script
that wrote it: "14 written claims" where the parenthesis lists 11; "the two
files the lens added ... account for the difference" naming two of three
files, an arithmetic that gives 600 and not 578; and "the five wave-17 tests
... outcome-identical at both revisions" for tests that do not exist at
`5a3bed0`. The tests lens (W8.5) diffed the test surface of the range and
mutated the line each of the five adjusted or new tests is named for, running
that test alone: every one fails on its mutant, the three new tests fail at
`bab0935` with the new `conftest.py` transplanted
(`SP/wave19/tests/out/three_new_tests_on_bab0935_with_new_conftest.txt`), and
the five named files collect 172 + 308 + 5 + 65 + 31 = 581 and pass. Its three
findings are gaps, not wrong tests, each shown by a mutant that survives
(`SP/wave19/tests/out/`): F1, the real store's `mark_canceled` with its id
guard dropped survives the five named files and
`tests/test_last_recording_store.py` alike, because no test calls
`mark_canceled` on the real store -- the property the store's
conditional-transition test asks of `mark_failed`, `mark_transcribing` and
`mark_completed` was never asked of the fourth mark, and no fake-store test
can ask it, the observation the wave-18 concurrency lens left; F2,
`_mark_job_recording_canceled` passing `None` survives
`test_cancel_current_action_marks_inflight_transcription_as_canceled`, which
asserts the cancel's text and not its id (five sibling tests in the file catch
it); F3, `_mark_last_recording_transcribing` passing `None` survives
`test_stream_finalize_keeps_settings_snapshot_for_queued_result`, which
asserts the settings snapshot and not the id (another test in the file catches
it). It refuted four hypotheses of its own -- the new tests passing vacuously
at `bab0935`, `_StoreWithIds` changing behaviour, the 581 moving, w18-m2
caught by one test only -- and read what the three wave-18 mutants pin: m1 the
stop road's test alone, m2 the slot road's test and, unscoped, the completion
test of `test_controller.py`, m3 the older row's test and both cancel tests.

**The reproduction.** The reach probe writes its facts to a directory named by
an environment variable and asserts nothing about its export, so the same file
ran from the repository with `-c pyproject.toml --rootdir=.`
(`SP/wave19/lead/out/reach_facts/*_real.json`): identical to the export's
files up to ids, stamps and paths, on all four bad-id roads and both
load-refused roads. The three docs errors reproduced from the files:
`SP/wave18/CLAIMS.md` carries 11 claim ids; the seven `test_controller*.py`
files at `bab0935` collect 172 + 22 + 5 + 305 + 5 + 2 + 65 = 576 and the five
named files 172 + 305 + 5 + 65 + 31 = 578, so the difference is
`test_controller_audio_devices.py` (22), `test_controller_hotkey_collision.py`
(5) and `test_controller_import_lease.py` (2) out and `test_main_signals.py`
(31) in; and the five wave-17 test functions
(`test_a_silence_gated_recording_names_the_recording_its_persist_wrote` from
`e4351fa`, the four background-road tests from `69f5151`) are absent from
`5a3bed0:tests/test_controller_coverage.py` -- the wave-18 reach lens ran them
at `bab0935` only (`existing_wave17_tests_bab0935.txt`, 10 items, among them a
wave-16 test its `-k` swept up) and the four pre-existing `test_controller.py`
tests at both revisions.

**Corrections to the Wave 18 section.** Made in place, in that section's Range
and Reproduction paragraphs: "14 written claims" reads 11; the file-set
sentence names the three files the lens added and the one it lacked, with the
arithmetic 576 - 29 + 31 = 578; and the wave-17 tests are recorded as passing
at `bab0935` and absent at `5a3bed0`, with only the four pre-existing tests
outcome-identical at both. `SP/wave18/lead/docs_wave18.py` keeps the wrong
text; the section is the record, and this paragraph says what moved in it.

**Judged, with the reason.** Finding A is P4: the real store's
`save_recording` builds its state with `uuid4().hex` and returns that state
(`last_recording_store.py`), so no production road hands the stop road a state
without an id, and the probe's store is one that violates the contract its
base class keeps. Under that store the behaviour is the safe side of the
wave-18 decision: the job that cannot name its recording marks nothing, where
the road that recovered the id at `bab0935` was the re-read of the slot -- the
wave-18 defect, which named another recording once the slot had moved. A
`created_at` fallback in `_persist_last_recording_audio`, the asymmetry the
lens noted against `_current_last_recording_id`, would key the marks by a
stamp the uuid on disk never equals and change nothing; not added. Recorded
with it, pre-existing and outside the range: the time fallback of
`main._last_recording_already_transcribed` accepts `0 <= history_ts -
audio_mtime <= 180`, the history stamp is truncated to seconds and the file's
mtime is not, so an entry written in the same wall-clock second as the audio
is refused (`SP/wave19/lead/out/time_fallback_probe.txt`: delta -0.148 s, not
accepted) -- reached only when the id match fails, which the real store's id
prevents; P4. The three docs errors are P4, corrected above. F1 is P4 on the
user's scale and the class the loop has been closing since wave 13, one layer
down: a guard in the real store that nothing pinned. The store's
conditional-transition test drives the stale id through `mark_canceled` as
through the other three marks and then cancels under the current id (red on
the guard-dropped store at `True is False`). F2 and F3 are P4 test-design gaps
caught by siblings; the two tests assert the id their mark carried
(`canceled_ids == ["rec-1"]`, `transcribing_ids == ["rec-1"]`; red on their
mutants at `[None] == ['rec-1']`). Minutes each, fixed on the spot. No
production code moved in this wave, so no fix re-enters the loop: the wave is
the round the loop ends on if the next reading of its findings holds --
nothing in code, no P1 or P2 open.

**The commits and the mutation round.** `bb699bb` pins the three marks, tests
only, signed. Three mutants (`SP/wave19/lead/mutate_wave19_before.txt`,
`mutate_wave19.txt`): the store's cancel guard dropped, the cancel mark
unkeyed, the transcribing mark unkeyed -- 3 of 3 survived the tests as they
were, the reproduction of F1-F3 on the real tree, and 3 of 3 detected after
the edits. The wave-18 harness re-run at `bb699bb`: 3 of 3
(`mutate_wave18_head19.txt`). The five named files after the edits: 581
passed; `tests/test_last_recording_store.py`: 8 passed. The full suite on
`bb699bb`, 18 September: 2884 passed, 1 skipped in 177.48s (0:02:57).

**What remains unverified.** The reach lens's own list -- a store raising from
every `save_recording` or `load()`, marks that raise, a history write that
raises -- reasoned from the unchanged exception arms and not run in this wave;
its three-recording probe; a real refused read of the state file, still. The
tests lens's own list: the internals of
`test_controller_background_insert_failure.py` and `test_controller_queue.py`,
which hold no reference to the last-recording store; and a real rejection by
the store under a controller test, which the fake still never gives -- the
real-store tests of `test_controller.py`, the store's own file and the reach
probes are what cover that. The breakers' report files were refused by the
harness again, so their reports exist as their final messages, saved by the
lead under `SP/wave19/lead/reports/`; a facts lens that finds no report there
is reading a later day.

## Release preparation for v0.9.0 (2026-09-18)

The adversarial loop ended with wave 19. What follows is the work between that
round and the tag: closing the two gates that would have stopped the release,
and measuring on the real operating system what the review fixes had only been
shown against fakes. It matters more than usual, for a reason found on the way:
the owner's daily instance was a source-tree process started on 2026-09-16 from
`45f78a1` -- its log still writes the old `text_insertion outcome=...` line and
no `paste_transaction` -- so none of the review fixes F01-F13 and none of waves
11-19 had run in daily use before this release.

**The npm advisories are closed, and "no patch exists" was stale.** Both open
advisories (sharp < 0.35.4, GHSA-rgj7-g3m4-5g8c; adm-zip 0.5.9-0.6.0,
GHSA-vwc7-r8mq-g2x9, reached through `onnxruntime-node`) are fixed by
Transformers.js 4.3.0 (published 2026-09-16), which declares `sharp ^0.35.4` and
`onnxruntime-node 1.30.0` itself; both `overrides` in `package.json` are gone
(`76cae50`). `npm install --package-lock-only` kept the vulnerable adm-zip
0.6.0 because the existing lock entry still satisfied `^0.6.0`;
`npm audit fix --package-lock-only` moved it to 0.6.1. Measured before the
bump through the app's own transcriber against a throwaway install: Cohere,
Granite 4.1 2B and Granite 4.0 1B on `webgpu` and `cpu`, a German and an
English clip each -- twelve transcripts byte-identical to 4.2.0's, every
requested device reached without a fallback. The audit step is a gate of the
release workflow too, so the open advisories would have stopped the build.
The owner's standing preference is recorded in AGENTS.md and in his global
instruction file: the newest release with the fewest known vulnerabilities as
long as it runs.

**The release gate ran in an environment only a release ever exercised, and
it had rotted twice.** The first dry run for v0.9.0 (`workflow_dispatch`, run
35378290905 on `76cae50`) failed in "Run the release test suite": 7 failed,
2855 passed, 23 skipped under `QT_QPA_PLATFORM=offscreen`, while `quality.yml`
was green on the same commit on the real desktop (2884 passed, 1 skipped). The
seven are layout tests added since 2026-08-23 without the `pixel_exact`
marker; all seven fail the same way locally under offscreen in three seconds
(a 1088 px need where the real font gives 611, a button measuring 90 px where
the shipped size is 58). v0.8.0's log (run 30862693087) shows the same class
one release earlier, and corrects what the workflow comment said about it: not
"failed on an artifact" alone -- two tests failed under offscreen, then the
suite printed nothing past 96% from 23:36:18 until GitHub cancelled the job at
05:34:12, six hours after it started. The log cannot say which test hung.
`1ffd2eb`: the release test step is now the same command as `quality.yml`'s
with no `QT_QPA_PLATFORM`; the seven tests carry the marker for headless runs
(3 passed, 7 skipped under offscreen afterwards; the real-desktop suite still
counts 2884 passed, 1 skipped, so they still run where they mean something);
`faulthandler_timeout = 600` makes a future hang name its test. Second dry
run 35380486308 on `1ffd2eb`: every step green -- 2884 passed, 1 skipped in
302.49 s on the runner's desktop, `found 0 vulnerabilities`, the PyInstaller
bundle, the Inno Setup installer (compiled in 171 s), its checksum and a
540 MB artifact. It is the first complete build of this workflow since
v0.7.1 on 2026-07-21.

**The repository is protected against force-push and deletion of `main`.**
Ruleset 23672739 (`deletion`, `non_fast_forward` on the default branch, no
bypass actors). Read back before and after: the repository is public, its
only collaborator is the owner, and before this there was neither a ruleset
nor branch protection. A stranger can read, fork and open a pull request; only
the owner can push, merge, change settings or delete the repository. Actions'
default token is read-only and workflows from first-time contributors need
approval.

**Real-desktop measurements of the review fixes** (scratch probes, 2026-09-18;
each ran under a throwaway `APPDATA`, captured the owner's clipboard first and
put it back, and waited for the owner to be idle -- he had been for 436 s):

- *Clipboard formats (F12).* Text, `HTML Format`, `CF_DIB`, `CF_HDROP` and
  `Preferred DropEffect` written independently through pywin32, then the real
  `Win32ClipboardBackend` capture -> transcript -> restore: all five
  byte-identical on an independent read, `CF_BITMAP` synthesized again by
  Windows. Explorer's own paste (Shell COM `InvokeVerb("paste")`) still MOVES a
  cut file and COPIES a copied one after the app's round trip -- the hand check
  AGENTS.md asked for, done by the machine.
- *The paste transaction (F01/F02/F07).* Into a real top-level `EDIT` window on
  a GUI thread with a message pump: the `WM_PASTE` road pasted exactly once and
  restored text and HTML immediately (`paste_transaction id=1 ...
  outcome=pasted restore=immediate`); the `SendInput` road landed exactly once
  16 ms after the call, the clipboard still held the transcript right after it,
  and the deferred restore ran as logged (`clipboard_restore id=2
  outcome=restored delay_ms=1500`). With the foreground moved to a second
  window inside the settle sleep the transaction raised "The foreground window
  changed before the paste keystroke; nothing was pasted.", neither window
  received text and the clipboard came back.
- *Unreadable store files (F10), with real locks.* `CreateFileW` with share
  mode 0 -- what an antivirus scan or a backup tool does -- on the transcript
  history, `settings.json` and the last-recording state, 23 checks, all as
  designed: a second open really fails (`PermissionError`), `load()` answers
  the empty default in memory, `add_entry`, `clear`, `export_to_file`, `save`
  and `mark_completed` raise `StoreUnavailableError` with the user-facing
  text, a previous export survives, nothing is moved aside or added while
  locked, every byte is unchanged after the lock is gone, and with only the
  primary locked the backup's entries are answered while writes stay refused.
  The repository's tests patch `Path.open`; this is the first run against the
  operating system's own refusal.
- *Real providers, with the keys in the Windows credential manager* (read by
  the app's own `KeyringSecretStore`, never printed): AssemblyAI batch 8.02 s
  for a 13.4 s German clip, 5.0 s for the English one in auto mode, 4.39 s for
  a real 7.3 s recording; Groq 1.61 / 0.91 / 0.68 s; AssemblyAI
  Universal-3.5 Pro streaming at real-time pace: connect 0.75 / 0.43 s, first
  partial after 1.71 / 1.39 s, 13 / 7 partials, `stop_stream` 0.46 / 1.08 s
  against its 8 s budget, no stream error; and a quit during the batch poll
  ended the wait 0.47 s after `request_transcription_shutdown()`, naming the
  transcript id and its last status. The probe's own `close()` on the
  AssemblyAI transcriber failed because that class has none -- the controller
  guards with `hasattr` (`_close_cached_transcriber`), so that was the probe's
  defect.
- *The frozen bundle.* No bundle had been built since v0.7.1 (v0.8.0 never
  got that far), so two releases of new dependencies had never run frozen.
  Built locally with the repository's spec into a scratch folder (866 MB) and
  run under a throwaway `APPDATA` with `HF_HUB_OFFLINE=1`: the scan worker
  lists the 12 cached models in 0.44 s; the benchmark worker transcribes the
  German clip correctly with one model per runtime -- Parakeet through onnx-asr
  and its package data (RTF 0.049), `tiny` through CTranslate2 (0.028),
  Nemotron through ORT GenAI on CPU (0.223, with the documented DirectML
  fallback note), Cohere through the bundled Node runtime on WebGPU (0.144);
  the GUI starts, preloads Parakeet in 2 s and reports the three hotkeys as
  held by another program with Windows' error 1409 named, which is the
  wave-era `get_last_error` fix seen working frozen (the owner's instance held
  them). With the clean Transformers.js 4.3.0 install swapped into the bundle,
  so that it matches what CI builds, Cohere, Granite 4.1 2B and Granite 4.0 1B
  transcribe on `webgpu` and `cpu` without an error or a fallback. One-run
  RTFs on a busy machine; they show the path works, not how fast it is.

**The external review file is closed.** `2026-09-12-code_review.md`, the
owner's untracked copy of the external review, was read again in full: all
thirteen findings map to fix commits (F01/F02/F07 `f20fdbc`, F03 `b556b08`,
F04 `86cd4ae`, F05/F06 `b567b3c`, F08 `47bc304`, F09 `fb28f4c`, F10 `467788f`
and `2bba644`, F11 `a11ddab`, F12 `c52ea82`, F13 `7640563`), and its two
recommendations -- real Windows integration tests and a diagnostic mode -- are
what the probes above are a first version of. The file went to the Recycle
Bin.

**What remains unverified, and what would settle it.** The installer itself
and an upgrade over an installed v0.7.1 (a machine on which installing is
acceptable); Authenticode, because no signing identity exists, so the in-app
update will download and verify the checksum but refuse to launch the
installer by design (its dialog then offers the download folder and the
release page); a Chromium or Electron target's late clipboard read (the
Known limitation stands; an instrumented browser target); the Azure model-name
casing and MAI-Transcribe-2 (an Azure Speech key and endpoint, none is
stored); the Parakeet failure reported from the corporate machine, never
reproduced here (that machine's `%APPDATA%\stt_app\logs\dictation.log` after
one failing dictation on this release).

## After v0.9.0: a benchmark decides what `auto` starts with (2026-09-18)

**What it is.** The owner asked for the ONNX device choice to follow the
hardware: on some machines the GPU is quicker, on others the CPU, and a user
who does not know which should not have to read a benchmark table and pin a
device by hand. A finished in-app benchmark that measured a Cohere, Granite or
Nemotron model on at least two devices now stores, per model, the device
`auto` starts with (`AppSettings.onnx_auto_preferred_devices`); a pinned
device always wins. The rules are in `AGENTS.md`; this section records how it
was built and checked.

**How it was built.** The lead designed it (the preference inside
`AppSettings` rather than in a store of its own, because `reload_settings`
compares the identities of two settings snapshots; the field carried through
the dialog's save path; the Node runner's optional `--prefer`), wrote a
specification, and handed the implementation to a subagent on a larger model
that performed no git operations. The lead then read every source diff, and
changed four things before committing: the status sentence said "Auto now
starts with WebGPU" for a run that had kept WebGPU first; the note called the
first device "confirmed as the fastest" although it also stands when another
one was quicker by less than the band; a comment cited "about 2%" run-to-run
noise with no source; and one runner assertion assumed Windows.

**The noise figure is measured.** The owner's real `benchmark_history.json`
(read from a copy) holds six runs with 31 cases of two or more runs each:
the runs of one case differ by a median of 4.1%, the 90th percentile is 26%
and the maximum 36% -- always a first run carrying the warm-up (WebGPU shader
compilation: 0.112 against 0.080 on the next run; the CPU's first run is
slower too, 0.566 against 0.439). The Run Benchmark window defaults to one
run, so a comparison is normally cold against cold. 10% is a design value
above the median, not an optimum.

**Negative control.** Nineteen single-change mutations -- the carried field
stamped to `{}`, either dialog snapshot not updated, `settings_changed` not
emitted, the identity slot dropped for either runtime, the factory not
passing the device to either runtime, `--prefer` never reaching the command
line, `resolveDevice` ignoring it, the 10% threshold dropped, an unknown
device surviving normalisation, a pinned policy honouring the preference, a
canceled run or a shutting-down dialog writing, the note never reading the
measurement, a measured CPU still reported as a fallback in either of two
places, the kept-order sentence announcing a change, the reader ignoring the
pinned policy -- each failed at least one test. Files were restored byte for
byte after each.

**Real end-to-end checks** (sandboxed `APPDATA`, `HF_HUB_OFFLINE=1`, the
owner's cached models and one of his recordings, Ryzen 5 7600X + Arc A750):
- The transcriber built by the factory started its real Node child, and the
  command line the OS reports for that child ends in `--prefer cpu` for a
  stored CPU (runtime device `cpu`, status "ONNX runtime active on CPU (the
  fastest device for this model in your benchmark).", no warning) and is
  byte-identical to the unmeasured one for a stored WebGPU and for a pinned
  WebGPU with a stored CPU. The same 44 s recording gave 491 characters in all
  four cases; 9.9 s cold on WebGPU, 21.1 s on the CPU.
- A real "GPU + CPU comparison" run through the settings dialog (never shown)
  and the real out-of-process worker measured Granite 4.0 1B at 0.097 on
  WebGPU against 0.441 on the CPU: `{"granite-4.0-1b-speech": "webgpu"}`
  reached the sandbox `settings.json`, `settings_changed` fired once, and the
  status line read "Auto keeps WebGPU first ...". A Cohere run that started
  from a stored CPU measured 0.115 against 0.180 and read "Auto now starts
  with WebGPU for cohere-transcribe-03-2026."
- Applied to the recorded 2026-08-25 run, the rule keeps WebGPU for all three
  pipeline models (1.6x, 4.2x and 4.6x quicker than the CPU), so on the
  development machine the feature changes nothing about daily dictation.

**The review** (two breakers with different lenses, one round, then one
reviewer over the fixes) found no defect in persistence, the controller's
reload decision, the damaged-file handling or the runner's argument parsing,
and three things that were fixed:
- *The incumbent was the default device, not the device `auto` starts with
  today.* Run 1 moved `auto` to DirectML by 15%; run 2 measured DirectML 5%
  ahead, inside the band, and the rule moved `auto` back to WebGPU -- the
  device that run's own numbers called slower -- with a model reload, and the
  run after it could move it forth again. The stored device is the incumbent
  now when the run measured it. Reproduced through the dialog before the fix.
- *"Your last benchmark" was false.* The map is merged across runs, so an
  entry can be older than the last run. The notes say "your benchmark".
- *A comparison on a machine whose GPU targets fail was a silent no-op.* One
  error case and one CPU case is no comparison, nothing is stored, and the
  note that had asked for exactly that run said nothing. The status line now
  reads "Auto's device order for <model> is unchanged: only CPU could be
  measured." Storing the CPU on that evidence was rejected: a GPU that failed
  once would pin the CPU until the next benchmark.
Recorded rather than changed: runs are never combined (a run that could not
measure the stored device replaces it from its own numbers), and there is no
button to forget a measurement.

The reviewer over those fixes (`10fd05b`) could not break them: its sequence
probes through the real dialog and store -- thirty runs with two devices kept
within 9% of each other, the exact 10% boundary in both directions, stored
values in the wrong case, of the wrong type or naming a device the model's
chain cannot reach -- wrote exactly once and never moved the device back. It
found two leftovers of the rewording, a "last benchmark" in a factory comment
and a test docstring and one over-long line in `docs/models.md`; both were
corrected without another round, which ended the loop after one round and one
follow-up with no P1 or P2 open.

**Lesson.** A threshold that protects "the default" is not the same as one
that protects "what happens today". The first version's tests all started
from an empty map, where the two are the same thing; the defect needed a
second run, and it took a reviewer thinking in sequences to ask for one.

## After v0.9.0: Granite Speech 5.0 470M TurboCTC as a fifth local runtime (2026-09-19)

**What was asked.** The user had exported IBM's Granite Speech 5.0 470M
TurboCTC to ONNX in three precisions on a side branch
(`feat/granite-speech-5-onnx-export`) and remembered "INT8 is faster on the
CPU, FP16 on the GPU"; the request was to ship both variants and pick per
device.

**What the branch's own reports say** (`reports/benchmark_*.json`, one 29.4 s
clip): CPU with 12 threads, INT8 0.28 s, FP32 0.97 s, FP16 8.50 s; DirectML on
an Arc A750, FP32 0.107 s, INT8 0.137 s, FP16 0.179 s. The recollection is
half right: INT8 is the CPU variant by a factor of three, but FP16 is the
*slowest* of the three on that GPU and thirty times slower than INT8 on a CPU,
and the best any GPU variant buys over INT8 on the CPU is 0.18 s per
half-minute recording. So one variant shipped -- INT8 on the CPU -- and the
GPU variant went to the user as a decision with its cost named, instead of
being built on a premise the measurements do not carry.

**A premise corrected on the way.** The work was first planned as blocked on
"the exports have to be hosted somewhere". They already were: the branch had
published `qwertz92/granite-speech-5.0-470m-turboctc-onnx` (last updated
2026-09-04). One API call settled what a planning paragraph had assumed.

**How the port was proven.** The feature extractor is a numpy reimplementation
of a `transformers` class the app cannot import (torch, torchaudio). A
prototype was checked first against the real processor in the branch's WSL
environment: features within 2.4e-5 on 20 clips, token streams identical
20/20. The committed fixture comes from the real processor, not from the port
(7,840 samples chosen for an odd mel frame count and a silent stretch, the two
branches a smooth clip never enters). The one clip where the ONNX INT8 text
differs from the PyTorch argmax differs in the branch's own INT8 report too,
so it is quantisation, not the port.

**Findings of the lead's verification pass over the implementation** (an Opus
subagent wrote it against a written specification; none of these is visible in
a green suite):
- A WAV header declaring a sample rate of 0 raised `ZeroDivisionError` out of
  `transcribe_batch`: `wave` validates channels and sample width, not the
  rate, and this runtime resamples. Fixed in the shared reader, which the
  onnx-asr runtime uses too (there the 0 reached the model as `sample_rate=0`).
- The layout test's "repository listing" carried two invented file names
  (`conversion/convert.py`, `reports/parity.json`) under a comment saying it
  had been listed that day. Replaced by the API's real 27 entries.
- `docs/models.md` still said "the three listed below" above a table of four,
  gave one file in GiB beside another in MB, and told the reader how to clone
  only the INT8 graph without saying where the clone has to go.
- The Local tab gained a fourth per-family branch for its row suffix while the
  two onnx-asr rows still said nothing; one rule over the two shared tables
  replaced all of them.
- `config.py` still called Parakeet "the fastest local model by a wide margin"
  with single-run figures (0.042 against 0.152) -- the wording AGENTS.md had
  retired: `tiny` is quicker on that very recording, and this model measured
  RTF 0.016 on its English clips.

**Verification with real means.** The app's own transcriber against the real
graph in a sandboxed Model Dir (files byte-identical to the hosted ones): 20/20
clips equal to the validated prototype, 563 s in 8.1 s across several passes,
a cancel honoured after 0.46 s, WAV path / WAV bytes / raw PCM identical. The
download was checked as a plan only -- `snapshot_download(dry_run=True)` with
the layout's allow-patterns lists nine files and 552,442,697 bytes -- because
fetching half a gigabyte needs the user's permission. A 20-mutant negative
control over the new behaviours left no survivor (one mutant had to be re-run
by hand: its anchor matched twice, which the harness reported instead of
mutating the wrong line). A PyInstaller 6.22.0 bundle built from `0d1c5b2`
into a scratch folder was run through `release_check_frozen_bundle.py`, which
gained `--model-dir` for exactly this: the frozen worker found the model,
loaded it in 1.6 s and returned the prototype's text at RTF 0.016. And the
app's own benchmark runner measured it against its neighbours on the branch's
29.4 s clip, CPU, three runs after a warm-up: 0.0135, against 0.0245 for
`tiny`, 0.0501 for Parakeet and 0.1593 for `small` -- the fastest local model
on English, with text that has no capitals, no punctuation and no apostrophes
("mister quilter is manner"), which is why it did not become the default.

**Lessons.**
- *Check whether the blocker exists before planning around it.* "Needs
  hosting" cost a paragraph of plan; the listing call cost a second.
- *A remembered benchmark result is a hypothesis.* The reports were in the
  repository; reading them changed the design from two variants to one.
- *A port is proven by the original's output, generated by the original.* A
  fixture produced by the port itself would have pinned the port's mistakes.
- *"Listed on <date>" is a claim.* A test fixture that names files has to come
  from the listing, not from what such a repository usually contains.

### Review round on the Granite Speech 5.0 runtime (2026-09-19)

Two read-only reviewers with fresh context over `293eb8b..ab427e1`, one on
numbers, boundaries and a second actor (real model, no Qt), one on reach, UI
texts, docs, the download plan and the frozen-bundle check. Every finding was
reproduced by the lead before anything changed; the reviewers' own labels were
re-triaged by what a user notices.

**Not refuted, with the real model:** one load under a preload/transcribe race
and a `close()` from another thread mid-run; 20/20 clips by path, WAV bytes and
raw PCM; the 563 s recording (1356 of 1356 words, cuts at near-silent frames);
`_read_wav_float32`; `resample_linear` bit-equal to the pre-refactor Nemotron
code over 216 combinations; the speed figures, the 552,442,697-byte / nine-file
download plan and the frozen check (8 OK, 0 FAIL, 3 SKIP).

**Fixed.**
- *The WAV header's sample rate was an amount of work nobody bounded.* A WAV
  declaring 1 Hz around ordinary PCM turned 3,244 bytes into 25.6 million
  samples (1,600 s, ten graph passes) -- the reviewer called it P1; re-triaged
  to P3, because it takes a damaged or hostile file the user imports
  themselves and costs time and memory, not data. Nemotron has had the same
  road since it was added, so `resample_linear` itself refuses a source rate
  below 8 kHz now. Removing the two readers' `<= 0` guards in favour of that
  one rule was tried and reverted within the hour: an onnx-asr test pins the
  reader's guard, rightly -- that runtime never reaches the resampler, and
  leaning on the library's own validation would have made the app's behaviour
  a property of someone else's release.
- *The benchmark recorded a German run that never happened.* The ONNX runner
  stores the language that was asked for; the Granite CTC graph takes none and
  fell back to Auto. The window refuses German with an English-only model up
  front, so only the CLI reached it; the runner refuses it per model now, as
  it already did for Canary without a language.
- *A sentence named a model by an id that is nowhere on screen*, and the test
  written with the feature asserted that id. It names the on-screen label now.
- The download script's `--help` still said "Three models are not mirrored"
  (four); a test ties that text to `MODELS_WITHOUT_MODELSCOPE_MIRROR`. Two
  hint texts listed every model that ignores a setting except the new one.
  The Local tab elides its two longest rows at the default width (810 and
  809 px against a 788 px viewport); every row carries its text as a tooltip.

**The red CI run was the lead's own test.** Run 35407923973 failed on
`ab427e1` (1 failed, 3113 passed): the blockwise-STFT test asserted bit
equality of two results that both go through a BLAS product. OpenBLAS picks
its kernels for the CPU it runs on; set by hand (`OPENBLAS_CORETYPE`), Zen,
Haswell and Core2 give a one-step difference (1.19e-7) and SkylakeX,
Sandybridge, Nehalem and the development machine's default none. The parent
commit had been green on another runner. The test compares within 1e-6 now; a
real blocking bug moves a feature by more than 1.4.

**Recorded, not changed:** a cancel during the 1.4-1.7 s model load surfaces
when the load ends (one blocking call; the same for onnx-asr);
`extract_features` answers an empty array below 162 samples where the original
extractor raises (no visible difference: `transcribe_batch` returns "" for it
either way); `split_into_passes` has three argument combinations its one call
site never passes; the resampler's float64 position arrays cost about 3.7 GB
per hour of a 48 kHz import (measured at ten minutes: 614 MB).

**Lessons.**
- *Bit equality is for copies.* Anything that went through BLAS is compared
  with a tolerance, and the tolerance comes from a measurement next to the
  magnitude of the bug the test exists for.
- *A value read from a file header is an amount of work.* Bound it where it
  turns into one, not in each reader.
- *A reviewer's severity label is a claim too.* Reproduce, then re-triage by
  what the user notices -- in both directions.
- *The test written with the feature shares the feature's blind spot.* It
  asserted the settings id because the code printed the settings id.
- *A wording change has a test somewhere else.* Every file this round touched
  was green on its own; the full suite had one failure (1 failed, 3136 passed),
  in a dialog test that pinned the device tooltip's old "Cohere, Granite and
  Nemotron". The count was read before anything was committed, which is the
  only reason it cost a rerun and not a red `main`.

### MAI-Transcribe-2 for the Azure engine (2026-09-19)

The owner asked whether Microsoft's MAI models should replace the Azure engine.
They are the same thing: "Azure LLM Speech" is the service, MAI-Transcribe the
model behind it, and Microsoft offers no MAI API outside Azure. What the app
lacked was the current model. `mai-transcribe-2` (announced 2026-09-03, 60
languages, "$0.10 per hour as a limited-time offer until the end of the year"
against $0.36 for 1.5) is the default now; `mai-transcribe-1`, deprecated by
Microsoft on 2026-08-20, stays selectable with a label that says so. Settings
schema 24 moves a file without an Azure endpoint to the new default once.

Test-first: eight tests red before the source change (two language tables, the
API names, the labels, the Filipino code, the default, the request body, the
migration), green after it.

**Lessons.**
- *A provider's model roster is a dated fact.* Sixteen days after the
  announcement the app's default was one generation behind and its oldest
  model had been deprecated for a month. A test can pin the lists to the
  documented table; nothing in the suite can know that a newer model exists,
  so the roster is read again before a release.
- *Compare a copied table in both directions.* The 1.5 list had been missing
  `zh` since it was written; "every offered code is documented" passed, and
  only "every documented code is offered" found it.
- *Still not verified live.* No Azure resource was available; the casing of the
  model name follows every example on Microsoft's page and nothing else.

### Review round 2: the round-1 fixes and MAI-Transcribe-2 (2026-09-19)

One read-only reviewer with fresh context over `ab427e1..777f557`, given the
claims and none of the reasoning. **No P1 and no P2**, so the loop ends here
after two rounds. Two P4 findings, both reproduced by the lead before anything
changed:

- *The English-only guard refused a language made of blanks.* `--language " "`
  is truthy, so `language or "auto"` kept it and the guard named "the language
  '  '". Reproducing it showed the larger half: the same blank passed Canary's
  `not language` check, behind which the runtime maps an unknown code onto a
  trained one -- the translation that check exists to prevent. The runner now
  reads the language once at entry (stripped, empty is `None`). CLI only; the
  window sends Auto, German or English.
- *A quotation the cited page does not contain.* `docs/provider-costs.md`
  quoted Microsoft on MAI-Transcribe-1.5 as "leading the accuracy-speed Pareto
  frontier". The announcement's markup has no "Pareto"; it says "a leader in
  terms of accuracy x speed on the Artificial Analysis leaderboard" and "across
  43 languages" (the row said 42-43). The sentence is older than this round,
  but the round had added "both statements are the vendor's" beside it.

**Not refuted by the reviewer's probes:** resampling value-identical to
`ab427e1` for seven rates from 8 to 96 kHz, and 7999 refused where 8000
passes; the three blocking bugs the
blockwise-STFT test exists for move a feature by 1.48-1.76 when injected, so
the 1e-6 tolerance still fails for each; row tooltips equal to the row text by
construction (one variable, one writer); the texts of `992c342` against
`config.py`; the refusal message fits its reserved two lines (40 px of 42 at
9 pt) with bit-identical geometry before and after; the codes sent to Azure an
exact set match with Microsoft's table for both models; the schema-24 matrix
(schema as a string, negative, missing, 24, 999, a whitespace endpoint), the
rewrite at load and a later deliberate choice of 1.5 surviving the next start;
regions, limits, the price and rank quotations, both announcement dates and
the deprecation date, each verbatim.

**Negative control.** Every fix of the two rounds was written against a test
seen red first, with two exceptions that have no test: the Run Benchmark
device *note* (a label held in a local variable; the tooltip beside it is
tested) and the corrected quotation (documentation).

**Lessons.**
- *A sentence that vouches for its neighbour inherits the neighbour's errors.*
  "Both statements are the vendor's" was true of one of them.
- *Fix garbage input where the value enters.* The reviewer's suggested fix was
  the guard; the entry point closed the guard and Canary's check together.

### Before 0.10: field feedback on the download, the tabs and the providers (2026-09-21)

The owner used the 0.10 candidate for a day and reported what he saw.

- *The download display was wrong in three ways from one cause.* A steady
  100 Mbit/s download read "measuring speed", then one absurd rate, and the
  percentage jumped from 0 to about 30. Progress was the `st_size` sum of the
  destination, and a Xet-backed repository is written out of order, so the
  size is the highest offset, not the bytes present (synthetic writer: 36.4%
  claimed with 12.1% present). The lead's second suspect, a stale Windows
  `stat`, was measured and refuted. The worker now reports the downloader's
  own byte count through `snapshot_download(tqdm_class=...)`; directory growth
  is the fallback. The bar is matched by its exact name because
  huggingface_hub 1.32.0 adds a second byte bar that never reaches the file
  size. Not verified: a real network download.
- *An empty strip under the last model in the picker.* `findChildren` walks
  the parent tree, and `_configure_combo_popups` ran before the tab widget was
  parented: it reached 3 of 21 combos. Qt sizes a popup by its first
  `maxVisibleItems` entries and a separator is an entry 2 px tall, so the
  popup came out up to 28 px short and per-item scrolling left that blank.
- *"Local" and "Remote" sounded like the place to choose a model.* The tabs
  are now Transcription, Hotkeys & Display, Audio, Models, API Keys, History,
  Import Audio and Benchmark; the notes beside the model say where downloads
  and keys live; a reserved note says when the selected model ignores the
  custom vocabulary (`config.supports_custom_vocabulary`, pinned against the
  factory).
- *OpenAI's models had moved on.* `gpt-transcribe` is the default (schema 25);
  the three older models are removed by OpenAI on 2027-02-26 and say so. Its
  request differs (`languages[]`, `keywords[]`), and a vocabulary term with
  `<`, `>`, CR or LF is dropped because OpenAI rejects the whole request for
  one. Not verified against the live service: no key.
- *Providers that were not added.* Soniox and Voxtral are neither more
  accurate nor cheaper than MAI-Transcribe-2 and Scribe v2 on Artificial
  Analysis' English leaderboard (read 2026-09-21), which was the owner's
  condition. Granite Speech 5.0 has no multilingual variant.
- *A documentation claim that was wrong since it was written:* Azure's F0 free
  tier does not cover LLM Speech; Microsoft's quotas page says "Not
  applicable" in every row.
- *Every Python dependency went to its newest release*, assemblyai across a
  major version (0.64.33 to 1.5.5), and each was measured through the code
  that uses it: the live AssemblyAI and Groq services 4/4, one real model per
  local runtime. `uv lock --upgrade` does not move an exact pin; `uv tree
  --outdated --depth 1` shows it.

**Lessons.**
- *Measure the suspect you like least too.* The lead offered two causes for
  the download display; the agent measured both and one was false.
- *A selector by a property picks up the next thing that shares it.* The byte
  bar is matched by name, not by `unit="B"`, because the next library version
  adds a second bar with that unit.
- *A helper that walks the widget tree must run after the tree exists.*

### Review round 1 on the pre-0.10 batch (2026-09-21)

Three read-only reviewers with fresh context, one lens each (the download
rework, the settings and OpenAI changes, the external facts in the docs), given
the claims and none of the reasoning. Every finding was reproduced before
anything changed.

- *P1, download:* the bounded `join` of the progress reader was followed by an
  unbounded `stream.close()`. With a grandchild holding the pipe it blocked
  16.56 s on the thread that holds both download slots -- the hang the bounded
  `wait()` beside it exists to prevent. A reader that outlives its join owns
  the pipe now (2.01 s for the whole call).
- *P2, download:* a file already complete is returned by huggingface_hub before
  any progress bar exists, so a nearly finished resume dropped from 100% to 0%
  at the worker's first event. The worker measures the completed files first
  and adds them to both numbers. The shipped test named "a resumed file starts
  at the bytes already on disk" covered only the partial-file case.
- *P2, settings:* three of seven missing-key errors still named "Remote
  Provider API Keys". They wrote the arrow as a character, so the search for
  "->" that renamed the other four never matched; the commit message had
  claimed all of them. One parametrized test over every remote engine now.
- *P3/P4, docs, six facts:* the summary of which free tiers renew was the
  wrong way round (the table above it was right); Granite Speech 4.1 2B's
  release was given as June where IBM's card says 2026-04-29 and the same
  sentence said "five weeks after" a March date; an Alibaba page was cited for
  a claim it does not make; two links were dead; Voxtral Mini 4B Realtime was
  missing from a survey meant to catch exactly that; one quotation was
  attributed to two pages of which one words it differently.
- *Not refuted:* the popup strip for every count of downloaded models from 0 to
  14 and all 21 combos; no widget moving over 8 engines x 14 models x 5
  devices at both widths; `supports_custom_vocabulary` against the factory and
  under fuzzing; the OpenAI request shapes and the schema-25 matrix; the
  tqdm shim against huggingface_hub 1.32.0's real call sequence; every price
  and leaderboard figure in the docs against the vendors' pages.

**Lessons.**
- *A rename is searched by meaning, not by one spelling.* "->" and the arrow
  character are the same sentence to a reader and different strings to grep.
- *Bounding one call in a cleanup does not bound the cleanup.* Every blocking
  call next to it needs the same question.
- *A summary sentence over a correct table is a second copy of the facts*, and
  it drifted inside the commit that wrote both.

### A stand-in for the Hub, and review round 2 on the download (2026-09-21)

A real download needs the owner's permission, so the lead drove the real
worker and the real huggingface_hub 1.32.0 against an HTTP server on
127.0.0.1 that serves generated bytes at a throttled rate. It confirmed the
new progress path (rate equal to the throttle, monotonic percentage) and found
two defects no unit test and neither review had:

- *huggingface_hub 1.32.0 never resumes a partial file* (upstream PR #4228:
  a process-unique `<etag>.<8 hex>.incomplete`, deleted in a `finally` the
  app's kill never reaches). The orphan was counted by the parent's first
  directory sample and held the percentage at the killed run's value until the
  restart caught up; nothing removed it. It is cleared before the child starts
  and before `snapshot_download`. This arrived with the lead's own dependency
  upgrade two commits earlier, whose measurements (live providers, five
  runtimes) had not included an interrupted download.
- *hub's symlink probe caches `True` before it tests*, so on Windows without
  the symlink privilege a second download thread dies with WinError 1314:
  11 of 12 runs cold against the zero-latency stand-in, 0 of 12 with the probe
  settled first.
- *The first run of the stand-in downloaded a real model.* Its tree endpoint
  answered with the wrong JSON shape, the worker took that for an unreachable
  Hub and fell back to the real ModelScope mirror: 78 MB of `tiny` into the
  temp sandbox, without the permission a download needs. Reported to the
  owner. A probe of the download path sets `STT_APP_DISABLE_MODELSCOPE=1`.

Review round 2 (one read-only reviewer over the round-1 fixes): no P1. The
baseline counted a blob twice where hub had copied it into the snapshot
(Windows without symlinks, `new_blob=False`); the release of a child could
close the spooled error log under a concurrent read and blank the failure
text; a docstring and this file said "five of six" call sites where there are
six of seven; one test asserted nothing; one cap depended on two tables
agreeing with no test saying so. All reproduced, all fixed, each fix with a
negative control.

**Lessons.**
- *A dependency upgrade is measured through every path that uses the
  dependency, including the unhappy ones.* "It downloads" was measured; "it
  downloads again after a kill" was not, and that is where the behaviour had
  changed.
- *A stand-in for a service must not be able to reach the real one.* The
  fallback that makes the app robust is exactly what turns a broken fake into
  real traffic.
- *A test that skips on the developer's machine protects nobody who develops
  there.* The symlink test skipped, and its docstring's reason for why that
  was fine was wrong.

### Review round 3 on the download housekeeping, and the release checks (2026-09-21)

One read-only reviewer over `e3619db`, eight claims. No P1 and no P2, so the
loop ended after three rounds on this batch. Two P3, both recorded under Known
limitations: the two-file validity gate lets `WhisperModel` fetch a missing
small file itself, past the slot and the new housekeeping; and the partial-file
walk follows an NTFS junction out of the destination. Not broken: the scope of
the orphan removal over every downloadable model and odd spellings of the Model
Dir, a destination that is a file or is ACL-denied, 5,000 orphans in 0.74 s;
hub's source has no path that reads a partial back; the symlink race (88 of 96
threads died cold, 0 of 96 with the probe settled) and the probe's key for five
spellings of the path; the baseline can only skip bytes, never add them; the
error-log lock; the three tests the reviewer reverted in a copy.

Release checks on the final tree: file locks 23/23, live providers 4/4, frozen
bundle 12/12 with all five local runtimes on the upgraded dependencies. The
clipboard check could not run: the workstation was locked, where every
`OpenClipboard` is refused with access denied while no window holds the
clipboard. The script reported that as a failed run; it now exits 2 ("nothing
measured") with the reason. The paste path is unchanged since its 19/19 of
2026-09-18.

**Lesson.** *A check that needs the person's desktop says so when the desktop
is not there.* "Failed" for a locked screen is the same defect as "passed" for
a run that measured nothing.

### v0.10.0 published (2026-09-21)

Tag `v0.10.0` (signed) on `5b6faec`, created by `scripts/create_release.py`
after its own suite run (`3292 passed, 2 skipped`). The dry run of the release
workflow had passed on `ddd3684`; the release run and the tag's Quality run are
green. Published: `stt_app-win-x64-setup.exe` (216,689,428 bytes), its
`.sha256`, whose text equals GitHub's own digest of the installer, and
`stt_app-win-x64.zip` (328,032,894 bytes). The app's `check_for_updates`
against the live API answers "update available" from 0.9.0 and "up to date"
from 0.10.0. Not verified by anyone: running the installer over an installed
0.9.0, the Azure and OpenAI engines against their live services (no key), the
Xet path of the reworked download display, and the clipboard check on the
final tree (the workstation was locked; the paste path is unchanged since its
last pass).

The owner ran the clipboard check on that tree on 2026-09-27 after
unlocking: 19/19, and the user's clipboard came back with the same six
formats it held before.

## 2026-09-30: a bring-your-own OpenAI-compatible endpoint

The owner's company gateway (a LiteLLM proxy) exposes the OpenAI routes, but
the key it issues has no transcription model: `POST /audio/transcriptions`
exists and has nothing to route to. The one working audio path is chat
completions with an `input_audio` part answered by a multimodal model, which
returned the German transcript of a 25 s clip. Measured by hand against that
gateway: without `reasoning_effort` the model spent roughly 600-750 reasoning
tokens and answered in 8-9 s; with `"low"` in 2.5-3.3 s; `"minimal"` and
`"none"` were rejected with HTTP 400, and chat models without audio input
reject the part with HTTP 400 as well. The gateway's token is a JWT valid for
two hours, printed by a helper command in 1.5-2.2 s.

Hence the `custom` engine: base URL, free-text model, two API styles, a key
command whose token is cached for five minutes and refreshed on a 401, and a
"Fetch models" button that reads `GET /models` (LiteLLM adds a `mode` per
entry, used to drop embedding/image/rerank models and sort transcription and
chat models first). The same engine serves local speech servers and hosted
OpenAI-compatible APIs through the transcription style. The chat style's
transcript comes from a general LLM and may paraphrase; the user docs say so.
Decisions are in `docs/agents/remote-providers.md`.


Found only by the live run against that gateway, after all unit tests passed:
the key command's output went through the helper that also trims error
lines, so the 861-character JWT was cut to 200 characters and every request
answered HTTP 401. The fakes printed short tokens. The token now keeps its
whole last line (`_last_line`), error text is capped separately
(`_error_tail`), and `test_a_long_token_is_sent_whole` fails with the old cap.
Live afterwards: model list (19 entries), connection test, and a German 25 s
clip transcribed in chat mode in 4.3 s; transcription mode fails on that
gateway with the backend's own HTTP 403, reported verbatim.

## 2026-10-01: AssemblyAI realtime on Universal-3.6 Pro

AssemblyAI launched Universal-3.6 Pro on 2026-09-29 as a streaming-only model
(read from AssemblyAI's SDK repositories and agent skill on GitHub; the
vendor site was not reachable from the development network). Realtime moves
to it (`ASSEMBLYAI_STREAMING_MODEL`): same $0.45/h with keyterms included,
same parameters, 32 languages against 19. Batch stays on `universal-3-5-pro`
because the pre-recorded API has no 3.6 id. No published accuracy figures
for 3.6 existed at the time. The installed SDK (1.5.5) already carries the
id. Not verified live: the development network blocks the vendor.
Update 2026-10-01: the vendor pages were read later that day
(assemblyai.com/docs/streaming/select-the-speech-model) and confirm the
streaming id `universal-3-6-pro` and the 32-language code-switching figure
(3.5: 19); the $0.45/h price and the "up to 100 keyterms" figure remain
unverified.

## 2026-10-01: Speechmatics, Mistral and region selectors in Settings

The Speechmatics and Mistral backends and the AssemblyAI/Deepgram EU regions
landed with no Settings widgets. `_construct_settings_from_widgets` builds a
whole `AppSettings`, so the seven new fields took their dataclass defaults,
read as edits against the baseline and were written over the stored values
on an untouched Save (a hand-set `"deepgram_region": "eu"` came back `us`).
The field guard test that exists for exactly this had not been run, because
the settings-dialog suites were excluded from the backend work. The fields
now come from widgets: model pickers for both engines on Transcription, key
rows and connection tests on API Keys, and one region selector per provider
(AssemblyAI, Deepgram, Speechmatics) on API Keys. Lesson: a new
`AppSettings` field is not done until the settings-dialog suites ran.

## 2026-10-01: review of the provider branch

- **A region label must not claim more than the vendor guarantees.** "US
  (default)" streamed AssemblyAI to `streaming.assemblyai.com`, which routes
  to the US or the EU. AssemblyAI now offers Automatic (default), US only
  (`streaming.us.assemblyai.com`) and EU only; Deepgram's default is
  "Global", its own word for `api.deepgram.com`.
- **A provider asked for JSON treats anything else as an error.** The custom
  endpoint pasted a BOM-prefixed or comment-led HTML page and a plain
  "Internal Server Error" as transcripts; chat `content: null` (a refusal, a
  cut-off answer) read as silence. One reader, `transcript_from_json`.
- **Waiting for EOF is not waiting for the child.** A key command that
  printed its token and exited 0 failed with a timeout because a grandchild
  held the pipes; `taskkill /T` cannot reach an orphan. The child now runs
  in a Windows job object, and the call returns once the child exited.

## 2026-10-03: a test that released another model's slot

- **A woken waiter and the next caller race for a free slot, in the app as in
  a test.** `test_a_finished_local_tab_download_lets_a_waiter_join` released
  a blocker's slot and only then started the explicit download, so the parked
  waiter could take the free slot first and download instead of joining: 1
  failure in 100 runs with 16 CPU-burning processes on 12 cores. Not a
  production defect (if the preload wins, the explicit entry joins it), so the
  test now parks the waiter behind the explicit download itself, where only
  the completion counter can release it. Lesson: a test of a join must hold
  the slot continuously, never hand it over.

## 2026-10-03: dependency sweep

`assemblyai` 1.5.5 to 1.6.1, `comtypes` 1.4.16 to 1.4.17, `onnxruntime-genai`
0.16.0 to 0.17.1, `ruff` 0.16.10, plus transitive `huggingface-hub` 1.33.0 and
`websockets` 17.2. Each was driven through its own code path (the real
AssemblyAI SDK with only the network stubbed, the real `IMMNotificationClient`
registration, one Nemotron pass in both modes), not only the suite. `av` 19.0.1
was refused: `uv lock --upgrade` would have taken it, and faster-whisper 1.2.1
cannot open a file with it, which no unit test of ours noticed because they stub
the model. Lesson: a transitive package with an open lower bound (`av>=11`) is
moved by the lock upgrade, so the code path that uses it has to run before the
lock is committed; `av` is now a direct pin with its reason and a test.

## 2026-10-03: a paste into no text field is reported, not claimed

The r27 investigation (B1) showed a SendInput Ctrl+V into a focused button,
list item or body of a Chromium page reporting success while nothing
landed: Chromium fires its paste event even there. After each paste that
reports success, a worker now reads the focus's caret (Win32 caret, MSAA
`OBJID_CARET`) and a Chromium focus with no caret is reported as doubtful:
no tone, an insertable row, the overlay's Insert. The lead's design asked
for "both say no caret" in every window; measuring it against a new Windows
Terminal window showed the prompt answering exactly that (invisible caret,
width 0) while it takes every paste, so "no caret" now counts only in
Chromium windows, the one class where it was measured to mean "no text
field". Lesson: a detector built from one application's measurements needs
a run against the applications that draw their own caret before its
verdict may reach the user. WM_PASTE is no longer sent to Chromium windows
(B2): it was answered with success and ignored.

The review round on the same day found the doubtful row's life cycle
wrong rather than the detector: a false verdict left a row for text that
had landed, F10 joined it to the next failed paste and pasted it again; a
queued paste's report painted over another job's Insert offer; a re-paste
inside the check window played the tone as confirmed and then got a stale
row. A probe also read "not a text field" 20 times of 20 on an Electron
window, most likely the Claude desktop app. Doubtful rows are now pasted
by F10 only alone and are dropped by the next paste, the report paints only
over its own paste's screen, every check logs its evidence, and
`scripts/diagnose_paste_target.py` measures any window. Lesson: a verdict
that can be wrong must not feed an action that repeats a paste, and real
use has to log enough to show where it is wrong.

## 2026-10-03: the Providers tab (UX review item 5)

The API Keys tab became "Providers": one compact row per cloud provider
(key, Test, Remove, last-test mark, badge), its region or Azure's endpoint as
an indented sub-row, the custom endpoint in a group of its own, and one
shared connection-test line instead of ten two-line "Last test" labels. The
content height fell from 1338 to 818 px at 9 pt, so the tab no longer
scrolls. The custom endpoint's Refresh list (`custom_models`) is now saved.
- **A tuple field must be written to JSON as a list.** `load` rewrites the
  file whenever it differs from what a save would write, and `asdict` keeps
  the tuple while JSON gives back a list, so every load rewrote
  `settings.json` and its `.bak`. Found by the unsaved-changes test whose
  failing store refused that rewrite; `to_dict` now writes a list and a
  store test pins "load does not rewrite".
- **Renaming a tab renames its sentences in the providers too.** Ten
  missing-key errors said "Settings -> API Keys"; the factory test that
  checks them is what makes the rename complete.
- **A note that can turn into a warning needs both texts measured.** The
  missing-key warning (item 6d) replaces the model note, so the fit test
  without stored keys stopped measuring the descriptions at all; it now runs
  once without and once with keys.

## 2026-10-03: the overlay's microphone menu (UX review item 3)

The overlay footer became [microphone menu][opacity slider][value]: the
button shows which microphone records and switches it, persisted like the
Lang menu. Both microphone pickers now share
`audio_devices.input_device_choices`. Idle overlay 470x138 -> 470x144 at
9 pt; width and the status text unchanged.
- **A fixed width needs its widest text measured at every text size.**
  The overlay's opacity value had a 40 px minimum and simply grew at 13.5 pt
  ("100%" is 45 px), which shifted nothing while the slider was the stretch.
  Beside the stretching microphone button a growing label would move it, so
  the label is now fixed at the measured width of "100%".

## 2026-10-03: a console window per transcription on the installed app

- Reported from a work machine: every transcription opened a console window
  that stayed in front, and closing it only made it come back next time.
  Cause: the Node.js runner for the Cohere/Granite ONNX models, its
  `@huggingface/transformers` import probe and the `npm install` repair were
  started without `CREATE_NO_WINDOW`. The installed executable has no
  console, so Windows gave node.exe one; closing it killed the runner, and
  the next transcription started a new one. HomeBase runs `uv run main.py`
  in a terminal, where the child shares the terminal's console, so it never
  showed there. The installer's signature check (powershell.exe) had the
  same gap.
- Fix: one helper, `process_tree.no_window_flags()`, replaces three copies
  of the same function; `run_bounded` adds the flag itself, and an AST test
  fails on any `subprocess` call in `src/stt_app` without `creationflags`.

## 2026-10-09: known-limitations sweep

Read every entry of `docs/agents/known-limitations.md` against its code
(skipping the ones other agents owned that day: quit/paced pastes, Edit/Copy
with an offer, the streaming-tail order, overlay pinning, ARM, the Benchmark
tab, the two Retry entries). Every named symbol and constant still exists.
- **One entry was fixable and is gone:** the benchmark's environment query
  (`benchmark_environment._command_lines`) used `subprocess.run`, which
  kills only the direct child on a timeout and then reads its pipes to the
  end, so a descendant holding them kept the call open and discarded the
  child's answer. The entry called it unreachable ("`Get-CimInstance`
  spawns none") -- true for PowerShell, but the same helper runs
  `nvidia-smi`, `nvcc` and `node`. It now uses `process_tree.run_bounded`;
  the test (a child that prints and exits while a grandchild holds the pipe)
  returned `[]` after 20 s before and returns the answer at once now.
- **One entry was imprecise:** two history entries equal in every field. A
  delete leaves the same list whichever one the code finds; only an Edit of
  the second row lands at the first row's position. Rewritten; still kept
  (an id in the schema is about 4 h for a position swap of identical rows).
- **Everything else stays**, by one of four reasons: needs the owner's
  recordings or measurements (silence/speech gates, noise floor, paste
  target check), needs an owner decision (resampler filter, machine-wide
  download lock, one-offer behaviour), costs hours for no user-visible gain
  (clipboard GDI formats, Win+V exclusion race, history ids, retry-slot
  identity), or is a deliberate trade-off recorded with its reason.


## 2026-10-09: Windows ARM64 - only CTranslate2 is missing

The owner asked whether a Windows ARM64 machine loses only faster-whisper or
more, and whether the rest could run. Answer: only CTranslate2 (so the seven
Whisper models) has no ARM64 build. Every other runtime dependency has a
`win_arm64` wheel or is pure Python. The old limitation text ("CTranslate2
requires x86 AVX/SSE") named the wrong cause: CTranslate2's docs say its x86-64
wheels need SSE4.1 and choose AVX/AVX2/AVX512 at run time. The cause is that
no `win_arm64` wheel exists.
- Checked 2026-10-09 against the PyPI JSON file list of each package at the
  locked version (`https://pypi.org/pypi/<pkg>/<version>/json`):
  | package (locked) | Windows ARM64 |
  | --- | --- |
  | PySide6 / shiboken6 6.11.2 | `cp310-abi3-win_arm64` |
  | numpy 2.5.3, pywin32 312, websockets 17.2, pyyaml 6.0.3, cffi 2.1.1, pydantic-core 2.46.5 | `cp312-cp312-win_arm64` |
  | onnxruntime 1.30.0, onnxruntime-genai 0.17.1 | `cp312-cp312-win_arm64` |
  | av 18.1.0, tokenizers 0.23.2, hf-xet 1.6.0 | `abi3-win_arm64` |
  | sounddevice 0.5.6 | `py3-none-win_arm64`; the wheel carries `libportaudioarm64.dll` |
  | pyinstaller 6.22.3, ruff 0.16.10, coverage 7.16.2 (dev) | `win_arm64` wheel |
  | onnx-asr, keyring, comtypes, assemblyai, groq, truststore, websocket-client, faster-whisper | pure Python (`py3-none-any`) |
  | cryptography 50.0.2 | no win_arm64 wheel, but only `secretstorage` (Linux) needs it |
  | **ctranslate2 4.8.2** | **`win_amd64` only; no release ever had a `win_arm64` wheel; no sdist for 4.8.2** |
- Node runner: `@huggingface/transformers` 4.3.0 nests `onnxruntime-node`
  1.29.0, whose package ships `bin/napi-v6/win32/arm64/` (`onnxruntime.dll`,
  `onnxruntime_binding.node`, `DirectML.dll`, `dxcompiler.dll`, `dxil.dll`;
  the unpkg listing mirrors the x64 folder file for file); `sharp` has a
  `win32-arm64` package in `package-lock.json`. Node.js 24.21.0 and 26.11.1
  publish `win-arm64` zips and 24.21.0 an `arm64.msi` (nodejs.org/dist).
  Whether WebGPU or DirectML works on a given Snapdragon GPU is not known.
- Silero (`silero_vad.py`) finds its graph in the faster-whisper package with
  `find_spec`; without the package it answers `None` ("unmeasured"), and the
  energy gates then decide alone (known, designed behaviour).
- `uv pip compile --python-platform aarch64-pc-windows-msvc` and
  `uv sync --frozen --dry-run --python-platform aarch64-pc-windows-msvc` both
  failed on the unchanged project with "ctranslate2 ... doesn't have a source
  distribution or wheel for the current platform": **a missing wheel fails the
  whole install, not just the Whisper models.** `uv lock` itself was never the
  problem (the lock is universal).
- Emulation: `ArchitecturesAllowed=x64compatible` in `installer/windows/
  stt_app.iss` matches Arm64 Windows 11 running x64 (Inno Setup's
  architecture-identifier help), so the released x64 installer already
  installs there. Microsoft's Prism emulator runs x64 apps from Windows 11
  24H2 (learn.microsoft.com, "How emulation works on Arm"); AVX/AVX2 emulation
  reached 24H2 and later builds in late 2025, per press coverage of
  Microsoft's blog post (the post itself did not render for the fetch tool, so
  this is secondary). CTranslate2's x86 wheels need SSE4.1 only and dispatch
  on the CPU features the emulated CPU reports. Not verified: that the x64
  build, CTranslate2 included, really runs under Prism.
- Change: `[tool.uv] override-dependencies` removes only `ctranslate2` on
  Windows ARM64 (the uv.lock diff is the `[manifest]` block and one marker on
  faster-whisper's ctranslate2 edge); `local_runtime_support.py` answers
  `unavailable_reason(model)`; the transcriber (before its download), the
  benchmark, the picker label, the note under the model picker and the Models
  tab use it. The x64 `uv sync --frozen --dry-run` still plans ctranslate2
  4.8.2, the ARM64 one plans everything else and no ctranslate2.
- A frozen build must not mistake itself for ARM64: a throwaway PyInstaller
  onedir of a script with the same lazy `from faster_whisper import
  WhisperModel`, run on this x64 machine, answered `find_spec('ctranslate2')`
  and `find_spec('faster_whisper')` with a spec for both (and `None` for a
  package that does not exist), so the installed app marks no model.
- Negative control: with each of the seven enforcement sites disabled in turn,
  `tests/test_local_runtime_support.py` failed for six of them (transcriber
  guard, benchmark guard, picker label, note, download filter, row status);
  the seventh was the red colour of one message, which no test reads.
- Not done: no native ARM64 build of the installer (a PyInstaller spec built
  on an ARM64 Python, `windows-11-arm` runner or similar, an `arm64` Inno
  Setup target and a separate release asset; not trivial because the release
  workflow, its checks and the update checker's asset name are all x64-only).
  Nothing ran on ARM64 hardware; the tests make `find_spec` answer as that
  platform would.


## 2026-10-09: edits reach what was not inserted; one window, one order

Two owner decisions, both resolving accepted limitations.
- **An edit is what a not-yet-inserted result pastes.** The Insert offer,
  a waiting-insert row and a result still in the paste queue now follow an
  edit made in the overlay or in either history editor, and Copy yields it.
  Edit is enabled on the offer's Error when it edits that text. Two traps
  found on the way: the `_last_transcript` setter forgets the shown row and
  queued token, so an edit of a "possibly inserted" result made the
  re-paste fallback paste it again (the pair is now written past the
  setter); and a coalesced row knew only its joined text, so it now keeps
  one `(entry, text)` part per result. A streaming tail offer moves with an
  edit of the words after the ones already in the window
  (`streaming_text.retarget_tail`); an edit of those words cannot, and the
  overlay says so.
- **Results for one window go in recording order.** Only streaming broke
  it: live inserts never waited for an earlier batch result for the same
  window, which then landed after or inside the streamed words. The stream
  now holds its live inserts while such a result is to come, lets it paste
  first while nothing of the stream is in the window, waits for that
  paste's restore window, and a stream with nothing inserted is pasted
  through the queue. The deferred queue, the FIFO executor, the remote
  finalize lane and F10's row join already kept the order; the reasons are
  in `docs/agents/text-insertion.md`.
- Lesson: a rule stated per window needs one definition of "window": the
  coalescing key includes focus and caret, the order rule uses the
  top-level handle (`_same_order_window`).


## 2026-10-09: quitting with work pending, and the recordings it leaves

Owner decision: the tray's Quit asks when work is pending (Wait and insert /
Quit now, keep the recordings / Don't quit), and the next start offers every
recording an earlier session did not transcribe in one notice.
- **What existed before**: one managed slot (`last_recording.wav`) that
  every recording overwrites, and a startup question that offered that one
  recording through Settings -> Import Audio. A quit with two queued
  recordings lost the older one's audio (it lived only in the job's request
  audio), and the open capture and older Retry failures went the same way.
- **The store has no index on purpose**: time and id are in the file name,
  length and size in the file. The persistence rule "a store that cannot be
  read is never written over" then holds by construction: nothing is ever
  rewritten, a save only adds a file.
- **The watchdog question answered itself by order**: it is armed on
  `aboutToQuit`, and the quit window runs before `app.quit`, so a wait is
  never under the watchdog; only the real quit is.
- **A width reservation measured on an unparented button is wrong**: the
  quit window's buttons were reserved before they had the dialog's
  stylesheet, and "Waiting..." shrank the first button from 105 to 95 px
  (caught by the geometry test). Buttons are now parented at construction.
- Measured at 96 dpi: quit window 480x278 and startup notice 680x500 in
  every state, button geometry unchanged across states. A negative control
  (shutdown keeping nothing, no refusal while waiting, the wait quitting at
  once, no slot adoption, no history filter, a gap transcript deleting its
  file) failed 12 tests.
- **Review round 1 (Sonnet, read-only) found one P2**: the startup filter
  read any history entry under a recording's id as "transcribed", but a
  dying stream writes its partial text under that id and keeps the whole
  audio for Retry; the kept file was deleted unseen (the reviewer measured
  it). Only import entries count now, and the managed-slot check ignores
  streaming entries, which also closes the same pre-existing hole in the
  old startup check. Two P3 fixed with it: the wait now lasts until the last
  paste's restore window and target check are over, and the notice's last
  button reads "Close" once nothing is left. The reviewer also drove
  `SHOpenFolderAndSelectItems` for real: two files selected.


## 2026-10-09: what carries an offer, and the edit's last gaps

Follow-ups to the edit-follows and per-window-order rules, from their review
(no P1/P2 found).
- **"Carried" is a question about the dictation, not the text.** A re-paste
  retired the Insert offer whenever the pasted text ended with it
  (`tail_prefix`). F10 on an unrelated failed row "Ich komme morgen."
  therefore carried a streaming tail "." or " morgen.", and the tail was
  offered nowhere any more. `_repaste_carries_offer` now matches a paste of
  rows to an offer built from rows by identity and never to a row-less
  offer; the text rule stays only for the offer's own text and the shown
  transcript the tail belongs to. The same identity rule closed a case the
  text rule missed the other way: F10 on rows "B C" did not carry B's own
  offer, and its Insert pasted B a second time.
- **Copy follows an edit inside a coalesced row.** The failed joined paste
  of two queued results is the shown transcript with no entry, so the
  edit-follow, which matched the shown pair by entry, left Copy on the old
  joined text while the row and the offer followed. The shown text now
  takes the rejoined row text when the shown row is the edited one --
  written past the `_last_transcript` setter, which would forget that row
  and let the re-paste fallback paste a possibly-inserted text again (a
  test edits a possibly-inserted joined row and presses F10).
- **A stream's result in the paste queue is a paste like any other.**
  `_earlier_result_waits_for` skipped every streaming job ("its words went
  in live"), but since the order fix a stream with nothing inserted live is
  queued as an ordinary paste. A second stream for the same window whose
  first partial arrived after the restore window but before the pace timer
  ran inserted its words ahead of it (reproduced in a test with the paced
  fake inserter; not seen in the field). Streaming jobs with
  `insertion_deferred` now count.
- **Two small edit gaps closed rather than recorded** (P4 each). Edit was
  enabled on a failed F10 of another dictation's row whose words equal the
  shown transcript (`_edit_reaches` matched by text; it now also requires
  the shown entry among the rows' entries), and a paste whose target check
  was still running during an edit produced, on a "not a text field"
  verdict, a row with the old text that no later edit reached (the pending
  `_PasteCheck` now follows the edit).
- Recorded instead of fixed: a paced Insert of a streaming tail keeps the
  text it was pressed for (`docs/agents/known-limitations.md`).
- **A held Insert rebuilds its text from its rows** (second review, P3).
  `_run_pending_repaste` rebuilt only F10's rows; an Insert built from rows
  and held by the pace pasted the text it was pressed for, so an edit saved
  within the window left the offer (now the edit) pending, and its next
  Insert put the edit into the document as well. The known-limitations
  entry claimed the opposite and is corrected.
- **A re-paste's target check keeps its rows' parts** (second review, P3):
  `_repaste` built its `_PasteCheck` without `parts`, so a joined F10 that
  the check reported as "not a text field" listed `(None, joined text)`,
  which no edit reached.
- **A row-less offer knows its own dictation** (second review, P3). Edit
  and the edit follow-up treated every row-less offer as a streaming tail
  of the shown transcript, by text: a failed F10 of the last background
  delivery "okay." under a shown "Alles okay." had Edit enabled, the edit
  "Alles gut." retargeted the offer to " gut.", and Insert pasted that
  fragment. The offer now records its entry (`_insert_action_entry`, from
  the insert that painted it); Edit needs it to be the shown entry, and an
  edit moves the offer only when it edits that entry -- which also lets a
  history edit of the delivered dictation reach its offer.

## 2026-10-09: owner requests from a test on a slow work PC (not-inserted results, quit, unfinished recordings)

- **A recording started during the quit's "Wait and insert" calls the quit
  off** (owner decision). The wait refused every new recording until "Don't
  quit" was chosen, so on a slow machine the hotkey was dead for as long as
  the queue took. `start_recording` now clears `_quit_hold` before the
  recording starts -- the quit window polls `hold_for_quit` every 250 ms, and
  a hold left standing would stop the new recording on the next poll --,
  emits `quit_canceled_by_recording` (the window closes as for "Don't quit")
  and tells the tray "Quit canceled".
- **A transcribed unfinished recording follows the recording settings**
  (owner's report). `transcribe_unfinished_recording` deleted the file once
  the transcript was in history, even with "Keep last recording after
  successful transcription" or "Archive every recording" on. It now joins
  the archive (archive name, retention count applied, its mtime set to now
  -- with the quit's own mtime a full archive pruned the file it had just
  moved, under the entry pointing at it) or, with only "Keep last", moves
  to the recordings folder under its own name. The startup cleanup no longer
  deletes a file a history entry links to, so a failed move keeps its audio.
- **A transcript from the startup notice waits for the re-paste** (owner's
  idea). The notice saved transcripts to history only; now each also
  becomes a "Not inserted" row, so F10 pastes it at the current caret when
  the user wants it, and the not-inserted count and the quit window count
  it. The notice transcribes on a worker thread, so the row is recorded on
  the controller's thread through a queued signal
  (`unfinished_transcript_saved`); a test checks the thread.
- **The re-paste works during a streaming dictation** (owner's request; his
  old build refused it during any recording -- a batch capture has allowed
  it since 2026-10-01). Into another window it goes out at once: the stream
  writes only into its own window and a focus change suspends its live
  inserts; the stream's next live insert then waits for that paste's
  restore window, which only the stream's first live insert did before.
  Into the stream's own window, where a paste would land inside the
  streamed words or in front of the finalize's tail, it is held and the
  tray says so; the stream's end starts the pace timer, which runs it.
  Holding was chosen over refusing because a refusal made the user press
  the hotkey again after the stream, and over pasting at once because the
  order rule (one window, recording order) would break.
- **Transcripts that were not inserted are counted on an amber badge**
  (owner's request: on his slow PC several pastes of a long queue failed,
  and the one Insert offer was painted over by the next recording). The
  waiting rows already outlived a new recording in the queue panel, but
  in a white title and light-yellow row text on the state colour -- easy
  to miss on Listening green. The badge ("2 not inserted · Ctrl+Alt+F10")
  sits in the queue header, amber with dark text, as tall as Clear queue,
  so it moves nothing; measured at 9, 11.25 and 13.5 pt.

## 2026-10-10: audio lost at the start on a starved machine

Field report from the owner's slow corporate laptop (endpoint protection,
often 100% CPU), never seen at home: a recording sometimes stopped on its
own at once with a red error (or a very short text), and once, warm stream
on and the overlay green, the first ~10 s were not captured.
- **PortAudio's default input buffer holds about 0.1-0.2 s.** The app passed no
  `latency`, so sounddevice used the device's "high" default (0.18 s MME,
  0.01 s WASAPI). Reproduced on HomeBase by blocking the callback for 10 s:
  10.1 s (MME) and 9.9 s (WASAPI) of a 13 s recording were gone, and WASAPI
  did not even set the overflow flag. With a 12 s buffer nothing was lost;
  unstalled runs were identical at every size. The home log has one
  `input overflow` (2026-08-26, during a CPU model load), so the mechanism
  exists there too, only shorter. Fix: `AUDIO_INPUT_BUFFER_S` = 20 s.
- **`stream.stop()` discards the buffered backlog**: a stop during a stall
  kept 1.1 s of 2 s. `stop` now waits for it, bounded; the first version
  waited only until the deficit was back inside the 0.5 s tolerance and left
  0.47 s of a real 4 s stall behind, so it now waits until the stop moment
  is reached within one block. A "nothing arrived for 1 s" exit was dropped
  before it shipped: a real 4 s stall delivers nothing for longer than that.
- **The first-callback watchdog aborted a starved stream after 2 s** -- the
  "stops on its own, red error" report. It now waits up to 12 s while
  PortAudio reports the stream active. Not reproduced on the laptop itself;
  `audio_capture_callback_timeout` / `audio_capture_callback_slow` in its
  log settle it.
- **A bigger buffer means bigger bursts**: Deepgram's 32-chunk send queue
  would have failed the stream after any stall over 3.2 s; it is sized for
  the buffer now.
- **Checked and not a cause**: the VAD auto-stop and the streaming pause
  detection count captured samples, not wall time; the silence gate measures
  the recorded audio. The only wall-clock timer that stopped a recording was
  the watchdog.
- **PortAudio timestamps are no use for attribution**: after a stall MME
  reports `inputBufferAdcTime` 0 and WASAPI reports times in the future, so
  audio from before a warm attach cannot be cut out
  (`docs/agents/known-limitations.md`).
- **Review of the fix (two P2, two P3).** The stop's wait called zero blocks
  a dead stream while the new watchdog keeps a running one for 12 s, so a
  stop during a starved start kept nothing (and streaming reported "No
  speech detected"); and a frame-count cutoff cannot place the stop moment
  after a permanent loss -- every stop then waited 3 s and kept audio said
  after it. Lesson: once one path (the watchdog) changes what "dead" means,
  every other path that decides it (the stop) must follow; and an audio
  position derived from counting frames is only as good as the assumption
  that nothing was lost -- arrival pace was the evidence that holds.
- **Second review: a single gap is not a pace (P1, reproduced on the real
  MME microphone).** The first pace test called one gap of 0.5-1.5 block
  lengths "caught up"; under CPU load or a busy Python thread a burst's
  blocks come 46-130 ms apart, so the wait ended mid-burst (stall 1-5 s,
  stop at 3 s: 1.1-1.7 of 3.0 s kept, worse than before the F2 fix). The
  deficit now counts as loss only after ten gaps spanned their audio at
  0.9-1.1x real time (the settled deficit). Lesson: a fix tested only with
  back-to-back fake bursts encodes the idle machine's timing; the bug was
  reported from a loaded one, so the regression tests now space the burst
  as load does.
- **A steady second is not evidence of a loss either.** The re-measure with
  16 CPU burners plus a busy Python thread kept 1.0-1.1 of 3.0 s in 4 of 5
  runs: a timeline probe showed MME delivering 1-2 s at exactly real-time
  pace after the stall, deficit flat at 4 s, and only then the backlog as a
  burst. A deficit now rises only after an overflow flag (MME flags its
  drops) or by what exceeds the requested buffer, and the wait goes on
  while blocks come. Lesson: re-measure the reviewer's design under the
  heaviest load that was reported, not only under the load that found the
  defect; the busy-thread runs alone were 5/5 correct.
- **The rest of the second review.** A hotkey press during the stop's wait
  was dispatched after it and started a recording (now dropped by its
  `MSG.time`, and the overlay says it is collecting delayed audio before
  the wait); a slow burst was cut at 3 s (the wait now goes on while blocks
  come); cancel, abort and quit waited for audio as if they were the
  user's stop (now `drain=False`; they keep what arrived); and a reopened
  warm stream inherited its predecessor's last callback time, read as a
  60 s stall. Lesson: a wait added on the Qt thread changes every input
  path that queues behind it, not just the one that called it.

## 2026-10-17: a source checkout updates its JavaScript packages by itself

- **Owner complaint.** The work PC runs the app from a git checkout with
  plain Python and pip (uv and installers are blocked there). The
  2026-10-10 release changed `package-lock.json` (Transformers.js 4.3.0 ->
  4.3.1, sharp 0.35.4 -> 0.35.5 for an advisory), so after `git pull` the
  Cohere/Granite runtime needed `npm ci --omit=dev` by hand -- an npm
  command he does not know and should not have to. The installed app was
  never affected: `build_windows_release.ps1` runs `npm ci --omit=dev` and
  `stt_app.spec` copies `node_modules` into the bundle (and refuses to build
  without it).
- **What existed.** Since the first ONNX models, `_ensure_js_runtime_available`
  ran `npm install` in the checkout when the Transformers.js import probe
  failed. A changed lock never made the probe fail (4.3.0 imports fine), so
  it never ran; and run in place, `npm install` could rewrite the checkout's
  own lock, which then blocks the next `git pull`.
- **Decision (lead): the app keeps `node_modules` in step itself, for
  source runs only.** `transcriber/_node_packages.py`: drift is the lock
  against npm's record `node_modules/.package-lock.json` (version and
  integrity, 0.02 s, no network while in step); an update runs `npm ci` in
  `.node_modules_update`, checks the staged tree, then swaps it in with two
  renames. The old in-place repair became the same staged install.
- **Measured, and what it changed in the design** (HomeBase, throwaway
  copy, never the repo's tree):
  - A failed `npm ci` against an unreachable registry gave up after 71 s and
    left a half-deleted `node_modules` (`npm warn cleanup Failed to remove
    some directories`, EPERM): in place, every proxy hiccup would have
    broken a model that worked. Hence the staging folder.
  - Windows renamed `node_modules` while a node child that had imported
    Transformers.js had five DLLs mapped from it (onnxruntime binding and
    DLL, sharp, two libvips). The rename does not protect a running child,
    so every runner child holds an OS lock file (its presence) for its
    lifetime, in the app and in the benchmark worker alike, and an update
    waits while one is held.
  - A presence cannot cover a runner of an older build, which is exactly
    what runs after a `git pull` until the app restarts, while the
    benchmark worker it spawns already imports the new code. A write-open
    of a DLL, though, is refused for exactly the five files a live child
    has mapped and for none once it exited, so the update also checks that
    (0.45 s walk, only when due), before npm and right before the swap. A
    live node child without a presence then deferred the update in 0.83 s.
  - npm's record lists only what it installed (42 entries here); the lock
    lists 27 more, all optional: 25 sharp builds for other platforms and two
    helpers of its WebAssembly build. Counting their absence as drift would
    have run npm, and reached the network, at every start.
  - Update 4.3.0 -> 4.3.1 with a warm npm cache: 11.2 s in all (npm 9.3 s,
    staged probe 0.24 s, renames 0.01 s, deleting the old 466 MB tree
    1.5 s), 12.6 s with the final code's two DLL checks; Transformers.js
    4.3.1 imported afterwards. A first install with an empty cache
    (151 MB) took 17.8 s. The failure run took 72.7 s, kept the tree in use
    (it still imported) and produced the tray notice once.
- **Review round 1 (Opus) found one P2, fixed with a test that failed
  first.** npm exits 0 when it cannot fetch an optional package. Without
  `@img/sharp-win32-x64` -- a proxy that blocks one tarball is enough --
  the staged tree passed `lock_drift`, which cannot tell this platform's
  sharp binary from the 25 others that are rightly absent, and passed the
  import probe, because Node resolved the binary from the old tree one
  folder up; the swap then deleted the only tree sharp loaded from. The
  staged tree must now hold every package the tree in use has that the lock
  still lists (`dev` packages of a developer's full install excepted:
  `--omit=dev` leaves them out on purpose, and counting them would refuse
  every update in that checkout -- hypothetical today, since `package.json`
  has no devDependencies). Reproduced for real on HomeBase in the
  throwaway copy with an `.npmrc` saying `optional=false`, which makes npm
  skip every optional package and still exit 0: the d8a394c code swapped
  in a tree with only `@img/colour` and the runner's import then failed
  inside sharp, whose error asked for the win32-x64 binary
  (`npm install --os=win32 --cpu=x64 sharp`); the fixed code refused it
  ("npm did not install @img/sharp-win32-x64", 22 s), kept 4.3.1, which
  still imported, and sent the notice once. Without that `.npmrc` the fixed
  code updated 4.3.1 -> 4.3.0 and back with no false refusal (35 s and
  13 s; npm itself 30 s and 11 s while other agents loaded the machine).
  Blocking the `@img` scope's registry instead did not reproduce it: npm
  then refuses the non-optional `@img/colour` too (`EALLOWREMOTE`) and
  fails outright. Smaller fixes from the same round: a rename retries for 30 s
  instead of 2 s (the reviewer measured that one open file anywhere inside
  refuses a directory rename, and a virus scanner opens each freshly
  extracted file); the tray notice fits Windows' 255 characters whole (it
  was 256 with a long reason, which cost it its final full stop); a notice
  raised
  before the tray registered its handler waits for it instead of being
  dropped (the startup preload runs first); older npm's `npm ERR!` lines
  name the error too.
- **Review round 2 (Sonnet) over those fixes: no P1 or P2.** It fed the
  real records of the real lock installed by npm 10.9.9, 11.19.0 and
  12.0.2 (`ci --omit=dev` and plain `install`, 42 keys each) to
  `_dropped_packages` in all 36 pairs: no false refusal. Its P3, fixed with
  a test that failed first: a tree in use installed for another platform
  (from WSL into the Windows checkout, or copied from x64 to ARM64) holds
  that platform's sharp binaries, which npm here rightly skips, so every
  update was refused -- the repair for exactly such a tree included. The
  refusal now applies only while the tree in use still loads (one more
  0.25 s probe, only when a package is missing); a tree that does not load
  protects nothing. Also from that round: a first install had no test, the
  30 s rename retry can stretch a stuck stranded tree to about 90 s per
  dictation (recorded in known limitations), and `FileExistsError` no
  longer waits out the retry.
- **Lessons.** A repair that waits for a symptom (the import failing) never
  sees a change that leaves the old state working; compare against the
  declared state instead. "The OS will refuse while files are in use" needs
  measuring before it carries a safety argument, and for the exact kind of
  use: on Windows a mapped DLL does not stop a directory rename, one open
  file handle inside does, and a write-open of a mapped DLL is refused. And
  an import probe run from a staging folder inside the checkout proves
  nothing about what the staged tree lacks: Node's module resolution climbs
  up into the tree in use.

## 2026-12-09: Azure moves from MAI-Transcribe-2 to MAI-Transcribe-2.5

Microsoft's MAI-Transcribe page (updated 2026-12-03) and microsoft.ai
(2026-12-03) added MAI-Transcribe-2.5: 65 languages (the 60 of MAI-Transcribe-2
plus Welsh, Croatian, Javanese, Burmese and Serbian), the same request shape,
the same nine regions, "all at $0.10 per hour of audio". By the owner's
newest-generation rule `mai-transcribe-2.5` became the Azure engine's only
roster model and its default, and `mai-transcribe-2` joined the retired ids
(`config.RETIRED_REMOTE_MODELS`): a saved choice moves once with the "Speech
model updated" notice, and 1.5 and 1 now end at 2.5 too. A hand-typed
`MAI-Transcribe-2` is a known retired id and moves as well; only an unknown id
stays typed.

Test-first: the roster, the language tables (a 60 + 5 = 65 comparison in both
directions), the sent spelling `MAI-Transcribe-2.5`, the five new locales, the
move with its notice and the id history were red before the source change.

**Lessons.**
- *The brief's premise about a vocabulary limit was wrong.* The task said to
  make the Azure provider's 200-keyword limit follow the model; the code has
  none, because the engine sends no `phraseList` at all and is not a custom
  vocabulary engine. The new test pins that, and `docs/agents/remote-providers.md`
  says how to wire it (and that a live check must come first).
- *A copied language table needs the app's own code for each entry.* The first
  green run failed on one code: Microsoft writes Javanese `jv`, the app's label
  table (Whisper's) has `jw` and no `jv`. Adding `jv` would have put a second
  Javanese into every picker built from the label table, Whisper's included;
  `jw` -> `jv` joined `AZURE_LOCALE_OVERRIDES` instead, like `no` -> `nb`.
- *"Same price" needs the primary source.* The announcement states $0.10/h
  without a time limit, while Azure's own pricing page shows no figures, has no
  2.5 row and marks 2 as a promotion to 2026-12-31. Whether 2.5 keeps the price
  in 2027 is unknown; only a third-party site claims an end date, and it is not
  relied on. Preview or general availability is not stated by either page.
- *Still not verified live.* No Azure key was used: whether the service accepts
  `MAI-Transcribe-2.5` with `transcribeStyle: clean` is open.

## 2026-12-09: the release dry run for 0.17.0 failed on five layout tests

The dry run (run 48403373779) ended with `5 failed, 7118 passed, 17 skipped`.
All five pass on the development PC and fail on the runner's 1028x749 desktop;
`quality.yml` had shown the first two since 2026-12-08 13:26 UTC.

- *A red `quality.yml` on `main` went unread for 31 hours.* Every push since
  the Compare merge was red there; each round ran the full suite locally,
  saw it green and pushed. The run is now read before a dry run
  (`docs/agents/build-release-and-testing.md`).
- *The Compare button made the Benchmark action row wider than a small
  screen's page.* Seven buttons need 966 px at 13.5 pt; the runner's dialog is
  capped at 976 and leaves 950. The two tests now skip, with the measured
  widths, only while the screen caps the dialog; the clipped row end is a
  recorded limitation (P4).
- *A new engine made a note one line longer.* With Google Gemini in its list
  the "ignores the custom vocabulary" note needed three lines at the
  dialog's narrowest minimum (842 px, small screens only) and two are
  reserved. The wording is shorter ("Used by:"), and the test runs with the
  runner's screen size on every machine, so the next longer list fails
  locally.
- *A test written for a maximized window assumed a tall screen.* On the
  runner the result label makes the Models tab scroll, and the scroll bar
  moves the right-aligned button by its 12 px. The test now asserts exactly
  that movement and nothing else.

## 2026-12-12: Recovery and Import share unfinished audio

The modeless recovery notice and the Import tab could act on the same WAV.
Import read the bytes before recovery checked History, and its History entry
could then point to the original after Delete or Keep files had removed it.
Following Show in folder also exposed the resolved path, which the lexical
History check treated as a second file. Use the resolved WAV to coordinate
the actions before provider work, keep the reservation until the History
commit, and preserve the separate History check against existing links.
Startup cleanup uses the same path identity, and a path that cannot be
checked stays available for recovery. A stale row with a confirmed link is
resolved without starting another transcription.

Regression cases drive stale and busy rows through the notice buttons,
exercise both directions of the transcription race with synthetic WAV bytes,
and check a resolved directory alias and an unavailable identity at startup.

### An older dictation can finish while Import owns its WAV

When a newer dictation replaced the managed slot, it adopted the Import's
unfinished WAV. The original job could then delete the WAV on completion or
move it when its own transcript contained a gap. An Import that used its
immutable slot snapshot still returned text but linked the vanished path.
The cleanup and move paths now honor the shared reservation and recheck
History. If the original remains, both jobs can use it. Managed Import can
restore a missing path from its snapshot before linking it. The recovery
notice also checks the recording ID for existing Import entries, since a
retained managed slot and the notice's WAV can be separate files.

Regression tests replay that slot replacement with both original job
results, check that an existing History link survives cleanup and a move,
and exercise stale recovery rows and the busy refusal in both directions.

### Legacy recording timestamps identify the same audio in both flows

Old managed slots use their creation timestamp as the recording ID. The
unfinished WAV's name replaces punctuation in that ID, so a managed Import
could succeed while the startup notice still submitted the same recording
to the provider again. The reservation and History lookup use the file's
spelling of the ID. The original ID still identifies conditional slot
updates. The regression starts with old slot metadata and exercises the
startup notice after an Import, including cleanup of the extra WAV.

### Choosing the managed WAV also binds its recording ID

The modeless Import Audio picker left a managed selection as a path alone.
A dictation ending before Start could replace that file, so the selected
provider received the replacement audio. The picker now captures the current
ID through the last-recording store even when the selected path is an alias.
Start verifies the ID before submitting any audio. Regression tests run the
file-selection signal and advance the slot before starting Import.

### The archive can hold the same capture as an open recovery row

Startup can adopt a pending recording and clear the last-recording slot while
the archive keeps a separate WAV. “Use last recording” then selects the archive,
and a successful Import previously left “Transcribe all” free to send the same
audio again. An archive from Stop now carries the slot UUID when available.
Import checks the configured folder, UUID and exact WAV bytes before using the
same reservation and History identity as the recovery row. A partial result
links the unfinished WAV outside archive retention. Archive WAVs with old names
still appear in the picker and retention count. A matching UUID and verified
archive path are required even when two WAVs have identical bytes.

Tests cover Stop, the startup dialog, and the Import controller with synthetic
audio. Replaced bytes, an identical file in a different folder, and an old
archive name all leave the recovery row actionable. Both concurrent start
orders, an explicit repeat import and archive pruning after a gap are covered.
