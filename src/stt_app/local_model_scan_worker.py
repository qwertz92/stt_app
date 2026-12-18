from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .transcriber.local_faster_whisper import (
    find_cached_models,
    find_retired_models_on_disk,
)


def scan_cached_models(model_dir: str = "") -> list[str]:
    """The models that can run, then the retired ones whose folder is still
    there; the Models tab tells them apart by `RETIRED_LOCAL_MODEL_REPOS`."""
    directory = str(model_dir or "").strip()
    return [
        *find_cached_models(directory, strict=True),
        *find_retired_models_on_disk(directory),
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Scan cached local STT models.")
    parser.add_argument(
        "--model-dir",
        default="",
        help="Optional custom model cache directory.",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Optional JSON output path. Defaults to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cached = scan_cached_models(args.model_dir)
    except Exception as exc:
        if sys.stderr is not None:
            sys.stderr.write(f"Local model scan failed: {type(exc).__name__}\n")
        return 1
    payload = json.dumps({"cached_models": cached})
    if args.output:
        Path(args.output).write_text(f"{payload}\n", encoding="utf-8")
        return 0
    if sys.stdout is None:
        return 1
    sys.stdout.write(f"{payload}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
