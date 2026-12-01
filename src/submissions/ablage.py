"""Ablage: was im Speicher liegt und unter welchem Schlüssel (ADR 0005, ADR 0006).

Dieses Modul besitzt das Schlüsselschema (Master, Begleitdatei, Equipment-Foto samt Thumbnail)
und stößt die Begleitdatei an; alle anderen Module fragen es, statt Schlüssel selbst zu bauen.
Darunter steht die Speicher-Schnittstelle (`storage`), die nur Schlüssel kennt. Schlüssel
bestehen aus Submission-ID und Zufalls-ID, nie aus Eingaben der Teilnehmenden.

Die Begleitdatei je Master bleibt Pflicht (ADR 0006): `write_sidecar` für einen Master,
`write_sidecars` für alle angenommenen einer Submission.
"""

import uuid
from typing import TYPE_CHECKING

from storage import get_storage

if TYPE_CHECKING:
    from .models import Master, Submission


def master_key(reference: str, public_id_hex: str, suffix: str) -> str:
    return f"{reference}/{public_id_hex}{suffix}"


def sidecar_key(key: str) -> str:
    """Schlüssel der Begleitdatei zu einem Master-Schlüssel."""
    return key.rsplit(".", 1)[0] + ".json"


def photo_keys(reference: str) -> tuple[str, str]:
    """Neue Schlüssel für Equipment-Foto und Thumbnail."""
    token = uuid.uuid4().hex
    return f"{reference}/foto-{token}.jpg", f"{reference}/foto-{token}-t.jpg"


def sidecar(master: "Master") -> dict:
    """Angaben neben dem Master, damit die Zuordnung ohne Datenbank rekonstruierbar ist.

    Die Namensnennung steht darin, wie sie an der Submission steht: Sie gibt es nur mit gültiger
    Einwilligung (`services.update_details`), die Begleitdatei fragt nicht noch einmal nach.
    """
    submission = master.submission
    return {
        "reference": submission.reference,
        # Zusammengeführte Quellen (Ticket #31); die Schlüssel behalten die alte Submission-ID.
        "merged_from": sorted(submission.aliases.values_list("reference", flat=True)) or None,
        "credit_name": submission.credit_name or None,
        "channel": master.channel,
        "original_name": master.original_name,
        "size": master.size,
        "completed_at": master.completed_at.isoformat(),
        "master_id": master.public_id.hex,
        "sha256": master.sha256,
        "duplicate_of": (
            {
                "reference": master.duplicate_of.submission.reference,
                "master_id": master.duplicate_of.public_id.hex,
            }
            if master.duplicate_of
            else None
        ),
    }


def write_sidecar(master: "Master") -> None:
    get_storage().put_json(master.sidecar_key, sidecar(master))


def write_sidecars(submission: "Submission") -> None:
    """Begleitdateien aller angenommenen Master neu schreiben, damit die Zuordnung ohne Datenbank
    stimmt. Sie vertraut `credit_name`: Den Namen gibt es nur mit gültiger Einwilligung, dafür
    sorgen die Schreibwege (`update_details`, `grant_credit`, `revoke`)."""
    from .models import Master

    for master in submission.masters.filter(state=Master.State.ACCEPTED):
        write_sidecar(master)


def delete_master_objects(master: "Master") -> None:
    """Datei und Begleitdatei des Masters aus dem Speicher; den Datensatz löscht der Aufrufer."""
    storage = get_storage()
    storage.delete(master.key)
    storage.delete(master.sidecar_key)
