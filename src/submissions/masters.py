"""Lebenszyklus eines Masters: Upload beginnen, signieren, abschließen, abbrechen, löschen.

Der Browser führt die S3-Anfragen selbst aus (ADR 0005, ADR 0009); hier wird entschieden, welche
Anfrage für welchen Master signiert wird, und der Master nach dem Upload übernommen. Jeder
Übergang trägt seine Folgen selbst:

- `finish` prüft den Master (Prüfung, Dubletten), liest die Belichtungsangaben, schreibt die
  Begleitdatei und schließt ein Ersetzen ab (#65): Der alte Master ist danach weg.
- `delete` und `delete_all` brechen einen laufenden Upload im Speicher ab, löschen Datei und
  Begleitdatei und machen bei Dubletten den frühesten verbliebenen Master zum Original.
- `abort_abandoned` und `release_stale` räumen verlassene und aufgegebene Uploads.

Die Belegung (Quote, Gesamtgrenze) rechnet `belegung`; das Zeitfenster entscheidet `window`.
"""

import logging
import re
from datetime import timedelta
from pathlib import PurePosixPath
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.template.defaultfilters import filesizeformat
from django.utils import timezone

from storage import S3Request, StorageError, get_storage

from . import ablage, belegung, exposure, header, validation, window
from .models import Campaign, EarlyRejection, Master, Submission
from .protokoll import PARTICIPANT, Actor, log, require_change

# Endungen der Teilnehmenden -> Endung im Speicher
EXTENSIONS = {".xisf": ".xisf", ".fits": ".fits", ".fit": ".fits", ".fts": ".fits"}
logger = logging.getLogger(__name__)

MAX_PARTS = 10_000
# Jeder Teil außer dem letzten ist mindestens so groß (S3 verlangt es). Die Teilgröße rechnet der
# Server aus der angemeldeten Größe aus (`part_size`), der Uploader bekommt beide Zahlen und
# rechnet genauso (#166).
MIN_PART_SIZE = 5 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
# Nach dieser Zeit ohne Aktivität (jede Signierung zählt) bricht die Aufräumung `abort_abandoned`
# einen Upload im Speicher ab, unabhängig von der Lifecycle-Regel (#162). Getrennt von
# `belegung.STALE_AFTER`: Das gilt weiter für die Belegung (ohne Aufräumung) und gleicht die
# Lifecycle-Regel. Ein so abgebrochener Master gibt seine Reservierung sofort frei, wie beim
# Abbrechen im Browser.
ABANDON_AFTER = timedelta(hours=48)

# Nur diese Master lassen sich löschen; abgelehnte und abgebrochene haben keine Datei mehr.
_DELETABLE = (Master.State.ACCEPTED, Master.State.UPLOADING)


class UploadError(Exception):
    """Anfrage ist ungültig (HTTP 400)."""


class HeadIncomplete(Exception):
    """Der geschickte Anfang der Datei reicht nicht, um den Header zu lesen (#204).

    `needed`: so viele Bytes vom Anfang der Datei braucht der Server; der Browser schickt den Start
    mit ihnen erneut. Nur bei XISF-Headern über `header.HEAD_BYTES` (#186)."""

    def __init__(self, needed: int):
        super().__init__(f"Bitte die ersten {needed} Bytes der Datei schicken.")
        self.needed = needed


class NotFinished(Exception):
    """Der Upload ist im Speicher noch nicht abgeschlossen (HTTP 409)."""


class Conflict(Exception):
    """Der Master ist in einem Zustand, der das nicht erlaubt (HTTP 409)."""


def label(master: Master) -> str:
    """Kanal und Dateiname, wie Protokoll und Rückfragen den Master nennen."""
    return f"{master.get_channel_display()} {master.original_name}"


def is_deletable(master: Master) -> bool:
    """Ob der Master eine Datei hat, die sich löschen lässt (unabhängig vom Zeitfenster)."""
    return master.state in _DELETABLE


def deletable(masters):
    """Die Master aus `masters`, die sich löschen lassen (wie `is_deletable`)."""
    return masters.filter(state__in=_DELETABLE)


def replaceable(masters):
    """Die Master aus `masters`, die sich ersetzen lassen (unabhängig vom Zeitfenster): angenommen
    und ohne laufenden Ersatz-Upload. Ein zweiter Ersatz würde dieselbe Differenz noch einmal
    gutschreiben (#65)."""
    return masters.filter(state=Master.State.ACCEPTED).exclude(
        pk__in=belegung.live_uploads(Master.objects.filter(replaces__isnull=False)).values(
            "replaces"
        )
    )


def is_replaceable(master: Master) -> bool:
    """Ob sich der Master ersetzen lässt (wie `replaceable`)."""
    return replaceable(Master.objects.filter(pk=master.pk)).exists()


# -- Upload --------------------------------------------------------------------


def _require_phase(action: window.Action) -> None:
    try:
        window.require(action)
    except window.NotAllowed as exc:
        raise UploadError(exc.reason) from exc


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
    free = campaign.quota - belegung.usage(submission.masters.all()).total + credit
    if size > free:
        raise UploadError(
            f"Dieser Master passt nicht mehr in die Quote deiner Submission: "
            f"noch {filesizeformat(max(free, 0))} frei."
        )
    if size > campaign.global_cap - belegung.usage(Master.objects.all()).total + credit:
        raise UploadError(
            "Die Gesamtgrenze der Aktion ist erreicht. Bitte melde dich beim Betreiber."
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
    if not is_replaceable(master):
        raise UploadError("Für diesen Master läuft schon ein Ersatz-Upload.")
    return master


def start(
    submission: Submission, *, channel, filename, size, head, replaces=None
) -> tuple[Master, str]:
    """Legt einen Master an und gibt den signierten Link zum Anlegen des Multipart-Uploads.

    `head` ist der Anfang der Datei, den der Browser mitschickt: die ersten `header.HEAD_BYTES`
    (oder die ganze Datei, wenn sie kleiner ist). Er wird mit denselben Regeln wie in `finish`
    geprüft; eine Datei, die dort abgelehnt würde, startet gar nicht erst (#204). Reicht er für
    einen großen XISF-Header nicht, wirft `start` `HeadIncomplete`. Maßgeblich bleibt `finish`:
    Der Browser kann einen anderen Anfang schicken, als er hochlädt.

    Mit `replaces` (öffentliche ID eines angenommenen Masters der Submission) ersetzt der neue
    Master den alten, sobald `finish` ihn annimmt. Er gehört dann zum Kanal des alten; geprüft
    wird nur die Differenz der Größen (#65).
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
    # Die billigen Grenzen zuerst (ohne zu reservieren): Passt die Datei nicht, kommt es auf den
    # Header nicht an. Verbindlich geprüft wird unten mit der Reservierung.
    _check_limits(campaign, submission, size, replaced)
    _precheck_header(head, suffix=suffix, channel=channel, size=size)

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


def _precheck_header(head, *, suffix: str, channel: str, size: int) -> None:
    """Vorab-Prüfung des Headers aus dem Anfang, den der Browser geschickt hat (#204).

    Liest wie `finish` über `header.read`: Die Lesefunktion liefert die geschickten Bytes und
    verlangt mehr (`HeadIncomplete`), wenn `read_head` mehr braucht, als die Datei laut Größe hat
    und der Browser geschickt hat."""
    if not isinstance(head, bytes):
        raise UploadError("Der Anfang der Datei fehlt.")
    if len(head) > size:
        raise UploadError("Der Anfang der Datei ist größer als die Datei.")

    def read(n: int) -> bytes:
        if len(head) < min(n, size):
            raise HeadIncomplete(min(n, size))
        return head[:n]

    parsed = header.read(read, suffix)
    result = validation.check(
        parsed, channel=channel, channel_label=Master.Channel(channel).label, size=size
    )
    if not result.ok:
        EarlyRejection.objects.create(category=result.category)
        raise UploadError(result.reason)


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

    Angenommen: Begleitdatei wird geschrieben, ein ersetzter Master gelöscht. Abgelehnt: Datei
    wird gelöscht, Grund gespeichert. Die Prüfsumme kommt vom Browser und wird ungeprüft
    übernommen. Ein zweiter Aufruf ändert nichts mehr, holt aber ein Ersetzen nach, das beim
    ersten nicht fertig wurde.
    """
    if not isinstance(sha256, str) or not _SHA256.match(sha256):
        raise UploadError("Ungültige Prüfsumme (erwartet: SHA-256 als 64 Hex-Zeichen).")
    _require_phase(window.Action.CONTINUE_UPLOAD)
    if master.state != Master.State.UPLOADING:
        _complete_replacement(master)
        return master
    storage = get_storage()
    size = storage.size(master.key)
    if size is None:
        raise NotFinished("Der Upload ist noch nicht abgeschlossen.")

    master.size = size
    master.completed_at = timezone.now()
    master.sha256 = sha256.lower()
    parsed = None
    if size != master.declared_size:
        result = validation.rejected(
            validation.Category.SIZE, "Die Größe weicht von der angemeldeten ab."
        )
    else:
        # Einmal lesen und parsen; Prüfung und Belichtungsangaben bauen darauf (#199).
        parsed = header.read(
            lambda n: storage.read_head(master.key, n), PurePosixPath(master.key).suffix
        )
        result = validation.check(
            parsed,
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
        exposure_fields = exposure.apply_header(master, parsed)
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
    _complete_replacement(master)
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


def _complete_replacement(master: Master) -> None:
    """Löscht den Master, den der angenommene `master` ersetzt, und vermerkt es im Protokoll.

    Wirkt nur bei einem angenommenen Master mit noch vorhandenem Vorgänger; sonst bleibt alles,
    wie es ist (abgelehnt, abgebrochen, schon ersetzt) (#65).
    """
    old = master.replaces
    if master.state != Master.State.ACCEPTED or old is None:
        return
    old_label = label(old)
    _remove(old)
    log(PARTICIPANT, master.submission, f"Master {old_label} ersetzt durch {label(master)}")


def abort(master: Master) -> Master:
    """Bricht einen laufenden Upload ab und gibt die Reservierung frei."""
    _require_phase(window.Action.CONTINUE_UPLOAD)
    if master.state == Master.State.ABORTED:
        return master
    if master.state != Master.State.UPLOADING:
        raise Conflict("Dieser Master ist schon abgeschlossen.")
    _abort_multipart(master)
    master.state = Master.State.ABORTED
    master.save(update_fields=["state"])
    return master


def _abort_multipart(master: Master) -> None:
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
        logger.info("Multipart-Upload war schon weg: %s", master.public_id)


# -- Aufräumen -----------------------------------------------------------------


def release_stale() -> None:
    """Aufgegebene Uploads räumen: Sie bekommen den Zustand „abgebrochen“. Reines Aufräumen: Die
    Belegung zählt aufgegebene Uploads auch ohne diesen Aufruf nicht mehr mit."""
    Master.objects.filter(
        state=Master.State.UPLOADING, created_at__lt=belegung.stale_cutoff()
    ).update(state=Master.State.ABORTED)


def abort_abandoned(*, dry_run: bool = False) -> int:
    """Bricht verlassene Uploads (ohne Aktivität seit `ABANDON_AFTER`) im Speicher ab und setzt
    sie auf „abgebrochen“. Maßgeblich ist `last_activity_at`, ersatzweise `created_at`. Ein
    Fehler im Speicher stoppt den Lauf nicht (`_abort_multipart` protokolliert nur). Gibt die Zahl
    der betroffenen Master zurück; mit `dry_run` ändert nichts etwas.

    Jeder Master wird zuerst mit einem bedingten Update beansprucht: Meldet er sich zwischen
    Abfrage und Abbruch noch (Signierung, Abschluss), bleibt er unberührt. Reine Aufräumung, daher
    ohne Prüfung des Zeitfensters, anders als `abort`."""
    cutoff = timezone.now() - ABANDON_AFTER
    abandoned = Master.objects.filter(state=Master.State.UPLOADING).filter(
        Q(last_activity_at__lt=cutoff) | Q(last_activity_at__isnull=True, created_at__lt=cutoff)
    )
    if dry_run:
        return abandoned.count()
    count = 0
    for master in abandoned:
        if abandoned.filter(pk=master.pk).update(state=Master.State.ABORTED):
            _abort_multipart(master)
            count += 1
    return count


# -- Löschen -------------------------------------------------------------------


def delete(master: Master, *, actor: Actor) -> None:
    """Löscht einen Master durch Teilnehmende oder Betreiber (`window.NotAllowed`, wenn es nicht
    mehr geht) und vermerkt es im Protokoll."""
    require_change(actor, master.submission)
    master_label = label(master)
    _remove(master)
    log(actor, master.submission, f"Master {master_label} gelöscht")


def delete_all(masters) -> None:
    """Löscht diese Master samt Dateien, ohne Zeitfenster und ohne Protokoll je Master: für die
    Löschung einer Submission und für Dubletten beim Zusammenführen, die selbst prüfen und
    protokollieren. Master ohne Datei (abgelehnt, abgebrochen) verschwinden nur aus der
    Datenbank."""
    for master in list(masters):
        if is_deletable(master):
            _remove(master)
        else:
            master.delete()


def _remove(master: Master) -> None:
    """Datei und Begleitdatei sofort aus dem Speicher, dann den Datensatz.

    Ein Master im Upload wird im Speicher abgebrochen. Zeigen andere Master als Dublette auf ihn,
    wird der früheste von ihnen zum Original.
    """
    if master.state == Master.State.UPLOADING:
        _abort_multipart(master)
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
