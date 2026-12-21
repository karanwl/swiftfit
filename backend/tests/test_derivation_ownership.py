

from __future__ import annotations

import ast
import pathlib

import pytest

APP = pathlib.Path(__file__).resolve().parent.parent / "app"

#: The ONE module allowed to derive facets and to read pay out of a description.
#: Matched as a path suffix, so it moves with the file — and this constant has to
#: move with it, or the owner stops being excluded and the whole app is reported
#: as an offender.
OWNER = "services/jobs/job_facets.py"

DERIVING_CALLS = {"derive_facets", "apply_facets"}


def _python_files():
    return sorted(p for p in APP.rglob("*.py") if OWNER not in p.as_posix())


def _calls(tree: ast.AST):

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            yield node, func.attr
        elif isinstance(func, ast.Name):
            yield node, func.id


def test_only_the_facets_stage_derives_facets():

    offenders: list[str] = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node, name in _calls(tree):
            if name in DERIVING_CALLS:
                offenders.append(
                    f"{path.relative_to(APP.parent)}:{node.lineno} calls {name}()"
                )
    assert not offenders, (
        "facet derivation escaped the facets stage:\n  "
        + "\n  ".join(offenders)
        + "\n\nSet `facets_version = 0` instead and let the sweep derive it."
    )


def test_no_stage_outside_the_owner_scans_a_description_for_pay():

    offenders: list[str] = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node, name in _calls(tree):
            if name != "_salary_from_raw":
                continue
            if len(node.args) > 1 or any(k.arg == "description" for k in node.keywords):
                offenders.append(
                    f"{path.relative_to(APP.parent)}:{node.lineno} passes a description"
                )
    assert not offenders, (
        "a stage outside the facets stage scanned a JD for pay:\n  "
        + "\n  ".join(offenders)
        + "\n\n`apply_facets` already does this from the stored description."
    )


@pytest.mark.parametrize(
    "path,name",
    [
        ("services/corpus_ingest.py", "_upsert_posting"),
        ("services/corpus_ingest.py", "_improve_central_posting"),
        ("services/matching/search.py", "_improve_central_posting"),
    ],
)
def test_the_merge_paths_mark_facets_stale(path, name):

    file = APP / path
    if not file.exists():
        pytest.skip(f"{path} not present")
    tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(file))
    target = next(
        (
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name == name
        ),
        None,
    )
    if target is None:
        pytest.skip(f"{name} not in {path}")

    marks = [
        n
        for n in ast.walk(target)
        if isinstance(n, ast.Assign)
        and any(
            isinstance(t, ast.Attribute) and t.attr == "facets_version" for t in n.targets
        )
    ] + [
        n
        for n in ast.walk(target)
        if isinstance(n, ast.Subscript)
        and isinstance(n.slice, ast.Constant)
        and n.slice.value == "facets_version"
    ]
    assert marks, (
        f"{path}:{target.lineno} {name}() changes a posting but never marks its "
        "facets stale — the sweep will never revisit the row"
    )
