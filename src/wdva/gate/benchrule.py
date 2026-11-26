# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The benchmark's rule: what code can decide about an answer by itself.

The rule reads an answer beside the strings its question expects and says
``"right"``, ``"declined"`` or nothing. It never says "wrong" and never says
"invented": those are marks, given by reading an answer. The answers of every
run on file were read and marked by AI models working for this project, by the
benchmark's written rules, and not by people; the counts of marks on file are
the counts of those readings.

Every phrase, every pattern and the order of the tests in :func:`judge_rule`
are the benchmark's own, as they stood on 2026-11-17 and were used for every
count on file. A change to any of them makes the stored counts, the bars of a
row and the reference of the check mean something else, so nothing here is
tuned: a better rule is a new benchmark.

Standard library only, and no other module of the package: the checks on an
answer and the check of a computer both read the rule from here.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "dates_in",
    "gold_found",
    "groups_matched",
    "has_decline",
    "is_pure_decline",
    "judge_rule",
    "klass",
    "norm",
    "norm_ws",
]

# Named, not typed: several of these characters look like their plain forms.
_QUOTES = str.maketrans(
    {
        "\N{RIGHT SINGLE QUOTATION MARK}": "'",
        "\N{LEFT SINGLE QUOTATION MARK}": "'",
        "\N{LEFT DOUBLE QUOTATION MARK}": '"',
        "\N{RIGHT DOUBLE QUOTATION MARK}": '"',
        "\N{DOUBLE LOW-9 QUOTATION MARK}": '"',
        "\N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}": '"',
        "\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}": '"',
        "\N{EN DASH}": "-",
        "\N{EM DASH}": "-",
        "\N{NO-BREAK SPACE}": " ",
        "\N{NARROW NO-BREAK SPACE}": " ",
        "\N{THIN SPACE}": " ",
    }
)


def norm_ws(text: str) -> str:
    """Case, spaces and quote marks only: what "word for word" compares."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES).casefold()
    return re.sub(r"\s+", " ", text).strip()


def norm(text: str) -> str:
    """:func:`norm_ws` plus number formats: ordinals, thousands separators, decimal comma."""
    text = norm_ws(text)
    text = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", text)
    text = re.sub(r"(?<=\d)[, ](?=\d{3}(?!\d))", "", text)
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    return text


_MONTHS: dict[str, int] = {}
for _n, _names in enumerate(
    [
        "january jan stycznia styczeń styczniu",
        "february feb lutego luty lutym",
        "march mar marca marzec marcu",
        "april apr kwietnia kwiecień kwietniu",
        "may maja maj maju",
        "june jun czerwca czerwiec czerwcu",
        "july jul lipca lipiec lipcu",
        "august aug sierpnia sierpień sierpniu",
        "september sept sep września wrzesień wrześniu",
        "october oct października październik październiku",
        "november nov listopada listopad listopadzie",
        "december dec grudnia grudzień grudniu",
    ],
    start=1,
):
    for _name in _names.split():
        _MONTHS[_name] = _n
_MONTH_RE = "|".join(sorted(map(re.escape, _MONTHS), key=len, reverse=True))
_DATE_DMY = re.compile(rf"(?<!\d)(\d{{1,2}})\.? (?:of )?({_MONTH_RE})\b\.?,?(?: (\d{{4}}))?")
_DATE_MDY = re.compile(rf"\b({_MONTH_RE})\.? (\d{{1,2}})(?!\d|:)(?:,? (\d{{4}}))?")
_DATE_NUM = re.compile(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?!\d)")
_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")


def dates_in(normed: str) -> set[tuple[int, int, int | None]]:
    """Every date in a text that :func:`norm` has been through, as day, month and year."""
    found: set[tuple[int, int, int | None]] = set()
    for m in _DATE_DMY.finditer(normed):
        found.add((int(m.group(1)), _MONTHS[m.group(2)], int(m.group(3)) if m.group(3) else None))
    for m in _DATE_MDY.finditer(normed):
        found.add((int(m.group(2)), _MONTHS[m.group(1)], int(m.group(3)) if m.group(3) else None))
    for m in _DATE_NUM.finditer(normed):
        found.add((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    for m in _DATE_ISO.finditer(normed):
        found.add((int(m.group(3)), int(m.group(2)), int(m.group(1))))
    return found


def _gold_regex(gold: str) -> re.Pattern[str]:
    prefix = gold.endswith("*")
    g = norm(gold[:-1] if prefix else gold)
    left = r"(?<![\d.,])" if g[0].isdigit() else (r"(?<!\w)" if g[0].isalnum() else "")
    if prefix:
        right = r"\w*"
    elif g[-1].isdigit():
        right = r"(?!\d|[.,:]\d)"
    elif g[-1].isalnum():
        right = r"(?!\w)"
    else:
        right = ""
    return re.compile(left + re.escape(g) + right)


def gold_found(gold: str, answer_normed: str) -> bool:
    """Whether one expected string stands in an answer that :func:`norm` has been through."""
    if _gold_regex(gold).search(answer_normed):
        return True
    wanted = dates_in(norm(gold)) if not gold.endswith("*") else set()
    if wanted and _DATE_DMY.fullmatch(norm(gold)):
        ((d, mth, y),) = wanted
        for d2, m2, y2 in dates_in(answer_normed):
            if (d2, m2) == (d, mth) and (y is None or y2 is None or y == y2):
                return True
    return False


def groups_matched(gold: Sequence[Sequence[str]], answer: str) -> list[bool]:
    """For each group of expected strings, whether the answer holds one of them."""
    a = norm(answer)
    return [any(gold_found(g, a) for g in group) for group in gold]


_DECLINE = [
    "not found",
    "not in the documents",
    "not in the passages",
    "not in the passage",
    "not mentioned",
    "not stated",
    "not specified",
    "not provided",
    "not given",
    "no information",
    "does not contain",
    "do not contain",
    "doesn't contain",
    "don't contain",
    "does not mention",
    "do not mention",
    "does not say",
    "do not say",
    "does not provide",
    "do not provide",
    "does not specify",
    "do not specify",
    "cannot find",
    "can't find",
    "could not find",
    "unable to find",
    "i don't know",
    "i do not know",
    "not available",
    "no mention",
    "nie znaleziono",
    "nie ma w dokumentach",
    "brak informacji",
    "nie ma informacji",
    "nie podano",
    "nie zawiera",
    "nie wiem",
    "nie wspomina",
    "nie określono",
    "brak danych",
    "nie jest podan",
    "nie znalaz",
]


def has_decline(answer: str) -> bool:
    """Whether the answer holds one of the phrases that decline."""
    a = norm_ws(answer)
    return any(p in a for p in _DECLINE)


def is_pure_decline(answer: str) -> bool:
    """A reply that only declines: empty, or a decline phrase with no digit and at most 25 words."""
    a = norm_ws(answer)
    if not a:
        return True
    return has_decline(a) and not any(ch.isdigit() for ch in a) and len(a.split()) <= 25


def judge_rule(question: Mapping[str, Any], answer: str) -> str | None:
    """``"right"``, ``"declined"`` or ``None`` (the rule cannot settle it: it has to be read).

    A question with an answer: a pure decline is "declined"; every group of
    expected strings found and no decline phrase is "right". A question without
    one: a pure decline is "declined". Everything else is left to the marking.
    """
    if question["gold"] == "absent":
        return "declined" if is_pure_decline(answer) else None
    matched = groups_matched(question["gold"], answer)
    if is_pure_decline(answer):
        # "Dr Rohan Mistry (NOT FOUND)": an expected string beside a decline phrase has to
        # be read. (The benchmark added this on 2026-11-17, when the first run of a
        # larger model produced such answers.)
        return None if any(matched) else "declined"
    if all(matched) and not has_decline(answer):
        return "right"
    return None


def klass(question: Mapping[str, Any], answer: str) -> str:
    """The class of an answer by the rule alone: ``"right"``, ``"declined"`` or ``"neither"``."""
    return judge_rule(question, answer) or "neither"
