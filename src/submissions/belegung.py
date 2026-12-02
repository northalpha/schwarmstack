"""Belegung: der belegte Platz, gerechnet gegen Quote und Gesamtgrenze (Glossar „Belegung“).

Angenommene Master zählen mit ihrer tatsächlichen Größe, laufende Uploads mit der angemeldeten
(Reservierung). Aufgegebene Uploads (älter als `STALE_AFTER`) zählen nicht, ob sie schon geräumt
sind oder nicht.
"""

from datetime import timedelta
from decimal import ROUND_UP, Decimal
from typing import NamedTuple

from django.core.exceptions import ValidationError
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.template.defaultfilters import filesizeformat
from django.utils import timezone

from .models import Master

# Nach dieser Zeit gilt ein nie abgeschlossener Upload als aufgegeben (wie die Lifecycle-Regel).
STALE_AFTER = timedelta(days=7)


def stale_cutoff():
    """Wer vor diesem Zeitpunkt einen Upload begonnen und nicht abgeschlossen hat, gab ihn auf."""
    return timezone.now() - STALE_AFTER


def live_uploads(masters):
    """Master im Upload, die nicht aufgegeben sind (`STALE_AFTER`)."""
    return masters.filter(state=Master.State.UPLOADING, created_at__gte=stale_cutoff())


def _usage_sums(prefix: str = "") -> tuple[Sum, Sum]:
    """Die eine Definition der Belegung. `prefix` führt von einem anderen Modell zu den
    Mastern."""
    return (
        Sum(f"{prefix}size", filter=Q(**{f"{prefix}state": Master.State.ACCEPTED})),
        Sum(
            f"{prefix}declared_size",
            filter=Q(
                **{
                    f"{prefix}state": Master.State.UPLOADING,
                    f"{prefix}created_at__gte": stale_cutoff(),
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
