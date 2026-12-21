

from __future__ import annotations

import ast
import builtins
import pathlib

BUILTINS = set(dir(builtins)) | {"__name__", "__file__", "__doc__"}


def _binds(node: ast.AST) -> set[str]:

    found: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
            found.add(child.id)
        elif isinstance(child, ast.arg):
            found.add(child.arg)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(child.name)
        elif isinstance(child, (ast.Import, ast.ImportFrom)):
            for alias in child.names:
                found.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(child, ast.ExceptHandler) and child.name:
            found.add(child.name)
        elif isinstance(child, (ast.Global, ast.Nonlocal)):
            found.update(child.names)
    return found


def _module_scope(tree: ast.Module) -> set[str]:
    top_level = [
        node for node in tree.body
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    names = _binds(ast.Module(body=top_level, type_ignores=[])) | BUILTINS
    names |= {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    return names


def _nested_line_numbers(fn: ast.AST) -> set[int]:

    lines: set[int] = set()
    for child in ast.walk(fn):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child is not fn:
            lines.update(range(child.lineno, (child.end_lineno or child.lineno) + 1))
    return lines


def _offenders(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    module = _module_scope(tree)
    found: list[str] = []
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        visible = module | _binds(fn)
        skip = _nested_line_numbers(fn)
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.lineno not in skip
                and node.id not in visible
            ):
                found.append(f"{path}:{node.lineno} {fn.name}(): '{node.id}'")
    return found


def test_no_function_reads_an_unbound_name():
    offenders: list[str] = []
    for path in sorted(pathlib.Path("app").rglob("*.py")):
        offenders += _offenders(path)
    assert not sorted(set(offenders)), sorted(set(offenders))


def test_the_check_actually_catches_a_deleted_assignment(tmp_path):

    broken = tmp_path / "broken.py"
    broken.write_text(
        "def run():\n"
        "    rows = [1, 2]\n"
        "    return {'rows': rows, 'summary': summary}\n"
    )

    assert [item for item in _offenders(broken) if "'summary'" in item]


def test_a_closure_reading_an_enclosing_local_is_not_reported(tmp_path):

    fine = tmp_path / "fine.py"
    fine.write_text(
        "def outer():\n"
        "    total = 0\n"
        "    def inner():\n"
        "        return total\n"
        "    return inner()\n"
    )

    assert _offenders(fine) == []
