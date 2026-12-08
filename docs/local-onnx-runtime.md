# Local ONNX Runtime Guide

Date: 2026-05-31

This document explains the local ONNX paths used for Cohere Transcribe, IBM
Granite Speech, and NVIDIA Nemotron 3.5 in `stt_app`. These are supported,
daily-use local models — not experimental trials.

## Runtime Stack

The production local baseline is still `faster-whisper` through CTranslate2.
That path is CPU-first in this app and remains the most predictable local
runtime.

The Cohere and Granite models use a separate out-of-process stack:

1. Python/PySide starts a controlled Node.js helper process.
2. The helper loads the JavaScript ONNX runtime dependencies.
3. Cohere and Granite 5.0 2B load q4 Transformers.js ONNX packages
   from the local Hugging Face cache.
4. Inference runs on the selected ONNX target when supported, with CPU fallback
   for normal `auto` use.
5. Python sends WAV paths over stdin and receives JSON results over stdout.

The helper is a child process by design. If the JavaScript runtime crashes, the
main app can report the error and continue instead of taking down the UI.
Its JavaScript packages are bundled with the installed app; a source checkout
keeps them in step with `package-lock.json` by itself (see "Keeping the
JavaScript packages current in a source checkout" below).

Nemotron uses a separate in-process Python path through ONNX Runtime GenAI. It
does not use the Node helper. ORT GenAI owns the cache-aware FastConformer/RNNT
streaming state and emits tokens incrementally for each new 560 ms audio chunk.

Granite Speech 5.0 2B is part of this runtime stack and is user-selectable. It
loads as a q4 Transformers.js package (IBM's own
`ibm-granite/granite-speech-5.0-2b-ONNX`) through the pipeline Granite 4.0 and
4.1 used before their removal on 2026-11-25. The 4.1 Plus and NAR variants were retired on 2026-08-26 -- their raw
INT8 exports cannot run on any GPU here and were far slower and less accurate
than the base model; see
[granite-speech-4.1-onnx-variants.md](granite-speech-4.1-onnx-variants.md) for
the measurements. There is now exactly one ONNX inference path, and the Node
helper needs no `onnxruntime-node` dependency of its own.

### Which ONNX Runtime Node runs, and why it is 1.29.0

Transformers.js 4.3.2 (like 4.3.1 and 4.3.0) pins `onnxruntime-node` 1.30.0. `package.json` replaces
that copy with 1.29.0 through one npm `overrides` entry (2026-09-27), because
1.29.0 was measured faster on WebGPU with identical transcripts. The version
that actually runs is in `node_modules/onnxruntime-node/package.json` (and
under the same path in `package-lock.json`) since the 4.3.2 lock of 2026-12-07;
before it, npm nested the copy under
`node_modules/@huggingface/transformers/node_modules/`. The benchmark
environment records whichever exists, nested first.

Measured on an Intel Arc A750 with a Ryzen 5 7600X and Node 24.21.0, through
the app's own transcriber, against two installs of Transformers.js 4.3.0 that
differed only in the override. The runs were interleaved and repeated in
reverse order; each figure is the fastest of three warm runs, in seconds, for
a 28.6 s German and a 29.4 s English clip (two orders where two are given):

| Model, target | German, 1.29.0 | German, 1.30.0 | English, 1.29.0 | English, 1.30.0 |
|---------------|----------------|----------------|-----------------|-----------------|
| Cohere, WebGPU | 1.03 / 1.17 | 1.67 / 1.73 | 1.22 / 1.22 | 1.92 / 1.94 |
| Granite 4.1 2B (since removed), WebGPU | 1.69 / 1.72 | 3.01 / 3.04 | 2.26 / 2.24 | 3.58 / 3.69 |
| Granite 4.0 1B (since removed), WebGPU | 1.55 | 2.83 | 2.36 | 3.74 |
| Granite 4.0 1B (since removed), CPU | 8.8 | 9.6 | 10.9 | 12.0 |

Every transcript was byte-identical between the two versions. The CPU
difference is within run-to-run noise, DirectML fails for Cohere on both
versions (see below), and `npm audit` reports nothing for either. The cause of
the WebGPU difference is not identified: 1.30.0's release notes change the
subgroup size of the WebGPU subgroup-matrix MatMul/Gemm, which is a candidate,
not a verified cause. npm publishes no 1.28; 1.27.0 was left out because it
declares `adm-zip ^0.5.16`, a range with a known vulnerability
(GHSA-vwc7-r8mq-g2x9), and would need a second override. The pin is re-measured
whenever Transformers.js pins a newer ONNX Runtime or `onnxruntime-node` 1.31
appears, and removed as soon as the newer version is not slower.

### Keeping the JavaScript packages current in a source checkout

The installed app bundles `node_modules` (`stt_app.spec` copies it, and the
release build runs `npm ci --omit=dev` first); it never runs npm. A source
checkout installs its packages from `package-lock.json`, so a release that
changes the lock -- 2026-10-10 moved Transformers.js 4.3.0 to 4.3.1 and sharp
0.35.4 to 0.35.5 for a security advisory -- would otherwise need an npm
command after every such `git pull`. Since 2026-10-17 the app does it itself
(`src/stt_app/transcriber/_node_packages.py`):

1. Before the first Cohere/Granite runner of a session starts (the startup
   preload, normally), it compares `package-lock.json` with npm's own record
   of the installed tree, `node_modules/.package-lock.json`, by version and
   integrity. That is two file reads (0.02 s); when they agree nothing else
   happens and nothing touches the network. sharp's binaries for other
   platforms are in the lock as optional packages and are never installed
   here, so their absence is not a difference.
2. When they differ, it runs `npm ci --omit=dev` in `.node_modules_update`
   beside `node_modules` (git ignores it), checks that the staged tree
   matches the lock, still holds every package that a tree in use which
   loads has and the lock lists (npm skips an optional package it cannot
   download, such as sharp's Windows binary, and still reports success),
   and imports
   Transformers.js, and only then replaces
   `node_modules` with two renames and deletes the old tree. Measured on
   HomeBase with the 2026-10-10 change: 11-13 s in all with a warm npm cache
   (npm 9.2 s, deleting the old 466 MB tree 1.5-1.9 s); a first install with an
   empty cache, downloading 151 MB, took 17.8 s.
3. If that fails -- an unreachable registry made npm give up after 71 s -- the
   tree in use stays untouched, the models start on it, the log gets
   `node_modules_update_failed` with npm's output, and the tray says once
   per session what failed and when the next try comes. After a failure of
   npm or of what it installed, the app waits 24 hours before it runs npm
   again for the same `package-lock.json`, so a network that cannot reach
   the registry does not slow down every start; a `git pull` that changes
   the lock tries at once, a cause on this PC (npm not found, a folder held
   open) is tried again at the next start, and a tree that does not load
   at all is not made to wait. Deleting
   `%APPDATA%\stt_app\node_packages_update.json` and restarting tries at
   once. Run in place, `npm ci` would
   first have deleted the working tree: the same failed run left a
   half-deleted `node_modules` behind.
4. No update replaces the tree while any runner child is alive, in the app
   or in its benchmark worker: Windows lets `node_modules` be renamed even
   while a running child has onnxruntime's and sharp's DLLs mapped from it
   (measured), so every runner holds a lock file under
   `%APPDATA%\stt_app\locks\node-runners` for its lifetime, and an update
   waits for the next start while one is held. A runner that holds no such
   file -- one an older app version started before the `git pull`, or one a
   crashed app left behind -- still has those DLLs loaded, and Windows
   refuses to open a loaded DLL for writing; the update checks that too,
   before npm and again right before the swap (measured: a live node child
   deferred it in 0.83 s, no npm run).

The update runs on the thread that starts the runner (a preload or
transcription worker, never the UI thread). The overlay shows "Updating the
JavaScript packages ..." while it runs, in the startup preload as well as
when a transcription starts the runner (with "Keep ONNX model loaded" off
there is no preload). A recording started during the preload's update keeps
its own lines instead, and its transcription waits for the preload to end.
The update cannot be cancelled; npm is ended after 10 minutes at most.

## Runtime Formats

ONNX is not a GPU-only format. ONNX is a portable model graph format, and ONNX
Runtime chooses one or more execution providers to run that graph. The same
ONNX model can run on CPU, CUDA, DirectML, WebGPU, OpenVINO, or another provider
if the model graph and provider support match.

CTranslate2 is different. It is a custom inference runtime and model format
optimized for supported Transformer architectures. In this app, CTranslate2 is
the mature production path because `faster-whisper` already handles Whisper
preprocessing, decoding, timestamps, language detection, quantization, and CPU
performance well.

GGUF is also different. It is a model-file format used by ggml/llama.cpp-style
runtimes. A GGUF file does not run by itself and is not automatically compatible
with ONNX Runtime or CTranslate2. Adding a GGUF ASR model means selecting,
packaging, testing, and maintaining a compatible GGUF runtime for that exact ASR
architecture.

## Execution Targets

`stt_app` exposes these ONNX targets for Cohere and Granite benchmarks:

| Target | Meaning | Recommendation |
| --- | --- | --- |
| `auto` | Try WebGPU, then DirectML on Windows, then CPU. For daily dictation the app starts with the device the most recent in-app comparison of that model measured as fastest, if there is one (see [models.md](models.md)) | Default for normal use |
| `gpu` | Try GPU targets only, currently WebGPU then DirectML | Diagnostic benchmark target |
| `webgpu` | Force Transformers.js WebGPU | Works for Cohere and Granite 5.0 2B on the Intel test machine |
| `dml` | Force ONNX Runtime DirectML | Diagnostic only for current Cohere/Granite |
| `cpu` | Force CPU | Most compatible, usually slowest |

The device policy above applies to the **Cohere/Granite** models, which are
the ones that run through the high-level Transformers.js pipeline (verified on
WebGPU, see below). `auto`/`gpu` mode attempts WebGPU, then DirectML, then CPU;
confirm the active device in the runtime status. The other two local ONNX
paths are separate runtimes: Nemotron uses ONNX Runtime GenAI (next paragraph),
and Parakeet and Fluid Speech Pro use the pure-Python `onnx-asr` runtime, which is CPU-only
here and therefore not offered in the device picker at all.

Nemotron attempts DirectML and then CPU through ORT GenAI. The normal dependency
lock currently installs the CPU package because the published
`onnxruntime-genai-directml` package requires an `onnxruntime-directml>=1.26.0`
wheel that is not yet available from PyPI.

`wasm` is not a valid device for the Node runtime used here. In browser-oriented
ONNX stacks, WASM can mean CPU execution through WebAssembly. In this app's
Transformers.js v4 Node stack, the accepted CPU target is `cpu`.

## What `navigator.gpu.requestAdapter()` Means

`navigator.gpu.requestAdapter()` is the standard WebGPU API call that asks the
host environment for a GPU adapter. In browser terms, it returns a `GPUAdapter`
or `null` if no suitable adapter is available.

The first ONNX implementation used that probe to decide whether WebGPU should
be attempted. That was too conservative. On the Windows test machine, the probe
reported no adapter, but explicit Transformers.js `device: "webgpu"` inference
worked correctly. Transformers.js v4 has a rewritten WebGPU runtime that can run
in Node, Bun, Deno, browser, and desktop-like JavaScript environments, so the
app now treats the adapter probe as informational rather than authoritative.

Current policy:

- `auto` always attempts WebGPU first.
- If WebGPU fails to load or fails during inference, `auto` tries DirectML.
- If DirectML also fails, `auto` falls back to CPU.
- `gpu` may move from WebGPU to DirectML, but never falls back to CPU.

## WebGPU vs DirectML

The names are misleading if read literally.

WebGPU is not "a web-only GPU." It is a cross-platform GPU API exposed to
JavaScript runtimes. In Transformers.js v4, it sits behind an optimized ONNX
runtime path and can run locally in Node. It can use Intel, AMD, and NVIDIA GPUs
through the platform graphics stack.

DirectML is a Windows DirectX 12 machine-learning API. It is also
vendor-neutral and can use Intel, AMD, NVIDIA, and Qualcomm hardware. ONNX
Runtime's DirectML execution provider is broad and useful, but it has operator
and shape constraints. A model can load on DirectML and still fail when the
first unsupported graph operation is executed.

Observed on the target Windows/Intel Arc A750 machine:

- WebGPU works for Cohere and Granite 5.0 2B (and worked for the removed
  Granite 4.0 and 4.1 2B). The Granite 4.1 2B
  q4 pipeline package was verified on WebGPU on 2026-06-17 (correct German,
  English, and French transcription; ~0.13–0.19 real-time factor in that
  first check, superseded by the 2026-08-25 benchmark's mean RTF 0.099).
- The retired raw Granite 4.1 **Plus/NAR** INT8 graphs loaded on WebGPU but
  failed at their first inference while ONNX Runtime Web compiled the `Einsum`
  compute pipeline. (`Einsum`, short for *Einstein summation*, is a general
  tensor-contraction operator — a flexible matrix-multiply used here inside the
  audio encoder.) Their encoders contained 16 such nodes, all
  `b m h c d, c r d -> b m h c r`; the `onnx-community` export of the base 4.1
  2B writes the same attention as Reshape/Transpose/MatMul and contains none.
  DirectML fails on a different node in the same attention block, the fused
  5-D MatMul (`/encoder/layers.0/attn/MatMul/MatMulScaleFusion/`), not on
  `Einsum`.
  That is the whole reason a Transformers.js q4 package is the cleaner GPU
  route, and why those two variants were removed on 2026-08-26.
- DirectML loads the models but fails during inference:
  - Cohere fails in `MultiHeadAttention`.
  - Granite 4.0 fails in `Reshape`.
- CPU works for all current ONNX models, but is materially slower than WebGPU
  where WebGPU is compatible.

Benchmark summaries retain concise fallback reasons. A result such as
`cpu/onnx-int8` should therefore also explain why WebGPU and DirectML were not
used.

There is no universal "GPU is always faster" rule. Integrated GPUs in notebooks
share memory with the CPU, may throttle thermally, and may have weaker drivers.
For these models, WebGPU was faster on the tested Intel system. For other
machines, the benchmark tab is the source of truth.

## Memory Lifecycle

By default, the app does not keep Cohere and Granite ONNX models loaded after
normal dictation. The Node helper process is closed after the transcription
finishes. This avoids surprise RAM/VRAM use and avoids idle CPU load.

The Models tab has an expert option:

`Keep Cohere/Granite ONNX model loaded after dictation`

When enabled, the last selected Cohere or Granite model remains loaded until
settings change or the app exits. This removes the next transcription's
model-load latency, but keeps the model's RAM/VRAM allocation alive.

Nemotron remains preloaded and cached like faster-whisper because loading it
when the recording hotkey is pressed would block the start of a true-streaming
session. It is smaller than the Cohere and Granite ONNX models, but its memory
allocation still remains active until settings change or the app exits.

Important details:

- The app cannot ask the operating system to "keep the model only if memory is
  free." Loaded model memory is real process memory.
- Other applications can still pressure the OS and GPU driver, but the app
  cannot promise soft reclaim behavior.
- Benchmarks always close each ONNX case after measuring it.
- Startup/preload failures are explicitly cleaned up so failed runs do not
  leave orphaned Node helper processes.
- GPU memory shown in Task Manager can remain elevated briefly after a process
  exits because drivers and runtimes cache allocations. The decisive check is
  whether a `webgpu_asr_runner.mjs` process is still alive.

## Model Size vs RAM and VRAM

The on-disk download size is not the same thing as runtime memory.

The lower-bound estimate for weight storage is:

`parameter_count * bits_per_parameter / 8`

That estimate is only useful when the parameter count and quantized tensor set
are known. It does not mean every file in a package is 4-bit, and it does not
include metadata, runtime buffers, activations, or duplicate graph structures.

Why the current 1B/2B-class q4 ONNX downloads are still around 2 GB:

- Not every tensor is quantized to 4 bits.
- ONNX models often split encoder, decoder, embeddings, and external data into
  separate files.
- Some formats duplicate or separate embeddings, decoder-init, and decoder-step
  weights for runtime convenience.
- Tokenizers, configs, and pre/post-processing assets add size.
- Runtime memory includes graph optimizations, activation buffers, decoded audio,
  token buffers, and possibly KV cache.
- GPU drivers may reserve or cache extra memory beyond the model weights.

Approximate current downloads:

| Model | Runtime | Approximate download |
| --- | --- | ---: |
| `large-v3-turbo` | CTranslate2 | 1622 MB |
| `cohere-transcribe-03-2026` | q4 ONNX | 2.13 GB |
| `granite-speech-5.0-2b` | q4 Transformers.js ONNX | 1.73 GB |
| `fluid-speech-pro` | onnx-asr INT8 (CPU) | 801 MB |
| `nemotron-3.5-asr-streaming-0.6b-int4` | ORT GenAI INT4 | 793 MB |

Runtime memory can be higher than these values. For exact values on a target
machine, use Task Manager while running a fixed benchmark and check that the
helper process exits afterward.

## Parameter Counts and Quantization

Parameter-count names such as `1B`, `2B`, or `3B` are approximate marketing and
architecture labels. They do not directly predict download size.

Examples from currently evaluated candidates:

- Granite's "1B Speech" name refers to its base LLM family, but the full speech
  package includes an audio stack, adapter/projector components, tokenizer
  assets, and multiple ONNX graph files.
- Qwen3-ASR-0.6B community notes report the speech model as roughly 782M-900M
  parameters once audio encoder and LLM pieces are counted.
- Cohere's ONNX package is q4 and 2B parameters, so a raw 4-bit weight lower
  bound is already about 1 GB before unquantized tensors, model graph overhead,
  external data files, tokenizer assets, and runtime buffers are counted.
- Granite Speech 4.1 2B (removed 2026-11-25; 5.0 2B is 1.73 GB) used a q4
  Transformers.js package, the same size class as Granite 4.0 q4. Its config is identical to Granite 4.0 1B Speech in every
  dimension and both name the same LLM backbone (`ibm-granite/granite-4.0-1b-base`),
  so the "1b" and "2b" in the two names count different things: 4.0 is named
  after the language-model backbone, 4.1 after the whole package (backbone plus
  audio encoder and projector). The two downloads are the same size.

## Long Audio Behavior

The app is a dictation tool, not a long-form transcription server. Long audio
needs explicit handling because memory can grow in several places: decoded WAV
samples, mel features, audio tokens, generated text tokens, and decoder KV
cache.

Current behavior:

- The Node helper decodes the whole WAV file into one 16 kHz mono `Float32Array`
  before model-specific processing starts. This is usually fine for dictation,
  but very long files still allocate the decoded waveform in one process.
- Cohere uses the Transformers.js Cohere ASR pipeline. That pipeline calls the
  Cohere feature extractor's `split_audio()` helper, which splits long audio at
  quiet boundaries and joins per-chunk transcripts.
- Granite does not use the generic ASR pipeline. The app now chunks Granite
  audio at quiet boundaries with a maximum chunk size of 30 seconds before
  running generation for each chunk. This keeps the prompt/audio-token size
  bounded for long recordings.
- If the JavaScript helper still crashes or is killed by the OS, the main PySide
  app should report a transcription error instead of crashing with it.

Important limitation: chunking reduces peak model memory, but it is not the
same as a full long-form transcription system with diarization, overlap merging,
timestamp alignment, or context carry-over. For long meetings, a dedicated
segmentation/VAD workflow is still the safer product direction.

## Language Handling

`faster-whisper` can use automatic language detection. That is why the local
Whisper models support `Auto`.

The ONNX models are model-specific:

- Cohere requires an explicit language, so the UI does not offer `Auto` for
  this model. Legacy settings that still contain `Auto` fall back to German
  because German is the primary local workflow and it is safer than silently
  choosing English.
- Granite can use a generic transcription prompt. In this app, `Auto` keeps the
  generic prompt, while explicit German or English uses language-specific
  prompts.
- Nemotron supports automatic language detection and language-ID conditioning.
  The UI exposes the transcription-ready and broad-coverage languages from the
  official ORT GenAI example's language-ID mapping. It omits adaptation-ready
  languages because the model card says they require fine-tuning.

This means `Auto` is not identical across local model families. If a transcript
quality issue appears on Cohere, explicitly selecting German or English is the
first thing to test.

Granite Speech 4.1 is documented for en/fr/de/es/pt/ja. The 2B q4 package was
spot-checked on 2026-06-17 and produced correct German, English, and French
output through the WebGPU pipeline, so German is usable for daily dictation. A
formal Word Error Rate benchmark against the Whisper models is still recommended
before switching the default.

## Best Current Practice

For the current Windows Intel GPU test machine:

1. Use `auto` for normal ONNX dictation.
2. Use the Benchmark tab to compare `webgpu`, `dml`, and `cpu`.
3. Treat DirectML failures as provider/operator compatibility issues, not model
   download problems.
4. Enable keep-loaded only if the faster warm latency is worth the RAM/VRAM use.
5. Keep `large-v3-turbo` as the practical fallback until enough real dictation
   samples prove that an ONNX model is better.
6. Treat Nemotron as the first true-streaming local candidate; its measured CPU
   RTF on the Ryzen 5 7600X test machine is 0.21, but Intel GPU validation must
   wait for a reproducibly installable DirectML package.

## Sources

- MDN WebGPU `requestAdapter()`:
  <https://developer.mozilla.org/en-US/docs/Web/API/GPU/requestAdapter>
- Transformers.js v4 announcement:
  <https://huggingface.co/blog/transformersjs-v4>
- ONNX Runtime execution providers:
  <https://onnxruntime.ai/docs/execution-providers/>
- ONNX Runtime DirectML execution provider:
  <https://onnxruntime.ai/docs/execution-providers/DirectML-ExecutionProvider.html>
- CTranslate2 project overview:
  <https://github.com/OpenNMT/CTranslate2>
- GGUF format reference:
  <https://www.mintlify.com/ggml-org/llama.cpp/concepts/gguf-format>
- Cohere Transcribe model card:
  <https://huggingface.co/CohereLabs/cohere-transcribe-03-2026>
- Granite Speech 5.0 2B q4 ONNX-web export (used by the app):
  <https://huggingface.co/ibm-granite/granite-speech-5.0-2b-ONNX>
- Nemotron 3.5 multilingual INT4 ONNX export:
  <https://huggingface.co/onnx-community/nemotron-3.5-asr-streaming-0.6b-onnx-int4>
- Official ORT GenAI Nemotron Python example and language-ID mapping:
  <https://github.com/microsoft/onnxruntime-genai/blob/main/examples/python/nemotron_speech.py>
- ONNX Runtime GenAI:
  <https://github.com/microsoft/onnxruntime-genai>
