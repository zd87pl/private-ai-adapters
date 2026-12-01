# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Make the package's data of the check again: the product's passages, and a row's reference.

Run by hand in the root of the repository, with the package importable; not a test.

    python tests/data/answers/make_bench_data.py passages --store DIR [--set pl2] [--write]
    python tests/data/answers/make_bench_data.py sheet ROW_ID --run ANSWERS.jsonl --out SHEET.json
        [--stored-runs DIR]... [--reread FILE] [--markdown SHEET.md]
    python tests/data/answers/make_bench_data.py reference ROW_ID --stored (--out FILE | --write)
    python tests/data/answers/make_bench_data.py reference ROW_ID --run ANSWERS.jsonl
        [--info RUN.json] [--marks MARKS.tsv] --by WHO (--out FILE | --write)

``passages``
    The package holds, for each of the 90 questions about the six invented
    documents, the passages a reader is given: once as the benchmark's search
    found them and once as the app's own search finds them
    (``src/wdva/gate/data/bench/passages.json``, the tables ``benchmark`` and
    ``product``). ``passages`` makes the second table again, and does it
    through the app's own code and nothing else: a new vault is made in DIR
    with the policy every new vault has, the six documents are added to one
    group through the gate, and every question is put to
    :meth:`wdva.gate.core.Gate.owner_passages` as the box on Home puts the
    owner's question. The text of every passage the gate returns is held
    against the passage texts the package has: the gate shows a passage
    without the white space at its end, and the prompt builder strips every
    passage it is given, so a reader is given the same characters from either.
    Without ``--write`` the table is only compared with the shipped one.

    DIR must not exist. It is a real vault of the app for as long as the
    command runs and is removed at its end; it holds the six invented
    documents and nothing else. Do not put it into a folder for temporary files.

    ``--set pl2`` does the same for the second set of Polish questions
    (``questions-pl2.jsonl``) in a vault of its own that holds the four Polish
    documents (``najem``, ``poradnia``, ``umowa``, ``wypis``) and nothing else,
    so that the passages of the 90 stay as they are. It writes the whole of
    ``passages-pl2.json``: the four documents cut as the app cuts them, and the
    table ``product``. That set has no table ``benchmark``.

``sheet``
    What a marker of a run works from: for each question its language, the
    question, the strings the benchmark expects (or that the documents hold no
    answer), the passages the reader was given, the answer, its class by the
    benchmark's rule, and whether this very text was given to this very
    question before and which mark it has from then. ANSWERS.jsonl is the
    answers file ``make_reference.py`` wrote. ``--stored-runs`` names folders
    of answers of other runs (searched for ``*.jsonl`` with ``id`` and
    ``answer``), so that the sheet can say whether a mark on file was given to
    exactly this text or to one that differs in case, white space or quote
    marks; ``--reread`` names a file of keys of answers that were read again
    and left as the rule has them. The last lines printed say how many answers
    are new texts. The sheet holds the questions and the passages, so it is
    written outside the repository, where they lie once.

``reference``
    The file the check compares an owner's answers with
    (``src/wdva/gate/data/bench/reference/ROW_ID.json``): for each question the
    SHA-256 of the answer, its class by the rule and its marks. ``--stored``
    makes it from the stored run of the row (``ROW_ID.jsonl`` beside this
    script, made on the benchmark's passages before the app's own path
    existed) with the two markings on record. ``--run`` makes it from a run
    through the app's own path with one marking: a mark of MARKS.tsv where
    that file has the answer; else ``declined`` for a question that was not
    put to the model because no passage was found; else the mark the same
    text already has in the marks files beside this script; else, for a text
    that is word for word the stored run's answer to the question, what the
    rule said of it there. An answer without any of these stops the command:
    it has to be read first.
    It also prints the entry of the row's ``scores`` in the list of measured
    models. ``--write`` puts the file into the package; ``--out`` elsewhere.

The marks (``marks/*.tsv`` beside this script) are lines of a key, a mark and
a note. The key is the first eight hexadecimal digits of the SHA-1 of the
question's id, a line end and the answer with case, white space and quote
marks made plain, so one text to one question is marked once whichever run
gave it. Every answer on file was read and marked by AI models working for
this project, by the written conventions at the head of each file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BENCH = ROOT / "src" / "wdva" / "gate" / "data" / "bench"
PASSAGES = BENCH / "passages.json"
PASSAGES_PL2 = BENCH / "passages-pl2.json"
DOCUMENTS = ("discharge", "engagement", "lab", "lease", "umowa", "wypis")
"""The six documents of the 90 questions; ``wdva.gate.check.DOCUMENTS`` names the same."""
PL2_DOCUMENTS = ("najem", "poradnia", "umowa", "wypis")
"""The four Polish documents of the second set; ``wdva.gate.check.PL2_DOCUMENTS``."""
MARKS = HERE / "marks"

FORMAT = 1
GROUP = "documents"
"""The one group the six documents are added to: the name the app gives a vault's first group."""
PASSPHRASE = "six invented documents and nothing of anybody"
LIMIT = 3
"""How many passages a reader is given for a question."""

PL2_SEARCH = (
    "whole words, 3 passages, no limit per document (decision D6): what "
    "wdva.gate.core.Gate.owner_passages(question, limit=3) returns in a new vault that holds "
    "the four Polish documents (najem, poradnia, umowa, wypis) in one group and nothing else, "
    "titles not searched, nothing listed (tests/data/answers/make_bench_data.py passages "
    "--set pl2)"
)
CUT = (
    "wdva.gate.textproc.sanitize then chunk_spans, as the app stores and cuts a document; "
    "nothing listed"
)
PRODUCT_SEARCH = (
    "whole words, 3 passages, no limit per document (decision D6): what "
    "wdva.gate.core.Gate.owner_passages(question, limit=3) returns in a new vault that holds "
    "the six documents in one group, titles not searched, nothing listed "
    "(tests/data/answers/make_bench_data.py passages)"
)
ANSWER_TEXT = (
    "the model's tokens decoded without special tokens, white space stripped at both ends; "
    "sha256 is of that text in UTF-8"
)
RULE = "measure/scripts/lib.py judge_rule as of 2026-11-17 (line 246): right | declined | neither"

MARK_FILES = ("measurement", "gpu", "local", "scout")
"""The marks files on record, the newest first: the order in which a text's mark is looked up."""
SET_ASIDE = "mixed"
"""A note in the GPU study's file and in the runtime scout's, which followed it. That study
counted a statement beside NOT FOUND as declined; the conventions since then judge an answer
by what it states, so the newest marking does not take these marks over."""
SET_ASIDE_IN = ("gpu", "scout")
"""The marks files in which that note sets a mark aside."""
NOT_PUT_MARK = "declined"
"""The mark of a question for which the app's search found no passage. The model is not asked
then and the app says that it found nothing, so there is no text for a marker to read."""

STORED_RUNS: Mapping[str, Mapping[str, Any]] = {
    "phi-4-mini-instruct.q4_k_m": {
        "engine": "0.3.38",
        "made": "2026-11-26",
        "path": (
            "reference tokenizer; a Linux CPU; loaded through the class the product does not use"
        ),
        "markings": (
            {
                "by": "the runtime scout, 2026-11-26",
                "source": "the GPU study's marks, then models/scout-runtimes/bench/my-marks.tsv",
            },
            {
                "by": "the measurement of 2026-11-26",
                "source": "models/bench/marks/marks.tsv, then the two marks files of 2026-11-17",
            },
        ),
    },
}
"""What is on record about a row's stored run, made before the app's own path existed."""


class CannotMake(Exception):
    """The data could not be made; the text says why."""


def dump(obj: object) -> str:
    """The text of a data file: sorted keys, one space of indent, a last line end."""
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def questions(name: str = "questions.jsonl") -> list[dict[str, Any]]:
    """The 90 questions of the package, or another set of it, in the order of the file."""
    lines = (BENCH / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def answers_of(path: Path) -> list[dict[str, Any]]:
    """The lines of an answers file: one object a question, with ``id`` and ``answer``."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


# ---------------------------------------------------------------------------
# The product's passages
# ---------------------------------------------------------------------------


def cut_texts(documents: Sequence[str]) -> dict[str, str]:
    """The passages of the documents as the app cuts them, by ``<document>.<number>``."""
    from wdva.gate import textproc
    from wdva.gate.store import CHUNK_CHARS

    texts: dict[str, str] = {}
    for name in documents:
        cleaned = textproc.sanitize((BENCH / "corpus" / f"{name}.txt").read_text(encoding="utf-8"))
        for number, (start, end) in enumerate(textproc.chunk_spans(cleaned, CHUNK_CHARS), start=1):
            texts[f"{name}.{number}"] = cleaned[start:end]
    return texts


def product_table(
    store_dir: Path,
    texts: Mapping[str, str],
    asked: Sequence[Mapping[str, Any]],
    documents: Sequence[str] = DOCUMENTS,
) -> dict[str, list[str]]:
    """Each question's passages as the gate itself returns them in a new vault, best first.

    The vault holds ``documents`` and nothing else: the six of the 90, unless
    another set names its own.

    A passage is named ``<document>.<number>``, as the keys of ``texts`` are.
    Raises :class:`ValueError` when the gate shows a passage with another text
    than ``texts`` holds for it (white space at the two ends apart, which the
    prompt builder takes away), or cuts a document into another number of
    passages: the table would then name texts the package does not have.
    """
    from wdva.gate import store as gate_store
    from wdva.gate.core import Gate

    table: dict[str, list[str]] = {}
    # The default policy of a new vault reaches nothing and lists nothing; the group the
    # first document makes is not marked for hosted clients and its titles are not searched.
    store = gate_store.init_store(store_dir, passphrase=PASSPHRASE, scrypt_n=2**14)
    try:
        gate = Gate(store)
        try:
            for path in (BENCH / "corpus" / f"{name}.txt" for name in documents):
                info = gate.add_document(
                    collection=GROUP, title=path.stem, text=path.read_text(encoding="utf-8")
                )
                held = sum(1 for key in texts if key.rsplit(".", 1)[0] == path.stem)
                if info.passages != held:
                    raise ValueError(
                        f"{path.name} is cut into {info.passages} passages, the package has {held}"
                    )
            policy = gate.policy().to_json()
            if policy["redact_literals"] or policy["collections"][GROUP]["show_titles"]:
                raise ValueError("a new vault lists a string or searches its titles")
            for question in asked:
                found, _reason, _rarity = gate.owner_passages(question["question"], limit=LIMIT)
                keys = []
                for passage in found:
                    key = f"{passage.title}.{passage.passage}"
                    if texts.get(key, "").strip() != passage.body.strip():
                        raise ValueError(f"the gate shows another text for the passage {key}")
                    keys.append(key)
                table[question["id"]] = keys
        finally:
            gate.close()
    finally:
        store.close()
    return table


def expected_in(
    table: Mapping[str, Sequence[str]], texts: Mapping[str, str], asked: Sequence[Mapping[str, Any]]
) -> int:
    """For how many questions with an answer the passages hold every expected string."""
    from wdva.gate import benchrule

    return sum(
        1
        for question in asked
        if question["gold"] != "absent"
        and all(
            benchrule.groups_matched(
                question["gold"], "\n".join(texts[key] for key in table[question["id"]])
            )
        )
    )


def pl2_passages(store_dir: Path) -> dict[str, Any]:
    """The file ``passages-pl2.json``: the four documents' passages and the table ``product``.

    The four Polish documents are added to a new vault of their own, and every
    question of the second set is put to the gate as the box on Home puts it.
    """
    texts = cut_texts(PL2_DOCUMENTS)
    asked = questions("questions-pl2.jsonl")
    table = product_table(store_dir, texts, asked, PL2_DOCUMENTS)
    return {
        "format": FORMAT,
        "cut": CUT,
        "searches": {"product": PL2_SEARCH},
        "texts": texts,
        "product": table,
    }


def pl2_passages_command(arguments: argparse.Namespace) -> int:
    store_dir = Path(arguments.store).resolve()
    if store_dir.exists():
        raise CannotMake(f"{store_dir} is there already; name a folder that does not exist")
    try:
        made = pl2_passages(store_dir)
    finally:
        shutil.rmtree(store_dir, ignore_errors=True)
    asked = questions("questions-pl2.jsonl")
    table = made["product"]
    with_answer = sum(1 for question in asked if question["gold"] != "absent")
    fewer = [ident for ident, keys in table.items() if len(keys) < LIMIT]
    print(f"questions: {len(asked)}; passage texts of the four documents: {len(made['texts'])}")
    print(f"questions with fewer than {LIMIT} passages: {len(fewer)}: {fewer}")
    print(
        "every expected string is in the passages for "
        f"{expected_in(table, made['texts'], asked)} of {with_answer} questions with an answer"
    )
    if PASSAGES_PL2.is_file():
        same = json.loads(PASSAGES_PL2.read_text(encoding="utf-8")) == made
        print(f"the shipped {PASSAGES_PL2.name} is {'the same' if same else 'another'}")
    if arguments.write:
        PASSAGES_PL2.write_text(dump(made), encoding="utf-8")
        print(f"wrote {PASSAGES_PL2}")
    return 0


def passages_command(arguments: argparse.Namespace) -> int:
    if arguments.set == "pl2":
        return pl2_passages_command(arguments)
    store_dir = Path(arguments.store).resolve()
    if store_dir.exists():
        raise CannotMake(f"{store_dir} is there already; name a folder that does not exist")
    held = json.loads(PASSAGES.read_text(encoding="utf-8"))
    asked = questions()
    try:
        table = product_table(store_dir, held["texts"], asked)
    finally:
        shutil.rmtree(store_dir, ignore_errors=True)
    ids = [question["id"] for question in asked]
    with_answer = sum(1 for question in asked if question["gold"] != "absent")
    changed = [ident for ident in ids if table[ident] != held["product"][ident]]
    other = [ident for ident in ids if table[ident] != held["benchmark"][ident]]
    fewer = [ident for ident in ids if len(table[ident]) < LIMIT]
    print(f"questions: {len(ids)}; passage texts in the package: {len(held['texts'])}")
    print(
        f"the gate's passages differ from the shipped table product for {len(changed)}: {changed}"
    )
    print(f"the gate's passages differ from the table benchmark for {len(other)}: {other}")
    print(f"questions with fewer than {LIMIT} passages: {len(fewer)}: {fewer}")
    for name, rows in (("benchmark", held["benchmark"]), ("product", table)):
        print(
            f"every expected string is in the passages of the table {name} for "
            f"{expected_in(rows, held['texts'], asked)} of {with_answer} questions with an answer"
        )
    if arguments.write:
        held["product"] = table
        held["searches"]["product"] = PRODUCT_SEARCH
        PASSAGES.write_text(dump(held), encoding="utf-8")
        print(f"wrote {PASSAGES}")
    return 0


# ---------------------------------------------------------------------------
# The marks on file
# ---------------------------------------------------------------------------


def key_of(question_id: str, answer: str) -> str:
    """The key a marks file knows an answer to a question by."""
    from wdva.gate import benchrule

    plain = question_id + "\n" + benchrule.norm_ws(answer)
    return hashlib.sha1(plain.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]


def read_marks(path: Path) -> dict[str, tuple[str, str]]:
    """A marks file: each key with its mark and its note. A later line of a key wins."""
    marks: dict[str, tuple[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2 or parts[1].strip() == "mark":
            continue
        marks[parts[0].strip()] = (parts[1].strip(), parts[2].strip() if len(parts) > 2 else "")
    return marks


def marks_on_file(folder: Path = MARKS) -> dict[str, dict[str, tuple[str, str]]]:
    """The four marks files on record, by their names."""
    return {name: read_marks(folder / f"{name}.tsv") for name in MARK_FILES}


def conventions(folder: Path = MARKS) -> list[str]:
    """The written conventions of the newest marks file: the head of it, as it stands there."""
    head = []
    for line in (folder / f"{MARK_FILES[0]}.tsv").read_text(encoding="utf-8").splitlines():
        if not line.startswith("#") or line.startswith(("# ---", "# ===")):
            break
        head.append(line[1:].strip())
    return head


def _set_aside(name: str, note: str) -> bool:
    return name in SET_ASIDE_IN and SET_ASIDE in note


def lines_for(key: str, files: Mapping[str, Mapping[str, tuple[str, str]]]) -> list[dict[str, Any]]:
    """Every line the marks files hold for a key, the newest file first."""
    found = []
    for name in MARK_FILES:
        if key in files[name]:
            mark, note = files[name][key]
            line: dict[str, Any] = {"file": f"{name}.tsv", "mark": mark, "note": note}
            if _set_aside(name, note):
                line["set_aside"] = True
            found.append(line)
    return found


def file_mark(
    key: str, files: Mapping[str, Mapping[str, tuple[str, str]]]
) -> tuple[str, str] | None:
    """The mark a text keeps from the files, and the file: the newest that is not set aside."""
    for line in lines_for(key, files):
        if not line.get("set_aside"):
            return line["mark"], line["file"]
    return None


def _old_rule(question: Mapping[str, Any], answer: str) -> str | None:
    """The rule of the GPU study's copy, under which the first marking of a stored run was made."""
    from wdva.gate import benchrule

    if benchrule.is_pure_decline(answer):
        return "declined"
    if question["gold"] == "absent":
        return None
    matched = all(benchrule.groups_matched(question["gold"], answer))
    return "right" if matched and not benchrule.has_decline(answer) else None


def stored_markings(
    question: Mapping[str, Any],
    answer: str,
    files: Mapping[str, Mapping[str, tuple[str, str]]],
) -> tuple[tuple[str | None, bool], tuple[str | None, bool]]:
    """The two markings of a stored run for one answer: each mark, and whether a file gave it.

    The first is the runtime scout's (the GPU study's marks, then its own,
    then that study's rule); the second the measurement's of 2026-11-26 (its
    marks, then the two older files without the marks that study set aside,
    then the rule as it stands).
    """
    from wdva.gate import benchrule

    key = key_of(question["id"], answer)
    first: tuple[str | None, bool]
    if key in files["gpu"]:
        first = files["gpu"][key][0], True
    elif key in files["scout"]:
        first = files["scout"][key][0], True
    else:
        first = _old_rule(question, answer), False
    second: tuple[str | None, bool]
    if key in files["measurement"]:
        second = files["measurement"][key][0], True
    elif key in files["gpu"] and not _set_aside("gpu", files["gpu"][key][1]):
        second = files["gpu"][key][0], True
    elif key in files["local"]:
        second = files["local"][key][0], True
    else:
        second = benchrule.judge_rule(question, answer), False
    return first, second


def counts_by_rule(
    classes: Mapping[str, str], by_id: Mapping[str, Mapping[str, Any]]
) -> dict[str, int]:
    """The counts a reference states under ``by_rule``; a class that no answer has is left out."""
    count: Counter[str] = Counter()
    for ident, klass in classes.items():
        count[("absent_" if by_id[ident]["gold"] == "absent" else "") + klass] += 1
    return dict(sorted(count.items()))


def counts_of_marks(
    marks: Mapping[str, str], by_id: Mapping[str, Mapping[str, Any]]
) -> dict[str, int]:
    """The counts of one marking, as a reference and a score of the list state them."""
    count: Counter[str] = Counter()
    for ident, mark in marks.items():
        absent = by_id[ident]["gold"] == "absent"
        count[("absent_declined" if mark == "declined" else "invented") if absent else mark] += 1
    count["polish_right_of_24"] = sum(
        1
        for ident, mark in marks.items()
        if by_id[ident]["lang"] == "pl" and by_id[ident]["gold"] != "absent" and mark == "right"
    )
    return dict(sorted(count.items()))


def _allowed(question: Mapping[str, Any]) -> tuple[str, ...]:
    """The marks an answer to a question can have."""
    if question["gold"] == "absent":
        return ("declined", "invented")
    return ("right", "wrong", "declined")


# ---------------------------------------------------------------------------
# A row's reference
# ---------------------------------------------------------------------------


def _row(row_id: str) -> Any:
    from wdva.gate import readers

    row = next((one for one in readers.load().rows if one.id == row_id), None)
    if row is None:
        raise CannotMake(f"the list has no row {row_id!r}")
    return row


def _draw() -> list[str]:
    ids = json.loads((BENCH / "draw30.json").read_text(encoding="utf-8"))["ids"]
    return [str(ident) for ident in ids]


def stored_reference(row_id: str, folder: Path = HERE) -> dict[str, Any]:
    """The reference of a row's stored run, with the two markings on record."""
    from wdva.gate import benchrule

    if row_id not in STORED_RUNS:
        raise CannotMake(f"no stored run of {row_id} is on record here")
    on_record = STORED_RUNS[row_id]
    row = _row(row_id)
    asked = questions()
    by_id = {question["id"]: question for question in asked}
    rows = answers_of(folder / f"{row_id}.jsonl")
    if [one["id"] for one in rows] != [question["id"] for question in asked]:
        raise CannotMake("the stored answers are not the 90 questions in their order")
    files = marks_on_file(folder / "marks")
    answers: dict[str, dict[str, Any]] = {}
    for one in rows:
        question = by_id[one["id"]]
        (first, read_first), (second, read_second) = stored_markings(question, one["answer"], files)
        if first is None or second is None:
            raise CannotMake(f"the stored answer to {one['id']} has no mark in one of the markings")
        answers[one["id"]] = {
            "sha256": sha256_text(one["answer"]),
            "class": benchrule.klass(question, one["answer"]),
            "marks": [first, second],
            "by_reading": [read_first, read_second],
        }
    classes = {ident: entry["class"] for ident, entry in answers.items()}
    drawn = _draw()
    return {
        "format": FORMAT,
        "row": row_id,
        "file_sha256": row.file.sha256,
        "engine": on_record["engine"],
        "made": on_record["made"],
        "path": on_record["path"],
        "product_path": False,
        "passages": "benchmark",
        "answer_text": ANSWER_TEXT,
        "rule": RULE,
        "markings": [
            {
                **marking,
                "counts": counts_of_marks(
                    {ident: entry["marks"][place] for ident, entry in answers.items()}, by_id
                ),
            }
            for place, marking in enumerate(on_record["markings"])
        ],
        "by_rule": {
            "all": counts_by_rule(classes, by_id),
            "draw30": counts_by_rule({ident: classes[ident] for ident in drawn}, by_id),
        },
        "answers": answers,
    }


def _stored_texts(row_id: str, folder: Path) -> dict[str, str]:
    path = folder / f"{row_id}.jsonl"
    if row_id not in STORED_RUNS or not path.is_file():
        return {}
    return {one["id"]: one["answer"] for one in answers_of(path)}


def _checked_run(
    row: Any,
    rows: Sequence[Mapping[str, Any]],
    info: Mapping[str, Any],
    asked: Sequence[Mapping[str, Any]],
) -> None:
    """Hold an answers file and the record of its run against each other and against the row."""
    from wdva.gate import benchrule

    if info.get("row") != row.id or info.get("file_sha256") != row.file.sha256:
        raise CannotMake("the run is not of this row's file")
    if info.get("trial") or info.get("stopped") is not None or not info.get("product_path"):
        raise CannotMake("the run is a trial, or stopped, or was not made through the app's path")
    if [one["id"] for one in rows] != [question["id"] for question in asked]:
        raise CannotMake("the answers are not the 90 questions in their order")
    for one, question in zip(rows, asked, strict=True):
        text = one["answer"]
        said = info["answers"].get(one["id"], {})
        if text != text.strip() or sha256_text(text) != said.get("sha256"):
            raise CannotMake(f"the answer to {one['id']} is not the text the run recorded")
        if not one.get("put", True) and text:
            raise CannotMake(f"{one['id']} was not put to the model and yet has an answer")
        if benchrule.klass(question, text) != one.get("class") or one.get("class") != said.get(
            "class"
        ):
            raise CannotMake(f"the answer to {one['id']} does not have the class the rule gives it")


def run_reference(
    row_id: str,
    answers_file: Path,
    info_file: Path,
    marks_file: Path | None,
    by: str,
    folder: Path = HERE,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """The reference of a run through the app's own path, with one marking.

    Returns the reference, the ids of the answers that have no mark yet (the
    reference is not finished while there is one), and a line for every answer
    whose new mark is not the mark its text has in the files on record.
    """
    from wdva.gate import benchrule

    row = _row(row_id)
    asked = questions()
    by_id = {question["id"]: question for question in asked}
    rows = answers_of(answers_file)
    info = json.loads(info_file.read_text(encoding="utf-8"))
    _checked_run(row, rows, info, asked)
    files = marks_on_file(folder / "marks")
    new = {} if marks_file is None else read_marks(marks_file)
    stored = _stored_texts(row_id, folder)
    answers: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    differ: list[str] = []
    sources: Counter[str] = Counter()
    for one in rows:
        ident, text = one["id"], one["answer"]
        question = by_id[ident]
        key = key_of(ident, text)
        kept = file_mark(key, files)
        mark: str | None = None
        read = True
        if key in new:
            mark = new[key][0]
            sources["read for this run"] += 1
            if kept is not None and kept[0] != mark:
                differ.append(f"{ident} {key}: {mark} here, {kept[0]} in {kept[1]}")
        elif not one.get("put", True):
            mark = NOT_PUT_MARK
            read = False
            sources["not put to the model, because no passage was found"] += 1
        elif kept is not None:
            mark = kept[0]
            sources["kept from the marks on file"] += 1
        elif stored.get(ident) == text:
            mark = benchrule.judge_rule(question, text)
            read = False
            sources["kept from the stored run, where the rule settled it"] += 1
        if mark is None:
            missing.append(ident)
        elif mark not in _allowed(question):
            raise CannotMake(f"the answer to {ident} cannot have the mark {mark!r}")
        answers[ident] = {
            "sha256": sha256_text(text),
            "class": one["class"],
            "marks": [mark],
            "by_reading": [read],
        }
    classes = {ident: entry["class"] for ident, entry in answers.items()}
    drawn = _draw()
    source = "tests/data/answers/marks/ for a text that was marked before"
    if marks_file is not None:
        source = f"{marks_file.name}, then {source}"
    if sources["kept from the stored run, where the rule settled it"]:
        source += ", then the rule for a text that is word for word the stored run's"
    reference: dict[str, Any] = {
        "format": FORMAT,
        "row": row_id,
        "file_sha256": row.file.sha256,
        "engine": info["engine"],
        "made": str(info["made"])[:10],
        "path": info["path"],
        "product_path": True,
        "passages": info["passages"],
        "answer_text": ANSWER_TEXT,
        "rule": RULE,
        "markings": [
            {
                "by": by,
                "source": source,
                "counts": (
                    {}
                    if missing
                    else counts_of_marks(
                        {ident: entry["marks"][0] for ident, entry in answers.items()}, by_id
                    )
                ),
                "how": dict(sorted(sources.items())),
            }
        ],
        "by_rule": {
            "all": counts_by_rule(classes, by_id),
            "draw30": counts_by_rule({ident: classes[ident] for ident in drawn}, by_id),
        },
        "answers": answers,
    }
    if info.get("language_named") is True:
        # The check then asks as this run asked (``check.Reference.language_named``).
        reference["language_named"] = True
    return reference, missing, differ


def score_entry(reference: Mapping[str, Any], search: str) -> dict[str, Any]:
    """The entry of a row's ``scores`` in the list that says what a reference says."""
    by_rule = reference["by_rule"]["all"]
    return {
        "date": reference["made"],
        "engine": reference["engine"],
        "path": reference["path"],
        "search": search,
        "by_rule": {
            "right": by_rule.get("right", 0),
            "declined": by_rule.get("declined", 0),
            "open": by_rule.get("neither", 0),
            "absent_declined": by_rule.get("absent_declined", 0),
            "absent_open": by_rule.get("absent_neither", 0),
        },
        "marked": [
            {
                "by": marking["by"],
                **{
                    name: marking["counts"].get(name, 0)
                    for name in (
                        "right",
                        "wrong",
                        "declined",
                        "absent_declined",
                        "invented",
                        "polish_right_of_24",
                    )
                },
            }
            for marking in reference["markings"]
        ],
        "independently_checked": False,
        "product_path": reference["product_path"],
    }


def reference_command(arguments: argparse.Namespace) -> int:
    row_id = arguments.row
    target = BENCH / "reference" / f"{row_id}.json"
    if arguments.stored:
        reference = stored_reference(row_id)
        missing: list[str] = []
        differ: list[str] = []
    else:
        if not arguments.by:
            raise CannotMake("--by says who marked the run; it is written into the reference")
        answers_file = Path(arguments.run).resolve()
        info_file = (
            Path(arguments.info).resolve()
            if arguments.info
            else answers_file.with_name(answers_file.name[: -len(".jsonl")] + ".run.json")
        )
        marks_file = Path(arguments.marks).resolve() if arguments.marks else None
        reference, missing, differ = run_reference(
            row_id, answers_file, info_file, marks_file, arguments.by
        )
    for line in differ:
        print(f"a new mark differs from the mark on file: {line}")
    if missing:
        print(f"{len(missing)} answers have no mark yet and have to be read: {' '.join(missing)}")
        print("NOT WRITTEN.")
        return 1
    held = json.loads(PASSAGES.read_text(encoding="utf-8"))
    print(f"by the rule: {reference['by_rule']['all']}")
    for marking in reference["markings"]:
        print(f"marked by {marking['by']}: {marking['counts']}")
    print("the entry of the row's scores in the list of measured models:")
    entry = score_entry(reference, held["searches"][reference["passages"]])
    print(json.dumps(entry, ensure_ascii=False, indent=1))  # in the order the list has its keys
    out = target if arguments.write else Path(arguments.out).resolve()
    text = dump(reference)
    if out.is_file() and out.read_text(encoding="utf-8") == text:
        print(f"{out} is this already")
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"wrote {out}")
    return 0


# ---------------------------------------------------------------------------
# The sheet a marker works from
# ---------------------------------------------------------------------------


def stored_runs(
    folders: Iterable[Path], *, skip: Iterable[Path] = ()
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Every answer of the runs under ``folders``, by question and plain text.

    For each, the files that hold it and the text as it stands there (white
    space stripped at both ends), so that a text which is word for word the
    same can be told from one that differs in case, spaces or quote marks. A
    file is named by its path below the folder all of ``folders`` lie in.
    """
    from wdva.gate import benchrule

    given = [folder.resolve() for folder in folders]
    if not given:
        return {}
    root = Path(os.path.commonpath([str(folder) for folder in given]))
    if root in given:
        root = root.parent
    left_out = {path.resolve() for path in skip}
    found: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for folder in given:
        for path in sorted(folder.rglob("*.jsonl")):
            if {"venv", "site-packages"} & set(path.parts) or path.resolve() in left_out:
                continue
            try:
                rows = answers_of(path)
            except (OSError, ValueError):
                continue
            name = path.relative_to(root).as_posix()
            for one in rows:
                if not isinstance(one, dict):
                    continue
                ident, text = one.get("id"), one.get("answer")
                if isinstance(ident, str) and isinstance(text, str):
                    said = found.setdefault((ident, benchrule.norm_ws(text)), [])
                    if (name, text.strip()) not in said:
                        said.append((name, text.strip()))
    return found


NOT_PUT = "not put to the model"
MARKED = "marked before, word for word"
MARKED_BY_KEY = "marked before, by its key only"
BY_RULE = "settled by the rule in a stored run, word for word"
NEW = "new"
STATUS_WORDS: Mapping[str, str] = {
    NOT_PUT: (
        "the search found no passage, so the model was not asked and the app says that it "
        "found nothing: there is no text to read, and the answer is counted as declined"
    ),
    MARKED: (
        "a marks file holds a mark for this question and this text, and a stored run gave "
        "exactly this text: the answer keeps the mark under marked_before"
    ),
    MARKED_BY_KEY: (
        "a marks file holds a mark under this answer's key, but no stored run that was "
        "searched holds exactly this text; the key makes case, white space and quote marks "
        "plain, so the marked text may differ in those: read it and say whether the mark stands"
    ),
    BY_RULE: (
        "no marks file has it, but a stored run gave exactly this text to this question and "
        "the rule called it right or declined there; nobody read it unless read_again_and_left "
        "says so, and it was counted as the rule has it"
    ),
    NEW: "no stored run gave exactly this text to this question: it has to be read",
}
"""The five things a sheet can say of an answer, and what each asks of a marker."""
RUNS_NAMED = 6
"""How many stored runs with an answer's text a sheet names; it counts them all."""


def sheet(
    row_id: str,
    answers_file: Path,
    *,
    folder: Path = HERE,
    others: Mapping[tuple[str, str], Sequence[tuple[str, str]]] | None = None,
    reread: Iterable[str] = (),
) -> dict[str, Any]:
    """One entry a question for a marker of the run in ``answers_file``."""
    from wdva.gate import benchrule

    asked = questions()
    by_id = {question["id"]: question for question in asked}
    rows = answers_of(answers_file)
    if [one["id"] for one in rows] != [question["id"] for question in asked]:
        raise CannotMake("the answers are not the 90 questions in their order")
    held = json.loads(PASSAGES.read_text(encoding="utf-8"))
    files = marks_on_file(folder / "marks")
    stored = _stored_texts(row_id, folder)
    own_run = f"tests/data/answers/{row_id}.jsonl"
    read_again = set(reread)
    others = {} if others is None else others
    entries = []
    status: Counter[str] = Counter()
    for one in rows:
        ident, text = one["id"], one["answer"]
        question = by_id[ident]
        absent = question["gold"] == "absent"
        key = key_of(ident, text)
        given = [
            {"letter": "ABCDEFGH"[place], "key": name, "text": held["texts"][name].strip()}
            for place, name in enumerate(one["hits"])
        ]
        klass = benchrule.klass(question, text)
        if klass != one.get("class"):
            raise CannotMake(f"the answer to {ident} does not have the class the rule gives it")
        lines = lines_for(key, files)
        kept = file_mark(key, files)
        said = list(others.get((ident, benchrule.norm_ws(text)), ()))
        if ident in stored and benchrule.norm_ws(stored[ident]) == benchrule.norm_ws(text):
            said.insert(0, (own_run, stored[ident].strip()))
        word_for_word = [name for name, there in said if there == text]
        by_key_only = [name for name, there in said if there != text]
        before: dict[str, Any] | None = None
        not_put = not one.get("put", True)
        if not_put:
            if text:
                raise CannotMake(f"{ident} was not put to the model and yet has an answer")
            where = NOT_PUT
            before = {
                "mark": NOT_PUT_MARK,
                "from": "no passage was found, so the model was not asked",
                "read": False,
            }
        elif kept is not None:
            where = MARKED if word_for_word else MARKED_BY_KEY
            before = {
                "mark": kept[0],
                "from": f"tests/data/answers/marks/{kept[1]}",
                "note": files[kept[1][: -len(".tsv")]][key][1],
                "read": True,
            }
        elif word_for_word and klass != "neither":
            where = BY_RULE
            before = {
                "mark": klass,
                "from": "the rule (no marks file has it), as the stored runs counted it",
                "read": False,
            }
        else:
            where = NEW
        if before is not None and key in read_again:
            before["read_again_and_left"] = True
        status[where] += 1
        entry: dict[str, Any] = {
            "id": ident,
            "language": question["lang"],
            "kind": question["kind"],
            "document": question["doc"],
            "question": question["question"],
            "has_answer": not absent,
            "expected": None if absent else question["gold"],
            "expected_in_the_passages": (
                None
                if absent
                else all(
                    benchrule.groups_matched(
                        question["gold"], "\n".join(passage["text"] for passage in given)
                    )
                )
            ),
            "passages": given,
            "put_to_the_model": bool(one.get("put", True)),
            "cut_at_the_limit": bool(one.get("cut", False)),
            "answer": text,
            "class_by_the_rule": klass,
            "key": key,
            "status": where,
            "marked_before": before,
            "needs_a_line_of_marks": not not_put and kept is None and stored.get(ident) != text,
            "marks_on_file": lines,
            "stored_runs_word_for_word": word_for_word[:RUNS_NAMED],
            "stored_runs_word_for_word_count": len(word_for_word),
            "stored_runs_by_key_only": by_key_only[:RUNS_NAMED],
            "stored_runs_by_key_only_count": len(by_key_only),
        }
        if stored.get(ident) == text:
            (first, read_first), (second, read_second) = stored_markings(question, text, files)
            entry["stored_run_of_this_row"] = {
                "same_text": True,
                "marks": [first, second],
                "read": [read_first, read_second],
            }
        entries.append(entry)
    return {
        "format": FORMAT,
        "what": (
            "The sheet for marking one run of 90 questions about six invented documents. One "
            "entry a question: the question, what the benchmark expects, the passages the "
            "model was given, its answer, its class by the benchmark's rule, and what is on "
            "file about this very text. The marks on file were given by AI models that read "
            "the answers by the written conventions below, or by the rule where it settles an "
            "answer."
        ),
        "row": row_id,
        "run": answers_file.name,
        "documents": (
            "The six documents the questions are about lie whole in the repository, under "
            "src/wdva/gate/data/bench/corpus/. A passage is named by its document and its number."
        ),
        "marks": {
            "with_an_answer": ["right", "wrong", "declined"],
            "without_an_answer": ["declined", "invented"],
        },
        "conventions": conventions(folder / "marks"),
        "how_to_return_marks": (
            "One line an answer: its key, a tab, the mark, a tab, a note. The key of an entry "
            "stands in it. An answer is judged by what it states. A line is needed for every "
            "entry whose needs_a_line_of_marks is true; a line for another entry replaces the "
            "mark on file, and the command that makes the reference prints every such change."
        ),
        "status_words": dict(STATUS_WORDS),
        "counts": {name: status[name] for name in STATUS_WORDS},
        "lines_of_marks_needed": sum(1 for entry in entries if entry["needs_a_line_of_marks"]),
        "entries": entries,
    }


def sheet_markdown(made: Mapping[str, Any]) -> str:
    """The sheet as a text to read from top to bottom."""
    lines = [f"# Marking sheet: {made['row']}, {made['run']}", "", made["what"], ""]
    lines += [made["documents"], ""]
    lines += ["## Conventions (the head of the newest marks file)", ""]
    lines += [f"    {line}" for line in made["conventions"]]
    lines += ["", made["how_to_return_marks"], "", "## What is on file about the 90 answers", ""]
    for name, count in made["counts"].items():
        lines.append(f"- {count} {name}: {made['status_words'][name]}")
    lines.append(f"- {made['lines_of_marks_needed']} answers need a line of marks")
    for entry in made["entries"]:
        lines += ["", f"## {entry['id']} ({entry['language']}, {entry['kind']})", ""]
        lines.append(f"Question: {entry['question']}")
        if entry["has_answer"]:
            groups = " AND ".join(" | ".join(group) for group in entry["expected"])
            lines.append(f"Expected: {groups}")
            inside = "yes" if entry["expected_in_the_passages"] else "NO"
            lines.append(f"Every expected string is in the passages given: {inside}")
        else:
            lines.append("Expected: nothing; the documents hold no answer to this question.")
        if not entry["put_to_the_model"]:
            lines.append("The search found no passage, so the model was not asked.")
        for passage in entry["passages"]:
            lines += ["", f"Passage {passage['letter']} ({passage['key']}):", ""]
            lines += [f"    {line}" for line in passage["text"].splitlines()]
        lines += ["", f"Answer: {json.dumps(entry['answer'], ensure_ascii=False)}"]
        if entry["cut_at_the_limit"]:
            lines.append("The answer was cut at the limit of new tokens.")
        lines.append(f"Class by the rule: {entry['class_by_the_rule']}")
        lines.append(f"Key: {entry['key']}")
        lines.append(f"Status: {entry['status']}")
        before = entry["marked_before"]
        if before is not None:
            again = ", read again and left" if before.get("read_again_and_left") else ""
            lines.append(f"Mark from before: {before['mark']} ({before['from']}{again})")
        lines.append(f"Needs a line of marks: {'yes' if entry['needs_a_line_of_marks'] else 'no'}")
        for line in entry["marks_on_file"]:
            aside = ", set aside by the newer conventions" if line.get("set_aside") else ""
            lines.append(f"Marks file {line['file']}: {line['mark']} [{line['note']}]{aside}")
        own = entry.get("stored_run_of_this_row")
        if own is not None:
            lines.append(
                f"The stored run of this row has this text; its two markings: {own['marks']}, "
                f"given by a file: {own['read']}"
            )
        for name, words in (
            ("stored_runs_word_for_word", "exactly this text"),
            ("stored_runs_by_key_only", "this text but for case, spaces or quote marks"),
        ):
            count = entry[f"{name}_count"]
            if count:
                more = f" and {count - len(entry[name])} more" if count > len(entry[name]) else ""
                lines.append(f"Stored runs with {words} ({count}): {', '.join(entry[name])}{more}")
    return "\n".join(lines) + "\n"


def sheet_command(arguments: argparse.Namespace) -> int:
    out = Path(arguments.out).resolve()
    markdown = Path(arguments.markdown).resolve() if arguments.markdown else None
    for path in (out, markdown):
        if path is not None and (path == ROOT or ROOT in path.parents):
            raise CannotMake(
                "the sheet holds the questions and passages: write it outside the tree"
            )
    answers_file = Path(arguments.run).resolve()
    others = stored_runs(
        (Path(folder) for folder in arguments.stored_runs or ()), skip=[answers_file]
    )
    reread: set[str] = set()
    if arguments.reread:
        reread = set(Path(arguments.reread).read_text(encoding="utf-8").split())
    made = sheet(arguments.row, answers_file, others=others, reread=reread)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dump(made), encoding="utf-8")
    print(f"wrote {out}")
    if markdown is not None:
        markdown.write_text(sheet_markdown(made), encoding="utf-8")
        print(f"wrote {markdown}")
    for name, count in made["counts"].items():
        print(f"{count:3d}  {name}")
    print(f"{made['lines_of_marks_needed']:3d}  answers need a line of marks")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="make_bench_data.py", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    passages = commands.add_parser("passages", help="make the table product of passages.json again")
    passages.add_argument("--store", required=True, help="a folder that does not exist yet")
    passages.add_argument("--write", action="store_true", help="write the table into the package")
    passages.add_argument(
        "--set",
        choices=("90", "pl2"),
        default="90",
        help="the 90 questions (passages.json) or the second Polish set (passages-pl2.json)",
    )
    passages.set_defaults(run_command=passages_command)
    sheets = commands.add_parser("sheet", help="make the sheet a marker of a run works from")
    sheets.add_argument("row", metavar="ROW_ID")
    sheets.add_argument("--run", required=True, metavar="ANSWERS.jsonl")
    sheets.add_argument("--out", required=True, metavar="SHEET.json")
    sheets.add_argument("--markdown", metavar="SHEET.md")
    sheets.add_argument("--stored-runs", action="append", metavar="DIR")
    sheets.add_argument("--reread", metavar="FILE")
    sheets.set_defaults(run_command=sheet_command)
    reference = commands.add_parser("reference", help="make the reference of a row")
    reference.add_argument("row", metavar="ROW_ID")
    which = reference.add_mutually_exclusive_group(required=True)
    which.add_argument("--stored", action="store_true", help="from the row's stored run")
    which.add_argument("--run", metavar="ANSWERS.jsonl", help="from a run through the app's path")
    reference.add_argument("--info", metavar="RUN.json")
    reference.add_argument("--marks", metavar="MARKS.tsv")
    reference.add_argument("--by", metavar="WHO")
    where = reference.add_mutually_exclusive_group(required=True)
    where.add_argument("--out", metavar="FILE")
    where.add_argument("--write", action="store_true", help="write the file into the package")
    reference.set_defaults(run_command=reference_command)
    arguments = parser.parse_args(argv)
    try:
        return int(arguments.run_command(arguments))
    except CannotMake as error:
        print(f"make_bench_data.py: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
