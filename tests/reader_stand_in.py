"""A stand-in for the child process that runs the answering model: it answers from a table.

    python -I -S -X utf8 reader_stand_in.py TABLE.json [...]

It is started as the real child is, by the path of its file and with the same
switches, and speaks the frames of ``wdva.gate.reader_child`` (four bytes of
length, one JSON object) on its standard input and output, with its own few
lines for them, and loads no engine and no model. Whatever follows the table's
name on the command line is ignored, except ``--check``. Tests hand it to the parent's
side as ``ReaderProcess(argv=command(table_file))`` or put ``command(...)`` in
the place of ``reading.child_argv``. It is not a test module and pytest does
not collect it; nothing under ``src`` may import it.

The table is one JSON object. Every key may be left out.

``info``, ``load``, ``tokens``, ``mem``, ``answer``
    Fields that replace those of the reply this file gives by default (see
    ``DEFAULTS``). ``load`` with ``"gpu_layers": "not known"``, ``info`` with a
    list of ``libraries``, ``mem`` with its two figures, and so on.
``answers``
    An object: a piece of text, and the fields of the reply to an ``answer``
    whose text pieces hold it (the longest such piece of text wins). The
    fields may hold ``behaviour`` (see below) for this one question.
    ``seconds`` is slept before the reply and stands in it.
``behaviour``
    An object: the name of an operation, or ``*`` for every one, and what the
    stand-in does when it is asked:

    ``sleep``                  seconds to wait before the reply
    ``die_after_request``      true: end with status 1 and no reply
    ``never_answer``           true: read the request and then nothing more
    ``rubbish_on_fd1``         true: write bytes that are no frame
    ``rubbish_frame``          ``"list"``: a frame that holds a JSON list;
                               ``"length"``: four bytes that announce 2 GB;
                               ``"no_ok"``: an object that says neither yes nor no
    ``text_on_stderr``         a text written to standard error first
    ``refuse_with``            a code: the reply is a refusal with it
    ``extra_keys_in_refusal``  true: a refusal also carries ``message``
``check``
    What ``--check`` answers: ``installed``, ``version``, ``files``. The exit
    status follows it as the real child's does (0, 1 not installed, 3 other
    files).
``echo``
    True: every reply also carries ``request``, the request as it arrived.
``never_read``
    True: the stand-in reads nothing at all.

The reply to ``info`` also carries what a test may want to see of the
stand-in itself: ``stand_in`` (true), ``argv``, ``environment``, ``requests``
(the names of the operations so far) and ``engine_versions`` (the versions the
request's ``engine`` list names, or null without one).
"""

from __future__ import annotations

import json
import os
import struct
import sys
import time
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, dict[str, Any]] = {
    "info": {
        "version": "0.3.38",
        "gpu_build": True,
        "platform": ["darwin", "arm64"],
        "python": "3.13.0",
        "libraries": [],
        "modules": ["llama_cpp", "llama_cpp._ctypes_extensions", "llama_cpp.llama_cpp"],
        "file_limit": True,
    },
    "load": {
        "gpu_layers": [33, 33],
        "layers_by_device": {"MTL0": 33},
        "gpu_limit": 12 * 1024**3,
        "hash_seconds": 0.0,
        "load_seconds": 0.0,
        "model_bytes": 2491874272,
        "layers": 32,
        "tokens": 200064,
        "context": 4096,
        "markers": [],
        "end_token": 0,
        "through": "descriptor",
    },
    "tokens": {"ids": [1, 2, 3], "marker_in_text": False},
    "mem": {"peak_resident_bytes": 4 * 1024**3, "footprint_bytes": "not known"},
    "answer": {
        "text": "NOT FOUND",
        "tokens_read": 100,
        "tokens_written": 3,
        "cut": False,
        "seconds": 0.0,
        "read_seconds": 0.0,
        "write_seconds": 0.0,
        "marker_in_text": False,
        "markers_written": [],
    },
    "check": {"installed": True, "version": "0.3.38", "files": "not asked"},
}
"""What each operation answers when the table says nothing about it."""


def command(table: str | os.PathLike[str]) -> list[str]:
    """The command line that starts the stand-in with the table in the file ``table``.

    The words before the table are the real child's (``reading.child_argv``),
    with this file's path in the place of the child's.
    """
    here = str(Path(__file__).resolve())
    return [sys.executable, "-I", "-S", "-X", "utf8", here, os.fspath(table)]


def write_table(folder: str | os.PathLike[str], table: dict[str, Any]) -> list[str]:
    """Write ``table`` into ``folder`` and return the command that starts the stand-in with it."""
    path = Path(folder) / "reader_table.json"
    path.write_text(json.dumps(table), encoding="utf-8")
    return command(path)


def _read(count: int) -> bytes | None:
    data = b""
    while len(data) < count:
        chunk = os.read(0, count - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def _read_frame() -> dict[str, Any] | None:
    head = _read(4)
    if head is None:
        return None
    body = _read(struct.unpack(">I", head)[0])
    if body is None:
        return None
    request = json.loads(body.decode("utf-8"))
    return request if isinstance(request, dict) else {}


def _write(data: bytes) -> None:
    while data:
        data = data[os.write(1, data) :]


def _write_frame(reply: Any) -> None:
    body = json.dumps(reply, ensure_ascii=False).encode("utf-8")
    _write(struct.pack(">I", len(body)) + body)


def _question_reply(table: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    pieces = request.get("pieces") or []
    text = "".join(piece[1] for piece in pieces if piece and piece[0] == "text")
    found = [needle for needle in table.get("answers", {}) if needle in text]
    return dict(table["answers"][max(found, key=len)]) if found else {}


def _serve(table: dict[str, Any]) -> int:
    requests: list[str] = []
    while table.get("never_read"):
        time.sleep(3600)
    while True:
        request = _read_frame()
        if request is None:
            return 0
        op = str(request.get("op"))
        requests.append(op)
        behaviour = {
            **table.get("behaviour", {}).get("*", {}),
            **table.get("behaviour", {}).get(op, {}),
        }
        fields: dict[str, Any] = dict(table.get(op, {})) if op in DEFAULTS else {}
        if op == "answer":
            fields.update(_question_reply(table, request))
            behaviour.update(fields.pop("behaviour", {}))
        if "text_on_stderr" in behaviour:
            sys.stderr.write(str(behaviour["text_on_stderr"]))
            sys.stderr.flush()
        if behaviour.get("die_after_request"):
            return 1
        if behaviour.get("never_answer"):
            while True:
                time.sleep(3600)
        time.sleep(
            float(behaviour.get("sleep", 0))
            + float(fields.get("seconds", 0) if op == "answer" else 0)
        )
        if behaviour.get("rubbish_on_fd1"):
            _write(b"llama_print: a line the engine wrote to descriptor 1\n")
            continue
        if behaviour.get("rubbish_frame") == "list":
            _write_frame(["ok", True])
            continue
        if behaviour.get("rubbish_frame") == "no_ok":
            _write_frame({"text": "an answer without a verdict"})
            continue
        if behaviour.get("rubbish_frame") == "length":
            _write(struct.pack(">I", 2 * 1024**3) + b"x" * 64)
            continue
        if "refuse_with" in behaviour:
            refusal = {"ok": False, "code": behaviour["refuse_with"]}
            if behaviour.get("extra_keys_in_refusal"):
                refusal["message"] = "the prompt was: " + json.dumps(request.get("pieces"))
                refusal["text"] = "something an engine said"
            _write_frame(refusal)
            continue
        if op == "bye":
            _write_frame({"ok": True})
            return 0
        if op not in DEFAULTS or op == "check":
            _write_frame({"ok": False, "code": "bad_request"})
            continue
        reply = {"ok": True, **DEFAULTS[op], **fields}
        if op == "info":
            engine = request.get("engine")
            reply.update(
                stand_in=True,
                argv=sys.argv,
                environment=dict(os.environ),
                requests=list(requests),
                engine_versions=sorted(engine) if isinstance(engine, dict) else None,
            )
        if op == "tokens" and request.get("back") and "text" not in reply:
            pieces = request.get("pieces") or []
            reply["text"] = "".join(piece[1] for piece in pieces if piece and piece[0] == "text")
        if table.get("echo"):
            reply["request"] = request
        _write_frame(reply)


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    table = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if "--check" in sys.argv[2:]:
        report = {**DEFAULTS["check"], **table.get("check", {})}
        if _read_frame() is not None and "files" not in table.get("check", {}):
            report["files"] = "listed"
        _write_frame({"ok": True, **report})
        if not report["installed"]:
            return 1
        return 3 if report["files"] == "not listed" else 0
    return _serve(table)


if __name__ == "__main__":
    raise SystemExit(main())
