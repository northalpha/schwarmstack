"""Auslieferung des Equipment-Fotos: Views und Admin zeigen es gleich, nur über die App und nie
über S3-Links (Issue #151)."""

from django.http import Http404, HttpResponse

from storage import get_storage

from .models import Submission


def photo_response(submission: Submission, *, thumbnail: bool) -> HttpResponse:
    """Das bereinigte Foto oder sein Thumbnail; 404, wenn es keins gibt."""
    stored = submission.photo
    if stored is None:
        raise Http404
    key = stored.thumbnail_key if thumbnail else stored.key
    response = HttpResponse(get_storage().read(key), content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response
