"""Verlauf der Aktion als Graph für die Statistik (Ticket #184).

Rechnet die Tageswerte (`statistics.Day`) in SVG-Koordinaten um; das Template zeichnet nur noch.
Ohne JS-Bibliothek, denn der strenge CSP erlaubt keine externen Skripte.
"""

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from django.template.defaultfilters import filesizeformat

WIDTH, HEIGHT = 640, 180
LEFT, RIGHT, TOP, BOTTOM = 8, 8, 8, 8


@dataclass(frozen=True)
class Bar:
    x: float
    y: float
    width: float
    height: float
    title: str


@dataclass(frozen=True)
class Chart:
    title: str
    bars: list[Bar]
    line: str
    first_day: dt.date
    last_day: dt.date
    total: str
    summary: str

    width: int = WIDTH
    height: int = HEIGHT


def _fill(days: Sequence, attr: str) -> tuple[list[dt.date], list[int]]:
    """Lückenlos von der ersten bis zum letzten Tag mit Werten, älteste zuerst."""
    by_day = {d.day: getattr(d, attr) for d in days}
    first, last = min(by_day), max(by_day)
    span = (last - first).days + 1
    labels = [first + dt.timedelta(days=i) for i in range(span)]
    return labels, [by_day.get(day, 0) for day in labels]


def _chart(title: str, days: Sequence, attr: str, fmt: Callable[[int], str]) -> Chart:
    labels, values = _fill(days, attr)
    total = sum(values)
    running = []
    acc = 0
    for value in values:
        acc += value
        running.append(acc)
    top = max(total, 1)
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    slot = plot_w / len(values)
    bars = []
    points = []
    for i, (day, value, cumulative) in enumerate(zip(labels, values, running, strict=True)):
        height = plot_h * value / top
        bars.append(
            Bar(
                round(LEFT + i * slot + slot * 0.1, 2),
                round(TOP + plot_h - height, 2),
                round(slot * 0.8, 2),
                round(height, 2),
                f"{day:%d.%m.%Y}: {fmt(value)}",
            )
        )
        x = LEFT + (i + 0.5) * slot
        points.append(f"{x:.2f},{TOP + plot_h - plot_h * cumulative / top:.2f}")
    return Chart(
        title=title,
        bars=bars,
        line=" ".join(points),
        first_day=labels[0],
        last_day=labels[-1],
        total=fmt(total),
        summary=f"{title}: {fmt(total)} vom {labels[0]:%d.%m.%Y} bis {labels[-1]:%d.%m.%Y}",
    )


def charts(days: Sequence) -> list[Chart]:
    """Zwei Graphen: neue Submissions und angenommene Datenmenge. Säulen je Tag, Linie kumuliert."""
    if not days:
        return []
    return [
        _chart("Neue Submissions", days, "new_submissions", str),
        _chart("Angenommene Daten", days, "accepted", filesizeformat),
    ]
