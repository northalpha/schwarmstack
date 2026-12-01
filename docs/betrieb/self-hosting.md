# Self-Hosting

Wer eine eigene Aktion betreiben will, startet Schwarmstack mit Docker Compose und einer ausgefüllten `.env`, ohne Skript und ohne GitHub-Deployment (ADR 0011, #142). Das ist kein Produktversprechen: keine Support-Zusage, Issues sind willkommen. Die Betreiber-Einrichtung der DZVF (Hetzner, GitHub Actions) steht in [`deployment.md`](deployment.md) und ist davon unabhängig. Zum bloßen Ausprobieren gibt es den [Demo-Modus](#demo-modus).

Kein Rechtsrat: Wer Schwarmstack betreibt, ist selbst für Datenschutzhinweis, Einwilligungen und Löschfristen verantwortlich. Die Angaben zur verantwortlichen Stelle liegen bei den Betreibern der Instanz.

## Voraussetzungen

- Ein Server mit Linux, öffentlicher IP und den offenen Ports 80 und 443 (TCP, für HTTP/3 auch UDP 443).
- Docker mit dem Compose-Plugin. Mehr braucht der Host nicht: kein `git`, kein Skript.
- Ein DNS-Eintrag (A, ggf. AAAA) auf den Server für die Domain der Teilnahmeseite, etwa `upload.example.org`. Caddy holt dafür das Zertifikat. Mit Garage (siehe unten) kommt `s3.upload.example.org` dazu.
- Ein S3-Speicher für die Master der Aktion: ein Bucket und ein Zugangsschlüssel bei einem S3-Anbieter, oder Garage auf demselben Server.

## Einrichten

Die Dateien kommen aus dem Release, nie von `main` (dafür gibt es kein veröffentlichtes Image). Am einfachsten ist das ZIP `schwarmstack-self-hosting-vX.Y.Z.zip` von der [Release-Seite](https://github.com/northalpha/schwarmstack/releases); es enthält genau diese Dateien:

| Datei | Inhalt |
|---|---|
| `compose.yaml` | App, Aufgaben-Schleife, Caddy und der Dienst `einrichten` |
| `compose.garage.yaml` | optional: Garage als Speicher auf demselben Server |
| `Caddyfile`, `garage.toml` | feste Konfiguration, nichts davon ist anzupassen |
| `.env.example` | Vorlage für alle Einstellungen |

Alternativ der Ordner `deploy/self-hosting/` im Checkout des Release-Tags (`git clone --branch vX.Y.Z https://github.com/northalpha/schwarmstack.git`).

```bash
cp .env.example .env
```

Dann die `.env` ausfüllen. Jede Zeile in der Vorlage hat einen Kommentar. Die Geheimnisse in der Vorlage sind öffentlich bekannte **Demo-Werte**: Jedes ersetzt man durch einen eigenen Wert, den der Kommentar darüber erzeugt (meist `openssl rand -hex 32`). `einrichten` bricht ab und nennt den Namen, solange noch ein Demo-Wert drinsteht:

| Werte | Bedeutung |
|---|---|
| `DOMAIN` | Domain der Teilnahmeseite |
| `DJANGO_SECRET_KEY`, `ADMIN_PATH` | Geheimnisse; der Admin liegt unter `https://<DOMAIN>/<ADMIN_PATH>/` |
| `ADMIN_USER`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` | das erste Betreiber-Konto (siehe unten) |
| `S3_*` | Adresse, Region, Bucket und Schlüssel des Speichers |
| `OPERATOR_EMAILS` | Adressen für Betriebsmeldungen (Mailserver optional: `EMAIL_*`) |
| `OPERATOR_*`, `HOSTER_*`, `PRIVACY_CONTACT` | Angaben für den Datenschutzhinweis |

Fehlt ein Pflichtwert, bricht Compose ab und nennt ihn. Danach:

```bash
docker compose up -d
```

Der Dienst `einrichten` läuft dabei zuerst und beendet sich wieder. Er migriert die Datenbank, setzt CORS und die Lifecycle-Regel im Bucket (und prüft CORS wie ein Browser) und legt das erste Betreiber-Konto an, solange es noch keinen Betreiber gibt. Erst danach starten `app` und `aufgaben`. Beim ersten Start holt Caddy zuerst das Zertifikat, das kann eine Minute dauern; `docker compose logs einrichten` zeigt, wo es steht. Danach ist die Seite unter `https://<DOMAIN>/` erreichbar.

**Aktion anlegen:** Im Admin unter „Aktion“ (Objekt, Zeitraum und Grenzen). Das geht nur, solange es noch keine gibt (ADR 0004); bis dahin zeigt die Teilnahmeseite „noch nicht bereit“.

**Betreiber-Konto:** Es entsteht aus `ADMIN_USER`, `ADMIN_EMAIL` und `ADMIN_PASSWORD`. Danach ändern diese Werte nichts mehr. `ADMIN_USER` ist in der Vorlage `betreiber`, nicht `admin`; so heißt auch der Benutzername bei der Anmeldung. Das Passwort steht im Klartext in der `.env`; nach dem ersten Start die Zeile `ADMIN_PASSWORD` löschen und das Passwort im Admin ändern. (Eine bessere Lösung steht noch aus, #142.) Weitere Konten: [`admin.md`](admin.md).

### Speicher: externes S3 oder Garage

Standard ist ein **externer S3-Dienst**. Bucket und Schlüssel legt man dort an, die Werte kommen in `S3_ENDPOINT_URL`, `S3_REGION`, `S3_BUCKET`, `S3_ACCESS_KEY_ID` und `S3_SECRET_ACCESS_KEY`. Der Browser lädt die Master direkt dorthin hoch (ADR 0005). Verbietet der Anbieter das Setzen der Bucket-Konfiguration, meldet `einrichten` nur eine Warnung; ob CORS greift, entscheidet der Preflight danach.

**Garage** auf demselben Server braucht keinen Anbieter, dafür einen zweiten DNS-Eintrag `s3.<DOMAIN>` (der Browser lädt direkt zu Garage hoch, Caddy holt auch dafür ein Zertifikat). In der `.env` den Abschnitt „Garage“ einkommentieren: `COMPOSE_FILE=compose.yaml:compose.garage.yaml` nimmt die zweite Compose-Datei dazu, `GARAGE_RPC_SECRET` und `GARAGE_ADMIN_TOKEN` sind Zufallswerte. Als `S3_ACCESS_KEY_ID` taugt `GK` mit 24 Hexzeichen, als `S3_SECRET_ACCESS_KEY` 64 Hexzeichen; Layout, Schlüssel und Bucket legt `einrichten` über die Admin-API von Garage an, sonst ist nichts zu tun. Die Master liegen dann im Docker-Volume `schwarmstack_garage_data`.

## Aussehen anpassen

Farben, Name, Logo, Schriften und eigene Templates ohne eigenes Image: [`theming.md`](theming.md). Dafür liegt ein optionaler Ordner `theme/` neben der `compose.yaml`.

## Wiederholen und Versionswechsel

`docker compose up -d` darf beliebig oft laufen, und `einrichten` ändert beim zweiten Mal nichts: Datenbank, Geheimnisse und Konten bleiben. Ein Versionswechsel ist: die neuen Dateien des Release holen (ZIP oder Checkout), die eigene `.env` behalten, in ihr `IMAGE_TAG` auf den neuen Tag setzen (die neue `.env.example` zeigt, ob Einstellungen dazugekommen sind), dann:

```bash
docker compose pull && docker compose up -d
```

Der Changelog sagt, was eine neue Version ändert; solange die Hauptversion 0 ist, können Minor-Versionen noch etwas brechen. Automatische Updates gibt es nicht.

## Eigene Daten

Alles liegt in benannten Docker-Volumes (Compose-Projekt `schwarmstack`); die Dateien neben der `.env` sind unveränderlich.

| Ort | Inhalt |
|---|---|
| `.env` | Einstellungen und Geheimnisse (nur für den Besitzer lesbar machen: `chmod 600 .env`) |
| Volume `schwarmstack_app_data` | die Datenbank (SQLite, ADR 0006) |
| Volumes `schwarmstack_garage_meta`, `schwarmstack_garage_data` | nur mit Garage: Metadaten und die Master selbst |
| Volume `schwarmstack_caddy_data` | die Zertifikate von Caddy |

## Sichern

Es gibt keine Backup-Skripte, nur diese Befehle (im Ordner mit der `.env`). SQLite sichern, ohne die App anzuhalten (ADR 0006):

```bash
docker compose exec app python -c "import sqlite3; s = sqlite3.connect('/data/db.sqlite3'); d = sqlite3.connect('/data/db-sicherung.sqlite3'); s.backup(d)"
```

Die Sicherung liegt danach im Volume `schwarmstack_app_data` und gehört vom Server weg kopiert:

```bash
docker compose cp app:/data/db-sicherung.sqlite3 .
```

Bei externem S3 sichert der Anbieter die Master. Mit Garage lässt sich das Datenvolume bei angehaltenem Garage konsistent sichern:

```bash
docker compose stop garage && docker run --rm -v schwarmstack_garage_data:/daten:ro -v "$PWD":/sicherung alpine tar -czf /sicherung/garage-sicherung.tar.gz -C /daten . && docker compose start garage
```

Die `.env` gehört ebenfalls in die Sicherung, ohne sie sind die Zugangsdaten zum Speicher weg.

## Was läuft

| Dienst | Aufgabe |
|---|---|
| `einrichten` | einmalig je Start: migrieren, Garage und Bucket-CORS einrichten, erstes Betreiber-Konto (`manage.py einrichten`); beendet sich danach |
| `app` | Schwarmstack (gunicorn) |
| `aufgaben` | täglich die Löschung nach Ablauf der Löschfrist (`delete_after_export`, ADR 0008), stündlich `forget_login_attempts` |
| `caddy` | TLS und Weiterleitung |
| `garage` | nur mit `compose.garage.yaml`: S3-kompatibler Speicher (ADR 0005), über Caddy unter `s3.<domain>` erreichbar |

Die Compose-Datei der Betreiber (`deploy/compose.yaml`) und ihr Caddyfile bleiben unverändert; Einstellungen, die beide betreffen, müssen in beiden Dateien nachgezogen werden.

Logs lesen:

```bash
docker compose logs app
```

## Test in der CI

Der CI-Job `installer` nimmt den Weg wie ein Betreiber: Er füllt die `.env.example` aus (mit Garage, ohne Zertifikat), startet `docker compose up -d` und prüft, dass fehlende Pflichtwerte benannt werden, die Startseite lädt (vor der Aktion „noch nicht bereit“, danach mit Aktion), die Anmeldung im Admin klappt, der Bucket erreichbar ist, CORS den Preflight wie im Browser besteht und ein zweiter Lauf von `einrichten` nichts ändert (`scripts/self-hosting-test.sh`). Dazu läuft der Demo-Modus (`scripts/demo-test.sh`). Der Job läuft bei Änderungen an `deploy/`; der Release-Workflow (`release.yml`) ruft ihn vor dem Veröffentlichen auf (`installer.yml`), schlägt er fehl, gibt es kein Release. Lokal (braucht Docker und freie Ports 80 und 443):

```bash
scripts/self-hosting-test.sh
```

## Demo-Modus

```bash
cd deploy/demo && ./setup.sh --lokal
```

startet alles auf `localhost` ohne Zertifikat und mit Demo-Angaben (Ports 80 und 443 müssen frei sein). Das Image baut `setup.sh` aus dem Checkout, daher läuft die Demo von jedem Stand, auch von `main`, ohne Release-Tag und ohne Registry. Ein neuer Stand ist `git pull && ./setup.sh`. **Nur zum Ausprobieren, nicht für Teilnehmerdaten.**

### Ausprobieren auf dem Mac (Apple Silicon)

Der Demo-Modus läuft auch auf einem Mac mit Apple Silicon (macOS 26 und neuer), ohne Rosetta: Das Image gibt es für `linux/arm64`, Docker holt die passende Variante von selbst. Nötig sind:

- Docker Desktop oder OrbStack, gestartet (`docker info` antwortet), mit dem Compose-Plugin.
- `git` und `curl` (beides bringen die Xcode Command Line Tools mit: `xcode-select --install`).
- Die Ports 80 und 443 frei. Läuft dort schon etwas (zum Beispiel ein lokaler Webserver), bricht Docker beim Start ab.

Dann wie oben. Es braucht keinen Release-Tag, denn `setup.sh` baut das Image aus dem Checkout (beim ersten Start ein, zwei Minuten):

```bash
git clone https://github.com/northalpha/schwarmstack.git
```

```bash
cd schwarmstack/deploy/demo && ./setup.sh --lokal
```

Das Skript läuft mit der bash 3.2 des Macs. Am Ende nennt es die Adressen: die Teilnahmeseite unter <http://localhost/> und den Speicher unter `http://s3.localhost`. Der Browser lädt direkt zu diesem Namen hoch. Chrome, Firefox und Safari lösen `*.localhost` selbst auf, bei anderen Programmen kann der Name unbekannt sein. Am Ende steht in einem Kasten die Anmeldung im Admin: Der Benutzername ist **`betreiber`** (nicht `admin`), das Passwort steht nur in dieser Ausgabe von `setup.sh`.

Aufräumen, wenn alles wieder weg soll:

```bash
docker compose down --volumes
```

```bash
rm -rf .env data
```

`data/` gehört nach dem Lauf dem Benutzer im Image. Lässt es sich nicht löschen, hilft `docker run --rm --user root --entrypoint rm --volume "$PWD:/arbeit" schwarmstack-demo:lokal -rf /arbeit/data`.

Der Demo-Modus hat mit dem Compose-Weg oben nichts gemeinsam: Er liegt unter `deploy/demo/` und nutzt weiter `setup.sh` (mit Garage und eigener Compose-Datei). Ein neuer Weg dafür ist ein eigenes Thema.

Test in der CI: `scripts/demo-test.sh` (siehe oben).
