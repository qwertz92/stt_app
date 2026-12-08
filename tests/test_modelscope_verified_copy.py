"""A ModelScope copy of a pinned model is installed only when every file is
proven identical to the pinned Hugging Face commit, and the fallback asks
modelscope.cn first, then modelscope.ai.

The hosts are faked at `modelscope_mirror._open`, the one function every
ModelScope request goes through, so the listing, the lookup order, the
transfer, the local hashing and the publication all run for real.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import urllib.error
import urllib.parse
from pathlib import Path

import huggingface_hub
import pytest

from stt_app import config
from stt_app.config import (
    FLUID_SPEECH_PRO_MODEL_SIZE,
    NEMOTRON_MODEL_SIZE,
    PinnedFile,
    PinnedModelFiles,
)
from stt_app.transcriber import local_faster_whisper, local_webgpu_asr
from stt_app.transcriber import modelscope_mirror as ms

CN = "https://www.modelscope.cn"
AI = "https://www.modelscope.ai"
FLUID_HUB_REPO = "FluidVoice-Labs/fluid-speech-pro-onnx"
FLUID_AI_REPO = "qwertz92/fluid-speech-pro-onnx"

# A stand-in for the pinned commit: every file the layout requires plus the
# licence, small enough to hash in a test. The weights are the largest file,
# so they are fetched last (smallest first).
_FILES = {
    "LICENSE": b"Creative Commons Attribution 4.0",
    "config.json": b'{"model_type": "nemo-conformer-tdt", "features_size": 128}',
    "vocab.txt": b"<unk> 0\n<blk> 8192\n",
    "encoder-model.int8.onnx": b"encoder graph bytes",
    "encoder-model.int8.onnx.data": b"encoder weights " * 64,
    "decoder_joint-model.int8.onnx": b"decoder graph bytes",
    "decoder_joint-model.int8.onnx.data": b"decoder weights " * 8,
}
_REVISION = "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pinned(files: dict[str, bytes]) -> PinnedModelFiles:
    return PinnedModelFiles(
        _REVISION,
        {path: PinnedFile(len(data), _sha256(data)) for path, data in files.items()},
    )


class _Response(io.BytesIO):
    status = 200
    headers: dict[str, str] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False


class _FakeModelScope:
    """Several ModelScope hosts, each holding some repositories.

    `listed` overrides what the API reports for a file (size, SHA-256): a host
    can report the pinned hash while serving other bytes, which is exactly
    the case local hashing exists for.
    """

    def __init__(self) -> None:
        self._repos: dict[tuple[str, str], dict[str, bytes]] = {}
        self._listed: dict[tuple[str, str], dict[str, tuple[int, str]]] = {}
        self.requests: list[str] = []

    def host(
        self,
        endpoint: str,
        repo_id: str,
        files: dict[str, bytes],
        *,
        listed: dict[str, tuple[int, str]] | None = None,
    ) -> None:
        self._repos[(endpoint, repo_id)] = dict(files)
        self._listed[(endpoint, repo_id)] = dict(listed or {})

    def downloads(self) -> list[str]:
        return [url for url in self.requests if "/resolve/" in url]

    def open(self, url: str, headers=None, timeout=60):
        self.requests.append(url)
        parts = urllib.parse.urlsplit(url)
        endpoint = f"{parts.scheme}://{parts.netloc}"
        path = urllib.parse.unquote(parts.path)
        if path.startswith("/api/v1/models/"):
            rest = path[len("/api/v1/models/") :]
            for suffix in ("/revisions", "/repo/files"):
                if rest.endswith(suffix):
                    repo_id = rest[: -len(suffix)]
                    break
            else:
                raise AssertionError(f"unexpected API call {url}")
            files = self._repos.get((endpoint, repo_id))
            if files is None:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if suffix == "/revisions":
                return _Response(json.dumps({"Success": True}).encode())
            listed = self._listed[(endpoint, repo_id)]
            entries = [
                {
                    "Type": "blob",
                    "Path": name,
                    "Size": listed.get(name, (len(data), _sha256(data)))[0],
                    "Sha256": listed.get(name, (len(data), _sha256(data)))[1],
                }
                for name, data in files.items()
            ]
            payload = {"Success": True, "Data": {"Files": entries}}
            return _Response(json.dumps(payload).encode())
        if path.startswith("/models/") and "/resolve/" in path:
            repo_id, _, tail = path[len("/models/") :].partition("/resolve/")
            _revision, _, name = tail.partition("/")
            files = self._repos.get((endpoint, repo_id))
            if files is None or name not in files:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return _Response(files[name])
        raise AssertionError(f"unexpected request {url}")


@pytest.fixture(autouse=True)
def _mirror_on(monkeypatch):
    """The suite turns the fallback off (`conftest.py`); this file tests it."""
    monkeypatch.delenv("STT_APP_DISABLE_MODELSCOPE", raising=False)
    monkeypatch.delenv("STT_APP_MODELSCOPE_ENDPOINT", raising=False)


@pytest.fixture
def hosts(monkeypatch) -> _FakeModelScope:
    fake = _FakeModelScope()
    monkeypatch.setattr(ms, "_open", fake.open)
    return fake


@pytest.fixture
def blocked_hub(monkeypatch) -> None:
    def blocked(*_args, **_kwargs):
        raise OSError("huggingface.co blocked by the proxy")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", blocked)


@pytest.fixture
def fluid(monkeypatch, tmp_path) -> Path:
    """Fluid Speech Pro pinned to `_FILES`; returns its download folder."""
    monkeypatch.setitem(
        config.PINNED_MODEL_FILES, FLUID_SPEECH_PRO_MODEL_SIZE, _pinned(_FILES)
    )
    destination = tmp_path / "fluid-speech-pro-onnx"
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: destination,
    )
    return destination


def _installed(destination: Path) -> dict[str, bytes]:
    if not destination.is_dir():
        return {}
    return {
        path.relative_to(destination).as_posix(): path.read_bytes()
        for path in destination.rglob("*")
        if path.is_file()
    }


def test_a_pinned_model_installs_from_a_copy_whose_every_file_matches(
    hosts, blocked_hub, fluid, caplog
):
    """modelscope.cn has no copy; the owner's modelscope.ai copy matches."""
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    with caplog.at_level(logging.INFO):
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    asked = [urllib.parse.urlsplit(url).netloc for url in hosts.requests]
    assert asked.index("www.modelscope.cn") < asked.index("www.modelscope.ai")
    assert "modelscope.ai" in caplog.text
    assert FLUID_AI_REPO in caplog.text


def test_one_altered_byte_fails_naming_the_file_and_installs_nothing(
    hosts, blocked_hub, fluid
):
    """The host reports the pinned hash and serves other bytes. Only the hash
    computed over the bytes on disk can tell, and no file of the model may
    reach its final name -- not even the ones that did match, or the model
    would look installed with one file from somewhere else."""
    weights = "encoder-model.int8.onnx.data"
    altered = bytearray(_FILES[weights])
    altered[100] ^= 0x01
    pinned = _pinned(_FILES).files[weights]
    hosts.host(
        AI,
        FLUID_AI_REPO,
        {**_FILES, weights: bytes(altered)},
        listed={weights: (pinned.size, pinned.sha256)},
    )

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    message = str(excinfo.value)
    assert weights in message
    assert "SHA-256" in message
    installed = _installed(fluid)
    assert not set(installed) & set(_FILES), installed
    assert not [name for name in installed if name.startswith(weights)]


def test_an_extra_file_on_the_mirror_is_never_downloaded(hosts, blocked_hub, fluid):
    """A copy may carry more than the commit's files (an fp32 graph, its own
    README). Only the table's files are fetched, by exact name."""
    hosts.host(
        AI,
        FLUID_AI_REPO,
        {**_FILES, "README.md": b"mirror readme", "encoder-model.int8.onnx.x": b"x"},
    )

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert not [url for url in hosts.downloads() if url.endswith(("README.md", ".x"))]


def test_a_copy_missing_one_file_is_passed_over_for_the_next_host(
    hosts, blocked_hub, fluid
):
    """modelscope.cn holds the upstream name without `vocab.txt`: a normal
    miss, decided from the listing before a byte is fetched there."""
    hosts.host(
        CN, FLUID_HUB_REPO, {k: v for k, v in _FILES.items() if k != "vocab.txt"}
    )
    hosts.host(AI, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert hosts.downloads()
    assert not [url for url in hosts.downloads() if url.startswith(CN)]


def test_without_a_matching_copy_nothing_is_fetched_and_the_error_says_so(
    hosts, blocked_hub, fluid
):
    hosts.host(
        CN, FLUID_HUB_REPO, {k: v for k, v in _FILES.items() if k != "vocab.txt"}
    )

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert hosts.downloads() == []
    assert _installed(fluid) == {}
    message = str(excinfo.value)
    assert "modelscope.cn" in message and "modelscope.ai" in message
    assert "internet connection" not in message


def test_the_mirror_hook_hears_which_host_serves_the_download(
    hosts, blocked_hub, fluid
):
    """What the download worker forwards to the status line."""
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    heard: list[str] = []

    local_faster_whisper.download_model_snapshot(
        FLUID_SPEECH_PRO_MODEL_SIZE, mirror_hook=heard.append
    )

    assert heard == ["modelscope.cn"]


def test_an_explicit_endpoint_is_the_only_host_asked(
    hosts, blocked_hub, fluid, monkeypatch
):
    mirror = "https://mirror.example"
    monkeypatch.setenv("STT_APP_MODELSCOPE_ENDPOINT", mirror)
    hosts.host(CN, FLUID_HUB_REPO, _FILES)
    hosts.host(mirror, FLUID_AI_REPO, _FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(FLUID_SPEECH_PRO_MODEL_SIZE)

    assert _installed(fluid) == _FILES
    assert {urllib.parse.urlsplit(url).netloc for url in hosts.requests} == {
        "mirror.example"
    }


# Nemotron is not pinned: the first host that has the repository serves it,
# and ModelScope's own per-file hash stays the transfer check.
_NEMOTRON_FILES = {
    name: f"{name} bytes".encode()
    for name in local_webgpu_asr._MODEL_LAYOUTS[NEMOTRON_MODEL_SIZE].required_files
}


def test_an_unpinned_model_is_looked_up_on_modelscope_ai_after_cn(
    hosts, blocked_hub, monkeypatch, tmp_path
):
    repo_id = config.MODEL_REPO_MAP[NEMOTRON_MODEL_SIZE]
    destination = tmp_path / "nemotron"
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: destination,
    )
    hosts.host(AI, repo_id, _NEMOTRON_FILES)

    local_webgpu_asr.download_webgpu_model_snapshot(NEMOTRON_MODEL_SIZE)

    assert _installed(destination) == _NEMOTRON_FILES
    assert hosts.downloads() and all(url.startswith(AI) for url in hosts.downloads())


def test_faster_whisper_is_looked_up_on_both_hosts(
    hosts, blocked_hub, monkeypatch, tmp_path
):
    repo_id = config.MODEL_REPO_MAP["large-v3-turbo"]
    files = {
        "config.json": b"{}",
        "model.bin": b"weights",
        "tokenizer.json": b"{}",
        "vocabulary.json": b"[]",
        "preprocessor_config.json": b"{}",
    }
    hosts.host(AI, repo_id, files)
    heard: list[str] = []

    snapshot = local_faster_whisper.download_model_snapshot(
        "large-v3-turbo", str(tmp_path), mirror_hook=heard.append
    )

    assert _installed(Path(snapshot)) == files
    assert heard == ["modelscope.ai"]
