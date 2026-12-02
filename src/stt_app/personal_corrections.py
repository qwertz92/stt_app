"""Apply explicitly configured text replacements to completed batch results."""

from __future__ import annotations

import re

_MAX_RULES = 100
_MAX_PHRASE_LENGTH = 200


def parse_corrections(value: str) -> dict[str, str]:
    """Read one literal, case-sensitive replacement per nonblank line."""
    replacements: dict[str, str] = {}
    for line_number, line in enumerate(value.splitlines(), start=1):
        if not line.strip():
            continue
        source, separator, replacement = line.partition("=>")
        source, replacement = source.strip(), replacement.strip()
        if not separator or not source or not replacement:
            raise ValueError(f"Line {line_number}: use text => replacement.")
        if max(len(source), len(replacement)) > _MAX_PHRASE_LENGTH:
            raise ValueError(
                f"Line {line_number}: keep each phrase within "
                f"{_MAX_PHRASE_LENGTH} characters."
            )
        if source in replacements:
            raise ValueError(f"Line {line_number}: this source already has a rule.")
        if len(replacements) == _MAX_RULES:
            raise ValueError(f"Line {line_number}: enter at most {_MAX_RULES} rules.")
        replacements[source] = replacement
    return replacements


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
    return re.sub(
        rf"(?<!\w)(?:{alternatives})(?!\w)",
        lambda match: replacements[match[0]],
        text,
    )
