# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Whether answers work on this computer: ``wdva gate check`` and the self-test of the setup.

The check uses only what ships in this package: six invented documents, 90
questions about them, the passages a search finds for each, a fixed draw of 30
of the questions, and for each model of the list the answers of the project's
own run with their classes and the marks they were given (``data/bench/``). It
opens no vault and reads nothing of the owner's.

It looks in this order, and the first thing that is not as measured decides
the last line it prints:

1. the engine, without running any of it: the installed version and the hash
   of every file of it that runs (:func:`engine_report`);
2. the model file: there, of the row's size, and with the row's SHA-256;
3. the process that runs the model: it starts, loads the file and answers the
   questions; what it has loaded of the engine must be listed files;
4. the graphics processor, by the engine's own report and nothing else;
5. the answers: each gets one of three classes that a rule decides alone
   (*right*, *declined*, *neither*), and the classes are compared, question
   by question, with those of the project's run;
6. the memory the model's process took, against what a computer of this size
   may give it.

"Wrong" and "invented" are marks, not classes: the answers of the project's
run were read and marked by AI models working for this project, by the
benchmark's written rules, and not by people. The check never prints a mark
and never counts one for a text that was not read: an answer that is word for
word one that was marked carries that mark into ``check.json``, any other
carries none.

``check.json`` lies beside the model files and has two parts with one writer
each: ``selftest`` is written by ``wdva gate setup`` and ``check`` by ``wdva
gate check``; each replaces only its own. Neither part holds a text of a
question or of an answer.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import math
import os
import platform
import re
import stat
import statistics
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any

from wdva._util import atomic_write, strict_json_loads
from wdva.gate import answer, benchrule, brand, enginesetup, modelstore, readers, reading
from wdva.gate.errors import GateError
from wdva.gate.language import ENGLISH, question_language
from wdva.gate.readers import GIB, Readers, Row

__all__ = [
    "ANSWER_SECONDS",
    "CLASSES",
    "DOCUMENTS",
    "ENGINE_LINES",
    "EXIT_FAILED",
    "EXIT_NOT_READY",
    "EXIT_PASSED",
    "FORMAT",
    "MARK_WORDS",
    "NOT_HELD",
    "NO_MEMORY",
    "PARTS",
    "PL2_DOCUMENTS",
    "TABLES",
    "Asked",
    "Bars",
    "Bench",
    "CheckDataError",
    "CheckedMachine",
    "EngineReport",
    "Judged",
    "Machine",
    "Reference",
    "ReferenceAnswer",
    "Result",
    "SelfTest",
    "Try",
    "after",
    "ask",
    "bars",
    "bench",
    "bench_pl2",
    "checked_machines",
    "classify",
    "engine_report",
    "found_too_large",
    "load_saved",
    "main",
    "named_unheld",
    "paragraphs",
    "pick",
    "record",
    "reference",
    "run",
    "save",
    "selftest",
    "selftest_record",
    "small_mac_on_record",
    "start_line",
    "verdict",
]

FORMAT = 1
PARTS = ("selftest", "check")
"""The two parts of ``check.json``: the setup command writes the first, the check the second."""

CLASSES = ("right", "declined", "neither")
"""What the benchmark's rule alone makes of an answer."""

MARK_WORDS = ("right", "wrong", "declined", "invented")
"""The marks an answer was given when it was read, as the reference answers carry them."""

TABLES = ("benchmark", "product")
"""The two sets of passages the package holds for the questions: those the benchmark
used, and those the app's own search finds. A reference names the one it was made on."""

ANSWER_SECONDS = 120.0
"""How long one answer may take before the model's process is ended."""
LOAD_SECONDS = 600.0
INFO_SECONDS = reading.INFO_SECONDS

EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_NOT_READY = 2
"""Nothing was measured: the engine or the model file is not there or not the measured one."""

DATA_DIR = Path(__file__).resolve().parent / "data"
BENCH_DIR = DATA_DIR / "bench"
CORPUS_DIR = BENCH_DIR / "corpus"

DOCUMENTS = ("discharge", "engagement", "lab", "lease", "umowa", "wypis")
"""The six invented documents the 90 questions are about, by the names of their files in
``corpus``: the documents of the vault their passages were found in, and no others."""
PL2_DOCUMENTS = ("najem", "poradnia", "umowa", "wypis")
"""The four invented Polish documents the second set of Polish questions is about. Their
passages were found in a vault of their own, so that the 90's passages stay as they were."""
MACHINES_FILE = DATA_DIR / "checked_machines.json"

_QUESTION_KEYS = ("id", "doc", "lang", "kind", "question", "gold")
_MACHINE_KEYS = ("name", "system", "chip", "memory_gb", "date", "row", "engine", "line")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_SAVED_BYTES = 1 << 20
_READ_BYTES = 1 << 20
_SMALL_MAC_GB = 32
_DEVICES_MOST = 16
_DEVICE_CHARS = 64
# A failure of these kinds may come from the limit on written files; the others cannot.
_LIMIT_MAY_BE_WHY = ("load_failed", "internal", "died", "timeout")
_WATCH_WORDS = ("llama", "ggml", "python", brand.SLUG)
_WATCH_DEPTH = 3
_WATCH_MOST = 50_000


class CheckDataError(GateError):
    """The check's own data in the package does not have the form this version reads."""


# ---------------------------------------------------------------------------
# The data that ships with the package
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReferenceAnswer:
    """What the project's own run gave for one question. The text itself is not shipped."""

    sha256: str
    """Of the answer text in UTF-8, white space stripped at both ends."""
    klass: str
    """One of :data:`CLASSES`."""
    marks: tuple[str, ...]
    """One of :data:`MARK_WORDS` for each marking of the run."""


@dataclass(frozen=True)
class Reference:
    """The project's own run of one row's file: the answers the check compares with."""

    row: str
    file_sha256: str
    engine: str
    passages: str
    """One of :data:`TABLES`: the passages that run read, and so the ones the check reads."""
    product_path: bool
    answers: Mapping[str, ReferenceAnswer]
    language_named: bool = False
    """Whether the run's prompts named the language to answer in, as the app's do
    (``make_reference.py --name-language``). The check asks the same way."""


@dataclass(frozen=True)
class Bench:
    """The invented documents' questions and passages, as the package ships them."""

    questions: Mapping[str, Mapping[str, Any]]
    """By id, in the order of the file. Each has ``question`` and ``gold``."""
    texts: Mapping[str, str]
    tables: Mapping[str, Mapping[str, tuple[str, ...]]]
    """For each of :data:`TABLES`: a question's id and the keys of its passages, best first."""
    draw: tuple[str, ...]
    """The ids of the 30 fixed questions."""

    def passages(self, table: str, question_id: str) -> tuple[str, ...]:
        """The texts of a question's passages in one of the two tables."""
        return tuple(self.texts[key] for key in self.tables[table][question_id])


@dataclass(frozen=True)
class CheckedMachine:
    """A result the project has on record, with the computer named."""

    name: str
    system: str
    chip: str
    memory_gb: float
    date: str
    row: str
    engine: str
    line: str


def _json(path: Path) -> Any:
    try:
        return strict_json_loads(path.read_bytes())
    except (OSError, ValueError) as error:
        raise CheckDataError(f"{path.name} of the check's data cannot be read: {error}") from None


def _wrong(name: str, what: str) -> CheckDataError:
    return CheckDataError(f"{name} of the check's data: {what}")


def _questions(name: str) -> dict[str, Mapping[str, Any]]:
    questions: dict[str, Mapping[str, Any]] = {}
    try:
        lines = (BENCH_DIR / name).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as error:
        raise CheckDataError(f"the questions of the check cannot be read: {error}") from None
    for line in filter(None, (line.strip() for line in lines)):
        try:
            item = strict_json_loads(line)
        except ValueError as error:
            raise _wrong(name, str(error)) from None
        if not isinstance(item, dict) or tuple(item) != _QUESTION_KEYS:
            raise _wrong(name, "a question does not have its six keys")
        gold = item["gold"]
        plain = gold == "absent" or (
            isinstance(gold, list)
            and all(isinstance(group, list) for group in gold)
            and all(isinstance(text, str) for group in gold for text in group)
        )
        if not all(isinstance(item[key], str) for key in _QUESTION_KEYS[:5]) or not plain:
            raise _wrong(name, "a question has a value of the wrong kind")
        if item["id"] in questions:
            raise _wrong(name, f"two questions have the id {item['id']}")
        questions[item["id"]] = MappingProxyType(item)
    return questions


def _passages(
    name: str, questions: Mapping[str, Any], tables: Sequence[str]
) -> tuple[dict[str, str], dict[str, Mapping[str, tuple[str, ...]]]]:
    held = _json(BENCH_DIR / name)
    if not isinstance(held, dict) or not {"texts", *tables} <= set(held):
        raise _wrong(name, "a table is missing")
    texts = held["texts"]
    if not isinstance(texts, dict) or not all(isinstance(text, str) for text in texts.values()):
        raise _wrong(name, "texts must be an object of texts")
    found: dict[str, Mapping[str, tuple[str, ...]]] = {}
    for table_name in tables:
        table = held[table_name]
        if not isinstance(table, dict) or set(table) != set(questions):
            raise _wrong(name, f"the table {table_name} does not cover the questions")
        for keys in table.values():
            if not isinstance(keys, list) or not all(key in texts for key in keys):
                raise _wrong(name, f"the table {table_name} names a passage that is not there")
        found[table_name] = MappingProxyType({ident: tuple(keys) for ident, keys in table.items()})
    return dict(texts), found


@functools.lru_cache(maxsize=1)
def bench() -> Bench:
    """The questions, the passages and the draw of 30, read from the package."""
    questions = _questions("questions.jsonl")
    texts, tables = _passages("passages.json", questions, TABLES)
    drawn = _json(BENCH_DIR / "draw30.json")
    ids = drawn.get("ids") if isinstance(drawn, dict) else None
    if not isinstance(ids, list) or len(set(ids)) != len(ids) or not set(ids) <= set(questions):
        raise _wrong("draw30.json", "the ids are not questions, each once")
    return Bench(
        questions=MappingProxyType(questions),
        texts=MappingProxyType(texts),
        tables=MappingProxyType(tables),
        draw=tuple(ids),
    )


@functools.lru_cache(maxsize=1)
def bench_pl2() -> Bench:
    """The second set of Polish questions, with the passages of their own vault.

    Only the table ``product`` is held: the set was written after the
    benchmark's search was last run. It has no draw. The check of a computer
    does not ask it; ``tests/data/answers/make_reference.py --set pl2`` does.
    """
    questions = _questions("questions-pl2.jsonl")
    texts, tables = _passages("passages-pl2.json", questions, ("product",))
    return Bench(
        questions=MappingProxyType(questions),
        texts=MappingProxyType(texts),
        tables=MappingProxyType(tables),
        draw=(),
    )


@functools.lru_cache(maxsize=8)
def reference(row_id: str) -> Reference | None:
    """The project's own run of a row's file, or ``None`` when the package holds none for it."""
    path = BENCH_DIR / "reference" / f"{row_id}.json"
    if not path.is_file():
        return None
    held = _json(path)
    name = path.name
    if not isinstance(held, dict) or held.get("format") != FORMAT:
        raise _wrong(name, f"format must be {FORMAT}")
    for key in ("row", "file_sha256", "engine", "passages"):
        if not isinstance(held.get(key), str):
            raise _wrong(name, f"{key} must be a text")
    if held["passages"] not in TABLES or not isinstance(held.get("product_path"), bool):
        raise _wrong(name, "it does not say which passages the run read")
    if held["row"] != row_id or _SHA256.fullmatch(held["file_sha256"]) is None:
        raise _wrong(name, "it is not about this row")
    if not isinstance(held.get("language_named", False), bool):
        raise _wrong(name, "language_named must be true or false")
    answers: dict[str, ReferenceAnswer] = {}
    entries = held.get("answers")
    if not isinstance(entries, dict):
        raise _wrong(name, "answers must be an object")
    for ident, entry in entries.items():
        good = (
            isinstance(entry, dict)
            and isinstance(entry.get("sha256"), str)
            and _SHA256.fullmatch(entry["sha256"]) is not None
            and entry.get("class") in CLASSES
            and isinstance(entry.get("marks"), list)
            and all(mark in MARK_WORDS for mark in entry["marks"])
        )
        if not good:
            raise _wrong(name, f"the answer to {ident} does not have its hash, class and marks")
        answers[ident] = ReferenceAnswer(entry["sha256"], entry["class"], tuple(entry["marks"]))
    return Reference(
        row=held["row"],
        file_sha256=held["file_sha256"],
        engine=held["engine"],
        passages=held["passages"],
        product_path=held["product_path"],
        answers=MappingProxyType(answers),
        language_named=held.get("language_named", False),
    )


@functools.lru_cache(maxsize=1)
def checked_machines() -> tuple[CheckedMachine, ...]:
    """The results the project has on record, each with the computer named."""
    held = _json(MACHINES_FILE)
    name = MACHINES_FILE.name
    if not isinstance(held, dict) or set(held) != {"format", "machines"}:
        raise _wrong(name, "it must have the keys format and machines")
    if held["format"] != FORMAT or not isinstance(held["machines"], list):
        raise _wrong(name, f"format must be {FORMAT} and machines a list")
    machines = []
    for entry in held["machines"]:
        if not isinstance(entry, dict) or set(entry) != set(_MACHINE_KEYS):
            raise _wrong(name, "an entry does not have its eight keys")
        size = entry["memory_gb"]
        texts = all(isinstance(entry[key], str) for key in _MACHINE_KEYS if key != "memory_gb")
        if not texts or isinstance(size, bool) or not isinstance(size, (int, float)):
            raise _wrong(name, "an entry has a value of the wrong kind")
        machines.append(CheckedMachine(**{key: entry[key] for key in _MACHINE_KEYS}))
    return tuple(machines)


def small_mac_on_record() -> bool:
    """Whether the project has a result from a Mac with 32 GB of memory or less."""
    return any(
        machine.system == "Darwin" and machine.memory_gb <= _SMALL_MAC_GB
        for machine in checked_machines()
    )


# ---------------------------------------------------------------------------
# This computer
# ---------------------------------------------------------------------------


def _environment() -> str:
    if os.path.isfile(os.path.join(sys.prefix, "uv-receipt.toml")):
        return "uv tool"
    return "venv" if sys.prefix != sys.base_prefix else "system"


@dataclass(frozen=True)
class Machine:
    """What the check reads of the computer it runs on. A test hands in another."""

    system: str
    """``sys.platform``: ``"darwin"`` is a Mac."""
    chip: str
    memory_bytes: int
    key: str | None
    """The platform's key in the list's engine block, or ``None`` where there is no engine."""
    folders: tuple[str, ...] | None = None
    """Where the engine is looked for; ``None`` is where this Python's packages are."""
    name: str = ""
    release: str = ""
    macos: str | None = None
    python: str = ""
    implementation: str = ""
    environment: str = ""

    @classmethod
    def here(cls) -> Machine:
        chip = platform.machine()
        return cls(
            system=sys.platform,
            chip=chip,
            memory_bytes=readers.physical_memory(),
            key=readers.platform_key(sys.platform, chip),
            name=platform.system(),
            release=platform.release(),
            macos=platform.mac_ver()[0] or None,
            python=platform.python_version(),
            implementation=platform.python_implementation(),
            environment=_environment(),
        )

    @property
    def mac(self) -> bool:
        return self.system == "darwin"

    @property
    def engine_key(self) -> str:
        """The key as the engine's module is asked: never ``None``, which there means "this one"."""
        return self.key or ""

    @property
    def word(self) -> str:
        """What a sentence calls this computer."""
        return "Mac" if self.mac else "computer"

    @property
    def memory_gb(self) -> int:
        return round(self.memory_bytes / GIB)


def pick(listed: Readers, memory_bytes: int, row_id: str | None = None) -> tuple[Row | None, str]:
    """The row a command works with, and one word about it.

    Without ``row_id`` it is the row the list's rule chooses for this much
    memory and for English questions, of the rows whose run through the app's
    own path is marked (the app answers with it, and with it the questions of
    a language that has no row of its own here; see :func:`further_rows`):
    ``(row, "")``, or ``(None, "no_fit")``, or ``(None, "no_memory")`` where
    the computer did not say how much memory it has (``memory_bytes`` 0).

    With one it is that row, if it is a reader row of the list that fits this
    computer: ``(row, "")`` when it may answer in the app, and ``(row,
    "unmarked")`` when its run through the app's own path is not made or not
    marked yet. That is the road by which such a run is made at all; the app
    itself never takes such a row. A named row is also taken where the
    computer did not say how much memory it has. ``(None, "unknown")`` for an
    id that names no reader row, and ``(None, "no_fit")`` for one that does
    not fit.
    """
    if row_id is None:
        row = readers.choose(memory_bytes, readers=listed, language=ENGLISH)
        if row is not None:
            return row, ""
        return None, "no_fit" if memory_bytes > 0 else "no_memory"
    row = readers.row_by_id(row_id, readers=listed)
    if row is None or not readers.can_be_named(row):
        return None, "unknown"
    if readers.choose(memory_bytes, reader=row_id, readers=listed) is None:
        return None, "no_fit"
    return row, "" if readers.may_answer(row) else "unmarked"


# ---------------------------------------------------------------------------
# The engine, without running it
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EngineReport:
    """What is installed of the engine, held against the list. Nothing of it was run."""

    binding: str
    state: str
    """One of :data:`wdva.gate.enginesetup.STATES`."""
    version: str | None
    platform: str | None
    folder: str | None = None
    libraries: Mapping[str, str | None] = field(default_factory=dict)
    """Each listed native library of this version and platform, by its path under the folder
    the engine is installed into, with the SHA-256 found there (``None``: not there)."""
    python_files: Mapping[str, str | None] = field(default_factory=dict)
    """The same for the binding's Python files that the model's process runs."""
    lacks: tuple[str, ...] = ()


def engine_report(listed: Readers, machine: Machine | None = None) -> EngineReport:
    """The installed engine against the list. No process is started and no native code runs.

    Every file the list names for this version and platform is hashed where it
    is installed (by :func:`wdva.gate.enginesetup.installed_engine`), before any
    of them is run by anybody.
    """
    machine = Machine.here() if machine is None else machine
    found = enginesetup.installed_engine(listed, key=machine.engine_key, folders=machine.folders)
    known = listed.engine(found.version)
    ready = None if known is None else known.file(machine.key)
    libraries: dict[str, str | None] = {}
    python_files: dict[str, str | None] = {}
    if ready is not None and found.folder is not None and found.state != "withdrawn":
        for names, into in ((ready.libraries, libraries), (ready.python_files, python_files)):
            for name, digest in names.items():
                # What did not differ was hashed a moment ago and has the listed hash.
                into[name] = (
                    enginesetup.file_sha256(os.path.join(found.folder, *name.split("/")))
                    if name in found.differs
                    else digest
                )
    return EngineReport(
        binding=listed.binding,
        state=found.state,
        version=found.version,
        platform=machine.key,
        folder=found.folder,
        libraries=libraries,
        python_files=python_files,
        lacks=found.lacks,
    )


def _loaded_names(
    found: object, folder: str | None, listed: Collection[str]
) -> tuple[tuple[str, ...] | None, bool]:
    """The listed files among the libraries a process says it has loaded, and whether one is not."""
    if not isinstance(found, list) or folder is None:
        return None, False
    known = {os.path.realpath(os.path.join(folder, *name.split("/"))): name for name in listed}
    names = [known.get(os.path.realpath(path)) if isinstance(path, str) else None for path in found]
    return tuple(sorted({name for name in names if name is not None})), None in names


# ---------------------------------------------------------------------------
# Asking, and the classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    """One question and what came back. ``text`` is never written anywhere by this module."""

    id: str
    text: str
    """The model's answer, white space stripped at both ends and nothing else done to it."""
    put: bool = True
    """False when no passage was found for the question, so that the model was not asked."""
    seconds: float = 0.0
    cut: bool = False
    tokens_read: int = 0
    tokens_written: int = 0
    read_seconds: float = 0.0
    write_seconds: float = 0.0


@dataclass(frozen=True)
class Judged:
    """An answer's class here and in the project's run. It holds no text."""

    id: str
    klass: str
    there: str
    same_text: bool
    marks: tuple[str, ...] | None
    """The marks this very text was given in the project's run; ``None`` for a new text."""
    absent: bool
    """Whether the question is one the documents hold no answer to."""
    seconds: float = 0.0
    cut: bool = False
    put: bool = True


def _number(reply: Mapping[str, Any], key: str) -> float:
    value = reply.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def ask(
    child: reading.ReaderProcess,
    row: Row,
    questions: Sequence[Mapping[str, Any]],
    passages: Mapping[str, Sequence[str]],
    *,
    ask_without: bool,
    each: Callable[[Asked], None] | None = None,
    timeout: float | None = None,
    name_language: bool = False,
) -> list[Asked]:
    """Put questions to a loaded model, one answer each, with the row's own settings.

    ``passages`` gives each question's passage texts by its id. A question
    without a passage is put to the model all the same with ``ask_without``
    (the benchmark did so); without it the model is not asked and the answer is
    the empty text, which the rule calls a decline. ``each`` is called after
    every question, and an answer gets :data:`ANSWER_SECONDS` unless ``timeout``
    says otherwise. A :class:`wdva.gate.reading.ReaderError` is not caught.

    With ``name_language`` the prompt names the language to answer in as the
    app's does (decision Q4): the one :func:`wdva.gate.language.question_language`
    decides from the question and its passages. Left out, the prompt is the one
    every measured run and reference was made with.
    """
    asked = []
    timeout = ANSWER_SECONDS if timeout is None else timeout
    for question in questions:
        ident = str(question["id"])
        texts = list(passages[ident])
        if not texts and not ask_without:
            one = Asked(ident, "", put=False)
        else:
            asked_text = str(question["question"])
            spoken = question_language(asked_text, texts) if name_language else None
            pieces = answer.build_prompt(
                row, asked_text, texts, no_passage_ok=True, language=spoken
            )
            reply = child.answer(
                pieces,
                max_new_tokens=row.decoding.max_new_tokens,
                repeat_penalty=row.decoding.repeat_penalty,
                ends=row.prompt.ends,
                timeout=timeout,
            )
            one = Asked(
                ident,
                str(reply.get("text", "")).strip(),
                seconds=_number(reply, "seconds"),
                cut=reply.get("cut") is True,
                tokens_read=int(_number(reply, "tokens_read")),
                tokens_written=int(_number(reply, "tokens_written")),
                read_seconds=_number(reply, "read_seconds"),
                write_seconds=_number(reply, "write_seconds"),
            )
        asked.append(one)
        if each is not None:
            each(one)
    return asked


def classify(
    asked: Sequence[Asked], questions: Mapping[str, Mapping[str, Any]], held: Reference
) -> list[Judged]:
    """Each answer's class by the benchmark's rule, beside the project's run of the same question.

    "The same text" is the same SHA-256 of the answer text in UTF-8. Only such
    a text carries the marks it was given there.
    """
    judged = []
    for one in asked:
        question, there = questions[one.id], held.answers[one.id]
        same = hashlib.sha256(one.text.encode("utf-8")).hexdigest() == there.sha256
        judged.append(
            Judged(
                id=one.id,
                klass=benchrule.klass(question, one.text),
                there=there.klass,
                same_text=same,
                marks=there.marks if same else None,
                absent=question["gold"] == "absent",
                seconds=one.seconds,
                cut=one.cut,
                put=one.put,
            )
        )
    return judged


# ---------------------------------------------------------------------------
# What a run found
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Try:
    """One way of starting the model's process: whether it was tried and how far it got."""

    tried: bool = False
    loaded: bool | None = None
    answered: bool | None = None

    def as_dict(self) -> dict[str, bool | None]:
        return {"tried": self.tried, "loaded": self.loaded, "answered": self.answered}


def _no_tries() -> dict[str, Try]:
    return {"file_limit": Try(), "no_file_limit": Try(), "macos_tool": Try()}


@dataclass(frozen=True)
class Bars:
    """What a run of the questions has to reach."""

    same: int
    """At least this many answers in the class they have in the project's run."""
    right_within: int
    """The count of right answers is no further than this from the project's."""
    absent_more: int | None
    """Questions without an answer that were not declined: at most this many more."""


def bars(full: bool, asked: int | None = None) -> Bars:
    """The bars for the 30 fixed questions, or for all 90.

    ``asked`` is the number of them that were put: fewer for a row offered for
    one language only, which is asked the questions in its language (11 of
    the 30, 30 of the 90 for Polish). The answers that may fall in another
    class and the distance of the right answers shrink with it, rounded up,
    and the second is never below one.
    """
    whole = Bars(84, 3, 1) if full else Bars(28, 2, None)
    of = 90 if full else 30
    if asked is None or asked >= of:
        return whole
    return Bars(
        same=asked - math.ceil((of - whole.same) * asked / of),
        right_within=max(1, math.ceil(whole.right_within * asked / of)),
        absent_more=whole.absent_more,
    )


@dataclass(frozen=True)
class Result:
    """Everything a run of the check found. No field holds a text of a question or an answer."""

    machine: Machine
    engine: EngineReport
    budget_gb: Mapping[int, int]
    full: bool = False
    date: str = ""
    small_mac_on_record: bool = False
    row: Row | None = None
    file: str = ""
    """``"measured"``, ``"missing"``, ``"wrong"``, or empty when it was not looked at."""
    verify_seconds: float | None = None
    gpu_build: bool | None = None
    loaded: tuple[str, ...] | None = None
    """The listed files the model's process had loaded; ``None`` when it did not say."""
    unlisted: bool = False
    """The model's process had loaded a library of the engine that is no listed file."""
    load: Mapping[str, Any] | None = None
    """The process's reply to the load, when it loaded."""
    failure: tuple[str, str] | None = None
    """Where the process stopped (``"start"``, ``"load"``, ``"answer"``) and its one word."""
    tries: Mapping[str, Try] = field(default_factory=_no_tries)
    table: str = ""
    asked: int = 0
    judged: tuple[Judged, ...] = ()
    read_tokens_per_second: float | None = None
    write_tokens_per_second: float | None = None
    peak_resident_bytes: int | None = None
    footprint_bytes: int | None = None
    system_fell_bytes: int | None = None
    disk: Mapping[str, Any] | None = None
    other_row: str | None = None
    """A row that fits when this one took more memory than this computer gives it."""

    @property
    def engine_state(self) -> str:
        """The engine's state once the model's process was heard too."""
        code = self.failure[1] if self.failure is not None else ""
        if self.engine.state != "ready":
            return self.engine.state
        if code == "no_engine":
            return "missing"
        return "other_files" if code == "engine_not_measured" or self.unlisted else "ready"

    @property
    def layers(self) -> tuple[int, int] | None:
        """Layers on the graphics processor and in all, as the engine reported; else ``None``."""
        found = self.load.get("gpu_layers") if self.load is not None else None
        if (
            isinstance(found, list)
            and len(found) == 2
            and all(isinstance(count, int) and not isinstance(count, bool) for count in found)
        ):
            return found[0], found[1]
        return None

    @property
    def layers_by_device(self) -> dict[str, int] | None:
        """How many layers the engine put on each of its devices, by the name it gives the device.

        A second report beside :attr:`layers`, which the engine makes on every
        build; ``None`` when it named no device. It is recorded and decides nothing.
        """
        found = self.load.get("layers_by_device") if self.load is not None else None
        if not isinstance(found, dict):
            return None
        kept = {
            name[:_DEVICE_CHARS]: count
            for name, count in list(found.items())[:_DEVICES_MOST]
            if isinstance(name, str) and name and name.isprintable() and _count(count) is not None
        }
        return kept or None

    @property
    def gpu_limit_bytes(self) -> int | None:
        """The most memory the system gives the graphics processor, where the engine said."""
        return None if self.load is None else _count(self.load.get("gpu_limit"))

    @property
    def on_gpu(self) -> bool | None:
        """Whether every layer is on the graphics processor; ``None``: the engine did not say."""
        if self.load is None:
            return None
        if self.gpu_build is False:
            return False
        layers = self.layers
        return None if layers is None else 0 < layers[1] == layers[0]

    @property
    def complete(self) -> bool:
        """Whether every question of the run was answered and classed."""
        return self.asked > 0 and len(self.judged) == self.asked and self.failure is None

    @property
    def took_bytes(self) -> int | None:
        """The larger of the process's own two memory figures, of those it gave."""
        known = [n for n in (self.peak_resident_bytes, self.footprint_bytes) if n is not None]
        return max(known) if known else None

    @property
    def tier(self) -> int | None:
        return readers.tier(self.machine.memory_bytes)

    @property
    def budget_bytes(self) -> int | None:
        tier = self.tier
        return None if tier is None or tier not in self.budget_gb else self.budget_gb[tier] * GIB

    def count(self, klass: str, *, there: bool = False) -> int:
        return sum((one.there if there else one.klass) == klass for one in self.judged)

    @property
    def same_class(self) -> int:
        return sum(one.klass == one.there for one in self.judged)

    @property
    def same_text(self) -> int:
        return sum(one.same_text for one in self.judged)

    def absent_not_declined(self, *, there: bool = False) -> int:
        return sum(
            one.absent and (one.there if there else one.klass) != "declined" for one in self.judged
        )

    @property
    def seconds(self) -> list[float]:
        """The seconds of every answer the model wrote."""
        return [one.seconds for one in self.judged if one.put]


# ---------------------------------------------------------------------------
# The last line
# ---------------------------------------------------------------------------

ENGINE_LINES = {
    "missing": "FAILED: answers are not installed.",
    "incomplete": "FAILED: answers are not installed.",
    "not_measured": "FAILED: the engine is not a version that was measured.",
    "other_files": "FAILED: the engine's files are not the ones that were measured.",
    "withdrawn": "FAILED: this version of the engine has a known flaw.",
}
"""The last line for each state of the installed engine that keeps answers from working."""
_REASONS = {
    "out_of_memory": "not enough memory",
    "timeout": "it took too long",
    "bad_file": "the list does not fit the file",
}
_STOPPED = "the engine stopped"

Line = tuple[str, int]


def _gb(count: float) -> str:
    """A count of bytes of memory for a sentence: in units of 2**30, which it calls GB."""
    return f"{count / GIB:.2f}"


def _engine_line(result: Result) -> Line | None:
    line = ENGINE_LINES.get(result.engine_state)
    return None if line is None else (line, EXIT_NOT_READY)


NO_MEMORY = "This computer did not say how much memory it has."
"""Said by both commands where the system gives no figure; a model can still be named there."""

NOT_HELD = (
    "Warning: this computer did not say how much memory it has, so the model you named "
    "was not held against a memory budget."
)
"""One line of both commands, on the error stream, where ``--reader`` names a model on such a
computer: the model is loaded although nothing said beforehand that it fits."""


def named_unheld(memory_bytes: int, reader: str | None, row: Row | None) -> bool:
    """Whether a row was taken by its id on a computer that did not say its memory."""
    return reader is not None and row is not None and memory_bytes <= 0


def _row_line(result: Result) -> Line | None:
    if result.row is not None:
        return None
    if result.machine.memory_bytes <= 0:
        return f"FAILED: {NO_MEMORY[0].lower()}{NO_MEMORY[1:]}", EXIT_NOT_READY
    return "FAILED: no measured model fits this computer's memory.", EXIT_NOT_READY


def _file_line(result: Result) -> Line | None:
    if result.file == "missing":
        return "FAILED: the model file is missing.", EXIT_NOT_READY
    if result.file == "wrong":
        return "FAILED: the model file is not the one that was measured.", EXIT_NOT_READY
    return None


def _load_line(result: Result) -> Line | None:
    if result.failure is None or result.failure[0] == "answer":
        return None
    reason = _REASONS.get(result.failure[1], _STOPPED)
    return f"FAILED: the model could not be loaded: {reason}.", EXIT_FAILED


def _gpu_line(result: Result) -> Line | None:
    word = result.machine.word
    if result.load is None or (result.gpu_build is False and not result.machine.mac):
        return None  # off a Mac, a build without a graphics processor is no part of the verdict
    if result.on_gpu is False:
        return f"FAILED: the engine does not use this {word}'s graphics processor.", EXIT_FAILED
    if result.on_gpu is None:
        return (
            "FAILED: the engine did not say whether it uses the graphics processor.",
            EXIT_FAILED,
        )
    return None


def _stopped_line(result: Result) -> Line | None:
    if result.failure is None or result.failure[0] != "answer":
        return None
    reason = _REASONS.get(result.failure[1], _STOPPED)
    return f"FAILED: the model stopped while answering: {reason}.", EXIT_FAILED


def _classes_line(result: Result) -> Line | None:
    if not result.complete:
        return None
    bar = bars(result.full, result.asked)
    apart = abs(result.count("right") - result.count("right", there=True))
    more = result.absent_not_declined() - result.absent_not_declined(there=True)
    if (
        result.same_class >= bar.same
        and apart <= bar.right_within
        and (bar.absent_more is None or more <= bar.absent_more)
    ):
        return None
    other = result.asked - result.same_class
    return (
        f"FAILED: {other} of {result.asked} answers fall in another class than the measured ones.",
        EXIT_FAILED,
    )


def _memory_line(result: Result) -> Line | None:
    took, budget = result.took_bytes, result.budget_bytes
    if not result.complete or took is None or budget is None or took <= budget:
        return None
    word = result.machine.word
    return f"FAILED: the model took {_gb(took)} GB, more than this {word} can give it.", EXIT_FAILED


_EARLY = (_engine_line, _row_line, _file_line, _load_line)
_ALL = (*_EARLY, _gpu_line, _stopped_line, _classes_line, _memory_line)


def start_line(code: str) -> tuple[str, int]:
    """The last line and exit code for a model's process that did not start, by its one word."""
    if code == "no_engine":
        return ENGINE_LINES["missing"], EXIT_NOT_READY
    if code == "engine_not_measured":
        return ENGINE_LINES["other_files"], EXIT_NOT_READY
    return f"FAILED: the model could not be loaded: {_REASONS.get(code, _STOPPED)}.", EXIT_FAILED


def _first(result: Result, tests: Sequence[Callable[[Result], Line | None]]) -> Line | None:
    for test in tests:
        line = test(result)
        if line is not None:
            return line
    return None


def verdict(result: Result) -> tuple[str, int]:
    """The last line of the check and the exit code. The first line that applies is taken.

    The order: the engine, the row, the model file, loading, the graphics
    processor, a process that stopped while answering, the classes, the memory.
    """
    failed = _first(result, _ALL)
    if failed is not None:
        return failed
    machine = result.machine
    if not machine.mac:
        only = ", on the processor only" if result.gpu_build is False else ""
        return f"PASSED on this computer{only}.", EXIT_PASSED
    if machine.memory_bytes > _SMALL_MAC_GB * GIB and not result.small_mac_on_record:
        return "PASSED on this Mac. Not yet run on a 32 GB Mac.", EXIT_PASSED
    return "PASSED on this Mac.", EXIT_PASSED


def after(result: Result, listed: Readers | None = None) -> list[str]:
    """What follows the last line: how to install the engine, or which other model fits."""
    state = result.engine_state
    if state in ENGINE_LINES:
        if state == "incomplete":
            lacks = ", ".join(result.engine.lacks)
            return [
                f"The engine's files are there, but a Python package they need is not: {lacks}.",
                'Installing this app with its extra "gate" brings it.',
            ]
        command = enginesetup.install_command(
            replace=state == "other_files", key=result.machine.engine_key, readers=listed
        )
        if command is None:
            return ["Answers are not offered on this computer."]
        return [
            "`wdva gate setup` installs a measured engine. The command it runs, after asking:",
            f"  {command.line}",
        ]
    memory = _memory_line(result)
    if result.other_row is not None and memory is not None and _first(result, _ALL) == memory:
        return [f"A smaller measured model fits: `wdva gate setup --reader {result.other_row}`."]
    return []


# ---------------------------------------------------------------------------
# The five paragraphs
# ---------------------------------------------------------------------------


def _seconds(value: float) -> str:
    return f"{value:.1f}"


def _file_gb(count: int) -> str:
    """A file's size for a sentence: in units of 10**9 bytes."""
    return f"{count / 1e9:.1f}"


def _graphics(result: Result) -> str:
    if result.gpu_build is False:
        return "Graphics processor: no (this build has none)."
    layers = result.layers
    if layers is None:
        return "Graphics processor: not known (the engine did not say)."
    report = f"{layers[0]} of {layers[1]} layers (the engine's own report)."
    return f"Graphics processor: {'yes' if result.on_gpu else 'no'}, {report}"


def _memory_paragraph(result: Result) -> list[str]:
    """Memory in units of 2**30 bytes, called GB as a computer's memory is."""
    machine, took = result.machine, result.took_bytes
    has = f"4. Memory. This {machine.word} has {machine.memory_gb} GB"
    limit = result.gpu_limit_bytes
    # Printed where the engine said it; no part of the verdict, as no row is held against it yet.
    more = (
        []
        if limit is None
        else [f"   The system gives the graphics processor at most {_gb(limit)} GB."]
    )
    said = "The model's program did not say how much memory it took."
    took_gb = "" if took is None else f"The model's program took {_gb(took)} GB at the most"
    if machine.memory_bytes <= 0:
        # A model that was named is checked all the same; nothing can be held against a budget.
        return [
            f"4. Memory. {NO_MEMORY}",
            f"   {took_gb}." if took is not None else f"   {said}",
            *more,
        ]
    if took is None:
        return [f"{has}. {said}", *more]
    budget = result.budget_bytes
    if machine.memory_bytes <= _SMALL_MAC_GB * GIB and budget is not None:
        fits = "so it fits" if took <= budget else "more than that"
        return [
            f"{has} and is allowed {budget // GIB} GB for this.",
            f"   {took_gb}, {fits}.",
            *more,
        ]
    small = result.budget_gb.get(_SMALL_MAC_GB, 0)
    would = "would fit" if took <= small * GIB else "would not fit"
    lines = [
        f"{has}. {took_gb}.",
        f"   A Mac with 32 GB is allowed {small} GB for this, so the memory {would} there.",
        "   This run does not show how a 32 GB Mac behaves when memory is short.",
    ]
    if not result.small_mac_on_record:
        lines[-1] += " Not yet run on a 32 GB Mac."
    return [*lines, *more]


def paragraphs(result: Result) -> list[str]:
    """The numbered paragraphs, as far as the run got: five when every question was answered.

    They hold counts, seconds and sizes, and no text of a question or an answer.
    """
    out: list[str] = []
    if result.engine_state != "ready":
        return out
    engine = result.engine
    first = [
        f"1. The engine. {engine.binding} {engine.version}, "
        "and its files are the ones that were measured."
    ]
    if result.load is not None:
        first.append(f"   {_graphics(result)}")
    out.append("\n".join(first))
    row = result.row
    if row is None or result.file != "measured":
        return out
    hashed = result.verify_seconds or 0.0
    loaded = ""
    if result.load is not None:
        hashed = _number(result.load, "hash_seconds")
        loaded = f" It loaded in {_seconds(_number(result.load, 'load_seconds'))} s."
    out.append(
        f"2. The model. {row.name} ({_file_gb(row.file.bytes)} GB) is the file that was "
        f"measured (hashed in {_seconds(hashed)} s).{loaded}"
    )
    if not result.complete:
        return out
    seconds = result.seconds or [0.0]
    out.append(
        "3. Speed. A question with three passages was answered in "
        f"{_seconds(statistics.median(seconds))} seconds at the median "
        f"(slowest: {_seconds(max(seconds))})."
    )
    out.append("\n".join(_memory_paragraph(result)))
    here = " / ".join(str(result.count(klass)) for klass in CLASSES)
    there = (
        f"there {result.count('right', there=True)} right, "
        f"{result.count('declined', there=True)} declined, "
        f"{result.count('neither', there=True)} neither"
    )
    new = result.asked - result.same_text
    out.append(
        f"5. Answers. {result.asked} fixed questions about invented documents: "
        f"{result.same_class} fall in the same class as in our own\n"
        f"   run of this file ({there}; here {here}).\n"
        f"   {result.same_text} answers are word for word the ones that were marked there; "
        f"{new} are new texts that were not marked."
    )
    return out


# ---------------------------------------------------------------------------
# What the system says of its memory and its folders
# ---------------------------------------------------------------------------


def _vm_stat_available(text: str) -> int | None:
    """Free and reclaimable memory in bytes, from the text macOS's ``vm_stat`` prints."""
    size = re.search(r"page size of (\d+) bytes", text)
    pages = [
        re.search(rf"^Pages {name}:\s+(\d+)\.", text, re.MULTILINE)
        for name in ("free", "inactive", "speculative")
    ]
    if size is None or pages[0] is None or pages[1] is None:
        return None
    return int(size.group(1)) * sum(int(found.group(1)) for found in pages if found is not None)


def _available_memory(system: str) -> int | None:
    """The memory the system could give a program now, in bytes; ``None`` where it does not say."""
    if system == "darwin":
        import subprocess

        try:
            done = subprocess.run(  # a fixed program of the system, without an argument
                ["/usr/bin/vm_stat"], capture_output=True, timeout=10, check=False
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return _vm_stat_available(done.stdout.decode("ascii", "replace"))
    try:
        with open("/proc/meminfo", encoding="ascii", errors="replace") as file:
            found = re.search(r"^MemAvailable:\s+(\d+) kB", file.read(), re.MULTILINE)
    except OSError:
        return None
    return None if found is None else int(found.group(1)) * 1024


def _listing(folder: Path) -> tuple[dict[str, int], bool]:
    """The files under a folder with their sizes, a few levels deep; and whether that is all."""
    sizes: dict[str, int] = {}
    stack = [(folder, 0)]
    while stack:
        place, depth = stack.pop()
        with contextlib.suppress(OSError), os.scandir(place) as entries:
            for entry in entries:
                if len(sizes) >= _WATCH_MOST:
                    return sizes, False
                with contextlib.suppress(OSError):
                    if entry.is_dir(follow_symlinks=False):
                        if depth + 1 < _WATCH_DEPTH:
                            stack.append((Path(entry.path), depth + 1))
                    else:
                        name = Path(entry.path).relative_to(folder).as_posix()
                        sizes[name] = entry.stat(follow_symlinks=False).st_size
    return sizes, True


class _Watch:
    """What appears or grows in a few folders between two looks."""

    def __init__(self, places: Mapping[str, Path]) -> None:
        self._places = {label: path for label, path in places.items() if path.is_dir()}
        self._before = {label: _listing(path) for label, path in self._places.items()}

    def found(self) -> dict[str, Any]:
        named: list[str] = []
        others = 0
        whole = True
        for label, path in self._places.items():
            before, all_before = self._before[label]
            now, all_now = _listing(path)
            whole = whole and all_before and all_now
            for name, size in now.items():
                if size <= before.get(name, -1):
                    continue
                if any(word in name.casefold() for word in _WATCH_WORDS):
                    named.append(f"{label}/{name}")
                else:
                    others += 1
        return {
            "looked_in": list(self._places),
            "named": sorted(named),
            "others": others,
            "complete": whole,
        }


def _watched_places() -> dict[str, Path]:
    """Where a Mac's programs leave files without being asked to."""
    import tempfile

    temporary = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    home = Path.home()
    places = {"TMPDIR": temporary}
    if temporary.name == "T":  # the per-user cache folder lies beside the temporary one
        places["caches"] = temporary.parent / "C"
    places["Library/Caches"] = home / "Library" / "Caches"
    places["DiagnosticReports"] = home / "Library" / "Logs" / "DiagnosticReports"
    return places


# ---------------------------------------------------------------------------
# The model's process
# ---------------------------------------------------------------------------


def _one_try(
    result: Result,
    listed: Readers,
    row: Row,
    child: reading.ReaderProcess,
    question: Mapping[str, Any] | None,
    texts: Sequence[str],
    name_language: bool = False,
) -> tuple[Result, Asked | None]:
    """Start the process, load the file and ask one question; stop at the first that fails."""
    try:
        child.start()
        info = child.info(timeout=INFO_SECONDS)
    except reading.ReaderError as error:
        return replace(result, failure=("start", error.code)), None
    built = info.get("gpu_build")
    loaded, unlisted = _loaded_names(
        info.get("libraries"),
        result.engine.folder,
        [*result.engine.libraries, *result.engine.python_files],
    )
    result = replace(result, gpu_build=built if isinstance(built, bool) else None, loaded=loaded)
    if unlisted:
        return replace(result, unlisted=True, failure=("start", "engine_not_measured")), None
    version = info.get("version")
    known = listed.engine(version if isinstance(version, str) else None)
    try:
        load = child.load(
            row,
            modelstore.file_path(row),
            engine_line=None if known is None else known.gpu_layers_line,
            timeout=LOAD_SECONDS,
        )
    except reading.ReaderError as error:
        return replace(result, failure=("load", error.code)), None
    result = replace(result, load=MappingProxyType(dict(load)))
    if question is None:
        return result, None
    try:
        (first,) = ask(
            child,
            row,
            [question],
            {str(question["id"]): texts},
            ask_without=True,
            name_language=name_language,
        )
    except reading.ReaderError as error:
        return replace(result, failure=("answer", error.code)), None
    return result, first


def _start(
    result: Result,
    listed: Readers,
    row: Row,
    question: Mapping[str, Any] | None,
    texts: Sequence[str],
    name_language: bool = False,
) -> tuple[Result, reading.ReaderProcess | None, Asked | None]:
    """The tries: with the limit on written files, and on a Mac without it if that failed.

    Returns the process, loaded and alive, when a try worked; the caller closes it.
    ``name_language`` is handed to :func:`ask` for the first question.
    """
    machine = result.machine
    engine_files = listed.engine_files(machine.key)
    tries = _no_tries()
    found = result
    for name, limit in (("file_limit", True), ("no_file_limit", False)):
        child = reading.ReaderProcess(engine=engine_files, file_limit=limit)
        try:
            found, first = _one_try(result, listed, row, child, question, texts, name_language)
        except BaseException:
            child.kill()
            raise
        answered = None if question is None and found.load is not None else first is not None
        tries[name] = Try(True, found.load is not None, answered)
        if found.failure is None:
            return replace(found, tries=tries), child, first
        child.close()
        # Elsewhere the app always starts the process with the limit: a try without it says nothing.
        if not (limit and machine.mac and found.failure[1] in _LIMIT_MAY_BE_WHY):
            break
    return replace(found, tries=tries), None, None


def _per_second(tokens: int, seconds: float) -> float | None:
    return round(tokens / seconds, 1) if tokens > 0 and seconds > 0 else None


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _iso(now: datetime | None) -> str:
    moment = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _begin(
    row: Row | None, listed: Readers, machine: Machine, full: bool, now: datetime | None
) -> Result:
    return Result(
        machine=machine,
        engine=engine_report(listed, machine),
        budget_gb=dict(listed.budget_gb),
        full=full,
        date=_iso(now),
        small_mac_on_record=small_mac_on_record(),
        row=row,
    )


def _look_at_file(result: Result, row: Row) -> Result:
    """The model file by the folder's rules and by its SHA-256, hashed by this process."""
    try:
        modelstore.check_dir()
    except modelstore.ModelStoreError as error:
        if error.reason != "no_folder":
            raise  # its sentence says what to do about the folder
    state = modelstore.state(row)
    if state in (modelstore.MISSING, modelstore.ARRIVING):
        return replace(result, file="missing")
    began = time.monotonic()
    if state != modelstore.PRESENT or not modelstore.verify(row):
        return replace(result, file="wrong")
    return replace(result, file="measured", verify_seconds=round(time.monotonic() - began, 3))


def run(
    row: Row | None,
    *,
    full: bool = False,
    listed: Readers | None = None,
    machine: Machine | None = None,
    data: Bench | None = None,
    held: Reference | None = None,
    progress: Callable[[int, int], None] | None = None,
    now: datetime | None = None,
) -> Result:
    """The whole check for one row of the list; ``None`` when no row fits this computer.

    ``full`` asks all 90 questions instead of the fixed 30. Everything after it
    is for tests, which hand in a made-up list, computer and data;
    ``progress(done, of)`` is called after every question.

    Raises :class:`CheckDataError` when the package holds no run of this row's
    file to compare with, and :class:`wdva.gate.modelstore.ModelStoreError` when
    the folder of model files is there and cannot be used.
    """
    listed = readers.load() if listed is None else listed
    machine = Machine.here() if machine is None else machine
    data = bench() if data is None else data
    result = _begin(row, listed, machine, full, now)
    if result.engine.state != "ready" or row is None:
        return result
    held = reference(row.id) if held is None else held
    if held is None or (held.row, held.file_sha256) != (row.id, row.file.sha256):
        raise CheckDataError(f"the package holds no run of {row.id} to compare this one with")
    result = _look_at_file(replace(result, table=held.passages), row)
    if result.file != "measured":
        return result

    # A row is asked the questions of the languages it is offered for, and no others.
    ids = tuple(
        ident
        for ident in (tuple(data.questions) if full else data.draw)
        if data.questions[ident]["lang"] in row.languages
    )
    ask_without = held.passages == "benchmark"
    passages = {ident: data.passages(held.passages, ident) for ident in ids}
    put = [ident for ident in ids if passages[ident] or ask_without]
    result = replace(result, asked=len(ids))
    watch = _Watch(_watched_places()) if machine.mac else None
    before = _available_memory(machine.system)
    lowest = before

    def sample() -> None:
        nonlocal lowest
        free = _available_memory(machine.system)
        if free is not None and (lowest is None or free < lowest):
            lowest = free

    first_question = data.questions[put[0]] if put else None
    # The questions are put as the reference's run put them: naming the language to
    # answer in, as the app does, only where that run did (decision R2).
    named = held.language_named
    result, child, first = _start(
        result, listed, row, first_question, passages[put[0]] if put else (), named
    )
    if child is None:
        return result
    answers: dict[str, Asked] = {} if first is None else {first.id: first}
    try:
        sample()

        def each(one: Asked) -> None:
            answers[one.id] = one
            sample()
            if progress is not None:
                progress(len(answers), len(ids))

        if progress is not None:
            progress(len(answers), len(ids))
        try:
            rest = [data.questions[ident] for ident in ids if ident not in answers]
            ask(
                child,
                row,
                rest,
                passages,
                ask_without=ask_without,
                each=each,
                name_language=named,
            )
            memory = child.mem()
            info = child.info(timeout=INFO_SECONDS)
        except reading.ReaderError as error:
            result = replace(result, failure=("answer", error.code))
        else:
            loaded, unlisted = _loaded_names(
                info.get("libraries"),
                result.engine.folder,
                [*result.engine.libraries, *result.engine.python_files],
            )
            result = replace(
                result,
                loaded=loaded if loaded is not None else result.loaded,
                unlisted=unlisted,
                peak_resident_bytes=_count(memory.get("peak_resident_bytes")),
                footprint_bytes=_count(memory.get("footprint_bytes")),
            )
        child.close()
    except BaseException:
        child.kill()
        raise
    asked = [answers[ident] for ident in ids if ident in answers]
    result = replace(
        result,
        judged=tuple(classify(asked, data.questions, held)),
        read_tokens_per_second=_per_second(
            sum(one.tokens_read for one in asked), sum(one.read_seconds for one in asked)
        ),
        write_tokens_per_second=_per_second(
            sum(one.tokens_written for one in asked), sum(one.write_seconds for one in asked)
        ),
        system_fell_bytes=(None if before is None or lowest is None else max(0, before - lowest)),
        disk=None if watch is None else watch.found(),
    )
    took, budget = result.took_bytes, result.budget_bytes
    if took is not None and budget is not None and took > budget:
        other = readers.choose(
            machine.memory_bytes,
            without={row.id},
            readers=listed,
            language=ENGLISH if ENGLISH in row.languages else row.languages[0],
        )
        result = replace(result, other_row=None if other is None else other.id)
    return result


# ---------------------------------------------------------------------------
# The self-test of the setup command
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SelfTest:
    """What the one question after a fetch found."""

    date: str
    row: str
    file_sha256: str
    engine: str | None
    tries: Mapping[str, Try]
    layers: tuple[int, int] | None
    gpu_build: bool | None
    on_gpu: bool | None
    """Whether the engine itself reported every layer on the graphics processor."""
    seconds: float | None
    """How long the answer took; ``None`` when none came."""
    line: str
    """The check's last line that applies when the self-test failed; empty when it worked."""
    code: int


def selftest(
    row: Row,
    *,
    listed: Readers | None = None,
    machine: Machine | None = None,
    data: Bench | None = None,
    now: datetime | None = None,
) -> SelfTest:
    """Load the row's file in the model's process and ask the first of the fixed questions
    that is in a language the row is offered for.

    It makes the tries of the check and never judges the answer. It fails
    only where a line of the check applies without the questions: the engine,
    loading, or a process that stopped. The caller has hashed the file.
    """
    listed = readers.load() if listed is None else listed
    machine = Machine.here() if machine is None else machine
    data = bench() if data is None else data
    result = replace(_begin(row, listed, machine, False, now), file="measured", asked=1)
    first: Asked | None = None
    if result.engine.state == "ready":
        # The first fixed question in a language the row is offered for.
        ident = next(
            (one for one in data.draw if data.questions[one]["lang"] in row.languages),
            data.draw[0],
        )
        # Asked as the app asks, naming the language to answer in: nothing judges this answer.
        result, child, first = _start(
            result,
            listed,
            row,
            data.questions[ident],
            data.passages("product", ident),
            name_language=True,
        )
        if child is not None:
            child.close()
    line, code = _first(result, (*_EARLY, _stopped_line)) or ("", EXIT_PASSED)
    return SelfTest(
        date=result.date,
        row=row.id,
        file_sha256=row.file.sha256,
        engine=result.engine.version,
        tries=result.tries,
        layers=result.layers,
        gpu_build=result.gpu_build,
        on_gpu=result.on_gpu,
        seconds=None if first is None else first.seconds,
        line=line,
        code=code,
    )


# ---------------------------------------------------------------------------
# check.json
# ---------------------------------------------------------------------------


def _tries(tries: Mapping[str, Try]) -> dict[str, dict[str, bool | None]]:
    return {name: tries.get(name, Try()).as_dict() for name in _no_tries()}


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def selftest_record(found: SelfTest) -> dict[str, Any]:
    """The part ``selftest`` of ``check.json``: the tries and what the engine reported."""
    layers = found.layers
    return {
        "date": found.date,
        "row": found.row,
        "file_sha256": found.file_sha256,
        "engine": found.engine,
        "tries": _tries(found.tries),
        "gpu_build": found.gpu_build,
        "layers_gpu": None if layers is None else layers[0],
        "layers_total": None if layers is None else layers[1],
        "seconds": _rounded(found.seconds),
        "line": found.line,
    }


def record(result: Result) -> dict[str, Any]:
    """The part ``check`` of ``check.json``: what the run found, with its last line.

    ``None`` stands for "not known" or "not looked at". No value is a text of
    a question or of an answer.
    """
    machine, engine, row, load = result.machine, result.engine, result.row, result.load or {}
    layers = result.layers
    took, budget = result.took_bytes, result.budget_bytes
    small = result.budget_gb.get(_SMALL_MAC_GB)
    seconds = result.seconds
    line, code = verdict(result)
    return {
        "date": result.date,
        "full": result.full,
        "machine": {
            "system": machine.name,
            "release": machine.release,
            "macos": machine.macos,
            "chip": machine.chip,
            "memory_bytes": machine.memory_bytes,
            "python": machine.python,
            "implementation": machine.implementation,
            "environment": machine.environment,
        },
        "engine": {
            "binding": engine.binding,
            "version": engine.version,
            "state": result.engine_state,
            "platform": engine.platform,
            "gpu_build": result.gpu_build,
            "libraries": dict(engine.libraries),
            "python_files": dict(engine.python_files),
            "as_measured": result.engine_state in ("ready", "incomplete"),
            "loaded": None if result.loaded is None else list(result.loaded),
        },
        "row": None if row is None else row.id,
        "file": result.file or None,
        "file_sha256": None if row is None else row.file.sha256,
        "file_bytes": None if row is None else row.file.bytes,
        "load": {
            "verify_seconds": _rounded(result.verify_seconds),
            "hash_seconds": _rounded(_number(load, "hash_seconds")) if load else None,
            "load_seconds": _rounded(_number(load, "load_seconds")) if load else None,
            "layers_gpu": None if layers is None else layers[0],
            "layers_total": None if layers is None else layers[1],
            "layers_by_device": result.layers_by_device,
            "gpu_limit_bytes": result.gpu_limit_bytes,
            "through": load.get("through") if isinstance(load.get("through"), str) else None,
        },
        "tries": _tries(result.tries),
        "speed": {
            "median_seconds": _rounded(statistics.median(seconds)) if seconds else None,
            "slowest_seconds": _rounded(max(seconds)) if seconds else None,
            "read_tokens_per_second": result.read_tokens_per_second,
            "write_tokens_per_second": result.write_tokens_per_second,
        },
        "memory": {
            "child_peak_resident_bytes": result.peak_resident_bytes,
            "child_footprint_bytes": result.footprint_bytes,
            "system_fell_bytes": result.system_fell_bytes,
            "tier": result.tier,
            "budget_bytes": budget,
            "fits_this": None if took is None or budget is None else took <= budget,
            "fits_32": None if took is None or small is None else took <= small * GIB,
        },
        "answers": {
            "asked": result.asked,
            "answered": len(result.judged),
            "passages": result.table or None,
            "same_class": result.same_class,
            "same_text": result.same_text,
            "new_text": len(result.judged) - result.same_text,
            "there": {klass: result.count(klass, there=True) for klass in CLASSES},
            "here": {klass: result.count(klass) for klass in CLASSES},
            "absent_not_declined": {
                "there": result.absent_not_declined(there=True),
                "here": result.absent_not_declined(),
            },
            "questions": {
                one.id: {
                    "class": one.klass,
                    "there": one.there,
                    "same_text": one.same_text,
                    "marks": None if one.marks is None else list(one.marks),
                    "seconds": _rounded(one.seconds),
                    "cut": one.cut,
                }
                for one in result.judged
            },
        },
        "disk": dict(result.disk)
        if result.disk is not None
        else {"looked_in": [], "named": [], "others": 0, "complete": True},
        "verdict": {"line": line, "code": code},
    }


def _read_saved(path: Path) -> dict[str, Any] | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        data = b""
        while len(data) <= _MAX_SAVED_BYTES:
            block = os.read(descriptor, _READ_BYTES)
            if not block:
                break
            data += block
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if len(data) > _MAX_SAVED_BYTES:
        return None
    try:
        held = strict_json_loads(data)
    except ValueError:
        return None
    if not isinstance(held, dict) or held.get("format") != FORMAT:
        return None
    kept: dict[str, Any] = {"format": FORMAT}
    for part in PARTS:
        if isinstance(held.get(part), dict):
            kept[part] = held[part]
    return kept


def load_saved() -> Mapping[str, Any] | None:
    """``check.json`` as it lies beside the model files, or ``None``.

    ``None`` when there is none or it cannot be read as this version writes
    it. Otherwise ``format`` and those of the parts ``selftest`` and ``check``
    that are there. What it holds was written by a program of this account and
    is not sealed: it says what a check found, and proves nothing.
    """
    return _read_saved(modelstore.check_json_path())


def save(part: str, found: Mapping[str, Any]) -> bool:
    """Write one part of ``check.json`` and keep the other as it is. Whether it was written.

    Nothing is written, and no folder is made, where the folder of model files
    is not there or cannot be used. The file is replaced in one step and can
    be read by its owner only.
    """
    if part not in PARTS:
        raise ValueError(f"part must be one of {PARTS}")
    try:
        modelstore.check_dir()
    except modelstore.ModelStoreError:
        return False
    path = modelstore.check_json_path()
    kept = _read_saved(path) or {}
    whole: dict[str, Any] = {"format": FORMAT}
    for name in PARTS:
        if name == part:
            whole[name] = dict(found)
        elif name in kept:
            whole[name] = kept[name]
    try:
        atomic_write(path, (json.dumps(whole, indent=1) + "\n").encode("utf-8"), overwrite=True)
    except OSError:
        return False
    return True


def found_too_large(checked: Mapping[str, Any], listed: Readers, version: str | None) -> list[str]:
    """The rows, by id, that the saved check ``checked`` found need more than the budget here.

    ``checked`` is the part ``check`` of ``check.json``: its first row and the
    others of the same run (``other_rows``). Only a record made with the engine
    ``version`` and about the file the list holds for the row counts. The app
    leaves such a row out, and the setup fetches no file for it.
    """
    found: list[str] = []
    records = [checked] if checked else []
    others = checked.get("other_rows")
    if isinstance(others, list):
        records.extend(one for one in others if isinstance(one, Mapping))
    for one in records:
        row_id, engine, memory = one.get("row"), one.get("engine"), one.get("memory")
        made_with = engine.get("version") if isinstance(engine, Mapping) else engine
        if (
            isinstance(row_id, str)
            and made_with == version
            and isinstance(memory, Mapping)
            and memory.get("fits_this") is False
        ):
            measured = readers.row_by_id(row_id, readers=listed)
            if measured is not None and measured.file.sha256 == one.get("file_sha256"):
                found.append(row_id)
    return found


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------

UNKNOWN_ROW = "{id} is not on the list of measured models that can answer."
NOT_CHECKED = (
    "{name} lies in the models folder too, but its answers through the app itself are not "
    "marked yet, so it is not checked and the app does not use it."
)
NO_REFERENCE = (
    "{name} lies in the models folder too, but this version holds no run of it to compare "
    "with, so it is not checked."
)
ROW_HEADING = "{name}, for questions in {languages}:"
LANGUAGE_WORDS = {"en": "English", "pl": "Polish"}
"""How the command names the languages of a row."""


def further_rows(
    listed: Readers, machine: Machine, first: Row | None
) -> tuple[list[Row], list[Row]]:
    """The other rows the command checks after ``first``, and those it says it does not check.

    Checked: every reader row other than ``first`` whose file lies in the
    folder of model files, that fits this computer and may answer in the app.
    Not checked, and said so: such a row whose run through the app's own path
    is not marked yet. A row whose file is not there is not named at all.
    """
    checked: list[Row] = []
    unmarked: list[Row] = []
    for row in listed.rows:
        if first is not None and row.id == first.id:
            continue
        if not readers.can_be_named(row):
            continue
        try:
            there = modelstore.state(row) == modelstore.PRESENT
        except (ValueError, modelstore.ModelStoreError):
            there = False
        if not there:
            continue
        if readers.choose(machine.memory_bytes, reader=row.id, readers=listed) is None:
            continue
        (checked if readers.may_answer(row) else unmarked).append(row)
    return checked, unmarked


def _languages(row: Row) -> str:
    return " and ".join(LANGUAGE_WORDS.get(code, code) for code in row.languages)


def _worst(codes: Sequence[int]) -> int:
    """The exit code of several rows: a failure, else a row not ready, else passed."""
    if EXIT_FAILED in codes:
        return EXIT_FAILED
    return EXIT_NOT_READY if EXIT_NOT_READY in codes else EXIT_PASSED


UNMARKED_ROW = (
    "{name} is on the list as measured, but its answers through the app itself are not "
    "marked yet. The app does not use it until they are."
)


def _counter(stream: Any) -> Callable[[int, int], None] | None:
    """A line that counts the questions, rewritten in place, where somebody is watching."""
    try:
        watched = bool(stream.isatty())
    except (AttributeError, ValueError):
        watched = False
    if not watched:
        return None

    def show(done: int, of: int) -> None:
        end = "\n" if done >= of else ""
        stream.write(f"\r  question {done} of {of}{end}")
        stream.flush()

    return show


def _print_result(result: Result, listed: Readers) -> int:
    for paragraph in paragraphs(result):
        print(paragraph)
    line, code = verdict(result)
    print(line)
    for more in after(result, listed):
        print(more)
    return code


def main(*, full: bool = False, reader: str | None = None) -> int:
    """``wdva gate check``: print the paragraphs and the last line, write ``check.json``.

    Without ``--reader`` it checks the row that answers English questions here
    and then every other row whose file lies in the models folder, each on the
    questions of its languages (:func:`further_rows`), and ``check.json``
    holds the first row's record with the others' under ``other_rows``. The
    exit code is that of the worst row. With ``--reader`` it checks that row
    alone, as before.
    """
    listed = readers.load()
    machine = Machine.here()
    row, word = pick(listed, machine.memory_bytes, reader)
    if word == "unknown":
        print(UNKNOWN_ROW.format(id=reader), file=sys.stderr)
        return EXIT_NOT_READY
    if word == "unmarked" and row is not None:
        print(UNMARKED_ROW.format(name=row.name), file=sys.stderr)
    if named_unheld(machine.memory_bytes, reader, row):
        print(NOT_HELD, file=sys.stderr)
    # The others only beside a row that answers here: --reader names one row alone.
    alone = reader is not None or row is None
    others, unmarked = ([], []) if alone else further_rows(listed, machine, row)
    result = run(row, full=full, listed=listed, machine=machine, progress=_counter(sys.stderr))
    several = bool(others)
    if several and row is not None:
        print(ROW_HEADING.format(name=row.name, languages=_languages(row)))
    codes = [_print_result(result, listed)]
    results = [result]
    for other in others:
        print()
        if reference(other.id) is None:
            print(NO_REFERENCE.format(name=other.name))
            continue
        print(ROW_HEADING.format(name=other.name, languages=_languages(other)))
        found = run(other, full=full, listed=listed, machine=machine, progress=_counter(sys.stderr))
        codes.append(_print_result(found, listed))
        results.append(found)
    for other in unmarked:
        print(NOT_CHECKED.format(name=other.name), file=sys.stderr)
    whole = record(result)
    if len(results) > 1:
        whole["other_rows"] = [record(found) for found in results[1:]]
    if not save("check", whole) and result.file == "measured":
        print(f"{modelstore.check_json_path()} could not be written.", file=sys.stderr)
    return _worst(codes)
