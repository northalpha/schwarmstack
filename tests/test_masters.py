"""Lebenszyklus eines Masters direkt am Interface von `masters`, ohne HTTP.

Hier stehen die Regeln, die früher am Aufrufer hingen: Ersetzen schließt `finish` selbst ab, und
beim Löschen wird eine Dublette zum neuen Original.
"""

import hashlib
from datetime import timedelta

import pytest
from django.contrib.admin.models import LogEntry
from django.utils import timezone
from files import fits
from uploads_helper import plausible_head

from storage import get_storage
from submissions import masters
from submissions.models import Master
from submissions.protokoll import PARTICIPANT

pytestmark = pytest.mark.django_db


def _uploaded(submission, data, **start):
    """Ein Master, dessen Datei im Speicher liegt, wie nach dem Upload durch den Browser.

    Beim Start ein gültiger Anfang (`plausible_head`): Die Prüfung macht hier `finish`."""
    head = plausible_head("L", "neu.fits", len(data))
    master, _ = masters.start(
        submission, channel="L", filename="neu.fits", size=len(data), head=head, **start
    )
    get_storage().put_bytes(master.key, data, "application/octet-stream")
    return master


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def test_finish_schliesst_das_ersetzen_selbst_ab(participant):
    old = participant.upload(fits())
    data = fits(keywords=[("OBJECT", "M2", "")])
    new = _uploaded(participant.submission, data, replaces=str(old.public_id))

    masters.finish(new, sha256=_sha(data))

    assert Master.objects.get(pk=new.pk).state == Master.State.ACCEPTED
    assert not Master.objects.filter(pk=old.pk).exists()
    assert get_storage().size(old.key) is None
    assert LogEntry.objects.filter(change_message__contains="ersetzt durch").exists()


def test_wiederholtes_finish_holt_ein_offenes_ersetzen_nach(participant):
    """Brach der erste Aufruf nach der Annahme ab, löscht der zweite den alten Master noch."""
    old = participant.upload(fits())
    data = fits(keywords=[("OBJECT", "M2", "")])
    new = _uploaded(participant.submission, data, replaces=str(old.public_id))
    Master.objects.filter(pk=new.pk).update(state=Master.State.ACCEPTED)
    new.refresh_from_db()

    masters.finish(new, sha256=_sha(data))

    assert not Master.objects.filter(pk=old.pk).exists()


def test_abgelehnter_ersatz_laesst_den_alten_master_stehen(participant):
    old = participant.upload(fits())
    new = _uploaded(participant.submission, b"keine fits-datei" * 500, replaces=str(old.public_id))

    masters.finish(new, sha256=_sha(b"keine fits-datei" * 500))

    assert Master.objects.get(pk=new.pk).state == Master.State.REJECTED
    assert Master.objects.filter(pk=old.pk).exists()


def test_loeschen_macht_die_frueheste_dublette_zum_original(participant, another):
    data = fits()
    original = participant.upload(data)
    second = another().upload(data)
    third = another().upload(data)
    assert second.duplicate_of == original and third.duplicate_of == original

    masters.delete(original, actor=PARTICIPANT)

    second.refresh_from_db()
    third.refresh_from_db()
    assert second.duplicate_of is None
    assert third.duplicate_of == second


def test_delete_all_fragt_kein_zeitfenster_und_raeumt_auch_master_ohne_datei(participant, campaign):
    accepted = participant.upload(fits())
    rejected = _uploaded(participant.submission, b"keine fits-datei" * 500)
    masters.finish(rejected, sha256=_sha(b"keine fits-datei" * 500))
    campaign.starts_at = timezone.now() - timedelta(days=60)
    campaign.ends_at = timezone.now() - timedelta(days=10)
    campaign.save()

    masters.delete_all(participant.submission.masters.all())

    assert not Master.objects.filter(pk__in=[accepted.pk, rejected.pk]).exists()
    assert get_storage().size(accepted.key) is None
