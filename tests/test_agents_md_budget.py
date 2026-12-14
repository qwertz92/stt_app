"""`AGENTS.md` must fit the instruction budget of every agent harness.

Codex loads at most 32,768 bytes of a project's `AGENTS.md`
(`project_doc_max_bytes`) and drops the rest with a warning nobody reads. On
2026-12-09 the file was 37,272 bytes, so its last sections, the test rules
among them, never reached a Codex session. Antigravity has a smaller
24,000-byte per-file limit, so use that as the portable budget.
"""

from __future__ import annotations

from pathlib import Path

PROJECT_DOC_MAX_BYTES = 24_000


def test_agents_md_fits_the_portable_instruction_budget() -> None:
    text = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_bytes()
    unix = text.replace(b"\r\n", b"\n")
    # A checkout with CRLF line endings stores one more byte per line.
    worst_case = len(unix) + unix.count(b"\n")

    assert worst_case <= PROJECT_DOC_MAX_BYTES, (
        f"AGENTS.md is {worst_case} bytes with CRLF line endings. Keep it "
        f"within {PROJECT_DOC_MAX_BYTES} bytes. Move detail into "
        "docs/agents/<area>.md and keep the rule and a pointer here."
    )
