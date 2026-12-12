"""Which engines `release_check_providers.py` calls, and with which settings.

Keep these read-only helpers separate from the script, which redirects
`APPDATA` and creates a sandbox on import.
"""

from __future__ import annotations

from pathlib import Path

from stt_app.app_paths import existing_appdata_root
from stt_app.persistence import (
    SOURCE_BACKUP_PRIMARY_UNREADABLE,
    backup_path,
    load_json_with_backup,
)

# The only fields read from the user's real settings file. Regions and the
# Azure and custom endpoints decide WHERE a request goes, so a check against
# the wrong host proves nothing; every one of them is a plain non-secret
# string. Keys are never in `settings.json` (they live in the credential
# manager), and the custom key command is deliberately not read: it would run
# a command of the user's.
LEGACY_KEY_DIGEST_FIELDS = ("azure_legacy_key_digest", "custom_legacy_key_digest")
REAL_SETTINGS_FIELDS = (
    "assemblyai_region",
    "deepgram_region",
    "speechmatics_region",
    "soniox_region",
    "azure_endpoint",
    "custom_endpoint",
    "custom_model",
    "custom_api_mode",
    *LEGACY_KEY_DIGEST_FIELDS,
)
_MISSING_ENDPOINT_REASONS = {
    "azure": "no Azure endpoint in the saved settings (Settings > Providers)",
    "custom": "no custom endpoint base URL in the saved settings",
}


def real_settings_fields(appdata: Path) -> dict[str, str]:
    """The non-secret routing fields of the user's saved settings, read-only.

    Resolve the same profile and use the same backup read as the app, without
    republishing a backup or migrating the profile. A brand-new profile can
    use defaults. A temporarily unreadable primary can hold newer routes than
    its backup, so it cannot authorize diagnostic uploads.
    """
    profile = existing_appdata_root(base=appdata)
    if profile is None:
        return {}
    path = profile / "settings.json"
    if not path.exists() and not backup_path(path).exists():
        return {}
    data, source = load_json_with_backup(path, expected_type=dict, is_usable=bool)
    if data is None or source == SOURCE_BACKUP_PRIMARY_UNREADABLE:
        raise ValueError("The saved provider routes could not be verified.")
    routing = {
        field: data[field].strip()
        for field in REAL_SETTINGS_FIELDS
        if isinstance(data.get(field), str) and data[field].strip()
    }
    for field in LEGACY_KEY_DIGEST_FIELDS:
        if field in data:
            # Absence means an unchanged legacy profile. Damage to an
            # existing binding cannot make an unbound key usable again.
            routing.setdefault(field, "invalid")
    return routing


def skip_reason(engine: str, has_key: bool, fields: dict[str, str]) -> str | None:
    """Why this engine cannot be called, or `None` when it can."""
    missing_endpoint = _MISSING_ENDPOINT_REASONS.get(engine)
    if missing_endpoint is not None and not fields.get(f"{engine}_endpoint"):
        return missing_endpoint
    if has_key:
        return None
    key_scope = " for the saved endpoint" if missing_endpoint is not None else ""
    return (
        f"no {engine} key{key_scope} in the Windows credential manager; "
        "store one in Settings > Providers"
    )


def select_engines(
    requested: list[str] | None, available: tuple[str, ...]
) -> list[str]:
    """The engines of this run, in the app's own order.

    No `--engine` means every one of `available`. An unknown name is an
    error, never a silent no-op, so a typo cannot pass as "nothing failed".
    """
    if not requested:
        return list(available)
    wanted = {name.strip().lower() for name in requested}
    unknown = sorted(wanted - set(available))
    if unknown:
        raise ValueError(
            f"unknown engine {', '.join(unknown)}; choose from {', '.join(available)}"
        )
    return [engine for engine in available if engine in wanted]
