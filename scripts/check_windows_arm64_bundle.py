"""Install and exercise the x64 release on a disposable ARM64 Windows runner."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sysconfig
from pathlib import Path

import _release_check_common as common
from release_check_frozen_bundle import benchmark_options, parse_benchmark_events

common.add_src_to_sys_path()

from stt_app.config import MODEL_REPO_MAP  # noqa: E402
from stt_app.update_installer import _expected_sha256  # noqa: E402

MODEL = "cohere-transcribe-03-2026"
INVALID_CONFIG = "STT_ARM_CHECK"
# Input fixture matching the layout of a complete Cohere snapshot. Keep the
# runner's Python independent of the app's dependencies, which the installer
# provides to the frozen worker.
COHERE_FIXTURE_FILES = (
    "config.json",
    "preprocessor_config.json",
    "processor_config.json",
    "tokenizer.json",
    "onnx/encoder_model_q4.onnx",
    "onnx/encoder_model_q4.onnx_data",
    "onnx/decoder_model_merged_q4.onnx",
    "onnx/decoder_model_merged_q4.onnx_data",
)


def require_manual_runner(platform: str) -> None:
    if (
        sysconfig.get_platform() != platform
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
    ):
        raise common.MissingPrerequisite(
            f"Run only in the manual GitHub-hosted {platform} job"
        )


def setup_log_tail(path: Path, fallback: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")[-4000:]
    except OSError:
        return fallback[-4000:]


def install_bundle(
    installer: Path,
    sandbox: Path,
    env: dict[str, str],
    *,
    pinned_digest: str | None = None,
    upgrade: bool = False,
) -> Path:
    expected = pinned_digest or _expected_sha256(
        installer.with_suffix(".exe.sha256").read_bytes()
    )
    with installer.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"{installer.name} SHA-256 does not match the expected digest")

    install_dir = sandbox / "installed"
    setup_log = sandbox / ("upgrade.log" if upgrade else "setup.log")
    # An upgrade must find the earlier non-default directory by AppId.
    directory = [] if upgrade else [f"/DIR={install_dir}"]
    result = common.run_child(
        [
            str(installer),
            "/VERYSILENT",
            "/CURRENTUSER",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/TASKS=",
            *directory,
            f"/LOG={setup_log}",
        ],
        env=env,
        timeout_s=300,
    )
    exe = install_dir / "stt_app.exe"
    executable_exists = exe.is_file()
    if result.returncode or not executable_exists:
        log = setup_log_tail(setup_log, result.stderr)
        raise RuntimeError(
            f"Setup exited {result.returncode}, installed executable present: "
            f"{executable_exists}.\n{log}"
        )
    return exe


def probe_options(sandbox: Path) -> Path:
    model_dir = sandbox / "models"
    snapshot = model_dir / Path(MODEL_REPO_MAP[MODEL]).name
    # Satisfy the cache inventory. A distinctive invalid config makes the
    # actual runner stop after importing its real native packages.
    for relative in COHERE_FIXTURE_FILES:
        path = snapshot / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(INVALID_CONFIG, encoding="ascii")
    clip = common.PROJECT_ROOT / "samples" / "benchmark_sample.wav"
    options = benchmark_options(clip, [MODEL], "de", str(model_dir))
    options["webgpu_devices"] = ["cpu"]
    options_path = sandbox / "benchmark.json"
    options_path.write_text(json.dumps(options), encoding="utf-8")
    return options_path


def check_worker(
    checks: common.Checks,
    label: str,
    exe: Path,
    options_path: Path,
    env: dict[str, str],
    expected: tuple[str, ...],
) -> bool:
    result = common.run_child(
        [str(exe), "--local-benchmark-worker", "--options", str(options_path)],
        env=env,
        timeout_s=90,
    )
    cases, kinds, errors = parse_benchmark_events(result.stdout)
    if (
        result.returncode
        or errors
        or len(cases) != 1
        or cases[0]["model"] != MODEL
        or "done" not in kinds
    ):
        return checks.failed(
            label, f"exit={result.returncode}\n{result.stdout}\n{result.stderr}"
        )
    error = str(cases[0]["error"])
    return checks.verdict(label, all(part in error for part in expected), error)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("--installer", "--node-arm64", "--node-x64"):
        parser.add_argument(option, required=True, type=common.existing_file)
    args = parser.parse_args()
    require_manual_runner("win-arm64")
    checks = common.Checks("x64 bundle on Windows ARM64")
    sandbox = common.make_sandbox("stt_windows_arm64_")
    env = common.child_environment(sandbox)
    env["HF_HOME"] = str(sandbox / "hf")
    env["HF_HUB_CACHE"] = str(sandbox / "hf" / "hub")
    env.pop("HUGGINGFACE_HUB_CACHE", None)
    env.pop("STT_APP_NODE_PATH", None)
    arm64, x64 = args.node_arm64.resolve(), args.node_x64.resolve()
    for node, arch in ((arm64, "arm64"), (x64, "x64")):
        result = common.run_child(
            [str(node), "-p", "process.platform + '-' + process.arch"],
            env=env,
            timeout_s=20,
        )
        if not checks.verdict(
            f"Node.js executes as {arch}",
            result.returncode == 0 and result.stdout.strip() == f"win32-{arch}",
            result.stdout.strip() or result.stderr.strip(),
        ):
            return checks.finish()

    exe = install_bundle(args.installer.resolve(), sandbox, env)
    checks.passed("verified installer produced the app executable", exe)
    options_path = probe_options(sandbox)
    env["PATH"] = os.pathsep.join((str(arm64.parent), str(x64.parent), env["PATH"]))
    check_worker(
        checks,
        "explicit ARM64 Node explains how to select x64 Node",
        exe,
        options_path,
        {**env, "STT_APP_NODE_PATH": str(arm64)},
        ("Found Windows ARM64 Node.js", "STT_APP_NODE_PATH"),
    )
    check_worker(
        checks,
        "automatic selection skips ARM64 and starts the bundled runner with x64 Node",
        exe,
        options_path,
        env,
        ("ONNX/WebGPU runtime failed to load", "SyntaxError", INVALID_CONFIG[:10]),
    )
    return checks.finish()


if __name__ == "__main__":
    common.run_main(main)
