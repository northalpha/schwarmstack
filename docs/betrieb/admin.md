# Admin für die Betreiber

Der Admin (Ticket #29) liegt unter `/<ADMIN_PATH>/`, nicht unter `/admin/`. Startseite ist die
Statistik.

## Einstellungen

| Variable | Pflicht | Bedeutung |
| --- | --- | --- |
| `ADMIN_PATH` | in Produktion ja | Pfad des Admin ohne Schrägstriche, z. B. eine zufällige Zeichenfolge. Fehlt er bei `DEBUG=0`, startet die App nicht. Lokal (`DEBUG=1`) ist `betrieb` der Standard. |
| `TRUST_X_FORWARDED_FOR` | nein | Standard bei `DEBUG=0`: an. Die IP für das Rate-Limit kommt dann aus dem letzten Eintrag von `X-Forwarded-For` (Caddy). Nur abschalten, wenn kein Proxy davor steht. |
| `LOGIN_ATTEMPTS_MAX` | nein | Fehlversuche je IP im Zeitfenster, danach Sperre (Standard 5). |
| `LOGIN_ATTEMPTS_WINDOW_SECONDS` | nein | Zeitfenster der Sperre in Sekunden (Standard 900, höchstens 3600). |

Fehlversuche zählt die Datenbank (SQLite), nicht der Cache: gunicorn läuft mit mehreren Prozessen.
Die IP steht nur als HMAC-Hash darin (ADR 0002).

## Betreiber-Konten

Je Betreiber ein eigenes Konto, alle mit denselben Rechten:

```bash
docker compose run --rm app python manage.py createsuperuser
```

Lokal ohne Docker: `uv run python src/manage.py createsuperuser`.

## Was der Admin kann

- **Aktion**: Ende, Nachfrist, Quote, Gesamtgrenze und Höchstgröße ändern. Objekt und Beginn sind
  ab dem Start gesperrt; die Gesamtgrenze darf nicht unter die aktuelle Belegung sinken. Quote
  und Gesamtgrenze stehen in GiB, die Höchstgröße je Master in MiB, wie bei `manage.py campaign`
  (Komma oder Punkt, z. B. `1,5`). Anlegen geht im Admin, solange es noch keine Aktion gibt, oder per `manage.py campaign`;
  Löschen geht nicht (ADR 0004).
- **Submissions**: suchen nach Submission-ID oder Namensnennung, Namensnennung und Setup ändern
  (auch nach dem Ende der Aktion), einzelne Master löschen, Submission löschen, Widerruf der
  Namensnennung vermerken. Eine Namensnennung gibt es nur mit gültiger Einwilligung zur
  Namensnennung: Anonyme Submissions zeigen „anonym“ und bekommen auch nachträglich keinen Namen.
  Mit Einwilligung lässt sich die Namensnennung nicht leeren; soll die Submission anonym werden,
  den Widerruf der Namensnennung vermerken. Er löscht die Namensnennung samt Eintrag in den
  Begleitdateien. Die Einwilligung zur Nutzung im Projekt lässt sich nicht widerrufen: Wer sie
  nicht mehr will, dessen Submission wird gelöscht; die Löschung ist der Nachweis.
- **Belichtungsangaben**: je angenommenem Master über den Link „Belichtungsangaben“ in der
  Submission ändern, auch nach dem Ende der Aktion. Geänderte Werte bekommen die Herkunft
  `manuell`. Für Master, die vor dem Feature hochgeladen wurden, liest
  `docker compose run --rm app python manage.py backfill_exposure` die Header einmal erneut;
  Werte von Hand bleiben dabei unangetastet, und der Befehl lässt sich wiederholen (ADR 0010).
- **Download zur Kontrolle**: einzelne angenommene Master über einen Link, der
  `UPLOAD_LINK_SECONDS` (Standard 15 Minuten) gilt.
- **Protokoll**: jede Änderung, Löschung, jeder Widerruf und Download mit Betreiber und
  Zeitpunkt.

## Export und Löschfrist

Unter *Aktion → Export* (ADR 0008):

- **Vorläufiger Export**: jederzeit das Manifest (`manifest-vorlaeufig.json`) nach heutigem Stand,
  ohne Download-Links. Stichproben weiter über den Download einzelner Master.
- **Endgültiger Export**: genau einmal, frühestens nach Ende der Aktion plus Nachfrist, mit
  Rückfrage. Danach ist alles eingefroren, auch für Betreiber: Angaben und Belichtungsangaben
  lassen sich nicht mehr ändern, Master nicht mehr löschen, die Aktion nicht mehr ändern. Widerruf
  und Löschung bleiben möglich.
- **Links**: Nach dem endgültigen Export stellt jedes Herunterladen von Manifest oder
  Download-Liste neue Links aus, die 7 Tage gelten; jedes Ausstellen steht im Protokoll. Neue
  Links gibt es bis zum Ablauf der Löschfrist.
- **Herunterladen**: `aria2c -i download-liste.txt -d <Ziel>`. Die Liste legt die Dateinamen fest
  (`SW-7K3Q/Ha_3f9c1a2b.xisf`: Submission-ID als Ordner, Kanal, Anfang der Master-ID; der
  Originalname steht nur im Manifest), und aria2c gleicht nach dem Laden die Prüfsumme ab.
- **Manifest**: je Submission die Submission-ID, Namensnennung (nur bei gültiger Einwilligung zur Namensnennung),
  Setup, Anlagezeitpunkt, alle Einwilligungen mit Art, Zeitpunkt, Fassung und Widerruf; je
  angenommenem Master Kanal, Originalname, Größe, Prüfsumme, Dublettenverweis, Zielpfad, Belichtungsangaben (`exposure`: Belichtung je Light, Anzahl, Gesamtbelichtung, Instrument, Teleskop, Erzeuger, Kanal, je Wert mit Herkunft) und (nach
  dem endgültigen Export) Link; dazu das Equipment-Foto als
  `SW-7K3Q/equipment.jpg` (ohne Thumbnail, ohne Prüfsumme). Zusammengeführte Submissions: beim Ziel `merged_from` mit den Quellen (Submission-ID, Zeitpunkte, Einwilligungen wie oben, ohne Namen), die Quelle selbst nur als Alias (`merged_into`). Gelöschte Submissions nur mit Submission-ID und Zeitpunkt. Das Manifest
  ist nach der Löschung der einzige Nachweis der Einwilligungen: aufbewahren.
- **Nachtrag**: Widerruf oder Löschung nach dem endgültigen Export wirkt sofort, wird an der
  Submission vermerkt (bei einer zusammengeführten Quelle am Ziel; `amended_at` im Manifest, Filter „Nachtrag“ in der Liste der Submissions, Liste
  auf der Export-Seite) und per Betriebsmeldung gemeldet, nur mit der Submission-ID. Danach
  lokale Kopien und die Credits-Liste anpassen.
- **Löschfrist**: 30 Tage ab dem endgültigen Export; die restlichen Tage stehen auf der Statistik
  und der Export-Seite. Sieben Tage vorher und nach der Löschung kommt eine Betriebsmeldung. Die
  Löschung (`manage.py delete_after_export`, täglich per Cron) entfernt alle Objekte im Bucket
  außer `sicherungen/`, alle Submissions samt Mastern und Einwilligungen, die Fehlversuche der
  Anmeldung und die Protokolleinträge zu Submissions. Es bleiben die Aktion mit den Zeitpunkten von
  Export und Löschung, ihre Protokolleinträge und die Betreiber-Konten. Den Abbau der Installation
  macht ihr danach von Hand.
- **Standort- und Personendaten in den Mastern** (#62, ADR 0003): Die Master sind byte-genau, ihr
  Dateikopf kann `SITELAT`, `SITELONG`, `OBSGEO-*` und `OBSERVER` enthalten. Schwarmstack liest sie
  nicht (ADR 0010), entfernt sie nicht und erkennt sie nicht; es gibt nur den Hinweis im
  Datenschutzhinweis (ab Fassung `2026-11-25-2`) und auf der Submission-Seite vor dem Upload. Mit
  dem endgültigen Export liegen diese Angaben in euren Kopien; die Löschung nach der Löschfrist
  erreicht sie dort nicht. Ihr gebt die Master also nur weiter, wenn ihr die Header vorher
  bereinigt habt, und löscht Kopien, wenn eine Submission nach dem Export gelöscht wird (Nachtrag).

## Deployment

`ADMIN_PATH` steht als Variable im GitHub-Environment und kommt mit jedem Deploy in die `.env`;
ohne ihn bricht der Deploy-Job ab. Die statischen Dateien des Admin liegen im Image und kommen
über WhiteNoise. Siehe [`deployment.md`](deployment.md).
