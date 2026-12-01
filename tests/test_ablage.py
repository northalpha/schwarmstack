"""Ablage: ein Modul besitzt das Schlüsselschema und stößt die Begleitdateien an (Issue #154)."""

import json

import pytest
from files import fits

from submissions import ablage
from submissions.models import Master

pytestmark = pytest.mark.django_db


def stored(storage_dir, key):
    return json.loads((storage_dir / "objects" / key).read_text())


def test_schluessel_folgen_dem_schema():
    assert ablage.master_key("SW-7K3Q", "ab12", ".fits") == "SW-7K3Q/ab12.fits"
    assert ablage.sidecar_key("SW-7K3Q/ab12.fits") == "SW-7K3Q/ab12.json"
    key, thumbnail = ablage.photo_keys("SW-7K3Q")
    assert key.startswith("SW-7K3Q/foto-") and key.endswith(".jpg")
    assert thumbnail == key.removesuffix(".jpg") + "-t.jpg"


def test_foto_schluessel_sind_je_aufruf_neu():
    assert ablage.photo_keys("SW-7K3Q") != ablage.photo_keys("SW-7K3Q")


def test_master_kennt_seinen_begleitdatei_schluessel(participant):
    master = participant.upload(fits())
    assert master.sidecar_key == ablage.sidecar_key(master.key)


def test_write_sidecars_schreibt_alle_angenommenen_master_neu(participant, storage_dir):
    master = participant.upload(fits())
    participant.submission.credit_name = "Neuer Name"
    participant.submission.save()
    ablage.write_sidecars(participant.submission)
    assert stored(storage_dir, master.sidecar_key)["credit_name"] == "Neuer Name"


def test_master_loeschen_entfernt_datei_und_begleitdatei(participant, storage_dir):
    master = participant.upload(fits())
    ablage.delete_master_objects(master)
    assert not (storage_dir / "objects" / master.key).exists()
    assert not (storage_dir / "objects" / master.sidecar_key).exists()
    assert Master.objects.filter(pk=master.pk).exists()  # der Datensatz ist nicht Sache der Ablage
