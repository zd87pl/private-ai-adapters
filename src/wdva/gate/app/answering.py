# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""What the app knows about answers on this computer, and the forms it tells the page in.

Three things live here, and none of them is about locks: which of the states
of the part "Ask your documents" holds (:func:`facts`), the block ``answers``
of the app's state (:func:`block`), and the data of one result of a question
(:func:`card`, :func:`not_answered`). The service decides when a question may
be asked and drives the process that runs the model; it reads everything about
the engine, the list of measured models, the folder of model files and the
saved check through this module.

:func:`facts` opens no vault and loads no model. It starts one program, the
look the model's process takes at its own engine (``--check``), through
:mod:`wdva.gate.reading`, and what that look found is kept for the life of the
process until :func:`forget_engine` is called.

Nothing here keeps a question, a passage or an answer: the two functions that
build a result return a new object and remember nothing.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from wdva.gate import answer as answer_rules
from wdva.gate import check, enginesetup, language, modelstore, readers, reading
from wdva.gate.app.api import JSONObject
from wdva.gate.readers import Readers, Row

__all__ = [
    "ASK_SECONDS",
    "CHECK_COMMAND",
    "ENGINE_SECONDS",
    "FACTS_SECONDS",
    "IDLE_SECONDS",
    "KEPT_SECONDS",
    "MARK_WORDS",
    "READY",
    "REASONS",
    "SETUP_COMMAND",
    "STATES",
    "WHYS",
    "Facts",
    "block",
    "card",
    "facts",
    "forget_engine",
    "not_answered",
]

# Module values, so that a test and the launcher of the walk-throughs can shorten them.
ASK_SECONDS = 120.0
"""The one deadline of a question, over loading the model and writing together."""
KEPT_SECONDS = 120.0
"""How long a finished answer that nobody fetched is kept."""
IDLE_SECONDS = 600.0
"""How long the model's process is kept without a question."""
FACTS_SECONDS = 5.0
"""How long the service keeps what :func:`facts` found: the page asks every two seconds."""
ENGINE_SECONDS = 60.0
"""While answers are not ready, how often at most the engine is looked at again."""

SETUP_COMMAND = "wdva gate setup"
CHECK_COMMAND = "wdva gate check"

READY = "ready"
STATES = (
    "demo",
    "no_engine",
    "engine_withdrawn",
    "engine_not_measured",
    "no_fit",
    "no_file",
    "unsafe_folder",
    "wrong_file",
    READY,
)
"""Every value of ``state`` in the block, in the order in which they are tried.

The word is also the ``reason`` of the refusal ``answers_not_ready``.
"""

_WITH_COMMAND = frozenset(
    {
        "no_engine",
        "engine_withdrawn",
        "engine_not_measured",
        "no_file",
        "unsafe_folder",
        "wrong_file",
    }
)

MARK_WORDS: Mapping[str, str] = {
    answer_rules.MARK_NUMBER: "number",
    answer_rules.MARK_NO_SOURCE: "nosource",
    answer_rules.MARK_NOT_QUOTED: "quote",
    answer_rules.MARK_CUT: "cut",
    answer_rules.MARK_BOTH: "both",
    answer_rules.MARK_TWO: "two",
    answer_rules.MARK_SEVERAL: "several",
    answer_rules.MARK_MARKER: "marker",
}
"""The word the page is given for each mark of an answer."""

REASONS = ("no_words", "no_documents", "no_match")
"""Why a search found no passage: the ``reason`` of a result of kind ``none``."""
WHYS = ("stopped", "slow", "memory", "wrong_file")
"""Why there is no answer: the ``why`` of a result of kind ``failed``."""


@dataclass(frozen=True)
class Facts:
    """What holds for answers on this computer at one moment."""

    state: str
    """One of :data:`STATES`."""
    row: Row | None
    """The model that answers, or would once its file is there. ``None`` when none is chosen."""
    engine: Mapping[str, Mapping[str, str]] | None
    """The engine's files by measured version: the model's process holds itself against them."""
    engine_line: str | None
    """The line in which the installed engine reports the layers it gave to the GPU."""
    file: Path | None
    """Where the row's model file lies or would lie."""
    checked: Mapping[str, Any] | None
    """``date``, ``same``, ``n`` and ``seconds`` of a check that passed here for this very
    row, file and engine; else ``None``."""
    gpu: bool | None
    """Whether the engine reported every layer on the GPU. ``None``: nothing was reported."""
    file_limit: bool
    """Whether the model's process is started with its limit on written files."""
    memory_bytes: int
    """This computer's memory, or 0 where the system does not say."""
    by_language: Mapping[str, Facts] = field(default_factory=dict)
    """For a language whose questions another row answers than :attr:`row`, the facts with
    that row: its file lies in the folder, it fits, and it is offered for the language."""

    def for_language(self, code: str) -> Facts:
        """The facts with the row that answers questions in this language.

        :attr:`row` is the row for English questions, and for the questions of
        any language that no row of its own answers on this computer: a
        language whose rows do not fit, or whose files are not in the folder.
        """
        return self.by_language.get(code, self)

    @property
    def rows(self) -> tuple[tuple[Row, tuple[str, ...]], ...]:
        """Each row that answers here, with the languages whose questions it answers."""
        if self.row is None:
            return ()
        answered: dict[str, tuple[Row, list[str]]] = {}
        for code in language.LANGUAGES:
            row = self.for_language(code).row
            if row is not None:
                answered.setdefault(row.id, (row, []))[1].append(code)
        return tuple((row, tuple(codes)) for row, codes in answered.values())


class _Read(Protocol):
    """A passage as the search for the owner's question hands it out."""

    @property
    def doc_id(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def passage(self) -> int: ...
    @property
    def passages(self) -> int: ...
    @property
    def body(self) -> str: ...
    @property
    def replaced(self) -> int: ...


# ---------------------------------------------------------------------------
# The engine: looked at once, and again when asked
# ---------------------------------------------------------------------------

_engine: dict[str, tuple[str, str | None]] = {}


def forget_engine() -> None:
    """Look at the engine again at the next call of :func:`facts`: for after an install."""
    _engine.clear()
    reading.forget_engine_check()


def _engine_now(listed: Readers) -> tuple[str, str | None]:
    """The state's word for the engine (``"ok"`` when it can answer) and its version."""
    kept = _engine.get("found")
    if kept is None:
        kept = _look_at_engine(listed)
        _engine["found"] = kept
    return kept


def _look_at_engine(listed: Readers) -> tuple[str, str | None]:
    # Asked of the model's own process, whose import path can differ from this one's.
    found = reading.engine_check(listed.engine_files(readers.platform_key()))
    version = found.get("version")
    if found.get("installed") is not True or not isinstance(version, str):
        return "no_engine", None
    known = readers.engine_state(listed, version)
    if known == "withdrawn":
        return "engine_withdrawn", version
    if known != "ok" or found.get("files") != "listed":
        return "engine_not_measured", version
    # The engine's files without what they import: answers are not installed.
    if enginesetup.installed_engine(listed).state == "incomplete":
        return "no_engine", version
    return "ok", version


# ---------------------------------------------------------------------------
# The saved check
# ---------------------------------------------------------------------------


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _engine_of(part: Mapping[str, Any]) -> object:
    """The engine version a part of the saved check was made with."""
    engine = part.get("engine")
    return engine.get("version") if isinstance(engine, Mapping) else engine


def _about(part: Mapping[str, Any], row: Row, version: str | None) -> bool:
    """Whether a part of the saved check is about this row, this file and this engine."""
    return (
        part.get("row") == row.id
        and part.get("file_sha256") == row.file.sha256
        and _engine_of(part) == version
    )


def _passed(part: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if _mapping(part.get("verdict")).get("code") != check.EXIT_PASSED:
        return None
    date = part.get("date")
    answers = _mapping(part.get("answers"))
    same, asked = _whole(answers.get("same_class")), _whole(answers.get("asked"))
    seconds = _mapping(part.get("speed")).get("median_seconds")
    if not isinstance(date, str) or same is None or asked is None:
        return None
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        seconds = None
    return {"date": date, "same": same, "n": asked, "seconds": seconds}


def _layers(part: Mapping[str, Any]) -> tuple[object, object, object]:
    """Whether the build can use a GPU, and the layers on it and in all, as a part says."""
    load = part.get("load")
    if isinstance(load, Mapping):  # the part "check"
        built = _mapping(part.get("engine")).get("gpu_build")
        return built, load.get("layers_gpu"), load.get("layers_total")
    return part.get("gpu_build"), part.get("layers_gpu"), part.get("layers_total")


def _gpu(part: Mapping[str, Any]) -> bool | None:
    built, on_gpu, total = _layers(part)
    if built is False:
        return False
    on_gpu, total = _whole(on_gpu), _whole(total)
    if on_gpu is None or total is None or total <= 0:
        return None
    return on_gpu >= total


def _limit_worked(part: Mapping[str, Any]) -> bool:
    return _mapping(_mapping(part.get("tries")).get("file_limit")).get("loaded") is True


# ---------------------------------------------------------------------------
# The facts
# ---------------------------------------------------------------------------


def _without(state: str, memory: int) -> Facts:
    return Facts(state, None, None, None, None, None, None, True, memory)


def _file_state(row: Row) -> str:
    """The state's word for what lies where the row's file belongs."""
    found = modelstore.state(row)
    if found == modelstore.PRESENT:
        return READY
    if found != modelstore.WRONG:
        return "no_file"
    try:
        modelstore.check_dir()
    except modelstore.ModelStoreError as fault:
        if fault.reason == "not_private":
            return "unsafe_folder"
    return "wrong_file"


def facts(*, demo: bool) -> Facts:
    """Which state holds for answers on this computer, and what the block says about it.

    The first of these that applies: a demo has no model; no engine where the
    model's process would find it, or one without what it imports; a withdrawn
    version; a version or files that were not measured (also when the saved
    check of this version found them so); no measured model that fits this
    computer's memory (a row for which the check measured more than the budget
    here does not fit); no file of such a model in the folder of model files;
    a folder another account can change; a file that cannot be the measured
    one; ready.

    Among the rows that fit and whose file lies in the folder, the one the
    list ranks first answers, a row offered for the question's language alone
    before the others (decision R1). If none lies there, the row named is the
    one the list would take.
    """
    if demo:
        return _without("demo", 0)
    memory = readers.physical_memory()
    try:
        listed = readers.load()
    except (OSError, ValueError):
        return _without("engine_not_measured", memory)
    word, version = _engine_now(listed)
    if word != "ok":
        return _without(word, memory)
    saved = _mapping(check.load_saved())
    checked, selftest = _mapping(saved.get("check")), _mapping(saved.get("selftest"))
    if (
        _engine_of(checked) == version
        and _mapping(checked.get("engine")).get("as_measured") is False
    ):
        return _without("engine_not_measured", memory)
    # A check that measured more than this computer's budget for a row: it does not fit here.
    too_large: list[str] = []
    for one in _rows_checked(checked):
        row_checked = one.get("row")
        if (
            isinstance(row_checked, str)
            and _engine_of(one) == version
            and _mapping(one.get("memory")).get("fits_this") is False
        ):
            measured = readers.row_by_id(row_checked, readers=listed)
            if measured is not None and measured.file.sha256 == one.get("file_sha256"):
                too_large.append(row_checked)
    # The row for English questions, which is also the one for any other language that
    # has no row of its own here.
    fitting = readers.fitting(memory, without=too_large, readers=listed, language=language.ENGLISH)
    there = [row for row in fitting if modelstore.state(row) == modelstore.PRESENT]
    row = readers.default_for(there, language.ENGLISH) if there else readers.default_among(fitting)
    if row is None:
        return _without("no_fit", memory)
    try:
        state, file = _file_state(row), modelstore.file_path(row)
    except ValueError:
        return _without("no_fit", memory)
    known = listed.engine(version)
    found = _with_row(
        Facts(
            state=state,
            row=row,
            engine=listed.engine_files(readers.platform_key()),
            engine_line=None if known is None else known.gpu_layers_line,
            file=file,
            checked=None,
            gpu=None,
            file_limit=True,
            memory_bytes=memory,
        ),
        row,
        file,
        (checked, selftest),
        version,
    )
    # Another language gets a row of its own only where one fits and its file lies in the
    # folder (decision Q5); otherwise the row above answers its questions too. A row offered
    # for that language alone comes first (decision R1): its file is there only if the owner
    # said yes to it at setup.
    others: dict[str, Facts] = {}
    for code in language.LANGUAGES:
        if code == language.ENGLISH:
            continue
        able = readers.fitting(memory, without=too_large, readers=listed, language=code)
        own = readers.default_for(
            [one for one in able if modelstore.state(one) == modelstore.PRESENT], code
        )
        if own is None or own.id == row.id:
            continue
        try:
            own_file = modelstore.file_path(own)
        except ValueError:
            continue
        others[code] = _with_row(
            replace(found, state=READY), own, own_file, (checked, selftest), version
        )
    return replace(found, by_language=others)


def _rows_checked(checked: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The record of each row of a part of the saved check: the first, and the others of the
    same run (``other_rows``), which the check and the setup's self-test write."""
    found = [checked] if checked else []
    others = checked.get("other_rows")
    if isinstance(others, list):
        found.extend(one for one in others if isinstance(one, Mapping))
    return found


def _with_row(
    found: Facts,
    row: Row,
    file: Path,
    parts: Sequence[Mapping[str, Any]],
    version: str | None,
) -> Facts:
    """The facts with ``row`` and what the saved check and self-test say about it."""
    checked, selftest = parts
    records = [one for one in _rows_checked(checked) if _about(one, row, version)]
    about = [*records, *(one for one in _rows_checked(selftest) if _about(one, row, version))]
    gpu: bool | None = None
    for part in about:
        gpu = _gpu(part)
        if gpu is not None:
            break
    return replace(
        found,
        row=row,
        file=file,
        checked=_passed(records[0]) if records else None,
        gpu=gpu,
        # On a Mac the limit is used only once a check saw the model load with it.
        file_limit=sys.platform != "darwin" or any(_limit_worked(part) for part in about),
        by_language={},
    )


# ---------------------------------------------------------------------------
# What the page is told
# ---------------------------------------------------------------------------


def _counts(row: Row) -> JSONObject | None:
    """The marked counts of the row's run through the app's own path.

    Where two markings differ: the smallest count of right answers, and the
    smallest and the largest of the wrong and of the invented ones, which are
    never left out.
    """
    score = row.product_score or row.newest_score
    if not score.marked:
        return None
    return {
        "right": min(marking.right for marking in score.marked),
        "wrong": [
            min(marking.wrong for marking in score.marked),
            max(marking.wrong for marking in score.marked),
        ],
        "invented": [
            min(marking.invented for marking in score.marked),
            max(marking.invented for marking in score.marked),
        ],
    }


def _reader(row: Row | None) -> JSONObject | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "name": row.name,
        "size": row.file.bytes,
        "maker": row.maker,
        "licence": row.licence,
        "bits": row.file.bits,
        "own_file": row.by_its_maker,
        "counts": _counts(row),
    }


def _readers(found: Facts) -> list[JSONObject]:
    """Each model that answers here, the first being :attr:`Facts.row`, with its languages."""
    out: list[JSONObject] = []
    for row, codes in found.rows:
        own = (
            found
            if row is found.row
            else next((one for one in found.by_language.values() if one.row is row), found)
        )
        entry = _reader(row) or {}
        entry["languages"] = list(codes)
        entry["checked"] = None if own.checked is None else dict(own.checked)
        entry["file_limit"] = own.file_limit
        out.append(entry)
    return out


def block(found: Facts, trial_until: str | None) -> JSONObject:
    """The block ``answers`` of the app's state while the vault is unlocked.

    ``reader`` is the model for English questions (and for any language that
    has no model of its own here); ``readers`` lists every model that answers
    here, that one first, each with the languages of the questions it answers
    (``languages``), its own ``checked`` and its own ``file_limit``.
    """
    readers_here = _readers(found)
    reader = _reader(found.row)
    if reader is not None and readers_here:
        reader["languages"] = readers_here[0]["languages"]
    return {
        "state": found.state,
        "command": SETUP_COMMAND if found.state in _WITH_COMMAND else None,
        "check_command": CHECK_COMMAND,
        "memory_bytes": found.memory_bytes,
        "reader": reader,
        "readers": readers_here,
        "checked": None if found.checked is None else dict(found.checked),
        "gpu": found.gpu,
        "file_limit": found.file_limit,
        "trial_until": trial_until,
    }


def _result(kind: str, found: Facts, seconds: float, trial_until: str | None) -> JSONObject:
    row = found.row
    return {
        "state": "done",
        "kind": kind,
        "answer": None,
        "source": None,
        "marks": [],
        "passages": [],
        "reader": None if row is None else {"id": row.id, "name": row.name},
        "seconds": round(max(0.0, seconds), 1),
        "checked_here": found.checked is not None,
        "trial_until": trial_until,
    }


def card(
    examined: answer_rules.Examined,
    passages: Sequence[_Read],
    found: Facts,
    *,
    seconds: float,
    trial_until: str | None,
) -> JSONObject:
    """The data of an answer card: what the model wrote, as the checks left it.

    ``examined`` is an answer or a decline (never a failed output), and
    ``passages`` are the passages the model really read, best first. The
    source names its passage by the document's title. A mark is one object
    with ``mark``, and a number that stands in no passage is one object each,
    with ``value``.
    """
    out = _result(examined.kind, found, seconds, trial_until)
    out["passages"] = [
        {
            "title": one.title,
            "passage": one.passage,
            "passages": one.passages,
            "body": one.body,
            "replaced": one.replaced,
        }
        for one in passages
    ]
    marks: list[JSONObject] = []
    for mark in examined.marks:
        word = MARK_WORDS.get(mark)
        if word is None:
            continue
        if mark == answer_rules.MARK_NUMBER and examined.values:
            marks.extend({"mark": word, "value": value} for value in examined.values)
        else:
            marks.append({"mark": word})
    out["marks"] = marks
    if examined.kind != "answer":
        return out
    out["answer"] = examined.text
    source = examined.source
    if source is not None:
        for one in passages:
            if (one.doc_id, one.passage) == (source.doc, source.number):
                out["source"] = {
                    "title": one.title,
                    "passage": one.passage,
                    "passages": one.passages,
                    "sentence": source.sentence,
                }
                break
    return out


def not_answered(
    kind: str, word: str, found: Facts, *, seconds: float, trial_until: str | None
) -> JSONObject:
    """The data of a result without an answer.

    ``kind`` ``"none"``: the search found no passage, and ``word`` is the
    ``reason`` (one of :data:`REASONS`). ``kind`` ``"failed"``: the model gave
    no answer, and ``word`` is the ``why`` (one of :data:`WHYS`).
    """
    if kind not in ("none", "failed"):
        raise ValueError("kind must be none or failed")
    out = _result(kind, found, seconds, trial_until)
    out["reason" if kind == "none" else "why"] = word
    return out
