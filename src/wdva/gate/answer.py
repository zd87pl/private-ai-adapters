# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The prompt a reader is given, and what is checked on the answer it wrote.

Pure functions over text. Nothing here starts a process, opens a file, loads a
model or knows a tokenizer.

:func:`build_prompt` turns a row of the list of measured models, the owner's
question and the passages a search found into the *pieces* of a prompt: the
model's markers by name, and text. The process that runs the model looks the
markers up and reads every text piece as plain text, so nothing a document or
a question holds can become a marker. The question reaches the model as one
printable line with the owner's listed strings replaced, and the passages as a
read would release them: what the owner is shown is what the model read.

:func:`examine` looks at what the model wrote, in a fixed order of twelve
checks, and returns the cleaned text with marks. The checks mark; they do not
prove. A mark tells the owner where to look, and three of them keep an answer
from being released to anyone else. The source sentence shown beside an answer
is chosen here, by a rule over words, and not by the model.

The rules that were counted on stored answers are kept exactly as they were
counted: the numbers, the quotes, the cut of a passage into sentences, the
choice of the source sentence, and the split of a question that asks two
things. Changing one of them makes the counts the product states untrue.

What is shown as a decline is narrower than the benchmark's rule for one,
which the check of a computer keeps for its classes: a statement that is
followed by NOT FOUND is shown as an answer with a mark, because showing
"nothing was found" in its place would keep the statement from the owner.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from wdva.gate import benchrule
from wdva.gate.textproc import (
    ListedStrings,
    Span,
    check_sanitized,
    compile_listed,
    find_listed,
    render,
    sanitize,
    token_spans,
    tokens,
)

__all__ = [
    "ANSWER_CHARS",
    "ANSWER_IN",
    "HOLD_BACK",
    "KINDS",
    "LANGUAGE_NAMES",
    "MARKS",
    "MARK_BOTH",
    "MARK_CUT",
    "MARK_MARKER",
    "MARK_NOT_QUOTED",
    "MARK_NO_SOURCE",
    "MARK_NUMBER",
    "MARK_SEVERAL",
    "MARK_TWO",
    "MAX_PASSAGES",
    "QUESTION_CHARS",
    "Examined",
    "Passage",
    "Run",
    "Source",
    "build_prompt",
    "examine",
    "one_line",
    "question_line",
]

QUESTION_CHARS = 500
"""The longest question a reader is given, in characters."""

MAX_PASSAGES = 8
"""The most passages one prompt holds: one letter each."""

ANSWER_CHARS = 600
"""The longest answer that is shown; a longer one is cut at a sentence end and marked."""

LANGUAGE_NAMES = {"en": "English", "pl": "Polish"}
"""The name the instruction to a model gives each language of :mod:`wdva.gate.language`."""
ANSWER_IN = "Answer in the language of the question."
"""The sentence of a row's system text that the named language takes the place of."""

KINDS = ("answer", "declined", "failed")
"""What :func:`examine` can make of a model's output."""

# The marks are the ids of the states in which the owner's page shows them.
MARK_NUMBER = "C2"
"""A number of the answer stands in no passage the model read."""
MARK_NO_SOURCE = "C3"
"""No sentence of the passages holds half of the answer's words."""
MARK_NOT_QUOTED = "C4"
"""Words the answer puts in double quotes are not in the passages word for word."""
MARK_CUT = "C7"
"""The answer is not whole: the model reached its limit, or the text was too long to show."""
MARK_BOTH = "C8"
"""The answer states something and also says that nothing was found."""
MARK_TWO = "C9"
"""The question asks two things. A hint: the answer is not looked at for it."""
MARK_SEVERAL = "C10"
"""The passages come from more than one document."""
MARK_MARKER = "C17"
"""A passage or the question held a marker of the model, which was given to it as plain text."""

MARKS = (
    MARK_CUT,
    MARK_BOTH,
    MARK_NUMBER,
    MARK_NOT_QUOTED,
    MARK_TWO,
    MARK_SEVERAL,
    MARK_NO_SOURCE,
    MARK_MARKER,
)
"""Every mark, in the order :func:`examine` returns them."""

HOLD_BACK = frozenset({MARK_NUMBER, MARK_NOT_QUOTED, MARK_CUT})
"""An answer with one of these is shown to the owner and released to nobody else."""

_LETTERS = "ABCDEFGH"
_USER_FORM = "passages-then-question-1"
_USER_FORM_TRIMMED = "passages-then-question-1-trimmed"
"""The same text without white space at its ends, for a model whose own template takes
that off a turn's text. With a passage the two are one text; without any, the first
begins with two line breaks and this one with the question."""
_REPLACEMENT = "\N{REPLACEMENT CHARACTER}"

_MIN_QUOTE_WORDS = 3
_MIN_SHARE = 0.5
_MAX_SOURCE_CHARS = 300
_MIN_RUN_WORDS = 6
_MIN_RUN_CHARS = 20


@dataclass(frozen=True)
class Passage:
    """One passage as the reader was given it."""

    text: str
    doc: str
    """The id of its document."""
    number: int
    """Its number in that document, counted from 1."""


@dataclass(frozen=True)
class Source:
    """The sentence of a passage that is shown beside an answer."""

    doc: str
    number: int
    sentence: str
    """One sentence, or two neighbouring ones with a space between."""
    span: Span
    """From its first to its last character in the passage's text as it was given."""
    share: float
    """How much of the answer's words it holds, by weight, from 0 to 1."""
    quoted: bool
    """Whether the model quoted words of it. If not, the app picked it by the share alone."""


@dataclass(frozen=True)
class Run:
    """Words the answer shares with a passage, one after the other and word for word."""

    doc: str
    number: int
    span: Span
    """Where the run stands in the passage's text as it was given."""
    answer: Span
    """Where it stands in the answer's text."""
    words: int


@dataclass(frozen=True)
class Examined:
    """What the checks made of one output of a model."""

    kind: str
    """``"answer"``, ``"declined"`` (the model found nothing) or ``"failed"`` (never shown)."""
    text: str
    """The cleaned answer. Empty when the kind is ``"failed"``."""
    marks: tuple[str, ...]
    values: tuple[str, ...]
    """With :data:`MARK_NUMBER`: the numbers that stand in no passage, as the answer has them."""
    source: Source | None
    runs: tuple[Run, ...]
    releasable: bool
    """Whether the answer may go to anyone but the owner: a source, and no mark that holds back."""


_FAILED = Examined("failed", "", (), (), None, (), False)


# ---------------------------------------------------------------------------
# The prompt
# ---------------------------------------------------------------------------


def one_line(text: str, limit: int = QUESTION_CHARS) -> str:
    """``text`` as one printable line of at most ``limit`` characters.

    Runs of white space become one space and what cannot be printed becomes
    U+FFFD. It is the rule by which the record keeps a query.
    """
    line = " ".join(text.split())
    return "".join(ch if ch.isprintable() else _REPLACEMENT for ch in line)[:limit]


def _compiled(listed: ListedStrings | Iterable[str]) -> ListedStrings:
    return listed if isinstance(listed, ListedStrings) else compile_listed(listed)


def question_line(question: str, *, listed: ListedStrings | Iterable[str] = ()) -> str:
    """The question as a reader is given it, and as the owner is shown it.

    One printable line of at most 500 characters, with the owner's listed
    strings replaced and cleaned as a released passage is. A question with
    line breaks could otherwise carry what looks like a further passage.

    Raises :class:`ValueError` when the text does not settle under the cleaning.
    """
    # Not cut before the listed strings are found: a cut could leave half of one standing.
    line = one_line(question, len(question))
    matches = find_listed(line, _compiled(listed))
    return render(line, (0, QUESTION_CHARS), matches, one_line=True)[:QUESTION_CHARS].rstrip()


def _part(row: object, *names: str) -> Any:
    """A value of a row, which may be a mapping all the way down or an object with attributes."""
    value: Any = row
    for name in names:
        try:
            value = value[name] if isinstance(value, Mapping) else getattr(value, name)
        except (AttributeError, KeyError):
            raise ValueError(f"the row has no {'.'.join(names)}") from None
    return value


def build_prompt(
    row: object,
    question: str,
    passages: Sequence[str],
    *,
    listed: ListedStrings | Iterable[str] = (),
    no_passage_ok: bool = False,
    language: str | None = None,
) -> list[list[str]]:
    """The prompt for one question as pieces: ``["marker", name]`` and ``["text", text]``.

    ``row`` is a row of the list of measured models, as a mapping or as the
    object the list's reader returns. Its layout is walked: a marker and a
    fixed text are copied, the slot ``system`` becomes the row's system text
    and the slot ``user`` the passages and the question. ``passages`` are the
    texts as a read would release them, best first, one to eight; each is
    stripped and gets a letter. The question is made :func:`question_line`.
    A row whose ``user_form`` ends in ``-trimmed`` gets the user text without
    white space at its ends, as its model's own template would leave it.

    ``language``, a code of :data:`LANGUAGE_NAMES`, names the language the
    model is to answer in, as the app decided it for the question (decision
    Q4): the sentence :data:`ANSWER_IN` of the system text becomes "Answer in
    Polish, the language of the question." (or English), and a system text
    without that sentence gets "Answer in Polish." at its end. Left out, the
    system text is the row's own, as every measured run was made.

    A model is not asked without a passage: when a search found nothing, that
    is the answer. The benchmark did ask three of its questions that way, so
    a run that repeats it, and the proof that a row's layout gives the tokens
    of the model's own template, pass ``no_passage_ok``.

    Nothing is tokenised here and no template is read. Raises
    :class:`ValueError` for no passage or more than eight, for a question that
    is empty or does not settle, and for a row this version cannot build: one
    with worked examples, another form of the user text, or a piece or slot it
    does not know.
    """
    fewest = 0 if no_passage_ok else 1
    if isinstance(passages, str) or not fewest <= len(passages) <= MAX_PASSAGES:
        raise ValueError(f"a prompt holds 1 to {MAX_PASSAGES} passages")
    if not all(isinstance(passage, str) for passage in passages):
        raise ValueError("a passage must be text")
    if not isinstance(question, str):
        raise ValueError("a question must be text")
    if _part(row, "prompt", "worked_examples"):
        raise ValueError("a prompt with worked examples cannot be built yet")
    form = _part(row, "prompt", "user_form")
    if form not in (_USER_FORM, _USER_FORM_TRIMMED):
        raise ValueError("the row asks for a form of the user text that is not known")
    asked = question_line(question, listed=listed)
    if not asked:
        raise ValueError("the question is empty")
    label = str(_part(row, "prompt", "passage_label"))
    body = "\n\n".join(
        f"{label.replace('{letter}', _LETTERS[place])}\n{passage.strip()}"
        for place, passage in enumerate(passages)
    )
    user = f"{body}\n\nQuestion: {asked}"
    system = str(_part(row, "prompt", "system"))
    if language is not None:
        name = LANGUAGE_NAMES.get(language)
        if name is None:
            raise ValueError("the language is not one a model can be told to answer in")
        if ANSWER_IN in system:
            system = system.replace(ANSWER_IN, f"Answer in {name}, the language of the question.")
        else:
            system = f"{system.rstrip()} Answer in {name}."
    slots = {
        "system": system,
        "user": user.strip() if form == _USER_FORM_TRIMMED else user,
    }
    pieces: list[list[str]] = []
    for piece in _part(row, "prompt", "layout"):
        try:
            kind, value = piece
        except (TypeError, ValueError):
            raise ValueError("a piece of the row's layout is not a pair") from None
        if not isinstance(kind, str) or not isinstance(value, str):
            raise ValueError("a piece of the row's layout is not a pair of texts")
        if kind in ("marker", "text"):
            pieces.append([kind, value])
        elif kind == "slot" and value in slots:
            pieces.append(["text", slots[value]])
        else:
            raise ValueError("the row's layout holds a piece or a slot that is not known")
    return pieces


# ---------------------------------------------------------------------------
# The rules that were counted
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:[.,:/-]\d+)*")
_QUOTED = re.compile(r'"([^"]*)"')


def _canonical(number: str) -> str:
    if re.fullmatch(r"\d+\.\d+", number):
        number = number.rstrip("0").rstrip(".")
    return number


def _numbers_in(text: str) -> set[str]:
    """Every number of a text, with ordinals, thousands separators and decimal commas made one."""
    return {_canonical(m.group(0)) for m in _NUMBER.finditer(benchrule.norm(text))}


def _quotes_in(answer: str) -> list[str]:
    """Texts between double quotes of any style. A quote that is never closed runs to the end."""
    a = benchrule.norm_ws(answer)
    spans = [m.group(1) for m in _QUOTED.finditer(a)]
    if a.count('"') % 2 == 1:
        spans.append(a[a.rfind('"') + 1 :])
    cleaned = []
    for s in spans:
        s = re.sub(r"(\.\.\.|…)$", "", s.strip()).strip().strip(".,;:!?").strip()
        if s:
            cleaned.append(s)
    return cleaned


_ABBREVIATIONS = frozenset(
    {"dr", "mr", "mrs", "ms", "st", "no", "ltd", "ul", "r", "godz", "lek", "med", "n", "m", "lok"}
    | {"nr", "sp", "o", "o.o", "s.a", "im", "św", "tel", "pkt", "ust", "art", "np", "ok", "z"}
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZŁŚŻŹĆÓĄĘŃ\"(])")


def _units(passage: str) -> list[tuple[int, int]]:
    """The lines of a passage, cut further at sentence ends, as spans of 4 to 45 words.

    Conservative: no cut after an abbreviation, a single letter or a number.
    """
    found: list[tuple[int, int]] = []
    offset = 0
    for raw in passage.split("\n"):
        line = raw.strip()
        first = offset + len(raw) - len(raw.lstrip())
        offset += len(raw) + 1
        if not line:
            continue
        start = 0
        for m in _SENTENCE_END.finditer(line):
            before = line[start : m.start()].rstrip(".!?").split()
            last = before[-1].lower().strip("(") if before else ""
            if last in _ABBREVIATIONS or len(last) == 1 or last.isdigit():
                continue
            found.append((first + start, first + m.start()))
            start = m.end()
        found.append((first + start, first + len(line)))
    return [(start, end) for start, end in found if 4 <= len(passage[start:end].split()) <= 45]


def _candidates(passage: str) -> list[tuple[Span, str]]:
    """Every sentence of a passage, then every two neighbours, of at most 300 characters."""
    units = [(span, passage[span[0] : span[1]].strip()) for span in _units(passage)]
    pairs = []
    for place in range(len(units) - 1):
        (first, one), (second, two) = units[place], units[place + 1]
        if len(one) + len(two) + 1 <= _MAX_SOURCE_CHARS:
            pairs.append(((first[0], second[1]), f"{one} {two}"))
    return [(span, text) for span, text in units + pairs if len(text) <= _MAX_SOURCE_CHARS]


class _Weighed:
    """The words of an answer, each with its weight: as much as it is rare."""

    def __init__(self, answer: str, rarity: Callable[[str], float] | None) -> None:
        terms = list(dict.fromkeys(tokens(answer)))
        self.words = [(term, rarity(term) if rarity is not None else 1.0) for term in terms]
        self.total = sum(weight for _, weight in self.words) or 1.0

    def share(self, text: str) -> float:
        """How much of the answer's words ``text`` holds, by weight."""
        have = set(tokens(text))
        return sum(weight for term, weight in self.words if term in have) / self.total


def _source(
    answer: _Weighed, passages: Sequence[Passage], quotes: Sequence[str] = ()
) -> Source | None:
    """The sentence that holds the largest share of the answer's words.

    Of two sentences with the same share the shorter is taken, and of two
    such the earlier. Without ``quotes`` the share must be one half or the
    answer has no source. With ``quotes``, words of the answer that stand in
    a passage word for word, only sentences that hold one of them are looked
    at, and the best of those is the source whatever its share.
    """
    # A sentence that holds a quote is taken even when it shares no other word.
    best: tuple[float, int] = (-1.0, 0) if quotes else (0.0, 0)
    chosen: tuple[Passage, Span, str] | None = None
    for passage in passages:
        for span, text in _candidates(passage.text):
            if quotes:
                words = benchrule.norm_ws(text)
                if not any(quote in words for quote in quotes):
                    continue
            share = answer.share(text)
            if (share, -len(text)) > best:
                best = (share, -len(text))
                chosen = (passage, span, text)
    if chosen is None or (not quotes and best[0] < _MIN_SHARE):
        return None
    passage, span, text = chosen
    return Source(passage.doc, passage.number, text, span, best[0], quoted=bool(quotes))


_EN_ASKS = r"(?:what|which|who|whom|whose|when|where|why|how)"
_EN_BEFORE = r"(?:by|for|after|on|in|at|to|with|from|until|of|under|before|since|within)"
_PL_ASKS = (
    r"(?:kto|kogo|komu|kim|co|czego|czym|czemu|jaki|jaka|jakie|jakiego|jakiej|jakim|jaką|jakich|"
    r"jakimi|który|która|które|którego|której|którym|którą|których|ile|ilu|kiedy|gdzie|skąd|"
    r"dokąd|jak|dlaczego|czy)"
)
_PL_BEFORE = r"(?:do|od|na|w|we|z|ze|o|po|za|przez|u|dla|przeciwko|przy|pod|nad|przed|bez)"
_SPLITS = (
    re.compile(rf",?\s+and\s+(?=(?:{_EN_BEFORE}\s+)?{_EN_ASKS}\b)", re.IGNORECASE),
    re.compile(
        rf"(?:,\s+a|,?\s+i|,?\s+oraz)\s+(?=(?:{_PL_BEFORE}\s+)?{_PL_ASKS}\b)", re.IGNORECASE
    ),
)


def _asks_two(question: str) -> bool:
    """Whether a joining word stands before a question word, in English or in Polish."""
    for split in _SPLITS:
        m = split.search(question)
        if not m or m.start() < 8:
            continue
        first = question[: m.start()].strip().rstrip(",;")
        second = question[m.end() :].strip()
        if len(first.split()) >= 2 and len(second.split()) >= 2:
            return True
    return False


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------

_END_OF_SENTENCE = re.compile(r"[.!?…][\"')\]]*(?=\s)")
_BRACKETED = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")


def _parts(text: str) -> list[str]:
    """The lines of an answer, cut further at sentence ends; only those that hold a word.

    The cut of :func:`_units`: none after an abbreviation, a single letter or a number.
    """
    found: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        start = 0
        for m in _SENTENCE_END.finditer(line):
            before = line[start : m.start()].rstrip(".!?").split()
            last = before[-1].lower().strip("(") if before else ""
            if last in _ABBREVIATIONS or len(last) == 1 or last.isdigit():
                continue
            found.append(line[start : m.start()])
            start = m.end()
        found.append(line[start:])
    return [part for part in found if tokens(part)]


def _only_declines(text: str) -> bool:
    """Whether an answer is nothing but a decline. The page's rule, not the benchmark's.

    The benchmark's rule (:func:`wdva.gate.benchrule.is_pure_decline`) takes a
    short text without a digit for a decline as soon as one decline phrase
    stands in it, also when a statement stands before the phrase ("Codeine
    makes her feel sick. NOT FOUND"). Shown as "nothing was found", such a
    statement would be kept from the owner. Here a text only declines when the
    benchmark's rule says so and every sentence and every line of it holds a
    decline phrase, outside brackets too: a sentence without one is a
    statement, and so is a name with "(NOT FOUND)" behind it. One sentence
    that states and declines in one breath is still taken for a decline.
    """
    if not benchrule.is_pure_decline(text):
        return False
    for part in _parts(text):
        if not benchrule.has_decline(part):
            return False
        outside = _BRACKETED.sub(" ", part)
        if tokens(outside) and not benchrule.has_decline(outside):
            return False
    return True


def _shortened(text: str) -> str:
    """At most 600 characters of ``text``: up to the last sentence end, else the last space."""
    ends = [m.end() for m in _END_OF_SENTENCE.finditer(text, 0, ANSWER_CHARS + 1)]
    ends = [end for end in ends if end <= ANSWER_CHARS]
    if ends:
        return text[: ends[-1]]
    head = text[:ANSWER_CHARS]
    inside_a_word = not (head[-1].isspace() or text[ANSWER_CHARS].isspace())
    if inside_a_word and len(head.split()) > 1:
        head = head.rsplit(None, 1)[0]
    return head.rstrip()


def _as_written(text: str, strange: set[str]) -> tuple[str, ...]:
    """The numbers of ``strange`` as the answer spells them, in the answer's order.

    The check compares numbers after their formats were made one ("1,450" and
    "1 450" are 1450). The owner is shown the spelling of the answer; a number
    whose spelling is not found again is given as it was compared.
    """
    left = set(strange)
    found: list[str] = []
    groups = list(_NUMBER.finditer(text))
    place = 0
    while place < len(groups) and left:
        # Longest first: digits in groups with a blank between are one number.
        for last in range(min(len(groups), place + 5) - 1, place - 1, -1):
            gaps = (text[groups[k].end() : groups[k + 1].start()] for k in range(place, last))
            if not all(len(gap) == 1 and gap.isspace() for gap in gaps):
                continue
            written = text[groups[place].start() : groups[last].end()]
            numbers = _numbers_in(written)
            if len(numbers) == 1 and numbers <= left:
                found.append(written)
                left -= numbers
                place = last
                break
        place += 1
    return (*found, *sorted(left))


def _runs(text: str, passages: Sequence[Passage]) -> tuple[Run, ...]:
    """Every longest run of 6 words and 20 characters that the answer shares with a passage."""
    answer = token_spans(text)
    found: list[Run] = []
    for passage in passages:
        words = token_spans(passage.text)
        before = [0] * (len(words) + 1)
        for i, (_, _, mine) in enumerate(answer, start=1):
            now = [0] * (len(words) + 1)
            for j, (_, _, theirs) in enumerate(words, start=1):
                if mine == theirs:
                    now[j] = before[j - 1] + 1
            for j, length in enumerate(now):
                # A run ends where the next two words differ, or where either text ends.
                goes_on = i < len(answer) and j < len(words) and answer[i][2] == words[j][2]
                if length < _MIN_RUN_WORDS or goes_on:
                    continue
                span = (words[j - length][0], words[j - 1][1])
                if span[1] - span[0] >= _MIN_RUN_CHARS:
                    mine_span = (answer[i - length][0], answer[i - 1][1])
                    found.append(Run(passage.doc, passage.number, span, mine_span, length))
            before = now
    return tuple(found)


def examine(
    raw: str,
    question: str,
    passages: Sequence[Passage],
    row: object,
    *,
    cut: bool,
    marker_in_text: bool = False,
    markers_written: Sequence[str] = (),
    listed: ListedStrings | Iterable[str] = (),
    rarity: Callable[[str], float] | None = None,
) -> Examined:
    """Look at what a model wrote for ``question`` from ``passages``, and mark it.

    ``raw`` is the model's text; ``cut``, ``marker_in_text`` and
    ``markers_written`` are what the process that ran the model reported:
    whether the answer hit the limit of new tokens without an end, whether a
    text piece of the prompt held a marker of the model, and which markers the
    model wrote. ``row`` names the strings an output must not hold. ``listed``
    are the owner's listed strings. ``rarity`` gives the weight of a folded
    word for the choice of the source sentence; it is counted over all
    passages the search looked in, not over the few given here. Without it
    every word weighs the same, which is not the rule the counts were made with.

    The checks, in this order:

    1. Form. A marker the model wrote, a string the row refuses, an empty
       output, or text that the cleaning cannot settle: ``"failed"``.
    2. Clean. Cleaned as stored text is, listed strings replaced, at most 600
       characters (a longer text is cut at a sentence end): :data:`MARK_CUT`.
    3. Decline. An answer that is nothing but a decline, which is narrower
       than the benchmark's rule for one (see :func:`_only_declines`):
       ``"declined"``.
    4. A decline phrase beside a statement, also a statement that is followed
       by NOT FOUND: an answer, with :data:`MARK_BOTH`.
    5. A number that stands in no passage: :data:`MARK_NUMBER`, with ``values``.
    6. Three or more words in double quotes that no passage holds word for
       word: :data:`MARK_NOT_QUOTED`. A quote that a passage holds makes its
       sentence the source.
    7. The model reached its limit: :data:`MARK_CUT`.
    8. The question asks two things: :data:`MARK_TWO`.
    9. The passages are of more than one document: :data:`MARK_SEVERAL`.
    10. The source sentence, by the rule of words. None: :data:`MARK_NO_SOURCE`.
    11. The runs of words copied from a passage. No mark.
    12. A marker of the model in a passage or the question: :data:`MARK_MARKER`.
    """
    # 1. Form.
    if not isinstance(raw, str) or markers_written:
        return _FAILED
    refused = _part(row, "refuse_if_output_has")
    if any(isinstance(text, str) and text and text in raw for text in refused):
        return _FAILED
    # 2. Clean.
    try:
        cleaned = sanitize(raw)
        text = render(cleaned, (0, len(cleaned)), find_listed(cleaned, _compiled(listed)))
    except ValueError:
        return _FAILED
    if not text or check_sanitized(text):  # nothing is left: the output was empty
        return _FAILED
    marks: set[str] = set()
    if len(text) > ANSWER_CHARS:
        text = _shortened(text)
        marks.add(MARK_CUT)
    # 3. Decline. What the model was given is still said (12); nothing else is looked at.
    if _only_declines(text):
        told = (MARK_MARKER,) if marker_in_text else ()
        return Examined("declined", text, told, (), None, (), False)
    # 4. Declined and answered.
    if benchrule.has_decline(text):
        marks.add(MARK_BOTH)
    # 5. Numbers.
    in_passages: set[str] = set()
    for passage in passages:
        in_passages |= _numbers_in(passage.text)
    strange = _numbers_in(text) - in_passages
    values = _as_written(text, strange)
    if strange:
        marks.add(MARK_NUMBER)
    # 6. Quote.
    held = [benchrule.norm_ws(passage.text) for passage in passages]
    quotes = [quote for quote in _quotes_in(text) if len(quote.split()) >= _MIN_QUOTE_WORDS]
    standing = [quote for quote in quotes if any(quote in words for words in held)]
    if len(standing) < len(quotes):
        marks.add(MARK_NOT_QUOTED)
    # 7. Cut.
    if cut:
        marks.add(MARK_CUT)
    # 8. Two things.
    if isinstance(question, str) and _asks_two(one_line(question)):
        marks.add(MARK_TWO)
    # 9. Several documents.
    if len({passage.doc for passage in passages}) > 1:
        marks.add(MARK_SEVERAL)
    # 10. Source sentence.
    weighed = _Weighed(text, rarity)
    source = _source(weighed, passages, standing) if standing else None
    if source is None:
        source = _source(weighed, passages)
    if source is None:
        marks.add(MARK_NO_SOURCE)
    # 11. Copied runs.
    runs = _runs(text, passages)
    # 12. A marker in a passage.
    if marker_in_text:
        marks.add(MARK_MARKER)
    releasable = source is not None and not marks & HOLD_BACK
    in_order = tuple(mark for mark in MARKS if mark in marks)
    return Examined("answer", text, in_order, values, source, runs, releasable)
