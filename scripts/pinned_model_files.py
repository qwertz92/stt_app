#!/usr/bin/env python3
"""Regenerate or check `config.PINNED_MODEL_FILES` against Hugging Face.

The table holds, for every model the app downloads at one pinned Hugging Face
commit, the size and SHA-256 of each file it downloads. A ModelScope mirror's
copy of such a model is installed only when the SHA-256 of every downloaded
file, computed over the bytes on disk, equals this table.

Usage:

    # Print the table as Hugging Face describes it now (paste into config.py):
    python scripts/pinned_model_files.py

    # Exit 1 when config.py differs from Hugging Face:
    python scripts/pinned_model_files.py --check

    # Also compare what each ModelScope host lists for every mirror candidate
    # (the hosts' own reported hashes: a pre-check, the app hashes locally):
    python scripts/pinned_model_files.py --check --mirrors

Where the figures come from: a file stored in Git LFS carries its SHA-256 in
the Hub's tree listing (`lfs.oid`). A plain git file carries only its git blob
SHA-1, so the script downloads it at the pinned commit (they are a few KB),
checks the git blob SHA-1 against the listing, and hashes the same bytes with
SHA-256. To add a model or move a pin, edit the revision and the file names in
config.py first; this script fills in sizes and hashes for those names.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from stt_app.config import (
    MODEL_REPO_MAP,
    PINNED_MODEL_FILES,
    PinnedFile,
    modelscope_mirror_repos,
)

_HUB = "https://huggingface.co"
_HEADERS = {"User-Agent": "stt_app pinned-model-files script"}
_TIMEOUT_S = 60


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
        return response.read()


def _git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def hub_file_digests(
    repo_id: str, revision: str, paths: list[str]
) -> dict[str, PinnedFile]:
    """Size and SHA-256 of `paths` at `revision`, from the Hub's own metadata."""
    quoted_revision = urllib.parse.quote(revision, safe="")
    tree = json.loads(
        _get(f"{_HUB}/api/models/{repo_id}/tree/{quoted_revision}?recursive=true")
    )
    entries = {entry["path"]: entry for entry in tree if entry.get("type") == "file"}
    digests: dict[str, PinnedFile] = {}
    for path in paths:
        entry = entries.get(path)
        if entry is None:
            raise SystemExit(f"{repo_id}@{revision}: no file '{path}'.")
        size = int(entry["size"])
        lfs = entry.get("lfs") or {}
        if lfs.get("oid"):
            digests[path] = PinnedFile(size, str(lfs["oid"]).lower())
            continue
        quoted_path = "/".join(urllib.parse.quote(part) for part in path.split("/"))
        data = _get(f"{_HUB}/{repo_id}/resolve/{quoted_revision}/{quoted_path}")
        if len(data) != size or _git_blob_sha1(data) != entry.get("oid"):
            raise SystemExit(
                f"{repo_id}@{revision}: '{path}' does not match its git blob id."
            )
        digests[path] = PinnedFile(size, hashlib.sha256(data).hexdigest())
    return digests


def _mirror_listing(endpoint: str, repo_id: str) -> dict[str, tuple[int, str]] | None:
    query = urllib.parse.urlencode({"Revision": "master", "Recursive": "true"})
    try:
        data = json.loads(
            _get(f"{endpoint}/api/v1/models/{repo_id}/repo/files?{query}")
        )
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get("Success"):
        return None
    files = data.get("Data", {}).get("Files", [])
    return {
        entry["Path"]: (int(entry.get("Size", 0) or 0), str(entry.get("Sha256") or ""))
        for entry in files
        if entry.get("Type") == "blob"
    }


def _report_mirrors(model_name: str, expected: dict[str, PinnedFile]) -> bool:
    from stt_app.transcriber.modelscope_mirror import host_label, modelscope_endpoints

    usable = False
    for endpoint in modelscope_endpoints(hash_checked=True):
        for repo_id in modelscope_mirror_repos(model_name):
            listing = _mirror_listing(endpoint, repo_id)
            # The host only: an override may carry credentials.
            where = f"  {host_label(endpoint)} {repo_id}"
            if listing is None:
                print(f"{where}: not hosted")
                continue
            mismatched = [
                path
                for path, pinned in expected.items()
                if listing.get(path) != (pinned.size, pinned.sha256)
            ]
            for path in mismatched:
                listed = listing.get(path)
                state = "missing" if listed is None else f"listed {listed}"
                print(f"{where}: {path} {state}, want {tuple(expected[path])}")
            if not mismatched:
                usable = True
                print(f"{where}: every file equal ({len(expected)} files)")
    return usable


def _format_entry(model_name: str, revision: str, files: dict[str, PinnedFile]) -> str:
    lines = [
        f"    {model_name!r}: PinnedModelFiles(",
        f"        {revision!r},",
        "        {",
    ]
    for path, pinned in files.items():
        lines.append(
            f"            {path!r}: PinnedFile({pinned.size}, {pinned.sha256!r}),"
        )
    lines.extend(["        },", "    ),"])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Regenerate or check the pinned models' SHA-256 table.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--check", action="store_true", help="Exit 1 on a difference.")
    parser.add_argument(
        "--mirrors", action="store_true", help="Also compare the ModelScope listings."
    )
    args = parser.parse_args()

    differs = False
    for model_name, pinned in PINNED_MODEL_FILES.items():
        repo_id = MODEL_REPO_MAP[model_name]
        hub = hub_file_digests(repo_id, pinned.revision, list(pinned.files))
        print(_format_entry(model_name, pinned.revision, hub))
        if hub != dict(pinned.files):
            differs = True
            print(f"# {model_name}: config.py differs from {repo_id}@{pinned.revision}")
        if args.mirrors:
            print(f"# ModelScope copies of {model_name}:")
            if not _report_mirrors(model_name, hub):
                print(f"# {model_name}: no ModelScope copy matches every file")
    return 1 if args.check and differs else 0


if __name__ == "__main__":
    sys.exit(main())
