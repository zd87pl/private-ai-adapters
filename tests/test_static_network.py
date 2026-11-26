"""Seed of the new static tests of decision D5, in a file of their own.

1. No module under ``src/wdva/`` except ``fetch.py`` imports a network client (from stage 5
   also ``remote/``).
2. No module under ``src/wdva/gate/`` imports ``wdva.fetch``, except ``gate/cli.py`` inside
   one function.
3. ``wdva.fetch`` imports nothing of the package, so the download code is never pulled into a
   process that holds a vault's key by way of an import.

The scan is the one of ``tests/test_gate_static.py`` (``imports_of``, ``is_or_under``,
``NETWORK_CLIENTS``).
"""

from __future__ import annotations

from pathlib import Path

import wdva
from tests.test_gate_static import NETWORK_CLIENTS, imports_of, is_or_under

PACKAGE = Path(wdva.__file__).resolve().parent
ALL_SOURCES = sorted(PACKAGE.rglob("*.py"))
MAY_CONNECT = {"fetch.py"}  # stage 5 adds every file under remote/
# ``http.client`` opens connections too. The gate has its own rule for ``http`` and ``socket``
# (test_only_the_link_and_the_interface_server_open_sockets); outside it only fetch.py may.
CLIENTS = NETWORK_CLIENTS | {"http.client"}


def module_of(path: Path) -> str:
    return "wdva." + path.relative_to(PACKAGE).with_suffix("").as_posix().replace("/", ".")


def test_only_the_fetching_module_imports_a_network_client() -> None:
    found = []
    for path in ALL_SOURCES:
        name = path.relative_to(PACKAGE).as_posix()
        if name in MAY_CONNECT:
            continue
        source = path.read_text(encoding="utf-8")
        for imported, _, line in imports_of(source, module_of(path)):
            if is_or_under(imported, CLIENTS):
                found.append(f"{name}:{line} imports {imported}")
    assert found == []
    # And the one that may, does: the rule above is about something.
    source = (PACKAGE / "fetch.py").read_text(encoding="utf-8")
    assert any(imported == "urllib.request" for imported, _, _ in imports_of(source, "wdva.fetch"))


def test_only_the_setup_command_imports_the_fetching_module_and_only_inside_a_function() -> None:
    users = []
    for path in ALL_SOURCES:
        name = path.relative_to(PACKAGE).as_posix()
        source = path.read_text(encoding="utf-8")
        for imported, in_function, line in imports_of(source, module_of(path)):
            if is_or_under(imported, {"wdva.fetch"}):
                users.append((name, in_function, line))
    assert {name for name, _, _ in users} == {"gate/cli.py"}, users
    assert all(in_function for _, in_function, _ in users), users
    assert len({line for _, _, line in users}) == 1, users


def test_the_fetching_module_imports_nothing_of_the_package() -> None:
    source = (PACKAGE / "fetch.py").read_text(encoding="utf-8")
    inside = [m for m, _, _ in imports_of(source, "wdva.fetch") if is_or_under(m, {"wdva"})]
    assert inside == []
