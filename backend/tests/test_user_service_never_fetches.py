

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

def _mounted_router_files() -> tuple[str, ...]:

    import re

    source = (APP / "main.py").read_text()
    match = re.search(r"ROUTERS = \(([^)]*)\)", source)
    assert match, "app/main.py no longer declares ROUTERS — update this guard"
    names = [name.strip() for name in match.group(1).split(",") if name.strip()]
    assert names, "ROUTERS parsed as empty, which would make this guard vacuous"
    return tuple(f"api/{name}.py" for name in names)


#: Admin endpoints live in the separately deployed Admin repository; a handler
#: in this repo's unmounted `api/admin.py` is not part of the user service's
#: surface, which is why this is the MOUNTED set and not every file in api/.
MOUNTED = _mounted_router_files()

#: Modules that put job data on the wire. THE ADMIN REPOSITORY OWNS THESE and
#: this one must not carry a copy: a second copy drifts from the first, and
#: drift in a crawl is invisible until the corpus is wrong.
#:
#: Every function in one of these is a sink. Naming modules rather than
#: functions is deliberate — the previous version named eight functions, and a
#: rename would have silently emptied the guard.
#:
#: THE ONE THING THIS BOUNDARY IS NOT. It says the user service does not CRAWL:
#: it does not discover boards, does not walk a vendor's listings, does not fill
#: the corpus. It never said the service may not read a single page a signed-in
#: person pasted the link to — and for a long time it was read as if it did,
#: which is why `/jobs/from-link` answered every link outside the corpus with
#: "paste the description yourself", on a page the user had open in the next
#: tab. `services/jobs/link_read.py` is that one read, and the tests below pin it
#: to exactly that: one URL, one route, and nothing from the crawl's world.
FETCHING_MODULES = {
    "career_agent/ats_fetch.py",
    "career_agent/jd_fetch.py",
    "services/jobs/ats_fetch.py",
    "services/jobs/jd_fetch.py",
    "services/corpus_ingest.py",
    "services/board_discovery.py",
    "services/board_candidates.py",
    "services/company_directory.py",
    "api/admin.py",
    "api/health.py",
}


def _module_key(path: Path) -> str:
    return str(path.relative_to(APP))


def _resolve_module(dotted: str) -> str | None:
    if not dotted.startswith("app."):
        return None
    rel = dotted[len("app.") :].replace(".", "/")
    for candidate in (APP / f"{rel}.py", APP / rel / "__init__.py"):
        if candidate.exists():
            return _module_key(candidate)
    return None


def _build_graph() -> tuple[dict, dict, dict]:
    defs: dict[str, set[str]] = {}
    imports: dict[str, dict[str, tuple[str, str | None]]] = {}
    refs: dict[tuple[str, str], set[str]] = {}
    for file in sorted(APP.rglob("*.py")):
        key = _module_key(file)
        try:
            tree = ast.parse(file.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - a broken file fails elsewhere
            continue
        defs[key] = set()
        imports[key] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs[key].add(node.name)
                names: set[str] = set()
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
                    elif isinstance(sub, ast.Attribute):
                        names.add(sub.attr)
                refs[(key, node.name)] = names
            elif isinstance(node, ast.ImportFrom) and node.module:
                target = _resolve_module(node.module)
                for alias in node.names:
                    # `from app.services.jobs import link_read` names a MODULE,
                    # not a function in `services/jobs/__init__.py`. Resolving it
                    # to the package was a hole wide enough to import any sink
                    # here and have this guard call it clean.
                    submodule = _resolve_module(f"{node.module}.{alias.name}")
                    if submodule:
                        imports[key][alias.asname or alias.name] = (submodule, None)
                    elif target:
                        imports[key][alias.asname or alias.name] = (target, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    target = _resolve_module(alias.name)
                    if target:
                        short = (alias.asname or alias.name).split(".")[-1]
                        imports[key][short] = (target, None)
    return defs, imports, refs


def _entry_points() -> list[tuple[str, str]]:

    found = []
    for module in MOUNTED:
        path = APP / module
        if not path.exists():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.decorator_list:
                found.append((_module_key(path), node.name))
    return sorted(found)


def _path_to_a_fetch(start, defs, imports, refs):
    def resolve(module: str, name: str):
        out = []
        if name in defs.get(module, ()):
            out.append((module, name))
        direct = imports.get(module, {}).get(name)
        if direct and direct[1] and direct[1] in defs.get(direct[0], ()):
            out.append((direct[0], direct[1]))
        # `module.attr` — the attribute may live in any module this one imports.
        for target, imported in imports.get(module, {}).values():
            if imported is None and name in defs.get(target, ()):
                out.append((target, name))
        return out

    stack, seen = [(start, [start])], set()
    while stack:
        current, trail = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        if current[0] in FETCHING_MODULES:
            return trail
        for name in refs.get(current, ()):
            for nxt in resolve(current[0], name):
                if nxt not in seen:
                    stack.append((nxt, trail + [nxt]))
    return None


def test_no_mounted_route_can_reach_an_outbound_job_fetch():
    defs, imports, refs = _build_graph()
    entries = _entry_points()
    assert entries, "found no mounted route handlers — the graph is not reading the routers"

    offenders = []
    for entry in entries:
        trail = _path_to_a_fetch(entry, defs, imports, refs)
        if trail:
            drawn = " -> ".join(f"{m.rsplit('/', 1)[-1]}:{n}" for m, n in trail)
            offenders.append(f"{entry[1]} ({entry[0]}):\n    {drawn}")
    assert not offenders, (
        "a mounted user route can reach an outbound job fetch:\n\n"
        + "\n\n".join(offenders)
        + "\n\nPostings come from the admin crawl. This service ranks what is "
          "already in the database."
    )


def test_the_crawl_pipeline_is_not_in_this_repository():

    present = sorted(m for m in FETCHING_MODULES if (APP / m).exists())
    assert not present, (
        f"the crawl pipeline is back in the user service: {present}\n"
        "These belong to the Admin repository. This service reads the corpus "
        "they fill; it does not fill it."
    )


def test_nothing_here_imports_a_crawl_module():

    stems = {m.rsplit("/", 1)[-1][:-3] for m in FETCHING_MODULES}
    offenders = []
    for file in sorted(APP.rglob("*.py")):
        for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if not stripped.startswith(("import ", "from ")):
                continue
            if any(f".{stem}" in stripped or f" {stem} " in stripped or
                   stripped.endswith(f" {stem}") for stem in stems):
                offenders.append(f"{file.relative_to(APP)}:{number}: {stripped}")
    assert not offenders, "a crawl module is imported here:\n  " + "\n  ".join(offenders)


# --------------------------------------------------------------------------
# the one read this service is allowed to do, pinned to its one caller
# --------------------------------------------------------------------------

LINK_READ = "services/jobs/link_read.py"

#: THE ONLY CALL SITE, spelled out. A reachability closure cannot say this:
#: `career_tools.py` used to be one module of eight thousand lines, so a
#: name-based graph joined nearly every route to nearly every function in it.
#: Counting the actual call expressions is both stricter and honest about what
#: it checked. (`_read_the_page` moved to `tailoring.py` in the Phase 3 split;
#: the invariant is unchanged — still exactly one call site.)
LINK_READ_CALL_SITES = {("services/applications/tailoring.py", "_read_the_page")}

#: And the only thing allowed to call THAT — so the exception cannot be widened
#: one hop away from the guard that names it.
PAGE_READ_CALLERS = {"start_tailoring_for_link"}

#: What would make it a crawl. Reaching any of these from the reader turns "open
#: the page this user pasted" into "go and find postings", which is the thing
#: this whole file exists to keep in the Admin repository.
CRAWL_NEIGHBOURS = (
    "board_discovery", "board_candidates", "corpus_ingest", "company_directory",
    "ats_fetch", "raw_crawl", "crawl_schedule", "posting_liveness",
)


def _enclosing_functions(tree: ast.AST) -> dict[ast.AST, str]:

    owner: dict[ast.AST, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for sub in ast.walk(node):
                owner.setdefault(sub, node.name)
    return owner


def _call_sites(needle: str) -> set[tuple[str, str]]:

    found: set[tuple[str, str]] = set()
    for file in sorted(APP.rglob("*.py")):
        try:
            tree = ast.parse(file.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover
            continue
        owner = _enclosing_functions(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == needle:
                found.add((_module_key(file), owner.get(node, "<module>")))
    return found


def test_reading_an_outside_page_has_exactly_one_call_site():

    assert (APP / LINK_READ).exists(), f"{LINK_READ} is gone — delete this guard with it"

    sites = _call_sites("fetch_job_posting") | _call_sites("fetch_job_description")
    sites -= {(LINK_READ, name) for _module, name in sites if _module == LINK_READ}
    sites = {site for site in sites if site[0] != LINK_READ}

    assert sites == LINK_READ_CALL_SITES, (
        "the set of places that read an outside page changed:\n"
        f"  expected {sorted(LINK_READ_CALL_SITES)}\n  found    {sorted(sites)}\n\n"
        "One read, for one link a person pasted, is the exception. Anything "
        "that wants postings in bulk is a crawl and belongs in the Admin "
        "repository."
    )


def test_the_one_page_read_is_reached_only_from_the_pasted_link_flow():

    callers = {name for _module, name in _call_sites("_read_the_page")}
    callers.discard("_read_the_page")

    assert callers == PAGE_READ_CALLERS, (
        f"expected {sorted(PAGE_READ_CALLERS)} to be the only caller, found "
        f"{sorted(callers)} — the exception is being widened"
    )


def test_the_page_reader_knows_nothing_about_crawling():

    source = (APP / LINK_READ).read_text(encoding="utf-8")
    imported = [
        line.strip()
        for line in source.splitlines()
        if line.strip().startswith(("import ", "from "))
    ]
    offenders = [
        line for line in imported if any(name in line for name in CRAWL_NEIGHBOURS)
    ]
    assert not offenders, (
        "the pasted-link reader imports the crawl:\n  " + "\n  ".join(offenders)
    )


def test_the_page_reader_refuses_our_own_network():

    # Not a style rule. Every URL it opens came from a request body, and this
    # server sits on a network with a database and a metadata service on it.
    source = (APP / LINK_READ).read_text(encoding="utf-8")
    assert "def assert_public_http_url" in source
    tree = ast.parse(source)
    getters = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_get"
    ]
    assert getters, "_get is gone — the guard below no longer proves anything"
    guarded = any(
        isinstance(sub, ast.Call)
        and getattr(sub.func, "id", "") == "assert_public_http_url"
        for sub in ast.walk(getters[0])
    )
    assert guarded, (
        "_get no longer checks the address it is about to open, which makes "
        "'paste a job link' a request-forgery primitive with a UI"
    )
