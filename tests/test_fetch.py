"""The download: one file of a known size and SHA-256, fetched over https and resumed.

Almost every test here talks to a small web server that the test itself starts
on this machine. No private key of a test certificate stands in the
repository, so that server speaks plain HTTP, and the tests hand the download
their own way of opening an ``https`` address (``opening``), which leaves out
the encryption and nothing else: the address, the rule for hosts, the
redirects, the headers, the part file and the hash are the real ones. No
command can pass that argument; a test below holds that none does.

What the encryption adds is tried in two places. Where the ``openssl`` command
is at hand (Linux), a certificate is made while the test runs and the library's
own handler fetches through it. And one header request goes to the real site
for every listed model file, with this Python's own certificates. That one
test is opt-in: it runs only where ``WDVA_TEST_NETWORK=1`` is set, so that an
ordinary run of the tests tells no site anything. It is also skipped without a
network, and when ``HF_HUB_OFFLINE=1`` says to stay away from the hub.
"""

from __future__ import annotations

import ast
import contextlib
import copy
import hashlib
import http.client
import http.server
import io
import json
import os
import shutil
import socketserver
import ssl
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

import wdva
from wdva import fetch
from wdva.fetch import FetchError
from wdva.gate import modelstore, readers

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the download belongs to a command that does not run on Windows yet",
)

PACKAGE = Path(wdva.__file__).resolve().parent

BODY = b"".join(hashlib.sha256(n.to_bytes(4, "big")).digest() for n in range(9375))
"""300,000 bytes that stand for a model file."""
SHA = hashlib.sha256(BODY).hexdigest()
BREAKS_AT = 100_000

# A self-signed certificate whose key was deleted when it was made: nobody can show it.
# A context that holds it "has an authority" and trusts no site there is.
NOBODYS_CERTIFICATE = """\
-----BEGIN CERTIFICATE-----
MIIByDCCAW2gAwIBAgIUaFp1kMJI6z1/U2Rhu3hsU3PDEIYwCgYIKoZIzj0EAwIw
ODE2MDQGA1UEAwwtbm9ib2R5IGhvbGRzIHRoZSBrZXkgb2YgdGhpcyB0ZXN0IGNl
cnRpZmljYXRlMCAXDTI2MTEyNjE5NTE0OVoYDzIxMjYxMTAyMTk1MTQ5WjA4MTYw
NAYDVQQDDC1ub2JvZHkgaG9sZHMgdGhlIGtleSBvZiB0aGlzIHRlc3QgY2VydGlm
aWNhdGUwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNCAAR9PnkYOCUaaj4CgVFJhvoe
tP2QPiVjeLXYXfJAht3AZqP7xYbvgg+w2tiP0eykPjOIfDCxirg1iLU6qHcQbN/J
o1MwUTAdBgNVHQ4EFgQU6L1EOTyZCfSmEFWAS/N0Lo0mMS4wHwYDVR0jBBgwFoAU
6L1EOTyZCfSmEFWAS/N0Lo0mMS4wDwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQD
AgNJADBGAiEA70+pJ7bKzEGq2HvOVCDojifhwOiwATl4fGKwmFBmYiECIQCNhJy2
lwrh1Zs4Fgyrvc5/YlZxkaYNQdwEgeszdBKang==
-----END CERTIFICATE-----
"""

SECRET = "hf_this_must_never_be_sent"
TOKEN_VARIABLES = ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "HUGGINGFACE_TOKEN", "HF_API_TOKEN")
SENT_HEADERS = {"host", "user-agent", "accept", "accept-encoding", "connection", "range"}


# -- the server of these tests --------------------------------------------------------------


class Site:
    """What the two servers saw, and where they listen."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.plain_seen: list[str] = []
        self.release = threading.Event()
        self.port = 0
        self.plain_port = 0
        self.scheme_seen = "https"

    @property
    def base(self) -> str:
        return f"https://127.0.0.1:{self.port}"

    def ranges(self, since: int = 0) -> list[str | None]:
        return [request["headers"].get("range") for request in self.seen[since:]]


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    site: Site

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a client that hangs up early is part of several tests


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_HEAD(self) -> None:
        self._answer()

    def do_GET(self) -> None:
        self._answer()

    def _head(self, status: int, **headers: str) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()

    def _body(self, data: bytes) -> None:
        if self.command != "HEAD":
            self.wfile.write(data)

    def _redirect(self, where: str, status: int = 302, **headers: str) -> None:
        self._head(status, Location=where, Content_Length="0", **headers)

    def _answer(self) -> None:
        site = self.server.site
        port = self.server.server_address[1]
        site.seen.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {name.lower(): value for name, value in self.headers.items()},
            }
        )
        path = self.path
        whole = str(len(BODY))
        asked = self.headers.get("Range")
        start = int(asked.removeprefix("bytes=").split("-")[0]) if asked else 0

        if path == "/redir-http":
            self._redirect(f"http://127.0.0.1:{site.plain_port}/file")
        elif path == "/redir-other":
            self._redirect(f"https://localhost:{port}/file")
        elif path == "/redir-same":
            self._redirect(f"https://127.0.0.1:{port}/file")
        elif path == "/redir-relative":
            self._redirect("/file")
        elif path == "/redir-308":
            self._redirect("/file", status=308)
        elif path == "/redir-user":
            self._redirect(f"https://user:password@127.0.0.1:{port}/file")
        elif path == "/redir-loop":
            self._redirect("/redir-loop")
        elif path == "/redir-cookie":
            self._redirect("/file", Set_Cookie="session=abc; Path=/")
        elif path in ("/gone", "/gone-410", "/forbidden", "/unavailable"):
            status = {"/gone": 404, "/gone-410": 410, "/forbidden": 403, "/unavailable": 503}
            self._head(status[path], Content_Length="0")
        elif path == "/wrongsize":
            self._head(200, Content_Length=str(len(BODY) + 5))
            self._body(BODY + b"extra")
        elif path == "/broken":  # promises everything, sends the beginning, hangs up
            self._head(200, Content_Length=whole)
            self._body(BODY[:BREAKS_AT])
            self.wfile.flush()
            self.close_connection = True
        elif path == "/stall":  # sends the beginning and then nothing for a long time
            self._head(200, Content_Length=whole)
            self._body(BODY[:1000])
            self.wfile.flush()
            site.release.wait(20)
            self.close_connection = True
        elif path == "/slow":  # does not answer for a long time
            site.release.wait(20)
            self._head(200, Content_Length=whole)
            self._body(BODY)
        elif path in ("/no-length", "/no-length-more"):
            self._head(200, Connection="close")
            self._body(BODY + (b"more" if path.endswith("more") else b""))
            self.close_connection = True
        elif path == "/other-total" and asked:
            rest = BODY[start:] + b"x"
            self._head(
                206,
                Content_Range=f"bytes {start}-{len(BODY)}/{len(BODY) + 1}",
                Content_Length=str(len(rest)),
            )
            self._body(rest)
        elif path == "/other-range" and asked:
            rest = BODY[start + 10 :]
            self._head(
                206,
                Content_Range=f"bytes {start + 10}-{len(BODY) - 1}/{whole}",
                Content_Length=str(len(rest)),
            )
            self._body(rest)
        elif path == "/file" and asked:
            if start >= len(BODY):
                self._head(416, Content_Length="0")
                return
            rest = BODY[start:]
            self._head(
                206,
                Content_Range=f"bytes {start}-{len(BODY) - 1}/{whole}",
                Content_Length=str(len(rest)),
            )
            self._body(rest)
        elif path == "/short" and asked:  # a site whose file ends before the part does
            self._head(416, Content_Length="0")
        elif path in ("/file", "/no-ranges", "/other-total", "/other-range", "/short"):
            self._head(200, Content_Length=whole, Accept_Ranges="bytes")
            self._body(BODY)
        else:
            self._head(404, Content_Length="0")


class _PlainHandler(http.server.BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self.server.site.plain_seen.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)


def _serve(handler: type[http.server.BaseHTTPRequestHandler], site: Site) -> _Server:
    server = _Server(("127.0.0.1", 0), handler)
    server.site = site
    return server


def _run(server: socketserver.BaseServer) -> None:
    threading.Thread(target=server.serve_forever, daemon=True).start()


@pytest.fixture(scope="module")
def servers() -> Iterator[Site]:
    site = Site()
    plain = _serve(_PlainHandler, site)
    main = _serve(_Handler, site)
    site.port = main.server_address[1]
    site.plain_port = plain.server_address[1]
    for server in (plain, main):
        _run(server)
    try:
        yield site
    finally:
        site.release.set()
        for server in (plain, main):
            server.shutdown()
            server.server_close()


@pytest.fixture(autouse=True)
def quiet_surroundings(monkeypatch: pytest.MonkeyPatch) -> None:
    """No proxy of the machine the tests run on, and a token that must never be sent."""
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    for name in TOKEN_VARIABLES:
        monkeypatch.setenv(name, SECRET)
    # A bare context must count as "no authority" on a Mac too, whatever that Mac ships.
    monkeypatch.setattr(fetch, "MACOS_BUNDLE", os.devnull + ".no-such-bundle")


@pytest.fixture
def site(servers: Site) -> Iterator[Site]:
    """The servers with nothing seen yet. Afterwards: nothing but the download's own headers."""
    servers.seen.clear()
    servers.plain_seen.clear()
    servers.release = threading.Event()
    yield servers
    servers.release.set()
    assert servers.plain_seen == [], "a request reached the plain-http server"
    for request in servers.seen:
        headers = request["headers"]
        assert set(headers) <= SENT_HEADERS, sorted(headers)
        assert headers["user-agent"] == fetch.USER_AGENT
        assert headers["accept-encoding"] == "identity"
        assert SECRET not in str(headers)


def trusting_nobody() -> ssl.SSLContext:
    """A context that checks certificates and holds one authority whose key nobody has."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=NOBODYS_CERTIFICATE)
    return context


class _Unencrypted(urllib.request.HTTPSHandler):
    """Opens an ``https`` address without the encryption, for the server of these tests."""

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(http.client.HTTPConnection, req)


def unencrypted(context: ssl.SSLContext) -> urllib.request.BaseHandler:
    return _Unencrypted(context=context)


def get(site: Site, path: str, folder: Path, **arguments: Any) -> Path:
    arguments.setdefault("hosts", ("127.0.0.1",))
    arguments.setdefault("context", trusting_nobody())
    arguments.setdefault("opening", unencrypted)
    arguments.setdefault("size", len(BODY))
    arguments.setdefault("sha256", SHA)
    return fetch.download(site.base + path, folder / "model.bin", **arguments)


def get_into(site: Site, path: str, dest: Path) -> Path:
    return fetch.download(
        site.base + path,
        dest,
        size=len(BODY),
        sha256=SHA,
        hosts=("127.0.0.1",),
        context=trusting_nobody(),
        opening=unencrypted,
    )


def refused(code: str, call: Callable[[], object]) -> FetchError:
    with pytest.raises(FetchError) as raised:
        call()
    assert raised.value.code == code, f"{raised.value.code} ({raised.value.detail})"
    assert raised.value.code in fetch.CODES
    return raised.value


def names_in(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


# -- a fetch, and going on after a break ----------------------------------------------------


def test_a_full_fetch_names_the_file_and_leaves_no_part(site: Site, tmp_path: Path) -> None:
    report: dict[str, object] = {}
    old = os.umask(0)
    try:
        out = get(site, "/file", tmp_path, report=report)
    finally:
        os.umask(old)
    assert out == tmp_path / "model.bin"
    assert out.read_bytes() == BODY
    assert names_in(tmp_path) == ["model.bin"]
    assert mode_of(out) == 0o600  # nobody else can change it, whatever the shell masks
    assert report == {"resumed_from": 0, "status": 200, "redirect_hosts": []}
    assert [request["method"] for request in site.seen] == ["GET"]
    assert site.ranges() == [None]


def test_a_broken_download_keeps_its_part_and_the_next_call_asks_for_the_rest(
    site: Site, tmp_path: Path
) -> None:
    error = refused("stopped", lambda: get(site, "/broken", tmp_path))
    assert error.detail == "the connection broke"
    part = tmp_path / "model.bin.part"
    assert names_in(tmp_path) == ["model.bin.part"]
    assert part.read_bytes() == BODY[:BREAKS_AT]
    assert mode_of(part) == 0o600

    before = len(site.seen)
    report: dict[str, object] = {}
    out = get(site, "/file", tmp_path, report=report)
    assert out.read_bytes() == BODY
    assert names_in(tmp_path) == ["model.bin"]
    assert site.ranges(before) == [f"bytes={BREAKS_AT}-"]
    assert report == {"resumed_from": BREAKS_AT, "status": 206, "redirect_hosts": []}


def test_a_complete_part_is_hashed_and_named_without_any_request(
    site: Site, tmp_path: Path
) -> None:
    # A request for "the rest" of a complete file is answered with an error by the real site.
    (tmp_path / "model.bin.part").write_bytes(BODY)
    report: dict[str, object] = {}
    out = get(site, "/file", tmp_path, report=report)
    assert out.read_bytes() == BODY
    assert site.seen == []
    assert report == {"resumed_from": len(BODY), "status": None, "redirect_hosts": []}
    assert names_in(tmp_path) == ["model.bin"]
    assert mode_of(out) == 0o600


def test_progress_counts_the_part_first_and_then_what_arrives(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fetch, "_BLOCK", 50_000)
    calls: list[tuple[int, int]] = []

    def progress(done: int, size: int) -> None:
        calls.append((done, size))

    get(site, "/file", tmp_path, progress=progress)
    assert calls == [(n, 300_000) for n in range(50_000, 300_001, 50_000)]

    (tmp_path / "model.bin").unlink()
    (tmp_path / "model.bin.part").write_bytes(BODY[:BREAKS_AT])
    calls.clear()
    get(site, "/file", tmp_path, progress=progress)
    assert calls == [(n, 300_000) for n in range(50_000, 300_001, 50_000)]

    # A site that sends everything although the rest was asked for: counted again from 0.
    (tmp_path / "model.bin").unlink()
    (tmp_path / "model.bin.part").write_bytes(BODY[:BREAKS_AT])
    calls.clear()
    get(site, "/no-ranges", tmp_path, progress=progress)
    assert [done for done, _ in calls] == [50_000, 100_000, *range(50_000, 300_001, 50_000)]


def test_a_site_that_ignores_the_range_is_read_again_from_the_start(
    site: Site, tmp_path: Path
) -> None:
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])
    report: dict[str, object] = {}
    out = get(site, "/no-ranges", tmp_path, report=report)
    assert out.read_bytes() == BODY
    assert site.ranges() == ["bytes=50000-"]
    assert report == {"resumed_from": 50_000, "status": 200, "redirect_hosts": []}


def test_a_part_longer_than_the_file_is_thrown_away(site: Site, tmp_path: Path) -> None:
    (tmp_path / "model.bin.part").write_bytes(BODY + b"more")
    report: dict[str, object] = {}
    out = get(site, "/file", tmp_path, report=report)
    assert out.read_bytes() == BODY
    assert site.ranges() == [None]
    assert report["resumed_from"] == 0


def test_an_empty_part_is_a_start_from_nothing(site: Site, tmp_path: Path) -> None:
    (tmp_path / "model.bin.part").write_bytes(b"")
    assert get(site, "/file", tmp_path).read_bytes() == BODY
    assert site.ranges() == [None]


def test_a_part_of_another_file_ends_in_a_wrong_hash_and_is_deleted(
    site: Site, tmp_path: Path
) -> None:
    (tmp_path / "model.bin.part").write_bytes(b"x" * 50_000)
    error = refused("not_the_file", lambda: get(site, "/file", tmp_path))
    assert error.detail == "another SHA-256 than expected"
    assert names_in(tmp_path) == []
    # The next call starts clean and gets the file.
    assert get(site, "/file", tmp_path).read_bytes() == BODY


def test_an_interrupted_download_keeps_what_it_wrote(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fetch, "_BLOCK", 50_000)

    def stop(done: int, size: int) -> None:
        if done >= 150_000:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        get(site, "/file", tmp_path, progress=stop)
    assert (tmp_path / "model.bin.part").read_bytes() == BODY[:150_000]
    before = len(site.seen)
    assert get(site, "/file", tmp_path).read_bytes() == BODY
    assert site.ranges(before) == ["bytes=150000-"]


def test_what_had_the_files_name_is_replaced_and_a_link_is_not_written_through(
    site: Site, tmp_path: Path
) -> None:
    victim = tmp_path / "somebody-elses.bin"
    victim.write_bytes(b"keep me")
    (tmp_path / "model.bin").symlink_to(victim)
    out = get(site, "/file", tmp_path)
    assert not out.is_symlink()
    assert out.read_bytes() == BODY
    assert victim.read_bytes() == b"keep me"


def test_what_the_download_leaves_is_what_the_model_store_finds(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The two modules do not import each other. They meet in the folder: in the part's name,
    # and in a mode of the finished file that the store takes for a file nobody else changed.
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    listed = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
    made_up = copy.deepcopy(listed["rows"][0])
    made_up["id"] = "made-up.q4"
    made_up["file"].update(name="made-up.q4.gguf", bytes=len(BODY), sha256=SHA)
    listed["rows"] = [made_up]
    row = readers.parse(listed).rows[0]

    modelstore.ensure_dir()
    assert tmp_path in modelstore.file_path(row).parents
    assert modelstore.state(row) == "missing"
    old = os.umask(0)  # a shell that masks nothing must not make the file one others can write
    try:
        refused("stopped", lambda: get_into(site, "/broken", modelstore.file_path(row)))
        assert modelstore.state(row) == "arriving"
        assert modelstore.part_path(row).read_bytes() == BODY[:BREAKS_AT]
        assert get_into(site, "/file", modelstore.file_path(row)) == modelstore.file_path(row)
    finally:
        os.umask(old)
    assert modelstore.state(row) == "present"
    assert modelstore.verify(row) is True
    assert names_in(modelstore.check_dir()) == ["made-up.q4.gguf"]


# -- the wrong file -------------------------------------------------------------------------


def test_a_wrong_hash_is_refused_and_nothing_is_left(site: Site, tmp_path: Path) -> None:
    error = refused("not_the_file", lambda: get(site, "/file", tmp_path, sha256="0" * 64))
    assert error.detail == "another SHA-256 than expected"
    assert names_in(tmp_path) == []


def test_a_hash_in_capitals_is_the_same_hash(site: Site, tmp_path: Path) -> None:
    assert get(site, "/file", tmp_path, sha256=SHA.upper()).read_bytes() == BODY


OTHER_SIZE = "the site answered with a file of another size"


def test_another_size_announced_stops_the_download_and_one_that_arrives_is_refused(
    site: Site, tmp_path: Path
) -> None:
    """Decision L4.8: a size that is only announced deletes nothing; a file that arrived does."""
    error = refused("stopped", lambda: get(site, "/wrongsize", tmp_path))
    assert error.detail == OTHER_SIZE
    assert names_in(tmp_path) == []  # no byte was read, so no part was begun

    # One byte fewer expected than the site has, with the right hash of that beginning.
    shorter = hashlib.sha256(BODY[:-1]).hexdigest()
    error = refused(
        "stopped",
        lambda: get(site, "/file", tmp_path, size=len(BODY) - 1, sha256=shorter),
    )
    assert error.detail == OTHER_SIZE
    assert names_in(tmp_path) == []

    # A site that announces no size and sends more than expected: a file that arrived
    # whole with another size, and that one is deleted.
    error = refused("not_the_file", lambda: get(site, "/no-length-more", tmp_path))
    assert error.detail == "more bytes than expected"
    assert names_in(tmp_path) == []

    # And one that announces none and sends exactly the file.
    assert get(site, "/no-length", tmp_path).read_bytes() == BODY


def test_another_size_announced_for_the_rest_keeps_the_part_that_is_there(
    site: Site, tmp_path: Path
) -> None:
    """What stands between this computer and the site may have answered, not the site."""
    part = tmp_path / "model.bin.part"
    # The rest of a file with another total; a file that ends before the part does; and
    # the whole of another file where the rest was asked for.
    for path in ("/other-total", "/short", "/wrongsize"):
        part.write_bytes(BODY[:50_000])
        error = refused("stopped", lambda path=path: get(site, path, tmp_path))
        assert error.detail == OTHER_SIZE, path
        assert names_in(tmp_path) == ["model.bin.part"], path
        assert part.read_bytes() == BODY[:50_000], path
    # Asked again of the right address, the download goes on from that part.
    report: dict[str, object] = {}
    assert get(site, "/file", tmp_path, report=report).read_bytes() == BODY
    assert report["resumed_from"] == 50_000
    assert names_in(tmp_path) == ["model.bin"]


def test_a_rest_that_starts_elsewhere_stops_the_download_and_keeps_the_part(
    site: Site, tmp_path: Path
) -> None:
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])
    error = refused("stopped", lambda: get(site, "/other-range", tmp_path))
    assert error.detail == "the site answered 206"
    assert (tmp_path / "model.bin.part").read_bytes() == BODY[:50_000]


# -- redirects ------------------------------------------------------------------------------


def test_a_redirect_to_plain_http_is_refused_and_not_followed(site: Site, tmp_path: Path) -> None:
    error = refused("redirected", lambda: get(site, "/redir-http", tmp_path))
    assert error.detail == "http://127.0.0.1"
    assert site.plain_seen == []
    assert len(site.seen) == 1
    assert names_in(tmp_path) == []


def test_a_redirect_to_a_host_that_is_not_listed_is_refused_and_that_host_not_asked(
    site: Site, tmp_path: Path
) -> None:
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])
    error = refused("redirected", lambda: get(site, "/redir-other", tmp_path))
    assert error.detail == "https://localhost"
    assert [request["path"] for request in site.seen] == ["/redir-other"]
    assert (tmp_path / "model.bin.part").read_bytes() == BODY[:50_000]  # the part is kept


def test_a_redirect_to_a_listed_host_is_followed(site: Site, tmp_path: Path) -> None:
    report: dict[str, object] = {}
    out = get(site, "/redir-other", tmp_path, hosts=("127.0.0.1", "localhost"), report=report)
    assert out.read_bytes() == BODY
    assert report == {"resumed_from": 0, "status": 200, "redirect_hosts": ["localhost"]}
    assert [request["path"] for request in site.seen] == ["/redir-other", "/file"]


def test_the_range_goes_along_through_a_redirect(site: Site, tmp_path: Path) -> None:
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])
    assert get(site, "/redir-same", tmp_path).read_bytes() == BODY
    assert site.ranges() == ["bytes=50000-", "bytes=50000-"]


@pytest.mark.parametrize("path", ["/redir-relative", "/redir-308"])
def test_a_redirect_on_the_same_host_is_followed(site: Site, tmp_path: Path, path: str) -> None:
    report: dict[str, object] = {}
    assert get(site, path, tmp_path, report=report).read_bytes() == BODY
    assert report["redirect_hosts"] == ["127.0.0.1"]


def test_a_redirect_that_carries_a_name_and_a_password_is_refused(
    site: Site, tmp_path: Path
) -> None:
    error = refused("redirected", lambda: get(site, "/redir-user", tmp_path))
    assert error.detail == "https://127.0.0.1"  # where to, without what the address carried
    assert len(site.seen) == 1


def test_a_redirect_in_a_circle_ends(site: Site, tmp_path: Path) -> None:
    error = refused("stopped", lambda: get(site, "/redir-loop", tmp_path))
    assert error.detail == "the site answered 302"
    assert 2 <= len(site.seen) <= 6


def test_a_cookie_the_site_sets_is_not_sent_back(site: Site, tmp_path: Path) -> None:
    assert get(site, "/redir-cookie", tmp_path).read_bytes() == BODY
    assert [request["path"] for request in site.seen] == ["/redir-cookie", "/file"]
    assert all("cookie" not in request["headers"] for request in site.seen)


# -- what is sent ---------------------------------------------------------------------------


def test_no_token_and_no_cookie_is_sent_and_the_client_has_a_generic_name(
    site: Site, tmp_path: Path
) -> None:
    for name in TOKEN_VARIABLES:
        assert os.environ[name] == SECRET
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])
    get(site, "/redir-same", tmp_path)
    assert len(site.seen) == 2
    for request in site.seen:
        headers = request["headers"]
        assert "authorization" not in headers
        assert "cookie" not in headers
        assert SECRET not in str(request)
        assert headers == {
            "host": f"127.0.0.1:{site.port}",
            "user-agent": "fetch/1",
            "accept": "*/*",
            "accept-encoding": "identity",
            "connection": "close",
            "range": "bytes=50000-",
        }
    assert fetch.USER_AGENT == "fetch/1"
    source = Path(fetch.__file__).read_text(encoding="utf-8")
    assert "os.environ" not in source  # the module itself reads no variable
    assert "getenv" not in source


# -- what stops a download ------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/gone", "/gone-410", "/no-such-path"])
def test_an_address_that_answers_not_found_is_gone(site: Site, tmp_path: Path, path: str) -> None:
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])
    error = refused("gone", lambda: get(site, path, tmp_path))
    assert error.detail == ""
    assert (tmp_path / "model.bin.part").read_bytes() == BODY[:50_000]


@pytest.mark.parametrize(("path", "status"), [("/forbidden", 403), ("/unavailable", 503)])
def test_an_error_of_the_site_stops_the_download_and_keeps_the_part(
    site: Site, tmp_path: Path, path: str, status: int
) -> None:
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])
    error = refused("stopped", lambda: get(site, path, tmp_path))
    assert error.detail == f"the site answered {status}"
    assert (tmp_path / "model.bin.part").read_bytes() == BODY[:50_000]


def test_nobody_listening_is_no_connection(site: Site, tmp_path: Path) -> None:
    closed = _serve(_Handler, site)
    port = closed.server_address[1]
    closed.server_close()
    error = refused(
        "stopped",
        lambda: fetch.download(
            f"https://127.0.0.1:{port}/file",
            tmp_path / "model.bin",
            size=len(BODY),
            sha256=SHA,
            hosts=("127.0.0.1",),
            context=trusting_nobody(),
            opening=unencrypted,
        ),
    )
    assert error.detail == "no connection"
    assert names_in(tmp_path) == []


def test_a_site_that_does_not_answer_in_time_is_no_connection(site: Site, tmp_path: Path) -> None:
    error = refused("stopped", lambda: get(site, "/slow", tmp_path, timeout=0.3))
    assert error.detail == "no connection"
    assert names_in(tmp_path) == []


def test_a_site_that_stops_sending_breaks_the_connection(site: Site, tmp_path: Path) -> None:
    error = refused("stopped", lambda: get(site, "/stall", tmp_path, timeout=0.3))
    assert error.detail == "the connection broke"
    assert names_in(tmp_path) == ["model.bin.part"]


class _Usage:
    def __init__(self, free: int) -> None:
        self.free = free


def test_too_little_free_disk_is_said_before_any_request(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Path] = []

    def usage(path: Path) -> _Usage:
        asked.append(Path(path))
        return _Usage(199_999)

    monkeypatch.setattr(fetch.shutil, "disk_usage", usage)
    error = refused("disk_full", lambda: get(site, "/file", tmp_path))
    assert error.detail == str(len(BODY))
    assert asked == [tmp_path]
    assert site.seen == []
    assert names_in(tmp_path) == []

    # What is already there does not have to fit a second time.
    (tmp_path / "model.bin.part").write_bytes(BODY[:BREAKS_AT])
    error = refused("disk_full", lambda: get(site, "/file", tmp_path))
    assert error.detail == "200000"
    assert site.seen == []
    monkeypatch.setattr(fetch.shutil, "disk_usage", lambda path: _Usage(200_000))
    assert get(site, "/file", tmp_path).read_bytes() == BODY


def test_a_disk_that_fills_while_writing_keeps_the_part(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fetch, "_BLOCK", 50_000)
    real = fetch._Part.write
    written = 0

    def write(self: fetch._Part, block: bytes) -> None:
        nonlocal written
        if written >= 100_000:
            raise OSError(28, "No space left on device")
        real(self, block)
        written += len(block)

    monkeypatch.setattr(fetch._Part, "write", write)
    error = refused("disk_full", lambda: get(site, "/file", tmp_path))
    assert error.detail == "200000"
    assert (tmp_path / "model.bin.part").read_bytes() == BODY[:100_000]

    def broken(self: fetch._Part, block: bytes) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(fetch._Part, "write", broken)
    error = refused("stopped", lambda: get(site, "/file", tmp_path))
    assert error.detail == "the part file could not be read or written"


# -- the part file --------------------------------------------------------------------------


def test_a_link_or_a_folder_in_the_parts_place_stops_the_download_before_any_request(
    site: Site, tmp_path: Path
) -> None:
    victim = tmp_path / "somebody-elses.bin"
    victim.write_bytes(BODY[:50_000])
    part = tmp_path / "model.bin.part"
    part.symlink_to(victim)
    error = refused("stopped", lambda: get(site, "/file", tmp_path))
    assert error.detail == "the part file is not a plain file"
    assert victim.read_bytes() == BODY[:50_000]
    assert part.is_symlink()

    part.unlink()
    part.symlink_to(tmp_path / "nowhere")
    error = refused("stopped", lambda: get(site, "/file", tmp_path))
    assert error.detail == "the part file is not a plain file"
    assert not (tmp_path / "nowhere").exists()

    part.unlink()
    part.mkdir()
    error = refused("stopped", lambda: get(site, "/file", tmp_path))
    assert error.detail == "the part file is not a plain file"

    part.rmdir()
    os.mkfifo(part)  # must not wait for somebody to write into it
    error = refused("stopped", lambda: get(site, "/file", tmp_path))
    assert error.detail == "the part file is not a plain file"
    assert site.seen == []


def test_a_part_whose_mode_cannot_be_set_stops_the_download(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A part that this user may write and does not own: the finished file would not be one
    # that only its owner can change.
    (tmp_path / "model.bin.part").write_bytes(BODY[:50_000])

    def refuse(descriptor: int, mode: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(fetch.os, "fchmod", refuse)
    error = refused("stopped", lambda: get(site, "/file", tmp_path))
    assert error.detail == "the part file could not be read or written"
    assert site.seen == []
    assert (tmp_path / "model.bin.part").read_bytes() == BODY[:50_000]


def test_a_second_download_of_the_same_file_does_not_write_into_the_first(
    site: Site, tmp_path: Path
) -> None:
    first = fetch._Part(tmp_path / "model.bin.part")
    assert first.open(create=True) is True
    first.write(BODY[:1000])
    try:
        error = refused("stopped", lambda: get(site, "/file", tmp_path))
        assert error.detail == "another program is writing the part file"
        assert site.seen == []
        assert (tmp_path / "model.bin.part").read_bytes() == BODY[:1000]
    finally:
        first.close()
    assert get(site, "/file", tmp_path).read_bytes() == BODY
    assert site.ranges() == ["bytes=1000-"]


def test_a_part_that_got_its_name_while_this_download_waited_is_not_written_into(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Between opening the part and getting its lock, the download that held the lock may
    # have finished and given that very file its name.
    part = tmp_path / "model.bin.part"
    part.write_bytes(BODY)

    def finish_first(descriptor: int) -> bool:
        os.replace(part, tmp_path / "model.bin")
        return True

    monkeypatch.setattr(fetch, "_alone", finish_first)
    error = refused("stopped", lambda: get(site, "/no-ranges", tmp_path))
    assert error.detail == "another program is writing the part file"
    assert (tmp_path / "model.bin").read_bytes() == BODY
    assert site.seen == []

    # The same when a third program has begun a new part under the old name by then.
    (tmp_path / "model.bin").unlink()
    part.write_bytes(BODY)

    def finish_and_begin_again(descriptor: int) -> bool:
        os.replace(part, tmp_path / "model.bin")
        part.write_bytes(b"a new part")
        return True

    monkeypatch.setattr(fetch, "_alone", finish_and_begin_again)
    error = refused("stopped", lambda: get(site, "/no-ranges", tmp_path))
    assert error.detail == "another program is writing the part file"
    assert (tmp_path / "model.bin").read_bytes() == BODY
    assert part.read_bytes() == b"a new part"
    assert site.seen == []


def test_a_part_that_another_program_began_is_not_deleted_for_a_wrong_answer(
    site: Site, tmp_path: Path
) -> None:
    # No part when this download looked; one is there when the site's answer turns out to be
    # another file. It is not this download's to delete.
    part = tmp_path / "model.bin.part"

    class Meanwhile(_Unencrypted):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            part.write_bytes(b"begun by another program")
            return super().https_open(req)

    def opening(context: ssl.SSLContext) -> urllib.request.BaseHandler:
        return Meanwhile(context=context)

    error = refused("stopped", lambda: get(site, "/wrongsize", tmp_path, opening=opening))
    assert error.detail == OTHER_SIZE
    assert part.read_bytes() == b"begun by another program"


def test_a_part_made_by_another_program_after_the_look_stops_the_download(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = fetch._Part.open

    def open_late(self: fetch._Part, *, create: bool) -> bool:
        if create:
            self.path.write_bytes(b"made by another program")
        return real(self, create=create)

    monkeypatch.setattr(fetch._Part, "open", open_late)
    error = refused("stopped", lambda: get(site, "/file", tmp_path))
    assert error.detail == "another program is writing the part file"
    assert (tmp_path / "model.bin.part").read_bytes() == b"made by another program"


# -- what is refused before anything is asked -----------------------------------------------


def test_an_address_that_is_not_https_on_a_listed_host_is_refused_before_any_request(
    site: Site, tmp_path: Path
) -> None:
    for address, hosts in (
        (f"http://127.0.0.1:{site.plain_port}/file", ("127.0.0.1",)),
        (site.base + "/file", ("example.org",)),
        (site.base + "/file", ()),
        (f"https://user:password@127.0.0.1:{site.port}/file", ("127.0.0.1",)),
        (f"https://127.0.0.1@localhost:{site.port}/file", ("127.0.0.1",)),
        (f"https://127.0.0.1:{site.port}x/file", ("127.0.0.1",)),
        ("ftp://127.0.0.1/file", ("127.0.0.1",)),
        ("file:///etc/hosts", ("127.0.0.1", "")),
        ("//127.0.0.1/file", ("127.0.0.1",)),
        ("", ("127.0.0.1",)),
    ):
        error = refused(
            "bad_request",
            lambda address=address, hosts=hosts: fetch.download(
                address,
                tmp_path / "model.bin",
                size=len(BODY),
                sha256=SHA,
                hosts=hosts,
                context=trusting_nobody(),
                opening=unencrypted,
            ),
        )
        assert error.detail == "the address is not https on an allowed host", address
    assert site.seen == []
    assert names_in(tmp_path) == []


@pytest.mark.parametrize(
    "arguments",
    [{"size": 0}, {"size": -1}, {"sha256": SHA[:-1]}, {"sha256": "g" * 64}, {"sha256": ""}],
)
def test_a_size_and_a_whole_hash_are_required(
    site: Site, tmp_path: Path, arguments: dict[str, Any]
) -> None:
    error = refused("bad_request", lambda: get(site, "/file", tmp_path, **arguments))
    assert error.detail == "size and SHA-256 are required"
    assert site.seen == []


def test_the_folder_for_the_file_must_be_there(site: Site, tmp_path: Path) -> None:
    error = refused("bad_request", lambda: get(site, "/file", tmp_path / "not-made"))
    assert error.detail == "there is no folder for the file"
    assert site.seen == []
    assert names_in(tmp_path) == []  # the download makes no folder


def test_the_rule_for_hosts() -> None:
    allowed = fetch.host_allowed
    hub = readers.DOWNLOAD_HOSTS
    assert hub == ("huggingface.co", "hf.co")
    assert allowed("huggingface.co", hub)
    assert allowed("us.aws.cdn.hf.co", hub)
    assert allowed("cdn-lfs.huggingface.co", hub)
    assert allowed("HF.CO.", ("hf.co",))
    assert allowed("hf.co", ("HF.co",))
    # A name that only ends with the letters, or holds them, is another host.
    assert not allowed("evilhf.co", ("hf.co",))
    assert not allowed("hf.co.example.org", ("hf.co",))
    assert not allowed("huggingface.co.evil.example", hub)
    assert not allowed("co", ("hf.co",))
    assert not allowed(None, ("hf.co",))
    assert not allowed("", ("hf.co",))
    assert not allowed("hf.co", ())
    # Nothing but letters, digits, dots and hyphens is a host's name here.
    for odd in ("evil.example\\.hf.co", "evil.example/.hf.co", "evil.example .hf.co", "::1"):
        assert not allowed(odd, ("hf.co", "::1")), odd
    assert not allowed("evil.example。hf.co", ("hf.co",))
    assert fetch.CODES == (
        "no_certificates",
        "stopped",
        "redirected",
        "gone",
        "not_the_file",
        "disk_full",
        "bad_request",
    )


# -- certificates ---------------------------------------------------------------------------


def test_a_context_without_any_authority_asks_nothing(site: Site, tmp_path: Path) -> None:
    bare = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # checks certificates and holds none
    error = refused("no_certificates", lambda: get(site, "/file", tmp_path, context=bare))
    assert error.detail == ""
    assert site.seen == []
    assert names_in(tmp_path) == []


def test_a_context_that_does_not_check_asks_nothing(site: Site, tmp_path: Path) -> None:
    unchecked = trusting_nobody()
    unchecked.check_hostname = False
    refused("no_certificates", lambda: get(site, "/file", tmp_path, context=unchecked))
    unchecked.verify_mode = ssl.CERT_NONE
    error = refused("no_certificates", lambda: get(site, "/file", tmp_path, context=unchecked))
    assert error.detail == "the context does not check certificates"
    optional = trusting_nobody()
    optional.check_hostname = False
    optional.verify_mode = ssl.CERT_OPTIONAL
    refused("no_certificates", lambda: get(site, "/file", tmp_path, context=optional))
    assert site.seen == []


def test_the_default_context_checks_or_says_that_it_cannot() -> None:
    try:
        context = fetch.trusted_context()
    except FetchError as error:  # a Python without root certificates: said, and nothing more
        said = error.code
    else:
        said = ""
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
    assert said in ("", "no_certificates")


def test_on_a_mac_the_systems_bundle_is_loaded_when_python_has_no_authority(
    tmp_path: Path,
) -> None:
    bundle = tmp_path / "cert.pem"
    bundle.write_text(NOBODYS_CERTIFICATE, encoding="ascii")

    def bare() -> ssl.SSLContext:
        return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    loaded = fetch.trusted_context(bare(), platform="darwin", bundle=str(bundle))
    assert loaded.cert_store_stats()["x509_ca"] == 1
    assert loaded.verify_mode == ssl.CERT_REQUIRED

    # Elsewhere no file of that name is taken.
    for platform in ("linux", "win32"):
        error = refused(
            "no_certificates",
            lambda platform=platform: fetch.trusted_context(
                bare(), platform=platform, bundle=str(bundle)
            ),
        )
        assert error.detail == ""

    # A bundle that is missing, empty or no certificate leaves it at none.
    missing = str(tmp_path / "no-such.pem")
    refused(
        "no_certificates", lambda: fetch.trusted_context(bare(), platform="darwin", bundle=missing)
    )
    for text in ("", "not a certificate\n"):
        bundle.write_text(text, encoding="ascii")
        refused(
            "no_certificates",
            lambda: fetch.trusted_context(bare(), platform="darwin", bundle=str(bundle)),
        )

    # A context that already has authorities is left as it is.
    bundle.write_text("not a certificate\n", encoding="ascii")
    kept = fetch.trusted_context(trusting_nobody(), platform="darwin", bundle=str(bundle))
    assert kept.cert_store_stats()["x509_ca"] == 1
    # The bundle a Mac ships; the fixture of this file put a name in its place that no Mac has.
    assert 'MACOS_BUNDLE = "/etc/ssl/cert.pem"' in Path(fetch.__file__).read_text(encoding="utf-8")


def test_certificates_kept_as_single_files_in_a_folder_count_as_certificates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Where the system keeps one file per authority, they are read when a connection needs
    # them, and the count says 0 before that. Such a Python must not be told it has none.
    folder = tmp_path / "certs"
    folder.mkdir()

    class Paths:
        capath: str | None = str(folder)

    monkeypatch.setattr(
        ssl, "create_default_context", lambda: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    )
    monkeypatch.setattr(ssl, "get_default_verify_paths", Paths)

    refused("no_certificates", lambda: fetch.trusted_context(platform="linux"))  # an empty folder
    (folder / "4a6481c9.0").write_text(NOBODYS_CERTIFICATE, encoding="ascii")
    context = fetch.trusted_context(platform="linux")
    assert context.cert_store_stats()["x509_ca"] == 0
    assert context.verify_mode == ssl.CERT_REQUIRED

    # The rule is about this Python's default context, not about one that is handed in.
    refused(
        "no_certificates",
        lambda: fetch.trusted_context(ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), platform="linux"),
    )
    Paths.capath = None
    refused("no_certificates", lambda: fetch.trusted_context(platform="linux"))
    Paths.capath = str(tmp_path / "no-such-folder")
    refused("no_certificates", lambda: fetch.trusted_context(platform="linux"))


def test_a_certificate_that_cannot_be_checked_stops_the_download(
    site: Site, tmp_path: Path
) -> None:
    # What the library raises when the site's certificate is not one the context trusts.
    class Untrusted(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            raise urllib.error.URLError(
                ssl.SSLCertVerificationError(1, "certificate verify failed")
            )

    error = refused(
        "stopped", lambda: get(site, "/file", tmp_path, opening=lambda context: Untrusted())
    )
    assert error.detail == "the site's certificate could not be checked"
    assert site.seen == []
    assert names_in(tmp_path) == []


# -- a proxy --------------------------------------------------------------------------------


class _Proxy(socketserver.ThreadingTCPServer):
    """Notes what it is asked to connect to, and refuses."""

    daemon_threads = True
    allow_reuse_address = True
    asked: list[str]


class _ProxyHandler(socketserver.StreamRequestHandler):
    server: _Proxy

    def handle(self) -> None:
        lines = []
        while True:
            line = self.rfile.readline(65536)
            if not line.strip():
                break
            lines.append(line.decode("latin-1").strip())
        self.server.asked.append("\n".join(lines))
        self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")


def test_a_proxy_that_the_environment_names_carries_the_connection_and_learns_no_more(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = _Proxy(("127.0.0.1", 0), _ProxyHandler)
    proxy.asked = []
    _run(proxy)
    try:
        monkeypatch.undo()  # the machine's own settings again, then only this proxy
        for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
            monkeypatch.delenv(name.upper(), raising=False)
        monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{proxy.server_address[1]}")
        monkeypatch.setenv("HF_TOKEN", SECRET)
        monkeypatch.setattr(fetch, "MACOS_BUNDLE", os.devnull + ".no-such-bundle")

        # Without certificates the proxy is not asked either.
        bare = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        refused("no_certificates", lambda: get(site, "/file", tmp_path, context=bare))
        assert proxy.asked == []

        error = refused("stopped", lambda: get(site, "/file", tmp_path))
        assert error.detail == "no connection"
    finally:
        proxy.shutdown()
        proxy.server_close()
    assert site.seen == []  # the request went to the proxy, which refused
    assert len(proxy.asked) == 1
    lines = proxy.asked[0].split("\n")
    assert lines[0].startswith(f"CONNECT 127.0.0.1:{site.port} HTTP/1.")
    assert SECRET not in proxy.asked[0]
    assert "/file" not in proxy.asked[0]  # a proxy hears the host, not which file
    assert {line.split(":")[0].lower() for line in lines[1:]} <= {"host"}


# -- the opener -----------------------------------------------------------------------------


def test_the_opener_has_no_way_to_open_anything_but_https() -> None:
    opener = fetch._opener(trusting_nobody(), fetch._Redirects(("127.0.0.1",)))
    kinds = sorted(type(handler).__name__ for handler in opener.handlers)
    # With a proxy named, the library's handler for one comes in as a seventh.
    assert kinds == [
        "HTTPDefaultErrorHandler",
        "HTTPErrorProcessor",
        "HTTPSHandler",
        "UnknownHandler",
        "_Redirects",
    ]
    assert opener.addheaders == []
    for address in ("http://127.0.0.1:9/x", "ftp://127.0.0.1/x", "file:///etc/hosts", "data:,x"):
        with pytest.raises(urllib.error.URLError, match="unknown url type"):
            opener.open(address, timeout=1)


def test_a_redirect_takes_along_the_downloads_own_headers_and_no_other() -> None:
    # The library's handler copies every header of a request to wherever the site points.
    redirects = fetch._Redirects(("example.org",))
    request = fetch._request("https://example.org/a", 100)
    request.add_header("Authorization", "Bearer " + SECRET)
    request.add_header("Cookie", "session=abc")
    request.add_header("X-Anything", "else")
    followed = redirects.redirect_request(
        request, io.BytesIO(), 302, "Found", Message(), "https://cdn.example.org/b"
    )
    assert followed is not None
    assert followed.full_url == "https://cdn.example.org/b"
    assert followed.get_method() == "GET"
    assert dict(followed.header_items()) == {
        "User-agent": "fetch/1",
        "Accept": "*/*",
        "Range": "bytes=100-",
    }
    assert redirects.seen == ["cdn.example.org"]
    with pytest.raises(FetchError) as raised:
        redirects.redirect_request(
            request, io.BytesIO(), 302, "Found", Message(), "https://example.com/b"
        )
    assert (raised.value.code, raised.value.detail) == ("redirected", "https://example.com")
    assert redirects.seen == ["cdn.example.org"]


def header_request(
    address: str,
    hosts: tuple[str, ...],
    context: ssl.SSLContext | None = None,
    opening: fetch.Opening | None = None,
) -> tuple[int, Message, list[str]]:
    """Ask for the headers only, with the download's own opener, context and rule for hosts."""
    redirects = fetch._Redirects(hosts)
    request = fetch._request(address, 0)
    request.method = "HEAD"
    opener = fetch._opener(fetch.trusted_context(context), redirects, opening)
    with opener.open(request, timeout=30) as response:
        return response.status, response.headers, list(redirects.seen)


def test_a_header_request_stays_one_through_a_redirect(site: Site) -> None:
    status, headers, hosts = header_request(
        site.base + "/redir-same", ("127.0.0.1",), trusting_nobody(), unencrypted
    )
    assert status == 200
    assert headers["Content-Length"] == str(len(BODY))
    assert hosts == ["127.0.0.1"]
    assert [request["method"] for request in site.seen] == ["HEAD", "HEAD"]


# -- with the encryption: a certificate made for the test -----------------------------------


@pytest.fixture(scope="module")
def encrypted(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Site, Path]]:
    """The same server behind TLS, with a certificate and a key made now and thrown away."""
    openssl = shutil.which("openssl")
    if sys.platform != "linux" or openssl is None:
        pytest.skip("needs the openssl command on Linux to make a certificate for the test")
    folder = tmp_path_factory.mktemp("tls")
    certificate, key = folder / "cert.pem", folder / "key.pem"
    made = subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
            "-days",
            "2",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
        ],
        capture_output=True,
        timeout=120,
        check=False,
    )
    if made.returncode != 0:
        pytest.skip("the openssl command could not make a certificate")
    site = Site()
    server = _serve(_Handler, site)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certificate, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    site.port = server.server_address[1]
    _run(server)
    try:
        yield site, certificate
    finally:
        server.shutdown()
        server.server_close()
        key.unlink()


def test_with_the_librarys_own_handler_a_trusted_site_is_fetched_from(
    encrypted: tuple[Site, Path], tmp_path: Path
) -> None:
    site, certificate = encrypted
    site.seen.clear()
    trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trusting.load_verify_locations(cafile=str(certificate))
    report: dict[str, object] = {}
    out = fetch.download(
        f"https://localhost:{site.port}/redir-other",
        tmp_path / "model.bin",
        size=len(BODY),
        sha256=SHA,
        hosts=("localhost",),
        context=trusting,
        report=report,
    )
    assert out.read_bytes() == BODY
    assert report == {"resumed_from": 0, "status": 200, "redirect_hosts": ["localhost"]}
    assert [request["path"] for request in site.seen] == ["/redir-other", "/file"]
    for request in site.seen:
        assert set(request["headers"]) <= SENT_HEADERS
        assert SECRET not in str(request)


def test_with_the_librarys_own_handler_an_untrusted_site_is_not_asked(
    encrypted: tuple[Site, Path], tmp_path: Path
) -> None:
    site, _ = encrypted
    site.seen.clear()
    error = refused(
        "stopped",
        lambda: fetch.download(
            f"https://localhost:{site.port}/file",
            tmp_path / "model.bin",
            size=len(BODY),
            sha256=SHA,
            hosts=("localhost",),
            context=trusting_nobody(),
        ),
    )
    assert error.detail == "the site's certificate could not be checked"
    assert site.seen == []
    assert names_in(tmp_path) == []


def test_with_the_librarys_own_handler_a_certificate_for_another_name_is_refused(
    encrypted: tuple[Site, Path], tmp_path: Path
) -> None:
    site, certificate = encrypted
    site.seen.clear()
    trusting = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trusting.load_verify_locations(cafile=str(certificate))
    error = refused(
        "stopped",
        lambda: fetch.download(
            site.base + "/file",  # the same server by its number, which the certificate lacks
            tmp_path / "model.bin",
            size=len(BODY),
            sha256=SHA,
            hosts=("127.0.0.1",),
            context=trusting,
        ),
    )
    assert error.detail == "the site's certificate could not be checked"
    assert site.seen == []


# -- with the real site: one header request -------------------------------------------------

NETWORK_VARIABLE = "WDVA_TEST_NETWORK"
"""Set to 1, it lets the one test below ask the real site."""


@pytest.mark.parametrize("row", readers.load().rows, ids=lambda row: row.id)
def test_the_real_site_answers_for_a_listed_file_with_its_size(
    row: readers.Row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one test that leaves this machine: headers only, no token, a generic client name.

    It shows what no local server can: that this Python's own certificates check the real
    site (on a Mac, with the system's bundle where Python has none), that the address of a
    listed file answers with the row's size, that its redirect stays on the allowed hosts,
    and that the rest of a file can be asked for.

    It tells the site this machine's network address, so it runs only where somebody asked
    for it with ``WDVA_TEST_NETWORK=1`` (decision L4.7); the CI job "Answers" does.
    """
    if os.environ.get(NETWORK_VARIABLE) != "1":
        pytest.skip(f"{NETWORK_VARIABLE}=1 is not set: an ordinary run tells no site anything")
    if os.environ.get("HF_HUB_OFFLINE") == "1":
        pytest.skip("HF_HUB_OFFLINE=1: the hub is not contacted")
    monkeypatch.undo()  # this machine's own proxy and certificates
    try:
        status, headers, hosts = header_request(readers.address(row), readers.DOWNLOAD_HOSTS)
    except urllib.error.HTTPError as error:
        if error.code in (404, 410):
            raise
        pytest.skip(f"the site answered {error.code}")
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise
        pytest.skip(f"no network: {reason}")
    assert status == 200
    assert headers["Content-Length"] == str(row.file.bytes)
    assert headers["Accept-Ranges"] == "bytes"
    assert hosts, "no redirect: the file is expected on a host under the second listed one"
    assert all(fetch.host_allowed(host, readers.DOWNLOAD_HOSTS) for host in hosts)


@pytest.mark.parametrize("value", [None, "", "0", "true", "yes", "11"])
def test_without_being_asked_for_no_test_goes_to_the_real_site(
    value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision L4.7: only ``WDVA_TEST_NETWORK=1`` lets the header request out."""
    if value is None:
        monkeypatch.delenv(NETWORK_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(NETWORK_VARIABLE, value)
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)

    def never(*args: object, **more: object) -> None:
        raise AssertionError("a request was about to leave this machine")

    monkeypatch.setattr(sys.modules[__name__], "header_request", never)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", never)
    row = readers.load().rows[0]
    # The test is handed a patcher of its own, so that what it undoes is not what stops it here.
    with (
        pytest.MonkeyPatch.context() as its_own,
        pytest.raises(pytest.skip.Exception, match="WDVA_TEST_NETWORK=1 is not set"),
    ):
        test_the_real_site_answers_for_a_listed_file_with_its_size(row, its_own)


# -- what the module is made of -------------------------------------------------------------


def calls_in(path: Path) -> Iterator[tuple[str, ast.Call]]:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            function = node.func
            name = function.attr if isinstance(function, ast.Attribute) else ""
            name = function.id if isinstance(function, ast.Name) else name
            yield name, node


def test_the_module_needs_the_standard_library_alone() -> None:
    tree = ast.parse(Path(fetch.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0  # no relative import: nothing of the package
            imported.add(node.module or "")
    assert {name.split(".")[0] for name in imported} <= set(sys.stdlib_module_names)
    assert not [name for name in imported if name.split(".")[0] == "wdva"]
    assert "urllib.request" in imported


def test_no_code_of_the_package_gives_the_download_a_way_of_opening_or_a_context() -> None:
    # The two arguments are for the tests above. A command that could pass them could switch
    # the check of certificates off, so none does, and none may start to.
    looked_at = 0
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == Path(fetch.__file__).resolve():
            continue
        looked_at += 1
        where = path.relative_to(PACKAGE).as_posix()
        for name, call in calls_in(path):
            given = {keyword.arg for keyword in call.keywords}
            assert "opening" not in given, f"{where}:{call.lineno}"
            if name == "download":
                assert "context" not in given, f"{where}:{call.lineno}"
            assert name != "trusted_context", f"{where}:{call.lineno}"
    assert looked_at > 20
    # And the scan sees such a call when there is one: the module's own.
    own = [
        {keyword.arg for keyword in call.keywords}
        for name, call in calls_in(Path(fetch.__file__))
        if name == "_opener"
    ]
    assert own == [set()]
    assert [name for name, _ in calls_in(Path(fetch.__file__))].count("trusted_context") == 1


def test_what_a_caller_can_rely_on_is_listed() -> None:
    assert fetch.__all__ == [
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
    error = FetchError("stopped", "no connection")
    assert (error.code, error.detail, str(error)) == (
        "stopped",
        "no connection",
        "stopped: no connection",
    )
    assert str(FetchError("gone")) == "gone"
    with contextlib.suppress(FetchError):
        raise error
