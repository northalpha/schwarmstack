"""Die Operationen prüfen das Zeitfenster selbst, nicht erst ihre Aufrufer (Issue #150)."""

import io
from datetime import timedelta

import pytest
from django.utils import timezone
from files import fits
from photo_files import foto

from submissions import einwilligung, masters, photos, protokoll, services, window
from submissions.models import Master, Submission

pytestmark = pytest.mark.django_db

PARTICIPANT = protokoll.PARTICIPANT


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
        einwilligung.add_photo(participant.submission, clean, consent_given=True)
    assert participant.submission.photo is None


def test_teilnehmende_aendern_nach_dem_ende_der_aktion_nichts(participant, campaign):
    master = participant.upload(fits())
    end_action(campaign)
    with pytest.raises(window.NotAllowed):
        services.update_details(participant.submission, actor=PARTICIPANT, setup_description="neu")
    with pytest.raises(window.NotAllowed):
        masters.delete(master, actor=PARTICIPANT)
    with pytest.raises(window.NotAllowed):
        services.delete_submission(participant.submission, actor=PARTICIPANT)
    with pytest.raises(window.NotAllowed):
        services.change_exposure(master, {"light_count": "3"}, actor=PARTICIPANT)
    assert Master.objects.filter(pk=master.pk).exists()
    assert not Submission.objects.get(pk=participant.submission.pk).is_deleted


def test_betreiber_korrigieren_nach_dem_ende_der_aktion_noch(participant, campaign, operator):
    master = participant.upload(fits())
    end_action(campaign)
    services.change_exposure(master, {"light_count": "3"}, actor=protokoll.Operator(operator))
    masters.delete(master, actor=protokoll.Operator(operator))
    assert not Master.objects.filter(pk=master.pk).exists()


def test_nach_dem_export_ist_fuer_betreiber_alles_eingefroren_ausser_der_loeschung(
    participant, campaign, operator
):
    master = participant.upload(fits())
    end_action(campaign, exported=True)
    with pytest.raises(window.NotAllowed):
        masters.delete(master, actor=protokoll.Operator(operator))
    with pytest.raises(window.NotAllowed):
        services.change_exposure(master, {"light_count": "3"}, actor=protokoll.Operator(operator))
    # Löschung durch Betreiber bleibt möglich, als Nachtrag (ADR 0008).
    services.delete_submission(participant.submission, actor=protokoll.Operator(operator))
    assert Submission.objects.get(pk=participant.submission.pk).amended_at is not None


def test_protokoll_ist_vollstaendig_und_nennt_den_akteur(participant, operator):
    """Issue #151: Die Operation schreibt das Protokoll selbst, auch für Handlungen der
    Teilnehmenden, die früher fehlten (Master löschen, Belichtung, Widerruf)."""
    from django.contrib.admin.models import LogEntry

    master = participant.upload(fits())
    services.change_exposure(master, {"light_count": "3"}, actor=PARTICIPANT)
    masters.delete(master, actor=PARTICIPANT)
    consent = participant.submission.consents.get(kind="publish_credit")
    einwilligung.revoke(consent, actor=PARTICIPANT)
    services.delete_submission(participant.submission, actor=protokoll.Operator(operator))

    entries = list(LogEntry.objects.order_by("action_time", "pk"))
    assert [e.user.username == protokoll.PARTICIPANT_USERNAME for e in entries] == [
        True,
        True,
        True,
        False,
    ]
    assert entries[3].user == operator
    messages = [e.change_message for e in entries]
    assert "Belichtungsangaben" in messages[0]
    assert "gelöscht (durch Teilnehmende)" in messages[1]
    assert "Widerruf vermerkt" in messages[2]
    assert messages[3] == "Submission gelöscht"


def test_foto_loeschen_und_submission_loeschen_stehen_im_protokoll(participant, operator):
    from django.contrib.admin.models import LogEntry

    clean = photos.clean(io.BytesIO(foto("jpeg")))
    einwilligung.add_photo(participant.submission, clean, consent_given=True)
    einwilligung.delete_photo(participant.submission, actor=PARTICIPANT)
    services.delete_submission(participant.submission, actor=PARTICIPANT)

    messages = list(
        LogEntry.objects.order_by("action_time", "pk").values_list("change_message", flat=True)
    )
    assert messages[-2:] == [
        "Equipment-Foto gelöscht (durch Teilnehmende)",
        "Submission gelöscht (durch Teilnehmende)",
    ]
