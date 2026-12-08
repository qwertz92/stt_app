"""`AGENTS.md` must fit the instruction budget of every agent harness.

Codex loads at most 32,768 bytes of a project's `AGENTS.md`
(`project_doc_max_bytes`) and drops the rest with a warning nobody reads. On
2026-12-09 the file was 37,272 bytes, so its last sections, the test rules
among them, never reached a Codex session.
"""

from __future__ import annotations

from pathlib import Path

CODEX_PROJECT_DOC_MAX_BYTES = 32_768


def test_agents_md_fits_the_codex_instruction_budget() -> None:
    text = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_bytes()
    unix = text.replace(b"\r\n", b"\n")
    # A checkout with CRLF line endings stores one more byte per line.
    worst_case = len(unix) + unix.count(b"\n")

    assert worst_case <= CODEX_PROJECT_DOC_MAX_BYTES, (
        f"AGENTS.md is {worst_case} bytes with CRLF line endings; Codex loads "
        f"only the first {CODEX_PROJECT_DOC_MAX_BYTES}. Move detail into "
        "docs/agents/<area>.md and keep the rule and a pointer here."
    )
