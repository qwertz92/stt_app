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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("äh das ist ähm gut.", "das ist gut."),
        ("äh, das ist, ähm, gut.", "das ist, gut."),
        ("A äh ähm B", "A B"),
        ("A,ähm, B", "A, B"),
        ("„ähm“", ""),
        ('"Ja" äh "nein"', '"Ja" "nein"'),
        ("'Ja' ähm 'nein'", "'Ja' 'nein'"),
        ("»Ja« äh »nein«", "»Ja« »nein«"),
        ("«Ja» äh «nein»", "«Ja» «nein»"),
        ('Er sagte "Ja" ähm. äh weiter', 'Er sagte "Ja". weiter'),
        ('Er sagte "ähm. äh" weiter', "Er sagte weiter"),
        ("A (»äh«) B", "A B"),
        ("Er sagt:«ähm»", "Er sagt:"),
        ("A « ähm » B", "A B"),
        ("A « oui » äh « non »", "A « oui » « non »"),
        ("»Ja« Danach »ähm« weiter.", "»Ja« Danach weiter."),
        ("»Ja« Danach »ähm. äh« weiter.", "»Ja« Danach weiter."),
        ("«Ja» «ähm» weiter.", "«Ja» weiter."),
        ('Sagte,"äh" und ging.', "Sagte, und ging."),
        ('A " yes " äh " no "', 'A " yes " " no "'),
        ('Er schrieb "Hinweis:" äh "Weiter".', 'Er schrieb "Hinweis:" "Weiter".'),
        ("Er schrieb »Hinweis:« äh »Weiter«.", "Er schrieb »Hinweis:« »Weiter«."),
        ('"Ja äh wirklich" und dann "ähm" weiter.', '"Ja wirklich" und dann weiter.'),
        ("»Ja äh wirklich« und dann »ähm« weiter.", "»Ja wirklich« und dann weiter."),
        ("Verschachtelt: »Eine «ähm» Frage«.", "Verschachtelt: »Eine Frage«."),
        ("« oui » « ähm » B", "« oui » B"),
        ("« oui äh non » äh « ici »", "« oui non » « ici »"),
        ("It's 'good' äh 'fine'.", "It's 'good' 'fine'."),
        ("'Ja,' äh 'nein'", "'Ja,' 'nein'"),
        ('A "äh" äh "B"', 'A "B"'),
        ('"Ja äh" äh "nein"', '"Ja" "nein"'),
        ('"ja" äh "äh nein"', '"ja" "nein"'),
        ('A "äh" "äh" B', "A B"),
        ("Er sagt „äh ja ähm“.", "Er sagt „ja“."),
        ("(äh ja ähm)", "(ja)"),
        ("Es ist Hans' äh Fahrrad.", "Es ist Hans' Fahrrad."),
        ("The students' äh papers arrived.", "The students' papers arrived."),
        ('Ein 12" Display, "Ja" äh "nein".', 'Ein 12" Display, "Ja" "nein".'),
        ('„Ja" äh "nein"', '„Ja" "nein"'),
        ("\u201aäh\u2018", ""),
        ("\u2018äh\u2019", ""),
        ("\u2018yes\u2019 äh \u2018no\u2019", "\u2018yes\u2019 \u2018no\u2019"),
        ("Il a dit « oui », äh « ensuite ».", "Il a dit « oui », « ensuite »."),
        ("Il a dit « oui », puis « äh ».", "Il a dit « oui », puis."),
        ("Il a dit « oui äh », puis « äh ».", "Il a dit « oui », puis."),
        ("»Er fragte äh «Wieso?» und ging.«", "»Er fragte «Wieso?» und ging.«"),
        ("»Er fragte äh« und ging.", "»Er fragte« und ging."),
        ("« äh oui »", "« oui »"),
        ("«\u202fäh\u202f»", ""),
        ("Il dit «\u202fäh\u202f»\u202f!", "Il dit\u202f!"),
        ("Oui, äh\xa0?", "Oui\xa0?"),
        ("«\xa0oui\xa0», äh «\xa0non\xa0».", "«\xa0oui\xa0», «\xa0non\xa0»."),
        ("„ähm.“", ""),
        ('A "ähm," B', "A B"),
        ("So, „äh!“, weiter.", "So, weiter."),
        ("A (ähm!). B", "A. B"),
        ("(ähm)", ""),
        ("ähm …", ""),
        ("A ähm…", "A…"),
        ("Hallo! ähm… Weiter.", "Hallo! Weiter."),
        ("Hallo! ähm. Weiter.", "Hallo! Weiter."),
        ("A (ähm) B", "A B"),
        ("Hallo(äh)Welt", "Hallo Welt"),
        ("Hallo[äh]Welt", "Hallo Welt"),
        ("Hallo„äh“Welt", "Hallo Welt"),
        ("Hallo(„äh“)Welt", "Hallo Welt"),
        ("Hallo(äh) Welt", "Hallo Welt"),
        ("Hallo (äh)Welt", "Hallo Welt"),
        ("Cafe\u0301(äh)Creme", "Cafe\u0301 Creme"),
        (
            "\u041f\u0440\u0438\u0432\u0435\u0442(äh)\u043c\u0438\u0440",
            "\u041f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440",
        ),
        ("Hallo(äh)[äh]Welt", "Hallo Welt"),
        ("Guten Tag(äh). Weiter", "Guten Tag. Weiter"),
        ("\u4f60\u597d(äh)\u4e16\u754c", "\u4f60\u597d\u4e16\u754c"),
        ("\u4f60\u597d(äh)World", "\u4f60\u597dWorld"),
        (
            "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35(äh)\u0e04\u0e23\u0e31\u0e1a",
            "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u0e04\u0e23\u0e31\u0e1a",
        ),
        ("A [ähm, äh] B", "A B"),
        ("A ähm, äh B!", "A B!"),
        ("So ähm.", "So."),
        ("ähm. Das bleibt.", "Das bleibt."),
        ("äh ähm!", ""),
        ("ähnlich, zäh, Äh, ähmchen", "ähnlich, zäh, Äh, ähmchen"),
        ("a  b\näh c  d\n  e", "a  b\nc  d\n  e"),
        ("A\nähm\nB", "A\n\nB"),
        ("A, ähm. B", "A. B"),
        ("Eins ähm zwei und hm", "1 2 und äh"),
    ],
)
def test_removals_only_clean_up_their_own_boundaries(text, expected):
    from stt_app.personal_corrections import format_corrections

    rules = format_corrections(
        {"äh": "", "ähm": "", "Eins": "1", "zwei": "2", "hm": "äh"}
    )
    assert apply_personal_corrections(text, rules) == expected


def test_removal_keeps_sentences_and_unicode_words_intact():
    from stt_app.personal_corrections import format_corrections

    rules = format_corrections({"Ähm": "", "Äh": "", "क": "", "e": "", "s": ""})
    assert (
        apply_personal_corrections("Hallo! Ähm. Äh. Weiter.", rules) == "Hallo! Weiter."
    )
    assert apply_personal_corrections("का नाम क", rules) == "का नाम"
    assert apply_personal_corrections("e\u0301 reste", rules) == "e\u0301 reste"
    assert apply_personal_corrections("a\u0308s", rules) == "a\u0308s"


def test_removal_preserves_an_intervening_sentence_boundary():
    from stt_app.personal_corrections import format_corrections

    rules = format_corrections({"ähm": "", "Äh": ""})
    assert (
        apply_personal_corrections("Das ist gut ähm! Äh, wir gehen.", rules)
        == "Das ist gut! wir gehen."
    )
    assert apply_personal_corrections("A ähm! Äh. Äh. B", rules) == "A! B"


def test_wrapped_filler_sentences_do_not_leave_empty_brackets():
    from stt_app.personal_corrections import format_corrections

    rules = format_corrections({"ähm": "", "äh": ""})
    assert apply_personal_corrections("A (ähm. äh). B", rules) == "A. B"


def test_shorter_match_remains_valid_before_a_combining_character():
    rules = "ist e => Y\nist => X"
    assert apply_personal_corrections("ist e\u0301", rules) == "X e\u0301"


def test_removals_round_trip_without_turning_broken_legacy_rules_into_deletions():
    from stt_app.personal_corrections import format_corrections

    pairs = {"a => b": "x", "ähm": "", "z": "A, B => C"}
    assert parse_corrections(format_corrections(pairs)) == pairs
    assert apply_personal_corrections("ähm", "ähm => ") == "ähm"
    assert (
        apply_personal_corrections("a => b ähm z", format_corrections(pairs))
        == "x A, B => C"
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


def test_only_fillers_do_not_paste_or_report_an_empty_model_response(
    monkeypatch, tmp_path
):
    from stt_app.personal_corrections import format_corrections

    settings = AppSettings(
        hotkey=FALLBACK_HOTKEY,
        personal_corrections=format_corrections({"Ähm": "", "äh": ""}),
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
        lambda *_args, **_kwargs: _Provider("Ähm, äh."),
    )
    try:
        path = tmp_path / "speech.wav"
        path.write_bytes(b"RIFF")
        assert controller.transcribe_audio_file(str(path)) == (
            False,
            "Personal Corrections removed all text.",
        )
        assert history.load() == []
        controller._executor.shutdown(wait=False, cancel_futures=True)
        controller._executor = ImmediateExecutor()
        controller.start_recording()
        controller.stop_recording()
        app.processEvents()
        assert inserter.calls == []
        assert history.load() == []
        assert controller._overlay.states[-1] == (
            "Done",
            "Personal Corrections removed all text.",
        )
        assert not controller._last_failed_wav_bytes
    finally:
        controller.shutdown()
