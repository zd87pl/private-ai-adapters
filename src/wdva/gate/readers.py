# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The list of measured models, and which of them answers on this computer.

The list is one JSON file of the package, ``data/readers.json``. It names the
versions of the answering engine that were measured, with the files of each
that run and their hashes, and the models: one *row* per model file, with
where the file lies, how its prompt is laid out, which of its tokens are
markers, what it scored on the benchmark and who marked the answers. A model
gets onto the list by being measured. Nothing in the code names a model: which
one answers is decided here, from the rows, by the size of the computer's
memory and by one rule.

The answers of every run were read and marked by AI models working for this
project, by the benchmark's written rules, and not by people. ``marked`` and
"a marking" mean that everywhere in this module.

The list is read strictly, as a policy is: every key present, no other key, a
64-character hash, a 40-character revision. It is read from the package's own
file and from nowhere else; nothing a person or a program can set points this
module at another list.

Three things about a row are settled before it is listed and only recorded here:

* its ``tokens``: every token of the file whose kind is one of
  :data:`TOKEN_KINDS` stands under ``markers`` or under ``text``, as was
  decided for that file. A token of any other kind (an ordinary word, a token
  the file calls unused) is not listed. Whether the two lists are complete is
  checked against the file by the process that loads it;
* its ``scores``: ``by_rule`` is what the benchmark's rule decides alone,
  ``marked`` the counts of each marking of the answers, with who marked;
* its ``status``: only ``"product-path"`` lets a row answer, and that status
  needs a marked score made through the product's own path.

Memory is counted in bytes. Where a sentence says "GB" of memory it means
:data:`GIB` bytes, as a computer's memory is sold; a file's size is printed in
units of 1,000,000,000 bytes.

This module opens no file but the list and imports neither the engine nor a
network client.
"""

from __future__ import annotations

import dataclasses
import datetime
import functools
import json
import os
import platform
import re
import sys
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, NoReturn

from wdva._util import MAX_SAFE_INTEGER, strict_json_loads
from wdva.gate.errors import GateError

__all__ = [
    "ABSENT",
    "ALLOWED_LICENCES",
    "ANSWERABLE",
    "DATA_FILE",
    "DOWNLOAD_HOSTS",
    "ENGINE_HOSTS",
    "ENGINE_STATES",
    "FORMAT",
    "GIB",
    "GPU_HEADROOM_GB",
    "LANGUAGES",
    "PLATFORM_KEYS",
    "ROLES",
    "SEARCH_MODEL_GB",
    "SLOTS",
    "STATUSES",
    "STATUS_ANSWERS",
    "THINKING_KINDS",
    "TIERS",
    "TOKEN_KINDS",
    "ByRule",
    "Decoding",
    "EngineFile",
    "EngineVersion",
    "Marking",
    "Memory",
    "ModelFile",
    "Original",
    "Prompt",
    "Readers",
    "ReadersError",
    "Row",
    "Score",
    "Thinking",
    "Tokens",
    "address",
    "can_be_named",
    "choose",
    "default_among",
    "engine_state",
    "fits",
    "fitting",
    "load",
    "may_answer",
    "parse",
    "physical_memory",
    "platform_key",
    "row_by_id",
    "tier",
]

FORMAT = 1

DATA_FILE = Path(__file__).resolve().parent / "data" / "readers.json"
"""The list. Shipped as package data; :func:`load` reads this file and no other."""

ALLOWED_LICENCES = ("MIT", "Apache-2.0")
"""The licences a listed model may have."""

DOWNLOAD_HOSTS = ("huggingface.co", "hf.co")
"""The hosts a model file may come from: the address lies on the first, and a redirect
may lead to either or to a name under one of them. The download is handed this."""

ENGINE_HOSTS = ("github.com",)
"""The hosts an engine's ready file may be named on: its maker's release page."""

PLATFORM_KEYS = ("macosx_11_0_arm64", "manylinux_x86_64", "manylinux_aarch64")
"""The keys under which an engine version's ready files stand, one per platform."""

ROLES = ("reader", "search", "writer")
LANGUAGES = ("en", "pl")
"""The languages a row may be offered for: the codes of a row's ``languages``."""
STATUS_ANSWERS = "product-path"
"""The one status with which a row may answer, and so be a default."""
STATUSES = ("measured", STATUS_ANSWERS, "refused")
THINKING_KINDS = ("none", "empty-block", "argument")
SLOTS = ("system", "user")
"""The slots a layout can have: the row's system text, and the passages with the question."""

TOKEN_KINDS = ("control", "user-defined", "unknown")
"""The kinds of token a row names, each as a marker or as text."""

ENGINE_STATES = ("none", "ok", "not_measured", "withdrawn")
"""What :func:`engine_state` answers."""

ANSWERABLE = 72
ABSENT = 18
"""The benchmark's questions with an answer and without one. A score counts to these."""

GIB = 2**30
"""What "GB" of memory means here, in bytes."""

TIERS = ((32, 30.0), (16, 15.0), (8, 7.5))
"""The sizes of computer the budgets are written for, each with the least memory in GB
that counts as it: a computer sold with 16 GB reports a little less."""

SEARCH_MODEL_GB = 0.6
"""Kept free beside a reader for the model that searches by meaning, in units of :data:`GIB`."""

GPU_HEADROOM_GB = 1.0
"""How far a reader stays under the limit the system gives the graphics processor."""

_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_HUB = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.gguf")
_PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_URL = re.compile(r"https://([a-z0-9.-]+)/[A-Za-z0-9._~%+/-]+\.whl")
_INSIDE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*(?:/[A-Za-z0-9_][A-Za-z0-9._+-]*)*")
_HEX = "0123456789abcdef"
_MOST_BYTES = 1024 * GIB
_MOST_TOKEN = 2**31 - 1


class ReadersError(GateError, ValueError):
    """The list of measured models does not have the form this version reads."""


# ---------------------------------------------------------------------------
# The values
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EngineFile:
    """One platform's ready file of an engine version, and the files inside it that run."""

    url: str
    bytes: int
    sha256: str
    python_files: Mapping[str, str]
    """The binding's Python files the answering process imports, by path, with their SHA-256."""
    libraries: Mapping[str, str]
    """Every native library file inside, by path, with its SHA-256."""

    @property
    def runs(self) -> Mapping[str, str]:
        """Every file that can run, by its path below the folder the engine is installed into.

        These are hashed where they are installed before any of them is imported or
        loaded, and a library loaded from a path that is not among them is not the
        engine that was measured.
        """
        return MappingProxyType({**self.python_files, **self.libraries})


@dataclass(frozen=True)
class EngineVersion:
    """A version of the answering engine that was measured."""

    version: str
    gpu_layers_line: str
    """The line the engine writes when it has placed a model's layers, with ``%d`` twice."""
    files: Mapping[str, EngineFile]
    """Its ready files, by platform key."""

    def file(self, key: str | None) -> EngineFile | None:
        """The ready file for a platform key, or ``None`` when this version has none for it."""
        return None if key is None else self.files.get(key)


@dataclass(frozen=True)
class Original:
    hub: str
    revision: str


@dataclass(frozen=True)
class ModelFile:
    hub: str
    revision: str
    name: str
    bytes: int
    sha256: str
    bits: int
    made_by: str
    """One sentence on who made this file and when."""
    maker: str
    """Who made this file, as a name. It is printed; nothing is decided by its spelling."""
    by_maker: bool
    """Whether the model's own maker published this file. The rule that picks a default
    reads this, not a comparison of two names."""


@dataclass(frozen=True)
class Memory:
    """What the process that runs a row's file took, in bytes."""

    peak_bytes: int
    """The most memory the model's own process reported over a run of the benchmark's
    questions: the figure a row is held against a computer's budget with."""
    measured_on: str
    """One line on the computer and the settings of that run."""
    on_a_mac_bytes: int | None
    """The same figure from a Mac, once one was measured."""


@dataclass(frozen=True)
class Tokens:
    markers: tuple[tuple[int, str], ...]
    text: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class Thinking:
    kind: str


@dataclass(frozen=True)
class Prompt:
    id: str
    system: str
    user_form: str
    passage_label: str
    worked_examples: tuple[()]
    passages: int
    layout: tuple[tuple[str, str], ...]
    ends: tuple[str, ...]
    thinking: Thinking


@dataclass(frozen=True)
class Decoding:
    temperature: int
    max_new_tokens: int
    repeat_penalty: float
    context_tokens: int


@dataclass(frozen=True)
class ByRule:
    """What the benchmark's rule decides alone. A bar that code checks uses these."""

    right: int
    declined: int
    open: int
    absent_declined: int
    absent_open: int


@dataclass(frozen=True)
class Marking:
    """The finished counts of one marking: every answer of a run read and given a mark.

    Who marked stands in ``by``. A sentence the product says about a model uses these counts.
    """

    by: str
    right: int
    wrong: int
    declined: int
    absent_declined: int
    invented: int
    polish_right_of_24: int


@dataclass(frozen=True)
class Score:
    date: str
    engine: str
    path: str
    search: str
    by_rule: ByRule
    marked: tuple[Marking, ...]
    independently_checked: bool
    product_path: bool


@dataclass(frozen=True)
class Row:
    """One measured model file."""

    id: str
    role: str
    languages: tuple[str, ...]
    """The languages of the questions the row is offered for, as codes of :data:`LANGUAGES`."""
    name: str
    maker: str
    licence: str
    parameters: int
    original: Original
    file: ModelFile
    memory: Memory
    tokens: Tokens
    prompt: Prompt
    decoding: Decoding
    refuse_if_output_has: tuple[str, ...]
    adapter_form: None
    scores: tuple[Score, ...]
    status: str

    @property
    def full_name(self) -> str:
        """The model's name as its maker publishes it, where ``name`` is the short one."""
        return self.original.hub.rsplit("/", 1)[-1]

    @property
    def by_its_maker(self) -> bool:
        """Whether the model's own maker published this file, as the row itself says."""
        return self.file.by_maker

    @property
    def newest_score(self) -> Score:
        """The latest score. Scores stand oldest first."""
        return self.scores[-1]

    @property
    def product_score(self) -> Score | None:
        """The latest score made through the product's own path, or ``None``."""
        for score in reversed(self.scores):
            if score.product_path:
                return score
        return None

    def as_dict(self) -> dict[str, Any]:
        """The row as the JSON object it was read from, in new plain values.

        This is what the answering process and the prompt builder are handed:
        they take a row as a mapping and do not import this module. Every class
        here has the fields of its JSON object and no other, under the same names.
        """
        plain: dict[str, Any] = json.loads(json.dumps(dataclasses.asdict(self)))
        return plain


@dataclass(frozen=True)
class Readers:
    """The whole list. Every object of this class has been through :func:`parse`."""

    benchmark: str
    binding: str
    """The engine's package, by the name an installer knows it."""
    engine_licence: str
    """The licence of that package, as its own metadata states it."""
    versions: tuple[EngineVersion, ...]
    """The measured versions of the engine. The first is the one a new install gets."""
    withdrawn: Mapping[str, str]
    """Versions with a known flaw, each with one sentence that says why."""
    budget_gb: Mapping[int, int]
    """What a reader and the search model may take together, by the tier of :func:`tier`."""
    rows: tuple[Row, ...]

    @property
    def current(self) -> EngineVersion | None:
        """The engine version a new install gets, or ``None`` when no version is listed."""
        return self.versions[0] if self.versions else None

    def engine(self, version: str | None) -> EngineVersion | None:
        """The listed engine version with this number, or ``None``."""
        for known in self.versions:
            if known.version == version:
                return known
        return None

    def engine_files(self, key: str | None) -> Mapping[str, Mapping[str, str]]:
        """For each measured version, the files of it that run on one platform.

        By version, then by path, each file's SHA-256: what the answering
        process is handed, so that it can hold the engine it finds installed
        against the list before it imports any of it. A version without a
        ready file for the platform key is left out.
        """
        files: dict[str, Mapping[str, str]] = {}
        for known in self.versions:
            ready = known.file(key)
            if ready is not None:
                files[known.version] = ready.runs
        return MappingProxyType(files)


# ---------------------------------------------------------------------------
# Strict reading
# ---------------------------------------------------------------------------


def _fail(message: str) -> NoReturn:
    raise ReadersError(message)


def _quote(value: Any) -> str:
    text = str(value)
    shown = "".join(ch if ch.isprintable() else "\N{REPLACEMENT CHARACTER}" for ch in text[:40])
    return f'"{shown}{"..." if len(text) > 40 else ""}"'


def _show(value: Any) -> str:
    """What a wrong value was, in a few words. Never long, never unprintable."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value) if len(repr(value)) <= 24 else "a number of that size"
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, Mapping):
        return "an object"
    if isinstance(value, (list, tuple)):
        return "a list"
    return f"a value of type {type(value).__name__}"


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail(f"{path} must be an object, not {_show(value)}")
    for key in value:
        if not isinstance(key, str):
            _fail(f"{path} has a key that is not text")
    return dict(value)


def _keys(kind: type) -> tuple[str, ...]:
    """The keys of the JSON object a class is read from: its fields, and no other."""
    return tuple(field.name for field in dataclasses.fields(kind))


def _object(value: Any, path: str, keys: tuple[str, ...]) -> dict[str, Any]:
    """``value`` as an object with exactly ``keys``."""
    items = _mapping(value, path)
    for key in items:
        if key not in keys:
            _fail(f"{path} has an unknown key {_quote(key)}")
    for key in keys:
        if key not in items:
            _fail(f'{path} is missing the key "{key}"')
    return items


def _list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        _fail(f"{path} must be a list, not {_show(value)}")
    return value


def _whole(value: Any, path: str, low: int, high: int = MAX_SAFE_INTEGER) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(f"{path} must be a whole number, not {_show(value)}")
    if not low <= value <= high:
        _fail(f"{path} must be from {low:,} to {high:,}, not {_show(value)}")
    return value


def _memory_bytes(value: Any, path: str) -> int:
    """A count of bytes of memory: a whole number, more than 0 and at most 1,024 GB."""
    return _whole(value, path, 1, _MOST_BYTES)


def _flag(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail(f"{path} must be true or false, not {_show(value)}")
    return value


def _text(value: Any, path: str) -> str:
    """Text that is not empty. Token texts and prompt texts are taken as they are."""
    if not isinstance(value, str):
        _fail(f"{path} must be text, not {_show(value)}")
    if not value:
        _fail(f"{path} must not be empty")
    return value


def _line(value: Any, path: str) -> str:
    """One printable line, as everything is that may be printed from the list."""
    text = _text(value, path)
    if not text.isprintable() or text != text.strip():
        _fail(f"{path} must be one line of plain text, not {_quote(text)}")
    return text


def _formed(value: Any, path: str, pattern: re.Pattern[str], what: str) -> str:
    text = _text(value, path)
    if pattern.fullmatch(text) is None:
        _fail(f"{path} must be {what}, not {_quote(text)}")
    return text


def _one_of(value: Any, path: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        listed = ", ".join(f'"{choice}"' for choice in choices)
        _fail(f"{path} must be one of {listed}, not {_show(value)}")
    return value


def _hex(value: Any, path: str, length: int) -> str:
    text = _text(value, path)
    if len(text) != length or any(ch not in _HEX for ch in text):
        _fail(f"{path} must be {length} lower-case hexadecimal characters, not {_quote(text)}")
    return text


def _hashes(value: Any, path: str) -> Mapping[str, str]:
    """A map from a path inside a ready file to that file's SHA-256, in the order of the paths."""
    items = _mapping(value, path)
    if not items:
        _fail(f"{path} must name at least one file")
    for name, digest in items.items():
        if _INSIDE.fullmatch(name) is None:
            _fail(f"{path} has a key that is not a path inside the ready file: {_quote(name)}")
        _hex(digest, f"{path}[{_quote(name)}]", 64)
    return MappingProxyType(dict(sorted(items.items())))


def _engine_file(value: Any, path: str) -> EngineFile:
    items = _object(value, path, _keys(EngineFile))
    url = _text(items["url"], f"{path}.url")
    found = _URL.fullmatch(url)
    if found is None or found.group(1) not in ENGINE_HOSTS:
        hosts = " or ".join(ENGINE_HOSTS)
        _fail(f"{path}.url must be the https address of a .whl file on {hosts}, not {_quote(url)}")
    python_files = _hashes(items["python_files"], f"{path}.python_files")
    libraries = _hashes(items["libraries"], f"{path}.libraries")
    for name in python_files:
        if name in libraries:
            _fail(f"{path} names {_quote(name)} as a Python file and as a library")
    return EngineFile(
        url=url,
        bytes=_whole(items["bytes"], f"{path}.bytes", 1),
        sha256=_hex(items["sha256"], f"{path}.sha256", 64),
        python_files=python_files,
        libraries=libraries,
    )


def _engine_version(value: Any, path: str) -> EngineVersion:
    items = _object(value, path, _keys(EngineVersion))
    line = _line(items["gpu_layers_line"], f"{path}.gpu_layers_line")
    if line.count("%d") != 2 or line.count("%") != 2:
        _fail(f"{path}.gpu_layers_line must hold %d twice and no other %, not {_quote(line)}")
    files: dict[str, EngineFile] = {}
    for key, entry in _mapping(items["files"], f"{path}.files").items():
        if key not in PLATFORM_KEYS:
            _fail(f"{path}.files has an unknown platform {_quote(key)}")
        files[key] = _engine_file(entry, f"{path}.files.{key}")
    if not files:
        _fail(f"{path}.files must name at least one platform")
    return EngineVersion(
        version=_formed(items["version"], f"{path}.version", _VERSION, "a version number"),
        gpu_layers_line=line,
        files=MappingProxyType(files),
    )


def _licence(value: Any, path: str) -> str:
    licence = _text(value, path)
    if licence not in ALLOWED_LICENCES:
        allowed = " and ".join(ALLOWED_LICENCES)
        _fail(f"{path} must be on the allowed list ({allowed}), not {_quote(licence)}")
    return licence


def _engine(value: Any) -> tuple[str, str, tuple[EngineVersion, ...], Mapping[str, str]]:
    items = _object(value, "engine", ("binding", "licence", "versions", "withdrawn"))
    binding = _formed(items["binding"], "engine.binding", _PACKAGE, "a package's name")
    licence = _licence(items["licence"], "engine.licence")
    versions: list[EngineVersion] = []
    for at, entry in enumerate(_list(items["versions"], "engine.versions")):
        version = _engine_version(entry, f"engine.versions[{at}]")
        if any(version.version == earlier.version for earlier in versions):
            _fail(f"engine.versions names {version.version} twice")
        versions.append(version)
    withdrawn: dict[str, str] = {}
    for at, entry in enumerate(_list(items["withdrawn"], "engine.withdrawn")):
        path = f"engine.withdrawn[{at}]"
        fields = _object(entry, path, ("version", "why"))
        number = _formed(fields["version"], f"{path}.version", _VERSION, "a version number")
        if number in withdrawn:
            _fail(f"engine.withdrawn names {number} twice")
        if any(number == version.version for version in versions):
            _fail(f"engine: {number} is listed as measured and as withdrawn")
        withdrawn[number] = _line(fields["why"], f"{path}.why")
    return binding, licence, tuple(versions), MappingProxyType(withdrawn)


def _budget(value: Any) -> Mapping[int, int]:
    keys = tuple(str(size) for size, _ in TIERS)
    items = _object(value, "budget_gb", keys)
    return MappingProxyType(
        {size: _whole(items[str(size)], f"budget_gb.{size}", 1, size) for size, _ in TIERS}
    )


def _pairs(value: Any, path: str) -> tuple[tuple[int, str], ...]:
    pairs: list[tuple[int, str]] = []
    for at, entry in enumerate(_list(value, path)):
        if not isinstance(entry, list) or len(entry) != 2:
            _fail(f"{path}[{at}] must be a token's id and its text")
        ident = _whole(entry[0], f"{path}[{at}][0]", 0, _MOST_TOKEN)
        pairs.append((ident, _text(entry[1], f"{path}[{at}][1]")))
    return tuple(pairs)


def _tokens(value: Any, path: str) -> Tokens:
    items = _object(value, path, _keys(Tokens))
    tokens = Tokens(
        markers=_pairs(items["markers"], f"{path}.markers"),
        text=_pairs(items["text"], f"{path}.text"),
    )
    ids: set[int] = set()
    texts: set[str] = set()
    for ident, text in (*tokens.markers, *tokens.text):
        if ident in ids:
            _fail(f"{path} names the token {ident} twice")
        if text in texts:
            _fail(f"{path} names two tokens with the text {_quote(text)}")
        ids.add(ident)
        texts.add(text)
    return tokens


def _prompt(value: Any, path: str, markers: frozenset[str]) -> Prompt:
    items = _object(value, path, _keys(Prompt))
    label = _line(items["passage_label"], f"{path}.passage_label")
    if label.count("{letter}") != 1:
        _fail(f"{path}.passage_label must hold {{letter}} once, not {_quote(label)}")
    if _list(items["worked_examples"], f"{path}.worked_examples"):
        _fail(f"{path}.worked_examples must be empty: no reader is given worked examples yet")
    layout: list[tuple[str, str]] = []
    for at, piece in enumerate(_list(items["layout"], f"{path}.layout")):
        where = f"{path}.layout[{at}]"
        if not isinstance(piece, list) or len(piece) != 2:
            _fail(f"{where} must be a kind of piece and its value")
        kind = _one_of(piece[0], f"{where}[0]", ("marker", "text", "slot"))
        content = _text(piece[1], f"{where}[1]")
        if kind == "marker" and content not in markers:
            _fail(f"{where} names a marker that tokens.markers does not hold: {_quote(content)}")
        if kind == "slot" and content not in SLOTS:
            _fail(f"{where} names a slot that does not exist: {_quote(content)}")
        layout.append((kind, content))
    for slot in SLOTS:
        count = layout.count(("slot", slot))
        if count > 1 or (slot == "user" and count != 1):
            _fail(f'{path}.layout must hold the slot "{slot}" once')
    ends = tuple(
        _text(end, f"{path}.ends[{at}]")
        for at, end in enumerate(_list(items["ends"], f"{path}.ends"))
    )
    if not ends:
        _fail(f"{path}.ends must name at least one marker")
    for end in ends:
        if end not in markers:
            _fail(f"{path}.ends names a marker that tokens.markers does not hold: {_quote(end)}")
    thinking = _object(items["thinking"], f"{path}.thinking", _keys(Thinking))
    return Prompt(
        id=_line(items["id"], f"{path}.id"),
        system=_text(items["system"], f"{path}.system"),
        user_form=_line(items["user_form"], f"{path}.user_form"),
        passage_label=label,
        worked_examples=(),
        passages=_whole(items["passages"], f"{path}.passages", 1, 8),
        layout=tuple(layout),
        ends=ends,
        thinking=Thinking(_one_of(thinking["kind"], f"{path}.thinking.kind", THINKING_KINDS)),
    )


def _decoding(value: Any, path: str) -> Decoding:
    items = _object(value, path, _keys(Decoding))
    # The answering process always takes the likeliest token; a row that asked for
    # anything else would describe a run that is not the one it gets.
    temperature = _whole(items["temperature"], f"{path}.temperature", 0, 0)
    penalty = items["repeat_penalty"]
    if isinstance(penalty, bool) or not isinstance(penalty, (int, float)) or not 1 <= penalty <= 2:
        _fail(f"{path}.repeat_penalty must be a number from 1 to 2, not {_show(penalty)}")
    context = _whole(items["context_tokens"], f"{path}.context_tokens", 256, 1_048_576)
    return Decoding(
        temperature=temperature,
        max_new_tokens=_whole(items["max_new_tokens"], f"{path}.max_new_tokens", 1, context - 1),
        repeat_penalty=penalty,
        context_tokens=context,
    )


def _counts(items: Mapping[str, Any], path: str, keys: tuple[str, ...], total: int) -> list[int]:
    counts = [_whole(items[key], f"{path}.{key}", 0, total) for key in keys]
    if sum(counts) != total:
        names = ", ".join(keys)
        _fail(f"{path}: {names} must count to {total}, not {sum(counts)}")
    return counts


def _score(value: Any, path: str) -> Score:
    items = _object(value, path, _keys(Score))
    date = _formed(items["date"], f"{path}.date", _DATE, "a date as YYYY-MM-DD")
    try:
        datetime.date.fromisoformat(date)
    except ValueError:
        _fail(f"{path}.date is not a day of the calendar: {_quote(date)}")
    rule_path = f"{path}.by_rule"
    rule = _object(items["by_rule"], rule_path, _keys(ByRule))
    right, declined, left_open = _counts(rule, rule_path, ("right", "declined", "open"), ANSWERABLE)
    absent_declined, absent_open = _counts(
        rule, rule_path, ("absent_declined", "absent_open"), ABSENT
    )
    marked: list[Marking] = []
    for at, entry in enumerate(_list(items["marked"], f"{path}.marked")):
        where = f"{path}.marked[{at}]"
        fields = _object(entry, where, _keys(Marking))
        counted = _counts(fields, where, ("right", "wrong", "declined"), ANSWERABLE)
        absent = _counts(fields, where, ("absent_declined", "invented"), ABSENT)
        marked.append(
            Marking(
                by=_line(fields["by"], f"{where}.by"),
                right=counted[0],
                wrong=counted[1],
                declined=counted[2],
                absent_declined=absent[0],
                invented=absent[1],
                polish_right_of_24=_whole(
                    fields["polish_right_of_24"], f"{where}.polish_right_of_24", 0, 24
                ),
            )
        )
    return Score(
        date=date,
        engine=_formed(items["engine"], f"{path}.engine", _VERSION, "a version number"),
        path=_line(items["path"], f"{path}.path"),
        search=_line(items["search"], f"{path}.search"),
        by_rule=ByRule(right, declined, left_open, absent_declined, absent_open),
        marked=tuple(marked),
        independently_checked=_flag(
            items["independently_checked"], f"{path}.independently_checked"
        ),
        product_path=_flag(items["product_path"], f"{path}.product_path"),
    )


def _memory(value: Any, path: str) -> Memory:
    items = _object(value, path, _keys(Memory))
    on_a_mac = items["on_a_mac_bytes"]
    return Memory(
        peak_bytes=_memory_bytes(items["peak_bytes"], f"{path}.peak_bytes"),
        measured_on=_line(items["measured_on"], f"{path}.measured_on"),
        on_a_mac_bytes=(
            None if on_a_mac is None else _memory_bytes(on_a_mac, f"{path}.on_a_mac_bytes")
        ),
    )


def _revision(value: Any, path: str) -> str:
    text = _text(value, path)
    if len(text) != 40 or any(ch not in _HEX for ch in text):
        _fail(f"{path} must be a full revision of 40 hexadecimal characters, not {_quote(text)}")
    return text


def _hub(value: Any, path: str) -> str:
    return _formed(value, path, _HUB, "a hub name of the form owner/name")


def _languages(value: Any, path: str) -> tuple[str, ...]:
    """At least one code of :data:`LANGUAGES`, none twice, in the row's own order."""
    codes = tuple(
        _one_of(code, f"{path}[{at}]", LANGUAGES) for at, code in enumerate(_list(value, path))
    )
    if not codes:
        _fail(f"{path} must name at least one language")
    if len(set(codes)) != len(codes):
        _fail(f"{path} must name each language once")
    return codes


def _row(value: Any, path: str) -> Row:
    items = _object(value, path, _keys(Row))
    licence = _licence(items["licence"], f"{path}.licence")
    original = _object(items["original"], f"{path}.original", _keys(Original))
    file = _object(items["file"], f"{path}.file", _keys(ModelFile))
    tokens = _tokens(items["tokens"], f"{path}.tokens")
    markers = frozenset(text for _, text in tokens.markers)
    if items["adapter_form"] is not None:
        _fail(f"{path}.adapter_form must be null: no adapter form has been compared yet")
    scores = tuple(
        _score(entry, f"{path}.scores[{at}]")
        for at, entry in enumerate(_list(items["scores"], f"{path}.scores"))
    )
    if not scores:
        _fail(f"{path}.scores must hold at least one score: a model is listed by being measured")
    if [score.date for score in scores] != sorted(score.date for score in scores):
        _fail(f"{path}.scores must stand oldest first")
    status = _one_of(items["status"], f"{path}.status", STATUSES)
    if status == STATUS_ANSWERS:
        made = [score for score in scores if score.product_path]
        if not made:
            _fail(f'{path}.status is "{status}", and no score has product_path true')
        if not made[-1].marked:
            _fail(f'{path}.status is "{status}", and its latest such score is not marked')
    return Row(
        id=_formed(items["id"], f"{path}.id", _ID, "lower-case letters, digits, dots and hyphens"),
        role=_one_of(items["role"], f"{path}.role", ROLES),
        languages=_languages(items["languages"], f"{path}.languages"),
        name=_line(items["name"], f"{path}.name"),
        maker=_line(items["maker"], f"{path}.maker"),
        licence=licence,
        parameters=_whole(items["parameters"], f"{path}.parameters", 1),
        original=Original(
            hub=_hub(original["hub"], f"{path}.original.hub"),
            revision=_revision(original["revision"], f"{path}.original.revision"),
        ),
        file=ModelFile(
            hub=_hub(file["hub"], f"{path}.file.hub"),
            revision=_revision(file["revision"], f"{path}.file.revision"),
            name=_formed(file["name"], f"{path}.file.name", _FILE_NAME, "the name of a .gguf file"),
            bytes=_whole(file["bytes"], f"{path}.file.bytes", 1),
            sha256=_hex(file["sha256"], f"{path}.file.sha256", 64),
            bits=_whole(file["bits"], f"{path}.file.bits", 1, 64),
            made_by=_line(file["made_by"], f"{path}.file.made_by"),
            maker=_line(file["maker"], f"{path}.file.maker"),
            by_maker=_flag(file["by_maker"], f"{path}.file.by_maker"),
        ),
        memory=_memory(items["memory"], f"{path}.memory"),
        tokens=tokens,
        prompt=_prompt(items["prompt"], f"{path}.prompt", markers),
        decoding=_decoding(items["decoding"], f"{path}.decoding"),
        refuse_if_output_has=tuple(
            _text(text, f"{path}.refuse_if_output_has[{at}]")
            for at, text in enumerate(
                _list(items["refuse_if_output_has"], f"{path}.refuse_if_output_has")
            )
        ),
        adapter_form=None,
        scores=scores,
        status=status,
    )


def parse(obj: object) -> Readers:
    """A list from its JSON value, or :class:`ReadersError` with the place that is wrong.

    Refused: a missing key or an unknown one at any level; a hash that is not 64
    lower-case hexadecimal characters; a revision that is not 40; a licence that
    is not allowed; a row without a score; a marker of a layout or of ``ends``
    that the row's ``tokens.markers`` does not hold; a status that lets a row
    answer without a marked score from the product's own path; two rows with one
    id, or with one file name for different bytes.
    """
    items = _object(obj, "the list", ("format", "benchmark", "engine", "budget_gb", "rows"))
    form = items["format"]
    if isinstance(form, bool) or not isinstance(form, int) or form != FORMAT:
        _fail(f"format must be {FORMAT}, not {_show(form)}")
    binding, engine_licence, versions, withdrawn = _engine(items["engine"])
    rows: list[Row] = []
    for at, entry in enumerate(_list(items["rows"], "rows")):
        row = _row(entry, f"rows[{at}]")
        for earlier in rows:
            if earlier.id == row.id:
                _fail(f"rows: two rows have the id {_quote(row.id)}")
            same_file = (earlier.file.bytes, earlier.file.sha256) == (
                row.file.bytes,
                row.file.sha256,
            )
            # The models folder is flat, and a Mac does not tell two spellings of a name apart.
            if earlier.file.name.casefold() == row.file.name.casefold() and not same_file:
                _fail(f"rows: two different files are named {_quote(row.file.name)}")
        rows.append(row)
    return Readers(
        benchmark=_line(items["benchmark"], "benchmark"),
        binding=binding,
        engine_licence=engine_licence,
        versions=versions,
        withdrawn=withdrawn,
        budget_gb=_budget(items["budget_gb"]),
        rows=tuple(rows),
    )


@functools.lru_cache(maxsize=1)
def load() -> Readers:
    """The list this package ships. It takes no argument on purpose."""
    try:
        value = strict_json_loads(DATA_FILE.read_bytes())
    except ValueError as error:
        raise ReadersError(f"the list of measured models is not valid JSON: {error}") from None
    return parse(value)


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------


def platform_key(sys_platform: str | None = None, machine: str | None = None) -> str | None:
    """The key of this platform's ready file in an engine version, or ``None``.

    ``darwin`` on ``arm64`` is ``macosx_11_0_arm64``; ``linux`` on ``x86_64`` is
    ``manylinux_x86_64`` and on ``aarch64`` (which some systems call ``arm64``)
    ``manylinux_aarch64``. Everything else has no ready file and no key: a Mac
    with an Intel processor, a Python that runs translated on a newer Mac,
    Windows. Answers are not offered there.

    Both arguments default to what the running Python says of itself.
    """
    system = sys.platform if sys_platform is None else sys_platform
    chip = (platform.machine() if machine is None else machine).lower()
    if system == "darwin":
        return "macosx_11_0_arm64" if chip == "arm64" else None
    if system == "linux":
        if chip == "x86_64":
            return "manylinux_x86_64"
        if chip in ("aarch64", "arm64"):
            return "manylinux_aarch64"
    return None


def engine_state(readers: Readers, version: str | None) -> str:
    """What the list says of an installed engine version: one of :data:`ENGINE_STATES`.

    ``"none"`` when no engine is installed (``version`` is ``None``), ``"withdrawn"``
    for a version with a known flaw, ``"ok"`` for a measured one and
    ``"not_measured"`` for any other.
    """
    if version is None:
        return "none"
    if version in readers.withdrawn:
        return "withdrawn"
    return "ok" if readers.engine(version) is not None else "not_measured"


# ---------------------------------------------------------------------------
# Which row answers on this computer
# ---------------------------------------------------------------------------


def physical_memory() -> int:
    """This computer's physical memory in bytes, or 0 where the system does not say."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return 0
    return pages * size if pages > 0 and size > 0 else 0


def tier(memory_bytes: int) -> int | None:
    """The size of computer this much memory counts as: 32, 16, 8, or ``None`` for less."""
    for size, least_gb in TIERS:
        if memory_bytes >= least_gb * GIB:
            return size
    return None


def _thousandths(gigabytes: float) -> int:
    # Whole numbers, so that a budget of 3 less 0.6 is exactly 2.4 and not a hair more or less.
    return round(gigabytes * 1000)


def fits(
    row: Row,
    memory_bytes: int,
    budget_gb: Mapping[int, int],
    gpu_limit_bytes: int | None = None,
) -> bool:
    """Whether a row's memory is inside what a computer of this size may give it.

    The row's figure (``memory.peak_bytes``), with :data:`SEARCH_MODEL_GB`
    beside it, has to be inside the budget of the computer's tier. When the
    limit the system gives the graphics processor is known, the row also stays
    :data:`GPU_HEADROOM_GB` under it; ``None`` means the limit is not known,
    and only the budget counts. A computer that does not say how much memory
    it has (``memory_bytes`` 0) has no tier, and nothing fits it.
    """
    size = tier(memory_bytes)
    if size is None or size not in budget_gb:
        return False
    # Everything in thousandths of a byte, so that the comparison is one of whole numbers.
    needs = row.memory.peak_bytes * 1000
    if needs + _thousandths(SEARCH_MODEL_GB) * GIB > budget_gb[size] * GIB * 1000:
        return False
    if gpu_limit_bytes is None:
        return True
    return needs + _thousandths(GPU_HEADROOM_GB) * GIB <= gpu_limit_bytes * 1000


def _markings(row: Row) -> tuple[Marking, ...]:
    score = row.product_score
    return score.marked if score is not None else ()


def can_be_named(row: Row) -> bool:
    """Whether a row can be asked for by its id from a terminal (``--reader ID``).

    It is a reader, its licence is an allowed one, and it was not refused. Its
    run through the product's own path need not be made or marked yet: that is
    the road by which such a run is made at all. The app itself answers only
    with a row of :func:`may_answer`.
    """
    return row.role == "reader" and row.licence in ALLOWED_LICENCES and row.status != "refused"


def may_answer(row: Row) -> bool:
    """Whether a row may answer in the app, and so be a default.

    It is a reader, its licence is an allowed one, and its status says that it
    was measured through the product's own path, with that score marked. A row
    that may not answer is never chosen for a computer; from a terminal it can
    still be named when :func:`can_be_named` says so.
    """
    return can_be_named(row) and row.status == STATUS_ANSWERS and bool(_markings(row))


def _right(row: Row) -> int:
    return min(marking.right for marking in _markings(row))


def _wrong_or_invented(row: Row) -> int:
    return max(marking.wrong + marking.invented for marking in _markings(row))


def default_among(rows: Sequence[Row]) -> Row | None:
    """The row that is the default among ``rows``, or ``None`` when none of them may answer.

    Rows that may not answer are left out. Of the others, every row whose right
    answers are more than three below the best is dropped. Of the rest the one
    with the fewest wrong plus invented answers is taken; if others are within
    two of it, the file its maker published comes first (the row's
    ``file.by_maker``), then the smaller file, then the order of the list.

    The counts are those of the markings of the latest score made through the
    product's path. Where two markings differ, the smallest count of right
    answers and the largest of wrong plus invented are used.
    """
    able = [row for row in rows if may_answer(row)]
    if not able:
        return None
    best = max(_right(row) for row in able)
    near = [row for row in able if _right(row) >= best - 3]
    fewest = min(_wrong_or_invented(row) for row in near)
    close = [row for row in near if _wrong_or_invented(row) <= fewest + 2]
    return min(close, key=lambda row: (not row.by_its_maker, row.file.bytes))


def default_for(rows: Sequence[Row], language: str) -> Row | None:
    """The row that answers questions in ``language`` among ``rows``, or ``None``.

    A row offered for that language only (its ``languages`` is that one code)
    comes first, where one of ``rows`` may answer: the rule of
    :func:`default_among` decides among those alone. Otherwise that rule decides
    among all of ``rows`` (decision R1). Whoever calls hands in the rows that
    fit the computer and, where it matters, whose file is present.
    """
    alone = default_among([row for row in rows if row.languages == (language,)])
    return alone if alone is not None else default_among(rows)


def fitting(
    memory_bytes: int,
    gpu_limit_bytes: int | None = None,
    *,
    without: Collection[str] = (),
    readers: Readers | None = None,
    language: str | None = None,
) -> tuple[Row, ...]:
    """The rows that may answer on a computer with this much memory, in the list's order.

    ``without`` names rows, by id, that are left out although their figures
    fit: a check on this computer measured more than its budget for them.
    ``language``, a code of :data:`LANGUAGES`, keeps only the rows offered for
    questions in it; ``None`` keeps every row. ``readers`` is the shipped list
    unless a test hands in another.
    """
    listed = load() if readers is None else readers
    return tuple(
        row
        for row in listed.rows
        if row.id not in without
        and (language is None or language in row.languages)
        and may_answer(row)
        and fits(row, memory_bytes, listed.budget_gb, gpu_limit_bytes)
    )


def choose(
    memory_bytes: int,
    gpu_limit_bytes: int | None = None,
    *,
    reader: str | None = None,
    without: Collection[str] = (),
    readers: Readers | None = None,
    language: str | None = None,
) -> Row | None:
    """The row that answers on a computer with this much memory, or ``None`` when none fits.

    Without ``reader`` it is the default among the rows of :func:`fitting`:
    only rows whose run through the product's own path is marked. That is what
    the app calls. With ``language`` the rule of :func:`default_for` decides
    among the rows offered for that language, each with its own figure of
    memory: a row offered for that language alone first, then the rule of
    :func:`default_among`. So a computer can have one row for English and
    another for Polish, or one row for both.

    With ``reader``, a row's id as it is given to ``--reader`` in a terminal,
    it is that row when it :func:`can_be_named` and fits this computer, and
    ``None`` otherwise. Such a row need not have a product-path score: whoever
    calls looks at :func:`may_answer` and says so. Where the computer did not
    say how much memory it has (``memory_bytes`` 0) nothing can be held
    against a budget, and a named row is taken as it is.
    """
    if reader is None:
        able = fitting(
            memory_bytes, gpu_limit_bytes, without=without, readers=readers, language=language
        )
        return default_among(able) if language is None else default_for(able, language)
    listed = load() if readers is None else readers
    row = row_by_id(reader, readers=listed)
    if row is None or row.id in without or not can_be_named(row):
        return None
    if language is not None and language not in row.languages:
        return None
    if memory_bytes > 0 and not fits(row, memory_bytes, listed.budget_gb, gpu_limit_bytes):
        return None
    return row


def row_by_id(row_id: str, *, readers: Readers | None = None) -> Row | None:
    """The row with this id, whatever its status and whether or not it fits, or ``None``."""
    listed = load() if readers is None else readers
    for row in listed.rows:
        if row.id == row_id:
            return row
    return None


def address(row: Row) -> str:
    """Where a row's file is fetched from: one revision, so that it always means the same bytes."""
    return f"https://{DOWNLOAD_HOSTS[0]}/{row.file.hub}/resolve/{row.file.revision}/{row.file.name}"
