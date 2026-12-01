"""Aussehen anpassen: Tokens aus der Umgebung, Theme-Ordner, Template-Overrides (#189, ADR 0016)."""

from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from schwarmstack import settings as einstellungen_im_image
from schwarmstack import theme

pytestmark = pytest.mark.django_db


@pytest.fixture
def ordner(settings, tmp_path):
    settings.THEME_DIR = tmp_path
    return tmp_path


def setze(settings, **werte):
    for name, wert in werte.items():
        setattr(settings, f"THEME_{name.upper()}", wert)


def test_ohne_angaben_bleibt_die_seite_wie_im_image(client, campaign, ordner):
    html = client.get("/").content.decode()
    assert "theme-tokens.css" not in html
    assert "/theme/" not in html
    assert "schwarmstack/mark.svg" in html
    assert 'width="30" height="30">Schwarmstack</p>' in html


def test_name_erscheint_in_kopfzeile_und_titel(client, campaign, ordner, settings):
    setze(settings, name="Mein <Projekt>")
    html = client.get("/").content.decode()
    assert "Mein &lt;Projekt&gt;</p>" in html
    assert "Submission anlegen" in html or "Mein &lt;Projekt&gt;</title>" in html


def test_akzent_wird_als_stylesheet_ausgeliefert(client, campaign, ordner, settings):
    setze(settings, accent="#ff5a36")
    html = client.get("/").content.decode()
    assert 'href="/theme-tokens.css?v=' in html
    css = client.get("/theme-tokens.css")
    assert css["Content-Type"].startswith("text/css")
    text = css.content.decode()
    assert "--accent:#ff5a36" in text
    assert "--accent-fg:#000" in text  # Orange ist hell genug für schwarze Schrift


def test_dunkler_akzent_bekommt_weisse_schrift(settings):
    setze(settings, accent="#5b2f8f")
    assert "--accent-fg:#fff" in theme.tokens_css()


def test_hintergrund_bestimmt_hell_oder_dunkel(settings):
    setze(settings, bg="#050506")
    assert "color-scheme:dark" in theme.tokens_css()
    setze(settings, bg="#fafafa")
    css = theme.tokens_css()
    assert "color-scheme:light" in css
    assert "--fg:#111111" in css
    assert "--sky:none" in css


def test_kurze_hexfarbe(settings):
    setze(settings, accent="#fa0")
    assert "--accent:#fa0" in theme.tokens_css()


def test_ohne_farben_kein_stylesheet(settings):
    assert theme.tokens_css() == ""


@pytest.mark.parametrize(
    "wert", ["red", "#12", "#12345g", "#ff5a36;}body{display:none", "url(x)", "rgb(1,2,3)"]
)
def test_ungueltige_farbe_stoppt_den_start(settings, wert):
    setze(settings, accent=wert)
    with pytest.raises(ImproperlyConfigured, match="THEME_ACCENT"):
        theme.validate()


def test_ungueltiger_name(settings):
    setze(settings, name="x" * 61)
    with pytest.raises(ImproperlyConfigured, match="THEME_NAME"):
        theme.validate()
    setze(settings, name="a\nb")
    with pytest.raises(ImproperlyConfigured, match="THEME_NAME"):
        theme.validate()


def test_theme_css_und_logo_aus_dem_ordner(client, campaign, ordner):
    (ordner / "theme.css").write_text("body { color: red; }")
    (ordner / "logo.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    html = client.get("/").content.decode()
    assert 'href="/theme/theme.css?v=' in html
    assert 'src="/theme/logo.svg?v=' in html
    assert "schwarmstack/mark.svg" not in html
    css = client.get("/theme/theme.css")
    assert css.status_code == 200
    assert b"color: red" in b"".join(css.streaming_content)
    assert "max-age" in css["Cache-Control"]


def test_schriften_im_unterordner(client, ordner):
    (ordner / "fonts").mkdir()
    (ordner / "fonts" / "serif.woff2").write_bytes(b"wOF2")
    assert client.get("/theme/fonts/serif.woff2").status_code == 200


@pytest.mark.parametrize(
    "pfad",
    [
        "../geheim.css",
        "..%2Fgeheim.css",
        "%2e%2e/geheim.css",
        "fonts/../../geheim.css",
        "notizen.txt",
        "templates/base.html",
        "templates/x.css",
        "fehlt.css",
    ],
)
def test_pfade_ausserhalb_oder_unerlaubt_sind_404(client, ordner, pfad):
    (ordner.parent / "geheim.css").write_text("x")
    (ordner / "notizen.txt").write_text("x")
    (ordner / "templates").mkdir()
    (ordner / "templates" / "base.html").write_text("x")
    (ordner / "templates" / "x.css").write_text("x")
    assert client.get(f"/theme/{pfad}").status_code == 404


def test_fehlender_ordner_ist_kein_fehler(client, campaign, settings, tmp_path):
    settings.THEME_DIR = tmp_path / "gibt-es-nicht"
    assert client.get("/").status_code == 200


def test_csp_bleibt_streng(client, campaign, ordner, settings):
    (ordner / "theme.css").write_text("body{}")
    setze(settings, accent="#ff5a36", name="X")
    policy = client.get("/").headers["Content-Security-Policy"]
    assert "unsafe-inline" not in policy
    assert "style-src" not in policy
    assert "default-src 'self'" in policy


def test_templates_aus_dem_ordner_stehen_vor_denen_der_app():
    dirs = einstellungen_im_image.TEMPLATES[0]["DIRS"]
    assert dirs == [Path(einstellungen_im_image.THEME_DIR) / "templates"]
    assert einstellungen_im_image.TEMPLATES[0]["APP_DIRS"] is True


def test_template_override_erweitert_base(client, campaign, settings, tmp_path):
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "base.html").write_text(
        '{% extends "base.html" %}{% block footer %}<footer>EIGENER-FUSS</footer>{% endblock %}'
    )
    settings.TEMPLATES = [
        {
            **settings.TEMPLATES[0],
            "DIRS": [tmp_path / "templates"],
        }
    ]
    html = client.get("/").content.decode()
    assert "EIGENER-FUSS" in html
    assert 'class="brand"' in html  # der Rest von base.html bleibt
