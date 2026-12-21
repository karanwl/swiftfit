"""User LaTeX templates: validated input, escaped content, run layout applied."""
from __future__ import annotations

from app.services.resumes.tailoring.rendering import latex_template as lt

RESUME = {"resume": {
    "name": "Dana & Co_Reyes",
    "summary": "Cut costs by 30% with $ savings #1",
    "experience": [{"title": "Analyst", "company": "Acme", "dates": "2024",
                    "bullets": ["Built \\input{secrets} reports in Excel"]}],
    "section_order": ["summary", "experience"],
}}


def test_example_template_is_valid_and_renders_escaped_body_with_layout():
    assert lt.validate(lt.EXAMPLE_TEMPLATE) == []
    latex = lt.render(lt.EXAMPLE_TEMPLATE, RESUME, margin_vertical_in=0.4,
                      margin_horizontal_in=0.45, font_size_pt=10.5, line_spacing=1.0)
    assert lt.PLACEHOLDER not in latex
    assert r"Dana \& Co\_Reyes" in latex
    assert r"30\%" in latex and r"\$" in latex and r"\#1" in latex
    # User text cannot become a command, even one the template validator bans.
    assert r"\input{secrets}" not in latex
    assert "top=0.4in,bottom=0.4in,left=0.45in,right=0.45in" in latex
    assert "SWIFTFIT-PAGES" in latex
    assert latex.index("SWIFTFIT-PAGES") < latex.index(r"\begin{document}")


def test_optionless_geometry_does_not_clash_with_fitted_margins():
    template = lt.EXAMPLE_TEMPLATE.replace(r"\usepackage[margin=0.5in]{geometry}", r"\usepackage{geometry}")
    latex = lt.render(template, RESUME, margin_vertical_in=0.3, margin_horizontal_in=0.3)
    assert latex.count("{geometry}") == 1
    assert "top=0.3in" in latex


def test_structural_problems_are_reported_plainly():
    assert lt.validate("") == ["The template is empty."]
    problems = " ".join(lt.validate(r"\begin{document}hello\end{document}"))
    assert "documentclass" in problems and lt.PLACEHOLDER in problems
    twice = lt.EXAMPLE_TEMPLATE.replace(lt.PLACEHOLDER, lt.PLACEHOLDER + "\n" + lt.PLACEHOLDER)
    assert "found 2" in " ".join(lt.validate(twice))
    outside = lt.EXAMPLE_TEMPLATE.replace(lt.PLACEHOLDER, "") + "\n" + lt.PLACEHOLDER
    assert "between" in " ".join(lt.validate(outside))
    assert "exceeds" in " ".join(lt.validate(lt.EXAMPLE_TEMPLATE + "%" + "x" * lt.MAX_TEMPLATE_BYTES))


def test_file_shell_and_catcode_commands_are_refused_but_comments_are_ignored():
    for command in (r"\input{x}", r"\immediate\write18{ls}", r"\openout1=x", r"\catcode`\@=11",
                    r"\directlua{os.exit()}", r"\usepackage{shellesc}", r"\include{x}"):
        template = lt.EXAMPLE_TEMPLATE.replace(r"\pagenumbering{gobble}", command)
        assert "unsupported commands" in " ".join(lt.validate(template)), command
    commented = lt.EXAMPLE_TEMPLATE.replace(r"\pagenumbering{gobble}", r"% \input{old-header}")
    assert lt.validate(commented) == []
    assert lt.validate(lt.EXAMPLE_TEMPLATE.replace(r"\pagenumbering{gobble}", r"Save 10\% today")) == []


def test_template_endpoints_validate_store_and_clear(client, register):
    headers, _ = register("template-owner@example.com")
    empty = client.get("/api/workspace/latex-template", headers=headers).json()
    assert empty["has_template"] is False and empty["placeholder"] == lt.PLACEHOLDER
    bad = client.put("/api/workspace/latex-template", headers=headers, json={"template": r"\input{x}"})
    assert bad.status_code == 422 and "documentclass" in bad.json()["detail"]
    saved = client.put("/api/workspace/latex-template", headers=headers,
                       json={"template": lt.EXAMPLE_TEMPLATE})
    assert saved.status_code == 200 and saved.json()["template"] == lt.EXAMPLE_TEMPLATE
    other, _ = register("template-other@example.com")
    assert client.get("/api/workspace/latex-template", headers=other).json()["has_template"] is False
    cleared = client.delete("/api/workspace/latex-template", headers=headers).json()
    assert cleared["has_template"] is False


def test_run_template_render_requires_a_saved_template_and_ownership(client, register, db_sessions):
    from tests.test_layout_is_derived import _completed_run

    headers, user_id = register("template-run@example.com")
    intruder, _ = register("template-intruder@example.com")
    session = db_sessions()
    try:
        _completed_run(session, user_id, run_id="tpl-run")
    finally:
        session.close()
    url = "/api/agent/runs/tpl-run/resume-template.tex"
    # No template: an explicit 404, never a silent fallback to the default design.
    assert client.get(url, headers=headers).status_code == 404
    client.put("/api/workspace/latex-template", headers=headers, json={"template": lt.EXAMPLE_TEMPLATE})
    body = client.get(url, headers=headers).json()
    assert body["latex"].startswith(r"\documentclass") and lt.PLACEHOLDER not in body["latex"]
    assert r"\begin{itemize}" in body["latex"] and body["max_pages"] == 1
    # Another account cannot render this run, even with its own template saved.
    client.put("/api/workspace/latex-template", headers=intruder, json={"template": lt.EXAMPLE_TEMPLATE})
    assert client.get(url, headers=intruder).status_code == 404
