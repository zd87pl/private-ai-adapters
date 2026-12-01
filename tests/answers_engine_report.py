# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""Say what the answering engine is on this computer, and hold the tiny model against PyTorch.

    python tests/answers_engine_report.py

Run by the CI job "Answers" on every system it has, before the tests, so that the
log of a hosted run shows what no test prints. It starts the app's own child of
the model (``reader_child.py`` through ``ReaderProcess``) with the engine files
the shipped list names for this computer, and prints:

1. what the child's ``info`` says: the engine's version, whether the build can
   use a graphics processor, the libraries that were loaded;
2. what ``load`` says of the tiny model file of the test tree: the layers by
   device, the line about layers given to the graphics processor, the limit of
   the graphics processor, how the file was handed over;
3. for each prompt of ``tests/data/engine/tiny-reference.json``, the token ids
   and the text PyTorch gave when the file was made, and what the engine gives
   here, side by side, with SAME or DIFFERENT;
4. the memory figures of the child after those answers.

The exit code is 1 when one prompt's ids or one answer differs, so that a
difference between systems cannot hide behind the first failed assertion of a
test; 2 when the engine is not installed or the list has none for this
computer; 0 otherwise. It needs no network and no model but the tiny file.
"""

from __future__ import annotations

import json
import platform
import sys
import time
from pathlib import Path
from typing import Any

from wdva.gate import readers, reading
from wdva.gate.reading import ReaderProcess

DATA = Path(__file__).resolve().parent / "data" / "engine"
MODEL = DATA / "tiny-llama.gguf"


def show(title: str, value: Any) -> None:
    print(f"--- {title}")
    print(json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False, default=str))


def main() -> int:
    row: dict[str, Any] = json.loads((DATA / "tiny_row.json").read_text(encoding="utf-8"))
    reference: dict[str, Any] = json.loads(
        (DATA / "tiny-reference.json").read_text(encoding="utf-8")
    )
    show(
        "this computer",
        {
            "system": platform.system(),
            "release": platform.release(),
            "chip": platform.machine(),
            "python": platform.python_version(),
            "memory_bytes": readers.physical_memory(),
            "engine_key": readers.platform_key(),
        },
    )
    key = readers.platform_key()
    if key is None:
        print("FAILED: the list of measured models has no engine for this computer")
        return 2
    reading.forget_engine_check()
    show("the child's --check", reading.engine_check())
    if not reading.engine_installed():
        print("FAILED: the answering engine is not installed here")
        return 2
    listed = readers.load()
    engine = {version: dict(files) for version, files in listed.engine_files(key).items()}
    reader = ReaderProcess(engine=engine)
    different = 0
    try:
        began = time.monotonic()
        reader.start()
        info = reader.info()
        # How long a fresh child took to its first answer: see reading.INFO_SECONDS.
        print(f"--- the first info came {time.monotonic() - began:.1f} s after the start")
        show("info", info)
        version = listed.engine(info["version"])
        loaded = reader.load(
            row, MODEL, engine_line=None if version is None else version.gpu_layers_line
        )
        show("load", {name: value for name, value in loaded.items() if name != "markers"})
        show("memory after the load", reader.mem())
        for case in reference["cases"]:
            pieces = [
                ["text", case["question"]] if kind == "slot" else [kind, value]
                for kind, value in row["prompt"]["layout"]
            ]
            ids = reader.tokens(pieces)["ids"]
            answer = reader.answer(
                pieces,
                max_new_tokens=row["decoding"]["max_new_tokens"],
                repeat_penalty=row["decoding"]["repeat_penalty"],
                ends=row["prompt"]["ends"],
            )
            same_ids = ids == case["ids"]
            same_text = (
                answer["text"] == case["text"]
                and answer["tokens_written"] == len(case["out_ids"])
                and answer["cut"] is (not case["ended"])
            )
            different += not (same_ids and same_text)
            print(f"--- prompt {case['question']!r}")
            print(f"    prompt ids: {'SAME' if same_ids else 'DIFFERENT'}")
            if not same_ids:
                print(f"      stored (PyTorch): {case['ids']}")
                print(f"      here (engine):    {ids}")
            print(f"    answer: {'SAME' if same_text else 'DIFFERENT'}")
            print(
                f"      stored (PyTorch): {case['text']!r}, {len(case['out_ids'])} tokens, "
                f"ended {case['ended']}"
            )
            print(
                f"      here (engine):    {answer['text']!r}, {answer['tokens_written']} tokens, "
                f"ended {not answer['cut']}, read {answer['read_seconds']} s, "
                f"wrote {answer['write_seconds']} s"
            )
        show("memory after the answers", reader.mem())
    finally:
        reader.close()
    if different:
        print(f"FAILED: {different} of {len(reference['cases'])} prompts differ from the reference")
        return 1
    print(f"PASSED: all {len(reference['cases'])} prompts as the stored reference has them")
    return 0


if __name__ == "__main__":
    sys.exit(main())
