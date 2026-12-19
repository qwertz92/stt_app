# Advanced Setup

This guide covers corporate deployment, SSL/proxy troubleshooting, packaging, and benchmarking. For basic setup, see the [Quick Start](quick-start.md).

---

## Corporate deployment (Windows)

The app requires **native Windows** (not Linux/WSL) because it uses Win32 APIs for hotkey registration, clipboard access, and text insertion.

### Without uv

If `uv.exe` is blocked by Group Policy or AppLocker, use standard Python + pip:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev-win.txt
python main.py
```

### Offline package installation (wheelhouse)

A "wheelhouse" is a folder containing pre-downloaded Python packages (`.whl` files). This lets you install everything without internet access on the target machine.

**Why?** In air-gapped or heavily restricted corporate networks, `pip install` cannot reach PyPI. A wheelhouse bundles all needed packages for offline installation.

#### Step 1: Build the wheelhouse (on a machine with internet)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip download -r requirements-dev-win.txt -d wheelhouse
```

This downloads all packages (including compiled binaries like `pywin32`, `ctranslate2`, `numpy`) as `.whl` files into the `wheelhouse/` folder.

#### Step 2: Transfer

Copy these to the target machine:

- The `wheelhouse/` folder
- The project source code
- `requirements-dev-win.txt`

Use ZIP archive, USB drive, or internal file share.

#### Step 3: Install on target (no internet)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --no-index --find-links .\wheelhouse -r requirements-dev-win.txt
python main.py
```

### Using an internal package index

If your organization has an Artifactory/Nexus/DevPI server:

```powershell
python -m pip install --index-url https://your-artifactory.corp/pypi/simple -r requirements-dev-win.txt
```

### Recommended rollout

1. Build and version an internal wheelhouse.
2. Standardize on Python 3.12 + venv + offline install.
3. Include the smoke test as a verification step: `python scripts/smoke_test.py`.

---

## First remote transcription is slower

The first remote transcription after app startup can be slower even when later
requests to the same provider are fast. Typical one-time costs are:

- lazy Python SDK import and provider-client construction,
- first keyring/Credential Manager access,
- DNS lookup, TCP connection, TLS negotiation, and proxy authentication,
- Zscaler or another corporate inspection proxy establishing and caching the
  first inspected TLS route.

The app does not probe unrelated providers before sending a Groq request.
Groq's cached transcriber now also reuses one SDK/HTTP client, so later requests
can reuse its connection pool instead of creating a new client each time.

Diagnostics include a line like:

```text
transcription_timing engine=groq model=whisper-large-v3-turbo init_ms=8 load_ms=n/a transcribe_ms=920 total_ms=928 audio_bytes=123456 outcome=success
```

Compare the first and later calls. A large `init_ms` points to local app/keyring
setup. A large `transcribe_ms` with fast later calls points to network,
TLS/proxy/Zscaler warmup, upload, or provider latency. `load_ms` is the
Cohere/Granite model load a transcription had to run first (0 when the model
was already loaded, `n/a` for every other engine, whose load cannot be told
apart and stays in `transcribe_ms`).

---

## Packaging as EXE / Installer

The project includes a PyInstaller spec file `stt_app.spec` and a release build
script `scripts/build_windows_release.ps1`.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_windows_release.ps1
```

To wrap that portable bundle in a Windows installer, use:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_windows_installer.ps1
```

Notes:

- The current recommended artifact is a **PyInstaller `onedir` bundle** for
  end-user releases.
- The installer is built with **Inno Setup** on top of that same `onedir`
  bundle. It does not create a second packaging path.
- The resulting EXE should be code-signed for corporate environments (unsigned binaries may be blocked by EDR/antivirus).
- Some EDR solutions may block `SendInput` (used for text insertion). This requires a policy exception for the signed application.
- The spec does not bundle model files — the user still needs to download models separately.
- The repository also contains `.github/workflows/windows-release.yml` for
  reproducible Windows release builds in GitHub Actions.
- See `docs/windows-distribution.md` for the recommended release path.

---

## SSL / proxy issues

### Symptom

```
SSL: CERTIFICATE_VERIFY_FAILED
certificate verify failed: unable to get local issuer certificate
```

This happens when a corporate proxy (Zscaler, BlueCoat, Forcepoint) intercepts HTTPS and replaces the SSL certificate with its own. Python does not trust the proxy's certificate.

**Affected features:**

- Model download from HuggingFace Hub
- All remote transcription providers (AssemblyAI, OpenAI, Groq, Deepgram, ElevenLabs)
- Connection tests in the Settings dialog

The app detects SSL errors and shows actionable instructions. The fix below applies to all HTTPS connections (model downloads AND remote providers).

### Automatic fix (truststore)

The app includes the `truststore` package, which makes Python use the **operating system's certificate store** automatically. On Windows, this means every CA that Windows trusts is also trusted by Python — including corporate proxy CAs that your IT department installed.

**This works out of the box.** If you still see SSL errors after installing the latest version, it means:

1. The proxy CA is **not** in the Windows certificate store, or
2. `truststore` could not be installed (e.g. blocked network).

In either case, try the manual fixes below.

> **Note:** The app also automatically synchronizes `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` environment variables. If you only set one, the other is populated automatically.

### Fix 1: Combined CA bundle

If the automatic fix doesn't work, create a combined CA bundle manually.

> **Important:** You must set **both** `SSL_CERT_FILE` **and** `REQUESTS_CA_BUNDLE` to the same combined bundle file (or set only one — the app synchronizes them). Different libraries read different variables:
>
> | Provider     | HTTP library   | Reads env var              |
> |-------------|----------------|----------------------------|
> | Groq        | `httpx`        | `SSL_CERT_FILE`*           |
> | OpenAI      | `urllib`        | `SSL_CERT_FILE`            |
> | Deepgram    | `urllib`        | `SSL_CERT_FILE`            |
> | ElevenLabs  | `urllib`        | `SSL_CERT_FILE`            |
> | AssemblyAI  | `requests`     | `REQUESTS_CA_BUNDLE`       |
> | HuggingFace | `requests`     | `REQUESTS_CA_BUNDLE`       |
>
> \* The app passes the bundle explicitly to `httpx` after reading `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE`.

You need a PEM file that contains **both** the standard root CAs and your corporate proxy CA. This ensures all HTTPS connections work — not just those to your proxy, but to all servers.

**Step 1 — Get the corporate root CA certificate**

Ask IT for the corporate root CA certificate. Common file types:

- `.pem` — ready to use (PEM format, starts with `-----BEGIN CERTIFICATE-----`)
- `.crt` — usually PEM format, check the first line
- `.cer` — may be PEM or DER (binary). If it starts with `-----BEGIN`, it's PEM.

If you have a `.cer` file in DER (binary) format, convert it to PEM first:

```powershell
certutil -encode corporate-ca.cer corporate-ca.pem
```

**Step 2 — Create a combined CA bundle**

```powershell
# Find certifi's built-in CA bundle:
python -c "import certifi; print(certifi.where())"
# Output example: C:\Users\you\.venv\Lib\site-packages\certifi\cacert.pem

# Create a combined bundle (copy default CAs + append your corporate CA):
Copy-Item (python -c "import certifi; print(certifi.where())") .\combined-ca-bundle.pem
Get-Content "C:\path\to\corporate-ca.pem" | Add-Content .\combined-ca-bundle.pem
```

**Step 3 — Set environment variables**

For the current session:

```powershell
$env:REQUESTS_CA_BUNDLE = "C:\path\to\combined-ca-bundle.pem"
$env:SSL_CERT_FILE      = "C:\path\to\combined-ca-bundle.pem"
python main.py
```

To make permanent (survives restarts):

```powershell
$bundlePath = (Resolve-Path ".\combined-ca-bundle.pem").Path
[System.Environment]::SetEnvironmentVariable("REQUESTS_CA_BUNDLE", $bundlePath, "User")
[System.Environment]::SetEnvironmentVariable("SSL_CERT_FILE", $bundlePath, "User")
```

After setting permanent variables, restart your terminal. All Python HTTPS connections will use the combined bundle automatically.

### Fix 2: Export CA from browser

If you don't have the certificate file from IT:

1. Open any HTTPS site (e.g. `https://huggingface.co`) in Chrome/Edge.
2. Click the lock icon → "Connection is secure" → "Certificate".
3. Go to **Certification Path** → select the **root** certificate (top of the chain, typically named after your proxy, e.g. "Zscaler Root CA").
4. Click "View Certificate" → "Details" → "Copy to File..." → choose **Base-64 encoded X.509 (.CER)**.
5. Then follow Fix 1 starting from Step 2.

### Fix 3: Inject CA into certifi directly

This modifies certifi's built-in bundle. Simpler but less portable — the change is lost when certifi is upgraded.

```powershell
# Find certifi's CA bundle:
python -c "import certifi; print(certifi.where())"

# Append corporate CA (make a backup first!):
Copy-Item (python -c "import certifi; print(certifi.where())") certifi-backup.pem
Get-Content "C:\path\to\corporate-ca.pem" | Add-Content (python -c "import certifi; print(certifi.where())")
```

### Fix 4: Use local engine only

If SSL issues only affect remote providers and you've already downloaded the model, switch to the local engine in Settings and enable **Never download models**. Local transcription does not need any network access after the initial model download.

To download models on a machine without proxy issues:

```powershell
python scripts/download_model.py --model large-v3-turbo
```

Then transfer the files. See [Models & Offline Setup](models.md#offline-download).

### Fix 5: Install truststore manually

If `truststore` was not included in your wheelhouse, install it manually:

```powershell
python -m pip install truststore
```

This is the same package the app uses internally. Once installed, restart the app and SSL should work automatically.

## Category block (Hugging Face fully blocked, not an SSL error)

Some proxies do not just intercept TLS — they **deny the whole Hugging Face
domain** under a content category such as *"Generative AI and ML Applications"*.
The symptom is different from an SSL error: requests to `huggingface.co`,
`hf.co` and the LFS CDN `cas-bridge.xethub.hf.co` are redirected (HTTP 307) to a
corporate "you have been redirected / access denied" page, and the app reports
something like *"An error while trying to locate the files on the Hub … check
your internet connection"* — because no bytes ever arrive. Setting a CA bundle
does **not** help here; the connection is refused before TLS matters.

**Automatic fallback: ModelScope.** When a Hugging Face download fails for any
reason, the app and `scripts/download_model.py` automatically retry against
ModelScope (a model hub operated by Alibaba):
[modelscope.cn](https://www.modelscope.cn), then
[modelscope.ai](https://www.modelscope.ai), for every model.
Both serve the large weights from their own CDN instead of redirecting back to
Hugging Face, so they are typically reached even when the Hugging Face category
is blocked; a proxy may treat the two domains differently, so allow both if you
ask IT. No
configuration is required. To disable the fallback, set
`STT_APP_DISABLE_MODELSCOPE=1`; to ask one host only (a company mirror), set
`STT_APP_MODELSCOPE_ENDPOINT=https://<host>`. A model downloaded at a fixed
commit is accepted from ModelScope only when every file's SHA-256 matches the
app's own table ([Models → Automatic ModelScope fallback](models.md#automatic-modelscope-fallback)).
The model guide lists the latest checked mirror copies. If none matches, use a
machine that can reach Hugging Face to download an offline copy.

**If ModelScope is *also* blocked.** ModelScope worked in our environment, but
another proxy may block both domains. Other public sources that host the same weights
and are often in a different category than Hugging Face (verify what your proxy
actually allows — `curl -I <url>` should return a normal `200`/`302`, not a
`307` to a corporate block page):

- **gitee.com** — a Chinese Git host that serves LFS from its own domain; some
  models are mirrored there and can be `git clone`d.
- **Kaggle Models / Datasets** (`kaggle.com`) — hosts many model mirrors behind
  a free login.
- **GitHub** (`github.com`, `raw.githubusercontent.com`,
  `objects.githubusercontent.com`) — if a community member mirrors the ONNX
  files in a repo/release, they can be fetched with `git`/`git lfs`.
- **PyPI / npm / jsDelivr** — reachable for anything published as a package.

Download on any reachable machine, then transfer the files (see
[Models & Offline Setup → Offline download](models.md#offline-download)). As a
last resort, give the exact blocked URLs to IT and ask for a category
exception — the same self-service "I understand the risk" unblock that some
proxies show for individual links can be enough.

> **Deterministic vs. agent-driven.** All of the above is scripted and needs no
> LLM: `scripts/download_model.py` (with the automatic ModelScope fallback) and
> `scripts/setup_node_windows.py` run stand-alone. This matters where AI
> assistants are disallowed. An assistant is only a convenience for *discovering*
> which hosts a given proxy allows; the actual download and setup stay
> deterministic and reproducible.

---

## Node.js for the GPU/ONNX models (no-admin install)

The Cohere and IBM Granite Speech (WebGPU) models run through a small Node.js
helper, so the machine that runs the app (native Windows — **not** WSL) needs a
Node.js runtime. Nemotron and the faster-whisper models do **not** need Node.js.

On locked-down machines the normal installers fail:

- the machine-wide MSI is blocked by policy
  (`winget install OpenJS.NodeJS.LTS` → exit code **1625**,
  *"Installation prevented by organization policies"*), and
- PowerShell may run in **ConstrainedLanguage** mode, which blocks the .NET
  calls normally used to set environment variables (use the native `setx`
  instead).

**No-admin fix — portable Node.js.** Install the portable ZIP (no admin) and
point the app at it via `STT_APP_NODE_PATH`. A helper script automates this:

```powershell
:: run with the Windows Python interpreter, not WSL
python scripts\setup_node_windows.py
```

It downloads the portable Node.js ZIP (nodejs.org, with an automatic
npmmirror.com fallback), extracts it to `%USERPROFILE%\programs\`, and sets
`STT_APP_NODE_PATH` with `setx`. Options: `--version`, `--target-dir`,
`--check` (report current state), `--force`.

Manual equivalent, if you prefer:

```powershell
:: 1. download+extract node-v<ver>-win-x64.zip from https://nodejs.org/dist/
:: 2. point the app at it (no admin, works under ConstrainedLanguage):
setx STT_APP_NODE_PATH "C:\Users\<you>\programs\node-v24.21.0-win-x64\node.exe"
```

Then **restart the app**. Running from a git checkout, it installs the
JavaScript packages itself before the first GPU/ONNX model starts, and after a
`git pull` that changed `package-lock.json` it updates them by itself the same
way -- there is no npm command to run. npm ships next to `node.exe` and is
located from `STT_APP_NODE_PATH`, so this works even when Node is not on
`PATH`. The update installs into a separate folder (`.node_modules_update`)
and replaces `node_modules` only once the new packages load; if it fails (for
example a proxy blocks the npm registry), the models keep running on the
previous packages, a tray notification says what failed and when the app
tries again. When npm itself failed, that is the first start after 24 hours
for the same `package-lock.json`, or at once after a `git pull` that changes
it; a cause on this PC (npm not found, the folder held open by an editor or
a virus scanner) is tried again at the next start. To try again at once
after fixing npm's setup (a proxy, `.npmrc`), delete
`%APPDATA%\stt_app\node_packages_update.json` and restart the app. The
installed app bundles its packages and never runs npm.

**npm behind a TLS-intercepting proxy.** Node/npm ship their own CA list and
ignore the Windows certificate store, so behind Zscaler `npm install` fails with
`UNABLE_TO_GET_ISSUER_CERT_LOCALLY` (pip works because Python trusts the OS
store). `setup_node_windows.py` handles this automatically: it exports the
Windows ROOT/CA certificates to `corporate-ca-bundle.pem` and sets
`NODE_EXTRA_CA_CERTS`. To do it manually, or if the package install still
fails (the tray notification or the log line `node_modules_update_failed`
names npm's error code):

```powershell
:: export the OS trust store and point Node at it (no admin)
python -c "import os,ssl;open(os.path.expandvars(r'%USERPROFILE%\programs\corporate-ca-bundle.pem'),'w').write(''.join(ssl.DER_cert_to_PEM_cert(c) for s in ('ROOT','CA') for c,e,t in ssl.enum_certificates(s) if e=='x509_asn'))"
setx NODE_EXTRA_CA_CERTS "%USERPROFILE%\programs\corporate-ca-bundle.pem"
```

The **Nemotron** model instead needs the Python package `onnxruntime-genai`
(Windows-only). If a benchmark/transcription reports *"Nemotron requires ONNX
Runtime GenAI …"*, install it into the app's Python and restart:

```powershell
python -m pip install --user onnxruntime-genai==0.14.1
```

---

## ENOENT / "No such file or directory" errors

### Symptom

```
Unexpected transcription error: [Errno 2] No such file or directory
AssemblyAI transcription failed: [Errno 2] No such file or directory
```

This is **not always an SSL issue**. In corporate environments, this often means one of these paths is invalid:

1. The selected input audio file does not exist anymore.
2. `TEMP` / `TMP` points to a folder that does not exist or is blocked.
3. Keyring/Credential Manager backend is unavailable when reading API keys.

### What the app does now

- Remote providers write temporary WAV files into the app-owned folder under `%APPDATA%\stt_app\temp`.
- Missing-file errors now produce provider-specific diagnostics (instead of generic unexpected failures).
- API key storage supports optional insecure fallback when keyring is blocked.

### Fix checklist (Windows)

```powershell
echo $env:TEMP
echo $env:TMP
Test-Path $env:TEMP
Test-Path $env:TMP
```

If any path is invalid, set a valid temp folder:

```powershell
$temp = "$env:USERPROFILE\AppData\Local\Temp"
[System.Environment]::SetEnvironmentVariable("TEMP", $temp, "User")
[System.Environment]::SetEnvironmentVariable("TMP",  $temp, "User")
```

Restart terminal and app after changes.

---

## Custom endpoint (OpenAI-compatible)

The **Custom endpoint** engine sends dictations to any server that speaks the
OpenAI REST API: a company gateway (for example LiteLLM or vLLM), a local
speech server (speaches, faster-whisper-server, LocalAI) or a hosted
OpenAI-compatible provider. It is batch-only.

1. Settings -> **Providers**, group *Custom endpoint*: enter the **Base URL**, for
   example `https://llm-gateway.example.com/v1` or `http://localhost:8000/v1`.
   It is used as given; nothing is appended, so include the `/v1` (or
   whatever prefix the server uses). A pasted request URL ending in
   `/audio/transcriptions`, `/chat/completions` or `/models` is cut back
   to its base. The endpoint may redirect the model list within its own
   server; an upload that is redirected, or any redirect to another
   server, fails with the target named, so the key is never sent there.
2. Enter the key in the group's **API Key** row. A server without
   authentication accepts any placeholder, such as `none`.
3. Pick the **API Style**:
   - *OpenAI transcription API* sends `POST {base}/audio/transcriptions`
     with the WAV, the model, the language (unless Auto) and the custom
     vocabulary as `prompt`. Use it for speech models (Whisper and alike).
   - *Chat completions with audio input* sends `POST {base}/chat/completions`
     with the WAV as an `input_audio` part and an instruction to transcribe
     verbatim. Use it when the gateway routes audio only to a multimodal LLM.
     It takes WAV and MP3 audio only.
     The app asks for `reasoning_effort: "low"`, which cut the latency of a
     reasoning model to a third in one measurement, and drops it for good
     when the server rejects it.
4. Settings -> **Transcription**: select *Custom endpoint*, then type the
   model id or press **Refresh**, which lists what the endpoint offers
   (`GET {base}/models`) and fills the Model box. Save keeps the list, so it
   is offered again after a restart.

**Key command.** When the endpoint needs a short-lived token, enter a command
that prints it, for example `my-token-helper --print` or, from Windows into
WSL, `wsl.exe -e bash -lc 'my-token-helper --print'`. It runs without a shell
and without a console window whenever a request needs a key; the last line it
prints is sent as the Bearer token and reused for 5 minutes. An HTTP 401
re-runs it once. The command overrides a stored key. A command that fails,
prints nothing or takes longer than 30 seconds fails the dictation with its
exit code and the last line of its error output; the token itself is never
logged or shown.

Quoting follows what you would type in a Windows console, with one addition:
`"..."` groups words anywhere (`--query "a b"`, `--opt="a b"`), `'...'` groups
a word that starts with it (`bash -lc 'echo x'`), a backslash is never an
escape (so `C:\tools\helper.exe` and `"C:\Program Files\x\helper.exe"` work),
and an apostrophe inside a word, as in `C:\Users\O'Brien\helper.exe`, is an
ordinary character. A literal double quote cannot be written; put such a
command into a script and run the script. An unclosed quote is reported.

PowerShell is the one exception, because `'...'` is its own string syntax:
after `-Command` of `powershell` or `pwsh` the single quotes are passed on
untouched, for example `powershell -NoProfile -Command Get-Content 'C:\My
Folder\token.txt'` or `pwsh -Command & 'C:\My Folder\get token.ps1'`. Before
`-Command` they are removed as usual (`powershell -File 'C:\My
Folder\get token.ps1'` runs that file).

The program is looked up like a console does, so `az`, `gcloud` or `npm`
(which are `.cmd` files on Windows) work without their extension. A `.cmd` or
`.bat` file is run by cmd.exe, which reads `&`, `|`, `<`, `>`, `^`, `%` and
`"` in an argument as commands or variables; such an argument is refused with
a message (put it into the script instead) rather than run as something else.

**Limits.** A recording longer than 10 minutes (transcription API) or
5 minutes (chat style, whose request carries the audio base64-encoded) is
sent in parts cut at pauses. These part sizes (at most 25 MB or 15 MB per
request) are fixed. If a gateway or a proxy in front of it has a lower request
size limit it answers HTTP 413 ("Request Entity Too Large"); the message then
names the sizes, and the fix is to raise the limit there or to dictate shorter
recordings. The chat style's requests are the smaller ones (15 MB of audio,
about 20 MB base64-encoded, against 25 MB), so switching to it can help when
the limit lies in between; switching from it to the transcription API style
cannot. The chat style takes WAV and MP3 audio only: a recording in another
format (an imported M4A or FLAC, for example) is refused with a message that
points to the transcription API style, which sends the file unchanged. A chat
reply that the model's output limit cut off is an error, not a shorter
transcript.

**Proxies.** Requests use the proxy from the `HTTP_PROXY`, `HTTPS_PROXY` and
`NO_PROXY` environment variables. Where none of them is set, Windows' own
proxy setting (Settings -> Network -> Proxy, a manual proxy address) is used.
A proxy configuration script (PAC file) is not supported: set the variables
instead. A TLS-inspecting proxy's CA certificate is normally taken from the
Windows certificate store; if it is not there, see
[SSL / proxy issues](#ssl--proxy-issues) for `SSL_CERT_FILE`.

**Caveat.** A transcript written by a general LLM in the chat style is less
deterministic than one from a speech model: it may paraphrase, drop filler
words or fix grammar. Prefer the transcription API when the endpoint offers a
speech model.

## Speechmatics and Mistral (Voxtral)

Both are batch-only cloud engines: the recording is sent after you stop
speaking. Neither has been verified against the live service by the app's
own code yet (no keys were available while building it); report a failing
request with the message the overlay shows.

**Speechmatics**

1. Create a key in the Speechmatics portal and enter it in the
   **Speechmatics** row on Settings -> **Providers**.
2. Pick the region in the picker beside the key field of that row: EU region
   (default), US region or Australia region.
3. On **Transcription**, set Engine to `Speechmatics` and pick the model:
   - `melia-1` (default) is the one that works with Language `Auto`: it
     detects the language itself, and a chosen language is sent as a hint.
     It runs in the EU and US regions only and ignores the custom
     vocabulary (Speechmatics offers no custom dictionary for it yet).
   - `enhanced` (highest accuracy) and `standard` need a chosen language;
     Auto is not offered for them. Both use the custom vocabulary.
4. Press **Test** in the Speechmatics row; it asks the region you
   picked.

A job is uploaded, polled once a second and its text fetched; the app waits
at most 30 minutes for one job and sends a longer recording in parts of at
most 30 minutes.

**Mistral (Voxtral)**

1. Create a key in Mistral's console and enter it in the **Mistral** row on
   Settings -> **Providers**.
2. On **Transcription**, set Engine to `Mistral (Voxtral)`. The model is
   `voxtral-mini-transcribe-3-0` ($0.0035 per minute) or the slightly more
   accurate `voxtral-small-transcribe-3` ($0.0040 per minute), prices read
   2026-11-24.
3. Language: Auto or one of Mistral's 53 transcription languages (German
   and English included). The custom vocabulary is sent as Mistral's context bias, which
   Mistral calls optimized for English and experimental for other languages.

Mistral offers no region choice for transcription: its EU host lists no
audio route, and for the global one Mistral does not commit to a location.

**Meta (Muse Voice)**

Also batch-only and not yet run against the live service (no key was
available while building it).

1. Create a Model API key for Meta's speech API and enter it in the **Meta**
   row on Settings -> **Providers**.
2. On **Transcription**, set Engine to `Meta (Muse Voice)`. The one model is
   `muse-voice-transcribe-1.0`, $0.18 per hour of audio (Meta's page, read
   2026-11-26).
3. Language: Auto or one of the 25 languages Meta validates (German and
   English included); a chosen language is sent as a bias that steers
   recognition, not as a switch that forces it. The custom vocabulary is sent
   as Meta's `keywords`, which bias recognition without guaranteeing the
   spelling.

Meta takes WAV audio only (mono, 16-bit, 16 or 24 kHz, at most 10 minutes and
32 MB per request). A longer recording is sent in parts of at most 590
seconds; an imported WAV in another format is converted to 16 kHz mono first,
and a file that is not a WAV (an MP3, say) is refused with a message. **Test**
sends one second of silence, which Meta bills as one second. Meta's page names
no data region or retention rule, and no region choice is offered.

**OpenRouter**

One key for about 30 speech models of different vendors (OpenAI, Mistral,
Deepgram, ElevenLabs, Google, Meta and more), reached through OpenRouter's own
transcription endpoint. Batch-only and not yet run against the live service.

1. Create a key at openrouter.ai and enter it in the **OpenRouter** row on
   Settings -> **Providers**. Hover the row: the audio goes to OpenRouter,
   which forwards it to the vendor of the model you pick.
2. On **Transcription**, set Engine to `OpenRouter`. The model works before
   any setup (`openai/gpt-transcribe`); press **Refresh** to list the models
   OpenRouter offers for transcription (a public list, no key needed) and pick
   one, or type an id. Prices differ per model; the list shows none, see
   openrouter.ai.
3. The custom vocabulary is sent as the request prompt, which only some of the
   models behind OpenRouter use. Long recordings go out in parts of at most
   five minutes, because OpenRouter's upstream providers time out after 60
   seconds per request.

The OpenRouter engine does not use the **Custom endpoint** group, which stays
free for another service. **Test** asks OpenRouter whether the key is valid.

**Soniox**

Batch and streaming, neither yet run against the live service (no key was
available while building it). Soniox's async API is a job: the app uploads the
recording, asks for a transcription, polls until it is done, reads the text and
then deletes the transcription and the uploaded file on Soniox's side.
Streaming mode opens a WebSocket instead and always uses `stt-rt-v6`
($0.12 per hour of stream, billed for the stream's whole duration).

1. Create an API key in the Soniox Console (console.soniox.com) and enter it in
   the **Soniox** row on Settings -> **Providers**. The selector beside the key
   field is the region of your Soniox project (US unless you created the
   project in another one).
2. On **Transcription**, set Engine to `Soniox`. The model is `stt-async-v6`,
   $0.10 per hour of audio (Soniox's pricing page, read 2026-11-26).
3. Language: Auto or one of the 60 languages Soniox lists (German and English
   included); a chosen language is sent as a strict hint, so choosing German
   means German. The custom vocabulary is sent as Soniox's `context` terms.

**Test** calls Soniox's model list, which checks the key and costs nothing. A key
only works in the region of the project it was created in: a "key is invalid"
answer right after pasting a new key usually means the wrong region is selected.
Recordings over an hour are sent in parts of at most one hour.

Soniox keeps an uploaded file and its transcription until they are deleted, and
deletes them itself after 30 days (it keeps a transcript only for a limited
window whose length it does not state). The app deletes both right after the
text has arrived, in the background, so the paste does not wait for it. If you
quit the app while a job is still running or while it is still deleting, or a
job fails in a way that leaves it unfinished, that recording's audio and transcript stay on
Soniox for up to 30 days (delete them in the Console if that matters to you).

**Google Gemini**

Batch-only, with Google's speech-to-text model `gemini-transcribe-1`. A saved
direct Gemini choice of `gemini-3.5-transcribe` moves to this model automatically.
The tray shows the change once if Gemini is selected or configured.

1. Create an API key on Google AI Studio's API Keys page
   (aistudio.google.com/api-keys, **Create API key**) and enter it in the **Gemini** row on Settings -> **Providers**.
2. On **Transcription**, set Engine to `Google Gemini`. Google publishes no
   list of its speech-to-text models, so there is no Refresh; a newer model id
   can be typed into the Model field.
3. Language: Auto or one of the 76 languages offered in the app (German and English
   included). The custom vocabulary is sent as Google's custom vocabulary
   (up to 1,000 terms on Google's side; the app sends at most 100).

What Google does with the audio depends on your tier (Gemini API terms,
aistudio.google.com/docs/terms, read 2026-12-08): on the free tier Google uses
the audio and the transcript to improve its products, and human reviewers may
read them; on the paid tier it does not. In the EEA, Switzerland and the UK the
paid-tier terms apply to free use too. The app asks Google not to store the
request (`store: false`); otherwise Google keeps an interaction for one day on
the free tier and 55 days on the paid tier. Google's [published free-tier limits](https://aistudio.google.com/docs/rate-limits#gemini-transcribe-1)
for this model are 30 requests per minute, 100,000 tokens per minute and 300
requests per day (read 2026-12-17). Each audio part uses one request. The
[paid tier](https://aistudio.google.com/docs/models/gemini-transcribe-1#pricing)
costs about $0.0032 per minute of audio.

The app sends the recording as Google's `verbatim` transcription, the text as
spoken. Google's other mode, `smart`, removes fillers and false starts and
formats lists, but it also carries out spoken editing commands (on by default in
that mode; Google's page documents no way to turn them off), so a
dictated sentence that sounds like an instruction would change the text instead
of being written down. The app splits recordings into parts of at most 30
minutes to fit the inline request limit. **Test** asks Google for its
model list, which checks the key and costs nothing.

Sources, read 2026-09-27: Speechmatics'
[models](https://docs.speechmatics.com/speech-to-text/models) and
[authentication](https://docs.speechmatics.com/get-started/authentication)
pages; Mistral's
[Voxtral 3 announcement](https://mistral.ai/news/voxtral-3/) (read 2026-11-24).

## Data residency regions (AssemblyAI, Deepgram, Speechmatics, Soniox)

Settings -> **Providers** has a **Region** selector beside the key field of
each provider that offers a choice: AssemblyAI, Deepgram, Speechmatics and
Soniox.
Dictation, audio imports and the connection test all use the
selected region; Save or Save API Keys stores it. Each choice's tooltip says
what the vendor guarantees for it, and no more:

| Selector: choice | Hosts | What the vendor states |
|---|---|---|
| AssemblyAI: Auto region (default) | batch `api.assemblyai.com`, streaming `streaming.assemblyai.com` | Batch is processed in the US. Streaming is routed to the nearest location: "Your data may be processed in any of the US or EU locations." |
| AssemblyAI: US region only | batch `api.assemblyai.com`, streaming `streaming.us.assemblyai.com` | Batch in the US (there is no separate US batch host); streaming data "never leaves the specified region". |
| AssemblyAI: EU region only | batch `api.eu.assemblyai.com`, streaming `streaming.eu.assemblyai.com` | Data "never leaves the European Union". |
| Deepgram: Global region (default) | `api.deepgram.com` (batch and streaming) | "The default global endpoint"; no processing location is stated. |
| Deepgram: EU region | `api.eu.deepgram.com` (batch and streaming) | Routes "traffic through the EU"; the same API keys work. |
| Speechmatics: EU region (default), US region, Australia region | `eu1.`, `us1.`, `au1.asr.api.speechmatics.com` | "Jobs are created in the region corresponding to the endpoint used." |
| Soniox: US region (default), EU region, Japan region, India region | `api.soniox.com`, `api.eu.`, `api.jp.`, `api.in.soniox.com` (REST) | "Audio and transcripts stay in the selected region for both processing and storage"; account and usage metadata may be processed elsewhere. A region needs a Soniox project created in it (its own API key; access is requested in the Console), so the US host every account has is the default. Soniox names no default region. |

In `%APPDATA%\stt_app\settings.json` these are `assemblyai_region` (`auto`,
`us`, `eu`), `deepgram_region` (`global`, `eu`), `speechmatics_region`
(`eu1`, `us1`, `au1`) and `soniox_region` (`us`, `eu`, `jp`, `in`); an unknown
value means the default.

- **Deepgram** states that the EU endpoint takes the same API keys as the
  global one, and that Whisper models are not offered there (the app uses
  Nova-3 only).
- **AssemblyAI** does not say on its region pages whether a key or every
  model works on the EU hosts; if a request fails there, check the key and
  the model in AssemblyAI's dashboard for the EU region.
- Deepgram also runs endpoints in Australia and India
  (`api.au.deepgram.com`, `api.in.deepgram.com`); the app does not offer
  them yet.
- **Speechmatics** runs Melia 1 and Enhanced in all three regions
  (models page, read 2026-11-24).
- **ElevenLabs** offers no region choice to the app. It was founded by
  Poles and has a Warsaw company, Eleven Labs Poland sp. z o.o., which its
  privacy policy names as the EU representative and the controller for
  voice data of European users; the contracting company is Eleven Labs Inc.
  in New York, its servers are in the US, the Netherlands and Singapore, and
  the policy states that "all Personal Data will be transferred to the
  United States for storage" (privacy policy updated 2026-05-20, read
  2026-10-03). EU data residency (`api.eu.residency.elevenlabs.io`) is
  available to Enterprise customers only
  ([data residency](https://elevenlabs.io/docs/overview/administration/data-residency)),
  so the app keeps the default host.

Sources, read 2026-10-01: AssemblyAI's
[region page](https://www.assemblyai.com/docs/pre-recorded-audio/select-the-region)
and [streaming endpoints and data zones](https://www.assemblyai.com/docs/streaming/endpoints-and-data-zones);
Deepgram's [custom endpoints](https://developers.deepgram.com/reference/custom-endpoints)
reference and its [EU endpoint announcement](https://deepgram.com/learn/deepgram-eu-endpoint-now-generally-available);
Speechmatics' [authentication](https://docs.speechmatics.com/get-started/authentication)
page.

## API key storage fallback (when keyring is blocked)

By default, keys are stored via keyring (Windows Credential Manager).

If your environment blocks keyring writes/reads:

1. Open **Settings → Providers**.
2. Enable **Allow insecure local API key fallback (plain text)**.
3. Save again.

⚠️ Security tradeoff: keys are stored unencrypted in `%APPDATA%\stt_app\insecure_api_keys.json`.

Recommended policy: use this only when Credential Manager is unavailable, and rotate keys periodically.

---

## WSL / Linux

WSL is useful for development tools (git, editors, linters), but the app itself requires Windows-specific APIs:

- `RegisterHotKey` (global hotkey)
- `SendInput` / `WM_PASTE` (text insertion)
- Win32 clipboard and foreground window APIs

Running the full app from Linux/WSL is not supported.

---

## Benchmarking

The project includes a local benchmark script to compare model speed on your hardware.

### Quick start

```powershell
# List available models:
uv run python scripts/benchmark_local.py --list-models --show-model-sizes

# Benchmark with the included sample file:
uv run python scripts/benchmark_local.py .\samples\benchmark_sample.wav --models large-v3-turbo,large-v3 --device cpu --compute-types int8 --runs 3 --warmup
```

### Full benchmark with export

```powershell
uv run python scripts/benchmark_local.py .\samples\benchmark_sample.wav `
    --models large-v3-turbo,large-v3,parakeet-tdt-0.6b-v3 `
    --device cpu `
    --compute-types int8,float32 `
    --runs 3 --warmup `
    --csv-out .\benchmark\result.csv `
    --json-out .\benchmark\result.json
```

### Understanding the output

| Column | Meaning |
|--------|---------|
| Download | Time spent downloading before the measured cases (`-` when cached) |
| Load | Model initialization time, measured after downloads are complete |
| Avg | Average transcription time over `--runs` |
| StdDev | Variation between runs |
| RTF | Real-Time Factor: `transcription_time / audio_duration`. Below 1.0 = faster than real-time |
| Lang | Detected language |
| Transcript | The actual recognized text for that measured run |

### Why short audio can still take long

Benchmark time is often dominated by model loading, not audio length. Larger
models take longer to load. An uncached model also adds a separate download
step before its measured cases begin.

### Parameters

| Parameter | Description |
|-----------|-------------|
| `audio_path` | Input audio file |
| `--models` | Comma-separated model IDs |
| `--device` | `auto`, `cpu`, or `cuda` for faster-whisper; Nemotron supports `auto`, `cpu`, or `dml`, while `auto` tries DirectML then CPU |
| `--webgpu-devices` | ONNX targets for Cohere/Granite: `auto`, `gpu`, `cpu`, `gpu,cpu`, `dml`, `webgpu`, or `all` |
| `--compute-types` | Precision: `int8`, `float32`, `float16` |
| `--runs` | Number of measured runs per case |
| `--warmup` | After loading, run one complete unmeasured transcription to prime compilation, kernels, and runtime caches before measured runs |
| `--beam-size` | faster-whisper decoding beam size; ignored by Cohere/Granite/Nemotron ONNX models |
| `--language` | Force language code (e.g. `de`, `en`) |
| `--vad-filter` | Enable built-in VAD filtering |
| `--csv-out` | Export results as CSV |
| `--json-out` | Export results as JSON |
| `--isolated-case` / `--no-isolated-case` | Per-case subprocess isolation (default: on) |

Benchmark system details include the app/source revision, GPU driver, Python and
Node ONNX Runtime versions, ORT GenAI provider capability, and detected CUDA
driver/toolkit versions. On Windows they also include the CPU's physical core
count, its nominal clock and its L2/L3 cache sizes, plus the installed memory
modules with their capacity, type, rated speed and the speed they are actually
running at -- with two caveats: the clock is the base frequency Windows reports
and never the turbo ceiling, and the memory bandwidth is a theoretical figure
for one 64-bit channel, because Windows does not report how many channels are
populated. These matter because at batch size 1 an autoregressive decoder
(Whisper's text decoder, Granite's LLM decoder) re-reads its whole weight set
for every token it generates and is therefore bounded by memory bandwidth,
while the encoders are bounded by compute -- so two machines with the same CPU
name and the same amount of RAM can differ in either. A kit running below its
rated speed because XMP/EXPO was never enabled does not show up here, though:
with the profile off the BIOS reports the JEDEC speed as the maximum capable
speed as well, so rated and configured agree (measured on a DDR5-6000 kit
running at 4800). All of it is best-effort: if the query fails, times out, or
the machine is not Windows, those fields stay empty. Nemotron currently uses
DirectML or CPU, not CUDA. If a newly added model is incorrectly reported as an
invalid faster-whisper model, restart the app so the updated runtime catalog is
loaded.

The Settings benchmark window saves every run that produces at least one result
to **Benchmark History** automatically, including partial results from a
canceled run. **Export...** is optional: it writes the run shown under **Results** to CSV,
XLSX, or Markdown for sharing or further analysis; it is not required to keep
the result in the app.

A finished run that measured a Cohere, Granite or Nemotron model on more than
one device (**GPU + CPU comparison** or **All explicit targets**) also decides
which device `Auto` starts with for that model in Settings -> Transcription ->
**ONNX Device**; the run's status line says when that changed something. The
rule and how to undo it are described under "Letting a benchmark decide what
`Auto` starts with" in [models.md](models.md). The command-line benchmark never
writes that setting.

The **Run Benchmark** window lists every case the current selection will measure
before anything starts: one row per model, device target, and compute type,
numbered in the order they run. The running row names its phase (*Loading
model...*, *Warm-up...*, *Run 2 of 3...*) with the case's elapsed time, and then
shows *Done* with its real-time factor or *Failed:* with the reason; after a
cancel or a failure everything that never delivered a result reads *Skipped*.
The line above the cases names the running case and the time the whole run has
taken, beside a bar of cases done; there is no remaining-time estimate, because
one model's case can take seconds and the next one's many minutes. While a run
is active the Benchmark tab shows a progress bar next to its status line, and the button
beside it changes from **Run Benchmark...** to **Show Progress...**, which brings
the running window back without stopping the run. When a run has finished with
results, **Show Results** at the right end of that window's footer opens the
run in its own results window and selects it in Benchmark History; the Run
Benchmark window stays open with its choices.

Under **Show Run Options**, the note beside Compute Type, ONNX Device, Beam
Size, Language and VAD names the ticked models that option changes; an option
none of them uses is greyed out and says why (Compute Type and Beam Size only
reach Whisper models, ONNX Device only Cohere, Granite 5.0 2B and Nemotron, VAD
Whisper models and Nemotron, Language every model that offers more than Auto).

The first time **Run Benchmark...** opens in a session, its Run Options (and
the audio file, if it still exists) are those of the newest run in Benchmark
History. **Run Again...**, under History and Results and in every results
window, opens Run Benchmark with that run's audio file, models and options
filled in; nothing starts until you click **Run Benchmark**. A model the run
used that is no longer offered or not installed is left out, and the status
line names it (with its successor, for a retired model).

Benchmark History is a real column-based table rather than a text summary;
its **Models** column reads like "8 models: large-v3-turbo, large-v3, ..." (the models the
run measured, shortened to the column's width, with the full list as a tooltip).
Selecting a History row shows that run under **Results**; open the
**Transcripts** result tab to compare the complete output from every model,
device target, and measured run. Selecting a row there shows the full
transcript below the comparison table. The consistency column compares
each model/device case with its first measured run:

- **Identical to run 1** means the text matches exactly.
- **Differs from run 1** means at least one character differs; review the two
  rows to decide whether the variation is meaningful.
- **No text** indicates that this run has no stored transcript.

To read transcripts next to each other, tick the box in the **Model** cell of
two or more rows (or press Space on any cell of a row) and click **Compare
(N)...**, in the row of buttons under History and Results or at the bottom of
a run's own window. A window opens with one column per ticked run, in the order you
ticked them, each headed by the model, its real-time factor, time, word count
and how many words differ from the baseline. The baseline is the first run
you ticked; pick another under **Baseline**. **Highlight differences** (on by
default) marks changed or added words with an amber background and an
underline, shows `[−N]` where N baseline words are missing, and marks the
affected baseline words in a lighter tone with a dotted underline. **Ignore
case and punctuation** (on by default) compares words without capitals and
punctuation; switch it off for an exact comparison. The columns scroll
together, and copied text leaves the `[−N]` markers out. While the window is
open, ticking or unticking rows updates it; it closes when another run is
shown or its Settings dialog or results window closes.

Click a column header in the results table to sort by that column: the first
click sorts ascending, the second descending, and the third restores the run
order, which the leading **#** column names for every case. Cases without a
measurement stay at the bottom in both directions. **Open in Window**, in the
one row of buttons under History and Results, opens the shown run in a window
of its own, so two runs can be read side by side (a double-click or Enter on a
History row does the same for that row, also while a benchmark runs); several such windows can be
open at once and each sorts independently. They close with the Settings dialog,
and with the history entry they show.

Each results column starts as wide as its widest value; drag a header's edge to
resize a column or the header itself to move it. A changed column applies to
that view only, and every results view opened afterwards starts with it. The
arrangement lasts until the app is closed; it is not saved.

Local decoding is normally deterministic for a fixed model, runtime, device,
audio file, and decoding configuration, but exact repeatability is not a safe
universal assumption. GPU kernels, runtime upgrades, numerical precision,
language detection, and tie-breaking can produce small differences. Therefore
the app stores and displays **all** measured transcripts instead of retaining
only run 1. Performance averages continue to include every measured run.

Model loading and warm-up answer different questions. Load time is always
measured and reported separately. With warm-up enabled, the app then performs
one full transcription that is not included in the run average. This primes
first-use work such as ONNX graph compilation, GPU pipeline creation, and
runtime caches. Enable it for steady-state model comparisons. Disable it when
the first inference after loading is part of the experience you want to
measure. The [July 2026 Arc A750 benchmark](benchmarks/amd-ryzen-7600x-intel-arc-a750-2026-07-11.md)
shows the first WebGPU run taking 32-39% longer than the mean of runs 2-4 even
though model loading had already completed.

### Sample audio

The repo includes `samples/benchmark_sample.wav` (synthetic tones for pipeline validation). For realistic quality testing, use real speech recordings.

Regenerate the sample:

```powershell
uv run python scripts/generate_sample_audio.py
```

---

## Smoke test

Basic functionality check:

```powershell
uv run python scripts/smoke_test.py
```

With device and model verification:

```powershell
uv run python scripts/smoke_test.py --check-mic --check-model
```

---

## Technical notes

### Text insertion

The app inserts transcribed text at the cursor using clipboard-based paste:

1. Saves current clipboard content.
2. Puts transcribed text on clipboard.
3. Sends paste command to the target app.
4. Restores original clipboard content.

**Paste mode** (configurable in Settings):

- **Auto** (default): Tries `SendInput` (simulates Ctrl+V) first, falls back to `WM_PASTE` if that fails.
- **SendInput only**: Always simulates Ctrl+V keystrokes.
- **WM_PASTE only**: Sends WM_PASTE message directly to the target window.

A short delay after SendInput prevents race conditions where the target app reads the clipboard asynchronously.

### Hotkey

- Uses Win32 `RegisterHotKey` with the configured key combination.
- Default: `Ctrl+Alt+Space`. If another program already holds it, the app
  falls back through `Ctrl+Win+F9`, `Ctrl+Win+F8`, `Ctrl+Win+F7` and
  `Ctrl+Win+F6`, shows which one it is using, and reclaims your own choice
  as soon as it becomes free. The fallback is never written to settings.
- A modifier alone (`Ctrl+Win+LShift` and similar) is rejected: Windows
  matches the exact modifier state, so such a combination registers
  successfully and can then never fire.
- Win-key combinations can fail due to OS reservations.
- Settings UI uses key capture (no manual typing needed).

### Settings storage

- Settings: `%APPDATA%\stt_app\settings.json` (JSON with validation and normalization)
- Secrets (API keys): Windows Credential Manager via `keyring`
- Logs: `%APPDATA%\stt_app\logs\dictation.log`. A restart appends to it;
  past 1 MB it is renamed to `dictation.log.1` (then `.2`, `.3`, the oldest
  deleted), so the backups are older by size, not by session, and a recent
  session's start can already be in `dictation.log.1`.
- Crash traces: `%APPDATA%\stt_app\logs\crash.log`. A crash inside Qt or
  another native component ends the app before the log can record anything;
  the stacks of every thread are written here instead, and the next start
  copies them into `dictation.log` with the line `previous_session_end`. That
  line also appears, without stacks, when the previous run ended without
  starting to quit (killed, power loss, a crash that left no stacks). "Copy
  diagnostics" then includes the previous run as well. A run that was
  ended while it quit, as a Windows shutdown or restart does, gets only the
  line `previous_session_stopped_during_quit`, and the diagnostics copy stays
  with the current run. Qt's own messages go to `dictation.log` too, as
  `qt_message` lines, and no longer to the console: while the app runs,
  `QT_FORCE_STDERR_LOGGING` shows nothing, and Qt's debug messages are
  dropped even when `QT_LOGGING_RULES` enables them.
- While the app runs, Explorer may show `dictation.log` with the size and date
  of an earlier time: Windows updates those for a file held open only when it
  is closed. Open the file to see its current content.

### Project structure

```
src/stt_app/
  config.py                  — centralized configuration constants
  controller.py              — main orchestrator and state machine
  audio_capture.py           — microphone recording, warm stream, and VAD
  overlay_ui.py              — always-on-top status overlay
  hotkey.py                  — Win32 hotkey registration
  text_inserter.py           — clipboard-safe paste
  window_focus.py            — foreground window tracking
  settings_store.py          — JSON settings validation and persistence
  settings_dialog.py         — Settings dialog facade
  settings_dialog_*.py       — tab-specific Settings UI mixins
  transcript_history.py      — persistent transcription history
  benchmark_*.py             — isolated local benchmark execution
  secret_store.py            — keyring wrapper for API keys
  logger.py                  — rotating file logger
  vad.py                     — energy-based voice activity detection
  transcriber/
    base.py                  — transcriber interface
    factory.py               — engine selection
    local_*.py               — faster-whisper, Nemotron, and ONNX runtimes
    *_provider.py            — remote batch and streaming providers
```
