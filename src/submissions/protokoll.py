"""Akteur und Protokoll: wer eine Änderung macht und wie sie im Protokoll steht (ADR 0002).

Eigenes Modul, damit `services` und `masters` beide darauf bauen, ohne einander zu importieren.
"""

import json
from dataclasses import dataclass

from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType

from . import window
from .models import Submission

# Reservierter, nicht anmeldbarer Benutzer für das Protokoll bei Änderungen durch Teilnehmende.
PARTICIPANT_USERNAME = "teilnehmende"


@dataclass(frozen=True)
class Participant:
    """Rollenmarke „Teilnehmende“. Bewusst ohne Felder: Teilnehmende haben kein Konto und keinen
    Token, das Protokoll nennt nie eine Person (ADR 0002)."""

    deleted_by = Submission.DeletedBy.PARTICIPANT


@dataclass(frozen=True)
class Operator:
    """Eine Betreiberin oder ein Betreiber; `user` steht im Protokoll."""

    user: object

    deleted_by = Submission.DeletedBy.OPERATOR


Actor = Participant | Operator
PARTICIPANT = Participant()


def change_refusal(actor: Actor, submission: Submission | None = None) -> str | None:
    """Warum `actor` jetzt nicht ändern darf, oder None: Teilnehmende ändern nur bis zum Ende
    der Aktion, Betreiber bis zum endgültigen Export."""
    if isinstance(actor, Participant):
        return window.refusal(window.Action.PARTICIPANT_CHANGE, submission=submission)
    return window.refusal(window.Action.OPERATOR_CORRECT)


def require_change(actor: Actor, submission: Submission | None = None) -> None:
    """Wie `change_refusal`, wirft aber `window.NotAllowed`."""
    if reason := change_refusal(actor, submission):
        raise window.NotAllowed(reason)


def require_deletion(actor: Actor, submission: Submission) -> None:
    """Löschen (Submission, Equipment-Foto): Teilnehmende nur bis zum Ende der Aktion
    (`window.NotAllowed`); Betreiber immer, nach dem endgültigen Export ist es ein Nachtrag
    (ADR 0008)."""
    if isinstance(actor, Participant):
        window.require(window.Action.PARTICIPANT_CHANGE, submission=submission)


def log(actor: Actor, obj, message: str | list, *, added: bool = False) -> None:
    """Protokolleintrag zu einer Änderung. Betreiber stehen mit ihrem Konto drin; für Teilnehmende
    gibt es einen reservierten, gesperrten Benutzer „teilnehmende“ ohne Passwort, der nicht
    anmeldbar ist (das `LogEntry` verlangt einen Benutzer), und die Meldung nennt sie.

    `message` ist Text, oder die Liste, die Djangos Admin für ein Formular baut; `added` vermerkt
    das Anlegen statt einer Änderung."""
    if isinstance(message, list):
        message = json.dumps(message)
    if isinstance(actor, Operator):
        user = actor.user
    else:
        user_model = get_user_model()
        user, created = user_model.objects.get_or_create(
            **{user_model.USERNAME_FIELD: PARTICIPANT_USERNAME}, defaults={"is_active": False}
        )
        if created:
            user.set_unusable_password()
            user.save(update_fields=["password"])
        message = f"{message} (durch Teilnehmende)"
    LogEntry.objects.create(
        user=user,
        content_type=ContentType.objects.get_for_model(type(obj)),
        object_id=str(obj.pk),
        object_repr=str(obj),
        action_flag=ADDITION if added else CHANGE,
        change_message=message,
    )
