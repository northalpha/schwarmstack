"""Prüfung eines Masters über seinen Header (ADR 0003).

Ein reines Modul: Es bekommt den gelesenen Header (`header.Header`), die Größe der Datei und den
Kanal und liefert ein Ergebnis. Es kennt weder Speicher noch Datenbank und parst nicht selbst.
"""

import enum
from dataclasses import dataclass
from math import prod

from .header import DAMAGED_REASON, Format, Header, Problem


class Category(enum.StrEnum):
    """Feste Kategorie einer Ablehnung, nach der die Statistik zählt. Der Grund bleibt Text."""

    FORMAT = "format"
    SAMPLE_FORMAT = "float32"  # Wert aus der Zeit, als nur 32-Bit-Gleitkomma galt (#210)
    PLANES = "planes"
    DAMAGED = "damaged"
    SIZE = "size"
    DUPLICATE = "duplicate"

    @property
    def label(self) -> str:
        return _LABELS[self]


_LABELS = {
    Category.FORMAT: "falsches Format",
    Category.SAMPLE_FORMAT: "falsches Zahlenformat",
    Category.PLANES: "falsche Ebenen für den Kanal",
    Category.DAMAGED: "beschädigt oder unvollständig",
    Category.SIZE: "Größe weicht ab",
    Category.DUPLICATE: "Dublette in derselben Submission",
}


@dataclass(frozen=True)
class Result:
    ok: bool
    reason: str = ""
    category: Category | None = None


ACCEPTED = Result(True)


def rejected(category: Category, reason: str) -> Result:
    return Result(False, reason, category)


class _Rejected(Exception):
    def __init__(self, category: Category, reason: str):
        super().__init__(reason)
        self.category = category


_DEFECT_CATEGORY = {Problem.FORMAT: Category.FORMAT, Problem.DAMAGED: Category.DAMAGED}


def check(header: Header, *, channel: str, channel_label: str, size: int) -> Result:
    """Prüft Format, Zahlenformat (32-Bit-Gleitkomma oder 16-Bit-Ganzzahl) und Form passend zum
    Kanal."""
    try:
        if size == 0:
            raise _Rejected(Category.DAMAGED, "Die Datei ist leer.")
        if header.defect is not None:
            raise _Rejected(_DEFECT_CATEGORY[header.defect.problem], header.defect.reason)
        if header.format is Format.XISF:
            planes, needed = _xisf(header)
        else:
            planes, needed = _fits(header)
        _planes_fit_channel(planes, channel, channel_label)
        if size < needed:
            raise _Rejected(Category.DAMAGED, "Die Datei ist kürzer, als ihr Header angibt.")
    except _Rejected as exc:
        return rejected(exc.category, str(exc))
    return ACCEPTED


def _planes_fit_channel(planes: int, channel: str, label: str) -> None:
    if channel == "RGB" and planes != 3:
        if planes == 1:
            raise _Rejected(Category.PLANES, "Kanal RGB, aber die Datei hat nur eine Ebene.")
        raise _Rejected(Category.PLANES, f"Kanal RGB braucht drei Ebenen, die Datei hat {planes}.")
    if channel != "RGB" and planes != 1:
        raise _Rejected(
            Category.PLANES, f"Kanal {label} braucht eine Ebene, die Datei hat {planes}."
        )


# Angenommen werden 32-Bit-Gleitkomma und 16-Bit-Ganzzahl, etwa native Master aus der
# DwarfLab-App (#210).
_SAMPLE_FORMAT_REASON = "Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl"


# -- FITS -------------------------------------------------------------------

_BYTES_PER_SAMPLE = {-32: 4, 16: 2}  # BITPIX -> Bytes je Wert


def _fits(header: Header) -> tuple[int, int]:
    """Gibt (Ebenen, Mindestgröße der Datei) zurück."""
    cards = header.keywords
    if cards.get("SIMPLE") != "T":
        raise _Rejected(Category.FORMAT, "Keine standardkonforme FITS-Datei (SIMPLE ist nicht T).")

    bitpix = _int(cards.get("BITPIX"))
    if bitpix not in _BYTES_PER_SAMPLE:
        raise _Rejected(
            Category.SAMPLE_FORMAT,
            f"{_SAMPLE_FORMAT_REASON} (BITPIX = {cards.get('BITPIX', 'fehlt')}).",
        )
    naxis = _int(cards.get("NAXIS"))
    if naxis not in (2, 3):
        raise _Rejected(
            Category.PLANES, f"Unerwartete Form: NAXIS = {cards.get('NAXIS', 'fehlt')}."
        )
    axes = [_int(cards.get(f"NAXIS{i}")) for i in range(1, naxis + 1)]
    if any(n is None or n <= 0 for n in axes):
        raise _Rejected(Category.DAMAGED, DAMAGED_REASON)

    planes = axes[2] if naxis == 3 else 1
    return planes, header.length + prod(axes) * _BYTES_PER_SAMPLE[bitpix]


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


# -- XISF -------------------------------------------------------------------


def _xisf(header: Header) -> tuple[int, int]:
    image = header.image
    if image is None:
        raise _Rejected(Category.DAMAGED, DAMAGED_REASON)
    sample = image.get("sampleFormat", "fehlt")
    if sample not in ("Float32", "UInt16"):
        raise _Rejected(Category.SAMPLE_FORMAT, f"{_SAMPLE_FORMAT_REASON} (sampleFormat {sample}).")
    try:
        geometry = [int(n) for n in image.get("geometry", "").split(":")]
    except ValueError as exc:
        raise _Rejected(Category.DAMAGED, DAMAGED_REASON) from exc
    if len(geometry) < 3 or any(n <= 0 for n in geometry):
        raise _Rejected(Category.DAMAGED, DAMAGED_REASON)

    needed = 0
    location = image.get("location", "").split(":")
    if location[0] == "attachment":
        try:
            position, data_length = int(location[1]), int(location[2])
        except (IndexError, ValueError) as exc:
            raise _Rejected(Category.DAMAGED, DAMAGED_REASON) from exc
        needed = position + data_length
    return geometry[-1], needed
