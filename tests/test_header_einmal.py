"""Header einmal lesen: Prüfung und Belichtungsangaben teilen den Parser (Ticket #199)."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone
from files import DWARF_KEYWORDS as DWARF
from files import fits, xisf

from submissions import exposure, header, uploads
from submissions.models import Master

pytestmark = pytest.mark.django_db


@pytest.fixture
def parse_calls(monkeypatch):
    calls = []
    original = header.parse

    def counting(head, suffix):
        calls.append(suffix)
        return original(head, suffix)

    monkeypatch.setattr(header, "parse", counting)
    return calls


def test_abschluss_parst_den_header_einmal_fuer_pruefung_und_belichtungsangaben(
    participant, parse_calls
):
    master = participant.upload(fits(keywords=DWARF))

    assert master.state == Master.State.ACCEPTED
    assert master.total_exposure == 5715
    # Einmal vorab beim Start (Anfang aus dem Browser, #204), einmal beim Abschluss.
    assert parse_calls == [".fits", ".fits"]


def test_altbestand_liest_den_header_einmal(participant, parse_calls):
    participant.upload(fits(keywords=DWARF))
    parse_calls.clear()

    call_command("backfill_exposure", stdout=StringIO())

    assert parse_calls == [".fits"]


def test_standort_und_beobachter_werden_gar_nicht_erst_gelesen():
    fits_head = fits(keywords=[("SITELAT", "52 31 12", ""), ("OBSERVER", "Ada", ""), *DWARF[:2]])
    xisf_head = xisf(
        fits_keywords=[("SITELONG", "13.4", ""), ("EXPTIME", "60", "")],
        properties=[("Observation:Location:Latitude", "Float64", "52.5")],
    )

    for parsed in (header.parse(fits_head, ".fits"), header.parse(xisf_head, ".xisf")):
        assert parsed.defect is None
        read = {*parsed.keywords, *parsed.properties}
        assert not read & {"SITELAT", "SITELONG", "OBSERVER", "Observation:Location:Latitude"}
        assert "EXPTIME" in read


def test_whitelist_der_belichtungsangaben_steht_im_header_modul():
    assert exposure.FITS_KEYWORDS <= header.KEYWORDS
    assert exposure.XISF_PROPERTIES <= header.PROPERTIES


def test_unlesbarer_header_traegt_den_mangel_statt_zu_werfen():
    assert header.parse(b"", ".fits").defect.problem is header.Problem.DAMAGED
    assert header.parse(b"kein fits" * 20, ".fits").defect.problem is header.Problem.FORMAT
    assert header.parse(fits(end=False), ".fits").defect.problem is header.Problem.DAMAGED
    assert header.parse(b"XISF0100" + b"\0" * 8 + b"<", ".xisf").defect is not None


def test_uebersicht_fragt_die_regel_belichtungsangaben_aenderbar(participant, campaign):
    accepted = participant.upload(fits(keywords=DWARF))
    rejected = participant.upload(fits(bitpix=16), channel="R", lying=True)
    submission = accepted.submission

    rows = {row.master.pk: row for row in uploads.overview(submission).rows}
    assert rows[accepted.pk].can_edit_exposure
    assert not rows[rejected.pk].can_edit_exposure

    campaign.ends_at = timezone.now() - timedelta(minutes=1)
    campaign.save()
    rows = {row.master.pk: row for row in uploads.overview(submission).rows}
    assert not rows[accepted.pk].can_edit_exposure
