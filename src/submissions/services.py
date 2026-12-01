"""Fachverhalten rund um die Submission: anlegen, Master löschen, Angaben ändern, Löschung,
Widerruf, Nachtrag.

Admin, Submission-Seite und API rufen diese Operationen auf; sie selbst kennen keine Anfrage.
Jede Operation kennt den Akteur (`Participant` oder `Operator`), fragt selbst bei `window`, ob sie
jetzt erlaubt ist (`NotAllowed`), und schreibt selbst ins Protokoll (Issue #151). Die Aufrufer
fragen nach, leiten weiter und zeigen das Ergebnis.
"""

import logging
from dataclasses import dataclass
from pathlib import PurePosixPath

from django.conf import settings
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db import IntegrityError, transaction
from django.utils import timezone

from schwarmstack import notices
from storage import StorageError, get_storage

from . import ablage, exposure, references, validation, window
from .models import Campaign, Consent, EquipmentPhoto, Master, Submission
from .photos import CleanPhoto
from .uploads import DELETABLE, abort_multipart, usage
from .window import Action, NotAllowed

logger = logging.getLogger(__name__)

_ATTEMPTS = 5
# Reservierter, nicht anmeldbarer Benutzer für das Protokoll bei Änderungen durch Teilnehmende.
PARTICIPANT_USERNAME = "teilnehmende"


@dataclass(frozen=True)
class Participant:
    """Rollenmarke „Teilnehmende“. Bewusst ohne Felder: Teilnehmende haben kein Konto und keinen
    Token, das Protokoll nennt nie eine Person (ADR 0002)."""

    deleted_by = Submission.DeletedBy.PARTICIPANT


@dataclass(frozen=True)
class Operator:
    """Eine Betreiberin oder ein Betreiber; `user` steht im Protokoll."""

    user: object

    deleted_by = Submission.DeletedBy.OPERATOR


Actor = Participant | Operator
PARTICIPANT = Participant()


def log(actor: Actor, obj, message: str) -> None:
    """Protokolleintrag zu einer Änderung. Betreiber stehen mit ihrem Konto drin; für Teilnehmende
    gibt es einen reservierten, gesperrten Benutzer „teilnehmende“ ohne Passwort, der nicht
    anmeldbar ist (das `LogEntry` verlangt einen Benutzer), und die Meldung nennt sie."""
    if isinstance(actor, Operator):
        user = actor.user
    else:
        user_model = get_user_model()
        user, created = user_model.objects.get_or_create(
            **{user_model.USERNAME_FIELD: PARTICIPANT_USERNAME}, defaults={"is_active": False}
        )
        if created:
            user.set_unusable_password()
            user.save(update_fields=["password"])
        message = f"{message} (durch Teilnehmende)"
    LogEntry.objects.create(
        user=user,
        content_type=ContentType.objects.get_for_model(type(obj)),
        object_id=str(obj.pk),
        object_repr=str(obj),
        action_flag=CHANGE,
        change_message=message,
    )


def master_label(master: Master) -> str:
    return f"{master.get_channel_display()} {master.original_name}"


# Rückfragetexte, die Views und Admin gemeinsam zeigen.
DELETE_SUBMISSION_QUESTION = (
    "Alle Master, Angaben und Einwilligungen dieser Submission werden endgültig gelöscht. Es "
    "bleibt nur die Submission-ID. Die Submission lässt sich nicht wieder öffnen."
)
UPLOAD_ABORTED_NOTE = " Der laufende Upload wird abgebrochen."


def delete_master_question(master: Master) -> str:
    return "Dieser Master wird sofort und endgültig gelöscht." + (
        UPLOAD_ABORTED_NOTE if master.state == Master.State.UPLOADING else ""
    )


def create_submission(
    *,
    credit_name,
    setup_description,
    publish_credit,
    photo: CleanPhoto | None = None,
    photo_consent: bool = False,
) -> Submission:
    """Legt eine Submission samt Einwilligungen an und vergibt eine freie Submission-ID.

    Die Namensnennung gibt es nur mit der Einwilligung zur Namensnennung; ohne sie wird ein
    eingegebener Name verworfen und die Submission bleibt anonym. Ein bereinigtes
    Equipment-Foto (`photo`) gibt es nur mit der aktiv erteilten Einwilligung (`photo_consent`),
    sonst `PhotoConsentMissing`; sie wird hier mit angelegt.
    """
    if photo is not None and not photo_consent:
        raise PhotoConsentMissing
    kinds = [Consent.Kind.PROJECT_USE]
    if publish_credit:
        kinds.append(Consent.Kind.PUBLISH_CREDIT)
    else:
        credit_name = ""
    if photo is not None:
        kinds.append(Consent.Kind.EQUIPMENT_PHOTO)
    for _ in range(_ATTEMPTS):
        reference = references.new_reference(
            lambda r: Submission.objects.filter(reference=r).exists()
        )
        try:
            with transaction.atomic():
                submission = Submission.objects.create(
                    reference=reference,
                    credit_name=credit_name,
                    setup_description=setup_description,
                )
                Consent.objects.bulk_create(
                    Consent(
                        submission=submission,
                        kind=kind,
                        text_version=settings.CONSENT_TEXT_VERSION,
                    )
                    for kind in kinds
                )
                if photo is not None:
                    # Zuletzt: Danach kann in der Transaktion nichts mehr scheitern.
                    _store_photo(submission, photo)
            return submission
        except IntegrityError:  # gleichzeitig dieselbe Submission-ID gezogen
            continue
    raise RuntimeError("Submission konnte nicht angelegt werden")


def _require_change(actor: Actor, submission: Submission | None = None) -> None:
    """Teilnehmende ändern nur bis zum Ende der Aktion, Betreiber bis zum endgültigen Export."""
    if isinstance(actor, Participant):
        window.require(Action.PARTICIPANT_CHANGE, submission=submission)
    else:
        window.require(Action.OPERATOR_CORRECT)


def delete_master(master: Master, *, actor: Actor) -> None:
    """Löscht einen Master durch Teilnehmende oder Betreiber (`NotAllowed`, wenn es nicht
    mehr geht) und vermerkt es im Protokoll."""
    _require_change(actor, master.submission)
    label = master_label(master)
    _delete_master(master)
    log(actor, master.submission, f"Master {label} gelöscht")


def complete_replacement(master: Master) -> bool:
    """Löscht den Master, den der angenommene `master` ersetzt, und vermerkt es im Protokoll.

    Wirkt nur bei einem angenommenen Master mit noch vorhandenem Vorgänger; sonst bleibt alles,
    wie es ist (abgelehnt, abgebrochen, schon ersetzt). Gibt zurück, ob ersetzt wurde (#65).
    """
    old = master.replaces
    if master.state != Master.State.ACCEPTED or old is None:
        return False
    label = master_label(old)
    _delete_master(old)
    log(PARTICIPANT, master.submission, f"Master {label} ersetzt durch {master_label(master)}")
    return True


def _delete_master(master: Master) -> None:
    """Datei und Begleitdatei sofort aus dem Speicher, dann den Datensatz.

    Ein Master im Upload wird über das Speicher-Modul abgebrochen. Zeigen andere Master als
    Dublette auf ihn, wird der früheste von ihnen zum Original.
    """
    if master.state == Master.State.UPLOADING:
        abort_multipart(master)
    ablage.delete_master_objects(master)

    with transaction.atomic():
        duplicates = list(master.duplicates.order_by("created_at"))
        if duplicates:
            new_original, *rest = duplicates
            new_original.duplicate_of = None
            new_original.save(update_fields=["duplicate_of"])
            for duplicate in rest:
                duplicate.duplicate_of = new_original
                duplicate.save(update_fields=["duplicate_of"])
        master.delete()
    for duplicate in duplicates:
        if duplicate.state == Master.State.ACCEPTED:
            ablage.write_sidecar(duplicate)


def _amendment(submission: Submission, what: str) -> None:
    """Nach dem endgültigen Export ist ein Widerruf oder eine Löschung ein Nachtrag: Er wird an
    der Submission vermerkt und den Betreibern gemeldet, damit sie ihre Kopien anpassen."""
    if not window.is_frozen(Campaign.current()):
        return
    submission.amended_at = timezone.now()
    submission.save(update_fields=["amended_at"])
    notices.send(
        f"Nachtrag zum Export: {submission.reference}",
        f"{what} für die Submission {submission.reference} nach dem endgültigen Export.\n\n"
        "Bitte lokale Kopien und die Credits-Liste anpassen; die Submission steht im Admin "
        "unter Export → Nachträge.",
    )


def update_details(
    submission: Submission,
    *,
    actor: Actor,
    setup_description,
    credit_name=None,
    revoke_credit: bool = False,
) -> bool:
    """Angaben ändern: Setup und Namensnennung speichern, die Begleitdateien neu schreiben und
    im Protokoll vermerken. Der einzige Schreibweg für diese Angaben (Issue #152).

    Die Namensnennung gibt es nur mit gültiger Einwilligung: Ohne sie wird `credit_name`
    verworfen. Mit `revoke_credit` wird die Einwilligung widerrufen, die Namensnennung gelöscht
    und ein dabei übergebener Name nicht gespeichert. Alles Datenbankseitige geschieht in einer
    Transaktion, Speicher, Nachtrag und Protokoll danach. Ohne Änderung wird nichts gespeichert
    und nichts vermerkt; gibt zurück, ob sich etwas geändert hat. Teilnehmende nur bis zum Ende
    der Aktion, Betreiber bis zum endgültigen Export (`NotAllowed`).

    `submission` zeigt danach die gespeicherten Werte.
    """
    with transaction.atomic():
        current = Submission.objects.select_for_update().get(pk=submission.pk)
        # Unter der Sperre: Eine Löschung oder das Ende der Aktion dazwischen zählt.
        _require_change(actor, current)
        consent = consent_revocable_by_participant(current)
        changed = []
        if setup_description != current.setup_description:
            current.setup_description = setup_description
            changed.append("setup_description")
        if revoke_credit and consent is not None:
            consent.revoked_at = timezone.now()
            consent.save(update_fields=["revoked_at"])
            credit_name = ""
        elif consent is None:
            credit_name = ""  # ohne Einwilligung bleibt die Submission anonym
        if credit_name is not None and credit_name != current.credit_name:
            current.credit_name = credit_name
            changed.append("credit_name")
        if changed:
            current.save(update_fields=changed)
    submission.setup_description = current.setup_description
    submission.credit_name = current.credit_name
    revoked = revoke_credit and consent is not None
    if not changed and not revoked:
        return False
    ablage.write_sidecars(current)
    if revoked:
        _credit_revoked(consent, actor)
    if changed:
        log(actor, current, "Angaben geändert")
    return True


# -- Equipment-Foto (Ticket #82, ADR 0005) --------------------------------------


class PhotoConsentMissing(Exception):
    """Zum Hinzufügen fehlt die aktiv erteilte Einwilligung zum Foto."""


def photo_consent(submission: Submission) -> Consent | None:
    """Die gültige (nicht widerrufene) Einwilligung zum Equipment-Foto."""
    return submission.consents.filter(
        kind=Consent.Kind.EQUIPMENT_PHOTO, revoked_at__isnull=True
    ).first()


def photo_consent_needed(submission: Submission) -> bool:
    """Ob beim Hinzufügen oder Ersetzen eine neue Einwilligung nötig ist: wenn keine gültige
    vorliegt oder sich die Fassung des Hinweistextes seitdem geändert hat."""
    consent = photo_consent(submission)
    return consent is None or consent.text_version != settings.CONSENT_TEXT_VERSION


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
            submission.consents.filter(
                kind=Consent.Kind.EQUIPMENT_PHOTO, revoked_at__isnull=True
            ).update(revoked_at=timezone.now())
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


def delete_photo(submission: Submission, *, actor: Actor) -> bool:
    """Foto löschen: Foto und Thumbnail sind sofort weg. Das widerruft die Einwilligung zum
    Foto; sie bleibt mit dem Zeitpunkt des Widerrufs als Nachweis stehen. Teilnehmende nur bis
    zum Ende der Aktion (`NotAllowed`). Gibt zurück, ob es ein Foto gab."""
    _require_change_for_deletion(actor, submission)
    removed = _remove_photo(submission)
    revoked = submission.consents.filter(
        kind=Consent.Kind.EQUIPMENT_PHOTO, revoked_at__isnull=True
    ).update(revoked_at=timezone.now())
    if removed or revoked:
        _amendment(submission, "Widerruf der Einwilligung „Equipment-Foto“")
        log(actor, submission, "Equipment-Foto gelöscht")
    return removed


def _require_change_for_deletion(actor: Actor, submission: Submission) -> None:
    # Betreiber löschen immer; nach dem endgültigen Export ist es ein Nachtrag (ADR 0008).
    if isinstance(actor, Participant):
        window.require(Action.PARTICIPANT_CHANGE, submission=submission)


def delete_submission(submission: Submission, *, actor: Actor) -> Submission:
    """Löschung: löscht alle Master, das Equipment-Foto, Angaben und Einwilligungen samt Widerruf.

    Es bleiben die Submission-ID, der Zeitpunkt und wer gelöscht hat. Eine gelöschte
    Submission zählt nicht mehr auf Quote oder Gesamtgrenze und öffnet nicht wieder. Wer die
    Nutzung im Projekt nicht mehr will, löscht die Submission; die Löschung ist der Nachweis,
    ein Nachweis des Widerrufs bleibt in der Datenbank nicht stehen (Manifest: ADR 0008).
    """
    with transaction.atomic():
        submission = Submission.objects.select_for_update().get(pk=submission.pk)
        if submission.is_deleted:
            return submission
        _require_change_for_deletion(actor, submission)
        # Zuerst als gelöscht markieren: Ab hier startet kein neuer Upload mehr.
        submission.deleted_at = timezone.now()
        submission.deleted_by = actor.deleted_by
        submission.credit_name = ""
        submission.setup_description = ""
        submission.save()
        submission.consents.all().delete()
        Consent.objects.filter(submission__merged_into=submission).delete()
    for master in submission.masters.all():
        if master.state in DELETABLE:
            _delete_master(master)
    submission.masters.all().delete()
    _remove_photo(submission)
    _amendment(submission, "Löschung")
    log(actor, submission, "Submission gelöscht")
    return submission


# Widerrufen lassen sich die Einwilligungen zur Namensnennung und zum Equipment-Foto. Wer die
# Nutzung im Projekt nicht mehr will, löscht die Submission.
REVOCABLE = (Consent.Kind.PUBLISH_CREDIT, Consent.Kind.EQUIPMENT_PHOTO)


def revoke(consent: Consent, *, actor: Actor) -> bool:
    """Widerruf einer Einwilligung: Sie bekommt einen Zeitpunkt und bleibt als Nachweis stehen,
    bis die Submission gelöscht wird (`delete_submission` löscht alle Einwilligungen samt
    Widerruf; danach bleibt allein das Manifest des Exports, ADR 0008). Bei der Namensnennung
    wird die Namensnennung gelöscht und die Begleitdateien neu geschrieben, beim Equipment-Foto
    werden Foto und Thumbnail sofort gelöscht.

    Gibt zurück, ob sich etwas geändert hat: Ein schon vermerkter Widerruf ändert nichts, und
    ebenso wenig eine Einwilligung, die eine Löschung (etwa in einem anderen Tab) schon entfernt
    hat. Andere Einwilligungen lassen sich nicht widerrufen (`ValueError`). Teilnehmende widerrufen
    jederzeit. Ein Widerruf kommt ins Protokoll.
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
    _credit_revoked(consent, actor)
    return True


def _credit_revoked(consent: Consent, actor: Actor) -> None:
    """Nach einem vermerkten Widerruf: Nachtrag melden und ins Protokoll schreiben."""
    name = consent.get_kind_display()
    _amendment(consent.submission, f"Widerruf der Einwilligung „{name}“")
    log(actor, consent.submission, f"Widerruf vermerkt: {name}")


def consent_revocable_by_participant(submission: Submission) -> Consent | None:
    """Die Einwilligung zur Namensnennung, die Teilnehmende selbst widerrufen dürfen.

    Der Widerruf geht jederzeit, auch in der Nachfrist und nach dem Ende der Aktion
    (DSGVO Art. 7 Abs. 3); nach einer Löschung gibt es nichts mehr zu widerrufen.
    """
    if submission.is_deleted:
        return None
    return submission.consents.filter(
        kind=Consent.Kind.PUBLISH_CREDIT, revoked_at__isnull=True
    ).first()


def consent_grantable_by_participant(submission: Submission) -> bool:
    """Ob Teilnehmende die Namensnennung (wieder) erlauben können: solange sie ändern dürfen und
    keine gültige Einwilligung zur Namensnennung vorliegt."""
    return (
        window.allowed(Action.PARTICIPANT_CHANGE, submission=submission)
        and not submission.publishes_credit
    )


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


# -- Zusammenführen (Ticket #31) -----------------------------------------------


class MergeRefused(Exception):
    """Das Zusammenführen geht nicht; `reasons` sagen warum (für die Vorschau im Admin)."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass
class MergePreview:
    """Was das Zusammenführen bewirken würde, ohne etwas zu ändern."""

    target: Submission
    source: Submission
    reasons: list[str]  # Gründe, warum es nicht geht; leer, wenn es geht
    duplicates: list[Master]  # Dubletten in beiden: der jüngere Master wird gelöscht
    credit_dropped: bool  # die Namensnennung entfällt, weil nicht beide sie erteilt haben
    photo: str  # Foto der Quelle: "" (keines), "uebernehmen" oder "loeschen"
    used_after: int  # Belegung des Ziels nach dem Zusammenführen
    quota_exceeded: bool

    @property
    def possible(self) -> bool:
        return not self.reasons


def merge_preview(target: Submission, source: Submission) -> MergePreview:
    """Prüft das Zusammenführen von `source` in `target` und beschreibt die Folgen."""
    reasons = []
    if reason := window.refusal(Action.OPERATOR_CORRECT):
        reasons.append(reason)
    if target.pk == source.pk:
        reasons.append("Quelle und Ziel sind dieselbe Submission.")
    for role, submission in (("Ziel", target), ("Quelle", source)):
        if submission.is_deleted:
            reasons.append(f"{role} {submission.reference} ist gelöscht.")
        elif submission.is_merged:
            reasons.append(
                f"{role} {submission.reference} ist schon in {submission.merged_into.reference} "
                "zusammengeführt."
            )
        elif submission.masters.filter(state=Master.State.UPLOADING).exists():
            reasons.append(
                f"{role} {submission.reference} hat noch laufende Uploads: erst abschließen "
                "oder abbrechen."
            )

    target_accepted = {
        m.sha256: m for m in target.masters.filter(state=Master.State.ACCEPTED).exclude(sha256="")
    }
    duplicates = []
    for master in source.masters.filter(state=Master.State.ACCEPTED).exclude(sha256=""):
        other = target_accepted.get(master.sha256)
        if other is not None:
            duplicates.append(max(master, other, key=lambda m: (m.created_at, m.pk)))

    target_photo, source_photo = target.photo, source.photo
    if source_photo is None:
        photo = ""
    elif target_photo is None:
        photo = "uebernehmen"
    else:
        photo = "loeschen"

    campaign = Campaign.current()
    both = Master.objects.filter(submission__in=[target, source])
    used_after = usage(both).total - sum(m.size or 0 for m in duplicates)
    return MergePreview(
        target=target,
        source=source,
        reasons=reasons,
        duplicates=duplicates,
        credit_dropped=target.publishes_credit and not source.publishes_credit,
        photo=photo,
        used_after=used_after,
        quota_exceeded=campaign is not None and used_after > campaign.quota,
    )


def merge_submissions(
    target: Submission, source: Submission, *, actor: Actor, setup_description: str | None = None
) -> MergePreview:
    """Führt `source` in `target` zusammen: Die Master wandern ans Ziel, die Quelle bleibt als
    Alias (`merged_into`) und verliert Name und Setup. Es gilt das Setup des Ziels, oder
    `setup_description`, wenn die Betreiber es im selben Schritt anpassen. Nur Betreiber, bis zum
    endgültigen Export (`NotAllowed`); sonst `MergeRefused` mit den Gründen.

    Die Namensnennung bleibt nur, wenn beide Submissions sie gültig erteilt hatten; sonst wird sie
    gelöscht und die Einwilligung des Ziels widerrufen. Dubletten zwischen beiden löscht der
    jüngere Master. Objekt-Schlüssel bleiben, die Begleitdateien werden neu geschrieben. Die
    Datenbank ändert sich in einer Transaktion, der Speicher danach.
    """
    if not isinstance(actor, Operator):
        raise ValueError("Zusammenführen ist Sache der Betreiber.")
    window.require(Action.OPERATOR_CORRECT)
    now = timezone.now()
    with transaction.atomic():
        locked = {
            s.pk: s
            for s in Submission.objects.select_for_update()
            .filter(pk__in=[target.pk, source.pk])
            .order_by("pk")
        }
        target, source = locked[target.pk], locked[source.pk]
        preview = merge_preview(target, source)
        if not preview.possible:
            raise MergeRefused(preview.reasons)

        if preview.credit_dropped:
            target.consents.filter(
                kind=Consent.Kind.PUBLISH_CREDIT, revoked_at__isnull=True
            ).update(revoked_at=now)
            target.credit_name = ""
            target.save(update_fields=["credit_name"])

        if preview.photo == "uebernehmen":
            EquipmentPhoto.objects.filter(submission=source).update(submission=target)
            if photo_consent(target) is None:  # sonst deckt die des Ziels das Foto
                source.consents.filter(
                    kind=Consent.Kind.EQUIPMENT_PHOTO, revoked_at__isnull=True
                ).update(submission=target)
        elif preview.photo == "loeschen":
            source.consents.filter(
                kind=Consent.Kind.EQUIPMENT_PHOTO, revoked_at__isnull=True
            ).update(revoked_at=now)

        if setup_description is not None and setup_description != target.setup_description:
            target.setup_description = setup_description
            target.save(update_fields=["setup_description"])
        source.masters.update(submission=target)
        Submission.objects.filter(merged_into=source).update(merged_into=target)
        source.merged_into = target
        source.merged_at = now
        source.credit_name = ""
        source.setup_description = ""
        source.save(update_fields=["merged_into", "merged_at", "credit_name", "setup_description"])

    # Die Datenbank ist geändert; das Protokoll steht deshalb vor dem Speicher, dessen Fehler den
    # Vorgang nicht mehr zurücknehmen (die Datenbank bleibt der Maßstab).
    log(actor, target, f"Submission {source.reference} zusammengeführt")
    log(actor, source, f"In Submission {target.reference} zusammengeführt")
    if preview.credit_dropped:
        log(
            actor,
            target,
            "Namensnennung entfallen (durch Zusammenführen, nicht durch Teilnehmende)",
        )
    for master in preview.duplicates:
        log(actor, target, f"Dublette {master_label(master)} gelöscht (durch Zusammenführen)")
    if preview.photo == "loeschen":
        log(actor, source, "Equipment-Foto gelöscht (durch Zusammenführen)")
    try:
        for master in preview.duplicates:
            _delete_master(master)
        if preview.photo == "loeschen":
            _remove_photo(source)
        ablage.write_sidecars(target)
    except StorageError:
        logger.exception(
            "Zusammenführen %s in %s: Speicher nicht vollständig aktualisiert",
            source.reference,
            target.reference,
        )
    return preview


# -- Belichtungsangaben (ADR 0010) ---------------------------------------------


def exposure_visible_to_operator(master: Master) -> bool:
    """Belichtungsangaben gibt es nur für angenommene Master."""
    return master.state == Master.State.ACCEPTED


def change_exposure(master: Master, data: dict, *, actor: Actor) -> None:
    """Eine Änderung der Belichtungsangaben: einen Vorschlag übernehmen (`accept`), die
    Bedeutung von EXPTIME festlegen (`exptime_meaning`) oder Werte von Hand ändern.

    Teilnehmende ändern, solange sie Master hochladen dürfen; danach nur noch die Betreiber, aber
    nicht mehr nach dem endgültigen Export (`NotAllowed`). Ungültige Eingaben werfen
    `exposure.InvalidInput`.
    """
    _require_change(actor, master.submission)
    if not exposure_visible_to_operator(master):
        raise NotAllowed("Belichtungsangaben gibt es nur für angenommene Master.")
    if "accept" in data:
        changed = exposure.accept(master, data["accept"])
    elif "exptime_meaning" in data:
        changed = exposure.choose_exptime_meaning(master, data["exptime_meaning"])
    else:
        changed = exposure.set_by_hand(master, data)
    if changed:
        master.save(update_fields=changed)
    if "channel" in changed:  # die Begleitdatei nennt den Kanal
        ablage.write_sidecar(master)
    if changed:
        names = ", ".join(_field_label(name) for name in changed)
        log(
            actor,
            master.submission,
            f"Belichtungsangaben von {master_label(master)} geändert: {names}",
        )


def _field_label(name: str) -> str:
    try:
        return str(Master._meta.get_field(name).verbose_name)
    except FieldDoesNotExist:  # kein Modellfeld
        return name


def backfill_exposure(master: Master) -> None:
    """Liest den Header eines angenommenen Masters erneut per Range Request und trägt die
    Belichtungsangaben neu. Werte mit der Herkunft `manuell` bleiben unangetastet."""
    storage = get_storage()
    suffix = PurePosixPath(master.key).suffix
    head = validation.read_head(lambda n: storage.read_head(master.key, n), suffix)
    changed = exposure.apply_header(master, exposure.read(head, suffix), keep_manual=True)
    master.save(update_fields=changed)
