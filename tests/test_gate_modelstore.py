"""The folder of model files: where it lies, what is in it, and whether a row's file is there.

The model files here are a few kilobytes of made-up bytes that no engine could
load: the store decides by name, size, owner, mode and hash and never parses a
file. Every test gets a home of its own, so the folder lies where the rules of
``paths.py`` put it on the system the test runs on.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import json
import os
import stat
import sys
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from wdva import fetch
from wdva.gate import brand, modelstore, paths, readers, store
from wdva.gate.errors import GateError
from wdva.gate.modelstore import ModelStoreError
from wdva.gate.readers import Row

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

SHIPPED: dict[str, Any] = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
BODY = b"".join(hashlib.sha256(bytes([n])).digest() for n in range(160))
"""5,120 bytes that are no model file."""


def made_up_row(body: bytes = BODY, ident: str = "made-up.q4") -> Row:
    data = copy.deepcopy(SHIPPED)
    row = data["rows"][0]
    row["id"] = ident
    row["file"]["name"] = f"{ident}.gguf"
    row["file"]["bytes"] = len(body)
    row["file"]["sha256"] = hashlib.sha256(body).hexdigest()
    data["rows"] = [row]
    return readers.parse(data).rows[0]


def flipped(body: bytes, at: int = 2000) -> bytes:
    return body[:at] + bytes([body[at] ^ 1]) + body[at + 1 :]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory for the test, with nothing about stores in the environment."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("WDVA_GATE_STORE", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    return tmp_path


@pytest.fixture
def row() -> Row:
    return made_up_row()


@pytest.fixture
def folder(home: Path) -> Path:
    """The folder of model files, made and empty."""
    return modelstore.ensure_dir()


def put(row: Row, body: bytes = BODY, *, mode: int = 0o600) -> Path:
    path = modelstore.file_path(row)
    path.write_bytes(body)
    path.chmod(mode)
    return path


def names_in(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


# -- where the folder lies ------------------------------------------------------------------


def rules(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Path]]:
    """Every rule of ``paths.py`` for the folder a user's data lies in, set up one after another."""
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))  # plays no part on macOS
    yield "macOS", home / "Library" / "Application Support"
    monkeypatch.setattr(paths.sys, "platform", "linux")
    yield "elsewhere, the variable is absolute", home / "data"
    monkeypatch.delenv("XDG_DATA_HOME")
    yield "elsewhere, no variable", home / ".local" / "share"
    monkeypatch.setenv("XDG_DATA_HOME", "relative/data")
    yield "elsewhere, the variable is relative", home / ".local" / "share"
    monkeypatch.setenv("XDG_DATA_HOME", "")
    yield "elsewhere, the variable is empty", home / ".local" / "share"


def folded(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts)


def test_the_folder_lies_beside_the_default_store_under_every_rule(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = 0
    for rule, parent in rules(home, monkeypatch):
        models = paths.models_dir()
        assert models == parent / f"{brand.SLUG}-models", rule
        assert models.parent == paths.default_store().parent, rule
        seen += 1
    assert seen == 5


def test_the_folder_and_a_default_store_differ_also_without_regard_to_case(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A Mac's file system does not tell "Name/models" from "name/models": a models folder
    # spelled like that would lie in plain inside the default vault's folder.
    for rule, _ in rules(home, monkeypatch):
        models = paths.models_dir()
        stores = [paths.default_store()]
        stores += [paths.default_store().parent / name for name in paths.EARLIER_STORE_DIR_NAMES]
        for a_store in stores:
            assert str(models).casefold() != str(a_store).casefold(), rule
            ours, theirs = folded(models), folded(a_store)
            assert ours[: len(theirs)] != theirs, f"{rule}: the folder lies in {a_store}"
            assert theirs[: len(ours)] != ours, f"{rule}: {a_store} lies in the folder"
        names = {paths.STORE_DIR_NAME.casefold()}
        names |= {name.casefold() for name in paths.EARLIER_STORE_DIR_NAMES}
        assert models.name.casefold() not in names, rule
        assert "run" not in folded(models)[len(folded(home)) :], rule


def test_the_folder_follows_the_products_name_and_no_other_setting(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert paths.models_dir().name == paths.MODELS_DIR_NAME == brand.SLUG + "-models"
    assert {"MODELS_DIR_NAME", "models_dir"} <= set(paths.__all__)
    before = paths.models_dir()

    # A store that is named, in either way, does not move the models.
    monkeypatch.setenv("WDVA_GATE_STORE", str(home / "elsewhere"))
    assert paths.resolve_store(None) == home / "elsewhere"
    assert paths.models_dir() == before
    monkeypatch.delenv("WDVA_GATE_STORE")

    # Nor does a vault that still lies under the store's earlier name.
    for name in paths.EARLIER_STORE_DIR_NAMES:
        (before.parent / name).mkdir(parents=True)
        assert paths.default_store() == before.parent / name
        assert paths.models_dir() == before


def test_the_paths_of_a_row_lie_in_the_folder(home: Path, row: Row) -> None:
    models = paths.models_dir()
    assert modelstore.file_path(row) == models / "made-up.q4.gguf"
    assert modelstore.part_path(row) == models / "made-up.q4.gguf.part"
    assert modelstore.note_path(row) == models / "made-up.q4.gguf.json"
    assert modelstore.check_json_path() == models / "check.json"
    assert not models.exists()  # asking where a file lies makes nothing


def test_the_download_writes_its_part_where_the_store_looks_for_it() -> None:
    assert modelstore.PART_SUFFIX == fetch.PART_SUFFIX == ".part"


@pytest.mark.parametrize(
    "name",
    [
        "../made-up.gguf",
        "sub/made-up.gguf",
        ".hidden.gguf",
        "made-up.gguf.part",
        "made-up.gguf.json",
        "check.json",
        "made up.gguf",
        "made-up.bin",
        "",
    ],
)
def test_a_name_that_could_leave_the_folder_or_be_another_file_is_no_model_file(
    home: Path, row: Row, name: str
) -> None:
    # The list allows no such name; a row built by hand does not get past the store either.
    forged = dataclasses.replace(row, file=dataclasses.replace(row.file, name=name))
    for look in (modelstore.file_path, modelstore.part_path, modelstore.note_path):
        with pytest.raises(ValueError, match="not the name of a model file"):
            look(forged)
    with pytest.raises(ValueError, match="not the name of a model file"):
        modelstore.state(forged)
    for listed in readers.load().rows:
        assert modelstore.file_path(listed).name == listed.file.name


# -- the folder itself ----------------------------------------------------------------------


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_the_folder_is_made_private_and_then_accepted(home: Path) -> None:
    with pytest.raises(ModelStoreError, match="there is no folder of model files at") as raised:
        modelstore.check_dir()
    assert raised.value.reason == "no_folder"
    assert isinstance(raised.value, GateError)

    old = os.umask(0)  # the mode is asked for, not left to what the shell happens to mask
    try:
        made = modelstore.ensure_dir()
    finally:
        os.umask(old)
    assert made == paths.models_dir()
    assert made.is_dir()
    assert mode_of(made) == 0o700
    assert modelstore.check_dir() == made
    assert modelstore.ensure_dir() == made  # a second time changes nothing
    assert names_in(made) == []


@pytest.mark.parametrize("mode", [0o750, 0o705, 0o777, 0o701])
def test_a_folder_that_others_can_reach_is_refused_and_not_changed(
    folder: Path, row: Row, mode: int
) -> None:
    put(row)
    assert modelstore.state(row) == "present"
    folder.chmod(mode)
    for look in (modelstore.check_dir, modelstore.ensure_dir):
        with pytest.raises(ModelStoreError, match=r"can be accessed by other users") as raised:
            look()
        assert raised.value.reason == "not_private"
        assert f"(mode {mode:04o}); run: chmod 700 {folder}" in str(raised.value)
    assert mode_of(folder) == mode
    # Nothing in such a folder is taken for the measured file, whatever its bytes.
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False
    folder.chmod(0o700)
    assert modelstore.state(row) == "present"
    assert modelstore.verify(row) is True


def test_a_folder_of_another_user_is_refused(
    folder: Path, row: Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(row)
    me = os.geteuid()
    monkeypatch.setattr(modelstore.os, "geteuid", lambda: me + 1)
    with pytest.raises(ModelStoreError, match="belongs to another user") as raised:
        modelstore.check_dir()
    assert raised.value.reason == "not_private"
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False


def test_something_else_in_the_folders_place_is_refused(home: Path, row: Row) -> None:
    place = paths.models_dir()
    place.parent.mkdir(parents=True)
    place.write_bytes(b"not a folder")
    for look in (modelstore.check_dir, modelstore.ensure_dir):
        with pytest.raises(ModelStoreError, match="is not a directory") as raised:
            look()
        assert raised.value.reason == "not_private"
    assert modelstore.state(row) == "missing"
    assert modelstore.verify(row) is False
    assert place.read_bytes() == b"not a folder"

    place.unlink()
    place.symlink_to(home / "nowhere")  # a link that leads nowhere: nothing is made behind it
    with pytest.raises(ModelStoreError) as raised:
        modelstore.ensure_dir()
    assert raised.value.reason == "no_folder"
    assert not (home / "nowhere").exists()


def test_the_folder_may_be_a_link_to_a_private_folder_as_a_store_may(home: Path, row: Row) -> None:
    # The owner may keep gigabytes on another disk. What the link leads to is what is checked.
    real = home / "another-disk"
    real.mkdir(mode=0o700)
    paths.models_dir().parent.mkdir(parents=True)
    paths.models_dir().symlink_to(real, target_is_directory=True)
    assert modelstore.ensure_dir() == paths.models_dir()
    put(row)
    assert modelstore.state(row) == "present"
    real.chmod(0o755)
    assert modelstore.state(row) == "wrong"


def test_the_stores_key_file_has_the_name_this_module_looks_for() -> None:
    assert modelstore._KEYSLOT_NAME == store.KEYSLOT_NAME


@pytest.mark.parametrize("where", ["in the folder", "beside the folder"])
def test_a_vaults_folder_holds_no_model_files(folder: Path, row: Row, where: str) -> None:
    # "Every file outside run/ is a sealed file": a model, its note and check.json are not.
    put(row)
    assert modelstore.verify(row) is True
    holder = folder if where == "in the folder" else folder.parent
    (holder / store.KEYSLOT_NAME).write_bytes(b"a vault's key file")
    for look in (modelstore.check_dir, modelstore.ensure_dir):
        with pytest.raises(ModelStoreError, match="holds a vault; model files are kept outside"):
            look()
    with pytest.raises(ModelStoreError) as raised:
        modelstore.write_note(row, "file")
    assert raised.value.reason == "in_a_vault"
    with pytest.raises(ModelStoreError) as raised:
        modelstore.adopt(row, modelstore.file_path(row))
    assert raised.value.reason == "in_a_vault"
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False
    assert not modelstore.note_path(row).exists()


# -- whether the file is there --------------------------------------------------------------


def test_nothing_there_is_missing_also_without_a_folder(home: Path, row: Row) -> None:
    assert not paths.models_dir().exists()
    assert modelstore.state(row) == "missing"
    assert modelstore.verify(row) is False
    assert not paths.models_dir().exists()  # looking makes nothing
    modelstore.ensure_dir()
    assert modelstore.state(row) == "missing"
    assert modelstore.verify(row) is False


def test_only_a_part_is_arriving(folder: Path, row: Row) -> None:
    modelstore.part_path(row).write_bytes(BODY[:100])
    assert modelstore.state(row) == "arriving"
    assert modelstore.verify(row) is False
    # A part of the whole size is still a part: only the name says that it was checked.
    modelstore.part_path(row).write_bytes(BODY)
    assert modelstore.state(row) == "arriving"
    assert modelstore.verify(row) is False


def test_the_right_size_and_hash_is_present_and_verified(folder: Path, row: Row) -> None:
    put(row)
    assert modelstore.state(row) == "present"
    calls: list[tuple[int, int]] = []
    assert modelstore.verify(row, lambda done, size: calls.append((done, size))) is True
    assert calls == [(len(BODY), len(BODY))]
    # A part beside a complete file changes nothing: the file is what counts.
    modelstore.part_path(row).write_bytes(b"left over")
    assert modelstore.state(row) == "present"
    assert modelstore.STATES == ("missing", "arriving", "wrong", "present")


def test_verifying_reads_the_file_in_blocks(
    folder: Path, row: Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(modelstore, "_BLOCK", 1000)
    put(row)
    calls: list[tuple[int, int]] = []
    assert modelstore.verify(row, lambda done, size: calls.append((done, size))) is True
    assert [done for done, _ in calls] == [1000, 2000, 3000, 4000, 5000, 5120]
    assert {size for _, size in calls} == {5120}


def test_one_flipped_byte_is_present_to_a_look_and_fails_the_hash(folder: Path, row: Row) -> None:
    # The look does not read the file (R11). The hash does, and so does the process that
    # loads the file, at every start.
    put(row, flipped(BODY))
    assert modelstore.state(row) == "present"
    assert modelstore.verify(row) is False
    put(row, flipped(BODY, at=0))
    assert modelstore.verify(row) is False
    put(row, flipped(BODY, at=len(BODY) - 1))
    assert modelstore.verify(row) is False
    put(row)
    assert modelstore.verify(row) is True


@pytest.mark.parametrize("body", [BODY[:-1], BODY + b"\x00", b""])
def test_another_size_is_wrong(folder: Path, row: Row, body: bytes) -> None:
    put(row, body)
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False


def test_a_link_in_the_files_place_is_wrong_and_is_not_read(
    folder: Path, row: Row, home: Path
) -> None:
    real = home / "the-real-file.gguf"
    real.write_bytes(BODY)
    real.chmod(0o600)
    modelstore.file_path(row).symlink_to(real)
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False

    modelstore.file_path(row).unlink()
    modelstore.file_path(row).symlink_to(home / "nothing-there")
    assert modelstore.state(row) == "wrong"  # a link that leads nowhere is still not "missing"
    assert modelstore.verify(row) is False


def test_what_is_no_plain_file_is_wrong(folder: Path, row: Row) -> None:
    modelstore.file_path(row).mkdir()
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False
    modelstore.file_path(row).rmdir()
    os.mkfifo(modelstore.file_path(row))  # verifying must not wait for somebody to write
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666, 0o660])
def test_a_file_others_can_write_is_wrong(folder: Path, row: Row, mode: int) -> None:
    put(row, mode=mode)
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False


@pytest.mark.parametrize("mode", [0o600, 0o400, 0o644, 0o444])
def test_a_file_others_can_only_read_is_present(folder: Path, row: Row, mode: int) -> None:
    # It is a public file. What matters is who can change it.
    put(row, mode=mode)
    assert modelstore.state(row) == "present"
    assert modelstore.verify(row) is True


def test_a_file_of_another_user_is_wrong(
    folder: Path, row: Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(row)
    real = os.stat(folder)
    me = os.geteuid()
    monkeypatch.setattr(modelstore.os, "geteuid", lambda: me + 1)
    # The folder is this user's in this test; only the file is somebody else's.
    monkeypatch.setattr(modelstore, "_folder_fault", lambda path: None)
    assert os.stat(folder).st_uid == real.st_uid
    assert modelstore.state(row) == "wrong"
    assert modelstore.verify(row) is False


def test_the_state_is_decided_each_time_and_nothing_is_remembered(folder: Path, row: Row) -> None:
    seen = [modelstore.state(row)]
    modelstore.part_path(row).write_bytes(BODY[:10])
    seen.append(modelstore.state(row))
    os.replace(modelstore.part_path(row), modelstore.file_path(row))
    seen.append(modelstore.state(row))
    put(row)
    seen.append(modelstore.state(row))
    modelstore.file_path(row).unlink()
    seen.append(modelstore.state(row))
    assert seen == ["missing", "arriving", "wrong", "present", "missing"]


def test_a_note_decides_nothing(folder: Path, row: Row) -> None:
    modelstore.write_note(row, "download")
    assert modelstore.read_note(row) is not None
    assert modelstore.state(row) == "missing"  # a note alone is no file
    assert modelstore.verify(row) is False
    put(row, flipped(BODY))
    assert modelstore.verify(row) is False  # and it vouches for no bytes
    modelstore.note_path(row).unlink()
    put(row)
    assert modelstore.state(row) == "present"  # nor is a file without a note any less there
    assert modelstore.verify(row) is True


def test_two_rows_do_not_see_each_others_files(folder: Path, row: Row) -> None:
    other = made_up_row(BODY[::-1], ident="another.q8")
    put(row)
    assert modelstore.state(row) == "present"
    assert modelstore.state(other) == "missing"
    modelstore.part_path(other).write_bytes(b"x")
    assert modelstore.state(other) == "arriving"
    assert modelstore.state(row) == "present"


# -- taking a file the owner names ----------------------------------------------------------


@pytest.fixture
def source(home: Path) -> Path:
    path = home / "Downloads" / "from-a-stick.gguf"
    path.parent.mkdir()
    path.write_bytes(BODY)
    return path


def test_a_right_file_is_copied_in_and_the_note_written(home: Path, row: Row, source: Path) -> None:
    assert not paths.models_dir().exists()
    calls: list[tuple[int, int]] = []
    before = datetime.now(timezone.utc).replace(microsecond=0)
    taken = modelstore.adopt(row, source, lambda done, size: calls.append((done, size)))
    assert taken == modelstore.file_path(row)
    assert taken.read_bytes() == BODY
    assert mode_of(taken) == 0o600
    assert mode_of(taken.parent) == 0o700
    assert calls == [(len(BODY), len(BODY))]
    assert modelstore.state(row) == "present"
    assert modelstore.verify(row) is True
    assert names_in(taken.parent) == ["made-up.q4.gguf", "made-up.q4.gguf.json"]

    # Copied: the owner's file stays where it was and is another file than ours.
    assert source.read_bytes() == BODY
    assert not source.is_symlink()
    assert not taken.is_symlink()
    assert os.stat(source).st_ino != os.stat(taken).st_ino
    assert os.stat(taken).st_nlink == 1

    note = modelstore.read_note(row)
    assert note is not None
    assert list(note) == ["format", "row", "bytes", "sha256", "fetched", "how"]
    assert note["format"] == 1
    assert note["row"] == "made-up.q4"
    assert note["bytes"] == len(BODY)
    assert note["sha256"] == hashlib.sha256(BODY).hexdigest()
    assert note["how"] == "file"
    assert isinstance(note["fetched"], str)
    fetched = datetime.strptime(note["fetched"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert before <= fetched <= before + timedelta(minutes=5)


def test_a_file_is_copied_in_blocks(
    home: Path, row: Row, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(modelstore, "_BLOCK", 1024)
    calls: list[tuple[int, int]] = []
    taken = modelstore.adopt(row, source, lambda done, size: calls.append((done, size)))
    assert taken.read_bytes() == BODY
    assert calls == [(1024 * n, 5120) for n in range(1, 6)]


@pytest.mark.parametrize("at", [0, 2000, len(BODY) - 1])
def test_a_file_with_one_changed_byte_is_refused_and_leaves_nothing(
    folder: Path, row: Row, source: Path, at: int
) -> None:
    source.write_bytes(flipped(BODY, at))
    with pytest.raises(ModelStoreError, match="is not the file that was measured") as raised:
        modelstore.adopt(row, source)
    assert raised.value.reason == "not_the_file"
    assert str(source) in str(raised.value)
    assert names_in(folder) == []
    assert modelstore.state(row) == "missing"
    assert source.read_bytes() == flipped(BODY, at)  # the owner's file is not touched


@pytest.mark.parametrize("body", [BODY[:-1], BODY + b"more", b""])
def test_a_source_of_another_size_is_refused_before_a_byte_is_copied(
    home: Path, row: Row, source: Path, body: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    source.write_bytes(body)

    def never(*args: object, **kwargs: object) -> int:
        raise AssertionError("a byte was read or written")

    monkeypatch.setattr(modelstore, "_copy", never)
    monkeypatch.setattr(modelstore, "_take_part", never)
    with pytest.raises(ModelStoreError) as raised:
        modelstore.adopt(row, source)
    assert raised.value.reason == "not_the_file"
    assert not paths.models_dir().exists()  # not even the folder was made for it


def test_a_source_that_grows_while_it_is_copied_is_refused(
    folder: Path, row: Row, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(modelstore, "_BLOCK", 1024)
    seen: list[int] = []

    def grow(done: int, size: int) -> None:
        if not seen:
            with open(source, "ab") as more:
                more.write(b"appended while the copy ran")
        seen.append(done)

    with pytest.raises(ModelStoreError) as raised:
        modelstore.adopt(row, source, grow)
    assert raised.value.reason == "not_the_file"
    assert names_in(folder) == []


def test_what_cannot_be_read_as_a_file_is_no_source(folder: Path, row: Row, home: Path) -> None:
    with pytest.raises(ModelStoreError, match="cannot be read") as raised:
        modelstore.adopt(row, home / "no-such-file.gguf")
    assert raised.value.reason == "no_source"
    with pytest.raises(ModelStoreError, match="is not a file") as raised:
        modelstore.adopt(row, home)
    assert raised.value.reason == "no_source"
    pipe = home / "a-pipe"
    os.mkfifo(pipe)  # must not wait for somebody to write into it
    with pytest.raises(ModelStoreError, match="is not a file") as raised:
        modelstore.adopt(row, pipe)
    assert raised.value.reason == "no_source"
    assert names_in(folder) == []


def test_a_link_the_owner_names_is_followed_and_the_copy_is_no_link(
    folder: Path, row: Row, source: Path, home: Path
) -> None:
    link = home / "a-link.gguf"
    link.symlink_to(source)
    taken = modelstore.adopt(row, str(link))
    assert not taken.is_symlink()
    assert taken.read_bytes() == BODY
    assert modelstore.verify(row) is True


def test_a_wrong_file_and_an_old_part_are_replaced(folder: Path, row: Row, source: Path) -> None:
    put(row, b"another file under the same name")
    modelstore.part_path(row).write_bytes(b"what a broken download left" * 400)
    assert modelstore.state(row) == "wrong"
    modelstore.adopt(row, source)
    assert modelstore.verify(row) is True
    assert names_in(folder) == ["made-up.q4.gguf", "made-up.q4.gguf.json"]


def test_a_link_in_the_files_place_is_replaced_and_not_written_through(
    folder: Path, row: Row, source: Path, home: Path
) -> None:
    victim = home / "somebody-elses.bin"
    victim.write_bytes(b"keep me")
    modelstore.file_path(row).symlink_to(victim)
    taken = modelstore.adopt(row, source)
    assert not taken.is_symlink()
    assert victim.read_bytes() == b"keep me"
    assert modelstore.verify(row) is True


def test_a_folder_in_the_files_place_is_in_the_way_and_nothing_is_left(
    folder: Path, row: Row, source: Path
) -> None:
    modelstore.file_path(row).mkdir()
    with pytest.raises(ModelStoreError, match="could not be written") as raised:
        modelstore.adopt(row, source)
    assert raised.value.reason == "not_written"
    assert names_in(folder) == ["made-up.q4.gguf"]
    assert modelstore.file_path(row).is_dir()


@pytest.mark.parametrize("body", [BODY, flipped(BODY)])
def test_the_part_of_a_download_is_no_file_to_take_and_is_not_emptied(
    folder: Path, row: Row, body: bytes
) -> None:
    # Named as the source, the part would be emptied for the copy before a byte of it is read.
    part = modelstore.part_path(row)
    part.write_bytes(body)
    for named in (part, folder / "a-link-to-the-part"):
        if named != part:
            named.symlink_to(part)
        with pytest.raises(ModelStoreError, match="is the part of a download") as raised:
            modelstore.adopt(row, named)
        assert raised.value.reason == "no_source"
        assert part.read_bytes() == body
    assert modelstore.state(row) == "arriving"


def test_a_link_in_the_parts_place_is_refused_and_not_written_through(
    folder: Path, row: Row, source: Path, home: Path
) -> None:
    victim = home / "somebody-elses.bin"
    victim.write_bytes(b"keep me")
    modelstore.part_path(row).symlink_to(victim)
    with pytest.raises(ModelStoreError, match="is not a plain file; remove it") as raised:
        modelstore.adopt(row, source)
    assert raised.value.reason == "not_written"
    assert victim.read_bytes() == b"keep me"
    assert modelstore.part_path(row).is_symlink()
    assert modelstore.state(row) == "arriving"


def test_too_little_disk_is_said_before_a_byte_is_copied(
    folder: Path, row: Row, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Usage:
        free = len(BODY) - 1

    asked: list[Path] = []

    def usage(path: Path) -> Usage:
        asked.append(Path(path))
        return Usage()

    monkeypatch.setattr(modelstore.shutil, "disk_usage", usage)
    monkeypatch.setattr(modelstore, "_copy", lambda *args: pytest.fail("a byte was copied"))
    with pytest.raises(ModelStoreError, match="not enough free disk") as raised:
        modelstore.adopt(row, source)
    assert raised.value.reason == "disk_full"
    assert raised.value.need == len(BODY)
    assert asked == [folder]
    assert names_in(folder) == []


def test_a_disk_that_fills_while_copying_leaves_nothing(
    folder: Path, row: Row, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*args: object) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(modelstore, "_copy", full)
    with pytest.raises(ModelStoreError) as raised:
        modelstore.adopt(row, source)
    assert raised.value.reason == "disk_full"
    assert raised.value.need == len(BODY)
    assert names_in(folder) == []

    def broken(*args: object) -> int:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(modelstore, "_copy", broken)
    with pytest.raises(ModelStoreError, match="could not be written") as raised:
        modelstore.adopt(row, source)
    assert raised.value.reason == "not_written"
    assert raised.value.need == 0
    assert names_in(folder) == []


def test_a_copy_that_is_interrupted_leaves_nothing(
    folder: Path, row: Row, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(modelstore, "_BLOCK", 1024)

    def stop(done: int, size: int) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        modelstore.adopt(row, source, stop)
    assert names_in(folder) == []


def test_a_part_that_a_download_is_writing_is_left_alone(
    folder: Path, row: Row, source: Path
) -> None:
    # The download holds a lock on its part for as long as it writes. A copy that came in
    # between would otherwise be written into by the download, or give its name to a mix.
    downloading = fetch._Part(modelstore.part_path(row))
    downloading.open(create=True)
    downloading.write(BODY[:1000])
    try:
        with pytest.raises(ModelStoreError, match="another program is writing") as raised:
            modelstore.adopt(row, source)
        assert raised.value.reason == "busy"
        assert modelstore.part_path(row).read_bytes() == BODY[:1000]
        assert modelstore.state(row) == "arriving"
    finally:
        downloading.close()
    assert modelstore.adopt(row, source).read_bytes() == BODY


def test_a_download_does_not_write_into_a_part_that_is_being_copied(folder: Path, row: Row) -> None:
    held = modelstore._take_part(modelstore.part_path(row))
    try:
        with pytest.raises(fetch.FetchError) as raised:
            fetch._Part(modelstore.part_path(row)).open(create=False)
        assert raised.value.code == "stopped"
        assert raised.value.detail == "another program is writing the part file"
    finally:
        os.close(held)
    opened = fetch._Part(modelstore.part_path(row))
    assert opened.open(create=False) is True
    opened.close()


def test_a_part_that_got_its_name_meanwhile_is_not_written_into(
    folder: Path, row: Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Between opening the part and getting its lock, the download that held the lock may have
    # finished and renamed that very file. What was opened is then the finished model.
    part = modelstore.part_path(row)
    part.write_bytes(BODY)

    def finish_first(descriptor: int) -> bool:
        os.replace(part, modelstore.file_path(row))
        return True

    monkeypatch.setattr(modelstore, "_alone", finish_first)
    with pytest.raises(ModelStoreError) as raised:
        modelstore._take_part(part)
    assert raised.value.reason == "busy"
    assert modelstore.file_path(row).read_bytes() == BODY

    # The same when a third program has begun a new part under the old name by then.
    modelstore.file_path(row).unlink()
    part.write_bytes(BODY)

    def finish_and_begin_again(descriptor: int) -> bool:
        os.replace(part, modelstore.file_path(row))
        part.write_bytes(b"a new part")
        return True

    monkeypatch.setattr(modelstore, "_alone", finish_and_begin_again)
    with pytest.raises(ModelStoreError) as raised:
        modelstore._take_part(part)
    assert raised.value.reason == "busy"
    assert modelstore.file_path(row).read_bytes() == BODY
    assert part.read_bytes() == b"a new part"


# -- the note -------------------------------------------------------------------------------


def test_the_note_says_which_file_since_when_and_how(folder: Path, row: Row) -> None:
    assert modelstore.read_note(row) is None
    when = datetime(2026, 11, 26, 19, 0, 0, tzinfo=timezone(timedelta(hours=1)))
    modelstore.write_note(row, "download", when=when)
    path = modelstore.note_path(row)
    assert mode_of(path) == 0o600
    assert json.loads(path.read_text(encoding="ascii")) == {
        "format": 1,
        "row": "made-up.q4",
        "bytes": 5120,
        "sha256": hashlib.sha256(BODY).hexdigest(),
        "fetched": "2026-11-26T18:00:00Z",
        "how": "download",
    }
    assert modelstore.read_note(row) == json.loads(path.read_text(encoding="ascii"))
    assert modelstore.HOWS == ("download", "file")
    assert names_in(folder) == [path.name]  # written in one step: no temporary file is left

    modelstore.write_note(row, "file", when=when)  # a second note replaces the first
    read = modelstore.read_note(row)
    assert read is not None
    assert read["how"] == "file"
    with pytest.raises(ValueError, match="how must be one of"):
        modelstore.write_note(row, "by hand")


def test_a_note_that_cannot_be_written_does_not_fail_the_adoption_of_a_verified_file(
    folder: Path, row: Row, source: Path
) -> None:
    """Decision L4.8: the file is there and verified, and the note decides nothing."""
    modelstore.note_path(row).mkdir()  # nothing can be written under the note's name
    (modelstore.note_path(row) / "in-the-way").write_text("x", encoding="utf-8")
    with pytest.raises(ModelStoreError) as raised:
        modelstore.write_note(row, "file")
    assert raised.value.reason == "not_written"
    assert modelstore.leave_note(row, "file") is False

    assert modelstore.adopt(row, source) == modelstore.file_path(row)
    assert modelstore.state(row) == "present"
    assert modelstore.verify(row) is True
    assert modelstore.read_note(row) is None
    assert not modelstore.part_path(row).exists()
    assert source.read_bytes() == BODY
    # Where the note can be written, it is, and that is said.
    (modelstore.note_path(row) / "in-the-way").unlink()
    modelstore.note_path(row).rmdir()
    assert modelstore.leave_note(row, "file") is True
    assert modelstore.read_note(row) is not None


def test_a_link_in_the_notes_place_is_replaced_and_not_written_through(
    folder: Path, row: Row, home: Path
) -> None:
    victim = home / "somebody-elses.json"
    victim.write_text("keep me", encoding="utf-8")
    modelstore.note_path(row).symlink_to(victim)
    modelstore.write_note(row, "download")
    assert not modelstore.note_path(row).is_symlink()
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert modelstore.read_note(row) is not None


def test_a_note_is_written_into_a_private_folder_only(home: Path, row: Row) -> None:
    with pytest.raises(ModelStoreError) as raised:
        modelstore.write_note(row, "download")
    assert raised.value.reason == "no_folder"
    assert not paths.models_dir().exists()
    folder = modelstore.ensure_dir()
    folder.chmod(0o755)
    with pytest.raises(ModelStoreError) as raised:
        modelstore.write_note(row, "download")
    assert raised.value.reason == "not_private"
    assert names_in(folder) == []


def note_with(row: Row, changes: Mapping[str, object] = MappingProxyType({})) -> None:
    note: dict[str, object] = {
        "format": 1,
        "row": row.id,
        "bytes": row.file.bytes,
        "sha256": row.file.sha256,
        "fetched": "2026-11-26T18:00:00Z",
        "how": "download",
    }
    for key, value in changes.items():
        if value is None:
            del note[key]
        else:
            note[key] = value
    modelstore.note_path(row).write_text(json.dumps(note), encoding="utf-8")


@pytest.mark.parametrize(
    "changes",
    [
        {"format": 2},
        {"format": True},
        {"format": 1.0},
        {"row": "another-row"},
        {"bytes": 5121},
        {"bytes": "5120"},
        {"sha256": "0" * 64},
        {"fetched": "yesterday"},
        {"fetched": 1795000000},
        {"fetched": "2026-11-26T18:00:00+01:00"},
        {"how": "by hand"},
        {"how": ["download"]},
        {"how": None},
        {"extra": "key"},
    ],
)
def test_a_note_of_another_form_or_about_another_file_is_no_note(
    folder: Path, row: Row, changes: dict[str, object]
) -> None:
    note_with(row)
    assert modelstore.read_note(row) is not None
    note_with(row, changes)
    assert modelstore.read_note(row) is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        '"a string"',
        '{"format": 1, "format": 1}',
        '{"format": NaN}',
        "{" + '"x": 1, ' * 2000 + '"y": 1}',
    ],
)
def test_a_note_that_is_no_strict_json_object_is_no_note(folder: Path, row: Row, text: str) -> None:
    modelstore.note_path(row).write_text(text, encoding="utf-8")
    assert modelstore.read_note(row) is None


def test_a_link_or_a_folder_in_the_notes_place_is_no_note(
    folder: Path, row: Row, home: Path
) -> None:
    note_with(row)
    real = home / "a-note.json"
    os.replace(modelstore.note_path(row), real)
    modelstore.note_path(row).symlink_to(real)
    assert modelstore.read_note(row) is None
    modelstore.note_path(row).unlink()
    modelstore.note_path(row).mkdir()
    assert modelstore.read_note(row) is None
    modelstore.note_path(row).rmdir()
    os.mkfifo(modelstore.note_path(row))
    assert modelstore.read_note(row) is None


# -- what the module is made of -------------------------------------------------------------


def imported_by(module: Any) -> set[str]:
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module or "")
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    return imported


def test_the_module_fetches_nothing_and_runs_no_engine() -> None:
    imported = imported_by(modelstore)
    ours = {name for name in imported if name.split(".")[0] == "wdva"}
    assert ours == {
        "wdva._util",
        "wdva._util.atomic_write",
        "wdva._util.strict_json_loads",
        "wdva.gate",
        "wdva.gate.paths",
        "wdva.gate.errors",
        "wdva.gate.errors.GateError",
        "wdva.gate.readers",
        "wdva.gate.readers.Row",
    }
    assert {name.split(".")[0] for name in imported - ours} <= {
        "__future__",
        "collections",
        "contextlib",
        "datetime",
        "errno",
        "fcntl",
        "hashlib",
        "json",
        "os",
        "pathlib",
        "re",
        "shutil",
        "stat",
    }
    source = Path(modelstore.__file__).read_text(encoding="utf-8")
    # No model file is parsed here: nothing knows the letters such a file starts with.
    assert "GGUF" not in source
    assert "environ" not in source  # and no variable moves the folder
    assert "getenv" not in source


def test_the_paths_module_still_touches_no_file() -> None:
    source = Path(paths.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "models_dir"
    )
    called = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
    }
    assert called == {"_data_home"}
