"""Aussehen der Teilnahmeseiten anpassen, ohne ein eigenes Image zu bauen (ADR 0016, #189).

Drei Wege, alle ohne die CSP zu lockern (kein Inline-Style, kein fremder Ursprung):

1. `THEME_NAME`, `THEME_ACCENT`, `THEME_BG`, `THEME_FG`, `THEME_MUTED` aus der Umgebung: Daraus
   baut `tokens_css()` ein Stylesheet, das `theme_tokens` unter `/theme-tokens.css` ausliefert.
2. Der Theme-Ordner `THEME_DIR`: `theme.css` und `logo.*` lädt jede Seite, alles daneben
   (`fonts/`, Bilder) ist unter `/theme/<Pfad>` erreichbar.
3. `THEME_DIR/templates/` steht vor den Templates der App (`settings.TEMPLATES`).

Ohne Angaben und ohne Ordner bleibt alles wie im Image.
"""

import hashlib
import re
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_safe
from django.views.static import serve

# Nur Hex-Farben: Der Wert landet im Stylesheet, also bleibt nichts anderes durch.
HEX_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
NAME_MAX = 60
LOGO_NAMES = ("logo.svg", "logo.png", "logo.webp", "logo.jpg")
# Was der Theme-Ordner ausliefert; alles andere bleibt dort (Hinweise, Entwürfe, Templates).
SERVED = {
    ".css",
    ".js",
    ".svg",
    ".png",
    ".webp",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".woff2",
    ".woff",
}
CACHE_SECONDS = 300
DEFAULT_NAME = "Schwarmstack"


def _colors() -> dict[str, str]:
    return {
        "accent": settings.THEME_ACCENT,
        "bg": settings.THEME_BG,
        "fg": settings.THEME_FG,
        "muted": settings.THEME_MUTED,
    }


def validate() -> None:
    """Falsche Angaben stoppen den Start, damit ein Tippfehler nicht still ein Muster zeigt."""
    for name, value in _colors().items():
        if value and not HEX_COLOR.fullmatch(value):
            raise ImproperlyConfigured(
                f"THEME_{name.upper()}={value!r}: erwartet wird eine Hex-Farbe (#ff5a36 oder #f53)"
            )
    if len(settings.THEME_NAME) > NAME_MAX:
        raise ImproperlyConfigured(f"THEME_NAME ist länger als {NAME_MAX} Zeichen")
    if any(c in settings.THEME_NAME for c in "\r\n"):
        raise ImproperlyConfigured("THEME_NAME darf keinen Zeilenumbruch enthalten")


def _expand(color: str) -> str:
    if len(color) == 4:
        return "#" + "".join(c * 2 for c in color[1:])
    return color


def luminance(color: str) -> float:
    """Relative Helligkeit nach WCAG, 0 (schwarz) bis 1 (weiß)."""
    full = _expand(color)[1:]
    channels = []
    for i in (0, 2, 4):
        c = int(full[i : i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _text_on(color: str) -> str:
    """Schwarz oder Weiß, je nachdem, was auf `color` besser lesbar ist."""
    return "#000" if luminance(color) > 0.179 else "#fff"


def tokens_css() -> str:
    """Stylesheet aus den `THEME_*`-Farben; leer, wenn keine gesetzt ist."""
    c = _colors()
    rules: list[str] = []
    if bg := c["bg"]:
        dark = luminance(bg) < 0.4
        fg = c["fg"] or ("#f2f2f2" if dark else "#111111")
        rules += [
            f"color-scheme:{'dark' if dark else 'light'}",
            f"--bg:{bg}",
            "--sky:none",
            f"--fg:{fg}",
            "--surface:color-mix(in srgb,var(--fg) 6%,var(--bg))",
            "--surface2:color-mix(in srgb,var(--fg) 4%,var(--bg))",
            "--input:color-mix(in srgb,var(--fg) 3%,var(--bg))",
            "--border:color-mix(in srgb,var(--fg) 16%,transparent)",
            "--muted:" + (c["muted"] or "color-mix(in srgb,var(--fg) 62%,var(--bg))"),
        ]
    else:
        if c["fg"]:
            rules.append(f"--fg:{c['fg']}")
        if c["muted"]:
            rules.append(f"--muted:{c['muted']}")
    if accent := c["accent"]:
        rules += [
            f"--accent:{accent}",
            f"--accent-fg:{_text_on(accent)}",
            f"--grad:{accent}",
            f"--grad-text:{accent}",
            f"--link:{accent}",
            f"--soft:color-mix(in srgb,{accent} 14%,transparent)",
            f"--ring:color-mix(in srgb,{accent} 50%,transparent)",
        ]
    if not rules:
        return ""
    return ":root{" + ";".join(rules) + "}\n"


def _versioned(url: str, token: str) -> str:
    return f"{url}?v={token}"


def _file_token(path: Path) -> str:
    return str(int(path.stat().st_mtime))


def context(request) -> dict:
    """Marke, Token-Stylesheet, `theme.css` und Logo für `base.html`."""
    theme_dir = Path(settings.THEME_DIR)
    tokens = tokens_css()
    css = theme_dir / "theme.css"
    logo = next((theme_dir / n for n in LOGO_NAMES if (theme_dir / n).is_file()), None)
    return {
        "theme": {
            "name": settings.THEME_NAME or DEFAULT_NAME,
            "tokens_url": _versioned(
                reverse("theme_tokens"), hashlib.sha256(tokens.encode()).hexdigest()[:10]
            )
            if tokens
            else "",
            "css_url": _versioned(reverse("theme_file", args=[css.name]), _file_token(css))
            if css.is_file()
            else "",
            "logo_url": _versioned(reverse("theme_file", args=[logo.name]), _file_token(logo))
            if logo
            else "",
        }
    }


@require_safe
def theme_tokens(request):
    response = HttpResponse(tokens_css(), content_type="text/css; charset=utf-8")
    response["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    return response


@require_safe
def theme_file(request, path: str):
    """Datei aus dem Theme-Ordner; `serve` weist Pfade aus dem Ordner heraus ab (404)."""
    parts = Path(path).parts
    if not parts or parts[0] == "templates" or Path(path).suffix.lower() not in SERVED:
        raise Http404
    try:
        response = serve(request, path, document_root=settings.THEME_DIR)
    except SuspiciousFileOperation:
        raise Http404 from None
    response["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    return response
