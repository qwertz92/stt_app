"""A cloud model id typed by hand is kept, sent as typed, and named when the
vendor refuses it.

A vendor's new model must be usable before the next release, but the app must
never change the user's model on its own. So a typed id survives a load and a
save unchanged, goes out with the request shape of the engine's default
model, and a vendor's refusal of the request that carries the id, with a
status and a detail about the model, says which id it was and that this app
version was not tested with it. An upload, a poll, a fetch, a timeout or a
refusal about something else gets no such sentence. Every request here goes
to a fake `open_request` or a fake SDK; nothing reaches the network.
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
    offered_listed_model,
    remote_model_choice,
    request_shape_model,
    supports_custom_vocabulary,
)
from stt_app.settings_store import _REMOTE_MODEL_FIELDS, SettingsStore
from stt_app.transcriber import azure_provider as azure_module
from stt_app.transcriber import deepgram_provider as deepgram_module
from stt_app.transcriber import elevenlabs_provider as elevenlabs_module
from stt_app.transcriber import gemini_provider as gemini_module
from stt_app.transcriber import meta_provider as meta_module
from stt_app.transcriber import mistral_provider as mistral_module
from stt_app.transcriber import openai_provider as openai_module
from stt_app.transcriber import soniox_provider as soniox_module
from stt_app.transcriber import speechmatics_provider as speechmatics_module
from stt_app.transcriber._http_utils import recovered_text_suffix
from stt_app.transcriber.azure_provider import AzureLlmSpeechTranscriber
from stt_app.transcriber.base import (
    TranscriptionError,
    mark_model_refusal,
    names_a_typed_model,
    typed_model_note,
)
from stt_app.transcriber.deepgram_provider import DeepgramTranscriber
from stt_app.transcriber.elevenlabs_provider import ElevenLabsTranscriber
from stt_app.transcriber.gemini_provider import GeminiTranscriber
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


@pytest.mark.parametrize("value", ["", "   ", None, 5, ["gpt-transcribe"]])
def test_damaged_values_fall_to_the_default(value):
    assert remote_model_choice("openai", value) == DEFAULT_REMOTE_MODELS["openai"]


# Every id an earlier release offered in an engine's roster, read from the git
# history of `config.py` on 2026-12-08. A stored one of these is the app's own
# old choice, never the user's typed id: it must be current or retired with a
# successor, or it would be kept and sent as if the user had typed it.
EVERY_ROSTER_ID_EVER_OFFERED = {
    "assemblyai": (
        "assemblyai-stt-3-7",
        "best",
        "nano",
        "slam-1",
        "universal",
        "universal-2",
        "universal-3-5-pro",
        "universal-3-pro",
    ),
    "azure": (
        "mai-transcribe-1",
        "mai-transcribe-1.5",
        "mai-transcribe-2",
        "mai-transcribe-2.5",
    ),
    "deepgram": ("nova-2", "nova-3"),
    "elevenlabs": ("scribe_v1", "scribe_v2", "scribe_v3"),
    "funasr": ("fun-asr-realtime",),
    "gemini": ("gemini-3.5-transcribe", "gemini-transcribe-1"),
    "groq": ("whisper-large-v3", "whisper-large-v3-turbo"),
    "meta": ("muse-voice-transcribe-1.0",),
    "mistral": (
        "voxtral-mini-2602",
        "voxtral-mini-transcribe-3-0",
        "voxtral-small-transcribe-3",
        "voxtral-small-transcribe-3-0",
    ),
    "openai": (
        "gpt-4o-mini-transcribe",
        "gpt-4o-transcribe",
        "gpt-transcribe",
        "whisper-1",
    ),
    "soniox": ("stt-async-v6",),
    "speechmatics": ("enhanced", "melia-1", "standard"),
}


@pytest.mark.parametrize(
    ("engine", "model"),
    [
        (engine, model)
        for engine, models in EVERY_ROSTER_ID_EVER_OFFERED.items()
        for model in models
    ],
)
def test_every_id_ever_offered_is_current_or_retired_with_a_successor(engine, model):
    assert not is_typed_remote_model(engine, model)
    assert remote_model_choice(engine, model) in REMOTE_MODEL_ROSTERS[engine]


def test_the_list_of_ids_ever_offered_covers_every_engine_and_current_id():
    # A roster change must extend the list above, or the test above cannot
    # notice a dropped id.
    assert set(EVERY_ROSTER_ID_EVER_OFFERED) == set(REMOTE_MODEL_ROSTERS)
    for engine, roster in REMOTE_MODEL_ROSTERS.items():
        assert set(roster) <= set(EVERY_ROSTER_ID_EVER_OFFERED[engine]), engine
        assert set(RETIRED_REMOTE_MODELS.get(engine, {})) <= set(
            EVERY_ROSTER_ID_EVER_OFFERED[engine]
        ), engine


@pytest.mark.parametrize(
    ("engine", "value", "known"),
    [
        ("openai", "GPT-Transcribe", "gpt-transcribe"),
        ("deepgram", " Nova-3 ", "nova-3"),
        ("assemblyai", "BEST", "assemblyai-stt-3-7"),
        ("openai", "Whisper-1", "gpt-transcribe"),
    ],
)
def test_an_id_differing_only_in_case_or_spaces_is_the_known_id(engine, value, known):
    assert remote_model_choice(engine, value) == known
    assert not is_typed_remote_model(engine, value)


@pytest.mark.parametrize(
    ("engine", "model", "offered"),
    [
        # A family prefix ends at a separator: these are newer ids.
        ("mistral", "voxtral-mini-2612", True),
        ("mistral", "voxtral-small-2701", True),
        ("deepgram", "nova-20", True),
        ("groq", "whisper-large-v10", True),
        ("groq", "whisper-large-v4", True),
        ("deepgram", "nova-4", True),
        ("openai", "gpt-transcribe-2", True),
        ("soniox", "stt-async-v7", True),
        # Older families, their variants and their historic dated ids.
        ("deepgram", "nova-2", False),
        ("deepgram", "nova-2-medical", False),
        ("groq", "whisper-large-v2", False),
        ("mistral", "voxtral-mini-2507", False),
        ("openai", "gpt-4o-transcribe-diarize", False),
        ("soniox", "stt-async-v5", False),
    ],
)
def test_an_older_family_prefix_ends_at_a_separator(engine, model, offered):
    assert offered_listed_model(engine, model) is offered


def test_a_typed_id_is_not_lower_cased_or_corrected():
    assert remote_model_choice("azure", "MAI-Transcribe-3") == "MAI-Transcribe-3"
    assert remote_model_choice("assemblyai", "AssemblyAI-STT-4") == "AssemblyAI-STT-4"


def test_the_azure_roster_id_and_the_retired_ones_are_never_typed_ids():
    """`MAI-Transcribe-2.5` is the roster model since 2026-12-09 (its documented
    spelling differs from the stored id only by case); `MAI-Transcribe-2` and
    the two before it are retired and end at 2.5, so a hand-typed one is moved,
    not sent as typed. Only an id the app does not know stays typed."""
    for value in ("MAI-Transcribe-2.5", "mai-transcribe-2.5 "):
        assert not is_typed_remote_model("azure", value)
        assert remote_model_choice("azure", value) == "mai-transcribe-2.5"
    for value in ("MAI-Transcribe-2", "mai-transcribe-1.5", "MAI-Transcribe-1"):
        assert not is_typed_remote_model("azure", value)
        assert remote_model_choice("azure", value) == "mai-transcribe-2.5"
    assert is_typed_remote_model("azure", "MAI-Transcribe-3")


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
        language_modes_for_selection("azure", "mai-transcribe-2.5")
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
    (
        "gemini",
        gemini_module,
        "Google Gemini",
        lambda m: GeminiTranscriber("k" * 12, model=m),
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
        if "generativelanguage" in url:
            return json_response(
                {
                    "status": "completed",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [{"type": "text", "text": "hello"}],
                        }
                    ],
                }
            )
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
    assert "is not one this app version was tested with" in message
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

    assert "tested with" not in str(raised.value)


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

    assert "tested with" not in str(raised.value)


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
        model="MAI-Transcribe-3",
    ).transcribe_batch(wav_seconds(1.0))

    body = sent[0].data
    definition = json.loads(
        body.split(b'name="definition"', 1)[1]
        .split(b"\r\n\r\n", 1)[1]
        .split(b"\r\n--", 1)[0]
    )
    assert definition["enhancedMode"]["model"] == "MAI-Transcribe-3"
    assert definition["enhancedMode"]["modelOptions"] == {"transcribeStyle": "clean"}


@pytest.mark.parametrize("status", [403, 408, 413, 429, 500, 503])
def test_a_groq_sdk_error_with_another_status_does_not_blame_the_model(
    tmp_path, status
):
    # The REST engines read no body for a 429, so only an SDK error, whose
    # text is its own message, shows that the status alone keeps a 429 off.
    class _SdkError(Exception):
        status_code = status

    class _Transcriptions:
        def create(self, **_kwargs):
            raise _SdkError("The model is overloaded or you lack access to model")

    class _Client:
        def __init__(self, **_kwargs):
            self.audio = type("Audio", (), {"transcriptions": _Transcriptions()})()

    from stt_app.transcriber.groq_provider import GroqTranscriber

    wav = tmp_path / "a.wav"
    wav.write_bytes(wav_seconds(1.0))
    transcriber = GroqTranscriber("k" * 12, model=TYPED, groq_client_class=_Client)

    message = _message(lambda: transcriber.transcribe_batch(str(wav)))

    assert _NOTE not in message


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
    assert "is not one this app version was tested with" in str(raised.value)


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
    assert "is not one this app version was tested with" in str(raised.value)


# --- The sentence only for a refusal of the model -------------------------
# Reviewer probes of 2026-12-08: each of these failures got the sentence and
# blamed a model the vendor never refused.

_NOTE = "not one this app version was tested with"


def _message(call) -> str:
    with pytest.raises(TranscriptionError) as raised:
        call()
    return str(raised.value)


def test_a_400_about_the_audio_does_not_blame_a_typed_model(monkeypatch):
    def answer(request, timeout=None, **_kwargs):
        raise http_error(
            request.full_url,
            400,
            b'{"error": {"message": "Audio file is too short. Minimum audio'
            b' length is 0.1 seconds.", "code": "audio_too_short"}}',
        )

    monkeypatch.setattr(openai_module, "open_request", answer)

    message = _message(
        lambda: OpenAITranscriber("k" * 12, model=TYPED).transcribe_batch(
            wav_seconds(1.0)
        )
    )

    assert "Audio file is too short" in message
    assert _NOTE not in message


def test_a_timeout_whose_text_contains_the_id_does_not_blame_it(monkeypatch):
    def answer(request, timeout=None, **_kwargs):
        raise TimeoutError("OpenAI request timed out after 120 seconds.")

    monkeypatch.setattr(openai_module, "open_request", answer)

    message = _message(
        lambda: OpenAITranscriber("k" * 12, model="out").transcribe_batch(
            wav_seconds(1.0)
        )
    )

    assert _NOTE not in message


def test_a_status_poll_404_after_the_job_was_accepted_does_not_blame_it(
    monkeypatch,
):
    def answer(request, timeout=None, **_kwargs):
        if request.get_method() == "POST":
            return json_response({"id": "job-1"}, status=201)
        if request.get_method() == "DELETE":
            return fake_response(b"", 204)
        raise http_error(
            request.full_url, 404, b'{"code": 404, "error": "Job not found"}'
        )

    monkeypatch.setattr(speechmatics_module, "open_request", answer)

    message = _message(
        lambda: SpeechmaticsTranscriber(
            "k" * 12, model=TYPED, poll_interval_s=0.0
        ).transcribe_batch(wav_seconds(1.0))
    )

    assert _NOTE not in message


def test_an_upload_refusal_does_not_blame_the_model(monkeypatch):
    def answer(request, timeout=None, **_kwargs):
        raise http_error(request.full_url, 400, b'{"message": "File too large"}')

    monkeypatch.setattr(soniox_module, "open_request", answer)

    message = _message(
        lambda: SonioxTranscriber(
            "k" * 12, model=TYPED, poll_interval_s=0.0
        ).transcribe_batch(wav_seconds(1.0))
    )

    assert _NOTE not in message
    assert "File too large The" not in message


def test_the_sentence_follows_a_full_stop(monkeypatch):
    def answer(request, timeout=None, **_kwargs):
        raise http_error(
            request.full_url, 400, b'{"error": {"message": "invalid model"}}'
        )

    monkeypatch.setattr(openai_module, "open_request", answer)

    message = _message(
        lambda: OpenAITranscriber("k" * 12, model=TYPED).transcribe_batch(
            wav_seconds(1.0)
        )
    )

    assert f"invalid model. The model id '{TYPED}' is {_NOTE}" in message
    assert "typed" not in message


def test_a_funasr_task_failing_after_it_started_does_not_blame_the_model():
    from unittest.mock import patch

    from test_funasr_provider import FakeWS, _event, _wav_bytes

    from stt_app.transcriber.funasr_provider import FunAsrTranscriber

    ws = FakeWS(
        [
            _event("task-started"),
            _event("task-failed", error_message="Model overloaded, try again"),
        ]
    )
    transcriber = FunAsrTranscriber(api_key="k" * 12, model=TYPED)
    with (
        patch.object(FunAsrTranscriber, "_connect", return_value=ws),
        pytest.raises(TranscriptionError) as raised,
    ):
        transcriber.transcribe_batch(_wav_bytes())

    assert _NOTE not in str(raised.value)


def test_the_note_quotes_at_most_80_printable_characters():
    note = typed_model_note("openai", "evil\x1b[31m\n" + "x" * 200, "OpenAI")

    quoted = note.split("'")[1]
    assert len(quoted) <= 80
    assert quoted.isprintable()
    assert quoted.startswith("evil[31m")


def test_on_a_multi_part_failure_the_note_follows_the_vendor_text():
    class _PartedTranscriber:
        _typed_model_note = typed_model_note("openai", TYPED, "OpenAI")

        @names_a_typed_model
        def transcribe_batch(self, _audio):
            error = TranscriptionError(
                "Transcribing part 2 of 3 failed: invalid model"
                + recovered_text_suffix(["hello there"], "")
            )
            mark_model_refusal(error, "invalid model")
            raise error

    message = _message(lambda: _PartedTranscriber().transcribe_batch(b""))

    assert message == (
        "Transcribing part 2 of 3 failed: invalid model. "
        f"{typed_model_note('openai', TYPED, 'OpenAI')}"
        ' Received before the failure: "hello there"'
    )


# The two tests above with vendor texts that do say "model": only the request
# scope keeps the sentence off (second review of 2026-12-08: moving the mark
# onto Soniox's shared POST helper or Speechmatics' whole request left every
# test green).


def test_an_upload_refusal_naming_a_model_does_not_blame_it(monkeypatch):
    def answer(request, timeout=None, **_kwargs):
        raise http_error(
            request.full_url,
            400,
            b'{"message": "File too large for the transcription model"}',
        )

    monkeypatch.setattr(soniox_module, "open_request", answer)

    message = _message(
        lambda: SonioxTranscriber(
            "k" * 12, model=TYPED, poll_interval_s=0.0
        ).transcribe_batch(wav_seconds(1.0))
    )

    assert "File too large" in message
    assert _NOTE not in message


def test_a_status_poll_404_naming_a_model_does_not_blame_it(monkeypatch):
    def answer(request, timeout=None, **_kwargs):
        if request.get_method() == "POST":
            return json_response({"id": "job-1"}, status=201)
        if request.get_method() == "DELETE":
            return fake_response(b"", 204)
        raise http_error(
            request.full_url,
            404,
            b'{"code": 404, "error": "Job not found: model queue"}',
        )

    monkeypatch.setattr(speechmatics_module, "open_request", answer)

    message = _message(
        lambda: SpeechmaticsTranscriber(
            "k" * 12, model=TYPED, poll_interval_s=0.0
        ).transcribe_batch(wav_seconds(1.0))
    )

    assert _NOTE not in message


_STATUS_ENGINES = {
    "openai": (openai_module, OpenAITranscriber),
    "deepgram": (deepgram_module, DeepgramTranscriber),
    "mistral": (mistral_module, MistralTranscriber),
}


@pytest.mark.parametrize("status", [403, 408, 413, 429, 500, 503])
@pytest.mark.parametrize("engine", sorted(_STATUS_ENGINES))
def test_a_refusal_with_another_status_does_not_blame_the_model(
    monkeypatch, engine, status
):
    # Access, timeout, size, quota and outage answers often name the model;
    # only 400, 404 and 422 can be about an unknown one.
    module, transcriber_class = _STATUS_ENGINES[engine]

    def answer(request, timeout=None, **_kwargs):
        raise http_error(
            request.full_url,
            status,
            b'{"error": {"message": "The model is overloaded or you lack'
            b' access to model"}}',
        )

    monkeypatch.setattr(module, "open_request", answer)

    message = _message(
        lambda: transcriber_class("k" * 12, model=TYPED).transcribe_batch(
            wav_seconds(1.0)
        )
    )

    assert _NOTE not in message
