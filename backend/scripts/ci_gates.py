"""The build's cheap gates, in one place both workflows run.

These lived as three inline Python blocks in `.github/workflows/test.yml`,
which ran on every push to main alongside `deploy-vps.yml` — and the deploy
ran the same 200-second test suite a second time, because the two workflows
were written to be self-contained. That doubled the cost of every push and
was most of a month's Actions minutes. The suite now runs ONCE per push, in
the deploy; `test.yml` runs on pull requests. For that to be safe, the gates
that only `test.yml` carried have to run in the deploy too, and a check that
exists twice in YAML is a check that will one day exist once. Hence a script.

Each gate exits non-zero with a sentence saying what is wrong. Seconds each.
"""
from __future__ import annotations

import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def migration_chain_is_linear() -> None:

    revs: dict[str, str] = {}
    downs: dict[str, str | None] = {}
    for path in sorted((ROOT / "migrations" / "versions").glob("*.py")):
        source = path.read_text()
        rev = re.search(r'^revision\s*=\s*["\']([^"\']+)', source, re.M)
        down = re.search(r'^down_revision\s*=\s*(?:["\']([^"\']+)|None)', source, re.M)
        if rev:
            revs[rev.group(1)] = path.name
            downs[rev.group(1)] = down.group(1) if down and down.group(1) else None
    children: dict[str | None, list[str]] = {}
    for rev, down in downs.items():
        children.setdefault(down, []).append(rev)
    heads = [rev for rev in revs if rev not in children]
    forks = {down: kids for down, kids in children.items() if len(kids) > 1}
    print(f"migrations: revisions={len(revs)} heads={heads} forks={forks or 'none'}")
    if len(heads) != 1 or forks:
        sys.exit("migration chain must stay linear and single-headed")


def import_graph_is_acyclic() -> None:

    modules: dict[str, set[str]] = {}
    for path in (ROOT / "app").rglob("*.py"):
        name = path.relative_to(ROOT).as_posix()[:-3].replace("/", ".")
        deps: set[str] = set()
        for node in ast.parse(path.read_text()).body:  # module level only
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app."):
                deps.add(node.module)
            elif isinstance(node, ast.Import):
                deps.update(alias.name for alias in node.names if alias.name.startswith("app."))
        modules[name] = deps
    graph = {name: {dep for dep in deps if dep in modules} for name, deps in modules.items()}
    colour: dict[str, int] = {}

    def visit(node: str, trail: list[str]) -> list[str] | None:
        colour[node] = 1
        trail.append(node)
        for nxt in sorted(graph.get(node, ())):
            if colour.get(nxt) == 1:
                return trail[trail.index(nxt):] + [nxt]
            if colour.get(nxt, 0) == 0 and (cycle := visit(nxt, trail)):
                return cycle
        colour[node] = 2
        trail.pop()
        return None

    for name in sorted(graph):
        if colour.get(name, 0) == 0 and (cycle := visit(name, [])):
            sys.exit("import cycle: " + " -> ".join(cycle))
    print(f"imports: {len(graph)} modules, acyclic")


def lock_covers_requirements() -> None:

    def names(path: pathlib.Path) -> set[str]:
        out: set[str] = set()
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith(("#", "-")):
                continue
            match = re.match(r"^([A-Za-z0-9_.-]+)", line)
            if match:
                out.add(match.group(1).lower().replace("_", "-").split("[")[0])
        return out

    declared = names(ROOT / "requirements.txt")
    locked = names(ROOT / "requirements.lock.txt")
    missing = sorted(declared - locked)
    if missing:
        sys.exit(
            f"requirements.txt declares {missing} which requirements.lock.txt does not "
            "carry. Regenerate the lock (see its header) and re-run the suite."
        )
    print(f"lock: covers all {len(declared)} declared requirements ({len(locked)} pinned)")


GATES = (migration_chain_is_linear, import_graph_is_acyclic, lock_covers_requirements)


if __name__ == "__main__":
    for gate in GATES:
        gate()
    print("gates: all passed")
