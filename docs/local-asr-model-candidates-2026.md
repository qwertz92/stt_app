# Local ASR Model Candidates - 2026 Re-evaluation

Date: 2026-04-18

This document is the canonical evaluation for adding non-Whisper local speech
recognition models to `stt_app`. It supersedes the older standalone Cohere and
Parakeet notes and adds IBM Granite plus adjacent 2026 candidates.

## Decision

On a machine with a working GPU, Cohere Transcribe and IBM Granite Speech are
recommended over the Whisper models for quality and speed. A zero-setup CPU
model stays the default because it needs no GPU or Node.js.

> **Superseded 2026-08-27.** Two claims in the paragraph above were overtaken by
> later work. NVIDIA Parakeet *is* implemented, through the pure-Python
> `onnx-asr` runtime rather than NeMo (`config.py`, `LOCAL_ONNX_ASR_MODEL_SIZES`),
> and it -- not `small` -- is now the zero-setup default: mean RTF 0.043
> against 0.154 on the same 24.3 s recording and the same CPU.

Initial status after the 2026-04-18 implementation pass, superseded by the
updates below:

- Cohere Transcribe and IBM Granite Speech were first added as selectable local
  models through the ONNX helper runtime. Cohere and Granite 4.0 used q4
  ONNX/WebGPU packages; Granite Speech 4.1 initially used the published INT8
  raw ONNX graph tier.
- They are batch-only, require the JavaScript runtime, and show a CPU fallback
  warning in Settings.
- NVIDIA Parakeet remains unimplemented because the official NeMo path is still
  a heavyweight, NVIDIA-oriented runtime.
- Qwen3-ASR 0.6B and 1.7B were evaluated, but are not implemented because the
  official path uses a separate `qwen-asr`/PyTorch or vLLM stack and the
  available community ONNX/GGUF packages require custom runtime code rather
  than the shared Transformers.js ASR pipeline used for Cohere and Granite.

Status update on 2026-06-08:

- NVIDIA Nemotron 3.5 ASR Streaming 0.6B is implemented separately from the
  older Parakeet/NeMo decision through the official multilingual INT4 ONNX
  Runtime GenAI export.
- It provides true cache-aware streaming at the export's fixed 560 ms chunk,
  supports Auto plus the transcription-ready and broad-coverage languages in
  the official ORT GenAI mapping, and measured RTF 0.21 on CPU with a 1.78 s
  cold load on the Ryzen 5 7600X test machine (2026-08-25, a 24.3 s recording;
  an earlier run on a 28.1 s one gave 0.24 and 1.90 s).
- The app attempts DirectML before CPU, but Microsoft's current DirectML GenAI
  package depends on an unpublished `onnxruntime-directml>=1.26.0`. The normal
  dependency lock therefore ships the reproducibly installable CPU runtime.
- The original NeMo model supports 80/160/320/560/1120 ms profiles. Only the
  560 ms multilingual INT4 ONNX graph is currently published in a directly
  compatible form, so the app does not expose fake latency choices.

Status update on 2026-06-17 (figures from the 2026-04-22 benchmark report):

- The on-device benchmark has been run on a Ryzen 7600X + Arc A750. The GPU/ONNX
  models are materially faster than the CPU Whisper models there:
  `granite-4.0-1b-speech` at RTF 0.059 on WebGPU (vs 0.381 on CPU) and
  `cohere-transcribe-03-2026` at 0.071, both faster than `small` (0.151). The
  later 2026-07-11 report measures the same two at 0.088 and 0.091. See
  [Local Benchmark Results](benchmarks/README.md).
- Cohere, Granite 4.0, and Granite 4.1 2B are selectable local GPU models, now
  recommended over the Whisper models on a machine with a working GPU. The
  zero-setup CPU default remains for machines without a GPU or Node.js.
  (Superseded 2026-08-27: that default is now `parakeet-tdt-0.6b-v3`,
  which is both faster and smaller-footprint than `small` on CPU.)
- Granite Speech 4.1 2B now uses a q4 Transformers.js package
  (`onnx-community/granite-speech-4.1-2b-ONNX`) on the same WebGPU pipeline as
  Granite 4.0 and currently tops the Open ASR Leaderboard. Granite 4.1 Plus and
  NAR were retired on 2026-08-26; see
  [Granite Speech 4.1 ONNX variants](granite-speech-4.1-onnx-variants.md).

The on-device benchmark plan (now completed) compared:

- current `faster-whisper` models through CTranslate2 on CPU,
- `CohereLabs/cohere-transcribe-03-2026` through ONNX/WebGPU,
- `ibm-granite/granite-4.0-1b-speech` through ONNX/WebGPU,
- optionally Parakeet or Qwen3-ASR through a separate community runtime
  experiment if the ONNX/WebGPU candidates do not win clearly.

Only make a candidate the zero-setup production default if it wins on
the user's real Windows hardware in warm latency, total dictation latency,
quality for German and English dictation, memory use, and packaging reliability.

## Why this changed

The older Cohere note treated Cohere mainly as an unclear hosted-provider
candidate. That is no longer accurate.

Cohere now publishes open weights for `cohere-transcribe-03-2026` under
Apache 2.0, documents local `transformers` usage, and has an ONNX/WebGPU model
variant usable through Transformers.js. That makes Cohere a real local candidate.

The decision still remains conservative because none of the new candidates are
drop-in CTranslate2 models, and the app's local runtime is intentionally simple:
Python, PySide6, `faster-whisper`, and CTranslate2.

## Current app baseline

The current local engine is `faster-whisper`, which wraps CTranslate2 Whisper
models. The app assumes CTranslate2 model layout and behavior in several places:

- `config.py` owns `MODEL_REPO_MAP` and local model identifiers.
- `transcriber/local_faster_whisper.py` loads, preloads, downloads, inventories,
  and transcribes CTranslate2-compatible Whisper models (batch only; their
  rolling-window streaming was removed on 2026-12-07).
- `scripts/download_model.py` and `scripts/import_model.py` manage Hugging Face
  cache-compatible CTranslate2 model files.
- Settings and fallback logic assume that all "local models" are compatible
  with the same transcriber implementation.

Adding Cohere, Parakeet, or Granite as "just another local model" would be
incorrect. Each needs a separate runtime family and model-management path.

## Hardware reality

For this app, GPU support only matters if it helps ordinary Windows laptops and
especially Intel GPUs. An NVIDIA-only path is not enough.

### CTranslate2

CTranslate2 remains the best production path for CPU-first local dictation. Its
prebuilt binaries support x86-64 CPU acceleration and NVIDIA CUDA GPU execution.
They do not provide a clean Windows Intel GPU path. AMD HIP can exist in source
builds and ROCm-oriented environments, but that is not a practical Windows
desktop distribution path for this app.

So the current app's local GPU story is:

- CPU: supported and primary.
- NVIDIA CUDA: possible.
- Intel GPU: not supported by the current CTranslate2 app runtime.
- AMD GPU: not supported by the current Windows CTranslate2 app runtime.

### PyTorch native inference

Native `transformers` inference is the most direct Python path for Cohere and
Granite. It is also the least attractive production path for this app:

- It adds a large PyTorch dependency stack to a desktop app that currently has a
  lean local runtime.
- CPU inference for 1B-2B speech models is likely slower than CTranslate2
  Whisper variants on the same laptop.
- CUDA works for NVIDIA, but that does not help the target Intel GPU case.
- Intel XPU, DirectML, and AMD ROCm paths are not a clean, single, well-supported
  Windows packaging story for these ASR model classes.

Native PyTorch is useful for research and correctness checks, not as the first
production integration path.

### ONNX Runtime Python

ONNX Runtime has execution providers that can target CPU, CUDA, DirectML,
OpenVINO, and other backends. In principle, this could support multiple GPU
vendors. In practice, the ASR wrappers matter as much as the raw model graph:
audio preprocessing, chunking, decoder logic, tokenizer logic, language control,
and postprocessing must all match the model.

Using ONNX Runtime directly from Python may become viable, but it is high-risk
until a candidate is proven end-to-end on Windows with Intel GPU acceleration.

### Transformers.js / WebGPU

Transformers.js v4 is the most plausible multi-vendor GPU path today. Hugging
Face describes the v4 WebGPU runtime as usable across browsers and server-side
JavaScript environments, including desktop-style runtimes, and the Cohere and
Granite ONNX model cards show WebGPU examples.

This is promising because WebGPU can run on Intel, AMD, and NVIDIA GPUs through
the operating system and browser/runtime graphics stack.

It is still a new runtime family for `stt_app`:

- likely Node.js, a WebView, or another JavaScript host,
- a separate ONNX model cache,
- an IPC bridge between Python and the JS runtime,
- new startup, preload, cancellation, logging, and crash behavior,
- new packaging/offline-deployment work,
- new tests around process boundaries and model cache handling.

This is the runtime family used by the Cohere/Granite integration.
It still needs a real target-hardware benchmark before it should become the
recommended local path.

## Summary table

| Candidate | Quality signal | Runtime fit | Intel/AMD/NVIDIA GPU fit | App recommendation |
| --- | --- | --- | --- | --- |
| Current `faster-whisper` | Known and already integrated | Excellent | CPU and NVIDIA only in current runtime | Keep as production local engine |
| Cohere Transcribe | Best English Open ASR mean WER in current public data | Medium as WebGPU, poor as native PyTorch production | Plausible via WebGPU only | Selectable local GPU model; recommended on a working GPU |
| NVIDIA Parakeet v3 | Excellent speed and good WER on supported hardware | Poor as NeMo production path | NVIDIA-only for official path | Do not implement official NeMo path |
| Parakeet community ONNX | Potentially useful | Medium-low, community maintained | Plausible via ONNX/WebGPU only | Optional benchmark, not first priority |
| IBM Granite 4.0 1B Speech | Very close to Cohere on English Open ASR | Medium as WebGPU | Plausible via WebGPU | Selectable local GPU model (smaller fallback; Granite 4.1 2B is the higher-accuracy option) |
| Qwen3-ASR 0.6B / 1.7B | Strong official ASR family, but not ahead of Cohere/Granite on English Open ASR average | Poor for current WebGPU path; possible future GGUF/custom ONNX experiment | Runtime-specific | Watch; do not add without a separate runtime decision |
| Canary / Voxtral / Kyutai | Interesting but less compelling for this app | Unproven | Runtime-specific | Watch only |

## Cohere Transcribe

### What it is

`CohereLabs/cohere-transcribe-03-2026` is a 2B parameter Conformer-based
audio-to-text ASR model with open weights under Apache 2.0. Cohere reports
support for 14 languages, including German and English.

The official model card documents local inference through `transformers`, with
dependencies such as PyTorch, `huggingface_hub`, `soundfile`, `librosa`,
`sentencepiece`, and `protobuf`. The model card also documents long-form
chunking and batched inference.

The ONNX Community model provides a WebGPU example through Transformers.js:

- model: `onnx-community/cohere-transcribe-03-2026-ONNX`
- runtime: `@huggingface/transformers`
- device: `webgpu`
- example dtype: `q4`

### Quality

The strongest public quality signal is the Hugging Face Open ASR Leaderboard.
Current public figures:

| Model | English Open ASR mean WER | RTFx |
| --- | ---: | ---: |
| Cohere Transcribe | 5.42 | 524.88 |
| IBM Granite 4.0 1B Speech | 5.52 | 280.02 |
| NVIDIA Parakeet TDT 0.6B v3 | 6.32 | 3,332.74 |
| OpenAI Whisper Large v3 | 7.44 | not shown in the same app docs here |

Interpretation:

- Cohere is a serious quality candidate.
- The leaderboard is English-focused; it does not replace an app-specific
  German dictation benchmark.
- The RTFx values are leaderboard throughput numbers on high-end NVIDIA A100
  infrastructure. They do not predict a Windows laptop CPU or Intel GPU result.

### Limitations that matter for dictation

Cohere is not a simple Whisper replacement:

- The model requires an explicit language code. It does not provide the same
  automatic language-detection behavior expected from Whisper.
- The ONNX model card warns that it is strongest on single-language audio and
  inconsistent on code-switched audio.
- It does not provide timestamps or diarization.
- The ONNX model card says VAD/noise gating is helpful because silence or
  low-level floor noise can produce hallucinated text.

For this app, the VAD warning is especially relevant. The app already has an
energy-based VAD, but a Cohere path would need stricter testing around silence,
breathing, keyboard noise, and low-volume rooms.

### Speed expectation

Native PyTorch CPU inference is unlikely to be a good production experience on
ordinary Windows laptops. A 2B PyTorch ASR model is likely to be slower and
heavier than the current CTranslate2 `large-v3-turbo` or `large-v3` options on
CPU.

NVIDIA CUDA would probably be fast, but the user explicitly does not benefit
from NVIDIA-only support.

The interesting path is ONNX/WebGPU with `q4` or `q8` weights. That could use
Intel GPU hardware and may be fast enough for short dictation if the model is
preloaded. This must be measured; it should not be assumed.

### Quantization

Hugging Face lists many community quantizations for Cohere, including ONNX,
int8, CoreML, MLX, GGUF, and low-bit variants. For this app the relevant ones
are the ONNX/WebGPU dtypes exposed by Transformers.js.

Likely tradeoff:

- `q4`: best chance of fitting and running quickly on Intel integrated/discrete
  GPUs; highest accuracy risk.
- `q8`: better accuracy expectation, more memory and slower than `q4`.
- `fp16`: better fidelity but may be too heavy for many Intel GPUs.
- native PyTorch BF16/FP16: useful for NVIDIA or research, not a broad Windows
  desktop path.

There is no trustworthy public app-level WER table for these quantized variants.
Quantized Cohere must be tested against the same German and English samples as
the current local models.

### Implementation effort

Hosted Cohere provider:

- Low to medium effort.
- Mostly follows existing remote provider patterns.
- Still limited by 25 MB request size and unclear product value versus existing
  remote providers.

Native local PyTorch provider:

- Medium-high prototype effort.
- High production cost due dependency size, startup time, packaging, memory, and
  GPU-vendor mismatch.
- Not recommended as the first implementation.

ONNX/WebGPU provider:

- Medium prototype effort.
- High production effort.
- Best match for Intel GPU goals.
- Recommended only as an isolated benchmark first.

## NVIDIA Parakeet

### What it is

NVIDIA Parakeet is a FastConformer-TDT ASR family distributed through NVIDIA
NeMo. The two relevant models are:

- `nvidia/parakeet-tdt-0.6b-v2`: English-only, 600M parameters.
- `nvidia/parakeet-tdt-0.6b-v3`: multilingual, 600M parameters, intended for 25
  European languages.

For this app, v3 is the only relevant Parakeet model if German matters.

### Quality and speed

Parakeet v3 currently reports:

- English Open ASR mean WER: 6.32.
- LibriSpeech clean WER: 1.92.
- RTFx: 3,332.74.

That speed is excellent, but it reflects NVIDIA-accelerated benchmark
conditions. It is not evidence that Parakeet will be fast on a Windows Intel
GPU. NVIDIA's official path is explicitly built around NVIDIA GPU-accelerated
systems and NeMo.

### Why the official path is still rejected

The official implementation path is not aligned with the app:

- requires a separate NeMo/PyTorch runtime,
- targets NVIDIA GPU acceleration,
- prefers Linux in model-card guidance,
- adds large dependencies and deployment complexity,
- does not help Intel GPU users.

If NVIDIA-only support is not acceptable, Parakeet via NeMo should remain out of
scope.

### What changed since the older note

There are now many community ONNX, CoreML, MLX, GGUF, and quantized Parakeet
variants. That makes Parakeet more interesting for a research benchmark than it
was before.

However, community ONNX Parakeet is not the same as the official NVIDIA NeMo
path. TDT/RNN-T style decoding and postprocessing are non-trivial, and the app
would inherit compatibility risk from third-party conversions.

Recommendation:

- Do not implement Parakeet through NeMo.
- Optionally include a community ONNX Parakeet model in the same WebGPU
  benchmark harness used for Cohere and Granite.
- Do not prioritize it ahead of Cohere or Granite for this user, because its
  strongest official advantage is NVIDIA speed.

## IBM Granite 4.0 1B Speech

### What it is

`ibm-granite/granite-4.0-1b-speech` is a speech-language model for multilingual
ASR and bidirectional speech translation. Its name is "1B Speech" because it is
built around the `granite-4.0-1b-base` language model, while the Hugging Face
metadata reports 2B total parameters for the speech model package.

It supports multilingual speech input in English, French, German, Spanish,
Portuguese, and Japanese. The ONNX model card also highlights keyword-list
biasing for names and acronyms, which is relevant to dictation quality.

### Quality and speed

The Open ASR results are strong:

- English Open ASR mean WER: 5.52.
- RTFx: 280.02.
- AMI WER: 8.44.
- Earnings22 WER: 8.48.
- LibriSpeech clean WER: 1.42.

This is close enough to Cohere that Granite should be included in a benchmark.
It may be especially interesting if keyword biasing can improve names, product
terms, acronyms, and domain-specific vocabulary.

### Runtime

Granite has a Transformers.js ONNX/WebGPU path with model-specific dtype
controls for embedding, audio encoder, and decoder components. This is a better
fit for Intel GPU experimentation than a native PyTorch production integration.

Because Granite is an LLM-style speech model, it may also have different
failure modes than dedicated ASR:

- prompt sensitivity,
- possible verbosity or instruction-following artifacts,
- hallucination risk when audio is ambiguous,
- token-generation latency after the audio encoder step.

Those risks are not dealbreakers, but they must be tested with real dictation
audio and silence/noise clips.

### Quantization

The ONNX path exposes `q4`, `q8`, `fp16`, and `q4f16`-style choices for
different submodules. This could be useful on Intel GPUs because the audio
encoder and decoder may have different memory/performance bottlenecks.

Tradeoff expectation:

- More aggressive quantization may be necessary for Intel iGPU memory.
- Keyword and punctuation accuracy may degrade before general WER looks bad.
- A mixed quantization plan may beat a single dtype for all submodules.

Granite should be benchmarked in at least two configurations: a low-memory
`q4`-heavy profile and a higher-quality `q8` or `fp16` profile.

## Other watched candidates

### Qwen3-ASR 0.6B and 1.7B

Qwen3-ASR is a serious ASR family and should stay on the watch list. The
official 0.6B and 1.7B model cards describe broad multilingual ASR support,
automatic language identification, and examples through `qwen-asr`,
`transformers`, and vLLM-style Python runtimes.

That is not the same integration class as the Cohere and Granite models added
in this branch. The current app integration depends on a Transformers.js ONNX
pipeline that can select `webgpu`, `dml`, or `cpu` from the same helper process.
Qwen3-ASR has community ONNX and GGUF packages, including int4 ONNX Runtime
exports and CPU-only ONNX pipelines. They are real options, but they imply a
separate runtime family and separate model-management rules.

The current public English comparison does not make Qwen an obvious upgrade:
Cohere reports average WER 5.42, Granite 5.52, and Qwen3-ASR-1.7B 5.76 on the
English Open ASR set. A Japanese RTX 5090 benchmark found Qwen3-ASR-1.7B
excellent for Japanese media audio, but that is not enough to justify adding a
new Windows desktop runtime for German/English dictation.

The dedicated Qwen note is `docs/qwen3-asr-evaluation.md`.

### ElevenLabs Scribe v2

This app already has an ElevenLabs provider with `scribe_v2`. It is relevant as
a remote quality baseline, not a local model. It should stay in provider-cost
and provider-quality comparisons.

### Voxtral Mini Realtime

Voxtral Mini Realtime is interesting because of realtime/WebGPU activity, but it
is larger and more assistant-like. It is not the first local dictation candidate
unless realtime local WebGPU becomes the main product goal.

### NVIDIA Canary Qwen and Kyutai STT

Both are worth watching from the ASR leaderboard perspective, but neither has a
clearer app fit than Cohere or Granite for Intel-GPU Windows dictation.

## Recommended benchmark before implementation

Create an experiment that does not modify the production app:

1. Use fixed German and English WAV samples:
   - short dictation, 3-10 seconds,
   - medium dictation, 30-90 seconds,
   - quiet speech,
   - keyboard/background noise,
   - silence-only,
   - names/acronyms/domain vocabulary,
   - code-switching if the user actually uses it.
2. Measure cold start, warm start, transcription latency, RTF, peak memory, and
   total end-to-end latency.
3. Compare against current `faster-whisper`:
   - `small`,
   - `large-v3-turbo`,
   - `large-v3` if available,
   - current `int8` CPU default.
4. Run on the actual target Windows machine with Intel GPU.
5. Test at least:
   - Cohere ONNX/WebGPU `q4`,
   - Cohere ONNX/WebGPU `q8` or `fp16` if available and memory allows,
   - Granite ONNX/WebGPU `q4` profile,
   - Granite ONNX/WebGPU higher-quality profile.
6. Record transcripts and manually grade dictation usefulness, not only WER.

Promotion criteria:

- German and English quality clearly beat `large-v3-turbo` for the user's audio.
- Warm latency is not worse than the current selected local model.
- Silence/noise hallucinations are controlled by VAD and do not regress UX.
- The runtime works on Intel GPU without fragile local driver setup.
- Offline model caching and packaging are understandable for non-developers.
- Failures produce actionable errors in the app.

## Implementation plan if the benchmark wins

### Phase 1: Experimental runner

Build a standalone runner first. Prefer a small Node/Transformers.js runner over
deep Python ONNX work because the public Cohere and Granite examples are already
there.

The runner should accept:

- model id,
- dtype profile,
- language,
- WAV path,
- output JSON path.

It should return:

- transcript,
- timing breakdown,
- runtime/device info,
- warnings/errors.

### Phase 2: Out-of-process app provider

If the runner wins, add a new provider that launches the runner as a controlled
child process instead of embedding JavaScript in the main PySide process.

Why out-of-process:

- easier crash isolation,
- simpler cancellation,
- simpler logging,
- fewer PySide/WebView interactions,
- easier future replacement with Python ONNX or another runtime.

The first production version should be batch-only. Streaming can come later only
if the runtime supports partial, stable outputs without excessive reprocessing.

### Phase 3: Product integration

Required app changes:

- new engine name, not a new CTranslate2 model name,
- separate model inventory/cache logic,
- download/import support for ONNX model files,
- settings UI for runtime availability and dtype profile,
- language validation because Cohere does not auto-detect language,
- stricter VAD/silence handling,
- packaging of Node/WebGPU or chosen runtime,
- tests for engine selection, provider errors, cancellation, and fallback.

## Effort estimate

| Path | Prototype | Production integration | Risk |
| --- | ---: | ---: | --- |
| Hosted Cohere API | 1-2 days | 2-4 days | Low-medium |
| Cohere native PyTorch local | 3-5 days | 2-3 weeks | High for packaging/performance |
| Cohere ONNX/WebGPU | 3-6 days | 3-6 weeks | Medium-high |
| Parakeet NeMo | 3-5 days | 1-3 weeks | High and NVIDIA-only |
| Parakeet community ONNX/WebGPU | 3-7 days | 3-6 weeks | High |
| Granite ONNX/WebGPU | 3-6 days | 3-6 weeks | Medium-high |
| Qwen3-ASR community GGUF or ONNX CPU | 3-7 days | 3-6 weeks | High |

These estimates assume no major driver/runtime blockers. A single missing ONNX
operator or WebGPU runtime issue can change the estimate materially.

## Final recommendation

Cohere Transcribe and IBM Granite Speech are selectable local GPU models,
recommended over the Whisper models on a machine with a working GPU. A
zero-setup CPU model remains the default for machines without a GPU or Node.js.

> **Superseded 2026-08-27.** That default is now `parakeet-tdt-0.6b-v3`
> (onnx-asr, CPU, int8), not `small`: mean RTF 0.043 against 0.154 on the same
> Ryzen 5 7600X, with the same "no GPU, no Node.js" property. It is batch-only,
> which matches the `batch` default mode.

The highest-value validation order is:

1. Cohere ONNX/WebGPU.
2. Granite ONNX/WebGPU.
3. Current `faster-whisper` baselines in the same report.
4. Optional Parakeet or Qwen3-ASR through a separate community runtime
   experiment if the first two do not clearly win.

Do not spend time on the official Parakeet NeMo path unless NVIDIA-only support
becomes acceptable.

Do not spend time on a native PyTorch production provider unless the WebGPU path
fails and a CPU/NVIDIA-only research path is explicitly desired.

Do not add Qwen3-ASR to the normal local model picker until a runtime decision
is made and app-specific benchmark data shows a quality win. A community GGUF
or custom ONNX experiment can be useful, but it should be treated as a new
runtime family, not folded into the Cohere/Granite WebGPU helper.

## Sources

- Cohere Transcribe model card:
  <https://huggingface.co/CohereLabs/cohere-transcribe-03-2026>
- Cohere Audio Transcription quickstart:
  <https://docs.cohere.com/docs/audio-transcription-quickstart>
- Cohere launch/benchmark blog:
  <https://cohere.com/blog/transcribe>
- Cohere ONNX/WebGPU model card:
  <https://huggingface.co/onnx-community/cohere-transcribe-03-2026-ONNX>
- NVIDIA Parakeet v3 model card:
  <https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3>
- NVIDIA Parakeet v2 model card:
  <https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2>
- IBM Granite 4.0 1B Speech model card:
  <https://huggingface.co/ibm-granite/granite-4.0-1b-speech>
- IBM Granite ONNX/WebGPU model card:
  <https://huggingface.co/onnx-community/granite-4.0-1b-speech-ONNX>
- Qwen3-ASR 0.6B model card:
  <https://huggingface.co/Qwen/Qwen3-ASR-0.6B>
- Qwen3-ASR 1.7B model card:
  <https://huggingface.co/Qwen/Qwen3-ASR-1.7B>
- Qwen3-ASR 0.6B ONNX Runtime community package:
  <https://huggingface.co/andrewleech/qwen3-asr-0.6b-onnx>
- Qwen3-ASR 0.6B ONNX CPU community package:
  <https://huggingface.co/wolfofbackstreet/Qwen3-ASR-0.6B-ONNX-CPU>
- Qwen3-ASR 0.6B GGUF community package:
  <https://huggingface.co/cstr/qwen3-asr-0.6b-GGUF>
- Hugging Face Open ASR Leaderboard repository:
  <https://github.com/huggingface/open_asr_leaderboard>
- Transformers.js v4 announcement:
  <https://huggingface.co/blog/transformersjs-v4>
- CTranslate2 hardware support:
  <https://opennmt.net/CTranslate2/hardware_support.html>
- CTranslate2 quantization:
  <https://opennmt.net/CTranslate2/quantization.html>
- CTranslate2 installation/build options:
  <https://opennmt.net/CTranslate2/installation.html>

## IBM Granite Speech 5.0 470M TurboCTC - blocked, 2026-08-30

`ibm-granite/granite-speech-5.0-470m-turboctc`, released 2026-08-25, Apache-2.0.
An attractive candidate on paper and **not integrable today**, for one reason
that no amount of app-side work changes: there is no ONNX export of it anywhere.

### What it is

An encoder-only Conformer trained with CTC and decoded non-autoregressively,
dropping the LLM decoder that every earlier Granite Speech model carried. 470M
parameters, roughly 60,000 hours of English audio, an output layer over 16,384
BPE units. IBM reports over 20x the throughput of the previous Granite Speech
models. There is a second checkpoint, `-nc`, trained on ~75,000 hours under
CC-BY-NC-SA-4.0; only the Apache-2.0 one would be shippable here.

It is **English only** (the 2026-08 revision this section assessed; IBM's
multilingual revision of 2026-10-21 shipped in the app on 2026-11-25).
At the time `stt_app`'s default, Parakeet TDT 0.6B v3, covered 25 European
languages including German at mean RTF 0.043 on CPU, so it looked like an
English-only addition rather than a replacement.

### Why it cannot be integrated

All three local runtimes in this app consume ONNX, and no ONNX build of this
model exists. Measured against the Hugging Face API on 2026-08-30:

| Model | ONNX builds on Hugging Face |
| ----- | --------------------------- |
| Granite Speech 4.0 1B | 2 (`onnx-community`, `huggingworld`) |
| Granite Speech 4.1 2B | 6 (`smcleod` x3, `christopherthompson81` x2, `valoomba`) |
| **Granite Speech 5.0 470M** | **0** |

The 18 derivative repositories that do exist for 5.0 are MLX (Apple Silicon,
q4/q5/q6/q8/fp16) and CoreML. The upstream repository ships `model.safetensors`
plus `configuration_ctc_conformer.py`, `granite_encoder.py`,
`modeling_ctc_conformer.py` and `processing_ctc_conformer.py`, i.e. the
architecture arrives as remote code. `GraniteSpeech5ForCTC` / model type
`granite_speech5_ctc` is native only from `transformers >= 5.16.0`.

Per runtime:

- `local_onnx_asr.py` loads by **named** architecture. onnx-asr 0.12.0, the
  installed version, exposes 26 model types (`nemo-conformer-ctc`, `whisper`,
  `gigaam-*`, `kaldi`, `vosk`, ...) and none of them is Granite.
- `local_webgpu_asr.py` would need both an ONNX export and the architecture in
  the Transformers.js JS port. It also uses the
  `GraniteSpeechForConditionalGeneration` pipeline, which is a generative
  decoder path; a CTC encoder needs a different one.
- `local_nemotron.py` is ORT GenAI, for generative models. A CTC encoder is not
  one.

### The two ways forward

1. **Wait for a community ONNX export** (recommended). That is how Granite
   Speech 4.1 2B arrived. The integration is then the familiar shape: an
   `_OnnxModelLayout` entry, `MODEL_REPO_MAP`, `MODEL_ESTIMATED_SIZE_MB`,
   `LOCAL_MODEL_LABELS` (an English-only model would also bring back an
   English-only language rule, removed on 2026-12-08), and a benchmark run --
   with the caveat that the runner needs a CTC path.
2. **Export it here.** That means torch plus `transformers >= 5.16` as dev
   dependencies, exporting a days-old architecture with block self-attention
   and self-conditioning, and then a fourth runtime: raw `onnxruntime` plus CTC
   greedy decoding plus the 16,384-BPE tokenizer plus the log-mel feature
   extractor. The raw-graph runtime that would host it was deliberately removed
   on 2026-08-26, and `docs/granite-speech-4.1-onnx-variants.md` records what
   exporting a Granite encoder does to the WebGPU EP. Not worth it before
   option 1 has been given time.

A ModelScope mirror is moot until an ONNX export exists at all.

## Checked 2026-09-21

A pre-release documentation pass for v0.10 re-checked the standing candidates
above and a few new ones. Nothing here changes the app; it records why each
one is still not integrated.

### IBM Granite Speech 5.0 has no multilingual variant

Confirmed against IBM's own Hugging Face listing (checked 2026-09-21): the
Granite Speech 5.0 generation has exactly two model cards,
[`ibm-granite/granite-speech-5.0-470m-turboctc`](https://huggingface.co/ibm-granite/granite-speech-5.0-470m-turboctc)
(Apache-2.0, the one this app already integrates) and its `-nc` sibling
(CC-BY-NC-SA-4.0, non-commercial). Both are the same English-only 470M CTC
encoder described earlier in this document — see the
["blocked, 2026-08-30" section](#ibm-granite-speech-50-470m-turboctc---blocked-2026-08-30)
above. There is no 5.0 checkpoint trained on other languages to watch for; a
multilingual Granite Speech 5.0 would need IBM to train and release one, not
just export it to ONNX.

### Qwen3-ASR-1.7B: still no ONNX/CTranslate2 path, German is supported

[`Qwen/Qwen3-ASR-1.7B`](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) (checked
2026-09-21) is Apache-2.0 and its model card lists German among its 30
supported languages — so the language gap noted for earlier Qwen3-ASR
entries in this document is not the blocker here. The blocker is unchanged
from the 0.6B/1.7B entry above: the model card documents deployment through
`vLLM`, Docker, and the `qwen-asr` Python package only, with no official or
community ONNX or CTranslate2 export mentioned on the page. Integrating it
would still mean a new runtime family, not a drop into `onnx-asr` or the
Transformers.js pipeline. Watch, do not add.

### Mistral Voxtral: open weights exist, no ONNX export found

Mistral's open-weight Voxtral line is Voxtral Small 24B and Voxtral Mini 3B
(both Apache-2.0, released July 2025), with a Voxtral Small 24B 2507 STT
update listed August 2026 (per
[Mistral's models page](https://docs.mistral.ai/models)
and general web search, checked 2026-09-21 — this session did not fetch
Mistral's page directly, only searched it, so treat the exact version string
as approximate). Both sizes are far larger than every local model this app
ships (24B and 3B against the app's 0.5B-2B range) and no ONNX or
CTranslate2 export was found for either. A 3B model at fp16/bf16 alone would
be roughly the size of every other local model in this app combined; not
worth prototyping without a quantized ONNX export and a size/accuracy case
that beats Cohere Transcribe or Granite Speech 4.1 2B. Mistral's hosted
Voxtral **API** was evaluated separately as a remote-provider candidate; see
below.

### Newer NVIDIA Parakeet/Canary releases

[`nvidia/parakeet-unified-en-0.6b`](https://huggingface.co/nvidia/parakeet-unified-en-0.6b)
(released 2026-04-07, checked 2026-09-21) is a genuinely new NVIDIA release
since Parakeet TDT 0.6B v3 was integrated: a 600M-parameter RNN-T model that
combines offline and streaming inference in one checkpoint (minimum latency
160 ms), reporting 1.63% WER on LibriSpeech test-clean. It is **English
only** — a step back from the 25-language coverage of `parakeet-tdt-0.6b-v3`,
this app's default — and its unified streaming/offline design does not match
either of this app's existing Parakeet integration points (`onnx-asr`,
batch-only) or the true-streaming Nemotron path, so adopting it would need
new runtime work for a model that only helps English users. Not worth it
while the multilingual v3 default already covers English well. No newer
Canary release was found beyond `nvidia/canary-1b-v2`, which is already the
model this app ships.

[`moondream/parakeet-ultra`](https://huggingface.co/moondream/parakeet-ultra)
(released 2026-09-22, CC-BY-4.0) is not an NVIDIA release but a post-training
of Parakeet TDT 0.6B v3 with the same architecture, and it fits the existing
`onnx-asr` path unchanged. It was **added on 2026-09-27** as
`parakeet-tdt-0.6b-v3-ultra`, from Olicorne's ONNX export pinned to one
commit: on the development machine it measured about 30% faster than v3 on
the CPU and wrote clearly better German on the owner's dictation. The default
stays v3 until the owner decides otherwise. Figures and attribution:
[Models & Offline Setup](models.md#onnx-asr-models-parakeet-fluid-speech-pro).

### An open idea: a punctuation/true-casing companion for Granite Speech 5.0

Granite Speech 5.0's CTC decoder writes lower-case text with no punctuation
by design (see the entry above) — its transcripts read like
"mister quilter is manner". A separate restoration model could run on that
output before it reaches the clipboard.
[`1-800-BAD-CODE/punctuation_fullstop_truecase_english`](https://huggingface.co/1-800-BAD-CODE/punctuation_fullstop_truecase_english)
(checked 2026-09-21) is one candidate: Apache-2.0 licensed, a "base-sized
Transformer" (6 layers, model dimension 512 — no total parameter count is
given on the page) with separate heads for punctuation, sentence-boundary,
and true-casing, and it **does** ship an ONNX export (`PunctCapSegModelONNX`
via the `punctuators` Python package). This is recorded as an idea, not a
plan: it would be a second inference pass after every Granite Speech 5.0
transcription, needs its own dependency (`punctuators` or a hand-rolled
ONNX Runtime session) and its own download/cache entry, and nobody has
measured its added latency or English quality against this app's audio.
Worth a prototype if Granite Speech 5.0's plain-text output becomes the
limiting complaint against an otherwise very fast English model.

### Voxtral Mini 4B Realtime: a streaming open-weight model, not evaluated

Missed by the first pass of this check and added after its review:
Mistral released `mistralai/Voxtral-Mini-4B-Realtime-2602` on 2026-02-04
under Apache-2.0, built for streaming transcription with a configurable
delay ([announcement](https://mistral.ai/news/voxtral-transcribe-2/), read
2026-09-21). It is the closest open-weight counterpart to the app's one
true-streaming local model (Nemotron). At 4B parameters it is several
times Nemotron's size, no ONNX or CTranslate2 export was found, and it was
not run here, so this entry records that it exists, not how it performs.

### Why Soniox and Voxtral were not added as remote (hosted) providers

Both were considered as new **remote** engines (as opposed to the local
Voxtral weights above). Read on the
[Artificial Analysis leaderboard](https://artificialanalysis.ai/speech-to-text)
on 2026-09-21: Soniox v5 Async reads 3.8% WER at $1.66 per 1,000 minutes, and
Voxtral Small reads 2.8% WER at $4.00 per 1,000 minutes. Neither beats what
this app already offers on *both* axes at once — Azure's MAI-Transcribe-2
(2.0% WER, $1.67 per 1,000 minutes) leads on price and is more accurate than
both, and ElevenLabs Scribe v2 (2.2% WER, $3.67 per 1,000 minutes) is also
more accurate than both. Full figures and the reasoning are in
[provider-costs.md](provider-costs.md#5-hosted-candidates-not-integrated);
this is recorded here as well because it is a "candidate not integrated"
decision like the others on this page. Re-run the comparison before deciding
differently — leaderboard rank and price both move.
