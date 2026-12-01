# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""``wdva gate setup``: the engine, then the model file, each after a question.

The command has two steps. First the engine that runs the model: it says what
that is and the exact command that installs it, asks, and runs an installer
that compares the file's hash (:mod:`wdva.gate.enginesetup`). Then the model
file the list of measured models chooses for this computer: it says what the
file is, where it comes from, what it scored and what the site learns, asks,
fetches it, and asks the model one test question.

Answered with anything but yes, a step opens no connection and starts no
program. Nothing here connects to another computer itself: the download is a
function this module is handed, so that the one module that connects is
imported by the command line alone, and a test can hand in a stand-in. The
installer is handed in the same way.

The texts a person reads are constants of this module. They name the product
through :mod:`wdva.gate.brand` and a model only through its row of the list.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from wdva.gate import brand, check, enginesetup, modelstore, readers, reading
from wdva.gate.check import Machine
from wdva.gate.enginesetup import Command, InstalledEngine, InstallResult
from wdva.gate.errors import GateError
from wdva.gate.language import ENGLISH, POLISH
from wdva.gate.modelstore import ModelStoreError
from wdva.gate.readers import Readers, Row

__all__ = [
    "ANSWERED",
    "COMPLETE",
    "ENGINE_QUESTION",
    "ENGINE_READY",
    "FETCH_SENTENCES",
    "MISSING",
    "MODEL_QUESTION",
    "NOT_DOWNLOADED",
    "NOT_INSTALLED",
    "NOT_MEASURED",
    "NOT_OFFERED",
    "NOT_ON_LIST",
    "NOT_YET_SECOND",
    "NO_FIT",
    "NO_MEMORY",
    "NO_SECOND",
    "ON_GPU",
    "RUN_CHECK",
    "SECOND_INTRO",
    "SECOND_NOT",
    "SECOND_QUESTION",
    "SECOND_THERE",
    "WITH_POLISH_NAMED",
    "Download",
    "Install",
    "engine_block",
    "model_block",
    "run",
]

EXIT_DONE = 0
EXIT_STOPPED = 1
EXIT_NOT_READY = 2

NOT_OFFERED = "Answers are not offered on this computer."
ENGINE_READY = (
    "The engine is installed: {name} {version}, and its files are the ones that were measured."
)
ENGINE_QUESTION = "Install it now? [y/N] "
ENGINE_AGAIN = (
    "The installed files are still not the ones that were measured; the installer may have "
    "taken them from a store of its own. The command that fetches the file again:"
)
ENGINE_AGAIN_QUESTION = "Run it now? [y/N] "
NO_INSTALLER = (
    "Neither uv nor pip can be run for this Python, so nothing was installed. "
    "Once uv is installed, this line installs the engine:"
)
NOT_INSTALLED = "Nothing was installed."
INSTALL_SENTENCES = {
    "failed": "The engine was not installed: the installer ended with an error.",
    "not_started": "The engine was not installed: the installer could not be started.",
    "timed_out": "The engine was not installed: the installer took too long and was stopped.",
}
INCOMPLETE = (
    "The engine's files are there, but a Python package they need is not: {lacks}.",
    'Installing this app with its extra "gate" brings it.',
)

NO_FIT = "No measured model fits this computer's memory ({memory})."
NO_MEMORY = check.NO_MEMORY
MODEL_QUESTION = "Download now? [y/N] "
NOT_DOWNLOADED = "Nothing was downloaded."
COMPLETE = "The file is complete and is the one that was measured (SHA-256 checked)."
MISSING = "The model file is missing."
NOT_MEASURED = "The model file is not the one that was measured and is not used."
NOT_ON_LIST = "This file is not on the list of measured files."
ANSWERED = "It answered a test question in {n} seconds."
ON_GPU = "The model runs on this {word}'s graphics processor."
RUN_CHECK = "Run `wdva gate check` to see whether the graphics processor is used."
NOT_SMALL_MAC = "Not yet run on a 32 GB Mac."
SECOND_INTRO = (
    "For questions in {language}, a model offered for {language} fits this {word} as well. "
    "Without it, the model above answers them."
)
SECOND_QUESTION = "Download it too? [y/N] "
SECOND_NOT = "Nothing more was downloaded. Questions in {language} are answered by the model above."
SECOND_THERE = "The model for questions in {language} is there too: {name}."
NO_SECOND = (
    "No model of its own for questions in {language} fits this computer. "
    "Questions in {language} are answered by the model above."
)
NOT_YET_SECOND = (
    "The model of its own for questions in {language}, {name}, fits this computer but is not "
    "set to answer yet, so it was not downloaded. "
    "Questions in {language} are answered by the model above."
)
WITH_POLISH_NAMED = "--with-polish is not taken with --reader, which names one model."

FETCH_SENTENCES = {
    "stopped": "The download stopped: {reason}. Run the command again to continue.",
    "no_certificates": (
        "This Python has no root certificates, so the address cannot be checked. Fetch the "
        "file with your browser from {address} and run `wdva gate setup --from FILE`."
    ),
    "not_the_file": "The file is not the one that was measured, so it was deleted.",
    "redirected": "The download was redirected somewhere unexpected and was stopped.",
    "gone": "The file is no longer at its address.",
    "disk_full": "Not enough free disk: {need} are needed.",
}
"""What the command says for each way a download can fail, by the download's code."""

_TIMES = {1: "once", 2: "twice"}
_BAR_SECONDS = 0.5
_RATE_SECONDS = 10.0

Say = Callable[[str], None]
Question = Callable[[str], str]


class Download(Protocol):
    """The download function: :func:`wdva.fetch.download`, or a test's stand-in."""

    def __call__(
        self,
        url: str,
        dest: str | os.PathLike[str],
        *,
        size: int,
        sha256: str,
        hosts: Sequence[str],
        progress: Callable[[int, int], None] | None = ...,
    ) -> Path: ...


class Install(Protocol):
    """What runs the installer: :func:`wdva.gate.enginesetup.install`, or a test's stand-in."""

    def __call__(
        self, command: Command, *, show: Callable[[str], None] | None = ...
    ) -> InstallResult: ...


# ---------------------------------------------------------------------------
# What is printed before a question
# ---------------------------------------------------------------------------


def _size(count: int) -> str:
    """A file's size for a sentence, in units of 1000."""
    return f"{count / 1e9:.1f} GB" if count >= 10**9 else f"{max(1, round(count / 1e6))} MB"


def _memory(count: int) -> str:
    """Memory for a sentence: in units of 2**30 bytes, called GB as a computer's memory is."""
    return f"{count / readers.GIB:.1f} GB"


def _span(values: Sequence[int]) -> str:
    low, high = min(values), max(values)
    return str(low) if low == high else f"{low} to {high}"


def engine_block(command: Command) -> list[str]:
    """What the engine is and the exact command that installs it, for before the question."""
    package = command.package
    return [
        f"Answers need an engine, the program that runs the model: {package.name} "
        f"{package.version} ({package.licence} licence).",
        f"It is one file of about {_size(package.bytes)} from its maker's release page on "
        f"{package.host}.",
        f"SHA-256 of the file: {package.sha256}",
        "The command that installs it for this Python, and changes nothing else there:",
        f"  {command.line}",
        f"The installer fetches the file from {package.host}, which passes the request on to a "
        "storage host of its own.",
        "Both learn your network address and which file you fetch.",
    ]


def _counts(row: Row) -> list[str]:
    """The two lines about the benchmark, from the row's own score.

    The answers were read and marked by AI models working for this project,
    not by people, so the line says how often they were marked and not by whom.
    """
    score = row.product_score or row.newest_score
    total = readers.ANSWERABLE + readers.ABSENT
    start = f"  On our {total} test questions about invented documents"
    if not score.marked:
        rule = score.by_rule
        return [
            f"{start}, by a rule alone: {rule.right} of {readers.ANSWERABLE} right,",
            f"  {rule.declined} declined, {rule.open} not decided; these answers are not "
            "marked yet.",
        ]
    marked = score.marked
    times = _TIMES.get(len(marked), f"{len(marked)} times")
    return [
        f"{start}: {_span([m.right for m in marked])} of {readers.ANSWERABLE} right, "
        f"{_span([m.wrong for m in marked])} wrong, "
        f"{_span([m.declined for m in marked])} declined;",
        f"  {_span([m.invented for m in marked])} of {readers.ABSENT} answers invented "
        f"(the answers were marked {times}).",
    ]


def model_block(row: Row, machine: Machine, *, named: bool = False) -> list[str]:
    """What the model file is, where it comes from and what the site learns: before the question.

    Everything is read from the row: no text here carries a number of its
    own. ``named`` says that the owner asked for this row by its id.
    """
    word = machine.word
    counts = _counts(row)
    if not check.small_mac_on_record():
        counts[-1] += f" {NOT_SMALL_MAC}"
    chosen = "The model you named:" if named else "The model chosen for it:"
    has = f"This {word} has {machine.memory_gb} GB of memory."
    if machine.memory_bytes <= 0:
        has = check.NO_MEMORY
    return [
        f"{brand.PRODUCT} can answer questions about your documents with a model that runs "
        f"on this {word}.",
        f"{has} {chosen}",
        *_row_lines(row, counts),
    ]


def _row_lines(row: Row, counts: list[str]) -> list[str]:
    """What a model file is, where it comes from, what it scored and what the site learns."""
    host = readers.DOWNLOAD_HOSTS[0]
    size = _size(row.file.bytes)
    by = "its maker" if row.by_its_maker else f'a third party ("{row.file.maker}")'
    return [
        f"  {row.full_name} ({row.maker}, {row.licence} licence), prepared as a "
        f"{row.file.bits}-bit file by {by}",
        f"  {size} to download from {host}, {size} on disk, about "
        f"{_memory(row.memory.peak_bytes)} of memory while it answers",
        f"  Its address: {readers.address(row)}",
        *counts,
        f"The download tells {host} your network address and which file you fetch. It sends",
        "nothing about you or your documents. After it, nothing is fetched again.",
    ]


class _Bar:
    """One line that is rewritten in place while bytes arrive, where somebody is watching."""

    def __init__(self, stream: Any, *, minutes: bool) -> None:
        try:
            self._watched = bool(stream.isatty())
        except (AttributeError, ValueError):
            self._watched = False
        self._stream = stream
        self._minutes = minutes
        self._drawn = 0.0
        self._wide = 0
        self._samples: list[tuple[float, int]] = []

    def __call__(self, done: int, size: int) -> None:
        if not self._watched:
            return
        now = time.monotonic()
        self._samples = [one for one in self._samples if now - one[0] <= _RATE_SECONDS]
        self._samples.append((now, done))
        if now - self._drawn < _BAR_SECONDS and done < size:
            return
        self._drawn = now
        text = f"  {done / 1e9:.1f} of {size / 1e9:.1f} GB"
        since, before = self._samples[0]
        if self._minutes and done < size and now > since and done > before:
            left = max(1, round((size - done) / ((done - before) / (now - since)) / 60))
            text += f", about {left} minute{'' if left == 1 else 's'} left"
        self._stream.write(f"\r{text.ljust(self._wide)}")
        self._stream.flush()
        self._wide = len(text)

    def end(self) -> None:
        if self._wide:
            self._stream.write("\n")
            self._stream.flush()


def _yes(prompt: str, *, yes: bool, question: Question) -> bool:
    return yes or question(prompt).strip().lower() in ("y", "yes")


def _said(line: str) -> str:
    """One of the check's last lines as a sentence of its own."""
    text = line.split(": ", 1)[1] if line.startswith("FAILED: ") else line
    return text[:1].upper() + text[1:]


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------


def _engine_starts(listed: Readers, machine: Machine) -> str:
    """Empty when the model's process starts with the installed engine; else its one word."""
    child = reading.ReaderProcess(engine=listed.engine_files(machine.key))
    try:
        child.start()
        child.info(timeout=check.INFO_SECONDS)
    except reading.ReaderError as error:
        return error.code
    finally:
        child.close()
    return ""


def _incomplete(found: InstalledEngine, say: Say) -> int:
    """The engine's installer does not bring what its files import; say what does.

    The check's own line for an install without the extra ``gate``, and the
    two sentences it prints after it.
    """
    say(check.ENGINE_LINES["incomplete"])
    say(INCOMPLETE[0].format(lacks=", ".join(found.lacks)))
    say(INCOMPLETE[1])
    return EXIT_NOT_READY


def _engine_step(
    listed: Readers, machine: Machine, *, yes: bool, question: Question, say: Say, install: Install
) -> int | None:
    """Make sure the measured engine is installed. An exit code to stop with, or ``None``."""
    found: InstalledEngine = enginesetup.installed_engine(
        listed, key=machine.engine_key, folders=machine.folders
    )
    if found.ready:
        say(ENGINE_READY.format(name=listed.binding, version=found.version))
        return None
    if found.state == "incomplete":
        return _incomplete(found, say)
    if found.state != "missing":
        say(_said(check.ENGINE_LINES[found.state]))
        why = listed.withdrawn.get(found.version or "")
        if found.state == "withdrawn" and why:
            say(why)
    prompt = ENGINE_QUESTION
    for again in (False, True):
        replacing = again or found.needs_replacing
        command = enginesetup.install_command(
            replace=replacing, key=machine.engine_key, readers=listed
        )
        if command is None:  # the platform was looked at before; kept for the type
            say(NOT_OFFERED)
            return EXIT_NOT_READY
        if again:
            say(ENGINE_AGAIN)
            say(f"  {command.line}")
        elif command.installer is None:
            say(NO_INSTALLER)
            say(f"  {command.line}")
            return EXIT_NOT_READY
        else:
            for line in engine_block(command):
                say(line)
        if not _yes(prompt, yes=yes, question=question):
            say(NOT_INSTALLED)
            return EXIT_STOPPED
        result = install(command, show=lambda line: say(f"  {line}"))
        if result.result in INSTALL_SENTENCES:
            say(INSTALL_SENTENCES[result.result])
            return EXIT_STOPPED
        if result.ok:
            break
        found = result.engine
        if found.state == "incomplete":
            return _incomplete(found, say)
        # The right version with other bytes after a plain install: fetching it again may help.
        if replacing or not found.needs_replacing:
            say(check.ENGINE_LINES.get(found.state, check.ENGINE_LINES["missing"]))
            return EXIT_NOT_READY
        prompt = ENGINE_AGAIN_QUESTION
    word = _engine_starts(listed, machine)
    if word:
        line, code = check.start_line(word)
        say(line)
        return code
    say(ENGINE_READY.format(name=listed.binding, version=result.engine.version))
    return None


# ---------------------------------------------------------------------------
# The model file
# ---------------------------------------------------------------------------


def _fetch(
    row: Row, download: Download, errors: type[Exception], say: Say, bar: _Bar
) -> int | None:
    address = readers.address(row)
    try:
        download(
            address,
            modelstore.file_path(row),
            size=row.file.bytes,
            sha256=row.file.sha256,
            hosts=readers.DOWNLOAD_HOSTS,
            progress=bar,
        )
    except errors as error:
        bar.end()
        code, detail = str(getattr(error, "code", "")), str(getattr(error, "detail", ""))
        if code not in FETCH_SENTENCES:
            raise GateError(f"the download could not be started: {detail or code}") from None
        need = _size(int(detail)) if code == "disk_full" and detail.isdigit() else detail
        say(FETCH_SENTENCES[code].format(reason=detail, address=address, need=need))
        return EXIT_STOPPED
    bar.end()
    # The file is there and has the row's hash. A note that cannot be written fails nothing.
    modelstore.leave_note(row, "download")
    return None


def _adopt(row: Row, source: str, say: Say, bar: _Bar) -> int | None:
    try:
        modelstore.adopt(row, source, bar)
    except ModelStoreError as error:
        bar.end()
        if error.reason == "not_the_file":
            say(NOT_ON_LIST)
        elif error.reason == "disk_full":
            say(FETCH_SENTENCES["disk_full"].format(need=_size(error.need)))
        else:
            raise  # its sentence names the file or the folder and what is wrong with it
        return EXIT_STOPPED
    bar.end()
    return None


def _no_row(machine: Machine) -> str:
    """Why there is no row: the computer did not say its memory, or no row fits it."""
    if machine.memory_bytes <= 0:
        return NO_MEMORY
    return NO_FIT.format(memory=f"{machine.memory_gb} GB")


def _folder_must_be_usable() -> None:
    """Refuse a folder of model files that is there and is not private, in its own words."""
    try:
        modelstore.check_dir()
    except ModelStoreError as error:
        if error.reason != "no_folder":
            raise


def run(
    *,
    download: Download,
    errors: type[Exception],
    source: str | None = None,
    verify: bool = False,
    yes: bool = False,
    no_model: bool = False,
    reader: str | None = None,
    with_polish: bool = False,
    question: Question | None = None,
    say: Say = print,
    install: Install = enginesetup.install,
    listed: Readers | None = None,
    machine: Machine | None = None,
) -> int:
    """``wdva gate setup``. Returns the exit code.

    ``download`` and ``errors`` are the download function and the class of its
    failures; ``install`` runs the installer. The command line hands in the real
    ones and cannot reach these arguments, nor ``question`` (how the owner is
    asked), ``say`` (where lines go), ``listed`` and ``machine``.

    ``source`` is a file the owner brought (``--from``). ``verify`` only hashes
    the model files that are there: the chosen row's, then each other row's
    that the check would check (decision R4); with ``reader``, that row's
    alone. ``yes`` answers the questions about the engine and the first model
    with yes, and the one about a model for Polish with no (decision R3).
    ``with_polish`` fetches that model without asking; it is not taken with
    ``reader``. ``no_model`` stops after the engine, and ``reader`` names a row
    by its id.
    """
    if with_polish and reader is not None:
        say(WITH_POLISH_NAMED)
        return EXIT_NOT_READY
    listed = readers.load() if listed is None else listed
    machine = Machine.here() if machine is None else machine
    question = input if question is None else question
    if enginesetup.package(key=machine.engine_key, readers=listed) is None:
        say(NOT_OFFERED)
        return EXIT_NOT_READY

    row: Row | None = None
    if not no_model:
        row, word = check.pick(listed, machine.memory_bytes, reader)
        if word == "unknown":
            say(check.UNKNOWN_ROW.format(id=reader))
            return EXIT_NOT_READY
        if word == "unmarked" and row is not None:
            print(check.UNMARKED_ROW.format(name=row.name), file=sys.stderr)
        if check.named_unheld(machine.memory_bytes, reader, row):
            print(check.NOT_HELD, file=sys.stderr)

    if verify:
        if row is None:
            say(_no_row(machine))
            return EXIT_NOT_READY
        _folder_must_be_usable()
        others = [] if reader is not None else _rows_to_verify(listed, machine, row)
        codes = []
        for one in [row, *others]:
            if others:
                say(check.ROW_HEADING.format(name=one.name, languages=_languages(one)))
            codes.append(_verify_one(one, say))
        return EXIT_NOT_READY if EXIT_NOT_READY in codes else EXIT_DONE

    stop = _engine_step(listed, machine, yes=yes, question=question, say=say, install=install)
    if stop is not None or no_model:
        return EXIT_DONE if stop is None else stop
    if row is None:
        say(_no_row(machine))
        return EXIT_NOT_READY

    _folder_must_be_usable()
    if source is not None:
        stop = _adopt(row, source, say, _Bar(sys.stdout, minutes=False))
        if stop is not None:
            return stop
    else:
        state = modelstore.state(row)
        there = state == modelstore.PRESENT and modelstore.verify(row)
        if not there:
            if state in (modelstore.PRESENT, modelstore.WRONG):
                say(NOT_MEASURED)
            for line in model_block(row, machine, named=reader is not None):
                say(line)
            if not _yes(MODEL_QUESTION, yes=yes, question=question):
                say(NOT_DOWNLOADED)
                return EXIT_STOPPED
            modelstore.ensure_dir()
            stop = _fetch(row, download, errors, say, _Bar(sys.stdout, minutes=True))
            if stop is not None:
                return stop
    say(COMPLETE)

    found = check.selftest(row, listed=listed, machine=machine)
    first = check.selftest_record(found)
    check.save("selftest", first)
    if found.line:
        say(found.line)
        return found.code
    say(ANSWERED.format(n=f"{found.seconds or 0.0:.1f}"))
    say(ON_GPU.format(word=machine.word) if found.on_gpu else RUN_CHECK)
    if reader is not None or source is not None:
        return EXIT_DONE  # --reader names one row, and --from brings one file
    saved = check.load_saved() or {}
    checked = saved.get("check")
    too_large = check.found_too_large(
        checked if isinstance(checked, Mapping) else {}, listed, found.engine
    )
    seconds = _second_rows(listed, machine, row, too_large)
    for code, second in seconds:
        stop = _second_step(
            second,
            code,
            first,
            listed=listed,
            machine=machine,
            download=download,
            errors=errors,
            yes=yes,
            wanted=with_polish and code == POLISH,
            question=question,
            say=say,
        )
        if stop is not None:
            return stop
    if with_polish and POLISH not in [code for code, _ in seconds]:
        # Asked for Polish and nothing for Polish came: say why, and do not end as done.
        language = check.LANGUAGE_WORDS.get(POLISH, POLISH)
        waiting = _not_yet_answering(listed, machine, POLISH, too_large)
        if waiting is None:
            say(NO_SECOND.format(language=language))
        else:
            say(NOT_YET_SECOND.format(language=language, name=waiting.name))
        return EXIT_NOT_READY
    return EXIT_DONE


def _verify_one(row: Row, say: Say) -> int:
    """Hash one row's file and say whether it is the measured one: an exit code."""
    if modelstore.state(row) in (modelstore.MISSING, modelstore.ARRIVING):
        say(MISSING)
        return EXIT_NOT_READY
    if not modelstore.verify(row):
        say(NOT_MEASURED)
        return EXIT_NOT_READY
    say(COMPLETE)
    return EXIT_DONE


def _rows_to_verify(listed: Readers, machine: Machine, first: Row) -> list[Row]:
    """The other rows ``--verify`` hashes after ``first`` (decision R4).

    The rows ``wdva gate check`` checks after its first (every row other than
    ``first`` that fits this computer, may answer in the app and has a file in
    the models folder), and also such a row whose file there has another size
    or is not a plain file of this user's: it is not the measured one, which is
    what ``--verify`` says. A row whose run through the app's own path is not
    marked yet is not hashed, and said so on standard error, as the check does.
    """
    found: list[Row] = []
    for row in listed.rows:
        if row.id == first.id or not readers.can_be_named(row):
            continue
        try:
            state = modelstore.state(row)
        except (ValueError, ModelStoreError):
            continue
        if state not in (modelstore.PRESENT, modelstore.WRONG):
            continue
        if readers.choose(machine.memory_bytes, reader=row.id, readers=listed) is None:
            continue
        if readers.may_answer(row):
            found.append(row)
        elif state == modelstore.PRESENT:
            print(check.NOT_CHECKED.format(name=row.name), file=sys.stderr)
    return found


def _languages(row: Row) -> str:
    return " and ".join(check.LANGUAGE_WORDS.get(code, code) for code in row.languages)


def _second_rows(
    listed: Readers, machine: Machine, first: Row, too_large: Sequence[str] = ()
) -> list[tuple[str, Row]]:
    """For each language but English, the row of its own that fits here, if it is another.

    ``too_large`` names the rows a saved check found need more than this
    computer's budget: the app never answers with them, so none is offered.
    """
    found = []
    for code in readers.LANGUAGES:
        if code == ENGLISH:
            continue
        row = readers.choose(machine.memory_bytes, readers=listed, language=code, without=too_large)
        if row is not None and row.id != first.id:
            found.append((code, row))
    return found


def _not_yet_answering(
    listed: Readers, machine: Machine, code: str, too_large: Sequence[str]
) -> Row | None:
    """A row offered for ``code`` alone that fits this computer but may not answer yet."""
    for row in listed.rows:
        if (
            row.languages == (code,)
            and row.id not in too_large
            and readers.can_be_named(row)
            and not readers.may_answer(row)
            and readers.fits(row, machine.memory_bytes, listed.budget_gb, None)
        ):
            return row
    return None


def _second_step(
    row: Row,
    code: str,
    first: dict[str, Any],
    *,
    listed: Readers,
    machine: Machine,
    download: Download,
    errors: type[Exception],
    yes: bool,
    wanted: bool,
    question: Question,
    say: Say,
) -> int | None:
    """Offer the row for one more language as a question of its own (decision P2.5).

    A computer that only wants English downloads nothing more: the question
    is ``[y/N]``, and ``yes`` answers it with no (decision R3). ``wanted``
    (``--with-polish``) fetches it without asking. An exit code to stop with,
    or ``None``.
    """
    language = check.LANGUAGE_WORDS.get(code, code)
    state = modelstore.state(row)
    if state == modelstore.PRESENT and modelstore.verify(row):
        say(SECOND_THERE.format(language=language, name=row.name))
        return None
    if state in (modelstore.PRESENT, modelstore.WRONG):
        say(NOT_MEASURED)
    say(SECOND_INTRO.format(language=language, word=machine.word))
    counts = _counts(row)
    if not check.small_mac_on_record():
        counts[-1] += f" {NOT_SMALL_MAC}"
    for line in _row_lines(row, counts):
        say(line)
    if not wanted and (yes or not _yes(SECOND_QUESTION, yes=False, question=question)):
        say(SECOND_NOT.format(language=language))
        return None
    stop = _fetch(row, download, errors, say, _Bar(sys.stdout, minutes=True))
    if stop is not None:
        return stop
    say(COMPLETE)
    found = check.selftest(row, listed=listed, machine=machine)
    check.save("selftest", {**first, "other_rows": [check.selftest_record(found)]})
    if found.line:
        say(found.line)
        return found.code
    say(ANSWERED.format(n=f"{found.seconds or 0.0:.1f}"))
    say(ON_GPU.format(word=machine.word) if found.on_gpu else RUN_CHECK)
    return None
