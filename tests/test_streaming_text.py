import pytest

from stt_app.config import STREAMING_REVISION_WORD_WINDOW, STREAMING_STABLE_WORD_GUARD
from stt_app.streaming_text import (
    StreamingTextState,
    append_only_stream_extension_tail,
    append_only_stream_finalize_tail,
    append_only_stream_partial_candidate,
    normalize_stream_text,
    retarget_tail,
    stream_insertion_text,
    tail_prefix,
)


def test_normalize_stream_text_collapses_whitespace():
    assert normalize_stream_text("  hello\n  world\tagain  ") == "hello world again"


def test_stream_insertion_text_omits_space_before_punctuation():
    assert stream_insertion_text("hello", "world") == " world"
    assert stream_insertion_text("hello", ".") == "."
    assert stream_insertion_text("", "hello") == "hello"


def test_append_only_extension_never_rewrites_committed_prefix():
    assert append_only_stream_extension_tail("hello", "hello world") == "world"
    assert append_only_stream_extension_tail("hello world", "hello there") == ""
    assert append_only_stream_extension_tail("hello world", "world again") == ""


def test_append_only_partial_candidate_extends_past_an_overlap():
    assert (
        append_only_stream_partial_candidate(
            "hello world this is",
            "world this is working",
        )
        == "hello world this is working"
    )


def test_append_only_partial_candidate_keeps_revisions_revisable():
    assert (
        append_only_stream_partial_candidate(
            "hello word",
            "hello world this",
        )
        == "hello world this"
    )
    assert append_only_stream_partial_candidate("hello world", "world again") == (
        "world again"
    )


def test_append_only_finalize_uses_only_safe_extensions():
    assert (
        append_only_stream_finalize_tail(
            "hello",
            "hello final",
            "hello partial",
        )
        == "final"
    )
    assert append_only_stream_finalize_tail("hello world", "hello there", "") == ""
    assert (
        append_only_stream_finalize_tail(
            "hello world",
            "hello world",
            "hello world stale",
        )
        == ""
    )
    assert append_only_stream_finalize_tail("hello", "", "hello fallback") == "fallback"


def test_streaming_text_state_append_only_inserts_stable_prefix_only():
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )

    first = state.apply_partial_append_only("hello world")
    assert first.insertion == ""
    assert state.committed_text == ""

    second = state.apply_partial_append_only("hello world this is")
    assert second.insertion == ""
    assert state.committed_text == ""

    third = state.apply_partial_append_only("hello world this is final")
    assert third.insertion == "hello world"
    assert state.committed_text == "hello world"

    revision = state.apply_partial_append_only("hello there this is")
    assert revision.insertion == ""
    assert state.committed_text == "hello world"

    final_insertion, final_text = state.finalize_append_only(
        "hello world this is final"
    )
    assert final_text == "hello world this is final"
    assert final_insertion == " this is final"


def test_streaming_text_state_accumulates_overlapping_partials_append_only():
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )

    first = state.apply_partial_append_only("hello world this is")
    assert first.insertion == ""
    assert state.live_text == "hello world this is"

    second = state.apply_partial_append_only("world this is working now")
    assert second.insertion == "hello world"
    assert state.committed_text == "hello world"
    assert state.live_text == "hello world this is working now"

    third = state.apply_partial_append_only("this is working now today")
    assert third.insertion == " this is"
    assert state.committed_text == "hello world this is"
    assert state.live_text == "hello world this is working now today"


def test_rollback_commit_lets_failed_insertion_text_be_offered_again():
    state = StreamingTextState(stable_word_guard=0, revision_word_window=0)
    state.apply_partial_append_only("hello world")
    before_failed_paste = state.committed_text
    failed = state.apply_partial_append_only("hello world and more")
    assert failed.insertion.strip() == "hello world"

    state.rollback_commit(before_failed_paste)
    assert state.committed_text == before_failed_paste

    # Those words never reached the document, so the next partial has to offer
    # them again. Without the rollback the locked prefix has already moved past
    # them and they can never be inserted for the rest of the session.
    retry = state.apply_partial_append_only("hello world and more still")
    assert retry.insertion.strip().startswith("hello world")


def _remote_state() -> StreamingTextState:
    return StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )


def test_a_revised_punctuation_mark_does_not_freeze_remote_live_insertion():
    """A suffix/prefix overlap of whole-session text needs two real words.

    `StreamingTextState` passes the provider's whole-session text, whose head
    is the start of the dictation -- so an overlap there is a coincidence, and
    `min_overlap_words` is all that stands in its way (the removed Whisper
    rolling window, whose overlaps were seams of the same audio, accepted one). Relaxing that to "two tokens, one of them real" let a revised
    sentence-final mark through: every mark keys to the empty string and
    matches every other, the revised-away mark was welded in verbatim, and
    `committed_text` then stopped being a prefix of anything the provider would
    send again. Live insertion froze for the rest of the session, the stop-time
    recovery returned nothing, and the overlay still showed the right
    transcript, so nothing reported it. Measured: three words never pasted.
    """
    partials = [
        "Ja",
        "Ja ...",
        "Ja . wir",
        "Ja . wir muessen das",
        "Ja . wir muessen das noch pruefen bevor wir das freigeben",
    ]
    state = _remote_state()
    document = ""
    for partial in partials:
        document += state.apply_partial_append_only(partial).insertion
    tail = append_only_stream_finalize_tail(
        state.committed_text, partials[-1], state.last_partial_text
    )
    document += stream_insertion_text(state.committed_text, tail)

    assert "".join(document.split()) == "".join(partials[-1].split()), (
        f"the document is not the full dictation: {document!r}"
    )


@pytest.mark.parametrize(
    ("whole", "tail", "expected"),
    [
        # The streaming tail carries a leading space the transcript does not.
        ("erster teil zweiter teil", " zweiter teil", "erster teil"),
        ("erster  teil\nzweiter teil", "zweiter teil", "erster teil"),
        # The offer is the whole text: nothing of it is in the document.
        ("Hallo Welt.", "Hallo  Welt. ", ""),
        # A punctuation tail is inserted without a space.
        ("hallo welt.", ".", "hallo welt"),
        # Not at a word boundary: "Wochenende" does not end with " ende".
        ("schoenes Wochenende", " ende", None),
        ("erster teil", " zweiter teil", None),
        ("erster teil", "", None),
    ],
)
def test_tail_prefix_names_the_words_in_front_of_the_tail(whole, tail, expected):
    assert tail_prefix(whole, tail) == expected


@pytest.mark.parametrize(
    ("old_whole", "new_whole", "tail", "expected"),
    [
        # An edit of the part that never reached the window moves the tail.
        (
            "erster teil zweiter teil",
            "erster teil dritter teil",
            " zweiter teil",
            " dritter teil",
        ),
        ("erster teil zweiter teil", "erster teil.", " zweiter teil", "."),
        # The edit removed the missing part: nothing is left to insert.
        ("erster teil zweiter teil", "erster teil", " zweiter teil", ""),
        # The edit changed words already in the document: no new tail.
        ("erster teil zweiter teil", "Erster Teil zweiter", " zweiter teil", None),
        ("erster teil zweiter teil", "erster teilchen", " zweiter teil", None),
        # The offer was the whole text: the whole edit, exactly as typed.
        ("Hallo Welt.", "Hallo\nliebe Welt.", "Hallo Welt.", "Hallo\nliebe Welt."),
        # The offer was not the end of the transcript at all.
        ("erster teil", "erster satz", " anderes", None),
    ],
)
def test_retarget_tail_follows_an_edit_of_the_missing_part(
    old_whole, new_whole, tail, expected
):
    assert retarget_tail(old_whole, new_whole, tail) == expected


def test_a_punctuation_or_case_revision_does_not_freeze_live_insertion():
    """A word already in the document that later reads with other punctuation
    or casing is still the same word.

    Measured 2026-11-24 on a real German clip (faster-whisper `tiny`, rolling
    windows): "herzauben." was pasted with the period a window boundary gave
    it, the next windows read "herzauben zu können", and from then on the
    exact prefix test refused every partial and the finalize -- 36 of 54
    words reached the history and the overlay but never the document.
    """
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )
    pasted = ""
    for partial in (
        "eins zwei drei vier. fünf sechs",
        "eins zwei drei vier. fünf sechs",
        # Shorter than the text before it, so no overlap can carry the old
        # punctuation forward: the candidate is this text as it stands.
        "eins zwei drei Vier fünf",
        "eins zwei drei Vier fünf sechs sieben",
        "eins zwei drei Vier fünf sechs sieben",
    ):
        pasted += state.apply_partial_append_only(partial).insertion
    assert pasted == "eins zwei drei vier. fünf"

    insertion, _final = state.finalize_append_only(
        "Eins zwei drei vier fünf sechs sieben acht."
    )
    pasted += insertion

    assert pasted == "eins zwei drei vier. fünf sechs sieben acht."


def test_a_revised_word_still_freezes_live_insertion():
    """The negative control: a different word in the pasted region is a real
    revision, and joining past it re-pastes the dictation (86 words for 48,
    `docs/agents/streaming.md`)."""
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )
    state.apply_partial_append_only("eins zwei drei vier fünf sechs")
    state.apply_partial_append_only("eins zwei drei vier fünf sechs")
    assert state.committed_text == "eins zwei drei vier"

    assert (
        state.apply_partial_append_only(
            "eins zwo drei vier fünf sechs sieben"
        ).insertion
        == ""
    )
    insertion, _final = state.finalize_append_only(
        "eins zwo drei vier fünf sechs sieben"
    )
    assert insertion == ""


def _replay(partials: list[str], final: str) -> str:
    """What the document holds: every live insertion, then the finalize's."""
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )
    document = "".join(state.apply_partial_append_only(p).insertion for p in partials)
    insertion, _final = state.finalize_append_only(final)
    return document + insertion


def test_a_mark_the_model_attaches_one_chunk_late_reaches_the_document():
    """Nemotron appends a comma or period to the word before it with the next
    560 ms chunk. The overlap branch of the candidate kept the previous text,
    so "Tag" stayed without its period and the document lost the mark."""
    base = "Heute war ein langer Tag. Wir sind früh aufgestanden, haben gefrühstückt"
    partials = [
        "Heute war ein",
        "Heute war ein langer Tag",
        "Heute war ein langer Tag. Wir sind",
        "Heute war ein langer Tag. Wir sind früh aufgestanden",
        base,
        f"{base} und sind losgefahren",
    ]
    final = f"{base} und sind losgefahren."

    assert _replay(partials, final) == final


def test_a_formatted_turn_keeps_its_marks_for_words_not_yet_inserted():
    """AssemblyAI replaces a turn's text with its formatted version. The marks
    on words still waiting behind the guard reach the document; a mark on a
    word already inserted cannot (append-only)."""
    partials = [
        "hello there how",
        "Hello there, how are you",
        "Hello there, how are you doing",
        "Hello there, how are you doing",
    ]
    final = "Hello there, how are you doing today?"

    assert _replay(partials, final) == final


def test_stability_between_two_partials_stays_exact():
    """A word whose punctuation still changes between two partials is not
    settled. With the word test here, faster-whisper `small` committed words
    one partial earlier that its later windows revised (measured
    2026-11-24: 127 document word errors against history instead of 112)."""
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )
    state.apply_partial_append_only("eins zwei drei vier fünf.")
    state.apply_partial_append_only("eins zwei drei vier fünf sechs")

    assert state.committed_text == "eins zwei"


@pytest.mark.parametrize(
    ("pasted", "later"),
    [
        ("so", "so…"),
        ("Haus", "„Haus“"),
        ("Haus", "“Haus”"),
        ("house", '"house"'),
        ("Haus", "«Haus»"),
        ("Haus", "\u201aHaus\u2018"),
        ("house", "\u2018house\u2019"),
        ("Haus", "(Haus"),
        ("qué", "¿qué?"),
        ("hola", "¡hola!"),
    ],
)
def test_a_mark_at_a_word_edge_does_not_freeze_insertion(pasted, later):
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )
    for _ in range(2):
        state.apply_partial_append_only(f"eins {pasted} drei vier")
    assert state.committed_text == f"eins {pasted}"

    insertion, _final = state.finalize_append_only(f"eins {later} drei vier fünf")

    assert insertion == " drei vier fünf"


@pytest.mark.parametrize(
    ("pasted", "later"),
    [
        ("dont", "don't"),
        ("US", "U.S."),
        ("35", "3.5"),
        ("stateoftheart", "state-of-the-art"),
    ],
)
def test_a_mark_inside_a_word_is_still_a_different_word(pasted, later):
    state = StreamingTextState(
        stable_word_guard=STREAMING_STABLE_WORD_GUARD,
        revision_word_window=STREAMING_REVISION_WORD_WINDOW,
    )
    for _ in range(2):
        state.apply_partial_append_only(f"eins {pasted} drei vier")

    insertion, _final = state.finalize_append_only(f"eins {later} drei vier fünf")

    assert insertion == ""
