from __future__ import annotations

from dataclasses import dataclass

_NO_SPACE_BEFORE = {".", ",", ";", ":", "!", "?", ")", "]", "}"}


@dataclass(frozen=True, slots=True)
class StreamingTextAppend:
    insertion: str
    display_text: str


@dataclass(slots=True)
class StreamingTextState:
    stable_word_guard: int
    revision_word_window: int
    committed_text: str = ""
    live_text: str = ""
    last_partial_text: str = ""

    def reset(self) -> None:
        self.committed_text = ""
        self.live_text = ""
        self.last_partial_text = ""

    def apply_partial_append_only(self, partial_text: str) -> StreamingTextAppend:
        # Each partial contains the entire session. Keep only a prefix the
        # two provider hypotheses actually share, even when a phrase repeats.
        candidate_text = normalize_stream_text(partial_text)
        previous_partial = self.last_partial_text
        previous_committed = self.committed_text
        # Deliberately NOT joining a candidate that has lost the committed
        # prefix onto it. That does unfreeze insertion (once the prefix is
        # gone, compute_stream_locked_prefix can never advance again), but a
        # provider that revises a word inside the already-pasted region then
        # re-emits the whole dictation: measured at 86 pasted words for a
        # 48-word truth on an AssemblyAI turn revision, scaling with session
        # length. Pasting the transcript twice is worse than stopping early.
        next_committed = compute_stream_locked_prefix(
            previous_committed,
            previous_partial,
            candidate_text,
            stable_word_guard=self.stable_word_guard,
            revision_word_window=self.revision_word_window,
        )
        tail = append_only_stream_extension_tail(previous_committed, next_committed)
        insertion = stream_insertion_text(previous_committed, tail)
        self.last_partial_text = candidate_text
        self.committed_text = next_committed
        self.live_text = candidate_text
        return StreamingTextAppend(
            insertion=insertion,
            display_text=candidate_text,
        )

    def rollback_commit(self, previous_committed: str) -> None:
        """Undo a commit whose text never reached the target window.

        `apply_partial_append_only` marks text as committed the moment it is
        handed to the inserter. If that paste fails the text is *not* in the
        document, so the commit has to be taken back or the words are lost for
        good: the locked prefix would never offer them again.
        """
        self.committed_text = previous_committed

    def finalize_append_only(self, final_text: str) -> tuple[str, str]:
        normalized_final = normalize_stream_text(final_text)
        tail = append_only_stream_finalize_tail(
            self.committed_text,
            normalized_final,
            self.last_partial_text,
        )
        insertion = stream_insertion_text(self.committed_text, tail)
        self.live_text = stream_join_text(self.committed_text, tail)
        self.committed_text = self.live_text
        return insertion, normalized_final


def normalize_stream_text(text: str) -> str:
    tokens = str(text or "").strip().split()
    return " ".join(tokens).strip()


def stream_insertion_text(committed: str, tail: str) -> str:
    new_part = normalize_stream_text(tail)
    if not new_part:
        return ""
    if not normalize_stream_text(committed):
        return new_part
    if new_part[:1] in _NO_SPACE_BEFORE:
        return new_part
    return f" {new_part}"


def tail_prefix(whole: str, tail: str) -> str | None:
    """The words of ``whole`` in front of ``tail``, when ``tail`` ends it.

    Whitespace is folded on both sides: a streaming tail is inserted with a
    leading space the transcript does not carry. "" when the two are the
    same text; None when ``tail`` is not the end of ``whole`` at a word
    boundary -- "Wochenende" does not end with the tail " ende", while
    "hallo welt." ends with the punctuation tail ".".
    """
    folded_whole = normalize_stream_text(whole)
    folded_tail = normalize_stream_text(tail)
    if not folded_tail or not folded_whole.endswith(folded_tail):
        return None
    prefix = folded_whole[: len(folded_whole) - len(folded_tail)]
    if not prefix:
        return ""
    if prefix.endswith(" "):
        return prefix.rstrip()
    if folded_tail[0] in _NO_SPACE_BEFORE:
        return prefix
    return None


def retarget_tail(old_whole: str, new_whole: str, tail: str) -> str | None:
    """The tail an edit of ``old_whole`` into ``new_whole`` leaves to insert.

    For a transcript whose last part, ``tail``, never reached its window:
    the words in front of it are in the document and stay as they are, so
    an edit can only change what follows them. Returns the new tail, spaced
    like a streaming insertion behind those words; the whole edit, exactly
    as typed, when ``tail`` was the whole transcript; "" when the edit
    removed the tail; None when ``tail`` was not the end of ``old_whole`` or
    the edit changed the words already in the document.
    """
    prefix = tail_prefix(old_whole, tail)
    if prefix is None:
        return None
    if not prefix:
        return new_whole.strip()
    return tail_after_prefix(prefix, new_whole)


def edited_append_tail(
    prefix: str, old_whole: str, old_tail: str, new_whole: str
) -> str | None:
    """Follow an edit after the actual or unchanged displayed prefix.

    A provider may revise case or punctuation between a live paste and its
    final text. An edit of just the visible ending preserves that boundary.
    Require the same committed words, and never add revised punctuation
    from a different spelling behind the already pasted prefix.
    """
    tail = tail_after_prefix(prefix, new_whole)
    if tail is not None:
        return tail
    visible = tail_prefix(old_whole, old_tail)
    if not visible or visible == prefix:
        return None
    words = split_stream_words(prefix)
    shown = split_stream_words(visible)
    if len(words) != len(shown) or _same_words_prefix_len(words, shown) != len(words):
        return None
    edited = normalize_stream_text(new_whole)
    if edited == visible:
        return ""
    if not edited.startswith(visible + " "):
        return None
    return stream_insertion_text(prefix, edited[len(visible) :])


def tail_after_prefix(prefix: str, new_whole: str) -> str | None:
    """An edit's exact suffix after the words actually sent to the window."""
    folded_new = normalize_stream_text(new_whole)
    if folded_new == prefix:
        return ""
    if not folded_new.startswith(prefix):
        return None
    rest = folded_new[len(prefix) :]
    if not rest.startswith(" ") and rest[0] not in _NO_SPACE_BEFORE:
        return None
    return stream_insertion_text(prefix, rest)


def stream_join_text(committed: str, tail: str) -> str:
    base = normalize_stream_text(committed)
    insertion = stream_insertion_text(base, tail)
    combined = f"{base}{insertion}"
    return normalize_stream_text(combined)


def split_stream_words(text: str) -> list[str]:
    normalized = normalize_stream_text(text)
    if not normalized:
        return []
    return normalized.split(" ")


def common_prefix_len(left: list[str], right: list[str]) -> int:
    size = min(len(left), len(right))
    for idx in range(size):
        if left[idx].lower() != right[idx].lower():
            return idx
    return size


def compute_stream_locked_prefix(
    committed: str,
    previous_partial: str,
    current_partial: str,
    *,
    stable_word_guard: int,
    revision_word_window: int,
) -> str:
    committed_words = split_stream_words(committed)
    previous_words = split_stream_words(previous_partial)
    current_words = split_stream_words(current_partial)
    if not current_words or not previous_words:
        return normalize_stream_text(committed)

    # Stability stays exact: a word whose punctuation is still changing
    # between partials is not settled yet. Measured on the same clips, the
    # word test here committed words one partial earlier that later partials
    # then revised (the removed Whisper `small` streaming: 127 words of the
    # document wrong against its history, 112 with the exact test).
    stable_len = common_prefix_len(previous_words, current_words)
    guard = max(0, int(stable_word_guard))
    revision_window = max(0, int(revision_word_window))
    locked_len = max(0, stable_len - guard - revision_window)
    if locked_len <= len(committed_words):
        return normalize_stream_text(committed)

    candidate_words = current_words[:locked_len]
    if _same_words_prefix_len(committed_words, candidate_words) < len(committed_words):
        return normalize_stream_text(committed)
    # The committed words as they were pasted, then the candidate's: the
    # committed text stays exactly what the document holds.
    return " ".join(committed_words + candidate_words[len(committed_words) :]).strip()


def append_only_stream_extension_tail(committed: str, candidate: str) -> str:
    committed_words = split_stream_words(committed)
    candidate_words = split_stream_words(candidate)
    if not candidate_words:
        return ""
    if not committed_words:
        return " ".join(candidate_words).strip()
    prefix_len = _same_words_prefix_len(committed_words, candidate_words)
    if prefix_len < len(committed_words):
        return ""
    return " ".join(candidate_words[prefix_len:]).strip()


def _same_words_prefix_len(left: list[str], right: list[str]) -> int:
    """How many leading words of the two lists are the same words.

    "The same" ignores case and the marks `_stream_word_key` strips, so a
    word already pasted that a later partial or the final reads with other
    punctuation or casing ("herzauben." then "herzauben zu") does not count
    as a revision. With the exact test it froze live insertion for the rest
    of the session and the finalize inserted nothing, while the overlay and
    history showed the whole text (measured 2026-11-24: 36 of 54 words of a
    German clip never reached the document). A different word still ends
    the prefix: joining past a real revision re-pastes the dictation. Used
    for "is the pasted text still the start of this one", not for "has
    this word settled" (`compute_stream_locked_prefix` says why).
    """
    size = min(len(left), len(right))
    for idx in range(size):
        if not _stream_words_match(left[idx], right[idx]):
            return idx
    return size


def append_only_stream_finalize_tail(
    committed: str,
    final_text: str,
    last_partial_text: str,
) -> str:
    normalized_final = normalize_stream_text(final_text)
    if normalized_final:
        return append_only_stream_extension_tail(committed, normalized_final)
    return append_only_stream_extension_tail(committed, last_partial_text)


def _stream_words_match(left: str, right: str) -> bool:
    return _stream_word_key(left) == _stream_word_key(right)


# Marks that can stand at a word's edge without making it another word:
# sentence marks, the ellipsis, brackets, and the quotation marks German,
# English and French text use (escaped, since several look like a comma or
# an apostrophe). Stripped at both edges only, never inside a word, so
# "don't", "U.S." against "US", "3.5" and "state-of-the-art" still differ.
_WORD_EDGE_MARKS = (
    '.,;:!?\u2026)]}([{"\u201e\u201c\u201d\u00ab\u00bb\u201a\u2018\u2019\u00bf\u00a1'
)


def _stream_word_key(word: str) -> str:
    return word.strip().strip(_WORD_EDGE_MARKS).lower()
