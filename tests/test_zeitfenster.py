"""Die zentrale Regel für das Zeitfenster der Aktion (Ticket #10, #150)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from submissions import window
from submissions.models import Campaign
from submissions.window import Action, Stage

START = datetime(2027, 3, 1, tzinfo=UTC)
END = datetime(2027, 4, 1, tzinfo=UTC)
GRACE = timedelta(hours=6)
SECOND = timedelta(seconds=1)
EXPORTED_AT = END + GRACE + timedelta(days=2)


@pytest.fixture
def aktion():
    return Campaign(object_name="M 101", starts_at=START, ends_at=END, quota=1, global_cap=1)


@pytest.fixture
def exportiert(aktion):
    aktion.exported_at = EXPORTED_AT
    return aktion


@pytest.mark.parametrize(
    ("now", "stage"),
    [
        (START - SECOND, Stage.BEFORE),
        (START, Stage.OPEN),
        (END - SECOND, Stage.OPEN),
        (END, Stage.GRACE),
        (END + GRACE - SECOND, Stage.GRACE),
        (END + GRACE, Stage.CLOSED),
    ],
)
def test_stufen_und_grenzen(aktion, now, stage):
    assert window.stage(aktion, now) is stage


def test_nachfrist_kommt_aus_der_aktion(aktion):
    aktion.grace_period = timedelta(hours=1)
    assert window.stage(aktion, END + timedelta(hours=1)) is Stage.CLOSED


def test_ohne_aktion_ist_alles_geschlossen():
    assert window.stage(None) is Stage.CLOSED


def test_nach_dem_export_ist_die_aktion_eingefroren_bis_zur_loeschung(exportiert):
    assert window.stage(exportiert, EXPORTED_AT) is Stage.EXPORTED
    assert window.stage(exportiert, exportiert.deletes_at - SECOND) is Stage.EXPORTED
    assert window.stage(exportiert, exportiert.deletes_at) is Stage.EXPIRED
    exportiert.data_deleted_at = exportiert.deletes_at + SECOND
    assert window.stage(exportiert, exportiert.deletes_at) is Stage.DELETED


# Je Handlung die Stufen, in denen sie geht.
ERLAUBT = {
    Action.START_UPLOAD: {Stage.OPEN},
    Action.CONTINUE_UPLOAD: {Stage.OPEN, Stage.GRACE},
    Action.PARTICIPANT_CHANGE: {Stage.OPEN},
    Action.OPERATOR_CORRECT: {Stage.BEFORE, Stage.OPEN, Stage.GRACE, Stage.CLOSED},
    Action.FINALIZE: {Stage.CLOSED},
    Action.LINKS: {Stage.EXPORTED},
}


def aktion_in(stage: Stage, base: Campaign) -> tuple[Campaign, datetime]:
    """Die Aktion und ein `now`, zu dem sie in `stage` steht."""
    base.exported_at = None
    base.data_deleted_at = None
    now = {
        Stage.BEFORE: START - SECOND,
        Stage.OPEN: START,
        Stage.GRACE: END,
        Stage.CLOSED: END + GRACE,
    }.get(stage)
    if now is not None:
        return base, now
    base.exported_at = EXPORTED_AT
    if stage is Stage.EXPORTED:
        return base, EXPORTED_AT
    if stage is Stage.EXPIRED:
        return base, base.deletes_at
    base.data_deleted_at = base.deletes_at
    return base, base.deletes_at


@pytest.mark.parametrize("action", list(Action))
@pytest.mark.parametrize("stage", list(Stage))
def test_tabelle_der_handlungen(aktion, action, stage):
    campaign, now = aktion_in(stage, aktion)
    assert window.stage(campaign, now) is stage
    erlaubt = stage in ERLAUBT[action]
    assert window.allowed(action, campaign=campaign, now=now) is erlaubt
    reason = window.refusal(action, campaign=campaign, now=now)
    assert (reason is None) is erlaubt
    if erlaubt:
        window.require(action, campaign=campaign, now=now)
    else:
        with pytest.raises(window.NotAllowed) as error:
            window.require(action, campaign=campaign, now=now)
        assert error.value.reason == reason


def test_eine_gelöschte_submission_sperrt_die_handlungen_der_teilnehmenden(aktion):
    gelöscht = SimpleNamespace(is_deleted=True)
    now = START
    assert window.allowed(Action.PARTICIPANT_CHANGE, campaign=aktion, now=now)
    assert not window.allowed(
        Action.PARTICIPANT_CHANGE, campaign=aktion, submission=gelöscht, now=now
    )


def test_der_grund_des_endgültigen_exports_nennt_das_ende(aktion):
    reason = window.refusal(Action.FINALIZE, campaign=aktion, now=START)
    assert "01.04.2027" in reason or "02.04.2027" in reason
