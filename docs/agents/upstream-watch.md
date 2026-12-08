# Upstream watch

What the project waits for upstream, with the command that checks each item and the
figures measured so far. `AGENTS.md` holds the rule (check when "Last checked" there is
more than 7 days old) and the two dates; this file holds everything else. Moved out of
`AGENTS.md` on 2026-12-09, because Codex loads only the first 32,768 bytes of that file
and the detail below had pushed its last sections past that limit.

## Open upstream bugs -- check them at the start of a session

onnxruntime-node stays pinned at 1.29.0 (`package.json`) because of two regressions on WebGPU,
reported by Thomas on 2026-11-04. When "Last checked" below is more than 7 days old, check both
issues and the two pull requests before other work (`gh issue view 33855 --repo microsoft/onnxruntime --comments`,
the same for 33856, `gh pr view 34074 --repo microsoft/onnxruntime`, the same for 33913), update
the date and tell Thomas in one or two sentences what changed. When a fix is released: re-measure (method and figures: docs/05_provider_notes.md in the sibling repository meeting-notes-recorder),
upgrade if it is at least as fast as 1.29.0, and delete that entry. Delete the whole section once
no entry is left, in this repository and in meeting-notes-recorder (same pin).

Last checked: 2026-12-07 (all of it read that day; `microsoft/onnxruntime` answers again, the 404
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

## Upstream support we wait for -- check it together with the bugs above

- **Cohere Transcribe 2 and 2 Nano** (`CohereLabs/cohere-transcribe-2.0`, `-2.0-nano`; released
  2026-12-07, Apache-2.0), the successors of `cohere-transcribe-03-2026`. Not offered yet: no
  released Transformers.js has a class for their model type `cohere_asr_v2` (latest 4.3.2, next
  4.4.0-next.1 on 2026-12-09). huggingface/transformers.js#1995 (open since 2026-12-08, branch
  `model/cohere-transcribe-2` in the huggingface repository itself, by a collaborator, no review
  yet) adds the class.
  - The exports exist since 2026-12-08, made by the pull request's author:
    `onnx-community/cohere-transcribe-2.0-nano-ONNX` (commit `772ddbc4`; q4 pair 0.54 GB) and
    `onnx-community/cohere-transcribe-2.0-ONNX` (commit `03597dd0`; q4 pair 2.29 GB), each with
    fp32, q4 and q4f16. Their README says they were validated on Node CPU only, not on WebGPU.
    Third-party exports are not used.
  - What is normal (research of 2026-12-08 from the Hub and GitHub APIs, not re-checked): for
    `cohere-transcribe-03-2026` the export came one day after the model, the prerelease with the
    class on the day its pull request was merged and the stable release four days after the
    model; other vendors' speech models took 11 to 31 days to reach `onnx-community`.
  - Check: `gh pr view 1995 --repo huggingface/transformers.js`,
    `npm view @huggingface/transformers dist-tags`, https://huggingface.co/onnx-community?search=cohere.
  - Once a released Transformers.js loads them: pin the export commits (`PINNED_MODEL_FILES`), add
    both, measure them against 03-2026 on the owner's GPU and CPU, then retire 03-2026 by the
    roster pattern (`AGENTS.md`, "Local roster changes"). Detail: `docs/ROADMAP.md`.
  - Last checked: 2026-12-09.
