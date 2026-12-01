"""Audio input device inventory and PortAudio lifecycle guards.

PortAudio snapshots its device list at initialization, so a microphone that is
connected while the app runs is invisible until PortAudio is re-initialized.
Re-initialization invalidates every open stream, so it must never run while a
stream exists. This module owns both concerns:

- ``list_input_devices``/``resolve_input_device`` translate the persisted
  microphone name (empty string = system default) into a PortAudio device
  index at stream-open time, preferring the WASAPI host API because it lists
  one entry per active endpoint with untruncated names (MME truncates device
  names to 31 characters).
- ``portaudio_guard``/``register_live_stream``/``unregister_live_stream``
  serialize stream opens against ``try_refresh_input_devices`` and track which
  streams are alive, so a re-enumeration is refused instead of tearing down a
  running capture.
- ``input_device_choices`` is what every microphone picker offers: the
  Settings dialog's Audio tab and the overlay's microphone menu.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import NamedTuple

import sounddevice as sd

logger = logging.getLogger(__name__)

# `_distinct_name`'s numbering, to find the plain name again.
_TWIN_SUFFIX = re.compile(r"^(?P<base>.+) \(#\d+\)$")

# Persisted value meaning "follow the Windows default input device".
SYSTEM_DEFAULT_INPUT_DEVICE = ""

_WASAPI_NAME_FRAGMENT = "wasapi"

_portaudio_lock = threading.RLock()
_live_streams_lock = threading.Lock()
_live_stream_ids: set[int] = set()
# Set only after a successful terminate, under _portaudio_lock.
_portaudio_needs_initialization = False


class NoInputDeviceError(RuntimeError):
    """Windows itself reports no usable recording device.

    Distinct from a missing *selection*: no microphone can be chosen at all,
    so pointing at the Settings picker would be a dead end.
    """

    def __init__(self) -> None:
        super().__init__(
            "Windows reports no microphone at all. Open Windows Sound "
            "settings -> Input: if no device is listed there either, the "
            "microphone is disabled or its driver is missing, which the app "
            "cannot work around."
        )


class AudioSystemUnavailableError(RuntimeError):
    """PortAudio did not answer, so nothing can be said about the devices.

    Distinct from ``NoInputDeviceError``, which claims Windows itself has no
    recording device and sends the user to the Sound settings. The most likely
    cause is this app's own re-enumeration: ``try_refresh_input_devices``
    terminates PortAudio and returns False when the following initialize
    fails, and every query raises "PortAudio not initialized" until the
    next successful initialization.
    Measured on a machine with five working microphones, the old code reported
    that as a missing driver the app could not work around -- the opposite of
    the truth, and a dead end for the user. A fresh re-enumeration repairs it,
    which is what the message offers and what the controller triggers.
    """

    def __init__(self) -> None:
        super().__init__(
            "The Windows audio system did not respond, so the microphone "
            "list is unavailable. This usually clears by itself: try again, "
            "or press Refresh next to the microphone in Settings -> Audio."
        )


class InputDeviceNotFoundError(RuntimeError):
    """The persisted microphone selection matches no connected device."""

    def __init__(self, device_name: str) -> None:
        super().__init__(
            f"Selected microphone '{device_name}' is not connected. "
            "Reconnect it or choose a different microphone in Settings."
        )
        self.device_name = device_name


@dataclass(frozen=True)
class InputDeviceInfo:
    name: str
    index: int


def portaudio_guard() -> threading.RLock:
    """Lock held while opening a stream so re-enumeration cannot interleave."""
    return _portaudio_lock


@contextmanager
def _try_portaudio_guard() -> Iterator[bool]:
    """Protect native inventory reads without waiting on the GUI thread."""
    acquired = _portaudio_lock.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            _portaudio_lock.release()


def register_live_stream(stream: object) -> None:
    with _live_streams_lock:
        _live_stream_ids.add(id(stream))


def unregister_live_stream(stream: object) -> None:
    with _live_streams_lock:
        _live_stream_ids.discard(id(stream))


def live_stream_count() -> int:
    with _live_streams_lock:
        return len(_live_stream_ids)


def _input_host_api_index() -> int | None:
    """Prefer WASAPI (one entry per endpoint, full names); else the default."""
    try:
        host_apis = sd.query_hostapis()
    except Exception:
        return None
    for index, host_api in enumerate(host_apis):
        name = str(host_api.get("name", "")).lower()
        if _WASAPI_NAME_FRAGMENT in name:
            return index
    try:
        default_index = int(sd.default.hostapi)
    except Exception:
        default_index = -1
    if 0 <= default_index < len(host_apis):
        return default_index
    return 0 if host_apis else None


def system_default_input_name() -> str:
    """The name of the microphone "System default" records from, or "".

    Read from the host API the picker lists, WASAPI where present, whose
    default input is the Windows default recording device -- the device the
    MME sound mapper behind the system-default path resolves to as well. ""
    when PortAudio does not answer or names no default, and the caller then
    says "System default" without a name rather than guess one. Like every
    PortAudio answer the name is the one at the last (re-)initialization, so
    a default changed in Windows shows after the next re-enumeration.
    """
    with _try_portaudio_guard() as acquired:
        if not acquired:
            return ""
        host_api_index = _input_host_api_index()
        if host_api_index is None:
            return ""
        try:
            host_api = sd.query_hostapis(host_api_index)
            device_index = int(host_api.get("default_input_device", -1))
            if device_index < 0:
                return ""
            device = sd.query_devices(device_index)
            return str(device.get("name", "")).strip()
        except Exception:
            return ""


def query_input_devices() -> tuple[list[InputDeviceInfo], bool]:
    """``(devices, answered)`` -- whether PortAudio answered at all.

    The two are genuinely different states and must not be merged: an empty
    list because Windows has no microphone needs the Sound settings, while an
    empty list because PortAudio raised needs a re-enumeration. Callers that
    only render a list can keep using ``list_input_devices``.
    """
    with _try_portaudio_guard() as acquired:
        if not acquired:
            return [], False
        return _read_input_devices()


def _read_input_devices() -> tuple[list[InputDeviceInfo], bool]:
    host_api_index = _input_host_api_index()
    if host_api_index is None:
        return [], False
    try:
        devices = sd.query_devices()
    except Exception:
        return [], False
    inputs: list[InputDeviceInfo] = []
    for index, device in enumerate(devices):
        try:
            if int(device.get("hostapi", -1)) != host_api_index:
                continue
            if int(device.get("max_input_channels", 0)) <= 0:
                continue
        except (TypeError, ValueError):
            continue
        name = str(device.get("name", "")).strip()
        if name:
            inputs.append(InputDeviceInfo(name=name, index=index))

    reserved = {info.name for info in inputs}
    seen: set[str] = set()
    result: list[InputDeviceInfo] = []
    for info in inputs:
        name = _distinct_name(info.name, seen, reserved)
        seen.add(name)
        result.append(InputDeviceInfo(name=name, index=info.index))
    return result, True


def _distinct_name(name: str, taken: set[str], reserved: set[str]) -> str:
    """`name`, or `name (#2)`, `name (#3)` ... for a later device of that name.

    Two identical microphones list under one name, and the persisted
    selection is a name, so the second one could never be chosen. The first
    keeps the plain name -- every existing selection still resolves to it --
    and the others are numbered in PortAudio's enumeration order, the same
    order every query sees until the next re-enumeration. A number never
    reuses a name another device really has.
    """
    if name not in taken:
        return name
    number = 2
    while (alias := f"{name} (#{number})") in taken or alias in reserved:
        number += 1
    return alias


class InputDeviceChoices(NamedTuple):
    """What a microphone picker offers, in order."""

    # The device "System default" records from today, or "" when PortAudio
    # names none.
    default_name: str
    # ``(label, persisted value)`` pairs: system default first, then every
    # connected device, then a stored selection that is not connected.
    entries: tuple[tuple[str, str], ...]


def input_device_choices(selected_name: str) -> InputDeviceChoices:
    """System default (naming its device), connected devices, and a stored
    selection that is missing, marked so that offering it cannot silently
    drop it.

    The default name and device list are read under one guard. If a
    refresh holds it, both queries skip PortAudio: termination can free
    the native device information while a query is reading it. The picker
    reports the list as unavailable and keeps the stored selection.
    """
    default_name = ""
    devices: list[InputDeviceInfo] = []
    answered = False
    with _try_portaudio_guard() as acquired:
        if acquired:
            default_name = system_default_input_name()
            try:
                devices, answered = query_input_devices()
            except Exception:
                pass
    entries = [
        (
            f"System default: {default_name}"
            if default_name
            else "System default (follow Windows)",
            SYSTEM_DEFAULT_INPUT_DEVICE,
        )
    ]
    names = [info.name for info in devices]
    entries.extend((name, name) for name in names)
    if selected_name and selected_name not in names:
        suffix = "(not connected)" if answered else "(device list unavailable)"
        entries.append((f"{selected_name} {suffix}", selected_name))
    return InputDeviceChoices(default_name, tuple(entries))


def list_input_devices() -> list[InputDeviceInfo]:
    """Connected input devices of the preferred host API.

    Devices sharing a name are numbered (`query_input_devices`).

    Reads PortAudio's current (possibly stale) device list; pair with
    ``try_refresh_input_devices`` to pick up hot-plugged hardware.
    """
    return query_input_devices()[0]


def input_stream_extra_settings(device_index: int | None):
    """Host-API-specific stream settings for opening *device_index*.

    Explicitly selected microphones resolve to WASAPI device indices (one
    entry per endpoint, untruncated names), but WASAPI shared-mode streams
    reject sample rates that differ from the endpoint's shared mix format —
    typically 48 kHz versus the app's 16 kHz capture rate — with
    paInvalidSampleRate (-9997). The MME sound mapper behind the
    system-default path resamples transparently, which is why only explicit
    selections failed. ``WasapiSettings(auto_convert=True)`` turns on
    PortAudio's own sample-rate conversion so an explicit WASAPI selection
    opens like the default path. Returns ``None`` for the default selection
    and for non-WASAPI devices.
    """
    if device_index is None:
        return None
    try:
        device = sd.query_devices(device_index)
        host_api = sd.query_hostapis(int(device.get("hostapi", -1)))
        host_api_name = str(host_api.get("name", ""))
    except Exception:
        return None
    if _WASAPI_NAME_FRAGMENT not in host_api_name.lower():
        return None
    try:
        return sd.WasapiSettings(auto_convert=True)
    except Exception:
        return None


def resolve_input_device(device_name: str) -> int | None:
    """Persisted microphone name -> PortAudio device index for this open.

    ``None`` (for the empty system-default selection) makes sounddevice use
    the PortAudio default input, which on Windows is the MME sound mapper and
    therefore follows the Windows default device at every stream open.
    Indices are only valid until the next re-enumeration, so resolution must
    happen freshly at each stream open, never be cached.
    """
    name = str(device_name or "").strip()
    available, answered = query_input_devices()
    if not answered:
        raise AudioSystemUnavailableError()
    if not available:
        # Without this the default path fails deep inside PortAudio with
        # "Error querying device -1", which says nothing about the real cause.
        raise NoInputDeviceError()
    if not name:
        return None
    for info in available:
        if info.name == name:
            return info.index
    # A stored "Name (#k)" whose number is gone -- the first twin was
    # unplugged, or the two swapped places after a reboot (the numbers follow
    # PortAudio's enumeration order, which Windows does not keep) -- records
    # from the twin that is left: the same model, and the alternative is a
    # failed recording. Only after the exact lookup, so a device really named
    # like that always wins.
    twin = _TWIN_SUFFIX.match(name)
    if twin is not None:
        for info in available:
            if info.name == twin.group("base"):
                logger.warning(
                    "audio_input_twin_fallback selected=%r used=%r", name, info.name
                )
                return info.index
    raise InputDeviceNotFoundError(name)


def try_refresh_input_devices(logger: logging.Logger | None = None) -> bool:
    """Re-initialize PortAudio so hot-plugged devices become visible.

    Refuses (returns False) while any registered stream is alive because
    ``Pa_Terminate`` would invalidate it. The caller is expected to close the
    warm stream first and retry later when a recording was active.
    """
    global _portaudio_needs_initialization
    with _portaudio_lock:
        live = live_stream_count()
        if live > 0:
            if logger is not None:
                logger.info("audio_device_refresh_skipped live_streams=%d", live)
            return False
        if not _portaudio_needs_initialization:
            try:
                sd._terminate()
            except Exception:
                if logger is not None:
                    logger.exception("PortAudio terminate failed during refresh")
                # PortAudio and sounddevice leave their initialization
                # counts unchanged on a failed terminate. Initializing here
                # would raise the count to two, so later refreshes could
                # terminate once without rebuilding the device list.
                return False
            # If initialization fails, the next refresh must begin there:
            # terminating an uninitialized PortAudio would fail too.
            _portaudio_needs_initialization = True
        try:
            sd._initialize()
        except Exception:
            if logger is not None:
                logger.exception("PortAudio initialize failed during refresh")
            return False
        _portaudio_needs_initialization = False
        if logger is not None:
            logger.info(
                "audio_device_refresh_done input_devices=%d",
                len(list_input_devices()),
            )
        return True
