"""Word-level transcript comparison: tokens, alignment and the spans to mark."""

from __future__ import annotations

import random
import time
from difflib import SequenceMatcher

from stt_app.transcript_diff import (
    MissingWords,
    compare_to_baseline,
    comparison_words,
    merge_spans,
)


def _marked(text: str, spans) -> list[str]:
    return [text[start:end] for start, end in spans]


def test_ignoring_case_and_punctuation_is_the_default():
    baseline = "Hello, world. This is a test!"
    other = "hello world this is a Test"

    assert compare_to_baseline(baseline, other).differing_words == 0
    exact = compare_to_baseline(baseline, other, exact=True)
    # "Hello," "world." "This" "test!" are four other words when exact.
    assert exact.differing_words == 4
    assert _marked(other, exact.changed_spans) == ["hello", "world", "this", "Test"]


def test_a_replaced_word_is_marked_in_both_texts():
    baseline = "the quick brown fox"
    other = "the quick red fox"

    result = compare_to_baseline(baseline, other)

    assert result.differing_words == 1
    assert _marked(other, result.changed_spans) == ["red"]
    assert _marked(baseline, result.baseline_spans) == ["brown"]
    assert result.missing == ()


def test_an_added_word_is_marked_and_the_baseline_has_nothing_to_mark():
    baseline = "one two three"
    other = "one two and three"

    result = compare_to_baseline(baseline, other)

    assert result.differing_words == 1
    assert _marked(other, result.changed_spans) == ["and"]
    assert result.baseline_spans == ()


def test_dropped_baseline_words_leave_a_counted_marker_where_they_were():
    baseline = "one two three four five"
    other = "one four five"

    result = compare_to_baseline(baseline, other)

    assert result.differing_words == 2
    assert result.changed_spans == ()
    # Before "four", which is where "two three" would have been.
    assert result.missing == (MissingWords(position=other.index("four"), count=2),)
    assert _marked(baseline, result.baseline_spans) == ["two three"]


def test_a_replacement_by_fewer_words_also_reports_the_missing_rest():
    baseline = "a b c d e"
    other = "a x e"

    result = compare_to_baseline(baseline, other)

    # Three baseline words became one: one changed word, two without a
    # counterpart. The marks add up to the figure.
    assert result.differing_words == 3
    assert _marked(other, result.changed_spans) == ["x"]
    assert result.missing == (MissingWords(position=other.index("x") + 1, count=2),)
    assert _marked(baseline, result.baseline_spans) == ["b c d"]


def test_the_figure_equals_what_is_marked():
    rng = random.Random(7)
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta"]
    for _ in range(200):
        baseline = " ".join(rng.choice(words) for _ in range(rng.randint(0, 12)))
        other = " ".join(rng.choice(words) for _ in range(rng.randint(0, 12)))
        result = compare_to_baseline(baseline, other)
        marked = len(result.changed_spans) + sum(m.count for m in result.missing)
        assert result.differing_words == marked, (baseline, other)


def test_empty_texts():
    assert compare_to_baseline("", "").differing_words == 0
    assert compare_to_baseline("   ", "\n").differing_words == 0

    only_baseline = compare_to_baseline("two words", "")
    assert only_baseline.differing_words == 2
    assert only_baseline.missing == (MissingWords(position=0, count=2),)
    assert _marked("two words", only_baseline.baseline_spans) == ["two words"]

    only_other = compare_to_baseline("", "two words")
    assert only_other.differing_words == 2
    assert _marked("two words", only_other.changed_spans) == ["two", "words"]


def test_identical_texts_mark_nothing():
    text = "Ein ganz normaler Satz, mit Komma."
    for exact in (False, True):
        result = compare_to_baseline(text, text, exact=exact)
        assert result.differing_words == 0
        assert result.changed_spans == ()
        assert result.baseline_spans == ()
        assert result.missing == ()


def test_one_text_a_prefix_of_the_other():
    baseline = "the first part and the second part"
    shorter = "the first part"

    cut = compare_to_baseline(baseline, shorter)
    assert cut.differing_words == 4
    assert cut.missing == (MissingWords(position=len(shorter), count=4),)

    longer = compare_to_baseline(shorter, baseline)
    assert longer.differing_words == 4
    assert _marked(baseline, longer.changed_spans) == ["and", "the", "second", "part"]


def test_german_umlauts_compare_by_meaning_not_by_encoding():
    composed = "Grüße aus München"
    decomposed = "Grüße aus München"
    # The same letters, two Unicode spellings: never a difference, even exact.
    assert compare_to_baseline(composed, decomposed, exact=True).differing_words == 0
    # Case folding maps ß to ss, so capitals spelled "SS" are the same word.
    assert compare_to_baseline(composed, "GRÜSSE AUS MÜNCHEN").differing_words == 0
    # A lost umlaut is a different word.
    lost = compare_to_baseline(composed, "Grusse aus Munchen")
    assert lost.differing_words == 2


def test_german_compounds():
    baseline = "Die Spracherkennung läuft."
    assert (
        compare_to_baseline(baseline, "Die Sprach-Erkennung läuft").differing_words == 0
    )
    split = compare_to_baseline(baseline, "Die Sprach Erkennung läuft")
    # One word became two: one changed, one added.
    assert split.differing_words == 2
    assert _marked("Die Sprach Erkennung läuft", split.changed_spans) == [
        "Sprach",
        "Erkennung",
    ]
    assert _marked(baseline, split.baseline_spans) == ["Spracherkennung"]


def test_numbers_keep_their_separators_but_not_their_trailing_punctuation():
    assert (
        compare_to_baseline("It costs 3,5 euros.", "it costs 3,5 euros").differing_words
        == 0
    )
    assert (
        compare_to_baseline("It costs 3,5 euros", "It costs 35 euros").differing_words
        == 1
    )
    assert compare_to_baseline("Version 1.2.", "version 1.2").differing_words == 0
    assert compare_to_baseline("in 2026", "in 2027").differing_words == 1


def test_punctuation_alone_is_not_a_word_unless_exact():
    assert comparison_words("Wait - what ?", exact=False) == ["wait", "what"]
    assert comparison_words("Wait - what ?", exact=True) == ["Wait", "-", "what", "?"]


def test_merge_spans_joins_overlaps_and_sorts():
    assert merge_spans([(5, 8), (0, 2), (1, 3), (8, 9), (12, 14)]) == (
        (0, 3),
        (5, 9),
        (12, 14),
    )
    assert merge_spans([]) == ()


def _german_like_transcript(rng: random.Random, words: int) -> list[str]:
    # Function words repeat as they do in speech, which is what makes a
    # matcher without the popularity heuristic (autojunk=False) work hard.
    common = ["der", "die", "das", "und", "ist", "ein", "nicht", "zu", "es", "wir"]
    rare = [f"wort{index}" for index in range(800)]
    return [
        rng.choice(common) if rng.random() < 0.45 else rng.choice(rare)
        for _ in range(words)
    ]


def _with_errors(rng: random.Random, words: list[str], errors: int) -> list[str]:
    other = list(words)
    for _ in range(errors):
        index = rng.randrange(len(other))
        action = rng.random()
        if action < 0.6:
            other[index] = f"falsch{index}"
        elif action < 0.8:
            del other[index]
        else:
            other.insert(index, "extra")
    return other


def _timed(baseline: str, other: str):
    started = time.perf_counter()
    result = compare_to_baseline(baseline, other)
    return result, time.perf_counter() - started


def test_a_five_thousand_word_transcript_stays_responsive():
    """Measured 2026-12-07 on the owner's PC: 0.16 s at a 5 % word error rate.

    The bound is generous for a slow CI runner; the point is "not seconds".
    """
    rng = random.Random(41)
    baseline_words = _german_like_transcript(rng, 5000)
    other_words = _with_errors(rng, baseline_words, 250)

    result, elapsed = _timed(" ".join(baseline_words), " ".join(other_words))

    assert 200 <= result.differing_words <= 300
    assert elapsed < 3.0, elapsed


def test_two_unrelated_five_thousand_word_transcripts_stay_responsive():
    """A model that hallucinated shares only its function words with the baseline.

    That is the alignment's hardest input: without the popularity heuristic
    the matcher looks at every pair of equal "der" and "und". Measured
    2026-12-07: 0.16 s for this text, 0.56 s with 90 % function words.
    """
    baseline = " ".join(_german_like_transcript(random.Random(1), 5000))
    other = " ".join(_german_like_transcript(random.Random(2), 5000))

    result, elapsed = _timed(baseline, other)

    assert result.differing_words >= 2500
    assert elapsed < 3.0, elapsed


def test_the_alignment_does_not_junk_popular_words():
    """With `autojunk=True` this pair would count 60 differing words, not 58:
    "der" and "und" stop anchoring the alignment past 200 words."""
    rng = random.Random(5)
    baseline_words = _german_like_transcript(rng, 1500)
    other_words = _with_errors(rng, baseline_words, 60)
    base_keys = comparison_words(" ".join(baseline_words))
    other_keys = comparison_words(" ".join(other_words))
    full = SequenceMatcher(None, base_keys, other_keys, autojunk=False)
    expected = sum(
        max(i2 - i1, j2 - j1)
        for tag, i1, i2, j1, j2 in full.get_opcodes()
        if tag != "equal"
    )

    result = compare_to_baseline(" ".join(baseline_words), " ".join(other_words))

    assert result.differing_words == expected == 58
