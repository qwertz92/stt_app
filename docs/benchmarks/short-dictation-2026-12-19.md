# Short dictation on Ryzen 5 7600X and Intel Arc A750, 2026-12-19

These measurements cover the ten models offered in 0.18.0 and eight older models still cached locally. They answer how long two particular utterances took on this PC. One speaker per language is too little evidence to recommend a model for accuracy.

## Findings

- **Cohere 2 Nano** returned the normalized reference on both clips. In a separate [repetition test](../agents/local-models-and-downloads.md#german-repetition-comparison) it also retained all three copies of the German sentence at both pause lengths. The 2B model stopped early at the shorter gap. The March model returned a single copy at both gaps.
- **Speed depends on the clip and on whether the model is loaded.** Nano and the March model were within 0.02 s of each other on warm German calls. Loading 2B took 25.58 s in its one fresh process. Cache state, compilation and other activity affect startup. The [longer measurement](../agents/upstream-watch.md#arc-a750-retest-on-2026-12-18) used a different input and timing boundary.
- **Granite TurboCTC multilingual** completed the German clip in 0.131 s once warm, with two word edits. **Parakeet** took 0.362 s with one edit. **Whisper large-v3** matched both normalized references, but both warm means exceeded the audio duration on this CPU with boost off.

## Reading the tables

Times are seconds. Load measures preloading in a fresh process. First DE is the first German transcription alone. Warm DE and EN are the means of calls two and three for each language. Real-time factor (RTF) divides unrounded warm seconds by 10.02 s. Lower is faster. Edits count word insertions, deletions and substitutions against the published reference after Unicode NFC normalization, case folding and splitting on punctuation and whitespace. Ranges give minimum to maximum across the three calls. The German reference has 26 words and the English reference has 21.

## Available in the app

| Model | Device | Load | First DE | Warm DE | RTF DE | Edits DE | Warm EN | RTF EN | Edits EN |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Cohere 03‑2026 | WebGPU | 9.09 | 1.466 | 0.646 | 0.0644 | 0 | 0.529 | 0.0528 | 0 |
| Parakeet TDT 0.6B v3 | CPU | 1.96 | 0.383 | 0.362 | 0.0361 | 1 | 0.350 | 0.0350 | 0 |
| Granite 5 TurboCTC Multi | CPU | 1.16 | 0.143 | 0.131 | 0.0131 | 2 | 0.129 | 0.0129 | 4 |
| Fluid Speech Pro | CPU | 0.68 | 2.534 | 1.788 | 0.1784 | 0 | 1.687 | 0.1683 | 2 |
| Nemotron 3.5 0.6B | CPU | 1.80 | 3.160 | 2.809 | 0.2803 | 2 | 2.774 | 0.2768 | 4 |
| Whisper large-v3-turbo | CPU | 3.16 | 11.479 | 11.313 | 1.1290 | 0 | 11.025 | 1.1003 | 0 |
| Whisper large-v3 | CPU | 5.45 | 15.449 | 15.249 | 1.5219 | 0 | 13.536 | 1.3509 | 0 |
| Granite Speech 5.0 2B | WebGPU | 6.62 | 2.456 | 1.353 | 0.1350 | 0 | 0.833 | 0.0831 | 2 |
| Cohere 2 Nano | WebGPU | 5.29 | 1.322 | 0.660 | 0.0659 | 0 | 0.485 | 0.0484 | 0 |
| Cohere 2B | WebGPU | 25.58 | 1.959 | 1.344 | 0.1342 | 0 | 0.927 | 0.0926 | 0 |

## Older cached models, separate offline harness

| Model | Device | Load | First DE | Warm DE | RTF DE | Edits DE | Warm EN | RTF EN | Edits EN |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Whisper tiny | CPU | 0.34 | 0.504 | 0.459 | 0.0458 | 12 | 0.452 | 0.0451 | 1 |
| Whisper base | CPU | 0.43 | 0.970 | 1.250 | 0.1247 | 5 | 1.650 | 0.1647 | 1 |
| Whisper small | CPU | 0.97 | 3.427 | 3.781 | 0.3773 | 1 | 3.393 | 0.3387 | 0 |
| Whisper medium | CPU | 2.58 | 11.265 | 11.204 | 1.1182 | 0 | 9.811 | 0.9792 | 0 |
| Canary 1B v2 | CPU | 2.12 | 1.368 | 1.245 | 0.1242 | 0 | 1.039 | 0.1037 | 4 |
| Granite Speech 4.0 1B | WebGPU | 6.18 | 2.352 | 1.419 | 0.1417 | 0 | 0.910 | 0.0908 | 4 |
| Granite Speech 4.1 2B | WebGPU | 6.12 | 2.344 | 1.390 | 0.1387 | 1 | 0.820 | 0.0818 | 1 |
| Granite 5 TurboCTC EN | CPU | 1.25 | — | — | — | — | 0.136 | 0.0136 | 0 |

## Setup and inputs

- Windows 11, Ryzen 5 7600X (12 logical processors, CPU boost off), Arc A750 (driver 32.0.101.9261). No overlapping model loads. A 30-second pause followed each process. The CPU and GPU rows measure different models and backends.
- Node 26.15.0 with the app's Transformers.js 4.3.2 build and onnxruntime-node 1.29.0. Python used onnxruntime 1.32.0, onnxruntime-genai 0.20.0, onnx-asr 0.13.0, faster-whisper 1.2.1, CTranslate2 4.9.4 and PyAV 18.1.1.
- The active selection used the source application's offline batch transcribers with speech detection off and no custom vocabulary. Each fresh process loaded one local export, then alternated German and English three times. English followed the first German call. The original English-only TurboCTC ran only English. The March Cohere and Canary received explicit language codes. Other multilingual models used automatic detection where supported. The cached legacy paths used their former decoding settings outside the app.
- Two 16 kHz, mono, 16-bit PCM test clips, 160,320 samples each, from [CohereLabs' published test data](https://huggingface.co/CohereLabs/cohere-transcribe-2.0/tree/48365bd792a8542f8a833ee468c261106a9dc80d/tests/audio). The file hashes matched [samples.json](https://huggingface.co/CohereLabs/cohere-transcribe-2.0/blob/48365bd792a8542f8a833ee468c261106a9dc80d/tests/samples.json) for `de_de-1756__row_000453.wav` and `en_us-1671__row_000110.wav`. All 105 calls completed with text. The check used reference words, independent of the app's comparison against another transcript.
