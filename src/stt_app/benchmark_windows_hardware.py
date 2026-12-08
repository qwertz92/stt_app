"""Native Windows CPU topology and DXGI adapter queries for benchmark metadata."""

from __future__ import annotations

import ctypes
import struct
import sys
import uuid
from _thread import LockType
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock, Thread

_RELATION_PROCESSOR_CORE = 0
_ERROR_INSUFFICIENT_BUFFER = 122
_DXGI_ERROR_NOT_FOUND = 0x887A0002
_DXGI_ADAPTER_FLAG_SOFTWARE = 2
_IID_DXGI_FACTORY1 = uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387")
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800
_CPU_QUERY_LOCK = Lock()
_DXGI_QUERY_LOCK = Lock()


@dataclass(frozen=True, slots=True)
class ProcessorCores:
    classes: dict[int, int]
    threads: int


def parse_processor_cores(
    payload: bytes, *, pointer_size: int
) -> ProcessorCores | None:
    """Parse RelationProcessorCore records from GetLogicalProcessorInformationEx."""
    header = struct.Struct("<IIBB20xH")
    # GROUP_AFFINITY is a pointer-sized mask plus a group number and three
    # reserved WORDs. A core belongs to one processor group.
    minimum_size = header.size + pointer_size + 8
    classes: dict[int, int] = {}
    threads = 0
    offset = 0
    while offset < len(payload):
        if len(payload) - offset < minimum_size:
            return None
        relation, size, _, efficiency_class, group_count = header.unpack_from(
            payload, offset
        )
        if (
            relation != _RELATION_PROCESSOR_CORE
            or not minimum_size <= size <= len(payload) - offset
            or group_count != 1
        ):
            return None
        mask_offset = offset + header.size
        mask = int.from_bytes(
            payload[mask_offset : mask_offset + pointer_size], "little"
        )
        if not mask:
            return None
        classes[efficiency_class] = classes.get(efficiency_class, 0) + 1
        threads += mask.bit_count()
        offset += size
    return ProcessorCores(classes, threads) if classes else None


def _query_processor_cores() -> ProcessorCores | None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetLogicalProcessorInformationEx
    query.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    query.restype = ctypes.c_int  # BOOL
    size = ctypes.c_uint32()
    query(_RELATION_PROCESSOR_CORE, None, ctypes.byref(size))
    if ctypes.get_last_error() != _ERROR_INSUFFICIENT_BUFFER or not (
        0 < size.value <= 1024 * 1024
    ):
        return None
    data = ctypes.create_string_buffer(size.value)
    if query(_RELATION_PROCESSOR_CORE, data, ctypes.byref(size)):
        return parse_processor_cores(
            data.raw[: size.value], pointer_size=ctypes.sizeof(ctypes.c_void_p)
        )
    return None


@dataclass(frozen=True, slots=True)
class DxgiAdapter:
    name: str
    dedicated_bytes: int | None
    shared_bytes: int | None
    pci_id: str


class _AdapterDescription(ctypes.Structure):
    """DXGI_ADAPTER_DESC1, including the 64-bit adapter LUID before Flags."""

    _fields_ = [
        ("name", ctypes.c_wchar * 128),
        ("vendor_id", ctypes.c_uint32),
        ("device_id", ctypes.c_uint32),
        ("subsystem_id", ctypes.c_uint32),
        ("revision", ctypes.c_uint32),
        ("dedicated_bytes", ctypes.c_size_t),
        ("dedicated_system_bytes", ctypes.c_size_t),
        ("shared_bytes", ctypes.c_size_t),
        ("luid_low", ctypes.c_uint32),
        ("luid_high", ctypes.c_int32),
        ("flags", ctypes.c_uint32),
    ]


def _com_method(interface, slot, result_type, *arg_types):
    vtable = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    prototype = ctypes.WINFUNCTYPE(result_type, ctypes.c_void_p, *arg_types)
    return prototype(vtable[slot])


def _release(interface: ctypes.c_void_p) -> None:
    _com_method(interface, 2, ctypes.c_uint32)(interface)  # IUnknown::Release


def _describe_adapter(interface: ctypes.c_void_p) -> DxgiAdapter | None:
    description = _AdapterDescription()
    get_description = _com_method(
        interface, 10, ctypes.c_int32, ctypes.POINTER(_AdapterDescription)
    )  # IDXGIAdapter1::GetDesc1
    if get_description(interface, ctypes.byref(description)) < 0:
        return None
    name = " ".join(description.name.split())
    if not name or description.flags & _DXGI_ADAPTER_FLAG_SOFTWARE:
        return None
    pci_id = ""
    if 0 < description.vendor_id <= 0xFFFF and 0 < description.device_id <= 0xFFFF:
        pci_id = (
            rf"PCI\VEN_{description.vendor_id:04X}&DEV_{description.device_id:04X}"
            f"&SUBSYS_{description.subsystem_id:08X}&REV_{description.revision:02X}"
        )
    # A 32-bit process cannot represent a capacity of 4 GiB or more in SIZE_T.
    wide_memory = ctypes.sizeof(ctypes.c_size_t) == 8
    return DxgiAdapter(
        name,
        description.dedicated_bytes if wide_memory else None,
        description.shared_bytes if wide_memory else None,
        pci_id,
    )


def _enumerate_adapters() -> list[DxgiAdapter] | None:
    dxgi = ctypes.WinDLL("dxgi", winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
    create_factory = dxgi.CreateDXGIFactory1
    create_factory.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    create_factory.restype = ctypes.c_int32  # HRESULT
    factory = ctypes.c_void_p()
    iid = ctypes.create_string_buffer(_IID_DXGI_FACTORY1.bytes_le)
    if create_factory(iid, ctypes.byref(factory)) < 0 or not factory:
        return None
    adapters: list[DxgiAdapter] = []
    try:
        enumerate_adapter = _com_method(
            factory,
            12,
            ctypes.c_int32,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        )  # IDXGIFactory1::EnumAdapters1
        for index in range(256):
            interface = ctypes.c_void_p()
            status = enumerate_adapter(factory, index, ctypes.byref(interface))
            if status < 0 or not interface:
                if status & 0xFFFFFFFF == _DXGI_ERROR_NOT_FOUND:
                    return adapters
                return adapters or None
            try:
                adapter = _describe_adapter(interface)
                if adapter is not None:
                    adapters.append(adapter)
            finally:
                _release(interface)
        return adapters
    finally:
        _release(factory)


def _read_windows_query[T](
    query: Callable[[], T | None], lock: LockType, thread_name: str, timeout_s: float
) -> T | None:
    if sys.platform != "win32":
        return None
    result: list[T | None] = []

    def collect() -> None:
        # A query still stuck from an earlier run must not accumulate threads.
        if not lock.acquire(blocking=False):
            return
        try:
            result.append(query())
        except (OSError, AttributeError, ValueError, ctypes.ArgumentError):
            pass
        finally:
            lock.release()

    worker = Thread(target=collect, name=thread_name, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        return None
    worker.join(timeout_s)
    return result[0] if result else None


def read_windows_core_topology(*, timeout_s: float = 1.0) -> ProcessorCores | None:
    return _read_windows_query(
        _query_processor_cores, _CPU_QUERY_LOCK, "stt_app_cpu_topology", timeout_s
    )


def read_dxgi_adapters(*, timeout_s: float = 1.0) -> list[DxgiAdapter] | None:
    return _read_windows_query(
        _enumerate_adapters, _DXGI_QUERY_LOCK, "stt_app_dxgi", timeout_s
    )
