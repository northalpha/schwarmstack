"""Verlassene Uploads app-seitig früher abbrechen (Ticket #162)."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone
from uploads_helper import create, start

from storage import get_storage
from storage.local import StorageError
from submissions.models import Master
from submissions.uploads import usage

pytestmark = pytest.mark.django_db

HOUR = timedelta(hours=1)


def laufender_upload(client, reference):
    """Ein Master im Upload mit Upload-ID im Speicher; gibt (Master, Upload-ID) zurück."""
    body = start(client, reference, size=2048).json()
    upload_id = create(client, body["url"])
    master = Master.objects.get(public_id=body["masterId"])
    master.upload_id = upload_id
    master.save(update_fields=["upload_id"])
    return master, upload_id


def aktiv_vor(master, delta):
    Master.objects.filter(pk=master.pk).update(last_activity_at=timezone.now() - delta)


def im_speicher_abgebrochen(master, upload_id):
    """Der Speicher kennt die Upload-ID nicht mehr (ein zweiter Abbruch scheitert)."""
    with pytest.raises(StorageError):
        get_storage().abort_multipart(master.key, upload_id)


def im_speicher_vorhanden(master, upload_id):
    get_storage().abort_multipart(master.key, upload_id)  # scheitert, wenn nicht da


def abbrechen(*args):
    out = StringIO()
    call_command("abort_abandoned_uploads", *args, stdout=out)
    return out.getvalue()


def test_ohne_aktivitaet_seit_ueber_48_stunden_wird_abgebrochen(client, reference):
    master, upload_id = laufender_upload(client, reference)
    aktiv_vor(master, 48 * HOUR + HOUR)

    abbrechen()

    master.refresh_from_db()
    assert master.state == Master.State.ABORTED
    im_speicher_abgebrochen(master, upload_id)


def test_juengerer_upload_bleibt(client, reference):
    master, upload_id = laufender_upload(client, reference)
    aktiv_vor(master, 48 * HOUR - HOUR)

    abbrechen()

    master.refresh_from_db()
    assert master.state == Master.State.UPLOADING
    im_speicher_vorhanden(master, upload_id)


def test_alter_master_mit_juengerer_aktivitaet_bleibt(client, reference):
    master, upload_id = laufender_upload(client, reference)
    Master.objects.filter(pk=master.pk).update(created_at=timezone.now() - 100 * HOUR)
    aktiv_vor(master, HOUR)

    abbrechen()

    master.refresh_from_db()
    assert master.state == Master.State.UPLOADING
    im_speicher_vorhanden(master, upload_id)


def test_abgebrochener_master_gibt_die_reservierung_frei(client, reference):
    master, _ = laufender_upload(client, reference)
    aktiv_vor(master, 72 * HOUR)
    assert usage(master.submission.masters.all()).reserved == 2048

    abbrechen()

    assert usage(master.submission.masters.all()).reserved == 0


def test_ohne_last_activity_zaehlt_created_at(client, reference):
    master, upload_id = laufender_upload(client, reference)
    Master.objects.filter(pk=master.pk).update(
        last_activity_at=None, created_at=timezone.now() - 49 * HOUR
    )

    abbrechen()

    master.refresh_from_db()
    assert master.state == Master.State.ABORTED


def test_ohne_upload_id_wird_nur_der_zustand_gesetzt(client, reference):
    master = Master.objects.get(public_id=start(client, reference, size=2048).json()["masterId"])
    aktiv_vor(master, 72 * HOUR)

    abbrechen()

    master.refresh_from_db()
    assert master.state == Master.State.ABORTED


def test_angenommener_master_bleibt(client, reference):
    master, _ = laufender_upload(client, reference)
    Master.objects.filter(pk=master.pk).update(
        state=Master.State.ACCEPTED, last_activity_at=timezone.now() - 72 * HOUR
    )

    abbrechen()

    master.refresh_from_db()
    assert master.state == Master.State.ACCEPTED


def test_speicherfehler_stoppt_den_lauf_nicht(client, reference, monkeypatch):
    erster, _ = laufender_upload(client, reference)
    zweiter, upload_id = laufender_upload(client, reference)
    for master in (erster, zweiter):
        aktiv_vor(master, 72 * HOUR)
    storage = get_storage()
    echt = type(storage).abort_multipart

    def kaputt(self, key, upload_id):
        if key == erster.key:
            raise RuntimeError("Speicher nicht erreichbar")
        return echt(self, key, upload_id)

    monkeypatch.setattr(type(storage), "abort_multipart", kaputt)

    abbrechen()

    erster.refresh_from_db()
    zweiter.refresh_from_db()
    assert erster.state == Master.State.ABORTED
    assert zweiter.state == Master.State.ABORTED
    im_speicher_abgebrochen(zweiter, upload_id)


def test_dry_run_aendert_nichts_und_meldet(client, reference):
    master, upload_id = laufender_upload(client, reference)
    aktiv_vor(master, 72 * HOUR)

    ausgabe = abbrechen("--dry-run")

    master.refresh_from_db()
    assert master.state == Master.State.UPLOADING
    im_speicher_vorhanden(master, upload_id)
    assert ausgabe.strip() == "Verlassene Uploads würden abgebrochen: 1"
