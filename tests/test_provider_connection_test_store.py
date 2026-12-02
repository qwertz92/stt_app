from __future__ import annotations

import json

import pytest

from stt_app.persistence import backup_path
from stt_app.provider_connection_test_store import ProviderConnectionTestStore


def test_provider_connection_test_store_round_trips_results(tmp_path):
    store = ProviderConnectionTestStore(tmp_path / "provider_connection_tests.json")

    store.save_result(
        "openai",
        ok=True,
        message="OpenAI OK",
        checked_at="2026-06-19 17:30:00",
    )

    reopened = ProviderConnectionTestStore(store.path)
    results = reopened.load_all()

    assert set(results) == {"openai"}
    assert results["openai"].ok is True
    assert results["openai"].message == "OpenAI OK"
    assert results["openai"].checked_at == "2026-06-19 17:30:00"


def test_provider_connection_test_store_ignores_unknown_providers(tmp_path):
    store = ProviderConnectionTestStore(tmp_path / "provider_connection_tests.json")

    store.save_result(
        "local",
        ok=True,
        message="Should be ignored",
        checked_at="2026-06-19 17:30:00",
    )

    assert store.load_all() == {}


def test_provider_connection_test_store_clears_result(tmp_path):
    store = ProviderConnectionTestStore(tmp_path / "provider_connection_tests.json")
    store.save_result(
        "openai",
        ok=True,
        message="OpenAI OK",
        checked_at="2026-06-19 17:30:00",
    )

    store.clear_result("openai")

    assert store.load_all() == {}


def test_provider_connection_string_false_is_not_truthy(tmp_path):
    path = tmp_path / "provider_connection_tests.json"
    path.write_text(
        json.dumps(
            {
                "results": {
                    "openai": {
                        "checked_at": "2026-07-11T12:00:00+00:00",
                        "ok": "false",
                        "message": "failed",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    assert ProviderConnectionTestStore(path).load_all()["openai"].ok is False


@pytest.mark.parametrize("damaged_primary", ["{}", '{"results": []}'])
def test_saving_a_result_recovers_existing_results_from_backup(
    tmp_path, damaged_primary
):
    path = tmp_path / "provider_connection_tests.json"
    store = ProviderConnectionTestStore(path)
    store.save_result("openai", ok=True, message="OpenAI OK")
    path.write_text(damaged_primary, encoding="utf-8")

    store.save_result("groq", ok=False, message="Groq unavailable")

    for copy in (path, backup_path(path)):
        results = json.loads(copy.read_text(encoding="utf-8"))["results"]
        assert {name: result["ok"] for name, result in results.items()} == {
            "openai": True,
            "groq": False,
        }


def test_valid_empty_primary_takes_precedence_over_backup(tmp_path):
    path = tmp_path / "provider_connection_tests.json"
    store = ProviderConnectionTestStore(path)
    store.save_result("openai", ok=True, message="OpenAI OK")
    path.write_text('{"schema_version": 1, "results": {}}', encoding="utf-8")

    assert store.load_all() == {}
