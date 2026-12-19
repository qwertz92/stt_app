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
_SPACES = " \t\xa0\u202f"
_FILLER_PUNCTUATION = ",.;:!?…"
_SPACE_DELIMITED_LETTERS = (
    "LATIN ",
    "GREEK ",
    "CYRILLIC ",
    "ARABIC ",
    "HEBREW ",
    "DEVANAGARI ",
)
_PAIRS = {
    "(": ")",
    "[": "]",
    "{": "}",
    "\u201a": "\u2018",
    "\u2018": "\u2019",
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


def _trailing_openers(section: str, expected: list[str]) -> int:
    """Track paired punctuation across removals, including quoted phrases."""
    depth = 0
    for index, char in enumerate(section):
        if char in _SPACES:
            continue
        closes = bool(expected) and char == expected[-1]
        next_is_word = index + 1 == len(section) or section[index + 1].isalnum()
        # A mark attached to a word can close a quotation, denote inches
        # or indicate a possessive. Counting it as a new opener can join
        # two unrelated quotations later in the transcript.
        if (
            char in _PAIRS
            and char in _PAIRS.values()
            and index
            and section[index - 1].isalnum()
            and (not closes or (char == "'" and next_is_word))
        ):
            depth = 0
            continue
        if closes:
            # German and French guillemets can nest in opposite directions.
            # A mark immediately before the word can start an inner quote.
            nested = (
                char in "«»" and index and section[index - 1].isspace() and next_is_word
            )
            if not nested:
                expected.pop()
                depth = 0
                continue
        if char in _PAIRS:
            expected.append(_PAIRS[char])
            depth += 1
        else:
            depth = 0
    return depth


def _join_after_removal(
    left: str, right: str, depth: int, outer: str
) -> tuple[str, str, bool]:
    """Clean only the seam left by a removed phrase, never other lines."""
    before = left.rstrip(_SPACES)
    after = right.lstrip(_SPACES)
    initial_depth = depth
    # Remove a pair only when it wrapped exactly the removed words.
    while depth and before and after:
        closing = after.lstrip(_FILLER_PUNCTUATION).lstrip(_SPACES)
        if not closing or _PAIRS.get(before[-1]) != closing[0]:
            break
        depth -= 1
        left, right = before[:-1], closing[1:]
        before, after = left.rstrip(_SPACES), right.lstrip(_SPACES)
    if (depth and left == before) or not before or before.endswith(("\r", "\n")):
        # The start of a sentence or of the words inside a wrapper.
        return before, after.lstrip(_FILLER_PUNCTUATION).lstrip(_SPACES), False
    if before.endswith((".", "!", "?", "…")) and after.startswith((".", "!", "?", "…")):
        # Keep the first sentence's ending when the filler was its own sentence.
        # Carry that boundary into the next seam for "Hello! Um. Uh. Next."
        return before[:-1], before[-1] + after.lstrip(".!?…"), False
    # Trim only against an attached closing mark. A spaced guillemet
    # can open an inner quotation or carry intentional French spacing.
    if not after or (after == right and after[0] == outer) or after[0] in ".!?…;:\r\n":
        # Keep intentional French spacing before the surviving punctuation.
        if right.startswith(("\xa0", "\u202f")) and after.startswith(
            ("!", "?", ":", ";")
        ):
            after = right
        return before.removesuffix(","), after, False
    if after.startswith(","):
        right = after[1:]
        after = right.lstrip(_SPACES)
    return left, after if left != before else right, depth < initial_depth


def _needs_word_separator(left: str, right: str, marks: str) -> bool:
    # Infer a space only from familiar space-delimited scripts. In continuous
    # text such as Chinese or Thai the wrapper need not mark a word boundary.
    left = left.rstrip(marks)
    return bool(left) and all(
        char.isalpha()
        and unicodedata.name(char, "").startswith(_SPACE_DELIMITED_LETTERS)
        for char in (left[-1], right[0])
    )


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
    expected: list[str] = []
    wrappers: list[tuple[int, str]] = []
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
            and not gap.strip(_SPACES + ",.!?…")
            and (not gap.strip(_SPACES + ",") or wrappers[-1][0])
        ):
            # One seam for a run like "äh, ähm" or "(äh. ähm)".
            # Otherwise a sentence boundary can belong to the preceding words.
            continue
        else:
            pieces.append(gap)
            sections.append("".join(pieces))
            depth = _trailing_openers(sections[-1], expected)
            outer = expected[-depth - 1] if len(expected) > depth else ""
            wrappers.append((depth, outer))
            pieces.clear()
    pieces.append(text[end:])
    sections.append("".join(pieces))
    previous = 0
    removed_pairs: set[int] = set()
    for index, (depth, outer) in enumerate(wrappers, start=1):
        sections[previous], sections[index], removed_pair = _join_after_removal(
            sections[previous], sections[index], depth, outer
        )
        if removed_pair:
            removed_pairs.add(index)
        # Removing an empty wrapper may consume the entire next section.
        if sections[index]:
            previous = index
    if not removed_pairs:
        return "".join(sections)

    joined: list[str] = []
    removed_pair = False
    for index, section in enumerate(sections):
        # Two adjacent wrapper-only removals can leave an empty section.
        removed_pair = removed_pair or index in removed_pairs
        if not section:
            continue
        if (
            removed_pair
            and joined
            and _needs_word_separator(joined[-1], section, marks)
        ):
            joined.append(" ")
        joined.append(section)
        removed_pair = False
    return "".join(joined)
