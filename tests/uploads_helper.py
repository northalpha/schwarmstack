"""Spielt im Test den Browser (Uppy mit dem AWS-S3-Plugin) gegen den HTTP-Seam."""

import hashlib
import json
import re
from xml.sax.saxutils import escape

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from files import fits, xisf

from submissions import header, masters
from submissions.models import Master, Submission

# Kleinste Teilgröße in den Tests (conftest.py, `kleine_teile`); für kleine Dateien genau die
# Teilgröße, die der Server signiert.
PART_SIZE = 1024


def new_submission(form):
    """Legt im Browser eine Submission an; gibt Client (mit Cookie) und Submission zurück."""
    from django.test import Client

    from submissions.models import Submission

    client = Client()
    before = set(Submission.objects.values_list("pk", flat=True))
    client.post("/", form)
    return client, Submission.objects.exclude(pk__in=before).get()


def plausible_head(channel, filename, size):
    """Anfang einer gültigen Datei der angemeldeten Größe, wie ihn der Browser beim Start schickt.

    Für Tests, deren Daten nicht gelesen werden oder die einen lügenden Browser spielen: `finish`
    prüft die hochgeladenen Daten trotzdem (#204). Gültig ab gut 4 KB (`size`)."""
    planes = 3 if channel == "RGB" else None
    if filename.lower().endswith(".xisf"):
        blob = xisf(1, 1, 3 if planes else 1)
    else:
        blob = fits(1, 1, planes)
    return blob.ljust(size, b"\0")[: min(size, header.HEAD_BYTES)]


def start(client, reference, *, channel="L", filename="m101_L.fits", size, head=None, **extra):
    """Start wie der Uploader: Angaben und der Anfang der Datei als Multipart (#204).

    Ohne `head` ein gültiger Anfang (`plausible_head`); `head=b""` lässt ihn weg."""
    if head is None:
        valid = isinstance(size, int) and size > 0 and isinstance(filename, str)
        head = plausible_head(channel, filename, size) if valid else b"\0"
    meta = {name: extra.pop(name) for name in list(extra) if name.startswith("HTTP_")}
    fields = {"channel": channel, "filename": filename, "size": size, **extra}
    fields = {name: value for name, value in fields.items() if value is not None}  # fehlt
    if head != b"":
        fields["head"] = SimpleUploadedFile("head", head)
    return client.post(f"/submission/{reference}/master/", fields, **meta)


def start_with_head(client, reference, data, *, head_bytes=None, **kwargs):
    """Start mit dem echten Anfang von `data`, wie ein ehrlicher Browser."""
    head = data[: head_bytes or header.HEAD_BYTES]
    return start(client, reference, size=len(data), head=head, **kwargs)


def sign(client, reference, master_id, **request):
    return client.post(
        f"/submission/{reference}/master/{master_id}/signieren/",
        json.dumps(request),
        content_type="application/json",
    )


DUMMY_SHA256 = "0" * 64


def finish(client, reference, master_id, sha256=DUMMY_SHA256):
    body = {} if sha256 is None else {"sha256": sha256}
    return client.post(
        f"/submission/{reference}/master/{master_id}/fertig/",
        json.dumps(body),
        content_type="application/json",
    )


def _tag(xml, name):
    return re.search(rf"<{name}>(.*?)</{name}>", xml).group(1)


def send_parts(client, reference, master_id, key, upload_id, data, first=1):
    """Lädt `data` ab Teil `first` in Teilen der Größe hoch, die der Server signiert (#166)."""
    part_size = masters.part_size(Master.objects.get(public_id=master_id).declared_size)
    parts = []
    for number, offset in enumerate(range(0, len(data), part_size), start=first):
        url = sign(
            client, reference, master_id,
            method="PUT", key=key, uploadId=upload_id, partNumber=number,
        ).json()["url"]  # fmt: skip
        response = client.put(
            url, data[offset : offset + part_size], content_type="application/octet-stream"
        )
        assert response.status_code == 200, response.content
        parts.append((number, response["ETag"]))
    return parts


def complete(client, reference, master_id, key, upload_id, parts):
    url = sign(client, reference, master_id, method="POST", key=key, uploadId=upload_id).json()[
        "url"
    ]
    body = (
        "<CompleteMultipartUpload>"
        + "".join(
            f"<Part><PartNumber>{n}</PartNumber><ETag>{escape(e)}</ETag></Part>" for n, e in parts
        )
        + "</CompleteMultipartUpload>"
    )
    response = client.post(url, body, content_type="application/xml")
    assert response.status_code == 200, response.content
    return response


def create(client, url):
    response = client.post(url, b"", content_type="application/octet-stream")
    assert response.status_code == 200, response.content
    return _tag(response.content.decode(), "UploadId")


def upload(client, reference, data, *, channel="L", filename="m101_L.fits", lying=False):
    """Kompletter Ablauf wie im Browser; gibt die Antwort der Fertig-Meldung zurück.

    `lying`: Der Browser schickt beim Start einen gültigen Anfang (`plausible_head`) statt des
    echten, lädt aber `data` hoch. So erreicht eine schlechte Datei die Prüfung in `finish`."""
    head = None if lying else data[: header.HEAD_BYTES]
    started = start(
        client, reference, channel=channel, filename=filename, size=len(data), head=head
    )
    if not lying and "needBytes" in started.json():  # großer XISF-Header: nachladen wie Uppy
        head = data[: started.json()["needBytes"]]
        started = start(
            client, reference, channel=channel, filename=filename, size=len(data), head=head
        )
    assert started.status_code == 201, started.content
    body = started.json()
    upload_id = create(client, body["url"])
    parts = send_parts(client, reference, body["masterId"], body["key"], upload_id, data)
    complete(client, reference, body["masterId"], body["key"], upload_id, parts)
    return finish(client, reference, body["masterId"], hashlib.sha256(data).hexdigest())


class Participant:
    """Eine teilnehmende Person mit eigenem Browser und einer Submission."""

    def __init__(self, form):
        self.client = Client()
        before = set(Submission.objects.values_list("pk", flat=True))
        self.client.post("/", form)
        self.submission = Submission.objects.exclude(pk__in=before).get()

    @property
    def reference(self):
        return self.submission.reference

    def upload(self, data, **kwargs):
        response = upload(self.client, self.reference, data, **kwargs)
        return Master.objects.get(public_id=response.json()["masterId"])

    def page(self) -> str:
        return self.client.get(f"/submission/{self.reference}/").content.decode()

    def save_exposure(self, master, **data):
        """Belichtungsangaben über die JSON-API ändern, wie die Submission-Seite mit JavaScript."""
        return self.client.post(
            f"/submission/{self.reference}/master/{master.public_id}/belichtung/",
            json.dumps(data),
            content_type="application/json",
        )

    def used(self):
        return self.client.get(f"/submission/{self.reference}/").context["used"]
