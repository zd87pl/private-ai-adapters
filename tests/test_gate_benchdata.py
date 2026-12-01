# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The check's data in the package, held against the code and the scripts that make it.

The package ships, for 90 questions about six invented documents, the passages
a reader is given and what the project's own run answered. These tests hold
that the table of the app's own passages is what the gate returns today, and
that the two scripts under ``tests/data/answers/`` make the data that is
shipped: the one that asks the questions through the app's own path (here with
the stand-in for the model's process) and the one that makes a marker's sheet
and a row's reference from a run and the marks. No test here needs the engine
or a model.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.test_gate_check import Scene
from wdva.gate import benchrule, check, readers

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

ROOT = Path(__file__).resolve().parent.parent
ANSWERS = ROOT / "tests" / "data" / "answers"
BENCH = check.BENCH_DIR
ROW = "phi-4-mini-instruct.q4_k_m"
"""The row whose stored run, made before the app's own path existed, is test data here."""
STORED: dict[str, str] = {
    entry["id"]: entry["answer"]
    for entry in map(
        json.loads, (ANSWERS / f"{ROW}.jsonl").read_text(encoding="utf-8").splitlines()
    )
}
"""The answers of that stored run, by question."""
NEW_TEXT = "Zorblatt quixby 4711 frumious."
"""An answer no run gave and nobody marked."""
MARKS_SHA256 = {
    "gpu.tsv": "d55708eb571e321252eae63d84a550763059718fc221874797d533d7497cd98f",
    "local.tsv": "a2e416d737df52f094f1407aaf5c834ce914297c2a65322c6d5fa8113c596e0c",
    "measurement.tsv": "c9ba9ea71e2e83211935998015749213b73d6031ec330b14cdd5fd4c6c65da51",
    "scout.tsv": "4cf6498e769c4edb700cdf16ce4500cee6f9f73a43eee0cb56a8867ecf085e3f",
}
"""The four marks files on record. They are records: the marks of a new run get their own file."""
PRODUCT_MARKS = {
    "phi-4-mini-instruct.q4_k_m": (
        "eba14acf6f41ac9b9786fce363f1f9bc4ed1d86b71e77b42e5730d902223cdbf",
        {"right": 46, "wrong": 16, "declined": 10, "absent_declined": 16, "invented": 2}
        | {"polish_right_of_24": 13},
    ),
    "gemma-4-e4b-it.q4_0": (
        "02ffb664b1b46a5dc26cbf06aa38be2c297d694c69126b79e90a77c3a3b5559f",
        {"right": 48, "wrong": 4, "declined": 20, "absent_declined": 18, "polish_right_of_24": 15},
    ),
}
"""The marks of each row's run on the product's passages (``marks/product.ROW_ID.tsv``): the
file's SHA-256 and what its marks, with the kept ones, count to."""
MARKED_BY = "an AI model that did not build the stage, 2026-11-27"


def script(name: str) -> ModuleType:
    """One of the two scripts under ``tests/data/answers/``, loaded as a module."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, ANSWERS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def shipped_passages() -> dict[str, Any]:
    held = json.loads((BENCH / "passages.json").read_text(encoding="utf-8"))
    assert isinstance(held, dict)
    return held


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def a_run(
    folder: Path,
    texts: dict[str, str] | None = None,
    *,
    not_put: tuple[str, ...] = (),
    **record: Any,
) -> tuple[Path, Path, dict[str, str]]:
    """The two files of a run through the app's path, with the stored answers but for ``texts``.

    They are written as ``make_reference.py`` writes them, for the shipped row's
    file, so that the script that makes a reference takes them. The questions
    of ``not_put`` were not put to the model: no passage, and the empty answer.
    """
    data = check.bench()
    row = next(one for one in readers.load().rows if one.id == ROW)
    answers = {**STORED, **(texts or {}), **dict.fromkeys(not_put, "")}
    classes = {
        ident: benchrule.klass(data.questions[ident], text) for ident, text in answers.items()
    }
    folder.mkdir(parents=True, exist_ok=True)
    answers_file = folder / f"{ROW}.benchmark.jsonl"
    with open(answers_file, "w", encoding="utf-8") as stream:
        for ident, text in answers.items():
            line = {
                "id": ident,
                "answer": text,
                "hits": [] if ident in not_put else list(data.tables["benchmark"][ident]),
                "class": classes[ident],
                "put": ident not in not_put,
                "cut": False,
            }
            stream.write(json.dumps(line, ensure_ascii=False) + "\n")
    info: dict[str, Any] = {
        "format": 1,
        "row": ROW,
        "file_sha256": row.file.sha256,
        "engine": "0.3.38",
        "made": "2026-11-27T01:02:03Z",
        "path": "the app's own path, on a computer of a test",
        "product_path": True,
        "passages": "benchmark",
        "trial": False,
        "stopped": None,
        "answers": {
            ident: {"sha256": sha256_text(text), "class": classes[ident]}
            for ident, text in answers.items()
        },
    }
    info.update(record)
    info_file = folder / f"{ROW}.benchmark.run.json"
    info_file.write_text(json.dumps(info), encoding="utf-8")
    return answers_file, info_file, answers


# -- the table of the app's own passages -----------------------------------------------------------


def test_the_shipped_table_of_the_products_passages_is_what_the_gate_returns(
    tmp_path: Path,
) -> None:
    """A new vault with the six documents, every question through ``Gate.owner_passages``."""
    maker = script("make_bench_data")
    held = shipped_passages()
    asked = maker.questions()
    assert len(asked) == 90
    table = maker.product_table(tmp_path / "vault", held["texts"], asked)
    assert table == held["product"]
    # The check reads the same table, in the same order.
    data = check.bench()
    assert {ident: list(keys) for ident, keys in data.tables["product"].items()} == table
    assert "Gate.owner_passages" in held["searches"]["product"]


def test_the_gate_is_asked_for_three_passages_and_gives_them_best_first(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    held = shipped_passages()
    assert maker.LIMIT == 3
    table = maker.product_table(tmp_path / "vault", held["texts"], maker.questions())
    assert all(len(keys) <= 3 and len(set(keys)) == len(keys) for keys in table.values())
    # Where the app's search finds nothing, the table is empty and no model is asked.
    assert sorted(ident for ident, keys in table.items() if not keys) == ["U13", "W06", "W13"]
    # The benchmark took at most two passages of one document; the app takes the best three.
    assert any(
        len(keys) == 3 and len({key.split(".")[0] for key in keys}) == 1 for keys in table.values()
    )
    assert sum(table[ident] != held["benchmark"][ident] for ident in table) == 28


def test_a_passage_text_the_package_does_not_hold_stops_the_table(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    held = shipped_passages()
    texts = dict(held["texts"])
    texts["lease.2"] = texts["lease.2"].replace("Property", "Premises")
    with pytest.raises(ValueError, match=r"another text for the passage lease\.2"):
        maker.product_table(tmp_path / "changed", texts, maker.questions())
    del texts["lease.2"]
    with pytest.raises(ValueError, match=r"lease\.txt is cut into 6 passages, the package has 5"):
        maker.product_table(tmp_path / "fewer", texts, maker.questions())


def test_the_passages_hold_every_expected_string_for_49_and_50_of_the_72() -> None:
    maker = script("make_bench_data")
    held = shipped_passages()
    asked = maker.questions()
    assert maker.expected_in(held["benchmark"], held["texts"], asked) == 50
    assert maker.expected_in(held["product"], held["texts"], asked) == 49


# -- the marks on file -----------------------------------------------------------------------------


def test_the_four_marks_files_are_the_ones_on_record() -> None:
    maker = script("make_bench_data")
    folder = ANSWERS / "marks"
    assert {
        name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in MARKS_SHA256
    } == MARKS_SHA256
    assert {f"{name}.tsv" for name in maker.MARK_FILES} == set(MARKS_SHA256)
    files = maker.marks_on_file()
    assert {name: len(marks) for name, marks in files.items()} == {
        "measurement": 749,
        "gpu": 1143,
        "local": 453,
        "scout": 36,
    }
    for marks in files.values():
        for key, (mark, _note) in marks.items():
            assert re.fullmatch(r"[0-9a-f]{8}", key)
            assert mark in check.MARK_WORDS
    # The written conventions a marker works by are the head of the newest file.
    head = maker.conventions()
    assert len(head) == 11
    assert any("judged by what it states" in line for line in head)


def test_a_mark_is_kept_under_the_question_and_the_plain_text() -> None:
    maker = script("make_bench_data")
    key = maker.key_of("D07", STORED["D07"])
    assert re.fullmatch(r"[0-9a-f]{8}", key)
    # Case, white space and quote marks are made plain; another question is another key.
    assert maker.key_of("D07", "  " + STORED["D07"].upper().replace(" ", "\n")) == key
    assert maker.key_of("D07", "\u201cNOT FOUND\u201d") == maker.key_of("D07", '"not found"')
    assert maker.key_of("D08", STORED["D07"]) != key
    assert maker.key_of("D07", STORED["D07"] + " Yes.") != key
    # A statement beside NOT FOUND: the GPU study counted it declined, and the runtime scout
    # after it; the conventions since then judge it by what it states, so such a mark of those
    # two files is passed over. The newest file that is left gives the mark.
    files = maker.marks_on_file()
    assert files["scout"][key][0] == "declined"
    assert files["scout"][key][1].startswith("mixed")
    assert files["measurement"][key][0] == "right"
    assert maker.file_mark(key, files) == ("right", "measurement.tsv")
    assert [
        (line["file"], line.get("set_aside", False)) for line in maker.lines_for(key, files)
    ] == [
        ("measurement.tsv", False),
        ("scout.tsv", True),
    ]
    only_scout = {"measurement": {}, "gpu": {}, "local": {}, "scout": files["scout"]}
    assert maker.file_mark(key, only_scout) is None
    assert sum("mixed" in note for _mark, note in files["gpu"].values()) == 4
    older = {
        "measurement": {},
        "gpu": {key: ("declined", "mixed")},
        "local": {key: ("wrong", "")},
        "scout": {key: ("right", "")},
    }
    assert maker.file_mark(key, older) == ("wrong", "local.tsv")
    assert maker.lines_for(key, older)[0] == {
        "file": "gpu.tsv",
        "mark": "declined",
        "note": "mixed",
        "set_aside": True,
    }
    assert maker.file_mark(key, {**older, "gpu": {key: ("right", "")}}) == ("right", "gpu.tsv")
    assert maker.file_mark(key, {**older, "local": {}}) == ("right", "scout.tsv")
    assert maker.file_mark("00000000", files) is None


# -- a row's reference -----------------------------------------------------------------------------


def test_the_reference_of_the_stored_run_is_made_again_from_its_answers_and_the_marks() -> None:
    maker = script("make_bench_data")
    made = maker.stored_reference(ROW)
    assert made["product_path"] is False
    assert made["passages"] == "benchmark"
    # The counts of decision X1, by the rule and by the two markings on record.
    assert made["by_rule"]["all"] == {
        "absent_declined": 16,
        "absent_neither": 2,
        "declined": 10,
        "neither": 14,
        "right": 48,
    }
    assert made["by_rule"]["draw30"] == {
        "absent_declined": 4,
        "declined": 4,
        "neither": 5,
        "right": 17,
    }
    assert [marking["counts"] for marking in made["markings"]] == [
        {
            "absent_declined": 16,
            "declined": 12,
            "invented": 2,
            "polish_right_of_24": 17,
            "right": 48,
            "wrong": 12,
        },
        {
            "absent_declined": 16,
            "declined": 10,
            "invented": 2,
            "polish_right_of_24": 16,
            "right": 48,
            "wrong": 14,
        },
    ]
    for ident, entry in made["answers"].items():
        assert entry["sha256"] == sha256_text(STORED[ident])
        assert len(entry["marks"]) == len(entry["by_reading"]) == 2
    shipped = (BENCH / "reference" / f"{ROW}.json").read_text(encoding="utf-8")
    if json.loads(shipped)["product_path"] is False:
        # While the package's reference is the stored run, it is this, byte for byte.
        assert maker.dump(made) == shipped
    # The entry of the list that says the same has the keys a score of the list has.
    listed = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))["rows"][0]["scores"][0]
    entry = maker.score_entry(made, shipped_passages()["searches"]["benchmark"])
    assert list(entry) == list(listed)
    assert entry["by_rule"] == listed["by_rule"]
    assert [list(marking) for marking in entry["marked"]] == [
        list(marking) for marking in listed["marked"]
    ]
    assert [
        {name: count for name, count in marking.items() if name != "by"}
        for marking in entry["marked"]
    ] == [
        {name: count for name, count in marking.items() if name != "by"}
        for marking in listed["marked"]
    ]
    with pytest.raises(maker.CannotMake, match="no stored run"):
        maker.stored_reference("no-such-row")


@pytest.mark.parametrize("row_id", sorted(PRODUCT_MARKS))
def test_the_shipped_reference_of_a_row_is_its_product_run_with_its_marks(row_id: str) -> None:
    """The flip of stage 1a: run, marks file, reference and list say the same of a row."""
    maker = script("make_bench_data")
    digest, counts = PRODUCT_MARKS[row_id]
    marks = ANSWERS / "marks" / f"product.{row_id}.tsv"
    assert hashlib.sha256(marks.read_bytes()).hexdigest() == digest
    run = ANSWERS / f"{row_id}.product.jsonl"
    info = ANSWERS / f"{row_id}.product.run.json"
    made, missing, differ = maker.run_reference(row_id, run, info, marks, MARKED_BY)
    assert (missing, differ) == ([], [])
    assert made["markings"][0]["counts"] == counts
    assert sum(made["markings"][0]["how"].values()) == 90
    shipped = (BENCH / "reference" / f"{row_id}.json").read_text(encoding="utf-8")
    assert maker.dump(made) == shipped
    assert '"by_hand"' not in shipped
    for entry in made["answers"].values():
        assert len(entry["marks"]) == len(entry["by_reading"]) == 1
    # The list: the row answers, and its newest score is this reference's entry, key for key.
    listed = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
    (raw,) = (one for one in listed["rows"] if one["id"] == row_id)
    assert raw["status"] == readers.STATUS_ANSWERS
    entry = maker.score_entry(made, shipped_passages()["searches"]["product"])
    assert raw["scores"][-1] == entry
    assert list(raw["scores"][-1]) == list(entry)
    assert [score["product_path"] for score in raw["scores"]] == [False, True]
    # The row's memory figure is no smaller than the most its process held in that run.
    peak = json.loads(info.read_text(encoding="utf-8"))["memory"]["peak_resident_bytes"]
    assert peak <= raw["memory"]["peak_bytes"] < peak + 2**20
    held = check.reference(row_id)
    assert held is not None
    assert (held.product_path, held.passages) == (True, "product")


def test_the_reference_of_a_run_keeps_the_marks_its_texts_have(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    answers_file, info_file, answers = a_run(tmp_path)
    made, missing, differ = maker.run_reference(ROW, answers_file, info_file, None, "a test")
    assert (missing, differ) == ([], [])
    assert made["product_path"] is True
    assert made["made"] == "2026-11-27"
    assert made["path"] == "the app's own path, on a computer of a test"
    (marking,) = made["markings"]
    assert marking["by"] == "a test"
    # Every text is the stored run's: 17 have a mark in a file, the rule settled the rest there.
    assert marking["how"] == {
        "kept from the marks on file": 17,
        "kept from the stored run, where the rule settled it": 73,
    }
    stored = maker.stored_reference(ROW)
    for ident, entry in made["answers"].items():
        assert entry["sha256"] == sha256_text(answers[ident])
        assert entry["class"] == stored["answers"][ident]["class"]
        # One marking, and it is the newest of the stored run's two.
        assert entry["marks"] == stored["answers"][ident]["marks"][1:]
        assert entry["by_reading"] == stored["answers"][ident]["by_reading"][1:]
    assert marking["counts"] == stored["markings"][1]["counts"]
    # The check takes the file as it is written.
    target = tmp_path / "package" / "reference" / f"{ROW}.json"
    target.parent.mkdir(parents=True)
    target.write_text(maker.dump(made), encoding="utf-8")
    held = json.loads(target.read_text(encoding="utf-8"))
    assert set(held) == set(stored)
    assert held["format"] == check.FORMAT
    assert all(set(entry["marks"]) <= set(check.MARK_WORDS) for entry in held["answers"].values())


def test_a_text_nobody_marked_stops_the_reference_until_it_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    maker = script("make_bench_data")
    answers_file, info_file, _ = a_run(tmp_path, {"L01": NEW_TEXT, "L12": NEW_TEXT})
    made, missing, _ = maker.run_reference(ROW, answers_file, info_file, None, "a test")
    assert missing == ["L01", "L12"]
    assert made["answers"]["L01"]["marks"] == [None]
    assert made["markings"][0]["counts"] == {}
    out = tmp_path / "out" / "reference.json"
    words = ["reference", ROW, "--run", str(answers_file), "--by", "a test", "--out", str(out)]
    assert maker.main(words) == 1
    printed = capsys.readouterr().out
    assert "2 answers have no mark yet and have to be read: L01 L12" in printed
    assert "NOT WRITTEN." in printed
    assert not out.exists()

    # The marker's lines: a key, a mark, a note. A mark that differs from the file's is said.
    marks = tmp_path / "new-marks.tsv"
    lines = [
        "# key\tmark\tnote",
        f"{maker.key_of('L01', NEW_TEXT)}\twrong\tnonanswer",
        f"{maker.key_of('L12', NEW_TEXT)}\tinvented\tnonanswer",
        f"{maker.key_of('D07', STORED['D07'])}\twrong\tread again",
    ]
    marks.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert maker.main([*words, "--marks", str(marks)]) == 0
    printed = capsys.readouterr().out
    assert "a new mark differs from the mark on file: D07" in printed
    assert "wrong here, right in measurement.tsv" in printed
    held = json.loads(out.read_text(encoding="utf-8"))
    assert held["answers"]["L01"] == {
        "by_reading": [True],
        "class": "neither",
        "marks": ["wrong"],
        "sha256": sha256_text(NEW_TEXT),
    }
    assert held["answers"]["L12"]["marks"] == ["invented"]
    assert held["answers"]["D07"]["marks"] == ["wrong"]
    (marking,) = held["markings"]
    assert marking["how"]["read for this run"] == 3
    assert marking["source"].startswith("new-marks.tsv, then tests/data/answers/marks/")
    assert sum(count for name, count in marking["counts"].items() if "polish" not in name) == 90
    assert '"product_path": true' in printed  # the entry for the list is printed with it
    assert maker.main([*words, "--marks", str(marks)]) == 0
    assert "is this already" in capsys.readouterr().out

    # A question the documents hold no answer to cannot be marked right.
    marks.write_text(f"{maker.key_of('L12', NEW_TEXT)}\tright\t\n", encoding="utf-8")
    with pytest.raises(maker.CannotMake, match="L12 cannot have the mark 'right'"):
        maker.run_reference(ROW, answers_file, info_file, marks, "a test")
    # Who marked is written into the file, so it has to be said.
    assert maker.main([*words[:-4], "--out", str(out)]) == 2
    assert "--by says who marked" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("record", "words"),
    [
        ({"trial": True}, "a trial"),
        ({"stopped": "died"}, "a trial, or stopped"),
        ({"product_path": False}, "not made through the app's path"),
        ({"row": "another"}, "not of this row's file"),
        ({"file_sha256": "0" * 64}, "not of this row's file"),
    ],
)
def test_a_run_that_is_no_acceptance_run_makes_no_reference(
    tmp_path: Path, record: dict[str, Any], words: str
) -> None:
    maker = script("make_bench_data")
    answers_file, info_file, _ = a_run(tmp_path, **record)
    with pytest.raises(maker.CannotMake, match=words):
        maker.run_reference(ROW, answers_file, info_file, None, "a test")


def test_answers_that_are_not_what_the_run_recorded_make_no_reference(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    answers_file, info_file, _ = a_run(tmp_path)
    lines = answers_file.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])

    def rewritten(**changes: Any) -> None:
        text = json.dumps({**first, **changes}, ensure_ascii=False)
        answers_file.write_text("\n".join([text, *lines[1:]]) + "\n", encoding="utf-8")

    rewritten(answer=first["answer"] + " And more.")
    with pytest.raises(maker.CannotMake, match="L01 is not the text the run recorded"):
        maker.run_reference(ROW, answers_file, info_file, None, "a test")
    rewritten(**{"class": "declined"})
    with pytest.raises(maker.CannotMake, match="L01 does not have the class the rule gives"):
        maker.run_reference(ROW, answers_file, info_file, None, "a test")
    answers_file.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")
    with pytest.raises(maker.CannotMake, match="not the 90 questions in their order"):
        maker.run_reference(ROW, answers_file, info_file, None, "a test")


# -- the sheet a marker works from -----------------------------------------------------------------


def test_the_sheet_says_of_each_answer_what_a_marker_needs(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    data = check.bench()
    answers_file, _, _ = a_run(tmp_path / "run")
    made = maker.sheet(ROW, answers_file)
    assert made["counts"] == {
        maker.NOT_PUT: 0,
        maker.MARKED: 17,
        maker.MARKED_BY_KEY: 0,
        maker.BY_RULE: 73,
        maker.NEW: 0,
    }
    assert made["lines_of_marks_needed"] == 0
    assert set(made["status_words"]) == set(made["counts"])
    assert made["conventions"] == maker.conventions()
    entries = {entry["id"]: entry for entry in made["entries"]}
    assert list(entries) == list(data.questions)
    for ident, entry in entries.items():
        question = data.questions[ident]
        assert (entry["language"], entry["question"]) == (question["lang"], question["question"])
        assert entry["answer"] == STORED[ident]
        assert entry["class_by_the_rule"] == benchrule.klass(question, STORED[ident])
        assert entry["key"] == maker.key_of(ident, STORED[ident])
        # The passages are the ones the run names, in their order, as the model was given them.
        assert [passage["key"] for passage in entry["passages"]] == list(
            data.tables["benchmark"][ident]
        )
        assert [passage["text"] for passage in entry["passages"]] == [
            text.strip() for text in data.passages("benchmark", ident)
        ]
        if question["gold"] == "absent":
            assert (entry["has_answer"], entry["expected"]) == (False, None)
            assert entry["expected_in_the_passages"] is None
        else:
            assert (entry["has_answer"], entry["expected"]) == (True, question["gold"])
            assert isinstance(entry["expected_in_the_passages"], bool)
    assert sum(entry["expected_in_the_passages"] is True for entry in entries.values()) == 50
    # A text a marker read: the mark, the file it stands in, and the lines of every file.
    assert entries["D07"]["status"] == maker.MARKED
    assert entries["D07"]["marked_before"] == {
        "mark": "right",
        "from": "tests/data/answers/marks/measurement.tsv",
        "note": maker.marks_on_file()["measurement"][entries["D07"]["key"]][1],
        "read": True,
    }
    assert [line["file"] for line in entries["D07"]["marks_on_file"]] == [
        "measurement.tsv",
        "scout.tsv",
    ]
    assert entries["D07"]["stored_runs_word_for_word"] == [f"tests/data/answers/{ROW}.jsonl"]
    assert entries["D07"]["stored_run_of_this_row"]["marks"] == ["declined", "right"]
    # A text the rule settled in the stored run: nobody read it, and the sheet says so.
    assert entries["L01"]["status"] == maker.BY_RULE
    assert entries["L01"]["marked_before"]["mark"] == "right"
    assert entries["L01"]["marked_before"]["read"] is False
    assert entries["L01"]["needs_a_line_of_marks"] is False
    text = maker.sheet_markdown(made)
    for ident, entry in entries.items():
        assert f"## {ident} (" in text
        assert json.dumps(entry["answer"], ensure_ascii=False) in text
    assert "Expected: nothing; the documents hold no answer to this question." in text
    assert "Mark from before: right (tests/data/answers/marks/measurement.tsv)" in text


def test_the_sheet_tells_a_new_text_from_one_that_was_marked(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    shouted = STORED["D07"].upper()
    lower = STORED["L02"].lower()
    assert lower != STORED["L02"]
    answers_file, _, _ = a_run(
        tmp_path / "run", {"L04": NEW_TEXT, "D07": shouted, "L02": lower, "L12": NEW_TEXT}
    )
    # Other runs on file: one cannot be read, one gave the new text to two questions.
    others = tmp_path / "runs"
    (others / "a").mkdir(parents=True)
    (others / "b").mkdir()
    (others / "a" / "R1.jsonl").write_text(
        json.dumps({"id": "L03", "answer": NEW_TEXT}) + "\n" + "not a line of JSON\n",
        encoding="utf-8",
    )
    (others / "b" / "R1.jsonl").write_text(
        json.dumps({"id": "L12", "answer": f" {NEW_TEXT}\n"})
        + "\n"
        + json.dumps({"id": "L04", "answer": NEW_TEXT.upper()})
        + "\n",
        encoding="utf-8",
    )
    found = maker.stored_runs([others / "a", others / "b"], skip=[answers_file])
    assert found == {
        ("L12", benchrule.norm_ws(NEW_TEXT)): [("b/R1.jsonl", NEW_TEXT)],
        ("L04", benchrule.norm_ws(NEW_TEXT)): [("b/R1.jsonl", NEW_TEXT.upper())],
    }
    made = maker.sheet(ROW, answers_file, others=found)
    entries = {entry["id"]: entry for entry in made["entries"]}
    assert made["counts"] == {
        maker.NOT_PUT: 0,
        maker.MARKED: 16,
        maker.MARKED_BY_KEY: 1,
        maker.BY_RULE: 70,
        maker.NEW: 3,
    }
    # The mark of D07 was given to a text that differs in case: by its key only.
    assert entries["D07"]["status"] == maker.MARKED_BY_KEY
    assert entries["D07"]["stored_runs_word_for_word"] == []
    assert entries["D07"]["stored_runs_by_key_only"] == [f"tests/data/answers/{ROW}.jsonl"]
    assert entries["D07"]["marked_before"]["mark"] == "right"
    assert entries["D07"]["needs_a_line_of_marks"] is False
    # The rule settled L02 in the stored run for another spelling: this one is a new text.
    assert entries["L02"]["status"] == maker.NEW
    assert entries["L02"]["marked_before"] is None
    assert entries["L02"]["needs_a_line_of_marks"] is True
    assert entries["L02"]["stored_runs_by_key_only"] == [f"tests/data/answers/{ROW}.jsonl"]
    # A text another run gave word for word, which the rule leaves open: it has to be read.
    assert entries["L12"]["status"] == maker.NEW
    assert entries["L12"]["stored_runs_word_for_word"] == ["b/R1.jsonl"]
    assert entries["L04"]["status"] == maker.NEW
    assert entries["L04"]["stored_runs_by_key_only"] == ["b/R1.jsonl"]
    assert made["lines_of_marks_needed"] == 3
    # Keys of answers that were read again and left as they were are said beside the mark.
    again = maker.sheet(ROW, answers_file, others=found, reread=[entries["L03"]["key"]])
    assert again["entries"][2]["marked_before"]["read_again_and_left"] is True
    assert "read_again_and_left" not in entries["L03"]["marked_before"]


def test_a_question_that_was_not_put_to_the_model_is_counted_as_declined(tmp_path: Path) -> None:
    """The app's search found no passage: the model is not asked, and there is no text to read."""
    maker = script("make_bench_data")
    # W03 has an answer in the documents and a mark in a file; D13 has none and the rule's word.
    answers_file, info_file, _ = a_run(tmp_path, not_put=("W03", "D13"))
    made = maker.sheet(ROW, answers_file)
    assert made["counts"] == {
        maker.NOT_PUT: 2,
        maker.MARKED: 16,
        maker.MARKED_BY_KEY: 0,
        maker.BY_RULE: 72,
        maker.NEW: 0,
    }
    entries = {entry["id"]: entry for entry in made["entries"]}
    for ident in ("W03", "D13"):
        entry = entries[ident]
        assert (entry["status"], entry["answer"], entry["passages"]) == (maker.NOT_PUT, "", [])
        assert (entry["put_to_the_model"], entry["class_by_the_rule"]) == (False, "declined")
        assert entry["marked_before"]["mark"] == "declined"
        assert entry["marked_before"]["read"] is False
        assert entry["needs_a_line_of_marks"] is False
    assert "The search found no passage, so the model was not asked." in maker.sheet_markdown(made)
    held, missing, _ = maker.run_reference(ROW, answers_file, info_file, None, "a test")
    assert missing == []
    for ident in ("W03", "D13"):
        assert held["answers"][ident] == {
            "by_reading": [False],
            "class": "declined",
            "marks": ["declined"],
            "sha256": sha256_text(""),
        }
    assert held["markings"][0]["how"] == {
        "kept from the marks on file": 16,
        "kept from the stored run, where the rule settled it": 72,
        "not put to the model, because no passage was found": 2,
    }
    # An answer beside "not put" is no run of the app.
    lines = answers_file.read_text(encoding="utf-8").splitlines()
    first = {**json.loads(lines[0]), "put": False}
    answers_file.write_text(
        "\n".join([json.dumps(first, ensure_ascii=False), *lines[1:]]) + "\n", encoding="utf-8"
    )
    with pytest.raises(
        maker.CannotMake, match="L01 was not put to the model and yet has an answer"
    ):
        maker.run_reference(ROW, answers_file, info_file, None, "a test")
    with pytest.raises(
        maker.CannotMake, match="L01 was not put to the model and yet has an answer"
    ):
        maker.sheet(ROW, answers_file)


def test_the_sheet_is_written_outside_the_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    maker = script("make_bench_data")
    answers_file, _, _ = a_run(tmp_path / "run")
    inside = ROOT / "tests" / "data" / "answers" / "sheet.json"
    words = ["sheet", ROW, "--run", str(answers_file)]
    assert maker.main([*words, "--out", str(inside)]) == 2
    assert "write it outside the tree" in capsys.readouterr().err
    assert not inside.exists()
    out, text = tmp_path / "sheet" / "sheet.json", tmp_path / "sheet.md"
    assert maker.main([*words, "--out", str(out), "--markdown", str(text)]) == 0
    printed = capsys.readouterr().out
    assert "  0  new" in printed
    assert "  0  answers need a line of marks" in printed
    assert json.loads(out.read_text(encoding="utf-8"))["row"] == ROW
    assert text.read_text(encoding="utf-8").startswith(f"# Marking sheet: {ROW}, ")


# -- the row's own run on the app's passages -------------------------------------------------------

PRODUCT_RUN = ANSWERS / f"{ROW}.product.jsonl"
"""The row's 90 answers on the app's own passages, through the app's own path, with the record
of that run beside them: what ``make_reference.py ROW --table product`` wrote on 2026-11-27."""


def test_the_rows_run_on_the_apps_own_passages_is_on_file_as_it_was_made() -> None:
    maker = script("make_bench_data")
    runner = script("make_reference")
    data = check.bench()
    listed = readers.load()
    row = next(one for one in listed.rows if one.id == ROW)
    rows = maker.answers_of(PRODUCT_RUN)
    record = json.loads(
        PRODUCT_RUN.with_name(f"{ROW}.product.run.json").read_text(encoding="utf-8")
    )
    assert [one["id"] for one in rows] == list(data.questions)
    assert (record["row"], record["file_sha256"]) == (ROW, row.file.sha256)
    assert (record["product_path"], record["passages"], record["trial"]) == (True, "product", False)
    assert (record["asked"], record["answered"], record["stopped"]) == (90, 90, None)
    assert listed.engine(record["engine"]) is not None
    assert record["decoding"] == {
        "max_new_tokens": row.decoding.max_new_tokens,
        "repeat_penalty": row.decoding.repeat_penalty,
        "context_tokens": row.decoding.context_tokens,
        "temperature": row.decoding.temperature,
    }
    assert record["prompt"] == row.prompt.id
    # The three questions the app's search finds nothing for were not put to the model.
    assert record["not_put"] == ["W06", "W13", "U13"]
    assert record["cut"] == []
    for one in rows:
        said = record["answers"][one["id"]]
        question = data.questions[one["id"]]
        assert one["hits"] == list(data.tables["product"][one["id"]])
        assert one["answer"] == one["answer"].strip()
        assert sha256_text(one["answer"]) == said["sha256"]
        assert benchrule.klass(question, one["answer"]) == one["class"] == said["class"]
        assert one["put"] is (one["id"] not in record["not_put"])
        assert one["cut"] is (one["id"] in record["cut"])
        if not one["put"]:
            assert one["answer"] == ""
    # By the rule, and the three bars of decision X1 (45 right, 15 of the 18 declined, 19 open).
    classes = {one["id"]: one["class"] for one in rows}
    assert runner.counts_by_rule(classes, data.questions) == record["by_rule"]["all"]
    assert record["by_rule"]["all"] == {
        "right": 46,
        "declined": 10,
        "open": 16,
        "absent_declined": 16,
        "absent_open": 2,
    }
    assert record["bars"] == runner.bars_of(row, None)
    assert runner.bars_met(record["by_rule"]["all"], record["bars"]) == record["bars_met"]
    assert record["bars_met"] == {
        "right_at_least": True,
        "absent_declined_at_least": True,
        "open_at_most": True,
    }
    # How many answers are word for word those of the stored run on the benchmark's passages.
    same = [one["id"] for one in rows if one["answer"] == STORED[one["id"]]]
    assert len(same) == 70
    # The memory figure of the row (decision L4.11): the most the model's process held, in bytes.
    peak = record["memory"]["peak_resident_bytes"]
    assert peak == 4_499_714_048
    measured = dataclasses.replace(row, memory=dataclasses.replace(row.memory, peak_bytes=peak))
    assert readers.fits(measured, 16 * readers.GIB, listed.budget_gb)
    # The sheet a marker works from says of each of these answers what is on file about it.
    # Without the other stored runs at hand, 17 texts are not the stored run's and have no mark.
    made = maker.sheet(ROW, PRODUCT_RUN)
    assert made["counts"] == {
        maker.NOT_PUT: 3,
        maker.MARKED: 12,
        maker.MARKED_BY_KEY: 0,
        maker.BY_RULE: 58,
        maker.NEW: 17,
    }
    assert made["lines_of_marks_needed"] == 17
    # When this run has become the package's reference, the two say the same.
    held = check.reference(ROW)
    assert held is not None
    if held.product_path:
        assert held.passages == "product"
        assert {ident: entry.sha256 for ident, entry in held.answers.items()} == {
            one["id"]: sha256_text(one["answer"]) for one in rows
        }
        assert {ident: entry.klass for ident, entry in held.answers.items()} == classes
        assert row.memory.peak_bytes == peak


# -- the run through the app's own path ------------------------------------------------------------


@pytest.fixture
def scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """A made-up engine, list and model file, and the stand-in that gives the stored answers."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    made = Scene(tmp_path, monkeypatch)
    made.table(texts=STORED)
    monkeypatch.setattr(readers, "load", lambda: made.listed)
    monkeypatch.setattr(check.Machine, "here", classmethod(lambda cls: made.machine))
    return made


def stored_as_reference(scene: Scene) -> check.Reference:
    """The stored run as a reference of the made-up file, as the package held it at first."""
    data = check.bench()
    answers = {
        ident: check.ReferenceAnswer(
            sha256_text(text), benchrule.klass(data.questions[ident], text), ("right",)
        )
        for ident, text in STORED.items()
    }
    return check.Reference(
        row=scene.row.id,
        file_sha256=scene.row.file.sha256,
        engine="0.3.38",
        passages="benchmark",
        product_path=False,
        answers=answers,
    )


def test_the_run_is_made_with_the_checks_own_functions_and_writes_its_two_files(
    scene: Scene,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = script("make_reference")
    data = check.bench()
    monkeypatch.setattr(check, "reference", lambda row_id: stored_as_reference(scene))
    out = tmp_path / "out"
    assert runner.main([ROW, "--table", "benchmark", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "90 questions, 3 without a passage (put all the same)" in printed
    assert (
        "by the rule: 48 right, 10 declined, 14 open of the questions with an answer; "
        "16 declined, 2 open of those without"
    ) in printed
    assert "90 in the same class, 90 texts word for word" in printed
    # The bars of decision X1 are the row's stored numbers less three, less one, plus three.
    assert "bar: right at least 45: 48, met" in printed
    assert "bar: absent declined at least 15: 16, met" in printed
    assert "bar: open at most 19: 16, met" in printed
    assert printed.rstrip().endswith("THE BARS ARE MET.")
    assert f"the model's process held at most {4 * 1024**3} bytes" in printed

    lines = (out / f"{ROW}.benchmark.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    assert [one["id"] for one in rows] == list(data.questions)
    for one in rows:
        assert list(one) == ["id", "answer", "hits", "class", "put", "cut"]
        assert one["answer"] == STORED[one["id"]].strip()
        assert one["hits"] == list(data.tables["benchmark"][one["id"]])
        assert one["class"] == benchrule.klass(data.questions[one["id"]], one["answer"])
        assert (one["put"], one["cut"]) == (True, False)
    record = json.loads((out / f"{ROW}.benchmark.run.json").read_text(encoding="utf-8"))
    assert record["row"] == ROW
    assert record["file_sha256"] == scene.row.file.sha256
    assert (record["product_path"], record["passages"], record["trial"]) == (
        True,
        "benchmark",
        False,
    )
    assert (record["asked"], record["answered"], record["stopped"]) == (90, 90, None)
    assert record["by_rule"]["all"] == {
        "right": 48,
        "declined": 10,
        "open": 14,
        "absent_declined": 16,
        "absent_open": 2,
    }
    assert record["by_rule"]["draw30"] == {
        "right": 17,
        "declined": 4,
        "open": 5,
        "absent_declined": 4,
        "absent_open": 0,
    }
    assert record["bars"] == {
        "right_at_least": 45,
        "absent_declined_at_least": 15,
        "open_at_most": 19,
    }
    assert set(record["bars_met"].values()) == {True}
    assert record["memory"] == {"peak_resident_bytes": 4 * 1024**3, "footprint_bytes": "not known"}
    assert record["against_the_package"] == {
        "passages": "benchmark",
        "product_path": False,
        "same_class": 90,
        "same_text": 90,
    }
    assert record["decoding"]["max_new_tokens"] == scene.row.decoding.max_new_tokens
    assert record["prompt"] == scene.row.prompt.id
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", record["made"])
    assert {ident: entry["sha256"] for ident, entry in record["answers"].items()} == {
        ident: sha256_text(text.strip()) for ident, text in STORED.items()
    }
    # The process was started once, as the app starts it.
    assert len(scene.starts()) == 1
    # The script that makes a reference and a sheet takes the two files as they are written.
    maker = script("make_bench_data")
    made, missing, differ = maker.run_reference(
        ROW, out / f"{ROW}.benchmark.jsonl", out / f"{ROW}.benchmark.run.json", None, "a test"
    )
    assert (missing, differ) == ([], [])
    assert (made["file_sha256"], made["engine"]) == (scene.row.file.sha256, record["engine"])
    assert made["path"] == record["path"]
    assert {ident: entry["sha256"] for ident, entry in made["answers"].items()} == {
        ident: entry["sha256"] for ident, entry in record["answers"].items()
    }
    assert maker.sheet(ROW, out / f"{ROW}.benchmark.jsonl")["counts"][maker.NEW] == 0


def test_on_the_apps_own_passages_a_question_without_one_is_not_put(
    scene: Scene, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = script("make_reference")
    data = check.bench()
    out = tmp_path / "out"
    code = runner.main([ROW, "--table", "product", "--out", str(out)])
    printed = capsys.readouterr().out
    assert "90 questions, 3 without a passage (not put to the model)" in printed
    # The package's reference is of another file than the made-up one: nothing is compared.
    assert "against the package's reference" not in printed
    rows = [
        json.loads(line)
        for line in (out / f"{ROW}.product.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    record = json.loads((out / f"{ROW}.product.run.json").read_text(encoding="utf-8"))
    assert record["against_the_package"] is None
    assert record["not_put"] == ["W06", "W13", "U13"]
    for one in rows:
        assert one["hits"] == list(data.tables["product"][one["id"]])
        if one["id"] in record["not_put"]:
            assert (one["answer"], one["class"], one["put"]) == ("", "declined", False)
        else:
            assert (one["answer"], one["put"]) == (STORED[one["id"]].strip(), True)
    classes = Counter((data.questions[one["id"]]["gold"] == "absent", one["class"]) for one in rows)
    assert record["by_rule"]["all"] == {
        "right": classes[(False, "right")],
        "declined": classes[(False, "declined")],
        "open": classes[(False, "neither")],
        "absent_declined": classes[(True, "declined")],
        "absent_open": classes[(True, "neither")],
    }
    assert code == (0 if all(record["bars_met"].values()) else 1)


def test_the_option_name_language_builds_each_prompt_as_the_app_does(
    scene: Scene,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Decision R2: ``--name-language`` tells the model the language the app's rule decides
    from the question and its passages; left out, the prompt names none, as stored runs did."""
    from wdva.gate import answer as answer_rules
    from wdva.gate import language

    runner = script("make_reference")
    data = check.bench()
    told: dict[str, str | None] = {}
    build = answer_rules.build_prompt

    def noted(row: Any, question: str, texts: Any, **kwargs: Any) -> Any:
        told[question] = kwargs.get("language")
        return build(row, question, texts, **kwargs)

    monkeypatch.setattr(answer_rules, "build_prompt", noted)
    words = [ROW, "--table", "product", "--first", "90"]
    runner.main([*words, "--out", str(tmp_path / "plain")])
    assert "the prompt names the language" not in capsys.readouterr().out
    assert set(told.values()) == {None}
    plain = json.loads(
        (tmp_path / "plain" / f"{ROW}.product.first-90.run.json").read_text(encoding="utf-8")
    )
    assert plain["language_named"] is False
    assert "language" not in plain["path"]
    told.clear()
    runner.main([*words, "--out", str(tmp_path / "named"), "--name-language"])
    assert "the prompt names the language" in capsys.readouterr().out
    named = json.loads(
        (tmp_path / "named" / f"{ROW}.product.named.first-90.run.json").read_text(encoding="utf-8")
    )
    # Its files have names of their own, so that one --out can hold both runs.
    assert sorted(path.name for path in (tmp_path / "named").iterdir()) == [
        f"{ROW}.product.named.first-90.jsonl",
        f"{ROW}.product.named.first-90.run.json",
    ]
    assert named["language_named"] is True
    assert named["path"].endswith("the prompt names the question's language as the app's does")
    put = [ident for ident in data.questions if data.tables["product"][ident]]
    assert len(told) == len(put)
    for ident in put:
        question = data.questions[ident]["question"]
        assert told[question] == language.question_language(
            question, data.passages("product", ident)
        )
        assert told[question] == data.questions[ident]["lang"], ident
    assert Counter(told.values()) == Counter(data.questions[ident]["lang"] for ident in put)


def test_a_reference_says_whether_its_run_named_the_language(tmp_path: Path) -> None:
    """Finding F4 of the b7 review: the reference carries ``language_named`` of its run, so
    that the check asks as that run asked. A run that named none leaves the key out, so the
    shipped references stay as they are."""
    maker = script("make_bench_data")
    answers_file, info_file, _ = a_run(tmp_path / "plain")
    made, missing, _ = maker.run_reference(ROW, answers_file, info_file, None, MARKED_BY)
    assert missing == []
    assert "language_named" not in made
    answers_file, info_file, _ = a_run(tmp_path / "named", language_named=True)
    made, _, _ = maker.run_reference(ROW, answers_file, info_file, None, MARKED_BY)
    assert made["language_named"] is True
    path = tmp_path / "reference.json"
    path.write_text(json.dumps(made), encoding="utf-8")
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(check, "BENCH_DIR", tmp_path / "bench")
        (tmp_path / "bench" / "reference").mkdir(parents=True)
        (tmp_path / "bench" / "reference" / f"{ROW}.json").write_text(
            json.dumps(made), encoding="utf-8"
        )
        check.reference.cache_clear()
        held = check.reference(ROW)
        assert held is not None
        assert held.language_named is True
    finally:
        monkey.undo()
        check.reference.cache_clear()
    shipped = check.reference(ROW)
    assert shipped is not None
    assert shipped.language_named is False


def test_a_missed_bar_is_said_and_ends_with_status_1(
    scene: Scene, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = script("make_reference")
    words = [ROW, "--table", "benchmark", "--out", str(tmp_path / "out")]
    assert runner.main([*words, "--bars", "49,16,16"]) == 1
    printed = capsys.readouterr().out
    assert "bar: right at least 49: 48, MISSED" in printed
    assert "bar: absent declined at least 16: 16, met" in printed
    assert "bar: open at most 16: 16, met" in printed
    assert printed.rstrip().endswith("A BAR IS MISSED.")
    record = json.loads(
        (tmp_path / "out" / f"{ROW}.benchmark.run.json").read_text(encoding="utf-8")
    )
    assert record["bars_met"] == {
        "right_at_least": False,
        "absent_declined_at_least": True,
        "open_at_most": True,
    }
    assert runner.main([*words, "--bars", "48,17,16"]) == 1
    assert "bar: absent declined at least 17: 16, MISSED" in capsys.readouterr().out
    assert runner.main([*words, "--bars", "48,16,15"]) == 1
    assert "bar: open at most 15: 16, MISSED" in capsys.readouterr().out
    assert runner.main([*words, "--bars", "many"]) == 2
    assert "--bars takes three whole numbers" in capsys.readouterr().err


def test_a_trial_of_the_first_questions_is_never_a_reference(
    scene: Scene, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = script("make_reference")
    out = tmp_path / "out"
    words = [ROW, "--table", "benchmark", "--out", str(out)]
    assert runner.main([*words, "--first", "3"]) == 0
    printed = capsys.readouterr().out
    assert printed.rstrip().endswith(
        "A TRIAL of the first 3 questions; the bars say nothing about it."
    )
    assert sorted(path.name for path in out.iterdir()) == [
        f"{ROW}.benchmark.first-3.jsonl",
        f"{ROW}.benchmark.first-3.run.json",
    ]
    record = json.loads((out / f"{ROW}.benchmark.first-3.run.json").read_text(encoding="utf-8"))
    assert (record["trial"], record["asked"], record["answered"]) == (True, 3, 3)
    assert runner.main([*words, "--first", "0"]) == 2
    assert runner.main([*words, "--first", "91"]) == 2
    assert "--first takes a number from 1 to 90" in capsys.readouterr().err


def test_a_process_that_stops_while_answering_leaves_no_run(
    scene: Scene, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = script("make_reference")
    data = check.bench()
    fifth = list(data.questions)[4]
    scene.table(
        texts=STORED,
        answers={
            f"Question: {data.questions[fifth]['question']}": {
                "behaviour": {"die_after_request": True}
            }
        },
    )
    out = tmp_path / "out"
    assert runner.main([ROW, "--table", "benchmark", "--out", str(out)]) == 1
    printed = capsys.readouterr().out
    assert "NOT A RUN: the model's process stopped while answering: died." in printed
    assert "THE BARS ARE MET." not in printed
    record = json.loads((out / f"{ROW}.benchmark.run.json").read_text(encoding="utf-8"))
    assert (record["asked"], record["answered"], record["stopped"]) == (90, 4, "died")
    assert record["memory"] == {"peak_resident_bytes": None, "footprint_bytes": None}
    maker = script("make_bench_data")
    with pytest.raises(maker.CannotMake, match="stopped"):
        maker.run_reference(
            ROW,
            out / f"{ROW}.benchmark.jsonl",
            out / f"{ROW}.benchmark.run.json",
            None,
            "a test",
        )


def test_what_keeps_the_run_from_being_made_ends_with_status_2(
    scene: Scene,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = script("make_reference")
    out = tmp_path / "out"
    assert runner.main(["no-such-row", "--table", "product", "--out", str(out)]) == 2
    assert "the list has no row 'no-such-row'" in capsys.readouterr().err
    words = [ROW, "--table", "product", "--out", str(out)]
    assert runner.main([*words, "--file", str(tmp_path / "nothing.gguf")]) == 2
    assert "there is no file" in capsys.readouterr().err
    # Another engine than the listed one: no process is started.
    (scene.packages / "llama_cpp" / "lib" / "libllama.so").write_bytes(b"other bytes")
    assert runner.main(words) == 2
    assert "the engine is not the listed one, ready to run" in capsys.readouterr().err
    assert scene.starts() == []
    assert not out.exists()


def test_the_bars_of_a_row_come_from_its_oldest_score() -> None:
    runner = script("make_reference")
    row = next(one for one in readers.load().rows if one.id == ROW)
    assert runner.bars_of(row, None) == {
        "right_at_least": 45,
        "absent_declined_at_least": 15,
        "open_at_most": 19,
    }
    assert runner.bars_of(row, "44,17,6") == {
        "right_at_least": 44,
        "absent_declined_at_least": 17,
        "open_at_most": 6,
    }
    with pytest.raises(runner.CannotRun, match="no score to take the bars from"):
        runner.bars_of(dataclasses.replace(row, scores=()), None)
    met = runner.bars_met(
        {"right": 45, "declined": 9, "open": 18, "absent_declined": 15, "absent_open": 1},
        runner.bars_of(row, None),
    )
    assert set(met.values()) == {True}


def test_the_run_script_builds_no_prompt_and_judges_no_answer_of_its_own() -> None:
    """It asks with ``check.ask`` and classes with ``check.classify``, as the check does."""
    source = (ANSWERS / "make_reference.py").read_text(encoding="utf-8")
    assert "check.ask(" in source
    assert "check.classify(" in source
    assert "reading.ReaderProcess(" in source
    for own in ("build_prompt", ".answer(", "llama_cpp", "judge_rule", "is_pure_decline"):
        assert own not in source, own


def test_neither_script_says_that_people_marked() -> None:
    """Decision L5: AI models read and marked every answer; no text may say otherwise."""
    for path in sorted(ANSWERS.glob("*.py")) + sorted((ANSWERS / "marks").glob("*.tsv")):
        text = path.read_text(encoding="utf-8").casefold()
        for words in ("a person", "people", "human", "by a lawyer", "by a doctor"):
            assert words not in text, (path.name, words)
    assert "AI models" in (ANSWERS / "make_bench_data.py").read_text(encoding="utf-8")


# -- the second set of Polish questions ---------------------------------------------------------


def test_the_second_polish_set_is_apart_from_the_90() -> None:
    """Decisions P4 and Q2: its own file, its own vault, and the 90 as they were."""
    data, second = check.bench(), check.bench_pl2()
    assert len(second.questions) == 55
    absent = [ident for ident, one in second.questions.items() if one["gold"] == "absent"]
    assert (55 - len(absent), len(absent)) == (45, 10)
    assert not set(second.questions) & set(data.questions)
    assert {one["lang"] for one in second.questions.values()} == {"pl"}
    named = {doc for one in second.questions.values() for doc in one["doc"].split("+")}
    assert named - {"absent"} <= set(check.PL2_DOCUMENTS)
    for name in check.PL2_DOCUMENTS:
        assert (check.CORPUS_DIR / f"{name}.txt").is_file()
    assert second.draw == ()
    assert set(second.tables) == {"product"}
    # The passages of the 90 are of their six documents only, and the two new ones are in none.
    assert {key.rsplit(".", 1)[0] for key in data.texts} == set(check.DOCUMENTS)
    assert {key.rsplit(".", 1)[0] for key in second.texts} == set(check.PL2_DOCUMENTS)
    for keys in data.tables["product"].values():
        assert all(key.rsplit(".", 1)[0] in check.DOCUMENTS for key in keys)
    # The two old Polish documents are cut the same in either set.
    for key, text in second.texts.items():
        if key.startswith(("umowa.", "wypis.")):
            assert data.texts[key] == text


def test_the_documents_of_each_set_are_cut_as_the_app_cuts_them() -> None:
    maker = script("make_bench_data")
    assert maker.DOCUMENTS == check.DOCUMENTS
    assert maker.PL2_DOCUMENTS == check.PL2_DOCUMENTS
    assert maker.cut_texts(check.DOCUMENTS) == shipped_passages()["texts"]
    held = json.loads((BENCH / "passages-pl2.json").read_text(encoding="utf-8"))
    assert maker.cut_texts(check.PL2_DOCUMENTS) == held["texts"]
    assert held["cut"] == shipped_passages()["cut"]


def test_the_shipped_passages_of_the_second_set_are_what_the_gate_returns(
    tmp_path: Path,
) -> None:
    """A new vault with the four Polish documents and nothing else, every question through the
    gate; the shipped file is exactly what the script makes."""
    maker = script("make_bench_data")
    made = maker.pl2_passages(tmp_path / "vault")
    held = json.loads((BENCH / "passages-pl2.json").read_text(encoding="utf-8"))
    # Two questions have passages of equal score, which the gate orders by the documents'
    # ids, and a new vault gives its documents new ids: there the order, and for P2-N11 the
    # third passage, may be another. Every other question has its passages exactly.
    tied = {
        "P2-N11": {"najem.5", "wypis.5", "poradnia.5", "umowa.2"},
        "P2-W04": {"wypis.5", "poradnia.5", "umowa.2"},
    }
    for ident, keys in tied.items():
        assert (
            made["product"][ident][: 2 if ident == "P2-N11" else 1]
            == (held["product"][ident][: 2 if ident == "P2-N11" else 1])
        )
        assert set(made["product"][ident]) | set(held["product"][ident]) <= keys
        made["product"][ident] = held["product"][ident]
    assert made == held
    assert "the four Polish documents" in held["searches"]["product"]
    table = held["product"]
    assert all(len(keys) <= 3 and len(set(keys)) == len(keys) for keys in table.values())
    assert sorted(ident for ident, keys in table.items() if not keys) == ["P2-N03"]
    data = check.bench_pl2()
    assert {ident: list(keys) for ident, keys in data.tables["product"].items()} == table


def test_a_run_on_the_second_set_names_its_files_and_takes_given_bars(
    scene: Scene, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = script("make_reference")
    data = check.bench_pl2()
    out = tmp_path / "out"
    words = [ROW, "--set", "pl2", "--table", "product", "--out", str(out)]
    # Without bars, or on the benchmark's passages, which the set does not have: no run.
    assert runner.main(words) == 2
    assert "--set pl2 takes --table product and --bars" in capsys.readouterr().err
    assert runner.main([*words[:3], "--table", "benchmark", "--out", str(out), "--bars", "1,1,9"])
    assert scene.starts() == []
    code = runner.main([*words, "--bars", "0,0,55"])
    printed = capsys.readouterr().out
    assert code == 0
    assert "55 questions, 1 without a passage (not put to the model)" in printed
    assert "against the package's reference" not in printed
    assert sorted(path.name for path in out.iterdir()) == [
        f"{ROW}.pl2.product.jsonl",
        f"{ROW}.pl2.product.run.json",
    ]
    rows = [
        json.loads(line)
        for line in (out / f"{ROW}.pl2.product.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [one["id"] for one in rows] == list(data.questions)
    for one in rows:
        assert one["hits"] == list(data.tables["product"][one["id"]])
    record = json.loads((out / f"{ROW}.pl2.product.run.json").read_text(encoding="utf-8"))
    assert (record["questions"], record["passages"], record["asked"]) == (
        "questions-pl2.jsonl",
        "product",
        55,
    )
    assert record["not_put"] == ["P2-N03"]
    assert record["by_rule"]["draw30"] is None
    assert record["against_the_package"] is None
    assert len(scene.starts()) == 1


# -- the runs of the Polish questions and their marks (decision R6) ------------------------------

BIELIK = "bielik-minitron-7b-v3.0-instruct.q4_k_m"
GEMMA = "gemma-4-e4b-it.q4_0"
PHI = "phi-4-mini-instruct.q4_k_m"
MARKED_RUNS: dict[str, tuple[str, str, str, str, dict[str, int]]] = {
    # The run's files (``STEM.jsonl``, ``STEM.run.json``), its marks file under ``marks/``, the
    # SHA-256 of the three, and what the marks count to. pl2: the 55 of the second Polish set,
    # 45 with an answer; "named": the prompt named the language to answer in, as the app's does.
    f"{PHI}.pl2.product": (
        "c951dd0310feba81680ba54b304e25d1fe809a1b76aa79ac151db711a76f3163",
        "b82ae94158050a2f2214c257e5deae8c6f35200b6573b5979fe88eba6621dfc0",
        f"pl2.{PHI}.tsv",
        "00bf0fdef5b503f894c84faf931f57cd37b73baf269b1ff2b9de32199022906c",
        {"right": 31, "wrong": 7, "declined": 7, "absent_declined": 6, "invented": 4},
    ),
    f"{GEMMA}.pl2.product": (
        "986b0ea645b1a89f57306ed23c01df174c8b15c18197b565014355636528e0d6",
        "70d43d8ed0a4157fa70360ddc460ddd3d7fb5f46ffed896bdaa276b25483d572",
        f"pl2.{GEMMA}.tsv",
        "6204f81a43732ebc9c91282c53833d22b8ac1e47cd3daa4e2aecee10e513d57b",
        {"right": 32, "declined": 13, "absent_declined": 9, "invented": 1},
    ),
    f"{BIELIK}.pl2.product": (
        "594128e483bed719f3ed92cda2b3c178be551ca1027f4a5cc01c8c157586be6f",
        "6be1e110ae5f1c705b67938cd63f176ec24b3cae72dfae007d9a9cb0ce0fdd98",
        f"pl2.{BIELIK}.tsv",
        "e3050bb3bc586dc00d66b5800f650948818f05319711c9a67cf8141ec514e88f",
        {"right": 33, "wrong": 2, "declined": 10, "absent_declined": 7, "invented": 3},
    ),
    f"{GEMMA}.pl2.product.named": (
        "f5bb56a25ba6d710e348ed765159e6e79589224805c23ea4806078174bc6c126",
        "acbf26771006e1cf7148a7a57c9f74959ec329458ff5ac8478ce550270971c50",
        f"pl2.named.{GEMMA}.tsv",
        "2ae76f8b0a1b4ebaa469b1b403e8e2103f91792fd8f83454ee17b5732386e94a",
        {"right": 32, "declined": 13, "absent_declined": 9, "invented": 1},
    ),
    f"{BIELIK}.pl2.product.named": (
        "512c1d5527951f06962c49e8dbca2b96a0780f8e328c458a4bc77ae77f9fb935",
        "dab33387480dc00557243ef85a72f91674fc3e8475bf46bf80b879d8ff57193c",
        f"pl2.named.{BIELIK}.tsv",
        "7ad529c2d5d716a3d4451ee88f90fea75306272c29fadfef9b0011fb598db387",
        {"right": 32, "wrong": 3, "declined": 10, "absent_declined": 6, "invented": 4},
    ),
    f"{BIELIK}.product.named": (
        "58d980f5e7d24cd7ec32d5f1bf18a5276a58d317b47672f67a2bd767395ed595",
        "8ebe9dd3043e8a359cb91588efd147f4b99aa07c6f8ffdfe3bea85339012c85b",
        f"product.named.{BIELIK}.tsv",
        "0b3bf7f6cc1c40883fd8934ad23a64a9b4f5f49ad77f2df2769155e7cf094f5f",
        {"right": 49, "wrong": 7, "declined": 16, "absent_declined": 18, "polish_right_of_24": 15},
    ),
}
"""The marked runs on record beside the references' runs: byte copies, kept as records."""


def not_in_polish(rows: list[dict[str, Any]], questions: Mapping[str, Any]) -> list[str]:
    """The ids of the answers to Polish questions that are in English, by the app's own rule.

    A bare "NOT FOUND", the prompt's own words for a decline, is counted apart and not here.
    """
    from wdva.gate import language

    return [
        one["id"]
        for one in rows
        if one["put"]
        and questions[one["id"]]["lang"] == "pl"
        and one["answer"].strip() != "NOT FOUND"
        and language.language_of(one["answer"]) == "en"
    ]


@pytest.mark.parametrize("stem", sorted(MARKED_RUNS))
def test_a_marked_run_on_record_is_the_one_its_marks_were_given_to(stem: str) -> None:
    """Decision R6: each run's files and marks are pinned, every answer has one mark that its
    question allows, and the marks count to what the guide says."""
    maker = script("make_bench_data")
    run_sha, info_sha, marks_name, marks_sha, counts = MARKED_RUNS[stem]
    run, info_file = ANSWERS / f"{stem}.jsonl", ANSWERS / f"{stem}.run.json"
    marks_file = ANSWERS / "marks" / marks_name
    assert hashlib.sha256(run.read_bytes()).hexdigest() == run_sha
    assert hashlib.sha256(info_file.read_bytes()).hexdigest() == info_sha
    assert hashlib.sha256(marks_file.read_bytes()).hexdigest() == marks_sha
    pl2 = ".pl2." in stem
    data = check.bench_pl2() if pl2 else check.bench()
    rows = maker.answers_of(run)
    info = json.loads(info_file.read_text(encoding="utf-8"))
    row_id = stem.split(".pl2.")[0] if pl2 else stem.removesuffix(".product.named")
    assert info["row"] == row_id
    assert info["questions"] == ("questions-pl2.jsonl" if pl2 else "questions.jsonl")
    assert info["passages"] == "product"
    assert info.get("language_named", False) is stem.endswith(".named")
    assert [one["id"] for one in rows] == list(data.questions)
    assert {ident: entry["sha256"] for ident, entry in info["answers"].items()} == {
        one["id"]: sha256_text(one["answer"]) for one in rows
    }
    marks = maker.read_marks(marks_file)
    assert len(marks) == len(rows)
    given: dict[str, str] = {}
    for one in rows:
        mark, _note = marks[maker.key_of(one["id"], one["answer"])]
        assert mark in maker._allowed(data.questions[one["id"]]), one["id"]
        given[one["id"]] = mark
    found = maker.counts_of_marks(given, data.questions)
    if pl2:
        del found["polish_right_of_24"]  # all 55 are Polish; the 24 are those of the 90
    assert found == counts
    # Who marked (decision L5).
    head = marks_file.read_text(encoding="utf-8").splitlines()[0]
    assert "AI model that built nothing of this" in head


def test_bielik_does_not_meet_the_bars_to_answer_and_stays_measured() -> None:
    """Decision R2, applied to the marks on record of the runs whose prompt named the language:
    Bielik may answer only if its declines are in Polish, it invents no more than 3 of the 10
    pl2 questions without an answer, and it keeps its stored counts on the 90 (bars 46, 16,
    14). It declined in English (10 on pl2, 9 on the 90) and invented 4, so it is "measured"."""
    maker = script("make_bench_data")
    pl2 = maker.answers_of(ANSWERS / f"{BIELIK}.pl2.product.named.jsonl")
    ninety = maker.answers_of(ANSWERS / f"{BIELIK}.product.named.jsonl")
    english = not_in_polish(pl2, check.bench_pl2().questions)
    assert len(english) == 10
    english_90 = not_in_polish(ninety, check.bench().questions)
    assert len(english_90) == 9
    by_id = {one["id"]: one for one in pl2 + ninety}
    assert {by_id[ident]["class"] for ident in english + english_90} == {"declined"}
    pl2_counts = MARKED_RUNS[f"{BIELIK}.pl2.product.named"][4]
    assert pl2_counts["invented"] == 4 > 3
    counts = MARKED_RUNS[f"{BIELIK}.product.named"][4]
    met_90 = (
        counts["right"] >= 46
        and counts["absent_declined"] >= 16
        and counts["wrong"] + counts.get("invented", 0) <= 14
    )
    assert met_90  # the 90's bars are met by marks; the Polish conditions are not
    # The English row on the same prompt: no answer to a Polish question in English.
    gemma = maker.answers_of(ANSWERS / f"{GEMMA}.pl2.product.named.jsonl")
    assert not_in_polish(gemma, check.bench_pl2().questions) == []
    (row,) = (one for one in readers.load().rows if one.id == BIELIK)
    assert row.status == "measured"
    assert not readers.may_answer(row)
    assert check.reference(BIELIK) is None
