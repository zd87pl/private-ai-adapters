# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The language of a question: English or Polish, by a small rule of words.

A pure function over text. No model is asked and nothing is downloaded: the
rule counts the words of a text that only Polish writes (a word with one of
the letters ą ć ę ł ń ó ś ź ż, or one of a short list of Polish function
words) against the words of a short list of English function words. Words
that both languages write the same ("a", "i", "to", "on", "do", "no", "we",
"ten", "kim", "mi", "po") count for neither; "by", far more often English than
Polish, counts as English, and so do "in" and "at".

A question the rule cannot decide (as many words of one side as of the
other, or no word at all) takes the language that most of the passages its
search found are in, each passage decided by the same rule. When the
passages cannot decide it either, the question is taken for English.

The language decides which reader of the list answers the question and the
language the reader is told to answer in.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

__all__ = [
    "ENGLISH",
    "LANGUAGES",
    "POLISH",
    "POLISH_LETTERS",
    "language_of",
    "question_language",
]

ENGLISH = "en"
POLISH = "pl"
LANGUAGES = (ENGLISH, POLISH)
"""The codes the rule returns; the same codes as the list's ``languages``."""

POLISH_LETTERS = frozenset("ąćęłńóśźż")
"""The letters that Polish writes and English does not."""

_WORD = re.compile(r"[^\W\d_]+")


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_POLISH_WORDS = _words(
    """
    albo aby bez być był była było były będzie będą chce czego czy czym
    dla dlaczego dnia gdy gdzie ich ile ilu jak jaka jaki jakie jakiego jakiej jakim
    jakimi jaką jego jej jest jeśli jeżeli już kiedy kogo komu kto która które
    którego której którym którymi który którą lub mają mam mnie mogę może można
    moja moje mój musi na nad nie niż od oraz przed przez przy przeciwko się
    są tak te tego tej też trzeba tym w według z za ze zostanie został
    została zostało że żeby
    """
)
"""Polish function words. None is a word that English writes.

Short Polish words that English also writes, in short questions above all
("ten", "kim", "mi", "ma", "po", "pod", "co", "ale", "ta", "u": "ten days",
"Kim Lee", "in mi"), are left out: they count for neither language.
"""

_ENGLISH_WORDS = _words(
    """
    about after against all am an and any are as at be been before being but by can
    could did does done for from had has have he her hers him his how if in into is it
    its me must my not of off or our out should she so than that the their them then
    there these they this those under until upon was were what when where which
    while who whom whose why will with within would you your
    """
)
"""English function words. None is a word that Polish writes."""


def _counts(text: str) -> tuple[int, int]:
    """The words of ``text`` that only Polish writes, and those that only English writes.

    The text is composed first (NFC): a text pasted from some PDFs or from macOS
    can write "ś" as "s" and a combining mark, which would split the word there
    and lose its Polish letter.
    """
    polish = english = 0
    for word in _WORD.findall(unicodedata.normalize("NFC", text).lower()):
        if word in _POLISH_WORDS or not POLISH_LETTERS.isdisjoint(word):
            polish += 1
        elif word in _ENGLISH_WORDS:
            english += 1
    return polish, english


def language_of(text: str) -> str | None:
    """``"pl"`` or ``"en"``: the side with more of its words in ``text``. ``None``: neither."""
    polish, english = _counts(text)
    if polish > english:
        return POLISH
    if english > polish:
        return ENGLISH
    return None


def question_language(question: str, passages: Iterable[str] = ()) -> str:
    """The language of ``question``: by its words, else by most of ``passages``, else English.

    ``passages`` are the texts the search found for the question. Each that the
    rule decides counts once; the language with more of them wins, and a tie is
    not a decision.
    """
    decided = language_of(question)
    if decided is not None:
        return decided
    votes = {ENGLISH: 0, POLISH: 0}
    for passage in passages:
        found = language_of(passage)
        if found is not None:
            votes[found] += 1
    if votes[POLISH] > votes[ENGLISH]:
        return POLISH
    return ENGLISH
