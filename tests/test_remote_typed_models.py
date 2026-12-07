"""A cloud model id typed by hand is kept, sent as typed, and named when the
vendor refuses it.

A vendor's new model must be usable before the next release, but the app must
never change the user's model on its own. So a typed id survives a load and a
save unchanged, goes out with the request shape of the engine's default
model, and a refusal says which id it was and that it was typed in Settings.
Every request here goes to a fake `open_request` or a fake SDK; nothing
reaches the network.
"""

from __future__ import annotations

import json

import pytest
from _rest_fakes import fake_response, http_error, json_response, wav_seconds

from stt_app.config import (
    AZURE_API_MODEL_NAMES,
    DEFAULT_REMOTE_MODELS,
    REMOTE_MODEL_ROSTERS,
    RETIRED_REMOTE_MODELS,
    is_typed_remote_model,
    language_modes_for_selection,
    remote_model_choice,
    request_shape_model,
    supports_custom_vocabulary,
)
from stt_app.settings_store import _REMOTE_MODEL_FIELDS, SettingsStore
from stt_app.transcriber import azure_provider as azure_module
from stt_app.transcriber import deepgram_provider as deepgram_module
from stt_app.transcriber import elevenlabs_provider as elevenlabs_module
from stt_app.transcriber import meta_provider as meta_module
from stt_app.transcriber import mistral_provider as mistral_module
from stt_app.transcriber import openai_provider as openai_module
from stt_app.transcriber import soniox_provider as soniox_module
from stt_app.transcriber import speechmatics_provider as speechmatics_module
from stt_app.transcriber.azure_provider import AzureLlmSpeechTranscriber
from stt_app.transcriber.base import TranscriptionError
from stt_app.transcriber.deepgram_provider import DeepgramTranscriber
from stt_app.transcriber.elevenlabs_provider import ElevenLabsTranscriber
from stt_app.transcriber.meta_provider import MetaTranscriber
from stt_app.transcriber.mistral_provider import MistralTranscriber
from stt_app.transcriber.openai_provider import OpenAITranscriber
from stt_app.transcriber.soniox_provider import SonioxTranscriber
from stt_app.transcriber.speechmatics_provider import SpeechmaticsTranscriber

TYPED = "vendor-new-model-9"


# --- Settings: a typed id is kept, a retired id still moves -----------------


@pytest.mark.parametrize("engine", sorted(REMOTE_MODEL_ROSTERS))
def test_a_typed_model_id_survives_a_load_unchanged(tmp_path, engine):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"engine": engine, _REMOTE_MODEL_FIELDS[engine]: f"  {TYPED} "}),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()

    assert getattr(settings, _REMOTE_MODEL_FIELDS[engine]) == TYPED
    assert settings.pending_model_moves == []
    # Written back as typed, so the next load reads it again.
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored[_REMOTE_MODEL_FIELDS[engine]] == TYPED


@pytest.mark.parametrize(
    ("engine", "old", "new"),
    [
        (engine, old, new)
        for engine, moves in RETIRED_REMOTE_MODELS.items()
        for old, new in moves.items()
    ],
)
def test_a_retired_id_still_moves_to_its_successor(engine, old, new):
    assert remote_model_choice(engine, old) == new


@pytest.mark.parametrize(
    ("engine", "value"),
    [
        ("openai", ""),
        ("openai", "   "),
        ("openai", None),
        ("openai", 5),
        ("openai", ["gpt-transcribe"]),
        ("assemblyai", "nano"),
        ("assemblyai", "best"),
        ("elevenlabs", "scribe_v1"),
    ],
)
def test_damage_and_vendor_removed_ids_fall_to_the_default(engine, value):
    assert remote_model_choice(engine, value) == DEFAULT_REMOTE_MODELS[engine]


def test_a_typed_id_is_not_lower_cased_or_corrected():
    assert remote_model_choice("azure", "MAI-Transcribe-2.5") == "MAI-Transcribe-2.5"
    assert remote_model_choice("assemblyai", "AssemblyAI-STT-4") == "AssemblyAI-STT-4"


def test_a_typed_id_takes_the_default_models_languages_and_vocabulary():
    assert is_typed_remote_model("speechmatics", TYPED)
    assert not is_typed_remote_model("speechmatics", "enhanced")
    assert not is_typed_remote_model("openrouter", TYPED)
    assert request_shape_model("speechmatics", TYPED) == "melia-1"
    assert request_shape_model("speechmatics", "enhanced") == "enhanced"
    assert language_modes_for_selection(
        "speechmatics", TYPED
    ) == language_modes_for_selection("speechmatics", "melia-1")
    assert language_modes_for_selection("azure", TYPED) == (
        language_modes_for_selection("azure", "mai-transcribe-2")
    )
    # Melia 1 takes no vocabulary, so a typed Speechmatics id is not sent one.
    assert supports_custom_vocabulary("speechmatics", TYPED) is False
    assert supports_custom_vocabulary("openai", TYPED) is True


# --- Providers: sent as typed, refusals name the id -------------------------

_ENGINES = [
    ("openai", openai_module, "OpenAI", lambda m: OpenAITranscriber("k" * 12, model=m)),
    (
        "mistral",
        mistral_module,
        "Mistral",
        lambda m: MistralTranscriber("k" * 12, model=m),
    ),
    (
        "elevenlabs",
        elevenlabs_module,
        "ElevenLabs",
        lambda m: ElevenLabsTranscriber("k" * 12, model=m),
    ),
    (
        "deepgram",
        deepgram_module,
        "Deepgram",
        lambda m: DeepgramTranscriber("k" * 12, model=m),
    ),
    (
        "azure",
        azure_module,
        "Azure",
        lambda m: AzureLlmSpeechTranscriber(
            "k" * 12, endpoint="https://res.cognitiveservices.azure.com", model=m
        ),
    ),
    (
        "speechmatics",
        speechmatics_module,
        "Speechmatics",
        lambda m: SpeechmaticsTranscriber("k" * 12, model=m, poll_interval_s=0.0),
    ),
    ("meta", meta_module, "Meta", lambda m: MetaTranscriber("k" * 12, model=m)),
    (
        "soniox",
        soniox_module,
        "Soniox",
        lambda m: SonioxTranscriber("k" * 12, model=m, poll_interval_s=0.0),
    ),
]


def _carries(request, model: str) -> bool:
    return model in request.full_url or model.encode() in (request.data or b"")


def _service(sent: list, refuse_model: str = "", status: int = 400):
    """A vendor that completes every job, or refuses the request naming
    `refuse_model` with `status`."""

    def answer(request, timeout=None, **_kwargs):
        sent.append(request)
        url = request.full_url
        if refuse_model and _carries(request, refuse_model):
            raise http_error(url, status, b'{"error": {"message": "no such model"}}')
        if request.get_method() == "DELETE":
            return fake_response(b"", 204)
        if "soniox" in url:
            if request.get_method() == "POST":
                return json_response({"id": "x-1"}, status=201)
            if url.endswith("/transcript"):
                return json_response({"id": "x-1", "text": "hello"})
            return json_response({"id": "x-1", "status": "completed"})
        if "speechmatics" in url:
            if request.get_method() == "POST":
                return json_response({"id": "job-1"}, status=201)
            if url.endswith("/transcript?format=txt"):
                return fake_response(b"hello")
            return json_response({"job": {"id": "job-1", "status": "done"}})
        if "deepgram" in url:
            return json_response(
                {"results": {"channels": [{"alternatives": [{"transcript": "hello"}]}]}}
            )
        if "azure" in url:
            return json_response({"combinedPhrases": [{"text": "hello"}]})
        if "meta.ai" in url:
            return json_response({"transcript": "hello"})
        return json_response({"text": "hello"})

    return answer


@pytest.mark.parametrize(
    ("engine", "module", "name", "build"), _ENGINES, ids=[e[0] for e in _ENGINES]
)
def test_a_typed_model_id_is_sent_as_typed(monkeypatch, engine, module, name, build):
    sent: list = []
    monkeypatch.setattr(module, "open_request", _service(sent))

    assert build(TYPED).transcribe_batch(wav_seconds(1.0)) == "hello"

    assert any(_carries(request, TYPED) for request in sent), engine


@pytest.mark.parametrize(
    ("engine", "module", "name", "build"), _ENGINES, ids=[e[0] for e in _ENGINES]
)
def test_a_refused_typed_id_is_named_as_typed_by_hand(
    monkeypatch, engine, module, name, build
):
    monkeypatch.setattr(module, "open_request", _service([], refuse_model=TYPED))

    with pytest.raises(TranscriptionError) as raised:
        build(TYPED).transcribe_batch(wav_seconds(1.0))

    message = str(raised.value)
    assert f"'{TYPED}'" in message
    assert "typed by hand in Settings" in message
    assert name in message


@pytest.mark.parametrize(
    ("engine", "module", "name", "build"), _ENGINES, ids=[e[0] for e in _ENGINES]
)
def test_a_key_refusal_of_a_typed_id_does_not_blame_the_model(
    monkeypatch, engine, module, name, build
):
    monkeypatch.setattr(
        module, "open_request", _service([], refuse_model=TYPED, status=401)
    )

    with pytest.raises(TranscriptionError) as raised:
        build(TYPED).transcribe_batch(wav_seconds(1.0))

    assert "typed by hand" not in str(raised.value)


@pytest.mark.parametrize(
    ("engine", "module", "name", "build"), _ENGINES, ids=[e[0] for e in _ENGINES]
)
def test_a_refused_roster_model_says_nothing_about_typing(
    monkeypatch, engine, module, name, build
):
    roster_model = DEFAULT_REMOTE_MODELS[engine]
    # Azure names its models differently on the wire than in the roster.
    wire_model = AZURE_API_MODEL_NAMES.get(roster_model, roster_model)
    monkeypatch.setattr(module, "open_request", _service([], refuse_model=wire_model))

    with pytest.raises(TranscriptionError) as raised:
        build(roster_model).transcribe_batch(wav_seconds(1.0))

    assert "typed by hand" not in str(raised.value)


def test_a_typed_speechmatics_id_is_sent_with_melias_request(monkeypatch):
    sent: list = []
    monkeypatch.setattr(speechmatics_module, "open_request", _service(sent))

    SpeechmaticsTranscriber(
        "k" * 12, model=TYPED, poll_interval_s=0.0, language_mode="de"
    ).transcribe_batch(wav_seconds(1.0))

    job = next(r for r in sent if r.get_method() == "POST")
    config_part = job.data.split(b'name="config"', 1)[1]
    config = json.loads(config_part.split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0])
    transcription = config["transcription_config"]
    assert transcription["model"] == TYPED
    assert transcription["language"] == "multi"
    assert transcription["language_hints"] == ["de"]


def test_a_typed_azure_id_is_sent_as_typed_with_the_clean_style(monkeypatch):
    sent: list = []
    monkeypatch.setattr(azure_module, "open_request", _service(sent))

    AzureLlmSpeechTranscriber(
        "k" * 12,
        endpoint="https://res.cognitiveservices.azure.com",
        model="MAI-Transcribe-2.5",
    ).transcribe_batch(wav_seconds(1.0))

    body = sent[0].data
    definition = json.loads(
        body.split(b'name="definition"', 1)[1]
        .split(b"\r\n\r\n", 1)[1]
        .split(b"\r\n--", 1)[0]
    )
    assert definition["enhancedMode"]["model"] == "MAI-Transcribe-2.5"
    assert definition["enhancedMode"]["modelOptions"] == {"transcribeStyle": "clean"}


def test_a_typed_groq_id_is_sent_and_a_refusal_names_it(tmp_path):
    class _BadRequest(Exception):
        status_code = 400

    class _Transcriptions:
        def __init__(self):
            self.calls: list[dict] = []

        def create(self, **kwargs):
            self.calls.append(kwargs)
            raise _BadRequest(f"The model `{TYPED}` does not exist")

    transcriptions = _Transcriptions()

    class _Client:
        def __init__(self, **_kwargs):
            self.audio = type("Audio", (), {"transcriptions": transcriptions})()

    from stt_app.transcriber.groq_provider import GroqTranscriber

    wav = tmp_path / "a.wav"
    wav.write_bytes(wav_seconds(1.0))
    transcriber = GroqTranscriber("k" * 12, model=TYPED, groq_client_class=_Client)
    with pytest.raises(TranscriptionError) as raised:
        transcriber.transcribe_batch(str(wav))

    assert transcriptions.calls[0]["model"] == TYPED
    assert "typed by hand in Settings" in str(raised.value)


def test_a_typed_funasr_id_goes_into_the_run_task_and_a_failure_names_it():
    from unittest.mock import patch

    from test_funasr_provider import FakeWS, _event, _wav_bytes

    from stt_app.transcriber.funasr_provider import FunAsrTranscriber

    ws = FakeWS([_event("task-failed", error_message=f"Model not found: {TYPED}")])
    transcriber = FunAsrTranscriber(api_key="k" * 12, model=TYPED)
    with (
        patch.object(FunAsrTranscriber, "_connect", return_value=ws),
        pytest.raises(TranscriptionError) as raised,
    ):
        transcriber.transcribe_batch(_wav_bytes())

    assert json.loads(ws.sent_text[0])["payload"]["model"] == TYPED
    assert "typed by hand in Settings" in str(raised.value)
