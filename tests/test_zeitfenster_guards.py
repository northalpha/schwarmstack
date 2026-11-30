"""Die Operationen prüfen das Zeitfenster selbst, nicht erst ihre Aufrufer (Issue #150)."""

import io
from datetime import timedelta

import pytest
from django.utils import timezone
from files import fits
from photo_files import foto

from submissions import photos, services, window
from submissions.models import Master, Submission

pytestmark = pytest.mark.django_db

PARTICIPANT = Submission.DeletedBy.PARTICIPANT
OPERATOR = Submission.DeletedBy.OPERATOR


def end_action(campaign, *, exported=False):
    campaign.starts_at = timezone.now() - timedelta(days=60)
    campaign.ends_at = timezone.now() - timedelta(days=10)
    if exported:
        campaign.exported_at = timezone.now() - timedelta(days=2)
    campaign.save()


def test_foto_hinzufuegen_geht_nach_dem_ende_der_aktion_nicht_mehr(participant, campaign):
    clean = photos.clean(io.BytesIO(foto("jpeg")))
    end_action(campaign)
    with pytest.raises(window.NotAllowed):
        services.add_photo(participant.submission, clean, consent_given=True)
    assert participant.submission.photo is None


def test_teilnehmende_aendern_nach_dem_ende_der_aktion_nichts(participant, campaign):
    master = participant.upload(fits())
    end_action(campaign)
    with pytest.raises(window.NotAllowed):
        services.change_details(participant.submission, setup_description="neu")
    with pytest.raises(window.NotAllowed):
        services.delete_master(master, by=PARTICIPANT)
    with pytest.raises(window.NotAllowed):
        services.delete_submission(participant.submission, by=PARTICIPANT)
    with pytest.raises(window.NotAllowed):
        services.change_exposure(master, {"light_count": "3"}, by=PARTICIPANT)
    assert Master.objects.filter(pk=master.pk).exists()
    assert not Submission.objects.get(pk=participant.submission.pk).is_deleted


def test_betreiber_korrigieren_nach_dem_ende_der_aktion_noch(participant, campaign):
    master = participant.upload(fits())
    end_action(campaign)
    services.change_exposure(master, {"light_count": "3"}, by=OPERATOR)
    services.delete_master(master, by=OPERATOR)
    assert not Master.objects.filter(pk=master.pk).exists()


def test_nach_dem_export_ist_fuer_betreiber_alles_eingefroren_ausser_der_loeschung(
    participant, campaign
):
    master = participant.upload(fits())
    end_action(campaign, exported=True)
    with pytest.raises(window.NotAllowed):
        services.delete_master(master, by=OPERATOR)
    with pytest.raises(window.NotAllowed):
        services.change_exposure(master, {"light_count": "3"}, by=OPERATOR)
    # Löschung durch Betreiber bleibt möglich, als Nachtrag (ADR 0008).
    services.delete_submission(participant.submission, by=OPERATOR)
    assert Submission.objects.get(pk=participant.submission.pk).amended_at is not None
