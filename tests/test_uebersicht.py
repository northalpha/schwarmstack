"""Belegung unabhängig von der Aufrufreihenfolge, eine Übersicht für Seite und API (#153)."""

from datetime import timedelta

import pytest
from django.utils import timezone
from files import fits
from uploads_helper import start, upload

from submissions import belegung, uploads
from submissions.models import Master, Submission

pytestmark = pytest.mark.django_db

MIB = 1024**2


def _uploading(size=3 * MIB, **values):
    return Master.objects.create(
        submission=Submission.objects.get(),
        key=f"k{Master.objects.count()}",
        declared_size=size,
        original_name="a",
        state=Master.State.UPLOADING,
        **values,
    )


def _row():
    (row,) = uploads.overview(Submission.objects.get()).rows
    return row


def _make_stale(master):
    Master.objects.filter(pk=master.pk).update(
        created_at=timezone.now() - belegung.STALE_AFTER - timedelta(minutes=1)
    )


def test_belegung_zaehlt_aufgegebene_uploads_ohne_aufraeumen_nicht(reference):
    _make_stale(_uploading())
    live = _uploading(size=2 * MIB)
    assert Master.objects.get(pk=live.pk).state == Master.State.UPLOADING
    assert belegung.usage(Master.objects.all()) == (0, 2 * MIB)
    assert uploads.overview(Submission.objects.get()).used == 2 * MIB
    assert Master.objects.filter(state=Master.State.UPLOADING).count() == 2  # nicht geräumt


def test_belegung_je_submission_zaehlt_aufgegebene_nicht(reference):
    _make_stale(_uploading())
    assert Submission.objects.annotate(used=belegung.submission_usage()).get().used == 0


def test_aufgegebener_upload_steht_nicht_in_der_uebersicht(reference):
    _make_stale(_uploading())
    assert uploads.overview(Submission.objects.get()).rows == []


def test_api_belegung_nach_abbrechen_stimmt_ohne_aufraeumen(client, reference):
    stale = _uploading()
    _make_stale(stale)
    current = _uploading(size=MIB)
    response = client.post(
        f"/submission/{reference}/master/{current.public_id}/abbrechen/",
        content_type="application/json",
    )
    assert response.json()["usage"]["percent"] == 0
    assert Master.objects.get(pk=stale.pk).state == Master.State.UPLOADING  # nicht geräumt


def test_zeilen_urteile_unterbrochen_und_angenommen(client, reference, storage_dir):
    upload(client, reference, fits())
    start(client, reference, size=MIB)
    rows = {r.master.state: r for r in uploads.overview(Submission.objects.get()).rows}
    accepted, interrupted = rows["accepted"], rows["uploading"]
    assert (accepted.can_abort, accepted.can_delete, accepted.can_edit_exposure) == (
        False,
        True,
        True,
    )
    assert (interrupted.can_abort, interrupted.can_delete) == (True, False)
    assert not interrupted.can_resume  # noch keine Upload-ID
    assert interrupted.maybe_running
    assert not interrupted.can_edit_exposure


def test_fortsetzbar_mit_upload_id_und_nicht_mehr_laufend(reference):
    _uploading(upload_id="u", last_activity_at=timezone.now() - timedelta(hours=1))
    (row,) = uploads.overview(Submission.objects.get()).rows
    assert row.can_resume and not row.maybe_running


def test_bearbeiten_der_belichtung_wie_die_api_es_durchsetzt(
    client, reference, storage_dir, campaign
):
    upload(client, reference, fits())
    master = Master.objects.get()
    url = f"/submission/{reference}/master/{master.public_id}/belichtung/"
    assert _row().can_edit_exposure
    assert client.post(url, {"accept": "light_count"}).status_code in (200, 302)
    campaign.ends_at = timezone.now() - timedelta(hours=1)
    campaign.save()
    assert not _row().can_edit_exposure
    assert (
        client.post(url, {"accept": "light_count"}, content_type="application/json").status_code
        == 403
    )
