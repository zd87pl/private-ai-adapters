"""The owner's own question to the model on this computer: the service, with a stand-in child.

No model runs here. The child process is ``tests/reader_stand_in.py``, put in
the place of ``reading.child_argv``, and what holds for answers on the computer
is made up by putting a function in the place of ``answering.facts``, as the
launcher of the walk-throughs does. The tests of :func:`answering.facts` itself
make up a list, a folder of model files and a saved check under ``tmp_path``.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import socket
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import wdva
from wdva.gate import answer as answer_rules
from wdva.gate import check, enginesetup, modelstore, paths, readers, reading
from wdva.gate.app import answering
from wdva.gate.app import main as app_main
from wdva.gate.app.service import OWNER_MODE, TRIAL_PER_MINUTE, GateService
from wdva.gate.core import Gate

from . import gate_support as gs
from . import reader_stand_in
from .conftest import FakeClock
from .test_gate_service import everything_the_app_holds, in_time, refused

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

ROW = readers.load().rows[0]
ENGINE = "0.3.38"
ONLY_ASKED = "qqzvaskedonlyxw"  # a word that only a question holds
ONLY_ANSWERED = "qqzvwroteonlyxw"  # a word that only the stand-in's answer holds
RENT = "When is the rent due?"
NOT_READY = [word for word in answering.STATES if word != answering.READY]

Table = Callable[[dict[str, Any]], None]


def made_up(folder: Path, state: str = answering.READY, **changes: Any) -> answering.Facts:
    """Facts as the launcher of the walk-throughs makes them up: nothing of them was looked at."""
    found = answering.Facts(
        state=state,
        row=ROW,
        engine={ENGINE: {}},
        engine_line=None,
        file=folder / ROW.file.name,
        checked=None,
        gpu=None,
        file_limit=True,
        memory_bytes=16 * 2**30,
    )
    return replace(found, **changes)


class Answers:
    """The two replacements: the stand-in's table, and the made-up facts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
        self._monkeypatch = monkeypatch
        self.folder = folder
        self.facts = made_up(folder)
        self.looks = 0
        self.started: list[int] = []
        self.table({})
        # Every child a session starts is noted as it starts. A child that fails at once
        # is taken out of the session again within milliseconds, sooner than a look at
        # the session can be sure to see it (on a fast Mac it often was).
        start = reading.ReaderProcess.start

        def noted(process: reading.ReaderProcess) -> None:
            start(process)
            if process.pid is not None and process.pid not in self.started:
                self.started.append(process.pid)

        monkeypatch.setattr(reading.ReaderProcess, "start", noted)

    def table(self, table: dict[str, Any]) -> None:
        command = reader_stand_in.write_table(self.folder, table)
        self._monkeypatch.setattr(reading, "child_argv", lambda: list(command))

    def look(self, *, demo: bool) -> answering.Facts:
        self.looks += 1
        return self.facts


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Answers:
    made = Answers(monkeypatch, tmp_path)
    monkeypatch.setattr(answering, "facts", made.look)
    monkeypatch.setattr(answering, "FACTS_SECONDS", 0.0)
    return made


@pytest.fixture
def unlocked(
    short_store_dir: Path, gate_clock: FakeClock, answers: Answers
) -> Iterator[GateService]:
    """An unlocked vault with the sample documents, the stand-in and made-up facts in place."""
    gs.make_store(short_store_dir, clock=gate_clock).close()
    made = GateService(short_store_dir, clock=gate_clock, scrypt_n=gs.FAST_SCRYPT)
    made.unlock(passphrase=gs.PASSPHRASE)
    yield made
    made.close()


def wait(service: GateService, ask_id: str, seconds: float = 30.0) -> dict[str, Any]:
    """The finished result of a question; every answer before it says that the model works."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = service.ask_result(id=ask_id)
        if result["state"] == "done":
            return result
        assert set(result) == {"state", "seconds"}, result
        assert result["state"] in ("loading", "writing")
        assert isinstance(result["seconds"], int)
        assert result["seconds"] >= 0
        time.sleep(0.02)
    raise AssertionError("no result in time")


def ask(service: GateService, question: str) -> dict[str, Any]:
    ask_id = service.ask_question(question=question)["id"]
    assert len(ask_id) == 16
    assert set(ask_id) <= set("0123456789abcdef")
    return wait(service, ask_id)


def until(holds: Callable[[], bool], seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if holds():
            return True
        time.sleep(0.01)
    return holds()


def gone(pid: int) -> bool:
    """Whether no process has this id any more (one that ended and was buried)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def child_of(service: GateService) -> int:
    """The process id of the session's child, once it is started."""
    session = service._session
    assert session is not None

    def started() -> bool:
        return session.reader is not None and session.reader.pid is not None

    assert until(started)
    assert session.reader is not None
    assert session.reader.pid is not None
    return session.reader.pid


def workers() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "answer-work"]


def slow(seconds: float) -> dict[str, Any]:
    return {"answers": {RENT: {"text": f"On the third day. {ONLY_ANSWERED}", "seconds": seconds}}}


# -- nothing is kept ----------------------------------------------------------------------


def test_an_answer_leaves_no_trace(
    unlocked: GateService,
    answers: Answers,
    gate_clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = unlocked._session
    assert session is not None
    gate = session.gate
    answers.table(
        {
            "answers": {
                RENT: {"text": f"It is due on the third working day ({ONLY_ANSWERED})."},
                "income tax": {"text": f"The employer withheld 77123 EUR. {ONLY_ANSWERED}"},
                "overdraft": {"text": f"The limit stays at 1000 EUR, {ONLY_ANSWERED}."},
                "tenant landlord": {"text": ONLY_ANSWERED, "behaviour": {"die_after_request": 1}},
            }
        }
    )

    def picture() -> dict[str, Any]:
        usage = gate.usage()
        state = unlocked.state()
        return {
            "head": gate.head(),
            "activity": unlocked.activity(limit=200),
            "clients": usage.clients,
            "pools": usage.pools,
            "documents": usage.documents,
            "refusals": usage.refusals_day,
            "pending": gate.pending(),
            "approvals": gate.approvals(),
            "cards": unlocked.approvals(),
            "state": {name: value for name, value in state.items() if name != "trial"},
            "apps": unlocked.apps()["apps"],
            "collections": unlocked.documents()["collections"],
            "settings": unlocked.settings(),
            "files": gs.snapshot(unlocked.path),
            "asks": dict(session.asks),
            "asking": session.asking,
        }

    before = picture()
    opened: list[socket.socket] = []

    class Watched(socket.socket):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            opened.append(self)

    monkeypatch.setattr(socket, "socket", Watched)
    questions = [
        RENT,
        "income tax employment",
        "knee physiotherapy",
        f"overdraft {ONLY_ASKED}",
        ONLY_ASKED,
        "?!",
        "tenant landlord cooperative",
        "Kowalski",
        "zzzabsent",
        "notice",
    ]
    kinds: Counter[str] = Counter()
    for number in range(50):
        if number and number % TRIAL_PER_MINUTE == 0:
            gate_clock.advance(seconds=61)
        result = ask(unlocked, questions[number % len(questions)])
        kinds[result["kind"]] += 1
        assert session.asks == {}
        assert session.asking is None
    monkeypatch.setattr(socket, "socket", socket.socket.__mro__[1])
    assert opened == []
    # A card of each kind came back.
    assert kinds == {"answer": 15, "declined": 10, "none": 20, "failed": 5}
    assert unlocked.state()["trial"] == {
        "until": "2026-11-12T09:10:00Z",
        "questions": 50,
        "since_start": 50,
    }
    # The record and its head, what was counted for every app and document, what waits,
    # the cursor, and every sealed file byte for byte: as before.
    assert picture() == before
    # The word only a question held, and the word only the model's answer held, are in
    # nothing the app holds. (A title, which the app does keep, is found by the same look.)
    held = everything_the_app_holds(unlocked)
    assert any("tax-note-2025" in text for text in held)
    assert not [text for text in held if ONLY_ASKED in text or ONLY_ANSWERED in text]
    assert unlocked.verify()["verified"] is True


def test_an_answer_nobody_fetched_is_dropped(
    unlocked: GateService, answers: Answers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(answering, "KEPT_SECONDS", 0.2)
    answers.table(slow(0.0))
    session = unlocked._session
    assert session is not None
    first = unlocked.ask_question(question=RENT)["id"]
    second = (
        unlocked.ask_question(question="zzzabsent")["id"]
        if until(lambda: session.asking is None)
        else ""
    )
    assert until(lambda: session.asks == {})
    for ask_id in (first, second):
        with refused(404, "not_found") as caught:
            unlocked.ask_result(id=ask_id)
        assert caught[0].message == "That answer is no longer there."
    assert not [text for text in everything_the_app_holds(unlocked) if ONLY_ANSWERED in text]


def test_the_idle_child_is_ended_and_the_next_question_starts_one(
    unlocked: GateService, answers: Answers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(answering, "IDLE_SECONDS", 0.3)
    answers.table(slow(0.0))
    session = unlocked._session
    assert session is not None
    assert ask(unlocked, RENT)["kind"] == "answer"
    first = child_of(unlocked)
    assert until(lambda: session.reader is None and gone(first))
    assert ask(unlocked, RENT)["kind"] == "answer"
    assert child_of(unlocked) != first


def test_one_child_answers_question_after_question(unlocked: GateService, answers: Answers) -> None:
    answers.table(
        {"load": {"hash_seconds": 0.1}, "behaviour": {"load": {"sleep": 0.5}}, **slow(0.4)}
    )
    session = unlocked._session
    assert session is not None
    # The first question starts the child, which reads the file: the page is told so.
    ask_id = unlocked.ask_question(question=RENT)["id"]
    assert unlocked.ask_result(id=ask_id)["state"] == "loading"
    pid = child_of(unlocked)
    assert until(lambda: unlocked.ask_result(id=ask_id)["state"] == "writing")
    assert wait(unlocked, ask_id)["kind"] == "answer"
    # A question to a child that is loaded is never said to be loading.
    for _ in range(3):
        ask_id = unlocked.ask_question(question=RENT)["id"]
        seen = set()
        while (result := unlocked.ask_result(id=ask_id))["state"] != "done":
            seen.add(result["state"])
            time.sleep(0.02)
        assert seen == {"writing"}
        assert result["kind"] == "answer"
        assert child_of(unlocked) == pid
    assert session.asks == {}


# -- the checks, in their order -----------------------------------------------------------


def count_passage_searches(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    real = Gate.owner_passages

    def counted(self: Gate, query: str, **more: Any) -> Any:
        asked.append(query)
        return real(self, query, **more)

    monkeypatch.setattr(Gate, "owner_passages", counted)
    return asked


def test_the_checks_come_in_their_order(
    unlocked: GateService,
    answers: Answers,
    short_store_dir: Path,
    gate_clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = count_passage_searches(monkeypatch)
    answers.table(slow(1.5))
    # Looking at readiness can start the model's process with --check: it comes after 3 and 4.
    looked: list[object] = []
    real_facts = unlocked._answer_facts

    def facts_spy(session: Any) -> Any:
        looked.append(session)
        return real_facts(session)

    monkeypatch.setattr(unlocked, "_answer_facts", facts_spy)

    def counted() -> int:
        return int(unlocked.state()["trial"]["questions"])

    # 1. What is no question, whatever else holds.
    for nothing in ("", "   ", "\n\t ", None, 7, ["rent"]):
        with refused(400, "invalid") as caught:
            unlocked.ask_question(question=nothing)  # type: ignore[arg-type]
        assert caught[0].message == "Ask a question."
    # 5. Answers that are not ready: the state's word is the reason, and nothing is counted.
    for word in NOT_READY:
        answers.facts = made_up(answers.folder, word)
        with refused(409, "answers_not_ready") as caught:
            unlocked.ask_question(question=RENT)
        assert caught[0].message == "Answers are not ready on this computer."
        assert caught[0].reason == word
        assert unlocked.state()["answers"]["state"] == word
    assert (asked, counted()) == ([], 0)
    # 6. A second question while the model works on the first.
    answers.facts = made_up(answers.folder)
    first = unlocked.ask_question(question=RENT)["id"]
    with refused(409, "busy") as caught:
        unlocked.ask_question(question="income tax")
    assert caught[0].message == "The model is busy with another question."
    assert (asked, counted()) == ([RENT], 1)
    assert wait(unlocked, first)["kind"] == "answer"
    # 4. The 21st question of a minute, before readiness is even looked at.
    for _ in range(TRIAL_PER_MINUTE - 1):
        assert ask(unlocked, "zzzabsent")["kind"] == "none"
    assert counted() == TRIAL_PER_MINUTE
    for word in (answering.READY, "no_engine"):
        answers.facts = made_up(answers.folder, word)
        del looked[:]
        with refused(429, "too_many") as caught:
            unlocked.ask_question(question=RENT)
        assert looked == []
        assert caught[0].message == "Wait a moment before the next question."
    assert counted() == TRIAL_PER_MINUTE
    # 3. Ten minutes after the passphrase: for a vault with documents and one without,
    # for words that are there and words that are not, ready or not, and nothing was searched.
    gate_clock.advance(seconds=OWNER_MODE.total_seconds())
    empty = GateService(short_store_dir.parent / "empty", clock=gate_clock, scrypt_n=gs.FAST_SCRYPT)
    try:
        gate_clock.advance(seconds=-OWNER_MODE.total_seconds())
        empty.create_store(passphrase=gs.PASSPHRASE)
        answers.facts = made_up(answers.folder)
        assert ask(empty, RENT)["reason"] == "no_documents"
        gate_clock.advance(seconds=OWNER_MODE.total_seconds())
        del asked[:]
        said = set()
        for word in (answering.READY, "no_file"):
            answers.facts = made_up(answers.folder, word)
            for vault in (unlocked, empty):
                for question in (RENT, "zzzabsent", "1450", "?!", gs.LEASE_MARKER, "x" * 600):
                    del looked[:]
                    with refused(403, "trial_reauth_required") as caught:
                        vault.ask_question(question=question)
                    assert looked == []
                    said.add(caught[0].message)
        assert said == {"Enter your passphrase again."}
        assert asked == []
        assert (counted(), empty.state()["trial"]["questions"]) == (TRIAL_PER_MINUTE, 1)
        # The passphrase for the box, and for nothing else, lets the next question through.
        answers.facts = made_up(answers.folder)
        unlocked.reauth(passphrase=gs.PASSPHRASE, scope="trial")
        assert ask(unlocked, "zzzabsent")["kind"] == "none"
        # 2. A locked vault says that it is locked before anything of a permission.
        gate_clock.advance(seconds=OWNER_MODE.total_seconds())
        unlocked.lock()
        with refused(409, "locked"):
            unlocked.ask_question(question=RENT)
        with refused(400, "invalid"):
            unlocked.ask_question(question=" ")
        for call in (unlocked.ask_result, unlocked.ask_stop):
            with refused(409, "locked"):
                call(id=first)
            for no_id in ("", None, 7):
                with refused(400, "invalid"):
                    call(id=no_id)  # type: ignore[arg-type]
    finally:
        empty.close()


def test_the_box_and_the_trial_share_one_window(
    unlocked: GateService, gate_clock: FakeClock
) -> None:
    for _ in range(12):
        unlocked.try_question(question="rent")
    for _ in range(8):
        assert ask(unlocked, "zzzabsent")["kind"] == "none"
    with refused(429, "too_many"):
        unlocked.try_question(question="rent")
    with refused(429, "too_many"):
        unlocked.ask_question(question="rent")
    assert unlocked.state()["trial"]["questions"] == TRIAL_PER_MINUTE
    gate_clock.advance(seconds=61)
    assert unlocked.try_question(question="rent")["found"] is True
    assert ask(unlocked, "zzzabsent")["kind"] == "none"
    assert unlocked.state()["trial"] == {
        "until": "2026-11-12T09:10:00Z",
        "questions": TRIAL_PER_MINUTE + 2,
        "since_start": TRIAL_PER_MINUTE + 2,
    }


# -- no lock is held while the model works ------------------------------------------------


def test_the_services_lock_is_free_while_the_model_works(
    unlocked: GateService, answers: Answers
) -> None:
    answers.table(slow(3.0))
    cursor = unlocked.state()["cursor"]
    began = time.monotonic()
    ask_id = in_time(lambda: unlocked.ask_question(question=RENT), 1.0)["id"]
    child_of(unlocked)
    for call in (
        unlocked.state,
        unlocked.apps,
        lambda: unlocked.try_question(question="rent"),
        lambda: unlocked.set_collection(name="home", note="while the model works"),
        lambda: unlocked.add_document(collection="home", name="a.txt", data=b"A short note."),
        lambda: unlocked.ask_result(id=ask_id),
    ):
        answer = in_time(call, 1.0)
        assert not isinstance(answer, BaseException), answer
    # (On an idle machine the six calls are over before the stand-in has started and loaded.)
    assert until(lambda: unlocked.ask_result(id=ask_id)["state"] == "writing", 2.0)
    assert time.monotonic() - began < 3.0, "the calls waited for the model"
    assert unlocked._lock.acquire(blocking=False)
    unlocked._lock.release()
    result = wait(unlocked, ask_id)
    assert (result["kind"], result["seconds"] >= 3.0) == ("answer", True)
    # A question moves no cursor; the two changes above did.
    assert unlocked.state()["cursor"] == cursor + 2


@pytest.mark.parametrize("how", ["lock now", "the app is stopped", "the time is over"])
def test_the_vault_locks_while_the_model_works(
    unlocked: GateService, answers: Answers, gate_clock: FakeClock, how: str
) -> None:
    answers.table(slow(30.0))
    session = unlocked._session
    assert session is not None
    ask_id = unlocked.ask_question(question=f"{RENT} {ONLY_ASKED}")["id"]
    pid = child_of(unlocked)
    assert until(lambda: unlocked.ask_result(id=ask_id)["state"] == "writing")
    (worker,) = workers()
    began = time.monotonic()
    if how == "lock now":
        assert in_time(unlocked.lock, 1.0)["locked"] is True
    elif how == "the app is stopped":
        in_time(lambda: unlocked.close("interrupt"), 1.0)
    else:
        gate_clock.advance(hours=9)
        assert in_time(unlocked.state, 1.0)["locked"] is True
    assert time.monotonic() - began < 1.0
    assert until(lambda: gone(pid), 1.0), "the model's process outlived the lock"
    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert (session.reader, session.asks, session.asking, session.reader_closed) == (
        None,
        {},
        None,
        True,
    )
    with refused(409, "locked"):
        unlocked.ask_result(id=ask_id)
    held = everything_the_app_holds(unlocked)
    assert not [text for text in held if ONLY_ASKED in text or ONLY_ANSWERED in text]
    # After the unlock the old id names nothing, and a new question starts a new process.
    gate_clock.advance(seconds=1)
    unlocked.unlock(passphrase=gs.PASSPHRASE)
    with refused(404, "not_found"):
        unlocked.ask_result(id=ask_id)
    assert unlocked.ask_stop(id=ask_id) == {}
    answers.table(slow(0.0))
    assert ask(unlocked, RENT)["kind"] == "answer"
    assert child_of(unlocked) != pid


def test_a_question_whose_session_is_being_ended_is_told_locked(
    unlocked: GateService, answers: Answers
) -> None:
    """Between the end of the model's process and the lock, the page hears "locked", not 404.

    The page that asked says on the locked screen what became of its question,
    and it knows to say so only while it still waits for the answer: a 404 in
    that moment would have it say "the model stopped" and forget the question.
    """
    answers.table(slow(30.0))
    session = unlocked._session
    assert session is not None
    ask_id = unlocked.ask_question(question=RENT)["id"]
    pid = child_of(unlocked)
    assert until(lambda: unlocked.ask_result(id=ask_id)["state"] == "writing")
    unlocked._stop_reader(session)  # the first statement of a lock; the vault is still open
    assert unlocked.state()["locked"] is False
    with refused(409, "locked"):
        unlocked.ask_result(id=ask_id)
    assert until(lambda: gone(pid), 1.0)
    unlocked.lock()
    with refused(409, "locked"):
        unlocked.ask_result(id=ask_id)


def test_a_late_answer_is_dropped(unlocked: GateService, answers: Answers) -> None:
    answers.table(slow(30.0))
    old = unlocked._session
    assert old is not None
    late = {"state": "done", "kind": "answer", "answer": ONLY_ANSWERED}
    # An answer that arrives after its question was stopped is kept nowhere.
    stopped = unlocked.ask_question(question=RENT)["id"]
    entry = old.asks[stopped]
    assert unlocked.ask_stop(id=stopped) == {}
    unlocked._finish(old, stopped, entry, dict(late))
    assert (old.asks, entry.card) == ({}, None)
    # Nor is one that arrives after the vault locked, in the old session or the new one.
    ask_id = unlocked.ask_question(question=RENT)["id"]
    entry = old.asks[ask_id]
    unlocked.lock()
    unlocked._finish(old, ask_id, entry, dict(late))
    unlocked.unlock(passphrase=gs.PASSPHRASE)
    new = unlocked._session
    assert new is not None
    assert new is not old
    unlocked._finish(old, ask_id, entry, dict(late))
    assert (old.asks, new.asks, entry.card, entry.timer) == ({}, {}, None, None)
    with refused(404, "not_found"):
        unlocked.ask_result(id=ask_id)
    assert not [text for text in everything_the_app_holds(unlocked) if ONLY_ANSWERED in text]


def test_a_gate_that_closed_by_its_own_clock_drops_the_answer(
    unlocked: GateService, answers: Answers, gate_clock: FakeClock
) -> None:
    """Nobody presses anything: the vault's time passes while the model writes."""
    answers.table(slow(0.6))
    session = unlocked._session
    assert session is not None
    ask_id = unlocked.ask_question(question=RENT)["id"]
    pid = child_of(unlocked)
    gate_clock.advance(hours=9)
    (worker,) = workers()
    worker.join(timeout=5.0)
    # The worker saw the closed gate, kept nothing, and ended the session without a wait.
    assert until(lambda: gone(pid), 1.0)
    assert (session.asks, session.reader_closed) == ({}, True)
    with refused(409, "locked"):
        unlocked.ask_result(id=ask_id)
    assert not [text for text in everything_the_app_holds(unlocked) if ONLY_ANSWERED in text]


def test_stop(unlocked: GateService, answers: Answers) -> None:
    answers.table(slow(30.0))
    session = unlocked._session
    assert session is not None
    assert unlocked.ask_stop(id="0123456789abcdef") == {}  # an id that names nothing
    ask_id = unlocked.ask_question(question=RENT)["id"]
    pid = child_of(unlocked)
    assert unlocked.ask_stop(id="0123456789abcdef") == {}
    assert not gone(pid), "a stop of another id ended the model"
    assert in_time(lambda: unlocked.ask_stop(id=ask_id), 1.0) == {}
    assert until(lambda: gone(pid), 1.0)
    with refused(404, "not_found"):
        unlocked.ask_result(id=ask_id)
    assert unlocked.ask_stop(id=ask_id) == {}  # a second press is no error
    assert (session.asks, session.asking, session.reader) == ({}, None, None)
    # The next question starts a new process and is answered.
    answers.table(slow(0.0))
    assert ask(unlocked, RENT)["kind"] == "answer"
    assert child_of(unlocked) != pid
    assert until(lambda: not workers())
    # A finished answer that is stopped instead of fetched ends no process.
    ask_id = unlocked.ask_question(question=RENT)["id"]
    assert until(lambda: session.asking is None)
    pid = child_of(unlocked)
    assert unlocked.ask_stop(id=ask_id) == {}
    assert not gone(pid)
    assert session.asks == {}


# -- what a failure becomes ---------------------------------------------------------------

FAILURES: dict[str, tuple[dict[str, Any], str]] = {
    "the deadline passes": ({"behaviour": {"answer": {"never_answer": True}}}, "slow"),
    "the load never ends": ({"behaviour": {"load": {"never_answer": True}}}, "slow"),
    "the child dies": ({"behaviour": {"answer": {"die_after_request": True}}}, "stopped"),
    "the child cannot be loaded": (
        {"behaviour": {"load": {"refuse_with": "load_failed"}}},
        "stopped",
    ),
    "the model wrote a marker": (
        {"answer": {"text": "x", "markers_written": ["think"]}},
        "stopped",
    ),
    "the model wrote nothing": ({"answer": {"text": "  "}}, "stopped"),
    "the reply is no reply": ({"behaviour": {"answer": {"rubbish_frame": "no_ok"}}}, "stopped"),
    "the reply has no text": ({"answer": {"text": 7}}, "stopped"),
    "no memory at the load": ({"behaviour": {"load": {"refuse_with": "out_of_memory"}}}, "memory"),
    "no memory at the answer": (
        {"behaviour": {"answer": {"refuse_with": "out_of_memory"}}},
        "memory",
    ),
    "another file": ({"behaviour": {"load": {"refuse_with": "bad_file"}}}, "wrong_file"),
}


@pytest.mark.parametrize("what", sorted(FAILURES))
def test_every_failure_is_one_word_and_ends_the_child(
    unlocked: GateService, answers: Answers, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    table, why = FAILURES[what]
    if why == "slow":
        monkeypatch.setattr(answering, "ASK_SECONDS", 1.0)
    answers.table(table)
    model = answers.folder / ROW.file.name
    model.write_bytes(b"not the measured bytes")
    session = unlocked._session
    assert session is not None
    ask_id = unlocked.ask_question(question=RENT)["id"]
    # Not child_of: the session may have ended this child before a look at it.
    assert until(lambda: bool(answers.started))
    (pid,) = answers.started
    result = wait(unlocked, ask_id)
    assert result == {
        "state": "done",
        "kind": "failed",
        "why": why,
        "answer": None,
        "source": None,
        "marks": [],
        "passages": [],
        "reader": {"id": ROW.id, "name": ROW.name},
        "seconds": result["seconds"],
        "checked_here": False,
        "trial_until": "2026-11-12T09:10:00Z",
    }
    assert until(lambda: gone(pid), 1.0)
    assert session.reader is None
    if why != "wrong_file":
        answers.table(slow(0.0))
        assert ask(unlocked, RENT)["kind"] == "answer"
        assert child_of(unlocked) != pid
        return
    # The child refused these very bytes: for this session the file is not the measured one.
    assert unlocked.state()["answers"]["state"] == "wrong_file"
    with refused(409, "answers_not_ready") as caught:
        unlocked.ask_question(question=RENT)
    assert caught[0].reason == "wrong_file"
    # Until the file changes, or the vault is locked.
    os.utime(model, ns=(1, 1))
    assert unlocked.state()["answers"]["state"] == "ready"
    assert ask(unlocked, RENT)["why"] == "wrong_file"
    unlocked.lock()
    unlocked.unlock(passphrase=gs.PASSPHRASE)
    assert unlocked.state()["answers"]["state"] == "ready"


def test_a_prompt_that_does_not_fit_is_asked_again_with_one_passage_fewer(
    unlocked: GateService, answers: Answers
) -> None:
    session = unlocked._session
    assert session is not None
    question = "tenant landlord rent deposit notice"
    found, _, _ = session.gate.owner_passages(question)
    assert len(found) == 3
    third = "Subletting a room needs the written consent"
    assert third in found[2].body
    assert third not in found[0].body
    assert third not in found[1].body
    too_long = {"behaviour": {"refuse_with": "bad_request"}}
    answers.table({"answers": {third: too_long, question: {"text": "The rent is 1450 EUR."}}})
    result = ask(unlocked, question)
    assert result["kind"] == "answer"
    # The card says what was really read.
    assert [one["body"] for one in result["passages"]] == [found[0].body, found[1].body]
    pid = child_of(unlocked)
    # If one passage alone does not fit, the model stopped.
    answers.table({"answers": {question: too_long}})
    unlocked.ask_stop(id="0" * 16)
    session.reader_for = None  # a new child, which reads the new table
    result = ask(unlocked, question)
    assert (result["kind"], result["why"], result["passages"]) == ("failed", "stopped", [])
    assert until(lambda: gone(pid), 1.0)


# -- the card -----------------------------------------------------------------------------


def test_the_card(unlocked: GateService, answers: Answers) -> None:
    session = unlocked._session
    assert session is not None
    unlocked.add_replaced_string(text="Northgate Housing")
    answers.facts = made_up(
        answers.folder, checked={"date": "2026-11-27", "same": 29, "n": 30, "seconds": 16.2}
    )
    answers.table(
        {
            "answers": {
                RENT: {
                    "text": "The rent is 1450 EUR and 55555 EUR more, due on the third working day."
                },
                "pets": {
                    "text": 'It says "a dog needs consent" and "cats are always welcome here".'
                },
                "knee": {"text": "NOT FOUND"},
                "cooperative": {
                    "text": "The landlord is Northgate Housing Cooperative.",
                    "cut": True,
                },
                "refund": {"text": "The refund was 412 EUR. NOT FOUND", "marker_in_text": True},
                "zebra": {"text": "Zebras are striped animals of the savannah."},
            }
        }
    )
    found, _, _ = session.gate.owner_passages(RENT)
    result = ask(unlocked, RENT)
    assert set(result) == {
        "state",
        "kind",
        "answer",
        "source",
        "marks",
        "passages",
        "reader",
        "seconds",
        "checked_here",
        "trial_until",
    }
    assert (result["state"], result["kind"]) == ("done", "answer")
    assert (
        result["answer"] == "The rent is 1450 EUR and 55555 EUR more, due on the third working day."
    )
    assert result["passages"] == [
        {
            "title": one.title,
            "passage": one.passage,
            "passages": one.passages,
            "body": one.body,
            "replaced": one.replaced,
        }
        for one in found
    ]
    assert len(result["passages"]) == 3
    assert {"mark": "number", "value": "55555"} in result["marks"]
    assert result["source"] == {
        "title": "lease-2025",
        "passage": 2,
        "passages": 4,
        "sentence": result["source"]["sentence"],
    }
    assert "due on the third working day of each month" in result["source"]["sentence"]
    assert result["reader"] == {"id": ROW.id, "name": ROW.name}
    assert result["checked_here"] is True
    assert result["trial_until"] == unlocked.state()["answers"]["trial_until"]
    assert result["trial_until"] == unlocked.state()["trial"]["until"]
    json.dumps(result, allow_nan=False)

    def marks(question: str) -> tuple[str, list[str]]:
        card = ask(unlocked, question)
        return card["kind"], [mark["mark"] for mark in card["marks"]]

    kind, said = marks("Are pets allowed?")
    assert kind == "answer"
    assert "quote" in said
    # A decline carries no answer and no source; the passages it read are there.
    declined = ask(unlocked, "knee pain")
    assert (declined["kind"], declined["answer"], declined["source"]) == ("declined", None, None)
    assert declined["marks"] == []
    assert declined["passages"]
    # The owner's listed words are replaced before the model reads and in what it wrote.
    listed = ask(unlocked, "Who is the cooperative?")
    assert "Northgate Housing" not in json.dumps(listed)
    assert "[REDACTED]" in listed["answer"]
    assert sum(one["replaced"] for one in listed["passages"]) >= 1
    assert "cut" in [mark["mark"] for mark in listed["marks"]]
    # A statement that is followed by NOT FOUND is an answer with a mark, not a decline.
    kind, said = marks("What was the refund?")
    assert kind == "answer"
    assert {"both", "marker"} <= set(said)
    kind, said = marks("zebra rent tenant bank account fee")
    assert kind == "answer"
    assert {"nosource", "several"} <= set(said)
    assert ask(unlocked, "zebra rent")["source"] is None
    # Every mark the checks can give has a word for the page.
    assert set(answering.MARK_WORDS) == set(answer_rules.MARKS)
    assert sorted(answering.MARK_WORDS.values()) == sorted(
        ["number", "nosource", "quote", "cut", "both", "two", "several", "marker"]
    )
    # A search that finds nothing is a result of its own, and starts no process.
    for question, reason in (("zzzabsent", "no_match"), ("?!", "no_words")):
        nothing = ask(unlocked, question)
        assert (nothing["kind"], nothing["reason"]) == ("none", reason)
        assert (nothing["answer"], nothing["source"], nothing["passages"]) == (None, None, [])
        assert "why" not in nothing


def test_a_search_that_finds_nothing_starts_no_process(
    unlocked: GateService, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never() -> list[str]:
        raise AssertionError("a process was started")

    monkeypatch.setattr(reading, "child_argv", never)
    session = unlocked._session
    assert session is not None
    for question in ("zzzabsent", "?!"):
        assert ask(unlocked, question)["kind"] == "none"
    assert session.reader is None
    assert not workers()


# -- the block of the state, with made-up facts -------------------------------------------


def test_the_block_with_made_up_facts(
    unlocked: GateService, answers: Answers, gate_clock: FakeClock
) -> None:
    block = unlocked.state()["answers"]
    assert block == {
        "state": "ready",
        "command": None,
        "check_command": "wdva gate check",
        "memory_bytes": 16 * 2**30,
        "reader": {
            "id": ROW.id,
            "name": ROW.name,
            "size": ROW.file.bytes,
            "maker": ROW.maker,
            "licence": ROW.licence,
            "bits": ROW.file.bits,
            "own_file": ROW.file.by_maker,
            "counts": block["reader"]["counts"],
            "languages": ["en", "pl"],
        },
        "readers": [
            {
                **block["reader"],
                "checked": None,
                "file_limit": True,
            }
        ],
        "checked": None,
        "gpu": None,
        "file_limit": True,
        "trial_until": "2026-11-12T09:10:00Z",
    }
    counts = block["reader"]["counts"]
    marked = ROW.newest_score.marked
    assert counts == {
        "right": min(one.right for one in marked),
        "wrong": [min(one.wrong for one in marked), max(one.wrong for one in marked)],
        "invented": [min(one.invented for one in marked), max(one.invented for one in marked)],
    }
    with_command = {
        "no_engine",
        "engine_withdrawn",
        "engine_not_measured",
        "no_file",
        "unsafe_folder",
        "wrong_file",
    }
    for word in answering.STATES:
        answers.facts = made_up(answers.folder, word, gpu=False, file_limit=False)
        block = unlocked.state()["answers"]
        assert (block["state"], block["gpu"], block["file_limit"]) == (word, False, False)
        assert block["command"] == ("wdva gate setup" if word in with_command else None)
    answers.facts = made_up(answers.folder, "no_fit", row=None, file=None)
    assert unlocked.state()["answers"]["reader"] is None
    assert unlocked.state()["answers"]["readers"] == []
    # The passphrase for the box moves the block's time with the trial's.
    gate_clock.advance(seconds=30)
    unlocked.reauth(passphrase=gs.PASSPHRASE, scope="trial")
    state = unlocked.state()
    assert state["answers"]["trial_until"] == state["trial"]["until"] == "2026-11-12T09:10:30Z"
    cursor = state["cursor"]
    assert unlocked.state()["cursor"] == cursor
    json.dumps(state, allow_nan=False)
    unlocked.lock()
    assert unlocked.state()["answers"] is None


def test_the_facts_are_looked_up_every_few_seconds_and_never_under_the_lock(
    unlocked: GateService, answers: Answers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(answering, "FACTS_SECONDS", 5.0)
    forgotten: list[float] = []
    monkeypatch.setattr(answering, "forget_engine", lambda: forgotten.append(time.monotonic()))
    held: list[bool] = []

    def look(*, demo: bool) -> answering.Facts:
        free = unlocked._lock.acquire(blocking=False)
        if free:
            unlocked._lock.release()
        held.append(not free)
        return answers.look(demo=demo)

    monkeypatch.setattr(answering, "facts", look)
    unlocked._answers = None
    answers.facts = made_up(answers.folder, "no_engine")
    before = answers.looks
    for _ in range(5):
        assert unlocked.state()["answers"]["state"] == "no_engine"
    with refused(409, "answers_not_ready"):
        unlocked.ask_question(question=RENT)
    assert answers.looks == before + 1
    # While answers are not ready, the engine is looked at again at most once a minute.
    assert forgotten == []
    assert unlocked._answers is not None
    for _ in range(3):
        unlocked._answers = (time.monotonic() - 6.0, unlocked._answers[1])
        unlocked._engine_asked = time.monotonic() - 61.0
        unlocked.state()
        unlocked._answers = (time.monotonic() - 6.0, unlocked._answers[1])
        unlocked.state()
    assert len(forgotten) == 3
    # Once they are ready it is not looked at again.
    answers.facts = made_up(answers.folder)
    unlocked._answers = (time.monotonic() - 6.0, unlocked._answers[1])
    unlocked.state()
    unlocked._answers = (time.monotonic() - 6.0, unlocked._answers[1])
    unlocked._engine_asked = time.monotonic() - 61.0
    assert unlocked.state()["answers"]["state"] == "ready"
    assert len(forgotten) == 3  # nothing was forgotten since they were found ready
    # Every look was made by a caller who did not hold the service's lock, and an unlock
    # begins with a new look.
    unlocked.lock()
    looks = answers.looks
    unlocked.unlock(passphrase=gs.PASSPHRASE)
    assert answers.looks == looks + 1
    assert held
    assert not any(held)


# -- the facts themselves, from a made-up list, folder and saved check --------------------


class Computer:
    """A made-up computer: a list of two measured models, a folder for their files, an engine."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        listed = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
        small = listed["rows"][0]
        small["status"] = readers.STATUS_ANSWERS
        small["file"]["bytes"] = 64
        small["scores"][-1]["product_path"] = True
        # Two markings of its own that differ, so that the block's ranges are seen whatever
        # the shipped row's newest score holds.
        counts = {"right": 48, "absent_declined": 16, "invented": 2}
        small["scores"][-1]["marked"] = [
            {"by": "a first reading", **counts, "wrong": 12, "declined": 12}
            | {"polish_right_of_24": 17},
            {"by": "a second reading", **counts, "wrong": 14, "declined": 10}
            | {"polish_right_of_24": 16},
        ]
        # A second model: better marked, twice the memory, its maker's own file.
        large = json.loads(json.dumps(small))
        large.update(id="larger-model.q4", name="Larger")
        large["file"].update(name="larger-model-q4.gguf", by_maker=True, sha256="ab" * 32)
        large["memory"]["peak_bytes"] = 2 * small["memory"]["peak_bytes"]
        for marking in large["scores"][-1]["marked"]:
            marking.update(wrong=marking["wrong"] - 6, declined=marking["declined"] + 6)
        # A third that was measured, but not through the app's own path: it never answers.
        other = json.loads(json.dumps(small))
        other.update(id="unmarked-model.q4", name="Unmarked", status="measured")
        other["file"].update(name="unmarked-model-q4.gguf", sha256="cd" * 32)
        other["scores"][-1]["product_path"] = False
        listed["rows"] = [small, large, other]
        self.listed = readers.parse(listed)
        self.small, self.large, self.other = self.listed.rows
        self.folder = home / "models"
        self.folder.mkdir(mode=0o700)
        self.home = home
        self.check: dict[str, Any] = {}
        self.installed = "ready"
        self.memory = 32 * 2**30
        self._monkeypatch = monkeypatch
        monkeypatch.setattr(readers, "load", lambda: self.listed)
        monkeypatch.setattr(readers, "physical_memory", lambda: self.memory)
        monkeypatch.setattr(paths, "models_dir", lambda: self.folder)
        monkeypatch.setattr(
            enginesetup,
            "installed_engine",
            lambda *args, **more: enginesetup.InstalledEngine(self.installed, ENGINE, None),
        )
        self.engine()

    def engine(self, **found: Any) -> None:
        """What the child's own look at its engine finds from now on."""
        command = reader_stand_in.write_table(self.home, {"check": found})
        self._monkeypatch.setattr(reading, "child_argv", lambda: list(command))
        answering.forget_engine()

    def put(self, row: readers.Row, size: int | None = None) -> Path:
        path = self.folder / row.file.name
        path.write_bytes(b"m" * (row.file.bytes if size is None else size))
        path.chmod(0o600)
        return path

    def checked(self, part: str, about: readers.Row, **changes: Any) -> None:
        """Write a saved check as the check itself writes it, with these changes."""
        if part == "selftest":
            found: dict[str, Any] = {
                "date": "2026-11-27T10:00:00Z",
                "row": about.id,
                "file_sha256": about.file.sha256,
                "engine": ENGINE,
                "tries": {"file_limit": {"tried": True, "loaded": True, "answered": True}},
                "gpu_build": True,
                "layers_gpu": 33,
                "layers_total": 33,
            }
        else:
            found = {
                "date": "2026-11-27T10:00:00Z",
                "engine": {"version": ENGINE, "gpu_build": True, "as_measured": True},
                "row": about.id,
                "file_sha256": about.file.sha256,
                "load": {"layers_gpu": 33, "layers_total": 33},
                "tries": {"file_limit": {"tried": True, "loaded": True, "answered": True}},
                "speed": {"median_seconds": 16.25},
                "memory": {"fits_this": True},
                "answers": {"asked": 30, "same_class": 29},
                "verdict": {"line": "PASSED on this computer.", "code": 0},
            }
        for name, value in changes.items():
            place = found
            *above, last = name.split("__")
            for step in above:
                place = place[step]
            place[last] = value
        assert check.save(part, found)

    def facts(self) -> answering.Facts:
        return answering.facts(demo=False)


@pytest.fixture
def computer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Computer]:
    made = Computer(monkeypatch, tmp_path)
    yield made
    monkeypatch.undo()
    answering.forget_engine()  # what a made-up engine said is not kept for the next test


def test_each_state_of_the_block_from_what_is_on_the_computer(computer: Computer) -> None:
    def state() -> str:
        return computer.facts().state

    # Nothing is asked of anything for a demo.
    assert answering.facts(demo=True) == answering.Facts(
        "demo", None, None, None, None, None, None, True, 0
    )
    # The engine: what the model's own process finds, held against the list.
    computer.engine(installed=False)
    assert state() == "no_engine"
    computer.engine(version=None)
    assert state() == "no_engine"
    computer.engine(version="0.3.1")
    assert state() == "engine_not_measured"
    computer.engine(files="not listed")
    assert state() == "engine_not_measured"
    computer.listed = replace(computer.listed, withdrawn={ENGINE: "A flaw."})
    computer.engine()
    assert state() == "engine_withdrawn"
    computer.listed = replace(computer.listed, withdrawn={})
    computer.installed = "incomplete"  # the engine's files without what they import
    computer.engine()
    assert state() == "no_engine"
    computer.installed = "ready"
    computer.engine()
    assert (computer.facts().row, state()) == (computer.large, "no_file")
    # What the engine said is kept: a second look starts no process.
    command = reader_stand_in.write_table(computer.home, {"check": {"installed": False}})
    computer._monkeypatch.setattr(reading, "child_argv", lambda: list(command))
    assert state() == "no_file"
    answering.forget_engine()
    assert state() == "no_engine"
    computer.engine()

    # No measured model fits: too little memory, or none that the system tells.
    for memory in (8 * 2**30, 0):
        computer.memory = memory
        found = computer.facts()
        assert (found.state, found.row, found.memory_bytes) == ("no_fit", None, memory)
    computer.memory = 32 * 2**30

    # The file: none, arriving, another size, a link, a folder others can change.
    found = computer.facts()
    assert (found.state, found.file) == ("no_file", computer.folder / "larger-model-q4.gguf")
    assert found.engine == computer.listed.engine_files(readers.platform_key())
    known = computer.listed.engine(ENGINE)
    assert known is not None
    assert found.engine_line == known.gpu_layers_line
    modelstore.part_path(computer.large).write_bytes(b"half")
    assert state() == "no_file"
    path = computer.put(computer.large, size=63)
    assert state() == "wrong_file"
    path.unlink()
    path.symlink_to(computer.put(computer.other))
    assert state() == "wrong_file"
    path.unlink()
    computer.put(computer.large)
    assert state() == "ready"
    computer.folder.chmod(0o755)
    assert state() == "unsafe_folder"
    computer.folder.chmod(0o700)
    assert state() == "ready"


def test_which_row_answers(computer: Computer) -> None:
    # Of the rows that fit and whose file is there, the one the list ranks first; a row
    # without a run through the app's own path never, whether or not its file is there.
    computer.put(computer.other)
    assert (computer.facts().row, computer.facts().state) == (computer.large, "no_file")
    computer.put(computer.small)
    assert (computer.facts().row, computer.facts().state) == (computer.small, "ready")
    computer.put(computer.large)
    assert (computer.facts().row, computer.facts().state) == (computer.large, "ready")
    # On a smaller computer the larger model does not fit, whatever lies in the folder.
    computer.memory = 16 * 2**30
    assert computer.facts().row == computer.small
    computer.memory = 32 * 2**30
    # A check that measured more than this computer's budget for a row: the next row that
    # fits is taken, and if there is none, no model fits.
    computer.checked("check", computer.large, memory__fits_this=False, verdict__code=1)
    assert (computer.facts().row, computer.facts().state) == (computer.small, "ready")
    assert computer.facts().checked is None
    computer.memory = 16 * 2**30
    computer.checked("check", computer.small, memory__fits_this=False, verdict__code=1)
    assert (computer.facts().row, computer.facts().state) == (None, "no_fit")
    # A check of another file or of another engine says nothing about this one.
    computer.checked(
        "check", computer.small, memory__fits_this=False, verdict__code=1, file_sha256="ef" * 32
    )
    assert computer.facts().state == "ready"
    computer.checked(
        "check", computer.small, memory__fits_this=False, verdict__code=1, engine__version="0.3.1"
    )
    assert computer.facts().state == "ready"
    # A check that found the engine's files changed, for this very version.
    computer.checked("check", computer.small, engine__as_measured=False, verdict__code=1)
    assert computer.facts().state == "engine_not_measured"


def test_what_the_saved_check_adds(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    computer.put(computer.large)
    row = computer.large
    plain = computer.facts()
    # On a Mac the limit waits for a check that saw a load with it (the end of this test).
    limit = sys.platform != "darwin"
    assert (plain.state, plain.checked, plain.gpu, plain.file_limit) == ("ready", None, None, limit)
    # Passed, for this row, this file and this engine.
    computer.checked("check", row)
    found = computer.facts()
    assert found.checked == {
        "date": "2026-11-27T10:00:00Z",
        "same": 29,
        "n": 30,
        "seconds": 16.25,
    }
    assert found.gpu is True
    block = answering.block(found, "2026-11-27T10:10:00Z")
    assert block["checked"] == dict(found.checked)
    assert (block["gpu"], block["state"]) == (True, "ready")
    # Another row, another file, another engine, or no pass: not checked here.
    for changes in (
        {"row": computer.small.id},
        {"file_sha256": "ef" * 32},
        {"engine__version": "0.3.1"},
        {"verdict__code": 1},
        {"verdict__code": 2},
    ):
        computer.checked("check", row, **changes)
        assert computer.facts().checked is None, changes
    # A failed check still says where the layers went (state A7), whatever its verdict.
    computer.checked("check", row, verdict__code=1, load__layers_gpu=0)
    found = computer.facts()
    assert (found.checked, found.gpu, found.state) == (None, False, "ready")
    computer.checked("check", row, engine__gpu_build=False, load__layers_gpu=None)
    assert computer.facts().gpu is False
    computer.checked("check", row, load__layers_gpu=None, load__layers_total=None)
    assert computer.facts().gpu is None
    # Without a check of this row, the self-test of the setup says it.
    computer.checked("check", row, row=computer.small.id)
    assert computer.facts().gpu is None
    computer.checked("selftest", row, layers_gpu=12)
    assert computer.facts().gpu is False
    computer.checked("selftest", row)
    assert computer.facts().gpu is True
    # A saved check that cannot be read counts as none.
    modelstore.check_json_path().write_text("{not json", encoding="utf-8")
    found = computer.facts()
    assert (found.state, found.checked, found.gpu) == ("ready", None, None)
    # On a Mac the limit on written files is used only once a check saw a load with it.
    monkeypatch.setattr(sys, "platform", "darwin")
    assert computer.facts().file_limit is False
    computer.checked("selftest", row, tries__file_limit__loaded=False)
    assert computer.facts().file_limit is False
    computer.checked("selftest", row)
    assert computer.facts().file_limit is True
    computer.checked("selftest", computer.small)
    assert computer.facts().file_limit is False


def test_the_real_facts_reach_the_block(
    short_store_dir: Path, gate_clock: FakeClock, computer: Computer
) -> None:
    """Nothing is replaced in the app but what is on the made-up computer."""
    computer.put(computer.large)
    computer.checked("check", computer.large)
    gs.make_store(short_store_dir, clock=gate_clock).close()
    service = GateService(short_store_dir, clock=gate_clock, scrypt_n=gs.FAST_SCRYPT)
    try:
        block = service.unlock(passphrase=gs.PASSPHRASE)["answers"]
        assert block["state"] == "ready"
        assert block["reader"] == {
            "id": "larger-model.q4",
            "name": "Larger",
            "size": 64,
            "maker": computer.large.maker,
            "licence": computer.large.licence,
            "bits": 4,
            "own_file": True,
            "counts": {"right": 48, "wrong": [6, 8], "invented": [2, 2]},
            "languages": ["en", "pl"],
        }
        assert [one["id"] for one in block["readers"]] == ["larger-model.q4"]
        assert block["checked"] == {
            "date": "2026-11-27T10:00:00Z",
            "same": 29,
            "n": 30,
            "seconds": 16.25,
        }
        assert (block["gpu"], block["file_limit"]) == (True, True)
        assert block["memory_bytes"] == 32 * 2**30
        # The child is handed the list's files of the engine and loads the row's file.
        result = ask(service, RENT)
        assert (result["kind"], result["checked_here"]) == ("declined", True)
        assert result["reader"] == {"id": "larger-model.q4", "name": "Larger"}
    finally:
        service.close()


def test_with_nothing_installed_the_box_is_the_trial(
    short_store_dir: Path, gate_clock: FakeClock, computer: Computer
) -> None:
    """The environment of ``wdva[gate]`` alone: no engine where the child would find it."""
    computer.engine(installed=False)
    gs.make_store(short_store_dir, clock=gate_clock).close()
    service = GateService(short_store_dir, clock=gate_clock, scrypt_n=gs.FAST_SCRYPT)
    try:
        block = service.unlock(passphrase=gs.PASSPHRASE)["answers"]
        assert (block["state"], block["command"], block["reader"]) == (
            "no_engine",
            "wdva gate setup",
            None,
        )
        with refused(409, "answers_not_ready") as caught:
            service.ask_question(question=RENT)
        assert caught[0].reason == "no_engine"
        assert service.try_question(question=RENT)["found"] is True
        assert service._session is not None
        assert service._session.reader is None
    finally:
        service.close()


# -- a demo -------------------------------------------------------------------------------


def test_a_demo_has_no_model_and_says_so(
    short_store_dir: Path, gate_clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []

    def never() -> list[str]:
        started.append("a process")
        raise AssertionError("a demo started a process")

    monkeypatch.setattr(reading, "child_argv", never)
    monkeypatch.setattr(answering, "FACTS_SECONDS", 0.0)
    answering.forget_engine()
    gs.make_store(short_store_dir, clock=gate_clock).close()
    demo = GateService(
        short_store_dir,
        clock=gate_clock,
        scrypt_n=gs.FAST_SCRYPT,
        demo=True,
        demo_passphrase=gs.PASSPHRASE,
    )
    try:
        block = demo.unlock(passphrase=gs.PASSPHRASE)["answers"]
        assert block == {
            "state": "demo",
            "command": None,
            "check_command": "wdva gate check",
            "memory_bytes": 0,
            "reader": None,
            "readers": [],
            "checked": None,
            "gpu": None,
            "file_limit": True,
            "trial_until": "2026-11-12T09:10:00Z",
        }
        with refused(409, "answers_not_ready") as caught:
            demo.ask_question(question=RENT)
        assert caught[0].reason == "demo"
        assert demo.try_question(question=RENT)["found"] is True
        assert demo.state()["trial"]["questions"] == 1
        assert demo._session is not None
        assert demo._session.reader is None
        assert started == []
    finally:
        demo.close()
        answering.forget_engine()


# -- the product has no door for a stand-in -----------------------------------------------

SOURCES = Path(wdva.__file__).resolve().parent


def test_nothing_in_the_product_names_a_stand_in_or_takes_another_child() -> None:
    """A stand-in comes in by replacing a function inside the process, and in no other way."""
    names_the_command = []
    for path in sorted(SOURCES.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for word in ("reader_stand_in", "GATE_READER_TABLE", "GATE_ANSWER_FACTS", "GATE_ANSWER_"):
            assert word not in source, f"{path.name} holds {word}"
        if "child_argv" in source:
            names_the_command.append(path.name)
    # The command of a child process is named where it is made: the model's, the PDF
    # reader's, and the start check's own (a private name for the program apps start).
    assert set(names_the_command) <= {"reading.py", "extract.py", "startcheck.py"}
    for callable_ in (GateService.__init__, app_main.run_app):
        for name in inspect.signature(callable_).parameters:
            assert not [word for word in ("reader", "child", "model") if word in name], name
    # The service and the module of the facts read no environment variable and start no
    # process of their own; the service imports no network client.
    for name in ("service.py", "answering.py"):
        tree = ast.parse((SOURCES / "gate" / "app" / name).read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
            if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv", "Popen"):
                raise AssertionError(f"{name} uses {node.attr}")
        assert not imported & {"subprocess", "socket", "http", "urllib", "ssl", "multiprocessing"}
    # The child is driven by ReaderProcess as it is: no command and no wrapper is handed in.
    service = (SOURCES / "gate" / "app" / "service.py").read_text(encoding="utf-8")
    assert service.count("reading.ReaderProcess(") == 1
    assert "argv=" not in service
    assert "wrapper=" not in service


def test_the_service_never_calls_the_model_under_a_lock_of_its_own() -> None:
    """Read from the source: no call of the child stands inside a ``with`` of a lock."""
    tree = ast.parse((SOURCES / "gate" / "app" / "service.py").read_text(encoding="utf-8"))
    child_calls = {"start", "load", "answer", "close", "tokens", "info", "mem"}
    seen = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        held = " ".join(ast.unparse(item.context_expr) for item in node.items)
        if "_lock" not in held and "reader_guard" not in held:
            continue
        seen += 1
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call) or not isinstance(inner.func, ast.Attribute):
                continue
            target = ast.unparse(inner.func.value)
            if target in ("reader", "old", "session.reader") or "ReaderProcess" in target:
                assert inner.func.attr not in child_calls, ast.unparse(inner)
            assert inner.func.attr not in ("_answer", "_written", "_reader_for"), ast.unparse(inner)
    assert seen > 10
    # And the end of the child is the first statement of the end of a session.
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_end":
            first = node.body[1] if isinstance(node.body[0], ast.Expr) else node.body[0]
            assert ast.unparse(first) == "self._stop_reader(session)"
            break
    else:
        raise AssertionError("no _end")


# -- a row for each language (decisions P2, Q5 and Q6) -------------------------------------------


def with_polish_row(
    computer: Computer, *, peak_of: readers.Row, worse: bool = False, status: str | None = None
) -> readers.Row:
    """The made-up list with a row offered for Polish only, better marked than the others.

    ``worse`` marks it worse than every other row instead (more wrong, fewer right),
    so that the rule of D4 alone would never take it; ``status`` replaces its status.
    """
    data = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
    rows = [row.as_dict() for row in computer.listed.rows]
    polish = json.loads(json.dumps(rows[0]))
    polish.update(id="polish-model.q4", name="Polish", languages=["pl"])
    polish["file"].update(name="polish-model-q4.gguf", sha256="ef" * 32)
    polish["memory"]["peak_bytes"] = peak_of.memory.peak_bytes
    for marking in polish["scores"][-1]["marked"]:
        if worse:
            marking.update(right=marking["right"] - 4, wrong=marking["wrong"] + 4)
        else:
            marking.update(wrong=0, declined=marking["declined"] + marking["wrong"])
    if status is not None:
        polish["status"] = status
    data["rows"] = [*rows, polish]
    computer.listed = readers.parse(data)
    computer.small, computer.large, computer.other, made = computer.listed.rows
    return made


def test_a_polish_row_answers_polish_questions_where_it_fits_and_its_file_is_there(
    computer: Computer,
) -> None:
    polish = with_polish_row(computer, peak_of=computer.large)
    computer.put(computer.large)
    # Its file is not there: the English row answers Polish questions too (decision Q5).
    found = computer.facts()
    assert (found.row, found.state) == (computer.large, "ready")
    assert found.for_language("pl") is found
    assert found.for_language("en") is found
    assert found.rows == ((computer.large, ("en", "pl")),)
    # Its file is there: it answers Polish questions, and only those.
    path = computer.put(polish)
    found = computer.facts()
    assert found.row == computer.large
    assert found.for_language("en") is found
    in_polish = found.for_language("pl")
    assert (in_polish.row, in_polish.state, in_polish.file) == (polish, "ready", path)
    assert (in_polish.engine, in_polish.memory_bytes) == (found.engine, found.memory_bytes)
    assert in_polish.by_language == {}
    assert found.rows == ((computer.large, ("en",)), (polish, ("pl",)))
    # On a computer it does not fit, the English row answers both, whatever is in the folder.
    computer.memory = 16 * 2**30
    found = computer.facts()
    assert found.row == computer.small
    assert found.for_language("pl") is found
    # Each row is held against the budget with its own peak, for one child runs at a time.
    computer.memory = 32 * 2**30
    assert computer.facts().for_language("pl").row == polish
    # A file that cannot be the measured one is not there for this purpose.
    path.write_bytes(b"x")
    assert computer.facts().for_language("pl").row == computer.large


def test_a_row_for_polish_alone_answers_polish_even_where_it_is_marked_worse(
    computer: Computer,
) -> None:
    """Decision R1: the owner said yes to the Polish row at setup (its file is there), so it
    answers Polish questions where it fits and may answer, whatever D4 says of its marks."""
    polish = with_polish_row(computer, peak_of=computer.large, worse=True)
    computer.put(computer.large)
    assert readers.default_among([computer.large, polish]) == computer.large
    # Its file is not there: the English row answers both.
    found = computer.facts()
    assert found.for_language("pl") is found
    assert found.rows == ((computer.large, ("en", "pl")),)
    # Its file is there: Polish questions go to it, English ones to the English row.
    path = computer.put(polish)
    found = computer.facts()
    assert (found.row, found.state) == (computer.large, "ready")
    assert found.for_language("en") is found
    in_polish = found.for_language("pl")
    assert (in_polish.row, in_polish.state, in_polish.file) == (polish, "ready", path)
    assert found.rows == ((computer.large, ("en",)), (polish, ("pl",)))
    # Where it does not fit, the English row answers both, whatever lies in the folder.
    computer.memory = 16 * 2**30
    found = computer.facts()
    assert found.row == computer.small
    assert found.for_language("pl") is found
    computer.memory = 32 * 2**30
    # A check that measured more than this computer's budget for it: no longer fits here.
    computer.checked("check", polish, memory__fits_this=False, verdict__code=1)
    assert computer.facts().for_language("pl").row == computer.large


def test_a_row_for_polish_alone_that_may_not_answer_never_answers(computer: Computer) -> None:
    polish = with_polish_row(computer, peak_of=computer.large, worse=True, status="measured")
    computer.put(computer.large)
    computer.put(polish)
    assert not readers.may_answer(polish)
    found = computer.facts()
    assert found.for_language("pl") is found
    assert found.rows == ((computer.large, ("en", "pl")),)


def test_bielik_answers_polish_once_it_may_answer_and_its_file_is_there(
    computer: Computer,
) -> None:
    """Decision R1 on the shipped Bielik row, made up as a marked run through the product's
    path would leave it: its file there, Polish to Bielik, English to the English row."""
    data = json.loads(readers.DATA_FILE.read_text(encoding="utf-8"))
    rows = [row.as_dict() for row in computer.listed.rows[:2]]
    bielik = next(row for row in data["rows"] if row["languages"] == ["pl"])
    marked = json.loads(json.dumps(rows[0]["scores"][-1]))
    for marking in marked["marked"]:
        marking.update(right=49, wrong=10, declined=13, invented=0, absent_declined=18)
    bielik["scores"].append(marked)
    bielik["file"]["bytes"] = 64  # a made-up file: the folder holds 64 bytes, not 4.5 GB
    data["rows"] = [*rows, bielik]
    for state in ("measured", "product-path"):
        bielik["status"] = state
        computer.listed = readers.parse(data)
        computer.small, computer.large, made = computer.listed.rows
        computer.put(computer.large)
        # Its file is not there yet.
        assert computer.facts().for_language("pl").row == computer.large
        computer.put(made)
        found = computer.facts()
        assert found.row == computer.large
        assert found.for_language("pl").row == (made if state == "product-path" else computer.large)
        (computer.folder / made.file.name).unlink()


def test_the_saved_check_of_every_row_counts(computer: Computer) -> None:
    polish = with_polish_row(computer, peak_of=computer.large)
    computer.put(computer.large)
    computer.put(polish)
    record = {
        "date": "2026-11-27T11:00:00Z",
        "engine": {"version": ENGINE, "gpu_build": True, "as_measured": True},
        "row": polish.id,
        "file_sha256": polish.file.sha256,
        "load": {"layers_gpu": 40, "layers_total": 41},
        "tries": {"file_limit": {"tried": True, "loaded": True, "answered": True}},
        "speed": {"median_seconds": 30.5},
        "memory": {"fits_this": True},
        "answers": {"asked": 10, "same_class": 10},
        "verdict": {"line": "PASSED on this computer.", "code": 0},
    }
    computer.checked("check", computer.large, other_rows=[record])
    found = computer.facts()
    assert found.checked == {"date": "2026-11-27T10:00:00Z", "same": 29, "n": 30, "seconds": 16.25}
    in_polish = found.for_language("pl")
    assert in_polish.checked == {
        "date": "2026-11-27T11:00:00Z",
        "same": 10,
        "n": 10,
        "seconds": 30.5,
    }
    assert (found.gpu, in_polish.gpu) == (True, False)
    # A row the check measured above this computer's budget does not answer here.
    computer.checked(
        "check",
        computer.large,
        other_rows=[record | {"memory": {"fits_this": False}, "verdict": {"code": 1}}],
    )
    found = computer.facts()
    assert found.for_language("pl") is found
    assert found.row == computer.large


POLISH_ROW = readers.load().rows[2]
"""A row offered for Polish only (Bielik's, as the list holds it)."""
CZYNSZ = "Ile wynosi rent?"
"""A question in Polish that the sample's whole-word search finds passages for."""


def with_polish(answers: Answers, **changes: Any) -> answering.Facts:
    """Made-up facts in which Polish questions have a row of their own."""
    polish = made_up(answers.folder, row=POLISH_ROW, file=answers.folder / POLISH_ROW.file.name)
    found = made_up(answers.folder, by_language={"pl": replace(polish, **changes)})
    answers.facts = found
    return found


def test_the_language_of_the_question_decides_which_model_answers(
    unlocked: GateService, answers: Answers
) -> None:
    with_polish(answers)
    answers.table({"answers": {"rent": {"text": "Czynsz wynosi 1450 EUR."}}})
    in_polish = ask(unlocked, CZYNSZ)
    assert in_polish["kind"] == "answer"
    assert in_polish["reader"] == {"id": POLISH_ROW.id, "name": POLISH_ROW.name}
    in_english = ask(unlocked, RENT)
    assert in_english["reader"] == {"id": ROW.id, "name": ROW.name}
    # Without a row of its own, a Polish question is answered by the English row.
    answers.facts = made_up(answers.folder)
    assert ask(unlocked, CZYNSZ)["reader"] == {"id": ROW.id, "name": ROW.name}


def test_a_polish_file_the_child_refused_leaves_polish_to_the_english_row(
    unlocked: GateService, answers: Answers
) -> None:
    with_polish(answers)
    session = unlocked._session
    assert session is not None
    polish_file = answers.folder / POLISH_ROW.file.name
    polish_file.write_bytes(b"not the model")
    answers.table({"behaviour": {"load": {"refuse_with": "bad_file"}}})
    failed = ask(unlocked, CZYNSZ)
    assert (failed["kind"], failed["why"]) == ("failed", "wrong_file")
    assert str(polish_file) in session.bad_files
    # The English row is not touched by it, and now answers Polish questions too.
    assert unlocked.state()["answers"]["state"] == "ready"
    answers.table({})
    assert ask(unlocked, CZYNSZ)["reader"]["id"] == ROW.id
    # Once the file is another, the Polish row is tried again.
    polish_file.write_bytes(b"another file")
    assert ask(unlocked, CZYNSZ)["reader"]["id"] == POLISH_ROW.id


# -- one child at a time: the swap on a change of language (decisions P2.4 and Q6) ---------------


class Starts:
    """Each start of a child, with the children of this test that were alive at that moment."""

    def __init__(self, answers: Answers, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answers = answers
        self.overlaps: list[list[int]] = []
        start = reading.ReaderProcess.start  # the one that notes each pid

        def checked(process: reading.ReaderProcess) -> None:
            if process.pid is None:
                alive = [pid for pid in answers.started if not gone(pid)]
                if alive:
                    self.overlaps.append(alive)
            start(process)

        monkeypatch.setattr(reading.ReaderProcess, "start", checked)

    @property
    def count(self) -> int:
        return len(self.answers.started)


@pytest.fixture
def starts(answers: Answers, monkeypatch: pytest.MonkeyPatch) -> Starts:
    return Starts(answers, monkeypatch)


def slow_end(monkeypatch: pytest.MonkeyPatch, seconds: float) -> threading.Event:
    """Ending a child takes this long, as a large model's memory may take to be given back."""
    close = reading.ReaderProcess.close
    ending = threading.Event()

    def slowly(process: reading.ReaderProcess) -> None:
        ending.set()
        time.sleep(seconds)
        close(process)

    monkeypatch.setattr(reading.ReaderProcess, "close", slowly)
    return ending


def test_a_question_in_the_other_language_ends_the_child_before_the_next_starts(
    unlocked: GateService, answers: Answers, starts: Starts
) -> None:
    with_polish(answers)
    answers.table(
        {"load": {"hash_seconds": 0.1}, "behaviour": {"load": {"sleep": 0.3}}, **slow(0.1)}
    )
    session = unlocked._session
    assert session is not None
    assert ask(unlocked, RENT)["reader"]["id"] == ROW.id
    english = child_of(unlocked)
    # The same language again: the same child, which is never said to be loading.
    ask_id = unlocked.ask_question(question=RENT)["id"]
    assert unlocked.ask_result(id=ask_id)["state"] == "writing"
    assert wait(unlocked, ask_id)["kind"] == "answer"
    assert child_of(unlocked) == english
    # The other language: the card says "Loading the model…" as for a first question, the
    # old child is gone, and one child runs.
    ask_id = unlocked.ask_question(question=CZYNSZ)["id"]
    assert unlocked.ask_result(id=ask_id)["state"] == "loading"
    result = wait(unlocked, ask_id)
    assert result["reader"]["id"] == POLISH_ROW.id
    polish = child_of(unlocked)
    assert polish != english
    assert gone(english)
    assert session.reader_for == (POLISH_ROW.id, str(answers.folder / POLISH_ROW.file.name))
    # And back.
    ask_id = unlocked.ask_question(question=RENT)["id"]
    assert unlocked.ask_result(id=ask_id)["state"] == "loading"
    assert wait(unlocked, ask_id)["reader"]["id"] == ROW.id
    assert gone(polish)
    assert starts.count == 3
    assert starts.overlaps == []


def test_the_old_child_is_waited_for_before_the_new_one_starts(
    unlocked: GateService, answers: Answers, starts: Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_polish(answers)
    answers.table(slow(0.0))
    assert ask(unlocked, RENT)["kind"] == "answer"
    english = child_of(unlocked)
    ending = slow_end(monkeypatch, 0.8)
    began = time.monotonic()
    ask_id = unlocked.ask_question(question=CZYNSZ)["id"]
    assert ending.wait(5.0)
    # While the old one ends, nothing new is started and the page hears "loading".
    assert starts.count == 1
    assert unlocked.ask_result(id=ask_id)["state"] == "loading"
    assert wait(unlocked, ask_id)["reader"]["id"] == POLISH_ROW.id
    assert time.monotonic() - began >= 0.8
    assert gone(english)
    assert starts.count == 2
    assert starts.overlaps == []


def test_a_question_stopped_during_the_swap_starts_nothing(
    unlocked: GateService, answers: Answers, starts: Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_polish(answers)
    answers.table(slow(0.0))
    session = unlocked._session
    assert session is not None
    assert ask(unlocked, RENT)["kind"] == "answer"
    english = child_of(unlocked)
    ending = slow_end(monkeypatch, 0.8)
    ask_id = unlocked.ask_question(question=CZYNSZ)["id"]
    assert ending.wait(5.0)
    assert in_time(lambda: unlocked.ask_stop(id=ask_id), 0.5) == {}
    with refused(404, "not_found"):
        unlocked.ask_result(id=ask_id)
    assert until(lambda: not workers(), 5.0)
    assert gone(english)
    assert starts.count == 1, "a stopped question started a model"
    assert (session.reader, session.asking, session.asks) == (None, None, {})
    # The next question is answered by a new child, in whichever language.
    monkeypatch.undo()
    with_polish(answers)
    answers.table(slow(0.0))
    assert ask(unlocked, CZYNSZ)["reader"]["id"] == POLISH_ROW.id


@pytest.mark.parametrize("how", ["lock now", "the app is stopped"])
def test_the_vault_locks_during_the_swap_without_waiting_for_the_model(
    unlocked: GateService,
    answers: Answers,
    starts: Starts,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    with_polish(answers)
    answers.table(slow(0.0))
    session = unlocked._session
    assert session is not None
    assert ask(unlocked, RENT)["kind"] == "answer"
    english = child_of(unlocked)
    ending = slow_end(monkeypatch, 1.5)
    unlocked.ask_question(question=CZYNSZ)
    assert ending.wait(5.0)
    began = time.monotonic()
    if how == "lock now":
        assert in_time(unlocked.lock, 1.0)["locked"] is True
    else:
        in_time(lambda: unlocked.close("interrupt"), 1.0)
    assert time.monotonic() - began < 1.0, "the lock waited for the model"
    assert until(lambda: not workers(), 5.0)
    assert gone(english)
    assert starts.count == 1, "a model was started after the lock"
    assert (session.reader, session.asks, session.asking, session.reader_closed) == (
        None,
        {},
        None,
        True,
    )


def test_never_two_children_whatever_the_order_of_questions_stops_and_idle_ends(
    unlocked: GateService,
    answers: Answers,
    starts: Starts,
    gate_clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A race: questions in both languages, stops at once and a little later, an idle end."""
    with_polish(answers)
    answers.table(
        {
            "load": {"hash_seconds": 0.01},
            "behaviour": {"load": {"sleep": 0.05}},
            "answers": {
                RENT: {"text": "On the third day.", "seconds": 0.05},
                CZYNSZ: {"text": "Czynsz wynosi 1450 EUR.", "seconds": 0.05},
            },
        }
    )
    monkeypatch.setattr(answering, "IDLE_SECONDS", 0.05)
    session = unlocked._session
    assert session is not None
    questions = [RENT, CZYNSZ, CZYNSZ, RENT, CZYNSZ, RENT, RENT, CZYNSZ]
    for number in range(48):
        if number and number % TRIAL_PER_MINUTE == 0:
            gate_clock.advance(seconds=61)
        question = questions[number % len(questions)]
        try:
            ask_id = unlocked.ask_question(question=question)["id"]
        except Exception:  # busy: a stopped question's worker has not finished yet
            assert until(lambda: session.asking is None, 5.0)
            continue
        if number % 5 == 1:
            unlocked.ask_stop(id=ask_id)
        elif number % 5 == 3:
            time.sleep(0.03 * (number % 4))
            unlocked.ask_stop(id=ask_id)
        else:
            result = wait(unlocked, ask_id)
            assert result["kind"] == "answer"
            wanted = POLISH_ROW.id if question == CZYNSZ else ROW.id
            assert result["reader"]["id"] == wanted
        if number % 7 == 0:
            time.sleep(0.12)  # long enough for the idle end now and then
        assert until(lambda: session.asking is None, 5.0)
    assert starts.count > 10
    assert starts.overlaps == []
    assert until(lambda: not workers(), 5.0)


def test_a_stop_while_a_failed_child_ends_starts_no_second_child_beside_it(
    unlocked: GateService, answers: Answers, starts: Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child that refused for want of memory is waited for, though a stop lets a question in."""
    session = unlocked._session
    assert session is not None
    monkeypatch.setattr(answering, "ASK_SECONDS", 5.0)
    answers.table({"behaviour": {"answer": {"refuse_with": "out_of_memory"}}})
    ending = slow_end(monkeypatch, 1.5)
    ask_id = unlocked.ask_question(question=RENT)["id"]
    assert ending.wait(10.0)  # the failed child is being ended by the question's thread
    unlocked.ask_stop(id=ask_id)
    assert session.asking is None
    answers.table(slow(0.0))
    second = unlocked.ask_question(question=RENT)["id"]
    assert wait(unlocked, second)["kind"] == "answer"
    assert starts.count == 2
    assert starts.overlaps == [], "a child started while the failed one was not yet gone"


def test_a_question_after_a_stop_waits_for_the_stopped_child_even_while_it_is_killed(
    unlocked: GateService, answers: Answers, starts: Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stopped child is noted as ending before the stop lets the next question in."""
    session = unlocked._session
    assert session is not None
    answers.table(slow(5.0))
    ask_id = unlocked.ask_question(question=RENT)["id"]
    child = child_of(unlocked)
    kill = reading.ReaderProcess.kill
    killing = threading.Event()

    def slowly(process: reading.ReaderProcess) -> None:
        killing.set()
        time.sleep(0.8)
        kill(process)

    monkeypatch.setattr(reading.ReaderProcess, "kill", slowly)
    stopper = threading.Thread(target=lambda: unlocked.ask_stop(id=ask_id))
    stopper.start()
    assert killing.wait(5.0)
    assert session.asking is None
    monkeypatch.setattr(reading.ReaderProcess, "kill", kill)
    answers.table(slow(0.0))
    second = unlocked.ask_question(question=RENT)["id"]
    assert wait(unlocked, second)["kind"] == "answer"
    stopper.join(5.0)
    assert gone(child)
    assert starts.count == 2
    assert starts.overlaps == [], "a child started while the stopped one was alive"


def test_a_child_that_is_not_gone_by_the_deadline_means_no_new_child(
    unlocked: GateService, answers: Answers, starts: Starts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next question never starts a child beside one that is still ending: it fails as slow."""
    session = unlocked._session
    assert session is not None
    answers.table(slow(5.0))
    ask_id = unlocked.ask_question(question=RENT)["id"]
    child = child_of(unlocked)
    ending = slow_end(monkeypatch, 3.0)
    unlocked.ask_stop(id=ask_id)
    assert ending.wait(5.0)
    asked_for = answering.ASK_SECONDS
    monkeypatch.setattr(answering, "ASK_SECONDS", 1.0)
    answers.table(slow(0.0))
    result = wait(unlocked, unlocked.ask_question(question=RENT)["id"])
    assert (result["kind"], result["why"]) == ("failed", "slow")
    assert starts.count == 1, "a child was started beside one that was still ending"
    assert starts.overlaps == []
    assert until(lambda: gone(child), 5.0)
    # Once it is gone, the next question starts a child again.
    monkeypatch.setattr(answering, "ASK_SECONDS", asked_for)
    answers.table(slow(0.0))
    assert ask(unlocked, RENT)["kind"] == "answer"
    assert starts.count == 2


# -- the decline in the question's language (decision Q4) ------------------------------------------


def test_the_model_is_told_the_questions_language_and_a_decline_holds_none_of_its_words(
    unlocked: GateService, answers: Answers
) -> None:
    # The stand-in answers by what the prompt holds (the longest text it finds wins): the
    # instruction decides its words, and three Polish questions get declines in other words.
    declines = {
        "Kiedy jest rent?": "NOT FOUND",
        "Czy jest rent?": "The answer is NOT FOUND in the provided passages.",
        "Gdzie jest rent?": "Brak danych.",
    }
    table = {
        "Answer in Polish": {"text": f"Czynsz wynosi 1450 EUR. {ONLY_ANSWERED}"},
        "Answer in English": {"text": f"The rent is 1450 EUR. {ONLY_ANSWERED}"},
    }
    table |= {f"Question: {asked}": {"text": text} for asked, text in declines.items()}
    answers.table({"answers": table})
    assert ask(unlocked, CZYNSZ)["answer"].startswith("Czynsz wynosi")
    assert ask(unlocked, RENT)["answer"].startswith("The rent is")
    # A Polish question answered by the English row (no Polish row here): still in Polish.
    assert ask(unlocked, CZYNSZ)["reader"]["id"] == ROW.id
    with_polish(answers)
    assert ask(unlocked, CZYNSZ)["answer"].startswith("Czynsz wynosi")
    # A Polish question declined in English, as the measurement saw seven times: the card is
    # a decline and holds none of the model's words; the page says it in its own words.
    for asked, text in declines.items():
        card = ask(unlocked, asked)
        assert card["reader"]["id"] == POLISH_ROW.id
        assert (card["kind"], card["answer"], card["source"], card["marks"]) == (
            "declined",
            None,
            None,
            [],
        )
        assert text not in json.dumps(card, ensure_ascii=False)
        assert "NOT FOUND" not in json.dumps(card, ensure_ascii=False)


@pytest.mark.parametrize("question", ["Rent due in ten days?", "Ten days notice?"])
def test_a_short_english_question_is_answered_in_english_by_the_english_model(
    unlocked: GateService, answers: Answers, monkeypatch: pytest.MonkeyPatch, question: str
) -> None:
    """Words Polish also writes ("ten") do not make an English question Polish."""
    told: list[str | None] = []
    build = answer_rules.build_prompt

    def noted(*args: Any, **kwargs: Any) -> Any:
        told.append(kwargs.get("language"))
        return build(*args, **kwargs)

    monkeypatch.setattr(answer_rules, "build_prompt", noted)
    with_polish(answers)
    answers.table(
        {"answers": {"Answer in English": {"text": f"On the third day. {ONLY_ANSWERED}"}}}
    )
    card = ask(unlocked, question)
    assert (card["kind"], card["reader"]["id"]) == ("answer", ROW.id)
    assert told == ["en"]


class _PromptsTaken:
    """A stand-in for the model's process that keeps each prompt it is given."""

    def __init__(self) -> None:
        self.prompts: list[list[list[str]]] = []

    def answer(self, pieces: list[list[str]], **_: Any) -> dict[str, Any]:
        self.prompts.append(pieces)
        return {"text": "NOT FOUND", "seconds": 0.1, "tokens_read": 1, "tokens_written": 1}


@pytest.mark.parametrize(
    ("question", "row", "code"),
    [(CZYNSZ, POLISH_ROW, "pl"), ("Rent due in ten days?", ROW, "en")],
)
def test_the_check_names_the_language_as_the_app_does_when_asked_to(
    unlocked: GateService,
    answers: Answers,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    row: readers.Row,
    code: str,
) -> None:
    """Decision R2: what ``make_reference.py --name-language`` puts to a model (check.ask with
    ``name_language``) is, piece for piece, the prompt the app builds for that question."""
    built: list[tuple[Any, ...]] = []
    build = answer_rules.build_prompt

    def noted(*args: Any, **kwargs: Any) -> Any:
        pieces = build(*args, **kwargs)
        built.append((args, kwargs, pieces))
        return pieces

    monkeypatch.setattr(answer_rules, "build_prompt", noted)
    with_polish(answers)
    answers.table({"answers": {"Answer in": {"text": f"On the third day. {ONLY_ANSWERED}"}}})
    card = ask(unlocked, question)
    assert (card["kind"], card["reader"]["id"]) == ("answer", row.id)
    ((args, kwargs, the_apps),) = built
    used, asked, bodies = args
    assert (used, asked, kwargs["language"]) == (row, question, code)
    # The bench's vault holds no words to replace; this one's are not in these passages.
    assert build(used, asked, bodies, language=code) == the_apps
    child = _PromptsTaken()
    one = {"id": "Q", "question": asked}
    check.ask(child, row, [one], {"Q": bodies}, ask_without=False, name_language=True)  # type: ignore[arg-type]
    assert child.prompts == [the_apps]
    # Without the option the prompt is the measured one, which names no language.
    check.ask(child, row, [one], {"Q": bodies}, ask_without=False)  # type: ignore[arg-type]
    assert child.prompts[-1] != the_apps
    assert child.prompts[-1] == build(row, asked, bodies, no_passage_ok=True)


def test_the_page_says_a_decline_in_its_own_words() -> None:
    """The card of a decline shows the page's text in the page's language, never the reply's."""
    source = (Path(wdva.__file__).parent / "gate" / "app" / "static" / "home.js").read_text(
        encoding="utf-8"
    )
    start = source.index("function answerCard(")
    card = source[start : source.index("\nfunction ", start + 1)]
    assert 'const declined = reply.kind === "declined";' in card
    assert 't("answer.result.declined")' in card
    # The model's text is drawn only where the reply is no decline.
    assert card.count("reply.answer") == 1
    drawn = card.index("reply.answer")
    branch = card.rindex("declined\n      ?", 0, drawn)
    assert 't("answer.result.declined")' in card[branch:drawn]


def test_the_block_lists_each_model_with_the_languages_it_answers(
    unlocked: GateService, answers: Answers
) -> None:
    """Decision P2.7: Settings lists each model with its language."""
    with_polish(
        answers,
        checked={"date": "2026-11-28", "same": 10, "n": 11, "seconds": 40.0},
        file_limit=False,
    )
    block = unlocked.state()["answers"]
    assert block["reader"]["id"] == ROW.id
    assert block["reader"]["languages"] == ["en"]
    first, second = block["readers"]
    assert (first["id"], first["languages"], first["checked"], first["file_limit"]) == (
        ROW.id,
        ["en"],
        None,
        True,
    )
    assert (second["id"], second["name"], second["languages"]) == (
        POLISH_ROW.id,
        POLISH_ROW.name,
        ["pl"],
    )
    assert second["checked"] == {"date": "2026-11-28", "same": 10, "n": 11, "seconds": 40.0}
    assert second["file_limit"] is False
    assert set(second) == set(first)
    json.dumps(block, allow_nan=False)
