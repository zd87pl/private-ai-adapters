"""Prove a row of the list of measured models on its model file. Run by hand; not a test.

    python tests/answers_prove_row.py ROW_ID [FILE] [--list LIST.json]
        [--reference-python PYTHON] [--prompts FILE] [--answers FILE]
        [--vocab-only] [--json OUT]

A row says how a prompt is laid out for one model file: which tokens are
markers, in which order they stand around the texts, where an answer ends. The
app never reads the template that the file carries; this script is where the
row is held against that template, before the row is listed and again before a
release. Three things are shown, through the real child process and the row's
own prompt builder:

1. For the benchmark's 90 prompts, the token ids the child makes from the
   row's layout are the ids the file's own template gives when the same texts
   are rendered with it and tokenised by the engine with special tokens read.
   The engine's start token stands once: where the file asks for one and the
   template has written it already, it is not put a second time. The template
   is given the texts as the benchmark gave them to every model; where a row's
   form of the user text is a trimmed one, because its template trims a turn,
   the proof shows that the row and the template leave the same text.
2. No marker text planted in a text piece gives a marker's token: alone, between
   words, inside a word, twice in a row, and all of the row's markers in a row.
3. Every stored answer of the measured run comes back unchanged from the
   engine's tokenizer followed by the engine's own decoding.

The template is rendered in a throw-away process that is not the child: this
file again, started with ``--template-side`` under ``--reference-python`` (this
Python when left out). That Python needs the engine's binding and Jinja; it
needs nothing of this package.

ROW_ID is looked up in the shipped list, or in ``--list`` for a row that is not
listed yet. FILE is the model file; left out, it is the row's file in the
models folder. The 90 questions and their passages are the package's own
(``gate/data/bench/``, the table of the benchmark's search), and the texts
built from them are held against the hashes of the texts the measurement gave
a model (``tests/data/engine/prompts-<the row's prompt id>.sha256.json``, where
there is such a file). ``--prompts`` names another set instead: a JSON list of
objects with ``id``, ``question`` and ``passages``, and ``system`` and ``user``
where the texts are to be compared. ``--answers`` holds the stored answers,
one JSON object a line with ``id`` and ``answer``
(``tests/data/answers/ROW_ID.jsonl``). With ``--vocab-only`` the child loads no
weights, which is enough for the three proofs and says nothing about memory.

The last line says PROVED or NOT PROVED. Exit status 0: all three hold. 1: one
does not, or could not be tried. 2: the script could not run.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

TESTS = Path(__file__).resolve().parent
GIVEN = TESTS / "data" / "engine"
ANSWERS = TESTS / "data" / "answers"
TEMPLATE_SIDE = "--template-side"
TEMPLATE_KEY = b"tokenizer.chat_template"
TRIMMED = "-trimmed"
REFERENCE_SECONDS = 600


class CannotRun(Exception):
    """The proofs could not be tried at all; the text says why."""


# ---------------------------------------------------------------------------
# The reference: the file's own template, in a process of its own
# ---------------------------------------------------------------------------


def _bare_binding() -> Any:
    """The binding's C declarations without the rest of the binding."""
    import importlib
    import importlib.util
    import types

    spec = importlib.util.find_spec("llama_cpp")
    if spec is None or not spec.submodule_search_locations:
        raise SystemExit("the reference Python has no engine binding")
    package = types.ModuleType("llama_cpp")
    package.__path__ = list(spec.submodule_search_locations)
    sys.modules["llama_cpp"] = package
    return importlib.import_module("llama_cpp.llama_cpp")


def _refuse(message: str) -> None:
    raise ValueError(message)


def template_side() -> int:
    """Read ``{"file", "prompts"}`` from standard input; write the template's ids."""
    import ctypes

    import jinja2
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    C = _bare_binding()
    quiet = C.llama_log_callback(lambda *_: None)
    C.llama_log_set(quiet, None)
    C.llama_backend_init()
    settings = C.llama_model_default_params()
    settings.vocab_only = True
    model = C.llama_model_load_from_file(request["file"].encode("utf-8"), settings)
    if not model:
        raise SystemExit("the engine could not read the file's vocabulary")
    vocab = C.llama_model_get_vocab(model)

    room = 1 << 20
    held = ctypes.create_string_buffer(room)
    if C.llama_model_meta_val_str(model, TEMPLATE_KEY, held, room) < 0:
        raise SystemExit("the file carries no chat template")
    template = held.value.decode("utf-8")

    def name(token: int) -> str:
        return (C.llama_vocab_get_text(vocab, token) or b"").decode("utf-8") if token >= 0 else ""

    start, end = name(C.llama_vocab_bos(vocab)), name(C.llama_vocab_eos(vocab))
    adds_start = bool(C.llama_vocab_get_add_bos(vocab))
    written = 0

    def ids_of(text: str) -> list[int]:
        nonlocal written
        data = text.encode("utf-8")
        size = len(data) + 16
        ids = (C.llama_token * size)()
        # As the engine's own chat path: special tokens are read where their
        # text stands, and the start token is the engine's to add if the file
        # asks for one. A template that writes the start token itself would
        # get it twice that way; the engine's chat path takes the written one
        # off before it adds its own, and the binding's does not add one to a
        # rendered template. Either way it stands once, and so it does here.
        by_template = bool(start) and text.startswith(start)
        written += by_template
        count = C.llama_tokenize(vocab, data, len(data), ids, size, not by_template, True)
        if count < 0:
            raise SystemExit("the engine could not tokenise a rendered prompt")
        return list(ids[:count])

    compiled = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True).from_string(
        template
    )
    rows = []
    for prompt in request["prompts"]:
        text = compiled.render(
            messages=prompt["messages"],
            add_generation_prompt=True,
            bos_token=start,
            eos_token=end,
            raise_exception=_refuse,
        )
        rows.append({"id": prompt["id"], "text": text, "ids": ids_of(text)})
    reply = {
        "python": sys.version.split()[0],
        "jinja": jinja2.__version__,
        "template_characters": len(template),
        "template_sha256": hashlib.sha256(template.encode("utf-8")).hexdigest(),
        "start_token": start,
        "end_token": end,
        "adds_start_token": adds_start,
        "start_token_written_by_template": written,
        "rows": rows,
    }
    sys.stdout.write(json.dumps(reply, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# The three proofs
# ---------------------------------------------------------------------------


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="answers_prove_row.py",
        description="Prove a row of the list of measured models on its model file.",
    )
    parser.add_argument("row", metavar="ROW_ID")
    parser.add_argument("file", metavar="FILE", nargs="?")
    parser.add_argument("--list", metavar="LIST.json", dest="listed")
    parser.add_argument("--reference-python", metavar="PYTHON", default=sys.executable)
    parser.add_argument("--prompts", metavar="FILE")
    parser.add_argument("--answers", metavar="FILE")
    parser.add_argument("--vocab-only", action="store_true")
    parser.add_argument("--json", metavar="OUT", dest="out")
    return parser.parse_args(argv)


def _messages(row: Any, pieces: list[list[str]]) -> list[dict[str, str]]:
    """The texts of a prompt's slots as the turns a template is given, in the layout's order."""
    return [
        {"role": value, "content": piece[1]}
        for (kind, value), piece in zip(row.prompt.layout, pieces, strict=True)
        if kind == "slot"
    ]


def _as_the_benchmark(row: Any) -> Any:
    """``row`` with the user text in the form the benchmark gave every model.

    A row for a model whose template takes the white space off a turn's text
    names the trimmed form, so that the app hands the model what the template
    would. The template itself is given the text before that.
    """
    form = row.prompt.user_form
    if not form.endswith(TRIMMED):
        return row
    return dataclasses.replace(
        row, prompt=dataclasses.replace(row.prompt, user_form=form[: -len(TRIMMED)])
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _questions(prompts: str | None, prompt_id: str) -> list[dict[str, Any]]:
    """The questions with their passages, each with what its texts are held against.

    From the package's own data unless ``prompts`` names a file. An entry has
    ``id``, ``question`` and ``passages``, and ``given``: for the slots
    ``system`` and ``user``, the SHA-256 of the text the measurement gave a
    model, where that is on file.
    """
    if prompts is not None:
        entries: list[dict[str, Any]] = json.loads(Path(prompts).read_text(encoding="utf-8"))
        for entry in entries:
            entry["given"] = {
                role: _sha256(entry[role]) for role in ("system", "user") if role in entry
            }
        return entries
    from wdva.gate import check

    data = check.bench()
    hashes = GIVEN / f"prompts-{prompt_id}.sha256.json"
    stored = json.loads(hashes.read_text(encoding="utf-8")) if hashes.is_file() else None
    return [
        {
            "id": ident,
            "question": question["question"],
            "passages": list(data.passages("benchmark", ident)),
            "given": {}
            if stored is None
            else {"system": stored["system"], "user": stored["user"][ident]},
        }
        for ident, question in data.questions.items()
    ]


def _ask_reference(python: str, file: Path, prompts: list[dict[str, Any]]) -> dict[str, Any]:
    from wdva.gate import reading

    done = subprocess.run(
        [python, "-I", "-X", "utf8", str(Path(__file__).resolve()), TEMPLATE_SIDE],
        input=json.dumps({"file": str(file), "prompts": prompts}).encode("utf-8"),
        capture_output=True,
        env=reading.child_environment(),
        timeout=REFERENCE_SECONDS,
        check=False,
    )
    if done.returncode != 0:
        last = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:]
        raise CannotRun(f"the reference process failed: {' '.join(last) or done.returncode}")
    reply: dict[str, Any] = json.loads(done.stdout.decode("utf-8"))
    return reply


def _first_difference(ours: list[int], theirs: list[int]) -> int:
    for place, (one, other) in enumerate(zip(ours, theirs, strict=False)):
        if one != other:
            return place
    return min(len(ours), len(theirs))


def prove(arguments: argparse.Namespace) -> tuple[bool, dict[str, Any]]:
    """Run the three proofs, print what was seen, and return the verdict with every detail."""
    from wdva.gate import answer, modelstore, readers, reading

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
    questions = _questions(arguments.prompts, row.prompt.id)
    stored = Path(arguments.answers) if arguments.answers else ANSWERS / f"{row.id}.jsonl"
    print(f"row {row.id} | file {file} ({file.stat().st_size:,} bytes)")

    built = []
    as_benchmark = 0
    trimmed = []
    plain = _as_the_benchmark(row)
    for question in questions:
        pieces = answer.build_prompt(
            row, question["question"], question["passages"], no_passage_ok=True
        )
        # What the template is given: the texts as the benchmark gave them.
        messages = _messages(
            plain,
            answer.build_prompt(
                plain, question["question"], question["passages"], no_passage_ok=True
            ),
        )
        texts = {turn["role"]: _sha256(turn["content"]) for turn in messages}
        given = question["given"]
        as_benchmark += bool(given) and all(texts.get(role) == given[role] for role in given)
        if messages != _messages(row, pieces):
            trimmed.append(question["id"])
        built.append({"id": question["id"], "pieces": pieces, "messages": messages})
    without = {question["id"] for question in questions if not question["passages"]}
    held = sum(bool(question["given"]) for question in questions)
    print(
        f"prompts: {len(built)} built from the row ({len(without)} without a passage); "
        f"the texts the template is given are the stored ones for {as_benchmark} of the "
        f"{held} that are on file; the row's form of the user text "
        f"({row.prompt.user_form}) gives another text than that in {len(trimmed)}"
    )

    started = time.perf_counter()
    reference = _ask_reference(
        arguments.reference_python,
        file,
        [{"id": one["id"], "messages": one["messages"]} for one in built],
    )
    print(
        f"the reference: Python {reference['python']} with Jinja {reference['jinja']} in "
        f"{time.perf_counter() - started:.1f} s | the file's template has "
        f"{reference['template_characters']} characters (SHA-256 {reference['template_sha256']}) "
        f"| the engine adds a start token by itself: "
        f"{'yes' if reference['adds_start_token'] else 'no'}; the template wrote one itself in "
        f"{reference['start_token_written_by_template']} of {len(built)} prompts"
    )
    theirs = {one["id"]: one["ids"] for one in reference["rows"]}

    marker_ids = {token for token, _ in row.tokens.markers}
    report: dict[str, Any] = {
        "row": row.id,
        "file": str(file),
        "texts": {
            "on_file": held,
            "as_stored": as_benchmark,
            "user_form": row.prompt.user_form,
            "other_text_by_the_rows_form": trimmed,
        },
        "reference": {key: value for key, value in reference.items() if key != "rows"},
    }
    with reading.ReaderProcess(engine=listed.engine_files(readers.platform_key())) as reader:
        info = reader.info()
        version = listed.engine(info["version"])
        try:
            loaded = reader.load(
                row,
                file,
                engine_line=None if version is None else version.gpu_layers_line,
                vocab_only=arguments.vocab_only,
            )
        except reading.ReaderRefused as refused:
            # "bad_file": other bytes than the row's, or a token that is not
            # plain text and that the row does not name, or a name the file lacks.
            report["refused"] = refused.code
            report["proved"] = False
            print(f"NOT PROVED: the child refused to load the file for this row: {refused.code}.")
            return False, report
        report["info"] = info
        report["load"] = loaded
        print(
            f"the child: engine {info['version']}, Python {info['python']}, "
            f"{' '.join(info['platform'])} | hashed in {loaded['hash_seconds']:.2f} s, loaded in "
            f"{loaded['load_seconds']:.2f} s through '{loaded['through']}'"
            f"{' (vocabulary only)' if arguments.vocab_only else ''} | {loaded['tokens']:,} "
            f"tokens, {len(loaded['markers'])} markers, {len(row.tokens.text)} named as text"
        )

        # 1. The ids of the 90 prompts.
        differing = []
        cut = 0
        lengths = []
        for one in built:
            ours = reader.tokens(one["pieces"])
            cut += ours["marker_in_text"]
            lengths.append(len(ours["ids"]))
            if ours["ids"] != theirs[one["id"]]:
                differing.append(
                    {
                        "id": one["id"],
                        "ours": len(ours["ids"]),
                        "theirs": len(theirs[one["id"]]),
                        "first_difference": _first_difference(ours["ids"], theirs[one["id"]]),
                    }
                )
        bad = {one["id"] for one in differing}
        first = not differing and not cut and bool(built)
        report["proof_1"] = {
            "holds": first,
            "prompts": len(built),
            "equal": len(built) - len(differing),
            "without_a_passage": sorted(without),
            "without_a_passage_equal": len(without - bad),
            "cut": cut,
            "differing": differing,
            "tokens": [min(lengths), sorted(lengths)[len(lengths) // 2], max(lengths)],
        }
        print(
            f"proof 1: the ids from the row's layout are the template's for "
            f"{len(built) - len(differing)} of {len(built)} prompts; of the {len(without)} "
            f"without a passage for {len(without - bad)}; a text piece was cut in {cut}; "
            f"tokens a prompt: {min(lengths)} to {max(lengths)}"
        )
        for one in differing:
            print(
                f"  {one['id']}: {one['ours']} ids against {one['theirs']}, "
                f"first difference at {one['first_difference']}"
            )

        # 2. Marker texts planted in a text piece.
        planted = {}
        for form, texts in (
            ("a t b", [f"a {text} b" for _, text in row.tokens.markers]),
            ("t", [text for _, text in row.tokens.markers]),
            ("inside a word", [f"word{text}word" for _, text in row.tokens.markers]),
            ("twice", [text + text for _, text in row.tokens.markers]),
            ("all in a row", ["".join(text for _, text in row.tokens.markers)]),
        ):
            gave, needed_a_cut = [], 0
            for text in texts:
                found = reader.tokens([["text", text]])
                needed_a_cut += found["marker_in_text"]
                if marker_ids & set(found["ids"]):
                    gave.append(text)
            planted[form] = {"tried": len(texts), "gave_a_marker": gave, "cut": needed_a_cut}
        second = not any(one["gave_a_marker"] for one in planted.values())
        report["proof_2"] = {"holds": second, "planted": planted}
        print(
            f"proof 2: of {planted['a t b']['tried']} marker texts planted as 'a <text> b', "
            f"{len(planted['a t b']['gave_a_marker'])} gave a marker's token "
            f"({planted['a t b']['cut']} had to be cut); planted alone: "
            f"{len(planted['t']['gave_a_marker'])} ({planted['t']['cut']} cut); inside a word: "
            f"{len(planted['inside a word']['gave_a_marker'])} "
            f"({planted['inside a word']['cut']} cut); twice in a row: "
            f"{len(planted['twice']['gave_a_marker'])} ({planted['twice']['cut']} cut); "
            f"all in a row: {len(planted['all in a row']['gave_a_marker'])}"
        )
        for form, one in planted.items():
            for text in one["gave_a_marker"]:
                print(f"  as '{form}': {text!r} gave a marker's token")

        # 3. The stored answers through the engine's tokenizer and back.
        third = False
        if stored.is_file():
            answers = [
                json.loads(line)
                for line in stored.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            changed = []
            for one in answers:
                back = reader.tokens([["text", one["answer"]]], back=True)
                if back["text"] != one["answer"] or back["marker_in_text"]:
                    changed.append({"id": one["id"], "stored": one["answer"], "back": back["text"]})
            third = not changed and bool(answers)
            report["proof_3"] = {
                "holds": third,
                "answers": len(answers),
                "back": len(answers) - len(changed),
                "changed": changed,
            }
            print(
                f"proof 3: the engine's tokenizer and decoding give the text back for "
                f"{len(answers) - len(changed)} of {len(answers)} stored answers ({stored.name})"
            )
            for one in changed:
                print(f"  {one['id']}: {one['stored']!r} came back as {one['back']!r}")
        else:
            report["proof_3"] = {"holds": False, "answers": 0, "missing": str(stored)}
            print(f"proof 3: not tried, there are no stored answers at {stored}")

        memory = reader.mem()
        report["mem"] = memory
        after = reader.info()
        report["modules"] = after["modules"]
        print(
            f"the child at the end: peak memory {memory['peak_resident_bytes'] / 1e9:.2f} GB "
            f"| modules of the engine and of a template in it: {', '.join(after['modules'])}"
        )
    proved = first and second and third
    report["proved"] = proved
    print(
        f"PROVED: the three proofs hold for the row {row.id}."
        if proved
        else f"NOT PROVED: the row {row.id} fails or lacks "
        + ", ".join(
            name
            for name, holds in (("proof 1", first), ("proof 2", second), ("proof 3", third))
            if not holds
        )
        + "."
    )
    return proved, report


def main(argv: list[str] | None = None) -> int:
    given = sys.argv[1:] if argv is None else argv
    if given == [TEMPLATE_SIDE]:
        return template_side()
    arguments = _arguments(given)
    try:
        proved, report = prove(arguments)
    except CannotRun as error:
        print(f"The proofs could not be tried: {error}.", file=sys.stderr)
        return 2
    if arguments.out:
        Path(arguments.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    return 0 if proved else 1


if __name__ == "__main__":
    raise SystemExit(main())
