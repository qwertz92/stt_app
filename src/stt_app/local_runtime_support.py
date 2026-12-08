"""Which local runtimes this Python environment can actually run.

The app ships one wheel set per platform, and on Windows ARM64 one runtime is
missing from it: CTranslate2, the engine under every faster-whisper model, has
no win_arm64 build (`pyproject.toml`'s `[tool.uv]` table says how the install
still succeeds there). `faster_whisper` stays installed -- the Silero speech
check reads its bundled graph -- but importing it fails. So every place that
would hand a Whisper model to that import asks here first: a picker marks the
model, the download queue skips it, and a transcription refuses with the
reason before it fetches hundreds of megabytes it could not run.

The answer comes from `importlib.util.find_spec`, which locates a package
without importing it: importing CTranslate2 loads a large native library, and
this is asked on the Qt thread for every picker row.
"""

from __future__ import annotations

import functools
import importlib.util
import os
import platform
from importlib import metadata
from pathlib import Path

from .config import LOCAL_MODEL_RUNTIME

# The packages a faster-whisper model needs to load, most informative first.
_FASTER_WHISPER_MODULES = ("ctranslate2", "faster_whisper")

# Appended to a picker row of a model this environment cannot run. Short on
# purpose: the retranscribe dialog's model combo has no spare width.
UNAVAILABLE_LABEL_SUFFIX = " [unavailable]"


def _module_missing(name: str) -> bool:
    """True only when the lookup positively finds no such package.

    A lookup that itself fails (`find_spec` raises `ValueError` for a module
    whose `__spec__` is None) says nothing about the package, and answering
    "missing" would lock the user out of a runtime that may work. The import
    that follows reports the real error instead.
    """
    try:
        return importlib.util.find_spec(name) is None
    except (ImportError, ValueError):
        return False


def _is_windows_arm64() -> bool:
    return platform.system() == "Windows" and platform.machine().upper() == "ARM64"


@functools.cache
def faster_whisper_unavailable_reason() -> str | None:
    """Why faster-whisper models cannot run here, or None when they can.

    Cached for the process: a package does not appear while the app runs, and
    a picker asks once per row. Tests that change the answer call
    `faster_whisper_unavailable_reason.cache_clear()`.
    """
    missing = next(
        (name for name in _FASTER_WHISPER_MODULES if _module_missing(name)), None
    )
    if missing is None:
        return None
    if missing == "ctranslate2" and _is_windows_arm64():
        return (
            "The Whisper models need CTranslate2, which has no Windows ARM64 "
            "build. Pick another local model or a cloud engine."
        )
    return (
        f"The '{missing}' package is not installed in this Python environment "
        "(run `uv sync`), so the Whisper models cannot run."
    )


def unavailable_reason(model_name: str) -> str | None:
    """Why the local model ``model_name`` cannot run here, or None."""
    if LOCAL_MODEL_RUNTIME.get(model_name) != "faster-whisper":
        return None
    return faster_whisper_unavailable_reason()


# Runtimes with no execution-device choice: they run on the CPU, whatever
# device a benchmark or a setting names.
_CPU_ONLY_RUNTIMES = frozenset({"onnx-asr", "granite-ctc"})
_GENAI_CPU_DISTRIBUTION = "onnxruntime-genai"
_GENAI_GPU_DISTRIBUTIONS = ("onnxruntime-genai-directml", "onnxruntime-genai-cuda")


def expected_device(model_name: str, device_target: str) -> str:
    """The device ``model_name`` will run on when asked for ``device_target``,
    where that is known before the model loads; otherwise ``device_target``.

    Answered without importing a runtime (this runs on the Qt thread for the
    Run Benchmark window's case list):

    - Parakeet, Fluid Speech Pro and Granite TurboCTC: always the CPU.
    - faster-whisper `auto`: CTranslate2 picks CUDA only when a CUDA device
      answers, which needs NVIDIA's driver (`nvcuda.dll`); without it, the CPU.
    - Nemotron `auto`: the CPU-only ORT GenAI build cannot load DirectML (its
      error: "the installed GenAI has not been built with DML support").
    - Cohere and Granite 5.0 2B `auto`/`gpu`: whether WebGPU or DirectML loads
      is only known by loading, so the target stays.
    """
    target = str(device_target or "").strip().lower()
    runtime = LOCAL_MODEL_RUNTIME.get(model_name, "")
    if runtime in _CPU_ONLY_RUNTIMES:
        return "cpu"
    if target != "auto":
        return target
    if runtime == "faster-whisper" and not _cuda_driver_installed():
        return "cpu"
    if runtime == "onnxruntime-genai":
        installed = _installed_distributions(
            (_GENAI_CPU_DISTRIBUTION, *_GENAI_GPU_DISTRIBUTIONS)
        )
        # An empty answer is "unknown" (a frozen build may carry no package
        # metadata), not "CPU only".
        if installed == {_GENAI_CPU_DISTRIBUTION}:
            return "cpu"
    return target


@functools.cache
def _cuda_driver_installed() -> bool:
    """False only when this is Windows and NVIDIA's CUDA driver is absent."""
    if platform.system() != "Windows":
        return True
    system_root = os.environ.get("SYSTEMROOT", "")
    if not system_root:
        return True
    return (Path(system_root) / "System32" / "nvcuda.dll").exists()


@functools.cache
def _installed_distributions(names: tuple[str, ...]) -> frozenset[str]:
    found: set[str] = set()
    for name in names:
        try:
            metadata.version(name)
        except Exception:
            # PackageNotFoundError, or metadata that cannot be read: not found.
            continue
        found.add(name)
    return frozenset(found)
