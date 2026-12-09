from __future__ import annotations

import ctypes
import json
import math
import os
import platform
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any, Protocol

from .benchmark_windows_hardware import (
    DxgiAdapter,
    ProcessorCores,
    read_dxgi_adapters,
    read_windows_core_topology,
)
from .process_tree import run_bounded


@dataclass(slots=True, frozen=True)
class CpuClockReading:
    """The effective CPU clock over one measured span, in MHz; 0 is unknown.

    `average_mhz` is the time-weighted mean, over the span, of the effective
    frequency of all logical processors together (one busy core at 5.3 GHz
    among idle ones reads lower); `nominal_mhz` the base clock Windows
    reports for the processor; `seconds` the span's length. The source is
    `\\Processor Information(_Total)\\% Processor Performance` times
    `Processor Frequency` (`_PdhProcessorClock`). No peak: the highest
    one-second mean over all processors is no core's real peak, and a short
    case's one or two intervals made it fall below the average.
    """

    average_mhz: float = 0.0
    nominal_mhz: float = 0.0
    seconds: float = 0.0

    @property
    def measured(self) -> bool:
        return self.average_mhz > 0 and self.seconds > 0

    @classmethod
    def from_dict(cls, raw: object) -> CpuClockReading:
        if not isinstance(raw, dict):
            return cls()
        reading = cls(
            average_mhz=_positive_float(raw.get("average_mhz")),
            nominal_mhz=_positive_float(raw.get("nominal_mhz")),
            seconds=_positive_float(raw.get("seconds")),
        )
        return reading if reading.measured else cls()

    def to_dict(self) -> dict[str, float]:
        return {
            "average_mhz": self.average_mhz,
            "nominal_mhz": self.nominal_mhz,
            "seconds": self.seconds,
        }


def combine_cpu_clock_readings(readings: Iterable[CpuClockReading]) -> CpuClockReading:
    """One reading for a whole run: the cases' averages weighted by their
    length. Unmeasured cases (failed ones, ones shorter than a sampling
    interval, older runs, no counter) are left out rather than counted as
    0 MHz."""
    measured = [reading for reading in readings if reading.measured]
    if not measured:
        return CpuClockReading()
    seconds = sum(reading.seconds for reading in measured)
    return CpuClockReading(
        average_mhz=sum(r.average_mhz * r.seconds for r in measured) / seconds,
        nominal_mhz=max(reading.nominal_mhz for reading in measured),
        seconds=seconds,
    )


def cpu_clock_during_run_label(reading: CpuClockReading) -> str:
    """ "5.24 GHz average over all cores (nominal 4.70 GHz)", or "".

    Facts only: whether a clock above nominal means turbo, or one at nominal
    means turbo was off, is the reader's conclusion -- the counter cannot
    say which mechanism (firmware, a vendor tool, the power plan) set it.
    """
    if not reading.measured:
        return ""
    label = f"{reading.average_mhz / 1000:.2f} GHz average over all cores"
    if reading.nominal_mhz > 0:
        label += f" (nominal {reading.nominal_mhz / 1000:.2f} GHz)"
    return label


CPU_CLOCK_EXPORT_HEADERS = ("cpu_clock_average_mhz", "cpu_nominal_mhz")


def cpu_clock_export_values(reading: CpuClockReading) -> tuple[float | None, ...]:
    """One case's clock for the export columns `CPU_CLOCK_EXPORT_HEADERS`,
    rounded to whole MHz; empty cells (None), never 0, when unmeasured."""
    if not reading.measured:
        return (None, None)
    return (
        round(reading.average_mhz),
        round(reading.nominal_mhz) if reading.nominal_mhz > 0 else None,
    )


# The environment's power fields in export column order.
POWER_EXPORT_FIELDS = (
    "power_source",
    "power_plan",
    "power_mode",
    "processor_boost_mode",
    "maximum_processor_state",
)


@dataclass(frozen=True, slots=True)
class GraphicsAdapter:
    name: str
    dedicated_bytes: int | None = None
    shared_bytes: int | None = None
    driver_version: str = ""
    driver_date: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> GraphicsAdapter:
        return cls(
            name=text_or_empty(raw.get("name")).strip(),
            dedicated_bytes=_video_memory_bytes(raw.get("dedicated_bytes")),
            shared_bytes=_video_memory_bytes(raw.get("shared_bytes")),
            driver_version=text_or_empty(raw.get("driver_version")).strip(),
            driver_date=text_or_empty(raw.get("driver_date")).strip(),
        )

    def basic_label(self) -> str:
        return (
            f"{self.name} (driver {self.driver_version})"
            if self.driver_version
            else self.name
        )

    def details_label(self) -> str:
        parts = [self.name]
        for value, label in (
            (self.dedicated_bytes, "dedicated video memory"),
            (self.shared_bytes, "shared system memory"),
        ):
            if value is not None:
                parts.append(f"{value / 2**30:.3g} GB {label}")
        if self.driver_version:
            driver = f"driver {self.driver_version}"
            if self.driver_date:
                driver += f" ({self.driver_date})"
            parts.append(driver)
        elif self.driver_date:
            parts.append(f"driver date {self.driver_date}")
        return ", ".join(parts)


def _video_memory_bytes(value: Any) -> int | None:
    if type(value) is int and 0 <= value < 2**64:
        return value
    return None


@dataclass(slots=True)
class BenchmarkEnvironment:
    os: str = ""
    python: str = ""
    cpu: str = ""
    logical_cpus: int = 0
    physical_cores: int = 0
    cpu_clock: str = ""
    cpu_cache: str = ""
    memory: str = ""
    memory_modules: str = ""
    gpus: list[str] = field(default_factory=list)
    frameworks: dict[str, str] = field(default_factory=dict)
    node: str = ""
    # Read from Windows at the start of the run (`_windows_power_facts`), as
    # readable text; empty for a run stored before they were recorded.
    power_source: str = ""
    power_plan: str = ""
    power_mode: str = ""
    processor_boost_mode: str = ""
    maximum_processor_state: str = ""
    cpu_core_types: str = ""
    gpu_adapters: list[GraphicsAdapter] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> BenchmarkEnvironment:
        if not isinstance(raw, dict):
            return cls()
        gpus = raw.get("gpus")
        frameworks = raw.get("frameworks")
        return cls(
            os=text_or_empty(raw.get("os")),
            python=text_or_empty(raw.get("python")),
            cpu=text_or_empty(raw.get("cpu")),
            # Clamped at zero, the "unknown" the exports leave empty: a
            # negative count is not a count, and exported as -1 it read as
            # measured.
            logical_cpus=max(0, safe_int(raw.get("logical_cpus"), default=0)),
            physical_cores=max(0, safe_int(raw.get("physical_cores"), default=0)),
            cpu_clock=text_or_empty(raw.get("cpu_clock")),
            cpu_cache=text_or_empty(raw.get("cpu_cache")),
            memory=text_or_empty(raw.get("memory")),
            memory_modules=text_or_empty(raw.get("memory_modules")),
            gpus=[item for item in gpus if isinstance(item, str) and item.strip()]
            if isinstance(gpus, list)
            else [],
            frameworks={
                key: value
                for key, value in frameworks.items()
                if isinstance(key, str)
                and isinstance(value, str)
                and key.strip()
                and value.strip()
            }
            if isinstance(frameworks, dict)
            else {},
            node=text_or_empty(raw.get("node")),
            power_source=text_or_empty(raw.get("power_source")),
            power_plan=text_or_empty(raw.get("power_plan")),
            power_mode=text_or_empty(raw.get("power_mode")),
            processor_boost_mode=text_or_empty(raw.get("processor_boost_mode")),
            maximum_processor_state=text_or_empty(raw.get("maximum_processor_state")),
            cpu_core_types=text_or_empty(raw.get("cpu_core_types")),
            gpu_adapters=[
                adapter
                for item in _payload_entries(raw.get("gpu_adapters"))
                if (adapter := GraphicsAdapter.from_dict(item)).name
            ],
        )

    def gpu_details_labels(self) -> list[str]:
        return [adapter.details_label() for adapter in self.gpu_adapters]

    def summary_details(
        self, cpu_clock_during_run: CpuClockReading | None = None
    ) -> dict[str, Any]:
        """The rows every view of a run shows, in one order.

        `cpu_clock_during_run` is the run's combined reading
        (`combine_cpu_clock_readings` over its cases): it belongs to the
        cases, not to this snapshot, and sits beside the nominal clock.
        """
        # `or ""` on the two core counts is load-bearing: three of the four
        # consumers of this mapping (`_BenchmarkDetailsView.set_entry`,
        # `format_benchmark_summary`, `benchmark_history._context_rows`) drop
        # a value only when it is "" (or a falsy container), and an int 0
        # passes their filters and renders as a bare "0" for a machine whose
        # core count could not be read. Only the CLI's `_print_environment`
        # drops a 0 itself.
        return {
            "OS": self.os,
            "Python": self.python,
            "CPU": self.cpu,
            **(
                {"CPU cores": self.cpu_core_types}
                if self.cpu_core_types
                else {
                    "Logical CPU cores": self.logical_cpus or "",
                    "Physical CPU cores": self.physical_cores or "",
                }
            ),
            "CPU clock": self.cpu_clock,
            "CPU clock during the run": cpu_clock_during_run_label(
                cpu_clock_during_run or CpuClockReading()
            ),
            "CPU cache": self.cpu_cache,
            "Power source": self.power_source,
            "Power plan": self.power_plan,
            "Power mode": self.power_mode,
            # The plan's stored values: firmware, a vendor tool or the power
            # mode can still cap the clock, which the row above shows.
            "Processor boost mode (power plan)": self.processor_boost_mode,
            "Maximum processor state (power plan)": self.maximum_processor_state,
            "Memory": self.memory,
            "Memory modules": self.memory_modules,
            "GPU": self.gpu_details_labels() or self.gpus,
            "Frameworks": [
                f"{name} {version}" for name, version in self.frameworks.items()
            ],
            "Node.js": self.node,
        }


@dataclass(slots=True, frozen=True)
class _HardwareFacts:
    """What one PowerShell query can say about this machine's CPU and RAM.

    Every field is best-effort: a query that fails, times out or returns
    something unparsable leaves all of them at these defaults, and the CPU
    name then falls back to `platform.processor()` exactly as it did before
    the query existed.
    """

    cpu: str = ""
    physical_cores: int = 0
    cpu_clock: str = ""
    cpu_cache: str = ""
    memory_modules: str = ""


def collect_benchmark_environment() -> BenchmarkEnvironment:
    hardware = _windows_hardware_facts()
    power = _windows_power_facts()
    topology = read_windows_core_topology()
    gpus = _gpu_inventory()
    return BenchmarkEnvironment(
        os=_os_label(),
        python=_python_label(),
        cpu=_cpu_label(hardware.cpu),
        logical_cpus=topology.threads
        if topology is not None
        else (os.cpu_count() or 0),
        physical_cores=sum(topology.classes.values())
        if topology is not None
        else hardware.physical_cores,
        cpu_clock=hardware.cpu_clock,
        cpu_cache=hardware.cpu_cache,
        memory=_memory_label(),
        memory_modules=hardware.memory_modules,
        gpus=list(dict.fromkeys(adapter.basic_label() for adapter in gpus)),
        frameworks=_framework_versions(),
        node=_node_version(),
        power_source=power.power_source,
        power_plan=power.power_plan,
        power_mode=power.power_mode,
        processor_boost_mode=power.processor_boost_mode,
        maximum_processor_state=power.maximum_processor_state,
        cpu_core_types=_cpu_core_types_label(topology),
        gpu_adapters=gpus,
    )


def _cpu_core_types_label(topology: ProcessorCores | None) -> str:
    if topology is None or len(topology.classes) < 2:
        return ""
    classes = sorted(topology.classes.items(), reverse=True)
    if len(classes) == 2:
        cores = f"{classes[0][1]} performance + {classes[1][1]} efficiency cores"
    else:
        cores = " + ".join(
            f"{count} {'core' if count == 1 else 'cores'} in efficiency class {level}"
            for level, count in classes
        )
    return f"{cores}, {topology.threads} threads"


def _os_label() -> str:
    release = platform.release()
    version = platform.version()
    machine = platform.machine()
    parts = [platform.system()]
    if release:
        parts.append(release)
    if version:
        parts.append(f"({version})")
    if machine:
        parts.append(machine)
    return " ".join(part for part in parts if part).strip()


def _python_label() -> str:
    implementation = platform.python_implementation()
    version = platform.python_version()
    bitness = platform.architecture()[0]
    return f"{implementation} {version} {bitness}".strip()


def _cpu_label(detected: str = "") -> str:
    if detected:
        return detected

    cpu = platform.processor().strip()
    if cpu:
        return cpu

    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        try:
            content = cpuinfo.read_text(encoding="utf-8", errors="ignore")
            for line in content.splitlines():
                if line.lower().startswith("model name"):
                    _, _, value = line.partition(":")
                    value = value.strip()
                    if value:
                        return value
        except OSError:
            pass
    return "Unknown CPU"


# One PowerShell process answers for both WMI classes. The CIM query is the
# expensive part of this collection, not the launch: measured on one Windows
# 11 machine, a bare `powershell` launch takes 0.13-0.16 s, the shorter
# video-controller query 0.34-0.38 s and this whole query 1.40-1.60 s. So the
# CPU name, which used to be a query of its own (1.34-1.39 s), comes out of
# this payload, and the added memory question costs about 0.04 s on top of it
# rather than a second query. `@(...)` keeps a single-socket / single-module
# machine from collapsing to a bare object, which the parser still accepts.
_HARDWARE_QUERY = (
    "@{ cpu = @(Get-CimInstance Win32_Processor | Select-Object Name, "
    "MaxClockSpeed, NumberOfCores, NumberOfLogicalProcessors, L2CacheSize, "
    "L3CacheSize); memory = @(Get-CimInstance Win32_PhysicalMemory | "
    "Select-Object Capacity, Speed, ConfiguredClockSpeed, SMBIOSMemoryType) }"
    " | ConvertTo-Json -Depth 3 -Compress"
)

# SMBIOS "Memory Device -- Type" (structure type 17, offset 12h), which is what
# `Win32_PhysicalMemory.SMBIOSMemoryType` reports verbatim. Transcribed from the
# DMTF table as implemented by dmidecode's `dmi_memory_device_type` and by
# smbios-lib: 0x12 DDR, 0x13 DDR2, 0x14 DDR2 FB-DIMM, 0x15-0x17 reserved,
# 0x18 DDR3, 0x19 FBD2, 0x1A DDR4, 0x1B-0x1E LPDDR..LPDDR4, 0x1F logical
# non-volatile device, 0x20 HBM, 0x21 HBM2, 0x22 DDR5, 0x23 LPDDR5, 0x24 HBM3.
# This is NOT the `Win32_PhysicalMemory.MemoryType` enumeration, where DDR is 20
# and DDR2 is 21; the two tables agree only from DDR3 (24) upwards, so reading
# one table with the other's numbers mislabels exactly the pre-DDR3 machines.
_SMBIOS_MEMORY_TYPES = {
    18: "DDR",
    19: "DDR2",
    20: "DDR2 FB-DIMM",
    24: "DDR3",
    25: "FBD2",
    26: "DDR4",
    27: "LPDDR",
    28: "LPDDR2",
    29: "LPDDR3",
    30: "LPDDR4",
    32: "HBM",
    33: "HBM2",
    34: "DDR5",
    35: "LPDDR5",
    36: "HBM3",
}

# Anything the table does not name is reported without a number, because the
# raw SMBIOS code says nothing to a reader and guessing a generation is worse
# than admitting the type is unknown.
_UNKNOWN_MEMORY_TYPE = "RAM"


def _windows_hardware_facts() -> _HardwareFacts:
    if platform.system().lower() != "windows":
        # Reading the same facts out of /proc/cpuinfo is a separate job and
        # nothing here needs it: the app only runs on Windows.
        return _HardwareFacts()
    lines = _command_lines(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            _HARDWARE_QUERY,
        ],
        timeout=6.0,
    )
    if not lines:
        return _HardwareFacts()
    try:
        # `-Compress` yields one line; joining is only for the case where it
        # does not, and JSON carries no raw newline inside a string anyway.
        payload = json.loads("".join(lines))
    except ValueError:
        return _HardwareFacts()
    return _hardware_facts_from_payload(payload)


def _hardware_facts_from_payload(payload: object) -> _HardwareFacts:
    if not isinstance(payload, dict):
        return _HardwareFacts()
    processors = _payload_entries(payload.get("cpu"))
    modules = _payload_entries(payload.get("memory"))
    first = processors[0] if processors else {}
    name = first.get("Name")
    return _HardwareFacts(
        # A `Name` WMI could not read is JSON null, and `str()` of that is
        # the word 'None'; no name is the honest value and the caller falls
        # back to `platform.processor()` for it.
        cpu=" ".join(name.split()) if isinstance(name, str) else "",
        physical_cores=sum(
            max(safe_int(entry.get("NumberOfCores"), default=0), 0)
            for entry in processors
        ),
        cpu_clock=_cpu_clock_label(safe_int(first.get("MaxClockSpeed"), default=0)),
        # Clock and cache describe one processor package. Two identical
        # sockets each have this much cache, and summing them would claim a
        # single shared cache that does not exist; only the core count adds up.
        cpu_cache=_cpu_cache_label(
            safe_int(first.get("L2CacheSize"), default=0),
            safe_int(first.get("L3CacheSize"), default=0),
        ),
        memory_modules=_memory_modules_label(modules),
    )


def _payload_entries(value: object) -> list[dict[str, Any]]:
    """Accept the array the query builds and the bare object it would yield
    without its `@(...)` wrapper.

    Without the wrapper a single CIM object is a bare object, not a
    one-element array; with it the array survives because it sits in a
    hashtable property -- a bare `@(1)` on the pipeline is still enumerated
    -- and neither PowerShell 5.1 nor 7.6 unwraps it there (measured). The
    tolerance is for a query edited to drop the wrapper and for shells older
    than this machine can run.
    """
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [entry for entry in value if isinstance(entry, dict)]
    return []


def _cpu_clock_label(max_clock_mhz: int) -> str:
    """`MaxClockSpeed` is the nominal (base) frequency Windows reports.

    Turbo is not in it and cannot be read from WMI, which is why the label
    says "nominal" rather than "max": a 4.70 GHz part that boosts to 5.30 GHz
    would otherwise be recorded as if 4.70 were its ceiling.
    """
    if max_clock_mhz <= 0:
        return ""
    return f"{max_clock_mhz / 1000:.2f} GHz nominal"


def _cpu_cache_label(l2_kb: int, l3_kb: int) -> str:
    """WMI reports cache sizes in KiB.

    They are rendered as "MB" the way every OS tool writes a cache size, so
    the number is really MiB: 6144 KiB reads as "6 MB". This is deliberately
    neither `_format_bytes` (whose 1024 ladder is for byte totals and always
    keeps one decimal) nor the decimal megabytes of `MODEL_ESTIMATED_SIZE_MB`.
    """
    parts = [
        f"{name} {_mebibytes(size_kb)} MB"
        for name, size_kb in (("L2", l2_kb), ("L3", l3_kb))
        if size_kb > 0
    ]
    return ", ".join(parts)


def _memory_modules_label(modules: list[dict[str, Any]]) -> str:
    """Describe the installed modules, grouped by everything that matters.

    The rated speed beside the configured one is meant to show a kit running
    below its rating, and on the one machine measured it cannot: with
    XMP/EXPO off the BIOS fills SMBIOS `Speed` (offset 15h, "maximum capable
    speed") with the JEDEC profile as well, so a G.Skill F5-6000 kit at 4800
    reports 4800/4800 and reads exactly like a DDR5-4800 kit. The "rated N
    MT/s, running at M MT/s" clause therefore has no known producer; it
    stays because a BIOS that reports the profile's rating as the maximum
    would make it fire and it costs nothing. The part number is what would
    tell the two kits apart, and it is not collected.
    """
    groups: dict[tuple[int, int, int, int], int] = {}
    for module in modules:
        if not isinstance(module, dict):
            continue
        key = (
            max(safe_int(module.get("Capacity"), default=0), 0),
            safe_int(module.get("SMBIOSMemoryType"), default=0),
            max(safe_int(module.get("Speed"), default=0), 0),
            max(safe_int(module.get("ConfiguredClockSpeed"), default=0), 0),
        )
        capacity, type_code, rated, configured = key
        if (
            capacity <= 0
            and type_code not in _SMBIOS_MEMORY_TYPES
            and rated <= 0
            and configured <= 0
        ):
            # An entry that says nothing at all; "1 x RAM" would be noise.
            continue
        groups[key] = groups.get(key, 0) + 1
    return " + ".join(_memory_group_label(key, count) for key, count in groups.items())


def _memory_group_label(key: tuple[int, int, int, int], count: int) -> str:
    capacity, type_code, rated, configured = key
    # With only one of the two speeds known it has to serve as both: naming a
    # rated speed the module may not be running at is the misleading half.
    effective_rated = rated or configured
    effective_configured = configured or rated

    descriptor = _SMBIOS_MEMORY_TYPES.get(type_code, _UNKNOWN_MEMORY_TYPE)
    if effective_rated > 0:
        descriptor = f"{descriptor}-{effective_rated}"
    if capacity > 0:
        descriptor = f"{_drop_trailing_zero(_format_bytes(capacity))} {descriptor}"

    label = f"{count} x {descriptor}"
    if rated > 0 and configured > 0 and rated != configured:
        label += f", rated {rated} MT/s, running at {configured} MT/s"
    elif effective_configured > 0:
        label += f", running at {effective_configured} MT/s"
    if effective_configured > 0:
        # One 64-bit channel transfers 8 bytes per transfer. WMI does not say
        # how many channels are populated, so this is never multiplied and the
        # label says "per channel" instead of pretending to a system total.
        label += (
            f" ({effective_configured * 8 / 1000:.1f} GB/s per channel, theoretical)"
        )
    return label


def _mebibytes(size_kb: int) -> str:
    return _drop_trailing_zero(f"{size_kb / 1024:.1f}")


def _drop_trailing_zero(text: str) -> str:
    """Turn "16.0" into "16" and "16.0 GB" into "16 GB"."""
    number, separator, rest = text.partition(" ")
    if number.endswith(".0"):
        number = number[:-2]
    return number + separator + rest


@dataclass(slots=True, frozen=True)
class _PowerFacts:
    """The Windows power settings that can cap the CPU clock, as text."""

    power_source: str = ""
    power_plan: str = ""
    power_mode: str = ""
    processor_boost_mode: str = ""
    maximum_processor_state: str = ""


# The processor power-management subgroup and its two settings that decide how
# far the clock may rise (`powercfg /qh SCHEME_CURRENT SUB_PROCESSOR`).
_SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
_PERFBOOSTMODE = "be337238-0d82-4146-a960-4f3749d470c7"
_PROCTHROTTLEMAX = "bc5038f7-23e0-4960-96da-33abaf5935ec"
# `powercfg`'s own names for the boost-mode indexes.
_BOOST_MODES = {
    0: "Disabled",
    1: "Enabled",
    2: "Aggressive",
    3: "Efficient Enabled",
    4: "Efficient Aggressive",
    5: "Aggressive At Guaranteed",
    6: "Efficient Aggressive At Guaranteed",
}
# The plan's type (`powercfg /qh SCHEME_CURRENT SUB_NONE PERSONALITY`): 0 Power
# saver, 1 High performance, 2 Balanced. Windows offers the power mode only on
# Balanced "or any plan that is derived from Balanced" (Microsoft's "Customize
# the Windows performance power slider", read 2026-12-08); on High performance
# and Power saver the overlay call still answers, with the all-zero GUID.
_SUB_NONE = "fea3413e-7e05-4911-9a71-700331f1c294"
_PERSONALITY = "245d8541-3943-4422-b025-13a784f679b7"
_PERSONALITY_BALANCED = 2
# The power mode of Settings > System > Power is an overlay on the plan. No
# overlay is "Balanced" (read on this machine); the others are Microsoft's
# overlay GUIDs (`PowerGetUserConfiguredACPowerMode` documentation), with
# Windows 11's names.
_POWER_MODE_OVERLAYS = {
    "00000000-0000-0000-0000-000000000000": "Balanced",
    "961cc777-2547-4f9d-8174-7d86181b8a7a": "Best power efficiency",
    "3af9b8d9-7c97-431d-ad78-34a8bfea439f": "Better performance",
    "ded574b5-45a0-4f42-8737-46345c09c238": "Best performance",
}
_NO_SYSTEM_BATTERY = 128
_UNKNOWN_BYTE = 255


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_text(cls, text: str) -> _Guid:
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    def text(self) -> str:
        return str(uuid.UUID(bytes_le=bytes(self)))


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _windows_power_facts() -> _PowerFacts:
    """Read the power source, plan, mode, boost mode and maximum processor
    state. Read-only calls of `powrprof.dll` (2.6 ms measured), never a
    `powercfg` write; anything that fails leaves the fields empty."""
    if platform.system().lower() != "windows":
        return _PowerFacts()
    try:
        kernel32 = ctypes.WinDLL("kernel32")
        powrprof = ctypes.WinDLL("powrprof")
        status = _SystemPowerStatus()
        if not kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            status = _SystemPowerStatus(_UNKNOWN_BYTE, _UNKNOWN_BYTE, _UNKNOWN_BYTE)
        on_ac = status.ACLineStatus != 0
        plan_name = ""
        personality = boost = maximum = None
        active = ctypes.POINTER(_Guid)()
        if powrprof.PowerGetActiveScheme(None, ctypes.byref(active)) == 0:
            try:
                plan_name = _power_plan_name(powrprof, active)
                personality = _power_setting_index(
                    powrprof, active, _SUB_NONE, _PERSONALITY, on_ac
                )
                boost = _power_setting_index(
                    powrprof, active, _SUB_PROCESSOR, _PERFBOOSTMODE, on_ac
                )
                maximum = _power_setting_index(
                    powrprof, active, _SUB_PROCESSOR, _PROCTHROTTLEMAX, on_ac
                )
            finally:
                kernel32.LocalFree(active)
        return _power_facts_from_values(
            ac_line_status=status.ACLineStatus,
            battery_flag=status.BatteryFlag,
            battery_percent=status.BatteryLifePercent,
            saver_on=bool(status.SystemStatusFlag & 1),
            plan_name=plan_name,
            plan_personality=personality,
            overlay_guid=_power_overlay_guid(powrprof),
            boost_mode=boost,
            maximum_state=maximum,
        )
    except Exception:
        return _PowerFacts()


def _power_plan_name(powrprof: Any, scheme: Any) -> str:
    size = ctypes.c_ulong(0)
    if powrprof.PowerReadFriendlyName(
        None, scheme, None, None, None, ctypes.byref(size)
    ):
        return ""
    if size.value < 2:
        # Not even one UTF-16 character: no name to read.
        return ""
    # Two bytes more than reported: a terminator the vendor may not have
    # written, so no read can run past the buffer. The name is read for the
    # length the call reports back, not up to a terminator.
    buffer = ctypes.create_string_buffer(size.value + 2)
    if powrprof.PowerReadFriendlyName(
        None, scheme, None, None, buffer, ctypes.byref(size)
    ):
        return ""
    return (
        ctypes.wstring_at(buffer, min(size.value // 2, len(buffer) // 2))
        .rstrip("\x00")
        .strip()
    )


def _power_setting_index(
    powrprof: Any, scheme: Any, subgroup_text: str, setting: str, on_ac: bool
) -> int | None:
    """The plan's value for the current power source (AC or battery)."""
    read = powrprof.PowerReadACValueIndex if on_ac else powrprof.PowerReadDCValueIndex
    value = ctypes.c_ulong()
    subgroup = _Guid.from_text(subgroup_text)
    setting_guid = _Guid.from_text(setting)
    if read(
        None,
        scheme,
        ctypes.byref(subgroup),
        ctypes.byref(setting_guid),
        ctypes.byref(value),
    ):
        return None
    return int(value.value)


def _power_overlay_guid(powrprof: Any) -> str:
    """The power mode overlay, or "" where Windows has no such call."""
    overlay = _Guid()
    try:
        status = powrprof.PowerGetEffectiveOverlayScheme(ctypes.byref(overlay))
    except AttributeError:
        return ""
    return overlay.text() if status == 0 else ""


def _power_facts_from_values(
    *,
    ac_line_status: int,
    battery_flag: int,
    battery_percent: int,
    saver_on: bool,
    plan_name: str,
    plan_personality: int | None,
    overlay_guid: str,
    boost_mode: int | None,
    maximum_state: int | None,
) -> _PowerFacts:
    if ac_line_status == 1:
        source = (
            "AC power (no battery)"
            if battery_flag == _NO_SYSTEM_BATTERY
            else "AC power"
        )
    elif ac_line_status == 0:
        source = (
            f"Battery ({battery_percent} %)"
            if battery_percent != _UNKNOWN_BYTE
            else "Battery"
        )
    else:
        source = ""
    if source and saver_on:
        source += ", battery saver on"
    # Only a Balanced-type plan has a power mode; on any other (or a plan whose
    # type cannot be read) the overlay's all-zero answer would read as a
    # "Balanced" mode that Windows does not offer there.
    if overlay_guid and plan_personality == _PERSONALITY_BALANCED:
        mode = _POWER_MODE_OVERLAYS.get(overlay_guid, f"unknown ({overlay_guid})")
    else:
        mode = ""
    return _PowerFacts(
        power_source=source,
        power_plan=plan_name,
        power_mode=mode,
        processor_boost_mode=(
            _BOOST_MODES.get(boost_mode, f"unknown ({boost_mode})")
            if boost_mode is not None
            else ""
        ),
        maximum_processor_state=(
            f"{maximum_state} %" if maximum_state is not None else ""
        ),
    )


# ---------------------------------------------------------------------------
# The clock the CPU really ran at while a case executed.
# ---------------------------------------------------------------------------

# How often the background sampler asks the counter while a case runs. The
# counter answers for the whole interval since its previous collection, so
# the average always spans the case; the interval only bounds what a stall
# of the sampler can lose.
_CPU_CLOCK_INTERVAL_S = 1.0
# A case shorter than one whole sampling interval records no clock: its one
# or two collections are a noisy figure for a span that short, and the run's
# clock row is left out when no finished case reached it.
_CPU_CLOCK_MIN_SECONDS = _CPU_CLOCK_INTERVAL_S
# Opening the counter took 0.47 s on the development machine (the first query
# loads the performance providers). One that hangs costs the clock figures,
# never the benchmark.
_CPU_CLOCK_OPEN_TIMEOUT_S = 5.0


class _ClockSource(Protocol):
    def collect(self) -> tuple[float, float] | None:
        """(percent of nominal, nominal MHz) since the previous collection.

        `None`: the counter took its sample but holds no usable value. An
        exception: no sample was taken, so the counter's next interval still
        starts at its last successful collection.
        """
        ...

    def close(self) -> None: ...


class _PdhCounterValue(ctypes.Structure):
    _fields_ = [("CStatus", ctypes.c_ulong), ("doubleValue", ctypes.c_double)]


class _PdhProcessorClock:
    """Windows' effective-frequency counter, read through PDH.

    `% Processor Performance` is the share of the nominal clock the
    processors really ran at over the interval between two collections
    (above 100 with turbo); `Processor Frequency` is the nominal clock in
    MHz. Measured on a Ryzen 5 7600X (nominal 4701 MHz): about 102-108 % on
    a busy desktop, 111.4 % (5237 MHz) under an all-core load, while
    `CallNtPowerInformation(ProcessorInformation)`'s `CurrentMhz` read 4701
    throughout -- so that call is not used. English counter names
    (`PdhAddEnglishCounterW`) work on a German Windows as well.
    """

    _PERFORMANCE = "\\Processor Information(_Total)\\% Processor Performance"
    _FREQUENCY = "\\Processor Information(_Total)\\Processor Frequency"
    _FMT_DOUBLE = 0x00000200
    _FMT_NOCAP100 = 0x00008000
    # PDH_CSTATUS_VALID_DATA and PDH_CSTATUS_NEW_DATA.
    _VALID_STATUSES = (0, 1)

    def __init__(self) -> None:
        pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhGetFormattedCounterValue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.POINTER(_PdhCounterValue),
        ]
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        for function in (
            pdh.PdhOpenQueryW,
            pdh.PdhAddEnglishCounterW,
            pdh.PdhCollectQueryData,
            pdh.PdhGetFormattedCounterValue,
            pdh.PdhCloseQuery,
        ):
            function.restype = ctypes.c_ulong
        self._pdh = pdh
        query = ctypes.c_void_p()
        status = pdh.PdhOpenQueryW(None, None, ctypes.byref(query))
        if status:
            raise OSError(f"PdhOpenQueryW failed: 0x{status:08x}")
        self._query = query
        try:
            self._performance = self._add(self._PERFORMANCE)
            self._frequency = self._add(self._FREQUENCY)
        except OSError:
            pdh.PdhCloseQuery(query)
            raise

    def _add(self, path: str) -> ctypes.c_void_p:
        counter = ctypes.c_void_p()
        status = self._pdh.PdhAddEnglishCounterW(
            self._query, path, None, ctypes.byref(counter)
        )
        if status:
            raise OSError(f"PdhAddEnglishCounterW({path}) failed: 0x{status:08x}")
        return counter

    def _value(self, counter: ctypes.c_void_p, flags: int) -> float | None:
        value = _PdhCounterValue()
        status = self._pdh.PdhGetFormattedCounterValue(
            counter, flags, None, ctypes.byref(value)
        )
        if status or value.CStatus not in self._VALID_STATUSES:
            return None
        return float(value.doubleValue)

    def collect(self) -> tuple[float, float] | None:
        status = self._pdh.PdhCollectQueryData(self._query)
        if status:
            raise OSError(f"PdhCollectQueryData failed: 0x{status:08x}")
        percent = self._value(self._performance, self._FMT_DOUBLE | self._FMT_NOCAP100)
        nominal = self._value(self._frequency, self._FMT_DOUBLE)
        if percent is None or nominal is None:
            return None
        return percent, nominal

    def close(self) -> None:
        self._pdh.PdhCloseQuery(self._query)


class CpuClockMonitor:
    """Measures the effective CPU clock over each case of a benchmark.

    The sampler primes the counter before the case, collects every
    `interval_s` and takes a final sample for `end`. The case runner
    waits at most one interval plus grace at either boundary.
    """

    # Grace beyond one sampling interval for the sampler at either boundary.
    _STOP_JOIN_GRACE_S = 2.0

    def __init__(
        self,
        source: _ClockSource | None,
        *,
        interval_s: float = _CPU_CLOCK_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._interval_s = interval_s
        self._clock = clock
        self._lock = threading.Lock()
        # (interval seconds, percent of nominal, nominal MHz) per collection.
        self._samples: list[tuple[float, float, float]] = []
        self._last_collected = 0.0
        self._stop = threading.Event()
        self._sample_at_end = False
        self._thread: threading.Thread | None = None

    @staticmethod
    def _collect(
        source: _ClockSource | None,
    ) -> tuple[bool, tuple[float, float] | None]:
        """Whether the counter took a sample, and its value (see `_ClockSource`)."""
        if source is None:
            return False, None
        try:
            return True, source.collect()
        except Exception:
            return False, None

    def sample(self) -> None:
        """Record the interval since the previous collection that took a sample."""
        source = self._source
        sampled, value = self._collect(source)
        now = self._clock()
        with self._lock:
            if source is None or source is not self._source:
                # Dropped while the call was in flight:
                # whatever it returns is not this monitor's to record.
                return
            span = now - self._last_collected
            if sampled:
                self._last_collected = now
            if value is None:
                return
            percent, nominal = value
            if (
                span > 0
                and math.isfinite(percent)
                and math.isfinite(nominal)
                and percent > 0
                and nominal > 0
            ):
                self._samples.append((span, percent, nominal))

    def begin(self) -> None:
        self._stop_sampling()
        with self._lock:
            self._samples = []
        if self._source is not None:
            self._start_sampling()

    def _start_sampling(self) -> None:
        self._stop = threading.Event()
        primed = threading.Event()
        thread = threading.Thread(
            target=self._sample_until_stopped,
            args=(self._stop, primed),
            name="stt_app_cpu_clock",
            daemon=True,
        )
        try:
            thread.start()
        except (RuntimeError, MemoryError):
            return
        self._thread = thread
        if not primed.wait(self._interval_s + self._STOP_JOIN_GRACE_S):
            self._stop.set()
            self._source = self._thread = None

    def _sample_until_stopped(
        self, stop: threading.Event, primed: threading.Event
    ) -> None:
        self._collect(self._source)
        if stop.is_set():
            return
        with self._lock:
            self._last_collected = self._clock()
        primed.set()
        while not stop.wait(self._interval_s):
            self.sample()
        if self._sample_at_end:
            self.sample()

    def _stop_sampling(self, *, sample_at_end: bool = False) -> bool:
        """Stops the sampler; False when it was still inside the counter.

        A thread that outlived the join is stuck in a Windows call on this
        counter. The counter is then abandoned like one that hung on open:
        never collected on from a second thread, never closed under the
        first (it leaks with the thread) and given no second sampler. The
        monitor is inert from here on, so this and later cases read unmeasured.
        """
        thread, self._thread = self._thread, None
        self._sample_at_end = sample_at_end
        self._stop.set()
        if thread is None:
            return True
        thread.join(timeout=self._interval_s + self._STOP_JOIN_GRACE_S)
        if not thread.is_alive():
            return True
        self._source = None
        return False

    def end(self) -> CpuClockReading:
        try:
            stopped = self._stop_sampling(sample_at_end=True)
            with self._lock:
                samples = list(self._samples)
                self._samples = []
            return _reading_from_samples(samples) if stopped else CpuClockReading()
        except Exception:
            return CpuClockReading()

    def close(self) -> None:
        self._stop_sampling()
        source, self._source = self._source, None
        if source is not None:
            try:
                source.close()
            except Exception:
                pass


def _reading_from_samples(samples: list[tuple[float, float, float]]) -> CpuClockReading:
    seconds = sum(span for span, _percent, _nominal in samples)
    if seconds < _CPU_CLOCK_MIN_SECONDS:
        return CpuClockReading()
    return CpuClockReading(
        average_mhz=sum(
            span * percent * nominal / 100.0 for span, percent, nominal in samples
        )
        / seconds,
        nominal_mhz=max(nominal for _span, _percent, nominal in samples),
        seconds=seconds,
    )


def open_cpu_clock_monitor(
    *,
    source_factory: Callable[[], _ClockSource] | None = None,
    timeout_s: float = _CPU_CLOCK_OPEN_TIMEOUT_S,
) -> CpuClockMonitor:
    """A monitor on Windows' counter, or an inert one when it cannot be had.

    The counter is opened on a helper thread and waited for at most
    `timeout_s`, before the first case starts, so its cost lands in no
    measured span and a hang costs only the clock figures. A counter that
    opens after the wait gave up is closed by the helper itself, since no
    monitor will ever own it.
    """
    if source_factory is None:
        if platform.system().lower() != "windows":
            return CpuClockMonitor(None)
        source_factory = _PdhProcessorClock
    lock = threading.Lock()
    opened: list[_ClockSource] = []
    abandoned = threading.Event()

    def _open() -> None:
        try:
            source = source_factory()
        except Exception:
            return
        with lock:
            if not abandoned.is_set():
                opened.append(source)
                return
        try:
            source.close()
        except Exception:
            pass

    opener = threading.Thread(target=_open, name="stt_app_cpu_clock_open", daemon=True)
    opener.start()
    opener.join(timeout=timeout_s)
    with lock:
        abandoned.set()
        source = opened[0] if opened else None
    return CpuClockMonitor(source)


def _positive_float(value: Any) -> float:
    """A finite positive number from stored JSON, else 0 (unknown)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        number = float(value)
    except OverflowError:
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def _memory_label() -> str:
    if platform.system().lower() == "windows":
        value = _windows_total_memory_bytes()
        if value > 0:
            return _format_bytes(value)

    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            content = meminfo.read_text(encoding="utf-8", errors="ignore")
            for line in content.splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return _format_bytes(int(parts[1]) * 1024)
        except (OSError, ValueError):
            pass
    return ""


def _windows_total_memory_bytes() -> int:
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        state = MEMORYSTATUSEX()
        state.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
            return int(state.ullTotalPhys)
    except Exception:
        return 0
    return 0


def _gpu_inventory() -> list[GraphicsAdapter]:
    if platform.system().lower() != "windows":
        return []
    drivers = _windows_display_drivers()
    adapters = read_dxgi_adapters()
    if adapters is None:
        # A failed DXGI query still leaves the names and driver metadata WMI knew.
        return [
            GraphicsAdapter(
                name,
                dedicated_bytes=_wmi_dedicated_bytes(row),
                driver_version=_wmi_text(row, "DriverVersion"),
                driver_date=_wmi_text(row, "DriverDate"),
            )
            for row in drivers
            if (name := _wmi_text(row, "Name"))
        ]
    return [_merge_adapter_driver(adapter, drivers) for adapter in adapters]


def _windows_display_drivers() -> list[dict[str, Any]]:
    lines = _command_lines(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (
                "Get-CimInstance Win32_VideoController | Select-Object Name, PNPDeviceID, "
                "DriverVersion, @{Name='DriverDate'; Expression={if ($_.DriverDate) { "
                "$_.DriverDate.ToString('yyyy-MM-dd', [CultureInfo]::InvariantCulture) "
                "}}}, @{Name='DedicatedBytes'; Expression={ "
                "$device = 'HKLM:\\SYSTEM\\CurrentControlSet\\Enum\\' + $_.PNPDeviceID; "
                "$driver = Get-ItemPropertyValue -LiteralPath $device -Name Driver "
                "-ErrorAction SilentlyContinue; if ($driver) { "
                "Get-ItemPropertyValue -LiteralPath "
                "('HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\' + $driver) "
                "-Name 'HardwareInformation.qwMemorySize' -ErrorAction SilentlyContinue "
                "}}} | ConvertTo-Json -Compress"
            ),
        ],
        timeout=4.0,
    )
    if not lines:
        return []
    try:
        rows = _payload_entries(json.loads("".join(lines)))
    except ValueError:
        return []
    return [
        row
        for row in rows
        if _wmi_text(row, "Name").casefold() != "microsoft basic render driver"
        and not _wmi_text(row, "PNPDeviceID").upper().startswith("ROOT\\BASICRENDER\\")
    ]


def _wmi_text(row: dict[str, Any], key: str) -> str:
    return " ".join(text_or_empty(row.get(key)).split())


def _wmi_pci_id(row: dict[str, Any]) -> str:
    prefix, _, instance = _wmi_text(row, "PNPDeviceID").upper().rpartition("\\")
    return prefix if instance and prefix.startswith("PCI\\") else ""


def _wmi_dedicated_bytes(row: dict[str, Any]) -> int | None:
    return _video_memory_bytes(row.get("DedicatedBytes")) or None


def _merge_adapter_driver(
    adapter: DxgiAdapter, drivers: list[dict[str, Any]]
) -> GraphicsAdapter:
    matches = [
        row for row in drivers if adapter.pci_id and _wmi_pci_id(row) == adapter.pci_id
    ]
    if not matches:
        matches = [
            row
            for row in drivers
            if _wmi_text(row, "Name").casefold() == adapter.name.casefold()
            and not (adapter.pci_id and _wmi_pci_id(row))
        ]

    def unambiguous(key: str) -> str:
        values = {_wmi_text(row, key) for row in matches}
        return values.pop() if len(values) == 1 else ""

    # The driver's QWORD can be the installed capacity when DXGI exposes
    # slightly less (the Arc A750 here reports 8 GiB vs 7.91 GiB).
    capacities = {_wmi_dedicated_bytes(row) for row in matches}
    installed = capacities.pop() if len(capacities) == 1 else None
    return GraphicsAdapter(
        adapter.name,
        installed if installed is not None else adapter.dedicated_bytes,
        adapter.shared_bytes,
        unambiguous("DriverVersion"),
        unambiguous("DriverDate"),
    )


# The Node.js packages the WebGPU runner loads, by the label a run records.
_NODE_PACKAGES = {
    "Transformers.js": "@huggingface/transformers",
    "Tokenizers.js": "@huggingface/tokenizers",
    "ONNX Runtime Node": "onnxruntime-node",
    "ONNX Runtime Web": "onnxruntime-web",
}
# What `_framework_versions` records about the app itself, and how a reader
# is told: the version is the app's, the others qualify it.
_APP_FRAMEWORK_LABELS = {
    "stt_app": "stt_app",
    "stt_app installed metadata": "installed metadata",
    "stt_app source": "source revision",
}


def framework_groups(frameworks: dict[str, str]) -> list[tuple[str, str]]:
    """A run's recorded framework versions as one line per kind.

    The app and its source revision, the Python-side runtimes, the Node.js
    runtimes of the WebGPU runner, and CUDA; a kind the run recorded nothing
    for is left out. Every key `_framework_versions` writes that is not the
    app's, a Node.js package or CUDA is a Python package, so that is where an
    unknown key of an older run goes too. In one comma-separated line the
    fourteen entries of a 2026 run needed 1300 px and were read in a tooltip.
    """
    app: list[str] = []
    python: list[str] = []
    node: list[str] = []
    cuda: list[str] = []
    for name, version in frameworks.items():
        if name in _APP_FRAMEWORK_LABELS:
            app.append(f"{_APP_FRAMEWORK_LABELS[name]} {version}")
        elif name in _NODE_PACKAGES:
            node.append(f"{name} {version}")
        elif name.startswith("CUDA"):
            cuda.append(version if name == "CUDA" else f"{name[5:]} {version}")
        else:
            python.append(f"{name} {version}")
    groups = (
        ("App", app),
        ("Python runtimes", python),
        ("Node.js runtimes", node),
        ("CUDA", cuda),
    )
    return [(label, ", ".join(items)) for label, items in groups if items]


def _framework_versions() -> dict[str, str]:
    names = {
        "faster-whisper": "faster-whisper",
        "CTranslate2": "ctranslate2",
        "ONNX Runtime": "onnxruntime",
        "ONNX Runtime DirectML": "onnxruntime-directml",
        "ONNX Runtime GPU": "onnxruntime-gpu",
        "ORT GenAI": "onnxruntime-genai",
        "ORT GenAI DirectML": "onnxruntime-genai-directml",
        "ORT GenAI CUDA": "onnxruntime-genai-cuda",
        "PySide6": "PySide6",
        "NumPy": "numpy",
    }
    versions: dict[str, str] = {}
    for label, package_name in names.items():
        try:
            versions[label] = metadata.version(package_name)
        except metadata.PackageNotFoundError:
            continue

    if "ORT GenAI DirectML" in versions:
        versions["Nemotron providers"] = "DirectML"
    elif "ORT GenAI CUDA" in versions:
        versions["Nemotron providers"] = "CUDA"
    elif "ORT GenAI" in versions:
        versions["Nemotron providers"] = "CPU only"

    try:
        from . import __version__

        versions["stt_app"] = __version__
        installed_version = metadata.version("stt-app")
        if installed_version != __version__:
            versions["stt_app installed metadata"] = installed_version
    except metadata.PackageNotFoundError:
        pass
    except Exception:
        pass

    source_revision = _source_revision()
    if source_revision:
        versions["stt_app source"] = source_revision

    for label, package_name in _NODE_PACKAGES.items():
        version = _node_package_version(package_name)
        if version:
            versions[label] = version

    versions.update(_cuda_versions())
    return versions


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


_TRANSFORMERS_JS_PACKAGE = "@huggingface/transformers"


def _node_package_locations(package_name: str) -> list[str]:
    """Where Node finds `package_name` for the app, nearest first.

    Every Node package the app records other than Transformers.js itself is
    loaded *by* Transformers.js, and Node resolves a dependency from the
    importing package's own `node_modules` before the root one. An npm
    `overrides` pin can nest the pinned copy there, so reading the root alone
    reported nothing -- or a stale root copy -- for the runtime that runs.
    """
    root_location = f"node_modules/{package_name}"
    if package_name == _TRANSFORMERS_JS_PACKAGE:
        return [root_location]
    return [f"node_modules/{_TRANSFORMERS_JS_PACKAGE}/{root_location}", root_location]


def _node_package_version(package_name: str) -> str:
    root = _project_root()
    locations = _node_package_locations(package_name)
    for location in locations:
        installed_path = root / Path(location) / "package.json"
        if not installed_path.exists():
            continue
        try:
            payload = json.loads(installed_path.read_text(encoding="utf-8"))
            version = str(payload.get("version", "")).strip()
            if version:
                return version
        except (OSError, ValueError):
            pass

    lock_path = root / "package-lock.json"
    if lock_path.exists():
        try:
            payload = json.loads(lock_path.read_text(encoding="utf-8"))
            packages = payload.get("packages", {})
            if isinstance(packages, dict):
                for location in locations:
                    package = packages.get(location, {})
                    if isinstance(package, dict):
                        version = str(package.get("version", "")).strip()
                        if version:
                            return version
        except (OSError, ValueError):
            pass

    package_path = root / "package.json"
    if package_path.exists():
        try:
            payload = json.loads(package_path.read_text(encoding="utf-8"))
            dependencies = payload.get("dependencies", {})
            if isinstance(dependencies, dict):
                version = str(dependencies.get(package_name, "")).strip()
                if version:
                    return version
        except (OSError, ValueError):
            pass
    return ""


def _source_revision() -> str:
    return _first_command_line(
        [
            "git",
            "-C",
            str(_project_root()),
            "rev-parse",
            "--short=12",
            "HEAD",
        ]
    )


def _cuda_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    nvidia_smi = "\n".join(_command_lines(["nvidia-smi"]))
    match = re.search(r"CUDA Version:\s*([0-9.]+)", nvidia_smi)
    if match:
        versions["CUDA driver API"] = match.group(1)

    nvcc_lines = _command_lines(["nvcc", "--version"])
    for line in nvcc_lines:
        match = re.search(r"release\s+([0-9.]+)", line)
        if match:
            versions["CUDA Toolkit"] = match.group(1)
            break
    if not versions:
        versions["CUDA"] = "not detected"
    return versions


def _node_version() -> str:
    if shutil.which("node") is None:
        return ""
    return _first_command_line(["node", "--version"])


def _first_command_line(args: list[str]) -> str:
    lines = _command_lines(args)
    return lines[0] if lines else ""


def _command_lines(args: list[str], *, timeout: float = 3.0) -> list[str]:
    if shutil.which(args[0]) is None:
        return []
    try:
        # `run_bounded`, not `subprocess.run`: the latter kills the direct
        # child on a timeout and then reads its pipes to the end, so a
        # descendant holding them (a wrapper script's tool, a scanner hook)
        # kept the benchmark's environment query open past its budget.
        completed = run_bounded(
            args,
            timeout=timeout,
            text=True,
        )
    except Exception:
        return []
    if completed.returncode != 0:
        return []
    return [
        line.strip()
        for line in completed.stdout.splitlines()
        if line.strip() and not line.strip().startswith("---")
    ]


def _format_bytes(value: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(value)
    index = 0
    while size >= 1024.0 and index < len(units) - 1:
        size /= 1024.0
        index += 1
    return f"{size:.1f} {units[index]}"


def safe_int(value: Any, *, default: int) -> int:
    """`int()` of anything JSON can carry, or the default.

    OverflowError as well: `1e400` is valid JSON syntax, `json.loads` answers
    `inf`, and `int(inf)` raises it -- past this function and past the
    history loader's backstop, out of `SettingsDialog.__init__`. A boolean
    is refused too: `int(True)` is a legal count of 1, which made a `true`
    in the file look like a number somebody measured, while the run reader
    (`_coerce_run_field`) already refused the same shape.
    """
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def text_or_empty(value: Any) -> str:
    """A text field is text or nothing.

    `str()` of a JSON null is the word None and of a container its Python
    repr, and both reached the History list's Recorded and Status cells, the
    results table's Model column and every environment line of the Details
    overview and the exports from a hand-edited file.
    """
    return value if isinstance(value, str) else ""


__all__ = [
    "BenchmarkEnvironment",
    "CpuClockMonitor",
    "CpuClockReading",
    "collect_benchmark_environment",
    "combine_cpu_clock_readings",
    "cpu_clock_during_run_label",
    "open_cpu_clock_monitor",
]
