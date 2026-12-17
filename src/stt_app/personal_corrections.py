"""Apply explicitly configured text replacements to completed batch results."""

from __future__ import annotations

import json
import re

MAX_RULES = 100
_MAX_PHRASE_LENGTH = 200
# A header on its own line cannot be a valid legacy rule. Older versions
# ignore the whole list instead of mistaking a removal for a replacement.
_STRUCTURED = "v2\n"


def validate_rule(source: str, replacement: str, *, remove: bool) -> None:
    if not source:
        raise ValueError("Enter a word or phrase to find.")
    if not remove and not replacement:
        raise ValueError("Enter replacement text or choose Remove.")
    if max(len(source), len(replacement)) > _MAX_PHRASE_LENGTH:
        raise ValueError(f"Keep each phrase within {_MAX_PHRASE_LENGTH} characters.")
    if any(len(part.splitlines()) > 1 for part in (source, replacement)):
        raise ValueError("Enter one phrase per field.")


def format_corrections(rules: dict[str, str]) -> str:
    """Keep ordinary substitutions portable to older app versions."""
    if all(target and "=>" not in source for source, target in rules.items()):
        return "\n".join(f"{source} => {target}" for source, target in rules.items())
    return _STRUCTURED + json.dumps(list(rules.items()), ensure_ascii=False)


def parse_corrections(value: str) -> dict[str, str]:
    """Accept legacy replacements and explicit removals from the editor."""
    structured = value.startswith(_STRUCTURED)
    if structured:
        try:
            rows = json.loads(value[len(_STRUCTURED) :])
        except (ValueError, RecursionError) as exc:
            raise ValueError("Could not read the saved correction rules.") from exc
        if not isinstance(rows, list):
            raise ValueError("Expected a list of correction rules.")
    else:
        rows = [
            line.split("=>", 1) if line.strip() else None for line in value.splitlines()
        ]

    replacements: dict[str, str] = {}
    for number, row in enumerate(rows, start=1):
        if row is None and not structured:
            continue
        if (
            not isinstance(row, list)
            or len(row) != 2
            or not all(isinstance(part, str) for part in row)
        ):
            raise ValueError(f"Line {number}: expected a word and a replacement.")
        source, replacement = (part.strip() for part in row)
        try:
            validate_rule(source, replacement, remove=structured and row[1] == "")
        except ValueError as exc:
            raise ValueError(f"Line {number}: {exc}") from exc
        if source in replacements:
            raise ValueError(f"Line {number}: this source already has a rule.")
        if len(replacements) == MAX_RULES:
            raise ValueError(f"Line {number}: enter at most {MAX_RULES} rules.")
        replacements[source] = replacement
    return replacements


def _join_after_removal(left: str, right: str) -> tuple[str, str]:
    """Clean only the seam left by a removed phrase, never other lines."""
    before = left.rstrip(" \t")
    after = right.lstrip(" \t")
    if not before or before.endswith(("\r", "\n")):
        # A filler on its own or at the start of a sentence.
        return before, after.lstrip(",.;:!?").lstrip(" \t")
    if not after or after[0] in ".!?;:\r\n":
        return before.removesuffix(","), after
    if after.startswith(","):
        after = after[1:].lstrip(" \t")
    return left, after if left != before else right


def apply_personal_corrections(text: str, rules: str) -> str:
    """Substitute whole phrases in one pass, preferring the longest match."""
    if not text or not rules:
        return text
    try:
        replacements = parse_corrections(rules)
    except ValueError:
        # A settings file edited outside the app must never lose a transcript.
        return text
    if not replacements:
        return text
    sources = sorted(replacements, key=len, reverse=True)
    alternatives = "|".join(re.escape(source) for source in sources)
    pattern = rf"(?<!\w)(?:{alternatives})(?!\w)"
    # Split the output at removals only. Adjacent replacements are part of
    # their surrounding text, but their output is never matched again.
    sections: list[str] = []
    pieces: list[str] = []
    end = 0
    for match in re.finditer(pattern, text):
        gap = text[end : match.start()]
        end = match.end()
        replacement = replacements[match[0]]
        if replacement:
            pieces.extend((gap, replacement))
        elif sections and not pieces and not gap.strip(" \t,"):
            continue  # One seam for a run like "äh, ähm".
        else:
            pieces.append(gap)
            sections.append("".join(pieces))
            pieces.clear()
    pieces.append(text[end:])
    sections.append("".join(pieces))
    for index in range(1, len(sections)):
        sections[index - 1], sections[index] = _join_after_removal(
            sections[index - 1], sections[index]
        )
    return "".join(sections)
