from __future__ import annotations

import csv
import io
import logging
import math
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from .app_paths import benchmark_history_path
from .benchmark_environment import (
    CPU_CLOCK_EXPORT_HEADERS,
    POWER_EXPORT_FIELDS,
    BenchmarkEnvironment,
    combine_cpu_clock_readings,
    cpu_clock_export_values,
    safe_int,
    text_or_empty,
)
from .csv_safety import export_safe_text, spreadsheet_safe_cell
from .local_benchmark import BenchmarkCase, _case_from_dict, _finite_or_none
from .persistence import (
    SOURCE_BACKUP_PRIMARY_UNREADABLE,
    SOURCE_UNREADABLE,
    atomic_write_bytes,
    atomic_write_json,
    backup_path,
    load_json_with_backup,
    lock_for_path,
    note_unreadable_store,
    parse_json_bool,
    quarantine_corrupt_file,
    store_unavailable_error,
)

_LOGGER = logging.getLogger(__name__)

MAX_BENCHMARK_HISTORY_ITEMS = 100


@dataclass(slots=True)
class BenchmarkOptions:
    audio_path: str
    audio_name: str
    model_names: list[str]
    device: str
    compute_type: str
    webgpu_devices: list[str]
    runs: int
    beam_size: int
    language: str
    vad_filter: bool
    warmup: bool
    threads: int
    model_dir: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BenchmarkOptions:
        return cls(
            audio_path=text_or_empty(raw.get("audio_path")),
            audio_name=text_or_empty(raw.get("audio_name")),
            model_names=_text_items(raw.get("model_names")),
            device=text_or_empty(raw.get("device")) or "auto",
            compute_type=text_or_empty(raw.get("compute_type")) or "int8",
            webgpu_devices=_text_items(raw.get("webgpu_devices")),
            runs=safe_int(raw.get("runs"), default=1),
            beam_size=safe_int(raw.get("beam_size"), default=5),
            language=text_or_empty(raw.get("language")) or "auto",
            vad_filter=parse_json_bool(raw.get("vad_filter")),
            warmup=parse_json_bool(raw.get("warmup")),
            threads=safe_int(raw.get("threads"), default=0),
            model_dir=text_or_empty(raw.get("model_dir")),
        )

    def summary_details(self, *, status: str = "") -> dict[str, Any]:
        details: dict[str, Any] = {}
        if status:
            details["Status"] = status
        details.update(
            {
                "Audio file": self.audio_path or self.audio_name,
                "Models": self.model_names,
                "Standard device": self.device,
                "Compute type": self.compute_type,
                "ONNX device targets": self.webgpu_devices,
                "Runs per case": self.runs,
                "Beam size": self.beam_size,
                "Language": self.language,
                "VAD filter": self.vad_filter,
                "Warmup": self.warmup,
                "Threads": self.threads,
                "Model directory": self.model_dir,
            }
        )
        return details


@dataclass(slots=True)
class BenchmarkHistoryEntry:
    created_at: str
    status: str
    summary: str
    options: BenchmarkOptions
    cases: list[BenchmarkCase]
    environment: BenchmarkEnvironment = field(default_factory=BenchmarkEnvironment)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BenchmarkHistoryEntry:
        cases_payload = raw.get("cases")
        cases = [
            _case_from_dict(item)
            for item in (cases_payload if isinstance(cases_payload, list) else [])
            if isinstance(item, dict)
        ]
        options_payload = raw.get("options", {})
        options = BenchmarkOptions.from_dict(
            options_payload if isinstance(options_payload, dict) else {}
        )
        environment_payload = raw.get("environment", {})
        return cls(
            created_at=text_or_empty(raw.get("created_at")),
            status=text_or_empty(raw.get("status")),
            summary=text_or_empty(raw.get("summary")),
            options=options,
            cases=cases,
            environment=BenchmarkEnvironment.from_dict(
                environment_payload if isinstance(environment_payload, dict) else {}
            ),
        )

    @classmethod
    def new(
        cls,
        *,
        status: str,
        summary: str,
        options: BenchmarkOptions,
        cases: list[BenchmarkCase],
        environment: BenchmarkEnvironment | None = None,
    ) -> BenchmarkHistoryEntry:
        timestamp = datetime.now(UTC).isoformat(timespec="seconds")
        return cls(
            created_at=timestamp,
            status=str(status or "completed"),
            summary=str(summary or ""),
            options=options,
            cases=list(cases),
            environment=environment or BenchmarkEnvironment(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at,
            "status": self.status,
            "summary": self.summary,
            "options": asdict(self.options),
            "cases": [asdict(case) for case in self.cases],
            "environment": asdict(self.environment),
        }

    def identity_key(self) -> tuple[str, str, str]:
        return (self.created_at, self.status, self.summary)


class BenchmarkHistoryStore:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or benchmark_history_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = lock_for_path(self._path)
        # Whether the last `load()` through this instance reached the file;
        # see `TranscriptHistoryStore.__init__` for why the flag is safe.
        self._last_read_unreadable = False

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> list[BenchmarkHistoryEntry]:
        with self._lock:
            entries, self._last_read_unreadable = self._load_from_path(self._path)
            return entries

    def _refuse_when_unreadable(self) -> None:
        """Stop a read-modify-write whose read never reached the file.

        See `persistence.StoreUnavailableError`: the alternative is writing
        the empty default over every recorded run.
        """
        if self._last_read_unreadable:
            raise store_unavailable_error(self._path)

    def count(self) -> int:
        return len(self.load())

    def save(self, entries: list[BenchmarkHistoryEntry]) -> None:
        with self._lock:
            payload = [entry.to_dict() for entry in entries]
            atomic_write_json(
                self._path,
                payload,
                ensure_ascii=True,
                keep_backup=True,
            )

    def add_entry(
        self,
        entry: BenchmarkHistoryEntry,
        *,
        max_items: int = MAX_BENCHMARK_HISTORY_ITEMS,
    ) -> None:
        with self._lock:
            entries = self.load()
            self._refuse_when_unreadable()
            entries.append(entry)
            keep = _normalize_limit(max_items)
            if keep > 0 and len(entries) > keep:
                entries = entries[-keep:]
            self.save(entries)

    def recent_entries(self, limit: int = 20) -> list[BenchmarkHistoryEntry]:
        entries = self.load()
        keep = _normalize_limit(limit)
        selected = entries if keep == 0 else entries[-keep:]
        return list(reversed(selected))

    def delete_entry(self, entry: BenchmarkHistoryEntry) -> int:
        with self._lock:
            entries = self.load()
            self._refuse_when_unreadable()
            target_key = entry.identity_key()
            index = next(
                (
                    row
                    for row, candidate in enumerate(entries)
                    if candidate.identity_key() == target_key
                ),
                -1,
            )
            if index < 0:
                return 0
            entries.pop(index)
            self.save(entries)
            return 1

    def clear(self) -> int:
        with self._lock:
            removed = self.count()
            self._refuse_when_unreadable()
            if removed:
                self.save([])
            return removed

    @staticmethod
    def _entries_from_payload(payload: Any) -> list[BenchmarkHistoryEntry]:
        # A list and nothing else: the store has written one since it was
        # created, and `_load_from_path` admits only a list. An object was
        # unwrapped here for a format no version ever wrote.
        if not isinstance(payload, list):
            raise ValueError("Expected a JSON array of benchmark entries.")

        entries: list[BenchmarkHistoryEntry] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            entry = BenchmarkHistoryEntry.from_dict(item)
            if entry.cases:
                entries.append(entry)
        return entries

    @staticmethod
    def _payload_is_usable(payload: Any) -> bool:
        """Structural, not semantic -- unlike the transcript history's version.

        There the test can be "does this yield an entry", because the app never
        writes a transcript with blank text. Here it cannot: `_entries_from_payload`
        drops a run with no cases, and a run with no cases is a shape this store
        does write (a benchmark cancelled before its first case). Asking the
        stronger question quarantined a perfectly good file. What remains is the
        part that really cannot come from this app -- a list holding no object at
        all, e.g. `["a", 1, null]`.
        """
        if not payload:
            return True
        return any(isinstance(item, dict) for item in payload)

    @classmethod
    def _load_from_path(
        cls,
        path: Path,
    ) -> tuple[list[BenchmarkHistoryEntry], bool]:
        """The stored runs, and whether the read never reached the file.

        The second half is what `load()` records for `_refuse_when_unreadable`;
        an empty list means "no runs" only when it is `False`.
        """
        # Both: a deleted primary leaves the `.bak` as the only copy of
        # every recorded run, and the next saved run would overwrite it.
        if not path.exists() and not backup_path(path).exists():
            return [], False
        # See `TranscriptHistoryStore._payload_is_usable`: a primary that is a
        # list but holds no readable run is external damage, and without this
        # the intact backup was never opened and the next saved run overwrote
        # it. An empty list is a store with no runs yet and must still win.
        payload, source = load_json_with_backup(
            path, expected_type=list, is_usable=cls._payload_is_usable
        )
        # The backup answered and the primary is there, unopened. Its content
        # is unknown, so the recovery below must not run: the quarantine would
        # rename the primary out from under the name the next load reads and
        # the republish would put the backup over it, and nothing here can
        # tell which of the two copies is the newer one. The data is answered
        # from the backup in memory, and the unreadable flag keeps every
        # read-modify-write off the file until it can be read again.
        primary_unreadable = source == SOURCE_BACKUP_PRIMARY_UNREADABLE
        if primary_unreadable:
            note_unreadable_store(path)
        if source == SOURCE_UNREADABLE:
            # The file is there and could not be opened. Quarantining it would
            # rename intact runs out from under the name the next load reads,
            # so nothing is moved and nothing is written.
            note_unreadable_store(path)
            return [], True
        if payload is None:
            quarantine_corrupt_file(path, include_backup=True)
            return [], False
        try:
            entries = cls._entries_from_payload(payload)
        except (TypeError, ValueError, OverflowError):
            if primary_unreadable:
                # See above: the payload came from the backup, and the primary
                # is the one file that may not be moved aside here.
                return [], True
            # TypeError as well as ValueError: a payload whose shape is
            # wrong rather than whose text is (`runs` a number, a run
            # carrying a field this build does not declare) raised past
            # this guard, so the recovery below never ran and every
            # caller -- including `SettingsDialog.__init__` -- died with
            # it. The parser drops unknown fields now, so this is the
            # backstop rather than the common path.
            quarantine_corrupt_file(path)
            return [], False
        if source == "backup":
            # A republish is a convenience: the entries are already in hand,
            # recovered from the backup. Letting its write escape threw them
            # away along with it -- measured with the primary gone and the
            # directory unwritable (an antivirus quarantine plus a locked-down
            # profile), `load()` raised `PermissionError` and returned nothing,
            # and `SettingsDialog.__init__` calls these readers with no guard.
            # The data stays only in the `.bak` until a later write succeeds,
            # which is exactly the state this recovery already handles.
            try:
                cls(path=path).save(entries)
            except OSError:
                _LOGGER.exception("Could not republish %s from its backup", path)
        return entries, primary_unreadable


def export_benchmark_entry(
    path: Path,
    entry: BenchmarkHistoryEntry,
    *,
    publish: Callable[[Path, Path], None] | None = None,
) -> None:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        data = _xlsx_bytes(entry)
    elif suffix == ".csv":
        data = _csv_bytes(entry)
    elif suffix in {".md", ".markdown"}:
        data = _markdown_bytes(entry)
    else:
        raise ValueError("Benchmark export path must end in .csv, .xlsx, or .md.")
    atomic_write_bytes(path, data, publish=publish)


def _csv_cell(value: Any) -> Any:
    """Neutralise a formula, then drop what UTF-8 cannot encode.

    The type check is load-bearing: `spreadsheet_safe_cell` passes numbers
    through unchanged and `export_safe_text` needs a string. The order is not
    -- the sanitiser maps an illegal character to U+FFFD, which is neither a
    formula prefix nor a space, so either order produces the same cell.
    """
    safe = spreadsheet_safe_cell(value)
    return export_safe_text(safe) if isinstance(safe, str) else safe


def _csv_bytes(entry: BenchmarkHistoryEntry) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(_export_headers())
    writer.writerows([_csv_cell(value) for value in row] for row in _export_rows(entry))
    return buffer.getvalue().encode("utf-8")


def _xlsx_bytes(entry: BenchmarkHistoryEntry) -> bytes:
    rows = [_export_headers()]
    rows.extend(_export_rows(entry))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types_xml())
        archive.writestr("_rels/.rels", _root_rels_xml())
        archive.writestr("xl/workbook.xml", _workbook_xml())
        archive.writestr("xl/_rels/workbook.xml.rels", _workbook_rels_xml())
        archive.writestr("xl/worksheets/sheet1.xml", _worksheet_xml(rows))
    return buffer.getvalue()


def _markdown_bytes(entry: BenchmarkHistoryEntry) -> bytes:
    lines = [
        "# Benchmark Results",
        "",
        "## Benchmark Context",
        "",
        _markdown_table(["Field", "Value"], _context_rows(entry)),
        "",
        "## Result Rows",
        "",
        _markdown_table(_export_headers(), _export_rows(entry)),
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def _export_headers() -> list[str]:
    return [
        "created_at",
        "benchmark_status",
        "audio_path",
        "audio_name",
        "selected_models",
        "standard_device",
        "benchmark_compute_type",
        "onnx_device_targets",
        "configured_runs",
        "beam_size",
        "language",
        "vad_filter",
        "warmup",
        "threads",
        "model_dir",
        "environment_os",
        "environment_python",
        "environment_cpu",
        "environment_logical_cpus",
        "environment_physical_cores",
        "environment_cpu_clock",
        "environment_cpu_cache",
        "environment_memory",
        "environment_memory_modules",
        "environment_gpus",
        "environment_frameworks",
        "environment_node",
        *(f"environment_{name}" for name in POWER_EXPORT_FIELDS),
        "row_type",
        "model",
        "device",
        "compute_type",
        "requested_device",
        "requested_compute_type",
        "run_index",
        "seconds",
        "audio_duration_seconds",
        "real_time_factor",
        "transcript_chars",
        "transcript_words",
        "transcript",
        "detected_language",
        "language_probability",
        "download_seconds",
        "load_seconds",
        "case_run_count",
        "avg_seconds",
        "stdev_seconds",
        "avg_rtf",
        *CPU_CLOCK_EXPORT_HEADERS,
        "case_status",
        "runtime_details",
        "error",
    ]


def _export_rows(entry: BenchmarkHistoryEntry) -> list[list[Any]]:
    rows: list[list[Any]] = []
    environment_values = _environment_export_values(entry.environment)
    for case in entry.cases:
        status = "ok" if case.error is None else "error"
        runs = case.runs or [None]
        for run in runs:
            # PERF401 wants list.extend here; the row is a 20-field literal
            # built from two loop variables, and folding it into a generator
            # expression makes it unreadable for no measurable gain.
            rows.append(  # noqa: PERF401
                [
                    entry.created_at,
                    entry.status,
                    entry.options.audio_path,
                    entry.options.audio_name,
                    _display_value(entry.options.model_names),
                    entry.options.device,
                    entry.options.compute_type,
                    _display_value(entry.options.webgpu_devices),
                    entry.options.runs,
                    entry.options.beam_size,
                    entry.options.language,
                    entry.options.vad_filter,
                    entry.options.warmup,
                    entry.options.threads,
                    entry.options.model_dir,
                    *environment_values,
                    "run" if run is not None else "case",
                    case.model,
                    case.device,
                    case.compute_type,
                    case.requested_device,
                    case.requested_compute_type,
                    run.run_index if run is not None else "",
                    run.seconds if run is not None else "",
                    run.audio_duration_seconds if run is not None else "",
                    run.real_time_factor if run is not None else "",
                    run.transcript_chars if run is not None else "",
                    run.transcript_words if run is not None else "",
                    run.transcript if run is not None else "",
                    run.detected_language if run is not None else "",
                    run.language_probability if run is not None else "",
                    case.download_seconds,
                    case.load_seconds,
                    len(case.runs),
                    case.avg_seconds,
                    case.stdev_seconds,
                    case.avg_rtf,
                    *cpu_clock_export_values(case.cpu_clock),
                    status,
                    case.runtime_details,
                    case.error or "",
                ]
            )
    return [[_finite_or_none(value) for value in row] for row in rows]


def _context_rows(entry: BenchmarkHistoryEntry) -> list[list[Any]]:
    rows = [
        ["Created at", entry.created_at],
        ["Benchmark status", entry.status],
        ["Audio file", entry.options.audio_path],
        ["Audio name", entry.options.audio_name],
        ["Selected models", entry.options.model_names],
        ["Standard device", entry.options.device],
        ["Compute type", entry.options.compute_type],
        ["ONNX device targets", entry.options.webgpu_devices],
        ["Runs per case", entry.options.runs],
        ["Beam size", entry.options.beam_size],
        ["Language", entry.options.language],
        ["VAD filter", entry.options.vad_filter],
        ["Warmup", entry.options.warmup],
        ["Threads", entry.options.threads],
        ["Model directory", entry.options.model_dir],
    ]
    rows.extend(
        [field_name, value]
        for field_name, value in entry.environment.summary_details(
            combine_cpu_clock_readings(case.cpu_clock for case in entry.cases)
        ).items()
        if _display_value(value)
    )
    return rows


def _environment_export_values(environment: BenchmarkEnvironment) -> list[Any]:
    frameworks = [
        f"{name} {version}" for name, version in environment.frameworks.items()
    ]
    return [
        environment.os,
        environment.python,
        environment.cpu,
        # An unknown count leaves the cell empty rather than writing a bare 0,
        # which a reader would take for a measured value. `logical_cpus` is
        # `os.cpu_count() or 0`, so its 0 is the same unknown.
        environment.logical_cpus or "",
        environment.physical_cores or "",
        environment.cpu_clock,
        environment.cpu_cache,
        environment.memory,
        environment.memory_modules,
        _display_value(environment.gpus),
        _display_value(frameworks),
        environment.node,
        *(getattr(environment, name) for name in POWER_EXPORT_FIELDS),
    ]


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(_escape_markdown_cell(header) for header in headers) + " |",
        "| " + " | ".join("---" for _header in headers) + " |",
    ]
    lines.extend(
        "| " + " | ".join(_escape_markdown_cell(value) for value in row) + " |"
        for row in rows
    )
    return "\n".join(lines)


def _escape_markdown_cell(value: Any) -> str:
    """Keep one cell on one row, whatever line break the text carries.

    Only a newline was folded into `<br>`, and `export_safe_text` permits
    a carriage return because XML 1.0 does -- so a `runtime_details`
    string built from a child process's output, which is CRLF on Windows,
    left a bare CR inside a table row. Anything that treats a lone CR as a
    line terminator then reads that row as two fragments, neither of them
    a valid table row, and the table breaks from there on. Measured on
    "WebGPU rejected<CR><LF>fell back to cpu".

    `splitlines` is what covers every form at once -- CRLF, a lone CR, and
    the separators U+0085 and U+2028 that the sanitiser also lets past --
    without a replace chain whose order has to be right. It drops a
    trailing break rather than emitting a dangling `<br>`, which is the
    one behavioural difference from the newline-only version.
    """
    text = export_safe_text(_display_value(value))
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    return "<br>".join(text.splitlines())


def _worksheet_xml(rows: list[list[Any]]) -> str:
    body: list[str] = []
    for row_index, row in enumerate(rows, start=1):
        cells = []
        for column_index, value in enumerate(row, start=1):
            reference = f"{_column_name(column_index)}{row_index}"
            cells.append(_cell_xml(reference, value))
        body.append(f'<row r="{row_index}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(body)}</sheetData>"
        "</worksheet>"
    )


_EXACT_DOUBLE_INT_LIMIT = 2**53


def _fits_a_numeric_cell(value: int | float) -> bool:
    """A `<v>` holds a double: NaN, an infinity and an int a double cannot
    hold exactly go in as text. Past 2**53 a double keeps only every second
    integer, so a spreadsheet read 9007199254740993 from a number cell as
    ...992 -- and `math.isfinite` itself raises for an int past the double
    range, which the magnitude test answers before it is asked."""
    if isinstance(value, int):
        return abs(value) <= _EXACT_DOUBLE_INT_LIMIT
    return math.isfinite(value)


def _cell_xml(reference: str, value: Any) -> str:
    if isinstance(value, bool):
        text = "TRUE" if value else "FALSE"
    elif isinstance(value, (int, float)) and _fits_a_numeric_cell(value):
        return f'<c r="{reference}"><v>{value}</v></c>'
    else:
        text = _display_value(value)
    return (
        f'<c r="{reference}" t="inlineStr"><is><t>'
        f"{escape(export_safe_text(text))}"
        "</t></is></c>"
    )


def _display_value(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return ", ".join(_display_value(item) for item in value)
    if value is None:
        return ""
    return str(value)


def _column_name(index: int) -> str:
    name = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


def _content_types_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"""


def _root_rels_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""


def _workbook_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
  xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Benchmark Results" sheetId="1" r:id="rId1"/>
  </sheets>
</workbook>"""


def _workbook_rels_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""


def _text_items(value: Any) -> list[str]:
    """The non-blank items of a JSON array as text, and nothing for anything
    else. A `null` where the list belongs raised `TypeError`, which the loader
    answered by quarantining the whole file -- every recorded run gone from
    the app for one hand-edited value, and for good, because the backup
    holds the same entry and every later open re-fails the same way."""
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _normalize_limit(value: int) -> int:
    """The cap as an int, or the default cap for anything that is not one.

    The fallback used to be 1, and `add_entry` truncates the stored file to
    the cap: a `max_items` of NaN, None or `True` (`int(True)` is 1) would
    have deleted every run but the newest. No caller passes one today; the
    default keeps the file whole if one ever does.
    """
    if isinstance(value, bool):
        return MAX_BENCHMARK_HISTORY_ITEMS
    try:
        keep = int(value)
    except (TypeError, ValueError, OverflowError):
        return MAX_BENCHMARK_HISTORY_ITEMS
    if keep < 0:
        return 0
    return keep
