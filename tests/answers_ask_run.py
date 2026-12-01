# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Ask the 90 test questions through the app's own routes, with the real model.

    python tests/answers_ask_run.py one  FOLDER [--out FILE] [--only ID,ID] [--python PYTHON]
    python tests/answers_ask_run.py each FOLDER [--out FILE] [--only ID,ID] [--python PYTHON]
    python tests/answers_ask_run.py look FOLDER [--python PYTHON]

It starts the shipped app (``wdva gate app --no-browser --port 0 --store ...``)
as a process of its own, reads the pairing code from its start-up lines, pairs,
makes a vault in ``FOLDER`` (which must not exist; it is removed at the end),
adds the six invented documents of the package through ``POST /api/documents``,
and for each question calls ``POST /api/ask`` and then ``POST /api/ask/result``
until the card is there. When the app says ``trial_reauth_required`` it sends
the passphrase with the scope "trial", as the page does, and asks again.

``one``
    One vault with the six documents in one group, as the stored run on the
    product's passages had them. Each card is classed by the benchmark's rule
    (a declined card and a search that found nothing are "declined", a failed
    one is "neither") and held against the reference of the row that answered.
    Exit code 1 when more than one of the classes differs, or a question got
    no card.
``each``
    Six vaults, one document each. A question is asked in the vault of its
    document; a question that belongs to two documents is asked in both. The
    classes are printed per document. It has no bar: exit code 0.
``look``
    Makes a vault, prints what the app's state says about answers and what
    ``/api/ask`` answers to one question, and asks nothing else. For a look at
    an installation without the engine.

The memory of the model's process is read from ``/proc`` (the highest
``VmHWM`` of any child of the app that runs ``reader_child.py``); where there
is no ``/proc`` it is "not measured". The model, the engine and the list of
measured models are those of the installation ``--python`` names (default:
this Python). Not a test module: pytest does not collect it.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import shutil
import statistics
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from wdva.gate import benchrule, check

PASSPHRASE = "a passphrase for the run of the questions"
GROUP = "documents"
CORPUS = check.CORPUS_DIR
DOCUMENTS = [CORPUS / f"{name}.txt" for name in check.DOCUMENTS]
"""The six documents of the 90 questions; the corpus also holds those of the second Polish set."""
APP_WORDS = ("-X", "utf8", "-m", "wdva", "gate", "app", "--no-browser", "--port", "0")
START_SECONDS = 120.0
CARD_SECONDS = 300.0
"""Longer than the app's own deadline of a question, so the app's word is the one that is read."""


class RunFailed(Exception):
    """The run cannot go on; the text says why."""


class App:
    """The app as a process, and the calls of a paired page."""

    def __init__(self, python: str, store: Path) -> None:
        self.process = subprocess.Popen(
            [python, *APP_WORDS, "--store", str(store)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.port = 0
        self.token = ""
        self.reauths = 0
        self.peak = 0
        self.children: set[int] = set()
        self.gone_after = 0.0
        code = ""
        began = time.monotonic()
        assert self.process.stdout is not None
        while not (self.port and code):
            line = self.process.stdout.readline()
            if not line or time.monotonic() - began > START_SECONDS:
                self.stop()
                raise RunFailed("the app did not print its start-up lines")
            found = re.match(r"open:\s+http://127\.0\.0\.1:(\d+)", line)
            if found:
                self.port = int(found.group(1))
            found = re.match(r"pairing code: (\S+)", line)
            if found:
                code = found.group(1)
        status, answer = self.call("POST", "/api/session/pair", {"code": code})
        if status != 200 or not answer.get("session"):
            self.stop()
            raise RunFailed(f"pairing was answered {status}")
        self.token = answer["session"]

    def call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        raw: bytes | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """One call, with the headers the page sends: the status and the JSON object."""
        headers = {"Accept": "application/json"}
        if method != "GET":
            headers["X-WDVA-Gate"] = "1"
        if self.token:
            headers["X-WDVA-Session"] = self.token
        data: bytes | None = None
        if raw is not None:
            headers["Content-Type"] = "application/octet-stream"
            data = raw
        elif method == "POST":
            headers["Content-Type"] = "application/json"
            data = json.dumps(body or {}).encode("utf-8")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            text = response.read().decode("utf-8")
        finally:
            connection.close()
        try:
            answer = json.loads(text) if text else {}
        except ValueError:
            answer = {}
        return response.status, answer if isinstance(answer, dict) else {}

    def must(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        status, answer = self.call(method, path, body)
        if status != 200:
            raise RunFailed(f"{method} {path} was answered {status}: {_error(answer)}")
        return answer

    def add(self, name: str, data: bytes) -> dict[str, Any]:
        path = "/api/documents?" + urlencode({"collection": GROUP, "name": name})
        status, answer = self.call("POST", path, raw=data)
        if status != 200:
            raise RunFailed(f"{name} was not taken ({status}): {_error(answer)}")
        document = answer["document"]
        assert isinstance(document, dict)
        return document

    def look_at_child(self) -> None:
        """Note the processes of the model under the app, and the most memory one of them held."""
        for pid in _children(self.process.pid):
            try:
                words = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                if not any(word.endswith(b"reader_child.py") for word in words):
                    continue
                self.children.add(pid)
                status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
            except OSError:
                continue
            found = re.search(r"^VmHWM:\s+(\d+) kB", status, re.MULTILINE)
            if found:
                self.peak = max(self.peak, int(found.group(1)) * 1024)

    def ask(self, question: str) -> dict[str, Any]:
        """One question, to its card. A card of this script's own says what stopped it."""
        began = time.monotonic()
        while True:
            status, answer = self.call("POST", "/api/ask", {"question": question})
            code = _error_code(answer)
            if status == 200:
                break
            if status == 403 and code == "trial_reauth_required":
                self.must("POST", "/api/reauth", {"passphrase": PASSPHRASE, "scope": "trial"})
                self.reauths += 1
            elif status == 429 and time.monotonic() - began < 90:
                time.sleep(3)
            else:
                return {
                    "state": "refused",
                    "status": status,
                    "code": code,
                    "reason": answer.get("error", {}).get("reason"),
                }
        ask_id = answer["id"]
        states: list[str] = []
        while time.monotonic() - began < CARD_SECONDS:
            status, card = self.call("POST", "/api/ask/result", {"id": ask_id})
            self.look_at_child()
            if status != 200:
                return {"state": "refused", "status": status, "code": _error_code(card)}
            if card.get("state") == "done":
                card["states"] = states
                card["wall"] = round(time.monotonic() - began, 2)
                return card
            if card.get("state") not in states:
                states.append(str(card.get("state")))
            time.sleep(0.2)
        self.call("POST", "/api/ask/stop", {"id": ask_id})
        return {"state": "refused", "status": 0, "code": "no card in time"}

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def children_left(self) -> list[str]:
        """The processes of the model that are still there ten seconds after the app, if any.

        A process that was ended needs a moment to give its memory back, so
        this waits for each to be gone and gives up after ten seconds. What is
        left is named with the state the system gives it (``Z``: ended, and
        waiting for whoever collects it).
        """
        began = time.monotonic()
        while True:
            left = []
            for pid in sorted(self.children):
                try:
                    stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
                except OSError:
                    continue
                left.append(f"{pid} ({stat.rsplit(')', 1)[-1].split()[0]})")
            waited = time.monotonic() - began
            if not left or waited > 10:
                self.gone_after = round(waited, 1)
                return left
            time.sleep(0.1)


def _children(pid: int) -> list[int]:
    found: list[int] = []
    for task in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            found.extend(int(word) for word in task.read_text(encoding="utf-8").split())
        except OSError:
            continue
    return found


def _error(answer: dict[str, Any]) -> str:
    error = answer.get("error")
    return str(error.get("message")) if isinstance(error, dict) else ""


def _error_code(answer: dict[str, Any]) -> str:
    error = answer.get("error")
    return str(error.get("code")) if isinstance(error, dict) else ""


def klass_of(question: dict[str, Any], card: dict[str, Any]) -> str:
    """The class of a card by the benchmark's rule."""
    if card.get("state") != "done" or card.get("kind") == "failed":
        return "neither"
    if card.get("kind") in ("declined", "none"):
        return "declined"
    return benchrule.klass(question, str(card.get("answer") or ""))


def record(question: dict[str, Any], card: dict[str, Any], vault: str) -> dict[str, Any]:
    """What is kept of one card."""
    marks = card.get("marks") if isinstance(card.get("marks"), list) else []
    passages = card.get("passages") if isinstance(card.get("passages"), list) else []
    answer = card.get("answer")
    return {
        "id": question["id"],
        "vault": vault,
        "doc": question["doc"],
        "lang": question["lang"],
        "absent": question["gold"] == "absent",
        "kind": card.get("kind") if card.get("state") == "done" else "no card",
        "word": card.get("reason") or card.get("why") or card.get("code"),
        "class": klass_of(question, card),
        "answer": answer,
        "sha256": hashlib.sha256(answer.strip().encode("utf-8")).hexdigest()
        if isinstance(answer, str)
        else None,
        "marks": [f"{one.get('mark')}" for one in marks],
        "values": [one.get("value") for one in marks if "value" in one],
        "source": card.get("source") is not None,
        "passages": [f"{one.get('title')}.{one.get('passage')}" for one in passages],
        "replaced": sum(int(one.get("replaced") or 0) for one in passages),
        "seconds": card.get("seconds"),
        "wall": card.get("wall"),
        "states": card.get("states"),
        "reader": (card.get("reader") or {}).get("id"),
        "checked_here": card.get("checked_here"),
    }


def gb(count: int) -> str:
    return f"{count / 2**30:.2f} GB ({count:,} bytes)" if count else "not measured"


def counts(rows: list[dict[str, Any]]) -> str:
    """The classes the way the reference counts them: with an answer, and without one."""
    held = Counter(row["class"] for row in rows if not row["absent"])
    none = Counter(row["class"] for row in rows if row["absent"])
    return (
        f"right {held['right']}, neither {held['neither']}, declined {held['declined']} "
        f"of {sum(held.values())}; without an answer in the documents: declined "
        f"{none['declined']}, neither {none['neither']} of {sum(none.values())}"
    )


def summary(rows: list[dict[str, Any]], app_facts: dict[str, Any]) -> None:
    """Print what the cards held: kinds, marks, seconds, memory."""
    print(f"cards: {len(rows)}; {counts(rows)}")
    polish = [row for row in rows if row["lang"] == "pl" and not row["absent"]]
    right = sum(1 for row in polish if row["class"] == "right")
    print(f"Polish questions with an answer: right {right} of {len(polish)}")
    kinds = Counter(str(row["kind"]) for row in rows)
    print("kinds of card: " + ", ".join(f"{kind} {n}" for kind, n in sorted(kinds.items())))
    for kind in sorted(kinds):
        of_kind = [row for row in rows if row["kind"] == kind]
        with_source = sum(1 for row in of_kind if row["source"])
        with_mark = sum(1 for row in of_kind if row["marks"])
        read = Counter(len(row["passages"]) for row in of_kind)
        words = Counter(str(row["word"]) for row in of_kind if row["word"])
        print(
            f"  {kind}: {len(of_kind)}; with a source {with_source}; with a mark {with_mark}; "
            f"passages shown {dict(sorted(read.items()))}" + (f"; {dict(words)}" if words else "")
        )
    marks = Counter(mark for row in rows for mark in row["marks"])
    cards = Counter(mark for row in rows for mark in set(row["marks"]))
    print(
        "marks: "
        + (
            ", ".join(f"{mark} {n} (on {cards[mark]} cards)" for mark, n in sorted(marks.items()))
            or "none"
        )
    )
    timed = [float(row["seconds"]) for row in rows if row["kind"] in ("answer", "declined")]
    first = [float(row["seconds"]) for row in rows if row["states"] and "loading" in row["states"]]
    if timed:
        print(
            f"seconds per card with the model (the app's own count): median "
            f"{statistics.median(timed):.1f}, mean {statistics.fmean(timed):.1f}, "
            f"slowest {max(timed):.1f}, fastest {min(timed):.1f}; all together "
            f"{sum(timed) / 60:.1f} minutes"
        )
    if first:
        print(f"cards that waited for the model to load: {len(first)}, {sorted(first)} seconds")
    print(
        f"the model's process: most memory held {gb(app_facts['peak'])}; processes seen "
        f"{app_facts['children']}; passphrase sent again {app_facts['reauths']} times"
    )
    readers = Counter(str(row["reader"]) for row in rows)
    here = Counter(str(row["checked_here"]) for row in rows)
    print(f"reader on the cards: {dict(readers)}; checked_here: {dict(here)}")


def new_vault(python: str, store: Path) -> App:
    """Start the app on ``store`` and make the vault there."""
    if store.exists():
        raise RunFailed(f"{store} is there already; name a folder that does not exist")
    if Path("/tmp") in store.resolve().parents:
        raise RunFailed("a vault does not lie under /tmp")
    store.parent.mkdir(parents=True, exist_ok=True)
    app = App(python, store)
    try:
        app.must("POST", "/api/store/create", {"passphrase": PASSPHRASE})
    except BaseException:
        app.stop()
        raise
    return app


def ask_all(
    app: App, asked: list[dict[str, Any]], vault: str, rows: list[dict[str, Any]], out: Any
) -> None:
    for question in asked:
        card = app.ask(question["question"])
        row = record(question, card, vault)
        rows.append(row)
        if out is not None:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
        print(
            f"{row['id']} [{vault}] {row['kind']} {row['class']} {row['seconds']} s "
            f"marks={row['marks']} {str(row['answer'])[:70]!r}",
            flush=True,
        )


def facts_of(app: App) -> dict[str, Any]:
    return {"peak": app.peak, "children": len(app.children), "reauths": app.reauths}


def end(app: App, store: Path) -> list[str]:
    """Stop the app and remove the vault; the processes of the model that were left."""
    app.stop()
    left = app.children_left()
    shutil.rmtree(store, ignore_errors=True)
    return left


def run_one(arguments: argparse.Namespace, asked: list[dict[str, Any]]) -> int:
    store = Path(arguments.folder)
    rows: list[dict[str, Any]] = []
    app = new_vault(arguments.python, store)
    out = open(arguments.out, "w", encoding="utf-8") if arguments.out else None  # noqa: SIM115
    try:
        for path in DOCUMENTS:
            document = app.add(path.name, path.read_bytes())
            print(f"added {document['title']}: {document['passages']} passages")
        block = app.must("GET", "/api/state").get("answers") or {}
        print(f"answers: {block.get('state')}, reader {(block.get('reader') or {}).get('id')}")
        ask_all(app, asked, "all", rows, out)
        facts = facts_of(app)
    finally:
        left = end(app, store)
        if out is not None:
            out.close()
    print()
    summary(rows, facts)
    print(
        f"processes of the model left after the app stopped: {left or 'none'} "
        f"(looked for {app.gone_after} seconds after the app had ended)"
    )
    ids = {row["reader"] for row in rows if row["reader"]}
    if len(ids) != 1:
        print(f"FAILED: the cards name {len(ids)} readers, so there is no reference to hold.")
        return 1
    held = check.reference(ids.pop())
    if held is None:
        print("FAILED: the package holds no reference for the reader that answered.")
        return 1
    other = [row for row in rows if row["class"] != held.answers[row["id"]].klass]
    texts = [row for row in rows if row["sha256"] is not None]
    same = sum(1 for row in texts if row["sha256"] == held.answers[row["id"]].sha256)
    table = check.bench().tables[held.passages]
    moved = [
        row["id"] for row in rows if row["passages"] and tuple(row["passages"]) != table[row["id"]]
    ]
    print(
        f"against the reference of {held.row} (passages: {held.passages}): "
        f"{len(rows) - len(other)} of {len(rows)} in the same class; of {len(texts)} cards with "
        f"an answer text, {same} word for word the reference's; passages other than the "
        f"reference read for {len(moved)} {moved or ''}"
    )
    for row in other:
        print(
            f"  {row['id']}: {row['class']} here, {held.answers[row['id']].klass} there: "
            f"{row['kind']} {row['answer']!r}"
        )
    missing = [row["id"] for row in rows if row["kind"] in ("no card", "failed")]
    if missing:
        print(f"FAILED: no answer card for {missing}.")
        return 1
    if arguments.only:
        print("Only some questions were asked: no verdict.")
        return 0
    if len(other) > 1:
        print(f"FAILED: {len(other)} classes differ from the reference; one may.")
        return 1
    print(f"PASSED: {len(other)} of {len(rows)} classes differ from the reference; one may.")
    return 0


def run_each(arguments: argparse.Namespace, asked: list[dict[str, Any]]) -> int:
    folder = Path(arguments.folder)
    if folder.exists():
        raise RunFailed(f"{folder} is there already; name a folder that does not exist")
    rows: list[dict[str, Any]] = []
    facts = {"peak": 0, "children": 0, "reauths": 0}
    left: list[str] = []
    waited = 0.0
    out = open(arguments.out, "w", encoding="utf-8") if arguments.out else None  # noqa: SIM115
    try:
        for path in DOCUMENTS:
            mine = [question for question in asked if path.stem in question["doc"].split("+")]
            if not mine:
                continue
            app = new_vault(arguments.python, folder / path.stem)
            try:
                document = app.add(path.name, path.read_bytes())
                print(f"vault {path.stem}: {document['passages']} passages, {len(mine)} questions")
                ask_all(app, mine, path.stem, rows, out)
                facts["peak"] = max(facts["peak"], app.peak)
                facts["children"] += len(app.children)
                facts["reauths"] += app.reauths
            finally:
                left += end(app, folder / path.stem)
                waited = max(waited, app.gone_after)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        if out is not None:
            out.close()
    print()
    summary(rows, facts)
    print(
        f"processes of the model left after the apps stopped: {left or 'none'} "
        f"(looked for {waited} seconds at the most after an app had ended)"
    )
    for vault in sorted({row["vault"] for row in rows}):
        print(f"  {vault}: {counts([row for row in rows if row['vault'] == vault])}")
    twice = sorted({row["id"] for row in rows if "+" in row["doc"]})
    print(f"asked in two vaults: {len(twice)} questions {twice}")
    ids = {row["reader"] for row in rows if row["reader"]}
    held = check.reference(next(iter(ids))) if len(ids) == 1 else None
    if held is not None:
        table = check.bench().tables[held.passages]
        other = [row for row in rows if row["class"] != held.answers[row["id"]].klass]
        moved = sum(1 for row in rows if tuple(row["passages"]) != table[row["id"]])
        print(
            f"beside the reference of {held.row}, which had the six documents in one vault: "
            f"{len(rows) - len(other)} of {len(rows)} cards in the same class; the passages "
            f"differ for {moved} cards. No bar."
        )
        for row in other:
            print(
                f"  {row['id']} [{row['vault']}]: {row['class']} here, "
                f"{held.answers[row['id']].klass} there: {row['kind']} {row['answer']!r}"
            )
    return 0


def run_look(arguments: argparse.Namespace, asked: list[dict[str, Any]]) -> int:
    store = Path(arguments.folder)
    app = new_vault(arguments.python, store)
    try:
        path = DOCUMENTS[0]
        app.add(path.name, path.read_bytes())
        block = app.must("GET", "/api/state").get("answers")
        print("answers of the state: " + json.dumps(block, ensure_ascii=False, sort_keys=True))
        status, answer = app.call("POST", "/api/ask", {"question": asked[0]["question"]})
        print(f"POST /api/ask: {status} " + json.dumps(answer, ensure_ascii=False, sort_keys=True))
    finally:
        end(app, store)
    return 0


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("run", choices=("one", "each", "look"))
    parser.add_argument("folder", help="where the vault is made; it must not exist")
    parser.add_argument("--out", help="a file for one JSON line per card")
    parser.add_argument("--only", help="ids of questions, with commas; then there is no verdict")
    parser.add_argument("--python", default=sys.executable, help="the Python that runs the app")
    given = parser.parse_args(arguments)
    asked = [{"id": ident, **dict(q)} for ident, q in check.bench().questions.items()]
    if given.only:
        wanted = given.only.split(",")
        asked = [question for question in asked if question["id"] in wanted]
    try:
        return {"one": run_one, "each": run_each, "look": run_look}[given.run](given, asked)
    except RunFailed as failed:
        print(f"FAILED: {failed}")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
