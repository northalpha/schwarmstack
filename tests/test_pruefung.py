"""Prüfung der Master nach dem Upload (Ticket #13)."""

import hashlib

import pytest
from files import fits, xisf
from uploads_helper import (
    PART_SIZE,
    complete,
    create,
    finish,
    send_parts,
    sign,
    start,
    start_with_head,
    upload,
)

from submissions import header, statistics
from submissions.models import Master

pytestmark = pytest.mark.django_db


@pytest.fixture
def storage_dir(settings, tmp_path):
    settings.STORAGE_LOCAL_DIR = tmp_path / "speicher"
    return settings.STORAGE_LOCAL_DIR


def objects(storage_dir):
    root = storage_dir / "objects"
    return sorted(p.name for p in root.rglob("*") if p.is_file()) if root.exists() else []


# Kategorien der Ablehnung, wie sie die Statistik zählt (Ticket #29)
FORMAT = "falsches Format"
ZAHLENFORMAT = "falsches Zahlenformat"
WEDER = "Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl"
PLANES = "falsche Ebenen für den Kanal"
DAMAGED = "beschädigt oder unvollständig"

GUELTIG = [
    ("FITS mono", "L", "m.fits", fits()),
    ("FITS mono NAXIS3=1", "Ha", "m.fit", fits(planes=1)),
    ("FITS RGB", "RGB", "m.fts", fits(planes=3)),
    ("XISF mono", "OIII", "m.xisf", xisf()),
    ("XISF RGB", "RGB", "m.xisf", xisf(channels=3)),
    ("FITS 16 Bit Ganzzahl (z. B. DwarfLab)", "L", "m.fits", fits(bitpix=16)),
    ("FITS RGB 16 Bit Ganzzahl", "RGB", "m.fits", fits(planes=3, bitpix=16)),
    ("XISF UInt16", "L", "m.xisf", xisf(sample="UInt16")),
    ("XISF RGB UInt16", "RGB", "m.xisf", xisf(channels=3, sample="UInt16")),
]


@pytest.mark.parametrize(
    ("name", "channel", "filename", "data"), GUELTIG, ids=[g[0] for g in GUELTIG]
)
def test_gueltige_master_werden_angenommen(
    client, reference, storage_dir, name, channel, filename, data
):
    response = upload(client, reference, data, channel=channel, filename=filename)
    assert response.json()["state"] == "accepted", response.json()
    assert Master.objects.get().state == Master.State.ACCEPTED
    assert len(objects(storage_dir)) == 2  # Master und Begleitdatei


ABGELEHNT = [
    (
        "FITS 8 Bit",
        "L",
        "m.fits",
        fits(bitpix=8),
        WEDER,
        ZAHLENFORMAT,
    ),
    (
        "FITS 64 Bit",
        "L",
        "m.fits",
        fits(bitpix=-64),
        WEDER,
        ZAHLENFORMAT,
    ),
    (
        "FITS 32 Bit Ganzzahl",
        "L",
        "m.fits",
        fits(bitpix=32),
        WEDER,
        ZAHLENFORMAT,
    ),
    ("FITS RGB mit einer Ebene", "RGB", "m.fits", fits(), "Kanal RGB", PLANES),
    ("FITS RGB mit NAXIS3=1", "RGB", "m.fits", fits(planes=1), "Kanal RGB", PLANES),
    ("FITS mono mit drei Ebenen", "L", "m.fits", fits(planes=3), "eine Ebene", PLANES),
    ("FITS SIMPLE = F", "L", "m.fits", fits(simple="F"), "FITS", FORMAT),
    ("FITS ohne END", "L", "m.fits", fits(end=False), "Header", DAMAGED),
    ("FITS zu kurz", "L", "m.fits", fits(width=40, height=40, truncate=3000), "kürzer", DAMAGED),
    ("FITS mit XISF-Endung", "L", "m.xisf", fits(), "XISF", FORMAT),
    (
        "XISF UInt32",
        "L",
        "m.xisf",
        xisf(sample="UInt32"),
        WEDER,
        ZAHLENFORMAT,
    ),
    (
        "XISF Float64",
        "L",
        "m.xisf",
        xisf(sample="Float64"),
        WEDER,
        ZAHLENFORMAT,
    ),
    ("XISF RGB mit einer Ebene", "RGB", "m.xisf", xisf(), "Kanal RGB", PLANES),
    ("XISF mono mit drei Ebenen", "B", "m.xisf", xisf(channels=3), "eine Ebene", PLANES),
    ("XISF zu kurz", "L", "m.xisf", xisf(width=40, height=40, truncate=100), "kürzer", DAMAGED),
    ("XISF falsche Signatur", "L", "m.xisf", xisf(signature=b"XISF0200"), "XISF", FORMAT),
    ("XISF mit FITS-Endung", "L", "m.fits", xisf(), "FITS", FORMAT),
    ("XISF ohne Image", "L", "m.xisf", xisf(xml="<xisf/>"), "Header", DAMAGED),
    ("XISF kaputtes XML", "L", "m.xisf", xisf(xml="<xisf><Image"), "Header", DAMAGED),
    (
        "XISF mit Entitäten",
        "L",
        "m.xisf",
        xisf(xml='<!DOCTYPE x [<!ENTITY a "aaaa">]><xisf>&a;</xisf>'),
        "Header",
        DAMAGED,
    ),
    ("Zufallsdaten", "L", "m.fits", bytes(range(256)) * 20, "FITS", FORMAT),
]


@pytest.mark.parametrize(
    ("name", "channel", "filename", "data", "reason", "category"),
    ABGELEHNT,
    ids=[a[0] for a in ABGELEHNT],
)
def test_ungueltige_master_werden_abgelehnt_und_geloescht(
    client, reference, storage_dir, name, channel, filename, data, reason, category
):
    """Der Browser schickt beim Start einen gültigen Anfang, lädt aber `data` hoch: `finish`
    prüft weiter selbst und ist maßgeblich (#204)."""
    response = upload(client, reference, data, channel=channel, filename=filename, lying=True)
    body = response.json()
    assert response.status_code == 200
    assert body["state"] == "rejected"
    assert reason in body["reason"], body["reason"]

    master = Master.objects.get()
    assert master.state == Master.State.REJECTED
    assert reason in master.rejection_reason
    assert master.get_rejection_category_display() == category
    assert objects(storage_dir) == []  # gelöscht, keine Begleitdatei


@pytest.mark.parametrize(
    ("name", "channel", "filename", "data", "reason", "category"),
    ABGELEHNT,
    ids=[a[0] for a in ABGELEHNT],
)
def test_ungueltige_master_werden_schon_beim_start_abgelehnt(
    client, reference, storage_dir, name, channel, filename, data, reason, category
):
    """Dieselben Regeln vorab, mit dem Anfang der Datei (#204): kein Master, nichts gespeichert,
    in der Statistik als Vorab-Ablehnung ihrer Kategorie gezählt."""
    response = start_with_head(client, reference, data, channel=channel, filename=filename)

    assert response.status_code == 400
    assert reason in response.json()["error"], response.json()
    assert not Master.objects.exists()
    assert objects(storage_dir) == []
    early = {r.label: r.early for r in statistics.compute().rejections}
    assert early[category] == 1
    assert sum(early.values()) == 1


def test_groesse_weicht_von_der_angemeldeten_ab(client, reference, storage_dir):
    data = fits()
    body = start(client, reference, size=len(data) + 1).json()
    upload_id = create(client, body["url"])
    # Jeder Teil hat die signierte Länge (#166); abweichen kann die Größe nur, wenn Teile fehlen.
    whole = len(data) // PART_SIZE * PART_SIZE
    parts = send_parts(client, reference, body["masterId"], body["key"], upload_id, data[:whole])
    complete(client, reference, body["masterId"], body["key"], upload_id, parts)
    response = finish(client, reference, body["masterId"], hashlib.sha256(data).hexdigest()).json()
    assert response["state"] == "rejected"
    assert "Größe" in response["reason"]
    assert Master.objects.get().get_rejection_category_display() == "Größe weicht ab"
    assert objects(storage_dir) == []


def test_grund_steht_auf_der_submission_seite(client, reference):
    upload(client, reference, fits(bitpix=8), filename="m101_8bit.fits", lying=True)
    content = client.get(f"/submission/{reference}/").content.decode()
    assert "m101_8bit.fits" in content
    assert "abgelehnt" in content
    assert "Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl (BITPIX = 8)." in content


def test_abgelehnter_master_kann_nicht_mehr_signiert_werden(client, reference):
    data = fits(bitpix=8)
    body = start(client, reference, size=len(data)).json()
    upload_id = create(client, body["url"])
    parts = send_parts(client, reference, body["masterId"], body["key"], upload_id, data)
    complete(client, reference, body["masterId"], body["key"], upload_id, parts)
    finish(client, reference, body["masterId"])
    response = sign(
        client, reference, body["masterId"], method="GET", key=body["key"], uploadId=upload_id
    )
    assert response.status_code == 400


def test_erneute_fertig_meldung_aendert_nichts(client, reference):
    data = fits(bitpix=8)
    body = start(client, reference, size=len(data)).json()
    upload_id = create(client, body["url"])
    parts = send_parts(client, reference, body["masterId"], body["key"], upload_id, data)
    complete(client, reference, body["masterId"], body["key"], upload_id, parts)
    first = finish(client, reference, body["masterId"]).json()
    second = finish(client, reference, body["masterId"]).json()
    assert first["state"] == second["state"] == "rejected"
    assert first["reason"] == second["reason"]


def test_xisf_mit_header_ueber_1_mib_wird_angenommen(client, reference, storage_dir):
    """Ein gültiger XISF-Master mit großem XML-Header (z. B. eingebettete Vorschau) wird
    angenommen: Der Header wird gezielt nachgeladen, nicht bei HEAD_BYTES abgeschnitten."""
    gross = "x" * (header.HEAD_BYTES + 100_000)
    data = xisf(properties=[("Vorschau", "String", gross)], position=header.HEAD_BYTES + 200_000)
    response = upload(client, reference, data, channel="L", filename="m.xisf")
    assert response.json()["state"] == "accepted", response.json()
