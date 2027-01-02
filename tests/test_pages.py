import re

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.images import MAX_UPLOAD_BYTES
from app.templating import APP_DIR, STATIC_DIR, templates

APP_JS = (STATIC_DIR / "app.js").read_text()


def test_index_serves_the_upload_page_without_login():
    client = TestClient(create_app())

    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    # The page's upload forms must post to the JSON API route, not a page-only copy.
    assert response.text.count('hx-post="/cards/from-photo"') == 2
    assert 'id="auth-form"' in response.text


def test_pages_are_not_in_the_api_docs():
    client = TestClient(create_app())

    assert "/" not in client.get("/openapi.json").json()["paths"]


def test_listen_buttons_are_read_aloud_in_korean():
    # One page-level handler serves every [data-speak] button, and the buttons stay
    # hidden until a Korean voice is found.
    assert "speechSynthesis" in APP_JS and '"ko-KR"' in APP_JS
    assert "body:not(.can-speak) [data-speak]" in (APP_DIR / "styles" / "app.css").read_text()


def test_the_camera_and_the_gallery_each_have_their_own_input():
    page = TestClient(create_app()).get("/").text
    today = (APP_DIR / "templates" / "_today.html").read_text()

    # `capture` opens the camera directly but hides the gallery, so exactly one has it.
    inputs = re.findall(r'<input name="file"[^>]*>', page)
    assert ["capture=" in tag for tag in inputs] == [True, False]
    for source in ("camera", "gallery"):
        assert f'id="photo-{source}"' in page and f'data-photo="{source}"' in page + today
    # The browser refuses a photo the server would refuse, before uploading it.
    assert page.count(f'data-max-bytes="{MAX_UPLOAD_BYTES}"') == 2


def test_every_link_between_screens_leads_to_one():
    screens = set(re.findall(r'"(\w+)"', re.search(r"const SCREENS = \{(.*?)\};", APP_JS, re.S)[1]))
    page = TestClient(create_app()).get("/").text
    markup = page + "".join(path.read_text() for path in (APP_DIR / "templates").glob("_*.html"))

    # "#today", or "#card/12" for one card.
    links = set(re.findall(r'href="#(\w+)["/]', markup))
    assert links and links <= screens
    # An element with a screen's name as its id would make the browser scroll to it.
    assert screens.isdisjoint(re.findall(r'\bid="([^"]+)"', markup))


def test_the_script_only_looks_up_elements_the_page_has():
    page = TestClient(create_app()).get("/").text

    wanted = set(re.findall(r'\$\("([\w-]+)"\)', APP_JS))
    assert wanted and wanted <= set(re.findall(r'\bid="([^"]+)"', page))


def test_listen_button_escapes_the_text():
    speak = templates.env.get_template("_speak.html").module.speak

    html = str(speak('그는 "안녕" <b>', "Listen to the sentence"))

    assert 'data-speak="그는 &#34;안녕&#34; &lt;b&gt;"' in html
    assert 'type="button"' in html and 'aria-label="Listen to the sentence"' in html


def test_production_hides_the_api_docs(monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.main import create_app

    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
    finally:
        get_settings.cache_clear()

    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
    assert client.get("/health").status_code == 200
