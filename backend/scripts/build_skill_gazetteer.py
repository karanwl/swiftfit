

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from skill_supplement import SUPPLEMENT  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
OUTPUT = REPO / "app" / "data" / "skill_gazetteer.json"

_DEFAULT_WORDLIST = Path("/usr/share/dict/words")

#: Bare words that are ordinary English AND unambiguous in a hiring context, so
#: they are worth admitting anyway.
#:
#: "excel" WAS ON THIS LIST AND IS NOT ANY MORE. Measured over 276 live
#: postings, the bare word appeared 39 times: 10 were the spreadsheet and 29
#: were the verb — "a culture where everyone can excel", "Excel at
#: cross-functional collaboration". Twelve per cent of all postings were
#: reported as naming Microsoft Excel, and the match report then told frontend
#: engineers whether their resume stated it. "microsoft excel" and "ms excel"
#: still carry the real mentions; the ten bare ones are the measured cost.
_ALLOW_DICTIONARY_WORDS = {
    "sap", "sql", "java", "python", "docker", "linux", "tableau", "jenkins",
    "kafka", "django", "azure", "oracle", "outlook", "salesforce",
    "kubernetes", "terraform", "ansible", "postgresql", "mysql", "redis",
}

#: Aliases refused no matter which source proposes them — O*NET, a vendor short
#: form, or the curated supplement. THE SUPPLEMENT IS THE REASON THIS IS A FINAL
#: FILTER rather than one more check inside `admit`: it exists to bypass the
#: admission gate (that is how "sql" and "go lang" get in), so a bad entry there
#: has nothing standing in front of it.
#:
#: "business intelligence" and "advanced procurement" are `_short_forms` output
#: — the generic remainder of "SAP Business Intelligence" and "Oracle Advanced
#: Procurement". A posting asking for "business intelligence products" was
#: reported as naming an SAP product it never mentions. The full names stay.
#:
#: "workday" is the ATS every posting tells you to apply through, and it ranked
#: as the single most-named "skill" for nurses. It is in SUPPLEMENT, it was
#: hand-removed from the built file, and nothing kept the two in step — the next
#: rebuild would have put it straight back.
_DENY_ALIASES = {
    "business intelligence",
    "active server pages",
    "advanced procurement",
    "workday",
    # CREDENTIALS ARE NOT SKILLS, and they now have a row of their own that
    # reads them properly — including whether the posting called them optional.
    # Left in the skills vocabulary they were reported TWICE and inconsistently:
    # a posting saying "Active CPA is a plus" produced "CPA — named as
    # preferred" on the certification row and a flat "CPA" under skills the
    # resume is missing. `jd_match._CERTIFICATIONS` is where these belong.
    "cpa",
    "pmp",
    "cissp",
    "six sigma",
}
_MIN_ALPHABETIC_ALIAS = 3

_GENERIC_TAIL_RE = re.compile(
    r"\b(?:software|systems?|applications?|tools?|programs?|packages?|suites?|"
    r"platforms?|environments?|languages?|databases?|utilities|servers?)$",
    re.I,
)
_VENDOR_PREFIXES = (
    "microsoft", "oracle", "ibm", "adobe", "sap", "google", "amazon", "apache",
    "autodesk", "bentley", "siemens", "salesforce", "intuit", "symantec",
    "mcafee", "vmware", "citrix", "atlassian", "jetbrains", "red hat", "redhat",
    "hewlett packard", "hp", "dell", "cisco", "nvidia", "qualcomm", "sas",
    "the mathworks", "mathworks", "minitab", "tableau", "esri", "ansys",
    "dassault", "ptc", "unigraphics", "national instruments", "heat software",
    "risa technologies", "side effects", "trimble", "epic systems", "cerner",
)


def normalize_alias(text: str) -> str:

    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _short_forms(name: str) -> list[str]:

    lowered = normalize_alias(name)
    out = []
    for prefix in _VENDOR_PREFIXES:
        if lowered.startswith(prefix + " "):
            remainder = lowered[len(prefix) + 1 :].strip()
            if len(remainder) >= 3 and not _GENERIC_TAIL_RE.search(remainder):
                out.append(remainder)
    return out


def _load_lexicon(path: Path) -> set[str]:
    if not path.exists():
        raise SystemExit(
            f"no word list at {path}. The build needs one to reject aliases that are\n"
            "ordinary English words; pass --words with a newline-delimited list."
        )
    return {line.strip().lower() for line in path.read_text(errors="ignore").splitlines() if line.strip()}


def _is_english_word(alias: str, lexicon: set[str]) -> bool:
    if alias in lexicon:
        return True
    # The lexicon holds singulars. "reports" and "sites" are not in it and are
    # still just words.
    for suffix, stem in (("ies", "y"), ("es", ""), ("s", "")):
        if alias.endswith(suffix) and (alias[: -len(suffix)] + stem) in lexicon:
            return True
    return False


def build(onet_dir: Path, lexicon: set[str]) -> dict[str, object]:
    tech_path = onet_dir / "Technology Skills.txt"
    if not tech_path.exists():
        raise SystemExit(f"not found: {tech_path}\nPass --onet <unzipped db_XX_X_text dir>")
    rows = list(csv.DictReader(tech_path.open(encoding="utf-8"), delimiter="\t"))

    categories = {normalize_alias(r["Commodity Title"]) for r in rows}
    hot = {r["Example"].strip() for r in rows if r.get("Hot Technology") == "Y"}
    category_of: dict[str, str] = {}
    for row in rows:
        category_of.setdefault(row["Example"].strip(), row["Commodity Title"].strip())

    aliases: dict[str, dict[str, str]] = {}
    rejected = Counter()

    def admit(alias: str, canonical: str, category: str) -> None:
        alias = normalize_alias(alias)
        if len(alias) < 2:
            rejected["too short"] += 1
            return
        if alias in categories:
            rejected["is a commodity category"] += 1
            return
        if alias in _VENDOR_PREFIXES and alias not in _ALLOW_DICTIONARY_WORDS:
            rejected["bare vendor name"] += 1
            return
        if alias in _DENY_ALIASES:
            rejected["on the deny list"] += 1
            return
        # Multi-word and punctuated names are self-disambiguating: "power bi",
        # "c++", "3ds max", "log4j". Only a bare alphabetic word is at risk.
        if alias.isalpha() and " " not in alias:
            if len(alias) < _MIN_ALPHABETIC_ALIAS:
                rejected["single word under 3 characters"] += 1
                return
            if alias not in _ALLOW_DICTIONARY_WORDS and _is_english_word(alias, lexicon):
                rejected["ordinary English word"] += 1
                return
        # First writer wins, so a canonical name never flips between builds.
        aliases.setdefault(alias, {"canonical": canonical, "category": category})

    for name in sorted({r["Example"].strip() for r in rows if r["Example"].strip()}):
        normalized = normalize_alias(name)
        if normalized in categories:
            rejected["is a commodity category"] += 1
            continue
        if _GENERIC_TAIL_RE.search(normalized) and name not in hot:
            rejected["generic head noun"] += 1
            continue
        category = category_of.get(name, "")
        admit(name, name, category)
        for short in _short_forms(name):
            admit(short, name, category)

    supplement_added = 0
    for canonical, (forms, category) in SUPPLEMENT.items():
        for form in forms:
            alias = normalize_alias(form)
            if len(alias) >= 2 and alias not in _DENY_ALIASES:
                supplement_added += alias not in aliases
                aliases[alias] = {"canonical": canonical, "category": category}
    for alias in _DENY_ALIASES & aliases.keys():
        rejected["on the deny list"] += 1
        del aliases[alias]

    return {
        "meta": {
            "source": "O*NET 29.1 Technology Skills + curated supplement (scripts/skill_supplement.py)",
            "license": "O*NET is published by the U.S. Department of Labor under CC BY 4.0",
            "supplement_entries": supplement_added,
            "distinct_names": len({e["canonical"] for e in aliases.values()}),
            "aliases": len(aliases),
            "rejected": dict(rejected),
        },
        "aliases": aliases,
    }


def prune(payload: dict[str, object], lexicon: set[str]) -> dict[str, object]:
    """Re-apply the admission gate to an already-built gazetteer.

    THE O*NET DOWNLOAD IS NOT IN THE REPO, so a full `build` needs an unzipped
    copy that whoever is fixing an alias may not have. Tightening the gate would
    otherwise mean hand-editing 7,236 generated entries — which is how a
    hand-guessed stoplist gets in. This re-runs the SAME predicates over the
    committed file and reports every alias they now refuse, so the gate stays
    the single description of what is admissible.

    Aliases the supplement declares are re-applied afterwards, exactly as
    `build` does, so a curated entry is never pruned by a gate it is meant to
    bypass.
    """
    aliases: dict[str, dict[str, str]] = dict(payload["aliases"])  # type: ignore[arg-type]
    removed = Counter()
    for alias in sorted(aliases):
        if alias in _DENY_ALIASES:
            removed["on the deny list"] += 1
            del aliases[alias]
        elif (
            alias.isalpha()
            and " " not in alias
            and alias not in _ALLOW_DICTIONARY_WORDS
            and _is_english_word(alias, lexicon)
        ):
            removed["ordinary English word"] += 1
            del aliases[alias]

    for canonical, (forms, category) in SUPPLEMENT.items():
        for form in forms:
            normalized = normalize_alias(form)
            if len(normalized) >= 2 and normalized not in _DENY_ALIASES:
                aliases[normalized] = {"canonical": canonical, "category": category}

    meta = dict(payload["meta"])  # type: ignore[arg-type]
    meta["distinct_names"] = len({e["canonical"] for e in aliases.values()})
    meta["aliases"] = len(aliases)
    meta["pruned"] = dict(removed)
    return {"meta": meta, "aliases": aliases}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onet", type=Path, help="unzipped db_XX_X_text directory")
    parser.add_argument(
        "--prune", action="store_true",
        help="re-gate the existing --out file instead of rebuilding from O*NET",
    )
    parser.add_argument("--out", type=Path, default=OUTPUT)
    parser.add_argument(
        "--words", type=Path, default=_DEFAULT_WORDLIST,
        help="newline-delimited English word list, used to reject ambiguous aliases",
    )
    args = parser.parse_args()

    lexicon = _load_lexicon(args.words)
    if args.prune:
        payload = prune(json.loads(args.out.read_text(encoding="utf-8")), lexicon)
    elif args.onet:
        payload = build(args.onet, lexicon)
    else:
        raise SystemExit("pass --onet <db_XX_X_text dir> to rebuild, or --prune to re-gate")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=1, sort_keys=True), encoding="utf-8")
    meta = payload["meta"]
    print(f"wrote {args.out}", file=sys.stderr)
    print(f"  {meta['aliases']} aliases over {meta['distinct_names']} names", file=sys.stderr)
    for reason, count in sorted(meta.get("rejected", {}).items(), key=lambda kv: -kv[1]):
        print(f"  rejected {count:6d}  {reason}", file=sys.stderr)
    for reason, count in sorted(meta.get("pruned", {}).items(), key=lambda kv: -kv[1]):
        print(f"  pruned   {count:6d}  {reason}", file=sys.stderr)


if __name__ == "__main__":
    main()
