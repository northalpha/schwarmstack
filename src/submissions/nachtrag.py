"""Nachtrag nach dem endgültigen Export (ADR 0008): Ein Widerruf oder eine Löschung danach wird an
der Submission vermerkt und den Betreibern gemeldet.

Eigenes Modul, damit `services` (Löschung) und `einwilligung` (Widerruf) beide darauf bauen, ohne
einander zu importieren.
"""

from django.utils import timezone

from schwarmstack import notices

from . import window
from .models import Campaign, Submission


def melden(submission: Submission, what: str) -> None:
    """Nach dem endgültigen Export ist ein Widerruf oder eine Löschung ein Nachtrag: Er wird an
    der Submission vermerkt und den Betreibern gemeldet, damit sie ihre Kopien anpassen. Vorher
    geschieht nichts."""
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
