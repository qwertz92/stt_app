# Upstream watch

What the project waits for upstream, with the command that checks each item and the
figures measured so far. `AGENTS.md` holds the rule (check when "Last checked" there is
more than 7 days old) and the two dates; this file holds everything else. Moved out of
`AGENTS.md` on 2026-12-09, because Codex loads only the first 32,768 bytes of that file
and the detail below had pushed its last sections past that limit.

## Check on 2026-12-19

Both ONNX Runtime issues are still open with no new comments since December 9.
[PR #34624](https://github.com/microsoft/onnxruntime/pull/34624) remains open.
PRs #34074, #33913 and #32148 are closed without merging. npm still offers
1.31.1 as latest and 1.33.0-dev.20261112-74f861c52 as dev.

[Transformers.js #1995](https://github.com/huggingface/transformers.js/pull/1995)
is open. The [two commits since the Arc run](https://github.com/huggingface/transformers.js/compare/f8caabee5bb3d7093c1fb88f7c656ebae72b5028...6ba6832863ce831e0b0fd357ff93e8f92232efc8)
change lazy alignment tokenizer handling and word timing tests. The decoder
is unchanged. The app requests plain text and needs the cache fix in its
vendored package until a tested registry release includes the model.

The [Cohere report and reproducer](https://huggingface.co/CohereLabs/cohere-transcribe-2.0/discussions/21)
use public test data. Follow up on changes to the original 2B model using
both pause lengths. Blocking the first end token would invent a fourth
copy on the longer-pause control.

## Upstream decoder check on 2026-12-18

The public [PR head f8caabee](https://github.com/huggingface/transformers.js/commit/f8caabee5bb3d7093c1fb88f7c656ebae72b5028)
passed all 13 Cohere Transcribe 2 tests on Linux with Node 24.22.3 and
ONNX Runtime 1.31.1. The ten fixture files matched the public
[fixture revision](https://huggingface.co/nico-martin/tiny-cohere-ast-v2-test/tree/668dbaad3fe9868b99d3022c1d6b455b940add75).
The ownership test failed on 2e8e114b and passed on a1b5a3de and f8caabee.
The retained cache stays alive and unused encoder outputs are released once.
This tests lifetime with synthetic buffers. It cannot measure GPU memory or
latency. The separate hardware results follow.

### Arc A750 retest on 2026-12-18

The [requested rerun](https://github.com/huggingface/transformers.js/pull/1995#issuecomment-7618680439)
used the unmodified PR head f8caabee and, separately, the app's patched
4.3.2 package. Both used the same local q4 exports, Windows Node 26.15.0,
ONNX Runtime 1.29.0, driver 32.0.101.9261, WebGPU and explicit German.
Each fresh process transcribed 60 s, 300 s and the same 60 s starting at
00:20 of [Winnetou I, section 1](https://archive.org/download/winnetou1_librivox/winnetou1_01_may_64kb.mp3).
Time covers the pipeline call on 16 kHz float32 samples. Load, file decoding
and app IPC are separate. The second pass reversed the model and build order.

| Model | PR first pass (s) | PR second pass (s) | App first pass (s) | App second pass (s) |
| --- | --- | --- | --- | --- |
| Nano | 4.27 / 20.99 / 3.45 | 2.73 / 12.92 / 2.26 | 2.86 / 11.28 / 2.00 | 3.34 / 11.87 / 2.10 |
| 2B | 5.53 / 25.53 / 3.99 | 4.40 / 21.23 / 3.70 | 6.60 / 34.43 / 6.56 | 4.16 / 24.35 / 4.59 |

All 12 PR texts matched the corresponding app texts byte for byte. The
300 s clips had 643 words for Nano and 638 for 2B. On the PR the first
and last short clips also matched. The last was faster in all four cases.
Per-process Windows GPU counters peaked at 1,293 MiB dedicated for Nano
and 3,643 MiB for 2B. On the second short clip the peaks were within
97 MiB of the long clip's peaks. Shared memory peaked below 62 MiB on the PR.
The previous runaway allocation and slowdown did not recur in these sequences.
Timing varied between runs on a shared machine, so these two passes do not
establish a performance ranking between the builds or prove long-run stability.

Keep the vendor package pending a release and the full runtime checks below.
The [Arc results were posted on the PR](https://github.com/huggingface/transformers.js/pull/1995#issuecomment-7828600001).
The [German repetition loss](local-models-and-downloads.md#cohere-2b-repetition-check)
also occurs with the original PyTorch weights and is independent of the cache fix.

## Check on 2026-12-17

Both ONNX Runtime issues remain open (no new replies since 2026-12-09).
PRs #33913 and #34074 closed unmerged; the latter points to the still-open
[replacement #34624](https://github.com/microsoft/onnxruntime/pull/34624).
#32148 remains closed. npm still reports `onnxruntime-node` latest 1.31.1,
dev 1.33.0-dev.20261112-74f861c52. No newer npm build to benchmark; keep 1.29.0.

[Transformers.js #1995](https://github.com/huggingface/transformers.js/pull/1995)
is open. The author reported a decoder cache disposal fix and regression test
on December 11 and requested a rerun on Arc A750 without the local patch:
60 s, 300 s, 60 s for Nano and 2B, comparing GPU memory, latency and transcript
parity. The rerun above was completed on December 18. npm reported
latest 4.3.2 and next 4.4.0-next.1.

## Open upstream bugs -- check them at the start of a session

onnxruntime-node stays pinned at 1.29.0 (`package.json`) because of two regressions on WebGPU,
reported by Thomas on 2026-11-04. When the [project trigger](../../AGENTS.md#open-upstream-bugs-and-awaited-support----check-them-at-the-start-of-a-session)
applies, check both issues (`gh issue view 33855 --repo microsoft/onnxruntime --comments`
and 33856), their proposed fixes (`gh pr view 34624 --repo microsoft/onnxruntime`
and the status of #34074 and #33913), whether the closed PR 32148 was reopened (`gh pr view 32148 --repo microsoft/onnxruntime`),
and `npm view onnxruntime-node dist-tags`. Record the date in AGENTS.md and
the findings below. Tell Thomas in one or two sentences what changed.

Before upgrading, remeasure both regressions with a released build. The method and figures
are in the sibling meeting-notes-recorder repository, `docs/05_provider_notes.md`.
Upgrade only if both benchmarks match or beat 1.29.0. Remove resolved items after
verification and update the sibling's watch when working on both projects.

Commented 2026-12-09 (evening, from Thomas's account, with the 2026-11-15 figures and a request
for the `regression` label: [33855](https://github.com/microsoft/onnxruntime/issues/33855#issuecomment-7564286643),
[33856](https://github.com/microsoft/onnxruntime/issues/33856#issuecomment-7564296384)). The
repository's policy (`.github/policies/updateStaleIssues.yml`) removed `stale` on the comment. It
applies `stale` after 30 days without activity to unassigned issues not labelled `regression` or
`no stale`, and closes a stale issue after 30 more; only people with triage rights can set a
label (Thomas's account has read access), so a comment within every 30 days keeps both open.
#33856 has had maintainer replies since 2026-11-05 (Intel wrote both pull requests); #33855 has
none.

Checked: 2026-12-09 (`gh` and `npm view`: nothing changed since 2026-12-07. Both issues are
open and labelled `stale` with no maintainer comment, PR #34074 still waits for a review with no
activity since 2026-11-11, PR #33913 is still a draft, npm still has latest 1.31.1 and dev
1.33.0-dev.20261112, so the pin stays). 2026-12-07 (all of it read that day; `microsoft/onnxruntime` answers again, the 404
of 2026-11-24 to 2026-11-26 is gone). `npm view onnxruntime-node dist-tags` still says latest 1.31.1
and dev 1.33.0-dev.20261112-74f861c52, last published 2026-11-12: no build newer than the one
measured on 2026-11-15 exists, so nothing was re-measured and the pin stays. ONNX Runtime 1.32.0
(GitHub release 2026-11-13) is still not on npm; no later release exists.

- microsoft/onnxruntime#33855: LLM decoding on WebGPU 14-17 % slower from 1.30.0-dev.20260819,
  most likely PR #32063 (merged 2026-08-18: reused GPU buffers are zero-filled). No workaround in
  any released build: 1.31.1 refuses `enableZeroBuffer` as an unrecognized WebGPU option
  (2026-11-05, Arc A750: LFM3 q8 12 % and LFM2 q4 15 % fewer tokens/s than 1.29.0). 2026-12-07:
  still open, labelled `stale` (the bot's only comment, 30 days without activity), no maintainer
  comment, no linked pull request. 1.32.0 lists "Retained Node.js WebGPU output resources across
  session execution" (#33741), which may or may not touch this; re-measure once 1.32.0 is on npm.
  Measured 2026-11-15 on 1.33.0-dev.20261112-74f861c52 (newest npm build, contains #33741): still
  present, LFM3 q8 9 % and LFM2 q4 18 % fewer tokens/s than 1.29.0; prompt processing is 2 to 3
  times faster (docs/05_provider_notes.md).
- microsoft/onnxruntime#33856: the Cohere speech encoder 2.1x slower from 1.30.0-dev.20260909
  (PR #32304). Workaround `preferredLayout: "NCHW"` recovers most of it, not all (1.31.1 on
  2026-11-05: 2.66 s per audio minute with it, 3.75 without, 2.31 on 1.29.0). 2026-12-07: still
  open, labelled `stale`, five comments, the last one the bot's. Intel is fixing it: PR #34074
  ("[WebGPU] Add a subgroup-size-16 MatMul/Gemm kernel", open since 2026-11-10, "Fixes #33856",
  mergeable, one commit, last activity 2026-11-11, review still required, no check results
  reported) adds a subgroup-size-16 kernel tuned on an Arc A770: the issue's pointwise convolution
  goes from 7,043 to 343 microseconds, faster than the old kernel's 543. The cause they found: the
  kernel was compiled for subgroup size 32 on Alchemist cards and ran out of registers. PR #33913
  (disable the kernel on Alchemist, draft, approved 2026-11-06, last activity 2026-11-10, not
  merged) is the fallback its author now calls unnecessary. Neither is in 1.32.0 or in any npm
  build. Measured 2026-11-15 on 1.33.0-dev.20261112: unchanged, 3.61 s per audio minute, 2.61 with
  NCHW, 2.45 on 1.29.0.
- PR microsoft/onnxruntime#32148 (made `enableZeroBuffer` an environment option, not reachable from
  Node.js as written) was closed without merging on 2026-11-17: its author wants to rework the
  environment-option design for several GPUs first and "will revisit this pr" later. So nothing
  offers a way to switch the zero fill off any more, released or pending; #33855 can only be fixed
  upstream in the allocator itself.

## Upstream release we wait for

- **Cohere Transcribe 2 and Nano in a released Transformers.js package.**
  The app loads both models with an Apache-2.0 4.3.2 backport of
  [PR #1995](https://github.com/huggingface/transformers.js/pull/1995). The
  [vendored package](../../vendor/README.md) records the source revisions.
  - Checked 2026-12-19. npm reports 4.3.2 as latest and 4.4.0-next.1
    as next. Check with `npm view @huggingface/transformers dist-tags` and
    `gh pr view 1995 --repo huggingface/transformers.js`.
  - When a release loads `cohere_asr_v2`, switch the manifest to the
    registry release and regenerate the lock. Keep the 1.29.0 override
    until the WebGPU regressions above are resolved. Install in a scratch
    checkout and re-measure both new models and the existing 03-2026 and
    Granite Speech 5.0 2B on WebGPU and CPU. Keep the model export pins.
    Remove the archive, vendor README and rebuild script once the release
    passes. Remove the updater's vendor copy if no local tarballs remain.
  - The archive carries this project's patch that frees the encoder cache
    outputs of every decoding step after the first (`docs/agents/local-models-and-downloads.md`,
    "The archive carries one correction of this project"). A release that
    lacks an equivalent brings the slowdown back: transcribe 300 s, then
    60 s, and compare with that table before switching.
  - The leak, its counts, the timings and the patch were reported on the
    pull request on 2026-12-09 from Thomas's account
    ([comment](https://github.com/huggingface/transformers.js/pull/1995#issuecomment-7561906152)),
    with the suggestion to return empty tensors from the export instead.
    At each check, read the replies: a changed export or a fix in the pull
    request changes what the patch must do.
