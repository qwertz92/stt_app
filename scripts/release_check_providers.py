"""Call every real remote speech service that has a key, through the app's transcribers.

WHAT IT CHECKS
For every clip given on the command line:

  * one batch transcription for EVERY remote engine the app offers (AssemblyAI,
    Groq, OpenAI, Deepgram, ElevenLabs, Azure LLM Speech, Fun-ASR,
    Speechmatics, Mistral, Meta, OpenRouter, Soniox, Google Gemini and the custom
    endpoint), each with the engine's default model and through the app's own
    transcriber,
  * one streaming session for each engine that has streaming (AssemblyAI,
    Deepgram, ElevenLabs and Soniox): the clip is pushed at real-time pace (100 ms of
    audio every 100 ms, exactly as the microphone delivers it), partials are counted, and
    `stop_stream()` has to return the final text.

then, once per run, for every engine whose Settings model row has a Refresh
button (Groq, OpenAI, Deepgram, Mistral, Meta, Soniox, OpenRouter and the
custom endpoint):

  * the model list Refresh would show, through the app's own listing code. A
    roster engine passes when its default model is in the list, which shows
    the filter still keeps the vendor's speech-to-text models; ids this app
    version does not know are named in the report as "new". A list costs no
    quota.

and then, once and always last unless `--no-shutdown-probe` is given:

  * a quit during the AssemblyAI batch poll. `request_transcription_shutdown`
    sets a process-wide flag that is never cleared, so any case after it
    would measure the flag rather than the service -- which is why it is the
    last case and why the script ends after it.

An engine with no usable key in the Windows credential manager is SKIPPED.
Azure and custom checks also require a saved endpoint and a key available for
that endpoint. `--engine NAME` (repeatable) limits a run to the named engines.

A model not offered as a default (Mistral Small, AssemblyAI Universal-2, the
Enhanced Speechmatics model, ...) is not called; pick it in Settings and add
its own run if it matters.

WHY A FAKE CANNOT REPLACE IT
The repository's provider tests run against fake SDK objects. They prove the
app's own logic -- the poll bound, the shutdown flag, the turn-order
bookkeeping -- against a service that behaves the way the test author
believed it does. They cannot notice a parameter the real service started
rejecting, a model identifier that was retired, an SDK upgrade that moved a
field, or a realtime handshake that now needs something else. Those are the
failures that only show up on the user's machine, with the user's key, after
a release.

WHAT IT TOUCHES
* The network, and the user's paid quota at every selected provider with a key.
  One batch transcription per clip per engine, one realtime session per clip
  for each selected streaming engine, and one additional AssemblyAI batch job
  for the shutdown probe if selected. A batch job may make several API requests.
* The API keys: read by the app's own `KeyringSecretStore` from the Windows
  credential manager and handed straight to `create_transcriber`. They are
  never printed, never logged and never written to the report.
* The user's saved settings, READ-ONLY and only for the non-secret
  routing fields in `_release_check_provider_plan.REAL_SETTINGS_FIELDS`: the
  AssemblyAI, Deepgram, Speechmatics and Soniox regions, the Azure endpoint and the
  custom endpoint with its model and API style. A check against another host
  than the one the user's keys work on would prove nothing. The saved
  settings are read from the active profile without changing any files. A
  missing or damaged primary can use its backup. An inaccessible profile or
  primary, a profile change during lookup, or saved settings without a usable
  snapshot stops the check before it reads keys or makes requests. The custom
  key command is not used.
* Nothing else. `APPDATA` and `LOCALAPPDATA` point at a throwaway folder
  under %TEMP% before the first `stt_app` import, so the real history and
  recordings are unreachable.

CLIPS AND LANGUAGES
`--clip` is required and repeatable, because the repository's own
`samples/benchmark_sample.wav` is synthetic sine tones and no speech service
can return anything useful for it. Use real recordings; the streaming case
additionally needs 16 kHz mono PCM16, which is what the app itself records.

A clip may carry its own language as `PATH:LANG`, so one run can cover a
German and an English recording. The suffix after the last colon counts as a
language only when it is `auto` or a two-letter code (optionally with a
region, `de-AT`) AND the part before it is longer than one character -- so a
Windows drive letter is never mistaken for one. Everything else uses
`--language`, which defaults to `auto`.

HOW LONG IT TAKES
Roughly 30 to 60 seconds per clip, plus about the clip's own length again for
the streaming case, which runs at real-time pace on purpose.

COMMAND LINE
    .venv\\Scripts\\python.exe scripts\\release_check_providers.py \\
        --clip C:\\clips\\de_sample.wav:de \\
        --clip C:\\clips\\en_sample.wav:en \\
        --engine mistral --engine deepgram \\
        --report out.json
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import threading
import time
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _release_check_common as common

# The real APPDATA, before the redirect below replaces it: the saved routing
# settings are read from there (read-only).
REAL_APPDATA = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
SANDBOX = common.make_sandbox("stt_release_providers_")
common.redirect_this_process_to(SANDBOX)
common.add_src_to_sys_path()

import _release_check_provider_plan as plan  # noqa: E402

from stt_app.config import (  # noqa: E402
    DEFAULT_ENGINE,
    DEFAULT_REMOTE_MODELS,
    REMOTE_MODEL_LIST_ENGINES,
    REMOTE_MODEL_ROSTERS,
    STREAMING_ENGINES,
    VALID_ENGINES,
    offered_listed_model,
)
from stt_app.secret_store import (  # noqa: E402
    ENDPOINT_KEY_PROVIDERS,
    KeyringSecretStore,
    provider_api_key,
)
from stt_app.settings_store import LISTED_MODEL_ENGINES, AppSettings  # noqa: E402
from stt_app.transcriber import base as transcriber_base  # noqa: E402
from stt_app.transcriber.factory import create_transcriber  # noqa: E402
from stt_app.transcriber.model_listing import list_engine_models  # noqa: E402

# Every remote engine, in the app's own order; the local one needs no key.
PROVIDERS = tuple(engine for engine in VALID_ENGINES if engine != DEFAULT_ENGINE)
STREAMING_PROVIDERS = tuple(
    engine for engine in STREAMING_ENGINES if engine != DEFAULT_ENGINE
)
# Every engine whose Refresh button asks the service for its models.
LISTING_PROVIDERS = tuple(
    engine
    for engine in PROVIDERS
    if engine in REMOTE_MODEL_LIST_ENGINES or engine in LISTED_MODEL_ENGINES
)
LANGUAGE_TOKEN = re.compile(r"(?:auto|[A-Za-z]{2}(?:-[A-Za-z]{2})?)\Z")
PREVIEW_CHARS = 60
_POLL_START_TIMEOUT_S = 60
_POLL_SHUTDOWN_TIMEOUT_S = 40

LOG_LINES: list[str] = []


class _Collector(logging.Handler):
    """Keep the app's own log so a failure can be read afterwards."""

    def emit(self, record: logging.LogRecord) -> None:
        LOG_LINES.append(
            f"{record.levelname} {record.name}: {record.getMessage()[:300]}"
        )


logging.getLogger().addHandler(_Collector())
logging.getLogger("stt_app").setLevel(logging.INFO)


def parse_clip(raw: str, default_language: str) -> tuple[Path, str]:
    """Split `PATH` or `PATH:LANG`, leaving Windows drive letters alone.

    Stripped first: a trailing blank after the language (`clip.wav:de `, easy
    to produce when the argument is quoted) failed the language pattern, so
    the language was silently folded into the path and the run ended in "no
    such clip: clip.wav:de " instead of transcribing in German.
    """
    raw = raw.strip()
    head, separator, tail = raw.rpartition(":")
    if separator and len(head) > 1 and LANGUAGE_TOKEN.match(tail):
        return Path(head).expanduser(), tail.lower()
    return Path(raw).expanduser(), default_language


def wav_info(path: Path) -> dict[str, object]:
    with wave.open(str(path), "rb") as handle:
        return {
            "seconds": round(handle.getnframes() / float(handle.getframerate()), 2),
            "rate": handle.getframerate(),
            "channels": handle.getnchannels(),
            "width": handle.getsampwidth(),
        }


def pcm16_mono_16k(path: Path) -> bytes:
    with wave.open(str(path), "rb") as handle:
        layout = (
            handle.getframerate(),
            handle.getnchannels(),
            handle.getsampwidth(),
        )
        if layout != (16000, 1, 2):
            raise RuntimeError(
                f"{path.name} is not 16 kHz mono PCM16: {wav_info(path)}"
            )
        return handle.readframes(handle.getnframes())


def settings_for(
    engine: str, language: str, routing: dict[str, str] | None = None
) -> AppSettings:
    """The app's defaults, plus the user's saved regions and endpoints."""
    return replace(
        AppSettings(),
        **(routing or {}),
        engine=engine,
        language_mode=language,
        mode="batch",
    )


def close_quietly(transcriber, case: dict[str, object]) -> None:
    """Not every provider class has a `close`; AssemblyAI's has none."""
    if not hasattr(transcriber, "close"):
        return
    try:
        transcriber.close()
    except Exception as exc:
        case["close_error"] = f"{type(exc).__name__}: {exc}"[:200]


def preview(text: str) -> str:
    """A short, ASCII-safe look at the transcript; the report keeps it whole."""
    collapsed = " ".join(text.split())
    shortened = collapsed[:PREVIEW_CHARS]
    suffix = "..." if len(collapsed) > PREVIEW_CHARS else ""
    return common.ascii_safe(shortened + suffix)


def batch_case(
    checks: common.Checks,
    engine: str,
    language: str,
    clip: Path,
    store,
    routing: dict[str, str],
) -> dict[str, object]:
    name = f"{engine}.batch.{clip.name}.{language}"
    case: dict[str, object] = {
        "engine": engine,
        "mode": "batch",
        "language": language,
        "clip": clip.name,
        **wav_info(clip),
    }
    transcriber = create_transcriber(
        settings_for(engine, language, routing), secret_store=store
    )
    started = time.perf_counter()
    text = ""
    try:
        text = transcriber.transcribe_batch(clip.read_bytes())
        case["text"] = text
        case["ok"] = bool(text.strip())
    except Exception as exc:
        case["ok"] = False
        case["error"] = f"{type(exc).__name__}: {exc}"[:800]
    case["seconds_taken"] = round(time.perf_counter() - started, 2)
    close_quietly(transcriber, case)
    checks.verdict(
        name,
        bool(case["ok"]),
        f"{case['seconds_taken']}s chars={len(text)} "
        + (
            f'text="{preview(text)}"'
            if text
            else f"error={case.get('error', '')[:200]}"
        ),
    )
    return case


def streaming_case(
    checks: common.Checks,
    engine: str,
    language: str,
    clip: Path,
    store,
    routing: dict[str, str],
) -> dict[str, object]:
    name = f"{engine}.streaming.{clip.name}.{language}"
    case: dict[str, object] = {
        "engine": engine,
        "mode": "streaming",
        "language": language,
        "clip": clip.name,
        **wav_info(clip),
    }
    settings = replace(settings_for(engine, language, routing), mode="streaming")
    transcriber = create_transcriber(settings, secret_store=store)
    partials: list[tuple[float, str]] = []
    errors: list[str] = []
    started = time.perf_counter()

    def on_partial(text: str) -> None:
        partials.append((round(time.perf_counter() - started, 2), text))

    def on_error(text: str) -> None:
        errors.append(text[:400])

    final = ""
    try:
        transcriber.start_stream(on_partial=on_partial, on_error=on_error)
        case["connect_seconds"] = round(time.perf_counter() - started, 2)
        pcm = pcm16_mono_16k(clip)
        chunk_bytes = 16000 * 2 // 10  # 100 ms of 16 kHz mono PCM16
        next_at = time.perf_counter()
        for offset in range(0, len(pcm), chunk_bytes):
            transcriber.push_audio_chunk(pcm[offset : offset + chunk_bytes])
            next_at += 0.1
            delay = next_at - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
        stop_started = time.perf_counter()
        final = transcriber.stop_stream()
        case["stop_seconds"] = round(time.perf_counter() - stop_started, 2)
        case["final_text"] = final
        case["ok"] = bool(final.strip()) and not errors
    except Exception as exc:
        case["ok"] = False
        case["error"] = f"{type(exc).__name__}: {exc}"[:800]
        try:
            transcriber.abort_stream()
        except Exception as abort_exc:
            case["abort_error"] = f"{type(abort_exc).__name__}: {abort_exc}"[:200]
    case["partial_count"] = len(partials)
    case["first_partial_after_s"] = partials[0][0] if partials else None
    case["last_partial"] = partials[-1][1] if partials else ""
    case["stream_errors"] = errors
    close_quietly(transcriber, case)
    checks.verdict(
        name,
        bool(case["ok"]),
        f"partials={len(partials)} first_after={case['first_partial_after_s']}s "
        f"stop={case.get('stop_seconds')}s chars={len(final)} "
        f"stream_errors={[common.ascii_safe(item)[:80] for item in errors]} "
        + (
            f'text="{preview(final)}"'
            if final
            else f"error={common.ascii_safe(case.get('error', ''))[:200]}"
        ),
    )
    return case


def listing_case(
    checks: common.Checks, engine: str, store, routing: dict[str, str]
) -> dict[str, object]:
    """The model list Settings' Refresh shows, from the real service.

    A roster engine passes when the list holds its default model: that is
    what shows the app's filter still keeps the speech-to-text models of the
    vendor's current answer. The ids are public names and go to the report;
    the key is read here and handed on, never printed.
    """
    name = f"{engine}.model_list"
    case: dict[str, object] = {"engine": engine, "scenario": name}
    started = time.perf_counter()
    models: tuple[str, ...] = ()
    try:
        if engine in REMOTE_MODEL_LIST_ENGINES:
            models = list_engine_models(
                engine,
                store.get_api_key(engine) or "",
                region=routing.get(f"{engine}_region", ""),
            )
        else:
            transcriber = create_transcriber(
                settings_for(engine, "auto", routing), secret_store=store
            )
            models = tuple(model.id for model in transcriber.list_models())
            close_quietly(transcriber, case)
    except Exception as exc:
        case["error"] = f"{type(exc).__name__}: {exc}"[:600]
    case["seconds_taken"] = round(time.perf_counter() - started, 2)
    case["models"] = list(models)
    roster = REMOTE_MODEL_ROSTERS.get(engine, ())
    # What the app's Refresh would offer: no current or retired id, no
    # snapshot or alias of one, no older family (`offered_listed_model`).
    offered = [model for model in models if offered_listed_model(engine, model)]
    case["offered_untested"] = offered
    default = DEFAULT_REMOTE_MODELS.get(engine, "")
    case["ok"] = bool(models) and (not roster or default in models)
    detail = f"{case['seconds_taken']}s listed={len(models)}"
    if "error" in case:
        detail += f" error={common.ascii_safe(str(case['error']))[:200]}"
    elif roster and default not in models:
        detail += f" default model {default} is not in the list"
    if offered:
        detail += f" offered_untested={common.ascii_safe(', '.join(offered))[:200]}"
    checks.verdict(name, bool(case["ok"]), detail)
    return case


def shutdown_case(
    checks: common.Checks, clip: Path, store, routing: dict[str, str]
) -> dict[str, object]:
    """A quit during the AssemblyAI batch poll must end the wait quickly.

    This has to be the last case of the run: the flag it sets is process-wide
    and is never cleared, so every provider call after it would be measuring
    the flag instead of the service.
    """
    name = "assemblyai.quit_during_the_batch_poll"
    case: dict[str, object] = {"engine": "assemblyai", "scenario": name}
    transcriber = create_transcriber(
        settings_for("assemblyai", "auto", routing), secret_store=store
    )
    outcome: dict[str, object] = {}
    poll_started = threading.Event()
    finished = threading.Event()
    poll_started_or_finished = threading.Event()
    fetch = type(transcriber)._fetch_transcript

    def observe_fetch(aai, transcript_id, *client_args):
        # Entering the status fetch proves submission succeeded and the job
        # was pending when the real poll started.
        poll_started.set()
        poll_started_or_finished.set()
        return fetch(aai, transcript_id, *client_args)

    def run() -> None:
        started = time.perf_counter()
        try:
            outcome["text"] = transcriber.transcribe_batch(clip.read_bytes())
        except Exception as exc:
            outcome["error"] = f"{type(exc).__name__}: {exc}"[:600]
            outcome["interrupted_poll"] = isinstance(
                exc, transcriber_base.TranscriptionError
            ) and str(exc).startswith(
                "The application is shutting down; the AssemblyAI job was left running "
            )
        finally:
            outcome["seconds"] = round(time.perf_counter() - started, 2)
            finished.set()
            poll_started_or_finished.set()

    worker = threading.Thread(target=run, daemon=True)
    with patch.object(
        type(transcriber), "_fetch_transcript", staticmethod(observe_fetch)
    ):
        worker.start()
        poll_started_or_finished.wait(_POLL_START_TIMEOUT_S)
        reached_poll = poll_started.is_set()
        flagged_at = None
        if not finished.is_set():
            flagged_at = time.perf_counter()
            transcriber_base.request_transcription_shutdown()
        worker.join(_POLL_SHUTDOWN_TIMEOUT_S)

    ended = not worker.is_alive()
    case["worker_ended"] = ended
    case["poll_started_before_quit"] = reached_poll
    case["seconds_from_quit_to_end"] = (
        round(time.perf_counter() - flagged_at, 2)
        if flagged_at is not None and ended
        else None
    )
    if ended:
        case.update(outcome)
    if ended and "text" in outcome:
        case["ok"] = None
        checks.skipped(name, "job finished before polling could be interrupted")
        return case

    case["ok"] = bool(
        ended
        and reached_poll
        and flagged_at is not None
        and outcome.get("interrupted_poll")
    )
    checks.verdict(
        name,
        bool(case["ok"]),
        f"poll_started={reached_poll} worker_ended={ended} "
        f"seconds_from_quit_to_end={case['seconds_from_quit_to_end']} "
        f"error={common.ascii_safe(case.get('error', ''))[:160]}",
    )
    return case


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--clip",
        action="append",
        required=True,
        metavar="PATH[:LANG]",
        help=(
            "A real speech recording to transcribe; repeat for more. The "
            "optional :LANG suffix overrides --language for that one clip."
        ),
    )
    parser.add_argument(
        "--language",
        default="auto",
        help="Language for clips that name none of their own (default: auto).",
    )
    parser.add_argument(
        "--engine",
        action="append",
        metavar="NAME",
        help=(
            "Limit the run to this engine; repeat for more "
            f"({', '.join(PROVIDERS)}). Default: every engine."
        ),
    )
    parser.add_argument(
        "--no-streaming",
        action="store_true",
        help="Leave out the realtime cases (one per streaming engine), which run in real time.",
    )
    parser.add_argument(
        "--no-shutdown-probe",
        action="store_true",
        help="Leave out the additional paid AssemblyAI batch job used to check shutdown.",
    )
    common.add_report_argument(parser)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    clips = [parse_clip(raw, args.language) for raw in args.clip]
    for path, _language in clips:
        if not path.is_file():
            raise common.MissingPrerequisite(f"no such clip: {path}")

    checks = common.Checks("real provider calls", report_path=args.report)
    checks.details["sandbox"] = str(SANDBOX)
    checks.details["clips"] = [f"{path} ({language})" for path, language in clips]
    sys.stdout.write(f"sandbox: {SANDBOX}\n")

    try:
        engines = plan.select_engines(args.engine, PROVIDERS)
    except ValueError as exc:
        raise common.MissingPrerequisite(str(exc)) from exc

    try:
        routing = plan.real_settings_fields(REAL_APPDATA)
    except (OSError, ValueError) as exc:
        raise common.MissingPrerequisite(
            "Cannot verify the saved provider routes. "
            "Check the active profile's routes in Settings before retrying."
        ) from exc
    # Which fields were found, never their values: an endpoint can name a
    # private resource.
    checks.details["saved_routing_fields_used"] = sorted(routing)
    store = KeyringSecretStore(migrate_legacy_keys=False)
    available = {}
    for engine in engines:
        if engine in ENDPOINT_KEY_PROVIDERS:
            settings = settings_for(engine, "auto", routing)
            endpoint = getattr(settings, f"{engine}_endpoint")
            available[engine] = bool(
                provider_api_key(
                    store,
                    engine,
                    endpoint=endpoint,
                    allow_legacy=settings.allows_legacy_endpoint_key(engine, endpoint),
                )
            )
        else:
            available[engine] = store.has_api_key(engine)
    checks.details["providers_with_a_key"] = available
    cases: list[dict[str, object]] = []
    checks.details["cases"] = cases

    def skip_for(engine: str) -> str | None:
        if engine not in engines:
            return "not selected with --engine"
        return plan.skip_reason(engine, available[engine], routing)

    for clip, language in clips:
        for engine in PROVIDERS:
            name = f"{engine}.batch.{clip.name}.{language}"
            reason = skip_for(engine)
            if reason:
                checks.skipped(name, reason)
                continue
            try:
                cases.append(batch_case(checks, engine, language, clip, store, routing))
            except Exception as exc:
                checks.crashed(name, exc)
        for engine in STREAMING_PROVIDERS:
            name = f"{engine}.streaming.{clip.name}.{language}"
            reason = (
                "--no-streaming was given" if args.no_streaming else skip_for(engine)
            )
            if reason:
                checks.skipped(name, reason)
                continue
            try:
                cases.append(
                    streaming_case(checks, engine, language, clip, store, routing)
                )
            except Exception as exc:
                checks.crashed(name, exc)

    # Once per run, not per clip: a list does not depend on the audio.
    for engine in LISTING_PROVIDERS:
        name = f"{engine}.model_list"
        reason = skip_for(engine)
        if reason:
            checks.skipped(name, reason)
            continue
        try:
            cases.append(listing_case(checks, engine, store, routing))
        except Exception as exc:
            checks.crashed(name, exc)

    # Always last: the flag this sets is process-wide and never cleared.
    shutdown_name = "assemblyai.quit_during_the_batch_poll"
    reason = (
        "--no-shutdown-probe was given"
        if args.no_shutdown_probe
        else skip_for("assemblyai")
    )
    if reason:
        checks.skipped(shutdown_name, reason)
    else:
        try:
            cases.append(shutdown_case(checks, clips[0][0], store, routing))
        except Exception as exc:
            checks.crashed(shutdown_name, exc)

    checks.details["log_lines"] = [
        common.ascii_safe(line)
        for line in LOG_LINES
        if "stt_app" in line
        and ("WARNING" in line or "ERROR" in line or "timing" in line)
    ][:60]
    return checks.finish()


if __name__ == "__main__":
    common.run_main(main)
