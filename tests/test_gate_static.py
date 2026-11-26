"""Which module of the gate may import what, checked by reading the source.

The rules keep the parts apart that must stay apart: the decision logic opens
no socket, only one module talks to the MCP SDK, nothing can reach out to the
network, and modules that exist on some systems only are not needed to import
the package. The engine that runs a model is imported nowhere: a child process
runs it, and only five modules may start a process at all.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import wdva.gate

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

GATE = Path(wdva.gate.__file__).resolve().parent
SOURCES = sorted(GATE.rglob("*.py"))
PACKAGE_SOURCES = sorted(GATE.parent.rglob("*.py"))

SOCKET_MODULES = {"socket", "socketserver", "http"}
SOCKET_USERS = {"link.py", "app/httpd.py"}
SDK_MODULES = {"mcp", "pydantic", "anyio"}
SDK_USERS = {"mcp_server.py"}
INSIDE_FUNCTIONS_ONLY = {
    "fcntl",
    "resource",
    "ctypes",
    "webbrowser",
    "termios",
    "tty",
    "pty",
    "pwd",
    "grp",
    "msvcrt",
    "winreg",
    "webview",
}
NETWORK_CLIENTS = {
    "urllib.request",
    "ssl",
    "smtplib",
    "ftplib",
    "poplib",
    "imaplib",
    "telnetlib",
    "xmlrpc",
    "requests",
    "httpx",
    "urllib3",
    "aiohttp",
    "websockets",
    "websocket",
}
# The engine's binding and what it would bring, and the stack the core trains with.
ENGINE_MODULES = {"llama_cpp", "numpy", "jinja2", "diskcache"}
ML_MODULES = {"torch", "transformers", "peft", "safetensors", "tokenizers", "huggingface_hub"}
BINDING = "llama_cpp"
BINDING_NAMED_IN = {"reader_child.py", "enginesetup.py"}
PROCESS_MODULES = {"subprocess", "multiprocessing"}
# The PDF reader's child, the model's child, the engine's installer, the start-up check,
# and the check of a computer, which asks macOS's own tool how much memory is free.
PROCESS_STARTERS = {
    "extract.py",
    "reading.py",
    "enginesetup.py",
    "app/startcheck.py",
    "check.py",
}
PROCESS_CALLS = {"system", "popen", "fork", "forkpty", "startfile"}
PROCESS_CALL_STARTS = ("exec", "spawn", "posix_spawn")
STANDARD_FOR_THE_CHILD = {
    "__future__",
    "collections.abc",
    "contextlib",
    "json",
    "os",
    "struct",
    "sys",
    "time",
    "typing",
}


def name_of(path: Path) -> str:
    return path.relative_to(GATE).as_posix()


def imports_of(source: str, module: str = "wdva.gate.x") -> Iterator[tuple[str, bool, int]]:
    """Every module a source imports: its dotted name, whether inside a function, the line.

    ``from a import b`` counts as ``a`` and as ``a.b``, because ``b`` may be a
    module. Names given as text to ``import_module`` or ``__import__`` count too.
    """
    tree = ast.parse(source)
    inside: dict[ast.AST, bool] = {}

    def mark(node: ast.AST, in_function: bool) -> None:
        inside[node] = in_function
        deeper = in_function or isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        )
        for child in ast.iter_child_nodes(node):
            mark(child, deeper)

    mark(tree, False)
    package = module.rsplit(".", 1)[0]
    for node, in_function in inside.items():
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, in_function, node.lineno
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.split(".")
                parent = parent[: len(parent) - (node.level - 1)]
                base = ".".join([*parent, base] if base else parent)
            yield base, in_function, node.lineno
            for alias in node.names:
                yield f"{base}.{alias.name}", in_function, node.lineno
        elif (
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                or (isinstance(node.func, ast.Name) and node.func.id == "__import__")
            )
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            yield node.args[0].value, in_function, node.lineno


def is_or_under(module: str, roots: set[str]) -> bool:
    return any(module == root or module.startswith(root + ".") for root in roots)


def offenders(roots: set[str], allowed: set[str], *, top_level_only: bool = False) -> list[str]:
    """Where a module of ``roots`` is imported by a file that is not in ``allowed``."""
    found = []
    for path in SOURCES:
        if name_of(path) in allowed:
            continue
        module = "wdva.gate." + name_of(path)[:-3].replace("/", ".")
        for imported, in_function, line in imports_of(path.read_text(encoding="utf-8"), module):
            if is_or_under(imported, roots) and not (top_level_only and in_function):
                found.append(f"{name_of(path)}:{line} imports {imported}")
    return found


def literals_of(source: str) -> Iterator[tuple[str, int]]:
    """Every text a source holds as a value, with its line. Documentation is not a value.

    A text that stands alone as a statement (a docstring, a note under an
    assignment) is documentation; so is a comment, which is not parsed at all.
    """
    tree = ast.parse(source)
    notes = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in notes:
            yield node.value, node.lineno


def uses_of_the_class(source: str) -> list[int]:
    """The lines on which a source uses the binding's class ``Llama`` in any way."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if (
            (isinstance(node, ast.Name) and node.id == "Llama")
            or (isinstance(node, ast.Attribute) and node.attr == "Llama")
            or (isinstance(node, ast.alias) and "Llama" in (node.name.split(".")[-1], node.asname))
        ):
            lines.append(node.lineno)
    lines += [line for text, line in literals_of(source) if text == "Llama"]
    return sorted(lines)


def process_calls_of(source: str) -> list[int]:
    """The lines on which a source starts a program through the ``os`` module."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
        and (node.attr in PROCESS_CALLS or node.attr.startswith(PROCESS_CALL_STARTS))
    )


def own_imports(name: str) -> set[str]:
    module = "wdva.gate." + name[:-3].replace("/", ".")
    source = (GATE / name).read_text(encoding="utf-8")
    return {imported for imported, _, _ in imports_of(source, module)}


def test_the_scan_sees_every_way_of_importing() -> None:
    source = (
        "import socket, os.path\n"
        "from http import server\n"
        "from . import link\n"
        "from .app import httpd\n"
        "from .. import vault\n"
        "def f():\n"
        "    import fcntl\n"
        "    from ctypes import CDLL\n"
        "    importlib.import_module('webview')\n"
        "    __import__('mcp')\n"
        "class C:\n"
        "    import resource\n"
    )
    seen = {(name, inside) for name, inside, _ in imports_of(source, "wdva.gate.core")}
    assert {
        ("socket", False),
        ("os.path", False),
        ("http", False),
        ("http.server", False),
        ("wdva.gate", False),
        ("wdva.gate.link", False),
        ("wdva.gate.app", False),
        ("wdva.gate.app.httpd", False),
        ("wdva.vault", False),
        ("fcntl", True),
        ("ctypes", True),
        ("ctypes.CDLL", True),
        ("webview", True),
        ("mcp", True),
        ("resource", False),
    } <= seen
    assert is_or_under("http.server", {"http"})
    assert not is_or_under("httpx", {"http"})


def test_the_scan_sees_a_text_a_class_and_a_started_program() -> None:
    source = (
        '"""Says llama_cpp and Llama, as documentation may."""\n'
        "import os\n"
        "NAME = 'llama_cpp'\n"
        '"""A note under a name may say llama_cpp too."""\n'
        "def f(module, path):\n"
        '    """So may this one: Llama."""\n'
        "    from llama_cpp import Llama as Reader\n"
        "    one = module.Llama(model_path=path)\n"
        "    two = getattr(module, 'Llama')\n"
        "    three = Llama\n"
        "    os.execv(path, [path])\n"
        "    os.posix_spawn(path, [path], {})\n"
        "    os.system(f'{path} --now')\n"
        "    return os.path.exists(path), module.exec_module, one, two, three\n"
    )
    assert [text for text, _ in literals_of(source) if "llama_cpp" in text] == ["llama_cpp"]
    assert " --now" in [text for text, _ in literals_of(source)]
    assert uses_of_the_class(source) == [7, 8, 9, 10]
    assert process_calls_of(source) == [11, 12, 13]
    assert uses_of_the_class('"""The class Llama."""\nLlamaForCausalLM = 1\n') == []


def test_the_sources_are_all_there() -> None:
    names = {name_of(path) for path in SOURCES}
    assert {"core.py", "link.py", "mcp_server.py", "app/httpd.py", "app/service.py"} <= names
    assert {"app/main.py", "app/demo.py", "store.py", "ledger.py", "policy.py"} <= names
    assert {"hostconfig.py", "hostcheck.py", "hostwrite.py"} <= names
    assert {"reader_child.py", "reading.py", "answer.py", "benchrule.py"} <= names
    assert {"readers.py", "modelstore.py", "enginesetup.py"} <= names
    assert {"check.py", "modelsetup.py"} <= names


def test_only_the_link_and_the_interface_server_open_sockets() -> None:
    assert offenders(SOCKET_MODULES, SOCKET_USERS) == []
    # And they really are the two that do, so the rule above is about something.
    for name in SOCKET_USERS:
        source = (GATE / name).read_text(encoding="utf-8")
        assert any(imported == "socket" for imported, _, _ in imports_of(source))


def test_only_the_mcp_server_imports_the_sdk() -> None:
    assert offenders(SDK_MODULES, SDK_USERS) == []
    source = (GATE / "mcp_server.py").read_text(encoding="utf-8")
    assert any(is_or_under(imported, {"mcp"}) for imported, _, _ in imports_of(source))


def test_platform_modules_and_the_browser_are_imported_inside_functions_only() -> None:
    assert offenders(INSIDE_FUNCTIONS_ONLY, set(), top_level_only=True) == []


def test_nothing_imports_a_network_client() -> None:
    assert offenders(NETWORK_CLIENTS, set()) == []


def test_the_decision_logic_imports_neither_the_link_nor_the_app() -> None:
    source = (GATE / "core.py").read_text(encoding="utf-8")
    forbidden = {"wdva.gate.link", "wdva.gate.app", "wdva.gate.mcp_server"}
    assert [
        imported
        for imported, _, _ in imports_of(source, "wdva.gate.core")
        if is_or_under(imported, forbidden | SOCKET_MODULES | SDK_MODULES)
    ] == []


def test_the_store_and_the_record_do_not_interpret_the_policy() -> None:
    for name in ("store.py", "ledger.py"):
        source = (GATE / name).read_text(encoding="utf-8")
        module = "wdva.gate." + name[:-3]
        assert not [
            imported
            for imported, _, _ in imports_of(source, module)
            if is_or_under(imported, {"wdva.gate.policy", "wdva.gate.core"})
        ]


@pytest.mark.parametrize(
    "modules",
    [
        ("wdva.gate",),
        ("wdva.gate", "wdva.gate.cli"),
        ("wdva.gate.app",),
        ("wdva.gate.app.service", "wdva.gate.app.demo"),
        ("wdva.gate.link", "wdva.gate.hostconfig"),
        ("wdva.gate.reading", "wdva.gate.answer", "wdva.gate.reader_child"),
        ("wdva.gate.readers", "wdva.gate.modelstore", "wdva.gate.benchrule", "wdva.fetch"),
        ("wdva.gate.enginesetup", "wdva.gate.hostconfig"),
        ("wdva.gate.check", "wdva.gate.modelsetup"),
    ],
)
def test_importing_the_package_loads_no_sdk_and_no_web_server(modules: tuple[str, ...]) -> None:
    code = (
        "import json, sys\n"
        f"import {', '.join(modules)}\n"
        "heavy = ('mcp', 'pydantic', 'anyio', 'http.server', 'webbrowser', 'webview',\n"
        "         'llama_cpp', 'numpy', 'jinja2', 'diskcache', 'torch', 'transformers')\n"
        "print(json.dumps(sorted(n for n in sys.modules if n in heavy or "
        "n.split('.')[0] in heavy)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == []


def test_the_app_start_up_is_what_loads_the_web_server() -> None:
    """The counterpart of the test above: the check can see a loaded module."""
    code = (
        "import json, sys\n"
        "import wdva.gate.app.main\n"
        "print(json.dumps('http.server' in sys.modules))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) is True


# -- the engine that runs a model ---------------------------------------------------------------


def test_importing_every_module_of_the_gate_loads_neither_the_engine_nor_numpy() -> None:
    modules = ["wdva.gate." + name_of(path)[:-3].replace("/", ".") for path in SOURCES]
    modules = [module[:-9] if module.endswith(".__init__") else module for module in modules]
    assert {"wdva.gate.app.main", "wdva.gate.reader_child", "wdva.gate.cli"} <= set(modules)
    heavy = sorted(ENGINE_MODULES | ML_MODULES)
    code = (
        "import importlib, json, sys\n"
        "missing = {}\n"
        f"for name in {modules!r}:\n"
        "    try:\n"
        "        importlib.import_module(name)\n"
        "    except ImportError as error:\n"
        "        missing[name] = (error.name or '').split('.')[0]\n"
        f"loaded = sorted(n for n in sys.modules if n.split('.')[0] in {heavy!r})\n"
        "print(json.dumps([loaded, missing]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr
    loaded, missing = json.loads(done.stdout)
    assert loaded == []
    # Only the module that talks to the MCP SDK may need something that is not installed.
    assert set(missing) <= {"wdva.gate.mcp_server"}
    assert set(missing.values()) <= SDK_MODULES


def test_nothing_imports_the_engine_or_the_ml_stack() -> None:
    """Not even the child: it runs the binding's two files from the bytes it has hashed."""
    assert offenders(ENGINE_MODULES | ML_MODULES, set()) == []


def test_the_binding_is_named_by_the_child_and_by_its_installer_only() -> None:
    holders = {
        name_of(path)
        for path in SOURCES
        if any(BINDING in text for text, _ in literals_of(path.read_text(encoding="utf-8")))
    }
    assert holders == BINDING_NAMED_IN


def test_no_chat_function_and_the_bindings_class_nowhere() -> None:
    """The app builds a prompt itself, as pieces: no template of a model file is ever run."""
    for path in SOURCES:
        source = path.read_text(encoding="utf-8")
        assert "create_chat_completion" not in source, name_of(path)
        assert "from_pretrained" not in source, name_of(path)
    assert PACKAGE_SOURCES
    assert set(SOURCES) < set(PACKAGE_SOURCES)
    used = {
        path.relative_to(GATE.parent).as_posix(): lines
        for path in PACKAGE_SOURCES
        if (lines := uses_of_the_class(path.read_text(encoding="utf-8")))
    }
    assert used == {}


def test_only_five_modules_start_a_process() -> None:
    assert offenders(PROCESS_MODULES, PROCESS_STARTERS) == []
    # And each of them does, so the rule above is about something.
    for name in PROCESS_STARTERS:
        if (GATE / name).is_file():
            assert "subprocess" in own_imports(name), name
    started = {
        name_of(path): lines
        for path in SOURCES
        if (lines := process_calls_of(path.read_text(encoding="utf-8")))
    }
    assert started == {}


def test_the_decision_logic_starts_no_process_and_does_not_know_the_reader() -> None:
    forbidden = PROCESS_MODULES | {
        "wdva.gate.reading",
        "wdva.gate.reader_child",
        "wdva.gate.enginesetup",
        "wdva.fetch",
    }
    assert [name for name in own_imports("core.py") if is_or_under(name, forbidden)] == []


def test_the_child_imports_nothing_of_the_package() -> None:
    """It never holds a key, and no code that handles one is loaded into its process.

    The child is started by the path of its file
    (:func:`wdva.gate.reading.child_argv`), so Python imports no package for
    it before its first line; what the child imports itself is read here.
    """
    source = (GATE / "reader_child.py").read_text(encoding="utf-8")
    found = list(imports_of(source, "wdva.gate.reader_child"))
    assert [name for name, _, _ in found if is_or_under(name, {"wdva"})] == []
    # Before it has limited itself it has loaded nothing but these.
    top = {name for name, in_function, _ in found if not in_function}
    assert [name for name in top if not is_or_under(name, STANDARD_FOR_THE_CHILD)] == []


def test_the_child_switches_flash_attention_off() -> None:
    """Every score on file was made with it off.

    Held by reading the source, because the tiny model of the engine tests
    answers the same either way: no answer of theirs would show the switch.
    """
    tree = ast.parse((GATE / "reader_child.py").read_text(encoding="utf-8"))
    set_to = [
        node.value.attr if isinstance(node.value, ast.Attribute) else ast.dump(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Attribute) and target.attr == "flash_attn_type"
            for target in node.targets
        )
    ]
    assert set_to == ["LLAMA_FLASH_ATTN_TYPE_DISABLED"]


def test_the_answer_module_and_the_rule_are_pure() -> None:
    """No model, no process, no file: texts in, a verdict out."""
    standard = {"__future__", "re", "math", "unicodedata", "dataclasses", "typing"}
    standard |= {"collections.abc"}
    own = {"wdva.gate.textproc", "wdva.gate.benchrule"}
    packages = {"wdva", "wdva.gate"}
    answer = own_imports("answer.py")
    assert [n for n in answer if not is_or_under(n, standard | own) and n not in packages] == []
    assert any(is_or_under(name, own) for name in answer)
    rule = own_imports("benchrule.py")
    assert [name for name in rule if not is_or_under(name, standard)] == []
