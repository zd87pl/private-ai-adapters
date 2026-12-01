# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The child process that runs the model which writes an answer.

A model file is a third party's, and the engine that reads it is a large piece
of native code. The app holds the store key in memory while it runs, so it
never loads either: it starts this file as a child process, by its path,

    python -I -S -X utf8 <the path of this file> [--no-fsize-limit]

and talks to it in frames over the child's standard input and a duplicate of its
standard output (the parent's side is :mod:`wdva.gate.reading`). A frame is four
bytes, the length of the body as an unsigned big-endian number, and the body:
one JSON object in UTF-8. One request, one reply, in turn. A request is
``{"op": <name>, ...}``; a reply is ``{"ok": true, ...}`` or ``{"ok": false,
"code": <one of CODES>}`` and nothing else, whatever went wrong. The operations
are ``info``, ``load``, ``tokens``, ``answer``, ``mem`` and ``bye``.

Before it runs anything of the engine the child hashes the engine's files
against the list it is handed (the field ``engine`` of ``info`` and ``load``:
for each measured version of the binding, the files by their path under the
folder that holds the package, each with its SHA-256). It runs the binding's
ctypes declarations from the very bytes it hashed and nothing else of the
binding: the class ``Llama`` never exists in this process, no chat template is
read or compiled, and no library outside the list may be loaded. Other bytes
are answered with ``engine_not_measured``.

A model file is hashed through the descriptor it was opened with and handed to
the engine as that same open file, so that a file put in its place meanwhile is
not what gets loaded. A prompt arrives as pieces, ``["marker",
name]`` or ``["text", string]``: a marker becomes its one token, text is
tokenised with special tokens off, and a text that still yields a marker's
token is cut inside the marker's text until it does not. Decoding takes the
highest score at every step, as the measurement did.

First thing, the child limits itself: its standard output is pointed at the
null device (the protocol runs over a duplicate, so that native code cannot
break a frame), core files are off, on Linux a debugger of the same account
cannot attach, and it may write no file. It opens no socket and starts no
program. It keeps no log line, no prompt and no answer after its reply.

It is not a wall: a flaw in the engine that runs code still runs that code
under the owner's account. The child never receives a key, a passphrase, a
path into a vault, a document id or a title. It imports nothing of this
package, and because it is started by the path of its file Python imports
nothing of the package for it either: no code that handles a key, and nothing
of the cipher library, is loaded into this process.

With ``--check`` nothing of the engine is run: the child says whether the
binding is installed where it can find it, which version, and (when a frame
with the list arrives on standard input) whether its files are the listed
ones. The exit status says the same: 0 yes, 1 not installed, 3 other files.
"""

from __future__ import annotations

import contextlib
import json
import os
import struct
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any, NamedTuple

__all__ = [
    "CODES",
    "MAX_FRAME_BYTES",
    "NOT_KNOWN",
    "FrameError",
    "Refused",
    "engine_libraries",
    "frame_bytes",
    "frame_length",
    "frame_object",
    "layers_from_log",
    "main",
    "pick_token",
    "pieces_to_ids",
    "read_frame",
    "write_frame",
]

CODES = (
    "no_engine",
    "engine_not_measured",
    "bad_file",
    "load_failed",
    "out_of_memory",
    "bad_request",
    "internal",
)
"""Every word a refusal can carry."""

MAX_FRAME_BYTES = 4 * 1024 * 1024
"""The longest body of a frame, in either direction."""

NOT_KNOWN = "not known"
"""What stands in a reply where a number would, when the engine did not say."""

_CHECK_FLAG = "--check"
_NO_FILE_LIMIT_FLAG = "--no-fsize-limit"
_DISTRIBUTION = "llama-cpp-python"
_PACKAGE = "llama_cpp"
# The binding's files this process runs, in the order one needs the other.
_SOURCES = ("_ctypes_extensions", "llama_cpp")
# Names the engine's libraries read to load code from another folder.
_FOLDER_NAMES = ("LLAMA_CPP_LIB_PATH", "GGML_BACKEND_PATH")
_PR_SET_DUMPABLE = 4
_READ_BYTES = 1 << 20
_MAX_CONTEXT = 1 << 20
_MAX_THREADS = 8
_DEVICE_LINE = r"\blayer\s+\d+ assigned to device ([^,\n]+)"
_LIMIT_LINE = r"\brecommendedMaxWorkingSetSize\s*=\s*([0-9]+(?:\.[0-9]+)?) MB"
_GPU_DEVICE_KINDS = (1, 2)  # a GPU, an integrated GPU; 0 is the processor


class Refused(Exception):
    """A request that is answered with one of :data:`CODES`, and with nothing else."""

    def __init__(self, code: str) -> None:
        assert code in CODES
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------


class FrameError(ValueError):
    """Bytes that are not a frame. ``lost`` says the next frame cannot be found either."""

    def __init__(self, lost: bool = False) -> None:
        super().__init__("not a frame")
        self.lost = lost


def _no_constant(name: str) -> Any:
    raise ValueError(name)


def frame_length(head: bytes) -> int:
    """The length of the body that follows the four bytes ``head``."""
    if len(head) != 4:
        raise FrameError(lost=True)
    (length,) = struct.unpack(">I", head)
    if length > MAX_FRAME_BYTES:
        raise FrameError(lost=True)
    return int(length)


def frame_object(body: bytes) -> dict[str, Any]:
    """The JSON object a body holds. Anything else is a :class:`FrameError`."""
    try:
        value = json.loads(body.decode("utf-8"), parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise FrameError from None
    if not isinstance(value, dict):
        raise FrameError
    return value


def frame_bytes(obj: Mapping[str, Any]) -> bytes:
    """One frame: the length and the body. A :class:`FrameError` for what cannot be one."""
    try:
        text = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        body = text.encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise FrameError from None
    if len(body) > MAX_FRAME_BYTES:
        raise FrameError
    return struct.pack(">I", len(body)) + body


def _read_exactly(fd: int, count: int) -> bytes | None:
    parts = []
    while count:
        chunk = os.read(fd, count)
        if not chunk:
            return None
        parts.append(chunk)
        count -= len(chunk)
    return b"".join(parts)


def read_frame(fd: int) -> dict[str, Any] | None:
    """Read one frame from ``fd``. ``None`` when the other side closed the pipe.

    Raises :class:`FrameError` for a length over :data:`MAX_FRAME_BYTES` (nothing
    more is read then) and for a body that is not one JSON object in UTF-8.
    """
    head = _read_exactly(fd, 4)
    if head is None:
        return None
    body = _read_exactly(fd, frame_length(head))
    if body is None:
        return None
    return frame_object(body)


def write_frame(fd: int, obj: Mapping[str, Any]) -> None:
    """Write one frame to ``fd``, all of it."""
    data = memoryview(frame_bytes(obj))
    while data:
        data = data[os.write(fd, data) :]


# ---------------------------------------------------------------------------
# What needs no engine: pieces to tokens, the highest score, the engine's lines
# ---------------------------------------------------------------------------


def pieces_to_ids(
    pieces: object,
    marker_ids: Mapping[str, int],
    marker_texts: Mapping[int, str],
    tokenize: Callable[[str], list[int]],
) -> tuple[list[int], bool]:
    """The token ids of a prompt given as pieces, and whether a text had to be cut.

    A piece is ``["marker", name]`` or ``["text", string]``. A marker becomes
    the one id ``marker_ids`` gives its name. Neighbouring texts are joined and
    handed to ``tokenize`` (which must tokenise with special tokens off) as one
    string. A tokenizer can still answer a text with a marker's id: it does so
    for a marker its vocabulary files under ordinary words. Such a text is cut
    in the middle of that marker's text and the halves are tokenised by
    themselves, again and again, until no id of ``marker_texts`` is left; a
    single character that is a marker by itself is left out.
    """
    if not isinstance(pieces, (list, tuple)):
        raise Refused("bad_request")
    ids: list[int] = []
    cut = False
    run: list[str] = []

    def flush() -> None:
        nonlocal cut
        waiting = ["".join(run)]
        run.clear()
        while waiting:
            text = waiting.pop()
            found = tokenize(text) if text else []
            hit = next((token for token in found if token in marker_texts), None)
            if hit is None:
                ids.extend(found)
                continue
            cut = True
            if len(text) < 2:
                continue
            name = marker_texts[hit]
            at = text.find(name)
            middle = at + len(name) // 2 if at >= 0 and len(name) >= 2 else len(text) // 2
            waiting.append(text[middle:])
            waiting.append(text[:middle])

    for piece in pieces:
        if (
            not isinstance(piece, (list, tuple))
            or len(piece) != 2
            or not isinstance(piece[0], str)
            or not isinstance(piece[1], str)
        ):
            raise Refused("bad_request")
        kind, value = piece
        if kind == "text":
            run.append(value)
        elif kind == "marker" and value in marker_ids:
            flush()
            ids.append(marker_ids[value])
        else:
            raise Refused("bad_request")
    flush()
    return ids, cut


def pick_token(raw: bytes, seen: Collection[int], penalty: float) -> int:
    """The id with the highest of the scores ``raw`` (32-bit floats, as the engine holds them).

    With a ``penalty`` other than 1 the score of every id in ``seen`` is first
    divided by it, or multiplied when it is negative, in 32-bit arithmetic: the
    rule and the rounding of the measurement, which did this with numpy. Among
    equal scores the lowest id wins, as there.
    """
    import array

    scores = array.array("f")
    scores.frombytes(raw)
    if penalty != 1.0:
        weight = array.array("f", [penalty])[0]
        for token in seen:
            score = scores[token]
            # A product or quotient of two 32-bit floats, rounded once more when
            # it is stored, is the 32-bit result.
            scores[token] = score * weight if score < 0 else score / weight
    return scores.index(max(scores))


def _layers_pattern(form: str) -> Any:
    import re

    parts = form.split("%d")
    if len(parts) != 3 or not form.strip():
        return None
    return re.compile(r"(?:^|[\s:])" + r"(\d+)".join(re.escape(part) for part in parts) + r"\s*$")


def layers_from_log(lines: Iterable[str], form: str) -> tuple[int, int] | None:
    """The two numbers of the engine's line that says how many layers went to the GPU.

    ``form`` is the line as the list records it for an engine version, with
    ``%d`` where the numbers stand. The line must end with it. The last such
    line counts; none gives ``None``, never a guess.
    """
    pattern = _layers_pattern(form)
    found = None
    if pattern is not None:
        for line in lines:
            match = pattern.search(line)
            if match is not None:
                found = (int(match.group(1)), int(match.group(2)))
    return found


def engine_libraries(mapped: Iterable[str], listed: Collection[str]) -> list[str]:
    """Of the files a process has mapped, those that are the engine's.

    A file counts as the engine's when it lies in a folder that holds a listed
    file, or when it is called as a listed library is (``libggml-x.so`` beside a
    listed ``libggml.so.1``), wherever it lies. So a library that was loaded
    from another folder is found, and so is an unlisted one in the engine's own.
    """
    folders = {os.path.dirname(path) for path in listed}
    names = {_library_name(path) for path in listed if not path.endswith(".py")}
    return sorted(
        {
            path
            for path in mapped
            if os.path.dirname(path) in folders or _library_name(path) in names
        }
    )


def _library_name(path: str) -> str:
    return os.path.basename(path).split(".")[0].split("-")[0]


# ---------------------------------------------------------------------------
# The engine's files: found, hashed, and run from the bytes that were hashed
# ---------------------------------------------------------------------------


class _Place(NamedTuple):
    version: str
    paths: frozenset[str]  # the listed files, as the system names them once links are followed
    sources: tuple[tuple[str, str, bytes], ...]  # module, path and bytes of the binding's files


def _find_engine() -> tuple[str | None, str | None]:
    """The folder of the binding's package and the version it was installed as.

    Neither question runs anything of the binding.
    """
    import importlib.metadata
    import importlib.util

    try:
        spec = importlib.util.find_spec(_PACKAGE)
    except (ImportError, ValueError):
        spec = None
    locations = list(spec.submodule_search_locations or ()) if spec is not None else []
    # A folder of that name that an uninstall left behind is not the engine.
    if not locations or not os.path.isfile(os.path.join(locations[0], _SOURCES[-1] + ".py")):
        return None, None
    try:
        version: str | None = str(importlib.metadata.version(_DISTRIBUTION))
    except importlib.metadata.PackageNotFoundError:
        version = None
    return os.path.abspath(locations[0]), version


def _files_of(listed: object, version: str | None) -> dict[str, str] | None:
    """What the list names for ``version``: each file's path and SHA-256. ``None`` for nothing."""
    if not isinstance(listed, dict) or version is None:
        return None
    files = listed.get(version)
    if not isinstance(files, dict) or not files:
        return None
    for name, digest in files.items():
        if not isinstance(name, str) or not isinstance(digest, str):
            return None
        if "\\" in name or any(part in ("", ".", "..") for part in name.split("/")):
            return None
    return files


def _file_digest(fd: int) -> tuple[str, int]:
    import hashlib

    digest = hashlib.sha256()
    size = 0
    while chunk := os.read(fd, _READ_BYTES):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _measured_engine(listed: object) -> _Place:
    """Hash every listed file of the installed engine. Raises :class:`Refused` on other bytes.

    Nothing of the engine has run when this returns. The binding's own files
    are read once: the bytes that were hashed are the bytes that will run.
    """
    import hashlib

    folder, version = _find_engine()
    if folder is None:
        raise Refused("no_engine")
    files = _files_of(listed, version)
    if files is None or version is None:
        raise Refused("engine_not_measured")
    wanted = {f"{_PACKAGE}/{short}.py": short for short in _SOURCES}
    if not set(wanted) <= set(files):
        raise Refused("engine_not_measured")
    base = os.path.dirname(folder)
    paths = set()
    sources = {}
    for name, digest in files.items():
        path = os.path.join(base, *name.split("/"))
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
        except OSError:
            raise Refused("engine_not_measured") from None
        try:
            if name in wanted:
                data = b""
                while chunk := os.read(fd, _READ_BYTES):
                    data += chunk
                found = hashlib.sha256(data).hexdigest()
                sources[wanted[name]] = (f"{_PACKAGE}.{wanted[name]}", path, data)
            else:
                found, _ = _file_digest(fd)
        except OSError:
            raise Refused("engine_not_measured") from None
        finally:
            os.close(fd)
        if found != digest.lower():
            raise Refused("engine_not_measured")
        paths.add(os.path.realpath(path))
    return _Place(version, frozenset(paths), tuple(sources[short] for short in _SOURCES))


def _run_sources(place: _Place) -> Any:
    """Run the binding's ctypes declarations, and nothing else of the binding.

    The package's own ``__init__`` would import the class ``Llama`` and with it
    a template engine. An empty module stands in for the package, with no path,
    so that no other file of it can be imported afterwards. The two files are
    compiled from the bytes that were hashed; no cached bytecode is read.
    """
    import importlib.abc
    import importlib.util
    import types

    class Hashed(importlib.abc.SourceLoader):
        def __init__(self, path: str, data: bytes) -> None:
            self._path = path
            self._data = data

        def get_filename(self, fullname: str) -> str:
            return self._path

        def get_data(self, path: str) -> bytes:
            return self._data

    for name in _FOLDER_NAMES:
        os.environ.pop(name, None)
    package = types.ModuleType(_PACKAGE)
    package.__path__ = []
    loaded = [_PACKAGE]
    sys.modules[_PACKAGE] = package
    try:
        for name, path, data in place.sources:
            spec = importlib.util.spec_from_loader(name, Hashed(path, data))
            if spec is None or spec.loader is None:
                raise ImportError(name)
            module = importlib.util.module_from_spec(spec)
            loaded.append(name)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            setattr(package, name.rpartition(".")[2], module)
    except Exception:
        for name in loaded:
            sys.modules.pop(name, None)
        raise Refused("engine_not_measured") from None
    return sys.modules[place.sources[-1][0]]


def _mapped_files() -> list[str] | None:
    """The files this process has mapped, or ``None`` where the system does not say."""
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/maps", encoding="utf-8", errors="surrogateescape") as maps:
                fields = [line.rstrip("\n").split(None, 5) for line in maps]
        except OSError:
            return None
        return sorted({field[5] for field in fields if len(field) == 6 and field[5][:1] == "/"})
    if sys.platform == "darwin":
        import ctypes

        try:
            system = ctypes.CDLL(None)
            count = system._dyld_image_count
            count.restype = ctypes.c_uint32
            count.argtypes = []
            name = system._dyld_get_image_name
            name.restype = ctypes.c_char_p
            name.argtypes = [ctypes.c_uint32]
            images = [name(index) for index in range(int(count()))]
        except (OSError, AttributeError, ValueError):
            return None
        return sorted({os.path.realpath(os.fsdecode(image)) for image in images if image})
    return None


# ---------------------------------------------------------------------------
# The engine in this process
# ---------------------------------------------------------------------------


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise Refused("bad_request")
    return value


def _whole(value: object, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise Refused("bad_request")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise Refused("bad_request")
    return value


def _pairs(value: object) -> dict[int, str]:
    """A list of ``[id, text]`` as the row gives it. An id that stands twice is refused."""
    if not isinstance(value, (list, tuple)):
        raise Refused("bad_request")
    pairs: dict[int, str] = {}
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise Refused("bad_request")
        token = _whole(pair[0], 0, (1 << 31) - 1)
        if token in pairs:
            raise Refused("bad_request")
        pairs[token] = _text(pair[1])
    return pairs


class _Engine:
    """The engine's library in this process, and at most one model."""

    def __init__(self, listed: object) -> None:
        import ctypes
        import re

        place = _measured_engine(listed)
        self.ct: Any = ctypes
        self.version = place.version
        self._listed = place.paths
        self.spoiled = False
        self._watching = True
        self._layers_form: Any = None
        self._layers: tuple[int, int] | None = None
        self._by_device: dict[str, int] = {}
        self._no_memory = False
        self._limit_megabytes: float | None = None
        self._device_line = re.compile(_DEVICE_LINE)
        self._limit_line = re.compile(_LIMIT_LINE)
        self.model: Any = None
        self.context: Any = None
        self.vocab: Any = None
        self.batch: Any = None
        self.tokens = 0
        self.room = 0
        self.batch_room = 0
        self.end_token = -1
        self.marker_ids: dict[str, int] = {}
        self.marker_texts: dict[int, str] = {}
        self.C: Any = _run_sources(place)
        # The engine would print its lines to standard error. They go to this
        # function instead, which reads a few numbers out of them and keeps none.
        self._callback = self.C.llama_log_callback(self._on_line)
        self.C.llama_log_set(self._callback, None)
        self.C.llama_backend_init()

    def _on_line(self, level: int, text: bytes | None, user: object) -> None:
        if not self._watching or not text:
            return
        # An exception must not leave a function the engine calls.
        with contextlib.suppress(Exception):
            line = text.decode("utf-8", "replace")
            if self._layers_form is not None:
                match = self._layers_form.search(line)
                if match is not None:
                    self._layers = (int(match.group(1)), int(match.group(2)))
            match = self._device_line.search(line)
            if match is not None:
                device = match.group(1).strip()
                self._by_device[device] = self._by_device.get(device, 0) + 1
            match = self._limit_line.search(line)
            if match is not None:
                self._limit_megabytes = float(match.group(1))
            lowered = line.lower()
            if "failed to allocate" in lowered or "out of memory" in lowered:
                self._no_memory = True

    def libraries(self) -> list[str] | str:
        mapped = _mapped_files()
        return NOT_KNOWN if mapped is None else engine_libraries(mapped, self._listed)

    def check_libraries(self) -> None:
        """Every library of the engine that is loaded must be a listed file.

        Once one is not, code that nobody measured has run in this process, and
        it does nothing more with the engine.
        """
        found = self.libraries()
        if isinstance(found, list) and not set(found) <= self._listed:
            self.spoiled = True
        if self.spoiled:
            raise Refused("engine_not_measured")

    # -- what the engine says about itself

    def info(self, file_limit: bool) -> dict[str, Any]:
        heavy = (_PACKAGE, "jinja2", "diskcache", "numpy")
        return {
            "ok": True,
            "version": self.version,
            "gpu_build": bool(self.C.llama_supports_gpu_offload()),
            "platform": [sys.platform, os.uname().machine],
            "python": sys.version.split()[0],
            "libraries": self.libraries(),
            "modules": sorted(name for name in sys.modules if name.split(".")[0] in heavy),
            "file_limit": file_limit,
        }

    def _gpu_limit(self) -> int | str:
        """The most memory a GPU device of the engine reports, in bytes."""
        ct = self.ct
        best = 0
        try:
            # Asked of the library the binding loaded, so that no second copy of it is.
            library = self.C._lib
            count = library.ggml_backend_dev_count
            count.restype = ct.c_size_t
            count.argtypes = []
            get = library.ggml_backend_dev_get
            get.restype = ct.c_void_p
            get.argtypes = [ct.c_size_t]
            kind = library.ggml_backend_dev_type
            kind.restype = ct.c_int
            kind.argtypes = [ct.c_void_p]
            memory = library.ggml_backend_dev_memory
            memory.restype = None
            memory.argtypes = [ct.c_void_p, ct.POINTER(ct.c_size_t), ct.POINTER(ct.c_size_t)]
            for index in range(int(count())):
                device = get(index)
                if int(kind(device)) in _GPU_DEVICE_KINDS:
                    free, total = ct.c_size_t(0), ct.c_size_t(0)
                    memory(device, ct.byref(free), ct.byref(total))
                    best = max(best, int(total.value))
        except (AttributeError, OSError, TypeError, ValueError):
            best = 0
        if not best and self._limit_megabytes is not None:
            best = int(self._limit_megabytes * 1024 * 1024)
        return best if best else NOT_KNOWN

    # -- loading

    def load(self, request: Mapping[str, Any]) -> dict[str, Any]:
        if self.model is not None or request.get("role", "reader") != "reader":
            raise Refused("bad_request")
        path = _text(request.get("path"))
        size = _whole(request.get("bytes"), 1, 1 << 50)
        digest = _text(request.get("sha256")).lower()
        asked = _whole(request.get("context"), 1, _MAX_CONTEXT)
        markers = _pairs(request.get("markers"))
        ordinary = _pairs(request.get("text", []))
        vocab_only = _flag(request.get("vocab_only", False))
        threads = min(os.cpu_count() or 4, _MAX_THREADS)
        if request.get("threads") is not None:
            threads = _whole(request.get("threads"), 1, 256)
        form = request.get("engine_line")
        if set(markers) & set(ordinary):
            raise Refused("bad_request")
        if len(set(markers.values())) != len(markers):
            raise Refused("bad_file")  # a marker's name must be exactly one token of the file
        self._layers_form = None if form is None else _layers_pattern(_text(form))
        self._no_memory = False
        self._watching = True
        try:
            return self._load(path, size, digest, asked, markers, ordinary, vocab_only, threads)
        except BaseException:
            self._free()
            raise
        finally:
            self._watching = False

    def _load(
        self,
        path: str,
        size: int,
        digest: str,
        asked: int,
        markers: dict[int, str],
        ordinary: dict[int, str],
        vocab_only: bool,
        threads: int,
    ) -> dict[str, Any]:
        import stat

        C = self.C
        started = time.perf_counter()
        try:
            # Not blocking, so that a pipe someone left under this name cannot hold the child.
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except (OSError, ValueError):
            raise Refused("bad_file") from None
        try:
            status = os.fstat(fd)
            if not stat.S_ISREG(status.st_mode) or status.st_size != size:
                raise Refused("bad_file")
            if _file_digest(fd) != (digest, size):
                raise Refused("bad_file")
            hash_seconds = time.perf_counter() - started
            started = time.perf_counter()
            self.model, through = self._open_model(fd, path, vocab_only)
        finally:
            os.close(fd)
        self.vocab = C.llama_model_get_vocab(self.model)
        self.tokens = int(C.llama_vocab_n_tokens(self.vocab))
        self._name_tokens(markers, ordinary)
        if not vocab_only:
            self._open_context(asked, threads)
        load_seconds = time.perf_counter() - started
        self.check_libraries()
        return {
            "ok": True,
            "gpu_layers": list(self._layers) if self._layers is not None else NOT_KNOWN,
            "layers_by_device": dict(self._by_device),
            "gpu_limit": self._gpu_limit(),
            "hash_seconds": round(hash_seconds, 4),
            "load_seconds": round(load_seconds, 4),
            "model_bytes": int(C.llama_model_size(self.model)),
            "layers": int(C.llama_model_n_layer(self.model)),
            "tokens": self.tokens,
            "context": self.room,
            "markers": [[token, text] for token, text in sorted(self.marker_texts.items())],
            "end_token": self.end_token,
            "through": through,
        }

    def _open_model(self, fd: int, path: str, vocab_only: bool) -> tuple[Any, str]:
        """Hand the engine the file that was hashed: the open file itself where it takes one.

        Else the descriptor under the name the system gives it, else the path.
        The second value says which of the three it was.
        """
        C = self.C
        settings = C.llama_model_default_params()
        settings.n_gpu_layers = -1  # every layer, where the build can use a GPU
        settings.load_mode = C.LLAMA_LOAD_MODE_MMAP
        settings.vocab_only = vocab_only
        for through in ("descriptor", "dev_fd", "path"):
            os.lseek(fd, 0, os.SEEK_SET)
            # What the engine's lines said of a try that failed is not said of the next.
            self._layers = None
            self._by_device = {}
            model = None
            if through == "descriptor":
                model = self._from_open_file(fd, settings)
            elif through == "dev_fd":
                name = f"/dev/fd/{fd}"
                if os.path.exists(name):
                    model = C.llama_model_load_from_file(name.encode("ascii"), settings)
            else:
                model = C.llama_model_load_from_file(os.fsencode(path), settings)
            if model:
                return model, through
            if self._no_memory:
                break
        raise Refused("out_of_memory" if self._no_memory else "load_failed")

    def _from_open_file(self, fd: int, settings: Any) -> Any:
        ct = self.ct
        loader = getattr(self.C, "llama_model_load_from_file_ptr", None)
        if loader is None:
            return None
        libc = ct.CDLL(None, use_errno=True)
        libc.fdopen.restype = ct.c_void_p
        libc.fdopen.argtypes = [ct.c_int, ct.c_char_p]
        libc.fclose.restype = ct.c_int
        libc.fclose.argtypes = [ct.c_void_p]
        second = os.dup(fd)
        stream = libc.fdopen(second, b"rb")
        if not stream:
            os.close(second)
            return None
        try:
            return loader(ct.c_void_p(stream), settings)
        finally:
            libc.fclose(ct.c_void_p(stream))  # the engine leaves it open

    def _name_tokens(self, markers: dict[int, str], ordinary: dict[int, str]) -> None:
        """Hold the file's own vocabulary against the row: every token that is not plain text.

        The row names each control, user-defined and unknown token of the file
        as a marker or as text, by id and text; a token it does not name, or a
        name the file lacks, ends the load.
        """
        C = self.C
        odd = (
            C.LLAMA_TOKEN_ATTR_CONTROL
            | C.LLAMA_TOKEN_ATTR_USER_DEFINED
            | C.LLAMA_TOKEN_ATTR_UNKNOWN
        )
        kind, text = C.llama_vocab_get_attr, C.llama_vocab_get_text
        vocab = self.vocab
        found = {
            token: (text(vocab, token) or b"").decode("utf-8", "replace")
            for token in range(self.tokens)
            if kind(vocab, token) & odd
        }
        if found != {**markers, **ordinary}:
            raise Refused("bad_file")
        self.marker_texts = dict(markers)
        self.marker_ids = {text: token for token, text in markers.items()}
        self.end_token = int(C.llama_vocab_eos(vocab))

    def _open_context(self, asked: int, threads: int) -> None:
        C = self.C
        settings = C.llama_context_default_params()
        settings.n_ctx = asked
        settings.n_batch = 512
        settings.n_ubatch = 512
        settings.n_threads = threads
        settings.n_threads_batch = threads
        # Every score on file was made with it off; the engine's own default moves them.
        settings.flash_attn_type = C.LLAMA_FLASH_ATTN_TYPE_DISABLED
        settings.no_perf = True
        self.context = C.llama_init_from_model(self.model, settings)
        if not self.context:
            self.context = None
            raise Refused("out_of_memory" if self._no_memory else "load_failed")
        # The engine rounds a context up and takes a batch no larger than the
        # context that was asked. It ends the process when it is handed more
        # than its batch, so both bounds are read back and kept here.
        self.room = min(asked, int(C.llama_n_ctx(self.context)))
        self.batch_room = int(C.llama_n_batch(self.context))
        if self.room < 1 or self.batch_room < 1:
            raise Refused("load_failed")
        self.batch = C.llama_batch_init(self.batch_room, 0, 1)

    def _free(self) -> None:
        C = self.C
        with contextlib.suppress(Exception):
            if self.batch is not None:
                C.llama_batch_free(self.batch)
            if self.context is not None:
                C.llama_free(self.context)
            if self.model is not None:
                C.llama_model_free(self.model)
        self.batch = self.context = self.model = self.vocab = None
        self.marker_ids = {}
        self.marker_texts = {}
        self.tokens = self.room = self.batch_room = 0

    def close(self) -> None:
        """Free the model and give the engine's lines back to the engine.

        After this the engine no longer calls into Python, which is about to end.
        """
        self._watching = False
        self._free()
        with contextlib.suppress(Exception):
            self.C.llama_log_set(self.C.llama_log_callback(0), None)

    # -- pieces, tokens, text

    def _ids_of(self, text: str) -> list[int]:
        C = self.C
        try:
            data = text.encode("utf-8")
        except UnicodeEncodeError:
            raise Refused("bad_request") from None
        room = len(data) + 16
        for _ in range(2):
            ids = (C.llama_token * room)()
            # No start token is added, and special tokens are not looked for.
            count = int(C.llama_tokenize(self.vocab, data, len(data), ids, room, False, False))
            if count >= 0:
                return list(ids[:count])
            room = -count + 16
            if room > 16 * len(data) + 64:
                break
        raise Refused("internal")

    def ids_of(self, pieces: object) -> tuple[list[int], bool]:
        if self.vocab is None:
            raise Refused("bad_request")
        return pieces_to_ids(pieces, self.marker_ids, self.marker_texts, self._ids_of)

    def text_of(self, ids: Sequence[int]) -> str:
        """The text of token ids by the engine's own tokenizer, special tokens not shown."""
        if not ids:
            return ""
        C = self.C
        tokens = (C.llama_token * len(ids))(*ids)
        room = 16 * len(ids) + 64
        for _ in range(2):
            text = self.ct.create_string_buffer(room)
            used = int(C.llama_detokenize(self.vocab, tokens, len(ids), text, room, False, False))
            if used >= 0:
                return bytes(text.raw[:used]).decode("utf-8", "replace")
            room = -used + 16
        raise Refused("internal")

    # -- answering

    def _read(self, ids: Sequence[int], past: int) -> None:
        C, batch = self.C, self.batch
        for start in range(0, len(ids), self.batch_room):
            part = ids[start : start + self.batch_room]
            batch.n_tokens = len(part)
            for place, token in enumerate(part):
                batch.token[place] = token
                batch.pos[place] = past + start + place
                batch.n_seq_id[place] = 1
                batch.seq_id[place][0] = 0
                batch.logits[place] = 0
            batch.logits[len(part) - 1] = 1
            if int(C.llama_decode(self.context, batch)) != 0:
                raise Refused("internal")

    def _forget(self) -> None:
        self.C.llama_memory_clear(self.C.llama_get_memory(self.context), True)

    def answer(self, request: Mapping[str, Any]) -> dict[str, Any]:
        import math

        C = self.C
        if self.context is None:
            raise Refused("bad_request")
        limit = _whole(request.get("max_new_tokens"), 1, _MAX_CONTEXT)
        penalty = request.get("repeat_penalty", 1.0)
        if isinstance(penalty, bool) or not isinstance(penalty, (int, float)):
            raise Refused("bad_request")
        penalty = float(penalty)
        if not math.isfinite(penalty) or penalty <= 0:
            raise Refused("bad_request")
        names = request.get("ends")
        if not isinstance(names, (list, tuple)) or not all(
            isinstance(name, str) and name in self.marker_ids for name in names
        ):
            raise Refused("bad_request")
        ends = {self.marker_ids[name] for name in names} | {self.end_token}
        ids, marker_in_text = self.ids_of(request.get("pieces"))
        # The engine answers a broken bound by ending the process, so they are kept here.
        if not ids or len(ids) + limit > self.room:
            raise Refused("bad_request")
        size = 4 * self.tokens
        seen = set(ids)
        written: list[int] = []
        ended = False
        # What the engine remembers of the last prompt is dropped before and after:
        # a question starts from nothing and leaves nothing behind.
        self._forget()
        try:
            started = time.perf_counter()
            self._read(ids, 0)
            read_seconds = time.perf_counter() - started
            while len(written) < limit:
                scores = C.llama_get_logits_ith(self.context, -1)
                if not scores:
                    raise Refused("internal")
                token = pick_token(self.ct.string_at(scores, size), seen, penalty)
                if token in ends:
                    ended = True
                    break
                written.append(token)
                seen.add(token)
                if len(written) < limit:
                    self._read([token], len(ids) + len(written) - 1)
            seconds = time.perf_counter() - started
        finally:
            self._forget()
        return {
            "ok": True,
            "text": self.text_of(written),
            "tokens_read": len(ids),
            "tokens_written": len(written),
            "cut": not ended,
            "seconds": round(seconds, 4),
            "read_seconds": round(read_seconds, 4),
            "write_seconds": round(seconds - read_seconds, 4),
            "marker_in_text": marker_in_text,
            "markers_written": [
                self.marker_texts[token]
                for token in sorted(set(written))
                if token in self.marker_texts
            ],
        }


# ---------------------------------------------------------------------------
# The process
# ---------------------------------------------------------------------------


def _limit_self(file_limit: bool) -> int:
    """Limit this process before anything of the engine runs. Best effort, each by itself.

    Returns the descriptor the protocol writes to: a duplicate of standard
    output, which itself is pointed at the null device.
    """
    out = os.dup(1)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.close(null)
    try:
        import resource
    except ImportError:  # not a POSIX system
        return out
    with contextlib.suppress(OSError, ValueError):
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform.startswith("linux"):
        with contextlib.suppress(Exception):
            import ctypes

            ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
    if file_limit:
        # Pipes are not files: a reply can still be written.
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    return out


def _file_limit_is_set() -> bool:
    try:
        import resource

        return resource.getrlimit(resource.RLIMIT_FSIZE)[0] == 0
    except (ImportError, OSError, ValueError):
        return False


def _footprint() -> int | str:
    """What macOS counts against this process's memory limit, in bytes."""
    if sys.platform != "darwin":
        return NOT_KNOWN
    import ctypes

    try:
        system = ctypes.CDLL(None, use_errno=True)
        usage = (ctypes.c_uint64 * 64)()
        ask = system.proc_pid_rusage
        ask.restype = ctypes.c_int
        ask.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        if ask(os.getpid(), 0, ctypes.byref(usage)) != 0:
            return NOT_KNOWN
        # rusage_info_v0: a 16-byte id, then 64-bit fields; the eighth is ri_phys_footprint.
        return int(usage[9]) or NOT_KNOWN
    except (AttributeError, OSError, TypeError, ValueError):
        return NOT_KNOWN


def _memory() -> dict[str, Any]:
    peak: int | str = NOT_KNOWN
    with contextlib.suppress(ImportError, OSError, ValueError):
        import resource

        # Linux counts kilobytes here and macOS bytes.
        most = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        peak = most if sys.platform == "darwin" else most * 1024
    return {"ok": True, "peak_resident_bytes": peak, "footprint_bytes": _footprint()}


def _check() -> int:
    """Answer ``--check``: is the engine installed, which version, are its files the listed ones."""
    listed: object = None
    asked = False
    with contextlib.suppress(OSError, FrameError):
        if not os.isatty(0):
            request = read_frame(0)
            if request is not None:
                asked = True
                listed = request.get("engine")
    folder, version = _find_engine()
    files = "not asked"
    if folder is not None and asked:
        try:
            _measured_engine(listed)
            files = "listed"
        except Refused:
            files = "not listed"
    report = {"ok": True, "installed": folder is not None, "version": version, "files": files}
    with contextlib.suppress(OSError, FrameError):
        write_frame(1, report)
    if folder is None:
        return 1
    return 3 if files == "not listed" else 0


def _serve(out: int) -> int:
    engine: _Engine | None = None
    try:
        while True:
            try:
                request = read_frame(0)
            except FrameError as error:
                write_frame(out, {"ok": False, "code": "bad_request"})
                if error.lost:
                    return 2
                continue
            if request is None:
                return 0
            op = request.get("op")
            if op == "bye":
                write_frame(out, {"ok": True})
                return 0
            try:
                if op == "mem":
                    reply = _memory()
                elif op in ("info", "load"):
                    if engine is None:
                        engine = _Engine(request.get("engine"))
                    engine.check_libraries()
                    if op == "info":
                        reply = engine.info(_file_limit_is_set())
                    else:
                        reply = engine.load(request)
                elif op in ("tokens", "answer"):
                    if engine is not None and engine.spoiled:
                        raise Refused("engine_not_measured")
                    if engine is None or engine.vocab is None:
                        raise Refused("bad_request")
                    if op == "answer":
                        reply = engine.answer(request)
                    else:
                        ids, marker_in_text = engine.ids_of(request.get("pieces"))
                        reply = {"ok": True, "ids": ids, "marker_in_text": marker_in_text}
                        if _flag(request.get("back", False)):
                            reply["text"] = engine.text_of(ids)
                else:
                    raise Refused("bad_request")
            except Refused as refused:
                reply = {"ok": False, "code": refused.code}
            except MemoryError:
                reply = {"ok": False, "code": "out_of_memory"}
            except Exception:  # whatever it was, its text stays here
                reply = {"ok": False, "code": "internal"}
            try:
                write_frame(out, reply)
            except FrameError:
                write_frame(out, {"ok": False, "code": "internal"})
            del request, reply
    except OSError:  # the parent is gone
        return 0
    finally:
        if engine is not None:
            engine.close()


def package_folders() -> list[str]:
    """The folders of this Python's installed packages, found without the ``site`` module.

    The child is started with ``-S``: the ``site`` module would run every
    ``import`` line of every ``.pth`` file in those folders before the child's
    first line, and so code that a package brought with it, hashed by no one.
    These are the folders :func:`wdva.gate.enginesetup.package_folders` names
    in the app: the environment's own (where ``pyvenv.cfg`` lies beside or
    above this Python) and, where that file lets it or there is none, the
    installation's. A folder that only a ``.pth`` file adds is not among them.
    """
    import site

    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    prefixes = [sys.prefix]
    beside, above = (
        os.path.join(exe_dir, "pyvenv.cfg"),
        os.path.join(os.path.dirname(exe_dir), "pyvenv.cfg"),
    )
    for conf in (beside, above):
        if not os.path.isfile(conf):
            continue
        with_system = True
        with contextlib.suppress(OSError, UnicodeDecodeError), open(conf, encoding="utf-8") as f:
            for line in f:
                key, equals, value = line.partition("=")
                if equals and key.strip().lower() == "include-system-site-packages":
                    with_system = value.strip().lower() == "true"
        environment = os.path.dirname(exe_dir)
        prefixes = [environment, sys.prefix] if with_system else [environment]
        # As the site module's own venv() does, without its next step, which
        # runs the .pth files: the environment is this Python's prefix.
        sys.prefix = sys.exec_prefix = environment
        break
    getsitepackages = getattr(site, "getsitepackages", None)
    return list(getsitepackages(prefixes)) if getsitepackages is not None else []


def _add_package_folders() -> None:
    """Put :func:`package_folders` on the import path, after the standard library's."""
    for folder in package_folders():
        if folder not in sys.path and os.path.isdir(folder):
            sys.path.append(folder)


def main(argv: list[str] | None = None) -> int:
    """The child process. See the module's documentation for what it speaks."""
    arguments = sys.argv[1:] if argv is None else argv
    if arguments not in ([], [_NO_FILE_LIMIT_FLAG], [_CHECK_FLAG]):
        return 2
    sys.dont_write_bytecode = True
    _add_package_folders()
    # The engine starts a debugger on itself when one of its assertions fails.
    os.environ["GGML_NO_BACKTRACE"] = "1"
    if arguments == [_CHECK_FLAG]:
        return _check()
    try:
        out = _limit_self(not arguments)
    except OSError:
        return 2
    return _serve(out)


if __name__ == "__main__":
    raise SystemExit(main())
