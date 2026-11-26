# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Where a store lives, and the paths inside it that are not sealed files.

A store is one directory. Everything in it is a sealed file except ``run/``,
which holds the lock file of the process that has the store open, while the
store is unlocked the socket that agent applications are served through, and a
small file in which the app keeps on which page its interface opens, whether
the first steps are done, and the language of the page.

Model files are no part of a store. They lie in a folder of their own beside
the default store (:func:`models_dir`), because they are public files, the
same for every vault, and nothing in a store's directory may lie there in
plain.

Nothing here creates, reads or changes a file.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from wdva.gate import brand
from wdva.gate.errors import GateError

__all__ = [
    "EARLIER_STORE_DIR_NAMES",
    "ENV_STORE",
    "MODELS_DIR_NAME",
    "SOCKET_PATH_LIMIT",
    "STORE_DIR_NAME",
    "SYNCED_FOLDER_NAMES",
    "check_socket_path",
    "default_store",
    "interface_path",
    "lock_path",
    "looks_synced",
    "models_dir",
    "resolve_store",
    "run_dir",
    "socket_path",
    "synced_folder_component",
]

ENV_STORE = "WDVA_GATE_STORE"
"""The environment variable that names the store when no ``--store`` is given."""

STORE_DIR_NAME = brand.SLUG
"""The name of the per-user store directory."""

EARLIER_STORE_DIR_NAMES = ("wdva-gate",)
"""Names the per-user store directory had in earlier previews. A store that lies under one
of them is used as long as none exists under :data:`STORE_DIR_NAME`, so that a new name for
the product does not hide a vault somebody already has."""

MODELS_DIR_NAME = f"{brand.SLUG}-models"
"""The name of the per-user folder of model files. Never a store's name, also not when
the two are compared without regard to case: a Mac's file system does not tell
``Name/models`` from ``name/models``, so the folder is no ``models`` inside a folder
that is spelled like the store."""

SOCKET_PATH_LIMIT = 100
"""The longest socket path, in bytes, that every supported system accepts."""

SYNCED_FOLDER_NAMES = (
    "Dropbox",
    "OneDrive",
    "Google Drive",
    "iCloud Drive",
    "Mobile Documents",
    "CloudStorage",
)
"""Directory names that file-synchronising services use. Compared without regard to case."""

_SYNCED = frozenset(name.casefold() for name in SYNCED_FOLDER_NAMES)


def _absolute(path: str | os.PathLike[str]) -> Path:
    """``path`` with ``~`` expanded, made absolute. Symbolic links are left as they are."""
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def _data_home() -> Path:
    """The folder a user's application data lies in: where the default store is, and the models."""
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support"
    data_home = os.environ.get("XDG_DATA_HOME", "")
    if data_home and os.path.isabs(data_home):
        return Path(data_home)
    return home / ".local" / "share"


def default_store() -> Path:
    """The per-user store directory.

    A directory named :data:`STORE_DIR_NAME`: on macOS in
    ``~/Library/Application Support``, elsewhere in ``$XDG_DATA_HOME`` when that
    variable holds an absolute path, and in ``~/.local/share`` otherwise.

    While no such directory exists and one with a name from
    :data:`EARLIER_STORE_DIR_NAMES` does, in the same place, that one is the store.
    """
    parent = _data_home()
    current = parent / STORE_DIR_NAME
    if not current.exists():
        for name in EARLIER_STORE_DIR_NAMES:
            if name != STORE_DIR_NAME and (parent / name).is_dir():
                return parent / name
    return current


def models_dir() -> Path:
    """The per-user folder of model files: public files, the same for every vault.

    A directory named :data:`MODELS_DIR_NAME` in the folder the default store
    lies in. It is the same whichever store is open: neither ``--store`` nor
    ``WDVA_GATE_STORE`` moves it, and it has no earlier name. It lies in no
    store and holds none.
    """
    return _data_home() / MODELS_DIR_NAME


def resolve_store(arg: str | os.PathLike[str] | None = None) -> Path:
    """The store directory to use, as an absolute path.

    ``arg`` when one is given, else the environment variable
    ``WDVA_GATE_STORE``, else :func:`default_store`. An empty argument and an
    empty variable count as not given. The directory need not exist.
    """
    if arg is not None and os.fspath(arg):
        return _absolute(arg)
    from_environment = os.environ.get(ENV_STORE, "")
    if from_environment:
        return _absolute(from_environment)
    return _absolute(default_store())


def run_dir(store: str | os.PathLike[str]) -> Path:
    """``<store>/run``: the only directory of a store whose files are not sealed."""
    return Path(store) / "run"


def lock_path(store: str | os.PathLike[str]) -> Path:
    """``<store>/run/lock``: the file whose OS lock says that the store is open for writing."""
    return run_dir(store) / "lock"


def socket_path(store: str | os.PathLike[str]) -> Path:
    """``<store>/run/gate.sock``: where an unlocked store is reached by agent applications."""
    return run_dir(store) / "gate.sock"


def interface_path(store: str | os.PathLike[str]) -> Path:
    """``<store>/run/interface.json``: on which page the interface opens, and its language.

    Not sealed, and written by the app alone: it holds two or three words
    about the interface and nothing from the vault.
    """
    return run_dir(store) / "interface.json"


def check_socket_path(store: str | os.PathLike[str]) -> Path:
    """The absolute socket path of ``store``, if a local socket can have that path.

    Operating systems cap the length of a socket path at about 104 bytes. A
    longer one raises :class:`~wdva.gate.errors.GateError` before anything is
    unlocked, with the number of bytes it has.
    """
    path = _absolute(socket_path(store))
    size = len(os.fsencode(path))
    if size > SOCKET_PATH_LIMIT:
        raise GateError(
            f"the store path is too long for a local socket ({size} bytes, "
            f"limit {SOCKET_PATH_LIMIT}); choose a shorter --store"
        )
    return path


def synced_folder_component(path: str | os.PathLike[str]) -> str | None:
    """The part of ``path`` that names a synchronised folder, or ``None``.

    A store inside Dropbox, OneDrive, Google Drive or iCloud Drive is copied to
    a provider and to other devices, sealed files and their sizes included. The
    check looks at the names in the path as written and in the path with
    symbolic links followed. It knows the names in :data:`SYNCED_FOLDER_NAMES`
    and nothing else: a synchronised folder under another name is not noticed.
    """
    written = _absolute(path)
    for candidate in (written, Path(os.path.realpath(written))):
        for part in candidate.parts:
            if part.casefold() in _SYNCED:
                return part
    return None


def looks_synced(path: str | os.PathLike[str]) -> bool:
    """Whether ``path`` lies in a folder that a file-synchronising service uses, by its name."""
    return synced_folder_component(path) is not None
