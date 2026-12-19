# stt_app — Voice Dictation for Windows 11

Press a hotkey, speak, and the transcribed text appears at your cursor — in any application.

> **First time?** Follow the [Quick Start Guide](docs/quick-start.md) to get running in 5 minutes.

## What it does

- **Global hotkey** — press `Ctrl+Alt+Space` anywhere to start/stop dictation
- **Works offline** — transcription runs locally on your machine (no internet needed after first model download)
- **GPU-accelerated models** — optional Cohere and IBM Granite Speech 5.0 models run on your GPU (WebGPU). On the app's own test (25 German and 25 English FLEURS clips, [report](docs/benchmarks/local-model-roster-2026-11-25.md)) Whisper large-v3-turbo had the lowest error rate (2.6 % German, 3.4 % English), followed by Fluid Speech Pro (3.3 % and 3.6 %, CPU) and Granite 5.0 2B (3.5 % and 4.9 %); see [docs/models.md](docs/models.md#which-model-should-i-use) for which to pick
- **Cloud options** — use AssemblyAI, OpenAI, Groq, Deepgram, ElevenLabs, Azure LLM Speech, Fun-ASR (Alibaba), Speechmatics, Mistral (Voxtral), Meta (Muse Voice), Soniox, Google Gemini, OpenRouter (one key for about 30 speech models), or any OpenAI-compatible endpoint (a company gateway or a local speech server) when you prefer managed transcription
- **Any text field** — inserts text at the cursor in Notepad, Word, browsers, email, chat apps, etc.
- **Visual feedback** — a small overlay shows the current state (idle, listening, processing, done)
- **Streaming** — see partial results while you speak (local Nemotron streaming is supported; AssemblyAI, Deepgram, ElevenLabs and Soniox streaming are experimental)

## Requirements

- Windows 11
- Python 3.12
- [uv](https://docs.astral.sh/uv/) (recommended) — or plain pip

## Install & run

```powershell
uv python pin 3.12
uv sync --group dev
uv run python main.py
```

<details>
<summary><b>Without uv</b> (corporate environments where uv is blocked)</summary>

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements-dev-win.txt
python main.py
```

</details>

### Windows on ARM64

The x64 installer uses Windows 11's x64 emulation on ARM64. The release
check exercises installation and the packaged Node runtime on a Windows ARM64
runner. GPU inference performance on ARM64 has not been measured. To run
from source in a native ARM64 Python instead,
use `uv` (the pip route cannot skip CTranslate2): CTranslate2 has no ARM64
build, so the faster-whisper models (`large-v3` and `large-v3-turbo`) show as
`[unavailable]` and are never downloaded. The default model (Granite
TurboCTC), Parakeet, Fluid Speech Pro, Nemotron and every cloud engine need
nothing that lacks an ARM64 build. Cohere and Granite also need [Node.js](https://nodejs.org/en/download)
22 or newer. The x64 installer and portable bundle need **x64 Node.js** for
these two models, including on an ARM64 PC. The packaged app looks for x64
Node.js when both architectures are installed. A native ARM64 source checkout
can use ARM64 Node.js. Set `STT_APP_NODE_PATH` to use a specific `node.exe`.

## End-user Windows download

For end users, the recommended path is a GitHub Release asset, not the source
repo.

- `stt_app-win-x64.zip` is the portable bundle: unzip it and run
  `stt_app.exe`.
- `stt_app-win-x64-setup.exe` is the installer: run it once, then start the
  app from the Start menu.

Those artifacts only exist after a maintainer builds and publishes a release.
The source repository by itself is still the developer path.

## How to dictate

1. Click into any text field.
2. Press **Ctrl+Alt+Space** — overlay turns green ("Listening").
3. Speak normally.
4. Press **Ctrl+Alt+Space** again — text is inserted at the cursor.

## Settings

Right-click the **system tray icon** → **Settings**.

| Setting | What it does | Default |
|---------|-------------|---------|
| Model size | Which local model transcribes. `granite-5.0-470m-turboctc-multi` is fast and accurate in its seven languages and needs no GPU; Parakeet covers 25 European languages; the Whisper sizes trade speed for quality. Streaming mode needs Nemotron; every other local model, Whisper included, is batch-only | `granite-5.0-470m-turboctc-multi` |
| Engine | Local (on device) or remote: AssemblyAI, OpenAI, Groq, Deepgram, ElevenLabs, Azure LLM Speech, Fun-ASR, Speechmatics, Mistral (Voxtral), Meta (Muse Voice), OpenRouter, Soniox, Google Gemini, Custom endpoint (OpenAI-compatible) | Local |
| Mode | Batch (after stop) or Streaming (live; experimental except local Nemotron) | Batch |
| Recording Hotkey | Click and press your preferred key combination | Ctrl+Alt+Space |
| Paste mode | How text is inserted (Auto, WM_PASTE, SendInput) | Auto |
| Never download models | Use only models already on disk; cloud engines and the update check still go online | Off |

In **Transcription → Personal Corrections → Edit rules**, enter one word or
phrase per row. For example, enter `Splonk` under **Find**, choose **Replace**
and type `Splunk` under **Replace with**. Choose **Remove** to omit a phrase.
**Remove äh and ähm** adds four rules including `Äh` and `Ähm`, keeping any
existing rules for those words. **Delete rule** stops applying that rule.
Click **OK**, then **Save** in Settings.

Rules match whole words or phrases with exact capitalization. They run locally
on new batch dictations, audio imports and History retranscriptions. Streaming
and previous History entries stay unchanged. If all words are removed, the app
inserts nothing. File imports explain why no new History entry was created.

Type `ähm` without spaces. The editor trims leading and trailing spaces and keeps spaces inside phrases. Removing `ähm` changes `Ich fahre ähm nach Wien.` to `Ich fahre nach Wien.` Other spacing in the transcript is left alone.

A quiet microphone can still pick up speech. When the silence gate skips a completed recording with a signal, **Settings → Import Audio → Use last recording** can transcribe it until the next stop. The app keeps that audio outside the archive limit as `kept_*.wav`. With archiving off it saves the copy locally before the next recording replaces it. Use **Import Audio → Open recordings folder** to find those files. They use disk space until you remove them.

At startup, **Unfinished recordings** can include interrupted dictations, failed transcriptions, recovery after a storage problem and clips that older versions saved for recovery. New intentional silence skips normally stay out of this list.
Use **Show in folder** to listen first. With one recording, **Discard recording...**
works immediately and asks for confirmation. With several, select the rows
to discard. Only the recovery copies are deleted. **Keep without asking again**
moves all remaining files to the displayed recordings folder. **Ask again next
start** leaves them where they are. Transcribing sends the text to History
and leaves insertion to you.

If a background result cannot be saved to History and was never meant to
be inserted, an **Unsaved transcript** window lets you copy it. Save the
text elsewhere before closing this window.

Use **Search transcripts** in either History view to find a word or phrase
anywhere in stored text. Clearing the search restores the normal list.

In History and Benchmark, drag a column edge to resize it or drag a heading to move the column. Right-click a heading or focus the table and press **Ctrl+Shift+F10** for **Automatic width** and **Reset columns**. Each table remembers its layout. The text preview uses spare width until you set its width yourself.

**Benchmark** shows the last 20 runs saved by the app. A separate command-line or offline model comparison writes its own report and does not add rows here.

## Model recommendations

There are five local families. **GPU-accelerated ONNX models** (Cohere, IBM
Granite) run on the GPU via WebGPU, need Node.js, and are batch-only.
**onnx-asr models** (Parakeet, Fluid Speech Pro) are pure Python, CPU
only, and need neither a GPU nor Node.js; Parakeet is the fastest local
model here that transcribed the benchmark recording correctly, and Fluid
Speech Pro measured German 3.3 % and English 3.6 % against its 6.5 % and
4.9 % at about three times the processing time (2026-11-25 test,
`docs/models.md`).
**Granite Speech 5.0 470M TurboCTC** runs on ONNX Runtime on the CPU with no
Node.js either; it is the fastest local model (RTF 0.023 on a Ryzen 5 7600X)
and the smallest non-Whisper download, and it writes punctuated text in seven
languages (English, French, German, Spanish, Portuguese, Italian, Japanese),
detecting the language itself.
**Nemotron 3.5** is the only local model that streams. **Whisper models**
(CTranslate2) need no extra setup and run on the CPU, in Batch mode only: their
rolling-window streaming was removed on 2026-12-07 because its live text had up
to six times the word errors of their batch mode.

| Use case | Recommended model | Runtime | Size |
|----------|-------------------|---------|------|
| Best accuracy without a GPU, German + English | `fluid-speech-pro` | onnx-asr int8 | ~801 MB |
| High accuracy, punctuated text, on a GPU | `granite-speech-5.0-2b` | ONNX/WebGPU q4 | ~1.73 GB |
| High accuracy on a GPU | `cohere-transcribe-03-2026` | ONNX/WebGPU q4 | ~2.13 GB |
| Small download with Auto language | `cohere-transcribe-2.0-nano` | ONNX/WebGPU q4 | ~0.55 GB |
| Cohere 2 with Auto language | `cohere-transcribe-2.0` | ONNX/WebGPU q4 | ~2.29 GB |
| 25 European languages, no GPU or Node.js | `parakeet-tdt-0.6b-v3` | onnx-asr int8 | ~670 MB |
| Lowest-latency live streaming | `nemotron-3.5-asr-streaming-0.6b-int4` | ORT GenAI int4 | ~793 MB |
| Whisper, multilingual, fast for its quality | `large-v3-turbo` | CTranslate2 | ~1.62 GB |
| Zero-setup default: accurate, fast, seven languages, punctuated, no GPU or Node.js | `granite-5.0-470m-turboctc-multi` (default) | ONNX Runtime int8 CTC | ~552 MB |

The default is `granite-5.0-470m-turboctc-multi`: it needs no GPU and no
Node.js, and on 25 German and 25 English FLEURS clips (2026-11-25, about 500
words per language, so differences under 1 point are noise) it measured 4.27 %
and 4.14 % word error rate at a real-time factor of 0.023, against 6.50 % and
4.89 % at 0.085 for `parakeet-tdt-0.6b-v3`, from a 552 MB download against
670 MB. The price is language coverage: it detects English, French, German,
Spanish, Portuguese, Italian and Japanese by itself, while Parakeet v3
transcribes 25 European languages (the list is in the model card), so pick
Parakeet in Settings for any other language. Neither can do live streaming
(batch only), so switch to `nemotron-3.5-asr-streaming-0.6b-int4` for that. An existing install keeps the model it has selected. For maximum accuracy with a GPU and Node.js, prefer
`granite-speech-5.0-2b` or `cohere-transcribe-03-2026`, and for the CPU
`fluid-speech-pro`. Then run the
[benchmark](docs/advanced-setup.md#benchmarking) to find the best model for
*your* hardware. See [Models & Offline Setup](docs/models.md) for details. On
first use, the selected model downloads automatically; after that it loads from
cache.

## Offline / corporate networks

If the app cannot reach HuggingFace Hub (firewall, air-gapped machine), download models in advance:

```powershell
uv run python scripts/download_model.py --model large-v3-turbo
```

Then transfer the files and enable **Never download models** in Settings. Full instructions: [Models & Offline Setup](docs/models.md).

## Stop the app

Right-click the **system tray icon** → **Quit**.

## Documentation

| Document | For whom | Content |
|----------|----------|---------|
| [Agent & Contributor Guide](AGENTS.md) | Agents / contributors | [Architecture and module map](docs/agents/architecture.md), design decisions, and coding/commit rules — the cross-agent source of truth. `CLAUDE.md` bridges Claude Code to it; history lives in the [learning log](docs/learning-log.md). |
| [Quick Start](docs/quick-start.md) | New users | 5-minute setup guide |
| [Models & Offline Setup](docs/models.md) | All users | Model choices, download, offline/corporate setup |
| [Advanced Setup](docs/advanced-setup.md) | IT / DevOps | Corporate deployment, wheelhouse, PyInstaller, SSL/proxy, benchmarking |
| [Local Benchmark Results](docs/benchmarks/README.md) | Users / maintainers | Measured local transcription results for specific hardware |
| [Windows Distribution](docs/windows-distribution.md) | Maintainers | Recommended release path for end-user Windows builds |
| [Provider Costs](docs/provider-costs.md) | Product / Ops | Cost comparison across providers and models used by this app |
| [Azure LLM Speech Setup](docs/azure-llm-speech.md) | All users | How to configure the Azure LLM Speech (MAI-Transcribe) engine: endpoint + key |
| [Streaming Mode](docs/streaming-mode.md) | Developers | Streaming architecture and tradeoffs |
| [Local ONNX Runtime Guide](docs/local-onnx-runtime.md) | Developers | How the GPU/ONNX local models run (WebGPU, DirectML, CPU, memory) |
| [How q4 Conversion Works](docs/local-onnx-q4-conversion.md) | Curious users | What q4 means, q4 vs int4, why 1B/2B local model downloads are ~2 GB |
| [Granite 4.1 ONNX Variants](docs/granite-speech-4.1-onnx-variants.md) | Developers | Why only the base 4.1 2B is shipped, and why Plus and NAR were retired |
| [Parakeet Evaluation](docs/parakeet-evaluation.md) | Developers | Decision record: why the NVIDIA NeMo runtime is not used (the model itself ships via onnx-asr) |
| [Cohere Transcribe Evaluation](docs/cohere-transcribe-evaluation.md) | Developers | Notes on the Cohere Transcribe local model |
| [FLEURS & Fun-ASR Evaluation](docs/funasr-and-fleurs-evaluation.md) | Developers | Background on the FLEURS benchmark and the Alibaba Fun-ASR engine |

## Troubleshooting

| Problem | Solution |
|---------|----------|
| Model download fails on corporate network | See [Offline setup](docs/models.md#offline-download) |
| SSL: CERTIFICATE_VERIFY_FAILED | Corporate proxy (Zscaler) issue — see [SSL troubleshooting](docs/advanced-setup.md#ssl--proxy-issues) |
| Hotkey does not work | Another program is holding it. The app falls back to `Ctrl+Win+F9` (then `Ctrl+Win+F8`, `Ctrl+Win+F7`, `Ctrl+Win+F6`), says so in the overlay, and takes your own combination back automatically once it is free. Your setting is never overwritten. |
| Text not inserted | Check paste mode in Settings. If it fails, transcript is copied to clipboard automatically. |
| No module named 'requests' | Run `uv sync --group dev` and restart. |

## Run tests

On Windows the local launcher runs native Qt tests on a separate desktop so they can open windows while you work. Choose a focused profile, a test file or the entire suite.

```powershell
uv run python scripts/run_tests.py --profile corrections
uv run python scripts/run_tests.py --profile recordings --profile tables
uv run python scripts/run_tests.py --profile overlay
uv run python scripts/run_tests.py -- tests/test_table_columns.py
uv run python scripts/run_tests.py -- tests
```

Profiles help during development. CI and release checks still run the full suite. Real clipboard and input checks need an interactive desktop. See [testing](docs/agents/testing.md) for limitations and the timeout option.

## What's supported

| Feature | Status |
|---------|--------|
| Local batch transcription (faster-whisper, CPU) | Stable |
| Local GPU transcription (Cohere / IBM Granite ONNX via WebGPU) | Stable |
| Local cache-aware streaming (Nemotron 3.5) | Supported, not experimental: same word error rate as its batch mode (11 clips, CPU, 2026-11-24) |
| AssemblyAI cloud transcription (batch) | Stable |
| AssemblyAI streaming | Experimental |
| OpenAI cloud transcription (batch) | Stable |
| Groq cloud transcription (batch) | Stable |
| Deepgram cloud transcription (batch) | Stable |
| Deepgram streaming | Experimental |
| ElevenLabs cloud transcription (batch) | Stable |
| ElevenLabs streaming (Scribe v3 Live) | Experimental, not yet verified against the live service |
| Azure LLM Speech / MAI-Transcribe-2.5 (batch) | New model, not yet verified against the live service |
| Fun-ASR / Alibaba (batch) | Stable |
| Speechmatics (batch; EU, US or Australian region) | New, not yet verified against the live service |
| Mistral Voxtral Mini / Small Transcribe 3 (batch) | New, not yet verified against the live service |
| Meta Muse Voice Transcribe (batch) | New, not yet verified against the live service |
| OpenRouter transcription models (batch) | New, not yet verified against the live service |
| Soniox stt-async-v6 (batch; US, EU, Japan or India region) | New, not yet verified against the live service |
| Soniox streaming (stt-rt-v6) | Experimental, not yet verified against the live service |
| Google Gemini Transcribe 1 (batch) | Documented drop-in successor; live free-tier test covered Gemini 3.5 Transcribe (2026-12-08) |
| Custom OpenAI-compatible endpoint (batch) | Stable (not verified against every server) |

## License

No license file or package license metadata has been declared yet. Contact the
repository owner before copying, redistributing, or reusing the project.
