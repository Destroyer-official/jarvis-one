"""Fast AST sanity checks for SLM-generated Python files before running pytest."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Mapping, Sequence

def ast_lint_generated_python(
    files: Sequence[Mapping[str, str]],
    goal: str,
) -> list[str]:
    """Fast <5ms AST sanity lint catching common SLM bugs before running pytest."""
    import ast

    warnings: list[str] = []
    mentioned_py = {
        m.lower() for m in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*\.py)\b", str(goal or ""))
    }
    for item in files:
        fpath = str(item.get("path") or "").strip()
        code = str(item.get("content") or "")
        if not fpath.lower().endswith(".py") or not code:
            continue
        fname = Path(fpath).name
        fname_low = fname.lower()
        is_test = fname_low.startswith("test")
        if mentioned_py and fname_low not in mentioned_py:
            warnings.append(
                f"Misnamed file `{fname}`: prompt explicitly requested {', '.join(sorted(mentioned_py))}."
            )
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            warnings.append(f"SyntaxError in `{fname}`: {exc}.")
            continue

        # 1. Module-level `tmp_path` reference outside a test/fixture function (ch48).
        if is_test:
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    # Check decorators on test functions/classes for tmp_path (e.g. parametrize).
                    for dec in getattr(node, "decorator_list", ()):
                        if any(isinstance(sub, ast.Name) and sub.id == "tmp_path" for sub in ast.walk(dec)):
                            warnings.append(
                                f"`{fname}` references `tmp_path` inside decorator on `{node.name}` (only valid inside test function bodies)."
                            )
                    continue
                if any(isinstance(sub, ast.Name) and sub.id == "tmp_path" for sub in ast.walk(node)):
                    warnings.append(
                        f"`{fname}` references `tmp_path` at module scope (line {getattr(node, 'lineno', '?')}); move it inside a `def test_*` function."
                    )

            # 2. `assert *.exists()` in a test that never invokes subprocess or tmp_path (ch20).
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                    has_exists_assert = False
                    has_runner = False
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Assert):
                            src_seg = ast.dump(sub.test)
                            if "exists" in src_seg:
                                has_exists_assert = True
                        if isinstance(sub, ast.Name) and sub.id in {"subprocess", "tmp_path", "run", "main", "summarize_sales", "parse_and_total"}:
                            has_runner = True
                    if has_exists_assert and not has_runner:
                        warnings.append(
                            f"`{fname}::{node.name}` asserts `.exists()` without invoking the CLI via `subprocess.run` or writing into `tmp_path` first."
                        )

        # 3. `__main__` block opening `__file__` or its own `.py` filename in write mode (ch26).
        if not is_test:
            for node in tree.body:
                if (
                    isinstance(node, ast.If)
                    and "__name__" in ast.dump(node.test)
                    and "__main__" in ast.dump(node.test)
                ):
                    dump_body = ast.dump(node)
                    writes_self = (
                        ("__file__" in dump_body or fname_low in dump_body.lower())
                        and any(
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Name)
                            and sub.func.id == "open"
                            and any(
                                isinstance(arg, ast.Constant)
                                and isinstance(arg.value, str)
                                and "w" in arg.value
                                for arg in (list(sub.args[1:2]) + [kw.value for kw in sub.keywords if kw.arg == "mode"])
                            )
                            for sub in ast.walk(node)
                        )
                    )
                    if writes_self:
                        warnings.append(
                            f"`{fname}` __main__ block appears to open its own `.py` source file in write mode; write outputs to the requested JSON/data path instead."
                        )
    return warnings
