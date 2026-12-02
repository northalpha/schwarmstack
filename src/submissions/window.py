"""Das Zeitfenster der Aktion: die eine Stelle, die entscheidet, ob etwas jetzt erlaubt ist.

Aus der Aktion und einem übergebenen `now` entsteht einmal die ganze Leiter (`Stage`): davor,
offen, Nachfrist, geschlossen, exportiert, Löschfrist abgelaufen, Daten gelöscht. Die Tabelle
`_REFUSALS` sagt je Handlung (`Action`), in welcher Stufe sie nicht geht und warum (ADR 0002,
ADR 0008). Die Operationen in `services` und `masters` fragen hier innerhalb ihrer Transaktion
(`require`, wirft `NotAllowed`); Views, Admin, API und Templates fragen nach Grund
(`refusal`) oder Wahrheitswert (`allowed`).

Nicht hier: Widerruf und Löschung durch Betreiber. Sie gehen immer, nach dem endgültigen
Export als Nachtrag (`is_frozen`).
"""

import enum
from datetime import datetime

from django.utils import timezone


class Stage(enum.Enum):
    """Wo die Aktion jetzt auf der Zeitleiter steht."""

    BEFORE = "vor Beginn"
    OPEN = "laufend"
    GRACE = "in der Nachfrist"
    CLOSED = "schreibgeschützt"
    EXPORTED = "endgültig exportiert"
    EXPIRED = "Löschfrist abgelaufen"
    DELETED = "Daten gelöscht"


class Action(enum.Enum):
    START_UPLOAD = "neuen Upload beginnen"
    CONTINUE_UPLOAD = "begonnenen Upload fortsetzen, abschließen oder abbrechen"
    PARTICIPANT_CHANGE = "Teilnehmende ändern oder löschen etwas"
    OPERATOR_CORRECT = "Betreiber ändern Angaben oder löschen Master"
    FINALIZE = "endgültiger Export"
    LINKS = "Download-Links ausstellen"


class NotAllowed(Exception):
    """Die Handlung ist jetzt nicht erlaubt; `reason` sagt, warum."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


_NOT_STARTED = "Die Aktion hat noch nicht begonnen."
_READ_ONLY = "Die Aktion ist vorbei, deine Submission ist schreibgeschützt."
_FROZEN = "Nach dem endgültigen Export ist alles eingefroren."
_EXPORTED = "Der endgültige Export wurde bereits ausgelöst."
_NOT_YET = (
    "Den endgültigen Export gibt es erst nach Ende der Aktion plus Nachfrist "
    "({closes_at:%d.%m.%Y %H:%M})."
)
_AFTER_EXPORT = (Stage.EXPORTED, Stage.EXPIRED, Stage.DELETED)

# Je Handlung: die Stufen, in denen sie nicht geht, mit Grund. Fehlt eine Stufe, geht sie.
_REFUSALS: dict[Action, dict[Stage, str]] = {
    Action.START_UPLOAD: {
        Stage.BEFORE: _NOT_STARTED,
        Stage.GRACE: (
            "Die Aktion ist beendet. Neue Uploads sind nicht mehr möglich, "
            "begonnene kannst du in der Nachfrist noch abschließen."
        ),
        **dict.fromkeys((Stage.CLOSED, *_AFTER_EXPORT), _READ_ONLY),
    },
    Action.CONTINUE_UPLOAD: {
        Stage.BEFORE: _NOT_STARTED,
        **dict.fromkeys((Stage.CLOSED, *_AFTER_EXPORT), _READ_ONLY),
    },
    # Master und Submission löschen und Angaben ändern nur bis zum Ende der Aktion (ADR 0002).
    Action.PARTICIPANT_CHANGE: {
        Stage.BEFORE: _NOT_STARTED,
        **dict.fromkeys(
            (Stage.GRACE, Stage.CLOSED, *_AFTER_EXPORT),
            "Die Aktion ist beendet. Deine Submission kannst du nicht mehr ändern.",
        ),
    },
    # Betreiber korrigieren bis zum endgültigen Export; danach müssen Manifest und Speicher
    # übereinstimmen (ADR 0008).
    Action.OPERATOR_CORRECT: dict.fromkeys(_AFTER_EXPORT, _FROZEN),
    Action.FINALIZE: {
        **dict.fromkeys((Stage.BEFORE, Stage.OPEN, Stage.GRACE), _NOT_YET),
        **dict.fromkeys(_AFTER_EXPORT, _EXPORTED),
    },
    Action.LINKS: {
        **dict.fromkeys(
            (Stage.BEFORE, Stage.OPEN, Stage.GRACE, Stage.CLOSED, Stage.EXPIRED, Stage.DELETED),
            "Links gibt es nur nach dem endgültigen Export bis zur Löschung.",
        ),
    },
}


def stage(campaign, now: datetime | None = None) -> Stage:
    """Die Stufe der Aktion zum Zeitpunkt `now`; ohne eingerichtete Aktion ist alles geschlossen."""
    if campaign is None:
        return Stage.CLOSED
    if campaign.data_deleted_at is not None:
        return Stage.DELETED
    now = now or timezone.now()
    if campaign.exported_at is not None:
        return Stage.EXPIRED if now >= campaign.deletes_at else Stage.EXPORTED
    if now < campaign.starts_at:
        return Stage.BEFORE
    if now < campaign.ends_at:
        return Stage.OPEN
    if now < campaign.closes_at:
        return Stage.GRACE
    return Stage.CLOSED


def current(now: datetime | None = None) -> Stage:
    """Die Stufe der eingerichteten Aktion jetzt."""
    from .models import Campaign

    return stage(Campaign.current(), now)


def is_frozen(campaign, now: datetime | None = None) -> bool:
    """Ob der endgültige Export alles eingefroren hat; Widerruf und Löschung sind dann Nachtrag."""
    return stage(campaign, now) in _AFTER_EXPORT


def refusal(
    action: Action, *, campaign=..., submission=None, now: datetime | None = None
) -> str | None:
    """Warum die Handlung jetzt nicht geht, oder None, wenn sie geht.

    Ohne `campaign` gilt die eingerichtete Aktion. Eine gelöschte `submission` sperrt alle
    Handlungen der Teilnehmenden.
    """
    if campaign is ...:
        from .models import Campaign

        campaign = Campaign.current()
    if action is Action.PARTICIPANT_CHANGE and submission is not None and submission.is_deleted:
        return "Diese Submission wurde gelöscht."
    reason = _REFUSALS[action].get(stage(campaign, now))
    if reason and campaign is not None:
        reason = reason.format(closes_at=timezone.localtime(campaign.closes_at))
    return reason


def allowed(action: Action, **kwargs) -> bool:
    return refusal(action, **kwargs) is None


def require(action: Action, **kwargs) -> None:
    """Wirft `NotAllowed`, wenn die Handlung jetzt nicht geht."""
    if reason := refusal(action, **kwargs):
        raise NotAllowed(reason)
