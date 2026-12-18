"""Apply explicitly configured text replacements to completed batch results."""

from __future__ import annotations

import json
import re
import unicodedata

MAX_RULES = 100
_MAX_PHRASE_LENGTH = 200
# A header on its own line cannot be a valid legacy rule. Older versions
# ignore the whole list instead of mistaking a removal for a replacement.
_STRUCTURED = "v2\n"
_PAIRS = {
    "(": ")",
    "[": "]",
    "{": "}",
    "„": "“",
    "“": "”",
    "«": "»",
    "»": "«",
    '"': '"',
    "'": "'",
}


class RuleError(ValueError):
    def __init__(self, message: str, *, target: bool = False) -> None:
        super().__init__(message)
        self.target = target


def validate_rule(source: str, replacement: str, *, remove: bool) -> None:
    for target, part in ((False, source), (True, replacement)):
        if not part and not target:
            raise RuleError("Enter a word or phrase to find.")
        if not part and not remove:
            raise RuleError("Enter replacement text or choose Remove.", target=True)
        if len(part) > _MAX_PHRASE_LENGTH:
            field = "Replace with" if target else "Find"
            raise RuleError(
                f"Keep {field} within {_MAX_PHRASE_LENGTH} characters.", target=target
            )
        if len(part.splitlines()) > 1:
            raise RuleError("Enter one phrase per field.", target=target)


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
    # Remove a pair only when it wrapped exactly the removed words.
    while before and after and _PAIRS.get(before[-1]) == after[0]:
        left, right = before[:-1], after[1:]
        before, after = left.rstrip(" \t"), right.lstrip(" \t")
    if not before or before.endswith(("\r", "\n")):
        # A filler on its own or at the start of a sentence.
        return before, after.lstrip(",.;:!?…").lstrip(" \t")
    if before.endswith((".", "!", "?", "…")) and after.startswith((".", "!", "?", "…")):
        # Keep the first sentence's ending when the filler was its own sentence.
        # Carry that boundary into the next seam for "Hello! Um. Uh. Next."
        return before[:-1], before[-1] + after.lstrip(".!?…")
    if not after or after[0] in ".!?…;:\r\n":
        return before.removesuffix(","), after
    if after.startswith(","):
        right = after[1:]
        after = right.lstrip(" \t")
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
    # Python's word class excludes combining marks. Include the ones in
    # this text in both boundaries so the regex can still fall back to a
    # shorter phrase if a longer candidate ends in the middle of a word.
    marks = (
        ""
        if text.isascii()
        else "".join(
            sorted({ch for ch in text if unicodedata.category(ch).startswith("M")})
        )
    )
    word = rf"[\w{re.escape(marks)}]"
    pattern = rf"(?<!{word})(?:{alternatives})(?!{word})"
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
        elif (
            sections
            and not pieces
            and not gap.strip(" \t,.!?…")
            and (not gap.strip(" \t,") or sections[-1].rstrip(" \t")[-1:] in _PAIRS)
        ):
            # One seam for a run like "äh, ähm" or "(äh. ähm)".
            # Otherwise a sentence boundary can belong to the preceding words.
            continue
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
