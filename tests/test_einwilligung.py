"""Folgen eines Widerrufs, direkt am Interface von `einwilligung` (Issue #200).

Die Wege über Seite und Admin prüfen `test_widerruf_teilnehmende`, `test_equipment_foto`,
`test_nachtrag` und `test_zusammenfuehren`; hier steht, was ein Widerruf selbst nach sich zieht.
"""

import io
import json
from datetime import timedelta

import pytest
from django.contrib.admin.models import LogEntry
from django.utils import timezone
from files import fits
from photo_files import foto

from submissions import einwilligung, photos, protokoll
from submissions.models import Consent, Submission

pytestmark = pytest.mark.django_db

PARTICIPANT = protokoll.PARTICIPANT


def consent(submission, kind):
    return Consent.objects.get(submission=submission, kind=kind)


def sidecar(storage_dir, master):
    return json.loads((storage_dir / "objects" / master.sidecar_key).read_bytes())


def log_messages(submission):
    return list(
        LogEntry.objects.filter(object_id=str(submission.pk)).values_list(
            "change_message", flat=True
        )
    )


@pytest.fixture
def exported(campaign, settings):
    """Die Aktion ist endgültig exportiert; Nachträge gehen per Mail an die Betreiber."""
    settings.OPERATOR_EMAILS = ["betrieb@example.org"]
    campaign.starts_at = timezone.now() - timedelta(days=60)
    campaign.ends_at = timezone.now() - timedelta(days=10)
    campaign.exported_at = timezone.now() - timedelta(days=2)
    campaign.save()


@pytest.fixture
def with_photo(participant):
    clean = photos.clean(io.BytesIO(foto("jpeg")))
    einwilligung.add_photo(participant.submission, clean, consent_given=True)
    return participant


def test_widerruf_der_namensnennung_leert_sie_und_schreibt_die_begleitdateien(
    participant, storage_dir, mailoutbox
):
    master = participant.upload(fits())
    submission = participant.submission
    assert sidecar(storage_dir, master)["credit_name"] == "Ada Sternguck"

    credit = consent(submission, Consent.Kind.PUBLISH_CREDIT)
    assert einwilligung.revoke(credit, actor=PARTICIPANT)

    assert credit.revoked_at is not None
    assert consent(submission, Consent.Kind.PUBLISH_CREDIT).revoked_at == credit.revoked_at
    assert Submission.objects.get(pk=submission.pk).credit_name == ""
    assert sidecar(storage_dir, master)["credit_name"] is None
    assert "Widerruf vermerkt: Namensnennung (durch Teilnehmende)" in log_messages(submission)
    assert mailoutbox == []  # vor dem Export kein Nachtrag
    assert einwilligung.revocable_by_participant(submission) is None


def test_widerruf_des_fotos_loescht_foto_und_thumbnail_die_einwilligung_bleibt(
    with_photo, storage_dir
):
    submission = with_photo.submission
    photo = Submission.objects.get(pk=submission.pk).photo
    files = [storage_dir / "objects" / photo.key, storage_dir / "objects" / photo.thumbnail_key]
    assert all(f.exists() for f in files)

    assert einwilligung.revoke(consent(submission, Consent.Kind.EQUIPMENT_PHOTO), actor=PARTICIPANT)

    assert not any(f.exists() for f in files)
    assert Submission.objects.get(pk=submission.pk).photo is None
    assert consent(submission, Consent.Kind.EQUIPMENT_PHOTO).revoked_at is not None
    assert einwilligung.photo_consent_needed(submission)


def test_widerruf_nach_dem_export_ist_ein_nachtrag(participant, exported, mailoutbox):
    submission = participant.submission
    assert einwilligung.revoke(consent(submission, Consent.Kind.PUBLISH_CREDIT), actor=PARTICIPANT)
    assert Submission.objects.get(pk=submission.pk).amended_at is not None
    assert len(mailoutbox) == 1
    assert "Widerruf der Einwilligung „Namensnennung“" in mailoutbox[0].body


def test_zweiter_widerruf_aendert_nichts(participant, exported, mailoutbox):
    credit = consent(participant.submission, Consent.Kind.PUBLISH_CREDIT)
    assert einwilligung.revoke(credit, actor=PARTICIPANT)
    stale = consent(participant.submission, Consent.Kind.PUBLISH_CREDIT)
    stale.revoked_at = None  # wie in einem zweiten Tab, der den Widerruf noch nicht kennt
    assert not einwilligung.revoke(stale, actor=PARTICIPANT)
    assert len(mailoutbox) == 1


def test_nutzung_im_projekt_laesst_sich_nicht_widerrufen(participant):
    project_use = consent(participant.submission, Consent.Kind.PROJECT_USE)
    with pytest.raises(ValueError):
        einwilligung.revoke(project_use, actor=PARTICIPANT)
    assert consent(participant.submission, Consent.Kind.PROJECT_USE).revoked_at is None


def test_widerruf_beim_angaben_aendern_meldet_seine_folgen_erst_beim_ausfuehren(
    participant, exported, mailoutbox
):
    submission = participant.submission
    name, folgen = einwilligung.settle_credit(submission, "Neuer Name", revoke=True)

    assert name == ""
    assert consent(submission, Consent.Kind.PUBLISH_CREDIT).revoked_at is not None
    assert mailoutbox == []  # erst nach der Transaktion des Aufrufers

    folgen.ausfuehren(PARTICIPANT)
    assert len(mailoutbox) == 1
    assert "Widerruf vermerkt: Namensnennung (durch Teilnehmende)" in log_messages(submission)


def test_ohne_gueltige_einwilligung_gibt_es_keine_namensnennung(participant):
    submission = participant.submission
    einwilligung.revoke(consent(submission, Consent.Kind.PUBLISH_CREDIT), actor=PARTICIPANT)
    name, folgen = einwilligung.settle_credit(submission, "Ada Sternguck", revoke=False)
    assert name == ""
    assert not folgen
