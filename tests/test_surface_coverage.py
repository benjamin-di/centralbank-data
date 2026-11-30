"""Schema-1 surface.json coverage ratchet: every declared surface must be test-bound."""

from __future__ import annotations

import ast
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
UNCOVERED_SURFACES: frozenset[str] = frozenset()


def _collect_marked_surfaces() -> set[str]:
    found: set[str] = set()
    for py_file in (REPO_ROOT / "tests").glob("test_*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=py_file.name)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "surface"
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and isinstance(dec.args[0].value, str)
                ):
                    found.add(dec.args[0].value)
    return found


def test_surface_coverage_ratchet() -> None:
    manifest = json.loads((REPO_ROOT / "surface.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == 1
    declared = set(manifest["surfaces"])
    covered = _collect_marked_surfaces()

    missing = declared - covered - UNCOVERED_SURFACES
    assert not missing, f"Uncovered surfaces not in UNCOVERED_SURFACES: {sorted(missing)}"

    stale_allowlist = UNCOVERED_SURFACES & covered
    assert not stale_allowlist, f"Remove covered surfaces from allowlist: {sorted(stale_allowlist)}"
