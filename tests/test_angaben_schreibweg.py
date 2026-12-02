"""Ein Schreibweg für die Angaben: `services.update_details` hält die Regel zur Namensnennung
(Issue #152)."""

import json

import pytest
from django.contrib.admin.models import LogEntry
from files import fits
from uploads_helper import Participant

from submissions import protokoll, services
from submissions.ablage import sidecar
from submissions.models import Consent, Submission

pytestmark = pytest.mark.django_db

PARTICIPANT = protokoll.PARTICIPANT


@pytest.fixture
def anonymous(campaign, valid_form, storage_dir):
    form = {k: v for k, v in valid_form.items() if k != "consent_publish_credit"}
    del form["credit_name"]
    return Participant(form)


def current(participant):
    return Submission.objects.get(pk=participant.submission.pk)


def sidecar_of(storage_dir, master):
    return json.loads((storage_dir / "objects" / master.sidecar_key).read_text())


def test_aendert_setup_und_namen_und_schreibt_begleitdateien(participant, storage_dir):
    master = participant.upload(fits())
    changed = services.update_details(
        participant.submission, actor=PARTICIPANT, setup_description="Newton", credit_name="Ada S."
    )
    assert changed
    assert current(participant).credit_name == "Ada S."
    assert sidecar_of(storage_dir, master)["credit_name"] == "Ada S."


def test_ohne_aenderung_wird_nichts_vermerkt(participant):
    before = LogEntry.objects.count()
    changed = services.update_details(
        participant.submission,
        actor=PARTICIPANT,
        setup_description=participant.submission.setup_description,
        credit_name=participant.submission.credit_name,
    )
    assert not changed
    assert LogEntry.objects.count() == before


def test_widerruf_loescht_den_namen_und_verwirft_den_getippten(participant, storage_dir):
    master = participant.upload(fits())
    services.update_details(
        participant.submission,
        actor=PARTICIPANT,
        setup_description="Newton",
        credit_name="Neuer Name",
        revoke_credit=True,
    )
    submission = current(participant)
    assert submission.credit_name == ""
    assert submission.setup_description == "Newton"
    assert submission.consents.get(kind=Consent.Kind.PUBLISH_CREDIT).revoked_at is not None
    assert sidecar_of(storage_dir, master)["credit_name"] is None


def test_ohne_einwilligung_wird_ein_name_verworfen(anonymous):
    services.update_details(
        anonymous.submission, actor=PARTICIPANT, setup_description="Neu", credit_name="Ada"
    )
    submission = current(anonymous)
    assert submission.credit_name == ""
    assert submission.setup_description == "Neu"


def test_betreiber_aendern_und_stehen_im_protokoll(participant, operator):
    services.update_details(
        participant.submission,
        actor=protokoll.Operator(operator),
        setup_description="Korrigiert",
        credit_name="Ada Korrigiert",
    )
    assert current(participant).credit_name == "Ada Korrigiert"
    entry = LogEntry.objects.filter(object_id=str(participant.submission.pk)).latest("pk")
    assert entry.user == operator
    assert "Angaben geändert" in entry.change_message


def test_begleitdatei_vertraut_dem_namen(participant, storage_dir):
    """Der Name steht nur bei Einwilligung in der Datenbank; die Begleitdatei fragt nicht nach."""
    master = participant.upload(fits())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Submission, "publishes_credit", property(lambda self: 1 / 0))
        assert sidecar(master)["credit_name"] == "Ada Sternguck"


def test_migration_macht_altbestand_ohne_einwilligung_anonym(participant, anonymous):
    import importlib

    from django.apps import apps

    Submission.objects.filter(pk=anonymous.submission.pk).update(credit_name="Altlast")
    migration = importlib.import_module(
        "submissions.migrations.0014_namensnennung_nur_mit_einwilligung"
    )
    migration.clear_credit_without_consent(apps, None)
    assert current(anonymous).credit_name == ""
    assert current(participant).credit_name == "Ada Sternguck"
