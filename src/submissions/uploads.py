"""Upload-Ablauf eines Masters über dem Speicher-Modul (ADR 0005, ADR 0009).

Der Browser führt die S3-Anfragen selbst aus; hier wird nur entschieden, welche Anfrage für
welchen Master signiert wird, und nach dem Upload der Master übernommen.
"""

import logging
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_UP, Decimal
from pathlib import PurePosixPath
from typing import NamedTuple
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.template.defaultfilters import filesizeformat
from django.utils import timezone

from storage import S3Request, StorageError, get_storage

from . import ablage, exposure, validation, window
from .models import Campaign, Master, Submission

# Endungen der Teilnehmenden -> Endung im Speicher
EXTENSIONS = {".xisf": ".xisf", ".fits": ".fits", ".fit": ".fits", ".fts": ".fits"}
log = logging.getLogger(__name__)

MAX_PARTS = 10_000
# Jeder Teil außer dem letzten ist mindestens so groß (S3 verlangt es). Die Teilgröße rechnet der
# Server aus der angemeldeten Größe aus (`part_size`), der Uploader bekommt beide Zahlen und
# rechnet genauso (#166).
MIN_PART_SIZE = 5 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
# Nach dieser Zeit gilt ein nie abgeschlossener Upload als aufgegeben (wie die Lifecycle-Regel).
STALE_AFTER = timedelta(days=7)
# Nach dieser Zeit ohne Aktivität (jede Signierung zählt) bricht die Aufräumung `abort_abandoned`
# einen Upload im Speicher ab, unabhängig von der Lifecycle-Regel (#162). Getrennt von
# `STALE_AFTER`: Das gilt weiter für die Belegung (ohne Aufräumung) und gleicht die Lifecycle-Regel.
# Ein so abgebrochener Master gibt seine Reservierung sofort frei, wie beim Abbrechen im Browser.
ABANDON_AFTER = timedelta(hours=48)
# So lange nach der letzten Anfrage läuft ein Upload vielleicht noch (Teile sind mindestens
# MIN_PART_SIZE groß, über eine langsame Leitung dauert einer ein paar Minuten).
ACTIVE_WITHIN = timedelta(minutes=5)


# Nur diese Master lassen sich löschen; abgelehnte und abgebrochene haben keine Datei mehr.
DELETABLE = (Master.State.ACCEPTED, Master.State.UPLOADING)


class UploadError(Exception):
    """Anfrage ist ungültig (HTTP 400)."""


class NotFinished(Exception):
    """Der Upload ist im Speicher noch nicht abgeschlossen (HTTP 409)."""


class Conflict(Exception):
    """Der Master ist in einem Zustand, der das nicht erlaubt (HTTP 409)."""


def _stale_cutoff():
    return timezone.now() - STALE_AFTER


def release_stale() -> None:
    """Aufgegebene Uploads räumen: Sie bekommen den Zustand „abgebrochen“. Reines Aufräumen: Die
    Belegung zählt aufgegebene Uploads auch ohne diesen Aufruf nicht mehr mit."""
    Master.objects.filter(state=Master.State.UPLOADING, created_at__lt=_stale_cutoff()).update(
        state=Master.State.ABORTED
    )


def abort_abandoned(*, dry_run: bool = False) -> int:
    """Bricht verlassene Uploads (ohne Aktivität seit `ABANDON_AFTER`) im Speicher ab und setzt
    sie auf „abgebrochen“. Maßgeblich ist `last_activity_at`, ersatzweise `created_at`. Ein
    Fehler im Speicher stoppt den Lauf nicht (`abort_multipart` protokolliert nur). Gibt die Zahl
    der betroffenen Master zurück; mit `dry_run` ändert nichts etwas.

    Jeder Master wird zuerst mit einem bedingten Update beansprucht: Meldet er sich zwischen
    Abfrage und Abbruch noch (Signierung, Abschluss), bleibt er unberührt. Reine Aufräumung, daher
    ohne Prüfung des Zeitfensters (`_require_phase`), anders als `abort`."""
    cutoff = timezone.now() - ABANDON_AFTER
    abandoned = Master.objects.filter(state=Master.State.UPLOADING).filter(
        Q(last_activity_at__lt=cutoff) | Q(last_activity_at__isnull=True, created_at__lt=cutoff)
    )
    if dry_run:
        return abandoned.count()
    count = 0
    for master in abandoned:
        if abandoned.filter(pk=master.pk).update(state=Master.State.ABORTED):
            abort_multipart(master)
            count += 1
    return count


def _usage_sums(prefix: str = "") -> tuple[Sum, Sum]:
    """Die eine Definition der Belegung: angenommene Master mit tatsächlicher Größe, laufende
    Uploads mit angemeldeter. Aufgegebene Uploads (älter als `STALE_AFTER`) zählen nicht, ob sie
    schon geräumt sind oder nicht. `prefix` führt von einem anderen Modell zu den Mastern."""
    return (
        Sum(f"{prefix}size", filter=Q(**{f"{prefix}state": Master.State.ACCEPTED})),
        Sum(
            f"{prefix}declared_size",
            filter=Q(
                **{
                    f"{prefix}state": Master.State.UPLOADING,
                    f"{prefix}created_at__gte": _stale_cutoff(),
                }
            ),
        ),
    )


class Usage(NamedTuple):
    """Belegung getrennt: angenommen (tatsächliche Größe) und reserviert (angemeldete Größe)."""

    accepted: int
    reserved: int

    @property
    def total(self) -> int:
        return self.accepted + self.reserved


def usage(masters) -> Usage:
    """Belegung dieser Master, unabhängig davon, ob vorher aufgeräumt wurde."""
    accepted, reserved = _usage_sums()
    totals = masters.aggregate(accepted=accepted, reserved=reserved)
    return Usage(totals["accepted"] or 0, totals["reserved"] or 0)


def submission_usage():
    """Dieselbe Belegung je Submission als Ausdruck für `Submission.objects.annotate(used=…)`."""
    accepted, reserved = _usage_sums("masters__")
    return Coalesce(accepted, 0) + Coalesce(reserved, 0)


def check_global_cap(global_cap: int) -> None:
    """Die Gesamtgrenze darf nicht unter die aktuelle Belegung sinken (sonst ValidationError).

    Aufgegebene Uploads zählen nicht mit (`usage`).
    """
    used = usage(Master.objects.all()).total
    if global_cap < used:
        gib = (Decimal(used) / 1024**3).quantize(Decimal("0.000001"), ROUND_UP)
        raise ValidationError(
            f"Die Gesamtgrenze darf nicht unter der aktuellen Belegung liegen "
            f"({filesizeformat(used)}, aufgerundet {gib} GiB).",
            code="below_usage",
        )


def _check_limits(
    campaign: Campaign, submission: Submission, size: int, replaced: Master | None = None
) -> None:
    """Prüft Höchstgröße, Quote und Gesamtgrenze. Beim Ersetzen zählt der alte Master nicht mit:
    Er verschwindet, sobald der neue angenommen ist; geprüft wird die Differenz (#65)."""
    credit = (replaced.size or 0) if replaced else 0
    if size > campaign.max_master_size:
        raise UploadError(
            f"Ein Master darf höchstens {filesizeformat(campaign.max_master_size)} groß sein."
        )
    free = campaign.quota - usage(submission.masters.all()).total + credit
    if size > free:
        raise UploadError(
            f"Dieser Master passt nicht mehr in die Quote deiner Submission: "
            f"noch {filesizeformat(max(free, 0))} frei."
        )
    if size > campaign.global_cap - usage(Master.objects.all()).total + credit:
        raise UploadError(
            "Die Gesamtgrenze der Aktion ist erreicht. Bitte melde dich beim Betreiber."
        )


def _require_phase(action: window.Action) -> None:
    try:
        window.require(action)
    except window.NotAllowed as exc:
        raise UploadError(exc.reason) from exc


def may_start(submission: Submission) -> bool:
    """Ob die Submission jetzt einen neuen Upload beginnen darf."""
    return not submission.is_deleted and window.allowed(window.Action.START_UPLOAD)


def _live_uploads(masters):
    """Master im Upload, die nicht aufgegeben sind (`STALE_AFTER`)."""
    return masters.filter(state=Master.State.UPLOADING, created_at__gte=_stale_cutoff())


def shows_uploader(submission: Submission) -> bool:
    """Ob die Submission-Seite den Uploader zeigt: zum Beginnen neuer Uploads oder, in der
    Nachfrist, zum Fortsetzen begonnener."""
    if submission.is_deleted:
        return False
    if may_start(submission):
        return True
    return (
        window.allowed(window.Action.CONTINUE_UPLOAD)
        and _live_uploads(submission.masters.all()).exclude(upload_id="").exists()
    )


@dataclass(frozen=True)
class MasterRow:
    """Eine Master-Zeile der Submission-Seite mit den fertigen Urteilen."""

    master: Master
    can_abort: bool  # unterbrochener Upload, abbrechbar während der Aktion und der Nachfrist
    can_resume: bool  # abbrechbar und der Multipart-Upload im Speicher ist schon angelegt
    can_delete: bool  # angenommener Master, den Teilnehmende löschen dürfen
    can_edit_exposure: bool
    can_replace: bool  # angenommener Master, den Teilnehmende durch eine neue Datei ersetzen dürfen
    maybe_running: bool  # letzte Anfrage vor kurzem, läuft vielleicht noch in einem anderen Fenster


@dataclass(frozen=True)
class Overview:
    """Alles, was Seite und API zur Belegung und zu den Mastern einer Submission wissen müssen."""

    used: int
    quota: int
    percent: int
    rows: list[MasterRow]
    may_start: bool
    show_uploader: bool
    can_change: bool  # Teilnehmende dürfen ändern oder löschen (Spalte „Löschen“, Angaben ändern)


def overview(submission: Submission) -> Overview:
    """Belegung gegen die Quote und je Master eine Zeile; aufgegebene Uploads fehlen."""
    campaign = Campaign.current()
    used = usage(submission.masters.all()).total
    quota = campaign.quota if campaign else 0
    can_continue = window.allowed(window.Action.CONTINUE_UPLOAD)
    can_change = window.allowed(window.Action.PARTICIPANT_CHANGE, submission=submission)
    can_replace = can_change and may_start(submission)
    active_since = timezone.now() - ACTIVE_WITHIN
    stale_before = _stale_cutoff()
    live = _live_uploads(submission.masters.all())
    live_ids = set(live.values_list("pk", flat=True)) if can_continue else set()
    rows = []
    for master in submission.masters.exclude(state=Master.State.ABORTED).order_by(
        "created_at", "pk"
    ):
        uploading = master.state == Master.State.UPLOADING
        if uploading and master.created_at < stale_before:
            continue  # aufgegeben, nur noch nicht geräumt
        can_abort = master.pk in live_ids
        rows.append(
            MasterRow(
                master=master,
                can_abort=can_abort,
                can_resume=can_abort and bool(master.upload_id),
                # Ein Master im Upload wird abgebrochen, nicht gelöscht.
                can_delete=can_change and master.state in DELETABLE and not can_abort,
                # wie `services.change_exposure`: nur angenommene Master
                can_edit_exposure=can_change and master.state == Master.State.ACCEPTED,
                can_replace=can_replace and master.state == Master.State.ACCEPTED,
                maybe_running=can_abort
                and master.last_activity_at is not None
                and master.last_activity_at >= active_since,
            )
        )
    return Overview(
        used=used,
        quota=quota,
        percent=min(100, used * 100 // quota) if quota else 0,
        rows=rows,
        may_start=may_start(submission),
        show_uploader=shows_uploader(submission),
        can_change=can_change,
    )


def _replaced_master(submission: Submission, replaces) -> Master:
    """Der angenommene Master dieser Submission, den ein Upload ersetzen soll."""
    _require_phase(window.Action.PARTICIPANT_CHANGE)
    try:
        public_id = UUID(replaces) if isinstance(replaces, str) else None
    except ValueError:
        public_id = None
    master = (
        submission.masters.filter(public_id=public_id, state=Master.State.ACCEPTED).first()
        if public_id
        else None
    )
    if master is None:
        raise UploadError("Der Master, den du ersetzen willst, ist nicht (mehr) vorhanden.")
    # Ein zweiter Ersatz würde dieselbe Differenz noch einmal gutschreiben.
    if _live_uploads(master.replacements.all()).exists():
        raise UploadError("Für diesen Master läuft schon ein Ersatz-Upload.")
    return master


def start(submission: Submission, *, channel, filename, size, replaces=None) -> tuple[Master, str]:
    """Legt einen Master an und gibt den signierten Link zum Anlegen des Multipart-Uploads.

    Mit `replaces` (öffentliche ID eines angenommenen Masters der Submission) ersetzt der neue
    Master den alten, sobald er angenommen ist (`services.complete_replacement`). Er gehört dann
    zum Kanal des alten; geprüft wird nur die Differenz der Größen (#65).
    """
    _require_phase(window.Action.START_UPLOAD)
    if submission.is_deleted:
        raise UploadError("Diese Submission wurde gelöscht.")
    replaced = _replaced_master(submission, replaces) if replaces is not None else None
    if replaced:
        channel = replaced.channel
    if channel not in Master.Channel.values:
        raise UploadError("Bitte wähle einen gültigen Kanal.")
    if not isinstance(filename, str) or not filename.strip():
        raise UploadError("Dateiname fehlt.")
    suffix = EXTENSIONS.get(PurePosixPath(filename.lower()).suffix)
    if suffix is None:
        raise UploadError("Nur XISF- oder FITS-Dateien (.xisf, .fits, .fit, .fts).")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise UploadError("Ungültige Dateigröße.")

    campaign = Campaign.current()
    if campaign is None:
        raise UploadError("Die Aktion ist nicht eingerichtet.")

    # Prüfen und Reservieren in einer Transaktion: Bei SQLite (transaction_mode IMMEDIATE) sind
    # Schreibtransaktionen serialisiert, gleichzeitige Starts überziehen die Grenzen also nicht.
    with transaction.atomic():
        release_stale()
        _check_limits(campaign, submission, size, replaced)
        master = Master(
            submission=submission,
            channel=channel,
            channel_source=exposure.Source.MANUAL,
            original_name=filename.strip()[:255],
            declared_size=size,
            replaces=replaced,
            last_activity_at=timezone.now(),
        )
        master.key = ablage.master_key(submission.reference, master.public_id.hex, suffix)
        master.save()
    return master, get_storage().presign(S3Request("POST", master.key))


def abort(master: Master) -> Master:
    """Bricht einen laufenden Upload ab und gibt die Reservierung frei."""
    _require_phase(window.Action.CONTINUE_UPLOAD)
    if master.state == Master.State.ABORTED:
        return master
    if master.state != Master.State.UPLOADING:
        raise Conflict("Dieser Master ist schon abgeschlossen.")
    abort_multipart(master)
    master.state = Master.State.ABORTED
    master.save(update_fields=["state"])
    return master


def abort_multipart(master: Master) -> None:
    """Bricht den Multipart-Upload eines Masters im Speicher ab, wenn er eine Upload-ID hat.

    Scheitert das, wird es nur protokolliert: Aufräumen nach bestem Bemühen.
    """
    if not master.upload_id:
        return
    try:
        get_storage().abort_multipart(master.key, master.upload_id)
    except StorageError:
        # Schon abgeräumt (vom Browser oder durch Abschluss) oder nie angelegt; die
        # Lifecycle-Regel räumt Reste ohnehin ab. Der Aufrufer macht trotzdem weiter.
        log.info("Multipart-Upload war schon weg: %s", master.public_id)


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def part_size(declared_size: int) -> int:
    """Größe jedes Teils außer dem letzten, wie Uppy sie mit `getChunkSize` wählt (#166)."""
    return max(_ceil_div(declared_size, MAX_PARTS), MIN_PART_SIZE)


def max_part_number(declared_size: int) -> int:
    """Höchste Teilnummer, die zu einer angemeldeten Größe gehört (#135)."""
    return max(1, _ceil_div(declared_size, part_size(declared_size)))


def part_length(declared_size: int, part_number: int) -> int:
    """Länge genau dieses Teils; der letzte ist der Rest. Sie steht im signierten Link (#166)."""
    size = part_size(declared_size)
    return min(size, declared_size - (part_number - 1) * size)


def sign(master: Master, *, method, key, upload_id=None, part_number=None) -> str:
    """Signiert eine S3-Anfrage des Browsers, wenn sie zu diesem Master passt."""
    _require_phase(window.Action.CONTINUE_UPLOAD)
    if master.state != Master.State.UPLOADING:
        raise UploadError("Dieser Master ist schon abgeschlossen.")
    if key != master.key:
        raise UploadError("Schlüssel passt nicht zum Master.")
    if not isinstance(upload_id, str) or not upload_id:
        raise UploadError("Upload-ID fehlt.")
    if master.upload_id and upload_id != master.upload_id:
        raise UploadError("Upload-ID passt nicht zum Master.")

    if method == "PUT":
        if (
            isinstance(part_number, bool)
            or not isinstance(part_number, int)
            or not 1 <= part_number <= max_part_number(master.declared_size)
        ):
            raise UploadError("Ungültige Teilnummer.")
        content_length = part_length(master.declared_size, part_number)
    elif method in {"GET", "POST", "DELETE"}:
        part_number = content_length = None
    else:
        raise UploadError("Anfrage wird nicht signiert.")

    master.upload_id = upload_id
    master.last_activity_at = timezone.now()
    master.save(update_fields=["upload_id", "last_activity_at"])
    return get_storage().presign(
        S3Request(method, key, upload_id, part_number, content_length=content_length)
    )


def finish(master: Master, *, sha256) -> Master:
    """Prüft einen fertig hochgeladenen Master und nimmt ihn an oder lehnt ihn ab.

    Angenommen: Begleitdatei wird geschrieben. Abgelehnt: Datei wird gelöscht, Grund gespeichert.
    Die Prüfsumme kommt vom Browser und wird ungeprüft übernommen.
    """
    if not isinstance(sha256, str) or not _SHA256.match(sha256):
        raise UploadError("Ungültige Prüfsumme (erwartet: SHA-256 als 64 Hex-Zeichen).")
    _require_phase(window.Action.CONTINUE_UPLOAD)
    if master.state != Master.State.UPLOADING:
        return master
    storage = get_storage()
    size = storage.size(master.key)
    if size is None:
        raise NotFinished("Der Upload ist noch nicht abgeschlossen.")

    master.size = size
    master.completed_at = timezone.now()
    master.sha256 = sha256.lower()
    head = b""
    suffix = PurePosixPath(master.key).suffix
    if size != master.declared_size:
        result = validation.rejected(
            validation.Category.SIZE, "Die Größe weicht von der angemeldeten ab."
        )
    else:
        head = validation.read_head(lambda n: storage.read_head(master.key, n), suffix)
        result = validation.check(
            head,
            suffix=suffix,
            channel=master.channel,
            channel_label=master.get_channel_display(),
            size=size,
        )
    if result.ok:
        result = _check_duplicates(master)

    exposure_fields = []
    if result.ok:
        master.state = Master.State.ACCEPTED
        # Belichtungsangaben aus demselben Range Request; sie stehen nicht in der Begleitdatei.
        exposure_fields = exposure.apply_header(master, exposure.read(head, suffix))
        ablage.write_sidecar(master)
    else:
        master.state = Master.State.REJECTED
        master.rejection_reason = result.reason
        master.rejection_category = result.category
        storage.delete(master.key)
    master.save(
        update_fields=[
            "size",
            "completed_at",
            "state",
            "rejection_reason",
            "rejection_category",
            "sha256",
            "duplicate_of",
            *exposure_fields,
        ]
    )
    return master


def _check_duplicates(master: Master) -> validation.Result:
    """Dieselbe Datei in derselben Submission: ablehnen, in einer anderen: annehmen, markieren."""
    accepted = Master.objects.filter(sha256=master.sha256, state=Master.State.ACCEPTED).exclude(
        pk=master.pk
    )
    if accepted.filter(submission=master.submission).exists():
        return validation.rejected(
            validation.Category.DUPLICATE, "Diese Datei ist in deiner Submission schon vorhanden."
        )
    master.duplicate_of = accepted.order_by("created_at").first()
    return validation.ACCEPTED
