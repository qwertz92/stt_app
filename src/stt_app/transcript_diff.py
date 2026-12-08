"""Word-level comparison of two transcripts, with no Qt in it.

The Benchmark results compare transcripts side by side and mark the words
that differ from a baseline. Everything that decides *what* differs lives
here: how a text is cut into words, how two word sequences are aligned and
which character ranges get marked. The Qt view only paints those ranges, so
the count a column states and the words it marks come from one computation.

By default the comparison ignores case and punctuation, because two models
that write "Hello, world." and "hello world" heard the same words. ``exact``
compares the words as written. Either way the text is NFC-normalised first:
"ü" written as one code point or as "u" plus a combining diaeresis is the same
letter on screen and never a difference.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher

_WORD_PATTERN = re.compile(r"\S+")


@dataclass(frozen=True)
class _Word:
    start: int
    end: int
    key: str


@dataclass(frozen=True)
class MissingWords:
    """Baseline words with no counterpart, missing at ``position`` of the text."""

    position: int
    count: int


@dataclass(frozen=True)
class TranscriptComparison:
    """How one transcript differs from the baseline.

    ``changed_spans`` are character ranges of the compared text (replaced and
    added words), ``baseline_spans`` character ranges of the baseline (words
    this text replaced or dropped), ``missing`` the places where baseline
    words have no counterpart. ``differing_words`` is what the column states:
    every changed span is one word and every missing place counts its words,
    so the figure is exactly what is marked.
    """

    changed_spans: tuple[tuple[int, int], ...]
    baseline_spans: tuple[tuple[int, int], ...]
    missing: tuple[MissingWords, ...]
    differing_words: int


def _strip_punctuation(word: str) -> str:
    """Drop punctuation, except a separator between two digits.

    "Sprach-Erkennung" becomes "SprachErkennung" and "euros." "euros", but
    "3,5" and "1.000" keep their separator: "35" is a different number.
    """
    kept: list[str] = []
    last = len(word) - 1
    for index, char in enumerate(word):
        if unicodedata.category(char).startswith("P") and not (
            0 < index < last and word[index - 1].isdigit() and word[index + 1].isdigit()
        ):
            continue
        kept.append(char)
    return "".join(kept)


def _words(text: str, *, exact: bool) -> list[_Word]:
    words: list[_Word] = []
    for match in _WORD_PATTERN.finditer(text):
        key = unicodedata.normalize("NFC", match.group())
        if not exact:
            key = _strip_punctuation(key).casefold()
            if not key:
                # A dash or a lone question mark is not a word.
                continue
        words.append(_Word(match.start(), match.end(), key))
    return words


def comparison_words(text: str, *, exact: bool = False) -> list[str]:
    """The words of ``text`` as the comparison sees them."""
    return [word.key for word in _words(text, exact=exact)]


def compare_to_baseline(
    baseline: str, other: str, *, exact: bool = False
) -> TranscriptComparison:
    """Align ``other`` with ``baseline`` word by word and say what differs.

    ``SequenceMatcher(autojunk=False)``: with the default, words occurring in
    more than 1 % of a 200+ word transcript ("der", "und") are junk to the
    matcher and stop anchoring the alignment (docs/agents/benchmark.md).
    Measured 2026-12-07 on two 5,000-word transcripts: 0.16 s for the same
    recording at 5 % and 20 % word error rate, 0.16 s for unrelated text.
    Measured 2026-12-08: a natural 5,000-word text against "und dann"
    repeated 2,500 times (a transcript stuck in a loop) takes 9.5 s, 12.0 s
    the other way round and 6.6 / 8.8 s exact, since each of a repeated
    word's positions is a match candidate (docs/agents/known-limitations.md).
    """
    base_words = _words(str(baseline or ""), exact=exact)
    other_words = _words(str(other or ""), exact=exact)
    opcodes = SequenceMatcher(
        None,
        [word.key for word in base_words],
        [word.key for word in other_words],
        autojunk=False,
    ).get_opcodes()
    changed: list[tuple[int, int]] = []
    baseline_spans: list[tuple[int, int]] = []
    missing: list[MissingWords] = []
    differing = 0
    for tag, base_start, base_end, other_start, other_end in opcodes:
        if tag == "equal":
            continue
        base_count = base_end - base_start
        other_count = other_end - other_start
        differing += max(base_count, other_count)
        changed.extend(
            (word.start, word.end) for word in other_words[other_start:other_end]
        )
        if base_count:
            baseline_spans.append(
                (base_words[base_start].start, base_words[base_end - 1].end)
            )
        if base_count > other_count:
            if other_count:
                # A replacement by fewer words: the rest is missing after it.
                position = other_words[other_end - 1].end
            elif other_start < len(other_words):
                position = other_words[other_start].start
            elif other_words:
                position = other_words[-1].end
            else:
                position = 0
            missing.append(MissingWords(position, base_count - other_count))
    return TranscriptComparison(
        changed_spans=tuple(changed),
        baseline_spans=tuple(baseline_spans),
        missing=tuple(missing),
        differing_words=differing,
    )


def merge_spans(spans: Iterable[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """Sorted, with overlapping and touching ranges joined into one."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)
