from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.test_api import upload


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(Settings(data_dir=tmp_path / "data"))) as c:
        yield c


def test_empty_home(client) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "No arrays yet" in resp.text


def test_home_lists_arrays(client, day1_archive) -> None:
    upload(client, day1_archive)
    resp = client.get("/")
    assert "VSP One B85 123456" in resp.text
    assert "2026-11-10 23:57" in resp.text


def test_upload_page(client) -> None:
    resp = client.get("/upload")
    assert resp.status_code == 200
    assert 'type="file"' in resp.text and "multiple" in resp.text
    assert "/static/upload.js" in resp.text


def test_array_page(client, day1_archive) -> None:
    upload(client, day1_archive)
    array_id = client.get("/api/arrays").json()[0]["id"]
    assert client.get(f"/arrays/{array_id}").status_code == 200
    assert client.get("/arrays/999").status_code == 404


def test_static_assets(client) -> None:
    for name in ("style.css", "upload.js", "echarts.min.js", "settings.js", "export.js"):
        assert client.get(f"/static/{name}").status_code == 200


def test_array_page_has_view_shell(client, day1_archive) -> None:
    upload(client, day1_archive)
    html = client.get("/arrays/1").text
    for marker in (
        'id="tree"',
        'id="panels"',
        'id="add-panel"',
        'data-preset="24"',
        "echarts.min.js",
        'id="export-all"',  # all panels to one PDF
        "/static/export.js",
    ):
        assert marker in html
    assert 'data-from="2026-11-10T23:57:00"' in html
    assert 'data-topn-threshold="10"' in html


def test_topn_threshold_setting(tmp_path: Path, day1_archive) -> None:
    settings = Settings(data_dir=tmp_path / "data", topn_threshold=25)
    with TestClient(create_app(settings)) as c:
        upload(c, day1_archive)
        assert 'data-topn-threshold="25"' in c.get("/arrays/1").text


def test_tab_bar_on_every_page(client, day1_archive) -> None:
    """The tab bar and tabs.js are on every page; the array page carries its tab name."""
    upload(client, day1_archive)
    for path in ("/", "/upload", "/arrays/1"):
        html = client.get(path).text
        assert 'id="tabbar"' in html and "/static/tabs.js" in html
    assert 'data-array-name="VSP One B85 123456"' in client.get("/arrays/1").text
    assert client.get("/static/tabs.js").status_code == 200


def test_static_links_carry_content_version(client) -> None:
    """A new file content gives a new URL, so browsers never run a stale script after an update."""
    import re

    from app.web import pages

    html = client.get("/upload").text
    m = re.search(r'src="/static/upload\.js\?v=([0-9a-f]{10})"', html)
    assert m, html
    assert client.get(f"/static/upload.js?v={m[1]}").status_code == 200
    assert re.search(r'href="/static/style\.css\?v=[0-9a-f]{10}"', html)
    assert pages.static_url("upload.js") == f"/static/upload.js?v={m[1]}"
