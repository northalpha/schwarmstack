"""JSON-Endpunkte für den Upload im Browser. Alle an die Submission aus dem Cookie gebunden."""

import functools
import json

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_POST

from . import access, exposure, header, masters, services, uploads, window
from .models import Master, Submission
from .protokoll import PARTICIPANT


def _submission(request, reference) -> Submission:
    if not access.may_access(request, reference):
        raise Http404
    submission = get_object_or_404(Submission, reference=reference)
    return submission.merged_into or submission  # eine zusammengeführte Quelle ist nur Alias


def _with_master(view):
    """Übergibt den Master der eigenen Submission. Fehlt er, wurde er gelöscht, etwa in einem
    anderen Tab, während dieser noch hochlädt; das soll der Uploader verständlich anzeigen."""

    @functools.wraps(view)
    def wrapper(request, reference, master_id):
        submission = _submission(request, reference)
        master = Master.objects.filter(public_id=master_id, submission=submission).first()
        if master is None:
            return JsonResponse({"error": "Dieser Master wurde gelöscht."}, status=404)
        return view(request, master)

    return wrapper


def _json(request) -> dict:
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise masters.UploadError("Ungültige Anfrage.") from exc
    if not isinstance(data, dict):
        raise masters.UploadError("Ungültige Anfrage.")
    return data


def _error(exc: Exception, status: int) -> JsonResponse:
    return JsonResponse({"error": str(exc)}, status=status)


def master_json(master: Master) -> dict:
    return {
        "masterId": str(master.public_id),
        "state": master.state,
        "stateLabel": master.get_state_display(),
        "channel": master.channel,
        "name": master.original_name,
        "size": master.size,
        "reason": master.rejection_reason,
    }


def _form_int(value):
    """Zahl aus einem Formularfeld; alles andere bleibt und fällt in der Prüfung auf."""
    return int(value) if isinstance(value, str) and value.isascii() and value.isdigit() else value


def _head(request) -> bytes | None:
    """Der Anfang der Datei aus dem Start (#204), höchstens so viel, wie `header` je liest."""
    upload = request.FILES.get("head")
    if upload is None:
        return None
    if upload.size > header.MAX_XISF_HEADER:
        raise masters.UploadError("Der Anfang der Datei ist zu groß.")
    return upload.read()


@require_POST
def start(request, reference):
    """Start eines Uploads: Angaben und der Anfang der Datei als Multipart-Formular (#204).

    Reicht der Anfang nicht, um den Header zu lesen, antwortet der Server mit `needBytes`; der
    Uploader schickt den Start dann mit so vielen Bytes erneut."""
    submission = _submission(request, reference)
    data = request.POST
    try:
        master, url = masters.start(
            submission,
            channel=data.get("channel"),
            filename=data.get("filename"),
            size=_form_int(data.get("size")),
            head=_head(request),
            replaces=data.get("replaces") or None,
        )
    except masters.HeadIncomplete as exc:
        return JsonResponse({"needBytes": exc.needed})
    except masters.UploadError as exc:
        return _error(exc, 400)
    return JsonResponse(
        {"masterId": str(master.public_id), "key": master.key, "url": url}, status=201
    )


@require_POST
@_with_master
def sign(request, master):
    try:
        data = _json(request)
        url = masters.sign(
            master,
            method=data.get("method"),
            key=data.get("key"),
            upload_id=data.get("uploadId"),
            part_number=data.get("partNumber"),
        )
    except masters.UploadError as exc:
        return _error(exc, 400)
    return JsonResponse({"url": url})


@require_POST
@_with_master
def abort(request, master):
    # Ohne JavaScript schickt der Browser das Formular; dann zurück zur Submission-Seite.
    from_form = request.content_type == "application/x-www-form-urlencoded"
    try:
        master = masters.abort(master)
    except (masters.UploadError, masters.Conflict) as exc:
        if from_form:
            messages.error(request, str(exc))
            return redirect("submission", master.submission.reference)
        return _error(exc, 409 if isinstance(exc, masters.Conflict) else 400)
    if from_form:
        messages.info(request, f"Upload von {master.original_name} abgebrochen.")
        return redirect("submission", master.submission.reference)
    return JsonResponse({**master_json(master), "usage": _usage_json(master.submission)})


def _usage_json(submission: Submission) -> dict:
    """Neue Belegung, damit die Submission-Seite sie ohne Neuladen anzeigen kann."""
    overview = uploads.overview(submission)
    label = render_to_string(
        "submissions/_usage_label.html", {"used": overview.used, "quota": overview.quota}
    ).strip()
    return {"label": label, "percent": overview.percent}


@require_POST
@_with_master
def finish(request, master):
    try:
        master = masters.finish(master, sha256=_json(request).get("sha256"))
    except masters.UploadError as exc:
        return _error(exc, 400)
    except masters.NotFinished as exc:
        return _error(exc, 409)
    return JsonResponse(master_json(master))


def render_exposure(request, master: Master, *, editable: bool) -> str:
    """Der aufklappbare Bereich „Belichtungsangaben“ einer Master-Zeile, aufgeklappt."""
    return render_to_string(
        "submissions/_exposure.html",
        {"m": master, "submission": master.submission, "editable": editable, "open": True},
        request=request,
    )


@require_POST
@_with_master
def change_exposure(request, master):
    """Belichtungsangaben ändern: JSON aus dem Browser, ohne JavaScript ein Formular."""
    from_form = request.content_type != "application/json"
    back = redirect(
        f"{reverse('submission', args=[master.submission.reference])}#belichtung-{master.public_id}"
    )
    try:
        data = request.POST.dict() if from_form else _json(request)
        services.change_exposure(master, data, actor=PARTICIPANT)
    except window.NotAllowed:
        error = "Die Aktion ist beendet. Belichtungsangaben ändert jetzt nur noch der Betreiber."
        if from_form:
            messages.error(request, error)
            return back
        return JsonResponse({"error": error}, status=403)
    except (masters.UploadError, exposure.InvalidInput) as exc:
        if from_form:
            messages.error(request, str(exc))
            return back
        return _error(exc, 400)
    if from_form:
        messages.info(request, f"Belichtungsangaben zu {master.original_name} gespeichert.")
        return back
    return JsonResponse({"html": render_exposure(request, master, editable=True)})
