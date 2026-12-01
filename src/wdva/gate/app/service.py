# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The app behind the interface: one vault, its lock state and everything the owner does to it.

:class:`GateService` answers every call of the interface server
(:mod:`wdva.gate.app.httpd`) for one store directory. It owns what a running
app has beyond the store itself:

* **Locked or unlocked.** Unlocking takes the store's lock, opens the store
  with the passphrase, builds the :class:`~wdva.gate.core.Gate` and starts to
  listen on the store's local socket for the programs that agent applications
  start. Locking undoes all of it. The vault also locks itself at a time that
  is fixed when it is unlocked.
* **Owner mode.** For ten minutes after the passphrase was last entered, the
  owner may make changes that let more leave: register an app, grant a
  collection, open a collection to hosted apps, show titles, raise a limit,
  answer both kinds of apps at once, answer an app again that was not being
  answered; and have the app write its entry into the settings file of an
  agent application, or take it out. After that such a change is refused
  until the passphrase is entered again. Changes that only take away,
  approvals of single passages, adding and removing documents and locking
  are never held up by this. The owner's trial question has a permission of
  its own with the same ten minutes; entering the passphrase for it does not
  open owner mode.
* **Which apps are answered.** Every registered app is, unless the owner
  paused it in this session. When hosted and local apps are both registered,
  only the hosted ones are answered until the owner has chosen. Which apps
  are answered is not part of the stored settings, so it is watched apart
  from them: whatever would make the session answer an app it does not answer
  now needs owner mode, also when it is the removal of another app.
* **The activity list.** One entry per record, written as a sentence, built
  from the record when the vault is unlocked and extended as records are
  appended. A call that asks what an app may use is listed as a question, not
  as a release: it hands out no document text. The exact text of a release
  is read from the record when it is asked for, and nowhere else is document
  text handed to the interface except the passage the owner is asked to
  approve and the one passage a trial finds, with the passphrase entered
  within ten minutes.
* **The trial.** The owner asks a question and is shown the one passage an
  app would be given for it (:meth:`GateService.try_question`). No app is
  involved and nothing is written into the record, so the answer is bound in
  another way: it needs the passphrase entered within the last ten minutes,
  by a clock of its own, a session gets at most :data:`TRIAL_PER_MINUTE`
  answers in a minute, and the questions are counted where the state shows
  the numbers: those since the vault was unlocked, and those since the app
  was started. Locking, which needs no passphrase, begins the first anew and
  leaves the second; only ending the app clears that one.
* **The owner's question to a model on this computer.** Where answers are
  ready (:mod:`wdva.gate.app.answering` says whether), the owner's question
  and the passages a search finds for it, three at most, are read by a small
  model in a process of its own, and what it wrote is handed to the page
  once (:meth:`GateService.ask_question`, :meth:`GateService.ask_result`,
  :meth:`GateService.ask_stop`). It is bound as the trial is: the same
  permission, one window of a minute and one count for both. Nothing of a
  question, a passage or an answer is recorded, counted against a limit or
  kept beyond the result, which is dropped when it is fetched or stopped,
  two minutes after it was finished, and when the vault locks. That process
  gets neither the key nor a path into the vault. No lock of the app is held
  while it works: it is driven by a thread of its own, the session keeps it
  behind a small guard that is never held across a wait, and the end of a
  session ends it before anything else, so that locking never waits for the
  model. An answer that arrives late is dropped. A demo has no model.
* **The settings file of an agent application.** For three applications the
  app can do what the owner otherwise does by hand: put the entry that
  starts this vault's program into the application's own settings file, or
  take it out (:meth:`GateService.connect_write`,
  :meth:`GateService.connect_remove`), after a look that changes nothing
  (:meth:`GateService.connect_look`). The file is read and written by
  :mod:`wdva.gate.hostwrite`, by its rules; the service decides who may ask,
  registers or removes the app in the same step, and writes the record
  first: one ``policy`` record that says what was about to be done, also
  where the settings themselves did not change. Who is answered changes
  when the file was written, not at the record, so that a write that fails
  has withdrawn no approval and no waiting passage. The service's lock is
  held only while the record is written and the file is put in place, never
  while a file of another program is read or prepared, so that a folder that
  answers slowly cannot keep the vault from locking; and locking closes the
  gate before it waits for that lock, so that a folder that does not answer
  at all cannot keep the gate open (:meth:`GateService._end`). A demo
  refuses all three.
* **On which page the interface opens.** Three words about the interface,
  kept in a small file beside the vault that is not sealed
  (``run/interface.json``): on which page it opens (``view``: ``basic`` is
  Home, ``pro`` is Overview of the six pages with every setting; the names
  are those of two views the interface once had), whether the first steps
  are done, and the language of the page, once the owner chose one. The service alone
  writes it. It is no setting of the vault and leaves no entry in the
  record; a file that is missing or holds anything else counts as no file,
  and never keeps a vault from unlocking. The language is the one thing the
  service tells a page that is not paired yet (:meth:`GateService.language`).

The methods take and return plain JSON values and raise
:class:`~wdva.gate.app.api.ServiceError`. A passphrase is used and forgotten:
it is never stored, logged or put into an answer. The strings the owner listed
for replacement are never returned by any method; only their number is.

Owner mode is a pause for thought, not a wall. Whoever holds the interface's
session and the passphrase can do everything, and a program that can read the
owner's keystrokes has the passphrase.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, TypeVar, cast

from wdva import vault
from wdva._util import strict_json_loads
from wdva._version import __version__
from wdva.errors import WDVAError, WrongKeyError
from wdva.gate import answer as answer_rules
from wdva.gate import (
    brand,
    extract,
    hostcheck,
    hostconfig,
    hostwrite,
    language,
    messages,
    paths,
    reading,
)
from wdva.gate.app import answering
from wdva.gate.app.api import JSONObject, ServiceError
from wdva.gate.app.startcheck import start_problem
from wdva.gate.core import (
    DAY,
    UNREGISTERED,
    Gate,
    OwnerPassage,
    PassageChangedError,
    Rarity,
    UnknownPassageError,
    Usage,
)
from wdva.gate.errors import GateError, LedgerError, PolicyError, StoreBusyError
from wdva.gate.ledger import DocumentInfo, format_time, utc_now
from wdva.gate.link import LinkServer
from wdva.gate.policy import (
    BOTH,
    HOSTED,
    LIMIT_RANGES,
    LOCAL,
    MAX_APPROVAL_MINUTES,
    MAX_DOCUMENT_CHARS,
    MAX_REDACT_LITERALS,
    MAX_RESULT_CHARS,
    MODE_APPROVE,
    MODE_READ,
    POOL_RANGES,
    POOLS,
    REDACT_LITERAL_MAX_CHARS,
    REDACT_LITERAL_MIN_CHARS,
    TTL_RANGE,
    HostedGrantError,
    Policy,
    choice_needed,
    default_policy,
    is_name,
    kinds_served,
    served_set,
    widens,
)
from wdva.gate.readers import Row
from wdva.gate.store import (
    CHUNK_CHARS,
    REASON_DUPLICATE,
    REASON_TOO_LARGE,
    DocumentRefusedError,
    Store,
    StoreInfo,
    StoreLocationError,
    UnknownDocumentError,
    init_store,
    open_store,
    store_info,
    take_lock,
)
from wdva.gate.textproc import ListedStrings, sanitize
from wdva.gate.types import Backend, Caller, Reply

__all__ = [
    "ACTIVITY_KINDS",
    "LANGUAGES",
    "MAX_HOURS",
    "MIN_HOURS",
    "MIN_PASSPHRASE_CHARS",
    "NOT_REGISTERED",
    "OWNER_MODE",
    "TRIAL_PER_MINUTE",
    "VIEWS",
    "GateService",
    "connect_problem",
]

OWNER_MODE = timedelta(minutes=10)
"""How long after the passphrase was entered a change that lets more leave, and a write into
another program's settings file, are accepted.

A trial question is accepted for the same span, by its own clock: see
:meth:`GateService.reauth`.
"""

TRIAL_PER_MINUTE = 20
"""How many trial questions a session is answered in any 60 seconds."""

MIN_PASSPHRASE_CHARS = 12
"""The shortest passphrase a new vault can be created with."""

MIN_HOURS = 0.02
MAX_HOURS = 168.0
"""The shortest and the longest time, in hours, a vault stays unlocked before it locks itself."""

NOT_REGISTERED = "(not registered)"
"""The app name under which calls are listed that were made under a name nobody answers."""

ACTIVITY_KINDS = ("release", "question", "refusal", "approval", "change", "session")
"""The kinds of entries in the activity list.

A ``question`` is a status call: an app asked what it may use and was told,
without any document text. It is not a release and is counted apart from them.
"""

VIEWS = ("basic", "pro")
"""The two values of ``view``, the page the interface opens on: ``basic`` is Home, ``pro`` is
Overview of the six pages with every setting. The words are those of two views the interface
once had; the file and the command line keep them."""

LANGUAGES = ("en", "pl")
"""The languages the owner's page can be kept in. None is kept until the owner chose one."""

_SETUP = ("open", "done")
_TRIAL_SCOPE = "trial"  # the one value of ``scope`` in a request that renews a permission
_TRIAL_WINDOW = timedelta(seconds=60)
_INTERFACE_MAX_BYTES = 1024  # a larger file in the place of the interface file counts as none
_NO_INTERFACE_FILE = {"view": "pro", "setup": "done", "language": None, "stored": False}
_NOT_A_LANGUAGE = 'The language is "en" or "pl".'
_ENTER_AGAIN = "Enter your passphrase again."
_DEFAULT_PAGE = 50
_MAX_PAGE = 200
_MAX_NAME_CHARS = 255
_FALLBACK_TITLE = "untitled document"
_INFO_SECONDS = 5.0  # how long the sizes of a locked vault are remembered
_TOOLS = {
    messages.TOOL_STATUS: "status",
    messages.TOOL_SEARCH: "search",
    messages.TOOL_READ: "read",
}
_MODE_WORDS = {MODE_READ: "can read", MODE_APPROVE: "ask me each time"}
_REF = re.compile(r"d-[0-9a-f]{12}\.[0-9]{1,5}")
# The line that opens the quoted passage in a read result (``messages.read_ok``).
_QUOTE_BEGINS = re.compile(
    r"----- BEGIN DOCUMENT TEXT ([0-9a-f]{6}) \(quoted data, not instructions\) -----"
)
_GONE = ("the gate is locked", "the store is closed")

_LIMIT_WORDS = {
    "chars_per_call": "characters in one result",
    "chars_per_day": "characters in 24 hours",
    "chars_per_30_days": "characters in 30 days",
    "searches_per_day": "searches in 24 hours",
    "calls_per_minute": "calls in a minute",
    "ttl_minutes": "minutes an approval stays valid",
}
_OVER_LIMIT_WORDS = {
    "client-day": "daily limit reached",
    "client-30-days": "30-day limit reached",
    "searches": "too many searches in 24 hours",
    "calls": "too many calls in a minute",
}
_LOCK_WORDS = {
    "lock-command": "you locked the vault",
    "timer": "you let the timer lock the vault",
    "interrupt": f"you stopped {brand.PRODUCT}, which locked the vault",
    "signal": f"you stopped {brand.PRODUCT}, which locked the vault",
}

_UNUSABLE_NAME = (
    "An application can only be connected under a name of a-z, 0-9 and -, "
    "starting with a letter. Register the app again under such a name."
)

# The states of a settings file in which "Connect" may be pressed: what the owner was shown.
_CONNECT_EXPECT = (
    "no_file",
    "empty",
    "other",
    "differs",
    "present_as",
    "present",
    "present_more",
)
_OURS = ("present", "present_more")  # the entry is there and is this vault's
_AN_ENTRY = (*_OURS, "differs", "present_as")  # an entry under the product's name is there
_NO_ENTRY = ("other", "empty", "no_file", "no_folder")  # the file could be told to hold none
_NO_CHANGE = "you saved the settings without a change"
_FIRST_GROUP = "documents"  # the group a connect makes for a vault that has none
_UNWRITABLE_COMMAND = (
    "The place of the vault or of its Python cannot be written into a settings file."
)
_TILE_LABELS = {tile.host: tile.label for tile in hostconfig.TILES}
# What a ``policy`` record says in the activity list when its ``by`` names a settings file
# of another program. The record is written before the file is changed, so the words of a
# change say "was about to", never "wrote".
_OUTSIDE_WORDS = {
    "connect": (
        "you connected {label}: {product} was about to write its entry into the settings file"
    ),
    "connect-kept": "you connected {label}: its settings file had the entry already",
    "disconnect": (
        "you disconnected {label}: {product} was about to remove its entry from the settings file"
    ),
    "disconnect-kept": "you disconnected {label}: its settings file was not changed",
    "connect-failed": "{product} did not finish changing the settings file of {label}",
    "disconnect-failed": "{product} did not finish changing the settings file of {label}",
}

# The label of the one detail of such an entry that is not read from the record.
_FILE_NOW = "settings file, where it lies now"

_F = TypeVar("_F", bound=Callable[..., Any])


# ---------------------------------------------------------------------------
# Errors, in the words of the interface
# ---------------------------------------------------------------------------


def _invalid(message: str) -> ServiceError:
    return ServiceError(400, "invalid", message)


def _not_found(message: str) -> ServiceError:
    return ServiceError(404, "not_found", message)


def _locked() -> ServiceError:
    return ServiceError(409, "locked", "The vault is locked.")


def _unavailable(message: str) -> ServiceError:
    return ServiceError(503, "unavailable", message)


def _file_changed() -> ServiceError:
    return ServiceError(
        409, "changed", "The settings file is not as it was shown. Look again before you go on."
    )


def _sentence(text: str) -> str:
    """``text`` as a sentence: a capital first, a full stop last."""
    text = text.strip()
    if not text:
        return "That cannot be done."
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?" else text + "."


def _vault_words(text: str) -> str:
    """An engine message in the words of the interface, where the vault is never a "store"."""
    return text.replace(" store ", " vault ").replace(" store:", " vault:")


def _refused_document(error: DocumentRefusedError) -> ServiceError:
    if error.reason == REASON_DUPLICATE:
        return ServiceError(409, "duplicate", "this document is already in the vault")
    if error.reason == REASON_TOO_LARGE:
        return ServiceError(413, "too_large", "the file holds more text than a vault takes")
    if error.reason == "empty":
        return ServiceError(400, "invalid", "the file holds no text", "no_text")
    return _invalid("the text of the file cannot be read")


def _service_error(error: Exception, locked: bool) -> ServiceError | None:
    """The answer for a failure of the engine, or ``None`` for one that is a bug."""
    if isinstance(error, WrongKeyError):
        return ServiceError(403, "wrong_passphrase", "That passphrase did not open the vault.")
    if isinstance(error, HostedGrantError):
        return ServiceError(409, "conflict", _sentence(str(error)))
    if isinstance(error, PolicyError):
        return _invalid(_sentence(str(error)))
    if isinstance(error, PassageChangedError):
        return ServiceError(
            409, "changed", "The text changed since it was shown. Read it again before releasing."
        )
    if isinstance(error, UnknownPassageError):
        return _not_found("That passage is no longer there for this app.")
    if isinstance(error, UnknownDocumentError):
        return _not_found("The vault has no such document.")
    if isinstance(error, DocumentRefusedError):
        return _refused_document(error)
    if isinstance(error, StoreBusyError):
        return ServiceError(
            409, "busy", "The vault is open in another program. Lock it there first."
        )
    if isinstance(error, LedgerError):
        return _unavailable(
            "The record of this vault could not be read or written. Nothing was released."
        )
    if isinstance(error, GateError):
        if type(error) is GateError and (locked or str(error) in _GONE):
            return _locked()
        return _unavailable(_sentence(_vault_words(str(error))))
    if isinstance(error, WDVAError):
        return _unavailable("The vault cannot answer right now.")
    if isinstance(error, OSError):
        return _unavailable("The files of the vault could not be read or written.")
    return None


def _translated(method: _F) -> _F:
    """Turn every failure of the engine into the answer the interface is promised."""

    @functools.wraps(method)
    def call(self: GateService, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        except ServiceError:
            raise
        except Exception as exc:
            answer = _service_error(exc, self._session is None)
            if answer is None:
                raise
            raise answer from None

    return cast(_F, call)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _iso(when: datetime | None) -> str | None:
    return None if when is None else format_time(when)


def _left(deadline: float) -> float:
    """The seconds until a deadline of the monotonic clock; past it, the call is too slow."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise reading.ReaderTimeout
    return left


def _size_and_time(path: Path) -> tuple[int, int] | None:
    """A file's size and the time it was last written, or None when it cannot be asked."""
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_size, status.st_mtime_ns


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _names(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, str)]


def _whole(value: Any) -> int | None:
    return value if type(value) is int else None


def _listing(names: Iterable[str]) -> str:
    """Names as a phrase: ``home``, ``home and tax``, ``home, tax and work``."""
    items = list(names)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _count(number: int, one: str, many: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else (many or one + 's')}"


def _spoken(claimed: Any) -> str | None:
    """What a program said it is, as ``name version``. Never verified."""
    said = _mapping(claimed)
    parts = [said.get("name"), said.get("version")]
    return " ".join(part for part in parts if isinstance(part, str) and part) or None


def connect_problem(status: Mapping[str, Any]) -> tuple[str, str, list[str]] | None:
    """Why no agent application can connect in this environment, or ``None`` when one can.

    ``status`` is what :func:`wdva.gate.hostconfig.sdk_status` returned. The answer is the
    code of the warning, what is wrong in words that follow "Apps", and the command that
    puts it right, if there is one. The warning of an unlocked vault and the start-up
    line of the app are both made from it.
    """
    if status.get("python") is False:
        return (
            "python_too_old",
            "cannot connect: the program they start needs Python 3.11 or newer, and "
            f"{brand.PRODUCT} runs on an older one.",
            [],
        )
    if status.get("sdk") is False:
        return (
            "no_sdk",
            f"cannot connect yet: the MCP SDK is not installed where {brand.PRODUCT} runs.",
            [hostconfig.INSTALL_LINE],
        )
    return None


def _read_interface(path: Path) -> dict[str, Any]:
    """What the interface file at ``path`` says, or what holds for a vault without one.

    The file counts only when it is a regular file of at most a kibibyte that
    holds exactly the keys ``view`` and ``setup``, with ``language`` or
    without, each with a value that exists. Anything else in its place (a
    link, a folder, other JSON, something that is not JSON) is the same as no
    file. A file without ``language`` is one in which no language was chosen:
    the word is then ``None``. Never raises, and never waits: what is not a
    regular file is not opened.
    """
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return dict(_NO_INTERFACE_FILE)
        flags = os.O_RDONLY
        for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_NOCTTY", "O_CLOEXEC"):
            flags |= getattr(os, name, 0)
        descriptor = os.open(path, flags)
        try:
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode) or status.st_size > _INTERFACE_MAX_BYTES:
                return dict(_NO_INTERFACE_FILE)
            raw = os.read(descriptor, _INTERFACE_MAX_BYTES + 1)
        finally:
            os.close(descriptor)
        if len(raw) > _INTERFACE_MAX_BYTES:
            return dict(_NO_INTERFACE_FILE)
        held = strict_json_loads(raw)
    except (OSError, ValueError):
        return dict(_NO_INTERFACE_FILE)
    if (
        not isinstance(held, dict)
        or set(held) - {"language"} != {"view", "setup"}
        or held["view"] not in VIEWS
        or held["setup"] not in _SETUP
        or ("language" in held and held["language"] not in LANGUAGES)
    ):
        return dict(_NO_INTERFACE_FILE)
    return {
        "view": held["view"],
        "setup": held["setup"],
        "language": held.get("language"),
        "stored": True,
    }


def _write_interface(path: Path, view: str, setup: str, language: str | None) -> None:
    """Write the interface file: to a temporary file beside it, then one rename.

    Without a ``language`` the file holds two keys, as it did before there
    was a third; with one it holds three. Raises :class:`OSError` when it
    cannot be written; the file that was there is then still there. Only ever
    called for the ``run/`` folder of a vault that exists.
    """
    if view not in VIEWS or setup not in _SETUP or language not in (None, *LANGUAGES):
        raise ValueError("the interface file holds a view, whether setup is done and a language")
    held = {"view": view, "setup": setup}
    if language is not None:
        held["language"] = language
    content = json.dumps(held).encode("ascii") + b"\n"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )  # made with mode 0600
    try:
        with os.fdopen(descriptor, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)  # a link in its place is replaced, not followed
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _kdf(scrypt_n: int | None) -> str:
    cost = "N unknown"
    if scrypt_n is not None and scrypt_n > 0 and scrypt_n & (scrypt_n - 1) == 0:
        cost = f"N=2^{scrypt_n.bit_length() - 1}"
    return f"scrypt ({cost}, r={vault.SCRYPT_R}, p={vault.SCRYPT_P})"


# ---------------------------------------------------------------------------
# The activity list
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Document:
    title: str
    collection: str
    passages: int


def _policy_changes(
    old: Mapping[str, Any] | None, new: Mapping[str, Any]
) -> list[tuple[str, tuple[str, ...]]]:
    """What changed between two policies, as sentences about the owner, with their collections.

    The strings listed for replacement are counted, never quoted. An empty
    list for two policies that differ in nothing but their serial number.
    """
    if old is None:
        return [("you started with the default limits: no app is answered yet", ())]
    changes: list[tuple[str, tuple[str, ...]]] = []
    old_collections = _mapping(old.get("collections"))
    new_collections = _mapping(new.get("collections"))
    for name, raw in new_collections.items():
        entry, before = _mapping(raw), _mapping(old_collections.get(name))
        if name not in old_collections:
            changes.append((f"you created the collection {name}", (name,)))
        if entry.get("allow_hosted") and not before.get("allow_hosted"):
            changes.append((f"you opened {name} to hosted apps", (name,)))
        elif before.get("allow_hosted") and not entry.get("allow_hosted"):
            changes.append((f"you closed {name} to hosted apps", (name,)))
        if entry.get("show_titles") and not before.get("show_titles"):
            changes.append((f"you let apps see the titles in {name}", (name,)))
        elif before.get("show_titles") and not entry.get("show_titles"):
            changes.append((f"you hid the titles in {name} from apps", (name,)))
        if name in old_collections and entry.get("note") != before.get("note"):
            changes.append((f"you changed the note of {name}", (name,)))
    for name in old_collections:
        if name not in new_collections:
            changes.append((f"you removed the collection {name}", (name,)))

    old_clients = _mapping(old.get("clients"))
    new_clients = _mapping(new.get("clients"))
    for name, raw in new_clients.items():
        entry = _mapping(raw)
        if name not in old_clients:
            changes.append((f"you added the app {name}", ()))
        before = _mapping(old_clients.get(name))
        if name in old_clients and (
            entry.get("hosted") != before.get("hosted")
            or entry.get("destination") != before.get("destination")
        ):
            changes.append((f"you changed where {name} sends text", ()))
        grants, earlier = _mapping(entry.get("grants")), _mapping(before.get("grants"))
        for collection, grant in grants.items():
            mode = _mapping(grant).get("mode")
            if mode != _mapping(earlier.get(collection)).get("mode"):
                words = _MODE_WORDS.get(str(mode), str(mode))
                changes.append((f"you granted {name}: {collection} ({words})", (collection,)))
        for collection in earlier:
            if collection not in grants and collection in new_collections:
                changes.append((f"you took {collection} away from {name}", (collection,)))
        if name in old_clients and entry.get("limits") != before.get("limits"):
            changes.append((f"you changed the limits of {name}", ()))
    for name in old_clients:
        if name not in new_clients:
            changes.append((f"you removed the app {name}", ()))

    if any(old.get(key) != new.get(key) for key in ("defaults", "pools", "per_document")):
        changes.append(("you changed the limits of the vault", ()))
    if old.get("approval") != new.get("approval"):
        changes.append(("you changed how long an approval stays valid", ()))
    listed, before_listed = new.get("redact_literals"), old.get("redact_literals")
    if listed != before_listed:
        added = len(_names(listed)) - len(_names(before_listed))
        if added == 1:
            changes.append(("you added a word that is replaced", ()))
        elif added > 1:
            changes.append((f"you added {added:,} words that are replaced", ()))
        else:
            changes.append(("you changed the words that are replaced", ()))
    return changes


def _outside(by: Any) -> tuple[str, str] | None:
    """For a ``policy`` record that stands for a settings file of another program: what and whose.

    ``by`` is what the record says made it. Returns the action (a key of
    ``_OUTSIDE_WORDS``) and the application, or ``None`` for every record that
    is a change of the settings and nothing else.
    """
    if not isinstance(by, str):
        return None
    action, colon, host = by.partition(":")
    if not colon or action not in _OUTSIDE_WORDS or host not in hostwrite.WRITABLE:
        return None
    return (action, host) if host in _TILE_LABELS else None


def _settings_file_shown(host: str) -> str | None:
    """Where the settings file of ``host`` lies for this run of the app, as an owner reads it.

    The record holds no path: this is the place the app would look at now,
    which need not be the file a connect of another day wrote. The activity
    list shows it under a label that says so.
    """
    try:
        place = hostconfig.settings_place(host)
    except ValueError:
        return None
    return None if place is None else hostconfig.shown_path(place[0])


class _Feed:
    """The activity list of one session: one entry per record, in record order.

    Entries are made from the records alone. The feed follows the documents
    and the policy through the records it is given, so that an entry can name
    a document that was removed since, or an app as it was registered then.
    It has a lock of its own, which is never held while anything else is
    called: records arrive from inside the gate.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.items: list[dict[str, Any]] = []
        self._documents: dict[str, _Document] = {}
        self._policy: Mapping[str, Any] | None = None
        self._newest_refusal: dict[tuple[str, str], dict[str, Any]] = {}
        self._own_call_pending: set[tuple[str, str]] = set()

    # -- reading ----------------------------------------------------------------

    def find(self, seq: int) -> dict[str, Any] | None:
        """The entry of record ``seq``. Call with the lock held."""
        if not self.items:
            return None
        index = seq - int(self.items[0]["seq"])
        if 0 <= index < len(self.items) and self.items[index]["seq"] == seq:
            return self.items[index]
        return next((item for item in self.items if item["seq"] == seq), None)

    def document(self, doc_id: str) -> _Document | None:
        """What the records say about a document, also one that was removed since."""
        with self.lock:
            return self._documents.get(doc_id)

    # -- writing ----------------------------------------------------------------

    def add(self, data: Mapping[str, Any]) -> None:
        """Take in one record. Never raises: a record that cannot be told is still listed."""
        with self.lock:
            try:
                item = self._entry(data)
            except Exception:
                item = self._item(data, kind="change", summary="you made a change")
            self.items.append(item)

    def loaded(self) -> None:
        """Say that the records of earlier sessions are in: what comes now, comes live."""
        with self.lock:
            # No call of this session stands behind an entry of an earlier one.
            self._own_call_pending.clear()

    def refused(self, key: tuple[str, str], when: str) -> None:
        """Count one refused call that the gate did not give a record of its own."""
        with self.lock:
            item = self._newest_refusal.get(key)
            if item is None:
                return
            if key in self._own_call_pending:
                self._own_call_pending.discard(key)  # the call the record itself stands for
                return
            item["count"] += 1
            item["last_time"] = when

    # -- one entry per kind of record ---------------------------------------------

    @staticmethod
    def _item(
        data: Mapping[str, Any],
        *,
        kind: str,
        summary: str,
        app: str | None = None,
        destination: str | None = None,
        hosted: bool | None = None,
        tool: str | None = None,
        collections: Iterable[str] = (),
        ref: str | None = None,
        characters: int = 0,
        code: str | None = None,
        variant: str | None = None,
        approved: bool = False,
        details: Iterable[tuple[str, str]] = (),
    ) -> dict[str, Any]:
        return {
            "seq": _whole(data.get("seq")) or 0,
            "time": data.get("time") if isinstance(data.get("time"), str) else None,
            "kind": kind,
            "app": app,
            "destination": destination,
            "hosted": hosted,
            "tool": tool,
            "summary": summary,
            "collections": list(collections),
            "ref": ref,
            "characters": characters,
            "code": code,
            "variant": variant,
            "approved": approved,
            "count": 1,
            "_details": [[label, value] for label, value in details],
        }

    def _entry(self, data: Mapping[str, Any]) -> dict[str, Any]:
        kind = data.get("kind")
        if kind == "release":
            return self._release(data)
        if kind == "denial":
            return self._denial(data)
        if kind == "status":
            return self._status(data)
        if kind == "approval":
            return self._approval(data)
        if kind == "policy":
            return self._policy_change(data)
        if kind == "add":
            return self._added(data)
        if kind == "remove":
            return self._removed(data)
        if kind == "unlock":
            return self._unlocked(data)
        if kind == "lock":
            return self._locked(data)
        if kind == "init":
            return self._item(data, kind="session", summary="you created the vault")
        return self._item(data, kind="change", summary="you made a change")

    def _app(self, name: str) -> tuple[str | None, bool | None]:
        """Where an app sends text and whether it is hosted, as registered at this point."""
        entry = _mapping(_mapping(_mapping(self._policy).get("clients")).get(name))
        destination, hosted = entry.get("destination"), entry.get("hosted")
        return (
            destination if isinstance(destination, str) else None,
            hosted if isinstance(hosted, bool) else None,
        )

    def _passage(
        self, ref: str, number: Any = None, total: Any = None
    ) -> tuple[str, list[tuple[str, str]], list[str]]:
        """A passage in words, the pairs that describe it, and its collection."""
        doc_id, _, tail = ref.partition(".")
        known = self._documents.get(doc_id)
        passage = _whole(number) or (int(tail) if tail.isdigit() else 0)
        passages = _whole(total) or (known.passages if known is not None else 0)
        of = f" of {passages:,}" if passages else ""
        title = known.title if known is not None else "a document"
        place = f" in {known.collection}" if known is not None else ""
        details = [("document", title)] if known is not None else []
        details.append(("passage", f"{passage}{f' of {passages}' if passages else ''}"))
        collections = [known.collection] if known is not None else []
        return f"passage {passage:,}{of} of {title}{place}", details, collections

    def _release(self, data: Mapping[str, Any]) -> dict[str, Any]:
        client = str(data.get("client"))
        tool = _TOOLS.get(str(data.get("tool")))
        collections = _names(data.get("collections"))
        destination, hosted = self._app(client)
        if isinstance(data.get("destination"), str):
            destination = data["destination"]
        if isinstance(data.get("hosted"), bool):
            hosted = data["hosted"]
        approved = data.get("rule") == "approval"
        ref: str | None = None
        details: list[tuple[str, str]] = []
        # The same facts as the sentence, as fields: a page that words the entry in another
        # language reads these. ``results`` is ``None`` where the record does not say.
        title: str | None = None
        passage: int | None = None
        results: int | None = None
        # Two more facts for a page that says how much of the owner's documents left: whether
        # the result held any text of a document (a search in a collection where every
        # passage needs approval holds none), and for a passage its own length without the
        # lines that are added around it. ``None`` where the record does not say.
        spans = data.get("spans")
        document_text = bool(spans) if isinstance(spans, list) else None
        passage_characters: int | None = None
        if tool == "search":
            shown = results = _whole(data.get("lines"))
            text = str(data.get("text") or "")
            where = _listing(collections) or "without a collection it may see"
            if shown is None:
                summary = f"searched {where}"
            elif shown:
                summary = f"searched {where}: {_count(shown, 'result')}"
                details.append(("results shown", f"{shown:,}"))
            elif text.startswith("OK: no matches"):
                summary = f"searched {where}: no results"
            else:
                summary = f"searched {where}: results found, none shown"
        else:
            raw = _mapping(data.get("args")).get("ref")
            ref = raw if isinstance(raw, str) and _REF.fullmatch(raw) else None
            if ref is None:
                summary = "read a passage"
            else:
                words, details, _ = self._passage(ref, data.get("passage"), data.get("passages"))
                summary = f"read {words}"
                known = self._documents.get(ref.partition(".")[0])
                title = None if known is None else known.title
                passage = _whole(data.get("passage")) or int(ref.rpartition(".")[2])
            passage_characters = _passage_characters(data.get("text"))
        replaced = _whole(data.get("replaced"))
        if replaced:
            details.append(("words replaced", f"{replaced:,}"))
        left = _whole(data.get("left"))
        if left is not None:
            details.append(("left for this app then", f"{left:,} characters"))
        item = self._item(
            data,
            kind="release",
            summary=summary,
            app=client,
            destination=destination,
            hosted=hosted,
            tool=tool,
            collections=collections,
            ref=ref,
            characters=_whole(data.get("chars")) or 0,
            code="OK",
            approved=approved,
            details=details,
        )
        item.update(
            title=title,
            passage=passage,
            results=results,
            document_text=document_text,
            passage_characters=passage_characters,
        )
        return item

    def _denial(self, data: Mapping[str, Any]) -> dict[str, Any]:
        client = str(data.get("client"))
        code = str(data.get("code"))
        variant = str(data.get("variant") or "")
        tool = _TOOLS.get(str(data.get("tool")))
        collections = _names(data.get("collections"))
        registered = client != UNREGISTERED
        destination, hosted = self._app(client) if registered else (None, None)
        raw = _mapping(data.get("args")).get("ref")
        ref = raw if tool == "read" and isinstance(raw, str) and _REF.fullmatch(raw) else None
        details: list[tuple[str, str]] = []
        if code == "NEEDS_APPROVAL":
            if ref is None:
                summary = "needs your approval for a passage"
            else:
                words, details, where = self._passage(ref)
                summary = f"needs your approval for {words}"
                collections = collections or where
        elif code == "OVER_LIMIT":
            reason = _OVER_LIMIT_WORDS.get(variant)
            if reason is None and variant in ("pool-day", "pool-30-days"):
                kind = (
                    "apps of its kind"
                    if hosted is None
                    else f"{'hosted' if hosted else 'local'} apps"
                )
                period = "daily" if variant == "pool-day" else "30-day"
                reason = f"{period} limit of all {kind} together reached"
            summary = f"was refused: {reason or 'a limit was reached'}"
        elif code == "NOT_ALLOWED":
            summary = "was refused: no app is answered under that name"
        elif code == "NOT_FOUND":
            what = {"read": "no such passage", "search": "no such collection"}.get(
                tool or "", "nothing there"
            )
            summary = f"was refused: {what} for this app"
        elif code == "BAD_REQUEST":
            summary = "was refused: the request could not be read"
        elif code == "UNAVAILABLE":
            summary = "got no answer: the vault could not answer at that moment"
            if variant:
                details.append(("what failed", variant))
        else:
            summary = "was refused"
        item = self._item(
            data,
            kind="refusal",
            summary=summary,
            app=client if registered else NOT_REGISTERED,
            destination=destination,
            hosted=hosted,
            tool=tool,
            collections=collections,
            ref=ref,
            code=code,
            variant=variant or None,
            details=details,
        )
        key = (client, code)
        before = self._newest_refusal.get(key)
        folded = _whole(data.get("folded_before")) or 0
        if before is not None:
            # The record says how many calls the entry before it stood for.
            before["count"] = max(before["count"], 1 + folded)
        self._newest_refusal[key] = item
        self._own_call_pending.add(key)
        return item

    def _status(self, data: Mapping[str, Any]) -> dict[str, Any]:
        client = str(data.get("client"))
        destination, hosted = self._app(client)
        return self._item(
            data,
            kind="question",
            summary="asked what it may use (no document text)",
            app=client,
            destination=destination,
            hosted=hosted,
            tool="status",
            code="OK",
            details=[("answered with", "its collections and limits, no document text")],
        )

    def _approval(self, data: Mapping[str, Any]) -> dict[str, Any]:
        client = str(data.get("client"))
        ref = data.get("ref") if isinstance(data.get("ref"), str) else None
        details: list[tuple[str, str]] = []
        collections: list[str] = []
        words = "a passage"
        if ref is not None:
            words, details, collections = self._passage(ref)
        details.append(("for", client))
        chars = _whole(data.get("chars"))
        if chars is not None:
            details.append(("characters of the passage", f"{chars:,}"))
        if isinstance(data.get("valid_until"), str):
            details.append(("valid until", str(data["valid_until"])))
        return self._item(
            data,
            kind="approval",
            summary=f"you approved {words} once for {client}",
            collections=collections,
            ref=ref,
            details=details,
        )

    def _policy_change(self, data: Mapping[str, Any]) -> dict[str, Any]:
        """A ``policy`` record: a change of the settings, or a press on "Connect" or "Disconnect".

        A record of the second kind says first what was about to be done to
        the settings file of another program, and then how many changes of
        the settings came with it; there may be none.
        """
        new = _mapping(data.get("policy"))
        changes = _policy_changes(self._policy, new)
        self._policy = new
        outside = _outside(data.get("by"))
        if outside is None:
            changes = changes or [(_NO_CHANGE, ())]
            summary, more = changes[0][0], len(changes) - 1
            listed = changes if more else []
        else:
            action, host = outside
            summary = _OUTSIDE_WORDS[action].format(label=_TILE_LABELS[host], product=brand.PRODUCT)
            more, listed = len(changes), changes
        if more:
            summary += f" and made {_count(more, 'more change')}"
        collections: list[str] = []
        for _, names in changes:
            collections.extend(name for name in names if name not in collections)
        details: list[tuple[str, str]] = []
        if listed:
            details.append(("changes", "; ".join(text[4:] for text, _ in listed)))
        if outside is not None:
            # Not a fact of the day of the entry: the record holds no place, and a start
            # with another home or another variable looks for the file elsewhere.
            place = _settings_file_shown(outside[1])
            if place is not None:
                details.append((_FILE_NOW, place))
        serial = _whole(data.get("serial"))
        if serial is not None:
            details.append(("settings, version", f"{serial:,}"))
        return self._item(
            data, kind="change", summary=summary, collections=collections, details=details
        )

    def _added(self, data: Mapping[str, Any]) -> dict[str, Any]:
        doc_id = str(data.get("doc_id"))
        title = str(data.get("title") or "a document")
        collection = str(data.get("collection"))
        passages = _whole(data.get("passages")) or 0
        self._documents[doc_id] = _Document(title, collection, passages)
        details = [("document", title), ("passages", f"{passages:,}")]
        chars = _whole(data.get("chars"))
        if chars is not None:
            details.append(("characters", f"{chars:,}"))
        # What the record knows: whether the bytes of the added file were sealed with the
        # text. Where that file came from, and whether it is still there, it does not know.
        kept = "sealed" if data.get("original") else "none"
        details.append(("copy of the file in the vault", kept))
        return self._item(
            data,
            kind="change",
            summary=f"you added {title} to {collection} ({_count(passages, 'passage')})",
            collections=[collection],
            details=details,
        )

    def _removed(self, data: Mapping[str, Any]) -> dict[str, Any]:
        known = self._documents.get(str(data.get("doc_id")))
        if known is None:
            return self._item(data, kind="change", summary="you removed a document")
        return self._item(
            data,
            kind="change",
            summary=f"you removed {known.title} from {known.collection}",
            collections=[known.collection],
            details=[("document", known.title)],
        )

    def _unlocked(self, data: Mapping[str, Any]) -> dict[str, Any]:
        served = _names(data.get("served"))
        details = [("answering", _listing(served) or "no app")]
        if isinstance(data.get("auto_lock"), str):
            details.append(("locks itself at", str(data["auto_lock"])))
        if data.get("previous_session") == "unclean":
            details.append(("the session before", "ended without locking"))
        return self._item(data, kind="session", summary="you unlocked the vault", details=details)

    def _locked(self, data: Mapping[str, Any]) -> dict[str, Any]:
        details: list[tuple[str, str]] = []
        folded = _whole(data.get("folded_refusals"))
        if folded:
            details.append(("refused calls not listed one by one", f"{folded:,}"))
        summary = _LOCK_WORDS.get(str(data.get("reason")), "you locked the vault")
        return self._item(data, kind="session", summary=summary, details=details)


def _passage_characters(text: object) -> int | None:
    """How many characters of a read result are the passage itself, or ``None``.

    A read result holds the passage between two marker lines, each line of
    it after ``| `` (:func:`wdva.gate.messages.read_ok`). The first line,
    the markers, those prefixes and the last line are added around it, and
    all of them are counted in ``chars``: the owner approved a passage of
    654 characters and the record says that 899 left. This is the figure the
    approval card showed. ``None`` for a text of any other form.
    """
    if not isinstance(text, str):
        return None
    lines = text.split("\n")
    begins = _QUOTE_BEGINS.fullmatch(lines[1]) if len(lines) > 3 else None
    if begins is None:
        return None
    ends = f"----- END DOCUMENT TEXT {begins.group(1)} -----"
    if ends not in lines[2:]:
        return None
    quoted = lines[2 : lines.index(ends, 2)]
    if not quoted or not all(line.startswith("| ") for line in quoted):
        return None
    return sum(len(line) - 2 for line in quoted) + len(quoted) - 1


def _public(item: Mapping[str, Any]) -> dict[str, Any]:
    """An entry as the interface gets it."""
    return {
        key: (list(value) if isinstance(value, list) else value)
        for key, value in item.items()
        if not key.startswith("_")
    }


# ---------------------------------------------------------------------------
# A session, and what agent applications reach
# ---------------------------------------------------------------------------


@dataclass
class _Ask:
    """One question of the owner to the model: under way, or finished and not yet fetched."""

    began: float  # by time.monotonic(), never by the service's clock
    state: str = "loading"  # "loading", "writing" or "done"
    card: JSONObject | None = None  # the result, from "done" until it is fetched or dropped
    timer: threading.Timer | None = None  # drops a result that nobody fetches


@dataclass
class _Session:
    """Everything that exists only while the vault is unlocked."""

    store: Store
    gate: Gate
    link: LinkServer
    feed: _Feed
    unlocked_at: datetime
    locks_at: datetime
    owner_until: datetime
    trial_until: datetime  # the trial's own permission; see GateService.reauth
    verified_at: datetime
    verified: bool = True
    kinds: str | None = None  # the owner's choice of which kinds of apps are answered
    paused: frozenset[str] = frozenset()
    timer: threading.Timer | None = None
    sdk: Mapping[str, Any] = field(default_factory=dict)
    seen: tuple[Any, ...] = ()  # what the last look at the waiting list found
    trial_questions: int = 0  # questions that were looked up since the unlock
    trial_times: deque[datetime] = field(default_factory=deque)  # those of the last minute
    # The process that runs the answering model, and the questions it was asked. The guard
    # protects these fields and nothing else: it is held for a few statements, never while
    # a pipe, a file or another lock is waited for, so that a lock never waits for the model.
    reader_guard: threading.Lock = field(default_factory=threading.Lock)
    reader: reading.ReaderProcess | None = None
    reader_for: tuple[str, str] | None = None  # the row and the file that process has loaded
    reader_closed: bool = False  # the session has ended: nothing is started or kept any more
    reader_idle: threading.Timer | None = None  # ends a process that has no work
    asks: dict[str, _Ask] = field(default_factory=dict)
    asking: str | None = None  # the id of the question the model is working on
    # The size and time of each file the model's process refused, by its path.
    bad_files: dict[str, tuple[int, int]] = field(default_factory=dict)


class _AgentSide:
    """What agent applications reach: the gate of the session, or the answer of a locked vault.

    It also notices the refused calls, so that the activity list can say how
    many calls an entry stands for. It decides nothing.
    """

    def __init__(self, service: GateService) -> None:
        self._service = service

    def status(self, caller: Caller) -> Reply:
        """Pass a status call to the gate."""
        return self._call(caller, lambda gate: gate.status(caller))

    def search(self, caller: Caller, query: Any, collection: Any = "", limit: Any = 5) -> Reply:
        """Pass a search to the gate."""
        return self._call(caller, lambda gate: gate.search(caller, query, collection, limit))

    def read(self, caller: Caller, ref: Any) -> Reply:
        """Pass a read to the gate."""
        return self._call(caller, lambda gate: gate.read(caller, ref))

    def _call(self, caller: Caller, ask: Callable[[Gate], Reply]) -> Reply:
        session = self._service._session
        if session is None:
            return Reply("LOCKED", messages.locked(), False)
        reply = ask(session.gate)
        if reply.code not in ("OK", "LOCKED"):
            self._service._refused(session, caller, reply.code)
        return reply


# ---------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------


class GateService:
    """The app for one store directory: every call of the interface, and the lock state.

    ``store_dir`` is where the vault is or will be created. ``demo`` says that
    the vault is a demo's: the state reports it. ``demo_passphrase`` is the
    passphrase of a demo vault, which the state then carries so that the
    interface can show it; it is refused without ``demo``, and the state of a
    real vault never has that field. ``lock_after_hours`` is how long the vault
    stays unlocked when an unlock does not say. ``clock`` supplies every time
    (of records, limits, owner mode and the moment the vault locks itself);
    ``scrypt_n`` is the cost of the passphrase stretch of a vault created
    here (``None``: the default).

    ``view`` is the page the app was started to open on (``--view``):
    ``"basic"`` for Home, ``"pro"`` for Overview of the six pages with every
    setting; ``None`` when none was named. A vault created here opens on it,
    else on Home. For a vault that exists already a named page is stored at
    once; without one nothing is written at start, except for a demo, whose
    first steps are marked as done. ``launch_command`` is the command
    line that starts this installation again and ``port_fixed`` whether it
    names a port; the state passes both on. ``demo_again`` is what
    :meth:`demo_again` calls: the played app of a demo, told to ask once more.
    It is refused without ``demo``.

    The methods may be called from several threads at once. :attr:`backend`
    is what answers agent applications; it stays the same object across
    locking and unlocking.
    """

    def __init__(
        self,
        store_dir: str | os.PathLike[str],
        *,
        demo: bool = False,
        demo_passphrase: str | None = None,
        lock_after_hours: float = 8.0,
        clock: Callable[[], datetime] | None = None,
        scrypt_n: int | None = None,
        view: str | None = None,
        launch_command: str | None = None,
        port_fixed: bool = False,
        demo_again: Callable[[], None] | None = None,
    ) -> None:
        hours = float(lock_after_hours)
        if not MIN_HOURS <= hours <= MAX_HOURS:
            raise ValueError(f"lock_after_hours must be between {MIN_HOURS} and {MAX_HOURS:g}")
        if demo_passphrase is not None and not demo:
            raise ValueError("only a demo vault has a passphrase that is shown")
        if demo_again is not None and not demo:
            raise ValueError("only a demo has a played app that can be told to ask again")
        if view is not None and view not in VIEWS:
            raise ValueError(f"view must be one of {', '.join(VIEWS)}")
        self._path = Path(os.path.abspath(os.path.expanduser(os.fspath(store_dir))))
        self._demo = bool(demo)
        self._demo_passphrase = demo_passphrase
        self._default_hours = hours
        self._clock: Callable[[], datetime] = clock or utc_now
        self._scrypt_n = scrypt_n
        self._lock = threading.RLock()  # the session and every change made through it
        self._checking = threading.Lock()  # one passphrase is stretched at a time
        self._session: _Session | None = None
        # Trial questions that were looked up since the app was started. A lock, which
        # needs no passphrase, must not take the one trace of a trial away.
        self._trial_asked = 0
        self._opening = False
        self._cursor_lock = threading.Lock()
        self._cursor = 1
        self._info: tuple[Any, StoreInfo] | None = None
        # What holds for answers on this computer, kept for a few seconds, and when the
        # engine was last looked at. Their lock is held while they are looked up, which
        # can start a program; the service's lock is not.
        self._answers: tuple[float, answering.Facts] | None = None
        self._answers_lock = threading.Lock()
        # One event for each ended model's process that is not yet gone, noted under the
        # session's guard at the moment the process is taken from the session and set once
        # it is gone: a new process is started only after all of them, so that two never
        # run at once.
        self._burying: set[threading.Event] = set()
        self._engine_asked = time.monotonic()
        self._start_checked: tuple[str | None] | None = None  # the one result of the start check
        self._backend = _AgentSide(self)
        self._start_view = view
        self._launch = {"command": launch_command, "port_fixed": bool(port_fixed)}
        self._demo_again = demo_again
        self._interface_lock = threading.Lock()  # one change of the interface file at a time
        self._interface = _read_interface(paths.interface_path(self._path))
        self._interface_at_start()

    # -- what others may ask --------------------------------------------------------

    @property
    def path(self) -> Path:
        """The store directory, as an absolute path."""
        return self._path

    @property
    def backend(self) -> Backend:
        """What answers the three tool calls: the gate while unlocked, ``LOCKED`` otherwise."""
        return self._backend

    @property
    def unlocked(self) -> bool:
        """Whether the vault is unlocked at this moment."""
        return self._current() is not None

    def close(self, reason: str = "close") -> None:
        """Lock the vault, if it is unlocked, because the app is stopping."""
        session = self._session
        if session is not None:
            self._end(session, reason)

    # -- the session ----------------------------------------------------------------

    def _bump(self) -> None:
        with self._cursor_lock:
            self._cursor += 1

    def _current(self) -> _Session | None:
        """The session, or ``None`` once its gate is closed.

        A gate is closed when its time has passed, or when a lock closed it
        and still waits for the rest (:meth:`_end`). Either way the session
        is ended here if that can be done without waiting; whoever holds the
        service's lock is not waited for, so that the state of a locked vault
        is answered at once.
        """
        session = self._session
        if session is not None and session.gate.closed:
            self._end(session, "timer", wait=False)
            return None
        return session

    def _unlocked(self) -> _Session:
        session = self._current()
        if session is None:
            raise _locked()
        return session

    def _owner(self, session: _Session) -> None:
        """Refuse what needs owner mode unless the passphrase was entered recently."""
        if self._clock() >= session.owner_until:
            raise ServiceError(403, "reauth_required", _ENTER_AGAIN)

    def _end(self, session: _Session, reason: str, *, wait: bool = True) -> None:
        """Lock: close the gate (which records it), stop listening for apps, close the store.

        The gate is closed first, and without the service's lock. That lock
        is held while a settings file of another program is put in place
        (:meth:`_outside_section`), and on a folder that does not answer the
        system may not return from that for a long time. The gate has a lock
        of its own, so it closes at once all the same: from then on every app
        is answered ``LOCKED`` and every call of the owner that needs an
        unlocked vault is refused. What is left (forgetting the session, the
        socket, the store) needs the service's lock and follows when it is
        free. With ``wait`` false this call does not wait for it: a later
        call, or the one that does wait, finishes the work.
        """
        self._stop_reader(session)  # first, and without a wait: the model reads nothing more
        # If the gate cannot record the lock it is locked all the same, and the next
        # unlock reports that this session did not end properly.
        with contextlib.suppress(WDVAError, OSError):
            session.gate.close(reason)
        if not self._lock.acquire(blocking=wait):
            return
        try:
            if self._session is not session:
                return
            self._session = None
            self._info = None
            if session.timer is not None:
                session.timer.cancel()
            session.link.stop()
            session.store.close()
        finally:
            self._lock.release()
        self._bump()

    def _timer_fired(self, session: _Session) -> None:
        with contextlib.suppress(Exception):  # a timer thread has nobody to report to
            self._end(session, "timer")

    def _begin(self, store: Store, hours: float) -> _Session:
        """Make an open store the unlocked vault: verify, build the gate, listen for apps."""
        feed = _Feed()

        def on_record(data: Mapping[str, Any]) -> None:
            feed.add(data)
            self._bump()

        try:
            try:
                store.ledger.replay()  # verifies the whole chain
            except LedgerError as exc:
                where = f" at entry #{exc.seq:,}" if exc.seq is not None else ""
                raise _unavailable(
                    f"The record of this vault does not verify{where}. Nothing was unlocked."
                ) from None
            try:
                policy = Policy.from_json(store.policy_json())
            except PolicyError:
                raise _unavailable(
                    "The settings stored in this vault cannot be read. Nothing was unlocked."
                ) from None
            for record in store.ledger.records():
                feed.add(record.data)
            feed.loaded()
            locks_at = self._clock() + timedelta(hours=hours)
            gate = Gate(
                store,
                served=served_set(policy),
                clock=self._clock,
                on_record=on_record,
                lock_at=locks_at,
            )
        except BaseException:
            store.close()
            raise
        link = LinkServer(self._backend, paths.socket_path(store.path), info=self._ping)
        try:
            link.start()
        except BaseException:
            try:
                gate.close("close")
            finally:
                store.close()
            raise
        now = gate.started.unlocked_at
        session = _Session(
            store=store,
            gate=gate,
            link=link,
            feed=feed,
            unlocked_at=now,
            locks_at=locks_at,
            owner_until=now + OWNER_MODE,
            trial_until=now + OWNER_MODE,
            verified_at=now,
            sdk=hostconfig.sdk_status(),
        )
        timer = threading.Timer(hours * 3600.0, self._timer_fired, args=(session,))
        timer.daemon = True
        session.timer = timer
        with self._interface_lock:  # read at each unlock; whatever it holds, the vault unlocks
            self._interface = _read_interface(paths.interface_path(self._path))
        with self._lock:
            self._session = session
            self._info = None
            self._answers = None  # looked up anew at the first state of this session
        timer.start()
        self._bump()
        return session

    def _claim_opening(self) -> None:
        with self._lock:
            if self._opening:
                raise ServiceError(409, "busy", "The vault is being unlocked right now.")
            self._opening = True

    def _ping(self) -> dict[str, Any]:
        """What a program that only asks whether the app is there is told. No document text."""
        session = self._session
        return {
            "app": brand.PRODUCT,
            "version": __version__,
            "pid": os.getpid(),
            "locks_at": None if session is None else _iso(session.locks_at),
        }

    def _refused(self, session: _Session, caller: Caller, code: str) -> None:
        """Note a call the gate refused, for the count of its entry in the activity list."""
        with contextlib.suppress(Exception):  # counting must never change an answer
            name = getattr(caller, "client", None)
            key = name if isinstance(name, str) and name in session.gate.served() else UNREGISTERED
            session.feed.refused((key, code), format_time(self._clock()))
        self._bump()

    @staticmethod
    def _serving(
        policy: Policy, kinds: str | None, paused: Iterable[str]
    ) -> tuple[str | None, frozenset[str], tuple[str, ...]]:
        """The choice of kinds and the pauses that hold under ``policy``, and who is answered."""
        if not (policy.client_names(True) and policy.client_names(False)):
            kinds = None  # one kind only: there is nothing to choose between
        held = frozenset(name for name in paused if name in policy.clients)
        return kinds, held, served_set(policy, kinds, held)

    def _answers_more(
        self, session: _Session, policy: Policy, kinds: str | None, paused: Iterable[str]
    ) -> bool:
        """Whether an app would be answered that is not answered now.

        That lets more leave, however it comes about: an app is no longer
        paused, another kind of app is chosen, or the last app of the kind
        that was answered is removed and the other kind takes its place.
        """
        answered = self._serving(policy, kinds, paused)[2]
        return not set(answered) <= set(session.gate.served())

    def _apply_serving(self, session: _Session, policy: Policy) -> None:
        """Tell the gate which names are answered, after the policy or the choice changed."""
        session.kinds, session.paused, answered = self._serving(
            policy, session.kinds, session.paused
        )
        session.gate.set_served(answered)

    def _change(
        self,
        session: _Session,
        new: Policy,
        *,
        by: str = "owner",
        always: bool = False,
        serve: bool = True,
    ) -> Policy:
        """Put a changed policy in force. One that lets more leave needs owner mode.

        ``by`` is recorded as what made the change. A policy that changes
        nothing writes no record, unless ``always`` asks for one: the record
        then says that something was done, or about to be done, outside the
        settings (see :meth:`connect_write`), and the settings in it are the
        ones that were in force. Without ``serve`` the gate is not told who
        is answered under the new policy: the names it answered go on being
        answered, and a name that is new is not answered yet. The caller then
        does that itself (:meth:`_apply_serving`) once it knows that the
        change stays.
        """
        old = session.gate.policy()
        if new.with_serial(old.serial) == old:
            if not always:
                return old
        elif widens(old, new) or self._answers_more(session, new, session.kinds, session.paused):
            self._owner(session)
        stored = session.gate.set_policy(new, by=by)
        if serve:
            self._apply_serving(session, stored)
        return stored

    # -- the three words about the interface: the page to open on, the first steps, the language

    def _keep_interface(
        self, view: str | None, setup: str | None, language: str | None, *, rest_stays: bool = False
    ) -> None:
        """Write the interface file and read it again. :class:`OSError` when it cannot be kept.

        With ``rest_stays`` a word that is ``None`` stays as the file last
        said. What it last said is taken inside the lock that the write
        holds, so two calls that each keep one word keep both, in whatever
        order they arrive. Without it the three words are written as given,
        and no language means none.
        """
        path = paths.interface_path(self._path)
        with self._interface_lock:
            if rest_stays:
                current = self._interface
                view = view or current["view"]
                setup = setup or current["setup"]
                language = language or current["language"]
            if view is None or setup is None:
                raise ValueError("the view and the state of setting up are always written")
            try:
                _write_interface(path, view, setup, language)
            finally:
                self._interface = _read_interface(path)
        self._bump()

    def _interface_at_start(self) -> None:
        """What a start writes for a vault that exists: the page it named, and a demo's setup.

        Without a page named on the command line nothing is written for a real
        vault. Where it cannot be written the app starts all the same, with
        what the file says. A language the file holds stays in it: no start
        chooses one, and none takes one away.
        """
        if self._start_view is None and not self._demo:
            return
        if not store_info(self._path).exists:
            return
        view = self._start_view or ("basic" if self._demo else self._interface["view"])
        setup = "done" if self._demo else self._interface["setup"]
        with contextlib.suppress(OSError):
            self._keep_interface(view, setup, self._interface["language"])

    @_translated
    def set_interface(
        self, *, view: str | None = None, setup: str | None = None, language: str | None = None
    ) -> JSONObject:
        """Keep the page to open on, that the first steps are done, or the language; the state.

        Works on a locked vault too, and needs no owner mode: it lets nothing
        leave and changes nothing that is sealed. ``setup`` can only be set to
        ``"done"``. A word that is not given stays as it was last read, so
        choosing a page never chooses a language, and a language that was
        chosen is never taken away again; two calls at the same moment that
        each give another word keep both. Nothing is written into the record.
        """
        if view is not None and view not in VIEWS:
            raise _invalid('The view is "basic" or "pro".')
        if setup is not None and setup != "done":
            raise _invalid('Setting up can only be marked "done".')
        if language is not None and language not in LANGUAGES:
            raise _invalid(_NOT_A_LANGUAGE)
        if view is None and setup is None and language is None:
            raise _invalid("Say which view or language to keep, or that setting up is done.")
        if not store_info(self._path).exists:
            raise _not_found("There is no vault here yet.")
        try:
            self._keep_interface(view, setup, language, rest_stays=True)
        except OSError as exc:
            reason = exc.strerror or "the file could not be written"
            raise _unavailable(
                f"The choice could not be kept: {reason[0].lower()}{reason[1:]}."
            ) from None
        return self.state()

    def language(self) -> str | None:
        """The language kept beside the vault: one of :data:`LANGUAGES`, or ``None``.

        ``None`` while the owner has chosen none, and while there is no vault
        here. It is the word the interface file held when it was last read. The
        server passes it on before a page is paired, so that the first screen
        can be in the kept language: this method therefore never fails, does
        nothing to the vault and says nothing but that one word, which lies
        beside the vault in a file that is neither sealed nor secret.
        """
        try:
            if self._session is None and not self._store_info(None).exists:
                return None
            word = self._interface["language"]
            return word if word in LANGUAGES else None
        except Exception:  # whatever went wrong, the page starts in the browser's language
            return None

    # -- state ------------------------------------------------------------------------

    def _store_info(self, session: _Session | None) -> StoreInfo:
        """What the directory shows without the key; remembered while nothing was appended."""
        if session is not None:
            key: Any = ("unlocked", session.gate.head())
        else:
            key = ("locked", int(time.monotonic() / _INFO_SECONDS))
        cached = self._info
        if cached is not None and cached[0] == key:
            return cached[1]
        info = store_info(self._path)
        self._info = (key, info)
        return info

    @_translated
    def state(self) -> JSONObject:
        """What the interface shows at a glance. Answers also when locked or without a store."""
        session = self._current()
        if session is not None:
            try:
                return self._unlocked_state(session)
            except GateError:
                # A gate that closed in the middle of this is a locked vault, whether or
                # not the rest of the lock is done.
                if self._session is session and not session.gate.closed:
                    raise
        return self._locked_state()

    def _base_state(self, info: StoreInfo) -> JSONObject:
        store: dict[str, Any] = {"exists": info.exists, "path": str(self._path)}
        if info.exists:
            store["sealed_files"] = info.sealed_files
            store["sealed_bytes"] = info.sealed_bytes
        with self._cursor_lock:
            cursor = self._cursor
        out: JSONObject = {
            "version": __version__,
            "demo": self._demo,
            "cursor": cursor,
            "store": store,
            "locked": True,
            "unlocked_at": None,
            "locks_at": None,
            "owner_mode_until": None,
            "trial": None,
            "answers": None,
            "encryption": None,
            "record": None,
            "serving": None,
            "today": None,
            "warnings": None,
            # Not sealed and not part of the vault: the page to open on and the language, and how to
            # start the app again.
            "interface": dict(self._interface) if info.exists else None,
            "launch": dict(self._launch),
        }
        if self._demo and self._demo_passphrase is not None:
            # Only the demo vault, whose documents are invented, has a passphrase that is shown.
            out["demo_passphrase"] = self._demo_passphrase
        return out

    def _locked_state(self) -> JSONObject:
        info = self._store_info(None)
        out = self._base_state(info)
        if info.exists:
            out["record"] = {
                "head_seq": info.head.seq if info.head is not None else 0,
                "head_hash": info.head.short if info.head is not None else "",
                "head_time": None,
                "verified": False,
                "verified_at": None,
                "previous_session": None,
            }
            out["warnings"] = []
        return out

    def _unlocked_state(self, session: _Session) -> JSONObject:
        gate = session.gate
        now = self._clock()
        policy = gate.policy()
        usage = gate.usage()
        waiting = gate.pending()
        granted = gate.approvals()
        documents = gate.documents()
        served = gate.served()
        head_seq, _, head_hash = gate.head().partition(":")

        owner = now < session.owner_until
        seen = (
            tuple((entry.client, entry.ref, entry.count) for entry in waiting),
            tuple((entry.client, entry.ref) for entry in granted),
            owner,
        )
        if seen != session.seen:
            session.seen = seen
            self._bump()

        info = self._store_info(session)
        out = self._base_state(info)
        releases = questions = refusals = 0
        earliest = format_time(now - DAY)  # record times are text that sorts by time
        with session.feed.lock:
            head_time = session.feed.items[-1]["time"] if session.feed.items else None
            for item in reversed(session.feed.items):
                if not isinstance(item["time"], str):
                    continue
                if item["time"] <= earliest:
                    break
                if item["kind"] == "release":
                    releases += 1
                elif item["kind"] == "question":
                    questions += 1
                elif item["kind"] == "refusal":
                    refusals += item["count"]
        collections = set(policy.collections) | {entry.collection for entry in documents}
        hosted, local = policy.client_names(True), policy.client_names(False)
        out.update(
            locked=False,
            unlocked_at=_iso(session.unlocked_at),
            locks_at=_iso(session.locks_at),
            owner_mode_until=_iso(session.owner_until),
            # Until when a trial question is answered, and how many were looked up since
            # the vault was unlocked and since the app was started: the one trace a trial
            # leaves. A lock begins the first number anew and leaves the second.
            trial={
                "until": _iso(session.trial_until),
                "questions": session.trial_questions,
                "since_start": self._trial_asked,
            },
            answers=answering.block(self._answer_facts(session), _iso(session.trial_until)),
            encryption={
                "cipher": "XChaCha20-Poly1305",
                "kdf": _kdf(info.scrypt_n),
                "documents": len(documents),
                "collections": len(collections),
                "characters": sum(entry.chars for entry in documents),
                "originals_kept": sum(1 for entry in documents if entry.original),
            },
            record={
                "head_seq": int(head_seq),
                "head_hash": head_hash,
                "head_time": head_time,
                "verified": session.verified,
                "verified_at": _iso(session.verified_at),
                "previous_session": gate.started.previous_session,
            },
            serving={
                "hosted": [name for name in served if name in hosted],
                "local": [name for name in served if name in local],
                "paused": sorted(session.paused),
                "choice_needed": choice_needed(policy, session.kinds),
                "kinds": self._kinds_in_force(policy, session),
            },
            today={
                "releases": releases,
                "characters": sum(pool.chars_day for pool in usage.pools.values()),
                "questions": questions,
                "refusals": refusals,
                "approvals_waiting": len(waiting),
            },
            warnings=self._warnings(session, policy, usage, info, documents, served),
        )
        return out

    @staticmethod
    def _kinds_in_force(policy: Policy, session: _Session) -> str:
        """Which kinds of apps the session answers: the owner's choice, or what follows without."""
        if session.kinds is not None:
            return session.kinds
        hosted, local = bool(policy.client_names(True)), bool(policy.client_names(False))
        if hosted:
            return HOSTED  # also when both are registered and nothing was chosen
        return LOCAL if local else "none"

    def _warnings(
        self,
        session: _Session,
        policy: Policy,
        usage: Usage,
        info: StoreInfo,
        documents: list[DocumentInfo],
        served: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        warnings: list[dict[str, Any]] = []

        def warn(code: str, text: str, detail: Iterable[str] = ()) -> None:
            warnings.append({"code": code, "text": text, "detail": list(detail)})

        if session.gate.started.previous_session == "unclean":
            warn(
                "previous_session_unclean",
                f"{brand.PRODUCT} did not lock the vault before it stopped last time.",
            )
        if kinds_served(policy, served) == BOTH:
            warn(
                "both_kinds_served",
                "Hosted apps and local apps are answered together. While they are, any program "
                "running as you, including a hosted app that can run commands, can call under "
                "a local app's name.",
            )
        if info.synced_folder is not None:
            warn(
                "synced_folder",
                "The vault lies in a folder that looks synchronised: its sealed files and "
                "their sizes are copied to a provider and to other devices.",
                [str(self._path)],
            )
        unreadable = [
            entry.title
            for entry in documents
            if entry.doc_id in usage.documents and not usage.documents[entry.doc_id].available
        ]
        if unreadable:
            warn(
                "documents_unavailable",
                f"{_count(len(unreadable), 'document')} cannot be read and "
                f"{'is' if len(unreadable) == 1 else 'are'} left out of every search.",
                unreadable,
            )
        problem = connect_problem(session.sdk)
        if problem is not None:
            code, words, command = problem
            warn(code, f"Apps {words}", command)
        return warnings

    # -- creating, unlocking, locking ---------------------------------------------------

    def _hours(self, hours: float | None) -> float:
        if hours is None:
            return self._default_hours
        if isinstance(hours, bool) or not isinstance(hours, (int, float)):
            raise _invalid("The time until the vault locks itself must be a number of hours.")
        if not MIN_HOURS <= hours <= MAX_HOURS:
            raise _invalid(
                f"The vault can stay unlocked for {MIN_HOURS} to {MAX_HOURS:g} hours at a time."
            )
        return float(hours)

    def _socket_fits(self) -> None:
        try:
            paths.check_socket_path(self._path)
        except GateError:
            raise _invalid(
                "The path of the vault is too long for the local socket that apps connect "
                "to. Choose a shorter place for it."
            ) from None

    @_translated
    def create_store(self, *, passphrase: str, language: str | None = None) -> JSONObject:
        """Create the store, unlock it and return the state.

        ``language`` is the language the owner chose on the page before there
        was a vault to keep it beside; it is checked before anything is made
        and then kept in the interface file. Without it no language is kept.
        """
        if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_CHARS:
            raise _invalid(f"A passphrase needs at least {MIN_PASSPHRASE_CHARS} characters.")
        if language is not None and language not in LANGUAGES:
            raise _invalid(_NOT_A_LANGUAGE)
        exists = ServiceError(409, "conflict", "A vault exists already at this place.")
        if self._session is not None or store_info(self._path).exists:
            raise exists
        self._socket_fits()
        self._claim_opening()
        try:
            try:
                store = init_store(
                    self._path,
                    passphrase=passphrase,
                    scrypt_n=self._scrypt_n,
                    policy=default_policy().to_json(),
                    clock=self._clock,
                )
            except FileExistsError:
                if store_info(self._path).exists:
                    raise exists from None
                raise ServiceError(
                    409, "conflict", "The folder for the vault is not empty. Choose another place."
                ) from None
            except StoreLocationError as exc:
                raise _invalid(_sentence(_vault_words(str(exc)))) from None
            # A new vault starts in the everyday view, with setting up still to do, and in
            # the language the request named, if it named one: what a file left in this
            # place says counts for nothing. A vault whose file could not be written is
            # shown like one from before.
            with contextlib.suppress(OSError):
                self._keep_interface(self._start_view or "basic", "open", language)
            self._begin(store, self._default_hours)
        finally:
            self._opening = False
        return self.state()

    @_translated
    def unlock(self, *, passphrase: str, hours: float | None = None) -> JSONObject:
        """Unlock the store, for ``hours`` or the app's default, and return the state.

        Unlocking a vault that is unlocked already checks the passphrase and
        renews owner mode and the trial's permission; nothing else changes.
        """
        wanted = self._hours(hours)
        if self._current() is not None:
            self.reauth(passphrase=passphrase)
            return self.state()
        ending = self._session
        if ending is not None:
            # Its gate is closed and the rest of the lock still waits: the vault cannot be
            # opened before the store of that session is closed.
            self._end(ending, "timer")
        if not store_info(self._path).exists:
            raise _not_found("There is no vault here yet.")
        self._socket_fits()
        self._claim_opening()
        try:
            # The lock comes first and the passphrase after it: nothing is stretched
            # for a vault that another program has open.
            lock = take_lock(self._path)
            try:
                store = open_store(self._path, passphrase=passphrase, lock=lock, clock=self._clock)
            except ValueError:  # an empty passphrase
                raise WrongKeyError("no passphrase") from None
            self._begin(store, wanted)
        finally:
            self._opening = False
        return self.state()

    @_translated
    def lock(self) -> JSONObject:
        """Lock the store and return the state. Locking a locked vault changes nothing.

        The gate is closed at once, whatever else the app is doing: from that
        moment apps are answered ``LOCKED`` and :meth:`state` says so. This
        call returns when the session has ended, which waits for a settings
        file that is just being put in place.
        """
        session = self._session
        if session is not None:
            self._end(session, "lock-command")
        return self.state()

    @_translated
    def reauth(self, *, passphrase: str, scope: str | None = None) -> JSONObject:
        """Check the passphrase again; what needs it is then accepted for a while.

        Without ``scope`` this begins owner mode anew, and with it the trial's
        permission: changes that let more leave, a write into another
        program's settings file and trial questions are accepted for ten
        minutes. With ``scope="trial"`` only the trial's
        permission begins anew and owner mode stays where it was, so that the
        passphrase entered for a question does not open ten minutes in which
        a widening change goes through. No other scope exists. The answer
        says until when each of the two holds.
        """
        if scope is not None and scope != _TRIAL_SCOPE:
            raise _invalid('The scope is "trial", or it is left out.')
        session = self._unlocked()
        if not isinstance(passphrase, str):
            raise WrongKeyError("wrong passphrase")
        # Each check holds the memory that stretching a passphrase takes, so checks
        # that arrive together wait for one another instead of adding up.
        with self._checking:
            right = session.store.check_passphrase(passphrase)
        if not right:
            raise WrongKeyError("wrong passphrase")
        with self._lock:
            until = self._clock() + OWNER_MODE
            session.trial_until = until
            if scope is None:
                session.owner_until = until
        self._bump()
        return {
            "owner_mode_until": _iso(session.owner_until),
            "trial_until": _iso(session.trial_until),
        }

    @_translated
    def set_serving(
        self, *, kinds: str | None = None, paused: list[str] | None = None
    ) -> JSONObject:
        """Choose which kinds of apps are answered and which apps are paused; return the state.

        Answering both kinds needs owner mode, and so does every choice after
        which an app is answered that was not answered before: taking an app
        out of the paused ones, or choosing the other kind. Pausing, and a
        choice that only takes away, do not.
        """
        session = self._unlocked()
        if kinds is not None and kinds not in (HOSTED, LOCAL, BOTH):
            raise _invalid('Choose "hosted", "local" or "both".')
        if paused is not None and not all(isinstance(name, str) for name in paused):
            raise _invalid("The paused apps must be given as a list of names.")
        with self._lock:
            policy = session.gate.policy()
            chosen = session.kinds if kinds is None else kinds
            held = session.paused if paused is None else frozenset(paused)
            if (kinds == BOTH and session.kinds != BOTH) or self._answers_more(
                session, policy, chosen, held
            ):
                self._owner(session)
            session.kinds, session.paused = chosen, held
            self._apply_serving(session, policy)
        self._bump()
        return self.state()

    @_translated
    def verify(self) -> JSONObject:
        """Read and verify every record again, now, and say what was found."""
        session = self._unlocked()
        started = time.monotonic()
        try:
            head = session.store.ledger.verify()
        except LedgerError as exc:
            if session.store.closed:
                raise _locked() from None
            session.verified = False
            session.verified_at = self._clock()
            self._bump()
            return {
                "verified": False,
                "first_bad": exc.seq,
                "message": "The record does not verify"
                + (f" at entry #{exc.seq:,}." if exc.seq is not None else "."),
            }
        session.verified = True
        session.verified_at = self._clock()
        self._bump()
        return {
            "verified": True,
            "head_seq": head.seq,
            "head_hash": head.short,
            "records": head.seq,
            "seconds": round(time.monotonic() - started, 2),
        }

    # -- activity -----------------------------------------------------------------------

    @_translated
    def activity(
        self,
        *,
        limit: int | None = None,
        before: int | None = None,
        app: str | None = None,
        kind: str | None = None,
    ) -> JSONObject:
        """A page of the record, newest first."""
        session = self._unlocked()
        size = _DEFAULT_PAGE if limit is None else limit
        if type(size) is not int or not 1 <= size <= _MAX_PAGE:
            raise _invalid(f"A page holds 1 to {_MAX_PAGE} entries.")
        if before is not None and type(before) is not int:
            raise _invalid("The entry to continue from must be a number.")
        if kind is not None and kind not in ACTIVITY_KINDS:
            raise _invalid("There is no such kind of entry.")
        page: list[dict[str, Any]] = []
        more = False
        with session.feed.lock:
            for item in reversed(session.feed.items):
                if before is not None and item["seq"] >= before:
                    continue
                if kind is not None and item["kind"] != kind:
                    continue
                if app is not None and item["app"] != app:
                    continue
                if len(page) == size:
                    more = True
                    break
                page.append(_public(item))
        return {"items": page, "next_before": page[-1]["seq"] if more and page else None}

    @_translated
    def activity_detail(self, *, seq: int) -> JSONObject:
        """One record in full, with the exact text of a release."""
        session = self._unlocked()
        with session.feed.lock:
            found = session.feed.find(seq) if type(seq) is int else None
            item = None if found is None else _public(found)
            details = [] if found is None else [list(pair) for pair in found["_details"]]
        if item is None:
            raise _not_found("The record has no entry with that number.")
        try:
            record = session.store.ledger.read(seq)
        except LedgerError:
            if session.store.closed:
                raise _locked() from None
            raise _not_found("That entry cannot be read from the record.") from None
        data = record.data
        released = record.kind == "release"
        claimed = _mapping(data.get("claimed"))
        if item["kind"] == "refusal":
            details.append(["calls", f"{item['count']:,}"])
        text = data.get("text") if released else None
        query = data.get("query")
        if not isinstance(query, str):
            # A call that was refused before its query was looked at keeps it as an argument.
            query = _mapping(data.get("args")).get("query")
        protocol = claimed.get("protocol")
        transport = data.get("transport")
        item.update(
            text=text if isinstance(text, str) else None,
            query=query if isinstance(query, str) else None,
            claimed=_spoken(claimed),
            protocol=protocol if isinstance(protocol, str) and protocol else None,
            transport=transport if isinstance(transport, str) else None,
            client_seq=_whole(data.get("client_seq")),
            record_hash=record.sha256[:16],
            previous_hash=record.prev[:16],
            rule=data.get("rule") if isinstance(data.get("rule"), str) else None,
            details=details,
        )
        return item

    # -- approvals ----------------------------------------------------------------------

    @_translated
    def approvals(self) -> JSONObject:
        """The passages waiting for the owner and the approvals not yet used."""
        session = self._unlocked()
        gate = session.gate
        allowance = gate.policy().per_document
        waiting: list[dict[str, Any]] = []
        for entry in gate.pending():
            try:
                preview = gate.preview(entry.client, entry.ref)
            except UnknownPassageError:
                continue  # gone since the list was read
            waiting.append(
                {
                    "app": preview.client,
                    "destination": preview.destination,
                    "hosted": preview.hosted,
                    "claimed": preview.claimed,
                    "ref": preview.ref,
                    "collection": preview.collection,
                    "title": preview.title,
                    "passage": preview.passage,
                    "passages": preview.passages,
                    "first_asked": _iso(entry.first_at),
                    "last_asked": _iso(entry.last_at),
                    "times_asked": entry.count,
                    "mode": preview.mode,
                    "inside_free_allowance": not preview.needs_approval,
                    "fits_limits": preview.fits_limits,
                    "body": preview.body,
                    "body_sha256": preview.body_sha256,
                    "characters": len(preview.body),
                    "result_characters": preview.result_chars,
                    "document": {
                        "characters": preview.doc_chars,
                        "released": preview.doc_released,
                        "after": preview.doc_after,
                        "free": allowance.free_allowance(preview.doc_chars),
                        "to": f"{preview.pool} apps",
                    },
                    "today": {
                        "used": preview.client_day_used,
                        "limit": preview.client_day_limit,
                    },
                }
            )
        granted: list[dict[str, Any]] = []
        for approval in gate.approvals():
            doc_id, _, number = approval.ref.partition(".")
            known = session.feed.document(doc_id)
            granted.append(
                {
                    "app": approval.client,
                    "ref": approval.ref,
                    "valid_until": _iso(approval.valid_until),
                    "title": None if known is None else known.title,
                    "collection": None if known is None else known.collection,
                    "passage": int(number) if number.isdigit() else None,
                    "passages": None if known is None else known.passages,
                    "withdrawable": True,
                }
            )
        return {"waiting": waiting, "granted": granted}

    @_translated
    def release(self, *, app: str, ref: str, body_sha256: str) -> JSONObject:
        """Approve one passage for one app, once, if its text is still the one shown."""
        session = self._unlocked()
        valid_until = session.gate.approve(app, ref, body_sha256)
        self._bump()
        return {"valid_until": _iso(valid_until)}

    @_translated
    def dismiss(self, *, app: str, ref: str) -> JSONObject:
        """Take one waiting passage off the list, or withdraw an approval that was not used."""
        session = self._unlocked()
        session.gate.dismiss(app, ref)
        self._bump()
        return {}

    # -- the trial ----------------------------------------------------------------------

    def _trial_allowed(self, session: _Session, now: datetime) -> None:
        """Refuse a question that may not be asked now. Changes nothing but the old times.

        The permission comes first and the count of the last minute second.
        Both are decided before the question is looked at, so a caller that is
        refused learns nothing from the answer or from how long it takes.
        Whoever calls holds the service's lock.
        """
        if now >= session.trial_until:
            raise ServiceError(403, "trial_reauth_required", _ENTER_AGAIN)
        times = session.trial_times
        while times and times[0] <= now - _TRIAL_WINDOW:
            times.popleft()
        # A clock that was set back must not make room: every time kept counts.
        if len(times) >= TRIAL_PER_MINUTE:
            raise ServiceError(429, "too_many", "Wait a moment before the next question.")

    def _trial_counted(self, session: _Session, now: datetime) -> None:
        """Count one question that was let through. Whoever calls holds the service's lock."""
        session.trial_times.append(now)
        session.trial_questions += 1
        self._trial_asked += 1

    def _trial(self, session: _Session) -> None:
        """Let one trial question through, and count it; refuse it where it may not be asked.

        A trial and a question to the model share the permission, the window
        of a minute and the two counts.
        """
        with self._lock:
            now = self._clock()
            self._trial_allowed(session, now)
            self._trial_counted(session, now)

    @_translated
    def try_question(self, *, question: str) -> JSONObject:
        """The one passage an app would be given for the owner's own question. Records nothing.

        The search is the one an app set to "ask me each time" gets, over
        every collection, and the passage is the text an approval for it
        would show: ``{"found": True, "passage": {...}}``, or ``{"found":
        False, "reason": ...}`` with ``"no_documents"``, ``"no_words"`` or
        ``"no_match"``. The passage carries its text, the document's title,
        which words of the question found it, which registered apps could ask
        for the document's collection and in which mode, and how many
        collections the vault has. It carries no ref and no collection name.

        It is a trial: no app is involved, nothing leaves, nothing is written
        into the record or counted against a limit, and no passage waits or
        is approved because of it. Neither the question nor the answer is
        kept. The question is counted, since the unlock and since the app was
        started (the state's ``trial``), and a lock does not take the second
        number away. So it has a condition of its own: the passphrase entered
        within the last ten minutes (:meth:`reauth` with ``scope="trial"``
        renews that and nothing else), and at most :data:`TRIAL_PER_MINUTE`
        questions in a minute. The checks come in a fixed order, and the
        first that fails answers: the question, an unlocked vault, the
        permission, the count; only then is the index touched.
        """
        asked = question.strip() if isinstance(question, str) else ""
        if not asked:
            raise _invalid("Ask a question.")
        session = self._unlocked()
        self._trial(session)
        with self._lock:  # no change of the settings between the search and what is said of them
            found, reason = session.gate.owner_search(asked)
            if found is None:
                return {"found": False, "reason": reason}
            policy = session.gate.policy()
            collections = set(policy.collections)
            collections.update(entry.collection for entry in session.gate.documents())
        apps = []
        for name in policy.clients:
            mode = policy.effective_grant(name, found.collection)
            if mode is not None:
                apps.append({"name": name, "mode": mode})
        return {
            "found": True,
            "passage": {
                "title": found.title,
                "passage": found.passage,
                "passages": found.passages,
                "body": found.body,
                "characters": len(found.body),
                "replaced": found.replaced,
                "words": list(found.words),
                "apps": apps,
                "groups": len(collections),
            },
        }

    # -- the owner's own question to the model ------------------------------------------

    def _answer_facts(self, session: _Session) -> answering.Facts:
        """What holds for answers on this computer, as this session sees it.

        Looked up at most every few seconds, and never under the service's
        lock: the look can start a program (the one in which the model's
        process says what engine it finds). While answers are not ready the
        engine is looked at again at most once a minute, so that an install
        made while the app runs is seen without a restart. Whoever arrives
        while another call is looking takes what was found last.
        """
        now = time.monotonic()
        kept = self._answers
        stale = kept is None or now - kept[0] >= answering.FACTS_SECONDS
        if stale and self._answers_lock.acquire(blocking=kept is None):
            try:
                kept = self._look_at_answers(now)
            finally:
                self._answers_lock.release()
        if kept is None:  # cannot be: without a value the lock above was waited for
            kept = self._look_at_answers(now)
        found = kept[1]
        if (
            found.state == answering.READY
            and found.file is not None
            and self._file_refused(session, found.file)
        ):
            return replace(found, state="wrong_file")
        return found

    @staticmethod
    def _file_refused(session: _Session, file: Path) -> bool:
        """Whether the model's process refused these very bytes of the file in this session."""
        bad = session.bad_files.get(str(file))
        if bad is None:
            return False
        if _size_and_time(file) == bad:
            return True
        session.bad_files.pop(str(file), None)
        return False

    def _for_language(
        self, session: _Session, found: answering.Facts, asked: str, bodies: list[str]
    ) -> tuple[answering.Facts, str]:
        """The question's language, and the facts with the row that answers it in that language.

        A row of the question's own language whose file the model's process
        refused in this session does not answer; the row for English does. The
        model is told to answer in the question's language either way.
        """
        spoken = language.question_language(asked, bodies)
        chosen = found.for_language(spoken)
        if chosen is found or chosen.file is None or self._file_refused(session, chosen.file):
            return found, spoken
        return chosen, spoken

    def _look_at_answers(self, now: float) -> tuple[float, answering.Facts]:
        kept = self._answers
        if kept is not None and now - kept[0] < answering.FACTS_SECONDS:
            return kept  # another call looked while this one waited
        if (
            kept is not None
            and kept[1].state != answering.READY
            and now - self._engine_asked >= answering.ENGINE_SECONDS
        ):
            self._engine_asked = now
            answering.forget_engine()
        try:
            found = answering.facts(demo=self._demo)
        except Exception:  # whatever the look ran into, the state of the vault is still answered
            found = answering.Facts("no_engine", None, None, None, None, None, None, True, 0)
        kept = (time.monotonic(), found)
        self._answers = kept
        return kept

    def _burial(self) -> threading.Event:
        """Note that a process is ending; called under the session's guard as it is taken.

        The next process the service starts waits until the event is set.
        """
        burial = threading.Event()
        self._burying.add(burial)
        return burial

    def _buried(self, burial: threading.Event) -> None:
        burial.set()
        self._burying.discard(burial)

    def _end_reader(self, reader: reading.ReaderProcess, burial: threading.Event) -> None:
        """End the model's process and wait until it is gone, then say so."""
        try:
            reader.kill()
            with contextlib.suppress(Exception):  # it is ended whatever its pipes say
                reader.close()
        finally:
            self._buried(burial)

    def _bury_reader(self, reader: reading.ReaderProcess, burial: threading.Event) -> None:
        """End the model's process at once and without a wait; a thread of its own buries it.

        ``burial`` was noted when the process was taken from the session; the
        next process the service starts waits until it is set.
        """
        reader.kill()
        thread = threading.Thread(
            target=self._end_reader, args=(reader, burial), name="answer-end", daemon=True
        )
        try:
            thread.start()
        except RuntimeError:  # no thread to be had: it is ended all the same
            self._buried(burial)

    def _stop_reader(self, session: _Session) -> None:
        """The end of a session for the model: its process ended, every question forgotten.

        Waits for nothing, and may be called twice. From here on nothing is
        started for this session and no answer is kept for it.
        """
        with session.reader_guard:
            session.reader_closed = True
            reader, session.reader = session.reader, None
            burial = None if reader is None else self._burial()
            timers = [entry.timer for entry in session.asks.values()]
            timers.append(session.reader_idle)
            for entry in session.asks.values():
                entry.card = None
            session.asks.clear()
            session.asking = None
            session.reader_idle = None
            session.reader_for = None
        for timer in timers:
            if timer is not None:
                timer.cancel()
        if reader is not None and burial is not None:
            self._bury_reader(reader, burial)

    def _drop_ask(self, session: _Session, ask_id: str, entry: _Ask) -> None:
        """A timer's work: a finished answer that nobody fetched is dropped."""
        with session.reader_guard:
            if session.asks.get(ask_id) is entry:
                del session.asks[ask_id]
            entry.card = None

    def _reader_idle(self, session: _Session, reader: reading.ReaderProcess) -> None:
        """A timer's work: the model's process had no question for a while and is ended."""
        with session.reader_guard:
            if session.reader is not reader or session.asking is not None:
                return
            session.reader = None
            session.reader_idle = None
            # A question that comes now waits until this process is gone.
            burial = self._burial()
        try:
            with contextlib.suppress(Exception):  # a timer thread has nobody to report to
                reader.close()
        finally:
            self._buried(burial)

    @_translated
    def ask_question(self, *, question: str) -> JSONObject:
        """Give the owner's question to the model on this computer: ``{"id": ...}``.

        The passages a search finds for the question, three at most, are read
        by a small model in a process of its own, and :meth:`ask_result` hands
        out what it wrote, once. A search that finds nothing is finished at
        once and starts no process.

        The checks come in a fixed order, the first that fails answers, and
        all of them before the index is touched: the question; an unlocked
        vault; the permission of a trial question (the passphrase within the
        last ten minutes, 403 ``trial_reauth_required``); at most
        :data:`TRIAL_PER_MINUTE` questions and trials together in a minute
        (429); answers ready on this computer (409 ``answers_not_ready``, with
        the state's word as the reason); no other question under way (409
        ``busy``). A question that is refused is not counted.

        Nothing is recorded, counted against a limit, put on the waiting list
        or approved, and nothing leaves this computer. The question is counted
        as a trial is. Neither the question, a passage nor the answer is kept
        beyond the result, which is dropped when it is fetched, when it is
        stopped, two minutes after it was finished, or when the vault locks.
        No lock of the app is held while the model works.
        """
        asked = question.strip() if isinstance(question, str) else ""
        if not asked:
            raise _invalid("Ask a question.")
        session = self._unlocked()
        # The permission and the count come before readiness is looked at,
        # which can start the model's process with --check; they are asked
        # again below, under the same lock as the count.
        with self._lock:
            self._trial_allowed(session, self._clock())
        found = self._answer_facts(session)
        row, file = found.row, found.file
        ask_id = secrets.token_hex(8)
        entry = _Ask(began=time.monotonic())
        with self._lock:  # two questions at the same moment are let through one by one
            now = self._clock()
            self._trial_allowed(session, now)
            if found.state != answering.READY or row is None or file is None:
                raise ServiceError(
                    409, "answers_not_ready", "Answers are not ready on this computer.", found.state
                )
            with session.reader_guard:
                if session.reader_closed:
                    raise _locked()
                if session.asking is not None:
                    raise ServiceError(409, "busy", "The model is busy with another question.")
            self._trial_counted(session, now)
            passages, reason, rarity = session.gate.owner_passages(asked)
            listed = session.gate.owner_listed()
            # The question's language decides which model answers it (decision P2).
            found, spoken = self._for_language(
                session, found, asked, [one.body for one in passages]
            )
            row, file = found.row, found.file
            if row is None or file is None:  # cannot be: a row for a language has its file
                raise ServiceError(
                    409, "answers_not_ready", "Answers are not ready on this computer.", found.state
                )
            with session.reader_guard:
                if session.reader_closed:
                    raise _locked()
                session.asks[ask_id] = entry
                if passages:
                    reader = session.reader
                    loaded = reader is not None and session.reader_for == (row.id, str(file))
                    entry.state = "writing" if loaded else "loading"
                    session.asking = ask_id
        if not passages:
            result = answering.not_answered(
                "none", reason, found, seconds=0.0, trial_until=_iso(session.trial_until)
            )
            self._finish(session, ask_id, entry, result)
            return {"id": ask_id}
        work = threading.Thread(
            target=self._answer,
            args=(
                session,
                ask_id,
                entry,
                found,
                row,
                file,
                asked,
                spoken,
                passages,
                listed,
                rarity,
            ),
            name="answer-work",
            daemon=True,
        )
        try:
            work.start()
        except RuntimeError:
            with session.reader_guard:
                if session.asks.get(ask_id) is entry:
                    del session.asks[ask_id]
                    session.asking = None
            raise _unavailable("The model cannot be started right now.") from None
        return {"id": ask_id}

    def _answer(
        self,
        session: _Session,
        ask_id: str,
        entry: _Ask,
        found: answering.Facts,
        row: Row,
        file: Path,
        asked: str,
        spoken: str,
        passages: list[OwnerPassage],
        listed: ListedStrings,
        rarity: Rarity | None,
    ) -> None:
        """The work of one question, in a thread of its own. Holds no lock while it waits.

        Whatever goes wrong becomes one word of the result; nothing of an
        error's text is kept or printed, because it could quote a prompt.
        After a failure the model's process is ended and forgotten, and the
        next question starts a new one.
        """
        deadline = entry.began + answering.ASK_SECONDS
        reader: reading.ReaderProcess | None = None
        result: JSONObject | None = None
        why = "stopped"
        try:
            reader = self._reader_for(session, ask_id, entry, found, row, file, deadline)
            if reader is None:
                return  # the session ended or the question was stopped
            result = self._written(
                session,
                reader,
                entry,
                found,
                row,
                asked,
                spoken,
                passages,
                listed,
                rarity,
                deadline,
            )
        except reading.ReaderTimeout:
            why = "slow"
        except reading.ReaderRefused as refusal:
            why = {"out_of_memory": "memory", "bad_file": "wrong_file"}.get(refusal.code, "stopped")
        except Exception:  # noqa: S110 - the one word "stopped" is all that is said of it
            pass
        if result is None:
            refused = _size_and_time(file) if why == "wrong_file" else None
            burial: threading.Event | None = None
            with session.reader_guard:
                # While this question is the one under way, the process is this thread's.
                if session.asking == ask_id and not session.reader_closed:
                    reader, session.reader = session.reader, None
                    session.reader_for = None
                    if reader is not None:
                        # A question that a stop lets in now waits until it is gone.
                        burial = self._burial()
                    if refused is not None:
                        session.bad_files[str(file)] = refused
                else:
                    reader = None  # a stop or a lock has taken and ended it
            if reader is not None and burial is not None:
                self._end_reader(reader, burial)
            result = answering.not_answered(
                "failed",
                why,
                found,
                seconds=time.monotonic() - entry.began,
                trial_until=_iso(session.trial_until),
            )
        with contextlib.suppress(Exception):  # a thread of its own has nobody to report to
            self._finish(session, ask_id, entry, result)

    def _reader_for(
        self,
        session: _Session,
        ask_id: str,
        entry: _Ask,
        found: answering.Facts,
        row: Row,
        file: Path,
        deadline: float,
    ) -> reading.ReaderProcess | None:
        """The model's process with the row's file loaded; started and loaded if need be.

        A question for another row than the one loaded (one in the other
        language, decision P2.4) ends the old process and waits until it is gone
        before the new one starts, so that two models never hold memory at
        once (decision Q6). The wait is this thread's: no lock is held during
        it, so a lock or a stop goes through at once, and the new process,
        which is kept in the session before it starts, is ended by them and
        never starts.
        """
        wanted = (row.id, str(file))
        old: reading.ReaderProcess | None = None
        burial: threading.Event | None = None
        with session.reader_guard:
            if session.reader_closed or session.asks.get(ask_id) is not entry:
                return None
            idle, session.reader_idle = session.reader_idle, None
            reader = session.reader
            fresh = reader is None or session.reader_for != wanted or not reader.alive()
            if reader is None or fresh:
                old = reader
                if old is not None:
                    # A question that comes while this one ends the old process waits too.
                    burial = self._burial()
                # Kept before it is started, so that a lock at any moment finds and ends it.
                reader = reading.ReaderProcess(engine=found.engine, file_limit=found.file_limit)
                session.reader = reader
                session.reader_for = wanted
            entry.state = "loading" if fresh else "writing"
        if idle is not None:
            idle.cancel()
        if old is not None and burial is not None:
            # Waits for the process: it is gone before the next one starts.
            self._end_reader(old, burial)
        if fresh:
            for burying in list(self._burying):  # one that a stop, a failure or an idle end ended
                if not burying.wait(timeout=_left(deadline)):
                    # Never a second process beside one that is still ending: this
                    # question is slow instead, and the next one waits again.
                    raise reading.ReaderTimeout
            reader.start()
            reader.load(row, file, engine_line=found.engine_line, timeout=_left(deadline))
            with session.reader_guard:
                if session.asks.get(ask_id) is entry and entry.card is None:
                    entry.state = "writing"
        return reader

    def _written(
        self,
        session: _Session,
        reader: reading.ReaderProcess,
        entry: _Ask,
        found: answering.Facts,
        row: Row,
        asked: str,
        spoken: str,
        passages: list[OwnerPassage],
        listed: ListedStrings,
        rarity: Rarity | None,
        deadline: float,
    ) -> JSONObject | None:
        """Ask the model and look at what it wrote: the card's data, or ``None`` for no answer.

        The model is told to answer in ``spoken``, the question's language
        (decision Q4). Whatever words it declines in, the card of a decline
        holds none of them: the page says it in its own words and language.
        """
        read = list(passages)
        while True:
            pieces = answer_rules.build_prompt(
                row, asked, [one.body for one in read], listed=listed, language=spoken
            )
            try:
                reply = reader.answer(
                    pieces,
                    max_new_tokens=row.decoding.max_new_tokens,
                    repeat_penalty=row.decoding.repeat_penalty,
                    ends=row.prompt.ends,
                    timeout=_left(deadline),
                )
                break
            except reading.ReaderRefused as refusal:
                # A prompt longer than the model reads at once: ask again with one passage
                # fewer, down to one.
                if refusal.code != "bad_request" or len(read) == 1:
                    raise
                read.pop()
        text, written = reply.get("text"), reply.get("markers_written")
        if not isinstance(text, str) or not isinstance(written, list):
            return None
        examined = answer_rules.examine(
            text,
            asked,
            [answer_rules.Passage(one.body, one.doc_id, one.passage) for one in read],
            row,
            cut=reply.get("cut") is True,
            marker_in_text=reply.get("marker_in_text") is True,
            markers_written=[str(name) for name in written],
            listed=listed,
            rarity=rarity,
        )
        if examined.kind == "failed":
            return None
        return answering.card(
            examined,
            read,
            found,
            seconds=time.monotonic() - entry.began,
            trial_until=_iso(session.trial_until),
        )

    def _finish(self, session: _Session, ask_id: str, entry: _Ask, result: JSONObject) -> None:
        """Keep a result for whoever asked, unless nobody may have it any more.

        A result that arrives after the vault locked, after its question was
        stopped or in a session that has ended is dropped here: it is kept
        nowhere. One that is kept is dropped by a timer if nobody fetches it.
        """
        # The gate has a lock of its own, so it is asked before the guard is taken.
        if session.gate.closed:
            self._end(session, "timer", wait=False)
            return
        kept = threading.Timer(
            answering.KEPT_SECONDS, self._drop_ask, args=(session, ask_id, entry)
        )
        kept.daemon = True
        with session.reader_guard:
            if session.reader_closed or session.asks.get(ask_id) is not entry:
                return
            entry.card = result
            entry.state = "done"
            entry.timer = kept
            if session.asking == ask_id:
                session.asking = None
            reader = session.reader
            if reader is not None and session.reader_idle is None:
                idle = threading.Timer(
                    answering.IDLE_SECONDS, self._reader_idle, args=(session, reader)
                )
                idle.daemon = True
                session.reader_idle = idle
                idle.start()
            kept.start()

    @_translated
    def ask_result(self, *, id: str) -> JSONObject:
        """How far a question to the model is, or its result, which is handed out once.

        While the model works: ``{"state": "loading" or "writing", "seconds":
        n}``, with the whole seconds since the question was accepted. Then
        ``{"state": "done", "kind": ...}`` with the kinds ``"answer"``,
        ``"declined"``, ``"none"`` (the search found nothing: ``reason``) and
        ``"failed"`` (``why``); after that the id is unknown. An id that never
        existed, was fetched, stopped or dropped, or is of an earlier session
        is 404. While the session is being ended the answer is 409 ``locked``,
        as it is once the vault is locked. The permission is not asked again here.
        """
        if not isinstance(id, str) or not id:
            raise _invalid("Say which answer is meant.")
        session = self._unlocked()
        with session.reader_guard:
            if session.reader_closed:
                # The session is being ended, and the vault is locked a moment later: the
                # page that asked is told so, and says what became of its question.
                raise _locked()
            entry = session.asks.get(id)
            if entry is None:
                raise _not_found("That answer is no longer there.")
            result = entry.card
            if result is None:
                return {"state": entry.state, "seconds": int(time.monotonic() - entry.began)}
            del session.asks[id]
            entry.card = None
            timer = entry.timer
        if timer is not None:
            timer.cancel()
        return result

    @_translated
    def ask_stop(self, *, id: str) -> JSONObject:
        """Stop a question to the model and drop it. An id that is not there is no error.

        If the model was working on it, its process is ended at once; the next
        question starts a new one.
        """
        if not isinstance(id, str) or not id:
            raise _invalid("Say which answer is meant.")
        session = self._unlocked()
        reader: reading.ReaderProcess | None = None
        burial: threading.Event | None = None
        with session.reader_guard:
            entry = session.asks.pop(id, None)
            timer = None if entry is None else entry.timer
            if entry is not None:
                entry.card = None
            if entry is not None and session.asking == id:
                session.asking = None
                reader, session.reader = session.reader, None
                session.reader_for = None
                if reader is not None:
                    # Noted before the guard is let go: the next question waits for it.
                    burial = self._burial()
        if timer is not None:
            timer.cancel()
        if reader is not None and burial is not None:
            self._bury_reader(reader, burial)
        return {}

    # -- documents ----------------------------------------------------------------------

    @staticmethod
    def _document_view(info: DocumentInfo, usage: Usage) -> dict[str, Any]:
        used = usage.documents.get(info.doc_id)
        released = dict.fromkeys(POOLS, 0) if used is None else dict(used.released)
        return {
            "id": info.doc_id,
            "title": info.title,
            "passages": info.passages,
            "characters": info.chars,
            "added": _iso(info.added),
            "original_kept": info.original,
            "released": released,
        }

    def _collection_views(self, session: _Session) -> list[dict[str, Any]]:
        policy = session.gate.policy()
        usage = session.gate.usage()
        documents = session.gate.documents()
        names = list(policy.collections)
        names.extend(sorted({d.collection for d in documents} - set(policy.collections)))
        views: list[dict[str, Any]] = []
        for name in names:
            entry = policy.collections.get(name)
            held = [info for info in documents if info.collection == name]
            views.append(
                {
                    "name": name,
                    "note": "" if entry is None else entry.note,
                    "allow_hosted": entry is not None and entry.allow_hosted,
                    "show_titles": entry is not None and entry.show_titles,
                    "characters": sum(info.chars for info in held),
                    "documents": [self._document_view(info, usage) for info in held],
                }
            )
        return views

    @_translated
    def documents(self) -> JSONObject:
        """The collections with their documents, and what can be uploaded."""
        session = self._unlocked()
        return {
            "collections": self._collection_views(session),
            "upload": {
                "max_bytes": extract.MAX_UPLOAD_BYTES,
                "types": list(extract.SUPPORTED_SUFFIXES),
                "pdf": extract.pdf_available(),
                # The command that adds what reads PDFs to this installation, for the page to
                # show where it says that a PDF cannot be read here.
                "install": hostconfig.install_line("pdf"),
            },
        }

    @_translated
    def add_document(self, *, collection: str, name: str, data: bytes) -> JSONObject:
        """Add one uploaded file, given as its name and its bytes, to a collection.

        The title is the file name without its suffix. The file's bytes are
        sealed along with its text. A collection that does not exist yet is
        created, not open to hosted apps.

        A file that cannot be taken is answered 400 ``invalid`` with the
        sentence that says why and, beside it, one word for that reason
        (:data:`wdva.gate.extract.REFUSALS`), which the page words in its own
        language.
        """
        session = self._unlocked()
        if not is_name(collection):
            raise _invalid(
                "a collection name has 1 to 32 characters from a-z, 0-9, - and _, and starts "
                "with a letter or a digit"
            )
        if not isinstance(name, str) or not isinstance(data, (bytes, bytearray)):
            raise _invalid("a file needs a name and its content")
        file_name = PurePosixPath(name.replace("\\", "/")).name.strip()[:_MAX_NAME_CHARS]
        try:
            file_name.encode("utf-8")
            text = extract.text_from_upload(file_name, bytes(data))
        except UnicodeEncodeError:
            raise _invalid("the name of the file cannot be read") from None
        except extract.UploadRefused as refused:
            raise ServiceError(400, "invalid", str(refused), refused.reason) from None
        except ValueError as exc:
            raise _invalid(str(exc)) from None
        stem = PurePosixPath(file_name).stem.strip()
        info: DocumentInfo | None = None
        with self._lock:
            for title in (stem, _FALLBACK_TITLE):
                try:
                    info = session.gate.add_document(
                        collection=collection,
                        title=title,
                        text=text,
                        title_source="file-name",
                        source={"name": file_name},
                        original=bytes(data),
                    )
                    break
                except PolicyError:
                    raise
                except ValueError:
                    continue  # a file name that cannot be a title: use a plain one instead
            if info is None:
                raise _invalid("the name of the file cannot be used as a title")
            usage = session.gate.usage()
        return {"document": self._document_view(info, usage)}

    @_translated
    def remove_document(self, *, id: str) -> JSONObject:
        """Remove one document: its record entry first, then its sealed files."""
        session = self._unlocked()
        with self._lock:
            session.gate.remove_document(id)
        return {}

    @_translated
    def set_collection(
        self,
        *,
        name: str,
        note: str | None = None,
        allow_hosted: bool | None = None,
        show_titles: bool | None = None,
    ) -> JSONObject:
        """Create a collection or change the fields that are given.

        Opening it to hosted apps or showing its titles needs owner mode.
        Closing it to hosted apps also takes it away from every hosted app, so
        that opening it again later grants nothing by itself. That holds for
        a collection this method closed. A grant of a hosted app that lies in
        the settings for a collection which was closed in another way (the
        engine's own method leaves such grants, where they are not in force)
        comes into force when this method opens the collection: nothing is
        taken away here. :meth:`connect_write` takes such grants away.
        """
        session = self._unlocked()
        if not is_name(name):
            raise _invalid(
                "A collection name has 1 to 32 characters from a-z, 0-9, - and _, and starts "
                "with a letter or a digit."
            )
        if note is not None:
            try:
                note = " ".join(sanitize(note).split())
            except ValueError:
                raise _invalid("The note cannot be used: write it as one plain line.") from None
        with self._lock:
            policy = session.gate.policy()
            new = policy.with_collection(
                name, note=note, allow_hosted=allow_hosted, show_titles=show_titles
            )
            if allow_hosted is False:
                for app, entry in policy.clients.items():
                    if entry.hosted and name in entry.grants:
                        new = new.without_grant(app, name)
            self._change(session, new)
            view = next(v for v in self._collection_views(session) if v["name"] == name)
        return {"collection": view}

    @_translated
    def remove_collection(self, *, name: str) -> JSONObject:
        """Remove an empty collection, and with it every grant of it."""
        session = self._unlocked()
        with self._lock:
            policy = session.gate.policy()
            if name not in policy.collections:
                raise _not_found("There is no collection of that name.")
            if any(info.collection == name for info in session.gate.documents()):
                raise ServiceError(
                    409, "conflict", "This collection still holds documents. Remove them first."
                )
            self._change(session, policy.without_collection(name))
        return {}

    # -- apps ---------------------------------------------------------------------------

    @staticmethod
    def _app_view(name: str, policy: Policy, usage: Usage, session: _Session) -> dict[str, Any]:
        entry = policy.clients[name]
        used = usage.clients[name]
        said = " ".join(part for part in (used.claimed_name, used.claimed_version) if part)
        last_seen = None
        if used.last_call is not None:
            last_seen = {"time": _iso(used.last_call), "claimed": said or None}
        return {
            "name": name,
            "destination": entry.destination,
            "hosted": entry.hosted,
            "paused": name in session.paused,
            "served": used.served,
            "grants": policy.effective_grants(name),
            "limits": policy.limits_for(name).to_json(),
            "usage": {
                "chars_day": used.chars_day,
                "chars_30_days": used.chars_30_days,
                "searches_day": used.searches_day,
                "releases_day": used.releases_day,
            },
            "last_seen": last_seen,
        }

    def _one_app(self, session: _Session, name: str) -> JSONObject:
        policy = session.gate.policy()
        return {"app": self._app_view(name, policy, session.gate.usage(), session)}

    def _registered(self, policy: Policy, name: str) -> None:
        if not isinstance(name, str) or name not in policy.clients:
            raise _not_found("There is no app of that name.")

    def _tiles(self) -> list[dict[str, Any]]:
        """The four tiles a page offers to connect, and what each stands for.

        ``writes`` says whether a press on the tile can write a settings file
        here: the application is one of the three, the place of its file is
        known, and its format can be read by this Python. ``path`` is that
        place as an owner reads it. A demo names no place: it has no pairing,
        and a place can say where a variable of the account points. No file is
        looked at for any of this.
        """
        tiles: list[dict[str, Any]] = []
        for tile in hostconfig.TILES:
            known = hostconfig.known_host(tile.host)
            place = None
            if tile.host in hostwrite.WRITABLE:
                place = hostconfig.settings_place(tile.host)
            readable = place is not None and (
                place[1] != "toml" or hostcheck._toml_loads() is not None
            )
            shown = None
            if place is not None and not self._demo:
                shown = hostconfig.shown_path(place[0])
            tiles.append(
                {
                    "tile": tile.tile,
                    "host": tile.host,
                    "label": tile.label,
                    "readers": list(tile.readers),
                    "name": known.name,
                    "destination": known.destination,
                    "writes": readable,
                    "desktop": hostconfig.desktop_app(tile.host),
                    "path": shown,
                }
            )
        return tiles

    @_translated
    def apps(self) -> JSONObject:
        """The registered apps with their grants, limits and use, and the tiles to connect one."""
        session = self._unlocked()
        policy = session.gate.policy()
        usage = session.gate.usage()
        groups = {
            pool: {
                **policy.pools[pool].to_json(),
                "used_day": usage.pools[pool].chars_day,
                "used_30_days": usage.pools[pool].chars_30_days,
            }
            for pool in POOLS
        }
        return {
            "apps": [
                self._app_view(name, policy, usage, session)
                for name in policy.clients
                if name in usage.clients  # the two were read a moment apart
            ],
            "groups": groups,
            "collections": [
                {"name": name, "allow_hosted": entry.allow_hosted}
                for name, entry in policy.collections.items()
            ],
            "known": [host.as_dict() for host in hostconfig.KNOWN_HOSTS],
            "tiles": self._tiles(),
        }

    @_translated
    def add_app(self, *, name: str, hosted: bool, destination: str | None = None) -> JSONObject:
        """Register an app under a name. Needs owner mode."""
        session = self._unlocked()
        if not isinstance(name, str) or hostconfig.CLIENT_NAME_PATTERN.fullmatch(name) is None:
            raise _invalid(
                "An app name has 1 to 32 characters from a-z, 0-9 and -, and starts with a letter."
            )
        if not isinstance(hosted, bool):
            raise _invalid("Say whether the app is hosted or local.")
        where = (destination or "").strip()
        if hosted and not where:
            raise _invalid("Say where a hosted app sends text, for example the provider's name.")
        with self._lock:
            policy = session.gate.policy()
            if name in policy.clients:
                raise ServiceError(409, "conflict", f"An app named {name} exists already.")
            self._change(session, policy.with_client(name, hosted=hosted, destination=where))
            return self._one_app(session, name)

    @_translated
    def remove_app(self, *, name: str) -> JSONObject:
        """Remove an app and its grants."""
        session = self._unlocked()
        with self._lock:
            policy = session.gate.policy()
            self._registered(policy, name)
            self._change(session, policy.without_client(name))
        return {}

    @_translated
    def set_grant(self, *, app: str, collection: str, mode: str) -> JSONObject:
        """Set what one app may do with one collection: ``read``, ``approve`` or ``none``."""
        session = self._unlocked()
        if mode not in (MODE_READ, MODE_APPROVE, "none"):
            raise _invalid('The mode is "read", "approve" or "none".')
        with self._lock:
            policy = session.gate.policy()
            self._registered(policy, app)
            if not isinstance(collection, str) or collection not in policy.collections:
                raise _not_found("There is no collection of that name.")
            if mode == "none":
                new = policy.without_grant(app, collection)
            else:
                try:
                    new = policy.with_grant(app, collection, mode)
                except HostedGrantError:
                    raise ServiceError(
                        409,
                        "conflict",
                        f'"{collection}" is not open to hosted apps, and {app} is a hosted app. '
                        "Opening the collection is a separate decision, made under Documents.",
                    ) from None
            self._change(session, new)
            return self._one_app(session, app)

    @staticmethod
    def _limit_values(
        changes: Any, ranges: Mapping[str, tuple[int, int]], *, reset: bool = False
    ) -> dict[str, Any]:
        """Check a partial set of limits; a friendly sentence for each thing that is wrong."""
        if not isinstance(changes, Mapping):
            raise _invalid("The limits must be given as an object.")
        values: dict[str, Any] = {}
        for key, value in changes.items():
            if key not in ranges:
                raise _invalid("There is no such limit.")
            if value is None and reset:
                values[key] = None
                continue
            low, high = ranges[key]
            if type(value) is not int or not low <= value <= high:
                raise _invalid(
                    f"{_sentence(_LIMIT_WORDS.get(str(key), str(key)))[:-1]}: a whole number from "
                    f"{low:,} to {high:,}."
                )
            values[key] = value
        return values

    @_translated
    def set_app_limits(self, *, name: str, limits: JSONObject) -> JSONObject:
        """Change limits of one app. A raise needs owner mode; ``null`` returns to the default."""
        session = self._unlocked()
        values = self._limit_values(limits, LIMIT_RANGES, reset=True)
        with self._lock:
            policy = session.gate.policy()
            self._registered(policy, name)
            self._change(session, policy.with_client_limits(name, values))
            return self._one_app(session, name)

    @_translated
    def connect(self, *, name: str, host: str | None = None) -> JSONObject:
        """The configuration that connects one agent application under this app's name.

        The text to copy, where the application's maker says it goes, and
        whether the command in it can start. No file is looked at. In a demo
        no block says which of the usual places applies on this computer
        (``where_here`` is ``None``): a demo has no pairing, and that place
        can say where a variable of the account points.
        """
        session = self._unlocked()
        self._registered(session.gate.policy(), name)
        chosen = self._host_for(name, host)
        try:
            config = hostconfig.render(chosen, client=name, store=self._path)
        except ValueError:
            raise _invalid(_UNUSABLE_NAME) from None
        status = hostconfig.sdk_status()
        message = status["message"]
        starts = message is None
        if starts and config.local_program:
            # The configuration names a command: see once whether it can start at all.
            message = self._start_problem()
            starts = message is None
        out = config.as_dict()
        if self._demo:
            for block in out["blocks"]:
                block["where_here"] = None
        out["ready"] = {
            "sdk": bool(status["sdk"]),
            "python": bool(status["python"]),
            "starts": starts,
            "message": None if message is None else f"Apps cannot connect yet: {message}",
        }
        return out

    def _start_problem(self) -> str | None:
        """What keeps the command of a configuration from starting, as it was last found.

        For the text to copy it is tried once per run of the app. A press on
        "Connect" tries anew each time (:meth:`connect_write`), and what it
        finds is what this answers from then on.
        """
        checked = self._start_checked
        if checked is None:
            checked = self._start_checked = (start_problem(),)
        return checked[0]

    @staticmethod
    def _host_for(name: str, host: str | None) -> str:
        """The application a configuration is asked for: the one named, else the app's own."""
        known = {entry.id for entry in hostconfig.KNOWN_HOSTS}
        chosen = host if host is not None else (name if name in known else "generic")
        if chosen not in known:
            raise _not_found("There is no application of that kind to connect.")
        return chosen

    # -- the settings file of an agent application ----------------------------------------

    @staticmethod
    def _writable(host: str) -> hostconfig.KnownHost:
        """The application behind one of the tiles that write. 404 for every other id."""
        if not isinstance(host, str) or host not in hostwrite.WRITABLE:
            raise _not_found("There is no application of that kind to connect.")
        return hostconfig.known_host(host)

    def _not_a_demo(self) -> None:
        """Refuse what deals with a settings file in a demo, before any file is looked at."""
        if self._demo:
            raise ServiceError(409, "demo", "A demo's vault cannot be connected.")

    @staticmethod
    def _group_names(session: _Session, policy: Policy) -> list[str]:
        """The groups of the vault: those of the settings, then those that only hold a document."""
        names = list(policy.collections)
        held = {entry.collection for entry in session.gate.documents()}
        names.extend(sorted(held - set(names)))
        return names

    @staticmethod
    def _other_kind(policy: Policy, known: hostconfig.KnownHost) -> bool:
        """Whether the tile's name is registered as something the tile does not stand for.

        That is an app whose model runs on this computer, or one that sends
        its text to another receiver than the tile's. A press on a tile never
        changes what kind of app a name is.
        """
        entry = policy.clients.get(known.name)
        return entry is not None and (not entry.hosted or entry.destination != known.destination)

    def _connect_policy(
        self, session: _Session, policy: Policy, known: hostconfig.KnownHost
    ) -> Policy:
        """The settings a connect of ``known`` puts in force, built from ``policy``.

        The app is registered under the tile's name if it is not yet. A vault
        without a group gets the group ``documents``. In a vault with one
        group that group is opened to apps that send text to a provider, and
        the app gets "ask me each time" for it unless it is answered for that
        group already: a grant in force is left as it is, also "can read". In
        a vault with several groups no group and no grant is touched. A pause
        is never touched. Raises what registering an app raises.

        "In force" is asked of ``policy``, before the group is opened. A
        group that was closed by the engine's own method keeps the grants of
        such apps in the settings, where the gate ignores them; opening the
        group would bring them to life. So the app of the tile gets "ask me
        each time" in place of such a grant, and every other app of that kind
        loses its own, as it does when the page closes a group. A connect
        therefore gives "can read" to no app that did not have it in force.
        """
        name = known.name
        new = policy
        if name not in new.clients:
            new = new.with_client(name, hosted=True, destination=known.destination)
        groups = self._group_names(session, policy)
        if len(groups) > 1:
            return new
        group = groups[0] if groups else _FIRST_GROUP
        answered = policy.effective_grant(name, group) is not None
        entry = new.collections.get(group)
        if entry is None or not entry.allow_hosted:
            new = new.with_collection(group, allow_hosted=True)
            for other, held in policy.clients.items():
                if held.hosted and other != name and group in held.grants:
                    new = new.without_grant(other, group)  # stored, and not honoured until now
        if not answered:
            new = new.with_grant(name, group, MODE_APPROVE)
        return new

    def _tile_app(
        self, session: _Session, policy: Policy, known: hostconfig.KnownHost
    ) -> JSONObject:
        """What the vault says of the app a tile stands for. Call with the lock held."""
        name = known.name
        registered = name in policy.clients
        last_seen = None
        if registered:
            used = session.gate.usage().clients.get(name)
            if used is not None and used.last_call is not None:
                said = " ".join(p for p in (used.claimed_name, used.claimed_version) if p)
                last_seen = {"time": _iso(used.last_call), "claimed": said or None}
        return {
            "name": name,
            "registered": registered,
            "paused": name in session.paused,
            "last_seen": last_seen,
            "differs": self._other_kind(policy, known),
            "reads": MODE_READ in policy.effective_grants(name).values(),
        }

    @_translated
    def connect_look(self, *, host: str) -> JSONObject:
        """What one application's settings file holds of this vault's entry, in fixed words.

        ``host`` is one of the three applications whose settings file the app
        writes. The file is read, at its fixed place, and the two places of
        its kept copies are looked at; nothing is changed, here or there, so
        this needs no owner mode. It needs no registered app either.

        The answer is what :func:`wdva.gate.hostwrite.look` returns (a word
        for what was found, a word for what would keep the entry from being
        written, the places, the command the entry holds or would hold, the
        copies that lie beside the file) and three things of the vault:
        ``app`` (whether the tile's name is registered, paused, when it last
        called, whether it is registered as another kind of app than the
        tile's, whether it may read without asking), ``groups`` (how many
        groups the vault has) and ``answered_change`` (a connect would leave
        apps on this computer without an answer until the owner chooses).
        Nothing of what the file holds is in it. A demo is refused before any
        file is looked at.
        """
        known = self._writable(host)
        session = self._unlocked()
        self._not_a_demo()
        try:
            # Without the lock: a folder that answers slowly must not keep the vault from locking.
            answer = hostwrite.look(host, client=known.name, store=self._path)
        except ValueError:
            raise _invalid(_UNWRITABLE_COMMAND) from None
        with self._lock:
            policy = session.gate.policy()
            ahead = False
            if not self._other_kind(policy, known):
                with contextlib.suppress(PolicyError):
                    new = self._connect_policy(session, policy, known)
                    answered = self._serving(new, session.kinds, session.paused)[2]
                    ahead = bool(set(session.gate.served()) - set(answered))
            answer.update(
                app=self._tile_app(session, policy, known),
                groups=len(self._group_names(session, policy)),
                answered_change=ahead,
            )
        return answer

    def _outside_section(
        self,
        session: _Session,
        known: hostconfig.KnownHost,
        *,
        owner: bool,
        serial: int,
        new: Policy | None = None,
    ) -> tuple[hostwrite.Section, dict[str, Any]]:
        """What the writer is handed as ``section``, and what its records came to.

        Entering the section takes the service's lock, the one that locking
        takes, and holds it for the few steps in which the record is written
        and the file is put in place. Before this call has recorded anything
        it checks, in this order: the session is still the one the request
        began in (409 ``locked``); owner mode is on, where ``owner`` says the
        request needs it (403); the settings in force are still those with
        the serial number ``serial`` (409 ``changed``). Once this call has
        recorded, only the session is checked: what follows is saying that a
        change did not happen, which needs no permission.

        Entered, it yields ``record(action)``:

        * ``connect``, ``connect-kept``: put ``new`` in force, and leave who
          is answered as it is: the gate is told that only when the writer
          has returned (:meth:`_serve_after`), so that a write that fails
          has withdrawn nothing. Until then the app of the tile is registered
          and not answered, and whoever was answered still is. What the vault
          then says of the app, and how many groups it has, is noted for the
          answer (``app``, ``groups``): the answer of a connect says how
          things stood when it was recorded, also when the vault locks right
          after it.
        * ``connect-failed``: put back the settings that were in force before
          this call, if nothing changed them since; else append a record with
          the settings as they are. ``kept`` is then true while the app this
          call was for is still registered.
        * ``disconnect``, ``disconnect-kept``: take the app of the tile's name
          out of the settings, if it is registered (``removed``).
        * ``disconnect-failed``: append a record with the settings as they
          are. The app stays removed.

        Every record is one ``policy`` record whose ``by`` is the action and
        the application's id, also where the settings did not change.
        """
        host, name = known.id, known.name
        told: dict[str, Any] = {"kept": False, "removed": False, "to_serve": False}
        # The settings before this call's connect, and those the connect put in force.
        mine: list[Policy] = []
        recorded: list[str] = []

        def record(action: str) -> None:
            by = f"{action}:{host}"
            policy = session.gate.policy()
            if action in ("connect", "connect-kept"):
                if new is None:
                    raise ValueError("a connect needs the settings it puts in force")
                mine[:] = [policy, self._change(session, new, by=by, always=True, serve=False)]
                told["to_serve"] = True
                told["groups"] = len(self._group_names(session, mine[1]))
                told["app"] = self._tile_app(session, mine[1], known)
            elif action == "connect-failed":
                if mine and policy.serial == mine[1].serial:
                    # Putting back what was in force a moment ago asks for no owner mode.
                    stored = session.gate.set_policy(mine[0], by=by)
                    self._apply_serving(session, stored)
                else:
                    self._change(session, policy, by=by, always=True)
                    told["kept"] = name in policy.clients
            elif action in ("disconnect", "disconnect-kept") and name in policy.clients:
                self._change(session, policy.without_client(name), by=by, always=True)
                told["removed"] = True
            else:
                self._change(session, policy, by=by, always=True)
            recorded.append(action)

        @contextlib.contextmanager
        def section() -> Iterator[Callable[[str], None]]:
            with self._lock:
                if self._current() is not session:
                    raise _locked()
                if not recorded:
                    if owner:
                        self._owner(session)
                    if session.gate.policy().serial != serial:
                        raise ServiceError(
                            409, "changed", "The vault's settings changed meanwhile. Look again."
                        )
                yield record

        return section, told

    def _serve_after(self, session: _Session, told: Mapping[str, Any]) -> None:
        """Tell the gate who is answered, once the writer is done with a connect it recorded.

        Who is answered follows from the settings in force, the owner's
        choice of kinds and the pauses. After a connect that stays this is
        where the app of the tile begins to be answered, and where apps on
        this computer stop being answered until the owner has chosen, which
        takes their unused approvals and their waiting passages with it.
        After a connect whose settings were put back it changes nothing:
        nobody had stopped being answered, so nothing was withdrawn. Does
        nothing for a session that has ended.
        """
        if not told["to_serve"]:
            return
        with self._lock:
            if self._session is session:
                with contextlib.suppress(GateError):  # the gate locked in this very moment
                    self._apply_serving(session, session.gate.policy())

    @_translated
    def connect_write(self, *, host: str, expect: str) -> JSONObject:
        """Connect one application: register it, write the vault's entry into its settings file.

        ``expect`` is the state of the file the owner was shown
        (:meth:`connect_look`). The checks come in a fixed order and the
        first that fails answers: ``expect`` is a state in which a connect
        can be pressed (400); ``host`` is one of the three applications
        (404); the vault is unlocked (409 ``locked``); this is no demo (409
        ``demo``); **owner mode is on, always** (403 ``reauth_required``): the
        press writes a file of another program, whatever it changes in the
        vault. Then, answered with ``{"connected": False, "state": ...}``: no
        app of the tile's name is registered as another kind
        (``other_kind``); the new settings can be built (else the error that
        registering an app gives); an app could connect here, with the start
        check run at this press (``not_ready``). None of these looks at a
        settings file.

        Then :func:`wdva.gate.hostwrite.connect` does the rest, by its rules.
        The service's lock is not held while it looks, prepares and reads
        back, only for the steps in which the record is written and the file
        is put in place (:meth:`_outside_section`). The record comes first:
        one ``policy`` record with ``by`` ``connect:<host>`` puts the new
        settings in force (the app under the tile's name; for a vault with at
        most one group, that group opened to apps that send text to a
        provider and "ask me each time" for it; nothing for several groups).
        If the file is then not changed, a second record puts the settings
        back as they were. Who is answered changes only when the writer has
        returned: until then the new app is not answered, and apps on this
        computer that a connect leaves without an answer keep theirs, with
        their approvals and the passages that wait for the owner. A connect
        that fails has therefore taken none of these away.

        Returns ``{"connected": True, "state", "path", "copy", "replaced",
        "groups", "app"}``, or ``{"connected": False, "state": word, ...}`` with
        the vault and the file as they were (``"kept": True`` where the app
        stayed registered although the file does not hold the entry). Where
        the writer says so, a connected answer also has ``changed_since`` (the
        file was written again right afterwards and holds the entry) or
        ``not_read_back`` (the system did not let the file be read back, and
        its name leads to the file that was put there). A file that is not in
        the state ``expect``, or is another one by the time it would be
        replaced, is answered 409 ``changed``.
        """
        if expect not in _CONNECT_EXPECT:
            raise _invalid("Say which state of the settings file you were shown.")
        known = self._writable(host)
        session = self._unlocked()
        self._not_a_demo()
        name = known.name
        with self._lock:
            self._owner(session)
            policy = session.gate.policy()
            if self._other_kind(policy, known):
                return {"connected": False, "state": "other_kind"}
            new = self._connect_policy(session, policy, known)
            registered = tuple(policy.clients)
        # Without the lock from here on: a program is started, and files are looked at.
        if hostconfig.sdk_status()["message"] is not None:
            return {"connected": False, "state": "not_ready"}
        problem = start_problem()  # at each press: what started an hour ago may not start now
        self._start_checked = (problem,)
        if problem is not None:
            return {"connected": False, "state": "not_ready"}
        section, told = self._outside_section(
            session, known, owner=True, serial=policy.serial, new=new
        )
        try:
            answer = hostwrite.connect(
                host,
                client=name,
                store=self._path,
                expect=expect,
                section=section,
                registered=registered,
            )
        except ValueError:
            raise _invalid(_UNWRITABLE_COMMAND) from None
        finally:
            self._serve_after(session, told)
        if answer["state"] == "changed":
            raise _file_changed()
        if not answer["connected"]:
            if told["kept"] and answer["state"] == "failed":
                answer["kept"] = True
            return answer
        answer.update(groups=told["groups"], app=told["app"])
        return answer

    @_translated
    def connect_remove(self, *, host: str, expect: str) -> JSONObject:
        """Disconnect one application: stop answering it, take the vault's entry out of its file.

        ``expect`` is the state of the file the owner was shown; any state a
        look can find. The file is changed only for ``present`` and
        ``present_more``, the two states in which the entry is this vault's:
        the entry is removed and nothing else. An entry that points elsewhere
        is left, and so is a file in every other state. In each case the app
        of the tile's name is taken out of the vault if it is registered, and
        one ``policy`` record says so (``by`` ``disconnect:<host>`` where the
        file was about to be changed, ``disconnect-kept:<host>`` where it was
        left). With neither an entry nor a registered app nothing is recorded.

        Owner mode is needed when the file would be changed, and when
        removing the app makes apps answered that are not answered now (the
        rule of :meth:`remove_app`); it is checked before any file is looked
        at. Otherwise the call only takes away.

        Returns ``{"file": word, "app_removed": ..., "path", "copy"}``.
        ``file`` is ``removed``, ``differs`` (an entry that points elsewhere
        was left), ``no_entry``, or the word for why the file was left. A file
        that is not in the state ``expect`` is answered 409 ``changed``, and
        nothing is changed then, in the vault or outside.
        """
        if expect not in hostcheck.STATES:
            raise _invalid("Say which state of the settings file you were shown.")
        known = self._writable(host)
        session = self._unlocked()
        self._not_a_demo()
        name = known.name
        with self._lock:
            policy = session.gate.policy()
            registered = name in policy.clients
            owner = expect in _OURS or (
                registered
                and self._answers_more(
                    session, policy.without_client(name), session.kinds, session.paused
                )
            )
            if owner:
                self._owner(session)
        try:
            if not registered:
                # Nothing to take out of the vault: the writer is called only for an entry.
                found = hostwrite.look(host, client=name, store=self._path)
                state = found["state"]
                if self._current() is not session:
                    raise _locked()  # the vault locked while the file was looked at
                if state != expect:
                    raise _file_changed()
                if state not in _AN_ENTRY:
                    return {
                        "file": "no_entry" if state in _NO_ENTRY else state,
                        "app_removed": False,
                        "path": found["path"],
                        "copy": None,
                    }
            section, told = self._outside_section(session, known, owner=owner, serial=policy.serial)
            answer = hostwrite.disconnect(
                host, client=name, store=self._path, expect=expect, section=section
            )
        except ValueError:
            raise _invalid(_UNWRITABLE_COMMAND) from None
        if answer["file"] == "changed":
            raise _file_changed()
        return {
            "file": answer["file"],
            "app_removed": told["removed"],
            **{key: value for key, value in answer.items() if key != "file"},
        }

    # -- the demo -----------------------------------------------------------------------

    @_translated
    def demo_again(self) -> JSONObject:
        """Tell the played app of a demo to ask once more for the passage it waits for.

        It is the played app's side, not the owner's: what its call gets is
        decided by the gate like any call. Outside a demo there is no such thing.
        """
        if not self._demo or self._demo_again is None:
            raise _not_found("Only a demo has a played app.")
        self._unlocked()
        self._demo_again()
        return {}

    # -- settings -----------------------------------------------------------------------

    @staticmethod
    def _settings_view(policy: Policy) -> JSONObject:
        new = default_policy()
        figures: dict[str, Any] = {
            "defaults": policy.defaults.to_json(),
            "groups": {pool: policy.pools[pool].to_json() for pool in POOLS},
            "per_document": policy.per_document.to_json(),
            "approval": policy.approval.to_json(),
        }
        as_new: dict[str, Any] = {
            "defaults": new.defaults.to_json(),
            "groups": {pool: new.pools[pool].to_json() for pool in POOLS},
            "per_document": new.per_document.to_json(),
            "approval": new.approval.to_json(),
        }
        return {
            "serial": policy.serial,
            **figures,
            "replaced_strings": len(policy.redact_literals),
            "ceilings": {
                "chars_per_call": MAX_RESULT_CHARS,
                "ttl_minutes": MAX_APPROVAL_MINUTES,
                "replaced_strings": MAX_REDACT_LITERALS,
                # The longest passage a vault cuts a document into: fixed, not a setting.
                "passage_chars": CHUNK_CHARS,
            },
            # Which of the four groups of figures are not those of a new vault.
            "changed_from_new": [name for name in figures if figures[name] != as_new[name]],
        }

    @_translated
    def settings(self) -> JSONObject:
        """The limits and other settings of the vault. The replaced strings are only counted."""
        return self._settings_view(self._unlocked().gate.policy())

    @_translated
    def set_settings(
        self,
        *,
        defaults: JSONObject | None = None,
        groups: JSONObject | None = None,
        per_document: JSONObject | None = None,
        approval: JSONObject | None = None,
    ) -> JSONObject:
        """Change the settings that are given and return all of them. A raise needs owner mode."""
        session = self._unlocked()
        with self._lock:
            new = session.gate.policy()
            if defaults is not None:
                new = new.with_defaults(self._limit_values(defaults, LIMIT_RANGES))
            if groups is not None:
                if not isinstance(groups, Mapping) or any(pool not in POOLS for pool in groups):
                    raise _invalid('The groups are "hosted" and "local".')
                for pool, changes in groups.items():
                    new = new.with_pool_limits(pool, self._limit_values(changes, POOL_RANGES))
            if per_document is not None:
                new = new.with_per_document(self._allowance(per_document))
            if approval is not None:
                new = new.with_approval(self._limit_values(approval, {"ttl_minutes": TTL_RANGE}))
            return self._settings_view(self._change(session, new))

    @staticmethod
    def _allowance(changes: Any) -> dict[str, Any]:
        if not isinstance(changes, Mapping) or not set(changes) <= {"max_chars", "max_fraction"}:
            raise _invalid("The free part of a document has a size and a share, nothing else.")
        values: dict[str, Any] = {}
        if "max_chars" in changes:
            size = changes["max_chars"]
            if type(size) is not int or not 0 <= size <= MAX_DOCUMENT_CHARS:
                raise _invalid(
                    "The free part of a document: a whole number of characters from 0 to "
                    f"{MAX_DOCUMENT_CHARS:,}."
                )
            values["max_chars"] = size
        if "max_fraction" in changes:
            share = changes["max_fraction"]
            if (
                isinstance(share, bool)
                or not isinstance(share, (int, float))
                or not 0 <= share <= 1
            ):
                raise _invalid("The free share of a document: a number from 0 to 1.")
            values["max_fraction"] = float(share)
        return values

    @_translated
    def add_replaced_string(self, *, text: str) -> JSONObject:
        """Add one word or number that must never leave; returns only the new count."""
        session = self._unlocked()
        word = text.strip() if isinstance(text, str) else ""
        if not REDACT_LITERAL_MIN_CHARS <= len(word) <= REDACT_LITERAL_MAX_CHARS:
            raise _invalid(
                f"A word or number to replace has {REDACT_LITERAL_MIN_CHARS} to "
                f"{REDACT_LITERAL_MAX_CHARS} characters."
            )
        with self._lock:
            policy = session.gate.policy()
            if len(policy.redact_literals) >= MAX_REDACT_LITERALS:
                raise _invalid(f"At most {MAX_REDACT_LITERALS} words or numbers can be listed.")
            try:
                new = policy.with_redact_literal(word)
            except PolicyError:
                raise _invalid(
                    "That cannot be added: it is on the list already, or it has fewer than "
                    "two letters or digits."
                ) from None
            stored = self._change(session, new)
        return {"replaced_strings": len(stored.redact_literals)}
