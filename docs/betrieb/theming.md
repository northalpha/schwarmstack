# Aussehen anpassen

Selbsthoster ändern das Aussehen der Teilnahmeseiten ohne eigenes Image (ADR 0016, #189). Die CSP bleibt dabei unverändert: Alles kommt von der App selbst, nichts von einem fremden Ursprung, nichts inline. Ohne Angaben sieht die Seite aus wie im Image.

## 1. Farben und Name in der `.env`

```bash
THEME_NAME=Mein Projekt     # statt „Schwarmstack“ in Kopfzeile und Seitentiteln
THEME_ACCENT=#ff5a36        # Knöpfe, Links, Fokusring
THEME_BG=#050506            # Grundfarbe; Hell oder Dunkel folgt daraus
THEME_FG=#f2f0eb            # Textfarbe (sonst Schwarz oder Weiß passend zu THEME_BG)
THEME_MUTED=#8e8c88         # gedämpfter Text
```

- Farben sind Hex (`#rrggbb` oder `#rgb`). Alles andere stoppt den Start mit einer Meldung, die den Namen nennt.
- Mit `THEME_BG` gilt das Schema fest (kein Wechsel nach Systemeinstellung), der Sternhimmel entfällt, Karten und Ränder werden aus `THEME_BG` und `THEME_FG` abgeleitet.
- Die Schrift auf Knöpfen wird Schwarz oder Weiß, je nachdem, was auf `THEME_ACCENT` lesbar ist.

## 2. Theme-Ordner

Mit der Compose-Datei aus `deploy/self-hosting/` ist das der Ordner `./theme` neben `compose.yaml` (im Container `/data/theme`, nur lesbar). Ohne Compose: `THEME_DIR` setzen.

```text
theme/
├── theme.css        # wird nach site.css und den THEME_*-Farben geladen
├── logo.svg         # ersetzt die Marke in der Kopfzeile (auch logo.png, .webp, .jpg)
├── fonts/           # z. B. serif.woff2, in theme.css per url("fonts/serif.woff2")
└── templates/       # eigene Templates, siehe unten
```

`theme.css` überschreibt Variablen oder Regeln. Die stabilen Variablen stehen oben in [`site.css`](../../src/schwarmstack/static/schwarmstack/site.css) (`--bg`, `--fg`, `--accent`, `--font`, `--font-head`, `--radius`, …):

```css
@font-face { font-family: "Instrument Serif"; src: url("fonts/serif.woff2") format("woff2"); }
:root { --font-head: "Instrument Serif", serif; --radius: 0; }
h1, h2 { font-weight: 400; }
```

Ausgeliefert werden unter `/theme/<Pfad>` nur Dateien mit der Endung `.css`, `.js`, `.svg`, `.png`, `.webp`, `.jpg`, `.jpeg`, `.gif`, `.ico`, `.woff2` oder `.woff`. Der Browser holt sie nach höchstens 5 Minuten neu.

## 3. Eigene Templates

Dateien unter `theme/templates/` ersetzen die der App mit gleichem Namen (z. B. `base.html`, `submissions/entry.html`). Mit `{% extends "base.html" %}` erweitert ein Override das Original, statt es zu ersetzen. `base.html` bietet die Blöcke `head`, `header`, `footer`, `title`, `content` und `scripts`:

```django
{# theme/templates/base.html #}
{% extends "base.html" %}
{% block header %}<header class="top"><a href="https://example.org/">← zurück zum Projekt</a></header>{% endblock %}
{% block footer %}<footer class="version">Ein Projekt von Beispielverein e. V.</footer>{% endblock %}
```

Templates ändern sich erst nach einem Neustart der App (`docker compose restart app`). Ein Override sieht alle Variablen der Seite und kann Seiten brechen: Nach dem Einbau die Teilnahmeseite und den Upload einmal durchgehen. Klassen in `site.css` und Template-Inhalte können sich mit einer neuen Version ändern; stabil sind die Variablennamen und die Blöcke von `base.html`.

## Mitgeliefertes Theme `dzvf`

`deploy/themes/dzvf/` im Repository gibt der Teilnahmeseite das Aussehen von community.dzvf.de (#191): nur dunkel, Instrument Serif (lokal, OFL, Lizenz in `fonts/`) und Inter (kommt mit der App), eckige Karten, Knöpfe als Text mit Unterlinie und Pfeil, rundes Logo, Burger-Menü (`menu.js`, ohne Inline-Skript, mit Tastatur bedienbar, beachtet `prefers-reduced-motion`).

Aktivieren bei der DZVF-Instanz: im GitHub-Environment `DEPLOY_THEME=dzvf` setzen; jeder Deploy kopiert den Ordner nach `/opt/schwarmstack/theme` (Compose bindet ihn als `/data/theme`) und startet die App neu. Ohne die Variable bleibt ein dort liegendes Theme unverändert.

Aktivieren beim Selbsthosten: den Ordner als `theme/` neben die `compose.yaml` kopieren und die App neu starten (`docker compose restart app`).

```bash
cp -r deploy/themes/dzvf ./theme
```

Das Theme ist **nicht** Teil des Release-ZIP und nicht im Image; es liegt nur im Repository (`.dockerignore` schließt `deploy/` aus, das ZIP packt nur die Self-Hosting-Dateien). Hero-Foto und Kreidetafel der Referenz sind Inhalte der DZVF und gehören nicht dazu; die Betreiber legen sie selbst in den Ordner. Das Logo ist eine neutrale Marke; wer das eigene will, ersetzt `logo.svg`.

## Externe Stylesheets

Gibt es nicht (`THEME_CSS_URL` o. Ä.): Ein Stylesheet von einem anderen Ursprung bräuchte eine gelockerte CSP. Die Datei in den Theme-Ordner legen.
