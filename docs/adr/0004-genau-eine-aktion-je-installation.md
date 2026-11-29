# Genau eine Aktion je Installation

Schwarmstack bedient genau eine, einmalige Aktion (ein Objekt, ein Zeitraum). Es gibt kein Event-Modell mit mehreren parallelen Aktionen; Zeitraum, erlaubte Herkunft und Grenzen sind ein einziger Datensatz. Das hält Modell, Admin und Tests klein; eine weitere Aktion bedeutet eine neue Installation.

## Ergänzung (#142)

Der Admin darf die Aktion anlegen, solange es noch keine gibt. So braucht das Self-Hosting weder Umgebungsvariablen für die Aktion noch einen Befehl auf dem Server. Ist sie angelegt, geht das Anlegen nicht mehr, und Löschen geht nie; `manage.py campaign` bleibt als zweiter Weg.

## Considered Options

- **Mehrere Events mit Slug und je eigenen Einstellungen** (erster Ansatz): verworfen, weil nur ein einmaliges Projekt geplant ist.
