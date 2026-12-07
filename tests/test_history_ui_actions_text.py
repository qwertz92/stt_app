from __future__ import annotations

import pytest

from stt_app.history_ui_actions import (
    HISTORY_MODEL_LABEL_MAX_CHARS,
    format_history_count_label,
    history_engine_label,
    history_entry_tooltip,
    history_model_column_label,
    history_model_label,
)
from stt_app.settings_dialog_helpers import local_model_short_label
from stt_app.transcript_history import TranscriptHistoryEntry


@pytest.mark.parametrize(
    ("total", "limit", "expected"),
    [
        (1, 3000, "1 entry stored (limit 3000)"),
        (0, 3000, "0 entries stored (limit 3000)"),
        (2, 3, "2 entries stored (limit 3)"),
        (5, 3, "5 entries stored (limit 3); showing only the latest"),
        (1, 0, "1 entry stored (no limit)"),
        (40, 0, "40 entries stored (no limit)"),
    ],
)
def test_the_count_label_uses_the_right_number_and_says_nothing_twice(
    total: int, limit: int, expected: str
) -> None:
    assert format_history_count_label(total, limit) == expected


def test_history_names_engine_and_model_the_way_the_pickers_do() -> None:
    assert history_engine_label("local") == "Local"
    assert history_engine_label("groq") == "Groq"
    assert history_engine_label("unknown-engine") == "unknown-engine"
    model = "parakeet-tdt-0.6b-v3"
    assert history_model_label("local", model) == local_model_short_label(model)
    # A remote model's id is what its picker shows.
    assert history_model_label("groq", "whisper-large-v3") == "whisper-large-v3"


def test_a_long_model_id_is_shortened_in_the_middle_and_stays_whole_in_the_tooltip() -> (
    None
):
    """A custom or OpenRouter id can be 60 characters long. In the History
    dialog's Model column it widened the column to fit and squeezed the Text
    column; in the Settings list it pushed the preview out of the row. The id is
    shortened with its two ends kept (the end carries the quantisation or
    version), and the whole id is the tooltip."""
    long_id = "mistralai/voxtral-small-24b-2507-instruct-chat-template-q4_k_m"

    shown = history_model_column_label("custom", long_id)

    assert len(shown) == HISTORY_MODEL_LABEL_MAX_CHARS
    assert shown.startswith("mistralai/")
    assert shown.endswith("q4_k_m")
    assert "…" in shown
    assert history_model_column_label("groq", "whisper-large-v3") == "whisper-large-v3"
    entry = TranscriptHistoryEntry.new(
        text="x", engine="custom", model=long_id, mode="batch"
    )
    assert history_entry_tooltip(entry) == f"Custom endpoint / {long_id}"
    assert (
        history_entry_tooltip(
            TranscriptHistoryEntry.new(text="x", engine="local", model="", mode="batch")
        )
        == "Local"
    )
