"""Fachverhalten rund um die Submission: anlegen, Angaben ändern, Löschung, Zusammenführen. Den
Lebenszyklus eines Masters (Upload, Ersetzen, Löschen) trägt `masters`, Einwilligungen, Widerruf
und Equipment-Foto trägt `einwilligung`, den Nachtrag nach dem Export `nachtrag`.

Admin, Submission-Seite und API rufen diese Operationen auf; sie selbst kennen keine Anfrage.
Jede Operation kennt den Akteur (`Participant` oder `Operator`), fragt selbst bei `window`, ob sie
jetzt erlaubt ist (`NotAllowed`), und schreibt selbst ins Protokoll (Issue #151). Die Aufrufer
fragen nach, leiten weiter und zeigen das Ergebnis.
"""

import logging
from dataclasses import dataclass
from pathlib import PurePosixPath

from django.core.exceptions import FieldDoesNotExist
from django.db import IntegrityError, transaction
from django.utils import timezone

from storage import StorageError, get_storage

from . import (
    ablage,
    belegung,
    einwilligung,
    exposure,
    header,
    masters,
    nachtrag,
    references,
    window,
)
from .models import Campaign, Master, Submission
from .photos import CleanPhoto
from .protokoll import Actor, Operator, change_refusal, log, require_change, require_deletion
from .window import Action, NotAllowed

logger = logging.getLogger(__name__)

_ATTEMPTS = 5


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

    Die Einwilligungen, die Namensnennung und das Equipment-Foto legt `einwilligung` an
    (`grant_at_creation`): Ohne Einwilligung zur Namensnennung bleibt die Submission anonym, ohne
    die zum Foto gibt es `einwilligung.PhotoConsentMissing` und nichts wird angelegt.
    """
    for _ in range(_ATTEMPTS):
        reference = references.new_reference(
            lambda r: Submission.objects.filter(reference=r).exists()
        )
        try:
            with transaction.atomic():
                submission = Submission.objects.create(
                    reference=reference, setup_description=setup_description
                )
                einwilligung.grant_at_creation(
                    submission,
                    credit_name=credit_name,
                    publish_credit=publish_credit,
                    photo=photo,
                    photo_consent=photo_consent,
                )
            return submission
        except IntegrityError:  # gleichzeitig dieselbe Submission-ID gezogen
            continue
    raise RuntimeError("Submission konnte nicht angelegt werden")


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

    Welche Namensnennung gespeichert wird, entscheidet `einwilligung.settle_credit`: Ohne gültige
    Einwilligung wird `credit_name` verworfen; mit `revoke_credit` wird die Einwilligung
    widerrufen, die Namensnennung gelöscht und ein dabei übergebener Name nicht gespeichert. Alles
    Datenbankseitige geschieht in einer Transaktion, Speicher, Nachtrag und Protokoll danach. Ohne
    Änderung wird nichts gespeichert und nichts vermerkt; gibt zurück, ob sich etwas geändert hat.
    Teilnehmende nur bis zum Ende der Aktion, Betreiber bis zum endgültigen Export (`NotAllowed`).

    `submission` zeigt danach die gespeicherten Werte.
    """
    with transaction.atomic():
        current = Submission.objects.select_for_update().get(pk=submission.pk)
        # Unter der Sperre: Eine Löschung oder das Ende der Aktion dazwischen zählt.
        require_change(actor, current)
        changed = []
        if setup_description != current.setup_description:
            current.setup_description = setup_description
            changed.append("setup_description")
        credit_name, folgen = einwilligung.settle_credit(current, credit_name, revoke=revoke_credit)
        if credit_name is not None and credit_name != current.credit_name:
            current.credit_name = credit_name
            changed.append("credit_name")
        if changed:
            current.save(update_fields=changed)
    submission.setup_description = current.setup_description
    submission.credit_name = current.credit_name
    if not changed and not folgen:
        return False
    ablage.write_sidecars(current)
    folgen.ausfuehren(actor)
    if changed:
        log(actor, current, "Angaben geändert")
    return True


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
        require_deletion(actor, submission)
        # Zuerst als gelöscht markieren: Ab hier startet kein neuer Upload mehr.
        submission.deleted_at = timezone.now()
        submission.deleted_by = actor.deleted_by
        submission.credit_name = ""
        submission.setup_description = ""
        submission.save()
        folgen = einwilligung.delete_all(submission)
    masters.delete_all(submission.masters.all())
    folgen.ausfuehren(actor)
    nachtrag.melden(submission, "Löschung")
    log(actor, submission, "Submission gelöscht")
    return submission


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
    used_after = belegung.usage(both).total - sum(m.size or 0 for m in duplicates)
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
    gelöscht und die Einwilligung des Ziels widerrufen (`einwilligung.merge`). Dubletten zwischen
    beiden löscht der jüngere Master. Objekt-Schlüssel bleiben, die Begleitdateien werden neu
    geschrieben. Die Datenbank ändert sich in einer Transaktion, der Speicher danach.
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

        folgen = einwilligung.merge(
            target, source, drop_credit=preview.credit_dropped, photo=preview.photo
        )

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
        log(actor, target, f"Dublette {masters.label(master)} gelöscht (durch Zusammenführen)")
    if preview.photo == "loeschen":
        log(actor, source, "Equipment-Foto gelöscht (durch Zusammenführen)")
    try:
        masters.delete_all(preview.duplicates)
        folgen.ausfuehren(actor)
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


def exposure_refusal(master: Master, actor: Actor) -> str | None:
    """Warum `actor` die Belichtungsangaben dieses Masters jetzt nicht ändern darf, oder None.

    Die Regel „Belichtungsangaben änderbar“: nur angenommene Master; Teilnehmende ändern bis zum
    Ende der Aktion, danach nur noch die Betreiber, aber nicht mehr nach dem endgültigen Export.
    """
    if reason := change_refusal(actor, master.submission):
        return reason
    if not exposure_visible_to_operator(master):
        return "Belichtungsangaben gibt es nur für angenommene Master."
    return None


def may_change_exposure(master: Master, actor: Actor) -> bool:
    return exposure_refusal(master, actor) is None


def change_exposure(master: Master, data: dict, *, actor: Actor) -> None:
    """Eine Änderung der Belichtungsangaben (`exposure.change`), gespeichert und protokolliert.

    Wirft `NotAllowed`, wenn sie nicht änderbar sind (`exposure_refusal`), und
    `exposure.InvalidInput` bei ungültigen Eingaben.
    """
    if reason := exposure_refusal(master, actor):
        raise NotAllowed(reason)
    changed = exposure.change(master, data)
    if changed:
        master.save(update_fields=changed)
    if "channel" in changed:  # die Begleitdatei nennt den Kanal
        ablage.write_sidecar(master)
    if changed:
        names = ", ".join(_field_label(name) for name in changed)
        log(
            actor,
            master.submission,
            f"Belichtungsangaben von {masters.label(master)} geändert: {names}",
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
    parsed = header.read(
        lambda n: storage.read_head(master.key, n), PurePosixPath(master.key).suffix
    )
    changed = exposure.apply_header(master, parsed, keep_manual=True)
    master.save(update_fields=changed)
