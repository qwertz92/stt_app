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
  - Measured 2026-12-09 on the owner's PC (Ryzen 5 7600X, Arc A750, Node 26.14.0) with the pull
    request's head `4563f8de` built locally and the q4 files, verified against the pinned sizes
    and SHA-256: both models load and transcribe on WebGPU and on CPU, with onnxruntime-node
    1.29.0 (the app's pin) and 1.31.1. Compute seconds for the owner's 28.6 s German clip on
    WebGPU with 1.29.0, two sessions, first / repeat call: 2 Nano 0.90 / 1.01 and 0.89 / 0.83
    (load 3.3 to 5.1 s, peak working set 0.6 GB); 2 (2B) 1.90 / 2.80 and 1.91 / 2.20 (load 11.6
    to 13.9 s, 4.6 GB); the shipped 03-2026 1.58 / 1.04 and 1.57 / 0.95 (load 3.8 to 11.4 s,
    2.2 GB). On CPU with 1.29.0: Nano 1.59 s, 2B 4.96 s. With 1.31.1 WebGPU was slower for both
    (Nano 1.11 / 1.07 s, 2B 2.55 / 2.77 s), in line with the regressions above. Word error rate
    was 0 % for all three on one 10 s English and one 10 s German reference clip, so those clips
    do not separate them; on the owner's clip both successors wrote "Whisper-Modelle" where
    03-2026 wrote "VISPA-Modelle" (Nano wrote "Large-Wisper" once). `clean` mode removed
    exactly the "äh"; Auto and explicit German gave the same text. Not measured: long
    recordings, q4f16, other languages, a second machine.
  - What is normal (research of 2026-12-08 from the Hub and GitHub APIs, not re-checked): for
    `cohere-transcribe-03-2026` the export came one day after the model, the prerelease with the
    class on the day its pull request was merged and the stable release four days after the
    model; other vendors' speech models took 11 to 31 days to reach `onnx-community`.
  - Check: `gh pr view 1995 --repo huggingface/transformers.js`,
    `npm view @huggingface/transformers dist-tags`, https://huggingface.co/onnx-community?search=cohere.
  - Once a released Transformers.js loads them: pin the export commits (`PINNED_MODEL_FILES`), add
    both, measure them against 03-2026 on the owner's GPU and CPU, then retire 03-2026 by the
    roster pattern (`AGENTS.md`, "Local roster changes"). Detail: `docs/ROADMAP.md` and
    "Cohere Transcribe 2: integration notes" below.
  - Last checked: 2026-12-09.

## Cohere Transcribe 2: integration notes (2026-12-09, delete with the entry above)

File sizes come from the Hub's file listings of the two pinned export commits, retrieved on
2026-12-09. Both model cards report validation on Node CPU only; the measurement above adds WebGPU
on one machine. [Transformers.js branch
commit](https://github.com/huggingface/transformers.js/commit/4563f8de279ce8533e979dd874a38ffe2c6efe23)
· [Nano ONNX
revision](https://huggingface.co/onnx-community/cohere-transcribe-2.0-nano-ONNX/tree/772ddbc4c50b683b944afd58dc48e1bbc9040797)
· [2B ONNX
revision](https://huggingface.co/onnx-community/cohere-transcribe-2.0-ONNX/tree/03597dd031704c6ca168d70cfe7026176dd952b5)

### Files per dtype

All paths in the table are under `onnx/`. Each cell lists the files in order, followed by their
exact sizes in bytes. An empty suffix means `fp32`. Append `_q4` or `_q4f16` to each basename before
`.onnx` for those dtypes. External data filenames retain `.onnx`, for example
`encoder_model_q4.onnx_data_1`.

| Export and dtype | `encoder_model*.onnx` | Encoder `.onnx_data`, then `.onnx_data_1` onward | `decoder_model_merged*.onnx` | Decoder `.onnx_data` | ONNX subtotal |
| --- | ---: | --- | ---: | ---: | ---: |
| Nano fp32 | 907,157 | 1,068,846,548 + 419,176,448 | 221,153 | 402,706,432 | 1,891,857,738 |
| Nano q4 | 963,817 | 423,022,036 | 231,730 | 119,590,912 | 543,808,495 |
| Nano q4f16 | 1,393,159 | 290,239,210 | 306,852 | 80,740,352 | 372,679,573 |
| 2B fp32 | 1,976,392 | 1,056,752,084 + 1,068,236,800 + 1,055,129,600 + 1,068,236,800 + 1,068,236,800 + 1,055,129,600 + 1,068,236,800 + 543,948,800 | 434,403 | 671,191,040 | 8,657,509,119 |
| 2B q4 | 2,067,265 | 1,073,694,164 + 1,047,756,800 | 455,346 | 161,583,104 | 2,285,556,679 |
| 2B q4f16 | 3,301,187 | 1,073,306,346 + 421,171,200 | 600,311 | 118,489,088 | 1,616,868,132 |

Keep these small files in both offline layouts.

- Startup uses `config.json` (2,312 bytes Nano, 2,314 bytes 2B), `generation_config.json` (250
  bytes), `preprocessor_config.json` (393 bytes), `processor_config.json` (1,187 bytes),
  `tokenizer.json` (1,816,684 bytes) and `tokenizer_config.json` (4,238 bytes).
- The exports include `special_tokens_map.json` (4,086 bytes) and `chat_template.jinja` (1,921
  bytes). The ASR call builds its decoder prompt from `processor_config.json`.
- Optional word timing uses `alignment_tokenizer/tokenizer.json` (1,640,211 bytes) and
  `alignment_tokenizer/tokenizer_config.json` (269 bytes). The PR loads these lazily from disk when
  alignment is requested.
- The entire small runtime inventory adds 3,471,551 bytes for Nano or 3,471,553 bytes for 2B to any
  ONNX subtotal. With it, q4 totals 547,280,046 bytes for Nano and 2,289,028,232 bytes for 2B.

### App changes once support ships

- Register `cohere-transcribe-2.0-nano` and `cohere-transcribe-2.0` in the local model roster,
  repo/revision map, precision and labels, estimated size, language capabilities, download
  verification, and device-aware Node runtime routing. Include each model in benchmark cases and
  cached/downloaded/delete checks. If replacing the existing default, migrate saved
  `cohere-transcribe-03-2026` selections with notice after selecting the measured successor.
- The old `COHERE_LANGUAGE_MODES` tuple already lists the same 14 explicit languages. Add `auto` for
  the two v2 model IDs and retain the model-specific capability check. If the app exposes a `clean`
  selector, validate and pass this model-specific choice independently of language and device.
- Define separate exact download layouts. `transformers.js_config.use_external_data_format` maps
  ONNX filenames to shard counts. Nano encoder counts are 2/1/1 for fp32/q4/q4f16, 2B counts are
  8/2/2, and both decoder counts are 1 for every dtype. A completeness check must require
  `.onnx_data_1` for the 2B q4 and q4f16 encoder. Preserve
  `transformers.js_config.kv_cache_dtype.q4f16 = float16`. The export defaults to `fp32` in
  `transformers.js_config.dtype`, so pass the selected `dtype` explicitly. The root `dtype:
  bfloat16` describes the originating model configuration.
- Dispatch both new IDs to the existing `pipeline("automatic-speech-recognition", localPath, {
  dtype, device })` path and continue reading `result.text`. For Auto, omit `language` or pass
  `null`. The app currently sends `de` from Python for legacy Cohere Auto and the JS runner falls
  back to `en` when language is empty. Continue to send explicit two-letter codes for manually
  selected languages. `processor_config.json` defines the 14 permitted values (ar, de, el, en, es,
  fr, it, ja, ko, nl, pl, pt, vi, zh), the `<|unklang|>` prompt for Auto, and the `verbatim`
  default. A caller selecting `clean` supplies `transcript_mode: "clean"` to the ASR call. The
  pipeline returns no detected-language field. It decodes with special tokens skipped, and `<|de|>`
  and `<|en|>` are marked special in both exports.
- The processor uses 16,000 Hz mono input. The PR splits speech at energy-based boundaries, with
  `max_audio_clip_s: 35` and `overlap_chunk_second: 5` in the export config. Custom `chunk_length_s`
  and `stride_length_s` are rejected for Cohere v2. Both exports supply
  `generation_config.max_length: 512`. Check how the app's `max_new_tokens` cap interacts with long
  dictation on the released package.
- For a future word-timing feature, request `return_timestamps: "word"` with `num_beams: 1` and make
  the two alignment-tokenizer files part of the promised offline layout. The result can include
  `chunks` with seconds, `unaligned_words`, and `alignment_error`. The alternative
  `processor.align(model, audio, text)` aligns supplied text without invoking the decoder.
- The branch package declares `onnxruntime-node` 1.31.1. The app pins 1.29.0. Validate both versions
  before selecting a default or changing the app pin. Explicitly pinned WebGPU and CPU measurements
  isolate provider failures from the normal device fallback.
