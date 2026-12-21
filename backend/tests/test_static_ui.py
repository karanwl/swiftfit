"""The built UI is served by the same process as the API."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import static_ui


def _app(tmp_path):
    (tmp_path / "index.html").write_text("<h1>home</h1>")
    (tmp_path / "settings").mkdir()
    (tmp_path / "settings" / "index.html").write_text("<h1>settings</h1>")
    (tmp_path / "404.html").write_text("<h1>missing</h1>")
    (tmp_path / "_next" / "static").mkdir(parents=True)
    (tmp_path / "_next" / "static" / "app.js").write_text("1")
    (tmp_path.parent / "secret.txt").write_text("not yours")

    app = FastAPI()

    @app.get("/api/thing")
    def thing():
        return {"ok": True}

    app.add_middleware(static_ui.SecurityHeadersMiddleware)
    assert static_ui.install(app, tmp_path) == tmp_path
    return TestClient(app)


def test_routes_resolve_to_their_exported_pages(tmp_path):
    client = _app(tmp_path)
    assert client.get("/").text == "<h1>home</h1>"
    assert client.get("/settings/").text == "<h1>settings</h1>"
    assert client.get("/settings").text == "<h1>settings</h1>"


def test_api_routes_keep_precedence_and_api_misses_stay_json(tmp_path):
    client = _app(tmp_path)
    assert client.get("/api/thing").json() == {"ok": True}
    missing = client.get("/api/nope")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Not Found"}


def test_an_unknown_page_is_the_ui_404(tmp_path):
    response = _app(tmp_path).get("/nowhere")
    assert response.status_code == 404
    assert "missing" in response.text


def test_no_path_escapes_the_folder(tmp_path):
    response = _app(tmp_path).get("/..%2Fsecret.txt")
    assert "not yours" not in response.text


def test_hashed_assets_cache_forever_and_pages_do_not(tmp_path):
    client = _app(tmp_path)
    assert "immutable" in client.get("/_next/static/app.js").headers["cache-control"]
    assert client.get("/settings/").headers["cache-control"] == "no-cache"


def test_every_response_carries_the_security_headers(tmp_path):
    client = _app(tmp_path)
    for path in ("/", "/api/thing", "/nowhere"):
        headers = client.get(path).headers
        assert headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
