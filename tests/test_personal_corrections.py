from __future__ import annotations

import pytest
from conftest import (
    FakeCapture,
    FakeSettingsStore,
    FakeTextInserter,
    ImmediateExecutor,
    make_controller,
)

from stt_app.config import FALLBACK_HOTKEY
from stt_app.personal_corrections import apply_personal_corrections, parse_corrections
from stt_app.settings_store import AppSettings
from stt_app.transcriber.base import gap_marker
from stt_app.transcript_history import TranscriptHistoryStore


def test_corrects_whole_words_and_phrases_with_literal_case():
    rules = "   SPlonk  => Splunk\nGross Vater => Großvater\nC++ => C++20\n"
    text = "SPlonk, SPlonking, Gross Vater und C++. splonk stays."
    assert apply_personal_corrections(text, rules) == (
        "Splunk, SPlonking, Großvater und C++20. splonk stays."
    )


def test_prefers_the_longest_match_and_never_replaces_its_own_output():
    rules = "Acme => ACME\nAcme Office => Acme GmbH\nGmbH => Ltd"
    assert apply_personal_corrections("Acme Office und Acme", rules) == (
        "Acme GmbH und ACME"
    )


@pytest.mark.parametrize("rules", ["bad line", "test => ", " => test", "a=>b\na=>c"])
def test_invalid_rules_are_rejected_without_losing_dictation(rules):
    with pytest.raises(ValueError, match=r"Line \d+"):
        parse_corrections(rules)
    assert apply_personal_corrections("a bad line", rules) == "a bad line"


def test_previous_and_malformed_settings_default_to_no_corrections():
    assert AppSettings.from_dict({}).personal_corrections == ""
    assert (
        AppSettings.from_dict({"personal_corrections": None}).personal_corrections == ""
    )
    settings = AppSettings(personal_corrections="SPlonk => Splunk")
    assert AppSettings.from_dict(settings.to_dict()).personal_corrections == (
        settings.personal_corrections
    )


class _Provider:
    def __init__(self, result: str) -> None:
        self.result = result

    def transcribe_batch(self, _audio_source):
        return self.result


@pytest.mark.parametrize("flow", ["hotkey", "audio import"])
def test_batch_delivery_uses_corrected_result_in_the_app(flow, monkeypatch, tmp_path):
    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        personal_corrections="Splonk => Splunk",
        silence_gate_enabled=False,
        keep_transcript_in_clipboard=False,
    )
    history = TranscriptHistoryStore(tmp_path / "history.json")
    inserter = FakeTextInserter()
    controller, app = make_controller(
        settings_store=FakeSettingsStore(settings),
        history_store=history,
        text_inserter=inserter,
    )
    monkeypatch.setattr("stt_app.controller.AudioCapture", FakeCapture)
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda *_args, **_kwargs: _Provider("Open Splonk."),
    )
    try:
        if flow == "hotkey":
            controller._executor.shutdown(wait=False, cancel_futures=True)
            controller._executor = ImmediateExecutor()
            controller.start_recording()
            controller.stop_recording()
            app.processEvents()
            assert inserter.calls[0][0] == "Open Splunk."
        else:
            path = tmp_path / "speech.wav"
            path.write_bytes(b"RIFF")
            assert controller.transcribe_audio_file(str(path)) == (True, "Open Splunk.")
        assert [entry.text for entry in history.load()] == ["Open Splunk."]
    finally:
        controller.shutdown()


def test_batch_corrections_preserve_gap_markers():
    from stt_app.controller import DictationController

    gap = gap_marker(0, 10)
    settings = AppSettings(personal_corrections="text => transcript")
    assert DictationController._correct_completed_batch(f"Some {gap}", settings) == (
        f"Some {gap}"
    )


def test_streaming_batch_fallback_also_retains_the_original_words(monkeypatch):
    settings = AppSettings(personal_corrections="Splonk => Splunk")
    controller, app = make_controller(settings_store=FakeSettingsStore(settings))
    monkeypatch.setattr(
        "stt_app.controller.create_transcriber",
        lambda *_args, **_kwargs: _Provider("Open Splonk."),
    )
    ready = []
    controller.transcription_ready.connect(lambda _token, text: ready.append(text))
    try:
        job = controller._register_transcription_job(7, settings, "streaming")
        controller._transcribe_worker(7, b"RIFF", settings, job)
        app.processEvents()
        assert ready == ["Open Splonk."]
    finally:
        controller.shutdown()
