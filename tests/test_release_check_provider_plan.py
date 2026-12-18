from __future__ import annotations

import errno
import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from stt_app.config import DEFAULT_ENGINE, STREAMING_ENGINES, VALID_ENGINES
from stt_app.settings_store import AppSettings


def _load_plan():
    path = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / ("_release_check_provider_plan.py")
    )
    spec = importlib.util.spec_from_file_location("_release_check_provider_plan", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["_release_check_provider_plan"] = module
    spec.loader.exec_module(module)
    return module


plan = _load_plan()
REMOTE = tuple(engine for engine in VALID_ENGINES if engine != DEFAULT_ENGINE)


def test_every_remote_engine_is_selected_by_default():
    assert plan.select_engines(None, REMOTE) == list(REMOTE)
    assert plan.select_engines([], REMOTE) == list(REMOTE)


def test_engine_selection_keeps_the_apps_order_and_ignores_case_and_repeats():
    assert plan.select_engines(["mistral", "Groq", "groq"], REMOTE) == [
        "groq",
        "mistral",
    ]


def test_an_unknown_engine_is_an_error_not_a_silent_skip():
    with pytest.raises(ValueError, match="zzz"):
        plan.select_engines(["groq", "zzz"], REMOTE)


def test_the_local_engine_is_not_a_remote_choice():
    assert DEFAULT_ENGINE not in REMOTE
    assert set(STREAMING_ENGINES) - {DEFAULT_ENGINE} <= set(REMOTE)


def test_elevenlabs_realtime_is_part_of_the_paid_streaming_check():
    """The script runs `streaming_case` for every streaming engine that is
    selected, so a streaming engine must be one the plan can select and skip."""
    assert "elevenlabs" in STREAMING_ENGINES
    assert plan.select_engines(["elevenlabs"], REMOTE) == ["elevenlabs"]
    assert plan.skip_reason("elevenlabs", True, {}) is None
    assert "elevenlabs" in plan.skip_reason("elevenlabs", False, {})


def test_an_engine_without_a_key_is_skipped_with_the_reason():
    reason = plan.skip_reason("openai", False, {})
    assert reason is not None and "openai" in reason and "key" in reason


def test_azure_needs_an_endpoint_and_custom_needs_a_base_url():
    assert "endpoint" in plan.skip_reason("azure", True, {})
    assert plan.skip_reason("azure", True, {"azure_endpoint": "https://x"}) is None
    assert "base URL" in plan.skip_reason("custom", True, {})
    assert plan.skip_reason("custom", True, {"custom_endpoint": "https://x"}) is None


@pytest.mark.parametrize(
    ("engine", "missing_route"), [("azure", "endpoint"), ("custom", "base URL")]
)
def test_missing_route_is_reported_before_endpoint_key_availability(
    engine, missing_route
):
    reason = plan.skip_reason(engine, False, {})
    assert reason is not None and missing_route in reason and " key " not in reason


@pytest.mark.parametrize("engine", ["azure", "custom"])
def test_unavailable_endpoint_key_is_described_without_exposing_the_route(engine):
    endpoint = "https://private.example.invalid/v1"
    reason = plan.skip_reason(engine, False, {f"{engine}_endpoint": endpoint})
    assert reason is not None and "key for the saved endpoint" in reason
    assert endpoint not in reason


def test_other_engines_with_a_key_run_without_any_setting():
    for engine in set(REMOTE) - {"azure", "custom"}:
        assert plan.skip_reason(engine, True, {}) is None


def _write_settings(appdata: Path, folder: str, data: object) -> Path:
    path = appdata / folder / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("damaged", ["", None, 3])
def test_a_damaged_legacy_key_binding_does_not_enable_a_release_request(
    tmp_path, damaged
):
    endpoint = "https://new.example.invalid/v1"
    _write_settings(
        tmp_path,
        "stt_app",
        {"custom_endpoint": endpoint, "custom_legacy_key_digest": damaged},
    )
    routing = plan.real_settings_fields(tmp_path)
    settings = replace(AppSettings(), **routing)
    assert not settings.allows_legacy_endpoint_key("custom", endpoint)


def test_only_the_named_routing_fields_are_read_from_the_real_settings(tmp_path):
    path = _write_settings(
        tmp_path,
        "stt_app",
        {
            "azure_endpoint": " https://res.cognitiveservices.azure.com ",
            "deepgram_region": "eu",
            "custom_key_command": "print-a-token",
            "engine": "azure",
            "azure_api_key": "must-not-be-read",
            "speechmatics_region": "",
            "assemblyai_region": 3,
        },
    )
    before = path.read_bytes()

    fields = plan.real_settings_fields(tmp_path)

    assert fields == {
        "azure_endpoint": "https://res.cognitiveservices.azure.com",
        "deepgram_region": "eu",
    }
    assert path.read_bytes() == before


def test_the_legacy_folder_is_read_without_being_renamed(tmp_path):
    _write_settings(tmp_path, "tts_app", {"deepgram_region": "eu"})

    fields = plan.real_settings_fields(tmp_path)

    assert fields == {"deepgram_region": "eu"}
    assert (tmp_path / "tts_app").is_dir()
    assert not (tmp_path / "stt_app").exists()


def test_gemini_is_called_in_batch_with_a_key_alone():
    """Google Gemini has no region or endpoint, so a key is all it needs; it
    has no streaming."""
    assert "gemini" in REMOTE
    assert "gemini" not in STREAMING_ENGINES
    assert plan.skip_reason("gemini", True, {}) is None
    assert "no gemini key" in plan.skip_reason("gemini", False, {})


def test_soniox_is_called_in_batch_and_realtime_in_the_saved_region(tmp_path):
    """The engine is in both plans, a key is all it needs, and the owner's
    saved region reaches the settings, so the paid check calls the host the
    key works on (a US key against the EU host would prove nothing)."""
    assert "soniox" in REMOTE
    assert "soniox" in STREAMING_ENGINES
    assert plan.skip_reason("soniox", True, {}) is None
    _write_settings(
        tmp_path,
        "stt_app",
        {"soniox_region": "eu", "soniox_api_key": "must-not-be-read"},
    )

    fields = plan.real_settings_fields(tmp_path)

    assert fields == {"soniox_region": "eu"}
    assert replace(AppSettings(), **fields).soniox_region == "eu"


def test_an_unsaved_current_profile_does_not_use_stale_legacy_routes(tmp_path):
    assert plan.real_settings_fields(tmp_path) == {}
    _write_settings(tmp_path, "tts_app", {"soniox_region": "jp"})
    (tmp_path / "stt_app").mkdir()

    assert plan.real_settings_fields(tmp_path) == {}


def test_an_unusable_current_profile_cannot_authorize_legacy_routes(tmp_path):
    _write_settings(tmp_path, "tts_app", {"soniox_region": "jp"})
    (tmp_path / "stt_app").touch()

    with pytest.raises(OSError):
        plan.real_settings_fields(tmp_path)


def test_an_unusable_appdata_base_cannot_authorize_defaults(tmp_path):
    appdata = tmp_path / "not-an-appdata-directory"
    appdata.touch()

    with pytest.raises(OSError):
        plan.real_settings_fields(appdata)


def test_a_genuinely_missing_appdata_base_uses_defaults_without_creating_it(tmp_path):
    appdata = tmp_path / "AppData" / "Roaming"

    assert plan.real_settings_fields(appdata) == {}
    assert not appdata.parent.exists()


@pytest.mark.parametrize("failure_at", [1, 2], ids=["selection", "read"])
def test_an_unresolvable_primary_cannot_authorize_a_stale_backup(
    tmp_path, monkeypatch, failure_at
):
    path = _write_settings(tmp_path, "stt_app", {"soniox_region": "eu"})
    path.with_suffix(".json.bak").write_text('{"soniox_region":"us"}', encoding="utf-8")
    stat = Path.stat

    probes = 0

    def unresolved_target(self, *, follow_symlinks=True):
        nonlocal probes
        if self == path and follow_symlinks:
            probes += 1
            if probes == failure_at:
                raise FileNotFoundError(
                    errno.ENOENT, "settings link target is unavailable"
                )
        return stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", unresolved_target)

    with pytest.raises(OSError):
        plan.real_settings_fields(tmp_path)


def test_first_save_during_lookup_cannot_authorize_defaults(tmp_path, monkeypatch):
    profile = tmp_path / "stt_app"
    profile.mkdir()
    path = profile / "settings.json"
    backup = path.with_suffix(".json.bak")
    stat = Path.stat
    saved = False

    def save_while_checking_for_backup(self, *, follow_symlinks=True):
        nonlocal saved
        if self == backup and not saved:
            path.write_text('{"soniox_region":"eu"}', encoding="utf-8")
            saved = True
        return stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", save_while_checking_for_backup)

    with pytest.raises(ValueError, match="saved provider routes"):
        plan.real_settings_fields(tmp_path)


@pytest.mark.parametrize("primary", [None, "{not json", "[1, 2]", "{}"])
def test_the_backup_supplies_routes_without_republishing_settings(tmp_path, primary):
    legacy = _write_settings(tmp_path, "tts_app", {"soniox_region": "jp"})
    path = _write_settings(tmp_path, "stt_app", {"soniox_region": "eu"})
    backup = path.with_suffix(".json.bak")
    path.rename(backup)
    if primary is not None:
        path.write_text(primary, encoding="utf-8")
    assert plan.real_settings_fields(tmp_path) == {"soniox_region": "eu"}
    assert backup.read_bytes() == b'{"soniox_region": "eu"}'
    assert (path.read_bytes().decode() if path.exists() else None) == primary
    assert legacy.exists()


def test_a_locked_primary_cannot_use_a_possibly_stale_route(tmp_path, monkeypatch):
    path = _write_settings(tmp_path, "stt_app", {"soniox_region": "eu"})
    backup = path.with_suffix(".json.bak")
    backup.write_text('{"soniox_region": "us"}', encoding="utf-8")
    read_text = Path.read_text

    def simulate_locked_settings(self, *args, **kwargs):
        if self == path:
            raise PermissionError("exclusive file lock")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", simulate_locked_settings)

    with pytest.raises(ValueError, match="saved provider routes"):
        plan.real_settings_fields(tmp_path)

    assert path.read_bytes() == b'{"soniox_region": "eu"}'
    assert backup.read_bytes() == b'{"soniox_region": "us"}'


def test_every_routing_field_is_an_app_setting():
    from dataclasses import fields

    from stt_app.settings_store import AppSettings

    names = {field.name for field in fields(AppSettings)}
    assert set(plan.REAL_SETTINGS_FIELDS) <= names
