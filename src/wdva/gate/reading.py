# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The parent's side of the child process that runs the answering model.

:class:`ReaderProcess` starts the child (the file of
:mod:`wdva.gate.reader_child`, by its path), hands it one request at a time and
waits for one reply, each with a deadline. The child gets a nearly empty
environment and a fixed command line: never a key, a passphrase, a path into a
vault, a document id or a title. What it writes to standard error is thrown
away, because an engine's messages can quote a prompt.

Every failure is a :class:`ReaderError` that carries one word and no text: the
child refused (:class:`ReaderRefused`, one of the child's codes), the child is
gone or answered with something that is no reply (:class:`ReaderDied`), or the
deadline passed (:class:`ReaderTimeout`). In the last two cases the child has
been ended when the call returns, and nothing here starts it again: that is
the caller's decision.

Whoever calls must not hold a lock of the app while a call waits. ``kill()``
may be called from any thread at any time and returns at once.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import selectors
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Any

from wdva.gate import reader_child
from wdva.gate.reader_child import CODES, NOT_KNOWN

__all__ = [
    "CODES",
    "INFO_SECONDS",
    "NOT_KNOWN",
    "ReaderDied",
    "ReaderError",
    "ReaderProcess",
    "ReaderRefused",
    "ReaderTimeout",
    "child_argv",
    "child_environment",
    "engine_check",
    "engine_installed",
    "forget_engine_check",
]

_CHILD_ENVIRONMENT = ("PATH", "HOME", "LANG", "TMPDIR")
# The file that lies beside this one, whatever the module was imported as.
_CHILD_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reader_child.py")
_CHECK_FLAG = "--check"
_NO_FILE_LIMIT_FLAG = "--no-fsize-limit"
_CHECK_TIMEOUT_SECONDS = 60.0
_CLOSE_SECONDS = 2.0
INFO_SECONDS = 60.0
"""How long the first request to a fresh child may take, ``info`` most of all.

Before it answers, the child holds every listed engine file against its digest,
loads the engine's libraries and, on a Mac, starts the engine's GPU code (Metal)
when the process first asks for its devices. On the CI's Mac runners that first
start was slow: a run whose answers were all right lost three tests to an
``info`` deadline of 20 s, and the file of those tests took 272 s for about
twenty children on one run and 395 s on a run an hour later. Three times the
old deadline is given; ``tests/answers_engine_report.py`` shows the time the
first ``info`` took.
"""
_WRITE_BYTES = 65536

# The selector the standard library's own process module waits with: it has no
# limit on how high a descriptor's number may be.
_Selector = getattr(selectors, "PollSelector", selectors.SelectSelector)

EngineList = Mapping[str, Mapping[str, str]]
"""For each measured version of the engine's binding, its files: the path under
the folder that holds the package (``llama_cpp/lib/libllama.so``) and the SHA-256."""


def child_argv() -> list[str]:
    """The command that starts the child: this Python, and the child's file by its path.

    By its path and not by its module name, because for a module name Python
    first imports the packages the module lies in, and with them the code that
    handles keys and the cipher library, into the process that runs the model.
    Started by its path the child holds nothing of this package but its own
    file. ``-I`` keeps the environment, the current directory and the folder
    of that file from adding to the child's import path. ``-S`` keeps the
    ``site`` module from running the ``import`` lines of the ``.pth`` files in
    the environment's package folders, code no one hashed, before the child's
    first line; the child puts those folders on its path itself
    (:func:`wdva.gate.reader_child.package_folders`). ``-X utf8`` fixes its
    encoding.
    """
    return [sys.executable, "-I", "-S", "-X", "utf8", _CHILD_FILE]


def child_environment() -> dict[str, str]:
    """What the child inherits of the environment: where programs are, and nothing personal.

    ``TMPDIR`` is the app's own, so that nothing falls back to a shared folder.
    The last name keeps the engine from starting a debugger on itself.
    """
    kept = {name: os.environ[name] for name in _CHILD_ENVIRONMENT if name in os.environ}
    kept["HF_HUB_OFFLINE"] = "1"
    kept["GGML_NO_BACKTRACE"] = "1"
    return kept


# ---------------------------------------------------------------------------
# Is the engine there
# ---------------------------------------------------------------------------

_check_lock = threading.Lock()
_checked: dict[str, dict[str, Any]] = {}


def engine_check(engine: EngineList | None = None) -> dict[str, Any]:
    """What the child finds of the engine, without running any of it.

    Returns ``installed`` (whether the child finds the binding), ``version``
    (as it was installed, or ``None``) and ``files``: ``"listed"`` when every
    file ``engine`` names for that version is there with its hash,
    ``"not listed"`` when not, ``"not asked"`` without ``engine``. Asked of the
    child itself, because its import path can differ from this process's, and
    once per process for each list; :func:`forget_engine_check` makes the next
    call ask again.
    """
    try:
        given = b"" if engine is None else reader_child.frame_bytes({"engine": _plain(engine)})
    except (AttributeError, TypeError, ValueError):  # a list that names nothing
        given = reader_child.frame_bytes({"engine": {}})
    key = hashlib.sha256(given).hexdigest()
    with _check_lock:
        if key not in _checked:
            _checked[key] = _ask_check(given)
        return dict(_checked[key])


def engine_installed() -> bool:
    """Whether the child process finds the engine. Asked once per process."""
    return bool(engine_check()["installed"])


def forget_engine_check() -> None:
    """Ask the child again at the next call: for after an install."""
    with _check_lock:
        _checked.clear()


def _plain(engine: EngineList) -> dict[str, dict[str, str]]:
    return {str(version): dict(files) for version, files in engine.items()}


def _ask_check(given: bytes) -> dict[str, Any]:
    nothing = {"installed": False, "version": None, "files": "not asked"}
    try:
        done = subprocess.run(  # noqa: S603 - a fixed command, see child_argv
            [*child_argv(), _CHECK_FLAG],
            input=given,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=child_environment(),
            timeout=_CHECK_TIMEOUT_SECONDS,
            check=False,
        )
        length = reader_child.frame_length(done.stdout[:4])
        reply = reader_child.frame_object(done.stdout[4 : 4 + length])
    except (OSError, subprocess.SubprocessError, ValueError):
        return nothing
    version, files = reply.get("version"), reply.get("files")
    if reply.get("installed") is not True or done.returncode not in (0, 3):
        return nothing
    return {
        "installed": True,
        "version": version if isinstance(version, str) else None,
        "files": files if files in ("listed", "not listed") else "not asked",
    }


# ---------------------------------------------------------------------------
# The child, from the parent's side
# ---------------------------------------------------------------------------


class ReaderError(Exception):
    """A call to the child that did not give a reply. ``code`` is one word; there is no text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ReaderRefused(ReaderError):
    """The child answered ``{"ok": false}``. ``code`` is one of the child's codes."""

    def __init__(self, code: object) -> None:
        super().__init__(code if isinstance(code, str) and code in CODES else "internal")


class ReaderDied(ReaderError):
    """The child is gone, was never started, or answered with something that is no reply."""

    def __init__(self) -> None:
        super().__init__("died")


class ReaderTimeout(ReaderError):
    """The deadline passed. The child was ended."""

    def __init__(self) -> None:
        super().__init__("timeout")


class _Late(Exception):
    pass


def _part(row: object, *names: str) -> Any:
    """A value of a row, which may be a mapping all the way down or an object with attributes."""
    value: Any = row
    for name in names:
        value = value[name] if isinstance(value, Mapping) else getattr(value, name)
    return value


def _role(row: object) -> Any:
    try:
        return _part(row, "role")
    except (AttributeError, KeyError):
        return "reader"  # a row made for a test may leave it out


def _pairs(value: Any) -> list[list[Any]]:
    try:
        return [[pair[0], pair[1]] for pair in value]
    except (IndexError, KeyError, TypeError):
        raise ReaderRefused("bad_request") from None


class ReaderProcess:
    """One child process and the turn-taking of calls to it.

    ``engine`` is the list the child holds its engine's files against (see
    :data:`EngineList`); without it the real child refuses every load.
    ``file_limit`` false starts the child without its limit on writing files.
    ``wrapper`` is put before the command (a tracing tool, in tests); ``argv``
    replaces the command (a stand-in child, in tests).
    """

    def __init__(
        self,
        *,
        engine: EngineList | None = None,
        file_limit: bool = True,
        wrapper: Sequence[str] | None = None,
        argv: Sequence[str] | None = None,
    ) -> None:
        self._engine = None if engine is None else _plain(engine)
        self._file_limit = file_limit
        self._wrapper = list(wrapper or ())
        self._argv = None if argv is None else list(argv)
        self._turn = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._dead = False
        self._busy = False
        self._since = time.monotonic()

    def __enter__(self) -> ReaderProcess:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def pid(self) -> int | None:
        """The child's process id, once it was started."""
        return None if self._process is None else self._process.pid

    @property
    def returncode(self) -> int | None:
        """The child's exit status, once it has ended and was waited for."""
        return None if self._process is None else self._process.returncode

    def start(self) -> None:
        """Start the child. A child that was started once is not started again."""
        with self._turn:
            if self._process is not None:
                if self._dead or self._process.poll() is not None:
                    raise ReaderDied
                return
            if self._dead:
                raise ReaderDied
            command = [
                *self._wrapper,
                *(child_argv() if self._argv is None else self._argv),
                *([] if self._file_limit else [_NO_FILE_LIMIT_FLAG]),
            ]
            try:
                self._process = subprocess.Popen(  # noqa: S603 - a fixed command, see child_argv
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,  # an engine's messages can quote a prompt
                    env=child_environment(),
                    bufsize=0,
                )
            except OSError:
                self._dead = True
                raise ReaderDied from None
            assert self._process.stdin is not None
            # A child that does not read must not hold this side past a deadline.
            os.set_blocking(self._process.stdin.fileno(), False)
            self._since = time.monotonic()

    # -- the operations

    def info(self, *, timeout: float = INFO_SECONDS) -> dict[str, Any]:
        """What the engine in the child is: version, platform, loaded libraries and modules."""
        return self._call(self._with_engine({"op": "info"}), timeout)

    def load(
        self,
        row: Any,
        path: str | os.PathLike[str],
        *,
        engine_line: str | None = None,
        vocab_only: bool = False,
        timeout: float = 600.0,
    ) -> dict[str, Any]:
        """Have the child hash the model file at ``path`` against ``row`` and load it.

        ``engine_line`` is the list's form of the line in which the installed
        engine version reports the layers it gave to the GPU; without it the
        child looks for no such line and says "not known".
        """
        try:
            request = {
                "op": "load",
                "path": os.fspath(path),
                "bytes": _part(row, "file", "bytes"),
                "sha256": _part(row, "file", "sha256"),
                "role": _role(row),
                "context": _part(row, "decoding", "context_tokens"),
                "markers": _pairs(_part(row, "tokens", "markers")),
                "text": _pairs(_part(row, "tokens", "text")),
                "vocab_only": vocab_only,
            }
        except (AttributeError, KeyError, TypeError):
            raise ReaderRefused("bad_request") from None
        if engine_line is not None:
            request["engine_line"] = engine_line
        return self._call(self._with_engine(request), timeout)

    def tokens(
        self, pieces: Sequence[Sequence[str]], *, back: bool = False, timeout: float = 20.0
    ) -> dict[str, Any]:
        """The token ids of a prompt's pieces; with ``back`` also their text by the engine."""
        return self._call({"op": "tokens", "pieces": _pairs(pieces), "back": back}, timeout)

    def answer(
        self,
        pieces: Sequence[Sequence[str]],
        *,
        max_new_tokens: int,
        repeat_penalty: float,
        ends: Sequence[str],
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        """Have the model read the pieces and write until an end, the limit or the deadline."""
        request = {
            "op": "answer",
            "pieces": _pairs(pieces),
            "max_new_tokens": max_new_tokens,
            "repeat_penalty": repeat_penalty,
            "ends": list(ends),
        }
        return self._call(request, timeout)

    def mem(self, *, timeout: float = 20.0) -> dict[str, Any]:
        """The most memory the child has held, as the system counts it."""
        return self._call({"op": "mem"}, timeout)

    # -- life

    def close(self) -> None:
        """Say goodbye, wait two seconds, then end the child. May be called again."""
        if not self._turn.acquire(timeout=_CLOSE_SECONDS):
            self.kill()
            self._turn.acquire()
        try:
            process = self._process
            if process is None:
                self._dead = True
                return
            if not self._dead and process.poll() is None:
                deadline = time.monotonic() + _CLOSE_SECONDS
                with contextlib.suppress(OSError, ValueError, _Late, EOFError):
                    self._send(process, reader_child.frame_bytes({"op": "bye"}), deadline)
                    self._take(process, 4, deadline)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=max(0.0, deadline - time.monotonic()))
            self._bury(process)
        finally:
            self._turn.release()

    def kill(self) -> None:
        """End the child at once. From any thread; a call that waits then raises ReaderDied."""
        self._dead = True
        process = self._process
        if process is not None:
            with contextlib.suppress(OSError):
                process.kill()

    def alive(self) -> bool:
        """Whether the child was started and has not ended."""
        process = self._process
        return process is not None and not self._dead and process.poll() is None

    def seconds_idle(self) -> float:
        """How long since the last call returned (or since the start). Zero during a call."""
        return 0.0 if self._busy else max(0.0, time.monotonic() - self._since)

    # -- one request, one reply

    def _with_engine(self, request: dict[str, Any]) -> dict[str, Any]:
        if self._engine is not None:
            request["engine"] = self._engine
        return request

    def _call(self, request: Mapping[str, Any], timeout: float) -> dict[str, Any]:
        try:
            data = reader_child.frame_bytes(request)
        except ValueError:
            raise ReaderRefused("bad_request") from None
        with self._turn:
            process = self._process
            if process is None or self._dead or process.poll() is not None:
                if process is not None:
                    self._bury(process)
                raise ReaderDied
            self._busy = True
            try:
                deadline = time.monotonic() + timeout
                try:
                    self._send(process, data, deadline)
                    head = self._take(process, 4, deadline)
                    body = self._take(process, reader_child.frame_length(head), deadline)
                    reply = reader_child.frame_object(body)
                except _Late:
                    self._bury(process)
                    raise ReaderTimeout from None
                except (OSError, ValueError, EOFError):
                    self._bury(process)
                    raise ReaderDied from None
                ok = reply.pop("ok", None)
                if ok is True:
                    return reply
                if ok is False:
                    # Only the word is kept: whatever else a refusal holds is dropped here.
                    raise ReaderRefused(reply.get("code"))
                self._bury(process)
                raise ReaderDied
            finally:
                self._busy = False
                self._since = time.monotonic()

    def _send(self, process: subprocess.Popen[bytes], data: bytes, deadline: float) -> None:
        assert process.stdin is not None
        fd = process.stdin.fileno()
        view = memoryview(data)
        with _Selector() as waiting:
            waiting.register(fd, selectors.EVENT_WRITE)
            while view:
                left = deadline - time.monotonic()
                if left <= 0 or not waiting.select(left):
                    raise _Late
                with contextlib.suppress(BlockingIOError):
                    view = view[os.write(fd, view[:_WRITE_BYTES]) :]

    def _take(self, process: subprocess.Popen[bytes], count: int, deadline: float) -> bytes:
        assert process.stdout is not None
        fd = process.stdout.fileno()
        parts = []
        with _Selector() as waiting:
            waiting.register(fd, selectors.EVENT_READ)
            while count:
                left = deadline - time.monotonic()
                if left <= 0 or not waiting.select(left):
                    raise _Late
                chunk = os.read(fd, count)
                if not chunk:
                    raise EOFError
                parts.append(chunk)
                count -= len(chunk)
        return b"".join(parts)

    def _bury(self, process: subprocess.Popen[bytes]) -> None:
        """End the child if it has not ended, wait for it and close its pipes."""
        self._dead = True
        with contextlib.suppress(OSError):
            process.kill()  # has no effect on a child that already ended
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=10)
        for pipe in (process.stdin, process.stdout):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()
