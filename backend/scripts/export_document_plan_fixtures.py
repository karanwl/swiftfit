

from __future__ import annotations

import json
import sys
from pathlib import Path

backend_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend_root))

from app.services.resumes.tailoring.rendering.document import resume_plan  # noqa: E402
from app.services.resumes.tailoring.rendering.layout_fit import estimate_body_height_pt  # noqa: E402
from app.services.resumes.tailoring.rendering.rendering import (  # noqa: E402
    build_resume_latex,
    build_resume_latex_body,
    normalize_resume_for_latex,
)

#: Each case names what it pins down. They are deliberately awkward: the bugs
#: this file exists to catch were all in the awkward cases, never the tidy one.
CASES: list[dict] = [
    {
        "name": "full",
        "why": "every section type at once, including the ones the editor used to drop",
        "resume": {
            "name": "Dana Whitfield",
            "target_title": "Analytics Lead | Python · SQL · Tableau",
            "contact": ["dana.whitfield@example.com", "(415) 555-0163", "San Francisco, CA"],
            "summary": "Analytics lead with **nine years** turning messy operational data into decisions — supply chain and logistics.",
            "skills": [
                {"label": "Languages", "items": ["Python", "SQL", "R"]},
                {"label": "", "items": ["Tableau", "Looker"]},
                {"label": "Empty group", "items": []},
            ],
            "experience": [
                {
                    "title": "Senior Data Analyst",
                    "company": "Northwind Logistics",
                    "location": "San Francisco, CA",
                    "subtitle": "Promoted from Analyst II",
                    "dates": "2022 — Present",
                    "bullets": [
                        "Rebuilt carrier scorecards, cutting reconciliation time by **60%**.",
                        "",
                        "Retired 140 manual workbooks.",
                    ],
                },
            ],
            "education": [
                {"degree": "B.S. Statistics", "school": "UC Davis", "location": "Davis, CA", "dates": "2015 - 2019", "bullets": []},
            ],
            "certifications": ["AWS Certified Data Analytics — Specialty", "dbt **Analytics** Engineering"],
            "projects": {
                "heading": "Selected Projects",
                "items": [
                    {"name": "Lanewise", "subtitle": "Open-source freight rate explorer", "dates": "2023", "bullets": ["400 GitHub stars."]},
                ],
            },
            "extra_sections": [
                {"title": "Speaking", "items": [{"heading": "Coalesce 2024", "subheading": "Lightning talk", "dates": "Oct 2024", "bullets": ["Ten dbt models."]}]},
            ],
            "section_order": ["summary", "experience", "skills", "projects", "education", "certifications", "Speaking"],
        },
        "section_order": None,
        "hidden_sections": None,
    },
    {
        "name": "full-at-the-tight-layout",
        "why": "the layout the fitter picks for a long resume, where absolute-vs-em spacing diverges most",
        "resume": None,  # filled from `full` below
        "section_order": None,
        "hidden_sections": None,
        # `\parskip`, `\topsep` and the two heading sizes are all ABSOLUTE in
        # the template. A renderer that expresses them in `em` agrees at 10pt
        # and drifts everywhere else, so the fixture pins a second size.
        "layout": {
            "font_size_pt": 8.5,
            "margin_vertical_in": 0.4,
            "margin_horizontal_in": 0.4,
            "line_spacing": 1.0,
        },
    },
    {
        "name": "reader-order-and-hidden",
        "why": "the reader's order wins, hidden sections stay in the plan flagged",
        "resume": None,  # filled from `full` below
        "section_order": ["education", "summary", "experience"],
        "hidden_sections": ["skills", "projects"],
    },
    {
        "name": "sparse",
        "why": "no header, no dates, an entry that is bullets only",
        "resume": {
            "name": "",
            "contact": [],
            "summary": "",
            "skills": [],
            "experience": [{"title": "", "company": "", "location": "", "dates": "", "bullets": ["Shipped it."]}],
            "education": [],
            "certifications": [],
        },
        "section_order": None,
        "hidden_sections": None,
    },
    {
        "name": "unknown-order-keys",
        "why": "a stale saved order naming sections this resume no longer has",
        "resume": {
            "name": "Ada Reyes",
            "contact": ["ada@example.com"],
            "summary": "Backend engineer.",
            "skills": [{"label": "Go", "items": ["gRPC"]}],
            "experience": [],
            "education": [],
            "certifications": [],
        },
        "section_order": ["projects", "certifications", "skills", "nonsense", "summary"],
        "hidden_sections": None,
    },
]
CASES[1]["resume"] = CASES[0]["resume"]
CASES[2]["resume"] = CASES[0]["resume"]


def main() -> None:
    out = []
    for case in CASES:
        normalized = normalize_resume_for_latex(case["resume"])
        layout = case.get("layout") or {}
        out.append({
            "name": case["name"],
            "why": case["why"],
            "resume": case["resume"],
            "normalized": normalized,
            "section_order": case["section_order"],
            "hidden_sections": case["hidden_sections"],
            "plan": resume_plan(normalized, case["section_order"], case["hidden_sections"]),
            "latex_body": build_resume_latex_body(
                case["resume"], case["section_order"], case["hidden_sections"]
            ),
            # The whole compilable document and the height the model predicts
            # for it, so the frontend's parity test can put a real pdflatex
            # compile beside the editor's own flowed height.
            "layout": layout,
            "latex_document": build_resume_latex(
                case["resume"], case["section_order"], case["hidden_sections"],
                margin_vertical_in=layout.get("margin_vertical_in"),
                margin_horizontal_in=layout.get("margin_horizontal_in"),
                font_size_pt=layout.get("font_size_pt"),
                line_spacing=layout.get("line_spacing"),
            ),
            "estimated_body_height_pt": estimate_body_height_pt(
                case["resume"],
                section_order=case["section_order"],
                hidden_sections=case["hidden_sections"],
                font_size_pt=layout.get("font_size_pt", 10.0),
                margin_horizontal_in=layout.get("margin_horizontal_in", 0.55),
                line_spacing=layout.get("line_spacing", 1.0),
            ),
        })
    destination = Path(
        sys.argv[1] if len(sys.argv) > 1 else backend_root / "docs" / "document-plan-fixtures.json"
    )
    destination.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {destination} ({len(out)} cases)")


if __name__ == "__main__":
    main()
