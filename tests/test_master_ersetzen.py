"""Master ersetzen: neue Version eines Kanals hochladen, ohne vorher zu löschen (Ticket #65)."""

from datetime import timedelta

import pytest
from django.contrib.admin.models import LogEntry
from django.utils import timezone
from files import fits
from uploads_helper import complete, create, finish, send_parts, start

from submissions import header
from submissions.models import Master

pytestmark = pytest.mark.django_db

MIB = 1024**2


def end_action(campaign):
    campaign.starts_at = timezone.now() - timedelta(days=60)
    campaign.ends_at = timezone.now() - timedelta(days=10)
    campaign.save()


def other_data(n=1):
    """Eine andere gültige Datei (anderer Inhalt, damit es keine Dublette ist)."""
    return fits(keywords=[("OBJECT", f"M{n}", "")])


def start_replacement(participant, old, data, *, lying=False, **extra):
    """Start eines Ersatzes mit dem Anfang von `data`; `lying`: mit einem gültigen Anfang."""
    extra.setdefault("replaces", str(old.public_id))
    extra.setdefault("channel", old.channel)
    return start(
        participant.client,
        participant.reference,
        filename="neu.fits",
        size=len(data),
        head=None if lying else data[: header.HEAD_BYTES],
        **extra,
    )


def upload_replacement(participant, old, data, **extra):
    import hashlib

    started = start_replacement(participant, old, data, **extra)
    assert started.status_code == 201, started.content
    body = started.json()
    upload_id = create(participant.client, body["url"])
    parts = send_parts(
        participant.client, participant.reference, body["masterId"], body["key"], upload_id, data
    )
    complete(
        participant.client, participant.reference, body["masterId"], body["key"], upload_id, parts
    )
    return body["masterId"], lambda sha=None: finish(
        participant.client,
        participant.reference,
        body["masterId"],
        sha or hashlib.sha256(data).hexdigest(),
    )


def test_alter_master_bleibt_bis_der_neue_angenommen_ist(participant, storage_dir):
    old = participant.upload(fits())
    master_id, finish_it = upload_replacement(participant, old, other_data())
    assert Master.objects.filter(pk=old.pk).exists()
    assert (storage_dir / "objects" / old.key).exists()

    assert finish_it().json()["state"] == "accepted"
    assert not Master.objects.filter(pk=old.pk).exists()
    assert not (storage_dir / "objects" / old.key).exists()
    new = Master.objects.get(public_id=master_id)
    assert new.state == Master.State.ACCEPTED
    assert (storage_dir / "objects" / new.key).exists()
    assert list(participant.submission.masters.all()) == [new]


def test_abgelehnter_ersatz_laesst_den_alten_bestehen(participant, storage_dir):
    old = participant.upload(fits())
    _, finish_it = upload_replacement(participant, old, b"kein fits" * 1000, lying=True)
    assert finish_it().json()["state"] == "rejected"
    old.refresh_from_db()
    assert old.state == Master.State.ACCEPTED
    assert (storage_dir / "objects" / old.key).exists()


def test_dieselbe_datei_wird_als_dublette_abgelehnt_und_alter_bleibt(participant):
    data = fits()
    old = participant.upload(data)
    _, finish_it = upload_replacement(participant, old, data)
    assert finish_it().json()["state"] == "rejected"
    assert Master.objects.filter(pk=old.pk, state=Master.State.ACCEPTED).exists()


def test_abbrechen_laesst_den_alten_bestehen(participant):
    old = participant.upload(fits())
    master_id = start_replacement(participant, old, other_data()).json()["masterId"]
    participant.client.post(f"/submission/{participant.reference}/master/{master_id}/abbrechen/")
    assert Master.objects.filter(pk=old.pk, state=Master.State.ACCEPTED).exists()


def test_ersatz_hat_den_kanal_des_alten_masters(participant):
    old = participant.upload(fits(), channel="Ha")
    data = other_data()
    master_id = start_replacement(participant, old, data, channel="L").json()["masterId"]
    assert Master.objects.get(public_id=master_id).channel == "Ha"


def test_ersetzen_ohne_ersetzen_ist_normales_hochladen(participant):
    participant.upload(fits(), channel="L")
    participant.upload(other_data(), channel="R", filename="r.fits")
    assert participant.submission.masters.count() == 2


@pytest.mark.parametrize("bad", ["kein-uuid", 5, "00000000-0000-0000-0000-000000000000"])
def test_unbekannter_zu_ersetzender_master(participant, bad):
    old = participant.upload(fits())
    response = start_replacement(participant, old, other_data(), replaces=bad)
    assert response.status_code == 400


def test_fremder_master_laesst_sich_nicht_ersetzen(participant, another):
    theirs = another().upload(fits())
    response = start_replacement(participant, theirs, other_data())
    assert response.status_code == 400
    assert Master.objects.filter(pk=theirs.pk).exists()


def test_nur_angenommene_master_lassen_sich_ersetzen(participant):
    old = participant.upload(fits())
    first = start_replacement(participant, old, other_data(2)).json()
    assert first["masterId"]
    # der laufende Ersatz selbst ist noch im Upload
    response = start_replacement(participant, old, other_data(3), replaces=first["masterId"])
    assert response.status_code == 400


def test_quote_zaehlt_nur_die_differenz(participant, campaign):
    old = participant.upload(fits())
    campaign.quota = 3 * len(fits()) // 2 + 200  # nur 1,5 Master passen
    campaign.save()
    big = fits() + b"\0" * 2880
    assert (
        start(
            participant.client, participant.reference, size=len(big), filename="x.fits"
        ).status_code
        == 400
    )
    assert start_replacement(participant, old, big).status_code == 201


def test_ersetzen_ueber_die_quote_hinaus_scheitert(participant, campaign):
    old = participant.upload(fits())
    campaign.quota = len(fits()) + 100
    campaign.save()
    big = fits() + b"\0" * 2880 * 2
    response = start_replacement(participant, old, big)
    assert response.status_code == 400
    assert "Quote" in response.json()["error"]


def test_gesamtgrenze_zaehlt_nur_die_differenz(participant, campaign):
    old = participant.upload(fits())
    campaign.global_cap = len(fits()) + 100
    campaign.save()
    same_size = fits(keywords=[("OBJECT", "M2", "")])
    assert start_replacement(participant, old, same_size).status_code == 201


def test_dubletten_des_alten_zeigen_danach_auf_den_naechsten(participant, another):
    data = fits()
    old = participant.upload(data)
    duplicate = another().upload(data)
    assert duplicate.duplicate_of_id == old.pk
    _, finish_it = upload_replacement(participant, old, other_data())
    finish_it()
    duplicate.refresh_from_db()
    assert duplicate.duplicate_of is None


def test_protokoll_nennt_das_ersetzen(participant):
    old = participant.upload(fits())
    _, finish_it = upload_replacement(participant, old, other_data())
    finish_it()
    messages = [e.change_message for e in LogEntry.objects.all()]
    assert any("ersetzt durch" in m and "(durch Teilnehmende)" in m for m in messages)


def test_zweite_fertigmeldung_aendert_nichts(participant):
    old = participant.upload(fits())
    _, finish_it = upload_replacement(participant, old, other_data())
    finish_it()
    assert finish_it().json()["state"] == "accepted"
    assert participant.submission.masters.count() == 1


def test_nach_ende_der_aktion_kein_ersetzen(participant, campaign):
    old = participant.upload(fits())
    end_action(campaign)
    assert start_replacement(participant, old, other_data()).status_code == 400


def test_seite_bietet_ersetzen_an(participant):
    old = participant.upload(fits())
    page = participant.page()
    assert f'data-replace="{old.public_id}"' in page
    assert "Ersetzen" in page


def test_seite_bietet_ersetzen_nach_ende_nicht_an(participant, campaign):
    old = participant.upload(fits())
    end_action(campaign)
    assert f'data-replace="{old.public_id}"' not in participant.page()


def test_zweiter_ersatz_fuer_denselben_master_waehrend_der_erste_laeuft(participant):
    old = participant.upload(fits())
    assert start_replacement(participant, old, other_data(2)).status_code == 201
    response = start_replacement(participant, old, other_data(3))
    assert response.status_code == 400
    assert "Ersatz-Upload" in response.json()["error"]


def test_seite_bietet_ersetzen_bei_laufendem_ersatz_nicht_an(participant):
    """Der Knopf fehlt, solange ein Ersatz läuft: `start` würde ihn ablehnen (#198)."""
    old = participant.upload(fits())
    assert start_replacement(participant, old, other_data(2)).status_code == 201
    assert f'data-replace="{old.public_id}"' not in participant.page()


def test_seite_bietet_ersetzen_nach_aufgegebenem_ersatz_wieder_an(participant):
    old = participant.upload(fits())
    master_id = start_replacement(participant, old, other_data(2)).json()["masterId"]
    Master.objects.filter(public_id=master_id).update(created_at=timezone.now() - timedelta(days=8))
    assert f'data-replace="{old.public_id}"' in participant.page()
    assert start_replacement(participant, old, other_data(3)).status_code == 201
