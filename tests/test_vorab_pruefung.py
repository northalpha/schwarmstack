"""Header schon beim Start des Uploads prüfen (Ticket #204).

Der Browser schickt den Anfang der Datei mit dem Start; der Server prüft ihn mit denselben Regeln
wie `finish`. Abgelehnt: kein Master, keine Reservierung. `finish` bleibt maßgeblich.
"""

import pytest
from files import fits, xisf
from uploads_helper import start, start_with_head

from submissions import header, statistics
from submissions.models import Master

pytestmark = pytest.mark.django_db


def test_gueltiger_header_startet(client, reference):
    data = fits()
    assert start_with_head(client, reference, data).status_code == 201


@pytest.mark.parametrize(
    ("data", "kwargs", "reason"),
    [
        (fits(bitpix=8), {}, "Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl (BITPIX = 8)."),
        (fits(), {"channel": "RGB"}, "Kanal RGB, aber die Datei hat nur eine Ebene."),
        (
            xisf(sample="UInt32"),
            {"filename": "a.xisf"},
            "Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl (sampleFormat UInt32).",
        ),
        (fits(), {"filename": "a.xisf"}, "Keine XISF-Datei: Die Signatur XISF0100 fehlt."),
    ],
)
def test_schlechter_header_wird_beim_start_abgelehnt(client, reference, data, kwargs, reason):
    response = start_with_head(client, reference, data, **kwargs)

    assert response.status_code == 400
    assert response.json()["error"] == reason
    assert not Master.objects.exists()


def big_xisf(**kwargs):
    """XISF mit einem Header über `header.HEAD_BYTES` (eingebettete Vorschau, #186)."""
    gross = "x" * (header.HEAD_BYTES + 100_000)
    return xisf(
        properties=[("Vorschau", "String", gross)], position=header.HEAD_BYTES + 200_000, **kwargs
    )


def test_grosser_xisf_header_braucht_mehr_bytes(client, reference):
    data = big_xisf()

    response = start_with_head(client, reference, data, filename="a.xisf")

    assert response.status_code == 200
    needed = response.json()["needBytes"]
    assert header.HEAD_BYTES < needed < header.HEAD_BYTES + 200_000
    assert not Master.objects.exists()
    again = start_with_head(client, reference, data, filename="a.xisf", head_bytes=needed)
    assert again.status_code == 201


def test_grosser_xisf_header_wird_nach_dem_nachladen_geprueft(client, reference):
    data = big_xisf(sample="UInt32")
    needed = start_with_head(client, reference, data, filename="a.xisf").json()["needBytes"]

    response = start_with_head(client, reference, data, filename="a.xisf", head_bytes=needed)

    assert response.status_code == 400
    assert response.json()["error"] == (
        "Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl (sampleFormat UInt32)."
    )


def test_zu_kurzer_anfang_verlangt_den_ganzen_anfang(client, reference):
    data = fits()
    response = start_with_head(client, reference, data, head_bytes=100)
    assert response.json() == {"needBytes": len(data)}


def test_ohne_anfang_kein_start(client, reference):
    response = start(client, reference, size=len(fits()), head=b"")
    assert response.status_code == 400
    assert response.json()["error"] == "Der Anfang der Datei fehlt."
    assert not Master.objects.exists()


def test_anfang_groesser_als_die_datei(client, reference):
    response = start(client, reference, size=100, head=fits())
    assert response.status_code == 400
    assert not Master.objects.exists()


def test_abgelehnt_ohne_reservierung(participant):
    before = participant.used()
    start_with_head(participant.client, participant.reference, fits(bitpix=8))
    assert participant.used() == before


def test_ersetzen_wird_vorab_geprueft(participant):
    old = participant.upload(fits())

    response = start_with_head(
        participant.client, participant.reference, fits(bitpix=8), replaces=str(old.public_id)
    )

    assert response.status_code == 400
    assert response.json()["error"] == "Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl (BITPIX = 8)."
    assert list(Master.objects.all()) == [old]


def test_ersetzen_prueft_gegen_den_kanal_des_alten_masters(participant):
    old = participant.upload(fits(planes=3), channel="RGB")

    response = start_with_head(
        participant.client, participant.reference, fits(), replaces=str(old.public_id)
    )

    assert response.json()["error"] == "Kanal RGB, aber die Datei hat nur eine Ebene."


def test_quote_vor_dem_header(participant, campaign):
    """Die billigen Grenzen zuerst: Passt die Datei nicht in die Quote, zählt das, nicht der
    Header, und es gibt keine Vorab-Ablehnung."""
    campaign.quota = 100
    campaign.save()

    response = start_with_head(participant.client, participant.reference, fits(bitpix=8))

    assert "Quote" in response.json()["error"]
    assert sum(r.early for r in statistics.compute().rejections) == 0
