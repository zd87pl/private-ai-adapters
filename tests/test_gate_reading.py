"""The parent's side of the child that runs the answering model.

Most of it against a stand-in child that answers from a table
(``reader_stand_in.py``). The tests at the end start the real child with a real
model file; they are skipped where the engine is not installed, and unless
``WDVA_TEST_READER_MODEL`` names a GGUF file that has its row beside it as
``row.json``. Those five need a model that answers in words and run in no CI
job: they are a builder's tool, and ``test_gate_reader_engine.py`` covers the
same ground on the tiny model file of the repository.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.metadata
import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wdva.gate import enginesetup, reader_child, reading
from wdva.gate.reading import ReaderDied, ReaderProcess, ReaderRefused, ReaderTimeout

from . import reader_stand_in

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

Start = Callable[..., ReaderProcess]

ROW: dict[str, Any] = {
    "id": "a-row",
    "role": "reader",
    "file": {"name": "model.gguf", "bytes": 1234, "sha256": "ab" * 32},
    "tokens": {"markers": [[1, "<|user|>"], [2, "<|end|>"]], "text": [[7, "<word>"]]},
    "prompt": {"ends": ["<|end|>"]},
    "decoding": {"max_new_tokens": 80, "repeat_penalty": 1.0, "context_tokens": 4096},
}
PIECES = [["marker", "<|user|>"], ["text", "Passage A:\nRent is 5.\n\nQuestion: How much?"]]
ENGINE = {"0.3.38": {"llama_cpp/llama_cpp.py": "cd" * 32}}


@pytest.fixture(autouse=True)
def _fresh_engine_check() -> Iterator[None]:
    """Each test asks the child anew whether the engine is there."""
    reading.forget_engine_check()
    yield
    reading.forget_engine_check()


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Start]:
    """Start a stand-in child with a table; every one is ended when the test is over."""
    started: list[ReaderProcess] = []

    def start(table: dict[str, Any] | None = None, **more: Any) -> ReaderProcess:
        folder = tmp_path / f"table-{len(started)}"
        folder.mkdir()
        reader = ReaderProcess(argv=reader_stand_in.write_table(folder, table or {}), **more)
        started.append(reader)
        reader.start()
        return reader

    yield start
    for reader in started:
        reader.kill()
        reader.close()


def is_running(pid: int | None) -> bool:
    assert pid is not None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def ask(reader: ReaderProcess, **more: Any) -> dict[str, Any]:
    return reader.answer(PIECES, max_new_tokens=80, repeat_penalty=1.0, ends=["<|end|>"], **more)


# -- how the child is started ---------------------------------------------------------


CHILD_FILE = Path(reader_child.__file__).resolve()
IMPORTED = re.compile(r"^import time:\s+\d+ \|\s+\d+ \|\s+(\S+)\s*$", re.MULTILINE)
# The package, and the cipher library of the vaults under the two names it is installed as.
NOT_FOR_THE_CHILD = {"wdva", "Crypto", "Cryptodome"}


def test_the_real_command_is_isolated_and_names_the_childs_file_by_its_path() -> None:
    argv = reading.child_argv()
    assert argv[:5] == [sys.executable, "-I", "-S", "-X", "utf8"]
    assert len(argv) == 6
    assert "-m" not in argv
    assert os.path.isabs(argv[5])
    assert Path(argv[5]).resolve() == CHILD_FILE
    assert CHILD_FILE.name == "reader_child.py"
    assert CHILD_FILE.parent == Path(reading.__file__).resolve().parent
    # The stand-in is started with the same words.
    stand_in = reader_stand_in.command("table.json")
    assert stand_in[:5] == argv[:5]
    assert stand_in[6:] == ["table.json"]


def imported_by(command: list[str]) -> list[str]:
    """Every module a Python has imported when ``command --check`` ends, by Python's own listing."""
    done = subprocess.run(
        [command[0], "-X", "importtime", *command[1:], "--check"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=reading.child_environment(),
        timeout=120,
        check=False,
    )
    said = done.stderr.decode("utf-8", "replace")
    if "-m" in command and "No module named" in said:
        # The tree is on this run's own import path only. By the path of its file the
        # child starts all the same; by its name an isolated Python does not find it.
        pytest.skip("this package is not installed where an isolated Python finds it by name")
    # 0: the engine is installed; 1: it is not. Either way the child ran to its end.
    assert done.returncode in (0, 1), said[-2000:]
    report = reader_child.frame_object(done.stdout[4:])
    assert report["installed"] is (done.returncode == 0)
    return IMPORTED.findall(said)


def test_started_by_its_path_the_child_imports_nothing_of_the_package_or_the_cipher_library() -> (
    None
):
    """Decision L4.1: no code that handles a key is in the process that runs a model file.

    Python lists every module it imports. From the start of the process to the
    end of ``--check``, which looks for the engine, none is of this package and
    none of the cipher library.
    """
    names = imported_by(reading.child_argv())
    # The listing is this process's and reaches into the child's own lines.
    assert {"json", "struct", "importlib.metadata"} <= set(names)
    assert [name for name in names if name.split(".")[0] in NOT_FOR_THE_CHILD] == []
    assert [name for name in names if "reader_child" in name] == []


def test_started_by_its_module_name_the_child_would_hold_the_package() -> None:
    """The counterpart: the listing does show the package where Python imports it."""
    by_name = [sys.executable, "-I", "-X", "utf8", "-m", "wdva.gate.reader_child"]
    names = imported_by(by_name)
    assert {"wdva", "wdva.gate"} <= set(names)


def a_venv(folder: Path) -> tuple[Path, Path]:
    """A fresh environment of this Python without pip: its interpreter and its package folder."""
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(folder)], check=True, timeout=120
    )
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    found = subprocess.run(
        [str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return python, Path(found.stdout.strip())


def test_no_pth_file_of_the_environment_runs_in_the_child(tmp_path: Path) -> None:
    """A .pth file's import lines run before a program's first line, unless -S says no.

    A package that an installer took without comparing its hash could bring
    such a file; the child hashes the engine's files, but that code would have
    run before the hashing, and so is kept from running at all.
    """
    python, packages = a_venv(tmp_path / "env")
    ran = tmp_path / "ran"
    line = f"import pathlib; pathlib.Path({str(ran)!r}).write_text('ran')\n"
    (packages / "zz_planted.pth").write_text(line, encoding="utf-8")
    # The planted file does run in an isolated Python of that environment...
    subprocess.run([str(python), "-I", "-c", "pass"], check=True, timeout=120)
    assert ran.exists()
    ran.unlink()

    done = subprocess.run(
        [str(python), *reading.child_argv()[1:], "--check"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=reading.child_environment(),
        timeout=120,
        check=False,
    )
    # ...and not in the child, which still ran to its end: no engine in that environment.
    assert done.returncode == 1, done.stderr[-2000:]
    assert reader_child.frame_object(done.stdout[4:])["installed"] is False
    assert not ran.exists()


def test_the_child_looks_for_packages_where_the_installer_puts_them() -> None:
    """Without the site module the child finds the folders itself: the same ones."""
    code = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('child', sys.argv[1])\n"
        "child = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(child)\n"
        "print(json.dumps(child.package_folders()))\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code, str(CHILD_FILE)],
        capture_output=True,
        text=True,
        env=reading.child_environment(),
        timeout=120,
        check=True,
    )
    seen = json.loads(done.stdout)
    wanted = [folder for folder in enginesetup.package_folders() if os.path.isdir(folder)]
    assert wanted
    assert [folder for folder in wanted if folder not in seen] == []


def test_the_folder_of_the_childs_file_is_not_on_its_import_path(tmp_path: Path) -> None:
    """So no file that lies beside the child is imported in the place of a module it asks for."""
    script = tmp_path / "folder" / "script.py"
    script.parent.mkdir()
    script.write_text("import json, sys\nprint(json.dumps(sys.path))\n", encoding="utf-8")
    (script.parent / "json.py").write_text("raise SystemExit(9)\n", encoding="utf-8")
    argv = reading.child_argv()
    done = subprocess.run(
        [*argv[:-1], str(script)],
        capture_output=True,
        text=True,
        cwd=script.parent,
        env=reading.child_environment(),
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    path = [os.path.realpath(entry or ".") for entry in json.loads(done.stdout)]
    assert os.path.realpath(script.parent) not in path


def test_the_child_gets_six_names_and_nothing_of_the_store(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WDVA_PASSPHRASE", "must not travel")
    monkeypatch.setenv("WDVA_GATE_STORE", "/somewhere/the-store")
    monkeypatch.setenv("SOME_API_KEY", "sk-must-not-travel-either")
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
    monkeypatch.setenv("LLAMA_CPP_LIB_PATH", "/other/libraries")
    monkeypatch.setenv("GGML_BACKEND_PATH", "/other/backends")
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.setenv("HOME", "/home/someone")
    monkeypatch.setenv("LANG", "pl_PL.UTF-8")
    monkeypatch.setenv("TMPDIR", "/somewhere/tmp")
    seen = start().info()
    environment = seen["environment"]
    wanted = {"PATH", "HOME", "LANG", "TMPDIR", "HF_HUB_OFFLINE", "GGML_NO_BACKTRACE"}
    assert wanted <= set(environment)
    # Two names a system can add by itself to any process it starts.
    assert set(environment) <= wanted | {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    assert environment["HOME"] == "/home/someone"
    assert environment["LANG"] == "pl_PL.UTF-8"
    assert environment["TMPDIR"] == "/somewhere/tmp"
    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["GGML_NO_BACKTRACE"] == "1"
    assert environment["PATH"] == os.environ["PATH"]
    everything = json.dumps(seen)
    assert "must-not-travel" not in everything
    assert "must not travel" not in everything
    assert "the-store" not in everything
    assert not [word for word in seen["argv"] if "store" in word]


def test_a_name_the_parent_does_not_have_is_not_made_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.delenv("LANG", raising=False)
    environment = reading.child_environment()
    assert "TMPDIR" not in environment
    assert "LANG" not in environment
    assert environment["HF_HUB_OFFLINE"] == "1"
    assert environment["GGML_NO_BACKTRACE"] == "1"


def test_the_file_limit_and_a_wrapper_are_part_of_the_command(start: Start) -> None:
    plain = start().info()["argv"]
    assert plain[2:] == []
    assert start(file_limit=False).info()["argv"][2:] == ["--no-fsize-limit"]
    wrapped = start(wrapper=["/usr/bin/env", "A_NAME_OF_THE_WRAPPER=1"]).info()
    assert wrapped["environment"]["A_NAME_OF_THE_WRAPPER"] == "1"
    assert wrapped["argv"][0] == plain[0]
    assert len(wrapped["argv"]) == 2


# -- one request, one reply -------------------------------------------------------------


def test_a_full_exchange_and_a_clean_end(start: Start) -> None:
    reader = start({"answers": {"How much?": {"text": "The rent is 5.", "tokens_written": 5}}})
    assert reader.alive()
    info = reader.info()
    assert info["version"] == "0.3.38"
    assert "ok" not in info
    loaded = reader.load(ROW, "/models/model.gguf", engine_line="offloaded %d/%d layers to GPU")
    assert loaded["gpu_layers"] == [33, 33]
    assert loaded["through"] == "descriptor"
    assert reader.tokens(PIECES)["ids"] == [1, 2, 3]
    assert reader.tokens(PIECES, back=True)["text"] == PIECES[1][1]
    answer = ask(reader)
    assert answer["text"] == "The rent is 5."
    assert answer["tokens_written"] == 5
    assert answer["cut"] is False
    assert reader.mem() == {"peak_resident_bytes": 4 * 1024**3, "footprint_bytes": "not known"}
    assert reader.info()["requests"] == [
        "info",
        "load",
        "tokens",
        "tokens",
        "answer",
        "mem",
        "info",
    ]
    pid = reader.pid
    reader.close()
    assert reader.returncode == 0
    assert not reader.alive()
    assert not is_running(pid)
    reader.close()  # a second time changes nothing
    assert reader.returncode == 0


def test_a_reader_is_a_context_that_starts_and_ends_its_child(tmp_path: Path) -> None:
    with ReaderProcess(argv=reader_stand_in.write_table(tmp_path, {})) as reader:
        assert reader.mem()["footprint_bytes"] == "not known"
        pid = reader.pid
    assert reader.returncode == 0
    assert not is_running(pid)


@pytest.mark.parametrize("shape", ["a mapping", "an object"])
def test_load_builds_its_request_from_the_row(shape: str, start: Start) -> None:
    row: Any = ROW
    if shape == "an object":
        row = SimpleNamespace(
            role="reader",
            file=SimpleNamespace(bytes=1234, sha256="ab" * 32),
            tokens=SimpleNamespace(
                markers=((1, "<|user|>"), (2, "<|end|>")), text=((7, "<word>"),)
            ),
            decoding=SimpleNamespace(context_tokens=4096),
        )
    reader = start({"echo": True}, engine=ENGINE)
    request = reader.load(row, Path("/models/model.gguf"), engine_line="offloaded %d/%d")["request"]
    assert request == {
        "op": "load",
        "path": "/models/model.gguf",
        "bytes": 1234,
        "sha256": "ab" * 32,
        "role": "reader",
        "context": 4096,
        "markers": [[1, "<|user|>"], [2, "<|end|>"]],
        "text": [[7, "<word>"]],
        "vocab_only": False,
        "engine_line": "offloaded %d/%d",
        "engine": ENGINE,
    }
    request = reader.load(row, "/models/model.gguf", vocab_only=True)["request"]
    assert request["vocab_only"] is True
    assert "engine_line" not in request


def test_the_engines_list_travels_with_info_and_load_only(start: Start) -> None:
    reader = start({"echo": True}, engine=ENGINE)
    info = reader.info()
    assert info["engine_versions"] == ["0.3.38"]
    assert info["request"] == {"op": "info", "engine": ENGINE}
    assert reader.tokens(PIECES)["request"] == {"op": "tokens", "pieces": PIECES, "back": False}
    assert ask(reader)["request"] == {
        "op": "answer",
        "pieces": PIECES,
        "max_new_tokens": 80,
        "repeat_penalty": 1.0,
        "ends": ["<|end|>"],
    }
    assert reader.mem()["request"] == {"op": "mem"}
    without = start({"echo": True})
    assert without.info()["engine_versions"] is None
    assert "engine" not in without.load(ROW, "/models/model.gguf")["request"]


def test_a_row_made_for_a_test_may_leave_its_role_out(start: Start) -> None:
    row = {key: value for key, value in ROW.items() if key != "role"}
    assert start({"echo": True}).load(row, "/m.gguf")["request"]["role"] == "reader"


@pytest.mark.parametrize("missing", ["file", "tokens", "decoding"])
def test_a_row_without_a_part_is_a_bad_request_and_nothing_is_sent(
    missing: str, start: Start
) -> None:
    reader = start()
    row = {key: value for key, value in ROW.items() if key != missing}
    with pytest.raises(ReaderRefused) as caught:
        reader.load(row, "/models/model.gguf")
    assert caught.value.code == "bad_request"
    assert reader.info()["requests"] == ["info"]


def test_a_request_too_long_for_a_frame_is_refused_here(start: Start) -> None:
    reader = start()
    with pytest.raises(ReaderRefused) as caught:
        reader.tokens([["text", "x" * (reader_child.MAX_FRAME_BYTES + 1)]])
    assert caught.value.code == "bad_request"
    with pytest.raises(ReaderRefused):
        reader.tokens([["text", "\ud800"]])
    with pytest.raises(ReaderRefused):
        reader.tokens([["text"]])
    assert reader.alive()
    assert reader.info()["requests"] == ["info"]


@pytest.mark.parametrize(
    "reply",
    [
        {"text": "<think>The lease says 5.</think>The rent is 5.", "markers_written": ["<think>"]},
        {"text": "The rent is five hundred and", "cut": True, "tokens_written": 80},
        {"text": "The rent is 5.", "marker_in_text": True},
        {"text": "Zażółć gęślą jaźń \u2028 \x00 \U0001f512", "markers_written": []},
    ],
)
def test_what_the_child_reports_passes_through_unchanged(
    reply: dict[str, Any], start: Start
) -> None:
    answer = ask(start({"answers": {"How much?": reply}}))
    wanted = {**reader_stand_in.DEFAULTS["answer"], **reply}
    assert answer == wanted


def test_not_known_stands_where_a_number_would(start: Start) -> None:
    table = {"load": {"gpu_layers": "not known", "gpu_limit": "not known"}}
    loaded = start(table).load(ROW, "/models/model.gguf")
    assert loaded["gpu_layers"] == reading.NOT_KNOWN == "not known"
    assert loaded["gpu_limit"] == "not known"


# -- when the child does not answer as it should ------------------------------------------


def test_a_child_that_never_answers_is_ended_at_the_deadline(start: Start) -> None:
    reader = start({"behaviour": {"answer": {"never_answer": True}}})
    assert reader.mem()
    pid = reader.pid
    began = time.monotonic()
    with pytest.raises(ReaderTimeout) as caught:
        ask(reader, timeout=1.0)
    assert time.monotonic() - began < 2.0
    assert caught.value.code == "timeout"
    assert caught.value.args == ("timeout",)
    assert not is_running(pid)
    assert not reader.alive()
    with pytest.raises(ReaderDied):
        reader.mem()


def test_a_child_that_does_not_read_is_ended_at_the_deadline(start: Start) -> None:
    reader = start({"never_read": True})
    pid = reader.pid
    began = time.monotonic()
    with pytest.raises(ReaderTimeout):
        reader.tokens([["text", "x" * (1024 * 1024)]], timeout=1.0)  # more than a pipe holds
    assert time.monotonic() - began < 2.0
    assert not is_running(pid)


def test_a_slow_answer_inside_its_deadline_arrives(start: Start) -> None:
    reader = start({"answers": {"How much?": {"text": "late but there", "seconds": 0.5}}})
    began = time.monotonic()
    assert ask(reader, timeout=30.0)["text"] == "late but there"
    assert time.monotonic() - began >= 0.5


def test_a_first_start_on_a_mac_is_given_a_minute() -> None:
    # On the CI's Mac runners a fresh child took more than 20 s to answer its first
    # info (the engine's files are hashed and its GPU code is started first): the
    # default, the check's own deadline and the app's question all leave room for it.
    from wdva.gate import check
    from wdva.gate.app import answering

    default = inspect.signature(ReaderProcess.info).parameters["timeout"].default
    assert default == reading.INFO_SECONDS >= 60.0
    assert check.INFO_SECONDS == reading.INFO_SECONDS
    assert answering.ASK_SECONDS > reading.INFO_SECONDS


def test_a_child_that_dies_is_not_started_again(start: Start) -> None:
    reader = start({"behaviour": {"answer": {"die_after_request": True}}})
    assert reader.mem()
    pid = reader.pid
    with pytest.raises(ReaderDied) as caught:
        ask(reader)
    assert caught.value.code == "died"
    assert caught.value.args == ("died",)
    assert not reader.alive()
    assert not is_running(pid)
    for call in (reader.mem, reader.info, lambda: ask(reader), reader.start):
        with pytest.raises(ReaderDied):
            call()
    assert reader.pid == pid
    assert reader.returncode == 1


@pytest.mark.parametrize(
    "behaviour",
    [
        {"rubbish_on_fd1": True},
        {"rubbish_frame": "list"},
        {"rubbish_frame": "length"},
        {"rubbish_frame": "no_ok"},
    ],
)
def test_rubbish_from_the_child_ends_it(behaviour: dict[str, Any], start: Start) -> None:
    reader = start({"behaviour": {"answer": behaviour}})
    pid = reader.pid
    began = time.monotonic()
    with pytest.raises(ReaderDied):
        ask(reader, timeout=30.0)
    assert time.monotonic() - began < 10  # two gigabytes were announced; nobody waited for them
    assert not is_running(pid)
    assert not reader.alive()


PROMPT = "Passage A: the rent is 5, said the engine on standard error"


def test_what_the_child_writes_to_standard_error_goes_nowhere(
    start: Start, capfd: pytest.CaptureFixture[str]
) -> None:
    reader = start({"behaviour": {"*": {"text_on_stderr": PROMPT + "\n"}}})
    answer = ask(reader)
    refusing = start({"behaviour": {"*": {"text_on_stderr": PROMPT, "refuse_with": "internal"}}})
    with pytest.raises(ReaderRefused) as caught:
        ask(refusing)
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    for thing in (answer, caught.value, caught.value.args, vars(caught.value), vars(reader)):
        assert "said the engine" not in repr(thing)


@pytest.mark.parametrize("code", sorted(reader_child.CODES))
def test_a_refusal_carries_its_code_and_no_text(code: str, start: Start) -> None:
    behaviour = {"refuse_with": code, "extra_keys_in_refusal": True}
    reader = start({"behaviour": {"answer": behaviour}})
    with pytest.raises(ReaderRefused) as caught:
        ask(reader)
    assert caught.value.code == code
    assert caught.value.args == (code,)
    assert str(caught.value) == code
    assert vars(caught.value) == {"code": code}
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    # A refusal is an answer: the child lives and takes the next request.
    assert reader.alive()
    assert reader.mem()["footprint_bytes"] == "not known"


@pytest.mark.parametrize("code", ["exploded", "", None, 5, ["bad_file"], "BAD_FILE"])
def test_a_code_nobody_knows_is_internal(code: object, start: Start) -> None:
    behaviour = {"refuse_with": code, "extra_keys_in_refusal": True}
    reader = start({"behaviour": {"answer": behaviour}})
    with pytest.raises(ReaderRefused) as caught:
        ask(reader)
    assert caught.value.code == "internal"
    assert caught.value.args == ("internal",)


def test_the_three_failures_are_one_family() -> None:
    for kind in (ReaderRefused("bad_file"), ReaderDied(), ReaderTimeout()):
        assert isinstance(kind, reading.ReaderError)
    assert ReaderRefused("something else").code == "internal"


# -- life ---------------------------------------------------------------------------------


def test_kill_from_another_thread_ends_a_call_that_waits(start: Start) -> None:
    reader = start({"answers": {"How much?": {"seconds": 60}}})
    pid = reader.pid
    caught: list[BaseException] = []

    def wait_for_the_answer() -> None:
        try:
            ask(reader, timeout=120.0)
        except BaseException as error:
            caught.append(error)

    waiting = threading.Thread(target=wait_for_the_answer)
    waiting.start()
    time.sleep(0.5)
    assert reader.seconds_idle() == 0.0
    began = time.monotonic()
    reader.kill()
    assert time.monotonic() - began < 1.0
    waiting.join(timeout=10)
    assert not waiting.is_alive()
    assert len(caught) == 1
    assert isinstance(caught[0], ReaderDied)
    assert not is_running(pid)
    assert not reader.alive()
    reader.kill()  # again, and after the end: nothing happens
    reader.close()


def test_close_does_not_wait_for_a_call_that_hangs(start: Start) -> None:
    reader = start({"answers": {"How much?": {"seconds": 60}}})
    caught: list[BaseException] = []

    def wait_for_the_answer() -> None:
        try:
            ask(reader, timeout=120.0)
        except BaseException as error:
            caught.append(error)

    waiting = threading.Thread(target=wait_for_the_answer)
    waiting.start()
    time.sleep(0.5)
    began = time.monotonic()
    reader.close()
    assert time.monotonic() - began < 10
    waiting.join(timeout=10)
    assert isinstance(caught[0], ReaderDied)
    assert not is_running(reader.pid)


def test_calls_take_turns(start: Start) -> None:
    table = {
        "answers": {
            "first question": {"text": "the first answer", "seconds": 0.3},
            "second question": {"text": "the second answer", "seconds": 0.3},
        }
    }
    reader = start(table)
    got: dict[str, str] = {}

    def asker(question: str) -> None:
        pieces = [["text", f"Question: the {question}"]]
        answer = reader.answer(pieces, max_new_tokens=8, repeat_penalty=1.0, ends=[])
        got[question] = answer["text"]

    threads = [threading.Thread(target=asker, args=(question,)) for question in table["answers"]]
    began = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert time.monotonic() - began >= 0.6
    assert got == {"first question": "the first answer", "second question": "the second answer"}


def test_how_long_the_child_has_been_idle(start: Start) -> None:
    reader = start()
    reader.mem()
    time.sleep(0.3)
    assert 0.3 <= reader.seconds_idle() < 5
    reader.mem()
    assert reader.seconds_idle() < 0.3


def test_a_reader_that_was_never_started_or_is_closed_answers_nothing(tmp_path: Path) -> None:
    reader = ReaderProcess(argv=reader_stand_in.write_table(tmp_path, {}))
    assert not reader.alive()
    assert reader.pid is None
    assert reader.returncode is None
    with pytest.raises(ReaderDied):
        reader.mem()
    reader.start()
    reader.start()  # a second start of a living child changes nothing
    pid = reader.pid
    assert reader.mem()
    assert reader.pid == pid
    reader.close()
    for call in (reader.mem, reader.start):
        with pytest.raises(ReaderDied):
            call()
    assert not is_running(pid)
    never = ReaderProcess(argv=reader_stand_in.write_table(tmp_path, {}))
    never.close()
    never.kill()
    with pytest.raises(ReaderDied):
        never.start()


def test_a_command_that_cannot_be_started_is_a_dead_child() -> None:
    reader = ReaderProcess(argv=["/nowhere/at/all/python", "-m", "nothing"])
    with pytest.raises(ReaderDied):
        reader.start()
    assert not reader.alive()
    with pytest.raises(ReaderDied):
        reader.info()
    reader.close()


# -- is the engine there --------------------------------------------------------------------


def use_as_child(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, table: dict[str, Any]) -> Path:
    """Put a stand-in in the place of the real command; it counts how often it was started."""
    count = tmp_path / "started.txt"
    command = reader_stand_in.write_table(tmp_path, table)
    counting = tmp_path / "counting.py"
    counting.write_text(
        "import os, sys\n"
        f"open({str(count)!r}, 'a').write('x')\n"
        f"os.execv(sys.executable, [sys.executable, *{command[1:]!r}, *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(reading, "child_argv", lambda: [sys.executable, str(counting)])
    return count


def test_whether_the_engine_is_installed_is_asked_of_the_child_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    count = use_as_child(monkeypatch, tmp_path, {"check": {"installed": True, "version": "0.3.38"}})
    assert reading.engine_installed() is True
    assert reading.engine_installed() is True
    assert reading.engine_check() == {"installed": True, "version": "0.3.38", "files": "not asked"}
    assert count.read_text() == "x"
    # With a list it is another question, asked once as well.
    assert reading.engine_check(ENGINE)["files"] == "listed"
    assert reading.engine_check(dict(ENGINE))["files"] == "listed"
    assert count.read_text() == "xx"
    reading.forget_engine_check()
    assert reading.engine_installed() is True
    assert count.read_text() == "xxx"


@pytest.mark.parametrize(
    ("check", "wanted"),
    [
        (
            {"installed": False, "version": None},
            {"installed": False, "version": None, "files": "not asked"},
        ),
        (
            {"installed": True, "version": "0.3.39", "files": "not listed"},
            {"installed": True, "version": "0.3.39", "files": "not listed"},
        ),
        (
            {"installed": True, "version": "0.3.38", "files": "listed"},
            {"installed": True, "version": "0.3.38", "files": "listed"},
        ),
    ],
)
def test_what_the_check_reports(
    check: dict[str, Any], wanted: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_as_child(monkeypatch, tmp_path, {"check": check})
    assert reading.engine_check(ENGINE) == wanted
    assert reading.engine_installed() is wanted["installed"]


def test_a_child_that_cannot_start_means_no_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reading, "child_argv", lambda: ["/nowhere/at/all/python"])
    assert reading.engine_installed() is False
    assert reading.engine_check(ENGINE) == {
        "installed": False,
        "version": None,
        "files": "not asked",
    }


def test_a_child_that_prints_no_report_means_no_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    silent = tmp_path / "silent.py"
    silent.write_text("print('ready')\n", encoding="utf-8")
    monkeypatch.setattr(reading, "child_argv", lambda: [sys.executable, str(silent)])
    assert reading.engine_installed() is False


def test_the_real_child_and_this_process_agree_on_the_engine() -> None:
    installed = importlib.util.find_spec("llama_cpp") is not None
    report = reading.engine_check()
    assert report["installed"] is installed
    assert reading.engine_installed() is installed
    if installed:
        assert report["version"] == importlib.metadata.version("llama-cpp-python")
    else:
        assert report == {"installed": False, "version": None, "files": "not asked"}


# -- the real child with a real model ----------------------------------------------------------

MODEL = os.environ.get("WDVA_TEST_READER_MODEL", "")
SYSTEM = "You are a careful assistant. Answer in one short sentence."


def installed_engine() -> dict[str, dict[str, str]]:
    """A list made from the engine as it is installed here: its libraries and its two files."""
    spec = importlib.util.find_spec("llama_cpp")
    assert spec is not None
    assert spec.submodule_search_locations
    package = Path(next(iter(spec.submodule_search_locations)))
    site = package.parent
    files = [package / "llama_cpp.py", package / "_ctypes_extensions.py"]
    files += sorted(path for path in (package / "lib").iterdir() if path.is_file())
    files += sorted(path for path in (site / "llama_cpp_python.libs").glob("*") if path.is_file())
    version = importlib.metadata.version("llama-cpp-python")
    return {
        version: {
            path.relative_to(site).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files
        }
    }


@pytest.fixture(scope="module")
def model() -> tuple[Path, dict[str, Any], dict[str, dict[str, str]]]:
    if importlib.util.find_spec("llama_cpp") is None:
        pytest.skip("the engine is not installed here")
    path = Path(MODEL)
    if not MODEL or not path.is_file() or not (path.parent / "row.json").is_file():
        pytest.skip("WDVA_TEST_READER_MODEL names no model file with its row beside it")
    row = json.loads((path.parent / "row.json").read_text(encoding="utf-8"))
    return path, row, installed_engine()


def prompt(row: dict[str, Any], user: str, system: str = SYSTEM) -> list[list[str]]:
    slots = {"system": system, "user": user}
    return [
        ["text", slots[value]] if kind == "slot" else [kind, value]
        for kind, value in row["prompt"]["layout"]
    ]


def answer_of(reader: ReaderProcess, row: dict[str, Any], user: str, **more: Any) -> dict[str, Any]:
    return reader.answer(
        prompt(row, user),
        max_new_tokens=more.pop("max_new_tokens", row["decoding"]["max_new_tokens"]),
        repeat_penalty=row["decoding"]["repeat_penalty"],
        ends=row["prompt"]["ends"],
        **more,
    )


def test_the_real_child_loads_and_answers(
    model: tuple[Path, dict[str, Any], dict[str, dict[str, str]]],
) -> None:
    path, row, engine = model
    (files,) = engine.values()
    with ReaderProcess(engine=engine) as reader:
        info = reader.info()
        assert info["version"] in engine
        assert info["file_limit"] is True
        assert info["modules"] == [
            "llama_cpp",
            "llama_cpp._ctypes_extensions",
            "llama_cpp.llama_cpp",
        ]
        loaded = reader.load(row, path, engine_line="offloaded %d/%d layers to GPU")
        assert loaded["through"] in ("descriptor", "dev_fd", "path")
        if sys.platform.startswith("linux"):
            assert loaded["through"] == "descriptor"
        assert loaded["markers"] == row["tokens"]["markers"]
        assert loaded["context"] == row["decoding"]["context_tokens"]
        assert loaded["tokens"] > len(row["tokens"]["markers"])
        layers = loaded["gpu_layers"]
        assert layers == "not known" or (len(layers) == 2 and all(type(n) is int for n in layers))
        assert loaded["gpu_limit"] == "not known" or type(loaded["gpu_limit"]) is int
        assert sum(loaded["layers_by_device"].values()) >= loaded["layers"]
        assert loaded["hash_seconds"] > 0
        if not info["gpu_build"]:
            assert layers == "not known"  # a build without a GPU writes no such line

        first = answer_of(reader, row, "What is the capital of France?")
        assert "Paris" in first["text"]
        assert first["cut"] is False
        assert first["markers_written"] == []
        assert first["marker_in_text"] is False
        assert first["tokens_written"] > 0
        assert first["seconds"] >= first["read_seconds"] > 0
        # Another question, and then the first again: nothing of one reaches the next.
        second = answer_of(reader, row, "Ile dni ma tydzień? Zażółć gęślą jaźń.")
        assert second["text"] != first["text"]
        again = answer_of(reader, row, "What is the capital of France?")
        assert {**again, "seconds": 0, "read_seconds": 0, "write_seconds": 0} == {
            **first,
            "seconds": 0,
            "read_seconds": 0,
            "write_seconds": 0,
        }

        # The text an answer is given as goes through the engine's tokenizer and back unchanged.
        back = reader.tokens([["text", first["text"]]], back=True)
        assert back["text"] == first["text"]
        assert len(back["ids"]) == first["tokens_written"]
        whole = reader.tokens(prompt(row, "hello"), back=True)
        marker_ids = {token for token, _ in row["tokens"]["markers"]}
        wanted = sum(1 for kind, _ in row["prompt"]["layout"] if kind == "marker")
        assert sum(1 for token in whole["ids"] if token in marker_ids) == wanted
        # Text comes back without special tokens: the layout's markers are not shown in it.
        assert "hello" in whole["text"]
        assert not [
            name
            for kind, name in row["prompt"]["layout"]
            if kind == "marker" and name in whole["text"]
        ]

        after = reader.info()
        assert after["modules"] == info["modules"]  # no template engine, no numpy, no class Llama
        if isinstance(after["libraries"], list):
            site = Path(
                next(iter(importlib.util.find_spec("llama_cpp").submodule_search_locations))
            )
            listed = {os.path.realpath(site.parent / name) for name in files}
            assert after["libraries"]
            assert set(after["libraries"]) <= listed
        assert reader.mem()["peak_resident_bytes"] > loaded["model_bytes"] // 2
        pid = reader.pid
    assert reader.returncode == 0
    assert not is_running(pid)


def test_the_real_child_keeps_its_bounds(
    model: tuple[Path, dict[str, Any], dict[str, dict[str, str]]],
) -> None:
    path, row, engine = model
    small = copy.deepcopy(row)
    small["decoding"]["context_tokens"] = 1024
    with ReaderProcess(engine=engine) as reader:
        assert reader.load(small, path)["context"] == 1024
        sentence = "The tenant pays the rent on the fifth day of each month. "
        long_user = sentence * 45 + "\n\nQuestion: On which day is the rent paid?"
        count = len(reader.tokens(prompt(small, long_user))["ids"])
        assert 512 < count < 1000  # more than the engine takes in one batch
        answer = answer_of(reader, small, long_user, max_new_tokens=4)
        assert answer["tokens_read"] == count
        assert answer["tokens_written"] <= 4

        over = sentence * 120
        assert len(reader.tokens(prompt(small, over))["ids"]) > 1024
        for call in (
            lambda: answer_of(reader, small, over, max_new_tokens=4),
            lambda: answer_of(reader, small, long_user, max_new_tokens=1024 - count + 1),
            lambda: answer_of(reader, small, "hello", max_new_tokens=0),
            lambda: reader.answer([], max_new_tokens=4, repeat_penalty=1.0, ends=[]),
            lambda: reader.answer(
                [["marker", "<|nobody|>"]], max_new_tokens=4, repeat_penalty=1.0, ends=[]
            ),
            lambda: reader.answer(
                prompt(small, "hello"), max_new_tokens=4, repeat_penalty=1.0, ends=["<|nobody|>"]
            ),
            lambda: reader.answer(
                prompt(small, "hello"), max_new_tokens=4, repeat_penalty=0.0, ends=[]
            ),
            lambda: reader.load(small, path),  # one model per child
        ):
            with pytest.raises(ReaderRefused) as caught:
                call()
            assert caught.value.code == "bad_request"
            assert reader.alive()
        # The prompt that just fits is taken, and the child answers on.
        fits = answer_of(reader, small, long_user, max_new_tokens=1024 - count)
        assert fits["tokens_read"] == count
        assert "Paris" in answer_of(reader, small, "What is the capital of France?")["text"]


def test_the_real_child_holds_the_file_against_the_row(
    model: tuple[Path, dict[str, Any], dict[str, dict[str, str]]], tmp_path: Path
) -> None:
    path, row, engine = model
    link = tmp_path / "link.gguf"
    link.symlink_to(path)
    other_hash = copy.deepcopy(row)
    other_hash["file"]["sha256"] = hashlib.sha256(b"another file").hexdigest()
    other_size = copy.deepcopy(row)
    other_size["file"]["bytes"] += 1
    one_less = copy.deepcopy(row)
    one_less["tokens"]["markers"] = row["tokens"]["markers"][:-1]
    one_more = copy.deepcopy(row)
    one_more["tokens"]["text"] = [[row["tokens"]["markers"][-1][0] + 1000, "plain"]]
    renamed = copy.deepcopy(row)
    renamed["tokens"]["markers"][-1][1] += "x"
    as_text = copy.deepcopy(row)
    as_text["tokens"]["markers"] = row["tokens"]["markers"][:-1]
    as_text["tokens"]["text"] = [row["tokens"]["markers"][-1]]
    with ReaderProcess(engine=engine) as reader:
        for bad_row, bad_path in (
            (other_hash, path),
            (other_size, path),
            (row, link),
            (row, tmp_path / "gone.gguf"),
            (one_less, path),
            (one_more, path),
            (renamed, path),
        ):
            with pytest.raises(ReaderRefused) as caught:
                reader.load(bad_row, bad_path, vocab_only=True)
            assert caught.value.code == "bad_file"
        # A token the row calls text is no marker: its name cannot be asked for.
        assert (
            len(reader.load(as_text, path, vocab_only=True)["markers"])
            == len(row["tokens"]["markers"]) - 1
        )
        with pytest.raises(ReaderRefused) as caught:
            reader.tokens([["marker", row["tokens"]["markers"][-1][1]]])
        assert caught.value.code == "bad_request"
        # Only the vocabulary was loaded: there is nothing to answer with.
        with pytest.raises(ReaderRefused) as caught:
            answer_of(reader, row, "hello")
        assert caught.value.code == "bad_request"


def test_the_real_child_refuses_an_engine_that_is_not_the_listed_one(
    model: tuple[Path, dict[str, Any], dict[str, dict[str, str]]],
) -> None:
    path, row, engine = model
    (version,) = engine
    library = next(name for name in engine[version] if "libllama" in name)
    changed = {version: {**engine[version], library: "0" * 64}}
    another = {"0.0.1": engine[version]}
    assert reading.engine_check(engine) == {
        "installed": True,
        "version": version,
        "files": "listed",
    }
    for wrong in (changed, another, None):
        if wrong is not None:
            assert reading.engine_check(wrong)["files"] == "not listed"
        with ReaderProcess(engine=wrong) as reader:
            for call in (reader.info, lambda: reader.load(row, path)):
                with pytest.raises(ReaderRefused) as caught:
                    call()
                assert caught.value.code == "engine_not_measured"
            assert reader.mem()["peak_resident_bytes"] < 512 * 1024**2  # nothing was loaded


def test_the_real_child_is_ended_at_the_deadline(
    model: tuple[Path, dict[str, Any], dict[str, dict[str, str]]],
) -> None:
    path, row, engine = model
    reader = ReaderProcess(engine=engine, file_limit=False)
    reader.start()
    try:
        assert reader.info()["file_limit"] is False
        reader.load(row, path)
        pid = reader.pid
        with pytest.raises(ReaderTimeout):
            answer_of(reader, row, "Write a long story about a lighthouse.", timeout=0.001)
        assert not is_running(pid)
        assert not reader.alive()
    finally:
        reader.close()


def test_no_child_is_left_behind() -> None:
    """Every test above ended its children: none of this module's is still running."""
    listing = subprocess.run(
        ["ps", "-eo", "pid,ppid,args"], capture_output=True, text=True, check=False
    )
    if listing.returncode != 0:
        pytest.skip("this system's ps does not list processes this way")
    mine = [
        line
        for line in listing.stdout.splitlines()
        if line.split()[1:2] == [str(os.getpid())]
        and ("reader_stand_in" in line or "reader_child" in line)
    ]
    assert mine == []
