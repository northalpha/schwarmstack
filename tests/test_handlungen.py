"""Handlungen: je Handlung Vorbedingung, Grund, Rückfrage und Meldung an einer Stelle (Issue #201).

Getestet am Seam `handlungen`; die Seiten- und Admin-Tests zeigen, dass die Oberflächen genau
diese Texte rendern.
"""

import io
from datetime import timedelta

import pytest
from admin_helper import submission_url
from django.utils import timezone
from files import fits
from photo_files import foto

from submissions import handlungen, photos, window
from submissions.models import Consent, Master, Submission
from submissions.protokoll import PARTICIPANT, Operator

pytestmark = pytest.mark.django_db


def end_action(campaign, *, exported=False):
    campaign.starts_at = timezone.now() - timedelta(days=60)
    campaign.ends_at = timezone.now() - timedelta(days=10)
    if exported:
        campaign.exported_at = timezone.now() - timedelta(days=2)
    campaign.save()


def grace(campaign):
    campaign.ends_at = timezone.now() - timedelta(minutes=1)
    campaign.save()


@pytest.fixture
def betreiber(operator):
    return Operator(operator)


def mit_foto(participant):
    handlungen.FOTO_HINZUFUEGEN.ausfuehren(
        PARTICIPANT,
        participant.submission,
        photo=photos.clean(io.BytesIO(foto("jpeg"))),
        consent_given=True,
    )
    return Submission.objects.get(pk=participant.submission.pk)


# -- Vorbedingung und Grund -----------------------------------------------------


@pytest.mark.parametrize(
    "handlung",
    [
        handlungen.SUBMISSION_LOESCHEN,
        handlungen.FOTO_LOESCHEN,
        handlungen.FOTO_HINZUFUEGEN,
        handlungen.NAMENSNENNUNG_ERLAUBEN,
        handlungen.ANGABEN_AENDERN,
    ],
    ids=lambda h: h.name,
)
def test_teilnehmende_bekommen_nach_dem_ende_den_grund(participant, campaign, handlung):
    end_action(campaign)
    with pytest.raises(window.NotAllowed) as exc:
        handlung.pruefen(PARTICIPANT, participant.submission)
    assert exc.value.reason == window.refusal(
        window.Action.PARTICIPANT_CHANGE, submission=participant.submission
    )


def test_master_loeschen_pruefen_je_akteur(participant, campaign, betreiber):
    master = participant.upload(fits())
    handlungen.MASTER_LOESCHEN.pruefen(PARTICIPANT, master)
    grace(campaign)
    with pytest.raises(window.NotAllowed):
        handlungen.MASTER_LOESCHEN.pruefen(PARTICIPANT, master)
    handlungen.MASTER_LOESCHEN.pruefen(betreiber, master)
    end_action(campaign, exported=True)
    with pytest.raises(window.NotAllowed):
        handlungen.MASTER_LOESCHEN.pruefen(betreiber, master)


def test_ohne_foto_ist_foto_loeschen_gegenstandslos(participant, betreiber):
    for akteur in (PARTICIPANT, betreiber):
        with pytest.raises(handlungen.Gegenstandslos):
            handlungen.FOTO_LOESCHEN.pruefen(akteur, participant.submission)


def test_betreiber_loeschen_das_foto_auch_nach_dem_export(participant, campaign, betreiber):
    submission = mit_foto(participant)
    end_action(campaign, exported=True)
    handlungen.FOTO_LOESCHEN.pruefen(betreiber, submission)


def test_widerruf_geht_fuer_teilnehmende_auch_nach_dem_ende(participant, campaign):
    end_action(campaign)
    consent = handlungen.WIDERRUF.einwilligung_der_teilnehmenden(participant.submission)
    handlungen.WIDERRUF.pruefen(PARTICIPANT, consent)
    meldung = handlungen.WIDERRUF.ausfuehren(PARTICIPANT, consent)
    assert meldung == "Deine Einwilligung zur Namensnennung ist widerrufen."
    assert handlungen.WIDERRUF.einwilligung_der_teilnehmenden(participant.submission) is None
    with pytest.raises(handlungen.Gegenstandslos):
        handlungen.WIDERRUF.pruefen(PARTICIPANT, None)


def test_erlauben_ist_gegenstandslos_mit_gueltiger_einwilligung(participant):
    with pytest.raises(handlungen.Gegenstandslos):
        handlungen.NAMENSNENNUNG_ERLAUBEN.pruefen(PARTICIPANT, participant.submission)


def test_betreiber_aendern_angaben_einer_geloeschten_submission_nicht(participant, betreiber):
    handlungen.SUBMISSION_LOESCHEN.ausfuehren(PARTICIPANT, participant.submission)
    submission = Submission.objects.get(pk=participant.submission.pk)
    assert not handlungen.ANGABEN_AENDERN.erlaubt(betreiber, submission)


def test_zusammengefuehrte_quelle_ist_fuer_betreiber_nicht_loeschbar(participant, another):
    quelle = another().submission
    quelle.merged_into = participant.submission
    with pytest.raises(handlungen.Gegenstandslos):
        handlungen.SUBMISSION_LOESCHEN.pruefen(Operator(None), quelle)


# -- Ausführen und Meldung ------------------------------------------------------


def test_ausfuehren_prueft_selbst(participant, campaign):
    end_action(campaign)
    with pytest.raises(window.NotAllowed):
        handlungen.SUBMISSION_LOESCHEN.ausfuehren(PARTICIPANT, participant.submission)
    assert not Submission.objects.get(pk=participant.submission.pk).is_deleted


def test_meldungen_je_akteur(participant, another, betreiber):
    master = participant.upload(fits(), filename="m101_L.fits")
    assert (
        handlungen.MASTER_LOESCHEN.ausfuehren(PARTICIPANT, master)
        == "Der Master m101_L.fits wurde gelöscht."
    )
    other = another().upload(fits(), filename="m101_R.fits")
    meldung = handlungen.MASTER_LOESCHEN.ausfuehren(betreiber, other)
    assert meldung.startswith("Master ") and meldung.endswith(" wurde gelöscht.")
    assert "m101_R.fits" in meldung


def test_zweite_loeschung_durch_betreiber_meldet_nichts(participant, betreiber):
    assert handlungen.SUBMISSION_LOESCHEN.ausfuehren(betreiber, participant.submission)
    submission = Submission.objects.get(pk=participant.submission.pk)
    assert handlungen.SUBMISSION_LOESCHEN.ausfuehren(betreiber, submission) is None


def test_angaben_aendern_meldet_widerruf_oder_aenderung(participant):
    meldung = handlungen.ANGABEN_AENDERN.ausfuehren(
        PARTICIPANT, participant.submission, setup_description="neu", credit_name="Ada"
    )
    assert meldung == "Deine Angaben wurden geändert."
    meldung = handlungen.ANGABEN_AENDERN.ausfuehren(
        PARTICIPANT, participant.submission, setup_description="neu", revoke_credit=True
    )
    assert meldung == "Deine Einwilligung zur Namensnennung ist widerrufen."


def test_foto_hinzufuegen_meldet_gespeichert_und_ersetzt(participant):
    clean = photos.clean(io.BytesIO(foto("jpeg")))
    aufrufe = [
        handlungen.FOTO_HINZUFUEGEN.ausfuehren(
            PARTICIPANT, participant.submission, photo=clean, consent_given=True
        )
        for _ in range(2)
    ]
    assert aufrufe == [
        "Dein Equipment-Foto wurde gespeichert.",
        "Dein Equipment-Foto wurde ersetzt.",
    ]


# -- Rückfrage ------------------------------------------------------------------


def test_eine_rueckfrage_je_handlung_und_akteur(participant, betreiber):
    submission = mit_foto(participant)
    master = participant.upload(fits())
    photo_consent = submission.consents.get(
        kind=Consent.Kind.EQUIPMENT_PHOTO, revoked_at__isnull=True
    )
    credit = submission.consents.get(kind=Consent.Kind.PUBLISH_CREDIT)
    fragen = {
        "Submission": handlungen.SUBMISSION_LOESCHEN.rueckfrage(PARTICIPANT, submission),
        "Master": handlungen.MASTER_LOESCHEN.rueckfrage(PARTICIPANT, master),
        "Foto": handlungen.FOTO_LOESCHEN.rueckfrage(PARTICIPANT, submission),
        "Widerruf": handlungen.WIDERRUF.rueckfrage(PARTICIPANT, credit),
    }
    for name, frage in fragen.items():
        assert frage.titel and frage.frage and frage.knopf, name
    # Teilnehmende per Du, Betreiber neutral.
    assert "du" in fragen["Foto"].frage.split()
    for frage in (
        handlungen.FOTO_LOESCHEN.rueckfrage(betreiber, submission),
        handlungen.WIDERRUF.rueckfrage(betreiber, photo_consent),
    ):
        assert "du" not in frage.frage.split()


def test_rueckfrage_zum_master_nennt_den_abbruch_eines_laufenden_uploads(participant):
    master = participant.upload(fits())
    assert "abgebrochen" not in handlungen.MASTER_LOESCHEN.rueckfrage(PARTICIPANT, master).frage
    master.state = Master.State.UPLOADING
    assert "abgebrochen" in handlungen.MASTER_LOESCHEN.rueckfrage(PARTICIPANT, master).frage


def test_seite_und_admin_zeigen_dieselbe_rueckfrage(participant, operator_client, betreiber):
    submission = participant.submission
    seite = participant.client.get(f"/submission/{submission.reference}/loeschen/")
    admin = operator_client.get(submission_url(submission, "loeschen/"))
    for akteur, response in ((PARTICIPANT, seite), (betreiber, admin)):
        frage = handlungen.SUBMISSION_LOESCHEN.rueckfrage(akteur, submission)
        assert frage.frage in response.content.decode()
