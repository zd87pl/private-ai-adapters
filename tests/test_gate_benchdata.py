# SPDX-License-Identifier: Apache-2.0
# Copyright 2025 Enclave
"""The check's data in the package, held against the code and the scripts that make it.

The package ships, for 90 questions about six invented documents, the passages
a reader is given and what the project's own run answered. These tests hold
that the table of the app's own passages is what the gate returns today, and
that the two scripts under ``tests/data/answers/`` make the data that is
shipped. No test here needs the engine or a model.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from wdva.gate import check

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

ROOT = Path(__file__).resolve().parent.parent
ANSWERS = ROOT / "tests" / "data" / "answers"
BENCH = check.BENCH_DIR


def script(name: str) -> ModuleType:
    """One of the two scripts under ``tests/data/answers/``, loaded as a module."""
    spec = importlib.util.spec_from_file_location(name, ANSWERS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def shipped_passages() -> dict[str, Any]:
    held = json.loads((BENCH / "passages.json").read_text(encoding="utf-8"))
    assert isinstance(held, dict)
    return held


def test_the_shipped_table_of_the_products_passages_is_what_the_gate_returns(
    tmp_path: Path,
) -> None:
    """A new vault with the six documents, every question through ``Gate.owner_passages``."""
    maker = script("make_bench_data")
    held = shipped_passages()
    asked = maker.questions()
    assert len(asked) == 90
    table = maker.product_table(tmp_path / "vault", held["texts"], asked)
    assert table == held["product"]
    # The check reads the same table, in the same order.
    data = check.bench()
    assert {ident: list(keys) for ident, keys in data.tables["product"].items()} == table
    assert "Gate.owner_passages" in held["searches"]["product"]


def test_the_gate_is_asked_for_three_passages_and_gives_them_best_first(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    held = shipped_passages()
    assert maker.LIMIT == 3
    table = maker.product_table(tmp_path / "vault", held["texts"], maker.questions())
    assert all(len(keys) <= 3 and len(set(keys)) == len(keys) for keys in table.values())
    # Where the app's search finds nothing, the table is empty and no model is asked.
    assert sorted(ident for ident, keys in table.items() if not keys) == ["U13", "W06", "W13"]
    # The benchmark took at most two passages of one document; the app takes the best three.
    assert any(
        len(keys) == 3 and len({key.split(".")[0] for key in keys}) == 1 for keys in table.values()
    )
    assert sum(table[ident] != held["benchmark"][ident] for ident in table) == 28


def test_a_passage_text_the_package_does_not_hold_stops_the_table(tmp_path: Path) -> None:
    maker = script("make_bench_data")
    held = shipped_passages()
    texts = dict(held["texts"])
    texts["lease.2"] = texts["lease.2"].replace("Property", "Premises")
    with pytest.raises(ValueError, match=r"another text for the passage lease\.2"):
        maker.product_table(tmp_path / "changed", texts, maker.questions())
    del texts["lease.2"]
    with pytest.raises(ValueError, match=r"lease\.txt is cut into 6 passages, the package has 5"):
        maker.product_table(tmp_path / "fewer", texts, maker.questions())
