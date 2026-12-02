"""Einwilligung (Glossar „Einwilligung“, „Widerruf“, „Namensnennung“, „Equipment-Foto“): welche
Einwilligungen einer Submission gelten, wie sie entstehen, und was ein Widerruf nach sich zieht.

Das einzige Modul, das `Consent`-Zeilen ändert. Hier steht auch die Regel „Namensnennung nur mit
gültiger Einwilligung“ und das Equipment-Foto, das es nur mit seiner Einwilligung gibt (ADR 0005).
Die Folgen eines Widerrufs trägt das Modul selbst: Foto und Thumbnail löschen, Namensnennung
leeren, Begleitdateien neu schreiben, Nachtrag nach dem Export (ADR 0008), Protokoll.

Drei Arten von Aufrufen:

- Abfragen: `REVOCABLE`, `photo_consent_needed`, `revocable_by_participant`,
  `grantable_by_participant`.
- Vorgänge mit eigener Transaktion und allen Folgen: `revoke`, `grant_credit`, `add_photo`,
  `delete_photo`.
- Schritte in der Transaktion eines Vorgangs aus `services` (Anlegen, Angaben ändern,
  Zusammenführen, Löschung): `grant_at_creation`, `settle_credit`, `merge`, `delete_all`. Was danach
  im Speicher, als Nachtrag und im Protokoll zu tun bleibt, geben sie als `Folgen` zurück; der
  Aufrufer führt sie nach seiner Transaktion aus (`Folgen.ausfuehren`). Die Begleitdateien
  schreiben diese Aufrufer selbst, weil sich bei ihnen auch anderes darin ändert.
"""

import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from storage import StorageError, get_storage

from . import ablage, nachtrag, window
from .models import Consent, EquipmentPhoto, Submission
from .photos import CleanPhoto
from .protokoll import PARTICIPANT, Actor, log, require_deletion
from .window import Action

logger = logging.getLogger(__name__)

# Widerrufen lassen sich die Einwilligungen zur Namensnennung und zum Equipment-Foto. Wer die
# Nutzung im Projekt nicht mehr will, löscht die Submission.
REVOCABLE = (Consent.Kind.PUBLISH_CREDIT, Consent.Kind.EQUIPMENT_PHOTO)


class PhotoConsentMissing(Exception):
    """Zum Hinzufügen fehlt die aktiv erteilte Einwilligung zum Foto."""


# -- Abfragen -------------------------------------------------------------------


def _valid(submission: Submission, kind: Consent.Kind):
    return submission.consents.filter(kind=kind, revoked_at__isnull=True)


def photo_consent_needed(submission: Submission) -> bool:
    """Ob beim Hinzufügen oder Ersetzen eine neue Einwilligung nötig ist: wenn keine gültige
    vorliegt oder sich die Fassung des Hinweistextes seitdem geändert hat."""
    consent = _valid(submission, Consent.Kind.EQUIPMENT_PHOTO).first()
    return consent is None or consent.text_version != settings.CONSENT_TEXT_VERSION


def revocable_by_participant(submission: Submission) -> Consent | None:
    """Die Einwilligung zur Namensnennung, die Teilnehmende selbst widerrufen dürfen.

    Der Widerruf geht jederzeit, auch in der Nachfrist und nach dem Ende der Aktion
    (DSGVO Art. 7 Abs. 3); nach einer Löschung gibt es nichts mehr zu widerrufen.
    """
    if submission.is_deleted:
        return None
    return _valid(submission, Consent.Kind.PUBLISH_CREDIT).first()


def grantable_by_participant(submission: Submission) -> bool:
    """Ob Teilnehmende die Namensnennung (wieder) erlauben können: solange sie ändern dürfen und
    keine gültige Einwilligung zur Namensnennung vorliegt."""
    return (
        window.allowed(Action.PARTICIPANT_CHANGE, submission=submission)
        and not submission.publishes_credit
    )


# -- Folgen nach der Transaktion ------------------------------------------------


@dataclass
class Folgen:
    """Was nach der Transaktion des Aufrufers noch zu tun bleibt."""

    submission: Submission
    revoked: list[Consent] = field(default_factory=list)  # als Widerruf melden und protokollieren
    remove_photo: bool = False  # Foto und Thumbnail aus dem Speicher löschen

    def __bool__(self) -> bool:
        return bool(self.revoked) or self.remove_photo

    def ausfuehren(self, actor: Actor) -> None:
        """Erst der Speicher, dann je Widerruf Nachtrag und Protokoll. Fehler am Speicher
        (`StorageError`) reicht es weiter."""
        if self.remove_photo:
            _remove_photo(self.submission)
        for consent in self.revoked:
            _report_revocation(consent, actor)


def _report_revocation(consent: Consent, actor: Actor) -> None:
    """Nach einem vermerkten Widerruf: Nachtrag melden und ins Protokoll schreiben."""
    name = consent.get_kind_display()
    nachtrag.melden(consent.submission, f"Widerruf der Einwilligung „{name}“")
    log(actor, consent.submission, f"Widerruf vermerkt: {name}")


# -- Widerruf und Namensnennung -------------------------------------------------


def revoke(consent: Consent, *, actor: Actor) -> bool:
    """Widerruf einer Einwilligung: Sie bekommt einen Zeitpunkt und bleibt als Nachweis stehen,
    bis die Submission gelöscht wird (`delete_all`; danach bleibt allein das Manifest des Exports,
    ADR 0008). Bei der Namensnennung wird die Namensnennung gelöscht und die Begleitdateien neu
    geschrieben, beim Equipment-Foto werden Foto und Thumbnail sofort gelöscht. Nach dem
    endgültigen Export ist es ein Nachtrag. Ein Widerruf kommt ins Protokoll.

    Gibt zurück, ob sich etwas geändert hat: Ein schon vermerkter Widerruf ändert nichts, und
    ebenso wenig eine Einwilligung, die eine Löschung (etwa in einem anderen Tab) schon entfernt
    hat. Andere Einwilligungen lassen sich nicht widerrufen (`ValueError`). Teilnehmende widerrufen
    jederzeit.
    """
    if consent.kind not in REVOCABLE:
        raise ValueError(
            f"Die Einwilligung „{consent.get_kind_display()}“ lässt sich nicht widerrufen; "
            "dafür die Submission löschen."
        )
    if consent.kind == Consent.Kind.EQUIPMENT_PHOTO and consent.revoked_at is None:
        # Zuerst die Dateien: Scheitert das Löschen, bleibt der Widerruf offen und lässt sich
        # wiederholen, statt ein Foto ohne Einwilligung stehen zu lassen.
        _remove_photo(consent.submission)
    now = timezone.now()
    with transaction.atomic():
        # In einem Schritt, damit ein gleichzeitiger Widerruf oder eine Löschung nicht
        # dazwischenkommt.
        if not Consent.objects.filter(pk=consent.pk, revoked_at__isnull=True).update(
            revoked_at=now
        ):
            return False
        consent.revoked_at = now
        if consent.kind == Consent.Kind.PUBLISH_CREDIT:
            # Ohne gültige Einwilligung gibt es keine Namensnennung.
            Submission.objects.filter(pk=consent.submission_id).update(credit_name="")
            consent.submission.credit_name = ""
    if consent.kind == Consent.Kind.PUBLISH_CREDIT:
        ablage.write_sidecars(consent.submission)
    _report_revocation(consent, actor)
    return True


def settle_credit(
    submission: Submission, credit_name: str | None, *, revoke: bool
) -> tuple[str | None, Folgen]:
    """Angaben ändern, unter der Sperre der Submission: welche Namensnennung gespeichert werden
    darf. Ohne gültige Einwilligung ist es keine (""); mit `revoke` wird die Einwilligung
    widerrufen und ebenso keine. Sonst bleibt `credit_name` (`None`: unverändert).

    Die `Folgen` melden einen Widerruf nach der Transaktion; die Begleitdateien schreibt der
    Aufrufer.
    """
    folgen = Folgen(submission)
    consent = revocable_by_participant(submission)
    if consent is None:
        return "", folgen  # ohne Einwilligung bleibt die Submission anonym
    if revoke:
        consent.revoked_at = timezone.now()
        consent.save(update_fields=["revoked_at"])
        folgen.revoked.append(consent)
        return "", folgen
    return credit_name, folgen


def grant_credit(submission: Submission, credit_name: str) -> Consent | None:
    """Namensnennung erlauben, erstmals oder nach einem Widerruf (Ticket #69).

    Es entsteht immer eine neue Einwilligung mit eigenem Zeitpunkt und der aktuellen Fassung des
    Hinweistextes; eine widerrufene bleibt als Nachweis stehen. Der Name ist Pflicht (`ValueError`).
    Nach dem Ende der Aktion oder einer Löschung geht es nicht mehr (`NotAllowed`). Gibt die
    neue Einwilligung zurück, oder `None`, wenn schon eine gültige vorliegt (etwa weil ein anderer
    Tab gleichzeitig erlaubt hat): Dann ändert sich nichts.
    """
    name = credit_name.strip()
    if not name:
        raise ValueError("Die Namensnennung braucht einen Namen.")
    try:
        with transaction.atomic():
            submission = Submission.objects.select_for_update().get(pk=submission.pk)
            window.require(Action.PARTICIPANT_CHANGE, submission=submission)
            if submission.publishes_credit:
                return None
            consent = Consent.objects.create(
                submission=submission,
                kind=Consent.Kind.PUBLISH_CREDIT,
                text_version=settings.CONSENT_TEXT_VERSION,
            )
            submission.credit_name = name
            submission.save(update_fields=["credit_name"])
    except IntegrityError:  # gleichzeitig erlaubt: je Zweck gilt höchstens eine gültige
        return None
    ablage.write_sidecars(submission)
    log(PARTICIPANT, submission, "Namensnennung erlaubt")
    return consent


# -- Anlegen, Zusammenführen, Löschung ------------------------------------------


def grant_at_creation(
    submission: Submission,
    *,
    credit_name: str,
    publish_credit: bool,
    photo: CleanPhoto | None,
    photo_consent: bool,
) -> None:
    """Beim Anlegen, in der Transaktion des Aufrufers: die Einwilligungen der neuen Submission.

    Die Nutzung im Projekt gilt immer. Die Namensnennung (`credit_name`) wird nur mit der
    Einwilligung zur Namensnennung gespeichert, sonst bleibt die Submission anonym. Ein
    bereinigtes Equipment-Foto gibt es nur mit der aktiv erteilten Einwilligung (`photo_consent`),
    sonst `PhotoConsentMissing`, bevor etwas geschrieben wird. Das Foto kommt zuletzt: Danach kann
    in der Transaktion nichts mehr scheitern.
    """
    if photo is not None and not photo_consent:
        raise PhotoConsentMissing
    kinds = [Consent.Kind.PROJECT_USE]
    if publish_credit:
        kinds.append(Consent.Kind.PUBLISH_CREDIT)
        if credit_name != submission.credit_name:
            submission.credit_name = credit_name
            submission.save(update_fields=["credit_name"])
    if photo is not None:
        kinds.append(Consent.Kind.EQUIPMENT_PHOTO)
    Consent.objects.bulk_create(
        Consent(submission=submission, kind=kind, text_version=settings.CONSENT_TEXT_VERSION)
        for kind in kinds
    )
    if photo is not None:
        _store_photo(submission, photo)


def merge(target: Submission, source: Submission, *, drop_credit: bool, photo: str) -> Folgen:
    """Zusammenführen, unter der Sperre beider Submissions.

    `drop_credit`: Die Einwilligung des Ziels zur Namensnennung wird widerrufen und seine
    Namensnennung gelöscht (Protokoll durch den Aufrufer, kein Nachtrag: Zusammenführen geht nur
    vor dem endgültigen Export). `photo` wie in der Vorschau: "uebernehmen" hängt das Foto der
    Quelle ans Ziel, samt ihrer Einwilligung, wenn das Ziel keine gültige hat; "loeschen"
    widerruft die Einwilligung der Quelle, und die `Folgen` löschen Foto und Thumbnail.
    """
    now = timezone.now()
    folgen = Folgen(source)
    if drop_credit:
        _valid(target, Consent.Kind.PUBLISH_CREDIT).update(revoked_at=now)
        target.credit_name = ""
        target.save(update_fields=["credit_name"])
    if photo == "uebernehmen":
        EquipmentPhoto.objects.filter(submission=source).update(submission=target)
        if not _valid(target, Consent.Kind.EQUIPMENT_PHOTO).exists():
            # sonst deckt die des Ziels das Foto
            _valid(source, Consent.Kind.EQUIPMENT_PHOTO).update(submission=target)
    elif photo == "loeschen":
        _valid(source, Consent.Kind.EQUIPMENT_PHOTO).update(revoked_at=now)
        folgen.remove_photo = True
    return folgen


def delete_all(submission: Submission) -> Folgen:
    """Löschung, in der Transaktion des Aufrufers: alle Einwilligungen samt Widerruf, auch die
    der hierher zusammengeführten Submissions. Ein Nachweis des Widerrufs bleibt in der Datenbank
    nicht stehen (Manifest: ADR 0008). Die `Folgen` löschen das Equipment-Foto."""
    submission.consents.all().delete()
    Consent.objects.filter(submission__merged_into=submission).delete()
    return Folgen(submission, remove_photo=True)


# -- Equipment-Foto (Ticket #82, ADR 0005) --------------------------------------


def add_photo(submission: Submission, photo: CleanPhoto, *, consent_given: bool) -> bool:
    """Equipment-Foto hinzufügen oder ersetzen; gibt zurück, ob es ein Ersetzen war.

    Ohne gültige Einwilligung zum Foto (oder bei geänderter Fassung des Hinweistextes) braucht
    es die aktiv erteilte (`consent_given`), sonst `PhotoConsentMissing` und nichts wird
    gespeichert. Beim Ersetzen gilt eine gültige Einwilligung weiter. Die Dateien des alten
    Fotos werden gelöscht, sobald das neue gespeichert ist.
    """
    with transaction.atomic():
        submission = Submission.objects.select_for_update().get(pk=submission.pk)
        window.require(Action.PARTICIPANT_CHANGE, submission=submission)
        needed = photo_consent_needed(submission)
        if needed and not consent_given:
            raise PhotoConsentMissing
        if needed:
            # Eine Einwilligung zu einer älteren Fassung bleibt als Nachweis stehen, bis die
            # Submission gelöscht wird.
            _valid(submission, Consent.Kind.EQUIPMENT_PHOTO).update(revoked_at=timezone.now())
            Consent.objects.create(
                submission=submission,
                kind=Consent.Kind.EQUIPMENT_PHOTO,
                text_version=settings.CONSENT_TEXT_VERSION,
            )
        old_keys = _store_photo(submission, photo)
    _delete_quietly(old_keys)
    log(
        PARTICIPANT,
        submission,
        "Equipment-Foto ersetzt" if old_keys else "Equipment-Foto hinzugefügt",
    )
    return bool(old_keys)


def delete_photo(submission: Submission, *, actor: Actor) -> bool:
    """Foto löschen: Foto und Thumbnail sind sofort weg. Das widerruft die Einwilligung zum
    Foto; sie bleibt mit dem Zeitpunkt des Widerrufs als Nachweis stehen. Teilnehmende nur bis
    zum Ende der Aktion (`NotAllowed`). Gibt zurück, ob es ein Foto gab."""
    require_deletion(actor, submission)
    removed = _remove_photo(submission)
    revoked = _valid(submission, Consent.Kind.EQUIPMENT_PHOTO).update(revoked_at=timezone.now())
    if removed or revoked:
        nachtrag.melden(submission, "Widerruf der Einwilligung „Equipment-Foto“")
        log(actor, submission, "Equipment-Foto gelöscht")
    return removed


def _store_photo(submission: Submission, photo: CleanPhoto) -> list[str]:
    """Legt Foto und Thumbnail im Speicher ab und ersetzt den Datensatz der Submission.

    Gibt die Schlüssel des bisherigen Fotos zurück; deren Dateien löscht erst der Aufrufer, wenn
    alles andere gespeichert ist. Scheitert etwas, bleibt nichts Neues im Speicher liegen.
    """
    storage = get_storage()
    key, thumbnail_key = ablage.photo_keys(submission.reference)
    storage.put_bytes(key, photo.photo, "image/jpeg")
    try:
        storage.put_bytes(thumbnail_key, photo.thumbnail, "image/jpeg")
        old = EquipmentPhoto.objects.filter(submission=submission).first()
        old_keys = [old.key, old.thumbnail_key] if old else []
        if old:
            old.delete()
        EquipmentPhoto.objects.create(submission=submission, key=key, thumbnail_key=thumbnail_key)
    except Exception:  # noqa: BLE001
        # Aufräumen am Speicher; der eigentliche Fehler wird gleich weitergereicht.
        logger.exception("Equipment-Foto der Submission %s nicht gespeichert", submission.reference)
        _delete_quietly([key, thumbnail_key])
        raise
    return old_keys


def _delete_quietly(keys: list[str]) -> None:
    storage = get_storage()
    for key in keys:
        try:
            storage.delete(key)
        except StorageError:
            # Aufräumen: Der Fehler, der dazu führte, zählt mehr; der Schlüssel enthält nichts
            # aus der Datei der Teilnehmenden.
            logger.warning("Objekt %s ließ sich nicht löschen", key)


def _remove_photo(submission: Submission) -> bool:
    """Löscht Foto und Thumbnail aus dem Speicher und den Datensatz; die Einwilligung bleibt."""
    photo = EquipmentPhoto.objects.filter(submission=submission).first()
    if photo is None:
        return False
    storage = get_storage()
    storage.delete(photo.key)
    storage.delete(photo.thumbnail_key)
    photo.delete()
    return True
