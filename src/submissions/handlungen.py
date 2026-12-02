"""Handlungen der Teilnehmenden und Betreiber: je Handlung an einer Stelle, ob sie geht, warum
nicht, wie vorher nachgefragt wird und was danach gemeldet wird (Issue #201).

Eine Handlung ist Master löschen, Submission löschen, Equipment-Foto löschen oder hinzufügen,
Widerruf, Namensnennung erlauben oder Angaben ändern. Submission-Seite (`views`) und Admin rendern
nur, was die Handlung sagt:

- `pruefen(akteur, ziel)`: wirft `window.NotAllowed` mit dem Grund, wenn sie jetzt nicht geht,
  oder `Gegenstandslos`, wenn es nichts gibt, worauf sie wirkt (kein Foto, schon erteilt, …).
  `erlaubt` ist dasselbe als Wahrheitswert, etwa um einen Link zu zeigen.
- `rueckfrage(akteur, ziel)`: Titel, Frage, Details und Knopf der Rückfrage; Teilnehmende per
  Du, Betreiber neutral. Handlungen mit eigenem Formular haben keine.
- `ausfuehren(akteur, ziel, **eingaben)`: prüft, führt die Operation aus `services`, `masters`
  oder `einwilligung` aus und gibt die Meldung zurück (`None`: nichts zu melden).

Das Zeitfenster entscheidet weiter `window`, über `protokoll` je Akteur; die Operationen prüfen
es unter ihrer Sperre noch einmal, falls die Aktion zwischen Prüfen und Ausführen endet.
"""

from dataclasses import dataclass

from django.template.defaultfilters import filesizeformat

from . import einwilligung, masters, services, window
from .models import Consent, Master, Submission
from .photos import CleanPhoto
from .protokoll import Actor, Participant, require_change, require_deletion


class Gegenstandslos(Exception):
    """Es gibt nichts, worauf die Handlung wirkt: kein Foto, keine widerrufbare Einwilligung, ein
    Master, der sich nicht löschen lässt, eine zusammengeführte Quelle."""


@dataclass(frozen=True)
class Rueckfrage:
    titel: str
    frage: str
    knopf: str
    details: tuple[str, ...] = ()


def _teilnehmende(akteur: Actor) -> bool:
    return isinstance(akteur, Participant)


def _nur_teilnehmende(akteur: Actor, name: str) -> None:
    if not _teilnehmende(akteur):
        raise ValueError(f"{name} ist Sache der Teilnehmenden.")


class Handlung:
    name = ""

    def pruefen(self, akteur: Actor, ziel) -> None:
        raise NotImplementedError

    def erlaubt(self, akteur: Actor, ziel) -> bool:
        try:
            self.pruefen(akteur, ziel)
        except (window.NotAllowed, Gegenstandslos):
            return False
        return True

    def rueckfrage(self, akteur: Actor, ziel) -> Rueckfrage:
        raise NotImplementedError(f"{self.name} fragt nicht nach, sie hat ein Formular.")

    def ausfuehren(self, akteur: Actor, ziel, **eingaben) -> str | None:
        self.pruefen(akteur, ziel)
        return self._ausfuehren(akteur, ziel, **eingaben)

    def _ausfuehren(self, akteur: Actor, ziel, **eingaben) -> str | None:
        raise NotImplementedError

    def __repr__(self):
        return f"<Handlung {self.name}>"


_LOESCHEN = "Ja, löschen"


class _SubmissionLoeschen(Handlung):
    name = "Submission löschen"
    FRAGE = (
        "Alle Master, Angaben und Einwilligungen dieser Submission werden endgültig gelöscht. Es "
        "bleibt nur die Submission-ID. Die Submission lässt sich nicht wieder öffnen."
    )

    def pruefen(self, akteur, submission: Submission):
        if not _teilnehmende(akteur) and submission.is_merged:
            raise Gegenstandslos  # ein Alias hat nichts zu löschen; gelöscht wird das Ziel
        require_deletion(akteur, submission)

    def rueckfrage(self, akteur, submission):
        if _teilnehmende(akteur):
            return Rueckfrage("Submission löschen", self.FRAGE, _LOESCHEN)
        return Rueckfrage(
            f"Submission {submission} löschen",
            self.FRAGE,
            _LOESCHEN,
            tuple(str(m) for m in masters.deletable(submission.masters.all())),
        )

    def _ausfuehren(self, akteur, submission):
        if submission.is_deleted:
            return None
        services.delete_submission(submission, actor=akteur)
        if _teilnehmende(akteur):
            return "Deine Submission wurde gelöscht."
        return f"Submission {submission} wurde gelöscht."


class _MasterLoeschen(Handlung):
    name = "Master löschen"

    def pruefen(self, akteur, master: Master):
        require_change(akteur, master.submission)
        if not masters.is_deletable(master):
            raise Gegenstandslos

    def rueckfrage(self, akteur, master):
        frage = "Dieser Master wird sofort und endgültig gelöscht." + (
            " Der laufende Upload wird abgebrochen."
            if master.state == Master.State.UPLOADING
            else ""
        )
        if _teilnehmende(akteur):
            details = f"{master.get_channel_display()} · {master.original_name}"
            return Rueckfrage("Master löschen", frage, _LOESCHEN, (details,))
        details = " · ".join(
            [
                master.get_channel_display(),
                master.original_name,
                filesizeformat(master.size or master.declared_size),
                master.get_state_display(),
            ]
        )
        return Rueckfrage(f"Master aus {master.submission} löschen", frage, _LOESCHEN, (details,))

    def _ausfuehren(self, akteur, master):
        bezeichnung = masters.label(master)
        masters.delete(master, actor=akteur)
        if _teilnehmende(akteur):
            return f"Der Master {master.original_name} wurde gelöscht."
        return f"Master {bezeichnung} wurde gelöscht."


class _FotoLoeschen(Handlung):
    """Das Foto zu löschen widerruft die Einwilligung zum Foto (`einwilligung.delete_photo`)."""

    name = "Equipment-Foto löschen"

    def pruefen(self, akteur, submission: Submission):
        require_deletion(akteur, submission)
        if submission.photo is None:
            raise Gegenstandslos

    def rueckfrage(self, akteur, submission):
        if _teilnehmende(akteur):
            return Rueckfrage(
                "Equipment-Foto löschen",
                "Das Foto und das Thumbnail werden sofort und endgültig gelöscht. Damit "
                "widerrufst du deine Einwilligung zur Nutzung des Fotos.",
                _LOESCHEN,
            )
        return Rueckfrage(
            f"Equipment-Foto aus {submission} löschen",
            "Foto und Thumbnail werden sofort und endgültig gelöscht. Das widerruft die "
            "Einwilligung zum Foto; sie bleibt mit dem Zeitpunkt des Widerrufs stehen.",
            _LOESCHEN,
        )

    def _ausfuehren(self, akteur, submission):
        einwilligung.delete_photo(submission, actor=akteur)
        if _teilnehmende(akteur):
            return "Dein Equipment-Foto und das Thumbnail sind gelöscht."
        return "Das Equipment-Foto und das Thumbnail wurden gelöscht."


class _FotoHinzufuegen(Handlung):
    """Hinzufügen oder ersetzen, nur durch Teilnehmende; ohne nötige Einwilligung
    `einwilligung.PhotoConsentMissing`."""

    name = "Equipment-Foto hinzufügen"

    def pruefen(self, akteur, submission: Submission):
        _nur_teilnehmende(akteur, self.name)
        require_change(akteur, submission)

    def _ausfuehren(self, akteur, submission, *, photo: CleanPhoto, consent_given: bool):
        ersetzt = einwilligung.add_photo(submission, photo, consent_given=consent_given)
        if ersetzt:
            return "Dein Equipment-Foto wurde ersetzt."
        return "Dein Equipment-Foto wurde gespeichert."


class _Widerruf(Handlung):
    """Widerruf einer Einwilligung (Ziel: `Consent`, oder `None`, wenn keine vorliegt).
    Teilnehmende widerrufen hier die Namensnennung, jederzeit; Betreiber vermerken den Widerruf
    der Namensnennung oder des Equipment-Fotos."""

    name = "Widerruf"

    @staticmethod
    def einwilligung_der_teilnehmenden(submission: Submission) -> Consent | None:
        """Die Einwilligung, die Teilnehmende auf ihrer Seite widerrufen können."""
        return einwilligung.revocable_by_participant(submission)

    def pruefen(self, akteur, consent: Consent | None):
        if consent is None or consent.kind not in einwilligung.REVOCABLE:
            raise Gegenstandslos
        if _teilnehmende(akteur) and (
            consent.kind != Consent.Kind.PUBLISH_CREDIT or consent.submission.is_deleted
        ):
            raise Gegenstandslos

    def rueckfrage(self, akteur, consent):
        submission = consent.submission
        if _teilnehmende(akteur):
            return Rueckfrage(
                "Namensnennung widerrufen",
                "Deine Namensnennung wird gelöscht, die Submission ist danach anonym. Deine "
                "Master bleiben im Projekt.",
                "Ja, widerrufen",
                (f"Namensnennung: {submission.credit_name}",),
            )
        if consent.kind == Consent.Kind.EQUIPMENT_PHOTO:
            frage = (
                "Widerruf der Einwilligung zum Equipment-Foto vermerken? Foto und Thumbnail "
                "werden sofort gelöscht. Die Einwilligung bleibt mit dem Zeitpunkt des Widerrufs "
                "stehen."
            )
        else:
            frage = (
                "Widerruf der Einwilligung zur Namensnennung vermerken? Die Namensnennung wird "
                "gelöscht und aus den Begleitdateien entfernt; die Submission bleibt anonym. Die "
                "Einwilligung bleibt mit dem Zeitpunkt des Widerrufs stehen."
            )
        return Rueckfrage(f"Widerruf für {submission}", frage, "Ja, Widerruf vermerken")

    def _ausfuehren(self, akteur, consent):
        vermerkt = einwilligung.revoke(consent, actor=akteur)
        if _teilnehmende(akteur):
            return "Deine Einwilligung zur Namensnennung ist widerrufen."
        return f"Widerruf ({consent.get_kind_display()}) vermerkt." if vermerkt else None


class _NamensnennungErlauben(Handlung):
    """Erstmals oder nach einem Widerruf, nur durch Teilnehmende bis zum Ende der Aktion."""

    name = "Namensnennung erlauben"

    def pruefen(self, akteur, submission: Submission):
        _nur_teilnehmende(akteur, self.name)
        require_change(akteur, submission)
        if submission.publishes_credit:
            raise Gegenstandslos

    def _ausfuehren(self, akteur, submission, *, credit_name: str):
        einwilligung.grant_credit(submission, credit_name)
        return "Deine Einwilligung zur Namensnennung ist erteilt."


class _AngabenAendern(Handlung):
    """Setup und Namensnennung; Teilnehmende können dabei die Namensnennung widerrufen."""

    name = "Angaben ändern"

    def pruefen(self, akteur, submission: Submission):
        if not _teilnehmende(akteur) and (submission.is_deleted or submission.is_merged):
            raise Gegenstandslos
        require_change(akteur, submission)

    def _ausfuehren(
        self, akteur, submission, *, setup_description, credit_name=None, revoke_credit=False
    ):
        widerruf = revoke_credit and einwilligung.revocable_by_participant(submission) is not None
        services.update_details(
            submission,
            actor=akteur,
            setup_description=setup_description,
            credit_name=credit_name,
            revoke_credit=widerruf,
        )
        if not _teilnehmende(akteur):
            return None  # der Admin meldet das Speichern selbst
        if widerruf:
            return "Deine Einwilligung zur Namensnennung ist widerrufen."
        return "Deine Angaben wurden geändert."


SUBMISSION_LOESCHEN = _SubmissionLoeschen()
MASTER_LOESCHEN = _MasterLoeschen()
FOTO_LOESCHEN = _FotoLoeschen()
FOTO_HINZUFUEGEN = _FotoHinzufuegen()
WIDERRUF = _Widerruf()
NAMENSNENNUNG_ERLAUBEN = _NamensnennungErlauben()
ANGABEN_AENDERN = _AngabenAendern()
