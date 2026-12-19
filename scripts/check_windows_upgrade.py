"""Install v0.17.0 then the candidate on a disposable GitHub-hosted Windows VM."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
import zipfile
from pathlib import Path

import _release_check_common as common
from check_windows_arm64_bundle import (
    install_bundle,
    require_manual_runner,
    setup_log_tail,
)
from release_check_frozen_bundle import GUI_SECONDS

common.add_src_to_sys_path()

from stt_app import __version__  # noqa: E402
from stt_app.config import (  # noqa: E402
    APP_NAME,
    DEFAULT_GEMINI_MODEL,
    SESSION_START_LOG_MARKER,
)
from stt_app.update_checker import SKIP_STARTUP_UPDATE_CHECK_ENV_VAR  # noqa: E402

# Published installer asset 857592168. Do not execute a download if it
# differs from the reviewed baseline, even if its remote sidecar also changed.
BASELINE_SHA256 = "01a603d6073ca58a63389819caaacdb0b6cb249a34ebe0b642b702ee5b4bde67"


def prepare_profile(env: dict[str, str]) -> Path:
    # Inno can resolve Known Folders independently of the child environment.
    # On this disposable runner only, use the same roaming folder as Windows.
    roaming = Path(os.environ["APPDATA"])
    if not roaming.is_absolute():
        raise RuntimeError("The runner needs an absolute roaming profile path")
    profile = roaming / APP_NAME
    profile.mkdir()
    env["APPDATA"] = str(roaming)
    return profile


def verify_executable(exe: Path, portable: Path, sandbox: Path) -> None:
    # A development build can still carry the previous release number.
    with zipfile.ZipFile(portable) as package, package.open(exe.name) as member:
        expected_hash = hashlib.file_digest(member, "sha256").digest()
    with exe.open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").digest() != expected_hash:
            log = setup_log_tail(sandbox / "upgrade.log")
            raise RuntimeError(
                f"Expected the portable build at {exe} after upgrading.\n{log}"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=common.existing_file, required=True)
    parser.add_argument("--portable", type=common.existing_file, required=True)
    parser.add_argument("--installer", type=common.existing_file, required=True)
    args = parser.parse_args()
    require_manual_runner("win-amd64")

    sandbox = common.make_sandbox("stt_upgrade_")
    env = common.child_environment(sandbox)
    env[SKIP_STARTUP_UPDATE_CHECK_ENV_VAR] = "1"
    env["HF_HOME"] = str(sandbox / "hf")
    checks = common.Checks("upgrade from 0.17.0")
    profile = prepare_profile(env)
    install_bundle(args.baseline.resolve(), sandbox, env, pinned_digest=BASELINE_SHA256)

    settings = profile / "settings.json"
    seed = {
        "schema_version": 25,
        "offline_mode": True,
        "history_max_items": 321,
        "gemini_model": "gemini-3.5-transcribe",
        "custom_model": "test/model",
    }
    with settings.open("x", encoding="utf-8") as file:
        json.dump(seed, file)
    exe = install_bundle(args.installer.resolve(), sandbox, env, upgrade=True)
    if json.loads(settings.read_text(encoding="utf-8")) != seed:
        raise RuntimeError("Installer changed the profile before the app started")

    verify_executable(exe, args.portable, sandbox)
    log = profile / "logs" / "dictation.log"
    marker = f"{SESSION_START_LOG_MARKER} version={__version__}"
    gui = subprocess.Popen([str(exe)], env=env)
    try:
        deadline = time.monotonic() + GUI_SECONDS
        while time.monotonic() < deadline and gui.poll() is None:
            time.sleep(1)
        checks.verdict("app stayed up", gui.poll() is None, f"exit={gui.poll()}")
        checks.verdict(
            "candidate started", marker in log.read_text(encoding="utf-8"), marker
        )
        saved = json.loads(settings.read_text(encoding="utf-8"))
        expected = {**seed, "gemini_model": DEFAULT_GEMINI_MODEL}
        for key in (
            "offline_mode",
            "history_max_items",
            "custom_model",
            "gemini_model",
        ):
            checks.verdict(
                f"profile.{key}", saved.get(key) == expected[key], str(saved.get(key))
            )
    finally:
        if gui.poll() is None:
            common.kill_process_tree(gui.pid)
    return checks.finish()


if __name__ == "__main__":
    common.run_main(main)
