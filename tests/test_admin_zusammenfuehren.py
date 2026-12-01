"""Submissions zusammenführen im Admin: Vorschau, Bestätigung, Protokoll (Ticket #31)."""

import pytest
from admin_helper import log_messages, submission_url
from django.test import Client
from files import fits

from submissions.models import Master, Submission

pytestmark = pytest.mark.django_db


def merge_url(submission):
    return submission_url(submission, "zusammenfuehren/")


@pytest.fixture
def zwei(participant, another):
    return participant, another()


def test_ohne_anmeldung_kein_zugang(zwei):
    ziel, quelle = zwei
    response = Client().get(merge_url(ziel.submission), {"quelle": quelle.reference})
    assert response.status_code == 302
    assert "login" in response["Location"]


def test_link_fuehrt_von_der_submission_zur_seite(operator_client, zwei):
    ziel, _ = zwei
    page = operator_client.get(submission_url(ziel.submission)).content.decode()
    assert merge_url(ziel.submission) in page


def test_ohne_quelle_fragt_die_seite_nach_der_submission_id(operator_client, zwei):
    ziel, _ = zwei
    response = operator_client.get(merge_url(ziel.submission))
    assert response.status_code == 200
    assert 'name="quelle"' in response.content.decode()


def test_vorschau_zeigt_folgen_und_aendert_nichts(operator_client, zwei):
    ziel, quelle = zwei
    ziel.upload(fits(width=5), channel="L", filename="vom_ziel.fits")
    quelle.upload(fits(width=5), channel="L", filename="gleich_wie_ziel.fits")
    quelle.upload(fits(width=6), channel="R", filename="nur_quelle.fits")

    response = operator_client.get(merge_url(ziel.submission), {"quelle": quelle.reference})

    page = response.content.decode()
    assert response.status_code == 200
    assert "RedCat 51, ASI2600MM" in page  # beide Setups
    assert "gleich_wie_ziel.fits" in page  # Dublette, die entfällt
    assert "nur_quelle.fits" in page
    assert "Ja, zusammenführen" in page
    assert not Submission.objects.get(pk=quelle.submission.pk).is_merged
    assert Master.objects.filter(submission=quelle.submission).count() == 2


def test_vorschau_warnt_wenn_die_nennung_entfaellt(operator_client, participant, valid_form):
    from uploads_helper import Participant

    anonym = Participant(
        {k: v for k, v in valid_form.items() if k != "consent_publish_credit"} | {"credit_name": ""}
    )
    page = operator_client.get(
        merge_url(participant.submission), {"quelle": anonym.reference}
    ).content.decode()
    assert "Namensnennung entfällt" in page


def test_unbekannte_quelle_wird_gemeldet(operator_client, zwei):
    ziel, _ = zwei
    response = operator_client.get(merge_url(ziel.submission), {"quelle": "SW-XXXX"})
    assert response.status_code == 200
    assert "SW-XXXX" in response.content.decode()
    assert "Ja, zusammenführen" not in response.content.decode()


def test_unzulaessige_quelle_zeigt_gruende_ohne_bestaetigung(operator_client, zwei):
    ziel, _ = zwei
    page = operator_client.get(
        merge_url(ziel.submission), {"quelle": ziel.reference}
    ).content.decode()
    assert "dieselbe Submission" in page
    assert "Ja, zusammenführen" not in page


def test_bestaetigen_fuehrt_zusammen_und_protokolliert(operator_client, zwei):
    ziel, quelle = zwei
    master = quelle.upload(fits(width=6), channel="R")

    response = operator_client.post(merge_url(ziel.submission), {"quelle": quelle.reference})

    assert response.status_code == 302
    assert response["Location"] == submission_url(ziel.submission)
    master.refresh_from_db()
    assert master.submission == ziel.submission
    assert Submission.objects.get(pk=quelle.submission.pk).merged_into == ziel.submission
    assert any(quelle.reference in m for m in log_messages(ziel.submission))


def test_unzulaessiges_zusammenfuehren_per_post_aendert_nichts(operator_client, zwei):
    ziel, _ = zwei
    response = operator_client.post(merge_url(ziel.submission), {"quelle": ziel.reference})
    assert response.status_code == 200
    assert not Submission.objects.get(pk=ziel.submission.pk).is_merged


def test_alias_zeigt_sein_ziel_und_bietet_kein_zusammenfuehren(operator_client, zwei):
    ziel, quelle = zwei
    operator_client.post(merge_url(ziel.submission), {"quelle": quelle.reference})
    page = operator_client.get(submission_url(quelle.submission)).content.decode()
    assert ziel.reference in page
    assert merge_url(quelle.submission) not in page
    assert operator_client.get(merge_url(quelle.submission)).status_code == 404


def test_setup_wird_im_selben_schritt_uebernommen(operator_client, zwei):
    ziel, quelle = zwei
    page = operator_client.get(
        merge_url(ziel.submission), {"quelle": quelle.reference}
    ).content.decode()
    assert 'name="setup_description"' in page

    operator_client.post(
        merge_url(ziel.submission),
        {"quelle": quelle.reference, "setup_description": "Neues Setup"},
    )
    assert Submission.objects.get(pk=ziel.submission.pk).setup_description == "Neues Setup"
