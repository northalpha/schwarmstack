"""Theme dzvf (#191): liegt im Repo, wirkt als Theme-Ordner, landet nicht im Release."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
THEME = ROOT / "deploy" / "themes" / "dzvf"

pytestmark = pytest.mark.django_db


@pytest.fixture
def dzvf(settings):
    settings.THEME_DIR = THEME
    # Templates des Ordners stehen vor denen der App (wie settings.py es beim Start setzt).
    vorher = settings.TEMPLATES[0]
    settings.TEMPLATES = [{**vorher, "DIRS": [THEME / "templates", *vorher["DIRS"]]}]
    return THEME


def test_teilnahmeseite_im_theme(client, campaign, dzvf):
    html = client.get("/").content.decode()
    assert "/theme/theme.css?v=" in html
    assert 'class="sec-label">05 · Mitmachen' in html
    assert "<em>" in html  # Akzentwort kursiv
    assert 'aria-controls="menu"' in html
    assert "/theme/menu.js" in html
    assert "namensnennung.js" in html  # Skripte der Seite bleiben erhalten


@pytest.mark.parametrize("seite", ["/", "/datenschutz/"])
def test_kein_inline_skript_und_kein_inline_style(client, campaign, dzvf, seite):
    html = client.get(seite).content.decode()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert " style=" not in html
    assert not re.search(r"https?://(?!www\.w3\.org)", re.sub(r'href="https?://[^"]*"', "", html))


@pytest.mark.parametrize(
    "pfad", ["theme.css", "menu.js", "logo.svg", "fonts/instrument-serif-latin.woff2"]
)
def test_dateien_werden_ausgeliefert(client, dzvf, pfad):
    assert client.get(f"/theme/{pfad}").status_code == 200


def test_css_laedt_nur_lokale_dateien_und_beachtet_reduced_motion():
    css = (THEME / "theme.css").read_text()
    assert "prefers-reduced-motion" in css
    assert "http" not in css
    for pfad in re.findall(r'url\("([^"]+)"\)', css):
        assert (THEME / pfad).is_file(), pfad


def test_jede_schrift_hat_ihre_lizenz():
    assert (THEME / "fonts" / "LICENSE-instrument-serif.txt").is_file()
    assert (THEME / "fonts" / "LICENSE-inter.txt").is_file()


def test_theme_kommt_weder_ins_release_noch_ins_image():
    """Entscheidung zu #191: Das Theme bleibt im Repo, es ist nicht Teil von ZIP und Image."""
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "themes" not in release and "dzvf" not in release
    assert "deploy" in (ROOT / ".dockerignore").read_text().split()
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert not re.search(r"^COPY .*deploy", dockerfile, re.M)
