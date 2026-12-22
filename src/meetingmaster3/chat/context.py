"""What one chat question sends, and what comes back (pure; R6, R34, ADR-0057).

:func:`plan_prompt` fits the meeting into the model's budget. The whole note is always sent.
The whole transcript is sent when it fits; otherwise the oldest chat turns are dropped first, and
if it still does not fit, the transcript parts that best match the question (and the previous
question) are sent in time order, ranked by shared words, with no dependency on the search index.
The :class:`Coverage` says what was read, so the answer can say so (never a silent cut).

:func:`clean_answer` removes hidden reasoning and drops cited times that are not in the
transcript (a model must not send the player to a moment it made up).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from meetingmaster3.chat import prompts
from meetingmaster3.chat.prompts import Facts
from meetingmaster3.errors import MM3Error
from meetingmaster3.llm.base import Message
from meetingmaster3.llm.budget import Turn, chunk_transcript, estimate_tokens
from meetingmaster3.templates.assembler import format_turns

E_CHAT_TOO_LONG = "E_CHAT_TOO_LONG"
PART_TOKENS = 1200
"""Size of one transcript part when only some of them fit."""
MIN_PARTS_TOKENS = 600
"""Below this much room for transcript parts, the last chat exchange is dropped too."""
STAMP_TOKENS = 4
"""What ``[mm:ss] `` adds to a line."""
TIME_TOLERANCE_S = 1
_STOPWORD_TEXT = """
a an and are as at be but by did do does for from had has have he her his how i if in
into is it its me my no not of on or our she so than that the their them then there
these they this those to was we were what when where which who whom why will with would
you your about also any can could just like more most much some such very yes yeah okay
ok right said say says think know get got going want meeting discussed discuss talk
talked tell
"""
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_THINK = re.compile(r"<(think|thinking|reasoning)>.*?(?:</\1>|\Z)", re.S | re.I)
_STAMP = re.compile(r"[ \t]?\[(?:(?P<h>\d{1,2}):)?(?P<m>\d{1,2}):(?P<s>[0-5]\d)\]")


@dataclass(frozen=True)
class MeetingText:
    """One meeting as read from the vault at the time of a question."""

    facts: Facts
    note: str
    """The note's body: no frontmatter, no section-marker comments."""
    turns: tuple[Turn, ...] | None
    """Speaker turns of the companion transcript; ``None`` when it is missing."""
    timed: bool = True
    times: frozenset[int] = frozenset()
    """Seconds (floored) at which a transcript segment starts: the times an answer may cite."""

    @property
    def has_transcript(self) -> bool:
        return self.turns is not None


@dataclass(frozen=True)
class ChatTurn:
    role: str
    """``user`` or ``assistant``."""
    text: str


@dataclass(frozen=True)
class Coverage:
    """What the model was given."""

    full: bool = True
    parts: int = 0
    total_parts: int = 0
    transcript_missing: bool = False
    history_dropped: int = 0
    """Earlier chat messages left out to make room."""

    def note(self, model: str) -> str | None:
        """The visible line under an answer, or ``None`` when the whole meeting was read."""
        if self.transcript_missing:
            return f"This meeting's transcript is missing, so {model} read the note alone."
        if self.full:
            return None
        if self.parts == 0:
            return (
                f"This meeting is too long for {model} to read in full; it read the note and "
                "none of the transcript."
            )
        what = "most relevant part" if self.parts == 1 else f"{self.parts} most relevant parts"
        return (
            f"This meeting is too long for {model} to read in full; it read the note and the "
            f"{what} of the transcript."
        )


@dataclass(frozen=True)
class Plan:
    system: str
    messages: tuple[Message, ...]
    coverage: Coverage

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.system) + sum(estimate_tokens(m.content) for m in self.messages)


def _cost(texts: Iterable[str]) -> int:
    return sum(estimate_tokens(t) for t in texts)


def _hours(turns: Sequence[Turn]) -> bool:
    return any((t.start or 0.0) >= 3600 for t in turns)


def _words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if len(w) > 2 and w not in _STOPWORDS]


def rank_parts(parts: Sequence[str], query: str) -> list[int]:
    """Indices of ``parts`` from best to worst match for ``query``: the sum, over the query's
    words that a part contains, of how rare that word is across the parts (idf). Ties, and parts
    that share no word, keep their time order."""
    terms = set(_words(query))
    bags = [set(_words(p)) for p in parts]
    df = Counter(t for bag in bags for t in terms & bag)
    n = len(parts)

    def score(i: int) -> float:
        return sum(math.log(1 + n / df[t]) for t in terms & bags[i])

    return sorted(range(n), key=lambda i: (-score(i), i))


def _messages(history: Sequence[ChatTurn], question: str) -> tuple[Message, ...]:
    out = [
        Message("assistant" if t.role == "assistant" else "user", t.text)
        for t in history
        if t.text.strip()
    ]
    out.append(Message("user", question))
    return tuple(out)


def plan_prompt(
    meeting: MeetingText,
    history: Sequence[ChatTurn],
    question: str,
    capacity: int,
    previous_question: str | None = None,
) -> Plan:
    """The system prompt and messages for one question, within ``capacity`` estimated tokens
    (the prompt only; the caller has already kept room for the answer)."""
    hist = list(history)
    turns = meeting.turns
    hours = _hours(turns) if turns else False
    full_text = format_turns(turns, hours=hours) if turns is not None else None

    def build(transcript: str | None, *, partial: bool = False, parts: int = 0) -> str:
        return prompts.system_prompt(
            meeting.facts,
            meeting.note,
            transcript,
            timed=meeting.timed,
            partial=partial,
            parts=parts,
        )

    system = build(full_text)
    dropped = 0
    # 1. The whole meeting, dropping the oldest chat turns (a question and its answer at a time)
    #    until it fits. The last exchange is kept for follow-ups.
    while estimate_tokens(system) + _cost([question, *(t.text for t in hist)]) > capacity:
        if len(hist) <= 2:
            break
        hist, dropped = hist[2:], dropped + 2
    if estimate_tokens(system) + _cost([question, *(t.text for t in hist)]) <= capacity:
        coverage = Coverage(transcript_missing=turns is None, history_dropped=dropped)
        return Plan(system, _messages(hist, question), coverage)

    if turns is None:  # the note alone is too long, even without chat history
        hist, dropped = [], dropped + len(hist)
        if estimate_tokens(system) + estimate_tokens(question) <= capacity:
            coverage = Coverage(transcript_missing=True, history_dropped=dropped)
            return Plan(system, _messages(hist, question), coverage)
        raise _too_long()

    # 2. Only some of the transcript: the parts that best match, in time order.
    head = build("", partial=True, parts=99)
    room = capacity - estimate_tokens(head) - _cost([question, *(t.text for t in hist)])
    if room < MIN_PARTS_TOKENS and hist:
        dropped += len(hist)
        hist = []
        room = capacity - estimate_tokens(head) - estimate_tokens(question)
    if room < 0:
        raise _too_long()
    chunks = chunk_transcript(
        turns, max_tokens=max(1, min(PART_TOKENS, room)), overlap_turns=0, per_turn=STAMP_TOKENS
    )
    texts = [format_turns(c.new_turns, hours=hours) for c in chunks]
    query = " ".join(q for q in (question, previous_question) if q)
    chosen: list[int] = []
    used = 0
    for i in rank_parts(texts, query):
        cost = estimate_tokens(texts[i]) + 2
        if used + cost > room:
            continue
        chosen.append(i)
        used += cost
    chosen.sort()
    system = build(
        prompts.join_parts([texts[i] for i in chosen]) if chosen else "(none of it fits)",
        partial=True,
        parts=len(chosen),
    )
    coverage = Coverage(
        full=False, parts=len(chosen), total_parts=len(texts), history_dropped=dropped
    )
    return Plan(system, _messages(hist, question), coverage)


def _too_long() -> MM3Error:
    return MM3Error(
        E_CHAT_TOO_LONG,
        "This meeting's note alone is too long for the model to read.",
        "Choose a default model with a larger context window in Settings → Language models.",
        status_code=422,
    )


# -- answers -------------------------------------------------------------------------------------


def stamp_seconds(m: re.Match[str]) -> int:
    return int(m["h"] or 0) * 3600 + int(m["m"]) * 60 + int(m["s"])


def note_times(note: str) -> frozenset[int]:
    return frozenset(stamp_seconds(m) for m in _STAMP.finditer(note))


def clean_answer(text: str, times: frozenset[int]) -> tuple[str, int]:
    """The answer without hidden reasoning, and without cited times that are not within a second
    of one in ``times``. Returns the text and how many times were dropped."""
    text = _THINK.sub("", text)
    dropped = 0

    def keep(m: re.Match[str]) -> str:
        nonlocal dropped
        seconds = stamp_seconds(m)
        if any(abs(seconds - t) <= TIME_TOLERANCE_S for t in times):
            return m.group(0)
        dropped += 1
        return ""

    text = _STAMP.sub(keep, text)
    if dropped:
        text = re.sub(r"\(\s*\)|\[\s*\]", "", text)
        text = re.sub(r"[ \t]+([,.;:!?)])", r"\1", text)
        text = re.sub(r"(?<=\S)[ \t]{2,}", " ", text)
    return text.strip(), dropped
