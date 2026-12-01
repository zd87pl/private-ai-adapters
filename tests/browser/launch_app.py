"""Start the real app with a few things changed: how long owner mode lasts, its home, and,
for the walk through answers, the program that plays the model and the facts about answers.

    python launch_app.py OWNER_MODE_SECONDS gate app --no-browser --store DIR ...
    python launch_app.py --can-connect FOLDER

Everything after the number is the command line of ``wdva``. The app that runs
is the shipped one. The constant ``OWNER_MODE`` of the service is replaced, so
that a walk-through in a browser does not have to wait ten minutes to see the
passphrase asked for again. And ``HOME`` and ``XDG_CONFIG_HOME`` name a folder
the run owns, so that what the app does outside a vault (it looks at the
settings file of an AI app, and "Connect" writes one entry into it) never meets
the settings of a program on this computer. That folder is the one
``GATE_HOME`` names; without it a folder is made under ``.run/`` beside this
file and removed again when the app ends.

The home lies under the checkout and not under the system's folder for
temporary files, and so must the vault and the Python that runs the app: the
app writes no entry that names a Python or a vault in a place that may be gone
tomorrow (a temporary folder, a folder everybody may write, one of another
account). ``--can-connect FOLDER`` asks the app's own rule about this Python and
about a folder that exists and in which the run will make its vaults, and
prints one line, ``connect: ok`` or ``connect: REFUSED ...`` with the reason; a
walk-through that is to connect asks before it starts, so that a refusal is
said once and loudly and not found step by step.

``GROK_HOME`` and ``CODEX_HOME`` move a settings file or stop a write. Those of
the computer that runs the walk-through never reach the app. A walk-through that
wants the app to see ``CODEX_HOME`` names its value in ``GATE_CODEX_HOME``.

Two more replacements are made only where this launcher's own environment names
a file, which only ``journey_answers.js`` does. They are the launcher's: the
product reads none of these variables and has no option for either.

``GATE_READER_TABLE=FILE``
    The program that runs the model is ``tests/reader_stand_in.py`` with that
    table: it speaks the real program's frames and answers from the table,
    and loads no engine and no model. The table is read at each start of the
    stand-in, so a step changes what the next start answers by writing it.
``GATE_ANSWER_FACTS=FILE``
    What the app knows about answers on this computer (``answering.facts``) is
    read from that JSON file at every look, and the app keeps no look for
    later, so a step moves the page from one state to the next by writing the
    file. Its keys, each of which may be left out: ``state`` (a word of
    ``answering.STATES``, default ``ready``), ``row`` (the id of a row of the
    list of measured models, default the first), ``checked`` (``date``,
    ``same``, ``n``, ``seconds``, or null), ``gpu``, ``file_limit``,
    ``memory_bytes``, ``file`` and ``polish_row`` (the id of a row that answers
    Polish questions here, with its file in the same place, and with
    ``polish_checked`` and ``polish_file_limit`` of its own; left out, the
    first row answers both languages). A state that names no model on the real
    page names none here. A demo says ``demo`` whatever the file holds.
``GATE_ANSWER_SECONDS=N``
    The one deadline of a question, in place of 120 seconds.

Run by the walk-throughs in this directory (``journey_demo.js``,
``journey_real.js``, ``journey_home.js`` and ``journey_answers.js``). It is not
a test module and pytest does not collect it.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

from wdva.cli import main as run_wdva
from wdva.gate import hostwrite, readers, reading
from wdva.gate.app import answering, service

HERE = os.path.dirname(os.path.abspath(__file__))
STAND_IN = os.path.join(os.path.dirname(HERE), "reader_stand_in.py")
"""The program that plays the model: it answers from a table and loads nothing."""
NAMES_NO_MODEL = ("demo", "no_engine", "engine_withdrawn", "engine_not_measured", "no_fit")
"""The states in which the real app has chosen no model."""


def play_the_model(table: str) -> None:
    """Have the app start the stand-in with ``table`` wherever it would start the model."""
    # The words before the file are those of the real command (``reading.child_argv``).
    reading.child_argv = lambda: [sys.executable, "-I", "-X", "utf8", STAND_IN, table]


def make_up_facts(file: str) -> None:
    """Have the app read what holds for answers on this computer from the JSON in ``file``."""

    def facts(*, demo: bool) -> answering.Facts:
        told = {} if demo else json.loads(Path(file).read_text(encoding="utf-8"))
        state = "demo" if demo else str(told.get("state", answering.READY))
        memory = 0 if demo else int(told.get("memory_bytes", 16 * 1024**3))
        if state in NAMES_NO_MODEL:
            return answering.Facts(state, None, None, None, None, None, None, True, memory)
        listed = readers.load()
        row = readers.row_by_id(str(told.get("row", listed.rows[0].id)), readers=listed)
        found = answering.Facts(
            state=state,
            row=row,
            # The stand-in holds itself against no file of an engine.
            engine={"0.3.38": {}},
            engine_line=None,
            file=Path(str(told.get("file", file))),
            checked=told.get("checked"),
            gpu=told.get("gpu"),
            file_limit=bool(told.get("file_limit", True)),
            memory_bytes=memory,
        )
        polish = told.get("polish_row")
        if polish is None or state != answering.READY:
            return found
        own = readers.row_by_id(str(polish), readers=listed)
        in_polish = dataclasses.replace(
            found,
            row=own,
            checked=told.get("polish_checked"),
            file_limit=bool(told.get("polish_file_limit", True)),
        )
        return dataclasses.replace(found, by_language={"pl": in_polish})

    answering.facts = facts
    # Every look reads the file, so a step that writes it is seen at the page's next question.
    answering.FACTS_SECONDS = 0.0


def can_connect(folder: str) -> int:
    """Say whether the app would write an entry naming this Python and a vault in ``folder``."""
    command = [sys.executable, "-m", "wdva", "gate", "mcp", "--store", folder]
    problem = hostwrite.write_problem("claude-desktop", command)
    if problem is None:
        print("connect: ok")
        return 0
    print(
        f"connect: REFUSED ({problem}): the app writes no entry that names the Python "
        f"{sys.executable} and a vault in {folder}, because one of the two lies in a folder "
        "for temporary files, in a folder everybody may write, or in one of another account. "
        "Use a Python and a checkout in a place of your own (a virtual environment under "
        "the checkout will do)."
    )
    return 3


def main(arguments: list[str]) -> int:
    if arguments[:1] == ["--can-connect"]:
        return can_connect(arguments[1])
    service.OWNER_MODE = timedelta(seconds=float(arguments[0]))
    if os.environ.get("GATE_READER_TABLE"):
        play_the_model(os.environ["GATE_READER_TABLE"])
    if os.environ.get("GATE_ANSWER_FACTS"):
        make_up_facts(os.environ["GATE_ANSWER_FACTS"])
    if os.environ.get("GATE_ANSWER_SECONDS"):
        answering.ASK_SECONDS = float(os.environ["GATE_ANSWER_SECONDS"])
    given = os.environ.get("GATE_HOME", "")
    made = ""
    if not given:
        os.makedirs(os.path.join(HERE, ".run"), exist_ok=True)
        made = tempfile.mkdtemp(prefix="home-", dir=os.path.join(HERE, ".run"))
    home = given or made
    os.environ["HOME"] = home
    os.environ["XDG_CONFIG_HOME"] = os.path.join(home, ".config")
    os.environ.pop("GROK_HOME", None)
    os.environ.pop("CODEX_HOME", None)
    moved = os.environ.get("GATE_CODEX_HOME", "")
    if moved:
        os.environ["CODEX_HOME"] = moved
    try:
        return run_wdva(arguments[1:])
    finally:
        if made:
            shutil.rmtree(made, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
