"""Export: Manifest und Download-Liste für die Betreiber, endgültiger Export (ADR 0008).

Ein vorläufiger Export ist jederzeit möglich und enthält nur das Manifest, ohne Links. Den
endgültigen Export gibt es genau einmal, frühestens nach Ende der Aktion plus Nachfrist; danach
stellt jedes Manifest und jede Download-Liste neue Links aus, bis die Löschfrist abläuft.
"""

from datetime import datetime, timedelta
from pathlib import PurePosixPath

from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from storage import get_storage

from . import exposure, window
from .models import Campaign, Consent, Master, Submission

# Grenze vorsignierter S3-Links (SigV4): 7 Tage.
LINK_SECONDS = 7 * 24 * 3600


class ExportError(Exception):
    """Der endgültige Export ist (noch oder nicht mehr) nicht möglich; die Nachricht erklärt es."""


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def path(master: Master) -> str:
    """Zielpfad beim Herunterladen, z. B. `SW-7K3Q/Ha_3f9c1a2b.xisf`.

    Eingaben der Teilnehmenden fließen nicht ein; der Originalname steht nur im Manifest. Die
    Download-Liste legt die Namen fest, nicht die Objekt-Schlüssel.
    """
    suffix = PurePosixPath(master.key).suffix
    return f"{master.submission.reference}/{master.channel}_{master.public_id.hex[:8]}{suffix}"


def links_available(campaign: Campaign, now: datetime | None = None) -> bool:
    """Links gibt es nur nach dem endgültigen Export und bis zum Ablauf der Löschfrist."""
    return window.allowed(window.Action.LINKS, campaign=campaign, now=now)


def may_finalize(campaign: Campaign) -> str | None:
    """Warum der endgültige Export jetzt nicht geht, oder None, wenn er geht."""
    return window.refusal(window.Action.FINALIZE, campaign=campaign)


def finalize(campaign: Campaign) -> Campaign:
    """Endgültiger Export: friert alle Submissions ein, auch für Betreiber, und startet die
    Löschfrist. Genau einmal möglich."""
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().get(pk=campaign.pk)
        refusal = may_finalize(campaign)
        if refusal:
            raise ExportError(refusal)
        campaign.exported_at = timezone.now()
        campaign.save(update_fields=["exported_at"])
    return campaign


def days_left(campaign: Campaign, now: datetime | None = None) -> int | None:
    """Wie viele Tage die Löschfrist noch läuft (angefangene Tage zählen), sonst None."""
    if window.stage(campaign, now) not in (window.Stage.EXPORTED, window.Stage.EXPIRED):
        return None
    left = campaign.deletes_at - (now or timezone.now())
    return max(0, -(-left // timedelta(days=1)))


def manifest(campaign: Campaign, *, links: bool = False) -> dict:
    """Das Manifest: Aktion → Submissions → angenommene Master und Equipment-Foto.

    Mit `links` (nur nach dem endgültigen Export) bekommt jeder Master einen Download-Link,
    der 7 Tage gilt, höchstens bis zum Ablauf der Löschfrist.
    """
    if links and (reason := window.refusal(window.Action.LINKS, campaign=campaign)):
        raise ExportError(reason)
    storage = get_storage() if links else None
    # 7 Tage, aber nie über die Löschung hinaus.
    seconds = (
        min(LINK_SECONDS, int((campaign.deletes_at - timezone.now()).total_seconds()))
        if links
        else None
    )
    submissions = (
        Submission.objects.order_by("created_at")
        .select_related("equipment_photo", "merged_into")
        .prefetch_related(
            Prefetch("consents", queryset=_consents_queryset()),
            Prefetch(
                "aliases",
                queryset=Submission.objects.order_by("merged_at", "pk").prefetch_related(
                    Prefetch("consents", queryset=_consents_queryset())
                ),
            ),
            Prefetch(
                "masters",
                queryset=Master.objects.filter(state=Master.State.ACCEPTED)
                .select_related("submission", "duplicate_of__submission")
                .order_by("created_at"),
            ),
        )
    )
    entries = []
    for submission in submissions:
        if submission.is_merged:
            # Eine zusammengeführte Quelle ist nur Alias (Ticket #31): ihre Master stehen beim Ziel.
            entries.append(
                {
                    "reference": submission.reference,
                    "merged_into": submission.merged_into.reference,
                    "merged_at": _time(submission.merged_at),
                }
            )
            continue
        if submission.is_deleted:
            # Keine Submission-ID soll spurlos verschwinden.
            entries.append(
                {
                    "reference": submission.reference,
                    "deleted_at": _time(submission.deleted_at),
                    "amended_at": _time(submission.amended_at),
                }
            )
            continue
        entries.append(
            {
                "reference": submission.reference,
                "credit_name": submission.credit_name or None,
                "setup_description": submission.setup_description,
                "created_at": _time(submission.created_at),
                "amended_at": _time(submission.amended_at),
                "consents": _consents(submission),
                # Die Quellen mit ihren Einwilligungen: Die Master der Quelle sind unter deren
                # Einwilligung hochgeladen worden. Kein Name der Quelle, er ist beim Zusammenführen
                # gelöscht; die öffentliche Namensnennung gilt nur nach `credit_name` des Ziels.
                "merged_from": [
                    {
                        "reference": alias.reference,
                        "merged_at": _time(alias.merged_at),
                        "created_at": _time(alias.created_at),
                        "consents": _consents(alias),
                    }
                    for alias in submission.aliases.all()
                ],
                "masters": [_master(m, storage, seconds) for m in submission.masters.all()],
                "equipment_photo": _photo(submission, storage, seconds),
            }
        )
    return {
        "final": campaign.is_exported,
        "created_at": _time(timezone.now()),
        "campaign": {
            "object_name": campaign.object_name,
            "starts_at": _time(campaign.starts_at),
            "ends_at": _time(campaign.ends_at),
            "exported_at": _time(campaign.exported_at),
            "deletes_at": _time(campaign.deletes_at),
        },
        "links_valid_until": (
            _time(timezone.now() + timedelta(seconds=seconds)) if links else None
        ),
        "submissions": entries,
    }


def _consents_queryset():
    return Consent.objects.order_by("kind", "granted_at", "pk")


def _consents(submission: Submission) -> list[dict]:
    return [
        {
            "kind": c.kind,
            "granted_at": _time(c.granted_at),
            "text_version": c.text_version,
            "revoked_at": _time(c.revoked_at),
        }
        for c in submission.consents.all()
    ]


def _master(master: Master, storage, seconds: int | None) -> dict:
    original = master.duplicate_of
    entry = {
        "master_id": master.public_id.hex,
        "channel": master.channel,
        "original_name": master.original_name,
        "size": master.size,
        "sha256": master.sha256,
        "duplicate_of": (
            {"reference": original.submission.reference, "master_id": original.public_id.hex}
            if original
            else None
        ),
        "path": path(master),
        "exposure": exposure.manifest_values(master),
    }
    if storage is not None:
        entry["url"] = storage.download_url(master.key, seconds=seconds)
    return entry


def _photo(submission: Submission, storage, seconds: int | None) -> dict | None:
    """Das Equipment-Foto, ohne Thumbnail; Zielpfad wie bei den Mastern ohne Eingaben der
    Teilnehmenden."""
    photo = submission.photo
    if photo is None:
        return None
    entry = {"path": f"{submission.reference}/equipment.jpg", "saved_at": _time(photo.saved_at)}
    if storage is not None:
        entry["url"] = storage.download_url(photo.key, seconds=seconds)
    return entry


def download_list(data: dict) -> str:
    """Download-Liste im Eingabeformat von `aria2c` (`aria2c -i liste.txt`): je Master Link,
    Zielpfad und Prüfsumme, die aria2c nach dem Laden abgleicht; dazu die Equipment-Fotos
    (ohne Prüfsumme, der Browser meldet für sie keine)."""
    lines = []
    for submission in data["submissions"]:
        for master in submission.get("masters", []):
            lines.append(master["url"])
            lines.append(f"  out={master['path']}")
            if master["sha256"]:
                lines.append(f"  checksum=sha-256={master['sha256']}")
        photo = submission.get("equipment_photo")
        if photo:
            lines.append(photo["url"])
            lines.append(f"  out={photo['path']}")
    return "\n".join(lines) + "\n" if lines else ""
