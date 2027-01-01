"""Styles, scripts and fonts: all served by us, and all there."""

import csv
import re

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.templating import APP_DIR, STATIC_DIR, asset

FONTS_CSS = (STATIC_DIR / "fonts" / "fonts.css").read_text()


@pytest.fixture(scope="module")
def site() -> TestClient:
    return TestClient(create_app())


def jua_characters() -> set[int]:
    """Every character some Jua file is listed for in fonts.css."""
    found: set[int] = set()
    for face in re.findall(r"@font-face \{(.*?)\}", FONTS_CSS):
        if '"Jua"' not in face:
            continue
        for part in re.search(r"unicode-range: (.*?);", face)[1].split(","):
            first, _, last = part.strip().removeprefix("U+").partition("-")
            found |= set(range(int(first, 16), int(last or first, 16) + 1))
    return found


def test_no_page_loads_anything_from_another_site():
    # The login token is in localStorage, so a script from a hacked CDN could
    # read it; and a CDN would see every visitor.
    for template in sorted((APP_DIR / "templates").glob("*.html")):
        loads = re.findall(
            r"""(?:src|href|action)=["'](?:https?:)?//[^"']+""", template.read_text()
        )
        assert loads == [], template.name
    assert "//" not in re.sub(r"/\*.*?\*/", "", FONTS_CSS, flags=re.S)


def test_every_file_the_page_loads_exists(site: TestClient):
    urls = re.findall(r'(?:src|href)="(/static/[^"]+)"', site.get("/").text)
    assert urls
    for url in urls:
        # app.css is compiled by the Docker build, so it's missing in a fresh clone.
        if not url.startswith("/static/app.css"):
            assert site.get(url).status_code == 200, url


def test_every_font_file_is_served_as_a_font(site: TestClient):
    urls = re.findall(r'url\("(.*?)"\)', FONTS_CSS)
    assert len(urls) == len(set(urls)) == len(list((STATIC_DIR / "fonts").glob("*.woff2")))
    response = site.get(urls[0])
    assert (response.status_code, response.headers["content-type"]) == (200, "font/woff2")


def test_the_label_font_covers_the_whole_vocabulary():
    # A missing syllable would show in another font in the middle of a word.
    with get_settings().vocab_path.open(encoding="utf-8", newline="") as file:
        words = [row["korean"] for row in csv.DictReader(file)]
    covered = jua_characters()
    missing = {char for word in words for char in word if ord(char) not in covered}
    assert missing - {" "} == set()


def test_an_asset_url_changes_with_the_file(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.templating.STATIC_DIR", tmp_path)
    assert asset("app.css") == "/static/app.css"  # not compiled yet: no crash

    (tmp_path / "app.css").write_text("a{}")
    before = asset("app.css")
    (tmp_path / "app.css").write_text("b{}")

    assert before.startswith("/static/app.css?v=") and asset("app.css") != before
