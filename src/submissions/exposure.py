"""Belichtungsangaben eines Masters: aus dem Header lesen und fehlende Werte vorschlagen (ADR 0010).

Ein reines Modul wie `validation`: Es bekommt den gelesenen Header (`header.Header`) bzw. die
gespeicherten Werte eines Masters und kennt weder Speicher noch Datenbankabfragen.

Gelesen wird nur eine Whitelist von Schlüsseln (in `header`). Standort- und Personendaten
(`SITELAT`, `SITELONG`, `OBSGEO-*`, `OBSERVER`) werden nicht einmal gelesen, und der Header wird
nie als Ganzes gespeichert.

Die Buchhaltung „Feld + Herkunft“ (`<feld>_source`) liegt nur hier; außen genügen
`apply_header`, `proposal`, `change`, `sources` und `manifest_values`.
"""

import enum
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring
from django.db import models

from .header import Format, Header

TEXT_LENGTH = 100
# Sekunden: bis 4 Nachkommastellen, unter 10^10 s (passt zu den Modellfeldern).
SECONDS_PLACES = Decimal("0.0001")
SECONDS_MAX = Decimal(10) ** 10

PER_LIGHT = "exposure_per_light"
COUNT = "light_count"
TOTAL = "total_exposure"
INSTRUMENT = "instrument"
TELESCOPE = "telescope"
NUMBERS = (PER_LIGHT, COUNT, TOTAL)
TEXTS = (INSTRUMENT, TELESCOPE)
FIELDS = (*NUMBERS, *TEXTS)


class Source(models.TextChoices):
    """Herkunft eines Werts der Belichtungsangaben."""

    HEADER = "header", "Header"
    COMPUTED = "berechnet", "berechnet"
    MANUAL = "manuell", "manuell"


class Meaning(enum.Enum):
    """Was `EXPTIME` bei einem Erzeuger bedeutet."""

    TOTAL = TOTAL
    PER_LIGHT = PER_LIGHT


# Erzeuger -> Bedeutung von EXPTIME. Verglichen wird der Anfang, ohne Groß-/Kleinschreibung.
# Belegt an echten Mastern (#63): DwarfLab-App `EXPTIME = 9720` bei `STACKCNT = 648` (15 s je
# Light); Siril 1.4.5 `EXPTIME = 15`, `LIVETIME = 5715` bei `STACKCNT = 381`. PixInsight braucht
# keinen Eintrag: Der XISF-Master (WBPP 3.1.2, FastIntegration, 276 × 45 s) hat die eindeutige
# `Instrument:FrameExposureTime = 45` und `numberOfImages` im Verlauf; `EXPTIME = 45` ist dort
# ebenfalls pro Light. `PCL:TotalExposureTime` stand dort auf 276 (die Anzahl, nicht 12420 s)
# und wird deshalb nicht gelesen.
EXPTIME_MEANING = {"DWARFLAB": Meaning.TOTAL, "SIRIL": Meaning.PER_LIGHT}
# Wo der Erzeuger steht, in dieser Reihenfolge. `PROGRAM` (Siril) und `SWCREATE` vor `ORIGIN`:
# Siril übernimmt `ORIGIN` aus dem Referenzbild, ein Siril-Stack von DWARF-Lights trägt also
# `ORIGIN = DWARFLAB` (#63).
_CREATOR_KEYWORDS = ("PROGRAM", "SWCREATE", "ORIGIN")

# Whitelist: FITS-Keyword -> XISF-Property mit derselben Bedeutung (None: keine). Gelesen werden
# sie in `header` (dort steht die ganze Whitelist); hier steht, was sie bedeuten.
_FITS_TO_XISF = {
    "EXPTIME": "Instrument:ExposureTime",
    "STACKCNT": None,
    "LIVETIME": None,
    "INSTRUME": "Instrument:Camera:Name",
    "TELESCOP": "Instrument:Telescope:Name",
    "ORIGIN": None,
    "SWCREATE": None,
    "PROGRAM": None,
    # Filtername (#95): `FILT-1` und `INSFLNAM` sind Aliase von `FILTER`.
    "FILTER": "Instrument:Filter:Name",
    "FILT-1": None,
    "INSFLNAM": None,
}
_FILTER_KEYS = ("FILTER", "FILT-1", "INSFLNAM")
CREATOR_PROPERTY = "XISF:CreatorApplication"
# Nur in XISF (PixInsight): Belichtung je Einzelbild (eindeutig, anders als EXPTIME) und der
# Verlauf der Bearbeitung, aus dem die Anzahl der integrierten Bilder kommt. Beide landen in
# `_HeaderValues.keywords` unter dem Namen, der hier steht.
FRAME_TIME = "Instrument:FrameExposureTime"
HISTORY_PROPERTY = "PixInsight:ProcessingHistory"
IMAGE_COUNT = "Integration:numberOfImages"
_INTEGRATIONS = ("FastIntegration", "ImageIntegration")
XISF_PROPERTIES = {p for p in _FITS_TO_XISF.values() if p} | {
    CREATOR_PROPERTY,
    FRAME_TIME,
    HISTORY_PROPERTY,
}
FITS_KEYWORDS = set(_FITS_TO_XISF)
# Diese Schlüssel werden auf Widersprüche zwischen XISF-Property und FITS-Keyword geprüft.
_CONFLICT_KEYS = ("EXPTIME", "INSTRUME", "TELESCOP", "FILTER")
# Zu welchen Feldern ein Widerspruch gehört; ist eines davon von Hand gesetzt, ist er erledigt.
_CONFLICT_FIELDS = {
    "EXPTIME": (PER_LIGHT, TOTAL),
    "INSTRUME": (INSTRUMENT,),
    "TELESCOP": (TELESCOPE,),
    "FILTER": (),  # der Kanal wird beim Upload von Hand gewählt; der Widerspruch bleibt sichtbar
}


@dataclass(frozen=True)
class _HeaderValues:
    """Die Werte der Belichtungsangaben aus dem Header (Text), XISF-Vorrang aufgelöst."""

    keywords: dict[str, str] = field(default_factory=dict)
    creators: tuple[str, ...] = ()
    # Schlüssel -> abweichender Wert des FITS-Keywords, wenn eine XISF-Property Vorrang hatte.
    conflicts: dict[str, str] = field(default_factory=dict)


def _values(header: Header) -> _HeaderValues:
    """Die Whitelist der Belichtungsangaben aus dem gelesenen Header. Ein kaputter Header ergibt
    einfach keine Werte (die Prüfung hat ihn vorher schon beurteilt)."""
    if header.format is Format.XISF:
        if header.defect is not None:
            return _HeaderValues()
        return _xisf_values(header)
    keywords = {k: v for k, v in header.keywords.items() if k in FITS_KEYWORDS}
    creators = tuple(keywords[k] for k in _CREATOR_KEYWORDS if keywords.get(k))
    return _HeaderValues(keywords=keywords, creators=creators)


def _xisf_values(header: Header) -> _HeaderValues:
    fits_keywords = {k: v for k, v in header.keywords.items() if k in FITS_KEYWORDS}
    properties = header.properties

    # Die XISF-Property hat Vorrang vor dem eingebetteten FITS-Keyword.
    keywords = dict(fits_keywords)
    if properties.get(FRAME_TIME):
        keywords[FRAME_TIME] = properties[FRAME_TIME]
    if (count := _history_image_count(properties.get(HISTORY_PROPERTY, ""))) is not None:
        keywords[IMAGE_COUNT] = count
    conflicts = {}
    for keyword, property_id in _FITS_TO_XISF.items():
        if property_id is None or not properties.get(property_id):
            continue
        xisf_value = properties[property_id]
        fits_value = fits_keywords.get(keyword)
        if keyword in _CONFLICT_KEYS and fits_value and not _same(xisf_value, fits_value):
            conflicts[keyword] = fits_value
        keywords[keyword] = xisf_value

    creators = tuple(
        value
        for value in (
            properties.get(CREATOR_PROPERTY),
            *(fits_keywords.get(k) for k in _CREATOR_KEYWORDS),
        )
        if value
    )
    return _HeaderValues(keywords=keywords, creators=creators, conflicts=conflicts)


def _history_image_count(history: str) -> str | None:
    """`numberOfImages` aus dem Abschnitt `FastIntegration` oder `ImageIntegration` des
    PixInsight-Verlaufs. Der Verlauf ist XML; ist er kaputt oder (bei sehr langem Verlauf)
    abgeschnitten, gibt es keinen Wert. Kommt ein Abschnitt mehrfach vor, gilt der letzte: die
    zuletzt gebildete Integration. Ohne Integration (z. B. RGB aus ChannelCombination) gibt es
    keinen Wert."""
    if not history.strip():
        return None
    try:
        root = fromstring(history.encode())
    except (ParseError, DefusedXmlException, ValueError):
        return None
    found = None
    for section in root.iter():
        if section.get("class") not in _INTEGRATIONS:
            continue
        for parameter in section.iter():
            if parameter.get("id") == "numberOfImages":
                value = parameter.get("value")
                found = (value if value is not None else parameter.text or "").strip()
    return found or None


def _same(a: str, b: str) -> bool:
    try:
        return Decimal(a) == Decimal(b)
    except InvalidOperation:
        return a.strip() == b.strip()


# -- Deuten ------------------------------------------------------------------


def seconds(text: str | None) -> Decimal | None:
    """Sekunden > 0 aus einem Header- oder Formularwert, auf die Modellgenauigkeit gerundet."""
    if text is None:
        return None
    try:
        value = Decimal(str(text).strip().replace(",", "."))
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    value = value.quantize(SECONDS_PLACES, ROUND_HALF_UP) if value < SECONDS_MAX else None
    return value if value is not None and value > 0 else None


def light_count(text: str | None) -> int | None:
    """Anzahl Lights: eine ganze Zahl ≥ 1, sonst nichts."""
    if text is None:
        return None
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value != value.to_integral_value() or value < 1:
        return None
    return int(value)


# Kanal -> Schreibweisen des Filternamens (normalisiert). Die Zuordnung samt Kurzformen (`h`, `o`,
# `s`, `l`) hat das Astro-Team bestätigt (#95). Dualband- und Lichtverschmutzungsfilter
# (`HO`, `VIS`, `L-eNhance`, ...) und `IR-cut` stehen bewusst nicht darin: Sie ergeben keinen
# Vorschlag, und `IR-cut` ist das Gegenteil von `IR`.
FILTER_SPELLINGS = {
    "Ha": ("ha", "halpha", "hα", "h"),
    "OIII": ("oiii", "o3", "o"),
    "SII": ("sii", "s2", "s"),
    "L": ("l", "lum", "luminance"),
    "R": ("r", "red"),
    "G": ("g", "green"),
    "B": ("b", "blue"),
    "IR": ("ir", "irpass"),
}
_CHANNEL_BY_SPELLING = {
    spelling: channel for channel, spellings in FILTER_SPELLINGS.items() for spelling in spellings
}
_BANDWIDTH = re.compile(r"\d+(?:[.,]\d+)?\s*nm")
_IGNORED = re.compile(r"[\s\-_.\[\]()]")


def channel_for_filter(text: str | None) -> str | None:
    """Der Kanal zu einem Filternamen aus dem Header, nur bei eindeutigem Treffer.

    Verglichen wird ohne Groß-/Kleinschreibung, ohne Leerzeichen, `-`, `_`, `.`, Klammern und
    ohne Bandbreite (`7nm`). Unbekanntes und Mehrbandfilter ergeben `None`."""
    normalized = _IGNORED.sub("", _BANDWIDTH.sub("", (text or "").casefold()))
    return _CHANNEL_BY_SPELLING.get(normalized)


def meaning_of_exptime(creators) -> tuple[str, Meaning | None]:
    """Erzeuger und die Bedeutung von EXPTIME bei ihm. Gespeichert wird der erste Erzeuger
    (Reihenfolge wie `_CREATOR_KEYWORDS`), der in der Tabelle steht, sonst der erste überhaupt."""
    for creator in creators:
        for prefix, meaning in EXPTIME_MEANING.items():
            if creator.casefold().startswith(prefix.casefold()):
                return creator, meaning
    return (creators[0] if creators else ""), None


@dataclass(frozen=True)
class FromHeader:
    """Was aus dem Header übernommen wird: direkte Werte mit Herkunft `header`, dazu der
    Erzeuger, ein ungedeutetes EXPTIME (Erzeuger unbekannt) und Widersprüche."""

    values: dict[str, object]
    creator: str
    unknown_exptime: Decimal | None
    conflicts: dict[str, str]
    # Kanal laut Filtername (`channel_for_filter`), sonst None.
    channel: str | None = None


def _interpret(header: _HeaderValues) -> FromHeader:
    """Deutet die gelesenen Werte. Hier wird nichts gerechnet; das schlägt `proposal` vor."""
    keywords = header.keywords
    values: dict[str, object] = {}
    creator, meaning = meaning_of_exptime(header.creators)

    if (total := seconds(keywords.get("LIVETIME"))) is not None:
        values[TOTAL] = total
    if (count := light_count(keywords.get("STACKCNT"))) is not None:
        values[COUNT] = count
    if (count := light_count(keywords.get(IMAGE_COUNT))) is not None:
        values.setdefault(COUNT, count)
    frame = seconds(keywords.get(FRAME_TIME))
    if frame is not None:
        values[PER_LIGHT] = frame  # eindeutig: gilt vor jeder Deutung von EXPTIME
    exptime = seconds(keywords.get("EXPTIME"))
    unknown_exptime = None
    if exptime is not None:
        if frame is not None and meaning is None:
            pass  # die Zeit je Einzelbild steht fest, nach EXPTIME muss niemand mehr gefragt werden
        elif meaning is None:
            unknown_exptime = exptime
        else:
            # LIVETIME hat Vorrang: EXPTIME füllt nur, was noch leer ist.
            values.setdefault(meaning.value, exptime)
    for keyword, name in (("INSTRUME", INSTRUMENT), ("TELESCOP", TELESCOPE)):
        if text := (keywords.get(keyword) or "").strip():
            values[name] = text[:TEXT_LENGTH]
    return FromHeader(
        values=values,
        creator=creator[:TEXT_LENGTH],
        unknown_exptime=unknown_exptime,
        conflicts={k: v[:TEXT_LENGTH] for k, v in header.conflicts.items()},
        channel=_channel_from(keywords),
    )


def _channel_from(keywords: dict[str, str]) -> str | None:
    """Der Kanal zum ersten Filterschlüssel, der gesetzt ist; None ohne eindeutigen Treffer."""
    name = next((keywords[k] for k in _FILTER_KEYS if keywords.get(k, "").strip()), None)
    return channel_for_filter(name)


# -- Feld und Herkunft im Master ------------------------------------------------
# Jedes Feld `<name>` hat eine Herkunft in `<name>_source`. Nur diese drei Funktionen setzen die
# Namen zusammen.


def _source_field(name: str) -> str:
    return f"{name}_source"


def _source(master, name: str) -> str:
    return getattr(master, _source_field(name))


def _store(master, name: str, value, source: str) -> list[str]:
    """Schreibt Wert und Herkunft (ohne zu speichern); gibt die geänderten Modellfelder zurück.
    `None` wird in den Textspalten als `""` gespeichert."""
    setattr(master, name, (value or "") if name in TEXTS else value)
    setattr(master, _source_field(name), source)
    return [name, _source_field(name)]


def _any_manual(master, names) -> bool:
    return any(_source(master, name) == Source.MANUAL for name in names)


def apply_header(master, header: Header, *, keep_manual: bool = False) -> list[str]:
    """Übernimmt die Belichtungsangaben aus dem gelesenen Header in den Master (ohne zu
    speichern) und gibt die geänderten Modellfelder zurück. Mit `keep_manual` bleiben Werte von
    Hand unangetastet."""
    found = _interpret(_values(header))
    changed = []
    for name, value in found.values.items():
        if keep_manual and _source(master, name) == Source.MANUAL:
            continue
        changed += _store(master, name, value, Source.HEADER)
    master.creator = found.creator
    # Hat jemand eine der Zeiten von Hand gesetzt, ist die Frage nach EXPTIME beantwortet.
    if not (keep_manual and _any_manual(master, (PER_LIGHT, TOTAL))):
        master.header_exptime = found.unknown_exptime
    master.header_conflicts = found.conflicts
    # Drei Ebenen (RGB) legen den Kanal fest; nur bei einer Ebene schlägt der Filter einen vor.
    master.header_channel = (None if master.channel == "RGB" else found.channel) or ""
    return [*changed, "creator", "header_exptime", "header_conflicts", "header_channel"]


# -- Vorschläge und Hinweise ---------------------------------------------------

_SMOOTH = Decimal("0.01")
MIXED = "Gemischte Belichtungszeiten? Bitte von Hand eintragen."
NO_WHOLE_COUNT = "Daraus ergibt sich keine ganze Anzahl Lights. Bitte von Hand eintragen."

LABELS = {
    PER_LIGHT: "Belichtung pro Light",
    COUNT: "Anzahl Lights",
    TOTAL: "Gesamtbelichtung",
    INSTRUMENT: "Instrument",
    TELESCOPE: "Teleskop",
}


def _read(master, name: str):
    """Wert eines Felds; „kein Wert“ ist immer `None` (die Textspalten speichern dafür `""`)."""
    value = getattr(master, name)
    return (value or None) if name in TEXTS else value


def show(value) -> str:
    """Zahl für die Anzeige: ohne überflüssige Nullen, mit Dezimalkomma."""
    if value is None:
        return ""
    if isinstance(value, int):
        return str(value)
    text = f"{Decimal(value).normalize():f}"
    return text.replace(".", ",")


@dataclass(frozen=True)
class Suggestion:
    """Ein berechneter Wert, den erst ein Klick mit der Herkunft `berechnet` speichert."""

    field: str
    value: Decimal | int
    explanation: str


@dataclass(frozen=True)
class Row:
    name: str
    label: str
    value: object
    source: str

    @property
    def display(self) -> str:
        text = show(self.value) if self.name in NUMBERS else (self.value or "")
        return f"{text} s" if text and self.name in (PER_LIGHT, TOTAL) else text

    @property
    def input(self) -> str:
        return show(self.value) if self.name in NUMBERS else (self.value or "")

    @property
    def source_label(self) -> str:
        return Source(self.source).label if self.source else ""


@dataclass(frozen=True)
class Proposal:
    rows: tuple[Row, ...]
    suggestion: Suggestion | None = None
    hints: tuple[str, ...] = ()
    # Wert von EXPTIME, wenn die Teilnehmenden seine Bedeutung wählen sollen.
    exptime_question: Decimal | None = None
    conflicts: tuple[tuple[str, str], ...] = ()
    # Kanal laut Header, wenn er vom gewählten abweicht (`Master.Channel`-Wert).
    channel_suggestion: str | None = None

    @property
    def exptime_question_display(self) -> str:
        return show(self.exptime_question)


def _smooth_per_light(quotient: Decimal) -> Decimal | None:
    """Eine glatte Belichtung pro Light: ab 1 s ganze Sekunden, darunter Zehntelsekunden."""
    step = Decimal(1) if quotient >= 1 else Decimal("0.1")
    target = quotient.quantize(step, ROUND_HALF_UP)
    if target <= 0 or abs(quotient - target) >= _SMOOTH:
        return None
    return target


def _compute(per_light, count, total) -> tuple[Suggestion | None, str | None]:
    """Aus genau zwei der drei Zahlen die dritte; sonst nichts. Gibt (Vorschlag, Hinweis)."""
    if total is not None and count is not None and per_light is None:
        value = _smooth_per_light(total / count)
        if value is None:
            return None, MIXED
        return Suggestion(
            PER_LIGHT, value, f"{show(value)} s, berechnet aus {show(total)} s / {count}."
        ), None
    if per_light is not None and count is not None and total is None:
        value = (per_light * count).quantize(SECONDS_PLACES)
        return Suggestion(
            TOTAL, value, f"{show(value)} s, berechnet aus {show(per_light)} s × {count}."
        ), None
    if per_light is not None and total is not None and count is None:
        quotient = total / per_light
        value = quotient.quantize(Decimal(1), ROUND_HALF_UP)
        if value < 1 or abs(quotient - value) >= _SMOOTH:
            return None, NO_WHOLE_COUNT
        return Suggestion(
            COUNT, int(value), f"{value}, berechnet aus {show(total)} s / {show(per_light)} s."
        ), None
    if None not in (per_light, count, total) and abs(total / count - per_light) >= _SMOOTH:
        return None, (
            f"Die Zahlen passen nicht zusammen: {show(per_light)} s × {count} ergibt nicht "
            f"{show(total)} s."
        )
    return None, None


def _channel_suggestion(master) -> str | None:
    header = master.header_channel or None
    return header if header != master.channel else None


def proposal(master) -> Proposal:
    """Was die Submission-Seite zu den Belichtungsangaben zeigt: Werte mit Herkunft, ein Vorschlag
    für einen fehlenden Wert, Hinweise und gegebenenfalls die Frage nach EXPTIME."""
    rows = tuple(
        Row(name, LABELS[name], _read(master, name), _source(master, name)) for name in FIELDS
    )
    suggestion, hint = _compute(
        master.exposure_per_light, master.light_count, master.total_exposure
    )
    question = master.header_exptime
    if question is not None and question in (master.exposure_per_light, master.total_exposure):
        question = None  # schon gedeutet
    return Proposal(
        rows=rows,
        suggestion=suggestion,
        hints=(hint,) if hint else (),
        exptime_question=question,
        channel_suggestion=_channel_suggestion(master),
        conflicts=tuple(
            (keyword, value)
            for keyword, value in sorted((master.header_conflicts or {}).items())
            if not _any_manual(master, _CONFLICT_FIELDS.get(keyword, ()))
        ),
    )


# -- Ändern durch Teilnehmende oder Betreiber ---------------------------------


class InvalidInput(ValueError):
    """Eine Eingabe zu den Belichtungsangaben ist ungültig."""


def parse(name: str, raw) -> object:
    """Formularwert -> Modellwert; leer heißt „kein Wert“."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if name == COUNT:
        if isinstance(raw, bool) or (value := light_count(str(raw))) is None:
            raise InvalidInput(f"{LABELS[name]}: bitte eine ganze Zahl ab 1.")
        return value
    if name in (PER_LIGHT, TOTAL):
        if isinstance(raw, bool) or (value := seconds(str(raw))) is None:
            raise InvalidInput(f"{LABELS[name]}: bitte eine Zahl in Sekunden über 0.")
        return value
    if name in (INSTRUMENT, TELESCOPE):
        text = str(raw).strip()
        if len(text) > TEXT_LENGTH:
            raise InvalidInput(f"{LABELS[name]}: höchstens {TEXT_LENGTH} Zeichen.")
        return text
    raise InvalidInput("Unbekanntes Feld.")


def change(master, data: dict) -> list[str]:
    """Eine Änderung der Belichtungsangaben (ohne zu speichern): einen Vorschlag übernehmen
    (`accept`), die Bedeutung von EXPTIME festlegen (`exptime_meaning`) oder Werte von Hand
    ändern (Feldnamen, dazu `channel`). Gibt die geänderten Modellfelder zurück; ungültige
    Eingaben werfen `InvalidInput`."""
    if "accept" in data:
        return _accept(master, data["accept"])
    if "exptime_meaning" in data:
        return _choose_exptime_meaning(master, data["exptime_meaning"])
    return _set_by_hand(master, data)


def _set_by_hand(master, changes: dict) -> list[str]:
    """Übernimmt Werte von Hand (ohne zu speichern). Nur geänderte Werte werden `manuell`;
    ein geleerter Wert verliert seine Herkunft. Gibt die geänderten Modellfelder zurück."""
    parsed = {name: parse(name, raw) for name, raw in changes.items() if name in FIELDS}
    changed = []
    for name, value in parsed.items():
        if value == _read(master, name):
            continue
        changed += _store(master, name, value, Source.MANUAL if value is not None else "")
    return changed + _set_channel(master, changes.get("channel"))


def _set_channel(master, raw) -> list[str]:
    """Kanal von Hand ändern (Herkunft `manuell`). Drei Ebenen (RGB) legen den Kanal fest:
    Zwischen RGB und den Einzelkanälen wechselt niemand, die Prüfung hat sie so zugelassen."""
    if raw is None or raw == master.channel:
        return []
    allowed = {c for c in type(master).Channel.values if c != "RGB"}
    if master.channel == "RGB" or raw not in allowed:
        raise InvalidInput("Kanal: bitte einen der Einzelkanäle wählen.")
    master.channel = raw
    master.channel_source = Source.MANUAL
    return ["channel", "channel_source"]


def _accept(master, name: str) -> list[str]:
    """Speichert den aktuellen Vorschlag mit der Herkunft `berechnet` (ohne zu speichern).
    `channel` übernimmt stattdessen den Kanal aus dem Header (Herkunft `header`)."""
    if name == "channel":
        if not (channel := _channel_suggestion(master)):
            raise InvalidInput("Dazu gibt es keinen Vorschlag mehr. Bitte lade die Seite neu.")
        master.channel = channel
        master.channel_source = Source.HEADER
        return ["channel", "channel_source"]
    suggestion = proposal(master).suggestion
    if suggestion is None or suggestion.field != name:
        raise InvalidInput("Dazu gibt es keinen Vorschlag mehr. Bitte lade die Seite neu.")
    return _store(master, name, suggestion.value, Source.COMPUTED)


def _choose_exptime_meaning(master, name: str) -> list[str]:
    """Teilnehmende legen fest, ob EXPTIME die Gesamtzeit oder die Zeit pro Light ist. Der Wert
    stammt aus dem Header; den anderen schlägt `proposal` danach vor."""
    if name not in (TOTAL, PER_LIGHT):
        raise InvalidInput("Bitte wähle Gesamtzeit oder pro Light.")
    if proposal(master).exptime_question is None:
        raise InvalidInput("EXPTIME ist schon gedeutet. Bitte lade die Seite neu.")
    changed = []
    if getattr(master, name) is None:
        changed = _store(master, name, master.header_exptime, Source.HEADER)
    master.header_exptime = None
    return [*changed, "header_exptime"]


def manifest_values(master) -> dict:
    """Belichtungsangaben eines Masters für Manifest und Export (#155), die aus der Datenbank
    lesen. In der Begleitdatei stehen sie bewusst nicht (ADR 0010)."""
    entry: dict[str, object] = {}
    for name in FIELDS:
        value = _read(master, name)
        if isinstance(value, Decimal):
            value = f"{value.normalize():f}"
        entry[name] = {"value": value, "source": _source(master, name)}
    entry["creator"] = master.creator
    entry["channel_source"] = master.channel_source
    return entry


def sources(master) -> list[tuple[str, str]]:
    """(Bezeichnung, Herkunft) je Feld samt Kanal, für die Anzeige; ohne Herkunft „–“."""
    names = {"channel": "Kanal", **LABELS}
    return [
        (label, Source(_source(master, name)).label if _source(master, name) else "–")
        for name, label in names.items()
    ]
