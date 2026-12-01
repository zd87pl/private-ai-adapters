"""``wdva gate setup``: the engine and the model file, each after a question.

No test here opens a connection, runs an installer or needs the engine. The
download is a stand-in function that the command is handed, the installer is
another, and the process that runs the model is the stand-in that answers from
a table. The engine is a few made-up files, the model file a few kilobytes.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import shutil
import socket
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.test_gate_check import (
    BODY,
    LINUX,
    ROW_ID,
    SHIPPED,
    VERSION,
    Scene,
    a_machine,
    made_up_list,
    put_engine,
    put_model,
    reference_for,
)
from tests.test_gate_static import imports_of, is_or_under
from wdva import cli, fetch
from wdva.gate import brand, check, enginesetup, modelsetup, modelstore, readers
from wdva.gate.check import Machine
from wdva.gate.enginesetup import Command, InstallResult
from wdva.gate.errors import GateError
from wdva.gate.modelstore import ModelStoreError
from wdva.gate.readers import GIB, Readers, Row

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)
ROOT = Path(__file__).resolve().parent.parent

ENGINE_OK = (
    f"The engine is installed: llama-cpp-python {VERSION}, "
    "and its files are the ones that were measured."
)
COMPLETE = "The file is complete and is the one that was measured (SHA-256 checked)."
ANSWERED = "It answered a test question in 0.0 seconds."
RUN_CHECK = "Run `wdva gate check` to see whether the graphics processor is used."


# -- stand-ins for the owner, the download and the installer ------------------------------------


class Console:
    """The owner at the terminal: answers that were prepared, and everything that was said."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.said: list[str] = []
        self.asked: list[str] = []

    def say(self, line: str) -> None:
        self.said.append(line)

    def question(self, prompt: str) -> str:
        self.asked.append(prompt)
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)


class Fetcher:
    """In the place of the download: it writes the bytes it was given, or fails as told."""

    def __init__(self, body: bytes = BODY, fails: fetch.FetchError | None = None) -> None:
        self.body = body
        self.fails = fails
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        url: str,
        dest: str | os.PathLike[str],
        *,
        size: int,
        sha256: str,
        hosts: Sequence[str],
        progress: Callable[[int, int], None] | None = None,
    ) -> Path:
        self.calls.append({"url": url, "dest": Path(dest), "size": size, "sha256": sha256})
        self.calls[-1]["hosts"] = tuple(hosts)
        if self.fails is not None:
            raise self.fails
        if progress is not None:
            progress(size, size)
        target = Path(dest)
        target.write_bytes(self.body)
        target.chmod(0o600)
        return target


class Installer:
    """In the place of the installer: it puts the made-up engine where it belongs, or does not."""

    def __init__(self, scene: Scene, *results: str) -> None:
        self.scene = scene
        self.results = list(results) or ["installed"]
        self.commands: list[Command] = []

    def __call__(
        self, command: Command, *, show: Callable[[str], None] | None = None
    ) -> InstallResult:
        self.commands.append(command)
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if show is not None:
            show("Downloading the engine")
            show("Installed 1 package")
        if result == "installed":
            put_engine(self.scene.packages)
        elif result == "other bytes":
            put_engine(self.scene.packages)
            (self.scene.packages / "lib64" / "libggml.so.1").write_bytes(b"from a cache")
        elif result == "lacking":
            put_engine(self.scene.packages)
            (self.scene.packages / "typing_extensions.py").unlink()
        found = enginesetup.installed_engine(
            self.scene.listed, key=self.scene.machine.engine_key, folders=self.scene.machine.folders
        )
        code = None if result in ("not_started", "timed_out") else int(result == "failed")
        word = result if result in enginesetup.RESULTS else "not_ready"
        return InstallResult(word, code, "", found)


@pytest.fixture
def scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """A computer with the made-up engine, a stand-in for the model's process, and no model file."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    made = Scene(tmp_path, monkeypatch)
    shutil.rmtree(modelstore.check_dir())
    # Which installer this environment has is not what these tests are about: none is ever run.
    monkeypatch.setattr(enginesetup, "_uv", lambda: "/opt/tools/uv")
    return made


def setup(
    scene: Scene,
    console: Console,
    *,
    fetcher: Fetcher | None = None,
    installer: Installer | None = None,
    **flags: Any,
) -> int:
    return modelsetup.run(
        download=fetcher or Fetcher(),
        errors=fetch.FetchError,
        question=console.question,
        say=console.say,
        install=installer or Installer(scene),
        listed=scene.listed,
        machine=scene.machine,
        **flags,
    )


def without_engine(scene: Scene) -> None:
    shutil.rmtree(scene.packages)
    scene.packages.mkdir()


def the_command(scene: Scene, replace: bool = False) -> Command:
    command = enginesetup.install_command(replace=replace, key=LINUX, readers=scene.listed)
    assert command is not None
    return command


def stored_row() -> Row:
    """The shipped row with the score of the stored run alone, as it was first listed."""
    data = copy.deepcopy(SHIPPED)
    data["rows"][0]["scores"] = data["rows"][0]["scores"][:1]
    data["rows"][0]["status"] = "measured"
    return readers.parse(data).rows[0]


# -- the command line ---------------------------------------------------------------------------


def test_the_options_of_the_two_commands() -> None:
    parser = cli.build_parser()
    plain = parser.parse_args(["gate", "setup"])
    assert (plain.source, plain.verify, plain.yes, plain.no_model, plain.reader) == (
        None,
        False,
        False,
        False,
        None,
    )
    assert parser.parse_args(["gate", "setup", "--from", "/a/file.gguf"]).source == "/a/file.gguf"
    assert parser.parse_args(["gate", "setup", "--verify"]).verify is True
    both = parser.parse_args(["gate", "setup", "--yes", "--no-model"])
    assert (both.yes, both.no_model) == (True, True)
    assert parser.parse_args(["gate", "setup", "--reader", "a.row", "--yes"]).reader == "a.row"
    assert plain.with_polish is False
    polish = parser.parse_args(["gate", "setup", "--yes", "--with-polish"])
    assert (polish.yes, polish.with_polish) == (True, True)
    assert parser.parse_args(["gate", "check", "--full"]).full is True
    refused = [
        ["setup", "--from", "F", "--verify"],
        ["setup", "--verify", "--no-model"],
        ["setup", "--from", "F", "--no-model"],
        ["setup", "--with-polish", "--verify"],
        ["setup", "--with-polish", "--no-model"],
        ["setup", "--with-polish", "--from", "F"],
        ["check", "--with-polish"],
        ["setup", "--store", "/v"],  # neither command opens a vault
        ["check", "--store", "/v"],
        ["setup", "--ver"],  # no abbreviation
        ["setup", "--from"],
        ["setup", "extra"],
        ["check", "--verify"],
    ]
    for arguments in refused:
        with pytest.raises(SystemExit) as stopped:
            parser.parse_args(["gate", *arguments])
        assert stopped.value.code == 2, arguments


def test_the_help_names_the_product_through_the_brand(capsys: pytest.CaptureFixture[str]) -> None:
    for command in ("setup", "check"):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(["gate", command, "--help"])
        shown = " ".join(capsys.readouterr().out.split())
        assert brand.PRODUCT in shown
        assert "--store" not in shown
    source = Path(modelsetup.__file__).read_text(encoding="utf-8")
    assert brand.PRODUCT not in source.split('"""', 2)[2]


# -- the platform -------------------------------------------------------------------------------


def test_where_the_list_has_no_engine_for_the_platform_answers_are_not_offered(
    scene: Scene,
) -> None:
    console = Console()
    fetcher, installer = Fetcher(), Installer(scene)
    for machine in (
        dataclasses.replace(scene.machine, key=None),  # a Mac with an Intel processor
        dataclasses.replace(scene.machine, key="manylinux_riscv64"),
    ):
        scene.machine = machine
        for flags in ({}, {"verify": True}, {"yes": True, "no_model": True}, {"source": "/f"}):
            console.said.clear()
            assert setup(scene, console, fetcher=fetcher, installer=installer, **flags) == 2
            assert console.said == ["Answers are not offered on this computer."]
    scene.listed = made_up_list(keys=("macosx_11_0_arm64",))
    scene.machine = a_machine(scene.packages)
    console.said.clear()
    assert setup(scene, console, fetcher=fetcher, installer=installer) == 2
    assert console.said == ["Answers are not offered on this computer."]
    assert (console.asked, fetcher.calls, installer.commands) == ([], [], [])


# -- the engine ---------------------------------------------------------------------------------


def test_what_is_said_of_the_engine_before_the_question(scene: Scene) -> None:
    without_engine(scene)
    console = Console("n")
    assert setup(scene, console) == 1
    command = the_command(scene)
    assert console.said == [
        f"Answers need an engine, the program that runs the model: llama-cpp-python {VERSION} "
        "(MIT licence).",
        "It is one file of about 30 MB from its maker's release page on github.com.",
        f"SHA-256 of the file: {'ab' * 32}",
        "The command that installs it for this Python, and changes nothing else there:",
        f"  {command.line}",
        "The installer fetches the file from github.com, which passes the request on to a "
        "storage host of its own.",
        "Both learn your network address and which file you fetch.",
        "Nothing was installed.",
    ]
    assert console.asked == ["Install it now? [y/N] "]
    assert modelsetup.engine_block(command) == console.said[:7]
    # The command is this Python's by its full path, with the file's address and hash.
    assert sys.executable in command.argv
    assert "--no-deps" in command.argv
    assert command.argv[-1].endswith(f"#sha256={'ab' * 32}")


@pytest.mark.parametrize("reply", ["n", "", "no", "N", "maybe", "yes please", " "])
def test_asked_anything_but_yes_nothing_is_installed_and_nothing_fetched(
    scene: Scene, reply: str
) -> None:
    without_engine(scene)
    console, fetcher, installer = Console(reply), Fetcher(), Installer(scene)
    assert setup(scene, console, fetcher=fetcher, installer=installer) == 1
    assert console.said[-1] == "Nothing was installed."
    assert (fetcher.calls, installer.commands, scene.starts()) == ([], [], [])
    assert not modelstore.check_json_path().parent.exists()


def test_when_the_input_ends_at_a_question_nothing_is_done(scene: Scene) -> None:
    without_engine(scene)
    console, fetcher, installer = Console(), Fetcher(), Installer(scene)
    with pytest.raises(EOFError):
        setup(scene, console, fetcher=fetcher, installer=installer)
    assert (fetcher.calls, installer.commands) == ([], [])
    put_engine(scene.packages)
    with pytest.raises(EOFError):  # and so at the second question
        setup(scene, console, fetcher=fetcher, installer=installer)
    assert console.asked == ["Install it now? [y/N] ", "Download now? [y/N] "]
    assert (fetcher.calls, installer.commands) == ([], [])


@pytest.mark.parametrize("reply", ["y", "Y", "yes", " YES "])
def test_asked_yes_the_installer_runs_exactly_the_command_that_was_shown(
    scene: Scene, reply: str
) -> None:
    without_engine(scene)
    console, installer = Console(reply, "n"), Installer(scene)
    assert setup(scene, console, installer=installer) == 1
    assert installer.commands == [the_command(scene)]
    shown = console.said.index(f"  {installer.commands[0].line}")
    assert console.said[shown + 3 : shown + 6] == [
        "  Downloading the engine",
        "  Installed 1 package",
        ENGINE_OK,
    ]
    # The model's process was started once, to see that it runs this engine.
    assert len(scene.starts()) == 1
    assert console.asked == ["Install it now? [y/N] ", "Download now? [y/N] "]
    assert console.said[-1] == "Nothing was downloaded."


def test_yes_and_no_model_install_the_engine_without_a_question_and_stop(scene: Scene) -> None:
    without_engine(scene)
    console, fetcher, installer = Console(), Fetcher(), Installer(scene)
    flags = {"yes": True, "no_model": True}
    assert setup(scene, console, fetcher=fetcher, installer=installer, **flags) == 0
    assert console.asked == []
    assert installer.commands == [the_command(scene)]
    assert console.said[-1] == ENGINE_OK
    assert fetcher.calls == []
    assert not modelstore.check_json_path().parent.exists()
    # With the engine there, the same command says so and does nothing.
    console.said.clear()
    assert setup(scene, console, fetcher=fetcher, installer=installer, **flags) == 0
    assert console.said == [ENGINE_OK]
    assert len(installer.commands) == 1
    # It needs no row: a computer too small for any model can still get the engine.
    scene.machine = a_machine(scene.packages, gib=4)
    assert setup(scene, console, no_model=True) == 0


def test_where_neither_installer_can_be_run_the_line_is_printed(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    without_engine(scene)
    monkeypatch.setattr(enginesetup, "_uv", lambda: None)
    monkeypatch.setattr(enginesetup, "_has_pip", lambda: False)
    console, installer = Console("y"), Installer(scene)
    assert setup(scene, console, installer=installer) == 2
    command = the_command(scene)
    assert command.installer is None
    assert command.line.startswith("uv pip install --no-config --python ")
    assert console.said == [
        "Neither uv nor pip can be run for this Python, so nothing was installed. "
        "Once uv is installed, this line installs the engine:",
        f"  {command.line}",
    ]
    assert (console.asked, installer.commands) == ([], [])


@pytest.mark.parametrize(
    ("state", "sentences", "replace"),
    [
        ("not_measured", ["The engine is not a version that was measured."], False),
        ("other_files", ["The engine's files are not the ones that were measured."], True),
        ("withdrawn", ["This version of the engine has a known flaw.", "A flaw."], False),
    ],
)
def test_an_engine_that_is_not_the_measured_one_is_said_and_the_listed_one_offered(
    scene: Scene, state: str, sentences: list[str], replace: bool
) -> None:
    if state == "other_files":
        (scene.packages / "llama_cpp" / "lib" / "libllama.so").write_bytes(b"other bytes")
    else:
        put_engine(scene.packages, "9.9.8")
    if state == "withdrawn":
        scene.listed = made_up_list(withdrawn=("9.9.8",))
    console, installer = Console("y"), Installer(scene)
    assert setup(scene, console, installer=installer, no_model=True) == 0
    command = the_command(scene, replace)
    assert console.said[: len(sentences)] == sentences
    assert console.said[len(sentences) :][:7] == modelsetup.engine_block(command)
    assert installer.commands == [command]
    assert ("--reinstall-package" in command.argv or "--force-reinstall" in command.argv) is replace
    assert console.said[-1] == ENGINE_OK
    # Decision L4.13: also the form that fetches the file afresh is run only after a yes.
    assert console.asked == ["Install it now? [y/N] "]
    if state == "other_files":
        (scene.packages / "llama_cpp" / "lib" / "libllama.so").write_bytes(b"other bytes")
        declined, never_run = Console("n"), Installer(scene)
        assert setup(scene, declined, installer=never_run, no_model=True) == 1
        assert declined.said[-1] == "Nothing was installed."
        assert never_run.commands == []
    # Asked no, it stays as it is.
    put_engine(scene.packages, "9.9.8")
    scene.listed = made_up_list()
    console = Console("n")
    assert setup(scene, console, installer=installer, no_model=True) == 1
    assert console.said[-1] == "Nothing was installed."
    assert len(installer.commands) == 1


def test_an_engine_that_lacks_a_package_is_not_put_right_by_its_installer(scene: Scene) -> None:
    (scene.packages / "typing_extensions.py").unlink()
    console, installer = Console("y"), Installer(scene)
    assert setup(scene, console, installer=installer) == 2
    # Decision L4.2: the check's own last line, and the two sentences that follow it there.
    lacking = [
        "FAILED: answers are not installed.",
        "The engine's files are there, but a Python package they need is not: typing_extensions.",
        'Installing this app with its extra "gate" brings it.',
    ]
    assert console.said == lacking
    assert (console.asked, installer.commands) == ([], [])
    # The same after an install into an environment that lacks the package.
    without_engine(scene)
    console, installer = Console("y"), Installer(scene, "lacking")
    assert setup(scene, console, installer=installer) == 2
    assert console.said[-3:] == lacking
    assert len(installer.commands) == 1


@pytest.mark.parametrize(
    ("result", "sentence"),
    [
        ("failed", "The engine was not installed: the installer ended with an error."),
        ("not_started", "The engine was not installed: the installer could not be started."),
        (
            "timed_out",
            "The engine was not installed: the installer took too long and was stopped.",
        ),
    ],
)
def test_an_installer_that_fails_is_said_in_a_sentence(
    scene: Scene, result: str, sentence: str
) -> None:
    without_engine(scene)
    console, fetcher = Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher, installer=Installer(scene, result)) == 1
    assert console.said[-1] == sentence
    assert fetcher.calls == []
    assert console.asked == ["Install it now? [y/N] "]


def test_an_install_that_leaves_other_bytes_is_offered_once_more_with_a_fresh_fetch(
    scene: Scene,
) -> None:
    without_engine(scene)
    console = Console("y", "y")
    installer = Installer(scene, "other bytes", "installed")
    assert setup(scene, console, installer=installer, no_model=True) == 0
    again = the_command(scene, replace=True)
    assert installer.commands == [the_command(scene), again]
    assert console.asked == ["Install it now? [y/N] ", "Run it now? [y/N] "]
    said = console.said
    assert said[said.index(f"  {again.line}") - 1] == (
        "The installed files are still not the ones that were measured; the installer may have "
        "taken them from a store of its own. The command that fetches the file again:"
    )
    assert said[-1] == ENGINE_OK

    # Declined, nothing more is run; and if the second fetch gives other bytes too, it ends there.
    without_engine(scene)
    console, installer = Console("y", "n"), Installer(scene, "other bytes")
    assert setup(scene, console, installer=installer, no_model=True) == 1
    assert console.said[-1] == "Nothing was installed."
    assert len(installer.commands) == 1
    without_engine(scene)
    console, installer = Console("y", "y"), Installer(scene, "other bytes")
    assert setup(scene, console, installer=installer, no_model=True) == 2
    assert console.said[-1] == "FAILED: the engine's files are not the ones that were measured."
    assert len(installer.commands) == 2


def test_an_installer_that_ends_well_and_installs_nothing_is_not_believed(scene: Scene) -> None:
    without_engine(scene)
    console, installer = Console("y"), Installer(scene, "not_ready")
    assert setup(scene, console, installer=installer) == 2
    assert console.said[-1] == "FAILED: answers are not installed."
    assert len(installer.commands) == 1
    assert console.asked == ["Install it now? [y/N] "]


@pytest.mark.parametrize(
    ("behaviour", "line", "code"),
    [
        (
            {"refuse_with": "engine_not_measured"},
            "FAILED: the engine's files are not the ones that were measured.",
            2,
        ),
        ({"refuse_with": "no_engine"}, "FAILED: answers are not installed.", 2),
        (
            {"die_after_request": True},
            "FAILED: the model could not be loaded: the engine stopped.",
            1,
        ),
    ],
)
def test_an_installed_engine_that_the_models_process_cannot_run_is_said(
    scene: Scene, behaviour: dict[str, Any], line: str, code: int
) -> None:
    without_engine(scene)
    scene.table(behaviour={"info": behaviour})
    console, fetcher = Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == code
    assert console.said[-1] == line
    assert fetcher.calls == []


# -- the model file: what is said before the question -------------------------------------------


def test_the_block_before_the_download_is_built_from_the_row() -> None:
    row = stored_row()
    mac = a_machine(None, mac=True, gib=32)
    # The memory is the row's own figure of bytes, said in units of 2**30 and called GB;
    # the file's size is said in units of 10**9. No text carries a number of its own.
    memory = f"{row.memory.peak_bytes / 2**30:.1f} GB"
    assert 4.0 < row.memory.peak_bytes / 2**30 < 5.0
    assert row.file.bytes == 2_491_874_272
    assert modelsetup.model_block(row, mac) == [
        f"{brand.PRODUCT} can answer questions about your documents with a model that runs "
        "on this Mac.",
        "This Mac has 32 GB of memory. The model chosen for it:",
        "  Phi-4-mini-instruct (Microsoft, MIT licence), prepared as a 4-bit file by a third "
        'party ("unsloth")',
        f"  2.5 GB to download from huggingface.co, 2.5 GB on disk, about {memory} of memory "
        "while it answers",
        "  Its address: https://huggingface.co/unsloth/Phi-4-mini-instruct-GGUF/resolve/"
        "78eb92a46fc37e6b524df991ed9aca9bc6aa7b80/Phi-4-mini-instruct-Q4_K_M.gguf",
        "  On our 90 test questions about invented documents: 48 of 72 right, 12 to 14 wrong, "
        "10 to 12 declined;",
        "  2 of 18 answers invented (the answers were marked twice). Not yet run on a 32 GB Mac.",
        "The download tells huggingface.co your network address and which file you fetch. It sends",
        "nothing about you or your documents. After it, nothing is fetched again.",
    ]
    # Off a Mac the computer is called a computer; a row somebody named is said to be named.
    other = modelsetup.model_block(row, a_machine(None, gib=15.7), named=True)
    assert other[0].endswith("with a model that runs on this computer.")
    assert other[1] == "This computer has 16 GB of memory. The model you named:"
    assert other[2:] == modelsetup.model_block(row, mac)[2:]
    # A computer that did not say how much memory it has is not said to have 0 GB.
    silent = modelsetup.model_block(row, a_machine(None, gib=0), named=True)
    assert silent[1] == ("This computer did not say how much memory it has. The model you named:")
    assert silent[2:] == other[2:]
    # Another figure in the row is another figure in the sentence.
    bigger = dataclasses.replace(row, memory=dataclasses.replace(row.memory, peak_bytes=9 * 2**30))
    assert "about 9.0 GB of memory while it answers" in modelsetup.model_block(bigger, mac)[3]


def test_the_counts_say_how_often_the_answers_were_marked_and_never_by_a_person() -> None:
    """Decision L5: AI models marked the answers, so no line says "a person" or "people"."""
    row = stored_row()
    one = dataclasses.replace(row.scores[0], marked=row.scores[0].marked[:1])
    lines = modelsetup.model_block(dataclasses.replace(row, scores=(one,)), a_machine(None))
    assert lines[5:7] == [
        "  On our 90 test questions about invented documents: 48 of 72 right, 12 wrong, "
        "12 declined;",
        "  2 of 18 answers invented (the answers were marked once). Not yet run on a 32 GB Mac.",
    ]
    # A run that is not marked yet is given by the rule's own counts, and says so.
    none = dataclasses.replace(row.scores[0], marked=())
    lines = modelsetup.model_block(dataclasses.replace(row, scores=(none,)), a_machine(None))
    assert lines[5:7] == [
        "  On our 90 test questions about invented documents, by a rule alone: 48 of 72 right,",
        "  10 declined, 14 not decided; these answers are not marked yet. "
        "Not yet run on a 32 GB Mac.",
    ]
    three = dataclasses.replace(row.scores[0], marked=(*row.scores[0].marked, *one.marked))
    lines = modelsetup.model_block(dataclasses.replace(row, scores=(three,)), a_machine(None))
    assert "(the answers were marked 3 times)" in lines[6]
    for scores in ((row.scores[0],), (one,), (none,), (three,)):
        said = " ".join(
            modelsetup.model_block(dataclasses.replace(row, scores=scores), a_machine(None))
        )
        for word in ("person", "people", "nobody", "by hand", "human"):
            assert word not in said.lower(), word
    # The newest run through the app's own path is the one that is quoted.
    through = dataclasses.replace(one, product_path=True)
    both = dataclasses.replace(row, scores=(through, row.scores[0]))
    assert "(the answers were marked once)" in modelsetup.model_block(both, a_machine(None))[6]
    # A file its own maker published is said to be that: by the row's flag, not by two names.
    own = dataclasses.replace(row, file=dataclasses.replace(row.file, by_maker=True))
    assert modelsetup.model_block(own, a_machine(None))[2].endswith(
        "prepared as a 4-bit file by its maker"
    )
    same_name = dataclasses.replace(row, file=dataclasses.replace(row.file, maker=row.maker))
    assert modelsetup.model_block(same_name, a_machine(None))[2].endswith(
        'prepared as a 4-bit file by a third party ("Microsoft")'
    )


def test_the_sentence_about_a_32_gb_mac_goes_when_one_is_on_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(check, "small_mac_on_record", lambda: True)
    lines = modelsetup.model_block(stored_row(), a_machine(None, mac=True, gib=128))
    assert lines[6] == "  2 of 18 answers invented (the answers were marked twice)."
    assert lines[1].startswith("This Mac has 128 GB of memory.")


# -- the model file: the question and the download ----------------------------------------------


@pytest.mark.parametrize("reply", ["n", "", "N", "nope"])
def test_asked_anything_but_yes_nothing_is_downloaded(scene: Scene, reply: str) -> None:
    console, fetcher = Console(reply), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 1
    assert console.said[0] == ENGINE_OK
    assert console.said[1:-1] == modelsetup.model_block(scene.row, scene.machine)
    assert console.said[-1] == "Nothing was downloaded."
    assert console.asked == ["Download now? [y/N] "]
    assert fetcher.calls == []
    assert scene.starts() == []
    # Not even the folder was made.
    assert not modelstore.check_json_path().parent.exists()


def test_asked_yes_the_file_is_fetched_from_the_rows_address_and_tested(scene: Scene) -> None:
    # A Mac with 16 GB: there the list's first row is the default (from 32 GB up the second is).
    scene.machine = a_machine(scene.packages, mac=True, gib=16)
    console, fetcher = Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 0
    row = scene.row
    assert fetcher.calls == [
        {
            "url": readers.address(row),
            "dest": modelstore.file_path(row),
            "size": row.file.bytes,
            "sha256": row.file.sha256,
            "hosts": ("huggingface.co", "hf.co"),
        }
    ]
    assert fetcher.calls[0]["url"].startswith(f"https://huggingface.co/{row.file.hub}/resolve/")
    assert console.said[-3:] == [
        COMPLETE,
        ANSWERED,
        "The model runs on this Mac's graphics processor.",
    ]
    note = modelstore.read_note(row)
    assert note is not None
    assert note["how"] == "download"
    assert note["row"] == ROW_ID
    assert modelstore.state(row) == modelstore.PRESENT
    assert modelstore.verify(row)
    # The self-test wrote its part of the file beside the model, and only its part.
    held = check.load_saved()
    assert held is not None
    assert set(held) == {"format", "selftest"}
    assert held["selftest"]["row"] == ROW_ID
    assert held["selftest"]["line"] == ""
    assert held["selftest"]["tries"]["file_limit"] == {
        "tried": True,
        "loaded": True,
        "answered": True,
    }
    assert sorted(entry.name for entry in modelstore.check_dir().iterdir()) == sorted(
        ["check.json", row.file.name, f"{row.file.name}.json"]
    )


@pytest.mark.parametrize(
    ("parts", "last"),
    [
        ({}, "The model runs on this computer's graphics processor."),
        ({"load": {"gpu_layers": [20, 33]}}, RUN_CHECK),
        ({"load": {"gpu_layers": "not known"}}, RUN_CHECK),
        ({"info": {"gpu_build": False}, "load": {"gpu_layers": "not known"}}, RUN_CHECK),
    ],
)
def test_the_graphics_processor_is_named_only_on_the_engines_own_report(
    scene: Scene, parts: dict[str, Any], last: str
) -> None:
    scene.table(**parts)
    console = Console()
    assert setup(scene, console, yes=True) == 0
    assert console.asked == []
    assert console.said[-3:] == [COMPLETE, ANSWERED, last]


FETCH_FAILURES = [
    ("stopped", detail, f"The download stopped: {detail}. Run the command again to continue.")
    for detail in (
        "no connection",
        "the connection broke",
        "the site answered 503",
        "the site's certificate could not be checked",
        "the part file is not a plain file",
        "another program is writing the part file",
        "the part file could not be read or written",
    )
] + [
    (
        "no_certificates",
        "",
        "This Python has no root certificates, so the address cannot be checked. Fetch the file "
        "with your browser from {address} and run `wdva gate setup --from FILE`.",
    ),
    (
        "not_the_file",
        "another SHA-256 than expected",
        "The file is not the one that was measured, so it was deleted.",
    ),
    (
        "redirected",
        "http://elsewhere.example",
        "The download was redirected somewhere unexpected and was stopped.",
    ),
    ("gone", "", "The file is no longer at its address."),
    ("disk_full", "2491874272", "Not enough free disk: 2.5 GB are needed."),
    ("disk_full", "4096", "Not enough free disk: 1 MB are needed."),
]


@pytest.mark.parametrize(("code", "detail", "sentence"), FETCH_FAILURES)
def test_each_failure_of_the_download_has_its_sentence(
    scene: Scene, code: str, detail: str, sentence: str
) -> None:
    console, fetcher = Console("y"), Fetcher(fails=fetch.FetchError(code, detail))
    assert setup(scene, console, fetcher=fetcher) == 1
    assert console.said[-1] == sentence.format(address=readers.address(scene.row))
    assert len(fetcher.calls) == 1
    assert scene.starts() == []  # no self-test without the file
    assert modelstore.read_note(scene.row) is None
    assert check.load_saved() is None


def test_the_sentences_cover_every_code_of_the_download_but_the_callers_own_fault(
    scene: Scene,
) -> None:
    assert set(modelsetup.FETCH_SENTENCES) == set(fetch.CODES) - {"bad_request"}
    console = Console("y")
    wrong = Fetcher(fails=fetch.FetchError("bad_request", "size and SHA-256 are required"))
    with pytest.raises(GateError, match="size and SHA-256 are required"):
        setup(scene, console, fetcher=wrong)


# -- the model file: a file the owner brought ---------------------------------------------------


def test_a_file_the_owner_brought_is_taken_when_it_is_the_measured_one(
    scene: Scene, tmp_path: Path
) -> None:
    stick = tmp_path / "stick" / "model.gguf"
    stick.parent.mkdir()
    stick.write_bytes(BODY)
    console, fetcher = Console(), Fetcher()
    assert setup(scene, console, fetcher=fetcher, source=str(stick)) == 0
    assert console.asked == []
    assert fetcher.calls == []
    assert console.said == [ENGINE_OK, COMPLETE, ANSWERED, console.said[-1]]
    assert stick.read_bytes() == BODY  # copied, not moved
    assert modelstore.verify(scene.row)
    note = modelstore.read_note(scene.row)
    assert note is not None
    assert note["how"] == "file"


def test_a_note_that_cannot_be_written_fails_neither_a_download_nor_a_file_that_was_brought(
    scene: Scene, tmp_path: Path
) -> None:
    """Decision L4.8: the file is there and verified; the note beside it decides nothing."""
    modelstore.ensure_dir()
    in_the_way = modelstore.note_path(scene.row)
    in_the_way.mkdir()
    (in_the_way / "something").write_text("x", encoding="utf-8")
    console, fetcher = Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 0
    assert len(fetcher.calls) == 1
    assert console.said[-3:-1] == [COMPLETE, ANSWERED]
    assert modelstore.verify(scene.row)
    assert modelstore.read_note(scene.row) is None

    modelstore.file_path(scene.row).unlink()
    stick = tmp_path / "stick.gguf"
    stick.write_bytes(BODY)
    console = Console()
    assert setup(scene, console, source=str(stick)) == 0
    assert console.said[1:3] == [COMPLETE, ANSWERED]
    assert modelstore.verify(scene.row)
    assert modelstore.read_note(scene.row) is None
    assert in_the_way.is_dir()


def test_a_file_with_one_changed_byte_is_refused_and_leaves_nothing(
    scene: Scene, tmp_path: Path
) -> None:
    changed = bytearray(BODY)
    changed[1000] ^= 1
    stick = tmp_path / "model.gguf"
    stick.write_bytes(bytes(changed))
    console = Console()
    assert setup(scene, console, source=str(stick)) == 1
    assert console.said == [ENGINE_OK, "This file is not on the list of measured files."]
    assert list(modelstore.check_dir().iterdir()) == []
    assert scene.starts() == []
    # A file of another size is refused before a folder is even made.
    shutil.rmtree(modelstore.check_dir())
    stick.write_bytes(BODY + b"more")
    assert setup(scene, console, source=str(stick)) == 1
    assert console.said[-1] == "This file is not on the list of measured files."
    assert not modelstore.check_json_path().parent.exists()
    # A file that is not there is said in the store's own words, by the command line.
    with pytest.raises(ModelStoreError, match="cannot be read"):
        setup(scene, console, source=str(tmp_path / "nothing.gguf"))


# -- the model file: only hashing ---------------------------------------------------------------


def test_verify_hashes_the_file_that_is_there_and_does_nothing_else(scene: Scene) -> None:
    console, fetcher, installer = Console(), Fetcher(), Installer(scene)

    def verify() -> tuple[int, list[str]]:
        console.said.clear()
        code = setup(scene, console, fetcher=fetcher, installer=installer, verify=True)
        return code, list(console.said)

    assert verify() == (2, ["The model file is missing."])
    path = put_model(scene.row)
    assert verify() == (0, [COMPLETE])
    flipped = bytearray(BODY)
    flipped[3000] ^= 1
    path.write_bytes(bytes(flipped))
    assert verify() == (2, ["The model file is not the one that was measured and is not used."])
    path.write_bytes(BODY[:-1])
    assert verify()[0] == 2
    path.unlink()
    modelstore.part_path(scene.row).write_bytes(BODY[:10])
    assert verify() == (2, ["The model file is missing."])
    # It needs no engine, asks nothing and starts nothing.
    without_engine(scene)
    put_model(scene.row)
    assert verify() == (0, [COMPLETE])
    assert (console.asked, fetcher.calls, installer.commands, scene.starts()) == ([], [], [], [])
    assert check.load_saved() is None
    scene.machine = a_machine(scene.packages, gib=4)
    assert verify() == (2, ["No measured model fits this computer's memory (4 GB)."])
    scene.machine = a_machine(scene.packages, gib=0)
    assert verify() == (2, ["This computer did not say how much memory it has."])


def test_verify_hashes_every_models_file_in_the_folder_as_the_check_checks_them(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """Decision R4: --verify checks every row whose file lies in the models folder, each
    under its own heading where there are several, as `wdva gate check` does; the exit
    code is that of the worst."""
    polish = with_polish(scene)
    console, fetcher, installer = Console(), Fetcher(), Installer(scene)

    def verify(**more: Any) -> tuple[int, list[str]]:
        console.said.clear()
        code = setup(scene, console, fetcher=fetcher, installer=installer, verify=True, **more)
        return code, list(console.said)

    def heading(row: Row) -> str:
        return check.ROW_HEADING.format(
            name=row.name, languages=" and ".join(check.LANGUAGE_WORDS[c] for c in row.languages)
        )

    first = put_model(scene.row)
    # The Polish row's file is not there: it is not named, as before.
    assert verify() == (0, [COMPLETE])
    path = put_model(polish)
    assert verify() == (0, [heading(scene.row), COMPLETE, heading(polish), COMPLETE])
    assert heading(polish) == "Polski, for questions in Polish:"
    flipped = bytearray(BODY)
    flipped[3000] ^= 1
    path.write_bytes(bytes(flipped))
    assert verify() == (
        2,
        [heading(scene.row), COMPLETE, heading(polish), modelsetup.NOT_MEASURED],
    )
    path.write_bytes(BODY[:-1])  # another size: not the measured file either
    assert verify() == (
        2,
        [heading(scene.row), COMPLETE, heading(polish), modelsetup.NOT_MEASURED],
    )
    path.write_bytes(BODY)
    first.unlink()
    assert verify() == (2, [heading(scene.row), modelsetup.MISSING, heading(polish), COMPLETE])
    put_model(scene.row)
    # A named row is verified alone.
    assert verify(reader=polish.id) == (0, [COMPLETE])
    # It asks nothing, fetches nothing, installs nothing, starts nothing and writes nothing.
    assert (console.asked, fetcher.calls, installer.commands, scene.starts()) == ([], [], [], [])
    assert check.load_saved() is None
    capsys.readouterr()
    # A row whose run through the app is not marked yet is not verified, and said so.
    scene.listed = made_up_list(polish="measured")
    assert verify() == (0, [COMPLETE])
    assert check.NOT_CHECKED.format(name=polish.name) in capsys.readouterr().err


# -- the model file: what is already there ------------------------------------------------------


def test_a_file_that_is_already_there_is_hashed_and_tested_without_a_question(
    scene: Scene,
) -> None:
    put_model(scene.row)
    console, fetcher = Console(), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 0
    assert console.asked == []
    assert fetcher.calls == []
    assert console.said == [
        ENGINE_OK,
        COMPLETE,
        ANSWERED,
        "The model runs on this computer's graphics processor.",
    ]


def test_another_file_in_its_place_is_said_and_the_download_offered(scene: Scene) -> None:
    flipped = bytearray(BODY)
    flipped[10] ^= 1
    put_model(scene.row, bytes(flipped))
    console, fetcher = Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 0
    assert console.said[1] == "The model file is not the one that was measured and is not used."
    assert console.said[2:-3] == modelsetup.model_block(scene.row, scene.machine)
    assert len(fetcher.calls) == 1
    assert modelstore.verify(scene.row)
    # A download that stopped half way is gone on with after the same question.
    modelstore.file_path(scene.row).unlink()
    modelstore.part_path(scene.row).write_bytes(BODY[:100])
    console = Console("n")
    assert setup(scene, console, fetcher=fetcher) == 1
    assert console.said[1:-1] == modelsetup.model_block(scene.row, scene.machine)


def test_a_folder_of_model_files_that_others_can_read_is_refused_in_its_own_words(
    scene: Scene,
) -> None:
    folder = modelstore.ensure_dir()
    folder.chmod(0o755)
    stick = scene.home / "model.gguf"
    stick.write_bytes(BODY)
    try:
        for flags in ({}, {"verify": True}, {"yes": True}, {"source": str(stick)}):
            console, fetcher = Console("y"), Fetcher()
            with pytest.raises(ModelStoreError, match="chmod 700"):
                setup(scene, console, fetcher=fetcher, **flags)
            # Said at once: nothing is called another file first, and nothing is asked or fetched.
            assert console.said == ([] if "verify" in flags else [ENGINE_OK])
            assert (console.asked, fetcher.calls) == ([], [])
    finally:
        folder.chmod(0o700)


def test_no_row_for_this_much_memory_is_said_after_the_engine(scene: Scene) -> None:
    scene.machine = a_machine(scene.packages, gib=4)
    console, fetcher = Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 2
    assert console.said == [ENGINE_OK, "No measured model fits this computer's memory (4 GB)."]
    assert console.asked == []
    assert fetcher.calls == []


# -- the self-test ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("behaviour", "line", "code"),
    [
        (
            {"load": {"refuse_with": "out_of_memory"}},
            "FAILED: the model could not be loaded: not enough memory.",
            1,
        ),
        (
            {"load": {"refuse_with": "bad_file"}},
            "FAILED: the model could not be loaded: the list does not fit the file.",
            1,
        ),
        (
            {"answer": {"die_after_request": True}},
            "FAILED: the model stopped while answering: the engine stopped.",
            1,
        ),
    ],
)
def test_a_self_test_that_fails_ends_with_the_checks_line_and_code(
    scene: Scene, behaviour: dict[str, Any], line: str, code: int
) -> None:
    put_model(scene.row)
    earlier = {"verdict": {"line": "PASSED on this computer.", "code": 0}}
    assert check.save("check", earlier)
    scene.table(behaviour=behaviour)
    console = Console()
    assert setup(scene, console) == code
    assert console.said == [ENGINE_OK, COMPLETE, line]
    held = check.load_saved()
    assert held is not None
    assert held["selftest"]["line"] == line
    assert held["selftest"]["seconds"] is None
    assert held["check"] == earlier  # the check's own part is not the setup's to write
    # The file stays, with its note if it had one.
    assert modelstore.verify(scene.row)


# -- a row by its id ----------------------------------------------------------------------------


def test_a_row_can_be_named_by_its_id(scene: Scene, capsys: pytest.CaptureFixture[str]) -> None:
    scene.listed = made_up_list(status="measured")
    scene.row = scene.listed.rows[0]
    console, fetcher = Console("y"), Fetcher()
    # Nothing is chosen while no row's run through the app itself is marked.
    assert setup(scene, console, fetcher=fetcher) == 2
    assert console.said[-1] == "No measured model fits this computer's memory (16 GB)."
    assert capsys.readouterr().err == ""
    console.said.clear()
    assert setup(scene, console, fetcher=fetcher, reader=ROW_ID) == 0
    assert capsys.readouterr().err == (
        "Phi-4-mini is on the list as measured, but its answers through the app itself are "
        "not marked yet. The app does not use it until they are.\n"
    )
    assert console.said[2] == "This computer has 16 GB of memory. The model you named:"
    assert len(fetcher.calls) == 1
    console.said.clear()
    assert setup(scene, console, reader="no-such-row") == 2
    assert console.said == ["no-such-row is not on the list of measured models that can answer."]
    scene.machine = a_machine(scene.packages, gib=4)
    console.said.clear()
    assert setup(scene, console, reader=ROW_ID) == 2
    assert console.said[-1] == "No measured model fits this computer's memory (4 GB)."


def test_on_a_computer_that_did_not_say_its_memory_a_row_can_still_be_named(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """Decision L4.5: the reason is said as it is, and ``--reader`` still works there."""
    scene.machine = a_machine(scene.packages, gib=0)
    console, fetcher = Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 2
    assert console.said[-1] == "This computer did not say how much memory it has."
    assert modelsetup.NO_MEMORY == check.NO_MEMORY == console.said[-1]
    assert fetcher.calls == []
    console.said.clear()
    assert setup(scene, console, fetcher=fetcher, reader=ROW_ID) == 0
    assert console.said[2] == (
        "This computer did not say how much memory it has. The model you named:"
    )
    assert not any("0 GB of memory" in line for line in console.said)
    assert len(fetcher.calls) == 1
    # One warning line, on the error stream: nothing was held against a budget.
    assert capsys.readouterr().err == check.NOT_HELD + "\n"
    # With --verify too, and never where the computer gave a figure or no model was named.
    assert setup(scene, console, reader=ROW_ID, verify=True) == 0
    assert capsys.readouterr().err == check.NOT_HELD + "\n"
    scene.machine = a_machine(scene.packages, gib=16)
    assert setup(scene, console, reader=ROW_ID, verify=True) == 0
    assert capsys.readouterr().err == ""


# -- through the command line -------------------------------------------------------------------


def at_the_command_line(scene: Scene) -> None:
    scene.monkeypatch.setattr(readers, "load", lambda: scene.listed)
    scene.monkeypatch.setattr(Machine, "here", classmethod(lambda cls: scene.machine))
    scene.monkeypatch.setattr(check, "reference", lambda row_id: reference_for(scene.row))


def test_the_command_hands_on_the_real_download_and_asked_no_connects_nowhere(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    at_the_command_line(scene)
    handed: dict[str, Any] = {}
    real = modelsetup.run

    def spy(**arguments: Any) -> int:
        handed.update(arguments)
        return real(**arguments)

    monkeypatch.setattr(modelsetup, "run", spy)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr("builtins.input", lambda prompt: print(prompt, end="") or "n")
    assert cli.main(["gate", "setup"]) == 1
    out = capsys.readouterr().out
    assert out.endswith("Download now? [y/N] Nothing was downloaded.\n")
    assert handed["download"] is fetch.download
    assert handed["errors"] is fetch.FetchError
    assert set(handed) == {
        "download",
        "errors",
        "source",
        "verify",
        "yes",
        "no_model",
        "reader",
        "with_polish",
    }
    assert handed["with_polish"] is False
    assert not modelstore.check_json_path().parent.exists()


def test_the_command_ends_with_two_when_the_input_ends_at_the_question(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    at_the_command_line(scene)

    def ended(prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", ended)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["gate", "setup"])
    assert stopped.value.code == 2
    assert "input ended before a required answer was given" in capsys.readouterr().err


def test_the_command_fetches_through_the_function_it_was_handed(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    at_the_command_line(scene)
    fetcher = Fetcher()
    monkeypatch.setattr(fetch, "download", fetcher)
    assert cli.main(["gate", "setup", "--yes"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-3:] == [
        COMPLETE,
        ANSWERED,
        "The model runs on this computer's graphics processor.",
    ]
    assert len(fetcher.calls) == 1
    assert cli.main(["gate", "setup", "--verify"]) == 0
    assert capsys.readouterr().out == COMPLETE + "\n"
    # And the check that follows finds the file and writes its own part beside the self-test's.
    assert cli.main(["gate", "check"]) == 0
    held = check.load_saved()
    assert held is not None
    assert set(held) == {"format", "selftest", "check"}


# -- the line that is rewritten while bytes arrive ----------------------------------------------


class Terminal:
    def __init__(self, watched: bool) -> None:
        self.watched, self.written = watched, ""

    def isatty(self) -> bool:
        return self.watched

    def write(self, text: str) -> None:
        self.written += text

    def flush(self) -> None:
        pass


def test_the_bar_shows_gigabytes_done_and_minutes_left(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(modelsetup.time, "monotonic", lambda: clock[0])
    terminal = Terminal(True)
    bar = modelsetup._Bar(terminal, minutes=True)
    size = 2_491_874_272
    bar(0, size)
    clock[0] += 10
    bar(100_000_000, size)  # ten megabytes a second: 240 seconds are left
    clock[0] += 0.1
    bar(101_000_000, size)  # too soon after the last line to draw another
    clock[0] += 10
    bar(size, size)
    bar.end()
    assert terminal.written.split("\r")[1:] == [
        "  0.0 of 2.5 GB",
        "  0.1 of 2.5 GB, about 4 minutes left",
        "  2.5 of 2.5 GB".ljust(len("  0.1 of 2.5 GB, about 4 minutes left")) + "\n",
    ]
    # Without somebody watching nothing is written, and a copy shows no minutes.
    quiet = Terminal(False)
    silent = modelsetup._Bar(quiet, minutes=True)
    silent(1, 2)
    silent.end()
    assert quiet.written == ""
    copying = Terminal(True)
    bar = modelsetup._Bar(copying, minutes=False)
    bar(0, size)
    clock[0] += 5
    bar(size // 2, size)
    assert "minute" not in copying.written


# -- who may connect ----------------------------------------------------------------------------


def test_the_setup_module_connects_to_nothing_itself() -> None:
    source = Path(modelsetup.__file__).read_text(encoding="utf-8")
    imported = [name for name, _, _ in imports_of(source, "wdva.gate.modelsetup")]
    clients = {"wdva.fetch", "urllib", "ssl", "socket", "http", "subprocess"}
    assert [name for name in imported if is_or_under(name, clients)] == []
    # Nor does it open a vault.
    vaults = {"wdva.gate.store", "wdva.gate.core", "wdva.gate.ledger", "wdva.vault", "wdva.keys"}
    assert [name for name in imported if is_or_under(name, vaults)] == []


def test_what_the_setup_writes_into_the_folder_holds_no_text_of_a_question(scene: Scene) -> None:
    console = Console()
    assert setup(scene, console, yes=True) == 0
    data = check.bench()
    first = data.questions[data.draw[0]]["question"]
    said = "\n".join(console.said)
    assert first not in said
    for entry in modelstore.check_dir().iterdir():
        if entry.suffix == ".json":
            assert first not in entry.read_text(encoding="utf-8")
            json.loads(entry.read_text(encoding="utf-8"))
    assert hashlib.sha256(modelstore.file_path(scene.row).read_bytes()).hexdigest() == (
        scene.row.file.sha256
    )


def test_the_listed_rows_can_be_set_up_by_their_ids() -> None:
    # Whatever the list holds: each reader row either is chosen or can be named.
    listed: Readers = readers.load()
    for row in listed.rows:
        if row.role != "reader" or row.status == "refused":
            assert check.pick(listed, 128 * GIB, row.id) == (None, "unknown")
            continue
        found, word = check.pick(listed, 128 * GIB, row.id)
        assert found is row
        assert word in ("", "unmarked")
        assert modelsetup.model_block(row, a_machine(None, mac=True, gib=128), named=True)


# -- the row for Polish questions, as a second question (decision P2.5) ---------------------------


def with_polish(scene: Scene) -> Row:
    scene.listed = made_up_list(polish="product-path")
    scene.row = scene.listed.rows[0]
    polish = readers.row_by_id("made-up.polish", readers=scene.listed)
    assert polish is not None
    assert readers.choose(scene.machine.memory_bytes, readers=scene.listed, language="pl") == polish
    assert readers.choose(scene.machine.memory_bytes, readers=scene.listed, language="en") == (
        scene.row
    )
    return polish


def test_where_a_polish_row_fits_it_is_offered_as_a_second_question(scene: Scene) -> None:
    polish = with_polish(scene)
    console, fetcher = Console("y", "y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 0
    assert console.asked == [modelsetup.MODEL_QUESTION, modelsetup.SECOND_QUESTION]
    assert console.asked[-1] == "Download it too? [y/N] "
    assert [call["dest"] for call in fetcher.calls] == [
        modelstore.file_path(scene.row),
        modelstore.file_path(polish),
    ]
    assert fetcher.calls[1]["url"] == readers.address(polish)
    intro = modelsetup.SECOND_INTRO.format(language="Polish", word="computer")
    assert intro in console.said
    after = console.said[console.said.index(intro) :]
    assert f"  Its address: {readers.address(polish)}" in after
    assert after[-3:] == [
        COMPLETE,
        ANSWERED,
        "The model runs on this computer's graphics processor.",
    ]
    # The self-test of each row is kept: the first as before, the second beside it.
    held = check.load_saved()
    assert held is not None
    assert held["selftest"]["row"] == scene.row.id
    (other,) = held["selftest"]["other_rows"]
    assert other["row"] == polish.id
    # A second run finds both files there and asks nothing.
    console = Console()
    assert setup(scene, console, fetcher=fetcher) == 0
    assert console.asked == []
    assert console.said[-1] == modelsetup.SECOND_THERE.format(language="Polish", name=polish.name)


@pytest.mark.parametrize("reply", ["", "n", "no"])
def test_a_computer_that_only_wants_english_downloads_nothing_more(
    scene: Scene, reply: str
) -> None:
    polish = with_polish(scene)
    console, fetcher = Console("y", reply), Fetcher()
    assert setup(scene, console, fetcher=fetcher) == 0
    assert [call["dest"] for call in fetcher.calls] == [modelstore.file_path(scene.row)]
    assert console.said[-1] == (
        "Nothing more was downloaded. Questions in Polish are answered by the model above."
    )
    assert modelstore.state(polish) == modelstore.MISSING
    held = check.load_saved()
    assert held is not None
    assert "other_rows" not in held["selftest"]


def test_without_a_row_of_its_own_for_polish_there_is_one_question(scene: Scene) -> None:
    """The shipped list's case today: the English row answers Polish questions too."""
    assert readers.choose(scene.machine.memory_bytes, readers=scene.listed, language="pl") == (
        scene.row
    )
    console = Console("y")
    assert setup(scene, console) == 0
    assert console.asked == [modelsetup.MODEL_QUESTION]


def test_a_named_row_or_a_brought_file_gets_no_second_question(scene: Scene) -> None:
    with_polish(scene)
    console = Console("y")
    assert setup(scene, console, reader=scene.row.id) == 0
    assert console.asked == [modelsetup.MODEL_QUESTION]
    modelstore.file_path(scene.row).unlink()
    brought = scene.home / "brought.gguf"
    brought.write_bytes(BODY)
    console = Console()
    assert setup(scene, console, source=str(brought)) == 0
    assert console.asked == []


def test_yes_leaves_the_second_question_at_no(scene: Scene) -> None:
    """Decision R3: --yes answers the questions about the engine and the first model; the
    second question's answer is no unless --with-polish is given, so a scripted setup of a
    Mac that only wants English fetches nothing more."""
    polish = with_polish(scene)
    console, fetcher = Console(), Fetcher()
    assert setup(scene, console, fetcher=fetcher, yes=True) == 0
    assert console.asked == []
    assert [call["dest"] for call in fetcher.calls] == [modelstore.file_path(scene.row)]
    assert console.said[-1] == (
        "Nothing more was downloaded. Questions in Polish are answered by the model above."
    )
    assert modelstore.state(polish) == modelstore.MISSING


@pytest.mark.parametrize("yes", [True, False])
def test_with_polish_fetches_the_polish_row_without_the_second_question(
    scene: Scene, yes: bool
) -> None:
    polish = with_polish(scene)
    console, fetcher = Console() if yes else Console("y"), Fetcher()
    assert setup(scene, console, fetcher=fetcher, yes=yes, with_polish=True) == 0
    assert console.asked == ([] if yes else [modelsetup.MODEL_QUESTION])
    assert [call["dest"] for call in fetcher.calls] == [
        modelstore.file_path(scene.row),
        modelstore.file_path(polish),
    ]
    assert modelsetup.SECOND_INTRO.format(language="Polish", word="computer") in console.said
    held = check.load_saved()
    assert held is not None
    assert [one["row"] for one in held["selftest"]["other_rows"]] == [polish.id]


def test_with_polish_where_no_row_of_its_own_for_polish_fits_says_so(scene: Scene) -> None:
    """A list without a row of its own for Polish, or a computer the Polish row does not fit.

    The model for English is set up, but what was asked for did not come: the
    command does not end as done (exit 2), so a script can tell."""
    console, fetcher = Console(), Fetcher()
    assert setup(scene, console, fetcher=fetcher, yes=True, with_polish=True) == 2
    assert [call["dest"] for call in fetcher.calls] == [modelstore.file_path(scene.row)]
    assert console.said[-1] == modelsetup.NO_SECOND.format(language="Polish")
    assert console.said[-1] == (
        "No model of its own for questions in Polish fits this computer. "
        "Questions in Polish are answered by the model above."
    )


def test_with_polish_says_a_fitting_row_is_not_set_to_answer_yet(scene: Scene) -> None:
    """The shipped list's case today: Bielik fits a 32 GB computer but is "measured".

    The owner is told that, not that it does not fit; nothing is fetched for
    it and the command ends with 2."""
    scene.listed = made_up_list(polish="measured")
    scene.row = scene.listed.rows[0]
    polish = readers.row_by_id("made-up.polish", readers=scene.listed)
    assert polish is not None
    assert readers.fits(polish, scene.machine.memory_bytes, scene.listed.budget_gb, None)
    assert not readers.may_answer(polish)
    console, fetcher = Console(), Fetcher()
    assert setup(scene, console, fetcher=fetcher, yes=True, with_polish=True) == 2
    assert [call["dest"] for call in fetcher.calls] == [modelstore.file_path(scene.row)]
    assert console.said[-1] == modelsetup.NOT_YET_SECOND.format(language="Polish", name="Polski")
    assert console.said[-1] == (
        "The model of its own for questions in Polish, Polski, fits this computer but is not set "
        "to answer yet, so it was not downloaded. "
        "Questions in Polish are answered by the model above."
    )
    assert "fits this computer. " not in console.said[-1]


def test_a_row_not_set_to_answer_is_said_to_fit_only_where_it_fits(scene: Scene) -> None:
    """A row that may not answer, on a computer its memory does not fit, or that a check
    found too large here: the sentence that says it fits is not chosen."""
    listed = made_up_list(polish="measured")
    polish = readers.row_by_id("made-up.polish", readers=listed)
    assert polish is not None
    assert modelsetup._not_yet_answering(listed, scene.machine, "pl", ()) == polish
    assert modelsetup._not_yet_answering(listed, scene.machine, "pl", (polish.id,)) is None
    nowhere = dataclasses.replace(scene.machine, memory_bytes=0)
    assert modelsetup._not_yet_answering(listed, nowhere, "pl", ()) is None
    # A row that may answer is not one that waits.
    assert (
        modelsetup._not_yet_answering(made_up_list(polish="product-path"), scene.machine, "pl", ())
        is None
    )


def saved_check_found_too_large(scene: Scene, row: Row) -> None:
    """A check on this computer, with this engine and file, found ``row`` over its budget."""
    modelstore.ensure_dir()
    assert check.save(
        "check",
        {
            "date": "2026-11-27T10:00:00Z",
            "engine": {"version": VERSION, "gpu_build": True, "as_measured": True},
            "row": scene.row.id,
            "file_sha256": scene.row.file.sha256,
            "memory": {"fits_this": True},
            "verdict": {"line": "PASSED on this computer.", "code": 0},
            "other_rows": [
                {
                    "row": row.id,
                    "file_sha256": row.file.sha256,
                    "engine": {"version": VERSION},
                    "memory": {"fits_this": False},
                    "verdict": {"code": 1},
                }
            ],
        },
    )


@pytest.mark.parametrize("with_flag", [True, False])
def test_a_polish_row_a_check_found_too_large_here_is_neither_fetched_nor_offered(
    scene: Scene, with_flag: bool
) -> None:
    """The app leaves such a row out (``answering.facts``), so the setup fetches no file for it."""
    polish = with_polish(scene)
    saved_check_found_too_large(scene, polish)
    console, fetcher = (Console(), Fetcher()) if with_flag else (Console("y", "y"), Fetcher())
    code = setup(scene, console, fetcher=fetcher, yes=with_flag, with_polish=with_flag)
    assert [call["dest"] for call in fetcher.calls] == [modelstore.file_path(scene.row)]
    assert modelsetup.SECOND_QUESTION not in console.asked
    if with_flag:
        assert code == 2
        assert console.said[-1] == modelsetup.NO_SECOND.format(language="Polish")
    else:
        assert code == 0


def test_a_check_of_another_engine_or_file_does_not_keep_the_polish_row_out(scene: Scene) -> None:
    polish = with_polish(scene)
    for changed in ({"file_sha256": "ef" * 32}, {"engine": {"version": "0.0.1"}}):
        saved_check_found_too_large(scene, dataclasses.replace(polish))
        held = check.load_saved()
        assert held is not None
        part = copy.deepcopy(dict(held["check"]))
        part["other_rows"][0].update(changed)
        assert check.save("check", part)
        assert check.found_too_large(part, scene.listed, VERSION) == []
    assert check.found_too_large({}, scene.listed, VERSION) == []
    saved_check_found_too_large(scene, polish)
    held = check.load_saved()
    assert held is not None
    assert check.found_too_large(held["check"], scene.listed, VERSION) == [polish.id]


def test_a_polish_row_fetched_by_its_id_answers_polish_as_the_guide_says(scene: Scene) -> None:
    """The file of a row for Polish alone answers Polish questions however it came into the
    folder: here by ``--reader``, without the second question (decision R1, finding F3 of the
    b7 review). The guide says so, and does not tie it to the second question alone."""
    polish = with_polish(scene)
    console = Console()
    assert setup(scene, console, fetcher=Fetcher(), reader=polish.id, yes=True) == 0
    assert modelsetup.SECOND_QUESTION not in console.asked
    assert modelstore.state(polish) == modelstore.PRESENT
    present = [
        one
        for one in readers.fitting(scene.machine.memory_bytes, readers=scene.listed, language="pl")
        if modelstore.state(one) == modelstore.PRESENT
    ]
    assert readers.default_for(present, "pl") == polish
    guide = " ".join((ROOT / "docs" / "GATE.md").read_text(encoding="utf-8").split())
    assert (
        "Where Bielik's file is in the models folder, it would answer your Polish questions."
        in guide
    )
    assert "The app does not ask how the file came there" in guide
    assert "If you say yes to Bielik at setup, it answers" not in guide


def test_with_polish_is_not_taken_with_a_named_row(scene: Scene) -> None:
    with_polish(scene)
    console, fetcher = Console(), Fetcher()
    code = setup(scene, console, fetcher=fetcher, reader=scene.row.id, with_polish=True)
    assert code == 2
    assert console.said == [modelsetup.WITH_POLISH_NAMED]
    assert (console.asked, fetcher.calls) == ([], [])
