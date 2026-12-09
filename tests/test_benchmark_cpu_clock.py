"""What a benchmark records about the CPU clock and the Windows power settings."""

from __future__ import annotations

import ctypes
import math
import platform
import threading
import time
from types import SimpleNamespace

import pytest

from stt_app import benchmark_environment
from stt_app.benchmark_environment import (
    BenchmarkEnvironment,
    CpuClockMonitor,
    CpuClockReading,
    combine_cpu_clock_readings,
    cpu_clock_during_run_label,
    open_cpu_clock_monitor,
)

# This machine's figures (AMD Ryzen 5 7600X, Windows reports 4701 MHz nominal):
# under an all-core load the counter read 111.4 %.
_NOMINAL = 4701.0


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class _ScriptedSource:
    """Answers `collect` with the scripted (percent, nominal) values in turn."""

    def __init__(self, values: list[tuple[float, float] | None]) -> None:
        self.values = list(values)
        self.closed = False

    def collect(self) -> tuple[float, float] | None:
        return self.values.pop(0) if self.values else None

    def close(self) -> None:
        self.closed = True


def _monitor(values, clock) -> CpuClockMonitor:
    # An hour between samples: no background sample lands inside a test, which
    # drives the samples itself through `sample()`.
    return CpuClockMonitor(_ScriptedSource(values), interval_s=3600.0, clock=clock)


def test_the_reading_is_time_weighted_and_has_no_peak():
    """The counter answers for the interval since its previous collection, so
    each value weighs by its interval. No peak: on a 1.47 s case the highest
    "whole" interval read 4.96 GHz under a 4.97 GHz average."""
    clock = _FakeClock()
    # The first value is the collection at `begin`: it describes the time
    # before the case and is discarded.
    monitor = CpuClockMonitor(
        _ScriptedSource(
            [(50.0, _NOMINAL), (100.0, _NOMINAL), (110.0, _NOMINAL), (120.0, _NOMINAL)]
        ),
        interval_s=3600.0,
        clock=clock,
    )

    monitor.begin()
    clock.now += 1.0
    monitor.sample()
    clock.now += 3.0
    monitor.sample()
    clock.now += 0.1
    reading = monitor.end()

    expected_percent = (100.0 * 1.0 + 110.0 * 3.0 + 120.0 * 0.1) / 4.1
    assert reading.average_mhz == pytest.approx(_NOMINAL * expected_percent / 100)
    assert not hasattr(reading, "peak_mhz")
    assert reading.nominal_mhz == _NOMINAL
    assert reading.seconds == pytest.approx(4.1)


def test_a_case_shorter_than_one_sampling_interval_records_no_clock():
    """One or two collections over a fraction of a second are a noisy figure;
    the limit is one whole sampling interval (`_CPU_CLOCK_MIN_SECONDS`)."""
    clock = _FakeClock()
    short = _monitor([(90.0, _NOMINAL), (111.4, _NOMINAL)], clock)
    short.begin()
    clock.now += benchmark_environment._CPU_CLOCK_MIN_SECONDS * 0.9
    assert short.end() == CpuClockReading()

    long_enough = _monitor([(90.0, _NOMINAL), (111.4, _NOMINAL)], clock)
    long_enough.begin()
    clock.now += benchmark_environment._CPU_CLOCK_MIN_SECONDS
    reading = long_enough.end()
    assert reading.average_mhz == pytest.approx(_NOMINAL * 1.114)


def test_each_case_is_measured_on_its_own():
    """`begin` discards what the counter says about the time between cases."""
    clock = _FakeClock()
    monitor = _monitor(
        [(100.0, _NOMINAL), (80.0, _NOMINAL), (5.0, _NOMINAL), (110.0, _NOMINAL)],
        clock,
    )

    monitor.begin()
    clock.now += 2.0
    first = monitor.end()
    clock.now += 30.0
    monitor.begin()
    clock.now += 2.0
    second = monitor.end()

    assert first.average_mhz == pytest.approx(_NOMINAL * 0.80)
    assert second.average_mhz == pytest.approx(_NOMINAL * 1.10)


@pytest.mark.parametrize(
    ("label", "source"),
    [
        ("the counter answers nothing", _ScriptedSource([])),
        ("the counter answers garbage", _ScriptedSource([(math.nan, 0.0)] * 3)),
        ("there is no counter", None),
    ],
)
def test_a_monitor_without_usable_data_reads_unmeasured_and_never_raises(label, source):
    monitor = CpuClockMonitor(source, interval_s=3600.0)

    monitor.begin()
    reading = monitor.end()
    monitor.close()

    assert reading == CpuClockReading(), label
    assert not reading.measured, label


def test_a_counter_that_raises_cannot_fail_the_benchmark():
    class _Raising:
        def collect(self):
            raise OSError("PDH went away")

        def close(self):
            raise OSError("and cannot close either")

    monitor = CpuClockMonitor(_Raising(), interval_s=3600.0)

    monitor.begin()
    assert monitor.end() == CpuClockReading()
    monitor.close()


def test_the_background_sampler_stops_with_the_case():
    clock = _FakeClock()
    source = _ScriptedSource([(100.0, _NOMINAL)] * 1000)
    monitor = CpuClockMonitor(source, interval_s=0.01, clock=clock)

    monitor.begin()
    time.sleep(0.1)
    monitor.end()
    left = len(source.values)
    time.sleep(0.1)

    assert len(source.values) == left
    assert left < 1000 - 2, "the background thread never sampled"
    monitor.close()
    assert source.closed


def test_opening_a_monitor_is_bounded_and_falls_back_to_an_inert_one():
    """Opening the Windows counter took 0.47 s on the development machine; one
    that hangs must not hold the benchmark, and one that fails must not stop it."""

    def _hangs():
        time.sleep(5.0)

    def _fails():
        raise OSError("no performance counters")

    started = time.monotonic()
    hanging = open_cpu_clock_monitor(source_factory=_hangs, timeout_s=0.2)
    assert time.monotonic() - started < 2.0
    failing = open_cpu_clock_monitor(source_factory=_fails, timeout_s=1.0)

    for monitor in (hanging, failing):
        monitor.begin()
        assert monitor.end() == CpuClockReading()
        monitor.close()


def test_a_counter_that_opens_after_the_wait_gave_up_is_closed():
    """No monitor owns a counter that opened too late, so the opener closes it
    rather than leaving the PDH query open for the life of the process."""
    late = _ScriptedSource([])

    def _slow():
        time.sleep(0.3)
        return late

    monitor = open_cpu_clock_monitor(source_factory=_slow, timeout_s=0.05)
    deadline = time.monotonic() + 3.0
    while not late.closed and time.monotonic() < deadline:
        time.sleep(0.02)

    assert late.closed
    assert monitor.end() == CpuClockReading()


@pytest.mark.skipif(
    platform.system() != "Windows", reason="the clock counter is a Windows source"
)
def test_the_windows_counter_reports_a_clock_and_the_nominal_frequency():
    """The real PDH source on this machine: a positive effective clock and a
    nominal frequency, through English counter names on any display language."""
    monitor = open_cpu_clock_monitor()
    try:
        monitor.begin()
        # Longer than the one-interval minimum below which no clock is kept.
        deadline = time.perf_counter() + 1.3
        while time.perf_counter() < deadline:
            pass
        reading = monitor.end()
    finally:
        monitor.close()

    assert reading.measured
    assert reading.nominal_mhz > 0
    assert reading.average_mhz > 0


def test_readings_combine_into_one_figure_for_the_run():
    combined = combine_cpu_clock_readings(
        [
            CpuClockReading(5200.0, _NOMINAL, 3.0),
            CpuClockReading(),  # an older case, or one with no counter
            CpuClockReading(4600.0, _NOMINAL, 1.0),
        ]
    )

    assert combined.average_mhz == pytest.approx((5200.0 * 3 + 4600.0) / 4)
    assert combined.nominal_mhz == _NOMINAL
    assert combined.seconds == 4.0
    assert combine_cpu_clock_readings([]) == CpuClockReading()


def test_the_run_clock_reads_in_plain_words():
    reading = CpuClockReading(5237.0, _NOMINAL, 60.0)

    assert (
        cpu_clock_during_run_label(reading)
        == "5.24 GHz average over all cores (nominal 4.70 GHz)"
    )
    assert cpu_clock_during_run_label(CpuClockReading()) == ""
    assert (
        cpu_clock_during_run_label(CpuClockReading(4600.0, 0.0, 5.0))
        == "4.60 GHz average over all cores"
    )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "5 GHz",
        [],
        {"average_mhz": "fast", "nominal_mhz": True, "seconds": -1},
        {"average_mhz": math.nan, "nominal_mhz": 1e400},
    ],
)
def test_a_stored_reading_of_any_shape_loads_as_unmeasured(raw):
    assert CpuClockReading.from_dict(raw) == CpuClockReading()


def test_a_stored_reading_round_trips_and_a_stored_peak_is_ignored():
    reading = CpuClockReading(5237.0, _NOMINAL, 60.0)

    assert CpuClockReading.from_dict(reading.to_dict()) == reading
    # Stored by the build of 2026-12-07, which also kept a peak.
    stored = {**reading.to_dict(), "peak_mhz": 5288.0}
    assert CpuClockReading.from_dict(stored) == reading


def test_the_details_list_the_run_clock_after_the_nominal_clock_and_the_power_rows():
    environment = BenchmarkEnvironment(
        cpu_clock="4.70 GHz nominal",
        cpu_cache="L2 6 MB, L3 32 MB",
        power_source="AC power (no battery)",
        power_plan="Balanced",
        power_mode="Balanced",
        processor_boost_mode="Aggressive",
        maximum_processor_state="100 %",
    )

    details = environment.summary_details(CpuClockReading(5237.0, _NOMINAL, 60.0))

    keys = list(details)
    assert keys[keys.index("CPU clock") + 1] == "CPU clock during the run"
    assert details["CPU clock during the run"] == (
        "5.24 GHz average over all cores (nominal 4.70 GHz)"
    )
    assert keys[keys.index("CPU cache") + 1 : keys.index("CPU cache") + 6] == [
        "Power source",
        "Power plan",
        "Power mode",
        "Processor boost mode (power plan)",
        "Maximum processor state (power plan)",
    ]
    assert details["Processor boost mode (power plan)"] == "Aggressive"
    # An older run stored none of it: every new row is empty and dropped by
    # each consumer, so the run opens exactly as it did.
    old = BenchmarkEnvironment.from_dict({"cpu": "AMD Ryzen"}).summary_details()
    assert old["CPU clock during the run"] == ""
    assert old["Power source"] == ""


def test_the_power_settings_read_in_plain_words():
    facts = benchmark_environment._power_facts_from_values(
        ac_line_status=1,
        battery_flag=128,
        battery_percent=255,
        saver_on=False,
        plan_name="Balanced",
        plan_personality=2,
        overlay_guid="00000000-0000-0000-0000-000000000000",
        boost_mode=2,
        maximum_state=100,
    )
    assert facts.power_source == "AC power (no battery)"
    assert facts.power_plan == "Balanced"
    assert facts.power_mode == "Balanced"
    assert facts.processor_boost_mode == "Aggressive"
    assert facts.maximum_processor_state == "100 %"

    laptop = benchmark_environment._power_facts_from_values(
        ac_line_status=0,
        battery_flag=1,
        battery_percent=54,
        saver_on=True,
        plan_name="Quiet night",
        plan_personality=2,
        overlay_guid="961cc777-2547-4f9d-8174-7d86181b8a7a",
        boost_mode=0,
        maximum_state=99,
    )
    assert laptop.power_source == "Battery (54 %), battery saver on"
    assert laptop.power_mode == "Best power efficiency"
    assert laptop.processor_boost_mode == "Disabled"
    assert laptop.maximum_processor_state == "99 %"

    unknown = benchmark_environment._power_facts_from_values(
        ac_line_status=255,
        battery_flag=255,
        battery_percent=255,
        saver_on=False,
        plan_name="",
        plan_personality=2,
        overlay_guid="12345678-0000-0000-0000-000000000000",
        boost_mode=None,
        maximum_state=None,
    )
    assert unknown.power_source == ""
    assert unknown.power_mode == "unknown (12345678-0000-0000-0000-000000000000)"
    assert unknown.processor_boost_mode == ""
    assert unknown.maximum_processor_state == ""


@pytest.mark.parametrize(
    ("plan", "personality"),
    [("High performance", 1), ("Power saver", 0), ("A plan of unknown type", None)],
)
def test_a_plan_windows_offers_no_power_mode_for_shows_none(plan, personality):
    """Windows offers the power mode only on Balanced and plans derived from
    it (plan type 2); elsewhere the overlay call still answers the all-zero
    GUID, which read as a "Balanced" mode the user cannot see or change."""
    facts = benchmark_environment._power_facts_from_values(
        ac_line_status=1,
        battery_flag=128,
        battery_percent=255,
        saver_on=False,
        plan_name=plan,
        plan_personality=personality,
        overlay_guid="00000000-0000-0000-0000-000000000000",
        boost_mode=2,
        maximum_state=100,
    )

    assert facts.power_mode == ""
    assert facts.power_plan == plan
    assert facts.processor_boost_mode == "Aggressive"


def test_a_failed_power_query_leaves_the_power_fields_empty(monkeypatch):
    monkeypatch.setattr(benchmark_environment.platform, "system", lambda: "Windows")

    def _raise(_name):
        raise OSError("powrprof.dll is missing")

    monkeypatch.setattr(benchmark_environment.ctypes, "WinDLL", _raise, raising=False)

    facts = benchmark_environment._windows_power_facts()

    assert facts == benchmark_environment._PowerFacts()


class _FriendlyNames:
    """`PowerReadFriendlyName` answering `size` bytes of `text`, as UTF-16, and
    recording the capacity of every buffer it was given."""

    def __init__(self, size: int, text: str = "") -> None:
        self.size = size
        self.text = text
        self.capacities: list[int] = []

    def PowerReadFriendlyName(self, _root, _scheme, _sub, _setting, buffer, size):
        size._obj.value = self.size
        if buffer is not None:
            self.capacities.append(ctypes.sizeof(buffer))
            raw = self.text.encode("utf-16-le")
            ctypes.memmove(buffer, raw, min(len(raw), ctypes.sizeof(buffer)))
        return 0


@pytest.mark.parametrize("size", [0, 1])
def test_a_power_plan_name_shorter_than_one_character_reads_nothing(size):
    """A reported size below 2 bytes is no wide string: reading one from the
    1-byte buffer `create_string_buffer(0)` makes ran past it."""
    powrprof = _FriendlyNames(size)

    assert benchmark_environment._power_plan_name(powrprof, None) == ""
    assert powrprof.capacities == []


@pytest.mark.parametrize(
    ("size", "text", "name"),
    [
        (8, "Hi!\0", "Hi!"),
        (6, "Hi\0", "Hi"),
        (4, "Hi", "Hi"),  # no terminator inside the reported length
        (5, "Hi\0", "Hi"),  # an odd size: the half character is not read
        (22, " Balanced \0", "Balanced"),
    ],
)
def test_a_power_plan_name_is_read_for_exactly_its_reported_length(size, text, name):
    powrprof = _FriendlyNames(size, text)

    assert benchmark_environment._power_plan_name(powrprof, None) == name
    # Room for the terminator the vendor may not have written.
    assert powrprof.capacities == [size + 2]


@pytest.mark.skipif(
    platform.system() != "Windows", reason="the power settings are a Windows source"
)
def test_the_power_settings_of_this_machine_are_readable():
    facts = benchmark_environment._windows_power_facts()

    assert facts.power_source
    assert facts.power_plan
    assert facts.processor_boost_mode
    assert facts.maximum_processor_state.endswith(" %")


def test_old_environments_load_and_new_fields_round_trip():
    environment = BenchmarkEnvironment.from_dict(
        {
            "power_source": "AC power (no battery)",
            "power_plan": "Balanced",
            "power_mode": None,
            "processor_boost_mode": 2,
            "maximum_processor_state": "100 %",
        }
    )

    assert environment.power_source == "AC power (no battery)"
    assert environment.power_mode == ""
    assert environment.processor_boost_mode == ""
    assert environment.maximum_processor_state == "100 %"


class _StuckSource:
    """A counter whose chosen collection never returns (PDH hung inside
    `PdhCollectQueryData`) until the test releases it."""

    def __init__(self, *, stuck_at: int = 2) -> None:
        self.release = threading.Event()
        self.started = threading.Event()
        self.stuck_at = stuck_at
        self.collects = 0
        self.closed = False
        self._lock = threading.Lock()

    def collect(self) -> tuple[float, float] | None:
        with self._lock:
            self.collects += 1
            number = self.collects
        if number >= self.stuck_at:
            self.started.set()
            self.release.wait(10.0)
        return 100.0, _NOMINAL

    def close(self) -> None:
        self.closed = True


def _sampler_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "stt_app_cpu_clock"]


@pytest.mark.parametrize("stuck_at", [1, 2], ids=["first-read", "final-read"])
def test_hung_boundary_clock_sample_cannot_block_a_case(monkeypatch, stuck_at):
    monkeypatch.setattr(CpuClockMonitor, "_STOP_JOIN_GRACE_S", 0.05)
    source = _StuckSource(stuck_at=stuck_at)
    monitor = CpuClockMonitor(source, interval_s=0.1)
    readings = []

    def run_case():
        monitor.begin()
        readings.append(monitor.end())
        monitor.begin()
        readings.append(monitor.end())
        monitor.close()

    case = threading.Thread(target=run_case, daemon=True)
    case.start()
    try:
        assert source.started.wait(2)
        case.join(timeout=1)
        assert not case.is_alive(), "case runner waited for the stalled clock counter"
        assert readings == [CpuClockReading(), CpuClockReading()]
        assert source.collects == stuck_at
        assert not source.closed
    finally:
        source.release.set()
        case.join(timeout=3)
        for sampler in _sampler_threads():
            sampler.join(timeout=3)


def test_nothing_an_abandoned_counter_returns_late_is_recorded(monkeypatch):
    """The hung call can return during the next case. What a dropped source
    answers is never a sample of this monitor: not in the case it hung in,
    not in a later one."""
    monkeypatch.setattr(CpuClockMonitor, "_STOP_JOIN_GRACE_S", 0.05)
    clock = _FakeClock()
    source = _StuckSource()
    monitor = CpuClockMonitor(source, interval_s=0.01, clock=clock)
    try:
        monitor.begin()
        deadline = time.monotonic() + 3.0
        while source.collects < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert source.collects == 2
        assert monitor.end() == CpuClockReading()

        monitor.begin()  # the next case
        clock.now += 5.0
        source.release.set()  # the hung call returns inside it
        for thread in _sampler_threads():
            thread.join(timeout=3.0)
        assert not _sampler_threads()

        assert monitor.end() == CpuClockReading()
    finally:
        source.release.set()


def test_a_sampler_stuck_inside_the_counter_is_abandoned_not_raced(monkeypatch):
    """After the join gave up on a sampler still inside `PdhCollectQueryData`,
    `end` collected on the same query from a second thread and `close` closed
    it under the first. The case reads unmeasured and that counter is never
    collected on, closed or given another sampler again."""
    monkeypatch.setattr(CpuClockMonitor, "_STOP_JOIN_GRACE_S", 0.05)
    source = _StuckSource()
    monitor = CpuClockMonitor(source, interval_s=0.01)
    try:
        monitor.begin()
        deadline = time.monotonic() + 3.0
        while source.collects < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert source.collects == 2, "the sampler never reached the counter"

        assert monitor.end() == CpuClockReading()
        monitor.begin()
        assert monitor.end() == CpuClockReading()
        monitor.close()

        assert source.collects == 2, "collected on a counter another thread is in"
        assert not source.closed, "closed a counter another thread is in"
        assert len(_sampler_threads()) == 1, "a second sampler on the same counter"
    finally:
        source.release.set()
        for thread in _sampler_threads():
            thread.join(timeout=3.0)
    assert not _sampler_threads()


def test_a_failed_collection_does_not_move_the_start_of_the_next_interval():
    """The counter averages since its last successful collection. A collection
    that raised took no sample, so the next value covers the time since the
    one before it; weighed by the time since the failed attempt, the case's
    seconds and average were short."""

    class _FailsOnce(_ScriptedSource):
        def collect(self):
            if not self.values:
                raise OSError("PdhCollectQueryData failed")
            return super().collect()

    clock = _FakeClock()
    source = _FailsOnce([(50.0, _NOMINAL)])
    monitor = CpuClockMonitor(source, interval_s=3600.0, clock=clock)
    monitor.begin()  # takes the first value, which is dropped
    clock.now += 1.0
    monitor.sample()  # raises: no sample was taken
    source.values = [(110.0, _NOMINAL), (120.0, _NOMINAL)]
    clock.now += 2.0
    monitor.sample()  # covers the 3 s since `begin`
    clock.now += 1.0
    reading = monitor.end()  # covers the last second

    assert reading.seconds == pytest.approx(4.0)
    assert reading.average_mhz == pytest.approx(
        _NOMINAL * (110.0 * 3.0 + 120.0 * 1.0) / 4.0 / 100.0
    )


def test_a_value_the_counter_cannot_give_still_moves_the_interval():
    """`None` is a collection that took its sample but holds no usable value
    (invalid data): the counter's next interval starts there."""
    clock = _FakeClock()
    monitor = _monitor([(50.0, _NOMINAL), None, (110.0, _NOMINAL)], clock)
    monitor.begin()
    clock.now += 1.0
    monitor.sample()
    clock.now += 2.0
    reading = monitor.end()

    assert reading.seconds == pytest.approx(2.0)


def test_a_failed_pdh_collection_is_an_error_not_an_unusable_value():
    """`PdhCollectQueryData` failing took no sample (see above), so the Windows
    source raises for it; only an unusable counter value is `None`."""
    pdh = SimpleNamespace(PdhCollectQueryData=lambda _query: 0x800007D5)
    clock = object.__new__(benchmark_environment._PdhProcessorClock)
    clock._pdh = pdh
    clock._query = None

    with pytest.raises(OSError, match="PdhCollectQueryData"):
        clock.collect()
