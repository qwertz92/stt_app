import json

import pytest

import stt_app.local_model_scan as local_model_scan


def test_scan_cached_models_reads_subprocess_output(monkeypatch):
    calls: list[list[str]] = []

    class _Result:
        returncode = 0

    def fake_run(command, **_kwargs):
        calls.append(list(command))
        output_path = command[command.index("--output") + 1]
        with open(output_path, "w", encoding="utf-8") as handle:
            json.dump({"cached_models": ["large-v3", 42, "large-v3-turbo"]}, handle)
        return _Result()

    monkeypatch.setattr(local_model_scan.subprocess, "run", fake_run)

    assert local_model_scan.scan_cached_models_out_of_process("/tmp/models") == [
        "large-v3",
        "large-v3-turbo",
    ]

    assert calls
    assert calls[0][:3] == [
        local_model_scan.sys.executable,
        "-m",
        "stt_app.local_model_scan_worker",
    ]
    assert "--output" in calls[0]


def test_scan_cached_models_returns_none_when_worker_fails(monkeypatch):
    class _Result:
        returncode = 1

    monkeypatch.setattr(
        local_model_scan.subprocess,
        "run",
        lambda *_args, **_kwargs: _Result(),
    )

    assert local_model_scan.scan_cached_models_out_of_process("/tmp/models") is None


def test_scan_cached_models_command_uses_frozen_worker_arg(monkeypatch, tmp_path):
    monkeypatch.setattr(local_model_scan.sys, "frozen", True, raising=False)
    output_path = tmp_path / "scan.json"

    command = local_model_scan.scan_cached_models_command(
        "/tmp/models",
        output_path,
        {},
    )

    assert command == [
        local_model_scan.sys.executable,
        local_model_scan.LOCAL_MODEL_SCAN_WORKER_ARG,
        "--model-dir",
        "/tmp/models",
        "--output",
        str(output_path),
    ]


def test_a_scan_payload_that_is_not_utf8_reads_as_no_payload(tmp_path):
    """`UnicodeDecodeError` is a `ValueError`, not a `json.JSONDecodeError`.

    The reader caught only the latter, so a corrupt payload file propagated
    the decoder error into the settings dialog's inventory scan instead of
    answering "nothing to read", which is what every other unreadable file
    answers here.
    """
    output_path = tmp_path / "scan.json"
    output_path.write_bytes(b'{"cached_models": ["gr\xfc\xdfe"]}')

    assert local_model_scan.load_scan_cached_models_payload(output_path) is None


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"cached_models": []}, []),
        ({"cached_models": [42, None]}, None),
        ({"cached_models": ["", " ", "not-a-model"]}, None),
        ({"cached_models": ["tiny"]}, ["tiny"]),
        ({"cached_models": ["", "unknown", "large-v3", "tiny"]}, ["large-v3", "tiny"]),
        ({}, None),
        ({"cached_models": "large-v3"}, None),
        (["large-v3"], None),
    ],
)
def test_scan_distinguishes_invalid_payload_from_empty_inventory(
    tmp_path, payload, expected
):
    output_path = tmp_path / "scan.json"
    output_path.write_text(json.dumps(payload), encoding="utf-8")

    assert local_model_scan.load_scan_cached_models_payload(output_path) == expected
