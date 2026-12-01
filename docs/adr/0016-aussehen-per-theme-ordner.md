---
status: accepted
---

# Aussehen per Umgebung, Theme-Ordner und Template-Overrides

Selbsthoster (ADR 0011) konnten Farben, Marke und Schrift der Teilnahmeseiten nur mit einem eigenen Image ändern (#189). Die CSP erlaubt nur den eigenen Ursprung und kein Inline-Skript oder -Style (ADR 0012, #122). Entschieden werden soll, wie Betreiber ihr Aussehen einbringen, ohne dass die CSP aufgeht.

## Entscheidung

Drei Stufen, jede für sich nutzbar. Ohne Angaben und ohne Ordner bleibt die Seite wie im Image.

1. **Umgebung:** `THEME_NAME`, `THEME_ACCENT`, `THEME_BG`, `THEME_FG`, `THEME_MUTED`. Nur Hex-Farben (`#rgb`, `#rrggbb`), ein anderer Wert stoppt den Start (`schwarmstack/theme.py`). Die App baut daraus ein Stylesheet und liefert es unter `/theme-tokens.css` aus, vom eigenen Ursprung.
2. **Theme-Ordner** `THEME_DIR` (Standard `<DATA_DIR>/theme`): `theme.css` lädt jede Seite nach `site.css`, `logo.svg|png|webp|jpg` ersetzt die Marke. Dateien daneben (`fonts/`, Bilder) liefert `/theme/<Pfad>` aus, nur mit Endungen für Stylesheet, Skript, Bild und Schrift; `templates/` und alles außerhalb des Ordners ist 404.
3. **Template-Overrides:** `THEME_DIR/templates/` steht in `TEMPLATES["DIRS"]` vor den Templates der App. `base.html` hat dafür die Blöcke `head`, `header` und `footer`. Ein Override kann mit `{% extends "base.html" %}` das Original erweitern.

Die Tokens aus der Umgebung haben Vorrang vor `site.css`, `theme.css` aus dem Ordner vor beiden.

## Considered Options

- **Externe CSS-URL (`THEME_CSS_URL`).** Würde `style-src` und `font-src` für einen Fremdursprung öffnen; die Betreiber müssten ihm vertrauen. Verworfen.
- **Inline-Style mit den Farben.** Bräuchte `style-src 'unsafe-inline'`. Verworfen, das Stylesheet kommt von der App.
- **Eigenes Image bauen.** Bleibt möglich, ist für ein neues Aussehen aber zu viel.
- **Beliebige CSS-Variablen per Umgebung.** Mehr Freiheit, aber ein freier Wert landet ungeprüft im Stylesheet. Wer mehr will, nimmt den Ordner.

## Consequences

- Templates im Ordner sind Code der Betreiber. Sie sehen alle Variablen der Seite; das ist gewollt und gehört in die Doku (`docs/betrieb/theming.md`).
- Ändert sich ein Block oder Klassenname in `base.html` oder `site.css`, kann ein Override brechen. Die Token-Namen und die Blöcke in `base.html` gelten als stabil, alles andere nicht.
- Der Ordner wird nicht mit Hash ausgeliefert, nur mit `?v=<Änderungszeit>` im Link und 5 Minuten Cache.
- Das Theme der DZVF (Instrument Serif, Orange) liegt als `deploy/themes/dzvf/` im Repository (#191). Es kommt weder ins Release-ZIP noch ins Image; wer es will, kopiert den Ordner.
