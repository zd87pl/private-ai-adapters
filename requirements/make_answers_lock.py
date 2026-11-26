# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Make ``requirements/answers.txt`` again: every package of an install with answers, pinned.

    python requirements/make_answers_lock.py [--uv UV] [--base FILE] [--out FILE]

Run by hand, in an environment that has this tree installed, when what the
extra ``gate`` of ``pyproject.toml`` requires has changed or another version of
the answering engine is listed. It is not a test and not part of the package.

What it does:

1. It reads from ``pyproject.toml`` what ``wdva[gate]`` requires of other
   projects (the package's own requirements and those of the extra, an extra
   that names another extra of this package followed) and writes those lines
   into a file of its own, so that only the names of other projects go to the
   package index.
2. It has ``uv pip compile`` pin them for every platform and for Python 3.10
   and newer, each with its hashes. This step asks the package index and needs
   a network; ``--base FILE`` takes uv's lines from a file instead.
3. It adds the engine's lines, one per platform, from the list of measured
   models (``src/wdva/gate/data/readers.json``: the first of
   ``engine.versions``).

``tests/test_gate_enginesetup.py`` holds the file in the tree equal to what
this script writes from uv's lines, and the engine's lines equal to the list.
Reading ``pyproject.toml`` needs Python 3.11 or newer.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOCK = HERE / "answers.txt"
PROJECT = "wdva"
EXTRA = "gate"
OLDEST_PYTHON = "3.10"
REQUIREMENTS_NAME = "gate.in"
COMPILE = ("--universal", "--python-version", OLDEST_PYTHON, "--generate-hashes", "--no-header")
MARKERS = {
    "macosx_11_0_arm64": "sys_platform == 'darwin' and platform_machine == 'arm64'",
    "manylinux_x86_64": "sys_platform == 'linux' and platform_machine == 'x86_64'",
    "manylinux_aarch64": "sys_platform == 'linux' and platform_machine == 'aarch64'",
}
"""The condition under which the file installs each platform's ready file of the engine."""

HEAD = """\
# Every package an install with answers on this computer holds, each fixed by version and SHA-256:
# what `wdva[gate]` requires, for every platform and for Python 3.10 and newer, and the answering
# engine. For whoever wants no package chosen at install time. Two lines use it, in a fresh
# virtual environment:
#
#   python -m pip install --no-deps --require-hashes -r requirements/answers.txt
#   python -m pip install --no-deps "wdva @ {repository}"
#
# (`uv pip install` takes the same arguments.) `--no-deps` belongs to the first line: the engine's
# file names requirements of its own which the process that runs the model does not use, and
# which are not installed.
#
# How it is made: `python requirements/make_answers_lock.py`, here with uv {uv}. The script
#   1. takes from pyproject.toml what `wdva[gate]` requires of other projects and has
#        uv pip compile <those lines> --universal --python-version 3.10 --generate-hashes
#      pin them; only those names go to the package index;
#   2. adds the engine's lines, one per platform, from the list of measured models
#      (src/wdva/gate/data/readers.json: the first of engine.versions).
# tests/test_gate_enginesetup.py holds this file equal to what the script writes, and the
# engine's lines equal to the list.
"""
ENGINE = """\
# The answering engine: one ready file per platform, from its maker's release page, as the list
# of measured models names it. On any other platform none is installed and answers are not offered.
"""

_OWN_EXTRAS = re.compile(rf"{PROJECT}\[([A-Za-z0-9_,\s-]+)\]")


class CannotMake(Exception):
    """The file could not be made; the text says why."""


def project_table() -> dict[str, Any]:
    """The table ``[project]`` of this tree's ``pyproject.toml``."""
    if sys.version_info >= (3, 11):
        import tomllib

        with open(ROOT / "pyproject.toml", "rb") as file:
            table: dict[str, Any] = tomllib.load(file)["project"]
        return table
    raise CannotMake("reading pyproject.toml needs Python 3.11 or newer")


def requirements_of(extra: str, project: dict[str, Any]) -> list[str]:
    """What the package with one extra requires of other projects, each line once, in order.

    The package's own requirements come first. An entry of an extra that names
    this package with other extras (``wdva[mcp,pdf]``) stands for theirs.
    """
    found: list[str] = list(project.get("dependencies", ()))
    extras: dict[str, list[str]] = project.get("optional-dependencies", {})
    waiting, seen = [extra], set()
    while waiting:
        name = waiting.pop(0)
        if name in seen:
            continue
        seen.add(name)
        if name not in extras:
            raise CannotMake(f"pyproject.toml has no extra {name!r}")
        for entry in extras[name]:
            own = _OWN_EXTRAS.fullmatch(entry.strip())
            if own is not None:
                waiting.extend(part.strip() for part in own.group(1).split(","))
            elif entry not in found:
                found.append(entry)
    return found


def engine_lines() -> list[str]:
    """The engine's requirement for each platform the list has a ready file for."""
    from wdva.gate import enginesetup, readers

    listed = readers.load()
    lines = []
    for key in readers.PLATFORM_KEYS:
        wanted = enginesetup.package(key=key, readers=listed)
        if wanted is not None:
            lines.append(
                f"{wanted.requirement} ; {MARKERS[key]} \\\n    --hash=sha256:{wanted.sha256}\n"
            )
    return lines


def lock_text(base: str, uv: str) -> str:
    """The whole file: the head, uv's lines for the extra, and the engine's lines."""
    from wdva.gate.hostconfig import REPOSITORY

    pinned = base.replace(f"-r {REQUIREMENTS_NAME}", f"{PROJECT}[{EXTRA}]").rstrip("\n") + "\n"
    head = HEAD.format(repository=REPOSITORY, uv=uv)
    return "".join([head, pinned, ENGINE, *engine_lines()])


def uv_version(uv: str) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - the uv the maintainer named or has on the PATH
            [uv, "--version"], capture_output=True, text=True, timeout=60, check=True
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise CannotMake(f"uv could not be run: {error}") from None
    found = re.search(r"\b(\d+(?:\.\d+)+)\b", done.stdout)
    if found is None:
        raise CannotMake("uv did not say its version")
    return found.group(1)


def compile_with(uv: str, requirements: list[str]) -> str:
    """uv's pinned lines for ``requirements``. Asks the package index."""
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, REQUIREMENTS_NAME).write_text("\n".join(requirements) + "\n", encoding="utf-8")
        try:
            done = subprocess.run(  # noqa: S603 - a fixed command; the names are other projects'
                [uv, "pip", "compile", REQUIREMENTS_NAME, *COMPILE, "-o", "base.txt"],
                cwd=folder,
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise CannotMake(f"uv could not be run: {error}") from None
        if done.returncode != 0:
            last = done.stderr.strip().splitlines()[-3:]
            raise CannotMake("uv pip compile failed: " + " | ".join(last))
        return Path(folder, "base.txt").read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="make_answers_lock.py", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--uv", metavar="UV", help="the uv to run (default: the one on the PATH)")
    parser.add_argument("--base", metavar="FILE", help="uv's lines, in place of running uv")
    parser.add_argument("--out", metavar="FILE", default=str(LOCK))
    arguments = parser.parse_args(argv)
    try:
        uv = arguments.uv or shutil.which("uv")
        if uv is None:
            raise CannotMake("uv is not on the PATH; name it with --uv")
        requirements = requirements_of(EXTRA, project_table())
        print(f"{PROJECT}[{EXTRA}] requires: " + " | ".join(requirements))
        if arguments.base:
            base = Path(arguments.base).read_text(encoding="utf-8")
        else:
            base = compile_with(uv, requirements)
        text = lock_text(base, uv_version(uv))
    except CannotMake as error:
        print(f"make_answers_lock.py: {error}", file=sys.stderr)
        return 2
    with open(arguments.out, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
    pinned = sum(1 for line in text.splitlines() if re.match(r"[A-Za-z0-9._-]+(==| @ )", line))
    print(f"wrote {arguments.out}: {pinned} pinned lines, {len(text.encode('utf-8')):,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
