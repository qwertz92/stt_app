"""Settings dialog: persistence mixin (split from settings_dialog.py)."""

from __future__ import annotations

import dataclasses
from contextlib import nullcontext
from dataclasses import replace

from PySide6 import QtCore, QtGui, QtWidgets

from .config import (
    CONCURRENT_TRANSCRIPTION_MODE_INSERT,
    DEFAULT_AZURE_ENDPOINT,
    DEFAULT_CANCEL_HOTKEY,
    DEFAULT_COMPLETION_BEEP_TONE,
    DEFAULT_CONCURRENT_TRANSCRIPTION_MODE,
    DEFAULT_CUSTOM_API_MODE,
    DEFAULT_CUSTOM_VOCABULARY,
    DEFAULT_DISPLAY_TIMEZONE,
    DEFAULT_ENGINE,
    DEFAULT_HOTKEY,
    DEFAULT_INSERT_TARGET,
    DEFAULT_LANGUAGE_MODE,
    DEFAULT_LOCAL_ONNX_DEVICE,
    DEFAULT_MODE,
    DEFAULT_OVERLAY_CORNER,
    DEFAULT_PASTE_MODE,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    DEFAULT_START_BEEP_TONE,
    REMOTE_MODEL_LIST_ENGINES,
)
from .history_ui_actions import (
    confirm_history_limit_reduction,
    history_limit_is_reduced,
    require_confirmed_history_reduction,
)
from .hotkey import parse_hotkey
from .persistence import lock_for_path
from .secret_store import (
    ENDPOINT_KEY_PROVIDERS,
    PartialCredentialChangeError,
    credential_endpoint,
    credential_key_redactor,
)
from .settings_dialog_helpers import (
    _CONCURRENT_MODE_IMMEDIATE_UI_VALUE,
    _REMOTE_API_KEY_PROVIDERS,
    _app_hotkey_to_qt_hotkey_text,
    _hotkeys_conflict,
    _qt_hotkey_sequence_to_app_hotkey,
    remote_model_values,
)
from .settings_store import (
    _REMOTE_REGION_FIELDS,
    LISTED_MODEL_ENGINES,
    AppSettings,
    custom_endpoint_identity,
    listed_custom_models,
    listed_models,
    normalize_local_onnx_device,
)
from .transcriber._http_utils import key_redactor


class _StagedFallbackWriteError(RuntimeError):
    """The opt-in committed, but the staged keys could not be stored."""


def _merged_lists(
    stored: dict[str, tuple[str, ...]],
    populated: dict[str, tuple[str, ...]],
    edited: dict[str, tuple[str, ...]],
) -> dict[str, tuple[str, ...]]:
    """The stored per-engine lists with only this dialog's changed engines applied."""
    merged = dict(stored)
    for engine in set(populated) | set(edited):
        if edited.get(engine) == populated.get(engine):
            continue
        if engine in edited:
            merged[engine] = edited[engine]
        else:
            merged.pop(engine, None)
    return merged


def _with_model_lists(
    target: AppSettings, source: AppSettings | None, engines: set[str]
) -> AppSettings:
    """Copy or remove the saved list for each affected provider."""
    updates = {}
    roster = engines.intersection(REMOTE_MODEL_LIST_ENGINES)
    if roster:
        discovered = dict(target.discovered_models)
        for engine in roster:
            if source is not None and (models := source.discovered_models.get(engine)):
                discovered[engine] = models
            else:
                discovered.pop(engine, None)
        updates["discovered_models"] = discovered
    if "openrouter" in engines:
        updates["openrouter_models"] = source.openrouter_models if source else ()
    if "custom" in engines:
        updates["custom_models"] = source.custom_models if source else ()
        updates["custom_models_endpoint"] = (
            source.custom_models_endpoint if source else ""
        )
    return replace(target, **updates) if updates else target


class _PersistenceMixin:
    def _populate(self, settings: AppSettings) -> None:
        self._populate_setting_widgets(settings)
        self._populate_views(settings)
        # What the widgets show now is what is stored: nothing is unsaved.
        self._mark_unsaved_changes_clean()

    def _populate_setting_widgets(self, settings: AppSettings) -> None:
        """Every setting widget, and the notes and states that follow them.

        This half touches nothing a running job owns -- it sets only what the
        user could set by hand while the job runs -- so a Discard can run it
        while dialog-owned work is active, where the whole reload waits
        (`_discard_unsaved_edits_while_busy`).
        """
        # The baseline every "did the user edit this?" question is answered
        # against, recorded here because this is the one place that writes all
        # the widgets. `_loaded_settings` cannot serve that: a save assigns it
        # the *merged* object, which absorbs a value the widgets never showed.
        # See `_dialog_edits_over_stored` for what that cost.
        self._populated_settings = settings
        self._approved_custom_key_command: tuple[str, str] | None = None
        self.hotkey_edit.setKeySequence(
            QtGui.QKeySequence(_app_hotkey_to_qt_hotkey_text(settings.hotkey))
        )
        self.cancel_hotkey_edit.setKeySequence(
            QtGui.QKeySequence(_app_hotkey_to_qt_hotkey_text(settings.cancel_hotkey))
        )
        self.show_overlay_hotkey_edit.setKeySequence(
            QtGui.QKeySequence(
                _app_hotkey_to_qt_hotkey_text(
                    str(getattr(settings, "show_overlay_hotkey", "") or "")
                )
            )
        )
        self.repaste_hotkey_edit.setKeySequence(
            QtGui.QKeySequence(
                _app_hotkey_to_qt_hotkey_text(
                    str(getattr(settings, "repaste_hotkey", "") or "")
                )
            )
        )
        # Model Dir must be set before refreshing the model combo so it can
        # scan the correct directory for cached models.
        blocker = QtCore.QSignalBlocker(self.model_dir_edit)
        self.model_dir_edit.setText(settings.model_dir or "")
        del blocker
        # The inventory already known for this Model Dir, or none: a Discard
        # while a download runs repaints no inventory view afterwards, and an
        # empty list would take every checkmark off the downloaded models.
        self._refresh_model_combo(selected=settings.model_size)
        self.vad_checkbox.setChecked(settings.vad_enabled)
        self.model_speech_detection_checkbox.setChecked(
            settings.model_speech_detection_enabled
        )
        self._populate_microphone_combo(
            str(getattr(settings, "input_device_name", "") or "")
        )
        self.keep_microphone_warm_checkbox.setChecked(
            bool(getattr(settings, "keep_microphone_warm", False))
        )
        self.vad_threshold_spin.setValue(float(settings.vad_energy_threshold))
        self.silence_gate_checkbox.setChecked(
            bool(getattr(settings, "silence_gate_enabled", False))
        )
        self.silence_gate_threshold_spin.setValue(
            float(
                getattr(
                    settings,
                    "silence_gate_threshold",
                    DEFAULT_SILENCE_GATE_THRESHOLD,
                )
            )
        )
        self.start_beep_checkbox.setChecked(settings.start_beep_enabled)
        self._select_combo_data(self.start_beep_tone_combo, settings.start_beep_tone)
        self.completion_beep_checkbox.setChecked(
            bool(getattr(settings, "completion_beep_enabled", False))
        )
        self._select_combo_data(
            self.completion_beep_tone_combo,
            str(
                getattr(
                    settings,
                    "completion_beep_tone",
                    DEFAULT_COMPLETION_BEEP_TONE,
                )
            ),
        )
        self.tray_middle_click_checkbox.setChecked(
            bool(getattr(settings, "tray_middle_click_toggle", True))
        )
        self.save_wav_checkbox.setChecked(settings.save_last_wav)
        self.save_all_recordings_checkbox.setChecked(settings.save_all_recordings)
        self.recordings_dir_edit.setText(settings.recordings_dir or "")
        self.recordings_max_spin.setValue(int(settings.recordings_max_count))
        self.history_max_spin.setValue(int(settings.history_max_items))
        self._select_combo_data(
            self.history_timezone_combo,
            str(getattr(settings, "display_timezone", DEFAULT_DISPLAY_TIMEZONE)),
        )
        self._select_combo_data(self.overlay_corner_combo, settings.overlay_corner)
        self.keep_clipboard_checkbox.setChecked(settings.keep_transcript_in_clipboard)
        self.insecure_key_storage_checkbox.setChecked(
            bool(getattr(settings, "allow_insecure_key_storage", False))
        )
        self.offline_mode_checkbox.setChecked(settings.offline_mode)
        self.keep_onnx_model_loaded_checkbox.setChecked(
            bool(getattr(settings, "keep_onnx_model_loaded", False))
        )
        device_index = self.local_onnx_device_combo.findData(
            normalize_local_onnx_device(
                getattr(settings, "local_onnx_device", DEFAULT_LOCAL_ONNX_DEVICE)
            )
        )
        if device_index >= 0:
            self.local_onnx_device_combo.setCurrentIndex(device_index)
        self._select_combo_data(self.engine_combo, settings.engine)
        self._select_combo_data(self.mode_combo, settings.mode)
        concurrent_mode = str(
            getattr(
                settings,
                "concurrent_transcription_mode",
                DEFAULT_CONCURRENT_TRANSCRIPTION_MODE,
            )
        )
        if concurrent_mode == CONCURRENT_TRANSCRIPTION_MODE_INSERT and bool(
            getattr(settings, "immediate_background_insert", False)
        ):
            concurrent_mode = _CONCURRENT_MODE_IMMEDIATE_UI_VALUE
        self._select_combo_data(self.concurrent_mode_combo, concurrent_mode)
        self._update_mode_availability()
        self._update_language_availability(preferred_mode=settings.language_mode)
        self.custom_vocabulary_edit.setPlainText(
            str(getattr(settings, "custom_vocabulary", DEFAULT_CUSTOM_VOCABULARY))
        )
        self._set_personal_corrections(settings.personal_corrections)
        self._update_local_model_runtime_warning()
        self._update_local_onnx_device_row()
        self._update_custom_vocabulary_note()
        self._select_combo_data(self.paste_mode_combo, settings.paste_mode)
        self._select_combo_data(
            self.insert_target_combo,
            str(getattr(settings, "insert_target", DEFAULT_INSERT_TARGET)),
        )
        self._remote_model_values.update(
            {
                **remote_model_values(settings),
            }
        )
        # A previous save may have replaced a key but failed to update
        # settings.json. Keep its old list hidden even if Settings reloads.
        model_lists = _with_model_lists(
            settings, None, self._pending_model_list_key_changes
        )
        self._custom_models_by_endpoint = (
            {
                custom_endpoint_identity(model_lists.custom_models_endpoint): tuple(
                    model_lists.custom_models
                )
            }
            if model_lists.custom_models
            else {}
        )
        self._custom_fetched_models = listed_custom_models(model_lists)
        self._openrouter_fetched_models = listed_models(model_lists, "openrouter")
        self._discovered_models = dict(model_lists.discovered_models)
        if hasattr(self, "azure_endpoint_edit"):
            blocker = QtCore.QSignalBlocker(self.azure_endpoint_edit)
            self.azure_endpoint_edit.setText(
                getattr(settings, "azure_endpoint", DEFAULT_AZURE_ENDPOINT) or ""
            )
            del blocker
        if hasattr(self, "custom_endpoint_edit"):
            endpoint = custom_endpoint_identity(settings.custom_endpoint)
            if endpoint != getattr(self, "_custom_models_endpoint_shown", ""):
                self._model_list_notes.pop("custom", None)
            self._custom_models_endpoint_shown = endpoint
            for field, value in (
                (self.custom_endpoint_edit, settings.custom_endpoint),
                (self.custom_key_command_edit, settings.custom_key_command),
            ):
                blocker = QtCore.QSignalBlocker(field)
                field.setText(value or "")
                del blocker
            blocker = QtCore.QSignalBlocker(self.custom_api_mode_combo)
            self._select_combo_data(
                self.custom_api_mode_combo, settings.custom_api_mode
            )
            del blocker
        for provider, combo in getattr(self, "_provider_region_combos", {}).items():
            blocker = QtCore.QSignalBlocker(combo)
            self._select_combo_data(
                combo, getattr(settings, _REMOTE_REGION_FIELDS[provider])
            )
            del blocker
        self._model_list_notes.clear()
        self._model_list_auth = {
            engine: self._model_list_auth_from(self._models_fetch_snapshot(engine))
            for engine in LISTED_MODEL_ENGINES + REMOTE_MODEL_LIST_ENGINES
            if self._fetched_models_for(engine)
            or (engine == "custom" and self._custom_models_by_endpoint)
        }
        self._update_remote_model_selector()
        self._update_engine_indicator()
        self._refresh_secret_store_options_ui()
        self._refresh_provider_key_statuses()

    def _populate_views(self, settings: AppSettings) -> None:
        """What the running jobs own: the connection-test marks and line,
        the Import tab's pickers, the local inventory views and both history
        lists. A reload waits while such a job runs (`reload_from_store`)."""
        self._import_model_values.update(
            {
                "local": settings.model_size,
                **remote_model_values(settings),
            }
        )
        # A new visit: the pickers below start from the settings again.
        self._import_language_chosen = False
        if hasattr(self, "import_engine_combo"):
            self._select_combo_data(self.import_engine_combo, settings.engine)
            self._update_import_model_selector()
            self._update_import_language_selector(preferred_mode=settings.language_mode)
            self._update_import_engine_note()

        if not self._prime_local_model_views_from_available_cache():
            self._show_local_model_unverified_state(
                "Open Models or Benchmark to verify local model availability in the background."
            )
        self._refresh_history_list(force=True)
        self._refresh_benchmark_history_list()
        self._restore_provider_connection_test_labels()

    def _select_combo_data(self, combo: QtWidgets.QComboBox, value: str) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _dialog_edits_over_stored(
        self,
        settings: AppSettings,
        stored: AppSettings,
    ) -> AppSettings:
        """The user's edits, applied on top of what is on disk right now.

        A save rebuilds `AppSettings` from widget state, so it carries a value
        for every field -- including ones this dialog does not own and cannot
        have edited. Writing that whole object reverts whatever another window
        changed while Settings was open. Three such fields were handled by
        hand (`_OVERLAY_OWNED_FIELDS` plus `language_mode`); `history_max_items`
        is a fourth, written by the standalone History dialog's own limit
        control, and it is the one with teeth: the reverted limit then trims
        the transcript store. Measured before this -- raise the limit to 800 in
        the History dialog, dictate up to 700 entries, press Save in the
        untouched Settings window, and the next dictation destroyed 201
        transcripts.

        So the field list is derived rather than maintained: a field the widget
        state agrees with the snapshot the widgets were populated from is not
        an edit, whatever the file says now. The three hand-handled fields
        still are handled by hand, because they must also survive the *other*
        direction -- a field this dialog never reads back would otherwise be
        written as its dataclass default.

        The baseline is `_populated_settings`, not `_loaded_settings`, and the
        difference is the whole merge holding for exactly one save. A save ends
        by assigning `_loaded_settings = settings`, and `settings` is the
        *merged* object, so the snapshot absorbed the external 800 while the
        spin box kept showing 500. The second save then read that 500 as a
        genuine edit and wrote it: measured on the real store, two saves in one
        dialog session with nothing touched between them deleted 200
        transcripts, behind one prompt naming a limit the user never chose --
        and reverted silently whenever the history was smaller than the limit.

        `_populated_settings` is therefore written in exactly three places, and
        every one of them is a moment at which what the widgets show becomes
        settled: `_populate`, the History tab's programmatic move of the limit
        spin box, and the end of a successful save. The save is the one that is
        easy to leave out, and leaving it out breaks the opposite direction --
        an edit could then never be taken back within a session, because the
        widget would agree with the dialog-open value again and count as no
        edit. Both directions have their own test.
        """
        edited = {
            field.name: getattr(settings, field.name)
            for field in dataclasses.fields(AppSettings)
            if getattr(settings, field.name)
            != getattr(self._populated_settings, field.name)
        }
        # A concurrent save must never pair one URL with another URL's IDs.
        if "custom_models" in edited or "custom_models_endpoint" in edited:
            edited["custom_models"] = settings.custom_models
            edited["custom_models_endpoint"] = settings.custom_models_endpoint
        if "discovered_models" in edited:
            # One list per engine, refreshed one engine at a time: only the
            # engines this dialog refreshed replace the stored lists, so a
            # list another instance saved meanwhile for another engine stays.
            edited["discovered_models"] = _merged_lists(
                stored.discovered_models,
                self._populated_settings.discovered_models,
                settings.discovered_models,
            )
        return replace(stored, **edited) if edited else stored

    def _settings_match_stored_values(
        self,
        settings: AppSettings,
        stored: AppSettings,
    ) -> bool:
        """Would saving this change the file?

        Against what is on disk *now*, not against `_loaded_settings`, which is
        the snapshot from when the dialog was opened. The overlay writes
        `overlay_opacity_percent`, `overlay_always_on_top` and `language_mode`
        to the store while the dialog is open, and the save deliberately reads
        exactly those three back from the store -- so comparing them with the
        snapshot reported a change this dialog had not made. Measured: moving
        the overlay's opacity slider and then pressing Save without touching
        anything rewrote the file with the bytes already in it, reported
        "Settings saved", and had the controller unregister and re-register all
        four global hotkeys.
        """
        if settings == stored:
            return True
        return replace(
            settings,
            recordings_dir=self._recordings_dir_compare_value(settings.recordings_dir),
        ) == replace(
            stored,
            recordings_dir=self._recordings_dir_compare_value(stored.recordings_dir),
        )

    def _refresh_secret_store_options_ui(self) -> None:
        """Preview the selected storage mode without mutating SecretStore."""
        enabled = self.insecure_key_storage_checkbox.isChecked()
        persisted = bool(
            getattr(self._loaded_settings, "allow_insecure_key_storage", False)
        )
        if enabled != persisted:
            action = "enabled" if enabled else "disabled"
            self.key_storage_status_label.setStyleSheet("color: #b26a00;")
            self.key_storage_status_label.setText(
                f"Insecure key fallback will be {action} when you save."
            )
            self._refresh_provider_key_statuses()
            return
        if enabled:
            self.key_storage_status_label.setStyleSheet("color: #b26a00;")
            self.key_storage_status_label.setText(
                "Insecure key fallback is enabled. "
                "If secure storage fails, keys are saved in plain text."
            )
        elif not self.key_storage_status_label.text().startswith("Could not store"):
            self.key_storage_status_label.setStyleSheet("color: #555;")
            self.key_storage_status_label.setText(
                "Credential Manager only (recommended)."
            )
        self._refresh_provider_key_statuses()

    def _active_insecure_key_storage(self) -> bool:
        return bool(
            getattr(
                self._secret_store,
                "insecure_fallback_enabled",
                self._loaded_settings.allow_insecure_key_storage,
            )
        )

    def _apply_committed_secret_store_options(self, enabled: bool) -> None:
        """Publish the merged option to credential readers after settings commit."""
        setter = getattr(self._secret_store, "set_insecure_fallback_enabled", None)
        if callable(setter) and enabled != self._active_insecure_key_storage():
            setter(enabled)

    def _persist_provider_key_changes(
        self,
    ) -> tuple[dict[str, bool], list[str], list[str], dict[str, str], dict[str, str]]:
        """Persist pending key edits and report which providers changed.

        The provider names matter, not just "something changed": the controller
        only has to rebuild a runtime that actually uses the changed key.
        """
        errors: list[str] = []
        changed: list[str] = []
        completed: set[str] = set()
        edits: dict[str, tuple[str, str]] = {}
        for provider in _REMOTE_API_KEY_PROVIDERS:
            key_field = self._provider_key_edits.get(provider)
            if key_field is None:
                continue
            value = key_field.text().strip()
            if value or provider in self._provider_pending_clear:
                edits[provider] = (self._provider_label(provider), value)

        endpoint_setter = getattr(self._secret_store, "set_endpoint_api_key", None)
        endpoint_routes = {}
        saved = self._loaded_settings
        if callable(endpoint_setter):
            try:
                saved = self._load_settings_for_edit()
            except OSError:
                if ENDPOINT_KEY_PROVIDERS.intersection(edits):
                    return (
                        {},
                        ["Could not read the saved endpoints. Retry the key changes."],
                        [],
                        {},
                        {},
                    )
            for provider in ENDPOINT_KEY_PROVIDERS:
                field = f"{provider}_endpoint"
                shown = self._provider_endpoint_shown(provider) or ""
                populated = getattr(self._populated_settings, field)
                current = getattr(saved, field)
                # An untouched route merges onto the current settings. Read
                # key availability for that route, not for the stale widget.
                endpoint_routes[provider] = current if shown == populated else shown
                shown_route = credential_endpoint(provider, shown)
                if (
                    provider in edits
                    and shown_route == credential_endpoint(provider, populated)
                    and shown_route != credential_endpoint(provider, current)
                ):
                    label = self._provider_label(provider)
                    errors.append(
                        f"{label}: The saved endpoint changed. Review the endpoint before saving its key."
                    )
            if errors:
                return {}, errors, [], {}, {}

        enabled = self.insecure_key_storage_checkbox.isChecked()
        if enabled == self._populated_settings.allow_insecure_key_storage:
            # This dialog may have opened before another save disabled fallback.
            # Saving a key alone must use the active mode in that case.
            enabled = self._active_insecure_key_storage()
        use_for_save = getattr(
            self._secret_store, "use_insecure_fallback_for_save", None
        )
        with (
            use_for_save(enabled)
            if callable(use_for_save)
            else nullcontext({}) as staged
        ):
            for provider, (label, value) in edits.items():
                possibly_changed = False
                try:
                    if value and provider in endpoint_routes:
                        possibly_changed = endpoint_setter(
                            provider,
                            value,
                            self._provider_endpoint_shown(provider) or "",
                        )
                    elif value:
                        possibly_changed = self._secret_store.set_api_key(
                            provider, value
                        )
                    else:
                        self._secret_store.delete_api_key(provider)
                except Exception as exc:
                    action = label if value else f"{label} delete"
                    redact = key_redactor(short_secrets=(value,))
                    errors.append(f"{action}: {redact(str(exc))}")
                    if not isinstance(exc, PartialCredentialChangeError):
                        continue
                else:
                    if provider in staged:
                        if possibly_changed:
                            changed.append(provider)
                        continue
                    completed.add(provider)
                changed.append(provider)
            keys = {
                provider: self._stored_api_key(
                    provider, endpoint=endpoint_routes.get(provider), settings=saved
                )
                for provider in _REMOTE_API_KEY_PROVIDERS
            }
            model_keys = {
                provider: self._resolve_api_key(
                    provider, self._provider_key_edits[provider]
                )
                for provider in self._model_list_auth
            }

        for provider in changed:
            label, value = edits[provider]
            if provider in completed:
                if value:
                    key_field = self._provider_key_edits[provider]
                    with QtCore.QSignalBlocker(key_field):
                        key_field.clear()
                self._provider_pending_clear.discard(provider)
            try:
                self._clear_provider_connection_test(provider)
            except Exception:
                errors.append(f"{label}: Could not reset the connection test status.")

        self._pending_model_list_key_changes.update(
            set(changed).intersection(LISTED_MODEL_ENGINES + REMOTE_MODEL_LIST_ENGINES)
        )
        for provider, api_key in model_keys.items():
            self._invalidate_model_list_if_auth_changed(provider, api_key=api_key)
        self._refresh_provider_key_statuses()
        self._update_import_engine_note()
        return (
            {provider: bool(key) for provider, key in keys.items()},
            errors,
            changed,
            staged,
            endpoint_routes,
        )

    def _show_key_storage_result(self, errors: list[str], changed: bool) -> None:
        if errors:
            self.key_storage_status_label.setStyleSheet("color: #b71c1c;")
            # Suggest checking the box only while it is unchecked. A failed
            # save leaves the committed storage mode in effect.
            advice = (
                "Insecure fallback was selected for this save; each key's "
                "detail says what happened. "
                if self.insecure_key_storage_checkbox.isChecked()
                else "Enable insecure fallback storage or retry. "
            )
            self.key_storage_status_label.setText(
                "Could not store some API keys in Credential Manager. "
                + advice
                + " | ".join(errors)
            )
            return
        if changed:
            self.key_storage_status_label.setStyleSheet("color: #1b5e20;")
            self.key_storage_status_label.setText("API key storage updated.")
        else:
            self.key_storage_status_label.setStyleSheet("color: #555;")
            self.key_storage_status_label.setText("No API key changes to save.")

    def _load_settings_for_edit(self) -> AppSettings:
        load = getattr(self._settings_store, "load_for_edit", self._settings_store.load)
        return load()

    def _commit_dialog_edits(
        self,
        widget_settings: AppSettings,
        key_changes: list[str],
        staged_keys: dict[str, str],
        endpoint_key_routes: dict[str, str],
        *,
        keys_only: bool = False,
        confirmed_history_count: int | None = None,
    ) -> tuple[AppSettings, AppSettings, bool, set[str]]:
        """Read, merge and write under the same in-process settings path lock."""
        if staged_keys:
            self._commit_insecure_storage_opt_in(
                widget_settings, staged_keys, key_changes
            )
            widget_settings = replace(
                widget_settings,
                **{f"has_{provider}_key": True for provider in staged_keys},
            )
        edits_finite_limit = (
            widget_settings.history_max_items > 0
            and widget_settings.history_max_items
            != self._populated_settings.history_max_items
        )
        history_path = (
            getattr(self._history_store, "path", None) if edits_finite_limit else None
        )
        settings_path = getattr(self._settings_store, "path", None)
        history_lock = (
            lock_for_path(history_path) if history_path is not None else nullcontext()
        )
        settings_lock = (
            lock_for_path(settings_path) if settings_path is not None else nullcontext()
        )
        # Audio imports hold the history lock while reading the committed limit.
        with history_lock, settings_lock:
            stored_settings = self._load_settings_for_edit()
            updated = self._dialog_edits_over_stored(
                widget_settings, stored_settings
            ).with_legacy_key_routes(stored_settings)
            if edits_finite_limit:
                require_confirmed_history_reduction(
                    self._history_store,
                    stored_settings.history_max_items,
                    updated.history_max_items,
                    confirmed_history_count,
                )
            # Endpoint and helper fields can merge independently. A command
            # may only go to the route approved in one complete configuration.
            merged_pair = self._custom_key_command_pair(
                updated.custom_endpoint, updated.custom_key_command
            )
            if all(merged_pair) and merged_pair not in (
                self._custom_key_command_pair(
                    stored_settings.custom_endpoint, stored_settings.custom_key_command
                ),
                self._custom_key_command_pair(
                    widget_settings.custom_endpoint, widget_settings.custom_key_command
                ),
            ):
                raise ValueError(
                    "Review the saved Base URL and Key Command. Another save "
                    "changed the custom endpoint configuration."
                )
            # A key flag is meaningful only for the route it was read for.
            for provider, read_route in endpoint_key_routes.items():
                flag = f"has_{provider}_key"
                route_matches = credential_endpoint(
                    provider, read_route
                ) == credential_endpoint(
                    provider, getattr(updated, f"{provider}_endpoint")
                )
                flag_source = widget_settings if route_matches else stored_settings
                updated = replace(updated, **{flag: getattr(flag_source, flag)})
            changed_list_engines = set()
            for engine in LISTED_MODEL_ENGINES + REMOTE_MODEL_LIST_ENGINES:
                region = _REMOTE_REGION_FIELDS.get(engine)
                routing_fields = [region] if region else []
                if engine == "custom":
                    routing_fields.append("custom_key_command")
                key_flag = f"has_{engine}_key"
                fallback_changed_key = (
                    stored_settings.allow_insecure_key_storage
                    != updated.allow_insecure_key_storage
                    and getattr(stored_settings, key_flag) != getattr(updated, key_flag)
                )
                list_uses_committed_routing = all(
                    getattr(widget_settings, field) == getattr(updated, field)
                    for field in routing_fields
                ) and (
                    engine != "custom"
                    or custom_endpoint_identity(widget_settings.custom_endpoint)
                    == custom_endpoint_identity(updated.custom_endpoint)
                )
                auth_routing_changed = any(
                    getattr(stored_settings, field) != getattr(updated, field)
                    for field in routing_fields
                )
                if not list_uses_committed_routing:
                    endpoint_changed = engine == "custom" and (
                        custom_endpoint_identity(updated.custom_endpoint)
                        != custom_endpoint_identity(stored_settings.custom_endpoint)
                    )
                    # Preserve a newer route's list only if this save still
                    # commits that same route without a new credential write.
                    if (
                        auth_routing_changed
                        or endpoint_changed
                        or engine in key_changes
                        or fallback_changed_key
                    ):
                        updated = _with_model_lists(updated, None, {engine})
                        changed_list_engines.add(engine)
                    else:
                        updated = _with_model_lists(updated, stored_settings, {engine})
                    continue
                if (
                    engine in self._pending_model_list_key_changes
                    or fallback_changed_key
                    or auth_routing_changed
                ):
                    source = None if keys_only else widget_settings
                    updated = _with_model_lists(updated, source, {engine})
                    changed_list_engines.add(engine)
            changed = not self._settings_match_stored_values(updated, stored_settings)
            if changed:
                self._settings_store.save(updated)
        self._apply_committed_secret_store_options(updated.allow_insecure_key_storage)
        self._pending_model_list_key_changes.clear()
        return stored_settings, updated, changed, changed_list_engines

    def _commit_insecure_storage_opt_in(
        self,
        widget_settings: AppSettings,
        staged: dict[str, str],
        key_changes: list[str],
    ) -> None:
        """Accept only the opt-in before writing staged plaintext credentials."""
        # Do not ask the keyring while the settings lock is held. This covers
        # only credentials the opt-in makes usable, not secure edits made
        # independently during this save.
        saved = self._load_settings_for_edit()
        existing_fallback = {
            provider
            for provider in _REMOTE_API_KEY_PROVIDERS
            if getattr(widget_settings, f"has_{provider}_key")
            and self._stored_key_source(
                provider,
                endpoint=getattr(saved, f"{provider}_endpoint", None),
                settings=saved,
            )
            == "insecure-disabled"
        }
        path = getattr(self._settings_store, "path", None)
        affected: set[str] = set()
        with lock_for_path(path) if path is not None else nullcontext():
            stored = self._load_settings_for_edit()
            consent = stored
            if not stored.allow_insecure_key_storage:
                # These keys already exist and become usable as soon as the
                # option takes effect. Staged keys are absent from this read.
                newly_available = {
                    provider
                    for provider in existing_fallback
                    if not getattr(stored, f"has_{provider}_key")
                    and (
                        provider not in ENDPOINT_KEY_PROVIDERS
                        or credential_endpoint(
                            provider, getattr(saved, f"{provider}_endpoint")
                        )
                        == credential_endpoint(
                            provider, getattr(stored, f"{provider}_endpoint")
                        )
                    )
                }
                affected = newly_available.intersection(
                    LISTED_MODEL_ENGINES + REMOTE_MODEL_LIST_ENGINES
                )
                consent = replace(
                    stored,
                    allow_insecure_key_storage=True,
                    **{f"has_{provider}_key": True for provider in newly_available},
                )
                consent = _with_model_lists(consent, None, affected)
                self._settings_store.save(consent)

        self._apply_committed_secret_store_options(consent.allow_insecure_key_storage)
        self._loaded_settings = consent
        self._populated_settings = replace(
            self._populated_settings, allow_insecure_key_storage=True
        )
        self._mark_widgets_clean((self.insecure_key_storage_checkbox,))
        self._pending_model_list_key_changes.update(affected)
        redact = credential_key_redactor(*staged.values())
        try:
            self._secret_store.commit_staged_fallback_keys(staged)
        except Exception as exc:
            if not key_changes:
                # With other key changes the save handler sends this signal.
                self.settings_changed.emit()
            raise _StagedFallbackWriteError(
                "Insecure storage was enabled, but API keys could not be stored. "
                f"Retry to save the remaining changes. {redact(str(exc))}"
            ) from None
        key_changes.extend(
            provider for provider in staged if provider not in key_changes
        )
        self.provider_keys_changed.emit(list(staged))
        self._pending_model_list_key_changes.update(
            set(staged).intersection(LISTED_MODEL_ENGINES + REMOTE_MODEL_LIST_ENGINES)
        )
        for provider in staged:
            with QtCore.QSignalBlocker(self._provider_key_edits[provider]):
                self._provider_key_edits[provider].clear()
            self._provider_pending_clear.discard(provider)
            try:
                self._clear_provider_connection_test(provider)
            except Exception:
                # The credential has already been published.
                self._settings_perf_logger.warning(
                    "A provider connection test status could not be reset"
                )
        self._refresh_provider_key_statuses()
        self._update_import_engine_note()

    @staticmethod
    def _settle_staged_key_flags(
        widget_settings: AppSettings, committed: AppSettings, staged: dict[str, str]
    ) -> AppSettings:
        return (
            replace(
                widget_settings,
                **{
                    f"has_{provider}_key": getattr(committed, f"has_{provider}_key")
                    for provider in staged
                },
            )
            if staged
            else widget_settings
        )

    def _show_custom_key_command_route_issue(self) -> bool:
        issue = self._custom_key_command_route_issue()
        if issue is None:
            return False
        self.key_storage_status_label.setStyleSheet("color: #b71c1c;")
        self.key_storage_status_label.setText(issue)
        self._set_bottom_status(issue, "#b71c1c")
        self._save_status_timer.start()
        return True

    def _save_api_keys_only(self) -> None:
        if self._show_custom_key_command_route_issue():
            return
        key_states, key_storage_errors, changed, staged, endpoint_key_routes = (
            self._persist_provider_key_changes()
        )
        if changed:
            # Report the credential change before any settings signal below, so
            # the controller drops a transcriber holding the previous key even
            # when the rest of this save fails.
            self.provider_keys_changed.emit(list(changed))
        metadata_changed = self.insecure_key_storage_checkbox.isChecked() != bool(
            getattr(self._loaded_settings, "allow_insecure_key_storage", False)
        )
        self._show_key_storage_result(
            key_storage_errors, bool(changed) or metadata_changed
        )
        if key_storage_errors:
            # Credential backends are not transactional. If another provider
            # was updated before a later operation failed, invalidate cached
            # transcribers even though settings metadata is left untouched.
            if changed:
                self.settings_changed.emit()
            return

        # What this path reads out of the widgets, listed once: it is both what
        # gets written and what the edit baseline must become afterwards. Built
        # on `_populated_settings`, the baseline `_dialog_edits_over_stored`
        # diffs against, so every field this path does not touch is equal to it
        # by construction, counts as no edit, and leaves whatever is on disk
        # alone. Built on `_loaded_settings` instead, a key save following a
        # settings save would carry that save's merged values and write them
        # over a third window's newer ones.
        widget_settings = replace(
            self._populated_settings,
            allow_insecure_key_storage=self.insecure_key_storage_checkbox.isChecked(),
            has_openai_key=key_states["openai"],
            has_deepgram_key=key_states["deepgram"],
            has_assemblyai_key=key_states["assemblyai"],
            has_groq_key=key_states["groq"],
            has_elevenlabs_key=key_states["elevenlabs"],
            has_azure_key=key_states["azure"],
            has_funasr_key=key_states["funasr"],
            has_custom_key=key_states["custom"],
            has_speechmatics_key=key_states["speechmatics"],
            has_mistral_key=key_states["mistral"],
            has_meta_key=key_states["meta"],
            has_openrouter_key=key_states["openrouter"],
            has_soniox_key=key_states["soniox"],
            has_gemini_key=key_states["gemini"],
            azure_endpoint=self.azure_endpoint_edit.text().strip(),
            custom_endpoint=self.custom_endpoint_edit.text().strip(),
            custom_api_mode=self._custom_api_mode_shown(),
            custom_key_command=self.custom_key_command_edit.text().strip(),
            # The region selectors sit on the Providers tab, so its own Save
            # writes them as well.
            assemblyai_region=self._region_shown("assemblyai"),
            deepgram_region=self._region_shown("deepgram"),
            speechmatics_region=self._region_shown("speechmatics"),
            soniox_region=self._region_shown("soniox"),
        )
        try:
            stored_settings, updated, settings_changed, cleared_lists = (
                self._commit_dialog_edits(
                    widget_settings,
                    changed,
                    staged,
                    endpoint_key_routes,
                    keys_only=True,
                )
            )
        except Exception as exc:
            self.key_storage_status_label.setStyleSheet("color: #b71c1c;")
            if isinstance(exc, _StagedFallbackWriteError):
                self.key_storage_status_label.setText(str(exc))
            else:
                failure = (
                    "API keys may have changed, but key metadata could not be persisted"
                    if changed
                    else "Could not save provider settings"
                )
                self.key_storage_status_label.setText(f"{failure}: {exc}")
            if changed:
                self.settings_changed.emit()
            return
        if settings_changed:
            self._clear_changed_provider_connection_tests(stored_settings, updated)
        self._loaded_settings = updated
        widget_settings = self._settle_staged_key_flags(
            widget_settings, updated, staged
        )
        self._advance_populated_settings(
            _with_model_lists(widget_settings, updated, cleared_lists)
        )
        self._refresh_secret_store_options_ui()
        # Only what this path wrote is settled; an edit elsewhere in the
        # dialog is still unsaved and must stay marked as such.
        self._mark_widgets_clean(
            (
                *self._provider_key_edits.values(),
                self._provider_pending_clear,
                self.insecure_key_storage_checkbox,
                self.azure_endpoint_edit,
                self.custom_endpoint_edit,
                self.custom_key_command_edit,
                self.custom_api_mode_combo,
                *self._provider_region_combos.values(),
            ),
            cleared_model_lists=cleared_lists,
        )
        if changed or settings_changed:
            self.settings_changed.emit()

    # Settings the overlay writes to the store itself, with no widget in this
    # dialog: the Pinned button and the opacity slider. A save rebuilds
    # `AppSettings` from widget state, so anything not read back here reverts
    # to the dataclass default -- and `overlay_always_on_top` defaults to True,
    # so every Settings save re-pinned an overlay the user had deliberately
    # unpinned. The opacity was already read back by hand in one of the two
    # save paths and not the other; one list so a third such field cannot be
    # remembered in one place and forgotten in the other.
    # `pending_model_moves` is the same kind of field: `main` clears it after the
    # tray showed the notice, and a save must neither drop nor resurrect it.
    _OVERLAY_OWNED_FIELDS = (
        "overlay_opacity_percent",
        "overlay_always_on_top",
        "pending_model_moves",
    )

    def _advance_populated_settings(self, widget_settings: AppSettings) -> None:
        """Re-record the edit baseline from the values a save just read out.

        A save settles the selections the widgets represent. For language
        this is the choice the combo remembers, including when it displays a
        fallback for the current engine. Leaving the baseline at the
        dialog-open snapshot makes an edit permanent for the
        session: set a checkbox, save, change your mind, set it back, and the
        second save sees the box agreeing with the baseline again, calls it no
        edit, and writes nothing. Measured on `tray_middle_click_toggle`.

        ``widget_settings`` must be the pre-merge object and must describe the
        widget selections, since the merge does not update the widgets.
        """
        self._populated_settings = widget_settings

    def _language_mode_shown(self) -> str:
        """The combo's own value, with no deference to what is on disk."""
        return str(self.language_combo.currentData() or DEFAULT_LANGUAGE_MODE)

    def _language_mode_selected(self) -> str:
        """The language choice before an engine-specific fallback is displayed."""
        shown = self._language_mode_shown()
        fallback = self._language_fallback
        return fallback[1] if fallback is not None and shown == fallback[0] else shown

    def _overlay_owned_settings(self, settings: AppSettings) -> dict[str, object]:
        return {name: getattr(settings, name) for name in self._OVERLAY_OWNED_FIELDS}

    def _construct_settings_from_widgets(
        self,
        *,
        hotkey: str | None = None,
        cancel_hotkey: str | None = None,
        show_overlay_hotkey: str | None = None,
        repaste_hotkey: str | None = None,
        history_limit: int | None = None,
        key_states: dict[str, bool] | None = None,
        model_size: str | None = None,
        engine: str | None = None,
        language_mode: str | None = None,
        stored_settings: AppSettings | None = None,
    ) -> AppSettings:
        """Construct an ``AppSettings`` from current widget state.

        Fields that differ between callers are taken from the keyword
        arguments; every other field is read from the widgets exactly once.
        When an argument is ``None`` it falls back to the value implied by
        ``self._loaded_settings`` (or the relevant widget), matching the
        historical behavior of ``_build_current_settings``.

        Must be called on the GUI thread.
        """
        overlay_owned = self._overlay_owned_settings(
            stored_settings
            if stored_settings is not None
            else self._settings_store.load()
        )
        custom_endpoint = self.custom_endpoint_edit.text().strip()
        custom_models = self._custom_fetched_models
        custom_models_endpoint = (
            custom_endpoint_identity(custom_endpoint) if custom_models else ""
        )
        baseline = self._populated_settings
        if not custom_models and (
            self._custom_models_by_endpoint.get(
                custom_endpoint_identity(baseline.custom_models_endpoint)
            )
            == baseline.custom_models
        ):
            # Preserve a hidden list only while the matching settled list is
            # still cached. A Refresh under changed credentials can replace it.
            custom_models = baseline.custom_models
            custom_models_endpoint = baseline.custom_models_endpoint
        selected_concurrent_mode = str(
            self.concurrent_mode_combo.currentData()
            or DEFAULT_CONCURRENT_TRANSCRIPTION_MODE
        )
        if key_states is None:
            has_openai_key = self._loaded_settings.has_openai_key
            has_deepgram_key = self._loaded_settings.has_deepgram_key
            has_assemblyai_key = self._loaded_settings.has_assemblyai_key
            has_groq_key = self._loaded_settings.has_groq_key
            has_elevenlabs_key = getattr(
                self._loaded_settings, "has_elevenlabs_key", False
            )
            has_azure_key = getattr(self._loaded_settings, "has_azure_key", False)
            has_funasr_key = getattr(self._loaded_settings, "has_funasr_key", False)
            has_custom_key = getattr(self._loaded_settings, "has_custom_key", False)
            has_speechmatics_key = self._loaded_settings.has_speechmatics_key
            has_mistral_key = self._loaded_settings.has_mistral_key
            has_meta_key = self._loaded_settings.has_meta_key
            has_openrouter_key = self._loaded_settings.has_openrouter_key
            has_soniox_key = self._loaded_settings.has_soniox_key
            has_gemini_key = self._loaded_settings.has_gemini_key
        else:
            has_openai_key = key_states["openai"]
            has_deepgram_key = key_states["deepgram"]
            has_assemblyai_key = key_states["assemblyai"]
            has_groq_key = key_states["groq"]
            has_elevenlabs_key = key_states["elevenlabs"]
            has_azure_key = key_states["azure"]
            has_funasr_key = key_states["funasr"]
            has_custom_key = key_states["custom"]
            has_speechmatics_key = key_states["speechmatics"]
            has_mistral_key = key_states["mistral"]
            has_meta_key = key_states["meta"]
            has_openrouter_key = key_states["openrouter"]
            has_soniox_key = key_states["soniox"]
            has_gemini_key = key_states["gemini"]
        return AppSettings(
            # Carried, not stamped. This is the one field with no widget that
            # was never read back, and its dataclass default is *this build's*
            # `CURRENT_SCHEMA_VERSION` -- so against a file written by a newer
            # build it differed from the baseline, counted as an edit, and was
            # applied onto what is on disk. `to_dict`'s `max(...)` guard cannot
            # help: that only stops the number going below this build's, not
            # above. Measured: a file at 25 came back 23 from a Save with
            # nothing touched at all -- which also rewrites the file and emits
            # `settings_changed`, costing four global hotkey re-registrations.
            # Round-tripped through an older build that way, every one-time
            # migration re-fires; the silence-gate default flip is one, so a
            # deliberately disabled gate turned itself back on.
            #
            # Reading `_loaded_settings` here is equivalent today and mutation
            # testing says so: both snapshots hold the dialog-open value until
            # a save, and after one they differ only by which of two numbers
            # that are already equal is carried. It is the populated baseline
            # because that is the snapshot the diff below compares against, so
            # this field stays out of `edited` by construction rather than by
            # arithmetic that happens to cancel.
            schema_version=self._populated_settings.schema_version,
            azure_legacy_key_digest=self._populated_settings.azure_legacy_key_digest,
            custom_legacy_key_digest=self._populated_settings.custom_legacy_key_digest,
            hotkey=hotkey if hotkey is not None else self._loaded_settings.hotkey,
            cancel_hotkey=(
                cancel_hotkey
                if cancel_hotkey is not None
                else self._loaded_settings.cancel_hotkey
            ),
            show_overlay_hotkey=(
                show_overlay_hotkey
                if show_overlay_hotkey is not None
                else str(
                    getattr(self._loaded_settings, "show_overlay_hotkey", "") or ""
                )
            ),
            repaste_hotkey=(
                repaste_hotkey
                if repaste_hotkey is not None
                else str(getattr(self._loaded_settings, "repaste_hotkey", "") or "")
            ),
            model_size=(
                model_size
                if model_size is not None
                else str(
                    self.model_combo.currentData() or self._loaded_settings.model_size
                )
            ),
            language_mode=language_mode or self._language_mode_selected(),
            custom_vocabulary=self.custom_vocabulary_edit.toPlainText(),
            personal_corrections=self._personal_corrections,
            vad_enabled=self.vad_checkbox.isChecked(),
            model_speech_detection_enabled=self.model_speech_detection_checkbox.isChecked(),
            input_device_name=str(self.microphone_combo.currentData() or ""),
            keep_microphone_warm=(self.keep_microphone_warm_checkbox.isChecked()),
            silence_gate_enabled=self.silence_gate_checkbox.isChecked(),
            silence_gate_threshold=float(self.silence_gate_threshold_spin.value()),
            vad_energy_threshold=float(self.vad_threshold_spin.value()),
            save_last_wav=self.save_wav_checkbox.isChecked(),
            save_all_recordings=self.save_all_recordings_checkbox.isChecked(),
            recordings_dir=self._stored_recordings_dir(),
            recordings_max_count=int(self.recordings_max_spin.value()),
            history_max_items=(
                history_limit
                if history_limit is not None
                else int(self.history_max_spin.value())
            ),
            display_timezone=str(
                self.history_timezone_combo.currentData() or DEFAULT_DISPLAY_TIMEZONE
            ),
            **overlay_owned,
            keep_transcript_in_clipboard=self.keep_clipboard_checkbox.isChecked(),
            allow_insecure_key_storage=self.insecure_key_storage_checkbox.isChecked(),
            offline_mode=self.offline_mode_checkbox.isChecked(),
            keep_onnx_model_loaded=self.keep_onnx_model_loaded_checkbox.isChecked(),
            local_onnx_device=normalize_local_onnx_device(
                self.local_onnx_device_combo.currentData()
            ),
            # Carried, not stamped, for the same reason as `schema_version`
            # above: no widget reads this map back, so a constructed default
            # `{}` would differ from the baseline, count as an edit, and erase
            # every stored measurement on every single Save -- including
            # the write the benchmark itself had just made while this dialog
            # was open.
            onnx_auto_preferred_devices=(
                self._populated_settings.onnx_auto_preferred_devices
            ),
            start_beep_enabled=self.start_beep_checkbox.isChecked(),
            start_beep_tone=str(
                self.start_beep_tone_combo.currentData() or DEFAULT_START_BEEP_TONE
            ),
            completion_beep_enabled=self.completion_beep_checkbox.isChecked(),
            completion_beep_tone=str(
                self.completion_beep_tone_combo.currentData()
                or DEFAULT_COMPLETION_BEEP_TONE
            ),
            tray_middle_click_toggle=self.tray_middle_click_checkbox.isChecked(),
            overlay_corner=str(
                self.overlay_corner_combo.currentData() or DEFAULT_OVERLAY_CORNER
            ),
            model_dir=self.model_dir_edit.text().strip(),
            engine=str(engine or self.engine_combo.currentData() or DEFAULT_ENGINE),
            mode=str(self.mode_combo.currentData() or DEFAULT_MODE),
            concurrent_transcription_mode=(
                CONCURRENT_TRANSCRIPTION_MODE_INSERT
                if selected_concurrent_mode == _CONCURRENT_MODE_IMMEDIATE_UI_VALUE
                else selected_concurrent_mode
            ),
            immediate_background_insert=(
                selected_concurrent_mode == _CONCURRENT_MODE_IMMEDIATE_UI_VALUE
            ),
            paste_mode=str(self.paste_mode_combo.currentData() or DEFAULT_PASTE_MODE),
            insert_target=str(
                self.insert_target_combo.currentData() or DEFAULT_INSERT_TARGET
            ),
            has_openai_key=has_openai_key,
            has_deepgram_key=has_deepgram_key,
            has_assemblyai_key=has_assemblyai_key,
            has_groq_key=has_groq_key,
            has_elevenlabs_key=has_elevenlabs_key,
            has_azure_key=has_azure_key,
            has_funasr_key=has_funasr_key,
            has_custom_key=has_custom_key,
            has_speechmatics_key=has_speechmatics_key,
            has_mistral_key=has_mistral_key,
            has_meta_key=has_meta_key,
            has_openrouter_key=has_openrouter_key,
            has_soniox_key=has_soniox_key,
            has_gemini_key=has_gemini_key,
            groq_model=self._remote_model_value_for_provider("groq"),
            openai_model=self._remote_model_value_for_provider("openai"),
            deepgram_model=self._remote_model_value_for_provider("deepgram"),
            assemblyai_model=self._remote_model_value_for_provider("assemblyai"),
            elevenlabs_model=self._remote_model_value_for_provider("elevenlabs"),
            azure_speech_model=self._remote_model_value_for_provider("azure"),
            azure_endpoint=self.azure_endpoint_edit.text().strip(),
            funasr_model=self._remote_model_value_for_provider("funasr"),
            custom_model=self._remote_model_value_for_provider("custom"),
            custom_endpoint=custom_endpoint,
            custom_api_mode=self._custom_api_mode_shown(),
            custom_key_command=self.custom_key_command_edit.text().strip(),
            custom_models=custom_models,
            custom_models_endpoint=custom_models_endpoint,
            speechmatics_model=self._remote_model_value_for_provider("speechmatics"),
            mistral_model=self._remote_model_value_for_provider("mistral"),
            meta_model=self._remote_model_value_for_provider("meta"),
            openrouter_model=self._remote_model_value_for_provider("openrouter"),
            openrouter_models=self._openrouter_fetched_models,
            soniox_model=self._remote_model_value_for_provider("soniox"),
            gemini_model=self._remote_model_value_for_provider("gemini"),
            assemblyai_region=self._region_shown("assemblyai"),
            deepgram_region=self._region_shown("deepgram"),
            speechmatics_region=self._region_shown("speechmatics"),
            soniox_region=self._region_shown("soniox"),
            discovered_models=dict(self._discovered_models),
        )

    def _custom_api_mode_shown(self) -> str:
        return str(self.custom_api_mode_combo.currentData() or DEFAULT_CUSTOM_API_MODE)

    def _build_current_settings(
        self,
        *,
        engine_override: str | None = None,
        model_override: str | None = None,
        language_override: str | None = None,
    ) -> AppSettings:
        """Construct an ``AppSettings`` from current widget state.

        Delegates the widget reads to ``_construct_settings_from_widgets``
        and then applies the engine/model override resolution.
        """
        settings = self._construct_settings_from_widgets(
            engine=engine_override,
            language_mode=language_override,
        ).with_legacy_key_routes(self._loaded_settings)
        effective_engine = str(
            engine_override or self.engine_combo.currentData() or DEFAULT_ENGINE
        )
        return self._apply_engine_model_selection(
            settings,
            effective_engine,
            str(model_override or ""),
        )

    def _save(self) -> None:
        if self._show_custom_key_command_route_issue():
            return
        hotkey = _qt_hotkey_sequence_to_app_hotkey(self.hotkey_edit.keySequence())
        hotkey = hotkey or DEFAULT_HOTKEY
        cancel_hotkey = _qt_hotkey_sequence_to_app_hotkey(
            self.cancel_hotkey_edit.keySequence()
        )
        cancel_hotkey = cancel_hotkey or DEFAULT_CANCEL_HOTKEY
        # Optional hotkeys: an empty field stays empty (disabled).
        show_overlay_hotkey = _qt_hotkey_sequence_to_app_hotkey(
            self.show_overlay_hotkey_edit.keySequence()
        )
        repaste_hotkey = _qt_hotkey_sequence_to_app_hotkey(
            self.repaste_hotkey_edit.keySequence()
        )
        try:
            parse_hotkey(hotkey)
        except ValueError as exc:
            QtWidgets.QMessageBox.critical(
                self,
                "Invalid hotkey",
                f"The hotkey is invalid: {exc}",
            )
            return
        try:
            parse_hotkey(cancel_hotkey)
        except ValueError as exc:
            QtWidgets.QMessageBox.critical(
                self,
                "Invalid cancel hotkey",
                f"The cancel hotkey is invalid: {exc}",
            )
            return
        if show_overlay_hotkey:
            try:
                parse_hotkey(show_overlay_hotkey)
            except ValueError as exc:
                QtWidgets.QMessageBox.critical(
                    self,
                    "Invalid overlay hotkey",
                    f"The overlay hotkey is invalid: {exc}",
                )
                return
        if repaste_hotkey:
            try:
                parse_hotkey(repaste_hotkey)
            except ValueError as exc:
                QtWidgets.QMessageBox.critical(
                    self,
                    "Invalid re-paste hotkey",
                    f"The re-paste hotkey is invalid: {exc}",
                )
                return
        if _hotkeys_conflict(hotkey, cancel_hotkey):
            QtWidgets.QMessageBox.critical(
                self,
                "Hotkey conflict",
                "Cancel hotkey must not be identical to, subset of, or superset "
                "of the main recording hotkey.",
            )
            return
        if show_overlay_hotkey and (
            _hotkeys_conflict(show_overlay_hotkey, hotkey)
            or _hotkeys_conflict(show_overlay_hotkey, cancel_hotkey)
        ):
            QtWidgets.QMessageBox.critical(
                self,
                "Hotkey conflict",
                "Overlay hotkey must not be identical to, subset of, or "
                "superset of the recording or cancel hotkey.",
            )
            return
        if repaste_hotkey and (
            _hotkeys_conflict(repaste_hotkey, hotkey)
            or _hotkeys_conflict(repaste_hotkey, cancel_hotkey)
            or _hotkeys_conflict(repaste_hotkey, show_overlay_hotkey)
        ):
            QtWidgets.QMessageBox.critical(
                self,
                "Hotkey conflict",
                "Re-paste hotkey must not be identical to, subset of, or "
                "superset of the recording, cancel, or overlay hotkey.",
            )
            return

        requested_history_limit = int(self.history_max_spin.value())
        history_limit_changed = requested_history_limit != int(
            self._populated_settings.history_max_items
        )
        confirmed_history_count = None
        if history_limit_changed and requested_history_limit > 0:
            try:
                committed_limit = self._load_settings_for_edit().history_max_items
                if history_limit_is_reduced(committed_limit, requested_history_limit):
                    confirmed_history_count = confirm_history_limit_reduction(
                        self, self._history_store, requested_history_limit
                    )
                    if confirmed_history_count is None:
                        return
                    if confirmed_history_count > requested_history_limit:
                        # The confirmation runs a nested UI loop. Before touching
                        # credentials, check if another job filled history meanwhile.
                        require_confirmed_history_reduction(
                            self._history_store,
                            committed_limit,
                            requested_history_limit,
                            confirmed_history_count,
                        )
            except OSError as exc:
                self._set_bottom_status(f"History limit unchanged: {exc}")
                self._save_status_timer.start()
                return

        (
            key_states,
            key_storage_errors,
            key_storage_changed,
            staged,
            endpoint_key_routes,
        ) = self._persist_provider_key_changes()
        if key_storage_changed:
            self.provider_keys_changed.emit(list(key_storage_changed))
        if key_storage_errors or key_storage_changed:
            self._show_key_storage_result(key_storage_errors, bool(key_storage_changed))
        if key_storage_errors:
            if key_storage_changed:
                self.settings_changed.emit()
            return

        widget_settings = self._construct_settings_from_widgets(
            hotkey=hotkey,
            cancel_hotkey=cancel_hotkey,
            show_overlay_hotkey=show_overlay_hotkey,
            repaste_hotkey=repaste_hotkey,
            history_limit=requested_history_limit,
            key_states=key_states,
            model_size=str(self.model_combo.currentData()),
            stored_settings=self._populated_settings,
        )

        try:
            stored_settings, settings, settings_changed, _ = self._commit_dialog_edits(
                widget_settings,
                key_storage_changed,
                staged,
                endpoint_key_routes,
                confirmed_history_count=confirmed_history_count,
            )
        except Exception as exc:
            logger = getattr(self, "_settings_perf_logger", None)
            if logger is not None:
                logger.exception("Failed to persist settings")
            self._set_bottom_status(f"Failed to save settings: {exc}")
            self._save_status_timer.start()
            if key_storage_changed:
                self.settings_changed.emit()
            return
        if not settings_changed and not key_storage_changed:
            if not key_storage_errors:
                self._set_bottom_status("No settings changes")
                self._save_status_timer.start()
                # No edits need a write, so settle the same inputs as after
                # a write. Left at the old baseline, a value typed here to
                # match another window's write
                # counted as an edit on the next save and was written back over
                # whatever that window wrote in between.
                self._advance_populated_settings(widget_settings)
                self._mark_unsaved_changes_clean()
            return

        if settings_changed:
            self._clear_changed_provider_connection_tests(stored_settings, settings)
            self._loaded_settings = settings
            self._refresh_secret_store_options_ui()
            # The bar's "Active" half reads `_loaded_settings`; what was
            # pending until now is what runs.
            self._update_engine_indicator()
        widget_settings = self._settle_staged_key_flags(
            widget_settings, settings, staged
        )
        # Both a settings write and a key-only change settle these inputs.
        self._advance_populated_settings(widget_settings)
        # Trim to the limit that was actually saved, not to the spin box, so
        # the write and the trim read one baseline instead of two that can
        # drift -- which is how the revert above went unnoticed. When this was
        # written the two were equivalent and no mutation could tell them
        # apart; that is no longer true and the note claiming it has been
        # removed. Now that the merge holds across saves, the spin box and the
        # saved value genuinely disagree whenever another window raised the
        # limit: the file keeps 800, the box still shows 500, and reading the
        # box here would delete every transcript above 500 while the setting
        # says otherwise. `test_the_merge_still_holds_on_the_second_save_of_one
        # _session` fails on exactly that substitution.
        saved_history_limit = int(settings.history_max_items)
        if history_limit_is_reduced(
            stored_settings.history_max_items, saved_history_limit
        ):
            try:
                self._history_store.apply_max_items(saved_history_limit)
            except Exception as exc:
                logger = getattr(self, "_settings_perf_logger", None)
                if logger is not None:
                    logger.exception("Failed to apply transcript history limit")
                self._set_bottom_status(
                    f"Settings saved, but history cleanup failed: {exc}"
                )
                self._save_status_timer.start()
                self._mark_unsaved_changes_clean()
                self.settings_changed.emit()
                return
        self._set_bottom_status(
            "\u2713 Settings saved" if settings_changed else "\u2713 API keys saved"
        )
        self._save_status_timer.start()
        self._mark_unsaved_changes_clean()
        self.settings_changed.emit()
