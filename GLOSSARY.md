# Schwarmstack

Upload-Dienst für ein gemeinsames Astrofotografie-Projekt: Viele Teilnehmende fotografieren dasselbe Objekt und laden ihre Dateien hoch, der Betreiber führt sie zu einem Bild zusammen.

## Language

### Personen

**Teilnehmende** (`participant`):
Eine Person, die über die Projektwebsite kommt und eine Submission anlegt. Hat kein Konto und keine dauerhafte Identität im System.
_Avoid_: Nutzer, User, Kunde, Einreicher

**Betreiber** (`operator`):
Eine der wenigen Personen (derzeit drei), die das Projekt verantworten, Schwarmstack betreiben und am Ende alle Dateien weiterverarbeiten. Nur sie haben Zugang zum Admin, jede mit eigenem Konto; alle haben dieselben Rechte.
_Avoid_: Admin (für die Person), Moderator

### Teilnahme

**Aktion** (`Campaign`):
Das eine, einmalige Gemeinschaftsprojekt, für das Schwarmstack läuft: ein Objekt, ein Zeitraum, feste Grenzen.
_Avoid_: Event, Projekt (für den Datensatz), Kampagne

**Gesamtgrenze** (`global_cap`):
Die Obergrenze für die Gesamtgröße aller Master aller Submissions der Aktion.
_Avoid_: Kapazität, Gesamtquote

**Belegung** (`usage`):
Der belegte Platz: die Größe der angenommenen Master plus die angemeldete Größe laufender Uploads (Reservierung). Wird gegen Quote und Gesamtgrenze gerechnet. Aufgegebene Uploads (älter als 7 Tage) zählen nicht mit, ob sie schon geräumt sind oder nicht.
_Avoid_: Verbrauch, Auslastung

**Projektwebsite**:
Die externe Website des Projekts, auf der Teilnehmende den Link zum Upload finden. Nicht Teil von Schwarmstack.
_Avoid_: Landingpage, Einstiegsseite

**Community-Seite**:
Die externe Seite der Community zum Projekt, die die Community-Zahlen abruft und anzeigt. Wie die Projektwebsite nicht Teil von Schwarmstack.
_Avoid_: Fanseite, Community-Website

**Submission** (`Submission`):
Alles, was eine teilnehmende Person mit einem Setup zur Aktion beiträgt: ihre Angaben und ihre Master. Bleibt bis zum Ende der Aktion offen und ist nur aus dem Browser erreichbar, in dem sie angelegt wurde. Wer mit einem zweiten Setup beiträgt, legt eine weitere Submission an.
_Avoid_: Abgabe, Upload (als Sammelbegriff), Einreichung, Beitrag

**Zusammenführen** (`merged_into`):
Ein Betreiber führt zwei Submissions derselben Person (zweiter Browser) zu einer zusammen, bis zum endgültigen Export. Die **Quelle** geht in das **Ziel** auf: Deren Master gehören danach dem Ziel, das Setup des Ziels gilt, und die Quelle bleibt als **Alias** stehen. Der Browser mit der alten Submission-ID landet auf dem Ziel und arbeitet dort weiter; der Alias zählt nicht als Submission (Statistik, Community-Zahlen, Grenze je Browser). Name und Setup der Quelle werden gelöscht, ihre Einwilligungen bleiben als Nachweis, bis das Ziel gelöscht wird. Die Namensnennung gilt nur, wenn beide Submissions sie erteilt hatten, sonst wird die zusammengeführte Submission anonym. Die Quote des Ziels gilt weiter und bremst nur neue Uploads. Dubletten zwischen beiden löschen den jüngeren Master, das Foto des Ziels geht vor. Die Objekt-Schlüssel behalten die alte Submission-ID; die Begleitdateien nennen das Ziel und die Quellen (`merged_from`). Nicht rückgängig zu machen.
_Avoid_: Abgabe zusammenlegen, mergen, verschmelzen

**Submission-ID** (`reference`):
Ein kurzer, lesbarer Code (z. B. `SW-7K3Q`), der eine Submission eindeutig benennt. Teilnehmende sehen ihn nach dem Anlegen und nennen ihn, wenn sie sich beim Betreiber melden.
_Avoid_: Abgabe-Kennung, Kennung, ID (ohne Bezug), Ticketnummer, Token

**Löschung** (`deleted_at`):
Das endgültige Löschen einer ganzen Submission, durch die Teilnehmenden selbst oder in ihrem Auftrag durch einen Betreiber. Master, Foto, Angaben und Einwilligungen samt Widerruf verschwinden, ohne dass ein Nachweis in Schwarmstack bleibt; es bleiben die Submission-ID, der Zeitpunkt und wer gelöscht hat. Eine gelöschte Submission zählt nicht auf Quote oder Gesamtgrenze und öffnet nicht wieder. Wer die Nutzung im Projekt nicht mehr will, löscht die Submission.
_Avoid_: Rückzug, zurückziehen, Stornierung, Abmeldung

**Ende der Aktion** (`ends_at`):
Der Zeitpunkt, ab dem keine neuen Uploads mehr starten. Begonnene Uploads dürfen noch innerhalb der Nachfrist abschließen; danach ist jede Submission schreibgeschützt.
_Avoid_: Deadline, Schluss

**Nachfrist** (`grace_period`):
Die Zeitspanne nach dem Ende der Aktion (6 Stunden), in der bereits begonnene Uploads noch abgeschlossen werden dürfen.
_Avoid_: Kulanzzeit, Verlängerung

**Unterbrochener Upload** (`interrupted`):
Ein Upload, der begonnen, aber nie fertig gemeldet wurde, etwa weil der Browser geschlossen wurde. Er belegt seine angemeldete Größe, bis er fortgesetzt, abgebrochen oder freigegeben wird: nach 48 Stunden ohne Aktivität bricht ihn die Aufräumung im Speicher ab (#162), nach 7 Tagen zählt ihn die Belegung auch ohne Aufräumung nicht mehr mit. Abbrechen geht bis zum Ende der Nachfrist; fortsetzen nur, wenn der Multipart-Upload im Speicher schon angelegt ist. Gab es in den letzten Minuten noch Anfragen, läuft er vielleicht in einem anderen Fenster weiter.
_Avoid_: hängender Upload, abgebrochener Upload (das ist der Zustand danach)

**Master** (`Master`):
Eine hochgeladene, lineare und unbearbeitete integrierte Bilddatei (XISF oder FITS, 32-Bit-Gleitkomma oder 16-Bit-Ganzzahl) für genau einen Kanal: ein Filterkanal bei Mono-Kameras, ein debayertes RGB-Bild bei Farbkameras.
_Avoid_: Stack, Frame, Rohbild, Upload (für die Datei)

**Ersetzen** (`Master.replaces`):
Einen angenommenen Master durch eine neue Datei desselben Kanals austauschen. Der alte bleibt bestehen, bis der neue die Prüfung bestanden hat, und wird dann gelöscht; scheitert der neue, ändert sich nichts. Auf Quote und Gesamtgrenze zählt nur die Differenz. Geht wie Löschen bis zum Ende der Aktion.
_Avoid_: Überschreiben, Austauschen, Aktualisieren

**Ablage** (`ablage`):
Das Modul, das bestimmt, unter welchem Schlüssel Master, Begleitdatei und Equipment-Foto im Speicher liegen, und die Begleitdatei zu jedem angenommenen Master schreibt. Der Speicher darunter kennt nur Schlüssel.
_Avoid_: Dateiverwaltung, Storage-Layer

**Prüfung** (`validation`):
Die automatische Kontrolle eines Masters nach dem Hochladen auf Format, Zahlenformat (32-Bit-Gleitkomma oder 16-Bit-Ganzzahl) und Form. Ein Master, der sie nicht besteht, wird abgelehnt und gelöscht. Maßgeblich ist die Prüfung nach dem Hochladen; dieselben Regeln laufen vorher schon als Vorab-Prüfung.
_Avoid_: Validierung, Check

**Zahlenformat** (`Category.SAMPLE_FORMAT`, Ticket #210):
Wie die Pixelwerte eines Masters gespeichert sind. Angenommen werden 32-Bit-Gleitkomma und 16-Bit-Ganzzahl (FITS `BITPIX` -32 oder 16, XISF `sampleFormat` Float32 oder UInt16), etwa native Master aus der DwarfLab-App. Eine Ablehnung deswegen zählt als „falsches Zahlenformat“.
_Avoid_: Bittiefe, Datentyp

**Vorab-Prüfung** (`masters.start`, Ticket #204):
Die Prüfung auf dem Anfang der Datei, den der Browser beim Start eines Uploads mitschickt, auch beim Ersetzen. Fällt eine Datei durch, startet ihr Upload gar nicht: kein Master, keine Reservierung, derselbe Grund wie nach dem Hochladen. Sie ist Komfort; der Browser kann einen anderen Anfang schicken, als er hochlädt.
_Avoid_: Vorprüfung, Pre-Check

**Vorab-Ablehnung** (`EarlyRejection`):
Ein Start, dessen Datei die Vorab-Prüfung nicht besteht. Es gibt keinen Master dazu; die Statistik zählt sie nur nach Kategorie, getrennt von abgelehnten Mastern. Gezählt werden Versuche: Wer dieselbe Datei zweimal wählt, zählt zweimal.
_Avoid_: abgelehnter Master (der wurde hochgeladen)

**Kanal** (`channel`):
Der Filter- bzw. Farbkanal, den ein Master abbildet, z. B. L, R, G, B, Hα, OIII, SII, IR oder RGB. Teilnehmende wählen ihn beim Hochladen; nennt der Filtername im Header (`FILTER`) bei einem Master mit einer Ebene eindeutig einen anderen Kanal, schlägt Schwarmstack ihn vor, und Teilnehmende übernehmen ihn oder lassen es. Die Herkunft (`manuell`, `header`) wird festgehalten.
_Avoid_: Filter (für den Kanal des Masters), Band

**Namensnennung** (`credit_name`):
Der Name, unter dem Teilnehmende im Projekt genannt werden wollen. Gibt es nur zusammen mit der Einwilligung zur Namensnennung; ohne sie bleibt die Submission anonym und nur über ihre Submission-ID erkennbar. Teilnehmende können sie bis zum Ende der Aktion selbst ändern und nachträglich erlauben.
_Avoid_: Nennung, Anzeigename, Credit, Pseudonym, Bildnachweis

**Einwilligung** (`Consent`):
Eine einzelne, ausdrücklich erteilte Erlaubnis der Teilnehmenden, z. B. zur Nutzung im Projekt oder zur Namensnennung. Je Zweck gilt höchstens eine; nach einem Widerruf kann bis zum Ende der Aktion eine neue erteilt werden, die widerrufene bleibt als Nachweis stehen, bis die Submission gelöscht wird (dann verschwinden alle Einwilligungen).
_Avoid_: Zustimmung, Opt-in

**Widerruf** (`revoked_at`):
Die Rücknahme der Einwilligung zur Namensnennung oder zum Equipment-Foto. Die Namensnennung geht jederzeit, auch nach dem Ende der Aktion; das Foto widerrufen Teilnehmende, indem sie es löschen (bis zum Ende der Aktion), die Betreiber im Auftrag. Die Einwilligung bleibt mit dem Zeitpunkt des Widerrufs stehen, damit nachweisbar ist, was wann galt; die Namensnennung wird gelöscht und die Submission anonym, Foto und Thumbnail sind sofort weg. Die Nutzung im Projekt lässt sich nicht widerrufen: Wer sie nicht mehr will, löscht die Submission, und mit ihr verschwinden alle Einwilligungen samt Widerruf. Dauerhafter Nachweis ist dann allein das Manifest des Exports.
_Avoid_: Kündigung, Opt-out

**Datenschutzhinweis**:
Der Text in Schwarmstack, der erklärt, wer was wie lange verarbeitet; verantwortliche Stelle und Hoster stehen nicht im Code, sondern kommen aus den Einstellungen (`OPERATOR_*`, `HOSTER_*`), bei der DZVF-Instanz ist es die DZVF. Es gibt ihn in Fassungen, und jede Einwilligung hält fest, auf welche Fassung sie sich bezieht.
_Avoid_: Datenschutzerklärung, Privacy Policy

**Verantwortliche Stelle** (`OPERATOR_NAME`):
Die Organisation, die im Datenschutzhinweis als Verantwortliche genannt wird (bei der DZVF-Instanz die DZVF). Nicht zu verwechseln mit den **Betreibern**, den Personen.
_Avoid_: Betreiber (für die Organisation)

**Hoster** (`HOSTER_NAME`):
Der Anbieter von Server und Speicher, der im Datenschutzhinweis als Auftragsverarbeiter genannt wird.

**Fassung des Hinweistextes** (`Consent.text_version`):
Die Fassung des Datenschutzhinweises, auf die sich eine Einwilligung bezieht; sie wird mit der Einwilligung gespeichert, damit nachweisbar ist, was die Person gesehen hat. Die aktuelle Fassung steht in `CONSENT_TEXT_VERSION`, zu jeder Fassung gibt es einen eigenen Datenschutzhinweis. Wechselt sie, gilt für neue Einwilligungen die neue; schon erteilte behalten ihre.
_Avoid_: Version, Hinweisversion

**Equipment-Foto**:
Ein optionales Foto der Ausrüstung, das Teilnehmende ihrer Submission beilegen können, beim Anlegen oder jederzeit später in „Angaben ändern“ (bis zum Ende der Aktion). Kein Master. Es braucht eine eigene, aktiv erteilte Einwilligung; wer das Foto löscht, widerruft sie. Der Server dekodiert das Foto und schreibt nur die Pixel neu (JPEG): Alle Metadaten, vor allem der Standort, werden entfernt, das Original wird nie gespeichert. Aus dem bereinigten Foto entsteht ein **Thumbnail** für die Seitenleiste der Submission-Seite. Foto und Thumbnail liefert nur die App aus, nie ein öffentlicher Link; die Betreiber sehen sie im Admin, das Foto auch im Export.
_Avoid_: Setup-Bild

**Quote** (`quota`):
Die Obergrenze für die Gesamtgröße aller Master einer Submission.
_Avoid_: Kontingent, Limit (ohne Bezug)

### Auswertung

**Admin**:
Die Oberfläche nur für Betreiber, mit eigenem Konto je Betreiber: Statistik, Aktion pflegen, Submissions und Master ansehen und im Auftrag der Teilnehmenden ändern. Jeder Eingriff steht im Protokoll.
_Avoid_: Backend, Dashboard

**Statistik**:
Der Stand der Aktion für die Betreiber, Startseite des Admin: Submissions, Master je Zustand und Kanal, Belegung, Dubletten, Ablehnungen nach Kategorie und der Verlauf je Tag. Zählt Submissions, nie Personen; nicht öffentlich. Öffentlich sind nur die Community-Zahlen.
_Avoid_: Auswertung (für die Seite), Reporting

**Community-Zahlen**:
Die wenigen Summen zur Aktion, die Schwarmstack öffentlich als JSON ausgibt, damit die Community-Seite sie anzeigen kann: Submissions, angenommene Master und ihre Datenmenge, dazu die aufsummierten Lights und die Gesamtbelichtung. Nur aggregierte Summen, nie Namen, Submission-IDs oder einzelne Submissions.
_Avoid_: öffentliche Statistik, Live-Zahlen

**Export**:
Die Übergabe aller Master und Equipment-Fotos an den Betreiber: ein Manifest und je Master und je Foto ein zeitlich begrenzter Download-Link (das Thumbnail gehört nicht dazu), gesammelt auch als **Download-Liste** für `aria2c` mit Zielpfad und Prüfsumme. Ein **vorläufiger Export** ist jederzeit möglich, enthält aber nur das Manifest ohne Links. Den **endgültigen Export** gibt es genau einmal, frühestens nach Ende der Aktion plus Nachfrist; er friert alle Submissions ein, auch für Betreiber, und startet die Löschfrist.
_Avoid_: Download (für den Gesamtvorgang), Archiv, Paket

**Manifest**:
Die Liste aller Submissions und ihrer Master mit Angaben, Belichtungsangaben je Master, Einwilligungen und Prüfsummen, die zum Export gehört. Einzige Quelle für die öffentliche Namensnennung, denn Schwarmstack selbst zeigt nichts öffentlich an außer den Community-Zahlen, reinen Summen ohne Namen, Submission-IDs oder einzelne Submissions; nach Ablauf der Löschfrist auch der einzige Nachweis der Einwilligungen, bei einem Ziel einer Zusammenführung auch der seiner Quellen (`merged_from`, ohne deren Namen).
_Avoid_: Index, Übersicht

**Löschfrist**:
Die Zeitspanne nach dem endgültigen Export (30 Tage), nach der Schwarmstack alle Master, Begleitdateien, Equipment-Fotos und Angaben löscht. Danach wird die Installation abgebaut; die Sicherungen laufen nach weiteren 14 Tagen aus.
_Avoid_: Aufbewahrungsfrist, Retention, Löschfristen (Mehrzahl)

**Akteur** (`Participant`, `Operator`):
Wer eine Operation an einer Submission auslöst: Teilnehmende oder ein Betreiber. Teilnehmende sind nur eine Rollenmarke ohne Identität (ADR 0002), ein Betreiber trägt sein Konto. Jede Operation kennt den Akteur, prüft das Zeitfenster selbst und schreibt das **Protokoll** selbst; im Protokoll stehen Teilnehmende als „durch Teilnehmende“, ohne Person.
_Avoid_: Benutzer, Aufrufer

**Handlung** (`handlungen`):
Was ein **Akteur** auf der Submission-Seite oder im Admin auslöst: Master löschen, Submission löschen, Equipment-Foto löschen oder hinzufügen, Widerruf, Namensnennung erlauben, Angaben ändern. Je Handlung steht einmal, ob sie jetzt geht (und warum nicht), wie vorher nachgefragt und was danach gemeldet wird; Texte je Akteur (Teilnehmende per Du, Betreiber neutral).
_Avoid_: Aktion (das ist die **Aktion**), Use Case

**Protokoll** (`LogEntry`):
Die Liste aller Änderungen an Submissions und Mastern, im Admin einsehbar. Jeder Eintrag nennt den Betreiber oder „durch Teilnehmende“; vollständig ist es, weil die Operation es schreibt, nicht ihr Aufrufer.

**Nachtrag** (`amended_at`):
Ein Widerruf oder eine Löschung, die nach dem endgültigen Export eingeht. Der Nachtrag wirkt in Schwarmstack sofort und wird den Betreibern als Änderung am bereits übergebenen Export gemeldet, damit sie ihre Kopien anpassen. Betrifft er eine zusammengeführte Quelle, steht er am Ziel, wie auch ihre Einwilligungen im Manifest.
_Avoid_: Korrektur, Änderung (ohne Bezug)

**Betriebsmeldung** (`notices`):
Eine Mail von Schwarmstack an die Betreiber über den Betrieb, etwa ein Nachtrag oder der nahende Ablauf der Löschfrist (ADR 0007). Enthält keine Angaben von Teilnehmenden, höchstens die Submission-ID.
_Avoid_: Benachrichtigung, Alert

**Prüfsumme** (`sha256`):
Die SHA-256 eines Masters, vom Browser der Teilnehmenden beim Hochladen berechnet und gemeldet. Nicht vom Server bestätigt.
_Avoid_: Hash (ohne Bezug), ETag

**Belichtungsangaben** (`exposure`):
Die technischen Aufnahmeangaben eines Masters: Belichtung pro Light, Anzahl Lights, Gesamtbelichtung, Instrument und Teleskop. Werden beim Abschluss des Uploads aus einer festen Auswahl von Header-Schlüsseln gelesen und können von den Teilnehmenden bis zum Ende der Aktion ergänzt werden. Jeder Wert trägt seine Herkunft: aus dem Header, berechnet oder von Hand. Standort- und Personendaten gehören nie dazu.
_Avoid_: Metadaten, Aufnahmedaten, Header (für die Werte)

**Erzeuger** (`creator`):
Das Programm oder Gerät, das einen Master geschrieben hat, aus `XISF:CreatorApplication`, `PROGRAM`, `SWCREATE` oder `ORIGIN` (in dieser Reihenfolge). Bestimmt, wie `EXPTIME` zu deuten ist (Gesamtzeit oder pro Light).
_Avoid_: Software, Hersteller

**Dublette** (`duplicate_of`):
Ein Master, dessen Prüfsumme schon in einer anderen Submission vorkommt. Wird angenommen und markiert; in derselben Submission wird dieselbe Datei abgelehnt.
_Avoid_: Kopie, doppelter Upload

### Betrieb

**Self-Hosting**:
Schwarmstack auf eigener Hardware betreiben, egal wo: App und Caddy per `docker compose up` und ausgefüllter `.env` aus `deploy/self-hosting/`, mit Zertifikat, ohne Skript und ohne GitHub-Deployment (ADR 0011). Der Speicher ist ein externer S3-Dienst oder Garage auf demselben Server. Gedacht für andere Betreiber; wie die DZVF-Instanz ausgerollt wird, steht in `docs/betrieb/deployment.md`.
_Avoid_: Selbstbetrieb, Eigenbetrieb

**Theme** (`THEME_*`, `THEME_DIR`):
Das Aussehen einer Instanz, das Betreiber ohne eigenes Image ändern: Farben und Name aus der `.env`, ein Ordner mit `theme.css`, Logo, Schriften und eigenen Templates (ADR 0016, `docs/betrieb/theming.md`). Ohne Angaben sieht die Seite aus wie im Image.
_Avoid_: Skin, Look, Design (für den Ordner)

**Demo-Modus** (`--lokal`):
Der Weg, Schwarmstack nur auszuprobieren (`deploy/demo/setup.sh --lokal`): alles auf `localhost`, ohne Zertifikat, mit Demo-Angaben, nur zum Ausprobieren und nicht für Teilnehmerdaten. Eine Betriebsart des Self-Hostings, kein eigener Betrieb. Wer es ausprobiert, bekommt keinen Rollennamen: Es ist eine Person, die Schwarmstack ausprobiert, und kein Fachbegriff.
_Avoid_: Probemodus, Probierer, Testmodus
