"""Speechmatics, Mistral and the data-residency regions in the Settings dialog.

The backends came first, with no widget for any of their settings. A Save
rebuilds `AppSettings` from the widgets, so a field without one fell back to
its dataclass default and an untouched Save wrote that default over the
stored value -- a hand-set `"deepgram_region": "eu"` came back `us`.
"""

from __future__ import annotations

import pytest
from PySide6 import QtCore, QtWidgets

import stt_app.settings_dialog_remote as remote_module
from stt_app.config import SPEECHMATICS_MODELS
from stt_app.settings_dialog import SettingsDialog
from stt_app.settings_store import AppSettings, SettingsStore


class _SecretStore:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self._values = dict(values or {})

    def get_api_key(self, provider: str) -> str | None:
        return self._values.get(provider)

    def get_api_key_source(self, provider: str) -> str:
        return "keyring" if self._values.get(provider) else "none"

    def set_api_key(self, provider: str, api_key: str) -> None:
        self._values[provider] = api_key

    def delete_api_key(self, provider: str) -> None:
        self._values.pop(provider, None)


class _Logger:
    def diagnostics_text(self) -> str:
        return ""


def _dialog(
    tmp_path, settings: AppSettings, secrets: dict[str, str] | None = None
) -> tuple[SettingsDialog, SettingsStore, QtWidgets.QApplication]:
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    store = SettingsStore(tmp_path / "settings.json")
    store.save(settings)
    dialog = SettingsDialog(
        settings_store=store,
        secret_store=_SecretStore(secrets),
        app_logger=_Logger(),
    )
    return dialog, store, app


@pytest.mark.parametrize(
    ("field", "stored"),
    [
        ("deepgram_region", "eu"),
        ("assemblyai_region", "eu"),
        ("speechmatics_region", "us1"),
        ("speechmatics_model", "enhanced"),
    ],
)
def test_an_unchanged_save_keeps_a_stored_provider_setting(tmp_path, field, stored):
    assert getattr(AppSettings(), field) != stored, "the fixture must differ"
    dialog, store, app = _dialog(tmp_path, AppSettings(**{field: stored}))
    try:
        dialog._save()

        assert getattr(store.load(), field) == stored, (
            f"an untouched Save wrote {field} back to its default"
        )
        assert dialog._save_status_label.text() == "No settings changes"
    finally:
        dialog.deleteLater()
    _ = app


def test_a_save_records_the_keys_of_the_new_providers(tmp_path):
    dialog, store, app = _dialog(
        tmp_path,
        AppSettings(),
        secrets={
            "speechmatics": "sm-key",
            "mistral": "mi-key",
            "meta": "me-key",
            "openrouter": "or-key",
            "soniox": "so-key",
            "gemini": "ge-key",
        },
    )
    try:
        dialog.completion_beep_checkbox.setChecked(
            not dialog.completion_beep_checkbox.isChecked()
        )
        dialog._save()

        saved = store.load()
        assert saved.has_speechmatics_key is True
        assert saved.has_mistral_key is True
        assert saved.has_meta_key is True
        assert saved.has_openrouter_key is True
        assert saved.has_soniox_key is True
        assert saved.has_gemini_key is True
    finally:
        dialog.deleteLater()
    _ = app


def test_the_new_engines_have_a_label_models_and_a_key_row(tmp_path):
    dialog, _store, app = _dialog(tmp_path, AppSettings())
    try:
        for engine, label in (
            ("speechmatics", "Speechmatics"),
            ("mistral", "Mistral (Voxtral)"),
            ("meta", "Meta (Muse Voice)"),
            ("openrouter", "OpenRouter"),
            ("soniox", "Soniox"),
            ("gemini", "Google Gemini"),
        ):
            index = dialog.engine_combo.findData(engine)
            assert index >= 0, engine
            assert dialog.engine_combo.itemText(index) == label
            assert engine in dialog._provider_key_edits
            assert engine in dialog._provider_test_buttons

        dialog.engine_combo.setCurrentIndex(
            dialog.engine_combo.findData("speechmatics")
        )
        offered = [
            dialog.remote_model_combo.itemData(i)
            for i in range(dialog.remote_model_combo.count())
        ]
        assert offered == list(SPEECHMATICS_MODELS)
        assert dialog.remote_model_combo.isEnabled()
    finally:
        dialog.deleteLater()
    _ = app


def test_a_picked_speechmatics_model_and_region_are_saved(tmp_path):
    dialog, store, app = _dialog(tmp_path, AppSettings(engine="speechmatics"))
    try:
        dialog.remote_model_combo.setCurrentIndex(
            dialog.remote_model_combo.findData("enhanced")
        )
        dialog._on_remote_model_activated(dialog.remote_model_combo.currentIndex())
        combo = dialog._provider_region_combos["speechmatics"]
        combo.setCurrentIndex(combo.findData("au1"))
        deepgram = dialog._provider_region_combos["deepgram"]
        deepgram.setCurrentIndex(deepgram.findData("eu"))

        dialog._save()

        saved = store.load()
        assert saved.speechmatics_model == "enhanced"
        assert saved.speechmatics_region == "au1"
        assert saved.deepgram_region == "eu"
    finally:
        dialog.deleteLater()
    _ = app


def test_each_region_choice_says_what_it_guarantees(tmp_path):
    """The default AssemblyAI streaming host routes to the US or the EU, so
    it is not labelled US; Deepgram's default endpoint is "global"."""
    dialog, _store, app = _dialog(tmp_path, AppSettings())
    try:

        def choices(provider: str) -> list[tuple[str, str, str]]:
            combo = dialog._provider_region_combos[provider]
            return [
                (
                    combo.itemData(i),
                    combo.itemText(i),
                    str(combo.itemData(i, QtCore.Qt.ToolTipRole) or ""),
                )
                for i in range(combo.count())
            ]

        assemblyai = choices("assemblyai")
        assert [value for value, _label, _tip in assemblyai] == ["auto", "us", "eu"]
        assert assemblyai[0][1].startswith("Auto")
        assert "US or EU" in assemblyai[0][2]
        assert assemblyai[1][1] == "US region only"
        assert assemblyai[2][1] == "EU region only"
        deepgram = choices("deepgram")
        assert [value for value, _label, _tip in deepgram] == ["global", "eu"]
        assert deepgram[0][1].startswith("Global")
        assert all(tip for _value, _label, tip in [*assemblyai, *deepgram])
        assert all(tip for _value, _label, tip in choices("speechmatics"))
    finally:
        dialog.deleteLater()
    _ = app


def test_the_region_pickers_are_named_and_every_entry_says_region(tmp_path):
    """The row has no caption: an unlabelled "Automatic (default)" beside a key
    field did not say what is automatic."""
    dialog, _store, app = _dialog(tmp_path, AppSettings())
    try:
        assert set(dialog._provider_region_combos) == {
            "assemblyai",
            "deepgram",
            "speechmatics",
            "soniox",
        }
        for provider, combo in dialog._provider_region_combos.items():
            assert combo.accessibleName() == (
                f"{remote_module._remote_provider_label(provider)} region"
            )
            for index in range(combo.count()):
                assert "region" in combo.itemText(index), (provider, index)
    finally:
        dialog.deleteLater()
    _ = app


def test_the_region_pickers_share_one_width_and_the_key_fields_one_right_edge(
    tmp_path,
):
    dialog, _store, app = _dialog(tmp_path, AppSettings())
    try:
        dialog.show()
        dialog.tabs.setCurrentIndex(_providers_tab_index(dialog))
        app.processEvents()
        combos = dialog._provider_region_combos
        widths = {combo.width() for combo in combos.values()}
        assert len(widths) == 1, widths
        metrics = dialog.fontMetrics()
        longest = max(
            metrics.horizontalAdvance(combo.itemText(i))
            for combo in combos.values()
            for i in range(combo.count())
        )
        assert widths.pop() > longest
        rights = {
            provider: dialog._provider_key_edits[provider]
            .mapTo(dialog, QtCore.QPoint(0, 0))
            .x()
            + dialog._provider_key_edits[provider].width()
            for provider in combos
        }
        assert len(set(rights.values())) == 1, rights
    finally:
        dialog.hide()
        dialog.deleteLater()
    _ = app


def test_a_region_picked_and_saved_through_save_api_keys_is_kept(tmp_path):
    """The region sits on the Providers tab, so its own Save button must
    write it too, not only the dialog's Save."""
    dialog, store, app = _dialog(tmp_path, AppSettings())
    try:
        combo = dialog._provider_region_combos["assemblyai"]
        combo.setCurrentIndex(combo.findData("eu"))

        dialog._save_api_keys_only()

        assert store.load().assemblyai_region == "eu"
    finally:
        dialog.deleteLater()
    _ = app


@pytest.mark.parametrize(
    ("provider", "region"),
    [("assemblyai", "eu"), ("deepgram", "eu"), ("speechmatics", "us1")],
)
def test_the_connection_test_asks_the_region_the_dictation_uses(
    tmp_path, monkeypatch, provider, region
):
    received: dict[str, object] = {}

    class _Tester:
        def test_connection(self) -> tuple[bool, str]:
            return True, "ok"

    def _factory(**kwargs: object) -> object:
        received.update(kwargs)
        return _Tester()

    _real_factory, extras = remote_module._CONNECTION_TESTER_FACTORIES[provider]
    monkeypatch.setitem(
        remote_module._CONNECTION_TESTER_FACTORIES, provider, (_factory, extras)
    )
    dialog, _store, app = _dialog(tmp_path, AppSettings(), secrets={provider: "k"})
    try:
        combo = dialog._provider_region_combos[provider]
        combo.setCurrentIndex(combo.findData(region))
        snapshot = dialog._connection_test_snapshot(
            provider, dialog._provider_key_edits[provider]
        )

        tester, error = remote_module._build_connection_tester(provider, snapshot)

        assert error is None and tester is not None
        assert received.get("region") == region
    finally:
        dialog.deleteLater()
    _ = app


def test_mistral_connection_test_builds_the_mistral_transcriber(tmp_path):
    dialog, _store, app = _dialog(tmp_path, AppSettings(), secrets={"mistral": "k"})
    try:
        snapshot = dialog._connection_test_snapshot(
            "mistral", dialog._provider_key_edits["mistral"]
        )

        tester, error = remote_module._build_connection_tester("mistral", snapshot)

        assert error is None
        assert type(tester.__self__).__name__ == "MistralTranscriber"
    finally:
        dialog.deleteLater()
    _ = app


def test_meta_connection_test_builds_the_meta_transcriber(tmp_path):
    dialog, _store, app = _dialog(tmp_path, AppSettings(), secrets={"meta": "k"})
    try:
        snapshot = dialog._connection_test_snapshot(
            "meta", dialog._provider_key_edits["meta"]
        )

        tester, error = remote_module._build_connection_tester("meta", snapshot)

        assert error is None
        assert type(tester.__self__).__name__ == "MetaTranscriber"
    finally:
        dialog.deleteLater()
    _ = app


def test_gemini_connection_test_builds_the_gemini_transcriber(tmp_path):
    dialog, _store, app = _dialog(tmp_path, AppSettings(), secrets={"gemini": "k"})
    try:
        snapshot = dialog._connection_test_snapshot(
            "gemini", dialog._provider_key_edits["gemini"]
        )

        tester, error = remote_module._build_connection_tester("gemini", snapshot)

        assert error is None
        assert type(tester.__self__).__name__ == "GeminiTranscriber"
    finally:
        dialog.deleteLater()
    _ = app


def test_the_gemini_row_and_model_note_say_what_google_does_with_the_audio(tmp_path):
    """Google's terms differ by tier: unpaid use feeds its products, paid
    use does not, and the EEA, Switzerland and the UK get the paid terms
    either way. Said in the Providers row and where the engine is chosen."""
    dialog, _store, app = _dialog(tmp_path, AppSettings(), secrets={"gemini": "k"})
    try:
        tooltip = dialog._provider_key_edits["gemini"].toolTip()
        assert "free tier" in tooltip
        assert "paid tier it does not" in tooltip
        assert "EEA, Switzerland and the UK" in tooltip
        dialog.engine_combo.setCurrentIndex(dialog.engine_combo.findData("gemini"))
        app.processEvents()
        note = dialog.remote_model_note_label.text()
        assert note.startswith("Google's free tier uses the audio")
        assert "Providers tab" in note
    finally:
        dialog.deleteLater()
    _ = app


def test_openrouter_connection_test_builds_the_openrouter_transcriber(tmp_path):
    dialog, _store, app = _dialog(tmp_path, AppSettings(), secrets={"openrouter": "k"})
    try:
        snapshot = dialog._connection_test_snapshot(
            "openrouter", dialog._provider_key_edits["openrouter"]
        )

        tester, error = remote_module._build_connection_tester("openrouter", snapshot)

        assert error is None
        assert type(tester.__self__).__name__ == "OpenRouterTranscriber"
    finally:
        dialog.deleteLater()
    _ = app


def test_soniox_connection_test_builds_the_soniox_transcriber_for_its_region(
    tmp_path,
):
    dialog, _store, app = _dialog(
        tmp_path, AppSettings(soniox_region="eu"), secrets={"soniox": "k"}
    )
    try:
        snapshot = dialog._connection_test_snapshot(
            "soniox", dialog._provider_key_edits["soniox"]
        )

        tester, error = remote_module._build_connection_tester("soniox", snapshot)

        assert error is None
        assert type(tester.__self__).__name__ == "SonioxTranscriber"
        assert tester.__self__._base_url == "https://api.eu.soniox.com/v1"
    finally:
        dialog.deleteLater()
    _ = app


def test_soniox_region_is_saved_and_shown_in_the_providers_row(tmp_path):
    """The region picker sits beside the key field, not in a row of its own
    (a row more would make the tab scroll at the default size), and a save
    keeps the pick."""
    dialog, store, app = _dialog(tmp_path, AppSettings(soniox_region="jp"))
    try:
        combo = dialog._provider_region_combos["soniox"]
        assert combo.currentData() == "jp"
        key_edit = dialog._provider_key_edits["soniox"]
        assert combo.parentWidget() is key_edit.parentWidget()
        dialog._save()
        assert store.load().soniox_region == "jp"
    finally:
        dialog.deleteLater()
    _ = app


def test_the_openrouter_row_says_where_the_audio_goes(tmp_path):
    dialog, _store, app = _dialog(tmp_path, AppSettings())
    try:
        tooltip = dialog._provider_key_edits["openrouter"].toolTip()
        assert "sent to OpenRouter" in tooltip
        assert "forwards it to the vendor of the model" in tooltip
        assert dialog._provider_key_edits["meta"].toolTip() == ""
    finally:
        dialog.deleteLater()
    _ = app


def test_picking_a_region_moves_nothing_on_the_providers_tab(tmp_path):
    """Each region selector is always present and enabled, whatever the engine
    or the pick, so a pick cannot move the rows below it."""
    dialog, _store, app = _dialog(tmp_path, AppSettings())
    try:
        dialog.show()
        dialog.tabs.setCurrentIndex(_providers_tab_index(dialog))
        app.processEvents()

        def _below() -> tuple[int, int]:
            button = dialog.test_conn_button
            return (
                button.mapTo(dialog, button.rect().topLeft()).y(),
                dialog.save_api_keys_button.mapTo(
                    dialog, dialog.save_api_keys_button.rect().topLeft()
                ).y(),
            )

        before = _below()
        for provider, combo in dialog._provider_region_combos.items():
            for index in range(combo.count()):
                combo.setCurrentIndex(index)
                app.processEvents()
                assert combo.isVisible() and combo.isEnabled(), provider
                assert _below() == before, (provider, combo.itemData(index))
    finally:
        dialog.hide()
        dialog.deleteLater()
    _ = app


def _providers_tab_index(dialog: SettingsDialog) -> int:
    for index in range(dialog.tabs.count()):
        if dialog.tabs.tabText(index) == "Providers":
            return index
    raise AssertionError("no Providers tab")


def test_the_vocabulary_note_follows_the_speechmatics_model(tmp_path):
    """Melia 1 has no custom dictionary; Enhanced does. The note
    read the *local* model combo for every engine, so a remote engine whose
    models differ was described by a model it does not run."""
    dialog, _store, app = _dialog(tmp_path, AppSettings(engine="speechmatics"))
    try:

        def pick(model: str) -> str:
            dialog.remote_model_combo.setCurrentIndex(
                dialog.remote_model_combo.findData(model)
            )
            dialog._on_remote_model_activated(dialog.remote_model_combo.currentIndex())
            return dialog.vocabulary_support_label.text()

        assert "ignores the custom vocabulary" in pick("melia-1")
        enhanced = pick("enhanced")
        assert enhanced.startswith("Speechmatics uses the custom vocabulary")
        assert "ignores" not in enhanced
    finally:
        dialog.deleteLater()
    _ = app


def test_save_api_keys_records_the_keys_of_the_new_providers(tmp_path):
    dialog, store, app = _dialog(
        tmp_path, AppSettings(), secrets={"speechmatics": "sm-key"}
    )
    try:
        dialog._provider_key_edits["mistral"].setText("mi-key")

        dialog._save_api_keys_only()

        saved = store.load()
        assert saved.has_speechmatics_key is True
        assert saved.has_mistral_key is True
    finally:
        dialog.deleteLater()
    _ = app
