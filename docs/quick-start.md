# Quick Start Guide

Get the dictation app up and running in 5 minutes.

## Prerequisites

- **Windows 11**
- **Python 3.12** — [Download here](https://www.python.org/downloads/) if not installed. During install, check "Add Python to PATH".
- **uv** (recommended) — Install with: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`

## 1. Install

Open PowerShell in the project folder:

```powershell
uv python pin 3.12
uv sync --group dev
```

<details>
<summary><b>Without uv</b> (corporate environments where uv is blocked)</summary>

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev-win.txt
```

</details>

## 2. Start the app

```powershell
uv run python main.py
```

If you installed with pip, start the app with that environment's Python:

```powershell
.\.venv\Scripts\python.exe main.py
```

A small overlay window appears in the top-right corner and a tray icon is added to the system tray.

## 3. Dictate

1. Click into any text field (Notepad, Word, browser, email, etc.).
2. Press **Ctrl+Alt+Space** to start recording.
3. Speak normally.
4. Press **Ctrl+Alt+Space** again to stop.
5. The transcribed text is inserted at the cursor position.

That's it! The overlay shows the current state:

| Overlay color | Meaning |
|---------------|---------|
| Dark gray | Idle — ready |
| Green | Listening — recording your voice |
| Blue | Processing — transcribing |
| Brown | Done — text inserted |
| Red | Error — something went wrong |

## 4. First-time model download

When the app starts for the first time it downloads the default model, `granite-5.0-470m-turboctc-multi` (~552 MB), in the background. This happens once and may take a minute or two depending on your connection. The overlay shows "Loading selected model..." during the download; a recording made before it is done is kept so you can retry it. The default model knows seven languages (English, French, German, Spanish, Portuguese, Italian, Japanese); for others pick `parakeet-tdt-0.6b-v3` (25 European languages) under Settings > Transcription.

After the first download, the model is cached locally and loads in seconds.

> **Corporate network?** If the download fails, see [Models & Offline Setup](models.md) and [SSL / proxy troubleshooting](advanced-setup.md#ssl--proxy-issues).

## 5. Settings

Access settings via: **System tray icon → Settings** (or right-click the overlay).

Common settings to adjust:

| Setting | What it does | Default |
|---------|-------------|---------|
| **Model size** | Which local model transcribes. `granite-5.0-470m-turboctc-multi` is fast and accurate in its seven languages and needs no GPU; `parakeet-tdt-0.6b-v3` covers 25 European languages; the Whisper sizes trade speed for quality. Streaming mode needs Nemotron; every other local model, Whisper included, is batch-only | `granite-5.0-470m-turboctc-multi` |
| **Engine** | `Local` (on device) or remote: `AssemblyAI`, `OpenAI`, `Groq`, `Deepgram`, `ElevenLabs`, `Azure LLM Speech`, `Fun-ASR`, `Speechmatics`, `Mistral (Voxtral)`, `Meta (Muse Voice)`, `OpenRouter`, `Soniox`, `Google Gemini`, `Custom endpoint` | `Local` |
| **Mode** | `Batch` (transcribe after stop) or `Streaming` (live; experimental except with local Nemotron) | `Batch` |
| **Recording Hotkey** | Click the field, press your desired key combo | Ctrl+Alt+Space |
| **Paste mode** | How text is inserted into the target app | Auto |
| **Enable energy-based auto-stop** | In the Audio tab, stop recording after speech followed by silence. Use **Auto-Stop Threshold** to adjust how quiet speech can be before auto-stop treats it as silence | Off |
| **Skip silence inside the recording (Whisper, Nemotron)** | In the Audio tab, let Whisper and Nemotron skip silent stretches while transcribing. Other models ignore this setting | Off for new installs. Upgrades start with the previous auto-stop choice |
| **Start tone** | Beep/chime before recording starts | Off |

Tip: In **Settings → Import Audio**, you can select an audio file first (or choose the last recording) and then start transcription explicitly.

## 6. Stop the app

Right-click the **system tray icon** → **Quit**.

## Next steps

- **Best accuracy with a GPU?** If you have a GPU and Node.js, try
  `granite-speech-5.0-2b` or `cohere-transcribe-03-2026` (ONNX/WebGPU). On a
  machine with a working GPU these are usually *both* faster and more accurate
  than the Whisper models. See [Models & Offline Setup](models.md).
- **Better Whisper quality (CPU)?** Try `large-v3-turbo` (multilingual, ~1.62 GB).
- **Find the best model for your hardware?** Run the [benchmark](advanced-setup.md#benchmarking) to compare speed (real-time factor) across models and devices.
- **Cloud transcription?** Switch Engine to `AssemblyAI`, `OpenAI`, `Groq`, `Deepgram`, `ElevenLabs`, `Azure LLM Speech`, `Fun-ASR`, `Speechmatics`, `Mistral (Voxtral)`, `Meta (Muse Voice)`, `OpenRouter`, `Soniox`, `Google Gemini` or `Custom endpoint` in Settings and enter your API key on the **Providers** tab. Azure also needs the per-resource **endpoint** (entered next to the keys); Fun-ASR (Alibaba) needs a Singapore-region DashScope key. AssemblyAI, Deepgram, Speechmatics and Soniox let you pick the region that processes your audio beside their key fields; see [Advanced Setup](advanced-setup.md#speechmatics-and-mistral-voxtral).
- **Corporate/offline setup?** See [Models & Offline Setup](models.md) or [Advanced Setup](advanced-setup.md).
- **Full documentation:** See [README.md](../README.md).
