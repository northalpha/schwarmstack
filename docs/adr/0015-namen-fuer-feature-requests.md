---
status: proposed
---

# Namen für Feature Requests nennen Nummer oder Inhalt

Branches der Sessions heißen bisher `claude/<zufallswort>-<zufallswort>-<kennung>` (z. B. `claude/vibrant-newton-lswqzr`). Aus dem Namen ist weder das Issue noch das Feature erkennbar; in Branchlisten, Merge-Commits (`Merge pull request #157 from northalpha/claude/vibrant-newton-lswqzr`) und `git log` muss man jeden PR öffnen. Entschieden werden soll, wie ein Feature Request (Issue, Branch, PR) benannt wird.

## Entscheidung (Vorschlag)

Jeder Name eines Feature Requests enthält die Nummer oder beschreibt das Feature, möglichst beides:

- **PR-Titel:** beschreibt das Feature in einem Satz, ohne Nummer im Text (GitHub hängt `#<PR>` im Merge-Commit selbst an). Das Issue steht im PR-Text als `Closes #<Issue>`.
- **Branch:** `<issue>-<kurz>`, z. B. `150-zeitfenster` (wie schon `changelog.d/150-zeitfenster.md`). Ohne Issue: `<kurz>`, z. B. `demo-modus-admin-hinweis`. Die PR-Nummer gehört nicht in den Branch: Sie existiert erst, wenn der Branch gepusht und der PR angelegt ist.
- **Changelog-Datei:** unverändert `<ticket>-<kurz>.md`.

`<kurz>` ist klein, mit Bindestrichen, höchstens vier Wörter, in der Sprache des Glossars.

## Considered Options

- **A: `<issue>-<kurz>` (empfohlen).** Nummer und Inhalt im Namen; passt zum Changelog; Issue ist vor dem Branch bekannt.
- **B: `<kurz>` allein.** Lesbar, aber ohne Rückweg zum Issue; bei Namensgleichheit Kollisionen.
- **C: `pr-<nr>-<kurz>`.** Die PR-Nummer ist erst nach dem Anlegen bekannt; der Branch müsste umbenannt werden, was den offenen PR schließt. Verworfen.
- **D: `feature/<kurz>-<nr>`.** Präfix bringt nichts, solange alle Branches Feature Requests sind.
- **Zufallsnamen behalten.** Billig, aber der Anlass dieses ADR.

## Consequences

- Die Cloud-Umgebung legt den Branchnamen der Session selbst fest (`claude/<zufallswort>-…`) und erlaubt Pushes nur dorthin. Option A greift dort erst, wenn die Umgebung den Namen vorgibt; bis dahin gilt die Regel für PR-Titel und Changelog, und der Branch bleibt, wie er ist.
- Aus `CLAUDE.md` und `docs/agents/pull-requests.md` wäre die Regel zu verlinken, sobald der ADR angenommen ist.
