from __future__ import annotations

import json
import logging
from base64 import urlsafe_b64encode
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from .app_paths import insecure_keys_path
from .config import KEYRING_SERVICE_NAME, LEGACY_KEYRING_SERVICE_NAMES
from .persistence import atomic_write_json, lock_for_path
from .transcriber._http_utils import key_redactor
from .transcriber.base import TranscriptionError

logger = logging.getLogger(__name__)
ENDPOINT_KEY_PROVIDERS = frozenset({"azure", "custom"})
_ENDPOINT_KEY_MARKER = "stt_app:endpoint-key:"
_ENDPOINT_KEY_VERSION = _ENDPOINT_KEY_MARKER + "1"


def credential_endpoint(provider: str, endpoint: str) -> str:
    """The provider's request destination, or an empty string if invalid."""
    try:
        if provider == "azure":
            from .transcriber.azure_provider import normalize_azure_endpoint

            # The validated host names the resource. The API version and
            # spelling of the fixed transcription path do not change it.
            return urlsplit(normalize_azure_endpoint(endpoint)).hostname or ""
        if provider == "custom":
            from .transcriber.custom_endpoint_provider import normalize_custom_endpoint

            return normalize_custom_endpoint(endpoint)
    except TranscriptionError:
        pass
    return ""


def _endpoint_digest(destination: str) -> str:
    return urlsafe_b64encode(sha256(destination.encode()).digest()).decode().rstrip("=")


def _unpack_endpoint_key(value: str) -> tuple[str, str]:
    """Return the raw key and its optional destination digest."""
    if not value.startswith(_ENDPOINT_KEY_MARKER):
        return value, ""
    version, _, body = value.partition("\n")
    digest, _, key = body.partition("\n")
    if version != _ENDPOINT_KEY_VERSION or not digest:
        return "", ""
    return key, digest


def credential_key_redactor(*values: str):
    return key_redactor(
        short_secrets=(*values, *(_unpack_endpoint_key(value)[0] for value in values))
    )


def provider_api_key(
    store, provider: str, *, endpoint: str | None = None, allow_legacy: bool = True
) -> str:
    """Read a key for an actual request. Older store interfaces hold raw keys."""
    if store is None:
        return ""
    read_endpoint = getattr(store, "get_endpoint_api_key", None)
    if endpoint is not None and callable(read_endpoint):
        return read_endpoint(provider, endpoint, allow_legacy=allow_legacy) or ""
    return store.get_api_key(provider) or ""


class PartialCredentialChangeError(RuntimeError):
    """A credential changed or could not be confirmed after a failed edit."""


class SecretStore(Protocol):
    def set_api_key(self, provider: str, api_key: str) -> bool | None: ...

    def get_api_key(self, provider: str) -> str | None: ...

    def get_api_key_source(self, provider: str) -> str: ...

    def delete_api_key(self, provider: str) -> None: ...

    def has_api_key(self, provider: str) -> bool: ...

    def set_insecure_fallback_enabled(self, enabled: bool) -> None: ...


class KeyringSecretStore:
    def __init__(
        self,
        keyring_backend=None,
        service_name: str = KEYRING_SERVICE_NAME,
        legacy_service_names: tuple[str, ...] = LEGACY_KEYRING_SERVICE_NAMES,
        *,
        migrate_legacy_keys: bool = True,
    ) -> None:
        if keyring_backend is None:
            import keyring  # type: ignore

            keyring_backend = keyring

        self._keyring = keyring_backend
        self._service_name = service_name
        self._legacy_service_names = tuple(
            name
            for name in legacy_service_names
            if isinstance(name, str)
            and name.strip()
            and name.strip() != self._service_name
        )
        self._insecure_fallback_enabled = False
        self._insecure_fallback_revision = 0
        self._staged_fallback_keys: dict[str, str] | None = None
        self._migrate_legacy_keys = migrate_legacy_keys
        self._insecure_path: Path = insecure_keys_path()
        # Share the lock across stores for this profile. A legacy read can
        # write a key, so it must finish before a concurrent save or delete.
        self._lock = lock_for_path(self._insecure_path)
        self._reported_damaged_insecure_store = False

    def set_insecure_fallback_enabled(self, enabled: bool) -> None:
        with self._lock:
            enabled = bool(enabled)
            if enabled != self._insecure_fallback_enabled:
                self._insecure_fallback_enabled = enabled
                self._insecure_fallback_revision += 1

    @property
    def insecure_fallback_enabled(self) -> bool:
        with self._lock:
            return self._insecure_fallback_enabled

    @property
    def insecure_fallback_revision(self) -> int:
        """Identify the committed policy for a cached provider runtime."""
        with self._lock:
            return self._insecure_fallback_revision

    @contextmanager
    def use_insecure_fallback_for_save(self, enabled: bool) -> Iterator[dict[str, str]]:
        """Stage newly permitted plaintext keys in memory until settings commit."""
        with self._lock:
            previous = self._insecure_fallback_enabled
            previous_staged = self._staged_fallback_keys
            staged: dict[str, str] = {}
            self._staged_fallback_keys = staged if enabled and not previous else None
            self._insecure_fallback_enabled = bool(enabled)
            try:
                yield staged
            finally:
                self._insecure_fallback_enabled = previous
                self._staged_fallback_keys = previous_staged

    def _load_insecure_payload(self) -> tuple[dict[str, str], bool]:
        """Return the readable keys plus whether the file is present but unusable.

        A missing file legitimately holds nothing. A file that exists and will
        not parse holds keys nobody can see, and collapsing the two cases into
        the same empty mapping is what let one save rebuild the file from it
        and discard every other provider it still carried.
        """
        with self._lock:
            try:
                raw = self._insecure_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return {}, False
            except Exception:
                return {}, self._report_damaged_insecure_store()
            try:
                payload = json.loads(raw)
            except Exception:
                return {}, self._report_damaged_insecure_store()
        if not isinstance(payload, dict):
            return {}, self._report_damaged_insecure_store()
        return (
            {
                key: value
                for key, value in payload.items()
                if isinstance(key, str) and isinstance(value, str) and value.strip()
            },
            False,
        )

    def _report_damaged_insecure_store(self) -> bool:
        """Log the damaged file once per store and answer that it is damaged."""
        if not self._reported_damaged_insecure_store:
            self._reported_damaged_insecure_store = True
            logger.warning("insecure_key_store_unreadable path=%s", self._insecure_path)
        return True

    def _read_insecure_store(self) -> dict[str, str]:
        return self._load_insecure_payload()[0]

    def _write_insecure_store(self, payload: dict[str, str]) -> None:
        atomic_write_json(
            self._insecure_path,
            payload,
            ensure_ascii=True,
            keep_backup=False,
        )

    def _save_insecure_api_keys(self, edits: dict[str, str]) -> None:
        with self._lock:
            payload, damaged = self._load_insecure_payload()
            if damaged:
                raise RuntimeError(
                    "The insecure API key file exists but cannot be read, so "
                    "storing this key would discard every other key it still "
                    f"holds. Repair or remove {self._insecure_path} and try "
                    "again."
                )
            if self._staged_fallback_keys is not None:
                self._staged_fallback_keys.update(edits)
            else:
                payload.update(edits)
                self._write_insecure_store(payload)

    def commit_staged_fallback_keys(self, staged: dict[str, str]) -> None:
        with self._lock:
            if not self._insecure_fallback_enabled:
                raise RuntimeError(
                    "Insecure storage was not enabled by the settings save."
                )
            plaintext = {}
            for provider, value in staged.items():
                confirmed, _ = self._refuse_a_fallback_the_keyring_would_shadow(
                    provider, value, None
                )
                if not confirmed:
                    plaintext[provider] = value
            if plaintext:
                self._save_insecure_api_keys(plaintext)

    def _get_insecure_api_key(self, provider: str) -> str | None:
        payload = self._read_insecure_store()
        value = payload.get(provider)
        if not value:
            return None
        return str(value)

    def _delete_insecure_api_key(self, provider: str, *, strict: bool = False) -> bool:
        """Remove one provider's plaintext copy.

        `strict` is for the explicit user-facing delete, which must not report
        success while an unreadable file may still hold that key in plain
        text. The stale-copy cleanup after a successful keyring write stays
        tolerant: the key is safely in the keyring there, and failing every
        future save over a leftover file the user never knew about would cost
        more than the stale copy does.
        """
        with self._lock:
            payload, damaged = self._load_insecure_payload()
            if damaged:
                if strict:
                    raise RuntimeError(
                        f"{self._insecure_path} exists but cannot be read, so "
                        "a plaintext copy of this key may still be on disk."
                    )
                return False
            if provider not in payload:
                return False
            payload.pop(provider, None)
            self._write_insecure_store(payload)
            return True

    def _get_keyring_value(
        self, service_name: str, provider: str, *, verify: bool = False
    ) -> str | None:
        try:
            value = self._keyring.get_password(service_name, provider)
        except Exception:
            if verify:
                raise
            # keyring backends can fail with FileNotFoundError, OSError,
            # or backend-specific errors on misconfigured systems.
            return None
        if value is None:
            return None
        # A backend may answer "" for nothing stored (a credential with an
        # empty blob), and "" is no key: read as a value it was returned by
        # `get_api_key` without a look at the fallback file, counted by
        # `has_api_key`, reported as "keyring" -- and the shadow guard below
        # took it for a previous key and refused the fallback write, so a new
        # key was stored nowhere.
        return str(value) or None

    def _refuse_a_fallback_the_keyring_would_shadow(
        self, provider: str, api_key: str, cause: BaseException | None
    ) -> tuple[bool, bool]:
        """Refuse the fallback write while the keyring still answers an old key.

        `get_api_key` and `get_api_key_source` read the keyring before the
        fallback file, so a fallback copy written after a refused keyring write
        is never read while the keyring still holds a value: the save reported
        success, every request kept using the previous key, and the new one sat
        unused in plaintext -- also after the keyring recovered, because nothing
        reconciles the two. Raising instead leaves the old key active, which the
        settings dialog's existing failure path reports while keeping the typed
        value.

        Two answers proceed to the fallback write. `None` means nothing in the
        keyring can shadow the new key -- and `_get_keyring_value` also answers
        `None` for a read that raised and for a blank value, which is exactly
        what every other reader does with them, so the fallback copy is the
        value they will all return. The new key itself means the write landed
        before the backend raised.

        Every name `get_api_key` reads is asked, in its order: the legacy
        service names shadow the fallback file exactly as the primary one does,
        and a keyring that refuses writes also refuses the migration that a
        successful read would otherwise perform, so a key living only under a
        legacy name stays there and keeps being returned first.
        """
        stored = None
        unverified = False
        for service_name in (self._service_name, *self._legacy_service_names):
            try:
                stored = self._get_keyring_value(service_name, provider, verify=True)
            except Exception:
                if service_name == self._service_name:
                    unverified = True
                continue
            if stored is not None:
                break
        if stored is None:
            return False, unverified
        if stored == api_key:
            return True, unverified
        if unverified:
            raise PartialCredentialChangeError(
                f"The new {provider} API key could not be verified and an older key is still stored."
            ) from cause
        raise RuntimeError(
            f"The keyring refused the new {provider} API key and still holds "
            "the previous one, which every read returns first, so nothing was "
            "changed."
        ) from cause

    def set_api_key(self, provider: str, api_key: str) -> bool:
        """Write or stage a key. Return whether a secure write is unverified."""
        with self._lock:
            try:
                self._keyring.set_password(self._service_name, provider, api_key)
                for legacy_name in self._legacy_service_names:
                    try:
                        self._keyring.delete_password(legacy_name, provider)
                    except Exception:
                        pass
            except Exception as exc:
                if not self._insecure_fallback_enabled:
                    try:
                        stored = self._get_keyring_value(
                            self._service_name, provider, verify=True
                        )
                    except Exception:
                        raise PartialCredentialChangeError(str(exc)) from exc
                    if stored == api_key:
                        raise PartialCredentialChangeError(str(exc)) from exc
                    raise
                secure_key_installed, unverified = (
                    self._refuse_a_fallback_the_keyring_would_shadow(
                        provider, api_key, exc
                    )
                )
            else:
                # Keyring write succeeded: remove stale insecure fallback copy.
                # A failure here must NOT fall through to the insecure write below;
                # the key is safely in the keyring and we just failed to clean up
                # the old plaintext copy, which will be retried on the next write.
                try:
                    self._delete_insecure_api_key(provider)
                except Exception as exc:
                    raise PartialCredentialChangeError(
                        "The API key was stored securely, but its stale insecure "
                        "fallback copy could not be removed."
                    ) from exc
                return False
            try:
                if not (
                    secure_key_installed and self._staged_fallback_keys is not None
                ):
                    self._save_insecure_api_keys({provider: api_key})
            except Exception as exc:
                if secure_key_installed or unverified:
                    raise PartialCredentialChangeError(str(exc)) from exc
                raise
            return unverified

    def set_endpoint_api_key(self, provider: str, api_key: str, endpoint: str) -> bool:
        destination = credential_endpoint(provider, endpoint)
        if not destination:
            raise ValueError("Enter a valid endpoint before saving its API key.")
        # One backend write publishes the credential and binding together.
        # Older builds cannot put a value containing an LF in an HTTP header.
        value = f"{_ENDPOINT_KEY_VERSION}\n{_endpoint_digest(destination)}\n{api_key}"
        try:
            return self.set_api_key(provider, value)
        except Exception as exc:
            # Do not expose the record or key, including backend-specific
            # representations of the encoded value in an exception.
            if isinstance(exc, PartialCredentialChangeError):
                raise PartialCredentialChangeError(
                    "The endpoint's API key may have changed. Check credential storage and retry."
                ) from None
            raise RuntimeError(
                "Credential storage refused the endpoint's API key. Check the storage backend and retry."
            ) from None

    def _read_api_key(
        self, provider: str, *, migrate: bool, include_disabled: bool = False
    ) -> tuple[str, str]:
        """Return the backend value and its source, in key read order."""
        value = self._get_keyring_value(self._service_name, provider)
        if value is not None:
            return value, "keyring"
        for legacy_name in self._legacy_service_names:
            legacy_value = self._get_keyring_value(legacy_name, provider)
            if legacy_value is None:
                continue
            if migrate and self._migrate_legacy_keys:
                try:
                    self._keyring.set_password(
                        self._service_name, provider, legacy_value
                    )
                    self._keyring.delete_password(legacy_name, provider)
                except Exception:
                    pass
            return legacy_value, "legacy-keyring"
        if self._insecure_fallback_enabled or include_disabled:
            value = self._get_insecure_api_key(provider)
            if value is not None:
                return (
                    value,
                    "insecure"
                    if self._insecure_fallback_enabled
                    else "insecure-disabled",
                )
        return "", "none"

    def get_api_key(self, provider: str) -> str | None:
        with self._lock:
            value, _ = self._read_api_key(provider, migrate=True)
            if provider in ENDPOINT_KEY_PROVIDERS:
                return _unpack_endpoint_key(value)[0] or None
            return value or None

    def get_api_key_source(self, provider: str) -> str:
        with self._lock:
            return self._read_api_key(provider, migrate=False, include_disabled=True)[1]

    @staticmethod
    def _key_at_endpoint(
        provider: str, value: str, endpoint: str, allow_legacy: bool
    ) -> str | None:
        key, digest = _unpack_endpoint_key(value)
        if not digest:
            return (key or None) if allow_legacy else None
        destination = credential_endpoint(provider, endpoint)
        if destination and _endpoint_digest(destination) == digest:
            return key or None
        return None

    def get_endpoint_api_key(
        self, provider: str, endpoint: str, *, allow_legacy: bool = True
    ) -> str | None:
        with self._lock:
            value, _ = self._read_api_key(provider, migrate=True)
            return self._key_at_endpoint(provider, value, endpoint, allow_legacy)

    def get_endpoint_api_key_source(
        self, provider: str, endpoint: str, *, allow_legacy: bool = True
    ) -> str:
        with self._lock:
            value, source = self._read_api_key(
                provider, migrate=False, include_disabled=True
            )
            if value and not self._key_at_endpoint(
                provider, value, endpoint, allow_legacy
            ):
                return "different-endpoint"
            return source

    def delete_api_key(self, provider: str) -> None:
        with self._lock:
            errors: list[str] = []
            changed = False
            for service_name in (self._service_name, *self._legacy_service_names):
                try:
                    existing = self._keyring.get_password(service_name, provider)
                except Exception as exc:
                    errors.append(f"{service_name}: {exc}")
                    continue
                if existing is None:
                    continue
                try:
                    self._keyring.delete_password(service_name, provider)
                except Exception as exc:
                    redact = credential_key_redactor(str(existing))
                    errors.append(f"{service_name}: {redact(str(exc))}")
                    # Some backends raise after the deletion has taken effect.
                    try:
                        remaining = self._keyring.get_password(service_name, provider)
                    except Exception:
                        # The pre-delete read proved a key existed. A failing
                        # verification cannot prove that it is still usable.
                        changed = True
                    else:
                        changed |= remaining != existing
                else:
                    changed |= bool(existing)
            try:
                changed |= self._delete_insecure_api_key(provider, strict=True)
            except Exception as exc:
                errors.append(f"insecure fallback: {exc}")
            if errors:
                error_type = PartialCredentialChangeError if changed else RuntimeError
                raise error_type(
                    "Could not confirm deletion from all credential stores: "
                    + " | ".join(errors)
                )

    def has_api_key(self, provider: str) -> bool:
        return self.get_api_key(provider) is not None
