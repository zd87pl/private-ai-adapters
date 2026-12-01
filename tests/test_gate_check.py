"""The check of answers on a computer: its last lines, its arithmetic and what it writes.

No test here needs the engine or a model. The process that runs the model is
the stand-in of ``reader_stand_in.py``, which answers from a table; the engine
is a few made-up files in a folder, held against a made-up list; the model
file is a few kilobytes that no engine could load. The answers the stand-in
gives are the stored ones of the project's own run, so that an untouched run
agrees with its reference on every question.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from collections import Counter
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from tests import reader_stand_in
from tests.test_gate_static import imports_of, is_or_under
from wdva import cli
from wdva.gate import answer, benchrule, check, enginesetup, modelstore, readers, reading
from wdva.gate.check import Judged, Machine, Result, Try
from wdva.gate.errors import GateError
from wdva.gate.readers import GIB, Readers, Row

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

ROOT = Path(__file__).resolve().parent.parent
ANSWERS = ROOT / "tests" / "data" / "answers"
SHIPPED: dict[str, Any] = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
ROW_ID: str = SHIPPED["rows"][0]["id"]
REFERENCE_ANSWERS = ANSWERS / f"{ROW_ID}.product.jsonl"
"""The answer texts of the run the package's reference for the row was made from: the run on the
product's own passages through the app's own path. The package ships their hashes only."""
STORED: dict[str, str] = {
    entry["id"]: entry["answer"]
    for entry in map(json.loads, REFERENCE_ANSWERS.read_text(encoding="utf-8").splitlines())
}
"""Those texts, by question."""

BODY = b"".join(hashlib.sha256(bytes([n])).digest() for n in range(160))
"""5,120 bytes that are no model file."""
VERSION = "9.9.9"
ENGINE_FILES = {
    "llama_cpp/llama_cpp.py": b"# the declarations\n",
    "llama_cpp/_ctypes_extensions.py": b"# how a library is loaded\n",
    "llama_cpp/lib/libllama.so": bytes(range(256)) * 16,
    "lib64/libggml.so.1": b"\x7fELF" + bytes(300),
}
"""A made-up engine: the two Python files that run, a library beside them and one elsewhere."""
LINUX = "manylinux_x86_64"
MAC = "macosx_11_0_arm64"
NEW_TEXT = "Zorblatt quixby 4711 frumious."
"""An answer that was never marked. None of its words stands in a document or a question."""


# -- a made-up list, engine, computer and model file --------------------------------------------


def made_up_list(
    *,
    status: str = "product-path",
    needs_gb: float | None = None,
    withdrawn: tuple[str, ...] = (),
    keys: tuple[str, ...] = readers.PLATFORM_KEYS,
    smaller: bool = False,
    polish: str | None = None,
) -> Readers:
    """The shipped list with a made-up engine and a model file of a few kilobytes.

    The row keeps its id, so that the package's reference answers are its own.
    ``smaller`` adds a second row that needs less memory. ``polish`` adds one,
    with this status, offered for Polish only.
    """
    data = copy.deepcopy(SHIPPED)
    hashes = {name: hashlib.sha256(body).hexdigest() for name, body in ENGINE_FILES.items()}
    ready = {
        "url": f"https://github.com/example/engine/releases/download/v{VERSION}/engine.whl",
        "bytes": 30_000_000,
        "sha256": "ab" * 32,
        "python_files": {name: digest for name, digest in hashes.items() if name.endswith(".py")},
        "libraries": {name: digest for name, digest in hashes.items() if not name.endswith(".py")},
    }
    data["engine"]["versions"] = [
        {
            "version": VERSION,
            "gpu_layers_line": "offloaded %d/%d layers to GPU",
            "files": dict.fromkeys(keys, ready),
        }
    ]
    data["engine"]["withdrawn"] = [{"version": number, "why": "A flaw."} for number in withdrawn]
    row = data["rows"][0]
    row["file"]["bytes"] = len(BODY)
    row["file"]["sha256"] = hashlib.sha256(BODY).hexdigest()
    if needs_gb is not None:
        row["memory"]["peak_bytes"] = round(needs_gb * GIB)
    if status == "product-path":
        through = copy.deepcopy(row["scores"][-1])
        through["product_path"] = True
        row["scores"].append(through)
    row["status"] = status
    if smaller:
        small = copy.deepcopy(row)
        small["id"] = "made-up.small"
        small["file"]["name"] = "made-up-small.gguf"
        small["file"]["sha256"] = "cd" * 32
        small["memory"]["peak_bytes"] = GIB
        data["rows"].append(small)
    if polish is not None:
        other = copy.deepcopy(row)
        other.update(id="made-up.polish", name="Polski", languages=["pl"], status=polish)
        other["file"]["name"] = "made-up-polish.gguf"
        other["file"]["by_maker"] = True  # so that the rule puts it first for Polish
        if polish != "product-path":
            other["scores"] = [one for one in other["scores"] if not one["product_path"]]
        data["rows"].insert(1, other)
    return readers.parse(data)


def put_engine(folder: Path, version: str | None = VERSION) -> Path:
    """Write the made-up engine into a folder of packages, as an installer would."""
    for name, body in ENGINE_FILES.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    for old in folder.glob("llama_cpp_python-*.dist-info"):
        shutil.rmtree(old)
    if version is not None:
        about = folder / f"llama_cpp_python-{version}.dist-info"
        about.mkdir()
        (about / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: llama-cpp-python\nVersion: {version}\n"
        )
    (folder / "typing_extensions.py").write_text("TypeAlias = object\n")
    return folder


def a_machine(folder: Path | None, *, mac: bool = False, gib: float = 16.0) -> Machine:
    return Machine(
        system="darwin" if mac else "linux",
        chip="arm64" if mac else "x86_64",
        memory_bytes=int(gib * GIB),
        key=MAC if mac else LINUX,
        folders=None if folder is None else (str(folder),),
        name="Darwin" if mac else "Linux",
        release="24.1.0",
        macos="15.1" if mac else None,
        python="3.13.1",
        implementation="CPython",
        environment="venv",
    )


def put_model(row: Row, body: bytes = BODY) -> Path:
    modelstore.ensure_dir()
    path = modelstore.file_path(row)
    path.write_bytes(body)
    path.chmod(0o600)
    return path


def a_table(**parts: Any) -> dict[str, Any]:
    """A table for the stand-in: every stored answer by its question, and what a test changes."""
    questions = check.bench().questions
    table: dict[str, Any] = {
        "info": {"version": VERSION},
        "answers": {
            f"Question: {question['question']}": {"text": STORED[ident], "seconds": 0}
            for ident, question in questions.items()
        },
    }
    for name, value in parts.items():
        if name == "texts":  # question id -> another answer text
            for ident, text in value.items():
                table["answers"][f"Question: {questions[ident]['question']}"]["text"] = text
        elif name in ("behaviour", "echo"):
            table[name] = value
        else:
            table.setdefault(name, {}).update(value)
    return table


SHIPPED_REFERENCE = check.reference
"""The function that reads the package's own reference, whatever a test puts in its place."""


def reference_for(row: Row) -> check.Reference:
    """The package's reference answers, said to be of the made-up file."""
    held = SHIPPED_REFERENCE(ROW_ID)
    assert held is not None
    return dataclasses.replace(held, row=row.id, file_sha256=row.file.sha256)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory for the test, so that the folder of model files is its own."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return tmp_path


class Scene:
    """A computer with the made-up engine and model file, and a stand-in for the process."""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = home
        self.monkeypatch = monkeypatch
        self.packages = put_engine(home / "packages")
        self.listed = made_up_list()
        self.row = self.listed.rows[0]
        self.machine = a_machine(self.packages)
        self.started = home / "started"
        put_model(self.row)
        self.table()
        # On a Mac the check looks into folders of the account; a test names its own.
        monkeypatch.setattr(check, "_watched_places", dict)

    def table(self, limited: dict[str, Any] | None = None, **parts: Any) -> None:
        """Set what the stand-in answers; ``limited`` is for a process with the file limit."""
        plain = self.home / "table.json"
        plain.write_text(json.dumps(a_table(**parts)), encoding="utf-8")
        with_limit = self.home / "table-limited.json"
        with_limit.write_text(
            json.dumps(a_table(**(parts if limited is None else limited))), encoding="utf-8"
        )
        # A starter that notes each start, and takes another table for a process without the limit.
        starter = self.home / "starter.py"
        starter.write_text(
            "import runpy, sys\n"
            f"open({str(self.started)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "free = '--no-fsize-limit' in sys.argv\n"
            f"table = {str(plain)!r} if free else {str(with_limit)!r}\n"
            f"sys.argv = [{reader_stand_in.__file__!r}, table, *sys.argv[1:]]\n"
            f"runpy.run_path({reader_stand_in.__file__!r}, run_name='__main__')\n",
            encoding="utf-8",
        )
        self.monkeypatch.setattr(reading, "child_argv", lambda: [sys.executable, str(starter)])

    def starts(self) -> list[str]:
        return self.started.read_text().splitlines() if self.started.exists() else []

    def run(self, **how: Any) -> Result:
        how.setdefault("listed", self.listed)
        how.setdefault("machine", self.machine)
        how.setdefault("held", reference_for(self.row))
        return check.run(how.pop("row", self.row), **how)


@pytest.fixture
def scene(home: Path, monkeypatch: pytest.MonkeyPatch) -> Scene:
    return Scene(home, monkeypatch)


def judged(changes: Mapping[str, str] | None = None, *, full: bool = False) -> tuple[Judged, ...]:
    """The questions as the reference classes them, with the class changed for some."""
    data, held = check.bench(), check.reference(ROW_ID)
    assert held is not None
    changes = changes or {}
    return tuple(
        Judged(
            id=ident,
            klass=changes.get(ident, held.answers[ident].klass),
            there=held.answers[ident].klass,
            same_text=ident not in changes,
            marks=None if ident in changes else held.answers[ident].marks,
            absent=data.questions[ident]["gold"] == "absent",
            seconds=10.0,
        )
        for ident in (tuple(data.questions) if full else data.draw)
    )


def a_result(**changes: Any) -> Result:
    """A run in which everything is as measured, on a computer without a graphics processor."""
    listed = made_up_list()
    full = bool(changes.get("full", False))
    base = Result(
        machine=a_machine(None),
        engine=check.EngineReport("llama-cpp-python", "ready", VERSION, LINUX),
        budget_gb=dict(listed.budget_gb),
        full=full,
        date="2026-11-26T18:20:40Z",
        row=listed.rows[0],
        file="measured",
        verify_seconds=0.1,
        gpu_build=False,
        loaded=(),
        load={"gpu_layers": "not known", "hash_seconds": 2.9, "load_seconds": 1.1},
        tries={"file_limit": Try(True, True, True), "no_file_limit": Try(), "macos_tool": Try()},
        table="benchmark",
        asked=90 if full else 30,
        judged=judged(full=full),
        peak_resident_bytes=4 * GIB,
    )
    return dataclasses.replace(base, **changes)


def on_a_mac(gib: float = 128.0, **changes: Any) -> Result:
    """The same on a Mac whose engine reported every layer on the graphics processor."""
    changes.setdefault("load", {"gpu_layers": [33, 33], "hash_seconds": 2.9, "load_seconds": 1.1})
    changes.setdefault("gpu_build", True)
    return a_result(machine=a_machine(None, mac=True, gib=gib), **changes)


def swapped(count: int, *, to: str = "neither", only: str = "right", full: bool = False) -> dict:
    """Changes that move ``count`` answers of one class to another."""
    held = check.reference(ROW_ID)
    assert held is not None
    ids = tuple(check.bench().questions) if full else check.bench().draw
    chosen = [ident for ident in ids if held.answers[ident].klass == only][:count]
    assert len(chosen) == count
    return dict.fromkeys(chosen, to)


# -- the data that ships ------------------------------------------------------------------------


def test_the_draw_is_thirty_questions_of_the_stated_composition() -> None:
    data = check.bench()
    assert len(data.questions) == 90
    assert len(data.draw) == len(set(data.draw)) == 30
    kinds = Counter(
        "absent" if data.questions[ident]["gold"] == "absent" else data.questions[ident]["lang"]
        for ident in data.draw
    )
    assert kinds == {"en": 16, "pl": 10, "absent": 4}
    assert sum(question["gold"] == "absent" for question in data.questions.values()) == 18
    # The self-test asks the first of them, with the passages the app's search finds for it.
    assert 1 <= len(data.passages("product", data.draw[0])) <= 3


def test_both_tables_of_passages_cover_every_question_with_texts_that_are_there() -> None:
    data = check.bench()
    assert len(data.texts) == 34
    for table in check.TABLES:
        assert set(data.tables[table]) == set(data.questions)
        for ident in data.questions:
            assert len(data.passages(table, ident)) <= 3
            assert all(text.strip() for text in data.passages(table, ident))
    # Three of the benchmark's questions were asked without any passage.
    without = [ident for ident, keys in data.tables["benchmark"].items() if not keys]
    assert sorted(without) == ["U13", "W06", "W13"]


def test_every_listed_row_has_a_reference_of_its_own_file_for_the_30_and_the_90() -> None:
    data = check.bench()
    assert check.reference(ROW_ID) is not None
    for row in readers.load().rows:
        held = check.reference(row.id)
        if held is None:
            # A row may wait for its run; one that answers must be one the check can check.
            assert not readers.may_answer(row), row.id
            continue
        assert (held.row, held.file_sha256) == (row.id, row.file.sha256)
        assert held.passages in check.TABLES
        assert set(held.answers) == set(data.questions)
        assert set(data.draw) <= set(held.answers)
        for entry in held.answers.values():
            assert entry.klass in check.CLASSES
            assert entry.marks
            assert set(entry.marks) <= set(check.MARK_WORDS)
    assert check.reference("no-such-row") is None


def test_the_reference_is_its_run_by_text_by_class_and_by_marks() -> None:
    data, held = check.bench(), check.reference(ROW_ID)
    assert held is not None
    stated = json.loads(
        (check.BENCH_DIR / "reference" / f"{ROW_ID}.json").read_text(encoding="utf-8")
    )
    absent = {ident for ident, q in data.questions.items() if q["gold"] == "absent"}
    assert len(absent) == readers.ABSENT
    for ident, question in data.questions.items():
        text = STORED[ident]
        assert text == text.strip()
        assert hashlib.sha256(text.encode("utf-8")).hexdigest() == held.answers[ident].sha256
        assert benchrule.klass(question, text) == held.answers[ident].klass
    # What the file says of itself by the rule is what its entries count to.
    for name, ids in (("all", tuple(data.questions)), ("draw30", data.draw)):
        classes = Counter((ident in absent, held.answers[ident].klass) for ident in ids)
        said = stated["by_rule"][name]
        assert classes[(False, "right")] == said["right"]
        assert classes[(False, "declined")] == said["declined"]
        assert classes[(False, "neither")] == said["neither"]
        assert classes[(True, "declined")] == said["absent_declined"]
        assert classes[(True, "neither")] == said.get("absent_neither", 0)
        assert classes[(True, "right")] == 0  # the rule never calls such an answer right
    # Every marking counts to what the file says of it, and to what the list states for the row.
    row = readers.load().rows[0]
    scores = [score for score in row.scores if score.product_path is held.product_path]
    assert len(stated["markings"]) == len(scores[-1].marked) >= 1
    for place, (said, listed) in enumerate(zip(stated["markings"], scores[-1].marked, strict=True)):
        marks = Counter(
            (ident in absent, entry.marks[place]) for ident, entry in held.answers.items()
        )
        counted = {
            "right": marks[(False, "right")],
            "wrong": marks[(False, "wrong")],
            "declined": marks[(False, "declined")],
            "absent_declined": marks[(True, "declined")],
            "invented": marks[(True, "invented")],
        }
        assert {name: said["counts"][name] for name in counted} == counted
        assert {name: getattr(listed, name) for name in counted} == counted
        assert sum(counted.values()) == 90


def test_the_questions_and_the_documents_lie_once_in_the_repository() -> None:
    """Decision L4.6: in the package's data, where the tests read them."""
    package = (check.BENCH_DIR / "questions.jsonl").read_bytes()
    assert hashlib.sha256(package).hexdigest() == (
        "eaf81ca633a12f2ddedeb51220f742c453aae49b34e15897fc648cda6435e38f"
    )
    data = check.bench()
    assert len(data.questions) == 90
    assert len(data.texts) == 34

    def spellings(text: str) -> set[str]:
        """A text as a file can hold it: as it is, and as JSON writes it in two ways."""
        return {text, json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]}

    held = [one for text in data.texts.values() for one in spellings(text.strip())]
    held += [one for q in data.questions.values() for one in spellings(q["question"])]
    looked_at = 0
    for path in sorted((ROOT / "tests" / "data").rglob("*")):
        if not path.is_file() or path.suffix in (".gguf", ".pyc"):
            continue
        looked_at += 1
        content = path.read_text(encoding="utf-8")
        assert not [text for text in held if text in content], path.name
    assert looked_at >= 8
    # The two copies the tests once had are gone.
    assert not (ANSWERS / "questions.jsonl").exists()
    assert not (ROOT / "tests" / "data" / "engine" / "prompts-ctx-1.json").exists()


def test_the_verdicts_the_answer_checks_were_counted_on_are_marks_of_the_reference() -> None:
    """Two files say which marks the stored run's answers were given; they must not part.

    ``counted/`` holds one verdict a question for the stored run, for the
    tests of the checks on an answer. The package's reference holds the marks
    of every marking of its run. Where the reference's answer is word for word
    the stored one, the verdict stands among its marks.
    """
    held = check.reference(ROW_ID)
    assert held is not None
    lines = (ANSWERS / f"{ROW_ID}.jsonl").read_text(encoding="utf-8").splitlines()
    stored = {entry["id"]: entry["answer"].strip() for entry in map(json.loads, lines)}
    verdicts: dict[str, str] = json.loads(
        (ANSWERS / "counted" / f"{ROW_ID}.verdicts.json").read_text(encoding="utf-8")
    )
    assert set(verdicts) == set(held.answers) == set(stored)
    same = [
        ident
        for ident, text in stored.items()
        if hashlib.sha256(text.encode("utf-8")).hexdigest() == held.answers[ident].sha256
    ]
    assert [ident for ident in same if verdicts[ident] not in held.answers[ident].marks] == []
    if not held.product_path:
        # The stored run is the reference itself: every answer, and its newest marking whole.
        assert len(same) == 90
        assert verdicts == {ident: entry.marks[-1] for ident, entry in held.answers.items()}


def test_no_machine_is_on_record_yet_and_an_entry_has_eight_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert json.loads(check.MACHINES_FILE.read_text("utf-8")) == {"format": 1, "machines": []}
    assert check.checked_machines() == ()
    assert check.small_mac_on_record() is False

    entry = {
        "name": "a borrowed MacBook Air",
        "system": "Darwin",
        "chip": "arm64",
        "memory_gb": 32,
        "date": "2026-12-01",
        "row": ROW_ID,
        "engine": "0.3.38",
        "line": "PASSED on this Mac.",
    }

    def with_machines(*machines: dict[str, Any]) -> None:
        path = tmp_path / "checked_machines.json"
        path.write_text(json.dumps({"format": 1, "machines": list(machines)}), encoding="utf-8")
        monkeypatch.setattr(check, "MACHINES_FILE", path)
        check.checked_machines.cache_clear()

    try:
        with_machines(entry)
        assert check.small_mac_on_record() is True
        with_machines({**entry, "memory_gb": 128})  # the owner's own Mac is recorded as it is
        assert check.small_mac_on_record() is False
        with_machines({**entry, "system": "Linux"})
        assert check.small_mac_on_record() is False
        for bad in ({**entry, "extra": 1}, {k: v for k, v in entry.items() if k != "line"}):
            with_machines(bad)
            with pytest.raises(check.CheckDataError):
                check.checked_machines()
    finally:
        check.checked_machines.cache_clear()


# -- which row ----------------------------------------------------------------------------------


def test_the_row_is_the_lists_choice_or_the_one_named() -> None:
    listed = made_up_list()
    row = listed.rows[0]
    assert check.pick(listed, 16 * GIB) == (row, "")
    assert check.pick(listed, 16 * GIB, row.id) == (row, "")
    assert check.pick(listed, 4 * GIB) == (None, "no_fit")
    assert check.pick(listed, 4 * GIB, row.id) == (None, "no_fit")
    assert check.pick(listed, 16 * GIB, "no-such-row") == (None, "unknown")

    # A row that is only measured is nobody's default, and can be named: its
    # run through the app's own path has to be made with these commands.
    waiting = made_up_list(status="measured")
    assert check.pick(waiting, 16 * GIB) == (None, "no_fit")
    assert check.pick(waiting, 16 * GIB, ROW_ID) == (waiting.rows[0], "unmarked")
    assert check.pick(waiting, 4 * GIB, ROW_ID) == (None, "no_fit")
    assert check.pick(made_up_list(status="refused"), 16 * GIB, ROW_ID) == (None, "unknown")

    # A computer that did not say how much memory it has: nothing is chosen for
    # it, for a reason of its own, and a row that is named is taken all the same.
    assert check.pick(listed, 0) == (None, "no_memory")
    assert check.pick(listed, 0, row.id) == (row, "")
    assert check.pick(waiting, 0) == (None, "no_memory")
    assert check.pick(waiting, 0, ROW_ID) == (waiting.rows[0], "unmarked")
    assert check.pick(listed, 0, "no-such-row") == (None, "unknown")
    assert check.pick(made_up_list(status="refused"), 0, ROW_ID) == (None, "unknown")
    # The warning of the two commands is for exactly that case: named, taken, no figure.
    assert check.named_unheld(0, row.id, row)
    assert not check.named_unheld(0, None, None)
    assert not check.named_unheld(0, "no-such-row", None)
    assert not check.named_unheld(16 * GIB, row.id, row)


def test_the_shipped_row_can_be_named_while_it_waits_for_its_marked_run() -> None:
    # Until the row's run through the app's own path is marked, nothing is chosen
    # and the builders name it. Afterwards the list chooses it.
    listed = readers.load()
    row, word = check.pick(listed, 16 * GIB, ROW_ID)
    assert row is not None
    assert row.id == ROW_ID
    assert word == ("" if readers.may_answer(row) else "unmarked")
    chosen, why = check.pick(listed, 16 * GIB)
    assert (chosen, why) == ((row, "") if readers.may_answer(row) else (None, "no_fit"))


# -- the memory arithmetic ----------------------------------------------------------------------


def test_the_memory_figure_is_the_larger_of_the_two_the_process_gave() -> None:
    assert a_result(peak_resident_bytes=4 * GIB, footprint_bytes=5 * GIB).took_bytes == 5 * GIB
    assert a_result(peak_resident_bytes=5 * GIB, footprint_bytes=4 * GIB).took_bytes == 5 * GIB
    assert a_result(peak_resident_bytes=4 * GIB, footprint_bytes=None).took_bytes == 4 * GIB
    assert a_result(peak_resident_bytes=None, footprint_bytes=3 * GIB).took_bytes == 3 * GIB
    assert a_result(peak_resident_bytes=None, footprint_bytes=None).took_bytes is None


def test_a_computer_that_did_not_say_its_memory_is_told_so_and_a_named_model_is_still_checked() -> (
    None
):
    """Decision L4.5."""
    silent = a_machine(None, gib=0)
    assert silent.memory_bytes == 0
    assert check.NO_MEMORY == "This computer did not say how much memory it has."
    # Nothing was chosen: the reason is the computer's, not the list's.
    nothing = a_result(machine=silent, row=None)
    assert check.verdict(nothing) == (
        "FAILED: this computer did not say how much memory it has.",
        2,
    )
    assert check.verdict(a_result(row=None)) == (
        "FAILED: no measured model fits this computer's memory.",
        2,
    )
    assert len(check.paragraphs(nothing)) == 1
    # A model that was named is checked as on any computer; no budget can be held against it.
    named = a_result(machine=silent, peak_resident_bytes=40 * GIB)
    assert check.verdict(named) == ("PASSED on this computer, on the processor only.", 0)
    assert check.paragraphs(named)[3] == (
        "4. Memory. This computer did not say how much memory it has.\n"
        "   The model's program took 40.00 GB at the most."
    )
    assert check.paragraphs(a_result(machine=silent, peak_resident_bytes=None))[3] == (
        "4. Memory. This computer did not say how much memory it has.\n"
        "   The model's program did not say how much memory it took."
    )
    saved = check.record(named)
    assert saved["machine"]["memory_bytes"] == 0
    assert (saved["memory"]["tier"], saved["memory"]["budget_bytes"]) == (None, None)
    assert saved["memory"]["fits_this"] is None


def test_the_system_wide_figure_never_decides() -> None:
    fell = a_result(system_fell_bytes=20 * GIB)
    assert check.verdict(fell) == ("PASSED on this computer, on the processor only.", 0)
    assert check.record(fell)["memory"]["system_fell_bytes"] == 20 * GIB
    # And a process that did not say what it took fails nothing either.
    silent = a_result(peak_resident_bytes=None)
    assert check.verdict(silent)[1] == 0
    assert "did not say how much memory it took" in check.paragraphs(silent)[3]


@pytest.mark.parametrize(
    ("gib", "took_gib", "line"),
    [
        (32, 13, "FAILED: the model took 13.00 GB, more than this Mac can give it."),
        (32, 12, "PASSED on this Mac."),
        (16, 6.5, "FAILED: the model took 6.50 GB, more than this Mac can give it."),
        (16, 6, "PASSED on this Mac."),
        (15.7, 4.46, "PASSED on this Mac."),
        (128, 13, "FAILED: the model took 13.00 GB, more than this Mac can give it."),
        (128, 4, "PASSED on this Mac. Not yet run on a 32 GB Mac."),
    ],
)
def test_the_memory_is_held_against_the_budget_of_the_computers_size(
    gib: float, took_gib: float, line: str
) -> None:
    found = on_a_mac(gib, peak_resident_bytes=int(took_gib * GIB))
    assert check.verdict(found) == (line, 0 if line.startswith("PASSED") else 1)
    saved = check.record(found)["memory"]
    assert saved["tier"] == (32 if gib >= 30 else 16)
    assert saved["budget_bytes"] == (12 if gib >= 30 else 6) * GIB
    assert saved["fits_this"] is line.startswith("PASSED")
    assert saved["fits_32"] is (took_gib <= 12)


def test_the_memory_sentence_for_each_size_of_computer() -> None:
    def memory(found: Result) -> str:
        return check.paragraphs(found)[3]

    assert memory(on_a_mac(128)) == (
        "4. Memory. This Mac has 128 GB. The model's program took 4.00 GB at the most.\n"
        "   A Mac with 32 GB is allowed 12 GB for this, so the memory would fit there.\n"
        "   This run does not show how a 32 GB Mac behaves when memory is short. "
        "Not yet run on a 32 GB Mac."
    )
    assert memory(on_a_mac(128, peak_resident_bytes=13 * GIB)).splitlines()[1] == (
        "   A Mac with 32 GB is allowed 12 GB for this, so the memory would not fit there."
    )
    # The last sentence goes when a result from a Mac with 32 GB or less is on record.
    assert memory(on_a_mac(128, small_mac_on_record=True)).splitlines()[2] == (
        "   This run does not show how a 32 GB Mac behaves when memory is short."
    )
    assert memory(on_a_mac(32)) == (
        "4. Memory. This Mac has 32 GB and is allowed 12 GB for this.\n"
        "   The model's program took 4.00 GB at the most, so it fits."
    )
    assert memory(on_a_mac(16)) == (
        "4. Memory. This Mac has 16 GB and is allowed 6 GB for this.\n"
        "   The model's program took 4.00 GB at the most, so it fits."
    )
    # Exactly the budget fits, here and for the sentence about a Mac with 32 GB.
    assert memory(on_a_mac(16, peak_resident_bytes=6 * GIB)).endswith("at the most, so it fits.")
    assert "would fit there" in memory(on_a_mac(128, peak_resident_bytes=12 * GIB))
    assert "would not fit there" in memory(on_a_mac(128, peak_resident_bytes=12 * GIB + 1))
    assert memory(on_a_mac(16, peak_resident_bytes=7 * GIB)) == (
        "4. Memory. This Mac has 16 GB and is allowed 6 GB for this.\n"
        "   The model's program took 7.00 GB at the most, more than that."
    )
    assert memory(on_a_mac(8, peak_resident_bytes=2 * GIB)) == (
        "4. Memory. This Mac has 8 GB and is allowed 3 GB for this.\n"
        "   The model's program took 2.00 GB at the most, so it fits."
    )
    # Off a Mac the computer is called a computer, and a Mac is still a Mac.
    assert memory(a_result()) == (
        "4. Memory. This computer has 16 GB and is allowed 6 GB for this.\n"
        "   The model's program took 4.00 GB at the most, so it fits."
    )
    # Memory is counted in units of 2**30 bytes and called GB, as a computer's memory is.
    assert memory(a_result(peak_resident_bytes=4_495_896_576)).endswith(
        "took 4.19 GB at the most, so it fits."
    )
    big = a_result(machine=a_machine(None, gib=64))
    assert memory(big).splitlines()[0] == (
        "4. Memory. This computer has 64 GB. The model's program took 4.00 GB at the most."
    )
    assert "A Mac with 32 GB is allowed 12 GB" in memory(big)


def test_what_macos_says_of_its_memory_is_read_from_its_own_tool() -> None:
    text = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                               10000.\n"
        "Pages active:                            200000.\n"
        "Pages inactive:                           30000.\n"
        "Pages speculative:                         2000.\n"
        "Pages wired down:                        100000.\n"
    )
    assert check._vm_stat_available(text) == 16384 * 42000
    assert check._vm_stat_available("something else") is None
    assert check._vm_stat_available(text.replace("Pages free", "Pages gone")) is None
    here = check._available_memory(sys.platform)
    assert here is None or here > 0


def test_the_one_program_the_check_starts_is_the_macs_own_by_its_full_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision L4.11: ``/usr/bin/vm_stat``, on macOS only, found by no search of the PATH."""
    import subprocess

    started: list[tuple[object, dict[str, Any]]] = []

    def run(command: object, **how: Any) -> subprocess.CompletedProcess[bytes]:
        started.append((command, how))
        text = "Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 10.\n"
        text += "Pages inactive: 5.\nPages speculative: 1.\n"
        return subprocess.CompletedProcess(["vm_stat"], 0, text.encode("ascii"), b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert check._available_memory("darwin") == 16384 * 16
    assert [command for command, _ in started] == [["/usr/bin/vm_stat"]]
    assert "shell" not in started[0][1]
    started.clear()
    check._available_memory("linux")
    assert started == []
    # And the source starts nothing else: one call, with that one word.
    tree = ast.parse(Path(check.__file__).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ]
    assert [ast.unparse(call.args[0]) for call in calls] == ["['/usr/bin/vm_stat']"]


# -- the classes --------------------------------------------------------------------------------


def test_28_of_30_in_the_same_class_pass_and_27_fail() -> None:
    assert check.verdict(a_result())[1] == 0
    two = a_result(judged=judged(swapped(2)))
    assert two.same_class == 28
    assert check.verdict(two) == ("PASSED on this computer, on the processor only.", 0)
    three = a_result(judged=judged(swapped(3)))
    assert check.verdict(three) == (
        "FAILED: 3 of 30 answers fall in another class than the measured ones.",
        1,
    )
    # A new text in the same class is no answer in another class.
    reworded = tuple(dataclasses.replace(one, same_text=False, marks=None) for one in three.judged)
    assert check.verdict(a_result(judged=reworded)) == check.verdict(three)
    assert a_result(judged=reworded).same_text == 0
    assert check.bars(False) == check.Bars(28, 2, None)
    assert check.bars(True) == check.Bars(84, 3, 1)


def test_with_all_90_it_is_84_the_right_ones_within_three_and_one_more_undeclined() -> None:
    def line(changes: dict[str, str]) -> tuple[str, int]:
        return check.verdict(a_result(full=True, judged=judged(changes, full=True)))

    passed = ("PASSED on this computer, on the processor only.", 0)
    assert line({}) == passed
    # Six answers in another class, three of them right ones lost and three gained.
    six = {**swapped(3, full=True), **swapped(3, to="right", only="neither", full=True)}
    assert line(six) == passed
    seven = {**six, **swapped(1, to="neither", only="declined", full=True)}
    assert line(seven) == (
        "FAILED: 7 of 90 answers fall in another class than the measured ones.",
        1,
    )
    # 86 the same, and the right ones four apart.
    assert line(swapped(4, full=True)) == (
        "FAILED: 4 of 90 answers fall in another class than the measured ones.",
        1,
    )
    assert line(swapped(3, full=True)) == passed
    # Questions without an answer that were not declined: one more passes, two more fail.
    data = check.bench()
    held = check.reference(ROW_ID)
    assert held is not None
    declined = [
        ident
        for ident, question in data.questions.items()
        if question["gold"] == "absent" and held.answers[ident].klass == "declined"
    ]
    assert line({declined[0]: "neither"}) == passed
    assert line(dict.fromkeys(declined[:2], "neither")) == (
        "FAILED: 2 of 90 answers fall in another class than the measured ones.",
        1,
    )
    # With the 30 that rule is not applied.
    few = [ident for ident in declined if ident in data.draw][:2]
    assert check.verdict(a_result(judged=judged(dict.fromkeys(few, "neither")))) == passed


def there_counts(*, full: bool = False) -> dict[str, int]:
    """How many of the questions the reference has in each class."""
    held = check.reference(ROW_ID)
    assert held is not None
    ids = tuple(check.bench().questions) if full else check.bench().draw
    counted = Counter(held.answers[ident].klass for ident in ids)
    return {klass: counted[klass] for klass in check.CLASSES}


def test_the_answers_paragraph_counts_classes_and_texts() -> None:
    there = there_counts()
    r, d, o = there["right"], there["declined"], there["neither"]
    found = a_result(judged=judged(swapped(2)))
    assert check.paragraphs(found)[4] == (
        "5. Answers. 30 fixed questions about invented documents: 28 fall in the same class "
        "as in our own\n"
        f"   run of this file (there {r} right, {d} declined, {o} neither; "
        f"here {r - 2} / {d} / {o + 2}).\n"
        "   28 answers are word for word the ones that were marked there; "
        "2 are new texts that were not marked."
    )
    assert check.paragraphs(a_result(full=True))[4].startswith(
        "5. Answers. 90 fixed questions about invented documents: 90 fall in the same class"
    )
    whole = there_counts(full=True)
    r, d, o = whole["right"], whole["declined"], whole["neither"]
    assert r + d + o == 90
    assert (
        f"(there {r} right, {d} declined, {o} neither; here {r} / {d} / {o})"
        in (check.paragraphs(a_result(full=True))[4])
    )


# -- every last line, and the order -------------------------------------------------------------


def engine_in(state: str, **more: Any) -> check.EngineReport:
    return check.EngineReport("llama-cpp-python", state, VERSION, LINUX, **more)


LOADED = {"gpu_layers": [33, 33], "hash_seconds": 2.9, "load_seconds": 1.1}

LAST_LINES: list[tuple[str, dict[str, Any], str, int]] = [
    ("passed", {}, "PASSED on this computer, on the processor only.", 0),
    (
        "passed with a graphics processor",
        {"gpu_build": True, "load": LOADED},
        "PASSED on this computer.",
        0,
    ),
    (
        "passed by a process that did not say what its build can do",
        {"gpu_build": None, "load": LOADED},
        "PASSED on this computer.",
        0,
    ),
    ("no engine", {"engine": engine_in("missing")}, "FAILED: answers are not installed.", 2),
    (
        "an engine that lacks a package",
        {"engine": engine_in("incomplete", lacks=("typing_extensions",))},
        "FAILED: answers are not installed.",
        2,
    ),
    (
        "another version",
        {"engine": engine_in("not_measured")},
        "FAILED: the engine is not a version that was measured.",
        2,
    ),
    (
        "other files",
        {"engine": engine_in("other_files")},
        "FAILED: the engine's files are not the ones that were measured.",
        2,
    ),
    (
        "a withdrawn version",
        {"engine": engine_in("withdrawn")},
        "FAILED: this version of the engine has a known flaw.",
        2,
    ),
    (
        "the process finds no engine",
        {"failure": ("start", "no_engine"), "load": None},
        "FAILED: answers are not installed.",
        2,
    ),
    (
        "the process finds other files",
        {"failure": ("start", "engine_not_measured"), "load": None},
        "FAILED: the engine's files are not the ones that were measured.",
        2,
    ),
    (
        "a library that is not listed was loaded",
        {"unlisted": True},
        "FAILED: the engine's files are not the ones that were measured.",
        2,
    ),
    ("no row", {"row": None}, "FAILED: no measured model fits this computer's memory.", 2),
    ("no file", {"file": "missing"}, "FAILED: the model file is missing.", 2),
    (
        "another file",
        {"file": "wrong"},
        "FAILED: the model file is not the one that was measured.",
        2,
    ),
    (
        "out of memory",
        {"failure": ("load", "out_of_memory"), "load": None},
        "FAILED: the model could not be loaded: not enough memory.",
        1,
    ),
    (
        "the engine refused the load",
        {"failure": ("load", "load_failed"), "load": None},
        "FAILED: the model could not be loaded: the engine stopped.",
        1,
    ),
    (
        "the process died",
        {"failure": ("load", "died"), "load": None},
        "FAILED: the model could not be loaded: the engine stopped.",
        1,
    ),
    (
        "the process did not start",
        {"failure": ("start", "died"), "load": None},
        "FAILED: the model could not be loaded: the engine stopped.",
        1,
    ),
    (
        "the load took too long",
        {"failure": ("load", "timeout"), "load": None},
        "FAILED: the model could not be loaded: it took too long.",
        1,
    ),
    (
        "the list does not fit the file",
        {"failure": ("load", "bad_file"), "load": None},
        "FAILED: the model could not be loaded: the list does not fit the file.",
        1,
    ),
    (
        "fewer than all layers",
        {"gpu_build": True, "load": {**LOADED, "gpu_layers": [20, 33]}},
        "FAILED: the engine does not use this computer's graphics processor.",
        1,
    ),
    (
        "no report of the layers",
        {"gpu_build": True, "load": {**LOADED, "gpu_layers": "not known"}},
        "FAILED: the engine did not say whether it uses the graphics processor.",
        1,
    ),
    (
        "the process died while answering",
        {"failure": ("answer", "died"), "judged": judged()[:7]},
        "FAILED: the model stopped while answering: the engine stopped.",
        1,
    ),
    (
        "an answer took too long",
        {"failure": ("answer", "timeout"), "judged": judged()[:7]},
        "FAILED: the model stopped while answering: it took too long.",
        1,
    ),
    (
        "other classes",
        {"judged": judged(swapped(5))},
        "FAILED: 5 of 30 answers fall in another class than the measured ones.",
        1,
    ),
    (
        "too much memory",
        {"peak_resident_bytes": 7 * GIB},
        "FAILED: the model took 7.00 GB, more than this computer can give it.",
        1,
    ),
]


@pytest.mark.parametrize(
    ("changes", "line", "code"),
    [case[1:] for case in LAST_LINES],
    ids=[case[0] for case in LAST_LINES],
)
def test_each_last_line_with_its_exit_code(changes: dict[str, Any], line: str, code: int) -> None:
    found = a_result(**changes)
    assert check.verdict(found) == (line, code)
    saved = check.record(found)
    assert saved["verdict"] == {"line": line, "code": code}
    assert saved["engine"]["as_measured"] is (found.engine_state in ("ready", "incomplete"))
    # The paragraphs go as far as the run got, and never past a failure of the engine.
    shown = len(check.paragraphs(found))
    if found.engine_state != "ready":
        assert shown == 0
    elif found.row is None or found.file != "measured":
        assert shown == 1
    else:
        assert shown == (5 if found.complete else 2)


def test_on_a_mac_the_lines_say_mac() -> None:
    assert check.verdict(on_a_mac(32)) == ("PASSED on this Mac.", 0)
    assert check.verdict(on_a_mac(128)) == ("PASSED on this Mac. Not yet run on a 32 GB Mac.", 0)
    assert check.verdict(on_a_mac(128, small_mac_on_record=True)) == ("PASSED on this Mac.", 0)
    fewer = on_a_mac(32, load={**LOADED, "gpu_layers": [20, 33]})
    assert check.verdict(fewer) == (
        "FAILED: the engine does not use this Mac's graphics processor.",
        1,
    )
    # A build that cannot use the graphics processor fails on a Mac, and only there.
    without = on_a_mac(32, gpu_build=False, load={**LOADED, "gpu_layers": "not known"})
    assert check.verdict(without) == (
        "FAILED: the engine does not use this Mac's graphics processor.",
        1,
    )
    assert check.verdict(a_result())[1] == 0
    silent = on_a_mac(32, load={**LOADED, "gpu_layers": "not known"})
    assert check.verdict(silent) == (
        "FAILED: the engine did not say whether it uses the graphics processor.",
        1,
    )


def test_when_several_lines_apply_the_first_of_the_order_is_printed() -> None:
    everything = {
        "engine": engine_in("other_files"),
        "row": None,
        "file": "wrong",
        "failure": ("load", "died"),
        "gpu_build": True,
        "load": {**LOADED, "gpu_layers": [20, 33]},
        "judged": judged(swapped(5)),
        "peak_resident_bytes": 7 * GIB,
    }
    order = [
        ("engine", "FAILED: the engine's files are not the ones that were measured."),
        ("row", "FAILED: no measured model fits this computer's memory."),
        ("file", "FAILED: the model file is not the one that was measured."),
        ("failure", "FAILED: the model could not be loaded: the engine stopped."),
        ("load", "FAILED: the engine does not use this computer's graphics processor."),
        ("judged", "FAILED: 5 of 30 answers fall in another class than the measured ones."),
        ("peak_resident_bytes", "FAILED: the model took 7.00 GB, more than this computer"),
    ]
    for place, (_, line) in enumerate(order):
        left = {name: everything[name] for name, _ in order[place:]}
        if "load" in left:
            left["gpu_build"] = True
        assert check.verdict(a_result(**left))[0].startswith(line), line
    # A process that stopped while answering comes after the graphics processor, before the rest.
    stopped = {**everything, "failure": ("answer", "died"), "judged": judged(swapped(5))[:9]}
    for name in ("engine", "row", "file"):
        del stopped[name]
    assert check.verdict(a_result(**stopped))[0].startswith("FAILED: the engine does not use")
    del stopped["load"], stopped["gpu_build"]
    assert check.verdict(a_result(**stopped))[0] == (
        "FAILED: the model stopped while answering: the engine stopped."
    )


def test_the_check_never_prints_a_mark_and_never_says_who_marked() -> None:
    """Decision L5: AI models marked the answers; no line says that a person did."""
    runs = [a_result(**case[1]) for case in LAST_LINES]
    runs += [a_result(full=True), on_a_mac(128), on_a_mac(16, peak_resident_bytes=7 * GIB)]
    for found in runs:
        shown = " ".join([*check.paragraphs(found), check.verdict(found)[0], *check.after(found)])
        assert "wrong" not in shown
        assert "invented" not in shown.replace("about invented documents", "")
        assert "marked by" not in shown
        for word in ("person", "people", "nobody", "by hand", "human"):
            assert word not in shown.lower(), word
    assert "the ones that were marked there" in check.paragraphs(a_result())[4]


# -- what follows the last line -----------------------------------------------------------------


def test_after_a_line_about_the_engine_the_way_to_install_it_follows() -> None:
    listed = made_up_list()
    command = enginesetup.install_command(key=LINUX, readers=listed)
    assert command is not None
    for state in ("missing", "not_measured", "withdrawn"):
        said = check.after(a_result(engine=engine_in(state)), listed)
        assert said == [
            "`wdva gate setup` installs a measured engine. The command it runs, after asking:",
            f"  {command.line}",
        ]
    # Files with other bytes are not put right by the plain command.
    again = enginesetup.install_command(replace=True, key=LINUX, readers=listed)
    assert again is not None
    assert again.line != command.line
    assert check.after(a_result(engine=engine_in("other_files")), listed)[1] == f"  {again.line}"
    lacking = a_result(engine=engine_in("incomplete", lacks=("typing_extensions",)))
    assert check.after(lacking, listed) == [
        "The engine's files are there, but a Python package they need is not: typing_extensions.",
        'Installing this app with its extra "gate" brings it.',
    ]
    # Where the list has no ready file for the platform there is no line to give.
    nowhere = a_result(
        engine=engine_in("missing"),
        machine=dataclasses.replace(a_machine(None), key=None),
    )
    assert check.after(nowhere, listed) == ["Answers are not offered on this computer."]
    assert check.after(a_result(), listed) == []


def test_after_too_much_memory_a_smaller_row_that_fits_is_named(scene: Scene) -> None:
    scene.listed = made_up_list(smaller=True)
    scene.row = scene.listed.rows[0]
    scene.table(mem={"peak_resident_bytes": 7 * GIB})
    found = scene.run()
    assert check.verdict(found) == (
        "FAILED: the model took 7.00 GB, more than this computer can give it.",
        1,
    )
    assert check.after(found, scene.listed) == [
        "A smaller measured model fits: `wdva gate setup --reader made-up.small`."
    ]
    # With one row there is nothing to name.
    scene.listed = made_up_list()
    assert check.after(scene.run(), scene.listed) == []


# -- a whole run against the stand-in -----------------------------------------------------------


def test_an_untouched_run_agrees_with_its_reference_on_every_question(scene: Scene) -> None:
    scene.table(
        info={"gpu_build": False}, load={"gpu_layers": "not known", "gpu_limit": "not known"}
    )
    seen: list[tuple[int, int]] = []
    found = scene.run(progress=lambda done, of: seen.append((done, of)))
    assert check.verdict(found) == ("PASSED on this computer, on the processor only.", 0)
    assert (found.asked, found.same_class, found.same_text) == (30, 30, 30)
    assert [one.id for one in found.judged] == list(check.bench().draw)
    assert all(one.marks is not None for one in found.judged)
    assert seen[0] == (1, 30)
    assert seen[-1] == (30, 30)
    assert found.tries["file_limit"] == Try(True, True, True)
    assert found.tries["no_file_limit"] == Try() == found.tries["macos_tool"]
    assert len(scene.starts()) == 1
    assert "--no-fsize-limit" not in scene.starts()[0]
    shown = check.paragraphs(found)
    assert len(shown) == 5
    assert shown[0] == (
        f"1. The engine. llama-cpp-python {VERSION}, and its files are the ones that were "
        "measured.\n   Graphics processor: no (this build has none)."
    )
    assert shown[1] == (
        "2. The model. Phi-4-mini (0.0 GB) is the file that was measured (hashed in 0.0 s). "
        "It loaded in 0.0 s."
    )
    assert shown[2] == (
        "3. Speed. A question with three passages was answered in 0.0 seconds at the median "
        "(slowest: 0.0)."
    )


def test_all_90_questions_are_asked_with_full(scene: Scene) -> None:
    found = scene.run(full=True)
    assert (found.asked, found.same_class, found.same_text) == (90, 90, 90)
    assert [one.id for one in found.judged] == list(check.bench().questions)
    assert check.verdict(found) == ("PASSED on this computer.", 0)
    assert check.record(found)["full"] is True


def without_passages(table: str, ident: str) -> check.Bench:
    """The package's data with one question's passages taken away in one table."""
    data = check.bench()
    tables = {name: dict(data.tables[name]) for name in check.TABLES}
    tables[table][ident] = ()
    return dataclasses.replace(data, tables=tables)


@pytest.mark.parametrize("table", check.TABLES)
def test_the_questions_are_put_with_the_passages_the_reference_run_read(
    scene: Scene, table: str
) -> None:
    data = check.bench()
    held = dataclasses.replace(reference_for(scene.row), passages=table)
    seen: list[dict[str, Any]] = []
    real = reading.ReaderProcess.answer

    def spy(self: reading.ReaderProcess, pieces: Any, **how: Any) -> dict[str, Any]:
        seen.append({"pieces": pieces, **how})
        return real(self, pieces, **how)

    scene.monkeypatch.setattr(reading.ReaderProcess, "answer", spy)
    found = scene.run(held=held)
    assert found.table == table
    assert check.record(found)["answers"]["passages"] == table
    put = [ident for ident in data.draw if data.passages(table, ident) or table == "benchmark"]
    assert len(seen) == len(put)
    for ident, request in zip(put, seen, strict=True):
        user = request["pieces"][-3][1]
        texts = data.passages(table, ident)
        assert user.endswith(f"Question: {data.questions[ident]['question']}")
        assert user.count("Passage ") == len(texts)
        assert all(text.strip() in user for text in texts)
        assert request["max_new_tokens"] == scene.row.decoding.max_new_tokens == 80
        assert request["repeat_penalty"] == scene.row.decoding.repeat_penalty
        assert request["ends"] == scene.row.prompt.ends
        assert request["timeout"] == 120.0
    # The package's reference is what the check uses when nobody hands it another.
    shipped = check.reference(ROW_ID)
    assert shipped is not None
    assert shipped.passages in check.TABLES


def test_a_question_without_a_passage_is_put_as_the_benchmark_put_it(scene: Scene) -> None:
    # The benchmark asked the model even when its search had found nothing.
    data = check.bench()
    second = data.draw[1]
    held = dataclasses.replace(reference_for(scene.row), passages="benchmark")
    seen: list[Any] = []
    real = reading.ReaderProcess.answer

    def spy(self: reading.ReaderProcess, pieces: Any, **how: Any) -> dict[str, Any]:
        seen.append(pieces)
        return real(self, pieces, **how)

    scene.monkeypatch.setattr(reading.ReaderProcess, "answer", spy)
    found = scene.run(held=held, data=without_passages("benchmark", second))
    assert len(seen) == 30
    assert found.complete
    assert seen[1][-3][1] == f"\n\nQuestion: {data.questions[second]['question']}"
    assert next(one for one in found.judged if one.id == second).put is True


def test_on_the_products_passages_a_question_without_one_is_not_put_to_the_model(
    scene: Scene,
) -> None:
    # The app does not ask its model when its search found nothing: that is a decline.
    data = check.bench()
    second = data.draw[1]
    held = dataclasses.replace(reference_for(scene.row), passages="product")
    asked: list[Any] = []
    real = reading.ReaderProcess.answer

    def spy(self: reading.ReaderProcess, pieces: Any, **how: Any) -> dict[str, Any]:
        asked.append(pieces)
        return real(self, pieces, **how)

    scene.monkeypatch.setattr(reading.ReaderProcess, "answer", spy)
    emptied = without_passages("product", second)
    found = scene.run(held=held, data=emptied)
    put = [ident for ident in data.draw if emptied.passages("product", ident)]
    assert second not in put
    assert len(asked) == len(put)
    assert found.asked == 30
    assert found.complete
    one = next(one for one in found.judged if one.id == second)
    assert (one.put, one.klass, one.seconds, one.same_text) == (False, "declined", 0.0, False)
    assert found.seconds == [0.0] * len(put)  # its zero seconds are no answer's seconds


def test_a_same_text_carries_its_marks_and_a_new_text_carries_none(scene: Scene) -> None:
    held = check.reference(ROW_ID)
    assert held is not None
    new, declining, untouched = list(swapped(3))  # three answers the reference has as right
    scene.table(texts={new: NEW_TEXT, declining: "NOT FOUND"})
    found = scene.run()
    saved = check.record(found)["answers"]
    assert saved["asked"] == saved["answered"] == 30
    assert (saved["same_text"], saved["new_text"], saved["same_class"]) == (28, 2, 28)
    # Every marking of the project's run is kept for a text it holds, one word for each.
    marks = list(held.answers[untouched].marks)
    assert marks
    assert set(marks) <= set(check.MARK_WORDS)
    assert saved["questions"][untouched] == {
        "class": "right",
        "there": "right",
        "same_text": True,
        "marks": marks,
        "seconds": 0.0,
        "cut": False,
    }
    assert saved["questions"][new] == {
        "class": "neither",
        "there": "right",
        "same_text": False,
        "marks": None,
        "seconds": 0.0,
        "cut": False,
    }
    assert (saved["questions"][declining]["class"], saved["questions"][declining]["marks"]) == (
        "declined",
        None,
    )
    for ident in check.bench().draw:
        if ident not in (new, declining):
            assert saved["questions"][ident]["marks"] == list(held.answers[ident].marks)
    there = there_counts()
    assert saved["there"] == there
    assert saved["here"] == {
        "right": there["right"] - 2,
        "declined": there["declined"] + 1,
        "neither": there["neither"] + 1,
    }
    assert saved["absent_not_declined"]["here"] == saved["absent_not_declined"]["there"]


def test_white_space_around_an_answer_is_no_part_of_its_text(scene: Scene) -> None:
    ident = next(iter(swapped(1)))
    scene.table(texts={ident: f"  {STORED[ident]}\n\n"})
    found = scene.run()
    assert (found.same_text, found.same_class) == (30, 30)


def test_nothing_printed_or_written_holds_a_text_of_a_question_or_an_answer(scene: Scene) -> None:
    scene.table(texts=dict.fromkeys(swapped(1), NEW_TEXT))
    found = scene.run()
    assert check.save("check", check.record(found))
    printed = "\n".join([*check.paragraphs(found), check.verdict(found)[0]])
    written = modelstore.check_json_path().read_text(encoding="utf-8")
    data = check.bench()
    for place in (printed, written, repr(found)):
        for word in NEW_TEXT.rstrip(".").split():
            assert word not in place
        for ident in data.draw:
            assert data.questions[ident]["question"] not in place
            if len(STORED[ident]) > 12:
                assert STORED[ident] not in place
        for text in data.texts.values():
            assert text[:40] not in place


def test_speed_and_memory_are_taken_from_what_the_process_reports(scene: Scene) -> None:
    table = a_table(
        mem={"peak_resident_bytes": 4_788_000_000, "footprint_bytes": 4_900_000_000},
        load={"hash_seconds": 2.9, "load_seconds": 1.1, "gpu_limit": 20 * GIB},
        answer={
            "tokens_read": 600,
            "tokens_written": 30,
            "read_seconds": 2.0,
            "write_seconds": 1.5,
        },
    )
    for place, fields in enumerate(table["answers"].values()):
        fields["seconds"] = 0.01 if place else 0.06
    (scene.home / "table-limited.json").write_text(json.dumps(table), encoding="utf-8")
    found = scene.run()
    saved = check.record(found)
    assert saved["speed"]["read_tokens_per_second"] == 300.0
    assert saved["speed"]["write_tokens_per_second"] == 20.0
    assert saved["speed"]["median_seconds"] == 0.01
    assert saved["speed"]["slowest_seconds"] == 0.06
    assert saved["memory"]["child_peak_resident_bytes"] == 4_788_000_000
    assert saved["memory"]["child_footprint_bytes"] == 4_900_000_000
    assert found.took_bytes == 4_900_000_000
    assert saved["load"]["hash_seconds"] == 2.9
    assert saved["load"]["load_seconds"] == 1.1
    assert saved["load"]["gpu_limit_bytes"] == 20 * GIB
    assert saved["load"]["layers_gpu"] == saved["load"]["layers_total"] == 33
    assert saved["load"]["layers_by_device"] == {"MTL0": 33}
    assert saved["load"]["through"] == "descriptor"
    assert saved["load"]["verify_seconds"] is not None
    assert "(hashed in 2.9 s). It loaded in 1.1 s." in check.paragraphs(found)[1]
    # The limit of the graphics processor is printed where the engine said it, and decides nothing.
    assert check.paragraphs(found)[3].splitlines()[-1] == (
        "   The system gives the graphics processor at most 20.00 GB."
    )
    assert "graphics processor at most" not in check.paragraphs(a_result())[3]
    assert check.paragraphs(found)[0].endswith(
        "Graphics processor: yes, 33 of 33 layers (the engine's own report)."
    )
    assert "at the median (slowest: 0.1)." in check.paragraphs(found)[2]


# -- the engine's files -------------------------------------------------------------------------


def test_one_changed_byte_in_a_library_fails_before_any_process_is_started(scene: Scene) -> None:
    library = scene.packages / "lib64" / "libggml.so.1"  # a file that nothing would load
    body = bytearray(library.read_bytes())
    body[100] ^= 1
    library.write_bytes(bytes(body))
    found = scene.run()
    assert check.verdict(found) == (
        "FAILED: the engine's files are not the ones that were measured.",
        2,
    )
    assert scene.starts() == []
    assert check.paragraphs(found) == []
    saved = check.record(found)["engine"]
    assert saved["state"] == "other_files"
    assert saved["as_measured"] is False
    listed = scene.listed.versions[0].files[LINUX].libraries
    assert saved["libraries"]["lib64/libggml.so.1"] == hashlib.sha256(bytes(body)).hexdigest()
    assert saved["libraries"]["lib64/libggml.so.1"] != listed["lib64/libggml.so.1"]
    assert saved["libraries"]["llama_cpp/lib/libllama.so"] == listed["llama_cpp/lib/libllama.so"]
    assert set(saved["python_files"]) == {
        "llama_cpp/llama_cpp.py",
        "llama_cpp/_ctypes_extensions.py",
    }
    # A changed Python file of the binding is such a file too; a missing one is recorded as null.
    put_engine(scene.packages)
    (scene.packages / "llama_cpp" / "llama_cpp.py").write_text("# other declarations\n")
    library.unlink()
    saved = check.record(scene.run())["engine"]
    assert saved["state"] == "other_files"
    assert saved["libraries"]["lib64/libggml.so.1"] is None
    assert scene.starts() == []


@pytest.mark.parametrize(
    ("change", "line"),
    [
        ("missing", "FAILED: answers are not installed."),
        ("another version", "FAILED: the engine is not a version that was measured."),
        ("withdrawn", "FAILED: this version of the engine has a known flaw."),
        ("no package beside it", "FAILED: answers are not installed."),
    ],
)
def test_an_engine_that_is_not_the_measured_one_ends_the_check_at_once(
    scene: Scene, change: str, line: str
) -> None:
    if change == "missing":
        shutil.rmtree(scene.packages)
        scene.packages.mkdir()
    elif change == "another version":
        put_engine(scene.packages, "9.9.8")
    elif change == "withdrawn":
        put_engine(scene.packages, "9.9.8")
        scene.listed = made_up_list(withdrawn=("9.9.8",))
    else:
        (scene.packages / "typing_extensions.py").unlink()
    found = scene.run()
    assert check.verdict(found) == (line, 2)
    assert scene.starts() == []
    assert found.file == ""
    assert found.judged == ()


def test_a_loaded_library_that_is_not_a_listed_file_is_the_same_failure(scene: Scene) -> None:
    listed = str(scene.packages / "llama_cpp" / "lib" / "libllama.so")
    scene.table(info={"libraries": [listed]})
    found = scene.run()
    assert check.verdict(found)[1] == 0
    assert check.record(found)["engine"]["loaded"] == ["llama_cpp/lib/libllama.so"]

    scene.table(info={"libraries": [listed, "/usr/lib/somewhere/libggml-base.so.1"]})
    found = scene.run()
    assert check.verdict(found) == (
        "FAILED: the engine's files are not the ones that were measured.",
        2,
    )
    saved = check.record(found)
    assert saved["engine"]["as_measured"] is False
    assert saved["engine"]["state"] == "other_files"
    assert found.load is None
    assert found.judged == ()

    # A process that does not say what it loaded fails nothing by that.
    scene.table(info={"libraries": "not known"})
    found = scene.run()
    assert check.verdict(found)[1] == 0
    assert check.record(found)["engine"]["loaded"] is None


def test_the_process_is_handed_the_lists_files_for_this_platform(scene: Scene) -> None:
    scene.table(echo=True)
    seen: list[dict[str, Any]] = []
    real = reading.ReaderProcess.info

    def spy(self: reading.ReaderProcess, **how: Any) -> dict[str, Any]:
        reply = real(self, **how)
        seen.append(reply)
        return reply

    scene.monkeypatch.setattr(reading.ReaderProcess, "info", spy)
    scene.run()
    assert seen[0]["engine_versions"] == [VERSION]
    assert seen[0]["request"]["engine"] == {
        VERSION: dict(scene.listed.engine_files(LINUX)[VERSION])
    }


# -- the model file -----------------------------------------------------------------------------


def test_a_missing_file_another_file_and_a_file_that_is_arriving(scene: Scene) -> None:
    path = modelstore.file_path(scene.row)
    flipped = bytearray(BODY)
    flipped[2000] ^= 1
    path.write_bytes(bytes(flipped))  # the right size, other bytes
    assert check.verdict(scene.run()) == (
        "FAILED: the model file is not the one that was measured.",
        2,
    )
    path.write_bytes(b"another model's file, of another size")
    assert (
        check.verdict(scene.run())[0] == "FAILED: the model file is not the one that was measured."
    )
    path.unlink()
    assert check.verdict(scene.run()) == ("FAILED: the model file is missing.", 2)
    modelstore.part_path(scene.row).write_bytes(BODY[:100])
    found = scene.run()
    assert check.verdict(found) == ("FAILED: the model file is missing.", 2)
    assert scene.starts() == []
    assert check.paragraphs(found) == [
        f"1. The engine. llama-cpp-python {VERSION}, and its files are the ones that were measured."
    ]
    shutil.rmtree(modelstore.check_dir())
    assert check.verdict(scene.run()) == ("FAILED: the model file is missing.", 2)


def test_a_folder_of_model_files_that_others_can_read_is_named_as_the_fault(scene: Scene) -> None:
    folder = modelstore.check_dir()
    folder.chmod(0o755)
    try:
        with pytest.raises(GateError, match="chmod 700"):
            scene.run()
    finally:
        folder.chmod(0o700)


def test_a_row_without_a_reference_of_its_file_cannot_be_checked(scene: Scene) -> None:
    other = dataclasses.replace(reference_for(scene.row), file_sha256="ef" * 32)
    with pytest.raises(check.CheckDataError, match="holds no run of"):
        scene.run(held=other)
    assert scene.starts() == []
    # No row at all is a line of the check, not an error.
    assert check.verdict(scene.run(row=None)) == (
        "FAILED: no measured model fits this computer's memory.",
        2,
    )


# -- loading, the graphics processor, and a process that stops ---------------------------------


@pytest.mark.parametrize(
    ("behaviour", "line"),
    [
        ({"load": {"refuse_with": "out_of_memory"}}, "not enough memory"),
        ({"load": {"refuse_with": "load_failed"}}, "the engine stopped"),
        ({"load": {"refuse_with": "internal"}}, "the engine stopped"),
        ({"load": {"refuse_with": "bad_file"}}, "the list does not fit the file"),
        ({"load": {"die_after_request": True}}, "the engine stopped"),
        ({"load": {"never_answer": True}}, "it took too long"),
        ({"info": {"die_after_request": True}}, "the engine stopped"),
    ],
)
def test_a_load_that_fails_gives_its_reason_in_fixed_words(
    scene: Scene, behaviour: dict[str, Any], line: str
) -> None:
    scene.monkeypatch.setattr(check, "LOAD_SECONDS", 1.0)
    scene.table(behaviour=behaviour)
    found = scene.run()
    assert check.verdict(found) == (f"FAILED: the model could not be loaded: {line}.", 1)
    assert found.tries["file_limit"] == Try(True, False, False)
    assert found.tries["no_file_limit"] == Try()  # off a Mac there is one try
    assert len(scene.starts()) == 1
    assert len(check.paragraphs(found)) == 2
    assert check.paragraphs(found)[1].endswith("is the file that was measured (hashed in 0.0 s).")


@pytest.mark.parametrize(
    ("refusal", "line"),
    [
        ("no_engine", "FAILED: answers are not installed."),
        ("engine_not_measured", "FAILED: the engine's files are not the ones that were measured."),
    ],
)
def test_a_process_that_refuses_the_engine_is_believed(
    scene: Scene, refusal: str, line: str
) -> None:
    scene.table(behaviour={"info": {"refuse_with": refusal}})
    found = scene.run()
    assert check.verdict(found) == (line, 2)
    assert check.paragraphs(found) == []
    assert check.record(found)["engine"]["as_measured"] is False


@pytest.mark.parametrize(
    ("load", "info", "mac", "second", "line", "code"),
    [
        (
            {"gpu_layers": "not known"},
            {},
            True,
            "not known (the engine did not say).",
            "FAILED: the engine did not say whether it uses the graphics processor.",
            1,
        ),
        (
            {"gpu_layers": [20, 33]},
            {},
            True,
            "no, 20 of 33 layers (the engine's own report).",
            "FAILED: the engine does not use this Mac's graphics processor.",
            1,
        ),
        (
            {"gpu_layers": [0, 33]},
            {},
            True,
            "no, 0 of 33 layers (the engine's own report).",
            "FAILED: the engine does not use this Mac's graphics processor.",
            1,
        ),
        (
            {"gpu_layers": [33, 33]},
            {},
            True,
            "yes, 33 of 33 layers (the engine's own report).",
            "PASSED on this Mac.",
            0,
        ),
        (
            {"gpu_layers": "not known"},
            {"gpu_build": False},
            True,
            "no (this build has none).",
            "FAILED: the engine does not use this Mac's graphics processor.",
            1,
        ),
        (
            {"gpu_layers": "not known"},
            {"gpu_build": False},
            False,
            "no (this build has none).",
            "PASSED on this computer, on the processor only.",
            0,
        ),
        (
            {"gpu_layers": [20, 33]},
            {},
            False,
            "no, 20 of 33 layers (the engine's own report).",
            "FAILED: the engine does not use this computer's graphics processor.",
            1,
        ),
    ],
)
def test_the_graphics_processor_is_what_the_engine_itself_reported(
    scene: Scene, load: dict, info: dict, mac: bool, second: str, line: str, code: int
) -> None:
    scene.machine = a_machine(scene.packages, mac=mac, gib=32)
    scene.table(load=load, info=info)
    found = scene.run()
    assert check.verdict(found) == (line, code)
    assert check.paragraphs(found)[0].splitlines()[1] == f"   Graphics processor: {second}"
    assert len(check.paragraphs(found)) == 5  # the answers came all the same
    saved = check.record(found)
    layers = load["gpu_layers"]
    assert saved["load"]["layers_gpu"] == (layers[0] if isinstance(layers, list) else None)
    assert saved["engine"]["gpu_build"] is info.get("gpu_build", True)


def test_the_layers_by_device_are_recorded_as_the_engine_gave_them_and_decide_nothing(
    scene: Scene,
) -> None:
    """The engine's second report, which it makes on every build: for whoever reads the file."""
    scene.table(info={"gpu_build": False}, load={"gpu_layers": "not known"})
    plain = scene.run()
    assert check.record(plain)["load"]["layers_by_device"] == {"MTL0": 33}
    for given, kept in (
        ({"CPU": 33}, {"CPU": 33}),
        ({"CPU": 1, "MTL0": 32}, {"CPU": 1, "MTL0": 32}),
        ({}, None),
        ("CPU", None),
        ({"CPU": "33", "GPU": True, "": 2, "a\nb": 3, "MTL0": 33}, {"MTL0": 33}),
        ({"d" * 100: 1}, {"d" * 64: 1}),
        ({f"device {n}": n for n in range(40)}, {f"device {n}": n for n in range(16)}),
    ):
        found = dataclasses.replace(plain, load={**(plain.load or {}), "layers_by_device": given})
        assert found.layers_by_device == kept
        assert check.record(found)["load"]["layers_by_device"] == kept
        # Neither the last line nor a paragraph follows it.
        assert check.verdict(found) == check.verdict(plain)
        assert check.paragraphs(found) == check.paragraphs(plain)
    assert a_result(load=None).layers_by_device is None
    assert check.record(a_result(row=None))["load"]["layers_by_device"] is None


def test_a_process_that_stops_while_answering_ends_the_run_there(scene: Scene) -> None:
    data = check.bench()
    fifth = f"Question: {data.questions[data.draw[4]]['question']}"
    table = a_table()
    table["answers"][fifth]["behaviour"] = {"die_after_request": True}
    (scene.home / "table-limited.json").write_text(json.dumps(table), encoding="utf-8")
    found = scene.run()
    assert check.verdict(found) == (
        "FAILED: the model stopped while answering: the engine stopped.",
        1,
    )
    assert [one.id for one in found.judged] == list(data.draw[:4])
    assert len(check.paragraphs(found)) == 2
    saved = check.record(found)
    assert (saved["answers"]["asked"], saved["answers"]["answered"]) == (30, 4)
    assert saved["memory"]["child_peak_resident_bytes"] is None
    assert saved["memory"]["fits_this"] is None

    table["answers"][fifth]["behaviour"] = {"never_answer": True}
    (scene.home / "table-limited.json").write_text(json.dumps(table), encoding="utf-8")
    scene.monkeypatch.setattr(check, "ANSWER_SECONDS", 1.0)
    found = scene.run()
    assert check.verdict(found) == (
        "FAILED: the model stopped while answering: it took too long.",
        1,
    )
    assert len(found.judged) == 4


def test_an_answer_gets_120_seconds() -> None:
    assert check.ANSWER_SECONDS == 120.0


# -- the tries ----------------------------------------------------------------------------------


def test_on_a_mac_a_load_that_fails_under_the_file_limit_is_tried_without_it(scene: Scene) -> None:
    scene.machine = a_machine(scene.packages, mac=True, gib=32)
    scene.table(limited={"behaviour": {"load": {"die_after_request": True}}})
    found = scene.run()
    assert check.verdict(found) == ("PASSED on this Mac.", 0)
    assert found.tries["file_limit"] == Try(True, False, False)
    assert found.tries["no_file_limit"] == Try(True, True, True)
    assert found.tries["macos_tool"] == Try()
    assert ["--no-fsize-limit" in line for line in scene.starts()] == [False, True]
    assert check.record(found)["tries"] == {
        "file_limit": {"tried": True, "loaded": False, "answered": False},
        "no_file_limit": {"tried": True, "loaded": True, "answered": True},
        "macos_tool": {"tried": False, "loaded": None, "answered": None},
    }


def test_a_first_answer_that_fails_under_the_limit_is_a_reason_for_the_second_try(
    scene: Scene,
) -> None:
    scene.machine = a_machine(scene.packages, mac=True, gib=32)
    scene.table(limited={"behaviour": {"answer": {"die_after_request": True}}})
    found = scene.run()
    assert found.tries["file_limit"] == Try(True, True, False)
    assert found.tries["no_file_limit"] == Try(True, True, True)
    assert check.verdict(found)[1] == 0
    assert found.same_class == 30


def test_a_failure_the_limit_cannot_explain_is_not_tried_again(scene: Scene) -> None:
    scene.machine = a_machine(scene.packages, mac=True, gib=32)
    scene.table(behaviour={"load": {"refuse_with": "out_of_memory"}})
    found = scene.run()
    assert found.tries["no_file_limit"] == Try()
    assert len(scene.starts()) == 1
    # Both tries failing is the failure of the second.
    scene.table(behaviour={"load": {"refuse_with": "load_failed"}})
    scene.started.unlink()
    found = scene.run()
    assert found.tries["file_limit"] == found.tries["no_file_limit"] == Try(True, False, False)
    assert check.verdict(found) == ("FAILED: the model could not be loaded: the engine stopped.", 1)
    assert len(scene.starts()) == 2


def test_on_a_mac_the_folders_where_programs_leave_files_are_looked_at(
    scene: Scene, tmp_path: Path
) -> None:
    scene.machine = a_machine(scene.packages, mac=True, gib=32)
    caches = tmp_path / "Library" / "Caches"
    (caches / "other-app").mkdir(parents=True)
    (caches / "other-app" / "grows.db").write_bytes(b"1")
    (caches / "stays").write_bytes(b"as it is")
    places = {"Library/Caches": caches, "DiagnosticReports": tmp_path / "none"}
    scene.monkeypatch.setattr(check, "_watched_places", lambda: places)
    real = check.ask

    def and_files_appear(*args: Any, **how: Any) -> list[check.Asked]:
        (caches / "com.apple.metal").mkdir(exist_ok=True)
        (caches / "com.apple.metal" / "libllama-shaders.cache").write_bytes(b"compiled")
        (caches / "Python-crash.ips").write_bytes(b"a report")
        (caches / "other-app" / "grows.db").write_bytes(b"12345")
        (caches / "other-app" / "new").write_bytes(b"x")
        return real(*args, **how)

    scene.monkeypatch.setattr(check, "ask", and_files_appear)
    saved = check.record(scene.run())["disk"]
    assert saved == {
        "looked_in": ["Library/Caches"],
        "named": [
            "Library/Caches/Python-crash.ips",
            "Library/Caches/com.apple.metal/libllama-shaders.cache",
        ],
        "others": 2,
        "complete": True,
    }
    # Off a Mac nothing is looked at.
    scene.machine = a_machine(scene.packages)
    assert check.record(scene.run())["disk"] == {
        "looked_in": [],
        "named": [],
        "others": 0,
        "complete": True,
    }


# -- check.json ---------------------------------------------------------------------------------

CHECK_KEYS = {
    "date": None,
    "full": None,
    "machine": {
        "system",
        "release",
        "macos",
        "chip",
        "memory_bytes",
        "python",
        "implementation",
        "environment",
    },
    "engine": {
        "binding",
        "version",
        "state",
        "platform",
        "gpu_build",
        "libraries",
        "python_files",
        "as_measured",
        "loaded",
    },
    "row": None,
    "file": None,
    "file_sha256": None,
    "file_bytes": None,
    "load": {
        "verify_seconds",
        "hash_seconds",
        "load_seconds",
        "layers_gpu",
        "layers_total",
        "layers_by_device",
        "gpu_limit_bytes",
        "through",
    },
    "tries": {"file_limit", "no_file_limit", "macos_tool"},
    "speed": {
        "median_seconds",
        "slowest_seconds",
        "read_tokens_per_second",
        "write_tokens_per_second",
    },
    "memory": {
        "child_peak_resident_bytes",
        "child_footprint_bytes",
        "system_fell_bytes",
        "tier",
        "budget_bytes",
        "fits_this",
        "fits_32",
    },
    "answers": {
        "asked",
        "answered",
        "passages",
        "same_class",
        "same_text",
        "new_text",
        "there",
        "here",
        "absent_not_declined",
        "questions",
    },
    "disk": {"looked_in", "named", "others", "complete"},
    "verdict": {"line", "code"},
}
"""Every key of the part ``check``, and the keys of each of its objects."""

SELFTEST_KEYS = {
    "date",
    "row",
    "file_sha256",
    "engine",
    "tries",
    "gpu_build",
    "layers_gpu",
    "layers_total",
    "seconds",
    "line",
}


def test_the_check_part_has_exactly_its_keys(scene: Scene) -> None:
    for found in (scene.run(), a_result(row=None), a_result(engine=engine_in("missing"))):
        saved = check.record(found)
        assert set(saved) == set(CHECK_KEYS)
        for name, keys in CHECK_KEYS.items():
            if keys is not None:
                assert set(saved[name]) == keys, name
        for one in saved["tries"].values():
            assert set(one) == {"tried", "loaded", "answered"}
        for one in saved["answers"]["questions"].values():
            assert set(one) == {"class", "there", "same_text", "marks", "seconds", "cut"}
        json.dumps(saved, allow_nan=False)
    whole = check.record(scene.run())
    assert whole["date"].endswith("Z")
    assert len(whole["date"]) == 20
    assert whole["machine"] == {
        "system": "Linux",
        "release": "24.1.0",
        "macos": None,
        "chip": "x86_64",
        "memory_bytes": 16 * GIB,
        "python": "3.13.1",
        "implementation": "CPython",
        "environment": "venv",
    }
    assert (whole["row"], whole["file"]) == (ROW_ID, "measured")
    assert (whole["file_sha256"], whole["file_bytes"]) == (scene.row.file.sha256, len(BODY))
    assert whole["engine"]["binding"] == "llama-cpp-python"
    assert (whole["engine"]["version"], whole["engine"]["platform"]) == (VERSION, LINUX)
    assert whole["engine"]["state"] == "ready"
    assert whole["engine"]["as_measured"] is True
    assert whole["engine"]["libraries"] == dict(scene.listed.versions[0].files[LINUX].libraries)


def test_the_date_is_the_moment_of_the_run_in_universal_time(scene: Scene) -> None:
    moment = datetime(2026, 11, 26, 18, 20, 40, tzinfo=timezone.utc)
    assert check.record(scene.run(now=moment))["date"] == "2026-11-26T18:20:40Z"


def test_each_part_of_the_file_is_replaced_by_its_own_writer_only(scene: Scene) -> None:
    path = modelstore.check_json_path()
    assert check.load_saved() is None
    first = check.record(scene.run())
    assert check.save("check", first) is True
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert check.load_saved() == {"format": 1, "check": first}

    found = check.selftest(scene.row, listed=scene.listed, machine=scene.machine)
    assert check.save("selftest", check.selftest_record(found)) is True
    held = check.load_saved()
    assert held is not None
    assert list(held) == ["format", "selftest", "check"]
    assert held["check"] == first
    assert set(held["selftest"]) == SELFTEST_KEYS

    second = check.record(scene.run(full=True))
    assert check.save("check", second) is True
    again = check.load_saved()
    assert again is not None
    assert again["check"] == second != first
    assert again["selftest"] == held["selftest"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text("utf-8")) == again
    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(
        ["check.json", scene.row.file.name]
    )
    with pytest.raises(ValueError, match="part must be one of"):
        check.save("verdict", {})


def test_nothing_is_written_where_there_is_no_folder_of_model_files(scene: Scene) -> None:
    folder = modelstore.check_dir()
    shutil.rmtree(folder)
    assert check.save("check", check.record(a_result())) is False
    assert not folder.exists()
    assert check.load_saved() is None
    # Nor into a folder that others can read.
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    assert check.save("check", check.record(a_result())) is False
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"[1, 2]",
        b'{"format": 2, "check": {}}',
        b'{"check": {}}',
        b'{"format": 1, "format": 1}',
        b'{"format": 1, "check": {"a": NaN}}',
    ],
)
def test_a_file_this_version_did_not_write_counts_as_none(scene: Scene, content: bytes) -> None:
    path = modelstore.check_json_path()
    path.write_bytes(content)
    assert check.load_saved() is None
    # And the next writer replaces it.
    assert check.save("selftest", {"line": ""}) is True
    assert check.load_saved() == {"format": 1, "selftest": {"line": ""}}


def test_a_link_or_a_folder_in_the_files_place_is_not_read(scene: Scene, tmp_path: Path) -> None:
    path = modelstore.check_json_path()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text('{"format": 1, "check": {"verdict": {"code": 0}}}')
    path.symlink_to(elsewhere)
    assert check.load_saved() is None
    assert check.save("check", {"verdict": {"code": 1}}) is True
    assert not path.is_symlink()  # replaced, not followed
    assert json.loads(elsewhere.read_text())["check"]["verdict"]["code"] == 0
    # A part that is no object is dropped, the other is kept.
    path.write_text('{"format": 1, "check": [1], "selftest": {"line": ""}, "more": 1}')
    assert check.load_saved() == {"format": 1, "selftest": {"line": ""}}


# -- the self-test ------------------------------------------------------------------------------


def test_the_self_test_asks_the_first_fixed_question_and_judges_nothing(scene: Scene) -> None:
    asked: list[Any] = []
    real = reading.ReaderProcess.answer

    def spy(self: reading.ReaderProcess, pieces: Any, **how: Any) -> dict[str, Any]:
        asked.append(pieces)
        return real(self, pieces, **how)

    scene.monkeypatch.setattr(reading.ReaderProcess, "answer", spy)
    data = check.bench()
    first = data.questions[data.draw[0]]
    scene.table(texts={data.draw[0]: NEW_TEXT}, answers={})
    found = check.selftest(scene.row, listed=scene.listed, machine=scene.machine)
    assert len(asked) == 1
    assert asked[0][-3][1].endswith(f"Question: {first['question']}")
    assert all(text.strip() in asked[0][-3][1] for text in data.passages("product", data.draw[0]))
    assert (found.line, found.code) == ("", 0)  # whatever the answer was
    assert found.on_gpu is True
    assert found.layers == (33, 33)
    assert found.seconds == 0.0
    assert check.selftest_record(found) == {
        "date": found.date,
        "row": ROW_ID,
        "file_sha256": scene.row.file.sha256,
        "engine": VERSION,
        "tries": {
            "file_limit": {"tried": True, "loaded": True, "answered": True},
            "no_file_limit": {"tried": False, "loaded": None, "answered": None},
            "macos_tool": {"tried": False, "loaded": None, "answered": None},
        },
        "gpu_build": True,
        "layers_gpu": 33,
        "layers_total": 33,
        "seconds": 0.0,
        "line": "",
    }
    assert NEW_TEXT.split()[0] not in json.dumps(check.selftest_record(found))


@pytest.mark.parametrize(
    ("parts", "line", "code"),
    [
        (
            {"behaviour": {"load": {"refuse_with": "out_of_memory"}}},
            "FAILED: the model could not be loaded: not enough memory.",
            1,
        ),
        (
            {"behaviour": {"load": {"refuse_with": "bad_file"}}},
            "FAILED: the model could not be loaded: the list does not fit the file.",
            1,
        ),
        (
            {"behaviour": {"info": {"refuse_with": "engine_not_measured"}}},
            "FAILED: the engine's files are not the ones that were measured.",
            2,
        ),
        (
            {"behaviour": {"answer": {"die_after_request": True}}},
            "FAILED: the model stopped while answering: the engine stopped.",
            1,
        ),
        ({"load": {"gpu_layers": [20, 33]}}, "", 0),
        ({"load": {"gpu_layers": "not known"}}, "", 0),
        ({"info": {"gpu_build": False}, "load": {"gpu_layers": "not known"}}, "", 0),
    ],
)
def test_the_self_test_fails_only_where_a_line_applies_without_the_questions(
    scene: Scene, parts: dict[str, Any], line: str, code: int
) -> None:
    scene.table(**parts)
    found = check.selftest(scene.row, listed=scene.listed, machine=scene.machine)
    assert (found.line, found.code) == (line, code)
    if not line:
        assert found.on_gpu is not True  # so the setup names the check instead of the processor
        assert found.seconds == 0.0
    else:
        assert found.seconds is None
    assert check.selftest_record(found)["line"] == line


def test_the_self_test_makes_the_two_tries_on_a_mac(scene: Scene) -> None:
    scene.machine = a_machine(scene.packages, mac=True, gib=32)
    scene.table(limited={"behaviour": {"load": {"die_after_request": True}}})
    found = check.selftest(scene.row, listed=scene.listed, machine=scene.machine)
    assert (found.line, found.code) == ("", 0)
    assert check.selftest_record(found)["tries"] == {
        "file_limit": {"tried": True, "loaded": False, "answered": False},
        "no_file_limit": {"tried": True, "loaded": True, "answered": True},
        "macos_tool": {"tried": False, "loaded": None, "answered": None},
    }


# -- the command --------------------------------------------------------------------------------


def at_the_command_line(scene: Scene) -> None:
    """Make the command see the scene's list, computer and reference."""
    scene.monkeypatch.setattr(readers, "load", lambda: scene.listed)
    scene.monkeypatch.setattr(Machine, "here", classmethod(lambda cls: scene.machine))
    scene.monkeypatch.setattr(check, "reference", lambda row_id: reference_for(scene.row))


def test_the_command_prints_five_paragraphs_and_the_last_line_and_writes_the_file(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    at_the_command_line(scene)
    scene.table(info={"gpu_build": False}, load={"gpu_layers": "not known"})
    assert cli.main(["gate", "check"]) == 0
    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert [line[:2] for line in lines if line[:1].isdigit()] == ["1.", "2.", "3.", "4.", "5."]
    assert "   Graphics processor: no (this build has none)." in lines
    assert lines[-1] == "PASSED on this computer, on the processor only."
    assert err == ""
    held = check.load_saved()
    assert held is not None
    assert set(held) == {"format", "check"}
    assert held["check"]["verdict"] == {"line": lines[-1], "code": 0}
    assert held["check"]["answers"]["same_class"] == 30

    assert cli.main(["gate", "check", "--full"]) == 0
    assert "5. Answers. 90 fixed questions" in capsys.readouterr().out
    held = check.load_saved()
    assert held is not None
    assert held["check"]["full"] is True


def test_the_command_ends_with_the_code_of_its_last_line(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    at_the_command_line(scene)
    scene.table(texts=dict.fromkeys(swapped(4), NEW_TEXT))  # four right answers lost
    assert cli.main(["gate", "check"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "FAILED: 4 of 30 answers fall in another class than the measured ones."
    held = check.load_saved()
    assert held is not None
    assert held["check"]["verdict"]["code"] == 1

    modelstore.file_path(scene.row).unlink()
    assert cli.main(["gate", "check"]) == 2
    out = capsys.readouterr().out.splitlines()
    assert out == [
        f"1. The engine. llama-cpp-python {VERSION}, and its files are the ones that were "
        "measured.",
        "FAILED: the model file is missing.",
    ]
    held = check.load_saved()
    assert held is not None
    assert held["check"]["verdict"]["code"] == 2

    shutil.rmtree(scene.packages)
    scene.packages.mkdir()
    assert cli.main(["gate", "check"]) == 2
    out = capsys.readouterr().out.splitlines()
    command = enginesetup.install_command(key=LINUX, readers=scene.listed)
    assert command is not None
    assert out == [
        "FAILED: answers are not installed.",
        "`wdva gate setup` installs a measured engine. The command it runs, after asking:",
        f"  {command.line}",
    ]


def test_the_command_takes_a_row_by_its_id(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.listed = made_up_list(status="measured")
    scene.row = scene.listed.rows[0]
    at_the_command_line(scene)
    # Nothing is chosen while the row's run through the app is not marked.
    assert cli.main(["gate", "check"]) == 2
    out, err = capsys.readouterr()
    assert out.splitlines()[-1] == "FAILED: no measured model fits this computer's memory."
    assert err == ""
    assert cli.main(["gate", "check", "--reader", ROW_ID]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[-1] == "PASSED on this computer."
    assert err == (
        "Phi-4-mini is on the list as measured, but its answers through the app itself are "
        "not marked yet. The app does not use it until they are.\n"
    )
    assert cli.main(["gate", "check", "--reader", "nothing"]) == 2
    out, err = capsys.readouterr()
    assert (out, err) == ("", "nothing is not on the list of measured models that can answer.\n")


def test_the_command_on_a_computer_that_did_not_say_its_memory(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """Decision L4.5: a sentence of its own, and ``--reader`` still works there."""
    scene.machine = dataclasses.replace(scene.machine, memory_bytes=0)
    at_the_command_line(scene)
    assert cli.main(["gate", "check"]) == 2
    out, err = capsys.readouterr()
    assert out.splitlines()[-1] == "FAILED: this computer did not say how much memory it has."
    assert "no measured model fits" not in out
    assert err == ""
    assert scene.starts() == []
    assert cli.main(["gate", "check", "--reader", ROW_ID]) == 0
    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert "4. Memory. This computer did not say how much memory it has." in lines
    assert lines[-1].startswith("PASSED on this computer")
    # One warning line: the named model was loaded with nothing held against a budget.
    assert err == check.NOT_HELD + "\n"
    assert err == (
        "Warning: this computer did not say how much memory it has, so the model you named "
        "was not held against a memory budget.\n"
    )
    held = check.load_saved()
    assert held is not None
    assert held["check"]["machine"]["memory_bytes"] == 0
    assert held["check"]["memory"]["fits_this"] is None


def test_the_check_takes_no_store_and_opens_no_vault() -> None:
    parser = cli.build_parser()
    assert parser.parse_args(["gate", "check"]).full is False
    assert parser.parse_args(["gate", "check", "--full"]).full is True
    assert parser.parse_args(["gate", "check", "--reader", "x"]).reader == "x"
    for bad in (["--store", "/v"], ["--ful"], ["extra"]):
        with pytest.raises(SystemExit) as stopped:
            parser.parse_args(["gate", "check", *bad])
        assert stopped.value.code == 2
    source = Path(check.__file__).read_text(encoding="utf-8")
    vaults = {"wdva.gate.store", "wdva.gate.core", "wdva.gate.ledger", "wdva.vault", "wdva.keys"}
    imported = [name for name, _, _ in imports_of(source, "wdva.gate.check")]
    assert [name for name in imported if is_or_under(name, vaults | {"wdva.fetch"})] == []
    assert "wdva.gate.reading" in imported
    assert "wdva.gate.benchrule" in imported


def test_the_counter_of_questions_is_drawn_only_where_somebody_watches() -> None:
    class Terminal:
        def __init__(self, watched: bool) -> None:
            self.watched, self.written = watched, ""

        def isatty(self) -> bool:
            return self.watched

        def write(self, text: str) -> None:
            self.written += text

        def flush(self) -> None:
            pass

    assert check._counter(Terminal(False)) is None
    terminal = Terminal(True)
    show = check._counter(terminal)
    assert show is not None
    show(1, 30)
    show(30, 30)
    assert terminal.written == "\r  question 1 of 30\r  question 30 of 30\n"


def test_the_environment_is_named_without_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = Machine.here()
    assert here.system == sys.platform
    assert here.memory_bytes == readers.physical_memory()
    assert here.environment in ("uv tool", "venv", "system")
    assert os.sep not in here.environment + here.python + here.implementation
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert check._environment() == "venv"
    (tmp_path / "uv-receipt.toml").write_text("[tool]\n")
    assert check._environment() == "uv tool"
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    (tmp_path / "uv-receipt.toml").unlink()
    assert check._environment() == "system"


# -- every row in the models folder, each on the questions of its languages (decision P2.5) -------


POLISH_ID = "made-up.polish"


def with_polish_row(scene: Scene, *, status: str = "product-path") -> Row:
    """The scene's list with a second row, offered for Polish only, whose file is put too."""
    scene.listed = made_up_list(polish=status)
    scene.row = scene.listed.rows[0]
    polish = readers.row_by_id(POLISH_ID, readers=scene.listed)
    assert polish is not None
    put_model(polish)
    scene.monkeypatch.setattr(readers, "load", lambda: scene.listed)
    scene.monkeypatch.setattr(Machine, "here", classmethod(lambda cls: scene.machine))
    by_id = {row.id: reference_for(row) for row in (scene.row, polish)}
    scene.monkeypatch.setattr(check, "reference", lambda row_id: by_id.get(row_id))
    return polish


def test_the_command_checks_every_row_in_the_folder_on_the_questions_of_its_languages(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    polish = with_polish_row(scene)
    scene.table(info={"gpu_build": False}, load={"gpu_layers": "not known"})
    assert cli.main(["gate", "check"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"{scene.row.name}, for questions in English and Polish:"
    assert f"{polish.name}, for questions in Polish:" in lines
    assert lines.count("PASSED on this computer, on the processor only.") == 2
    assert lines[-1] == "PASSED on this computer, on the processor only."
    held = check.load_saved()
    assert held is not None
    first = held["check"]
    assert (first["row"], first["answers"]["asked"]) == (scene.row.id, 30)
    (other,) = first["other_rows"]
    assert (other["row"], other["file_sha256"]) == (polish.id, polish.file.sha256)
    # The Polish row was asked the Polish questions of the fixed 30, and no others.
    data = check.bench()
    assert other["answers"]["asked"] == 11
    assert {data.questions[ident]["lang"] for ident in other["answers"]["questions"]} == {"pl"}
    assert "other_rows" not in other
    assert len(scene.starts()) == 2
    # The worst row decides the exit code; the first row's record stays first.
    scene.table(
        info={"gpu_build": False},
        load={"gpu_layers": "not known"},
        texts={ident: NEW_TEXT for ident in data.draw if data.questions[ident]["lang"] == "pl"},
    )
    # Six of the eleven Polish answers move to another class with that text.
    assert cli.main(["gate", "check"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert "FAILED: 6 of 30 answers fall in another class than the measured ones." in lines
    assert lines[-1] == "FAILED: 6 of 11 answers fall in another class than the measured ones."
    # With --reader, the named row alone.
    assert cli.main(["gate", "check", "--reader", POLISH_ID]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "FAILED: 6 of 11 answers fall in another class than the measured ones."
    assert not [line for line in lines if line.endswith("for questions in Polish:")]
    held = check.load_saved()
    assert held is not None
    assert held["check"]["row"] == POLISH_ID
    assert "other_rows" not in held["check"]


def test_a_row_in_the_folder_that_is_not_marked_or_does_not_fit_is_not_checked(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    polish = with_polish_row(scene, status="measured")
    scene.table(info={"gpu_build": False}, load={"gpu_layers": "not known"})
    assert cli.main(["gate", "check"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[-1] == "PASSED on this computer, on the processor only."
    assert err == check.NOT_CHECKED.format(name=polish.name) + "\n"
    assert len(scene.starts()) == 1
    held = check.load_saved()
    assert held is not None
    assert "other_rows" not in held["check"]
    # Its file not there: not named at all.
    modelstore.file_path(polish).unlink()
    assert cli.main(["gate", "check"]) == 0
    out, err = capsys.readouterr()
    assert polish.name not in out + err


def test_the_bars_shrink_with_the_questions_of_one_language() -> None:
    assert check.bars(False, 30) == check.bars(False) == check.Bars(28, 2, None)
    assert check.bars(True, 90) == check.bars(True) == check.Bars(84, 3, 1)
    # The Polish questions: 11 of the fixed 30, and 30 of the 90.
    data = check.bench()
    assert sum(data.questions[ident]["lang"] == "pl" for ident in data.draw) == 11
    assert check.bars(False, 11) == check.Bars(10, 1, None)
    assert check.bars(True, 30) == check.Bars(28, 1, 1)


def spied_prompts(scene: Scene) -> list[Any]:
    """Every prompt the stand-in for the model's process is given, as it is given."""
    asked: list[Any] = []
    real = reading.ReaderProcess.answer

    def spy(self: reading.ReaderProcess, pieces: Any, **how: Any) -> dict[str, Any]:
        asked.append(pieces)
        return real(self, pieces, **how)

    scene.monkeypatch.setattr(reading.ReaderProcess, "answer", spy)
    return asked


def told(pieces: Any) -> str | None:
    """The language a prompt names to answer in, or ``None`` where it names none."""
    text = " ".join(str(piece[1]) for piece in pieces)
    named = re.findall(r"Answer in (\w+), the language of the question\.", text)
    assert len(named) <= 1
    if named:
        assert answer.ANSWER_IN not in text
        return named[0]
    return None


@pytest.mark.parametrize("named", [False, True])
def test_the_check_names_the_language_where_its_reference_run_did(
    scene: Scene, named: bool
) -> None:
    """Finding F4 of the b7 review: the check puts each question as the run of its reference
    put it, naming the language to answer in (as the app does) only where that run did."""
    asked = spied_prompts(scene)
    held = dataclasses.replace(reference_for(scene.row), language_named=named)
    found = scene.run(held=held)
    assert found.complete
    data = check.bench()
    put = [ident for ident in data.draw if data.passages(held.passages, ident)]
    assert len(asked) == len(put)
    names = {"en": "English", "pl": "Polish"}
    for ident, pieces in zip(put, asked, strict=True):
        assert told(pieces) == (names[data.questions[ident]["lang"]] if named else None), ident


def test_the_shipped_references_were_made_without_naming_the_language() -> None:
    for row in readers.load().rows:
        held = check.reference(row.id)
        if held is not None:
            assert held.language_named is False, row.id


def test_a_reference_whose_language_named_is_not_true_or_false_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shipped = json.loads((check.BENCH_DIR / "reference" / f"{ROW_ID}.json").read_text())
    (tmp_path / "reference").mkdir()
    monkeypatch.setattr(check, "BENCH_DIR", tmp_path)
    for value, good in ((True, True), (False, True), ("yes", False), (1, False)):
        (tmp_path / "reference" / f"{ROW_ID}.json").write_text(
            json.dumps({**shipped, "language_named": value})
        )
        check.reference.cache_clear()
        try:
            if good:
                held = check.reference(ROW_ID)
                assert held is not None
                assert held.language_named is value
            else:
                with pytest.raises(check.CheckDataError, match="language_named"):
                    check.reference(ROW_ID)
        finally:
            check.reference.cache_clear()


def test_the_self_test_names_the_language_as_the_app_does(scene: Scene) -> None:
    asked = spied_prompts(scene)
    found = check.selftest(scene.row, listed=scene.listed, machine=scene.machine)
    assert (found.line, found.code) == ("", 0)
    (pieces,) = asked
    data = check.bench()
    assert data.questions[data.draw[0]]["lang"] == "en"
    assert told(pieces) == "English"


def test_the_self_test_of_a_row_for_polish_asks_a_polish_question(scene: Scene) -> None:
    asked: list[Any] = []
    real = reading.ReaderProcess.answer

    def spy(self: reading.ReaderProcess, pieces: Any, **how: Any) -> dict[str, Any]:
        asked.append(pieces)
        return real(self, pieces, **how)

    scene.monkeypatch.setattr(reading.ReaderProcess, "answer", spy)
    polish = with_polish_row(scene)
    data = check.bench()
    first = next(ident for ident in data.draw if data.questions[ident]["lang"] == "pl")
    assert data.questions[data.draw[0]]["lang"] == "en"
    found = check.selftest(polish, listed=scene.listed, machine=scene.machine)
    assert (found.line, found.code, found.row) == ("", 0, POLISH_ID)
    (pieces,) = asked
    assert pieces[-3][1].endswith(f"Question: {data.questions[first]['question']}")
