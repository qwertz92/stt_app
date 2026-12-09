"""The self-built Transformers.js archive in `vendor/` (vendor/README.md).

It replaces the registry package until a release loads Cohere Transcribe 2,
and it carries one correction of this project on top of the upstream pull
request. These tests keep the archive, the lock entry npm verifies it with,
the documented checksum and that correction together."""

import base64
import hashlib
import json
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "vendor" / "transformers-4.3.2-cohere-v2.tgz"


def test_the_lock_and_the_readme_name_the_archive_that_is_checked_in():
    """A rebuilt archive with the old lock entry fails `npm ci` on every
    checkout and in the release build (EINTEGRITY)."""
    data = ARCHIVE.read_bytes()
    lock = json.loads((ROOT / "package-lock.json").read_text(encoding="utf-8"))
    entry = lock["packages"]["node_modules/@huggingface/transformers"]

    assert entry["resolved"] == f"file:vendor/{ARCHIVE.name}"
    sha512 = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
    assert entry["integrity"] == f"sha512-{sha512}"
    readme = (ROOT / "vendor" / "README.md").read_text(encoding="utf-8")
    assert hashlib.sha256(data).hexdigest() in readme


def test_the_archive_frees_the_cache_outputs_a_decoding_step_does_not_keep():
    """The Cohere Transcribe 2 decoders return the encoder cache in full at
    every step. The pull request's code keeps the first and dropped the rest
    without freeing them: five minutes of speech left 15 GB (Nano) to 31 GB
    of GPU buffers behind and every later transcription slowed down. A
    rebuild that loses `vendor/cohere-v2-free-unused-cache.patch` brings that
    back with nothing else failing."""
    with tarfile.open(ARCHIVE) as archive:
        for name in ("transformers.node.mjs", "transformers.node.cjs"):
            member = archive.extractfile(f"package/dist/{name}")
            assert member is not None, name
            built = member.read().decode("utf-8")
            start = built.index("function getPastKeyValues(")
            assert "unused.dispose()" in built[start : start + 2500], name
