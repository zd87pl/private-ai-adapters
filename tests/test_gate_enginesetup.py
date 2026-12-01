"""The engine's install: what is installed, the command that installs it, and the run.

No test here opens a connection or needs the engine. An "engine" below is a few
made-up files in a folder, held against a made-up list; the installer is this
Python running a line of code. Where the real engine is installed, the last
tests hold this module against it and against the process that runs the model.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import wdva
from wdva.gate import enginesetup, hostconfig, reader_child, readers, reading
from wdva.gate.enginesetup import Command, InstalledEngine, Package
from wdva.gate.errors import GateError
from wdva.gate.readers import Readers

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

ROOT = Path(__file__).resolve().parent.parent
SHIPPED: dict[str, Any] = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
LINUX = "manylinux_x86_64"
VERSION = "9.9.9"
FILES = {
    "llama_cpp/llama_cpp.py": b"# the declarations\n",
    "llama_cpp/_ctypes_extensions.py": b"# how a library is loaded\n",
    "llama_cpp/lib/libllama.so": bytes(range(256)) * 16,
    "lib64/libggml.so.1": b"\x7fELF" + bytes(300),
}
"""A made-up engine: the two Python files that run, a library beside them and one elsewhere."""
MARK = "llama_cpp/llama_cpp.py"
"""The file without which a folder of that name is not the engine."""
MARKERS = {
    "macosx_11_0_arm64": "sys_platform == 'darwin' and platform_machine == 'arm64'",
    "manylinux_x86_64": "sys_platform == 'linux' and platform_machine == 'x86_64'",
    "manylinux_aarch64": "sys_platform == 'linux' and platform_machine == 'aarch64'",
}
"""The condition under which requirements/answers.txt installs each platform's file."""


def made_up_list(
    *, version: str = VERSION, withdrawn: tuple[str, ...] = (), keys: tuple[str, ...] | None = None
) -> Readers:
    """The shipped list with its engine replaced by the made-up one."""
    data = copy.deepcopy(SHIPPED)
    hashes = {name: hashlib.sha256(body).hexdigest() for name, body in FILES.items()}
    ready = {
        "url": f"https://github.com/example/engine/releases/download/v{version}/engine.whl",
        "bytes": 30_000_000,
        "sha256": "ab" * 32,
        "python_files": {name: digest for name, digest in hashes.items() if name.endswith(".py")},
        "libraries": {name: digest for name, digest in hashes.items() if not name.endswith(".py")},
    }
    data["engine"]["versions"] = [
        {
            "version": version,
            "gpu_layers_line": "offloaded %d/%d layers to GPU",
            "files": dict.fromkeys(keys or readers.PLATFORM_KEYS, ready),
        }
    ]
    data["engine"]["withdrawn"] = [{"version": number, "why": "a flaw"} for number in withdrawn]
    return readers.parse(data)


def put_engine(folder: Path, version: str | None = VERSION) -> None:
    """Write the made-up engine into a folder of packages, as an installer would."""
    for name, body in FILES.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    # The package's own start, which the process that runs the model never runs.
    (folder / "llama_cpp" / "__init__.py").write_text("raise RuntimeError('imported')\n")
    for old in folder.glob("llama_cpp_python-*.dist-info"):
        shutil.rmtree(old)
    if version is not None:
        about = folder / f"llama_cpp_python-{version}.dist-info"
        about.mkdir()
        (about / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: llama-cpp-python\nVersion: {version}\n"
        )
    (folder / "typing_extensions.py").write_text("TypeAlias = object\n")


def take_engine_away(folder: Path) -> None:
    for name in ("llama_cpp", "lib64"):
        shutil.rmtree(folder / name, ignore_errors=True)
    for old in folder.glob("llama_cpp_python-*.dist-info"):
        shutil.rmtree(old)


def change_one_byte(path: Path) -> None:
    body = bytearray(path.read_bytes())
    body[len(body) // 2] ^= 1
    path.write_bytes(bytes(body))


def found_in(folder: Path, listed: Readers | None = None, key: str = LINUX) -> InstalledEngine:
    return enginesetup.installed_engine(listed or made_up_list(), key=key, folders=[str(folder)])


# -- what is installed ------------------------------------------------------------------------


def test_the_states_are_six_words() -> None:
    assert enginesetup.STATES == (
        "missing",
        "not_measured",
        "other_files",
        "withdrawn",
        "incomplete",
        "ready",
    )


def test_a_folder_without_the_engine_says_missing(tmp_path: Path) -> None:
    assert found_in(tmp_path) == InstalledEngine("missing", None, None)
    assert not found_in(tmp_path).ready

    # What an uninstall left behind is not the engine.
    (tmp_path / "llama_cpp" / "lib").mkdir(parents=True)
    (tmp_path / "llama_cpp" / "lib" / "libllama.so").write_bytes(b"left over")
    assert found_in(tmp_path).state == "missing"

    # Nor is a folder that does not exist.
    assert found_in(tmp_path / "nowhere").state == "missing"


def test_the_listed_engine_with_its_listed_bytes_is_ready(tmp_path: Path) -> None:
    put_engine(tmp_path)
    found = found_in(tmp_path)
    assert found == InstalledEngine("ready", VERSION, str(tmp_path))
    assert found.ready
    assert not found.needs_replacing


@pytest.mark.parametrize("name", sorted(FILES))
def test_one_changed_byte_in_any_file_that_runs_is_named(tmp_path: Path, name: str) -> None:
    put_engine(tmp_path)
    change_one_byte(tmp_path / name)
    found = found_in(tmp_path)
    assert (found.state, found.differs, found.version) == ("other_files", (name,), VERSION)
    assert found.needs_replacing
    assert not found.ready

    (tmp_path / name).unlink()
    if name == MARK:
        assert found_in(tmp_path).state == "missing"
    else:
        assert found_in(tmp_path).differs == (name,)


def test_every_file_that_differs_is_named_in_the_order_of_the_paths(tmp_path: Path) -> None:
    put_engine(tmp_path)
    for name in FILES:
        change_one_byte(tmp_path / name)
    assert found_in(tmp_path).differs == tuple(sorted(FILES))


def test_a_file_the_list_does_not_name_changes_nothing(tmp_path: Path) -> None:
    put_engine(tmp_path)
    (tmp_path / "llama_cpp" / "lib" / "libextra.so").write_bytes(b"not listed")
    (tmp_path / "llama_cpp" / "server.py").write_text("print('never run')\n")
    assert found_in(tmp_path).state == "ready"


def test_a_version_the_list_does_not_name_was_not_measured(tmp_path: Path) -> None:
    put_engine(tmp_path, version="9.9.8")
    assert found_in(tmp_path) == InstalledEngine("not_measured", "9.9.8", str(tmp_path))

    # An engine that does not say which version it is.
    put_engine(tmp_path, version=None)
    assert found_in(tmp_path) == InstalledEngine("not_measured", None, str(tmp_path))

    # A listed version on a platform the list has no file of it for.
    put_engine(tmp_path)
    only_linux = made_up_list(keys=(LINUX,))
    assert found_in(tmp_path, only_linux).state == "ready"
    assert found_in(tmp_path, only_linux, key="macosx_11_0_arm64").state == "not_measured"
    assert found_in(tmp_path, only_linux, key="win_amd64").state == "not_measured"


def test_a_withdrawn_version_says_so_whatever_its_bytes(tmp_path: Path) -> None:
    listed = made_up_list(withdrawn=("9.9.8",))
    put_engine(tmp_path, version="9.9.8")
    assert found_in(tmp_path, listed) == InstalledEngine("withdrawn", "9.9.8", str(tmp_path))
    change_one_byte(tmp_path / "llama_cpp" / "lib" / "libllama.so")
    assert found_in(tmp_path, listed).state == "withdrawn"
    assert not found_in(tmp_path, listed).needs_replacing


def test_a_module_the_engines_python_files_import_must_be_there(tmp_path: Path) -> None:
    put_engine(tmp_path)
    (tmp_path / "typing_extensions.py").unlink()
    found = found_in(tmp_path)
    assert (found.state, found.lacks) == ("incomplete", ("typing_extensions",))
    assert not found.ready
    # Wrong bytes are said first: they are what an install has to replace.
    change_one_byte(tmp_path / "llama_cpp" / "llama_cpp.py")
    assert found_in(tmp_path).state == "other_files"


def test_the_first_folder_that_holds_the_engine_counts(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    put_engine(second)
    listed = made_up_list()

    def found() -> InstalledEngine:
        return enginesetup.installed_engine(listed, key=LINUX, folders=[str(first), str(second)])

    assert (found().state, found().folder) == ("ready", str(second))
    put_engine(first, version="9.9.8")
    assert (found().state, found().folder, found().version) == ("not_measured", str(first), "9.9.8")


def test_looking_runs_nothing_of_the_engine(tmp_path: Path) -> None:
    put_engine(tmp_path)
    before = set(sys.modules)
    assert found_in(tmp_path).state == "ready"
    # The made-up package's own start raises; nothing imported it.
    assert not {name for name in set(sys.modules) - before if name.split(".")[0] == "llama_cpp"}
    assert str(tmp_path) not in sys.path


def test_the_folders_are_those_an_isolated_start_of_this_python_searches() -> None:
    folders = enginesetup.package_folders()
    done = subprocess.run(
        [sys.executable, "-I", "-c", "import json, sys; print(json.dumps(sys.path))"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    isolated = json.loads(done.stdout)
    assert folders
    # Each folder that exists is searched by an isolated start, in the same order.
    there = [folder for folder in folders if os.path.isdir(folder)]
    assert [folder for folder in isolated if folder in there] == there
    assert enginesetup.platform_key is readers.platform_key


def test_this_module_and_the_models_process_mean_the_same_engine() -> None:
    assert enginesetup._PACKAGE == reader_child._PACKAGE
    assert enginesetup._DISTRIBUTION == reader_child._DISTRIBUTION == readers.load().binding
    assert reader_child._SOURCES[-1] + ".py" == enginesetup._MARK


# -- what would be installed -------------------------------------------------------------------


def test_the_package_is_the_lists_newest_version_for_the_platform() -> None:
    version = SHIPPED["engine"]["versions"][0]
    assert set(version["files"]) == set(readers.PLATFORM_KEYS)
    for key, ready in version["files"].items():
        wanted = enginesetup.package(key=key)
        assert SHIPPED["engine"]["licence"] == "MIT"
        assert wanted == Package(
            name="llama-cpp-python",
            version=version["version"],
            licence=SHIPPED["engine"]["licence"],
            url=ready["url"],
            host="github.com",
            bytes=ready["bytes"],
            sha256=ready["sha256"],
        )
        assert wanted.requirement == f"llama-cpp-python @ {ready['url']}#sha256={ready['sha256']}"
        assert 25_000_000 < wanted.bytes < 35_000_000  # "about 30 MB"
    # This computer's file when no platform is named.
    assert enginesetup.package() == enginesetup.package(key=readers.platform_key() or "none")


def test_no_package_where_the_list_has_no_ready_file() -> None:
    assert enginesetup.package(key="win_amd64") is None
    assert enginesetup.package(key="macosx_10_9_x86_64") is None
    assert enginesetup.package(key=LINUX, readers=made_up_list(keys=("macosx_11_0_arm64",))) is None
    nothing = copy.deepcopy(SHIPPED)
    nothing["engine"]["versions"] = []
    assert enginesetup.package(key=LINUX, readers=readers.parse(nothing)) is None
    assert enginesetup.install_command(key="win_amd64") is None


# -- the command --------------------------------------------------------------------------------


@pytest.fixture
def no_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A PATH with one empty folder: no uv. Returns the folder."""
    folder = tmp_path / "programs"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    return folder


def put_program(folder: Path, name: str = "uv") -> str:
    program = folder / name
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)
    return str(program)


# How the pip command starts: --isolated keeps PIP_* variables and user config out of it.
PIP_START = (
    sys.executable,
    "-m",
    "pip",
    "install",
    "--isolated",
    "--disable-pip-version-check",
    "--no-input",
)


def pip_is(there: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.util.find_spec

    def find_spec(name: str, package: str | None = None) -> Any:
        if name == "pip":
            return real("json") if there else None
        return real(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)


def test_with_uv_on_the_path_the_command_is_uvs(
    no_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv = put_program(no_uv)
    pip_is(True, monkeypatch)
    wanted = enginesetup.package(key=LINUX)
    assert wanted is not None

    command = enginesetup.install_command(key=LINUX)

    assert command == Command(
        "uv",
        (
            uv,
            "pip",
            "install",
            "--no-config",
            "--python",
            sys.executable,
            "--no-deps",
            wanted.requirement,
        ),
        wanted,
    )
    assert shlex.split(command.line) == list(command.argv)
    assert command.line.count("#sha256=" + wanted.sha256) == 1


def test_without_uv_the_command_is_this_pythons_pip(
    no_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pip_is(True, monkeypatch)
    wanted = enginesetup.package(key=LINUX)
    assert wanted is not None

    command = enginesetup.install_command(key=LINUX)

    assert command == Command("pip", (*PIP_START, "--no-deps", wanted.requirement), wanted)
    assert shlex.split(command.line) == list(command.argv)


def test_with_neither_there_is_a_line_to_show_and_no_installer(
    no_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pip_is(False, monkeypatch)
    wanted = enginesetup.package(key=LINUX)
    assert wanted is not None

    command = enginesetup.install_command(key=LINUX)

    assert command is not None
    assert command.installer is None
    assert command.argv == (
        "uv",
        "pip",
        "install",
        "--no-config",
        "--python",
        sys.executable,
        "--no-deps",
        wanted.requirement,
    )


def test_a_program_in_the_current_folder_is_not_taken_for_uv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put_program(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", ".")
    pip_is(True, monkeypatch)
    command = enginesetup.install_command(key=LINUX)
    assert command is not None
    assert command.installer == "pip"


def test_replacing_adds_each_installers_words_for_it(
    no_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pip_is(True, monkeypatch)
    wanted = enginesetup.package(key=LINUX)
    assert wanted is not None
    with_pip = enginesetup.install_command(replace=True, key=LINUX)
    assert with_pip is not None
    assert with_pip.argv == (
        *PIP_START,
        "--no-deps",
        "--force-reinstall",
        wanted.requirement,
    )

    uv = put_program(no_uv)
    with_uv = enginesetup.install_command(replace=True, key=LINUX)
    assert with_uv is not None
    assert with_uv.argv == (
        uv,
        "pip",
        "install",
        "--no-config",
        "--python",
        sys.executable,
        "--no-deps",
        "--reinstall-package",
        "llama-cpp-python",
        "--no-cache",
        wanted.requirement,
    )


def test_a_python_whose_path_holds_a_space_is_quoted(
    tmp_path: Path, no_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python = tmp_path / "my environment" / "bin" / "python"
    monkeypatch.setattr(sys, "executable", str(python))
    for there in (True, False):
        pip_is(there, monkeypatch)
        command = enginesetup.install_command(key=LINUX)
        assert command is not None
        assert str(python) in command.argv
        assert shlex.split(command.line) == list(command.argv)
        assert f"'{python}'" in command.line


def test_no_command_without_an_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "executable", "")
    with pytest.raises(GateError, match="interpreter"):
        enginesetup.install_command(key=LINUX)


def test_building_the_command_starts_nothing(no_uv: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put_program(no_uv)

    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a program was started")

    monkeypatch.setattr(subprocess, "Popen", never)
    assert enginesetup.install_command(key=LINUX) is not None
    assert enginesetup.install_command(replace=True, key=LINUX) is not None


# -- the run --------------------------------------------------------------------------------------

WANTED = Package(
    "llama-cpp-python", VERSION, "MIT", "https://github.com/e/e.whl", "github.com", 1, "0"
)


def stand_in(code: str, *arguments: str, installer: str | None = "uv") -> Command:
    """A command that runs a line of Python in place of an installer."""
    return Command(installer, (sys.executable, "-c", code, *arguments), WANTED)


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty folder that is where this module looks for the engine, on a Linux PC."""
    folder = tmp_path / "packages"
    folder.mkdir()
    monkeypatch.setattr(enginesetup, "package_folders", lambda: (str(folder),))
    monkeypatch.setattr(enginesetup, "platform_key", lambda: LINUX)
    return folder


def test_a_run_that_installs_the_engine_says_installed(tmp_path: Path, place: Path) -> None:
    ready = tmp_path / "ready"
    ready.mkdir()
    put_engine(ready)
    code = (
        "import shutil, sys\n"
        "print('Resolved 1 package', flush=True)\n"
        "print('to the other stream', file=sys.stderr, flush=True)\n"
        "shutil.copytree(sys.argv[1], sys.argv[2], dirs_exist_ok=True)\n"
        "print('Installed 1 package', flush=True)\n"
    )
    shown: list[str] = []

    result = enginesetup.install(
        stand_in(code, str(ready), str(place)), show=shown.append, readers=made_up_list()
    )

    assert (result.result, result.returncode, result.ok) == ("installed", 0, True)
    assert result.engine == InstalledEngine("ready", VERSION, str(place))
    assert shown == ["Resolved 1 package", "to the other stream", "Installed 1 package"]
    assert result.output == "\n".join(shown)


def test_an_installer_that_fails_says_failed_and_keeps_its_lines(place: Path) -> None:
    code = "import sys; print('error: Hash mismatch'); sys.exit(1)"
    result = enginesetup.install(stand_in(code), readers=made_up_list())
    assert (result.result, result.returncode, result.ok) == ("failed", 1, False)
    assert result.output == "error: Hash mismatch"
    assert result.engine.state == "missing"


def test_an_installer_that_ends_well_over_wrong_bytes_is_not_believed(
    tmp_path: Path, place: Path
) -> None:
    # What uv does when its cache holds a changed file: exit status 0 and "Installed".
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    put_engine(wrong)
    change_one_byte(wrong / "lib64" / "libggml.so.1")
    code = "import shutil, sys; shutil.copytree(sys.argv[1], sys.argv[2], dirs_exist_ok=True)"

    result = enginesetup.install(stand_in(code, str(wrong), str(place)), readers=made_up_list())

    assert (result.result, result.returncode, result.ok) == ("not_ready", 0, False)
    assert result.engine.state == "other_files"
    assert result.engine.differs == ("lib64/libggml.so.1",)
    assert result.engine.needs_replacing

    # And one that installs somewhere this Python does not look.
    result = enginesetup.install(stand_in("print('Installed 1 package')"), readers=made_up_list())
    assert result.result == "not_ready"


def test_without_an_installer_nothing_is_started(tmp_path: Path, place: Path) -> None:
    trace = tmp_path / "started"
    code = "import sys; open(sys.argv[1], 'w').close()"
    result = enginesetup.install(stand_in(code, str(trace), installer=None), readers=made_up_list())
    assert (result.result, result.returncode, result.output) == ("no_installer", None, "")
    assert result.engine.state == "missing"
    assert not trace.exists()


def test_an_installer_that_cannot_be_started_says_so(tmp_path: Path, place: Path) -> None:
    command = Command("uv", (str(tmp_path / "no such program"), "pip", "install"), WANTED)
    result = enginesetup.install(command, readers=made_up_list())
    assert (result.result, result.returncode, result.output) == ("not_started", None, "")


def test_an_installer_that_takes_too_long_is_ended(place: Path) -> None:
    code = "import time; print('Downloading', flush=True); time.sleep(600)"
    started = time.monotonic()
    result = enginesetup.install(stand_in(code), timeout=1.0, readers=made_up_list())
    assert time.monotonic() - started < 30
    assert (result.result, result.returncode) == ("timed_out", None)
    assert result.output == "Downloading"

    # Also one that closes its output and stays.
    code = "import os, time; os.close(1); os.close(2); time.sleep(600)"
    started = time.monotonic()
    result = enginesetup.install(stand_in(code), timeout=1.0, readers=made_up_list())
    assert time.monotonic() - started < 30
    assert result.result == "timed_out"


def test_what_the_installer_prints_cannot_move_the_cursor(place: Path) -> None:
    code = (
        "import sys\n"
        "out = sys.stdout.buffer\n"
        "out.write(b'\\x1b[32mgreen\\x1b[0m and \\x1b[2Kcleared\\n')\n"
        "out.write(b'10%\\r50%\\r100% done\\n')\n"
        "out.write(b'bell\\x07 back\\x08 \\xff not UTF-8\\n')\n"
        "out.write(b'\\n   \\n')\n"
        "out.write(b'no line end')\n"
    )
    shown: list[str] = []
    result = enginesetup.install(stand_in(code), show=shown.append, readers=made_up_list())
    assert shown == [
        "green and cleared",
        "10%",
        "50%",
        "100% done",
        "bell back \ufffd not UTF-8",
        "no line end",
    ]
    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", result.output)


def test_only_the_last_lines_of_a_long_output_are_kept(place: Path) -> None:
    code = "print('\\n'.join(f'line {n}' for n in range(1000)))"
    shown: list[str] = []
    result = enginesetup.install(stand_in(code), show=shown.append, readers=made_up_list())
    assert len(shown) == 1000
    kept = result.output.split("\n")
    assert len(kept) == 400
    assert kept[-1] == "line 999"

    # Output without a line end is cut into pieces and not held as one.
    code = "import sys; sys.stdout.write('x' * 1_000_000)"
    shown = []
    result = enginesetup.install(stand_in(code), show=shown.append, readers=made_up_list())
    assert len(shown) > 5
    assert sum(len(piece) for piece in shown) == 1_000_000
    assert max(len(piece) for piece in shown) <= 200_000


def test_the_installer_gets_the_owners_environment_without_this_packages_own(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WDVA_KEY", "a key that must stay here")
    monkeypatch.setenv("WDVA_PASSPHRASE", "a passphrase that must stay here")
    monkeypatch.setenv("WDVA_GATE_STORE", "/somewhere")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("PIP_NO_INPUT", "0")
    code = (
        "import json, os\n"
        "seen = {'env': dict(os.environ), 'cwd': os.getcwd(), 'stdin': os.read(0, 1) == b''}\n"
        "print(json.dumps(seen))"
    )
    result = enginesetup.install(stand_in(code), readers=made_up_list())
    seen = json.loads(result.output)
    assert not [name for name in seen["env"] if name.startswith("WDVA_")]
    assert seen["env"]["HTTPS_PROXY"] == "http://127.0.0.1:9"
    assert seen["env"]["PIP_NO_INPUT"] == "1"
    assert seen["env"]["PIP_DISABLE_PIP_VERSION_CHECK"] == "1"
    assert seen["env"]["PATH"] == os.environ["PATH"]
    # Not the folder the owner stands in, and nothing to read a question from.
    assert os.path.samefile(seen["cwd"], sys.prefix)
    assert seen["stdin"] is True


def test_the_installers_own_variables_cannot_change_what_is_installed(
    place: Path, no_uv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each of these would install a file of another hash, or more packages, in
    # the same run as the shown command: they are not handed to the installer.
    weakening = {
        "UV_NO_VERIFY_HASHES": "1",
        "UV_REQUIREMENT": "/somewhere/req.txt",
        "UV_CONSTRAINT": "/somewhere/c.txt",
        "UV_OVERRIDE": "/somewhere/o.txt",
        "UV_INDEX_URL": "http://127.0.0.1:9/simple",
        "UV_EXTRA_INDEX_URL": "http://127.0.0.1:9/simple",
        "UV_FIND_LINKS": "/somewhere",
        "UV_NO_BINARY": "1",
        "UV_CONFIG_FILE": "/somewhere/uv.toml",
        "PIP_REQUIREMENT": "/somewhere/req.txt",
        "PIP_CONFIG_FILE": "/somewhere/pip.conf",
        "PIP_EXTRA_INDEX_URL": "http://127.0.0.1:9/simple",
    }
    for name, value in weakening.items():
        monkeypatch.setenv(name, value)
    # A proxy, certificates and uv's cache stay as the owner set them.
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/certs/x.pem")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/etc/ssl/certs/x.pem")
    monkeypatch.setenv("UV_CACHE_DIR", "/somewhere/cache")
    monkeypatch.setenv("UV_NATIVE_TLS", "1")
    code = "import json, os\nprint(json.dumps(dict(os.environ)))"
    seen = json.loads(enginesetup.install(stand_in(code), readers=made_up_list()).output)
    assert not set(weakening) & set(seen)
    assert seen["SSL_CERT_FILE"] == seen["REQUESTS_CA_BUNDLE"] == "/etc/ssl/certs/x.pem"
    assert seen["UV_CACHE_DIR"] == "/somewhere/cache"
    assert seen["UV_NATIVE_TLS"] == "1"

    # And the commands read no config file that could switch the hash comparison off.
    pip_is(True, monkeypatch)
    with_pip = enginesetup.install_command(key=LINUX)
    assert with_pip is not None
    assert with_pip.installer == "pip"
    assert "--isolated" in with_pip.argv
    put_program(no_uv)
    with_uv = enginesetup.install_command(key=LINUX)
    assert with_uv is not None
    assert with_uv.installer == "uv"
    assert "--no-config" in with_uv.argv


def test_after_a_run_the_models_process_is_asked_again(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(reading, "forget_engine_check", lambda: calls.append("forgotten"))
    enginesetup.install(stand_in("pass"), readers=made_up_list())
    assert calls == ["forgotten"]


def test_only_the_run_starts_a_program() -> None:
    source = Path(enginesetup.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    starters = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in ("subprocess", "os")
        and node.attr in ("Popen", "run", "call", "check_call", "check_output", "system", "popen")
    ]
    assert [node.attr for node in starters] == ["Popen"]
    run = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_run"
    )
    assert run.lineno <= starters[0].lineno <= (run.end_lineno or 0)
    # The binding is never imported here, and nothing fetches by itself.
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert "subprocess" in imported
    assert not imported & {"llama_cpp", "urllib", "http", "socket", "ssl", "pip", "uv"}


# -- the same answer as the process that runs the model ---------------------------------------

ASK_BOTH = """
import json, sys
from wdva.gate import enginesetup, readers, reading

listed = readers.parse(json.load(open(sys.argv[1], encoding="utf-8")))
found = enginesetup.installed_engine(listed)
check = reading.engine_check(listed.engine_files(readers.platform_key()))
print(json.dumps({"state": found.state, "version": found.version, "check": check}))
"""


@pytest.fixture(scope="module")
def second_python(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """A second environment of this Python that holds this package and nothing else.

    Its interpreter and its folder of packages. The package and the cipher
    library it needs are linked in, so that an isolated start finds them
    there and finds no engine of the environment the tests run in.
    """
    import venv

    import Crypto

    if readers.platform_key() is None:
        pytest.skip("answers are not offered on this platform")
    home = tmp_path_factory.mktemp("second")
    venv.create(home / "env", with_pip=False, symlinks=True)
    python = home / "env" / "bin" / "python"
    asked = subprocess.run(
        [str(python), "-I", "-c", "import site; print(site.getsitepackages()[0])"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    packages = Path(asked.stdout.strip())
    for package in (wdva, Crypto):
        source = Path(package.__file__).resolve().parent
        os.symlink(source, packages / source.name)
    return python, packages


def ask_both(python: Path, listed: dict[str, Any], folder: Path) -> tuple[str, str | None, Any]:
    """What this module and the model's process each say of the engine in that environment."""
    list_file = folder / "list.json"
    list_file.write_text(json.dumps(listed), encoding="utf-8")
    done = subprocess.run(
        [str(python), "-I", "-c", ASK_BOTH, str(list_file)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    said = json.loads(done.stdout)
    return said["state"], said["version"], said["check"]


def test_this_module_and_the_models_process_give_the_same_answer(
    second_python: tuple[Path, Path], tmp_path: Path
) -> None:
    python, packages = second_python
    listed = copy.deepcopy(SHIPPED)
    made_up = made_up_list(withdrawn=("9.9.7",))
    version = made_up.versions[0]
    ready = version.files[LINUX]
    listed["engine"]["versions"] = [
        {
            "version": version.version,
            "gpu_layers_line": version.gpu_layers_line,
            "files": {
                key: {
                    "url": ready.url,
                    "bytes": ready.bytes,
                    "sha256": ready.sha256,
                    "python_files": dict(ready.python_files),
                    "libraries": dict(ready.libraries),
                }
                for key in readers.PLATFORM_KEYS
            },
        }
    ]
    listed["engine"]["withdrawn"] = [{"version": "9.9.7", "why": "a flaw"}]
    missing = {"installed": False, "version": None, "files": "not asked"}

    def said() -> tuple[str, str | None, Any]:
        return ask_both(python, listed, tmp_path)

    def there(version: str | None, files: str) -> dict[str, Any]:
        return {"installed": True, "version": version, "files": files}

    assert said() == ("missing", None, missing)

    put_engine(packages)
    assert said() == ("ready", VERSION, there(VERSION, "listed"))
    said_before_of_other_files = ("other_files", VERSION, there(VERSION, "not listed"))

    for name in FILES:
        kept = (packages / name).read_bytes()
        change_one_byte(packages / name)
        assert said() == ("other_files", VERSION, there(VERSION, "not listed")), name
        (packages / name).unlink()
        gone = ("missing", None, missing) if name == MARK else said_before_of_other_files
        assert said() == gone, name
        (packages / name).write_bytes(kept)
    assert said() == ("ready", VERSION, there(VERSION, "listed"))

    (packages / "llama_cpp" / "lib" / "libextra.so").write_bytes(b"not listed")
    assert said() == ("ready", VERSION, there(VERSION, "listed"))

    put_engine(packages, version="9.9.8")
    assert said() == ("not_measured", "9.9.8", there("9.9.8", "not listed"))

    put_engine(packages, version="9.9.7")
    assert said() == ("withdrawn", "9.9.7", there("9.9.7", "not listed"))

    put_engine(packages, version=None)
    assert said() == ("not_measured", None, there(None, "not listed"))

    # The files are the listed ones; only this module sees that a module they import is absent.
    put_engine(packages)
    (packages / "typing_extensions.py").unlink()
    assert said() == ("incomplete", VERSION, there(VERSION, "listed"))

    take_engine_away(packages)
    (packages / "llama_cpp").mkdir()
    assert said() == ("missing", None, missing)


# -- with the real engine, where it is installed ----------------------------------------------


@pytest.fixture(scope="module")
def real_engine() -> InstalledEngine:
    found = enginesetup.installed_engine()
    if found.state == "missing":
        pytest.skip("the engine is not installed in this environment")
    return found


def test_the_installed_engine_is_the_listed_one_for_both(real_engine: InstalledEngine) -> None:
    assert real_engine.state == "ready", real_engine
    listed = readers.load()
    reading.forget_engine_check()
    check = reading.engine_check(listed.engine_files(readers.platform_key()))
    assert check == {"installed": True, "version": real_engine.version, "files": "listed"}
    assert readers.engine_state(listed, real_engine.version) == "ok"


def test_what_the_bindings_two_files_import_is_what_this_module_looks_for(
    real_engine: InstalledEngine,
) -> None:
    assert real_engine.folder is not None
    version = readers.load().engine(real_engine.version)
    assert version is not None
    ready = version.file(readers.platform_key())
    assert ready is not None
    standard = set(getattr(sys, "stdlib_module_names", ())) | {"__future__"}
    beside = set()
    for name in ready.python_files:
        tree = ast.parse((Path(real_engine.folder) / name).read_bytes())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                beside.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                beside.add((node.module or "").split(".")[0])
    assert beside - standard - {"llama_cpp"} == set(enginesetup._BESIDE)


def test_the_licence_is_the_one_the_binding_states(real_engine: InstalledEngine) -> None:
    import importlib.metadata

    found = importlib.metadata.distributions(
        name="llama-cpp-python", path=list(enginesetup.package_folders())
    )
    about = next(iter(found)).metadata
    # The list states it (decision L4.4); no line of code holds a licence of its own.
    assert about["License"] == readers.load().engine_licence == "MIT"
    assert not hasattr(enginesetup, "BINDING_LICENCE")


# -- the pinned road: requirements/answers.txt -------------------------------------------------


LOCK = ROOT / "requirements" / "answers.txt"
LOCK_MAKER = ROOT / "requirements" / "make_answers_lock.py"
# A checkout and a source package hold this file and the script that makes it; a folder
# of tests that was copied out of one does not.
in_the_repository = pytest.mark.skipif(
    not LOCK.is_file() and not (ROOT / ".git").exists(),
    reason="the lock file is not part of this install",
)


def lock_maker() -> Any:
    """The script that makes the lock file, loaded as a module without running it."""
    spec = importlib.util.spec_from_file_location("make_answers_lock", LOCK_MAKER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def requirements() -> list[str]:
    """The requirements of the lock file, each as one line with its hashes."""
    text = LOCK.read_text(encoding="utf-8")
    joined = text.replace("\\\n", " ")
    return [line.strip() for line in joined.splitlines() if line.strip()[:1] not in ("", "#")]


@in_the_repository
def test_the_lock_file_names_the_engine_as_the_list_does() -> None:
    lines = [line for line in requirements() if line.startswith("llama-cpp-python")]
    expected = []
    for key in readers.PLATFORM_KEYS:
        wanted = enginesetup.package(key=key)
        assert wanted is not None
        expected.append(f"{wanted.requirement} ; {MARKERS[key]} --hash=sha256:{wanted.sha256}")
    assert [" ".join(line.split()) for line in lines] == expected
    # No two of the three conditions hold on one computer.
    assert len(set(MARKERS.values())) == len(MARKERS) == len(readers.PLATFORM_KEYS)


@in_the_repository
def test_every_requirement_of_the_lock_file_is_fixed_by_version_and_hash() -> None:
    lines = requirements()
    assert len(lines) > 20
    pinned = re.compile(r"([A-Za-z0-9._-]+)(==[0-9][^ ;]*| @ https://\S+#sha256=[0-9a-f]{64}) ")
    names = set()
    for line in lines:
        found = pinned.match(line)
        assert found is not None, line
        assert re.search(r"--hash=sha256:[0-9a-f]{64}\b", line), line
        names.add(found.group(1).lower())
    # What the extra `gate` requires, by pyproject.toml, is all there.
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8").split("[project.scripts]")[0]
    for name in ("pycryptodome", "mcp", "pydantic", "pypdf", "typing-extensions"):
        assert f'"{name}>=' in project, name
        assert name in names, name
    # The module the engine's Python files import comes with it on every Python.
    extension = next(line for line in lines if line.startswith("typing-extensions=="))
    assert ";" not in extension.split("--hash")[0]
    assert "#   wdva[gate]" in LOCK.read_text(encoding="utf-8").split("typing-extensions==")[1]
    # What the model's process does not use is not installed for it.
    assert not {"numpy", "jinja2", "diskcache", "markupsafe"} & names


@in_the_repository
def test_the_lock_file_says_the_two_lines_that_use_it() -> None:
    text = LOCK.read_text(encoding="utf-8")
    head = [line[1:].strip() for line in text.splitlines() if line.startswith("#")]
    first = "python -m pip install --no-deps --require-hashes -r requirements/answers.txt"
    second = f'python -m pip install --no-deps "wdva @ {hostconfig.REPOSITORY}"'
    assert first in head
    assert second in head
    assert shlex.split(second)[-1] == f"wdva @ {hostconfig.REPOSITORY}"


def test_the_extra_gate_requires_what_the_engines_files_import() -> None:
    """Decision L4.2: the model's process needs it, so this package asks for it itself."""
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    extras = project.split("[project.optional-dependencies]")[1].split("[project.scripts]")[0]
    (gate,) = re.findall(r"^gate = \[(.*)\]$", extras, re.M)
    assert gate == '"wdva[mcp,pdf]", "typing-extensions>=4.5.0"'
    assert enginesetup._BESIDE == ("typing_extensions",)
    # No marker: on every Python, and not by way of another package's requirements.
    assert ";" not in gate
    if importlib.util.find_spec("llama_cpp") is not None:
        # The bound is the one the binding itself states.
        asked = importlib.metadata.requires("llama-cpp-python") or []
        assert "typing-extensions>=4.5.0" in asked


@in_the_repository
def test_the_lock_file_is_what_the_script_beside_it_writes() -> None:
    """Decision L4.12: the script lives in the tree, and the file is its output.

    uv's lines are taken from the file itself, so nothing is asked of a package index
    here: what is held is the head, the order of the parts and the engine's lines.
    """
    maker = lock_maker()
    text = LOCK.read_text(encoding="utf-8")
    assert maker.LOCK == LOCK
    assert maker.MARKERS == MARKERS
    (uv,) = re.findall(r"^# How it is made: .* with uv ([0-9.]+)\. The script$", text, re.M)
    head_ends = text.index("\n", text.rindex("\n# ", 0, text.index("==")) + 1) + 1
    base = text[head_ends : text.index(maker.ENGINE)]
    assert base.startswith("annotated-types==")
    assert maker.lock_text(base, uv) == text
    # What comes from uv's own file is named as the extra, not as a file of the script.
    assert maker.lock_text(base.replace("wdva[gate]", "-r gate.in"), uv) == text
    assert "".join(maker.engine_lines()) == text.split(maker.ENGINE)[1]
    assert LOCK_MAKER.read_text(encoding="utf-8").startswith(
        "# SPDX-License-Identifier: Apache-2.0\n# Copyright 2025 Enclave\n"
    )


@in_the_repository
@pytest.mark.skipif(sys.version_info < (3, 11), reason="reading pyproject.toml needs tomllib")
def test_the_script_pins_what_the_extra_gate_requires_and_sends_no_name_of_this_package() -> None:
    maker = lock_maker()
    wanted = maker.requirements_of("gate", maker.project_table())
    assert wanted == [
        "pycryptodome>=3.19",
        "typing-extensions>=4.5.0",
        "mcp>=2.3,<3; python_version >= '3.11'",
        "pydantic>=2.12; python_version >= '3.11'",
        "pypdf>=7.0.1",
    ]
    # Only these lines are handed to the package index: none names this package.
    assert not [line for line in wanted if "wdva" in line.lower()]
    pinned = {line.split("==")[0].lower() for line in requirements() if "==" in line.split()[0]}
    for line in wanted:
        assert re.split(r"[<>=!~; ]", line, maxsplit=1)[0].lower() in pinned, line
    # An extra that names another extra of this package stands for theirs, each line once.
    made_up = {
        "dependencies": ["a>=1"],
        "optional-dependencies": {
            "x": ["wdva[y, z]", "b"],
            "y": ["c", "wdva[z]"],
            "z": ["d", "a>=1"],
        },
    }
    assert maker.requirements_of("x", made_up) == ["a>=1", "b", "c", "d"]
    with pytest.raises(maker.CannotMake):
        maker.requirements_of("no-such-extra", made_up)


def test_the_pinned_road_travels_in_the_source_package() -> None:
    """Decision L4.12: ``requirements/`` is part of the source package."""
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    included = project.split("[tool.hatch.build.targets.sdist]")[1].split("]")[0]
    assert '"/requirements",' in included
    assert '"/tests",' in included


def test_the_refusal_script_tries_both_installers_with_the_commands_arguments() -> None:
    script = (ROOT / "tests" / "answers_install_refusal.sh").read_text(encoding="utf-8")
    assert script.startswith("#!/usr/bin/env bash\n")
    assert script.count(' -m pip install --no-deps "$') == 3
    assert script.count('uv pip install --python "$work/uv-') == 3
    assert script.count("expect refuse ") == 4
    assert script.count("expect install ") == 2
    bash = shutil.which("bash")
    if bash is not None:
        done = subprocess.run(
            [bash, "-n", str(ROOT / "tests" / "answers_install_refusal.sh")],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stderr
