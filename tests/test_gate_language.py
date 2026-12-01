"""The language of a question, by the project's own rule of words (decision P2.2)."""

from __future__ import annotations

import ast
import inspect
import unicodedata

import pytest

from wdva.gate import check, language, readers
from wdva.gate.language import ENGLISH, POLISH, language_of, question_language

LEASE = (
    "The tenant pays the rent on the first working day of each month, and the landlord "
    "keeps the deposit until the keys are handed back."
)
UMOWA = (
    "Najemca płaci czynsz do dziesiątego dnia każdego miesiąca, a kaucja jest zwracana "
    "w ciągu trzydziestu dni od wydania lokalu."
)


def test_the_codes_are_those_of_the_list() -> None:
    assert language.LANGUAGES == readers.LANGUAGES == (ENGLISH, POLISH)


@pytest.mark.parametrize(
    ("bench", "count"), [(check.bench, {"en": 60, "pl": 30}), (check.bench_pl2, {"pl": 55})]
)
def test_every_question_of_the_package_comes_out_in_its_language(bench, count) -> None:
    """All 90 of the benchmark (30 Polish, 60 English) and the 55 of the second Polish set."""
    questions = bench().questions
    found: dict[str, int] = {}
    for ident, question in questions.items():
        decided = language_of(question["question"])
        assert decided == question["lang"], (ident, question["question"], decided)
        # Decided by the question alone: the passages are never needed for these.
        assert question_language(question["question"], [LEASE, LEASE, LEASE]) == question["lang"]
        assert question_language(question["question"], [UMOWA, UMOWA, UMOWA]) == question["lang"]
        found[decided] = found.get(decided, 0) + 1
    assert found == count


@pytest.mark.parametrize(
    ("question", "decided"),
    [
        # Short questions.
        ("Ile?", POLISH),
        ("Kto?", POLISH),
        ("Who?", ENGLISH),
        ("Why not?", ENGLISH),
        ("Czynsz?", None),
        ("Rent?", None),
        ("Kaucja", None),
        # A Polish letter alone is a Polish word, also in a name.
        ("Łódź", POLISH),
        ("Dąbrowska?", POLISH),
        ("zażółć gęślą jaźń", POLISH),
        ("ZAŻÓŁĆ GĘŚLĄ JAŹŃ", POLISH),
        # Mixed: the side with more of its words.
        ("What did Agnieszka Dąbrowska charge?", ENGLISH),
        ("Who is Łukasz?", ENGLISH),
        ("Ile jest the deposit?", POLISH),
        ("Jaki jest the rent of the flat?", ENGLISH),
        ("Kto is the landlord?", ENGLISH),
        ("Kto is?", None),
        # Short English questions whose words Polish also writes ("ten", "kim", "mi", "po"...)
        # are English: those words count for neither, and "in" and "at" count for English.
        ("Rent due in ten days?", ENGLISH),
        ("Ten days notice?", None),
        ("Kim Lee's address?", None),
        ("Distance in mi?", ENGLISH),
        ("Rent at ten?", ENGLISH),
        ("Pay ma or pa?", ENGLISH),
        ("Co op rent?", None),
        ("Fee per u?", None),
        # Words both languages write count for neither.
        ("a i to on do no", None),
        ("to do", None),
        # Neither words nor letters.
        ("", None),
        ("   ", None),
        ("?!", None),
        ("1380 PLN", None),
        ("12.03.2026", None),
        ("€ $ % 42", None),
    ],
)
def test_short_mixed_and_empty_questions(question: str, decided: str | None) -> None:
    assert language_of(question) == decided


@pytest.mark.parametrize(
    "question",
    ["Rent due in ten days?", "Ten days notice?", "Kim Lee's address?", "Distance in mi?"],
)
def test_a_short_english_question_with_english_passages_is_english(question: str) -> None:
    assert question_language(question, [LEASE, LEASE, LEASE]) == ENGLISH


def test_a_question_in_decomposed_letters_keeps_its_polish_letters() -> None:
    """Text pasted from some PDFs and from macOS can write "ś" as "s" and a combining mark."""
    for text in ("Wysokość kaucji?", "Łódź", "zażółć gęślą jaźń", UMOWA):
        decomposed = unicodedata.normalize("NFD", text)
        assert decomposed != text
        assert language_of(decomposed) == language_of(text) == POLISH
    assert question_language(unicodedata.normalize("NFD", "Wysokość kaucji?"), [LEASE]) == POLISH


def test_a_question_the_rule_cannot_decide_takes_the_language_of_most_passages() -> None:
    assert question_language("Czynsz?", [UMOWA, UMOWA, LEASE]) == POLISH
    assert question_language("Czynsz?", [LEASE, UMOWA, LEASE]) == ENGLISH
    assert question_language("1380?", [UMOWA]) == POLISH
    # A passage the rule cannot decide either does not count.
    assert question_language("Rent?", ["12.03.2026", UMOWA, "1380"]) == POLISH
    # The question decides before any passage does.
    assert question_language("Ile?", [LEASE, LEASE, LEASE]) == POLISH
    assert question_language("How much?", [UMOWA, UMOWA, UMOWA]) == ENGLISH


def test_english_is_the_last_fallback() -> None:
    assert question_language("") == ENGLISH
    assert question_language("?!") == ENGLISH
    assert question_language("Czynsz?", []) == ENGLISH
    assert question_language("Czynsz?", ["", "1380", "?"]) == ENGLISH
    # As many passages of each: no decision, so English.
    assert question_language("Czynsz?", [UMOWA, LEASE]) == ENGLISH
    assert question_language("Czynsz?", (text for text in [UMOWA, LEASE, "x"])) == ENGLISH


def test_the_two_lists_share_no_word_and_hold_only_lower_case_letters() -> None:
    polish, english = language._POLISH_WORDS, language._ENGLISH_WORDS
    assert not polish & english
    for word in polish | english:
        assert word == word.lower()
        assert language._WORD.fullmatch(word), word
    # The words both languages write are on neither list.
    for both in ("a", "i", "to", "on", "do", "no", "we", "ten", "pod", "kim", "mi", "ma", "po"):
        assert both not in polish | english
    for both in ("co", "ale", "ta", "u"):
        assert both not in polish | english
    # "by" is far more often English than the Polish particle: it counts for English only.
    assert "by" in english
    # So are "in" and "at", which Polish does not write as words.
    assert {"in", "at"} <= english
    # No English function word holds a Polish letter.
    assert all(language.POLISH_LETTERS.isdisjoint(word) for word in english)


def test_the_rule_is_pure() -> None:
    """No model, no file, no network: the module imports nothing but ``re`` and ``unicodedata``."""
    tree = ast.parse(inspect.getsource(language))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {"__future__", "re", "unicodedata", "collections.abc"}
