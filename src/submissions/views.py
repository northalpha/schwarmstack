from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponsePermanentRedirect
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from . import (
    access,
    delivery,
    einwilligung,
    handlungen,
    header,
    masters,
    privacy,
    uploads,
    window,
)
from .forms import CreditForm, DetailsForm, PhotoForm, SubmissionForm
from .models import Campaign, Master, Submission
from .protokoll import PARTICIPANT, require_change
from .services import create_submission


def _refused_as_unchangeable(view):
    """Fängt ab, wenn eine Handlung nicht geht: `NotAllowed` (etwa weil die Aktion zwischen
    Seitenaufruf und Absenden endet) mit dem Grund als Meldung, `Gegenstandslos` (kein Foto,
    schon erteilt, …) still zurück zur Submission-Seite."""

    @wraps(view)
    def wrapper(request, reference, *args, **kwargs):
        try:
            return view(request, reference, *args, **kwargs)
        except window.NotAllowed as exc:
            return _not_changeable(request, access.own_submission(request, reference), exc.reason)
        except handlungen.Gegenstandslos:
            return redirect("submission", access.own_submission(request, reference).reference)

    return wrapper


@require_http_methods(["GET", "POST"])
def entry(request):
    """Einstieg über den Link der Projektwebsite: zur eigenen Submission oder zum Formular."""
    existing = _held(request)
    if request.method == "GET" and existing and Campaign.current() is not None:
        return redirect("submission", existing[0].reference)
    return new_submission(request)


@require_http_methods(["GET", "POST"])
def new_submission(request):
    campaign = Campaign.current()
    if campaign is None:
        return render(request, "submissions/not_ready.html", status=503)

    stage = window.stage(campaign)
    context = {
        "campaign": campaign,
        "before_start": stage is window.Stage.BEFORE,
        "own": _own(request),
    }
    if not window.allowed(window.Action.START_UPLOAD, campaign=campaign):
        return render(request, "submissions/closed.html", context)
    if not access.has_room(len(_held(request))):
        context["max_per_browser"] = access.MAX_PER_BROWSER
        return render(request, "submissions/limit.html", context)

    form = SubmissionForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        submission = create_submission(
            credit_name=form.cleaned_data["credit_name"],
            setup_description=form.cleaned_data["setup_description"],
            publish_credit=form.cleaned_data["consent_publish_credit"],
            photo=form.photo,
            photo_consent=form.cleaned_data["consent_equipment_photo"],
        )
        if form.cleaned_data["credit_name"] and not submission.credit_name:
            messages.info(
                request,
                "Deinen Namen haben wir nicht gespeichert: Ohne Häkchen bei der Namensnennung "
                "trägst du anonym bei.",
            )
        response = redirect("submission", submission.reference)
        access.grant(response, request, submission.reference, campaign)
        return response
    context["privacy_version"] = settings.CONSENT_TEXT_VERSION
    return render(request, "submissions/entry.html", {**context, "form": form})


@require_http_methods(["GET"])
def privacy_notice(request, version=None):
    """Datenschutzhinweis in der aktuellen oder einer früheren Fassung."""
    current = settings.CONSENT_TEXT_VERSION
    version = version or current
    name = privacy.template_name(version)
    if name is None:
        raise Http404
    if privacy.missing_details():
        # Lieber kein Hinweis als einer mit leeren Stellen (ADR 0011); der Admin warnt.
        return render(request, "submissions/datenschutz/unvollstaendig.html", status=503)
    return render(request, name, {"version": version, "current": current, **privacy.context()})


@require_http_methods(["GET"])
def submission(request, reference):
    submission = access.own_submission(request, reference)
    if submission.reference != reference:  # alte Submission-ID einer zusammengeführten Submission
        return redirect("submission", submission.reference)
    campaign = Campaign.current()
    stage = window.stage(campaign)
    overview = uploads.overview(submission)
    can_add = window.allowed(window.Action.START_UPLOAD, campaign=campaign) and access.has_room(
        len(_held(request))
    )
    return render(
        request,
        "submissions/submission.html",
        {
            "campaign": campaign,
            "submission": submission,
            "own": _own(request),
            "can_add": can_add,
            "overview": overview,
            "stage": stage.name.lower(),
            "show_uploader": overview.show_uploader,
            "may_start": overview.may_start,
            "may_change": overview.can_change,
            "may_revoke": handlungen.WIDERRUF.erlaubt(
                PARTICIPANT, handlungen.WIDERRUF.einwilligung_der_teilnehmenden(submission)
            ),
            "may_grant": handlungen.NAMENSNENNUNG_ERLAUBEN.erlaubt(PARTICIPANT, submission),
            "used": overview.used,
            "quota": overview.quota,
            "percent": overview.percent,
            "max_master_size": campaign.max_master_size if campaign else 0,
            "min_part_size": masters.MIN_PART_SIZE,
            "max_parts": masters.MAX_PARTS,
            "head_bytes": header.HEAD_BYTES,
            "channels": Master.Channel.choices,
            "privacy_version": settings.CONSENT_TEXT_VERSION,
        },
    )


@require_http_methods(["GET", "POST"])
@_refused_as_unchangeable
def change_details(request, reference):
    submission = access.own_submission(request, reference)
    handlungen.ANGABEN_AENDERN.pruefen(PARTICIPANT, submission)
    initial = {
        "setup_description": submission.setup_description,
        "credit_name": submission.credit_name,
    }
    form = DetailsForm(request.POST or None, initial=initial, submission=submission)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        meldung = handlungen.ANGABEN_AENDERN.ausfuehren(
            PARTICIPANT,
            submission,
            setup_description=data["setup_description"],
            credit_name=data.get("credit_name"),
            revoke_credit=bool(data.get("revoke_credit")),
        )
        messages.info(request, meldung)
        return redirect("submission", submission.reference)
    context = {"submission": submission, "form": form}
    if submission.photo is None:
        context["photo_form"] = PhotoForm(submission=submission)
    return render(request, "submissions/details.html", context)


@require_http_methods(["GET", "POST"])
@_refused_as_unchangeable
def change_photo(request, reference):
    """Equipment-Foto hinzufügen oder ersetzen, unabhängig von den übrigen Angaben (Ticket #82)."""
    submission = access.own_submission(request, reference)
    handlungen.FOTO_HINZUFUEGEN.pruefen(PARTICIPANT, submission)
    form = PhotoForm(request.POST or None, request.FILES or None, submission=submission)
    if request.method == "POST" and form.is_valid():
        try:
            meldung = handlungen.FOTO_HINZUFUEGEN.ausfuehren(
                PARTICIPANT,
                submission,
                photo=form.photo,
                consent_given=form.cleaned_data.get("consent_equipment_photo", False),
            )
        except einwilligung.PhotoConsentMissing:  # die Fassung des Hinweistextes wechselte eben
            form.add_error("consent_equipment_photo", "Bitte erteile die Einwilligung erneut.")
        else:
            messages.info(request, meldung)
            return redirect("submission", submission.reference)
    return render(request, "submissions/photo.html", {"submission": submission, "form": form})


@require_http_methods(["GET", "POST"])
@_refused_as_unchangeable
def delete_photo(request, reference):
    submission = access.own_submission(request, reference)
    return _rueckfrage(request, submission, handlungen.FOTO_LOESCHEN, submission)


@require_http_methods(["GET"])
def photo(request, reference):
    """Das bereinigte Foto in voller Größe; es gibt es nur über die App, nie über S3-Links."""
    return _serve_photo(request, reference, thumbnail=False)


@require_http_methods(["GET"])
def photo_thumbnail(request, reference):
    return _serve_photo(request, reference, thumbnail=True)


def _serve_photo(request, reference, *, thumbnail):
    submission = access.own_submission(request, reference)
    return delivery.photo_response(submission, thumbnail=thumbnail)


@require_http_methods(["GET", "POST"])
@_refused_as_unchangeable
def delete_submission(request, reference):
    submission = access.own_submission(request, reference)
    return _rueckfrage(request, submission, handlungen.SUBMISSION_LOESCHEN, submission)


@require_http_methods(["GET", "POST"])
@_refused_as_unchangeable
def delete_master(request, reference, master_id):
    submission = access.own_submission(request, reference)
    master = submission.masters.filter(public_id=master_id).first()
    if master is None:
        require_change(PARTICIPANT, submission)  # erst der Grund (etwa Aktion beendet), dann 404
        raise Http404
    try:
        return _rueckfrage(request, submission, handlungen.MASTER_LOESCHEN, master)
    except handlungen.Gegenstandslos:
        raise Http404 from None


@require_http_methods(["GET", "POST"])
@_refused_as_unchangeable
def revoke_credit(request, reference):
    """Widerruf der Einwilligung zur Namensnennung, jederzeit (Ticket #68)."""
    submission = access.own_submission(request, reference)
    consent = handlungen.WIDERRUF.einwilligung_der_teilnehmenden(submission)
    return _rueckfrage(request, submission, handlungen.WIDERRUF, consent)


@require_http_methods(["GET", "POST"])
@_refused_as_unchangeable
def grant_credit(request, reference):
    """Namensnennung erlauben, erstmals oder nach einem Widerruf, bis zum Ende der Aktion
    (Ticket #69)."""
    submission = access.own_submission(request, reference)
    handlungen.NAMENSNENNUNG_ERLAUBEN.pruefen(PARTICIPANT, submission)
    form = CreditForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        meldung = handlungen.NAMENSNENNUNG_ERLAUBEN.ausfuehren(
            PARTICIPANT, submission, credit_name=form.cleaned_data["credit_name"]
        )
        messages.info(request, meldung)
        return redirect("submission", submission.reference)
    return render(
        request,
        "submissions/credit.html",
        {
            "submission": submission,
            "form": form,
            "privacy_version": settings.CONSENT_TEXT_VERSION,
        },
    )


def _not_changeable(request, submission, reason):
    """Zurück zur Submission-Seite, wenn Teilnehmende nichts mehr ändern dürfen; sie erklärt die
    Löschung selbst, sonst sagt die Meldung den Grund."""
    if not submission.is_deleted:
        messages.info(request, reason)
    return redirect("submission", submission.reference)


def _rueckfrage(request, submission, handlung, ziel):
    """Erst die Rückfrage, nach dem Absenden die Handlung; Abbrechen führt zurück zur
    Submission-Seite."""
    if request.method == "POST":
        if meldung := handlung.ausfuehren(PARTICIPANT, ziel):
            messages.info(request, meldung)
        return redirect("submission", submission.reference)
    handlung.pruefen(PARTICIPANT, ziel)
    frage = handlung.rueckfrage(PARTICIPANT, ziel)
    return render(
        request,
        "submissions/confirm.html",
        {
            "submission": submission,
            "title": frage.titel,
            "question": frage.frage,
            "details": frage.details,
            "button": frage.knopf,
        },
    )


def _own(request) -> list[Submission]:
    """Die Submissions dieses Browsers; eine zusammengeführte Quelle steht für ihr Ziel, und
    jede Submission kommt nur einmal vor."""
    refs = access.references(request)
    found = {
        s.reference: s.merged_into or s
        for s in Submission.objects.filter(reference__in=refs).select_related("merged_into")
    }
    own = {}
    for ref in refs:
        if ref in found:
            own.setdefault(found[ref].pk, found[ref])
    return list(own.values())


def _held(request) -> list[Submission]:
    """Die Submissions dieses Browsers, die es noch gibt; gelöschte zählen nicht (ADR 0002)."""
    return [s for s in _own(request) if not s.is_deleted]


def legacy_redirect(request, rest):
    """Alte Adressen unter `abgabe/` (vor Issue #66) führen dauerhaft auf `submission/`,
    damit Lesezeichen und Links in Mails weiter funktionieren."""
    prefix = request.path.removesuffix("abgabe/" + rest)
    if rest.endswith("/zurueckziehen/"):
        rest = rest.removesuffix("zurueckziehen/") + "loeschen/"
    target = f"{prefix}submission/{rest}"
    if request.META.get("QUERY_STRING"):
        target += "?" + request.META["QUERY_STRING"]
    return HttpResponsePermanentRedirect(target)
