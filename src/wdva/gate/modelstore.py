# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The folder of model files: what lies in it, and whether a row's file is there.

Layout::

    <models folder>/                 mode 0700, owned by the user (paths.models_dir())
      <name>.gguf                    a model file of the list, complete
      <name>.gguf.part               the same file while it arrives
      <name>.gguf.json               a note: which row, how many bytes, which hash, since when
      check.json                     what the check found on this computer

None of it is sealed and none of it is the owner's: a model file is a public
file, the same for every vault. The folder lies outside every vault's folder,
and a folder that holds a vault, or lies directly in one, is refused.

Whether a row's file is there is decided each time somebody asks, by
:func:`state`: by the name, the size, the owner, the mode and by its being a
plain file and no link. That does not read the file. :func:`verify` reads all
of it and compares its SHA-256 with the row's. Neither is what protects a load:
the process that runs the model hashes the file through the descriptor it then
loads from, at every start. The note beside a file is a convenience and decides
nothing.

A model file is never parsed here, a link is never followed where a file of
the folder is read, and nothing is fetched: a file gets here by the download of
the setup command or by :func:`adopt`, which copies one the owner names.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import stat
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

from wdva._util import atomic_write, strict_json_loads
from wdva.gate import paths
from wdva.gate.errors import GateError
from wdva.gate.readers import Row

__all__ = [
    "ARRIVING",
    "CHECK_NAME",
    "HOWS",
    "MISSING",
    "NOTE_FORMAT",
    "NOTE_SUFFIX",
    "PART_SUFFIX",
    "PRESENT",
    "REASONS",
    "STATES",
    "WRONG",
    "ModelStoreError",
    "Progress",
    "adopt",
    "check_dir",
    "check_json_path",
    "ensure_dir",
    "file_path",
    "leave_note",
    "note_path",
    "part_path",
    "read_note",
    "state",
    "verify",
    "write_note",
]

MISSING = "missing"
"""Neither the file nor its part is there."""
ARRIVING = "arriving"
"""Only the part is there."""
WRONG = "wrong"
"""Something has the file's name that cannot be the row's file, or its folder is not private."""
PRESENT = "present"
"""A plain file of the row's size, in a private folder. Its bytes were not read."""
STATES = (MISSING, ARRIVING, WRONG, PRESENT)

PART_SUFFIX = ".part"
"""What a model file's name ends with while it arrives. The download uses the same."""
NOTE_SUFFIX = ".json"
CHECK_NAME = "check.json"

NOTE_FORMAT = 1
HOWS = ("download", "file")
"""How a file got here: fetched by the setup command, or copied from a file the owner named."""

REASONS = (
    "no_folder",  # there is no folder of model files
    "not_private",  # it is no directory, belongs to another user or is open to others
    "in_a_vault",  # it holds a vault or lies directly in one
    "no_source",  # the file the owner named cannot be read as a plain file
    "not_the_file",  # its size or its SHA-256 is not the row's; nothing was kept
    "disk_full",  # not enough free disk for the copy; ``need`` says how many bytes
    "busy",  # another program is writing this file's part
    "not_written",  # the copy could not be written or given its name
)

Progress = Callable[[int, int], None]
"""Called with the bytes that were read so far and the size of the whole file."""

_BLOCK = 1 << 20
_MAX_NOTE_BYTES = 4096
_NOTE_KEYS = ("format", "row", "bytes", "sha256", "fetched", "how")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.gguf")
# The file every vault's folder holds (store.KEYSLOT_NAME; a test holds the two equal).
# This module knows a vault's folder by that name and takes nothing else from the store.
_KEYSLOT_NAME = "keyslot.wdva"


class ModelStoreError(GateError):
    """The folder of model files cannot be used, or a file was not taken into it.

    ``reason`` is one of :data:`REASONS`. ``need`` is the number of bytes that
    are needed when the reason is ``"disk_full"``, and 0 otherwise.
    """

    def __init__(self, message: str, *, reason: str, need: int = 0) -> None:
        super().__init__(message)
        self.reason = reason
        self.need = need


def _flag(name: str) -> int:
    return int(getattr(os, name, 0))


# Never waiting on a pipe that was put in a file's place, never becoming its terminal.
_QUIET = _flag("O_NONBLOCK") | _flag("O_NOCTTY") | _flag("O_CLOEXEC")
# For a file of the folder: never through a link.
_HELD = _flag("O_NOFOLLOW") | _QUIET


def _not_the_file(source: Path) -> ModelStoreError:
    return ModelStoreError(f"{source} is not the file that was measured", reason="not_the_file")


def _disk_full(folder: Path, need: int) -> ModelStoreError:
    return ModelStoreError(
        f"not enough free disk in {folder}: {need} bytes are needed", reason="disk_full", need=need
    )


# ---------------------------------------------------------------------------
# The folder
# ---------------------------------------------------------------------------


def _folder_fault(path: Path) -> ModelStoreError | None:
    """Why ``path`` cannot be the folder of model files, or ``None``."""
    try:
        status = os.stat(path)
    except FileNotFoundError:
        return ModelStoreError(f"there is no folder of model files at {path}", reason="no_folder")
    except OSError as exc:
        return ModelStoreError(
            f"{path} cannot be looked at: {exc.strerror or exc}", reason="not_private"
        )
    if not stat.S_ISDIR(status.st_mode):
        return ModelStoreError(f"{path} is not a directory", reason="not_private")
    if os.name == "posix":
        if status.st_uid != os.geteuid():
            return ModelStoreError(
                f"{path} belongs to another user; the folder of model files must be owned by "
                "the user who uses it",
                reason="not_private",
            )
        mode = stat.S_IMODE(status.st_mode)
        if mode & 0o077:
            return ModelStoreError(
                f"{path} can be accessed by other users (mode {mode:04o}); run: chmod 700 {path}",
                reason="not_private",
            )
    for folder in (path, path.parent):
        if os.path.lexists(folder / _KEYSLOT_NAME):
            return ModelStoreError(
                f"{folder} holds a vault; model files are kept outside every vault's folder",
                reason="in_a_vault",
            )
    return None


def check_dir() -> Path:
    """The folder of model files, if it can be used as one.

    It must exist, be a directory that belongs to the user and gives no access
    to the group or to others (mode 0700), and neither it nor the folder it
    lies in may hold a vault. Anything else raises :class:`ModelStoreError`
    with the reason ``"no_folder"``, ``"not_private"`` or ``"in_a_vault"``;
    the message names the command that fixes the mode. On systems without
    these permission bits the owner and the mode are not looked at.
    """
    path = paths.models_dir()
    fault = _folder_fault(path)
    if fault is not None:
        raise fault
    return path


def ensure_dir() -> Path:
    """The folder of model files, made with mode 0700 when it is not there. See :func:`check_dir`.

    A folder that is already there is not changed: one that is open to others
    is refused, not closed.
    """
    path = paths.models_dir()
    if not os.path.lexists(path):
        try:
            os.makedirs(path, mode=0o700)
        except FileExistsError:  # made by another program since this one looked
            pass
        except OSError as exc:
            raise ModelStoreError(
                f"the folder of model files could not be made at {path}: {exc.strerror or exc}",
                reason="no_folder",
            ) from None
    return check_dir()


def _flush_directory(directory: Path) -> None:
    """Ask for a directory's entries to be written to disk. Best effort, never an error."""
    if os.name != "posix":
        return
    with contextlib.suppress(OSError):
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


# ---------------------------------------------------------------------------
# The paths of a row
# ---------------------------------------------------------------------------


def file_path(row: Row) -> Path:
    """Where the row's model file lies when it is complete: ``<models folder>/<file name>``.

    A name that could leave the folder or be taken for one of the folder's
    other files raises :class:`ValueError`; the list allows no such name.
    """
    name = row.file.name
    if _FILE_NAME.fullmatch(name) is None:
        raise ValueError(f"not the name of a model file: {name!r}")
    return paths.models_dir() / name


def part_path(row: Row) -> Path:
    """Where the row's file lies while it arrives: the file's name and ``.part``."""
    path = file_path(row)
    return path.with_name(path.name + PART_SUFFIX)


def note_path(row: Row) -> Path:
    """Where the note about the row's file lies: the file's name and ``.json``."""
    path = file_path(row)
    return path.with_name(path.name + NOTE_SUFFIX)


def check_json_path() -> Path:
    """``<models folder>/check.json``: what the check found on this computer."""
    return paths.models_dir() / CHECK_NAME


# ---------------------------------------------------------------------------
# Whether the file is there
# ---------------------------------------------------------------------------


def _can_be(status: os.stat_result, row: Row) -> bool:
    """Whether what has the file's name can be the row's file, by everything but its bytes."""
    if not stat.S_ISREG(status.st_mode):  # a link, a folder, a pipe
        return False
    if os.name == "posix" and (
        status.st_uid != os.geteuid() or stat.S_IMODE(status.st_mode) & 0o022
    ):
        return False
    return status.st_size == row.file.bytes


def state(row: Row) -> str:
    """One of :data:`STATES` for the row's file, decided now and without reading the file.

    ``"missing"`` when neither the file nor its part is there, ``"arriving"``
    when only the part is. ``"wrong"`` when what has the file's name is a link
    or no plain file, belongs to another user, can be written by the group or
    by others, or has another size than the row's, and also when the folder is
    not one :func:`check_dir` accepts. ``"present"`` otherwise.

    ``"present"`` does not say that the bytes are the row's; :func:`verify`
    and the process that loads the file read them. Nothing is remembered
    between two calls, and nothing a file of the folder says about itself is
    believed. This never raises for what it finds on disk.
    """
    path = file_path(row)
    try:
        status = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ARRIVING if os.path.lexists(part_path(row)) else MISSING
    except OSError:
        return WRONG
    if not _can_be(status, row) or _folder_fault(path.parent) is not None:
        return WRONG
    return PRESENT


def _sha256_of(descriptor: int, size: int, progress: Progress | None) -> str | None:
    """The SHA-256 of what the descriptor reads to its end, or ``None`` if that is not ``size``."""
    digest = hashlib.sha256()
    done = 0
    while True:
        block = os.read(descriptor, _BLOCK)
        if not block:
            break
        done += len(block)
        if done > size:
            return None
        digest.update(block)
        if progress is not None:
            progress(done, size)
    return digest.hexdigest() if done == size else None


def verify(row: Row, progress: Progress | None = None) -> bool:
    """Whether the row's file is there and its bytes are the row's. Reads the whole file.

    ``True`` only when :func:`state` would say ``"present"`` of the file that
    was opened and its SHA-256 is the row's. The file is opened once, never
    through a link, and looked at and hashed through that one descriptor.
    ``progress(done, size)`` is called as it is read. Never raises for what it
    finds on disk: a file that is missing or cannot be read is not verified.
    """
    path = file_path(row)
    if _folder_fault(path.parent) is not None:
        return False
    try:
        descriptor = os.open(path, os.O_RDONLY | _HELD)
    except OSError:
        return False
    try:
        if not _can_be(os.fstat(descriptor), row):
            return False
        return _sha256_of(descriptor, row.file.bytes, progress) == row.file.sha256
    except OSError:
        return False
    finally:
        os.close(descriptor)


# ---------------------------------------------------------------------------
# Taking a file the owner names
# ---------------------------------------------------------------------------


def _alone(descriptor: int) -> bool:
    """Take the lock of the one process that writes a part. ``False`` when another holds it."""
    try:
        import fcntl
    except ImportError:  # no such lock on this system: the hash before the rename decides alone
        return True
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        return exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN)
    return True


def _take_part(part: Path) -> int:
    """Open the part for this process alone, making it when there is none. Its bytes are kept."""
    busy = ModelStoreError(
        f"another program is writing {part}; wait for it to finish, or stop it", reason="busy"
    )
    in_the_way = ModelStoreError(
        f"{part} is not a plain file; remove it and run the command again", reason="not_written"
    )
    try:
        descriptor = os.open(part, os.O_RDWR | os.O_CREAT | _HELD, 0o600)
    except OSError:
        raise in_the_way from None
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            raise in_the_way
        if not _alone(descriptor):
            raise busy
        # A download that held the lock until now may have given this very file its name:
        # then what was opened is the finished file, and writing into it would spoil it.
        try:
            named = os.lstat(part)
        except OSError:
            raise busy from None
        if (named.st_dev, named.st_ino) != (status.st_dev, status.st_ino):
            raise busy
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _copy(origin: int, out: int, size: int, progress: Progress | None, source: Path) -> int:
    """Copy what ``origin`` reads into ``out``; stop one block after ``size``. The bytes copied."""
    done = 0
    while done <= size:
        try:
            block = os.read(origin, _BLOCK)
        except OSError as exc:
            raise ModelStoreError(
                f"{source} could not be read to its end: {exc.strerror or exc}",
                reason="no_source",
            ) from None
        if not block:
            break
        done += len(block)
        view = memoryview(block)
        while view:
            view = view[os.write(out, view) :]
        if progress is not None:
            progress(min(done, size), size)
    return done


def adopt(row: Row, source: str | os.PathLike[str], progress: Progress | None = None) -> Path:
    """Take the file at ``source`` as the row's model file; return where it now lies.

    The file is copied, never moved and never linked: the source stays as it
    is. It is copied into the part, the part is then read again and hashed, and
    only a part whose SHA-256 is the row's gets the file's name; the note is
    written after that, and a note that cannot be written fails nothing: the
    file is there and verified, and the note decides nothing. Whatever had the
    file's name before is replaced. ``progress(done, size)`` is called while
    the bytes are copied.

    Raises :class:`ModelStoreError`:

    * ``"no_source"``: nothing at ``source`` can be read as a plain file, or it is
      this very file's own part;
    * ``"not_the_file"``: the source has another size than the row's (said
      before a byte is copied) or another SHA-256. Nothing of it is kept;
    * ``"disk_full"``: not enough free disk, said before a byte is copied when
      it can be known then; ``need`` is the number of bytes;
    * ``"busy"``: another program is writing this file's part (a download);
    * ``"not_written"``: the copy could not be written or given its name;
    * the reasons of :func:`check_dir` for the folder.

    After any failure but ``"busy"`` no part is left.
    """
    origin_path = Path(source)
    target = file_path(row)
    size = row.file.bytes
    try:
        # The owner named this file, so a link to it is followed, unlike for a file of the folder.
        origin = os.open(origin_path, os.O_RDONLY | _QUIET)
    except OSError as exc:
        raise ModelStoreError(
            f"{origin_path} cannot be read: {exc.strerror or exc}", reason="no_source"
        ) from None
    try:
        found = os.fstat(origin)
        if not stat.S_ISREG(found.st_mode):
            raise ModelStoreError(f"{origin_path} is not a file", reason="no_source")
        if found.st_size != size:
            raise _not_the_file(origin_path)
        folder = ensure_dir()
        part = part_path(row)
        out = _take_part(part)
        if os.path.samestat(found, os.fstat(out)):
            # Emptying the part before the copy would empty the very file that was named.
            os.close(out)
            raise ModelStoreError(
                f"{origin_path} is the part of a download that did not finish; run the "
                "command without a file to go on with it",
                reason="no_source",
            )
        try:
            try:
                os.ftruncate(out, 0)
                if shutil.disk_usage(folder).free < size:
                    raise _disk_full(folder, size)
                copied = _copy(origin, out, size, progress, origin_path)
                os.fsync(out)
                os.lseek(out, 0, os.SEEK_SET)
                # Hashed from the part and not on the way into it: what gets the name is
                # what was read back.
                if copied != size or _sha256_of(out, size, None) != row.file.sha256:
                    raise _not_the_file(origin_path)
                os.replace(part, target)
            except ModelStoreError:
                raise
            except OSError as exc:
                if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
                    raise _disk_full(folder, size) from None
                raise ModelStoreError(
                    f"the copy could not be written to {target}: {exc.strerror or exc}",
                    reason="not_written",
                ) from None
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(part)
            raise
        finally:
            os.close(out)
    finally:
        os.close(origin)
    leave_note(row, "file")
    _flush_directory(folder)
    return target


# ---------------------------------------------------------------------------
# The note beside a file
# ---------------------------------------------------------------------------


def write_note(row: Row, how: str, *, when: datetime | None = None) -> None:
    """Write the note beside the row's file: which row, its size and hash, since when, how.

    ``how`` is one of :data:`HOWS`. ``when`` is the moment the file was
    complete, as a time with a zone; now when it is left out. The folder must
    be one :func:`check_dir` accepts. The note is written in one step and can
    be read by its owner only. It is written for the page and decides nothing:
    nobody takes a file for the measured one because a note says so.
    """
    if how not in HOWS:
        raise ValueError(f"how must be one of {HOWS}")
    check_dir()
    moment = datetime.now(timezone.utc) if when is None else when.astimezone(timezone.utc)
    note = {
        "format": NOTE_FORMAT,
        "row": row.id,
        "bytes": row.file.bytes,
        "sha256": row.file.sha256,
        "fetched": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "how": how,
    }
    data = (json.dumps(note, indent=1) + "\n").encode("ascii")
    path = note_path(row)
    try:
        atomic_write(path, data, overwrite=True)
    except OSError as exc:
        raise ModelStoreError(
            f"the note {path} could not be written: {exc.strerror or exc}", reason="not_written"
        ) from None


def leave_note(row: Row, how: str, *, when: datetime | None = None) -> bool:
    """Write the note beside a file that was just verified, if it can be written.

    Whether it was written. A note that could not be written fails nothing:
    the file is in its place with the row's hash, and the note is a
    convenience for the page.
    """
    try:
        write_note(row, how, when=when)
    except ModelStoreError:
        return False
    return True


def read_note(row: Row) -> Mapping[str, object] | None:
    """The note beside the row's file, or ``None``.

    ``None`` when there is no note, when it is a link or no plain file, and
    when it does not have exactly the keys ``format``, ``row``, ``bytes``,
    ``sha256``, ``fetched`` and ``how`` with this row's id, size and hash. A
    note says when a file got here and how; it never says that the file is
    there or that it is the measured one.
    """
    try:
        descriptor = os.open(note_path(row), os.O_RDONLY | _HELD)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        data = b""
        while len(data) <= _MAX_NOTE_BYTES:
            block = os.read(descriptor, _MAX_NOTE_BYTES + 1 - len(data))
            if not block:
                break
            data += block
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if len(data) > _MAX_NOTE_BYTES:
        return None
    try:
        note = strict_json_loads(data)
    except ValueError:
        return None
    if not isinstance(note, dict) or set(note) != set(_NOTE_KEYS):
        return None
    expected = {
        "format": NOTE_FORMAT,
        "row": row.id,
        "bytes": row.file.bytes,
        "sha256": row.file.sha256,
    }
    for key, value in expected.items():
        if type(note[key]) is not type(value) or note[key] != value:
            return None
    fetched, how = note["fetched"], note["how"]
    if not isinstance(fetched, str) or _TIME.fullmatch(fetched) is None or how not in HOWS:
        return None
    return {key: note[key] for key in _NOTE_KEYS}
