from app.services.resumes.tailoring.rendering.rendering import apply_latex_page_layout, build_resume_latex


def test_line_wrapping_has_one_implementation_shared_with_rich_runs():
    import ast
    import inspect
    from app.services.resumes.tailoring.rendering import document, layout_fit

    tree = ast.parse(inspect.getsource(layout_fit))
    assert sum(isinstance(node, ast.FunctionDef) and node.name == "wrapped_line_count"
               for node in tree.body) == 1
    text = "Built a **reliable** data pipeline"
    width = 75.0
    assert layout_fit.wrapped_line_count(text, width, 10.0) == layout_fit.runs_line_count(
        document.rich_runs(text), width, 10.0,
    )


def test_layout_typography_is_emitted_into_latex():
    latex = build_resume_latex({}, font_size_pt=11.5, line_spacing=1.1)

    assert r"\renewcommand{\baselinestretch}{1.10}" in latex
    assert r"\fontsize{11.5pt}{13.8pt}\selectfont" in latex


def test_layout_typography_is_clamped_to_safe_bounds():
    latex = build_resume_latex({}, font_size_pt=40, line_spacing=0.1)

    # 0.95 since MIN_LINE_SPACING rose from 0.8 (owner's rule, 2026-09-22):
    # the clamp is the floor, so the floor is what an out-of-range request gets.
    assert r"\renewcommand{\baselinestretch}{0.95}" in latex
    assert r"\fontsize{14.0pt}{16.8pt}\selectfont" in latex


def test_layout_patch_preserves_user_document_body_exactly():
    original = build_resume_latex({})
    custom_body = "\nCUSTOM USER EDIT % keep exactly\n\\textbf{Hand edited content}\n"
    original = original.replace(r"\end{document}", custom_body + r"\end{document}")

    updated = apply_latex_page_layout(original, font_size_pt=12, line_spacing=1.3)

    assert custom_body in updated
    assert r"\fontsize{12.0pt}{14.4pt}\selectfont" in updated


def test_quarter_point_font_sizes_survive_into_latex():

    from app.services.resumes.tailoring.rendering.layout_fit import layout_at

    ladder = {layout_at(step / 100)["font_size_pt"] for step in range(101)}
    # MIN_FONT_SIZE_PT rose from 8.0 to 9.5 (owner's rule, 2026-09-21), so the
    # font stage only ever visits 10.0 -> 9.75 -> 9.5 now; 9.25, 8.75 and 8.25
    # are below the floor and were never reachable to begin with.
    assert {9.75} <= ladder, "the one odd quarter still in range is reachable"
    assert not {s for s in ladder if s > 10.0}, "the anchor policy offers nothing above 10pt"
    assert not {s for s in ladder if s < 9.5}, "the floor policy offers nothing below 9.5pt"

    import re

    for size in sorted(ladder):
        latex = build_resume_latex({}, font_size_pt=size)
        match = re.search(r"\\fontsize\{([\d.]+)pt\}\{([\d.]+)pt\}", latex)
        assert match, f"no fontsize emitted for {size}"
        # The number TeX is handed, not the string it is spelled with.
        assert float(match.group(1)) == size, f"{size}pt was typeset as {match.group(1)}pt"
        assert float(match.group(2)) == round(size * 1.2, 2), f"leading wrong for {size}pt"


def test_whole_and_half_point_sizes_render_exactly_as_before():

    assert r"\fontsize{10.0pt}{12.0pt}\selectfont" in build_resume_latex({}, font_size_pt=10)
    # 8.5pt -> 9.5pt (owner's rule, 2026-09-21): MIN_FONT_SIZE_PT rose to 9.5,
    # so 8.5 is now below the floor and would be clamped before reaching
    # here; 9.5 is the smallest half-point size the floor still allows.
    assert r"\fontsize{9.5pt}{11.4pt}\selectfont" in build_resume_latex({}, font_size_pt=9.5)
