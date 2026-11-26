# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Download one file whose size and SHA-256 are known.

This is the one module of the package that connects to another computer. One
command runs it, after it has said what it will fetch and has been answered
yes. Nothing else imports it, and it imports nothing of the package, so that
no import can pull it into a process that holds a vault's key.

Standard library only. It asks nothing and prints nothing. The caller says from
where (an ``https`` address), to which path, how many bytes, which SHA-256, and
on which hosts the address and every redirect must lie. The bytes arrive in
``<dest>.part`` and are hashed as they arrive; a download that broke goes on
from the part (hashed again first, then one request for the rest); the file
gets its name only when its size and its hash are the expected ones. No token,
no account and no cookie is sent, and the client names itself with a fixed
generic name.

A certificate is checked for every connection, also through a proxy that the
system or the environment names: such a proxy only carries the connection.

Every failure is a :class:`FetchError` with one of the codes in :data:`CODES`.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import os
import re
import shutil
import ssl
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import IO

__all__ = [
    "CODES",
    "MACOS_BUNDLE",
    "PART_SUFFIX",
    "USER_AGENT",
    "FetchError",
    "Opening",
    "Progress",
    "download",
    "host_allowed",
    "trusted_context",
]

USER_AGENT = "fetch/1"
"""What the client calls itself. Nothing about this package, this computer or its owner."""

MACOS_BUNDLE = "/etc/ssl/cert.pem"
"""The certificate bundle macOS ships. Used when this Python's own default holds no authority."""

PART_SUFFIX = ".part"
"""What a file's name ends with while its bytes arrive."""

CODES = (
    "no_certificates",  # this Python has no root certificates; no request was made
    "stopped",  # no connection, or it broke, or the site answered with an error; the part is kept
    "redirected",  # a redirect to plain http or to a host that is not allowed; the part is kept
    "gone",  # the address answers "not found"
    "not_the_file",  # a finished file with another size or SHA-256; the part was deleted
    "disk_full",  # not enough free disk; said before any request when it can be known then
    "bad_request",  # the caller's own arguments are wrong (not https, a host that is not allowed)
)

Progress = Callable[[int, int], None]
"""Called with the bytes that are there and hashed so far, and the size of the whole file."""

Opening = Callable[[ssl.SSLContext], urllib.request.BaseHandler]
"""Makes the handler that opens an ``https`` address. Only tests have one of their own."""

# Why a download stopped, as the words that follow "The download stopped: ".
_NO_CONNECTION = "no connection"
_BROKE = "the connection broke"
_CERTIFICATE = "the site's certificate could not be checked"
_NOT_PLAIN = "the part file is not a plain file"
_BUSY = "another program is writing the part file"
_PART_IO = "the part file could not be read or written"
_OTHER_SIZE = "the site answered with a file of another size"

_BLOCK = 1 << 20
_HOST = re.compile(r"[a-z0-9.-]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OWN_HEADERS = frozenset({"user-agent", "accept", "range"})


class FetchError(Exception):
    """A download that did not end with the expected file.

    ``code`` is one of :data:`CODES`. ``detail`` says more in a few fixed words:

    * ``stopped``: ``no connection``, ``the connection broke``, ``the site answered
      <status>``, ``the site answered with a file of another size``, ``the site's
      certificate could not be checked``, ``the part file is not a plain file``, ``another
      program is writing the part file`` or ``the part file could not be read or written``;
    * ``disk_full``: the number of bytes that are needed, in digits;
    * ``redirected``: where to, as scheme and host, without the rest of the address;
    * ``not_the_file``: ``more bytes than expected`` or ``another SHA-256 than expected``.

    A size that the site announces before a byte of its answer is read, and that is not the
    expected one, is ``stopped`` and never ``not_the_file``: the part is kept. What announced
    it may be something between this computer and the site, and what has arrived may be the
    beginning of the right file. Only a file that has arrived whole is deleted.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def host_allowed(host: str | None, allowed: Sequence[str]) -> bool:
    """Whether ``host`` is one of ``allowed`` or lies under one (``cdn.hf.co`` under ``hf.co``).

    A name with anything but letters, digits, dots and hyphens is no host here.
    """
    if not host:
        return False
    name = host.lower().rstrip(".")
    if _HOST.fullmatch(name) is None:
        return False
    return any(name == root or name.endswith("." + root) for root in (a.lower() for a in allowed))


def _address_ok(url: str, hosts: Sequence[str]) -> bool:
    """Whether ``url`` is an ``https`` address on an allowed host that carries no credentials."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        _ = parts.port  # a port that is no number raises here and not at the connection
    except ValueError:
        return False
    return parts.scheme == "https" and "@" not in parts.netloc and host_allowed(host, hosts)


def _authorities(context: ssl.SSLContext) -> int:
    return int(context.cert_store_stats().get("x509_ca", 0))


def _has_entries(folder: str | None) -> bool:
    if not folder:
        return False
    try:
        with os.scandir(folder) as entries:
            return any(True for _ in entries)
    except OSError:
        return False


def trusted_context(
    context: ssl.SSLContext | None = None,
    *,
    platform: str | None = None,
    bundle: str | None = None,
) -> ssl.SSLContext:
    """A context that checks the site's certificate, or :class:`FetchError` ``no_certificates``.

    The default context of this Python is asked how many authorities it holds. With none, on
    macOS the bundle the system ships is loaded. With none after that, nothing can be checked
    and no request is made.

    One case must not be taken for "none": where the system keeps its certificates as single
    files in a folder, they are read only when a connection needs them and the count says 0
    beforehand (seen on Linux). So for the default context a folder with entries counts as
    "has certificates".

    The arguments are for tests. ``context`` is examined in place of the default one, and
    the folder rule does not apply to it. ``platform`` stands for ``sys.platform`` and
    ``bundle`` for :data:`MACOS_BUNDLE`.
    """
    made_here = context is None
    ctx = ssl.create_default_context() if context is None else context
    if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
        raise FetchError("no_certificates", "the context does not check certificates")
    if _authorities(ctx) == 0:
        lazy = made_here and _has_entries(ssl.get_default_verify_paths().capath)
        if not lazy:
            shipped = MACOS_BUNDLE if bundle is None else bundle
            if (sys.platform if platform is None else platform) == "darwin" and os.path.isfile(
                shipped
            ):
                with contextlib.suppress(OSError, ssl.SSLError):
                    ctx.load_verify_locations(cafile=shipped)
            if _authorities(ctx) == 0:
                raise FetchError("no_certificates")
    return ctx


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to ``https`` on an allowed host, with this module's own headers.

    The standard handler follows to any host and to plain http, and takes every header along.
    """

    max_redirections = 5
    # Python 3.10 does not follow this status by itself.
    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302

    def __init__(self, hosts: Sequence[str]) -> None:
        self._hosts = tuple(hosts)
        self.seen: list[str] = []

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if not _address_ok(newurl, self._hosts):
            fp.close()
            try:
                parts = urllib.parse.urlsplit(newurl)
                where = f"{parts.scheme}://{parts.hostname or ''}"
            except ValueError:
                where = ""
            raise FetchError("redirected", where)
        self.seen.append(urllib.parse.urlsplit(newurl).hostname or "")
        kept = {name: value for name, value in req.headers.items() if name.lower() in _OWN_HEADERS}
        return urllib.request.Request(  # noqa: S310
            newurl,
            headers=kept,
            origin_req_host=req.origin_req_host,
            unverifiable=True,
            method=req.get_method(),
        )


def _https(context: ssl.SSLContext) -> urllib.request.BaseHandler:
    return urllib.request.HTTPSHandler(context=context)


def _opener(
    context: ssl.SSLContext, redirects: _Redirects, opening: Opening | None = None
) -> urllib.request.OpenerDirector:
    """Only what an https download needs: no handler for http, ftp, file or data addresses."""
    opener = urllib.request.OpenerDirector()
    opener.addheaders = []  # the library would add a client name of its own
    for handler in (
        urllib.request.ProxyHandler(),  # the system's or the environment's proxy, if one is set
        urllib.request.UnknownHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        redirects,
        (opening or _https)(context),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _request(url: str, start: int) -> urllib.request.Request:
    request = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"}
    )
    if start:
        request.add_header("Range", f"bytes={start}-")
    return request


def _why(error: BaseException) -> str:
    reason = getattr(error, "reason", error)
    if isinstance(error, ssl.SSLCertVerificationError) or isinstance(
        reason, ssl.SSLCertVerificationError
    ):
        return _CERTIFICATE
    return _NO_CONNECTION


def _content_range(value: str) -> tuple[int, int, int] | None:
    """``bytes 100-999/1000`` as (100, 999, 1000), or ``None`` for anything else."""
    found = re.fullmatch(r"bytes ([0-9]{1,19})-([0-9]{1,19})/([0-9]{1,19})", value.strip())
    if found is None:
        return None
    return int(found.group(1)), int(found.group(2)), int(found.group(3))


def _flag(name: str) -> int:
    return int(getattr(os, name, 0))


def _alone(descriptor: int) -> bool:
    """Take the lock of the one process that writes a part. ``False`` when another holds it."""
    try:
        import fcntl
    except ImportError:  # no such lock on this system: the hash at the end decides alone
        return True
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        return error.errno not in (errno.EWOULDBLOCK, errno.EAGAIN)
    return True


class _Part:
    """The file the bytes arrive in. It is opened once and written through that descriptor.

    One process writes a part at a time: the writer holds a lock on it, and a second one is
    told so. Without that, two downloads of one file would write into each other, and the
    slower one would go on writing into a file that already has its name.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._descriptor: int | None = None

    @property
    def is_open(self) -> bool:
        return self._descriptor is not None

    def open(self, *, create: bool) -> bool:
        """Open the part for this process alone. ``False`` when there is none to open."""
        flags = os.O_RDWR | _flag("O_NOFOLLOW") | _flag("O_NONBLOCK") | _flag("O_NOCTTY")
        flags |= _flag("O_CLOEXEC") | _flag("O_BINARY") | _flag("O_NOINHERIT")
        if create:
            flags |= os.O_CREAT | os.O_EXCL
        elif self.path.is_symlink():
            raise FetchError("stopped", _NOT_PLAIN)
        try:
            descriptor = os.open(self.path, flags, 0o600)
        except FileNotFoundError:
            if create:
                raise FetchError("stopped", _PART_IO) from None
            return False
        except FileExistsError:  # made by another program since this one looked
            raise FetchError("stopped", _BUSY) from None
        except OSError:
            raise FetchError("stopped", _NOT_PLAIN) from None
        try:
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode):
                raise FetchError("stopped", _NOT_PLAIN)
            if not _alone(descriptor):
                raise FetchError("stopped", _BUSY)
            # The writer before this one may have given the file its name, or deleted it,
            # between the open and the lock: then this descriptor is no part any more.
            try:
                named = os.lstat(self.path)
            except OSError:
                raise FetchError("stopped", _BUSY) from None
            if (named.st_dev, named.st_ino) != (status.st_dev, status.st_ino):
                raise FetchError("stopped", _BUSY)
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
        except OSError:  # a part this user may write and does not own, for one
            os.close(descriptor)
            raise FetchError("stopped", _PART_IO) from None
        except BaseException:
            os.close(descriptor)
            raise
        self._descriptor = descriptor
        return True

    def _fd(self) -> int:
        if self._descriptor is None:
            raise FetchError("stopped", _PART_IO)
        return self._descriptor

    def digest(self, size: int, progress: Progress | None) -> tuple[hashlib._Hash, int]:
        """The hash of what is there and its length. A part longer than the file is emptied."""
        descriptor = self._fd()
        digest = hashlib.sha256()
        have = 0
        try:
            if os.fstat(descriptor).st_size > size:
                self.restart()
                return digest, 0
            os.lseek(descriptor, 0, os.SEEK_SET)
            while True:
                block = os.read(descriptor, _BLOCK)
                if not block:
                    break
                digest.update(block)
                have += len(block)
                if progress is not None:
                    progress(have, size)
        except OSError:
            raise FetchError("stopped", _PART_IO) from None
        return digest, have

    def restart(self) -> None:
        descriptor = self._fd()
        os.ftruncate(descriptor, 0)
        os.lseek(descriptor, 0, os.SEEK_SET)

    def write(self, block: bytes) -> None:
        descriptor = self._fd()
        view = memoryview(block)
        while view:
            view = view[os.write(descriptor, view) :]

    def sync(self) -> None:
        os.fsync(self._fd())

    def close(self) -> None:
        if self._descriptor is not None:
            descriptor, self._descriptor = self._descriptor, None
            os.close(descriptor)

    def discard(self) -> None:
        """Delete the part. One that was not opened here is somebody else's and stays."""
        if self._descriptor is None:
            return
        if os.name == "nt":  # an open file cannot be deleted there
            self.close()
        with contextlib.suppress(OSError):
            os.unlink(self.path)
        self.close()

    def publish(self, target: Path) -> None:
        """Give the part the file's name. Whatever had that name is replaced, a link too."""
        if os.name == "nt":  # an open file cannot be renamed there
            self.close()
        os.replace(self.path, target)
        self.close()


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


def _transfer(
    response: http.client.HTTPResponse,
    part: _Part,
    digest: hashlib._Hash,
    have: int,
    size: int,
    progress: Progress | None,
) -> int:
    """Write what the site sends after the first ``have`` bytes; return how many are there."""
    while have < size:
        try:
            block = response.read(min(_BLOCK, size - have))
        except (OSError, http.client.HTTPException):
            raise FetchError("stopped", _BROKE) from None
        if not block:
            break
        try:
            part.write(block)
        except OSError as error:
            if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)):
                raise FetchError("disk_full", str(size - have)) from None
            raise FetchError("stopped", _PART_IO) from None
        digest.update(block)
        have += len(block)
        if progress is not None:
            progress(have, size)
    return have


def download(
    url: str,
    dest: str | os.PathLike[str],
    *,
    size: int,
    sha256: str,
    hosts: Sequence[str],
    progress: Progress | None = None,
    timeout: float = 60.0,
    report: dict[str, object] | None = None,
    context: ssl.SSLContext | None = None,
    opening: Opening | None = None,
) -> Path:
    """Fetch ``url`` into ``dest``; return ``dest`` once its size and SHA-256 are the expected ones.

    ``hosts`` are the hosts the address and every redirect must lie on or under.
    ``progress(done, size)`` is called as bytes are hashed, those of an earlier part first;
    ``done`` starts again at 0 when the site sends the whole file although the rest was asked
    for. ``timeout`` is for the connection and for each wait for bytes, in seconds.
    ``report``, when given, is filled with what happened: ``resumed_from`` (bytes already
    there), ``status`` (200, 206 or ``None`` when no request was needed) and
    ``redirect_hosts``.

    What is at ``dest`` beforehand is not looked at and is replaced at the end. The folder of
    ``dest`` must exist. The file and its part are readable and writable by their owner only.

    Raises :class:`FetchError`. The part ``<dest>.part`` is left after ``stopped``,
    ``redirected``, ``gone`` and a ``disk_full`` that came while writing; nothing is left
    after ``not_the_file``, which is said only of a file that has arrived whole.

    ``context`` and ``opening`` are for tests and are passed by no command: the context that
    is examined in place of this Python's default one, and what opens an ``https`` address
    in place of the library's handler. Without them :func:`trusted_context` decides and the
    connection is the library's own, with that context.
    """
    target = Path(dest)
    if not _address_ok(url, hosts):
        raise FetchError("bad_request", "the address is not https on an allowed host")
    if size <= 0 or _SHA256.fullmatch(sha256.lower()) is None:
        raise FetchError("bad_request", "size and SHA-256 are required")
    ctx = trusted_context(context)  # before any request: without certificates nothing is asked
    if not target.parent.is_dir():
        raise FetchError("bad_request", "there is no folder for the file")

    part = _Part(target.with_name(target.name + PART_SUFFIX))
    try:
        digest, have = hashlib.sha256(), 0
        if part.open(create=False):
            digest, have = part.digest(size, progress)
        try:
            free = shutil.disk_usage(target.parent).free
        except OSError:
            raise FetchError("bad_request", "there is no folder for the file") from None
        if free < size - have:
            raise FetchError("disk_full", str(size - have))
        if report is not None:
            report.update(resumed_from=have, status=None, redirect_hosts=[])

        extra = b""
        if have < size:
            redirects = _Redirects(hosts)
            try:
                response = _opener(ctx, redirects, opening).open(
                    _request(url, have), timeout=timeout
                )
            except FetchError:
                raise
            except urllib.error.HTTPError as error:
                status = error.code
                error.close()
                if status in (404, 410):
                    raise FetchError("gone") from None
                if status == 416:  # the site's file ends before the part does
                    raise FetchError("stopped", _OTHER_SIZE) from None
                raise FetchError("stopped", f"the site answered {status}") from None
            except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
                raise FetchError("stopped", _why(error)) from None
            with response:
                status = response.status
                if report is not None:
                    report.update(status=status, redirect_hosts=list(redirects.seen))
                if status == 206:
                    span = _content_range(response.headers.get("Content-Range", ""))
                    if span is not None and span[2] != size:
                        raise FetchError("stopped", _OTHER_SIZE)
                    if span != (have, size - 1, size):
                        raise FetchError("stopped", f"the site answered {status}")
                elif status == 200:
                    length = response.headers.get("Content-Length")
                    if length is not None and length.strip() != str(size):
                        raise FetchError("stopped", _OTHER_SIZE)
                    # The site ignored the range, or there was none: from the first byte.
                    digest, have = hashlib.sha256(), 0
                else:
                    raise FetchError("stopped", f"the site answered {status}")
                try:
                    if not part.is_open:
                        part.open(create=True)
                    elif status == 200:
                        part.restart()
                except OSError:
                    raise FetchError("stopped", _PART_IO) from None
                have = _transfer(response, part, digest, have, size, progress)
                if have == size:
                    with contextlib.suppress(OSError, http.client.HTTPException):
                        extra = response.read(1)
            if have < size:
                raise FetchError("stopped", _BROKE)
            if extra:
                part.discard()
                raise FetchError("not_the_file", "more bytes than expected")

        if digest.hexdigest() != sha256.lower():
            part.discard()
            raise FetchError("not_the_file", "another SHA-256 than expected")
        try:
            part.sync()
            part.publish(target)
        except OSError:
            raise FetchError("stopped", _PART_IO) from None
    finally:
        part.close()
    _flush_directory(target.parent)
    return target
