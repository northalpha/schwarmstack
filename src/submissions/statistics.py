"""Statistik für die Betreiber: Stand der Aktion, bei jedem Aufruf frisch berechnet.

Zählt Submissions, nie Personen. Nicht öffentlich: Sie erscheint nur im Admin. Öffentlich sind nur
die Community-Zahlen (`community_numbers`), reine Summen ohne Namen, Submission-IDs oder
einzelne Submissions.
"""

import datetime as dt
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.urls import reverse

from .belegung import live_uploads, usage
from .models import Campaign, EarlyRejection, Master, Submission
from .validation import Category
from .verlauf import Chart, charts

# Der Verlauf zählt Tage in der Zeit der Betreiber, nicht in UTC.
DAY_ZONE = ZoneInfo("Europe/Berlin")

MB = 10**6


@dataclass(frozen=True)
class ChannelRow:
    label: str
    count: int
    size: int


@dataclass(frozen=True)
class RejectionRow:
    """`count`: abgelehnte Master (nach dem Upload). `early`: vorab beim Start abgelehnte Dateien,
    ohne Master (#204)."""

    label: str
    count: int
    url: str
    early: int = 0


@dataclass
class Day:
    day: dt.date
    new_submissions: int = 0
    accepted: int = 0
    deletions: int = 0


@dataclass
class Statistics:
    submissions_active: int
    submissions_deleted: int
    masters_by_state: list[tuple[str, int]]
    channels: list[ChannelRow]
    accepted: int
    reserved: int
    global_cap: int | None
    duplicates: int
    rejections: list[RejectionRow]
    days: list[Day] = field(default_factory=list)

    @property
    def charts(self) -> list[Chart]:
        return charts(self.days)

    @property
    def used(self) -> int:
        """Belegung: angenommene Master plus Reservierungen laufender Uploads."""
        return self.accepted + self.reserved

    @property
    def used_percent(self) -> int | None:
        if not self.global_cap:
            return None
        return min(100, self.used * 100 // self.global_cap)

    @property
    def free(self) -> int | None:
        return None if self.global_cap is None else max(self.global_cap - self.used, 0)


def compute() -> Statistics:
    """Rein lesend. Aufgegebene Uploads zählen als „abgebrochen“, auch wenn sie noch nicht geräumt
    sind (wie in der Belegung)."""
    campaign = Campaign.current()
    submissions = Submission.objects.aggregate(
        active=Count("pk", filter=Q(deleted_at__isnull=True, merged_into__isnull=True)),
        deleted=Count("pk", filter=Q(deleted_at__isnull=False)),
    )
    by_state = dict(
        Master.objects.values_list("state").annotate(n=Count("pk")).values_list("state", "n")
    )
    stale = by_state.get(Master.State.UPLOADING, 0) - live_uploads(Master.objects.all()).count()
    if stale:
        by_state[Master.State.UPLOADING] -= stale
        by_state[Master.State.ABORTED] = by_state.get(Master.State.ABORTED, 0) + stale
    accepted = Master.objects.filter(state=Master.State.ACCEPTED)
    accepted_bytes, reserved_bytes = usage(Master.objects.all())
    return Statistics(
        submissions_active=submissions["active"],
        submissions_deleted=submissions["deleted"],
        masters_by_state=[(label, by_state.get(value, 0)) for value, label in Master.State.choices],
        channels=_channels(accepted),
        accepted=accepted_bytes,
        reserved=reserved_bytes,
        global_cap=campaign.global_cap if campaign else None,
        duplicates=accepted.filter(duplicate_of__isnull=False).count(),
        rejections=_rejections(),
        days=_days(accepted),
    )


def community_numbers() -> dict[str, int]:
    """Community-Zahlen: dieselben Regeln wie `compute()`, rein lesend wie diese.

    Submissions: alle nicht gelöschten, auch ohne Master. Master und Bytes: nur angenommene,
    Dubletten eingeschlossen; Reservierungen laufender Uploads zählen nicht.

    Lights und Belichtung (ADR 0010): Summe über angenommene Master ohne Dubletten, damit dieselbe
    Aufnahme nicht doppelt zählt. Master ohne Angaben fehlen in den Summen; `mastersWithExposure`
    zählt die Master, die mindestens einen der beiden Werte haben. Sekunden ganzzahlig gerundet.

    `exposureMinutes` und `megabytes` (1 MB = 10^6 Bytes) sind dieselben Summen in anderer Einheit,
    je aus dem genauen Wert auf ganze Zahlen gerundet. `exposureSeconds` und `bytes` bleiben.
    """
    accepted_bytes = usage(Master.objects.all()).accepted
    exposure = Master.objects.filter(
        state=Master.State.ACCEPTED, duplicate_of__isnull=True
    ).aggregate(
        lights=Sum("light_count"),
        seconds=Sum("total_exposure"),
        with_exposure=Count(
            "pk", filter=Q(light_count__isnull=False) | Q(total_exposure__isnull=False)
        ),
    )
    seconds = exposure["seconds"] or Decimal(0)
    return {
        "submissions": Submission.objects.filter(
            deleted_at__isnull=True, merged_into__isnull=True
        ).count(),
        "masters": Master.objects.filter(state=Master.State.ACCEPTED).count(),
        "bytes": accepted_bytes,
        "megabytes": int((Decimal(accepted_bytes) / MB).to_integral_value(ROUND_HALF_UP)),
        "lights": exposure["lights"] or 0,
        "exposureSeconds": int(seconds.to_integral_value(ROUND_HALF_UP)),
        "exposureMinutes": int((seconds / 60).to_integral_value(ROUND_HALF_UP)),
        "mastersWithExposure": exposure["with_exposure"],
    }


def _channels(accepted) -> list[ChannelRow]:
    rows = {
        row["channel"]: row
        for row in accepted.values("channel").annotate(n=Count("pk"), size=Sum("size"))
    }
    return [
        ChannelRow(label, rows[value]["n"], rows[value]["size"] or 0)
        for value, label in Master.Channel.choices
        if value in rows
    ]


def _rejections() -> list[RejectionRow]:
    counts = dict(
        Master.objects.filter(state=Master.State.REJECTED)
        .values_list("rejection_category")
        .annotate(n=Count("pk"))
        .values_list("rejection_category", "n")
    )
    early = dict(
        EarlyRejection.objects.values_list("category")
        .annotate(n=Count("pk"))
        .values_list("category", "n")
    )
    changelist = reverse("operator:submissions_master_changelist")
    return [
        RejectionRow(
            category.label,
            counts.get(category.value, 0),
            f"{changelist}?state__exact=rejected&rejection_category__exact={category.value}",
            early.get(category.value, 0),
        )
        for category in Category
    ]


def _days(accepted) -> list[Day]:
    """Verlauf nach heutigem Stand: Gelöschte Submissions und gelöschte Master fehlen,
    die Zahl der Löschungen steht getrennt daneben."""
    days: dict[dt.date, Day] = {}

    def row(day: dt.date) -> Day:
        return days.setdefault(day, Day(day))

    for item in (
        Submission.objects.filter(deleted_at__isnull=True, merged_into__isnull=True)
        .annotate(day=TruncDate("created_at", tzinfo=DAY_ZONE))
        .values("day")
        .annotate(n=Count("pk"))
    ):
        row(item["day"]).new_submissions = item["n"]
    for item in (
        accepted.annotate(day=TruncDate("completed_at", tzinfo=DAY_ZONE))
        .values("day")
        .annotate(size=Sum("size"))
    ):
        row(item["day"]).accepted = item["size"] or 0
    for item in (
        Submission.objects.filter(deleted_at__isnull=False)
        .annotate(day=TruncDate("deleted_at", tzinfo=DAY_ZONE))
        .values("day")
        .annotate(n=Count("pk"))
    ):
        row(item["day"]).deletions = item["n"]
    return sorted(days.values(), key=lambda d: d.day, reverse=True)
