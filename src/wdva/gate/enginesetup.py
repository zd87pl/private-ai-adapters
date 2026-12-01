# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Installing the engine that runs the answering model, and saying what is installed.

This package's own requirements name no engine. ``wdva gate setup`` installs it
as its first step, after the owner said yes: one ready file of the engine's
binding, which the list of measured models (:mod:`wdva.gate.readers`) names for
this platform by its full address and SHA-256. The file is handed to an
installer that compares the hash: ``uv pip install`` where ``uv`` is on the
``PATH``, otherwise this Python's own ``pip``. Both get ``--no-deps``. The
process that runs the model uses only the binding's ctypes declarations, so the
binding's other requirements are not installed and nothing else in the
environment changes.

An installer is not what the app relies on. Not every installer compares such a
hash, and a file can change after it was installed. So this module looks
itself (:func:`installed_engine`): it finds the engine where an isolated start
of this Python finds it and hashes every file of it that runs against the
list. The process that runs the model does the same at every start, before it
runs any of those files (:mod:`wdva.gate.reader_child`), and is what the app
asks. The two are written apart and must give the same answer.

Nothing here imports the binding. :func:`install` is the one function that
starts a program; it is for ``wdva gate setup`` to call after the owner's yes.
Everything else only looks and computes.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.metadata
import importlib.util
import os
import re
import selectors
import shlex
import shutil
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from wdva.gate.errors import GateError
from wdva.gate.readers import Readers, engine_state, platform_key
from wdva.gate.readers import load as load_readers

__all__ = [
    "INSTALLERS",
    "RESULTS",
    "STATES",
    "Command",
    "InstallResult",
    "InstalledEngine",
    "Package",
    "file_sha256",
    "install",
    "install_command",
    "installed_engine",
    "package",
    "package_folders",
    "platform_key",
]

STATES = ("missing", "not_measured", "other_files", "withdrawn", "incomplete", "ready")
"""What :func:`installed_engine` can find, by the word it answers with."""

RESULTS = ("installed", "no_installer", "not_started", "timed_out", "failed", "not_ready")
"""How a call of :func:`install` can end."""

INSTALLERS = ("uv", "pip")
"""The installers that compare the hash in a requirement, in the order they are tried."""

# What marks the engine for the process that runs the model; the same names as there.
_PACKAGE = "llama_cpp"
_DISTRIBUTION = "llama-cpp-python"
_MARK = "llama_cpp.py"
# What the binding's two Python files import that is not Python's own and not
# the binding's. With ``--no-deps`` nobody installs it for them.
_BESIDE = ("typing_extensions",)

_READ_BYTES = 1 << 20
_KEPT_LINES = 400
_LINE_BYTES = 1 << 16
_GRACE_SECONDS = 2.0
_CONTROL = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_Selector = getattr(selectors, "PollSelector", selectors.SelectSelector)


# ---------------------------------------------------------------------------
# What is installed
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstalledEngine:
    """What :func:`installed_engine` found."""

    state: str
    """One of :data:`STATES`."""
    version: str | None
    """The version the engine was installed as, where one is installed and says so."""
    folder: str | None
    """The folder the engine was installed into: the list's paths are counted from it."""
    differs: tuple[str, ...] = ()
    """With ``"other_files"``: the listed files that are absent or hold other bytes."""
    lacks: tuple[str, ...] = ()
    """With ``"incomplete"``: the modules the engine's Python files import that are absent."""

    @property
    def ready(self) -> bool:
        """Whether the process that runs the model can run this engine."""
        return self.state == "ready"

    @property
    def needs_replacing(self) -> bool:
        """Whether an installer would call the right version present and leave wrong bytes.

        Pass it as ``replace`` to :func:`install_command`.
        """
        return self.state == "other_files"


def package_folders() -> tuple[str, ...]:
    """The folders in which an isolated start of this Python looks for installed packages.

    That is where an installer puts a package for this Python, and where the
    process that runs the model looks: it is started with ``-I``, which leaves
    out the current folder, what ``PYTHONPATH`` names and the account's own
    package folder. A folder that only a ``.pth`` file adds is not among them.
    """
    import site
    import sysconfig

    folders: list[str] = []
    # An old virtualenv brings a site module of its own, without this function.
    folders.extend(getattr(site, "getsitepackages", list)())
    for name in ("purelib", "platlib"):
        folder = sysconfig.get_path(name)
        if folder and folder not in folders:
            folders.append(folder)
    return tuple(folders)


def _find(folders: Sequence[str]) -> tuple[str | None, str | None]:
    """The folder the engine is installed into and the version it was installed as."""
    try:
        spec = importlib.machinery.PathFinder.find_spec(_PACKAGE, list(folders))
    except (ImportError, ValueError):
        spec = None
    locations = list(spec.submodule_search_locations or ()) if spec is not None else []
    # A folder of that name that an uninstall left behind is not the engine.
    if not locations or not os.path.isfile(os.path.join(locations[0], _MARK)):
        return None, None
    version = None
    for found in importlib.metadata.distributions(name=_DISTRIBUTION, path=list(folders)):
        version = str(found.version)
        break
    return os.path.dirname(os.path.abspath(locations[0])), version


def file_sha256(path: str) -> str | None:
    """The SHA-256 of a file's bytes as it lies there now; ``None`` when it cannot be read."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as file:
            while chunk := file.read(_READ_BYTES):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _has_module(name: str, folders: Sequence[str]) -> bool:
    try:
        return importlib.machinery.PathFinder.find_spec(name, list(folders)) is not None
    except (ImportError, ValueError):
        return False


def installed_engine(
    readers: Readers | None = None,
    *,
    key: str | None = None,
    folders: Sequence[str] | None = None,
) -> InstalledEngine:
    """What engine is installed for this Python, held against the list. Nothing of it is run.

    The answer's ``state`` is one of :data:`STATES`:

    ``"missing"``
        no engine where the process that runs the model would find it;
    ``"withdrawn"``
        a version the list has withdrawn for a known flaw;
    ``"not_measured"``
        a version the list does not name for this platform, or an engine that
        does not say which version it is;
    ``"other_files"``
        a listed version of which a file that runs (a native library, or one
        of the binding's Python files the model's process runs) is absent or
        holds other bytes than the list records: ``differs`` names them;
    ``"incomplete"``
        a listed version with the listed bytes, but a module its Python files
        import is not installed (``lacks``). An environment that holds this
        package with its extra ``gate`` has it;
    ``"ready"``
        a listed version, every file of it that runs with its listed bytes.

    ``readers`` is the list (the shipped one when left out), ``key`` the
    platform (this one), ``folders`` where to look (:func:`package_folders`).
    Every listed file is hashed on every call, 90 MB in a fraction of a second.
    """
    listed = load_readers() if readers is None else readers
    key = platform_key() if key is None else key
    places = package_folders() if folders is None else tuple(folders)
    # A folder's listing is remembered by the import system; an install may just have changed it.
    importlib.invalidate_caches()
    folder, version = _find(places)
    if folder is None:
        return InstalledEngine("missing", None, None)
    if version is not None and engine_state(listed, version) == "withdrawn":
        return InstalledEngine("withdrawn", version, folder)
    known = listed.engine(version)
    ready = None if known is None else known.file(key)
    if ready is None:
        return InstalledEngine("not_measured", version, folder)
    differs = tuple(
        name
        for name, digest in sorted(ready.runs.items())
        if file_sha256(os.path.join(folder, *name.split("/"))) != digest
    )
    if differs:
        return InstalledEngine("other_files", version, folder, differs=differs)
    lacks = tuple(name for name in _BESIDE if not _has_module(name, places))
    if lacks:
        return InstalledEngine("incomplete", version, folder, lacks=lacks)
    return InstalledEngine("ready", version, folder)


# ---------------------------------------------------------------------------
# What would be installed, and with which command
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Package:
    """The engine as an installer is handed it: one ready file of one measured version."""

    name: str
    """The binding's name, as an installer knows it."""
    version: str
    licence: str
    """As the list states it (``engine.licence``)."""
    url: str
    host: str
    """The host of ``url``: the binding maker's release page."""
    bytes: int
    sha256: str

    @property
    def requirement(self) -> str:
        """The requirement an installer is given: the name, the address and the hash."""
        return f"{self.name} @ {self.url}#sha256={self.sha256}"


def package(*, key: str | None = None, readers: Readers | None = None) -> Package | None:
    """The engine a new install gets on a platform, or ``None`` where the list has no file.

    ``key`` is the platform key (this computer's when left out). ``None`` comes
    back where answers are not offered: a Mac with an Intel processor, Windows.
    """
    listed = load_readers() if readers is None else readers
    key = platform_key() if key is None else key
    version = listed.current
    ready = None if version is None else version.file(key)
    if version is None or ready is None:
        return None
    return Package(
        name=listed.binding,
        version=version.version,
        licence=listed.engine_licence,
        url=ready.url,
        host=ready.url.split("/")[2],  # the list holds only https://<host>/... addresses
        bytes=ready.bytes,
        sha256=ready.sha256,
    )


@dataclass(frozen=True)
class Command:
    """The command that installs the engine into the environment this Python runs in."""

    installer: str | None
    """One of :data:`INSTALLERS`, or ``None`` when neither can be run here."""
    argv: tuple[str, ...]
    """The command, argument by argument. Without an installer: the one to run once
    ``uv`` is installed."""
    package: Package

    @property
    def line(self) -> str:
        """The command as one line for a terminal, quoted for a shell."""
        return shlex.join(self.argv)


def _uv() -> str | None:
    found = shutil.which("uv")
    # A program in the folder the owner happens to stand in is not taken for it.
    return found if found and os.path.isabs(found) else None


def _has_pip() -> bool:
    try:
        return importlib.util.find_spec("pip") is not None
    except (ImportError, ValueError):
        return False


def install_command(
    *, replace: bool = False, key: str | None = None, readers: Readers | None = None
) -> Command | None:
    """The command that installs the listed engine for this Python, or ``None``.

    ``None`` where the list has no ready file for the platform (:func:`package`).
    With ``uv`` on the ``PATH``::

        <uv> pip install --no-config --python <this Python> --no-deps \\
            "<name> @ <address>#sha256=<hash>"

    otherwise, where this Python has ``pip``::

        <this Python> -m pip install --isolated --disable-pip-version-check \\
            --no-input --no-deps "<the same>"

    With neither, the first form with the bare word ``uv``, and no installer:
    a line to show, which :func:`install` does not run.

    ``replace`` adds the installer's words for "fetch it and install it again"
    (``--reinstall-package <name> --no-cache``, ``--force-reinstall``). It is
    for an engine of the listed version whose files are not the listed ones
    (:attr:`InstalledEngine.needs_replacing`): both installers would call
    that version present and do nothing, and ``uv`` would install a changed
    file again from its cache.

    Nothing is started and no file is read to decide this.
    """
    wanted = package(key=key, readers=readers)
    if wanted is None:
        return None
    if not sys.executable:
        raise GateError("this Python cannot say where its interpreter is, so no command is known")
    uv = _uv()
    if uv is not None or not _has_pip():
        # uv links an installed file to its cache, so the cache's copy may hold the wrong bytes too.
        again = ["--reinstall-package", wanted.name, "--no-cache"] if replace else []
        # --no-config: no uv.toml or pyproject.toml above the environment's
        # folder, and no user's config, can switch the hash comparison off.
        argv = [uv or "uv", "pip", "install", "--no-config", "--python", sys.executable]
        argv += ["--no-deps", *again]
        installer = None if uv is None else "uv"
    else:
        again = ["--force-reinstall"] if replace else []
        # --isolated: pip reads no PIP_* variable and no user's config file,
        # so none can add a package to this run. The two settings it would
        # otherwise take from the environment are given as words.
        argv = [sys.executable, "-m", "pip", "install", "--isolated"]
        argv += ["--disable-pip-version-check", "--no-input", "--no-deps", *again]
        installer = "pip"
    return Command(installer, (*argv, wanted.requirement), wanted)


# ---------------------------------------------------------------------------
# Installing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstallResult:
    """What a call of :func:`install` did."""

    result: str
    """One of :data:`RESULTS`."""
    returncode: int | None
    """The installer's exit status; ``None`` when it was not started or was ended."""
    output: str
    """The last lines the installer printed, both streams in the order they came."""
    engine: InstalledEngine
    """What is installed now."""

    @property
    def ok(self) -> bool:
        return self.result == "installed"


# The uv settings an installer keeps: where its cache is, its timeouts and the
# system's certificates. Every other UV_* variable is left out, because some
# change what is installed or whether its hash is compared (UV_NO_VERIFY_HASHES,
# UV_REQUIREMENT, UV_CONSTRAINT, UV_OVERRIDE, UV_INDEX*, UV_FIND_LINKS, ...).
_UV_KEPT = frozenset(
    {
        "UV_CACHE_DIR",
        "UV_HTTP_TIMEOUT",
        "UV_REQUEST_TIMEOUT",
        "UV_HTTP_RETRIES",
        "UV_NATIVE_TLS",
        "UV_SYSTEM_CERTS",
        "UV_NO_PROGRESS",
        "UV_CONCURRENT_DOWNLOADS",
    }
)


def _installer_environment() -> dict[str, str]:
    """What the installer inherits: the owner's environment, with some things fixed.

    A proxy and certificates (``HTTPS_PROXY``, ``SSL_CERT_FILE``,
    ``REQUESTS_CA_BUNDLE`` and the like) stay as the owner set them. This
    package's own variables are left out, because two of them can hold a key
    or a passphrase. The installers' own variables are left out (for uv, all
    but :data:`_UV_KEPT`), because they can add packages to the run or switch
    the hash comparison off, and the owner was shown the command, not them.
    pip is kept from asking the public index for news of itself, which would
    be a connection nobody announced, and from asking a question nobody would
    see.
    """
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("WDVA_", "PIP_"))
        and (not name.startswith("UV_") or name in _UV_KEPT)
    }
    kept["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    kept["PIP_NO_INPUT"] = "1"
    return kept


def _clean(line: bytes) -> str:
    """A line of a third party's output as text that cannot move a terminal's cursor."""
    return _CONTROL.sub("", line.decode("utf-8", "replace")).rstrip()


def _run(
    argv: Sequence[str], show: Callable[[str], None] | None, timeout: float
) -> tuple[int | None, bool, str]:
    """Run a command to its end or to the deadline: its status, whether it was late, its lines."""
    # The environment's own folder: neither installer then takes settings or
    # code from the folder the owner happens to stand in.
    folder = sys.prefix if os.path.isdir(sys.prefix) else None
    process = subprocess.Popen(  # noqa: S603 - the command of install_command, after a yes
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=_installer_environment(),
        cwd=folder,
    )
    assert process.stdout is not None
    fd = process.stdout.fileno()
    deadline = time.monotonic() + timeout
    kept: deque[str] = deque(maxlen=_KEPT_LINES)
    pending = b""
    late = False

    def take(lines: Sequence[bytes]) -> None:
        for raw in lines:
            line = _clean(raw)
            if line:
                kept.append(line)
                if show is not None:
                    show(line)

    try:
        with _Selector() as waiting:
            waiting.register(fd, selectors.EVENT_READ)
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not waiting.select(left):
                    late = True
                    break
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                *whole, pending = (pending + chunk).replace(b"\r", b"\n").split(b"\n")
                if len(pending) > _LINE_BYTES:  # no line is that long; it is not kept growing
                    whole, pending = [*whole, pending], b""
                take(whole)
        take([pending])
        if not late:
            # Its output is closed; a program that then stays is as late as one that keeps writing.
            try:
                process.wait(timeout=max(_GRACE_SECONDS, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                late = True
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
    return (None if late else process.returncode), late, "\n".join(kept)


def install(
    command: Command,
    *,
    show: Callable[[str], None] | None = None,
    timeout: float = 900.0,
    readers: Readers | None = None,
) -> InstallResult:
    """Run the installer and look at what is installed afterwards.

    Only for ``wdva gate setup``, after the owner said yes to exactly this
    ``command`` (:func:`install_command`): it opens a connection to the host of
    the engine's file and changes the environment this Python runs in.

    ``show`` is handed every line the installer prints, as it comes, with
    control characters taken out. ``timeout`` is in seconds; an installer that
    takes longer is ended.

    The ``result`` says how it went: ``"installed"`` (the installer ended well
    and the engine is ready), ``"no_installer"`` (nothing was started),
    ``"not_started"``, ``"timed_out"``, ``"failed"`` (the installer ended with
    an error: a hash that does not fit, no connection, an environment that may
    not be changed) or ``"not_ready"`` (the installer ended well and the
    engine is still not ready: ``engine`` says what it is instead). Whatever
    the result, ``engine`` is what :func:`installed_engine` finds now.
    """
    if command.installer is None:
        return InstallResult("no_installer", None, "", installed_engine(readers))
    try:
        returncode, late, output = _run(command.argv, show, timeout)
    except OSError:
        return InstallResult("not_started", None, "", installed_engine(readers))
    # What the model's process said of the engine before is no longer true.
    from wdva.gate import reading

    reading.forget_engine_check()
    engine = installed_engine(readers)
    if late:
        result = "timed_out"
    elif returncode != 0:
        result = "failed"
    else:
        result = "installed" if engine.ready else "not_ready"
    return InstallResult(result, returncode, output, engine)
