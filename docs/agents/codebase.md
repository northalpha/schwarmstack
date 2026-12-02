# Wo was im Code liegt

Django-Projekt unter `src/` (`manage.py` dort), Tests unter `tests/` (pytest aus der Repo-Wurzel).

```text
src/
├── schwarmstack/          # Projekt: Settings (alles aus der Umgebung), URLs, /healthz
│   ├── operator_site.py   # Admin-Site der Betreiber, Startseite = Statistik
│   ├── login_limit.py     # gebremste Anmeldung (Fehlversuche je IP-Hash, höchstens 1 Stunde)
│   ├── security_headers.py # Middleware: strenger CSP, X-Frame-Options, Permissions-Policy (#122)
│   ├── notices.py         # Betriebsmeldungen per Mail an die Betreiber (ADR 0007)
│   ├── theme.py           # Aussehen: THEME_*-Farben als Stylesheet, Theme-Ordner (/theme/…), Logo (ADR 0016)
│   ├── version.py         # laufende Version (Image-Tag) für die Fußzeile, Link ins GitHub-Repo
│   ├── management/commands/einrichten.py  # Einrichtung beim Start: migrieren, Garage, Bucket-CORS, erstes Konto (#142)
│   └── staticfiles.py     # WhiteNoise-Storage
├── submissions/           # Fachmodul: Aktion, Submission, Master, Einwilligung
│   ├── models.py
│   ├── window.py          # Zeitfenster: Stufen der Aktion und Tabelle, was jetzt erlaubt ist (#150)
│   ├── services.py        # Fachverhalten zur Submission: anlegen, Angaben, Löschung; Zusammenführen: merge_preview, merge_submissions (#31)
│   ├── einwilligung.py    # Einwilligung: welche gelten, anlegen, Widerruf samt Folgen, Namensnennung, Equipment-Foto; einziger Schreiber von Consent (#200)
│   ├── nachtrag.py        # Nachtrag nach dem endgültigen Export melden (ADR 0008)
│   ├── protokoll.py       # Akteur (Participant/Operator), Guard je Akteur und Protokoll (#151)
│   ├── handlungen.py      # je Handlung (Löschen, Widerruf, Foto, Namensnennung, Angaben): prüfen, Rückfrage, Meldung für Seite und Admin (#201)
│   ├── masters.py         # Lebenszyklus eines Masters: start (mit Vorab-Prüfung des Headers, #204), sign, finish (mit Ersetzen, Dubletten, Begleitdatei), abort, delete, Aufräumen
│   ├── belegung.py        # Belegung gegen Quote und Gesamtgrenze, aufgegebene Uploads
│   ├── delivery.py        # Auslieferung des Equipment-Fotos für Views und Admin
│   ├── export.py          # Export: Manifest, Download-Liste (aria2c), endgültiger Export
│   ├── deletion.py        # Löschung nach Ablauf der Löschfrist (manage.py delete_after_export)
│   ├── privacy.py         # Datenschutzhinweis je Fassung (templates/submissions/datenschutz/)
│   ├── uploads.py         # Übersicht der Submission-Seite: Zeilen je Master, Uploader zeigen
│   ├── ablage.py          # Schlüsselschema im Speicher und Begleitdateien anstoßen (#154)
│   ├── photos.py          # Equipment-Foto bereinigen: dekodieren, nur Pixel neu schreiben (#82)
│   ├── header.py          # Header einmal lesen und parsen (Whitelist, ADR 0010); Grundlage für validation und exposure (#199)
│   ├── validation.py      # Prüfung der Master auf dem gelesenen Header, Ablehnungskategorien
│   ├── exposure.py        # Belichtungsangaben (ADR 0010): Deutung, Feld + Herkunft, Änderungen
│   ├── access.py          # signiertes Cookie: welche Submissions gehören zu diesem Browser; own_submission
│   ├── views.py, api.py   # Seiten für Teilnehmende / JSON-API für Uppy
│   ├── public.py          # öffentlich ohne Cookie: /zahlen.json (Community-Zahlen, ADR 0009)
│   ├── admin.py           # Admin: Aktion pflegen, Angaben ändern; ruft services auf
│   ├── statistics.py      # Zahlen für die Statistik und die Community-Zahlen
│   └── management/commands/  # campaign.py: die Aktion anlegen/ändern;
│                             # backfill_exposure.py: Belichtungsangaben für Altbestand lesen
│                             # delete_after_export.py: Löschung nach Ablauf der Löschfrist
└── storage/               # Speicher-Modul: Protokoll in __init__.py, Adapter local.py und s3.py, garage.py (Garage einrichten per Admin-API);
                           # local_views.py bildet für Uppy S3 nach (nur lokaler Speicher)
tests/
├── conftest.py, settings_test.py
├── storage_backends.py    # Adapter-Fixtures: lokal, moto, Garage (Garage nur mit scripts/garage.sh)
├── uploads_helper.py      # Upload-Schritte wie der Browser (start, sign, send_parts, finish)
├── admin_helper.py        # Betreiber-Fixtures, Admin-URLs, Formulardaten
├── files.py               # erzeugt XISF/FITS-Testdateien
├── photo_files.py         # erzeugt Equipment-Fotos mit allen Metadaten je Format
└── e2e/                   # E2E-Test im echten Browser gegen Garage
deploy/                    # Compose, Caddy, Skripte für Host und Deploy (docs/betrieb/deployment.md)
├── themes/dzvf/           # mitgeliefertes Theme (Ordner für THEME_DIR), nicht im Release-ZIP und nicht im Image (#191, docs/betrieb/theming.md)
├── self-hosting/          # Self-Hosting ohne Skript: compose.yaml (App, Caddy, einrichten), compose.garage.yaml, .env.example (docs/betrieb/self-hosting.md)
└── demo/                  # Demo-Modus: compose.yaml (App, Caddy, Garage), setup.sh --lokal
scripts/                   # pruefen.sh (alle Prüfungen wie CI), ausnahmen.py (liest `sicherheit-ausnahmen.toml` im Repo-Root: Ausnahmen für Sicherheitsfunde, ADR 0012; `.github/`: Workflows, dependabot.yml, zizmor.yml), self-hosting-test.sh und demo-test.sh (Installer-Test, CI-Job `installer`), garage.sh, glossar.py, changelog.py, codeql.sh (CodeQL lokal wie der CI-Job, ~20 s; Ausnahmen mit Begründung in `codeql-ausnahmen.toml` im Repo-Root);
                           # release.py + image-pruefen.sh: Release-Hilfen (Skill /release, release.yml); image-pruefen.sh prüft auch die Fotobereinigung im Image (image_foto_pruefen.py, ADR 0014);
                           # header_prototyp.py: Wegwerf-Prototyp, zeigt Header roh (Issue #49)
```

Prüfen wie in CI: `scripts/pruefen.sh` (braucht Docker für Garage; ohne: `--schnell`).
In einer Cloud-Sitzung läuft der Docker-Daemon nicht von selbst: `dockerd &>/tmp/dockerd.log &`.
