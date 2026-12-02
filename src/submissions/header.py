"""Header eines Masters lesen: einmal per Range Request holen, einmal parsen (#199).

Ein reines Modul: Es bekommt eine Lesefunktion bzw. die ersten Bytes der Datei und ihre Endung
und liefert einen `Header`. Darauf bauen die Prüfung (`validation`) und die
Belichtungsangaben (`exposure`); keiner der beiden parst selbst FITS-Karten oder XISF-XML.

Gelesen wird nur eine Whitelist (ADR 0010): die Schlüssel, die die Prüfung für die Form der Daten
braucht, und die der Belichtungsangaben. Standort- und Personendaten (`SITELAT`, `SITELONG`,
`OBSGEO-*`, `OBSERVER`) landen nie im `Header`.
"""

import enum
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

# So viele Bytes werden zuerst gelesen (Range Request auf den Header).
HEAD_BYTES = 1024 * 1024
# Ein XISF-Header, der länger ist, wird gezielt nachgeladen, aber nur bis zu dieser Größe.
MAX_XISF_HEADER = 64 * 1024 * 1024

DAMAGED_REASON = "Der Header ist unvollständig oder beschädigt."

# -- Whitelist (ADR 0010) -------------------------------------------------------

# Form der Daten, für die Prüfung (NAXIS3 ist die Zahl der Ebenen).
_STRUCTURE = ("SIMPLE", "BITPIX", "NAXIS", "NAXIS1", "NAXIS2", "NAXIS3")
# Belichtungsangaben und Filtername; die Deutung steht in `exposure`.
_EXPOSURE = (
    "EXPTIME",
    "STACKCNT",
    "LIVETIME",
    "INSTRUME",
    "TELESCOP",
    "ORIGIN",
    "SWCREATE",
    "PROGRAM",
    "FILTER",
    "FILT-1",
    "INSFLNAM",
)
KEYWORDS = frozenset((*_STRUCTURE, *_EXPOSURE))
# XISF-Properties der Belichtungsangaben.
PROPERTIES = frozenset(
    {
        "Instrument:ExposureTime",
        "Instrument:Camera:Name",
        "Instrument:Telescope:Name",
        "Instrument:Filter:Name",
        "Instrument:FrameExposureTime",
        "XISF:CreatorApplication",
        "PixInsight:ProcessingHistory",
    }
)
# Attribute des XISF-Elements `Image`, für die Prüfung.
IMAGE_ATTRIBUTES = ("sampleFormat", "geometry", "location")

_FITS_BLOCK = 2880
_CARD = 80
_XISF_SIGNATURE = b"XISF0100"


class Format(enum.StrEnum):
    FITS = "fits"
    XISF = "xisf"


class Problem(enum.Enum):
    """Warum ein Header nicht lesbar ist: falsches Format oder beschädigt."""

    FORMAT = "format"
    DAMAGED = "damaged"


@dataclass(frozen=True)
class Defect:
    problem: Problem
    reason: str


@dataclass(frozen=True)
class Header:
    """Die Werte der Whitelist, wie sie im Header stehen (Text), ohne Deutung.

    `keywords`: FITS-Karten, in XISF die eingebetteten `FITSKeyword` (Name in Großbuchstaben), je
    Schlüssel der erste Wert, Text ohne Anführungszeichen. `properties`: XISF-Properties.
    `image`: Attribute des ersten XISF-Elements `Image`, None ohne ein solches (und bei FITS).
    `length`: bei FITS die Bytes des Headers bis zum Ende des Blocks mit END.
    `defect`: gesetzt, wenn der Header nicht lesbar ist; die Werte sind dann so weit gefüllt, wie
    das Lesen kam.
    """

    format: Format
    keywords: Mapping[str, str] = field(default_factory=dict)
    properties: Mapping[str, str] = field(default_factory=dict)
    image: Mapping[str, str] | None = None
    length: int = 0
    defect: Defect | None = None


def read_head(read: Callable[[int], bytes], suffix: str) -> bytes:
    """Liest den Anfang der Datei. `read(n)` liefert die ersten n Bytes.

    Meist genügen HEAD_BYTES. Ein XISF-Header kann größer sein (eingebettete Vorschau, Verlauf):
    Seine Länge steht in den ersten Bytes, dann wird genau so viel gelesen (höchstens
    MAX_XISF_HEADER, größere gelten weiter als beschädigt)."""
    head = read(HEAD_BYTES)
    if suffix == ".xisf" and len(head) == HEAD_BYTES and head.startswith(_XISF_SIGNATURE):
        (length,) = struct.unpack("<I", head[8:12])
        if HEAD_BYTES < 16 + length <= MAX_XISF_HEADER:
            head = read(16 + length)
    return head


def read(read: Callable[[int], bytes], suffix: str) -> Header:
    """Holt den Anfang der Datei (`read_head`) und parst ihn (`parse`)."""
    return parse(read_head(read, suffix), suffix)


def parse(head: bytes, suffix: str) -> Header:
    """Parst den Anfang der Datei einmal. Wirft nie; ein unlesbarer Header trägt `defect`."""
    fmt = Format.XISF if suffix == ".xisf" else Format.FITS
    if not head:
        return Header(fmt, defect=Defect(Problem.DAMAGED, "Die Datei ist leer."))
    if fmt is Format.XISF:
        return _xisf(head)
    return _fits(head)


# -- FITS -------------------------------------------------------------------


def _fits(head: bytes) -> Header:
    keywords: dict[str, str] = {}
    end = None
    for index in range(len(head) // _CARD):
        card = head[index * _CARD : (index + 1) * _CARD].decode("ascii", "replace")
        keyword = card[:8].strip()
        if keyword == "END":
            end = index
            break
        if keyword in KEYWORDS and keyword not in keywords and card[8:10] == "= ":
            keywords[keyword] = _card_value(card[10:])

    defect = None
    if not head[:_CARD].decode("ascii", "replace").startswith("SIMPLE  ="):
        defect = Defect(Problem.FORMAT, "Keine FITS-Datei: Der Header beginnt nicht mit SIMPLE.")
    elif end is None:
        defect = Defect(Problem.DAMAGED, DAMAGED_REASON)
    length = -(-((end + 1) * _CARD) // _FITS_BLOCK) * _FITS_BLOCK if end is not None else 0
    return Header(Format.FITS, keywords=keywords, length=length, defect=defect)


def _card_value(rest: str) -> str:
    """Wert einer FITS-Karte ohne Kommentar; Text ohne Anführungszeichen."""
    rest = rest.strip()
    if not rest.startswith("'"):
        return rest.split("/", 1)[0].strip()
    value, i = [], 1
    while i < len(rest):
        if rest[i] == "'":
            if rest[i + 1 : i + 2] == "'":
                value.append("'")
                i += 2
                continue
            break
        value.append(rest[i])
        i += 1
    return "".join(value).strip()


# -- XISF -------------------------------------------------------------------


def _xisf(head: bytes) -> Header:
    if not head.startswith(_XISF_SIGNATURE):
        return Header(
            Format.XISF,
            defect=Defect(Problem.FORMAT, "Keine XISF-Datei: Die Signatur XISF0100 fehlt."),
        )
    damaged = Header(Format.XISF, defect=Defect(Problem.DAMAGED, DAMAGED_REASON))
    if len(head) < 16:
        return damaged
    (length,) = struct.unpack("<I", head[8:12])
    xml = head[16 : 16 + length]
    if len(xml) < length:
        return damaged
    try:
        root = fromstring(xml)
    except (ParseError, DefusedXmlException, ValueError):
        return damaged

    keywords: dict[str, str] = {}
    properties: dict[str, str] = {}
    image = None
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "Image" and image is None:
            image = {a: element.get(a) for a in IMAGE_ATTRIBUTES if element.get(a) is not None}
        elif tag == "FITSKeyword":
            name = (element.get("name") or "").strip().upper()
            if name in KEYWORDS and name not in keywords:
                keywords[name] = _card_value(element.get("value") or "")
        elif tag == "Property":
            id_ = element.get("id") or ""
            if id_ in PROPERTIES and id_ not in properties:
                value = element.get("value")
                properties[id_] = (value if value is not None else element.text or "").strip()
    return Header(Format.XISF, keywords=keywords, properties=properties, image=image)
