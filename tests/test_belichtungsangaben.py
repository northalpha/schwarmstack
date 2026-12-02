"""Belichtungsangaben je Master: aus dem Header, berechnet oder von Hand (Ticket #50)."""

import pytest
from files import DWARF_KEYWORDS as DWARF
from files import SIRIL_KEYWORDS as SIRIL
from files import UNKNOWN_CREATOR_KEYWORDS as UNBEKANNT
from files import fits, xisf

pytestmark = pytest.mark.django_db


def test_dwarf_master_speichert_werte_aus_dem_header(participant):
    master = participant.upload(fits(keywords=DWARF))

    assert master.total_exposure == 5715
    assert master.total_exposure_source == "header"
    assert master.light_count == 381
    assert master.light_count_source == "header"
    assert master.instrument == "DWARF3 TELE"
    assert master.instrument_source == "header"
    assert master.telescope == "DWARF3"
    assert master.telescope_source == "header"
    assert master.creator == "DWARFLAB"
    assert master.exposure_per_light is None
    assert master.exposure_per_light_source == ""


def test_dwarf_pro_light_wird_vorgeschlagen_und_erst_per_klick_gespeichert(participant):
    master = participant.upload(fits(keywords=DWARF))

    assert "15 s, berechnet aus 5715 s / 381." in participant.page()
    master.refresh_from_db()
    assert master.exposure_per_light is None

    response = participant.save_exposure(master, accept="exposure_per_light")
    assert response.status_code == 200
    master.refresh_from_db()
    assert master.exposure_per_light == 15
    assert master.exposure_per_light_source == "berechnet"
    assert "Übernehmen" not in response.json()["html"]


def test_siril_master_aus_dwarf_lights_wird_als_siril_erkannt(participant):
    master = participant.upload(fits(keywords=SIRIL))

    assert master.creator == "Siril 1.4.5"
    assert master.exposure_per_light == 15
    assert master.exposure_per_light_source == "header"
    assert master.total_exposure == 5715
    assert master.total_exposure_source == "header"
    assert master.light_count == 381


def test_siril_ohne_livetime_deutet_exptime_als_zeit_je_light(participant):
    ohne_livetime = [k for k in SIRIL if k[0] != "LIVETIME"]
    master = participant.upload(fits(keywords=ohne_livetime))

    assert master.creator == "Siril 1.4.5"
    assert master.exposure_per_light == 15
    assert master.total_exposure is None
    assert "5715 s, berechnet aus 15 s × 381." in participant.page()


def test_unbekannter_erzeuger_nichts_berechnet_formular_fragt_nach_exptime(participant):
    master = participant.upload(fits(keywords=UNBEKANNT))

    assert master.creator == "Sternenzaehler 2.1"
    assert master.light_count == 20
    assert master.exposure_per_light is None
    assert master.total_exposure is None
    html = participant.page()
    assert "<code>EXPTIME</code> = 300 s ist" in html
    assert "berechnet aus" not in html

    response = participant.save_exposure(master, exptime_meaning="exposure_per_light")
    assert response.status_code == 200
    master.refresh_from_db()
    assert master.exposure_per_light == 300
    assert master.exposure_per_light_source == "header"
    assert master.total_exposure is None
    html = response.json()["html"]
    assert "6000 s, berechnet aus 300 s × 20." in html
    assert "<code>EXPTIME</code>" not in html


def test_nicht_glatte_division_gibt_hinweis_statt_vorschlag(participant):
    keywords = [("ORIGIN", "DWARFLAB", ""), ("EXPTIME", 5700.0, ""), ("STACKCNT", 381, "")]
    master = participant.upload(fits(keywords=keywords))

    assert master.total_exposure == 5700
    html = participant.page()
    assert "Gemischte Belichtungszeiten? Bitte von Hand eintragen." in html
    assert "berechnet aus" not in html


def test_unter_einer_sekunde_wird_auf_zehntel_geprueft(participant):
    keywords = [("ORIGIN", "DWARFLAB", ""), ("EXPTIME", 50.0, ""), ("STACKCNT", 100, "")]
    participant.upload(fits(keywords=keywords))

    assert "0,5 s, berechnet aus 50 s / 100." in participant.page()


def test_standort_und_beobachter_landen_nirgends_in_der_datenbank(participant):
    from io import StringIO

    from django.core.management import call_command

    secret = [
        ("SITELAT", "52 31 12.345", ""),
        ("SITELONG", "13 24 36.789", ""),
        ("OBSGEO-B", 52.52012345, ""),
        ("OBSGEO-L", 13.41012345, ""),
        ("OBSGEO-H", 34.5678, ""),
        ("OBSERVER", "Hedwig Geheimnis", ""),
    ]
    participant.upload(fits(keywords=[*DWARF, *secret]))
    participant.upload(
        xisf(
            fits_keywords=[
                (k, f"'{v}'" if isinstance(v, str) else str(v), c) for k, v, c in secret
            ],
            properties=[("Observation:Location:Latitude", "Float64", "52.52012345")],
        ),
        channel="Ha",
        filename="ha.xisf",
    )

    dump = StringIO()
    call_command("dumpdata", stdout=dump)
    for value in ("52 31 12", "13 24 36", "52.5201", "13.4101", "34.5678", "Geheimnis"):
        assert value not in dump.getvalue()


def test_xisf_property_hat_vorrang_und_widerspruch_wird_angezeigt(participant):
    master = participant.upload(
        xisf(
            fits_keywords=[
                ("EXPTIME", "600.", ""),
                ("INSTRUME", "'ZWO ASI2600MM Pro'", ""),
                ("ORIGIN", "'DWARFLAB'", ""),
            ],
            properties=[
                ("Instrument:ExposureTime", "Float32", "300"),
                ("Instrument:Camera:Name", "String", "ZWO ASI2600MM Pro"),
            ],
        ),
        filename="l.xisf",
    )

    assert master.total_exposure == 300
    assert master.instrument == "ZWO ASI2600MM Pro"
    html = participant.page()
    assert "<code>EXPTIME</code>: Header widersprüchlich (FITS: 600.)" in html
    assert "INSTRUME</code>: Header" not in html


def test_erzeuger_aus_xisf_creator_application(participant):
    master = participant.upload(
        xisf(metadata=[("XISF:CreatorApplication", "String", "PixInsight 1.8.9-2")]),
        filename="l.xisf",
    )
    assert master.creator == "PixInsight 1.8.9-2"
    assert "Erzeuger: PixInsight 1.8.9-2" in participant.page()


def test_header_werte_werden_auf_100_zeichen_gekuerzt(participant):
    master = participant.upload(fits(keywords=[("TELESCOP", "T" * 68, "")]))
    long_xisf = participant.upload(
        xisf(properties=[("Instrument:Telescope:Name", "String", "R" * 150)]),
        filename="l.xisf",
        channel="R",
    )
    assert master.telescope == "T" * 68
    assert long_xisf.telescope == "R" * 100


def test_korrektur_von_hand_wird_manuell(participant):
    master = participant.upload(fits(keywords=DWARF))

    response = participant.save_exposure(
        master,
        exposure_per_light="",
        light_count="381",
        total_exposure="5715",
        instrument="DWARF 3",
        telescope="DWARF3",
    )
    assert response.status_code == 200
    master.refresh_from_db()
    assert master.instrument == "DWARF 3"
    assert master.instrument_source == "manuell"
    # Unverändert gelassene Werte behalten ihre Herkunft.
    assert master.total_exposure_source == "header"
    assert master.telescope_source == "header"


def test_zwei_zahlen_von_hand_ergeben_vorschlag_fuer_die_dritte(participant):
    master = participant.upload(fits())

    response = participant.save_exposure(master, exposure_per_light="0,5", light_count="120")
    assert "60 s, berechnet aus 0,5 s × 120." in response.json()["html"]

    participant.save_exposure(master, accept="total_exposure")
    master.refresh_from_db()
    assert master.total_exposure == 60
    assert master.total_exposure_source == "berechnet"


def test_drei_zahlen_die_nicht_passen_werden_gespeichert_mit_hinweis(participant):
    master = participant.upload(fits())

    response = participant.save_exposure(
        master, exposure_per_light="15", light_count="10", total_exposure="200"
    )
    assert response.status_code == 200
    master.refresh_from_db()
    assert master.total_exposure == 200
    assert "Die Zahlen passen nicht zusammen" in response.json()["html"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("light_count", "0"),
        ("light_count", "2,5"),
        ("exposure_per_light", "-3"),
        ("total_exposure", "viel"),
        ("instrument", "x" * 101),
    ],
)
def test_ungueltige_eingabe_wird_abgelehnt(participant, field, value):
    master = participant.upload(fits())
    response = participant.save_exposure(master, **{field: value})
    assert response.status_code == 400
    assert response.json()["error"]


def test_rgb_master_zeigt_den_kanal_fest_und_ohne_auswahl(participant):
    master = participant.upload(fits(planes=3), channel="RGB", filename="rgb.fits")

    html = participant.page()
    assert f'id="channel-{master.public_id}"' not in html
    assert '<span class="fixed-value">RGB</span>' in html
    assert "drei Ebenen" in html
    assert participant.save_exposure(master, channel="Ha").status_code == 400


def test_einzelkanal_master_behaelt_die_kanal_auswahl(participant):
    master = participant.upload(fits(), channel="Ha", filename="ha.fits")

    html = participant.page()
    assert f'<select id="channel-{master.public_id}"' in html
    assert "drei Ebenen" not in html


def test_nach_ende_der_aktion_lehnt_die_api_aenderungen_ab(participant, campaign):
    from datetime import timedelta

    from django.utils import timezone

    master = participant.upload(fits(keywords=DWARF))
    campaign.ends_at = timezone.now() - timedelta(minutes=1)
    campaign.save()

    response = participant.save_exposure(master, instrument="anders")
    assert response.status_code == 403
    assert response.json()["error"] == (
        "Die Aktion ist beendet. Belichtungsangaben ändert jetzt nur noch der Betreiber."
    )
    master.refresh_from_db()
    assert master.instrument == "DWARF3 TELE"
    html = participant.page()
    assert "DWARF3 TELE" in html
    assert 'name="instrument"' not in html


def test_api_nennt_den_grund_einer_ablehnung(participant):
    """Nicht pauschal „Aktion beendet“, sondern der Grund (Issue #201)."""
    from uploads_helper import start

    from submissions.models import Master

    response = start(participant.client, participant.reference, size=20_480)
    master = Master.objects.get(public_id=response.json()["masterId"])

    response = participant.save_exposure(master, instrument="anders")
    assert response.status_code == 403
    assert response.json()["error"] == "Belichtungsangaben gibt es nur für angenommene Master."


def test_ohne_javascript_speichert_das_formular_und_fuehrt_zurueck(participant):
    master = participant.upload(fits())
    response = participant.client.post(
        f"/submission/{participant.reference}/master/{master.public_id}/belichtung/",
        {"telescope": "RedCat 51"},
    )
    assert response.status_code == 302
    assert response["Location"].endswith(f"#belichtung-{master.public_id}")
    master.refresh_from_db()
    assert master.telescope == "RedCat 51"


def test_fremde_submission_kann_nichts_aendern(participant, another):
    master = participant.upload(fits())
    other = another()
    response = other.client.post(
        f"/submission/{participant.reference}/master/{master.public_id}/belichtung/",
        '{"telescope": "x"}',
        content_type="application/json",
    )
    assert response.status_code == 404


def test_nach_loeschung_sind_alle_werte_leer(participant):
    from submissions.models import Master

    participant.upload(fits(keywords=DWARF))
    participant.client.post(f"/submission/{participant.reference}/loeschen/")

    assert not Master.objects.filter(submission=participant.submission).exists()
    assert not Master.objects.exclude(creator="").exists()


def test_dublette_liest_ihre_werte_selbst(participant, another):
    data = fits(keywords=DWARF)
    original = participant.upload(data)
    participant.client.post(
        f"/submission/{participant.reference}/master/{original.public_id}/belichtung/",
        '{"telescope": "von Hand"}',
        content_type="application/json",
    )
    duplicate = another().upload(data)

    assert duplicate.duplicate_of == original
    assert duplicate.telescope == "DWARF3"
    assert duplicate.telescope_source == "header"


def test_belichtungsangaben_im_manifest_nicht_in_der_begleitdatei(participant, storage_dir):
    import json
    import re

    from submissions import exposure

    master = participant.upload(fits(keywords=DWARF))
    sidecar = json.loads((storage_dir / "objects" / master.sidecar_key).read_text())
    assert not {"total_exposure", "light_count", "instrument", "creator"} & set(sidecar)
    # Als ganzes Wort: die Prüfsummen im Sidecar enthalten zufällig auch „5715“.
    assert not re.search(r"\b5715\b", json.dumps(sidecar))

    entry = exposure.manifest_values(master)
    assert entry["total_exposure"] == {"value": "5715", "source": "header"}
    assert entry["light_count"] == {"value": 381, "source": "header"}
    assert entry["exposure_per_light"] == {"value": None, "source": ""}
    assert entry["creator"] == "DWARFLAB"


def test_widerspruch_verschwindet_nach_korrektur_von_hand(participant):
    master = participant.upload(
        xisf(
            fits_keywords=[("TELESCOP", "'RedCat 51'", "")],
            properties=[("Instrument:Telescope:Name", "String", "RedCat 61")],
        ),
        filename="l.xisf",
    )
    assert "Header widersprüchlich (FITS: RedCat 51)" in participant.page()

    response = participant.save_exposure(master, telescope="RedCat 51")
    assert "Header widersprüchlich" not in response.json()["html"]


PIXINSIGHT_VERLAUF = (
    '<?xml version="1.0" encoding="UTF-8"?><xpsm version="1.0">'
    '<instance class="ImageCalibration" id="ImageCalibration">'
    '<parameter id="numberOfImages" value="3"/></instance>'
    '<instance class="FastIntegration" id="FastIntegration">'
    '<parameter id="numberOfImages" value="276"/>'
    '<parameter id="integrationImageId" value="FastIntegrationMaster_276"/></instance></xpsm>'
)


def test_pixinsight_master_liefert_zeit_je_bild_und_anzahl_aus_dem_verlauf(participant):
    master = participant.upload(
        xisf(
            fits_keywords=[("EXPTIME", "45.000", "")],
            properties=[
                ("Instrument:FrameExposureTime", "Float32", "45"),
                ("PixInsight:ProcessingHistory", "String", PIXINSIGHT_VERLAUF),
            ],
            metadata=[("XISF:CreatorApplication", "String", "PixInsight 1.9")],
        ),
        filename="l.xisf",
    )

    assert (master.exposure_per_light, master.exposure_per_light_source) == (45, "header")
    assert (master.light_count, master.light_count_source) == (276, "header")
    assert master.total_exposure is None
    assert master.header_exptime is None  # EXPTIME muss nicht gedeutet werden
    assert "12420 s, berechnet aus 45 s × 276." in participant.page()


def test_image_integration_liefert_die_anzahl_und_der_letzte_abschnitt_gilt(participant):
    verlauf = (
        '<?xml version="1.0" encoding="UTF-8"?><ProcessingHistory version="1.0">'
        '<instance class="ImageIntegration"><parameter id="numberOfImages" value="48"/>'
        '<table id="images" rows="48"/></instance>'
        '<instance class="GraXpert"/></ProcessingHistory>'
    )
    master = participant.upload(
        xisf(properties=[("PixInsight:ProcessingHistory", "String", verlauf)]),
        filename="l.xisf",
    )

    assert (master.light_count, master.light_count_source) == (48, "header")


def test_kaputter_oder_fehlender_verlauf_ergibt_keine_anzahl(participant):
    master = participant.upload(
        xisf(
            properties=[("PixInsight:ProcessingHistory", "String", "<xpsm><instance class=")],
        ),
        filename="l.xisf",
    )

    assert master.light_count is None
