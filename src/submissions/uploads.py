"""Übersicht einer Submission für Seite und API: Belegung gegen die Quote, je Master eine Zeile
mit den fertigen Urteilen, und ob der Uploader erscheint.

Die Regeln dahinter liegen in `masters` (Lebenszyklus), `belegung`, `window` und `services`
(Belichtungsangaben änderbar); hier werden sie
nur für die Anzeige zusammengetragen.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from . import belegung, masters, services, window
from .models import Campaign, Master, Submission
from .protokoll import PARTICIPANT

# So lange nach der letzten Anfrage läuft ein Upload vielleicht noch (Teile sind mindestens
# MIN_PART_SIZE groß, über eine langsame Leitung dauert einer ein paar Minuten).
ACTIVE_WITHIN = timedelta(minutes=5)


def may_start(submission: Submission) -> bool:
    """Ob die Submission jetzt einen neuen Upload beginnen darf."""
    return not submission.is_deleted and window.allowed(window.Action.START_UPLOAD)


def shows_uploader(submission: Submission) -> bool:
    """Ob die Submission-Seite den Uploader zeigt: zum Beginnen neuer Uploads oder, in der
    Nachfrist, zum Fortsetzen begonnener."""
    if submission.is_deleted:
        return False
    if may_start(submission):
        return True
    return (
        window.allowed(window.Action.CONTINUE_UPLOAD)
        and belegung.live_uploads(submission.masters.all()).exclude(upload_id="").exists()
    )


@dataclass(frozen=True)
class MasterRow:
    """Eine Master-Zeile der Submission-Seite mit den fertigen Urteilen."""

    master: Master
    can_abort: bool  # unterbrochener Upload, abbrechbar während der Aktion und der Nachfrist
    can_resume: bool  # abbrechbar und der Multipart-Upload im Speicher ist schon angelegt
    can_delete: bool  # angenommener Master, den Teilnehmende löschen dürfen
    can_edit_exposure: bool
    can_replace: bool  # Master, den Teilnehmende jetzt durch eine neue Datei ersetzen dürfen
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
    used = belegung.usage(submission.masters.all()).total
    quota = campaign.quota if campaign else 0
    can_continue = window.allowed(window.Action.CONTINUE_UPLOAD)
    can_change = window.allowed(window.Action.PARTICIPANT_CHANGE, submission=submission)
    can_replace = can_change and may_start(submission)
    active_since = timezone.now() - ACTIVE_WITHIN
    live_ids = set(belegung.live_uploads(submission.masters.all()).values_list("pk", flat=True))
    replaceable_ids = (
        set(masters.replaceable(submission.masters.all()).values_list("pk", flat=True))
        if can_replace
        else set()
    )
    rows = []
    for master in submission.masters.exclude(state=Master.State.ABORTED).order_by(
        "created_at", "pk"
    ):
        if master.state == Master.State.UPLOADING and master.pk not in live_ids:
            continue  # aufgegeben, nur noch nicht geräumt
        can_abort = can_continue and master.pk in live_ids
        rows.append(
            MasterRow(
                master=master,
                can_abort=can_abort,
                can_resume=can_abort and bool(master.upload_id),
                # Ein Master im Upload wird abgebrochen, nicht gelöscht.
                can_delete=can_change and masters.is_deletable(master) and not can_abort,
                can_edit_exposure=services.may_change_exposure(master, PARTICIPANT),
                can_replace=master.pk in replaceable_ids,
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
