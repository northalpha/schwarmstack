"""Contract Tests: Jeder Adapter verhält sich für Server und Browser gleich (Ticket #12)."""

import io
import json
import re
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

import pytest
from storage_backends import (
    DjangoBrowser,
    HttpBrowser,
    garage_available,
    garage_storage,
    moto_storage,
)

from storage import NotFound, S3Request, StorageError
from storage.local import LocalStorage

MB = 1024 * 1024
FIRST = bytes(range(256)) * (5 * MB // 256 + 1)  # S3 verlangt mind. 5 MB außer im letzten Teil
LAST = b"schluss" * 100

BACKENDS = [
    "lokal",
    "moto",
    pytest.param(
        "garage",
        marks=pytest.mark.skipif(not garage_available(), reason="Garage nicht gestartet"),
    ),
]


@pytest.fixture(params=BACKENDS)
def backend(request, settings, tmp_path, client):
    if request.param == "lokal":
        settings.STORAGE_LOCAL_DIR = tmp_path
        storage = LocalStorage(tmp_path)
        return request.param, storage, DjangoBrowser(client)
    if request.param == "moto":
        endpoint = request.getfixturevalue("moto_endpoint")
        return request.param, moto_storage(endpoint, f"b{uuid.uuid4().hex[:12]}"), HttpBrowser()
    return request.param, garage_storage(), HttpBrowser()


def key():
    return f"SW-TEST/{uuid.uuid4().hex}.fits"


def tag(xml, name):
    return re.search(rf"<{name}>(.*?)</{name}>", xml).group(1)


def create(storage, browser, k):
    reply = browser.send("POST", storage.presign(S3Request("POST", k)))
    assert reply.status == 200, reply.text
    return tag(reply.text, "UploadId")


def put_part(storage, browser, k, upload_id, number, data):
    reply = browser.send("PUT", storage.presign(S3Request("PUT", k, upload_id, number)), data)
    assert reply.status == 200, reply.text
    etag = {name.lower(): value for name, value in reply.headers.items()}["etag"]
    return etag.strip('"')


def complete(storage, browser, k, upload_id, parts):
    xml = (
        "<CompleteMultipartUpload>"
        + "".join(f"<Part><PartNumber>{n}</PartNumber><ETag>{e}</ETag></Part>" for n, e in parts)
        + "</CompleteMultipartUpload>"
    )
    url = storage.presign(S3Request("POST", k, upload_id))
    return browser.send("POST", url, xml.encode(), "application/xml")


def upload(storage, browser, k):
    upload_id = create(storage, browser, k)
    parts = [
        (1, put_part(storage, browser, k, upload_id, 1, FIRST)),
        (2, put_part(storage, browser, k, upload_id, 2, LAST)),
    ]
    reply = complete(storage, browser, k, upload_id, parts)
    assert reply.status == 200, reply.text
    return upload_id


def test_multipart_von_anfang_bis_ende(backend):
    _, storage, browser = backend
    k = key()
    assert storage.size(k) is None
    upload(storage, browser, k)
    assert storage.size(k) == len(FIRST) + len(LAST)


def test_range_request_liest_den_anfang(backend):
    _, storage, browser = backend
    k = key()
    upload(storage, browser, k)
    assert storage.read_head(k, 100) == FIRST[:100]


def test_range_request_groesser_als_die_datei(backend):
    _, storage, _ = backend
    k = key().replace(".fits", ".json")
    storage.put_json(k, {"a": 1})
    assert json.loads(storage.read_head(k, 10 * MB)) == {"a": 1}


def test_begleitdatei_mit_umlauten(backend):
    _, storage, _ = backend
    k = key().replace(".fits", ".json")
    storage.put_json(k, {"credit_name": "Jürgen Ö."})
    assert json.loads(storage.read_head(k, MB).decode()) == {"credit_name": "Jürgen Ö."}


def test_bytes_ablegen_und_lesen(backend):
    _, storage, _ = backend
    k = f"SW-TEST/{uuid.uuid4().hex}.jpg"
    daten = bytes(range(256)) * 10
    storage.put_bytes(k, daten, "image/jpeg")
    assert storage.size(k) == len(daten)
    assert storage.read(k) == daten
    storage.delete(k)
    assert storage.size(k) is None


def test_teile_auflisten(backend):
    _, storage, browser = backend
    k = key()
    upload_id = create(storage, browser, k)
    put_part(storage, browser, k, upload_id, 1, FIRST)
    put_part(storage, browser, k, upload_id, 2, LAST)
    reply = browser.send("GET", storage.presign(S3Request("GET", k, upload_id)))
    assert reply.status == 200, reply.text
    assert re.findall(r"<PartNumber>(\d+)</PartNumber>", reply.text) == ["1", "2"]


def test_loeschen(backend):
    _, storage, browser = backend
    k = key()
    upload(storage, browser, k)
    storage.delete(k)
    assert storage.size(k) is None
    storage.delete(k)  # erneutes Löschen ist kein Fehler


def test_erreichbarer_speicher(backend):
    _, storage, _ = backend
    storage.ensure_reachable()  # wirft nicht


def test_abbrechen_ueber_den_browser(backend):
    _, storage, browser = backend
    k = key()
    upload_id = create(storage, browser, k)
    put_part(storage, browser, k, upload_id, 1, FIRST)
    reply = browser.send("DELETE", storage.presign(S3Request("DELETE", k, upload_id)))
    assert reply.status in (200, 204), reply.text
    assert browser.send("GET", storage.presign(S3Request("GET", k, upload_id))).status >= 400
    assert storage.size(k) is None


def test_abbrechen_durch_den_server(backend):
    _, storage, browser = backend
    k = key()
    upload_id = create(storage, browser, k)
    put_part(storage, browser, k, upload_id, 1, FIRST)
    storage.abort_multipart(k, upload_id)
    assert browser.send("GET", storage.presign(S3Request("GET", k, upload_id))).status >= 400


def test_upload_id_gilt_nur_fuer_ihren_schluessel(backend, request):
    # Der Server übernimmt die Upload-ID vom Browser ungeprüft (ADR 0009). Das ist nur
    # tragbar, weil der Speicher sie an den Schlüssel bindet, unter dem sie angelegt wurde.
    name, storage, browser = backend
    if name == "moto":
        reason = "moto prüft beim Teil-Upload nicht, ob Upload-ID und Schlüssel passen"
        request.applymarker(pytest.mark.xfail(reason=reason, strict=True))
    eigen, fremd = key(), key()
    upload_id = create(storage, browser, fremd)
    url = storage.presign(S3Request("PUT", eigen, upload_id, 1))
    assert browser.send("PUT", url, LAST).status >= 400
    listing = browser.send("GET", storage.presign(S3Request("GET", fremd, upload_id)))
    assert re.findall(r"<PartNumber>(\d+)</PartNumber>", listing.text) == []


def test_fehlender_schluessel_ist_not_found(backend):
    _, storage, _ = backend
    k = key()
    with pytest.raises(NotFound):
        storage.read(k)
    with pytest.raises(NotFound):
        storage.read_head(k, 10)


def test_unbekannte_upload_id_beim_abbrechen_ist_storage_error(backend):
    _, storage, _ = backend
    with pytest.raises(StorageError):
        storage.abort_multipart(key(), uuid.uuid4().hex)


def test_not_found_ist_ein_storage_error():
    assert issubclass(NotFound, StorageError)


def test_falscher_etag_beim_abschluss(backend):
    _, storage, browser = backend
    k = key()
    upload_id = create(storage, browser, k)
    put_part(storage, browser, k, upload_id, 1, LAST)
    reply = complete(storage, browser, k, upload_id, [(1, "0" * 32)])
    assert reply.status >= 400
    assert storage.size(k) is None


def test_download_link_liefert_die_datei(backend):
    _, storage, browser = backend
    k = key()
    upload(storage, browser, k)
    reply = browser.send("GET", storage.download_url(k))
    assert reply.status == 200, reply.text
    assert reply.body == FIRST + LAST


def test_download_link_mit_eigener_gueltigkeit_liefert_die_datei(backend):
    """Der Export stellt Links aus, die 7 Tage gelten (Ticket #34)."""
    _, storage, browser = backend
    k = key()
    upload(storage, browser, k)
    reply = browser.send("GET", storage.download_url(k, seconds=7 * 24 * 3600))
    assert reply.status == 200, reply.text
    assert reply.body == FIRST + LAST


def test_schluessel_listet_alle_objekte(backend):
    """Für die Löschung nach Ablauf der Löschfrist (Ticket #34)."""
    _, storage, browser = backend
    prefix = f"SW-{uuid.uuid4().hex[:6].upper()}"
    master = f"{prefix}/{uuid.uuid4().hex}.fits"
    upload(storage, browser, master)
    storage.put_json(f"{prefix}/{uuid.uuid4().hex}.json", {"a": 1})
    storage.put_json(f"{prefix}/x/tief.json", {"b": 2})
    found = sorted(k for k in storage.keys() if k.startswith(prefix + "/"))
    assert len(found) == 3
    assert master in found
    assert f"{prefix}/x/tief.json" in found


# -- Signatur: nur dort, wo der Speicher sie wirklich prüft (lokal und Garage, nicht moto) --

SIGNING = [
    "lokal",
    pytest.param(
        "garage",
        marks=pytest.mark.skipif(not garage_available(), reason="Garage nicht gestartet"),
    ),
]


@pytest.fixture(params=SIGNING)
def signing_backend(request, settings, tmp_path, client):
    if request.param == "lokal":
        settings.STORAGE_LOCAL_DIR = tmp_path
        settings.UPLOAD_LINK_SECONDS = 1
        return LocalStorage(tmp_path), DjangoBrowser(client)
    return garage_storage(link_seconds=1), HttpBrowser()


@pytest.fixture
def warte_auf_ablauf(signing_backend, monkeypatch):
    """Lässt die Links ablaufen: lokal verschiebt sie die Uhr, Garage prüft nach der echten Zeit."""
    storage, _ = signing_backend
    if isinstance(storage, LocalStorage):

        def uhr_vorstellen():
            jetzt = time.time()
            monkeypatch.setattr("storage.local.time.time", lambda: jetzt + 3)

        return uhr_vorstellen
    return lambda: time.sleep(2.1)


def test_abgelaufener_link_wird_abgewiesen(signing_backend, warte_auf_ablauf):
    storage, browser = signing_backend
    url = storage.presign(S3Request("POST", key()))
    warte_auf_ablauf()
    # AWS und der lokale Adapter antworten 403, Garage 400 ("Date is too old").
    assert browser.send("POST", url).status in (400, 403)


def test_abgelaufener_download_link_wird_abgewiesen(signing_backend, warte_auf_ablauf):
    storage, browser = signing_backend
    k = key().replace(".fits", ".json")
    storage.put_json(k, {"a": 1})
    url = storage.download_url(k)
    warte_auf_ablauf()
    assert browser.send("GET", url).status in (400, 403)


def test_download_link_mit_eigener_gueltigkeit_laeuft_ab(signing_backend, warte_auf_ablauf):
    storage, browser = signing_backend
    k = key().replace(".fits", ".json")
    storage.put_json(k, {"a": 1})
    url = storage.download_url(k, seconds=1)
    warte_auf_ablauf()
    assert browser.send("GET", url).status in (400, 403)


def test_download_link_gilt_nur_fuer_get(signing_backend):
    storage, browser = signing_backend
    k = key().replace(".fits", ".json")
    storage.put_json(k, {"a": 1})
    assert browser.send("DELETE", storage.download_url(k)).status in (400, 403)
    assert storage.size(k) is not None


def test_link_mit_fremdem_schluessel_wird_abgewiesen(signing_backend):
    storage, browser = signing_backend
    url = storage.presign(S3Request("POST", "SW-TEST/eigen.fits"))
    scheme, netloc, path, query, fragment = urlsplit(url)
    if isinstance(storage, LocalStorage):
        forged = url[:-5] + ("AAAA/" if not url.endswith("AAAA/") else "BBBB/")
    else:
        forged = urlunsplit((scheme, netloc, path.replace("eigen", "fremd"), query, fragment))
    assert browser.send("POST", forged).status == 403


def test_s3_adapter_verweigert_unbekannte_anfragen(moto_endpoint):
    storage = moto_storage(moto_endpoint, f"b{uuid.uuid4().hex[:12]}")
    with pytest.raises(ValueError):
        storage.presign(S3Request("DELETE", key()))  # Objekt löschen: nie für den Browser
    with pytest.raises(ValueError):
        storage.presign(S3Request("PUT", key()))  # einfacher PUT ohne Multipart
    with pytest.raises(ValueError):
        storage.presign(S3Request("PUT", key(), "u"))  # Teil ohne Nummer


# -- Die Länge jedes Teils steht im signierten Link (#166) --------------------------------------


@pytest.fixture
def pruefende(backend):
    """Adapter, die die signierte Länge durchsetzen; moto prüft keine Signaturen."""
    if backend[0] == "moto":
        pytest.skip("moto prüft keine Signaturen")
    return backend


def part_link(storage, k, upload_id, number, length):
    return storage.presign(S3Request("PUT", k, upload_id, number, content_length=length))


def listed_parts(storage, browser, k, upload_id):
    reply = browser.send("GET", storage.presign(S3Request("GET", k, upload_id)))
    assert reply.status == 200, reply.text
    return [int(n) for n in re.findall(r"<PartNumber>(\d+)</PartNumber>", reply.text)]


@pytest.mark.parametrize("abweichung", [1, -1], ids=["laenger", "kuerzer"])
def test_teil_mit_anderer_laenge_als_signiert_wird_abgelehnt(pruefende, abweichung):
    _, storage, browser = pruefende
    k = key()
    upload_id = create(storage, browser, k)
    url = part_link(storage, k, upload_id, 1, len(LAST))
    reply = browser.send("PUT", url, (LAST + b"x")[: len(LAST) + abweichung])
    assert 400 <= reply.status < 500
    assert listed_parts(storage, browser, k, upload_id) == []


def test_teil_mit_signierter_laenge_geht_ueberall_durch(backend):
    _, storage, browser = backend
    k = key()
    upload_id = create(storage, browser, k)
    url = part_link(storage, k, upload_id, 1, len(LAST))
    assert browser.send("PUT", url, LAST).status == 200
    assert browser.send("PUT", url, LAST).status == 200  # Wiederholung mit demselben Link
    assert listed_parts(storage, browser, k, upload_id) == [1]


def test_mehrteiliger_upload_mit_signierten_laengen(backend):
    """Wie Uppy: volle Teile und ein kürzerer letzter, jeder mit seiner Länge im Link."""
    _, storage, browser = backend
    k = key()
    upload_id = create(storage, browser, k)
    first = browser.send("PUT", part_link(storage, k, upload_id, 1, len(FIRST)), FIRST)
    last = browser.send("PUT", part_link(storage, k, upload_id, 2, len(LAST)), LAST)
    assert first.status == last.status == 200
    etags = [
        {n.lower(): v for n, v in reply.headers.items()}["etag"].strip('"')
        for reply in (first, last)
    ]
    assert complete(storage, browser, k, upload_id, list(enumerate(etags, 1))).status == 200
    assert storage.size(k) == len(FIRST) + len(LAST)


def test_lokal_upload_part_begrenzt_den_datenstrom(tmp_path):
    storage = LocalStorage(tmp_path)
    k = key()
    upload_id = storage.create_multipart(k)
    stream = io.BytesIO(b"x" * (3 * MB))
    with pytest.raises(StorageError):
        storage.upload_part(k, upload_id, 1, stream, content_length=10)
    assert stream.tell() == 11  # nur ein Byte über die Länge gelesen
    assert storage.list_parts(k, upload_id) == []
