# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Make the package's data of the check again: the product's passages, and a row's reference.

Run by hand in the root of the repository, with the package importable; not a test.

    python tests/data/answers/make_bench_data.py passages --store DIR [--write]

The package holds, for each of the 90 questions about the six invented
documents, the passages a reader is given: once as the benchmark's search
found them and once as the app's own search finds them
(``src/wdva/gate/data/bench/passages.json``, the tables ``benchmark`` and
``product``). ``passages`` makes the second table again, and does it through
the app's own code and nothing else: a new vault is made in DIR with the
policy every new vault has, the six documents are added to one group through
the gate, and every question is put to :meth:`wdva.gate.core.Gate.owner_passages`
as the box on Home puts the owner's question. The text of every passage the
gate returns is held against the passage texts the package has: the gate shows
a passage without the white space at its end, and the prompt builder strips
every passage it is given, so a reader is given the same characters from
either. Without ``--write`` the table is only compared with the shipped one.

DIR must not exist. It is a real vault of the app for as long as the command
runs and is removed at its end; it holds the six invented documents and
nothing else. Do not put it into a folder for temporary files.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
BENCH = ROOT / "src" / "wdva" / "gate" / "data" / "bench"
PASSAGES = BENCH / "passages.json"

GROUP = "documents"
"""The one group the six documents are added to: the name the app gives a vault's first group."""
PASSPHRASE = "six invented documents and nothing of anybody"
LIMIT = 3
"""How many passages a reader is given for a question."""

PRODUCT_SEARCH = (
    "whole words, 3 passages, no limit per document (decision D6): what "
    "wdva.gate.core.Gate.owner_passages(question, limit=3) returns in a new vault that holds "
    "the six documents in one group, titles not searched, nothing listed "
    "(tests/data/answers/make_bench_data.py passages)"
)


def dump(obj: object) -> str:
    """The text of a data file: sorted keys, one space of indent, a last line end."""
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def questions() -> list[dict[str, Any]]:
    """The 90 questions of the package, in the order of the file."""
    lines = (BENCH / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def product_table(
    store_dir: Path, texts: Mapping[str, str], asked: Sequence[Mapping[str, Any]]
) -> dict[str, list[str]]:
    """Each question's passages as the gate itself returns them in a new vault, best first.

    A passage is named ``<document>.<number>``, as the keys of ``texts`` are.
    Raises :class:`ValueError` when the gate shows a passage with another text
    than ``texts`` holds for it (white space at the two ends apart, which the
    prompt builder takes away), or cuts a document into another number of
    passages: the table would then name texts the package does not have.
    """
    from wdva.gate import store as gate_store
    from wdva.gate.core import Gate

    table: dict[str, list[str]] = {}
    # The default policy of a new vault reaches nothing and lists nothing; the group the
    # first document makes is not marked for hosted clients and its titles are not searched.
    store = gate_store.init_store(store_dir, passphrase=PASSPHRASE, scrypt_n=2**14)
    try:
        gate = Gate(store)
        try:
            for path in sorted((BENCH / "corpus").glob("*.txt")):
                info = gate.add_document(
                    collection=GROUP, title=path.stem, text=path.read_text(encoding="utf-8")
                )
                held = sum(1 for key in texts if key.rsplit(".", 1)[0] == path.stem)
                if info.passages != held:
                    raise ValueError(
                        f"{path.name} is cut into {info.passages} passages, the package has {held}"
                    )
            policy = gate.policy().to_json()
            if policy["redact_literals"] or policy["collections"][GROUP]["show_titles"]:
                raise ValueError("a new vault lists a string or searches its titles")
            for question in asked:
                found, _reason, _rarity = gate.owner_passages(question["question"], limit=LIMIT)
                keys = []
                for passage in found:
                    key = f"{passage.title}.{passage.passage}"
                    if texts.get(key, "").strip() != passage.body.strip():
                        raise ValueError(f"the gate shows another text for the passage {key}")
                    keys.append(key)
                table[question["id"]] = keys
        finally:
            gate.close()
    finally:
        store.close()
    return table


def expected_in(
    table: Mapping[str, Sequence[str]], texts: Mapping[str, str], asked: Sequence[Mapping[str, Any]]
) -> int:
    """For how many questions with an answer the passages hold every expected string."""
    from wdva.gate import benchrule

    return sum(
        1
        for question in asked
        if question["gold"] != "absent"
        and all(
            benchrule.groups_matched(
                question["gold"], "\n".join(texts[key] for key in table[question["id"]])
            )
        )
    )


def passages_command(arguments: argparse.Namespace) -> int:
    store_dir = Path(arguments.store).resolve()
    if store_dir.exists():
        print(f"{store_dir} is there already; name a folder that does not exist", file=sys.stderr)
        return 2
    held = json.loads(PASSAGES.read_text(encoding="utf-8"))
    asked = questions()
    try:
        table = product_table(store_dir, held["texts"], asked)
    finally:
        shutil.rmtree(store_dir, ignore_errors=True)
    ids = [question["id"] for question in asked]
    with_answer = sum(1 for question in asked if question["gold"] != "absent")
    changed = [ident for ident in ids if table[ident] != held["product"][ident]]
    other = [ident for ident in ids if table[ident] != held["benchmark"][ident]]
    fewer = [ident for ident in ids if len(table[ident]) < LIMIT]
    print(f"questions: {len(ids)}; passage texts in the package: {len(held['texts'])}")
    print(
        f"the gate's passages differ from the shipped table product for {len(changed)}: {changed}"
    )
    print(f"the gate's passages differ from the table benchmark for {len(other)}: {other}")
    print(f"questions with fewer than {LIMIT} passages: {len(fewer)}: {fewer}")
    for name, rows in (("benchmark", held["benchmark"]), ("product", table)):
        print(
            f"every expected string is in the passages of the table {name} for "
            f"{expected_in(rows, held['texts'], asked)} of {with_answer} questions with an answer"
        )
    if arguments.write:
        held["product"] = table
        held["searches"]["product"] = PRODUCT_SEARCH
        PASSAGES.write_text(dump(held), encoding="utf-8")
        print(f"wrote {PASSAGES}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="make_bench_data.py", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    passages = commands.add_parser("passages", help="make the table product of passages.json again")
    passages.add_argument("--store", required=True, help="a folder that does not exist yet")
    passages.add_argument("--write", action="store_true", help="write the table into the package")
    passages.set_defaults(run=passages_command)
    arguments = parser.parse_args(argv)
    return int(arguments.run(arguments))


if __name__ == "__main__":
    sys.exit(main())
