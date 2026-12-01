"""The list of measured models: its strict reading, the engine's files, and which row answers.

The made-up lists below are the shipped one with its rows replaced, so that a
test of the rule that picks a default never depends on which models are listed.
"""

from __future__ import annotations

import ast
import collections
import copy
import dataclasses
import hashlib
import inspect
import json
import platform
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import wdva.gate
from wdva.gate import benchrule, check, modelsetup, readers
from wdva.gate.errors import GateError
from wdva.gate.readers import GIB, Readers, ReadersError, Row

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

SHIPPED: dict[str, Any] = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
ANSWERS = Path(__file__).resolve().parent / "data" / "answers"
DEFAULT_ROW = "phi-4-mini-instruct.q4_k_m"
SECOND_ROW = "gemma-4-e4b-it.q4_0"
POLISH_ROW = "bielik-minitron-7b-v3.0-instruct.q4_k_m"
"""The row for a computer with 32 GB or more: its maker's own 4-bit file (decision L1)."""
THIS_MACHINE = 16_868_675_584
"""The memory of the machine the stage was built on, as the system reports it: "16 GB"."""


def shipped() -> dict[str, Any]:
    return copy.deepcopy(SHIPPED)


def product_score(right: int, wrong: int, invented: int, by: str = "a marking") -> dict[str, Any]:
    return {
        "date": "2026-12-01",
        "engine": "0.3.38",
        "path": "the product's own child and prompt builder; a Linux CPU",
        "search": "whole words, 3 passages",
        "by_rule": {
            "right": right,
            "declined": 0,
            "open": 72 - right,
            "absent_declined": 18 - invented,
            "absent_open": invented,
        },
        "marked": [marking(right, wrong, invented, by)],
        "independently_checked": False,
        "product_path": True,
    }


def marking(right: int, wrong: int, invented: int, by: str = "a marking") -> dict[str, Any]:
    return {
        "by": by,
        "right": right,
        "wrong": wrong,
        "declined": 72 - right - wrong,
        "absent_declined": 18 - invented,
        "invented": invented,
        "polish_right_of_24": 0,
    }


def gb(count: float) -> int:
    """So many GB of memory in whole bytes, a fraction of a byte left off."""
    return round(count * 1000) * GIB // 1000


def made_up_row(
    ident: str,
    *,
    needs_gb: float = 4.6,
    right: int = 48,
    wrong: int = 12,
    invented: int = 2,
    by_maker: bool = False,
    size: int = 1000,
    status: str = "product-path",
) -> dict[str, Any]:
    row = copy.deepcopy(SHIPPED["rows"][0])
    row["id"] = ident
    row["file"]["name"] = f"{ident}.gguf"
    row["file"]["sha256"] = hashlib.sha256(ident.encode()).hexdigest()
    row["file"]["bytes"] = size
    row["file"]["maker"] = "somebody else"
    row["file"]["by_maker"] = by_maker
    row["memory"]["peak_bytes"] = gb(needs_gb)
    row["scores"] = [row["scores"][0], product_score(right, wrong, invented)]
    row["status"] = status
    return row


def made_up(*rows: dict[str, Any]) -> Readers:
    data = shipped()
    data["rows"] = list(rows)
    return readers.parse(data)


# -- strict reading -------------------------------------------------------------------------


def test_the_shipped_list_parses_and_every_row_has_every_field() -> None:
    listed = readers.load()
    assert listed == readers.parse(shipped())
    assert listed is readers.load()
    assert listed.rows
    assert [row.as_dict() for row in listed.rows] == SHIPPED["rows"]
    for row in listed.rows:
        assert len(row.file.sha256) == 64
        assert len(row.file.revision) == len(row.original.revision) == 40
        assert row.licence in readers.ALLOWED_LICENCES == ("MIT", "Apache-2.0")
        assert row.scores
        assert row.prompt.layout
        assert row.prompt.system
        markers = {text for _, text in row.tokens.markers}
        assert {text for kind, text in row.prompt.layout if kind == "marker"} <= markers
        assert set(row.prompt.ends) <= markers
        ids = [ident for ident, _ in (*row.tokens.markers, *row.tokens.text)]
        assert len(ids) == len(set(ids))
    assert dict(listed.budget_gb) == {32: 12, 16: 6, 8: 3}


def test_the_list_is_read_from_the_package_and_from_nowhere_else() -> None:
    package = Path(wdva.gate.__file__).resolve().parent
    assert package / "data" / "readers.json" == readers.DATA_FILE
    assert not inspect.signature(readers.load).parameters
    source = Path(readers.__file__).read_text(encoding="utf-8")
    assert source.count(".read_bytes(") == 1
    for word in ("open(", "read_text(", "environ", "getenv"):
        assert word not in source, word


def test_a_file_that_is_not_strict_json_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    twice = tmp_path / "readers.json"
    twice.write_text('{"format": 1, "format": 1}', encoding="utf-8")
    readers.load.cache_clear()
    try:
        monkeypatch.setattr(readers, "DATA_FILE", twice)
        with pytest.raises(ReadersError, match="not valid JSON"):
            readers.load()
    finally:
        monkeypatch.undo()
        readers.load.cache_clear()
    assert readers.load().rows


# Objects whose keys are names of files or of platforms, not fields.
MAPS = {"libraries", "python_files", "files"}


def objects_of(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    """The place of every object in a JSON value, the value itself included."""
    if isinstance(value, dict):
        yield path
        for key, item in value.items():
            yield from objects_of(item, (*path, key))
    elif isinstance(value, list):
        for at, item in enumerate(value):
            yield from objects_of(item, (*path, at))


def at_place(value: Any, path: tuple[Any, ...]) -> Any:
    for step in path:
        value = value[step]
    return value


def test_removing_or_adding_a_key_at_any_level_is_refused() -> None:
    tried = 0
    for place in objects_of(SHIPPED):
        fields = not place or place[-1] not in MAPS
        if fields:
            for key in at_place(SHIPPED, place):
                data = shipped()
                del at_place(data, place)[key]
                with pytest.raises(ReadersError, match="missing the key"):
                    readers.parse(data)
                tried += 1
        if fields or place[-1] == "files":
            data = shipped()
            at_place(data, place)["one_more"] = None
            with pytest.raises(ReadersError, match=r"unknown (key|platform)"):
                readers.parse(data)
            tried += 1
    assert tried > 100
    # A ready file's own maps take any path, and nothing that is not one.
    for name in ("libraries", "python_files"):
        data = shipped()
        data["engine"]["versions"][0]["files"]["manylinux_x86_64"][name]["one_more"] = None
        with pytest.raises(ReadersError, match=f"{name}.*one_more.* must be text"):
            readers.parse(data)


def row_of(data: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = data["rows"][0]
    return row


def engine_file_of(data: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = data["engine"]["versions"][0]["files"]["manylinux_x86_64"]
    return entry


def set_in(*path: Any, to: Any) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        at_place(data, path[:-1])[path[-1]] = to

    return change


def second_row(**changes: Any) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        row = copy.deepcopy(row_of(data))
        row["id"] = "another"
        row["file"]["name"] = "another.gguf"
        for key, value in changes.items():
            if key in row["file"]:
                row["file"][key] = value
            else:
                row[key] = value
        data["rows"].append(row)

    return change


def a_library(name: str, digest: str = "0" * 64) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        engine_file_of(data)["libraries"][name] = digest

    return change


def measured_only(data: dict[str, Any]) -> dict[str, Any]:
    """The first row as it stands before any run through the product's path is stored."""
    row = row_of(data)
    row["scores"] = [score for score in row["scores"] if not score["product_path"]]
    row["status"] = "measured"
    return row


def add_product_score(row: dict[str, Any], *, marked: bool = True) -> None:
    score = product_score(48, 12, 2)
    score["date"] = row["scores"][-1]["date"]
    if not marked:
        score["marked"] = []
    row["scores"].append(score)
    row["status"] = "product-path"


def status_without_a_product_score(data: dict[str, Any]) -> None:
    measured_only(data)["status"] = "product-path"


def product_path_without_marks(data: dict[str, Any]) -> None:
    add_product_score(measured_only(data), marked=False)


def withdrawn_and_measured(data: dict[str, Any]) -> None:
    data["engine"]["withdrawn"] = [{"version": "0.3.38", "why": "It has a flaw."}]


def version_twice(data: dict[str, Any]) -> None:
    data["engine"]["versions"].append(copy.deepcopy(data["engine"]["versions"][0]))


def scores_newest_first(data: dict[str, Any]) -> None:
    row_of(data)["scores"].insert(0, product_score(48, 12, 2))


def token_twice(data: dict[str, Any]) -> None:
    row_of(data)["tokens"]["text"].append(row_of(data)["tokens"]["markers"][0])


def no_user_slot(data: dict[str, Any]) -> None:
    layout = row_of(data)["prompt"]["layout"]
    layout.remove(["slot", "user"])


REFUSED: list[tuple[str, Callable[[dict[str, Any]], None], str]] = [
    ("a 63-character hash", set_in("rows", 0, "file", "sha256", to="a" * 63), "file.sha256"),
    ("a hash in capitals", set_in("rows", 0, "file", "sha256", to="A" * 64), "file.sha256"),
    ("a 39-character revision", set_in("rows", 0, "file", "revision", to="a" * 39), "revision"),
    ("a branch for a revision", set_in("rows", 0, "original", "revision", to="main"), "revision"),
    ("a licence off the list", set_in("rows", 0, "licence", to="Gemma"), "allowed list"),
    ("a row without a score", set_in("rows", 0, "scores", to=[]), "at least one score"),
    (
        "a layout marker that is no token of the row",
        set_in("rows", 0, "prompt", "layout", 0, to=["marker", "<|im_start|>"]),
        "tokens.markers does not hold",
    ),
    (
        "an end marker that is no token of the row",
        set_in("rows", 0, "prompt", "ends", to=["<|im_end|>"]),
        "tokens.markers does not hold",
    ),
    (
        "a slot that does not exist",
        set_in("rows", 0, "prompt", "layout", 1, to=["slot", "x"]),
        "slot",
    ),
    ("a layout without the question", no_user_slot, 'the slot "user"'),
    ("an unknown status", set_in("rows", 0, "status", to="listed"), "status must be one of"),
    ("an unknown role", set_in("rows", 0, "role", to="judge"), "role must be one of"),
    ("no language", set_in("rows", 0, "languages", to=[]), "at least one language"),
    ("an unknown language", set_in("rows", 0, "languages", to=["en", "de"]), "must be one of"),
    ("a language twice", set_in("rows", 0, "languages", to=["pl", "pl"]), "each language once"),
    ("languages that are no list", set_in("rows", 0, "languages", to="pl"), "must be a list"),
    (
        "the status that answers without a product-path score",
        status_without_a_product_score,
        "no score has product_path true",
    ),
    ("the status that answers without a marking", product_path_without_marks, "is not marked"),
    ("two rows with one id", second_row(id=DEFAULT_ROW), "two rows have the id"),
    (
        "two files with one name",
        second_row(name="PHI-4-mini-instruct-q4_k_m.gguf", sha256="b" * 64),
        "two different files are named",
    ),
    ("a file name with a folder", set_in("rows", 0, "file", "name", to="a/b.gguf"), "file.name"),
    (
        "a file that is no model file",
        set_in("rows", 0, "file", "name", to="check.json"),
        "file.name",
    ),
    ("another format", set_in("format", to=2), "format must be 1"),
    ("a format that is no number", set_in("format", to=True), "format must be 1"),
    ("a budget above the computer", set_in("budget_gb", "16", to=17), "budget_gb.16"),
    ("true for a size", set_in("rows", 0, "file", "bytes", to=True), "whole number"),
    (
        "an engine file on another host",
        set_in(
            "engine",
            "versions",
            0,
            "files",
            "manylinux_x86_64",
            "url",
            to="https://example.com/a/engine.whl",
        ),
        "on github.com",
    ),
    (
        "an engine file over plain http",
        set_in(
            "engine",
            "versions",
            0,
            "files",
            "manylinux_x86_64",
            "url",
            to="http://github.com/a/engine.whl",
        ),
        "https address",
    ),
    ("a library path that climbs out", a_library("../outside.so"), "not a path inside"),
    ("a library path from the root", a_library("/usr/lib/libc.so"), "not a path inside"),
    ("a library with a short hash", a_library("lib64/new.so", "0" * 63), "64 lower-case"),
    (
        "an engine version without a ready file",
        set_in("engine", "versions", 0, "files", to={}),
        "at least one platform",
    ),
    ("an engine version twice", version_twice, "names 0.3.38 twice"),
    (
        "a withdrawn version without its sentence",
        set_in("engine", "withdrawn", to=[{"version": "0.3.37"}]),
        'missing the key "why"',
    ),
    (
        "a withdrawn version with more than its sentence",
        set_in("engine", "withdrawn", to=[{"version": "0.3.37", "why": "A flaw.", "by": "x"}]),
        'unknown key "by"',
    ),
    ("a version both measured and withdrawn", withdrawn_and_measured, "measured and as withdrawn"),
    (
        "an engine line without its two numbers",
        set_in("engine", "versions", 0, "gpu_layers_line", to="offloaded layers to GPU"),
        "gpu_layers_line",
    ),
    (
        "worked examples",
        set_in("rows", 0, "prompt", "worked_examples", to=[["q", "a"]]),
        "worked_examples must be empty",
    ),
    ("an adapter form", set_in("rows", 0, "adapter_form", to="gguf"), "adapter_form must be null"),
    ("sampling", set_in("rows", 0, "decoding", "temperature", to=1), "temperature"),
    (
        "more new tokens than the context holds",
        set_in("rows", 0, "decoding", "max_new_tokens", to=4096),
        "max_new_tokens",
    ),
    (
        "rule counts that are not 72",
        set_in("rows", 0, "scores", 0, "by_rule", "right", to=49),
        "must count to 72",
    ),
    (
        "marks that are not 18",
        set_in("rows", 0, "scores", 0, "marked", 0, "invented", to=3),
        "must count to 18",
    ),
    ("scores with the newest first", scores_newest_first, "oldest first"),
    ("a date that is no day", set_in("rows", 0, "scores", 0, "date", to="2026-02-30"), "calendar"),
    ("a token named twice", token_twice, "twice"),
    (
        "memory that is not a count of bytes",
        set_in("rows", 0, "memory", "peak_bytes", to=4.19),
        "memory.peak_bytes must be a whole number",
    ),
    ("no memory at all", set_in("rows", 0, "memory", "peak_bytes", to=0), "memory.peak_bytes"),
    (
        "more memory than any computer has",
        set_in("rows", 0, "memory", "peak_bytes", to=1024 * GIB + 1),
        "memory.peak_bytes",
    ),
    (
        "a Mac's memory in GB",
        set_in("rows", 0, "memory", "on_a_mac_bytes", to=4.2),
        "memory.on_a_mac_bytes must be a whole number",
    ),
    (
        "a maker's file said in words",
        set_in("rows", 0, "file", "by_maker", to="unsloth"),
        "file.by_maker must be true or false",
    ),
    ("an engine licence off the list", set_in("engine", "licence", to="GPL-3.0"), "allowed list"),
    ("an engine licence that is no text", set_in("engine", "licence", to=None), "engine.licence"),
    (
        "a label without the letter",
        set_in("rows", 0, "prompt", "passage_label", to="Passage:"),
        "passage_label",
    ),
    (
        "a thinking mode that does not exist",
        set_in("rows", 0, "prompt", "thinking", "kind", to="off"),
        "thinking.kind",
    ),
    ("rows that are no list", set_in("rows", to={}), "rows must be a list"),
]


@pytest.mark.parametrize(
    ("change", "says"), [case[1:] for case in REFUSED], ids=[c[0] for c in REFUSED]
)
def test_what_the_reader_refuses(change: Callable[[dict[str, Any]], None], says: str) -> None:
    data = shipped()
    change(data)
    with pytest.raises(ReadersError) as caught:
        readers.parse(data)
    assert says in str(caught.value)
    assert isinstance(caught.value, GateError)
    assert isinstance(caught.value, ValueError)


def places_of(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    """The place of every value below the top of a JSON value."""
    children = value.items() if isinstance(value, dict) else enumerate(value)
    for key, item in children:
        yield (*path, key)
        if isinstance(item, (dict, list)):
            yield from places_of(item, (*path, key))


OF_ANOTHER_KIND: list[Any] = [
    None,
    True,
    0,
    -1,
    1.5,
    1e308,
    10**30,
    "",
    "x",
    " x",
    "x\n",
    [],
    [1],
    [[]],
    {},
    {"a": 1},
]


def test_a_wrong_value_anywhere_is_refused_as_such_or_read_whole() -> None:
    # Every value of the list in turn replaced by values of other kinds. Whatever the
    # reader lets through can be asked every question; nothing ends in another error.
    tried = 0
    for place in places_of(SHIPPED):
        for value in OF_ANOTHER_KIND:
            data = shipped()
            at_place(data, place[:-1])[place[-1]] = value
            tried += 1
            try:
                listed = readers.parse(data)
            except ReadersError:
                continue
            for gib in (8, 16, 32):
                readers.choose(gib * GIB, 20 * GIB, readers=listed)
            for row in listed.rows:
                readers.address(row)
                assert readers.parse({**data, "rows": [row.as_dict()]}).rows == (row,)
    assert tried > 4000


def test_what_is_read_cannot_be_changed() -> None:
    listed = readers.load()
    row = listed.rows[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        row.status = "product-path"  # type: ignore[misc]
    with pytest.raises(TypeError):
        listed.budget_gb[16] = 60  # type: ignore[index]
    with pytest.raises(TypeError):
        listed.versions[0].files["manylinux_x86_64"].runs["x"] = "y"  # type: ignore[index]
    plain = row.as_dict()
    plain["tokens"]["markers"].clear()
    plain["file"]["sha256"] = ""
    assert row.as_dict() == SHIPPED["rows"][0]


def test_nothing_in_the_code_names_a_model() -> None:
    source = Path(readers.__file__).read_text(encoding="utf-8").casefold()
    for row in SHIPPED["rows"]:
        names = [row["id"], row["name"], row["maker"], row["file"]["name"], row["file"]["maker"]]
        names += [*row["file"]["hub"].split("/"), *row["original"]["hub"].split("/")]
        for name in names:
            assert name.casefold() not in source, name


def test_the_module_needs_the_standard_library_and_two_modules_of_the_package() -> None:
    tree = ast.parse(Path(readers.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module or "")
    ours = {name for name in imported if name.split(".")[0] == "wdva"}
    assert ours == {"wdva._util", "wdva.gate.errors"}
    assert {name.split(".")[0] for name in imported - ours} <= {
        "__future__",
        "collections",
        "dataclasses",
        "datetime",
        "functools",
        "json",
        "math",
        "os",
        "pathlib",
        "platform",
        "re",
        "sys",
        "types",
        "typing",
    }


# -- the shipped row ------------------------------------------------------------------------


def test_the_default_row_names_its_tokens_and_its_file() -> None:
    row = readers.row_by_id(DEFAULT_ROW)
    assert row is not None
    assert row.role == "reader"
    ids = {text: ident for ident, text in row.tokens.markers}
    assert len(row.tokens.markers) == 14
    assert row.tokens.text == ()
    assert [ids[name] for name in ("<|system|>", "<|user|>", "<|assistant|>", "<|end|>")] == [
        200022,
        200021,
        200019,
        200020,
    ]
    assert ids["<|endoftext|>"] == 199999
    assert row.prompt.ends == ("<|end|>", "<|endoftext|>")
    assert row.prompt.thinking.kind == "none"
    assert row.prompt.passages == 3
    assert (row.decoding.temperature, row.decoding.max_new_tokens) == (0, 80)
    assert (row.decoding.repeat_penalty, row.decoding.context_tokens) == (1.0, 4096)
    # The names that are printed: the short one, the maker's own, and who made the file.
    assert (row.name, row.full_name) == ("Phi-4-mini", "Phi-4-mini-instruct")
    assert (row.maker, row.licence) == ("Microsoft", "MIT")
    assert row.file.maker == "unsloth"
    assert row.file.maker in row.file.made_by
    assert row.file.by_maker is False
    assert not row.by_its_maker
    assert readers.row_by_id("no-such-row") is None


def test_the_second_row_names_its_tokens_and_its_file() -> None:
    """Decision L1: the row for 32 GB or more, as it was proved on its file."""
    assert [row.id for row in readers.load().rows] == [DEFAULT_ROW, SECOND_ROW, POLISH_ROW]
    row, default = readers.row_by_id(SECOND_ROW), readers.row_by_id(DEFAULT_ROW)
    assert row is not None
    assert default is not None
    assert row.role == "reader"
    ids = {text: ident for ident, text in row.tokens.markers}
    # The file has 17 control tokens and 7 user-defined ones, none unknown. Every one of
    # them is a marker of the model's template and none an ordinary word, so none is text.
    assert len(row.tokens.markers) == 24
    assert row.tokens.text == ()
    # The seven user-defined ones are those the engine finds in plain text whatever it is
    # told (decision D3); as markers they are cut out of a passage, as text they would not be.
    assert {
        name: ids[name] for name in ids if 48 <= ids[name] <= 52 or ids[name] in (100, 101)
    } == {
        "<|tool_call>": 48,
        "<tool_call|>": 49,
        "<|tool_response>": 50,
        "<tool_response|>": 51,
        '<|"|>': 52,
        "<|channel>": 100,
        "<channel|>": 101,
    }
    assert [ids[name] for name in ("<bos>", "<eos>", "<|turn>", "<turn|>", "<|think|>")] == [
        2,
        1,
        105,
        106,
        98,
    ]
    # The layout is what the template inside the file gives with thinking off. The start
    # token is a piece of it, because the model's process never adds one by itself; no
    # piece opens a thinking channel, and the prompt ends where the model's turn begins.
    assert row.prompt.layout == (
        ("marker", "<bos>"),
        ("marker", "<|turn>"),
        ("text", "system\n"),
        ("slot", "system"),
        ("marker", "<turn|>"),
        ("text", "\n"),
        ("marker", "<|turn>"),
        ("text", "user\n"),
        ("slot", "user"),
        ("marker", "<turn|>"),
        ("text", "\n"),
        ("marker", "<|turn>"),
        ("text", "model\n"),
    )
    assert row.prompt.thinking.kind == "argument"
    assert row.prompt.ends == ("<turn|>", "<eos>", "<|tool_response>")
    # The benchmark's first prompt and the measured decoding, as for the default row. The
    # sampling settings the file itself carries are not taken over. This file's template
    # takes the white space off the ends of a turn's text, so the row asks for the user
    # text in its trimmed form; the system text has none there by the list's own rule.
    assert row.prompt.user_form == default.prompt.user_form + "-trimmed"
    assert row.prompt.system == row.prompt.system.strip() == default.prompt.system
    assert dataclasses.replace(
        row.prompt,
        layout=(),
        ends=(),
        thinking=default.prompt.thinking,
        user_form=default.prompt.user_form,
    ) == (dataclasses.replace(default.prompt, layout=(), ends=()))
    assert row.decoding == default.decoding
    assert (row.decoding.temperature, row.decoding.max_new_tokens) == (0, 80)
    # An output with a turn, a thinking channel or a tool call in it is not an answer.
    assert set(row.refuse_if_output_has) - {"<think>"} <= set(ids)
    assert {"<|turn>", "<turn|>", "<|channel>", "<|think|>", "<|tool_call>"} <= set(
        row.refuse_if_output_has
    )
    # The names that are printed, and whose file it is.
    assert (row.name, row.full_name) == ("Gemma 4 E4B", "gemma-4-E4B-it")
    assert (row.maker, row.licence) == ("Google", "Apache-2.0")
    assert row.file.maker == row.maker
    assert row.file.maker in row.file.made_by
    assert row.file.by_maker is True
    assert row.by_its_maker
    assert (row.file.name, row.file.bytes, row.file.bits) == (
        "gemma-4-E4B_q4_0-it.gguf",
        5_154_941_280,
        4,
    )
    assert row.file.sha256 == "676c35070db6dbe52f93e9c864ee0fba4eddea94b9c875d9cb10daff453fbaee"
    assert readers.address(row) == (
        "https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf/resolve/"
        "4b4a2c1d584be7264f87aac328a1bc739ce81b6c/gemma-4-E4B_q4_0-it.gguf"
    )
    # Its memory is the model's own process's peak over a run of the 90 questions: more
    # than a 16 GB computer's budget leaves a reader, inside a 32 GB computer's.
    budget = readers.load().budget_gb
    assert 6 * GIB < row.memory.peak_bytes + gb(readers.SEARCH_MODEL_GB) < 12 * GIB
    assert not readers.fits(row, 16 * GIB, budget)
    assert not readers.fits(row, THIS_MACHINE, budget)
    assert readers.fits(row, 32 * GIB, budget)
    assert readers.fits(default, 16 * GIB, budget)


def test_the_list_holds_memory_in_bytes_and_names_the_engines_licence() -> None:
    """Decisions L4.4 and L4.11."""
    listed = readers.load()
    assert listed.engine_licence == SHIPPED["engine"]["licence"] == "MIT"
    assert list(SHIPPED["engine"]) == ["binding", "licence", "versions", "withdrawn"]
    for raw, row in zip(SHIPPED["rows"], listed.rows, strict=True):
        assert list(raw["memory"]) == ["peak_bytes", "measured_on", "on_a_mac_bytes"]
        peak = row.memory.peak_bytes
        assert type(peak) is int
        # A model's process holds at least its file, and a listed one fits some computer.
        assert row.file.bytes < peak < 12 * GIB
        assert row.memory.on_a_mac_bytes is None or type(row.memory.on_a_mac_bytes) is int
        assert type(raw["file"]["by_maker"]) is bool
    assert GIB == 2**30


def test_the_address_of_a_file_names_one_revision() -> None:
    row = readers.load().rows[0]
    assert readers.DOWNLOAD_HOSTS == ("huggingface.co", "hf.co")
    assert readers.address(row) == (
        f"https://huggingface.co/{row.file.hub}/resolve/{row.file.revision}/{row.file.name}"
    )
    assert "/main/" not in readers.address(row)


@pytest.mark.parametrize(
    ("row_id", "by_rule", "marked"),
    [
        (DEFAULT_ROW, (48, 10, 14, 16, 2), [(48, 12, 12, 2), (48, 14, 10, 2)]),
        (SECOND_ROW, (47, 22, 3, 18, 0), [(47, 3, 22, 0)]),
    ],
)
def test_the_stored_score_is_what_the_rule_counts_on_the_stored_answers(
    row_id: str, by_rule: tuple[int, ...], marked: list[tuple[int, ...]]
) -> None:
    row = readers.row_by_id(row_id)
    assert row is not None
    stored = next(score for score in row.scores if not score.product_path)

    def lines(path: Path) -> list[dict[str, Any]]:
        text = path.read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    # The benchmark's questions lie once in the repository, in the package's data.
    package = Path(wdva.gate.__file__).resolve().parent
    questions = {
        question["id"]: question
        for question in lines(package / "data" / "bench" / "questions.jsonl")
    }
    counted: collections.Counter[str] = collections.Counter()
    for answer in lines(ANSWERS / f"{row.id}.jsonl"):
        question = questions[answer["id"]]
        where = "absent_" if question["gold"] == "absent" else ""
        counted[where + benchrule.klass(question, answer["answer"])] += 1
    assert dataclasses.asdict(stored.by_rule) == {
        "right": counted["right"],
        "declined": counted["declined"],
        "open": counted["neither"],
        "absent_declined": counted["absent_declined"],
        "absent_open": counted["absent_neither"],
    }
    assert dataclasses.astuple(stored.by_rule) == by_rule
    assert [(m.right, m.wrong, m.declined, m.invented) for m in stored.marked] == marked
    # Who marked stands beside the counts, and it names a marking, not a person.
    assert all(m.by and "person" not in m.by and "people" not in m.by for m in stored.marked)


def test_the_stored_scores_of_the_two_rows_are_what_decision_l1_compares() -> None:
    """The same right answers within three; 3 wrong or invented against 14 to 16."""
    default, second = readers.row_by_id(DEFAULT_ROW), readers.row_by_id(SECOND_ROW)
    assert default is not None
    assert second is not None
    ours = second.scores[0]
    theirs = default.scores[0]
    assert not ours.product_path
    assert not theirs.product_path
    assert (ours.path, ours.search) == ("reference tokenizer; a rented GPU", theirs.search)
    assert [m.by for m in ours.marked] == ["the measurement of 2026-11-26"]
    assert ours.marked[0].by in [m.by for m in theirs.marked]
    assert [m.wrong + m.invented for m in ours.marked] == [3]
    assert sorted(m.wrong + m.invented for m in theirs.marked) == [14, 16]
    assert max(m.right for m in theirs.marked) - ours.marked[0].right == 1
    assert (ours.marked[0].polish_right_of_24, ours.marked[0].absent_declined) == (15, 18)


# -- the engine -----------------------------------------------------------------------------


def test_the_engine_block_names_a_ready_file_and_what_runs_for_every_platform() -> None:
    listed = readers.load()
    assert listed.binding == "llama-cpp-python"
    current = listed.current
    assert current is not None
    assert current is listed.versions[0] is listed.engine(current.version)
    assert current.gpu_layers_line.count("%d") == 2
    assert set(current.files) == set(readers.PLATFORM_KEYS)
    for key, ready in current.files.items():
        assert current.file(key) is ready
        assert ready.url.startswith("https://github.com/")
        assert ready.url.endswith(".whl")
        assert current.version in ready.url
        assert ready.bytes > 20_000_000
        assert len(ready.sha256) == 64
        # The two files of the binding that the answering process imports, and no other.
        assert set(ready.python_files) == {
            "llama_cpp/llama_cpp.py",
            "llama_cpp/_ctypes_extensions.py",
        }
        assert dict(ready.runs) == {**ready.python_files, **ready.libraries}
        assert len(ready.runs) == len(ready.python_files) + len(ready.libraries)
        assert all(len(digest) == 64 for digest in ready.runs.values())
    measured = listed.engine("0.3.38")
    assert measured is not None
    assert {key: len(ready.libraries) for key, ready in measured.files.items()} == {
        "macosx_11_0_arm64": 45,
        "manylinux_x86_64": 38,
        "manylinux_aarch64": 38,
    }
    # What a process on Linux was seen to load is among what is listed.
    assert {
        "llama_cpp/lib/libllama.so",
        "llama_cpp/lib/libggml.so.1",
        "llama_cpp/lib/libggml-base.so.1",
        "llama_cpp/lib/libggml-cpu.so.1",
        "llama_cpp_python.libs/libgomp-a34b3233.so.1.0.0",
    } <= set(measured.files["manylinux_x86_64"].libraries)
    assert current.file("win_amd64") is None
    assert current.file(None) is None
    # By version and then by path: the form the answering process is handed.
    for key in readers.PLATFORM_KEYS:
        ready = current.files[key]
        assert listed.engine_files(key) == {current.version: ready.runs}
    assert listed.engine_files("win_amd64") == {}
    assert listed.engine_files(None) == {}
    assert listed.engine("0.0.1") is None
    assert listed.engine(None) is None


@pytest.mark.parametrize(
    ("system", "machine", "key"),
    [
        ("darwin", "arm64", "macosx_11_0_arm64"),
        ("linux", "x86_64", "manylinux_x86_64"),
        ("linux", "aarch64", "manylinux_aarch64"),
        ("darwin", "x86_64", None),
        ("win32", "AMD64", None),
        ("linux", "arm64", "manylinux_aarch64"),
        ("linux", "riscv64", None),
        ("win32", "ARM64", None),
        ("freebsd14", "amd64", None),
    ],
)
def test_the_platform_key(system: str, machine: str, key: str | None) -> None:
    assert readers.platform_key(system, machine) == key
    assert key is None or key in readers.PLATFORM_KEYS


def test_the_platform_key_of_the_running_python() -> None:
    assert readers.platform_key() == readers.platform_key(sys.platform, platform.machine())
    assert readers.platform_key("darwin") == readers.platform_key("darwin", platform.machine())


def test_what_the_list_says_of_an_installed_engine() -> None:
    listed = readers.load()
    assert readers.ENGINE_STATES == ("none", "ok", "not_measured", "withdrawn")
    assert readers.engine_state(listed, None) == "none"
    assert readers.engine_state(listed, "0.3.38") == "ok"
    assert readers.engine_state(listed, "0.3.37") == "not_measured"
    assert readers.engine_state(listed, "0.3.38.post1") == "not_measured"
    assert dict(listed.withdrawn) == {}
    data = shipped()
    data["engine"]["withdrawn"] = [{"version": "0.3.37", "why": "It reads past a buffer."}]
    flawed = readers.parse(data)
    assert readers.engine_state(flawed, "0.3.37") == "withdrawn"
    assert flawed.withdrawn["0.3.37"] == "It reads past a buffer."
    assert readers.engine_state(flawed, "0.3.38") == "ok"
    # The last measured version withdrawn: nothing is left to install.
    data["engine"]["versions"] = []
    data["engine"]["withdrawn"] = [{"version": "0.3.38", "why": "It reads past a buffer."}]
    empty = readers.parse(data)
    assert empty.current is None
    assert readers.engine_state(empty, "0.3.38") == "withdrawn"


# -- which row answers ----------------------------------------------------------------------


def test_the_memory_of_this_computer() -> None:
    memory = readers.physical_memory()
    assert isinstance(memory, int)
    assert memory > 2**28
    assert readers.tier(memory) in (None, 8, 16, 32)


@pytest.mark.parametrize(
    ("memory", "size"),
    [
        (8 * GIB, 8),
        (16 * GIB, 16),
        (32 * GIB, 32),
        (128 * GIB, 32),
        (THIS_MACHINE, 16),
        (30 * GIB, 32),
        (30 * GIB - 1, 16),
        (15 * GIB, 16),
        (15 * GIB - 1, 8),
        (int(7.5 * GIB), 8),
        (int(7.5 * GIB) - 1, None),
        (4 * GIB, None),
        (0, None),
    ],
)
def test_the_tier_of_a_computer(memory: int, size: int | None) -> None:
    assert readers.tier(memory) == size


def test_a_row_fits_inside_the_budget_with_room_for_the_search_model() -> None:
    budget = readers.load().budget_gb

    def row(needs_gb: float) -> Row:
        return made_up(made_up_row("a", needs_gb=needs_gb)).rows[0]

    def of_bytes(count: int) -> Row:
        data = made_up_row("a")
        data["memory"]["peak_bytes"] = count
        return made_up(data).rows[0]

    assert (readers.SEARCH_MODEL_GB, readers.GPU_HEADROOM_GB) == (0.6, 1.0)
    # The figure is a count of bytes, and the edge is exact to the byte: 3 GB less 0.6 GB
    # is 2,576,980,377.6 bytes.
    assert readers.fits(of_bytes(2_576_980_377), 8 * GIB, budget)
    assert not readers.fits(of_bytes(2_576_980_378), 8 * GIB, budget)
    assert readers.fits(of_bytes(5 * GIB), 16 * GIB, budget, 6 * GIB)
    assert not readers.fits(of_bytes(5 * GIB + 1), 16 * GIB, budget, 6 * GIB)
    # A computer that does not say how much memory it has fits nothing.
    assert not readers.fits(of_bytes(1), 0, budget)
    # 3 of 8, 6 of 16, 12 of 32, each less 0.6: the edge itself fits.
    assert readers.fits(row(2.4), 8 * GIB, budget)
    assert not readers.fits(row(2.5), 8 * GIB, budget)
    assert readers.fits(row(5.4), 16 * GIB, budget)
    assert not readers.fits(row(5.5), 16 * GIB, budget)
    assert readers.fits(row(11.4), 32 * GIB, budget)
    assert not readers.fits(row(11.5), 128 * GIB, budget)
    assert not readers.fits(row(0.1), 4 * GIB, budget)
    assert readers.fits(row(4.6), THIS_MACHINE, budget)
    # The limit of the graphics processor: one GB of room, and "not known" is no bound.
    assert readers.fits(row(4.6), 32 * GIB, budget, None)
    assert readers.fits(row(4.5), 32 * GIB, budget, 11 * GIB // 2)
    assert not readers.fits(row(4.5), 32 * GIB, budget, 11 * GIB // 2 - 1)
    assert not readers.fits(row(11.5), 32 * GIB, budget, 24 * GIB)


def chosen(listed: Readers, gib: float, **more: Any) -> str | None:
    row = readers.choose(int(gib * GIB), readers=listed, **more)
    return None if row is None else row.id


def test_the_row_is_chosen_by_the_computers_memory() -> None:
    listed = made_up(
        made_up_row("small", needs_gb=2.3, wrong=18, invented=2),
        made_up_row("middle", needs_gb=4.6, wrong=12, invented=2),
        made_up_row("large", needs_gb=9.0, wrong=3, invented=0),
    )
    assert chosen(listed, 4) is None
    assert chosen(listed, 8) == "small"
    assert chosen(listed, 16) == "middle"
    assert chosen(listed, 32) == "large"
    assert chosen(listed, 128) == "large"
    assert [row.id for row in readers.fitting(16 * GIB, readers=listed)] == ["small", "middle"]
    # Two rows, as the list will have them: the larger from 32 GB up, nothing for 8 GB.
    two = made_up(
        made_up_row("first", needs_gb=4.6, wrong=12, invented=2),
        made_up_row("second", needs_gb=6.2, right=47, wrong=3, invented=0, by_maker=True),
    )
    assert [chosen(two, gib) for gib in (8, 16, 32, 128)] == [None, "first", "second", "second"]
    assert chosen(made_up(), 32) is None


def test_the_limit_of_the_graphics_processor_can_rule_a_row_out() -> None:
    listed = made_up(
        made_up_row("middle", needs_gb=4.6, wrong=12),
        made_up_row("large", needs_gb=9.0, wrong=3, invented=0),
    )
    assert chosen(listed, 32, gpu_limit_bytes=None) == "large"
    assert chosen(listed, 32, gpu_limit_bytes=22 * GIB) == "large"
    assert chosen(listed, 32, gpu_limit_bytes=9 * GIB) == "middle"
    assert chosen(listed, 32, gpu_limit_bytes=5 * GIB) is None
    assert readers.choose(32 * GIB, 9 * GIB, readers=listed) is listed.rows[0]


def test_a_row_can_be_asked_for_by_its_id() -> None:
    """Decision L4.3: any reader row that fits can be named; a default is a product-path row."""
    unscored = made_up_row("unscored", needs_gb=2.3, status="measured")
    unscored["scores"] = unscored["scores"][:1]
    refused = made_up_row("refused", needs_gb=2.3, status="refused")
    searcher = made_up_row("searcher", needs_gb=2.3)
    searcher["role"] = "search"
    listed = made_up(
        made_up_row("small", needs_gb=2.3, wrong=18),
        made_up_row("middle", needs_gb=4.6, wrong=12),
        made_up_row("large", needs_gb=9.0, wrong=3, invented=0),
        made_up_row("unproven", needs_gb=2.3, wrong=0, invented=0, status="measured"),
        unscored,
        refused,
        searcher,
    )
    assert chosen(listed, 32) == "large"
    assert chosen(listed, 32, reader="small") == "small"
    assert chosen(listed, 16, reader="small") == "small"
    # Asking does not make a row fit.
    assert chosen(listed, 16, reader="large") is None
    assert chosen(listed, 4, reader="small") is None
    # A row whose run through the product's path is not marked, or not made, can be named
    # and is nobody's default, however good its counts; whoever calls says what it is.
    for name in ("unproven", "unscored"):
        assert chosen(listed, 32, reader=name) == name
        assert chosen(listed, 8, reader=name) == name
        row = readers.row_by_id(name, readers=listed)
        assert row is not None
        assert readers.can_be_named(row)
        assert not readers.may_answer(row)
    assert readers.row_by_id("unscored", readers=listed).product_score is None  # type: ignore[union-attr]
    assert [chosen(listed, gib) for gib in (8, 16, 32)] == ["small", "middle", "large"]
    assert "unproven" not in [row.id for row in readers.fitting(32 * GIB, readers=listed)]
    # A refused row, a row that is no reader and an id that is no row cannot be named.
    for name in ("refused", "searcher", "no-such-row", ""):
        assert chosen(listed, 32, reader=name) is None
    for name in ("refused", "searcher"):
        row = readers.row_by_id(name, readers=listed)
        assert row is not None
        assert not readers.can_be_named(row)
    assert readers.row_by_id("no-such-row", readers=listed) is None


def test_a_computer_that_does_not_say_its_memory_gets_no_default_and_any_named_row() -> None:
    """Decision L4.5."""
    listed = made_up(
        made_up_row("middle", needs_gb=4.6, wrong=12),
        made_up_row("large", needs_gb=9.0, wrong=3, invented=0),
        made_up_row("refused", status="refused"),
    )
    assert readers.choose(0, readers=listed) is None
    assert readers.fitting(0, readers=listed) == ()
    assert chosen(listed, 0, reader="middle") == "middle"
    assert chosen(listed, 0, reader="large") == "large"
    assert chosen(listed, 0, reader="refused") is None
    assert chosen(listed, 0, reader="large", without={"large"}) is None


def test_a_row_that_a_check_found_too_large_here_is_passed_over() -> None:
    listed = made_up(
        made_up_row("middle", needs_gb=4.6, wrong=12),
        made_up_row("large", needs_gb=9.0, wrong=3, invented=0),
    )
    assert chosen(listed, 32, without={"large"}) == "middle"
    assert chosen(listed, 32, without=["large", "middle"]) is None
    assert chosen(listed, 32, without={"large"}, reader="large") is None


def default_of(*rows: dict[str, Any]) -> str | None:
    row = readers.default_among(made_up(*rows).rows)
    return None if row is None else row.id


def test_a_row_more_than_three_right_answers_below_the_best_is_dropped() -> None:
    assert (
        default_of(made_up_row("a", right=48, wrong=14), made_up_row("b", right=44, wrong=1)) == "a"
    )
    assert (
        default_of(made_up_row("a", right=48, wrong=14), made_up_row("b", right=45, wrong=1)) == "b"
    )


def test_the_fewest_wrong_plus_invented_wins() -> None:
    more = made_up_row("more", right=48, wrong=12, invented=2)
    fewer = made_up_row("fewer", right=47, wrong=3, invented=0)
    assert default_of(more, fewer) == "fewer"
    assert default_of(fewer, more) == "fewer"
    # An invented answer counts as a wrong one does.
    assert (
        default_of(made_up_row("a", wrong=10, invented=0), made_up_row("b", wrong=4, invented=3))
        == "b"
    )


def test_the_makers_own_file_is_told_by_the_rows_flag_and_not_by_two_names() -> None:
    """Decision L4.4: ``file.by_maker`` decides the tie-break, however the names are spelled."""
    same_name = made_up_row("same-name", wrong=3, invented=0, size=1000)
    same_name["file"]["maker"] = same_name["maker"]
    flagged = made_up_row("flagged", wrong=5, invented=0, by_maker=True, size=9000)
    assert flagged["file"]["maker"] != flagged["maker"]
    listed = made_up(same_name, flagged)
    assert [row.by_its_maker for row in listed.rows] == [False, True]
    assert default_of(same_name, flagged) == "flagged"
    assert default_of(flagged, same_name) == "flagged"
    source = Path(readers.__file__).read_text(encoding="utf-8")
    assert "file.maker ==" not in source


def test_within_two_the_makers_own_file_comes_first_and_then_the_smaller() -> None:
    third_party = made_up_row("third-party", wrong=3, invented=0, size=1000)
    makers = made_up_row("makers", wrong=5, invented=0, by_maker=True, size=9000)
    assert default_of(third_party, makers) == "makers"
    assert default_of(third_party, made_up_row("makers", wrong=6, invented=0, by_maker=True)) == (
        "third-party"
    )
    smaller = made_up_row("smaller", wrong=4, invented=0, by_maker=True, size=5000)
    assert default_of(makers, smaller, third_party) == "smaller"
    twin = made_up_row("twin", wrong=4, invented=0, by_maker=True, size=5000)
    assert default_of(twin, smaller) == "twin"
    assert default_of(smaller, twin) == "smaller"


def test_where_two_markings_differ_the_more_cautious_count_is_used() -> None:
    """The smallest "right" and the largest "wrong plus invented" (decision L4.4)."""
    disputed = made_up_row("disputed", right=48, wrong=3, invented=0)
    disputed["scores"][-1]["marked"].append(marking(48, 9, 1, "a second marking"))
    plain = made_up_row("plain", right=48, wrong=6, invented=0)
    # 3 by one marking, 10 by the other: the row counts as 10.
    assert default_of(disputed, plain) == "plain"
    lower = made_up_row("lower", right=48, wrong=3, invented=0)
    lower["scores"][-1]["marked"].append(marking(43, 3, 0, "a second marking"))
    assert default_of(lower, made_up_row("steady", right=47, wrong=20, invented=2)) == "steady"


def test_a_row_that_may_not_answer_is_never_a_default() -> None:
    proven = made_up(made_up_row("proven")).rows[0]
    assert readers.may_answer(proven)
    assert readers.STATUS_ANSWERS == "product-path"
    unproven = made_up(made_up_row("unproven", wrong=0, invented=0, status="measured")).rows[0]
    refused = dataclasses.replace(proven, id="refused", status="refused")
    searcher = dataclasses.replace(proven, id="searcher", role="search")
    other_terms = dataclasses.replace(proven, id="other-terms", licence="Gemma")
    unmarked = dataclasses.replace(
        proven,
        id="unmarked",
        scores=(*proven.scores[:-1], dataclasses.replace(proven.scores[-1], marked=())),
    )
    for row in (unproven, refused, searcher, other_terms, unmarked):
        assert not readers.may_answer(row), row.id
        assert readers.default_among([row]) is None
        assert readers.default_among([row, proven]) is proven
    assert readers.default_among([]) is None
    listed = made_up(made_up_row("unproven", wrong=0, invented=0, status="measured"))
    for gib in (8, 16, 32, 128):
        assert chosen(listed, gib) is None
        assert readers.fitting(gib * GIB, readers=listed) == ()


def test_whatever_the_shipped_list_chooses_was_measured_through_the_product_and_marked() -> None:
    for gib in (4, 8, 16, 32, 64, 128):
        row = readers.choose(gib * GIB)
        if row is not None:
            score = row.product_score
            assert score is not None
            assert score.marked
            assert row.status == "product-path"
            assert row.licence in readers.ALLOWED_LICENCES


def test_only_its_status_and_a_product_path_score_keep_the_default_row_from_answering() -> None:
    # The default row alone, first as it stands before a run through the product's path
    # is stored, then with what such a run adds: one more entry in its scores, marked,
    # and the status. Nothing else stands between the row and a computer it fits.
    data = shipped()
    data["rows"] = [row for row in data["rows"] if row["id"] == DEFAULT_ROW]
    row = measured_only(data)
    before = readers.parse(data)
    assert [chosen(before, gib) for gib in (8, 16, 32, 128)] == [None, None, None, None]
    # From a terminal it can be named where it fits, which is how that run is made.
    assert chosen(before, 16, reader=DEFAULT_ROW) == DEFAULT_ROW
    assert chosen(before, 8, reader=DEFAULT_ROW) is None
    add_product_score(row)
    after = readers.parse(data)
    assert [chosen(after, gib) for gib in (8, 16, 32, 128)] == [
        None,
        DEFAULT_ROW,
        DEFAULT_ROW,
        DEFAULT_ROW,
    ]
    assert readers.choose(THIS_MACHINE, readers=after) is after.rows[0]


STORED_MARKS = {DEFAULT_ROW: (48, 14, 2), SECOND_ROW: (47, 3, 0)}
"""Right, wrong and invented of each listed row's stored run, by the measurement's marking."""


def both_marked(**marks: tuple[int, int, int]) -> Readers:
    """The shipped list with both rows as a marked run through the product's path leaves them.

    The counts stand in for marks that are not made yet: those of each row's
    stored run unless a test names others (``default`` or ``second``, as
    right, wrong and invented). The rows' files, memory and everything else
    are the shipped ones.
    """
    counts = dict(STORED_MARKS)
    counts.update(
        {{"default": DEFAULT_ROW, "second": SECOND_ROW}[key]: to for key, to in marks.items()}
    )
    data = shipped()
    assert [row["id"] for row in data["rows"]] == [*counts, POLISH_ROW]
    for row in data["rows"]:
        if row["id"] not in counts:
            continue
        row["scores"] = [score for score in row["scores"] if not score["product_path"]]
        row["scores"].append(product_score(*counts[row["id"]]))
        row["status"] = "product-path"
    return readers.parse(data)


def test_the_two_listed_rows_are_chosen_by_memory_once_both_are_marked() -> None:
    """Decision L1: the second row from 32 GB up, the default row for 16 GB, none for 8 GB."""
    listed = both_marked()
    default, second = listed.rows[:2]
    assert (default.id, second.id) == (DEFAULT_ROW, SECOND_ROW)
    assert [chosen(listed, gib) for gib in (4, 8, 15, 16, 24, 29.9, 30, 32, 64, 128)] == [
        None,
        None,
        DEFAULT_ROW,
        DEFAULT_ROW,
        DEFAULT_ROW,
        DEFAULT_ROW,
        SECOND_ROW,
        SECOND_ROW,
        SECOND_ROW,
        SECOND_ROW,
    ]
    assert readers.choose(THIS_MACHINE, readers=listed) is default
    # Memory decides what fits: both on a 32 GB computer, the default row alone on 16 GB.
    assert readers.fitting(8 * GIB, readers=listed) == ()
    assert readers.fitting(16 * GIB, readers=listed) == (default,)
    assert readers.fitting(32 * GIB, readers=listed) == (default, second)
    # The rule of D4 decides between the two that fit: the second row is within three
    # right answers of the best and has the fewest wrong plus invented answers.
    assert readers.default_among(listed.rows) is second
    assert readers.default_among([second, default]) is second
    # The limit the system gives the graphics processor can rule the larger file out on a
    # 32 GB computer; then the default row answers there.
    room = second.memory.peak_bytes + gb(readers.GPU_HEADROOM_GB)
    assert chosen(listed, 32, gpu_limit_bytes=room) == SECOND_ROW
    assert chosen(listed, 32, gpu_limit_bytes=room - 1) == DEFAULT_ROW
    # So does a check that measured more than the budget for it on this very computer.
    assert chosen(listed, 32, without={SECOND_ROW}) == DEFAULT_ROW
    assert chosen(listed, 32, without={SECOND_ROW, DEFAULT_ROW}) is None


def test_the_marks_decide_between_the_two_listed_rows_and_not_their_size() -> None:
    """The rule of D4 on the two shipped rows, with marks other than the stored ones."""
    # More than three right answers below the default row: dropped, however few it has wrong.
    assert chosen(both_marked(second=(44, 0, 0)), 32) == DEFAULT_ROW
    assert chosen(both_marked(second=(45, 0, 0)), 32) == SECOND_ROW
    # Within two wrong or invented answers of each other its maker's own file comes first;
    # further behind, the row with fewer of them does, although it is the third party's.
    assert chosen(both_marked(default=(48, 3, 0), second=(47, 4, 1)), 32) == SECOND_ROW
    assert chosen(both_marked(default=(48, 3, 0), second=(47, 4, 2)), 32) == DEFAULT_ROW
    # Whatever its marks, the second row is nobody's default below 32 GB.
    assert chosen(both_marked(default=(40, 30, 10), second=(60, 0, 0)), 16) == DEFAULT_ROW
    # As the list ships, a row answers only with its status and a marked score of its own.
    shipped_now = readers.load()
    for gib in (16, 32, 128):
        row = readers.choose(gib * GIB)
        assert row is None or readers.may_answer(row)
    assert all(readers.can_be_named(row) for row in shipped_now.rows)


def test_either_listed_row_can_be_asked_for_by_its_id_where_it_fits() -> None:
    """Decision L4.3, for the list as it ships and as it stands once both rows are marked."""
    for listed in (readers.load(), both_marked()):
        default, second = listed.rows[:2]
        # The larger row on a computer it fits; the smaller one also on a large computer.
        assert readers.choose(32 * GIB, reader=SECOND_ROW, readers=listed) is second
        assert readers.choose(128 * GIB, reader=SECOND_ROW, readers=listed) is second
        assert readers.choose(32 * GIB, reader=DEFAULT_ROW, readers=listed) is default
        assert readers.choose(16 * GIB, reader=DEFAULT_ROW, readers=listed) is default
        # Asking does not make a row fit: not the larger one on 16 GB, neither on 8 GB.
        assert readers.choose(16 * GIB, reader=SECOND_ROW, readers=listed) is None
        assert readers.choose(THIS_MACHINE, reader=SECOND_ROW, readers=listed) is None
        assert readers.choose(8 * GIB, reader=SECOND_ROW, readers=listed) is None
        assert readers.choose(8 * GIB, reader=DEFAULT_ROW, readers=listed) is None
        # The graphics processor's limit holds for a named row too.
        tight = second.memory.peak_bytes + gb(readers.GPU_HEADROOM_GB) - 1
        assert readers.choose(32 * GIB, tight, reader=SECOND_ROW, readers=listed) is None
        assert readers.choose(32 * GIB, tight + 1, reader=SECOND_ROW, readers=listed) is second
        # A computer that does not say its memory: nothing to hold the row against (L4.5).
        assert readers.choose(0, reader=SECOND_ROW, readers=listed) is second
        # What the two commands make of it: the row, with a word when its run is not marked.
        word = "" if readers.may_answer(second) else "unmarked"
        assert check.pick(listed, 32 * GIB, SECOND_ROW) == (second, word)
        assert check.pick(listed, 16 * GIB, SECOND_ROW) == (None, "no_fit")
        assert check.pick(listed, THIS_MACHINE, SECOND_ROW) == (None, "no_fit")
        assert check.pick(listed, 0, SECOND_ROW) == (second, word)
        assert check.pick(listed, 16 * GIB, DEFAULT_ROW)[0] is default
    assert check.pick(both_marked(), 16 * GIB) == (both_marked().rows[0], "")
    assert check.pick(both_marked(), 32 * GIB) == (both_marked().rows[1], "")


def a_computer(memory_bytes: int) -> check.Machine:
    return check.Machine(
        system="linux",
        chip="x86_64",
        memory_bytes=memory_bytes,
        key="manylinux_x86_64",
        folders=None,
        name="Linux",
        release="6.1.0",
        macos=None,
        python="3.11.9",
        implementation="CPython",
        environment="venv",
    )


@pytest.mark.parametrize(
    ("memory", "sentence"),
    [
        (THIS_MACHINE, "No measured model fits this computer's memory (16 GB)."),
        (16 * GIB, "No measured model fits this computer's memory (16 GB)."),
        (8 * GIB, "No measured model fits this computer's memory (8 GB)."),
    ],
)
def test_the_second_row_asked_for_by_its_id_is_refused_where_it_does_not_fit(
    memory: int, sentence: str
) -> None:
    """``--reader ID`` for a row that is larger than this computer's budget: one sentence, exit 2.

    Nothing is fetched and no file is looked for. ``--verify`` is the form of the
    command that says it before anything of the engine is looked at.
    """

    def fetch(*args: Any, **more: Any) -> None:
        raise AssertionError("nothing is fetched for a row that does not fit")

    def asked(prompt: str) -> str:
        raise AssertionError("nothing is asked for a row that does not fit")

    said: list[str] = []
    code = modelsetup.run(
        download=fetch,
        errors=RuntimeError,
        verify=True,
        reader=SECOND_ROW,
        question=asked,
        say=said.append,
        listed=readers.load(),
        machine=a_computer(memory),
    )
    assert (code, said) == (2, [sentence])


def test_what_the_setup_prints_of_the_second_row_comes_from_the_row() -> None:
    """Everything `gate setup` says of a model before it asks, for the row named by its id."""
    row = readers.row_by_id(SECOND_ROW)
    assert row is not None
    lines = modelsetup.model_block(row, a_computer(32 * GIB), named=True)
    text = "\n".join(lines)
    assert "This computer has 32 GB of memory. The model you named:" in lines
    assert (
        "  gemma-4-E4B-it (Google, Apache-2.0 licence), prepared as a 4-bit file by its maker"
        in (lines)
    )
    # A file's size is printed in units of 1,000,000,000 bytes.
    assert "  5.2 GB to download from huggingface.co, 5.2 GB on disk, about " in text
    assert f"  Its address: {readers.address(row)}" in lines
    # The memory figure is the row's own, in units of 2^30 bytes, as a computer's memory is.
    assert f"about {row.memory.peak_bytes / GIB:.1f} GB of memory while it answers" in text
    # The counts are those of the row's newest score, and the line says how often they were
    # marked, never by whom (decision L5).
    score = row.product_score or row.newest_score
    counts = score.marked[0]
    assert (
        f": {counts.right} of 72 right, {counts.wrong} wrong, {counts.declined} declined;" in text
    )
    assert f"  {counts.invented} of 18 answers invented (the answers were marked" in text
    assert "person" not in text
    assert "people" not in text


def test_the_shipped_list_has_a_default_for_16_gb_and_for_32_gb() -> None:
    """Decision L1: the second row from 32 GB up, the first for 16 GB, none for 8 GB."""
    for gib in (16, 32, 128):
        row = readers.choose(gib * GIB)
        assert row is not None
        assert row.role == "reader"
        assert readers.may_answer(row)
    assert readers.choose(THIS_MACHINE) is not None
    first, second, polish = readers.load().rows
    assert (first.id, second.id) == ("phi-4-mini-instruct.q4_k_m", "gemma-4-e4b-it.q4_0")
    # The Polish row is measured and not yet marked through the product's path: it answers nothing.
    assert polish.id == POLISH_ROW
    assert polish.status == "measured"
    assert not readers.may_answer(polish)
    assert readers.choose(8 * GIB) is None
    assert readers.choose(16 * GIB) is first
    assert readers.choose(24 * GIB) is first
    for gib in (32, 64, 128):
        assert readers.choose(gib * GIB) is second
    # With the second row set aside (a check that measured too much for it), the first again.
    assert readers.choose(32 * GIB, without=(second.id,)) is first
    assert [row.status for row in (first, second)] == [readers.STATUS_ANSWERS] * 2


def test_each_row_names_the_languages_it_is_offered_for() -> None:
    listed = readers.load()
    assert readers.LANGUAGES == ("en", "pl")
    for row in listed.rows:
        assert row.languages, row.id
        assert set(row.languages) <= set(readers.LANGUAGES), row.id
        assert row.as_dict()["languages"] == list(row.languages)


def test_the_polish_row_names_its_tokens_and_its_file() -> None:
    """Decision P1: Bielik-Minitron, its maker's 4-bit file, as it was proved on that file."""
    row = readers.row_by_id(POLISH_ROW)
    assert row is not None
    assert row.role == "reader"
    assert row.languages == ("pl",)
    assert row.status == "measured"
    assert row.file.hub == "speakleash/Bielik-Minitron-7B-v3.0-Instruct-GGUF"
    assert row.file.revision == "2d8c947d590de1602ca60c73939822a2e7d55b23"
    assert row.file.name == "minitron-Bielik-7B-v3.0-Instruct-GGUF.Q4_K_M.gguf"
    assert row.file.bytes == 4_501_556_256
    assert row.file.sha256 == "0c1475426645924970b9ed1383df1ce89c47b991e7b78ce9a12d3fde94455b16"
    assert row.by_its_maker
    # The file has 131 control tokens, and none user-defined, unknown or unused. Every one is
    # the tokenizer's start, end or unknown token, a ChatML turn marker, a function-call marker
    # or a reserved slot (<|control_6|> to <|control_128|>), so none is text.
    ids = {text: ident for ident, text in row.tokens.markers}
    assert len(row.tokens.markers) == 131
    assert row.tokens.text == ()
    assert {name: ids[name] for name in ("<unk>", "<s>", "</s>", "<|im_start|>", "<|im_end|>")} == {
        "<unk>": 0,
        "<s>": 1,
        "</s>": 2,
        "<|im_start|>": 32000,
        "<|im_end|>": 32001,
    }
    assert [ids[f"<|control_{n}|>"] for n in (6, 128)] == [32005, 32127]
    # The file's own template: ChatML after the start token, no thinking switch, no trim.
    assert row.prompt.layout[0] == ("marker", "<s>")
    assert row.prompt.user_form == "passages-then-question-1"
    assert row.prompt.thinking.kind == "none"
    assert row.prompt.ends == ("<|im_end|>", "</s>")
    # Decision P2.6: a limit of its own, so that its answers are not cut short.
    assert row.decoding.max_new_tokens == 160


# -- a row for each language (decision P2) ----------------------------------------------------


def with_languages(row: dict[str, Any], *codes: str) -> dict[str, Any]:
    row["languages"] = list(codes)
    return row


def test_the_rule_of_d4_decides_among_the_rows_of_each_language_with_each_rows_peak() -> None:
    """Decisions P2.1 and Q6: the rule per language, each row held against the budget alone."""
    listed = made_up(
        with_languages(made_up_row("both", needs_gb=4.6, wrong=12), "en", "pl"),
        with_languages(made_up_row("polish", needs_gb=8.4, wrong=4, right=49), "pl"),
        with_languages(made_up_row("english", needs_gb=8.4, wrong=2, right=47), "en"),
    )
    # 16 GB: only the row of both languages fits; it answers both.
    assert chosen(listed, 16, language="en") == "both"
    assert chosen(listed, 16, language="pl") == "both"
    # 32 GB: every row fits; each language takes the best of its own rows.
    assert chosen(listed, 32, language="en") == "english"
    assert chosen(listed, 32, language="pl") == "polish"
    assert [row.id for row in readers.fitting(32 * GIB, readers=listed, language="pl")] == [
        "both",
        "polish",
    ]
    # A row offered only for Polish is never chosen for English. Without a language every
    # row counts, as before the rows had languages, and the rule can then take it: so the
    # app and the commands always name the language they choose for.
    assert "polish" not in [
        row.id for row in readers.fitting(32 * GIB, readers=listed, language="en")
    ]
    assert chosen(listed, 32) == "polish"
    # Each row's own peak is held against the budget: two rows that fit one by one fit, for
    # only one child runs at a time.
    assert chosen(listed, 32, language="pl", without={"polish"}) == "both"
    # A named row: only for a language it is offered for.
    assert chosen(listed, 32, reader="polish") == "polish"
    assert chosen(listed, 32, reader="polish", language="pl") == "polish"
    assert chosen(listed, 32, reader="polish", language="en") is None


def test_no_row_for_a_language_is_none_and_the_caller_takes_the_english_row() -> None:
    listed = made_up(
        with_languages(made_up_row("english", needs_gb=4.6), "en"),
        with_languages(made_up_row("polish", needs_gb=8.4), "pl"),
    )
    assert chosen(listed, 16, language="pl") is None
    assert chosen(listed, 16, language="en") == "english"
    assert chosen(listed, 32, language="pl") == "polish"


def test_the_shipped_list_offers_both_old_rows_for_both_languages_and_bielik_for_polish() -> None:
    first, second, polish = readers.load().rows
    assert first.languages == second.languages == ("en", "pl")
    assert polish.languages == ("pl",)
    # Bielik is not marked yet: on every computer the old rows answer both languages.
    for gib in (16, 32, 128):
        for code in ("en", "pl"):
            row = readers.choose(gib * GIB, language=code)
            assert row is not None
            assert row.id != POLISH_ROW
    # Marked as the stored run of its file was marked, it fits a 32 GB computer and not a
    # 16 GB one. Which row answers Polish there is the rule's, on the marks it is given.
    data = shipped()
    row = data["rows"][2]
    row["scores"].append(product_score(49, 10, 0))
    row["status"] = "product-path"
    marked = readers.parse(data)
    assert chosen(marked, 16, language="pl") == first.id
    assert readers.fitting(32 * GIB, readers=marked, language="pl")[-1].id == POLISH_ROW
    assert POLISH_ROW not in [one.id for one in readers.fitting(16 * GIB, readers=marked)]
    assert chosen(marked, 32, language="en") == second.id


# -- a row offered for one language only comes first for it (decision R1) -----------------------


def test_a_row_offered_for_one_language_only_comes_first_for_that_language() -> None:
    """Decision R1: for a language, a row offered for it alone, where it fits and may answer,
    is chosen before rows offered for several, whatever the rule of D4 would say between them."""
    listed = made_up(
        with_languages(
            made_up_row("both", needs_gb=4.6, right=48, wrong=2, invented=0), "en", "pl"
        ),
        with_languages(made_up_row("polish", needs_gb=8.4, right=44, wrong=8, invented=3), "pl"),
    )
    # The rule of D4 alone keeps the row of both languages: more right, fewer wrong.
    assert readers.default_among(readers.fitting(32 * GIB, readers=listed, language="pl")).id == (
        "both"
    )
    assert readers.default_for(
        readers.fitting(32 * GIB, readers=listed, language="pl"), "pl"
    ).id == ("polish")
    assert chosen(listed, 32, language="pl") == "polish"
    assert chosen(listed, 32, language="en") == "both"
    # Where it does not fit, or a check found it too large here, D4 as built decides.
    assert chosen(listed, 16, language="pl") == "both"
    assert chosen(listed, 32, language="pl", without={"polish"}) == "both"
    # Where it may not answer (its run through the product's path is not marked), never.
    unmarked = made_up(
        with_languages(made_up_row("both", needs_gb=4.6, wrong=2, invented=0), "en", "pl"),
        with_languages(made_up_row("polish", needs_gb=8.4, status="measured"), "pl"),
    )
    assert chosen(unmarked, 32, language="pl") == "both"
    # Between several rows of that language alone, the rule of D4 decides among those.
    several = made_up(
        with_languages(made_up_row("both", needs_gb=4.6, wrong=2, invented=0), "en", "pl"),
        with_languages(made_up_row("polish-a", needs_gb=8.4, right=44, wrong=9), "pl"),
        with_languages(made_up_row("polish-b", needs_gb=8.4, right=44, wrong=3), "pl"),
    )
    assert chosen(several, 32, language="pl") == "polish-b"
    assert readers.default_for([], "pl") is None


def test_bielik_once_it_may_answer_is_the_row_for_polish_where_it_fits() -> None:
    """Decision R1 on the shipped list: Bielik, offered for Polish only, marked worse than
    Gemma on the 90's counts, answers Polish once its status is "product-path"."""
    first, second, _ = readers.load().rows
    data = shipped()
    row = data["rows"][2]
    row["scores"].append(product_score(49, 10, 0))
    row["status"] = "product-path"
    marked = readers.parse(data)
    assert chosen(marked, 32, language="pl") == POLISH_ROW
    assert chosen(marked, 128, language="pl") == POLISH_ROW
    assert chosen(marked, 32, language="en") == second.id
    assert chosen(marked, 16, language="pl") == first.id
    # With its status "measured", as the list ships it, it never answers.
    assert chosen(readers.load(), 32, language="pl") == second.id
