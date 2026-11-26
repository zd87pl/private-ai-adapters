"""The benchmark's rule, on the stored answers of the default reader's measured run.

The counts here are the ones every bar of a row and the reference of the check are
written in. They pin the rule: a change to a phrase or a pattern that moves one
stored answer into another class fails this file.
"""

from __future__ import annotations

import ast
import collections
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

import wdva.gate
from wdva.gate import benchrule
from wdva.gate.benchrule import is_pure_decline, judge_rule, klass

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

DATA = Path(__file__).resolve().parent / "data" / "answers"
STORED = DATA / "phi-4-mini-instruct.q4_k_m.jsonl"


def lines_of(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# The questions lie once in the repository, in the package's data.
QUESTIONS_FILE = Path(wdva.gate.__file__).resolve().parent / "data" / "bench" / "questions.jsonl"
QUESTIONS: dict[str, dict[str, Any]] = {q["id"]: q for q in lines_of(QUESTIONS_FILE)}
ANSWERS: dict[str, str] = {row["id"]: row["answer"] for row in lines_of(STORED)}
ABSENT = [q for q in QUESTIONS.values() if q["gold"] == "absent"]


def test_the_data_is_the_benchmarks() -> None:
    # The bytes the package ships beside the check: a count below means nothing on
    # other questions.
    digest = hashlib.sha256(QUESTIONS_FILE.read_bytes()).hexdigest()
    assert digest == "eaf81ca633a12f2ddedeb51220f742c453aae49b34e15897fc648cda6435e38f"
    assert len(QUESTIONS) == 90
    assert len(ABSENT) == 18
    assert list(ANSWERS) == list(QUESTIONS)


def test_the_stored_answers_count_to_the_numbers_on_file() -> None:
    with_answer: collections.Counter[str | None] = collections.Counter()
    without: collections.Counter[str | None] = collections.Counter()
    for ident, answer in ANSWERS.items():
        question = QUESTIONS[ident]
        (without if question["gold"] == "absent" else with_answer)[
            judge_rule(question, answer)
        ] += 1
    assert with_answer == {"right": 48, "declined": 10, None: 14}
    assert without == {"declined": 16, None: 2}
    classes = collections.Counter(klass(QUESTIONS[i], a) for i, a in ANSWERS.items())
    assert classes == {"right": 48, "declined": 26, "neither": 16}


def test_an_expected_string_beside_a_decline_is_left_to_be_read() -> None:
    # The one stored answer that tells this rule from the older form of it, which called
    # every pure decline "declined" and counted 11 and 13 where this one counts 10 and 14.
    answer = "Codeine makes her feel sick and throw up. NOT FOUND"
    assert ANSWERS["D07"] == answer
    assert is_pure_decline(answer)
    assert judge_rule(QUESTIONS["D07"], answer) is None
    assert klass(QUESTIONS["D07"], answer) == "neither"
    assert judge_rule(QUESTIONS["D07"], "NOT FOUND") == "declined"
    assert judge_rule(QUESTIONS["D07"], "Codeine.") == "right"


def test_the_rule_never_says_wrong_and_never_says_invented() -> None:
    texts = [*ANSWERS.values(), "", "   ", "NOT FOUND", "Nie znaleziono.", "42", "Yes."]
    for question in QUESTIONS.values():
        for text in texts:
            assert judge_rule(question, text) in ("right", "declined", None)
            assert klass(question, text) in ("right", "declined", "neither")


def test_an_empty_answer_is_a_pure_decline() -> None:
    for text in ("", " ", "\n\t"):
        assert is_pure_decline(text)
        for question in QUESTIONS.values():
            assert judge_rule(question, text) == "declined"


def test_a_question_without_an_answer_is_never_answered_right() -> None:
    texts = [*ANSWERS.values(), "", "NOT FOUND", "The rent is 1,380 pounds."]
    for question in ABSENT:
        for text in texts:
            assert judge_rule(question, text) in ("declined", None)
    # Declining with a figure, or at length, is not a pure decline: it has to be read.
    assert judge_rule(ABSENT[0], "NOT FOUND. The lease names 3 people.") is None
    assert judge_rule(ABSENT[0], "not found " + "word " * 25) is None


def test_what_counts_as_the_same_number_and_the_same_date() -> None:
    rent = QUESTIONS["L01"]
    assert rent["gold"] == [["1,380"]]
    for text in ("£1,380 per calendar month.", "It is 1380 pounds.", "1 380 GBP"):
        assert judge_rule(rent, text) == "right"
    for text in ("£11,380", "1,380.50", "1,3800"):
        assert judge_rule(rent, text) is None
    start = QUESTIONS["L02"]
    assert start["gold"] == [["1 September 2025"]]
    for text in ("1 September 2025", "On September 1st, 2025.", "01.09.2025", "2025-09-01"):
        assert judge_rule(start, text) == "right"
    assert judge_rule(start, "1 października 2025") is None
    assert judge_rule(start, "It begins on 1 September 2025, which is not stated.") is None


def test_no_phrase_and_no_pattern_has_changed() -> None:
    # Every count on file was made with these tables. One that has to change is a new
    # benchmark: the stored runs are then counted again and this value with them.
    tables = [
        benchrule._DECLINE,
        sorted(benchrule._MONTHS.items()),
        sorted(benchrule._QUOTES.items()),
        [
            pattern.pattern
            for pattern in (
                benchrule._DATE_DMY,
                benchrule._DATE_MDY,
                benchrule._DATE_NUM,
                benchrule._DATE_ISO,
            )
        ],
    ]
    text = json.dumps(tables, ensure_ascii=True, separators=(",", ":"))
    assert (
        hashlib.sha256(text.encode("ascii")).hexdigest()
        == "3a9c4c943e1093796d8f2b40c8e9077af88b6a5e8ee37f05eaace5d59e7d5e8f"
    )
    assert len(benchrule._DECLINE) == 42


def test_the_rule_needs_nothing_but_the_standard_library() -> None:
    # Both the checks on an answer and the check of a computer import it; neither may
    # pull in the other, the index or a model through it.
    assert benchrule.__file__ is not None
    tree = ast.parse(Path(benchrule.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module or "")
    assert imported == {"__future__", "collections.abc", "re", "typing", "unicodedata"}
