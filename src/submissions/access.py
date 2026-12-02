"""Zugang zur Submission nur aus dem Browser, in dem sie angelegt wurde (ADR 0002).

Das Cookie ist signiert und enthält die Submission-IDs dieses Browsers.
"""

from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

# Name bleibt trotz Umbenennung (Issue #66): Ein neuer Name sperrte Teilnehmende aus ihren
# bestehenden Submissions aus, denn ohne das Cookie gibt es keinen Zugang.
COOKIE_NAME = "schwarmstack_abgaben"
_SALT = "submissions.access"
# Ein Browser kann höchstens so viele Submissions halten (ADR 0002).
MAX_PER_BROWSER = 3
# Puffer über Ende der Aktion plus Nachfrist hinaus, damit die Submission danach noch ansehbar ist.
_EXTRA = 30 * 86400


def references(request) -> list[str]:
    value = request.get_signed_cookie(COOKIE_NAME, default=None, salt=_SALT)
    if not value:
        return []
    return [r for r in value.split(",") if r]


def grant(response, request, reference: str, campaign) -> None:
    refs = references(request)
    if reference not in refs:
        refs.append(reference)
    until = campaign.closes_at
    max_age = max(int((until - timezone.now()).total_seconds()), 0) + _EXTRA
    response.set_signed_cookie(
        COOKIE_NAME,
        ",".join(refs),
        salt=_SALT,
        max_age=max_age,
        httponly=True,
        secure=settings.SUBMISSION_COOKIE_SECURE,
        samesite="Lax",
    )


def has_room(held: int) -> bool:
    """`held` zählt nur bestehende Submissions: Gelöschte bleiben im Cookie, belegen aber
    keinen Platz."""
    return held < MAX_PER_BROWSER


def own_submission(request, reference: str):
    """Die Submission dieses Browsers zur Submission-ID, sonst `Http404`. Eine zusammengeführte
    Quelle ist nur Alias: Es kommt ihr Ziel zurück."""
    from .models import Submission  # noqa: PLC0415

    if not may_access(request, reference):
        raise Http404
    submission = get_object_or_404(Submission, reference=reference)
    return submission.merged_into or submission


def may_access(request, reference: str) -> bool:
    """Ob dieser Browser die Submission sehen darf: ihre ID steht im Cookie, oder die einer
    Quelle, die in sie zusammengeführt wurde (Ticket #31)."""
    from .models import Submission  # noqa: PLC0415

    refs = references(request)
    return (
        reference in refs
        or Submission.objects.filter(reference__in=refs, merged_into__reference=reference).exists()
    )
