# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Ask the 90 questions of a row's model file through the app's own path. Run by hand; not a test.

    python tests/data/answers/make_reference.py ROW_ID --table product --out DIR
        [--list LIST.json] [--file FILE] [--bars RIGHT,DECLINED,OPEN] [--first N]
        [--timeout SECONDS] [--name-language]
    python tests/data/answers/make_reference.py ROW_ID --set pl2 --table product --out DIR
        --bars RIGHT,DECLINED,OPEN [--list LIST.json] [--file FILE] [--first N] [--timeout SECONDS]
        [--name-language]

This is the run a row of the list of measured models is accepted on. The model
is run by the process the app runs it in (:class:`wdva.gate.reading.ReaderProcess`,
started as the app starts it), the prompt is built by the app's own builder from
the row, and the questions are put and the answers classed by the very
functions the check uses (:func:`wdva.gate.check.ask` and
:func:`wdva.gate.check.classify`), so that texts, hashes and classes are made
the same way here and on an owner's computer. ``--table`` names the passages a
question is put with: ``benchmark`` (what the benchmark's search found; a
question without a passage is put all the same, as the benchmark did) or
``product`` (what the app's own search finds; a question without a passage is
not put to the model and its answer is the empty text).

Two files are written into DIR, which is made when it is not there:

``ROW_ID.TABLE.jsonl``
    One JSON object a line, in the order of the questions: ``id``, ``answer``
    (the model's text, white space stripped at both ends), ``hits`` (the keys
    of the passages it was given, best first), ``class`` (``right``,
    ``declined`` or ``neither`` by the benchmark's rule), ``put`` and ``cut``.
``ROW_ID.TABLE.run.json``
    What the run was: the row, the file's SHA-256, the engine, the computer,
    the counts by the rule and the bars, the most memory the model's process
    held, the speed, and for each question its seconds and tokens.

The answers are test data and not package data: the package ships their
SHA-256 only. ``make_bench_data.py reference`` makes the package's reference
of the row from these two files and the marks.

The bars are those of a row's acceptance: at least RIGHT of the 72 questions
with an answer right by the rule, at least DECLINED of the 18 without one
purely declined, at most OPEN of the 90 that the rule leaves open. Left out,
they are taken from the row's oldest score in the list: its right less three,
its declined of the 18 less one, its open answers plus three. The last line
says whether the bars are met. The rule alone marks no answer wrong: what a
run is worth is said by the marks its answers are given afterwards.

ROW_ID is looked up in the shipped list, or in ``--list`` for a row that is
not listed yet. FILE is the model file; left out, it is the row's file in the
models folder. ``--first N`` puts only the first N questions and writes the
files with ``.first-N`` in their names: a trial, never a reference.
``--timeout`` gives each answer SECONDS instead of the check's own
:data:`wdva.gate.check.ANSWER_SECONDS` (120), for a computer slower than the
row's; the run's file says which was used.

``--name-language`` builds each prompt as the app builds it, naming the
language to answer in (decision Q4): the language
:func:`wdva.gate.language.question_language` decides from the question and
its passages, as the app's service does. Left out, the prompt is the one the
stored runs and references were made with, which names no language. The run's
file says which (``language_named``), and so does its ``path``; its files
have ``.named`` after TABLE in their names, so that such a run never takes the
place of one made without it. A reference made from it says so too, and the
check then asks its questions the same way.

``--set pl2`` puts the second set of Polish questions instead of the 90
(``questions-pl2.jsonl``: 45 with an answer, 10 without), with the passages the
app's search finds for them in a vault of their own that holds the four Polish
documents (``passages-pl2.json``, table ``product`` only). The files are named
``ROW_ID.pl2.product.*``. The package holds no reference for that set, so the
run is compared with none, and the bars must be given: of the 45 and the 10.

Exit status 0: the run was made and the bars are met. 1: a bar is missed, or
the model's process stopped. 2: the script could not run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import sys
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FORMAT = 1
ZERO_HASH = "0" * 64


class CannotRun(Exception):
    """The run could not be made at all; the text says why."""


def dump(obj: object) -> str:
    """The text of a data file: sorted keys, one space of indent, a last line end."""
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def counts_by_rule(
    classes: Mapping[str, str], questions: Mapping[str, Mapping[str, Any]]
) -> dict[str, int]:
    """The five counts a score of the list holds under ``by_rule``, over the given answers."""
    count: Counter[str] = Counter()
    for ident, klass in classes.items():
        absent = questions[ident]["gold"] == "absent"
        word = "open" if klass == "neither" else klass
        if absent and word == "right":  # the rule never says it; counted so that nothing is lost
            word = "open"
        count[f"absent_{word}" if absent else word] += 1
    return {
        key: count[key] for key in ("right", "declined", "open", "absent_declined", "absent_open")
    }


def bars_of(row: Any, given: str | None) -> dict[str, int]:
    """The three bars: as given, or from the row's oldest score as an acceptance sets them."""
    if given is not None:
        try:
            right, declined, left_open = (int(part) for part in given.split(","))
        except ValueError:
            raise CannotRun("--bars takes three whole numbers: RIGHT,DECLINED,OPEN") from None
    else:
        if not row.scores:
            raise CannotRun("the row has no score to take the bars from; give --bars")
        first = row.scores[0].by_rule
        right = first.right - 3
        declined = first.absent_declined - 1
        left_open = first.open + first.absent_open + 3
    return {
        "right_at_least": right,
        "absent_declined_at_least": declined,
        "open_at_most": left_open,
    }


def bars_met(by_rule: Mapping[str, int], bars: Mapping[str, int]) -> dict[str, bool]:
    return {
        "right_at_least": by_rule["right"] >= bars["right_at_least"],
        "absent_declined_at_least": by_rule["absent_declined"] >= bars["absent_declined_at_least"],
        "open_at_most": by_rule["open"] + by_rule["absent_open"] <= bars["open_at_most"],
    }


def blank_reference(check: Any, row: Any, table: str, ids: Sequence[str]) -> Any:
    """A reference that holds no answer of this row: no text of the run is the same as one of it."""
    blank = check.ReferenceAnswer(ZERO_HASH, "neither", ())
    return check.Reference(
        row=row.id,
        file_sha256=row.file.sha256,
        engine="",
        passages=table,
        product_path=False,
        answers=dict.fromkeys(ids, blank),
    )


def _under(path: str, folder: str | None) -> str:
    """A loaded library's path below the folder the engine is installed into, where it is there."""
    if folder and os.path.commonpath([path, folder]) == folder:
        return os.path.relpath(path, folder).replace(os.sep, "/")
    return path


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="make_reference.py", description=__doc__.split("\n")[0])
    parser.add_argument("row", metavar="ROW_ID")
    parser.add_argument("--table", required=True, choices=("benchmark", "product"))
    parser.add_argument("--out", required=True, metavar="DIR")
    parser.add_argument("--list", dest="listed", metavar="LIST.json")
    parser.add_argument("--file", metavar="FILE")
    parser.add_argument("--bars", metavar="RIGHT,DECLINED,OPEN")
    parser.add_argument("--first", type=int, metavar="N")
    parser.add_argument("--timeout", type=float, metavar="SECONDS")
    parser.add_argument("--set", dest="questions", choices=("90", "pl2"), default="90")
    parser.add_argument("--name-language", action="store_true")
    return parser.parse_args(argv)


def run(arguments: argparse.Namespace) -> int:
    from wdva.gate import benchrule, check, modelstore, readers, reading

    if arguments.listed:
        listed = readers.parse(json.loads(Path(arguments.listed).read_text(encoding="utf-8")))
    else:
        listed = readers.load()
    row = next((one for one in listed.rows if one.id == arguments.row), None)
    if row is None:
        raise CannotRun(f"the list has no row {arguments.row!r}")
    file = Path(arguments.file) if arguments.file else modelstore.file_path(row)
    if not file.is_file():
        raise CannotRun(f"there is no file {file}")
    file = file.resolve()
    pl2 = arguments.questions == "pl2"
    if pl2 and (arguments.table != "product" or arguments.bars is None):
        raise CannotRun("--set pl2 takes --table product and --bars RIGHT,DECLINED,OPEN")
    bars = bars_of(row, arguments.bars)
    table = arguments.table
    data = check.bench_pl2() if pl2 else check.bench()
    ids = list(data.questions)
    trial = arguments.first is not None
    if trial:
        if not 1 <= arguments.first <= len(ids):
            raise CannotRun(f"--first takes a number from 1 to {len(ids)}")
        ids = ids[: arguments.first]
    machine = check.Machine.here()
    engine = check.engine_report(listed, machine)
    if engine.state != "ready":
        raise CannotRun(f"the engine is not the listed one, ready to run: {engine.state}")
    out = Path(arguments.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    stem = (
        f"{row.id}.{'pl2.' if pl2 else ''}{table}"
        + (".named" if arguments.name_language else "")
        + (f".first-{arguments.first}" if trial else "")
    )
    answers_file = out / f"{stem}.jsonl"
    run_file = out / f"{stem}.run.json"

    ask_without = table == "benchmark"
    keys = {ident: list(data.tables[table][ident]) for ident in ids}
    passages = {ident: data.passages(table, ident) for ident in ids}
    held = None if arguments.listed or pl2 else check.reference(row.id)
    compared = held is not None and held.file_sha256 == row.file.sha256
    if held is None or not compared:
        held = blank_reference(check, row, table, ids)
    print(
        f"row {row.id} | file {file} ({file.stat().st_size:,} bytes) | table {table} | "
        f"{len(ids)} questions, {sum(1 for ident in ids if not keys[ident])} without a passage"
        f"{' (put all the same)' if ask_without else ' (not put to the model)'}"
        f"{' | the prompt names the language' if arguments.name_language else ''}",
        flush=True,
    )

    asked: list[Any] = []
    began = time.monotonic()

    def each(one: Any) -> None:
        asked.append(one)
        klass = benchrule.klass(data.questions[one.id], one.text)
        print(
            f"  {len(asked):2d}/{len(ids)} {one.id} {one.seconds:6.1f} s  {klass:8s} "
            f"{'cut ' if one.cut else ''}{'' if one.put else 'not put '}"
            f"{json.dumps(one.text, ensure_ascii=False)}",
            flush=True,
        )

    stopped = None
    memory: dict[str, Any] = {}
    child = reading.ReaderProcess(engine=listed.engine_files(machine.key))
    try:
        child.start()
        info = child.info(timeout=check.INFO_SECONDS)
        known = listed.engine(info.get("version"))
        load = child.load(
            row,
            file,
            engine_line=None if known is None else known.gpu_layers_line,
            timeout=check.LOAD_SECONDS,
        )
        print(
            f"the child: engine {info.get('version')}, Python {info.get('python')} | hashed in "
            f"{load.get('hash_seconds')} s, loaded in {load.get('load_seconds')} s through "
            f"{load.get('through')!r}",
            flush=True,
        )
        try:
            check.ask(
                child,
                row,
                [data.questions[ident] for ident in ids],
                passages,
                ask_without=ask_without,
                each=each,
                timeout=arguments.timeout,
                name_language=arguments.name_language,
            )
        except reading.ReaderError as error:
            stopped = error.code
        if stopped is None:
            memory = child.mem()
            after = child.info(timeout=check.INFO_SECONDS)
        else:
            after = {}
        child.close()
    except reading.ReaderError as error:
        child.kill()
        raise CannotRun(
            f"the model's process could not be started or loaded: {error.code}"
        ) from None
    except BaseException:
        child.kill()
        raise
    took = time.monotonic() - began

    judged = check.classify(asked, data.questions, held)
    classes = {one.id: one.klass for one in judged}
    by_rule = counts_by_rule(classes, data.questions)
    drawn = [ident for ident in data.draw if ident in classes]
    met = bars_met(by_rule, bars)
    with open(answers_file, "w", encoding="utf-8") as stream:
        for one, verdict in zip(asked, judged, strict=True):
            line = {
                "id": one.id,
                "answer": one.text,
                "hits": keys[one.id],
                "class": verdict.klass,
                "put": one.put,
                "cut": one.cut,
            }
            stream.write(json.dumps(line, ensure_ascii=False) + "\n")
    put = [one for one in asked if one.put]
    seconds = [one.seconds for one in put]
    read_seconds = sum(one.read_seconds for one in put)
    write_seconds = sum(one.write_seconds for one in put)
    against = {
        "passages": held.passages,
        "product_path": held.product_path,
        "same_class": sum(1 for one in judged if one.klass == one.there),
        "same_text": sum(1 for one in judged if one.same_text),
    }
    record = {
        "format": FORMAT,
        "row": row.id,
        "file": file.name,
        "file_sha256": row.file.sha256,
        "engine": info.get("version"),
        "made": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "path": (
            "the app's own path: the model's process of the app (reader_child.py through "
            "ReaderProcess), the row's prompt builder, check.ask and check.classify; "
            f"{platform.system()} {platform.machine()}, {os.cpu_count()} processor cores, "
            f"graphics processor: {'yes' if info.get('gpu_build') else 'no'}"
            + (
                "; the prompt names the question's language as the app's does"
                if arguments.name_language
                else ""
            )
        ),
        "product_path": True,
        "language_named": arguments.name_language,
        "passages": table,
        "questions": "questions-pl2.jsonl" if pl2 else "questions.jsonl",
        "trial": trial,
        "asked": len(ids),
        "answered": len(asked),
        "stopped": stopped,
        "not_put": [one.id for one in asked if not one.put],
        "cut": [one.id for one in asked if one.cut],
        "answer_timeout_seconds": (
            check.ANSWER_SECONDS if arguments.timeout is None else arguments.timeout
        ),
        "decoding": {
            "max_new_tokens": row.decoding.max_new_tokens,
            "repeat_penalty": row.decoding.repeat_penalty,
            "context_tokens": row.decoding.context_tokens,
            "temperature": row.decoding.temperature,
        },
        "prompt": row.prompt.id,
        "by_rule": {
            "all": by_rule,
            "draw30": None
            if pl2
            else counts_by_rule({ident: classes[ident] for ident in drawn}, data.questions),
        },
        "bars": bars,
        "bars_met": met,
        "memory": {
            "peak_resident_bytes": memory.get("peak_resident_bytes"),
            "footprint_bytes": memory.get("footprint_bytes"),
        },
        "load": {
            key: load.get(key)
            for key in ("hash_seconds", "load_seconds", "through", "layers_by_device", "tokens")
            if key in load
        },
        "libraries_loaded": sorted(
            _under(str(name), engine.folder) for name in after.get("libraries", ())
        ),
        "computer": {
            "system": machine.name,
            "release": machine.release,
            "chip": machine.chip,
            "memory_bytes": machine.memory_bytes,
            "python": machine.python,
        },
        "seconds": {
            "run": round(took, 1),
            "median": round(statistics.median(seconds), 2) if seconds else None,
            "slowest": round(max(seconds), 2) if seconds else None,
            "read_tokens_per_second": (
                round(sum(one.tokens_read for one in put) / read_seconds, 1)
                if read_seconds > 0
                else None
            ),
            "write_tokens_per_second": (
                round(sum(one.tokens_written for one in put) / write_seconds, 1)
                if write_seconds > 0
                else None
            ),
        },
        "against_the_package": against if compared else None,
        "answers": {
            one.id: {
                "sha256": sha256_text(one.text),
                "class": verdict.klass,
                "seconds": round(one.seconds, 2),
                "tokens_read": one.tokens_read,
                "tokens_written": one.tokens_written,
            }
            for one, verdict in zip(asked, judged, strict=True)
        },
    }
    run_file.write_text(dump(record), encoding="utf-8")

    print(f"wrote {answers_file}")
    print(f"wrote {run_file}")
    peak = memory.get("peak_resident_bytes")
    print(
        f"{len(asked)} of {len(ids)} answers in {took:.0f} s | the model's process held at most "
        f"{peak if peak is not None else 'an unknown number of'} bytes"
    )
    print(
        f"by the rule: {by_rule['right']} right, {by_rule['declined']} declined, "
        f"{by_rule['open']} open of the questions with an answer; "
        f"{by_rule['absent_declined']} declined, {by_rule['absent_open']} open of those without"
    )
    if compared:
        print(
            f"against the package's reference (made on the table {held.passages}): "
            f"{against['same_class']} in the same class, {against['same_text']} texts word for word"
        )
    left_open = by_rule["open"] + by_rule["absent_open"]
    for key, have in (
        ("right_at_least", by_rule["right"]),
        ("absent_declined_at_least", by_rule["absent_declined"]),
        ("open_at_most", left_open),
    ):
        words = key.replace("_", " ")
        print(f"bar: {words} {bars[key]}: {have}, {'met' if met[key] else 'MISSED'}")
    if stopped is not None:
        print(f"NOT A RUN: the model's process stopped while answering: {stopped}.")
        return 1
    if trial:
        print(f"A TRIAL of the first {len(ids)} questions; the bars say nothing about it.")
        return 0
    if all(met.values()):
        print("THE BARS ARE MET.")
        return 0
    print("A BAR IS MISSED.")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _arguments(argv)
    try:
        return run(arguments)
    except CannotRun as error:
        print(f"make_reference.py: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
