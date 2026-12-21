from app.services.resumes.tailoring.rendering.pdf_render import render_resume_metrics, render_resume_pdf
from app.services.resumes.tailoring.rendering.pdf_text import fold_resume, fold_text


def _resume(bullet):
    return {
        "name": "A B", "email": "a@b.co", "summary": "Engineer.",
        "experience": [{"title": "Engineer", "company": "X", "dates": "2020 - 2024", "bullets": [bullet]}],
    }


def test_common_model_symbols_fold_to_plain_equivalents():

    assert fold_text("200ms \u2192 120ms") == "200ms -> 120ms"
    assert fold_text("p99 \u2265 2\u00d7 faster") == "p99 >= 2\u00d7 faster"
    assert fold_text("pipe\u200blines\u2011ready\u202fnow") == "pipelines-ready now"
    assert fold_text("\ufb01le \u2212 Dvo\u0159\u00e1k") == "file - Dvor\u00e1k"
    # Already printable text is returned untouched, typographic punctuation included.
    assert fold_text("R\u00e9sum\u00e9 \u2014 \u201cna\u00efve\u201d \u2022 caf\u00e9") == "R\u00e9sum\u00e9 \u2014 \u201cna\u00efve\u201d \u2022 caf\u00e9"


def test_text_with_no_plain_equivalent_is_left_for_the_measurement_to_flag():

    assert fold_text("Shipped \u2713") == "Shipped \u2713"
    metrics = render_resume_metrics(_resume("Shipped \u2713 releases"))
    assert metrics["measurement_supported"] is False
    assert metrics["unsupported_text"][0]["characters"] == ["\u2713"]


def test_a_folded_arrow_no_longer_costs_the_page_its_measurement():
    """Run warning: 'the finished PDF could not be measured' for one model-written arrow."""

    metrics = render_resume_metrics(_resume("Cut latency (200ms \u2192 120ms)"))
    assert metrics["measurement_supported"] is True
    # The download prints the folded text instead of silently dropping the arrow.
    assert b"200ms -> 120ms" in render_resume_pdf(_resume("Cut latency (200ms \u2192 120ms)"))


def test_fold_keeps_the_resume_shape():

    data = {"a": ["x\u2192y", {"b": ("\u2265",)}], "n": 3, "none": None}
    assert fold_resume(data) == {"a": ["x->y", {"b": (">=",)}], "n": 3, "none": None}
