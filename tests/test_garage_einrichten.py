"""Einrichtung von Garage über die Admin-API und der Befehl `einrichten` (#142).

Ein kleiner Fake-Server spielt die Admin-API nach (Pfade und Antworten wie bei Garage v2.5, im
Installer-Test der CI läuft dasselbe gegen das echte Garage).
"""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from storage_backends import moto_storage

from storage.garage import GarageAdmin, GarageError

pytestmark = pytest.mark.django_db

TOKEN = "geheim"
KEY = "GK" + "0" * 24


class FakeGarage:
    def __init__(self):
        self.role = None
        self.version = 0
        self.keys = {}
        self.buckets = {}
        self.allowed = set()
        self.calls = []


@pytest.fixture
def garage():
    state = FakeGarage()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body=None):
            data = json.dumps(body or {}).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self):
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                return self.send(403, {"code": "AccessDenied"})
            parts = urlsplit(self.path)
            name = parts.path.removeprefix("/v2/")
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else {}
            state.calls.append(name)
            if name == "GetClusterStatus":
                return self.send(200, {"nodes": [{"id": "n1", "role": state.role}]})
            if name == "UpdateClusterLayout":
                state.staged = body["roles"][0]
                return self.send(200, {})
            if name == "GetClusterLayout":
                return self.send(200, {"version": state.version})
            if name == "ApplyClusterLayout":
                assert body["version"] == state.version + 1
                state.version += 1
                state.role = state.staged
                return self.send(200, {})
            if name == "GetKeyInfo":
                if query["id"] in state.keys:
                    return self.send(200, {"accessKeyId": query["id"]})
                return self.send(500, {"code": "NoSuchAccessKey"})
            if name == "ImportKey":
                state.keys[body["accessKeyId"]] = body["secretAccessKey"]
                return self.send(200, {})
            if name == "GetBucketInfo":
                if query["globalAlias"] in state.buckets:
                    return self.send(200, {"id": state.buckets[query["globalAlias"]]})
                return self.send(404, {"code": "NoSuchBucket"})
            if name == "CreateBucket":
                state.buckets[body["globalAlias"]] = "ab" * 32
                return self.send(200, {})
            if name == "AllowBucketKey":
                state.allowed.add((body["bucketId"], body["accessKeyId"]))
                return self.send(200, {})
            return self.send(404, {"code": "NoSuchEndpoint"})

        do_GET = do_POST = handle_any

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()


def test_richtet_layout_schluessel_und_bucket_ein(garage):
    admin = GarageAdmin(garage.url, TOKEN)
    done = admin.setup(bucket="schwarmstack", access_key_id=KEY, secret_access_key="s" * 64)
    assert done == ["Layout", "Schlüssel", "Bucket"]
    assert garage.role["zone"] == "dc1"
    assert garage.keys == {KEY: "s" * 64}
    assert ("ab" * 32, KEY) in garage.allowed


def test_zweiter_lauf_aendert_nichts(garage):
    admin = GarageAdmin(garage.url, TOKEN)
    admin.setup(bucket="schwarmstack", access_key_id=KEY, secret_access_key="s" * 64)
    garage.calls.clear()
    assert admin.setup(bucket="schwarmstack", access_key_id=KEY, secret_access_key="s" * 64) == []
    assert not {"UpdateClusterLayout", "ImportKey", "CreateBucket"} & set(garage.calls)


def test_falsches_token_ist_ein_fehler(garage):
    with pytest.raises(GarageError, match="403"):
        GarageAdmin(garage.url, "falsch").call("GetClusterStatus")


@pytest.fixture
def s3_umgebung(settings, garage, monkeypatch, moto_endpoint):
    """Garage als Fake-API, der Bucket selbst als moto (CORS und Preflight laufen echt)."""
    bucket = f"b{uuid.uuid4().hex[:12]}"
    storage = moto_storage(moto_endpoint, bucket)
    settings.STORAGE_BACKEND = "s3"
    settings.S3_BUCKET = bucket
    settings.S3_ENDPOINT_URL = moto_endpoint
    settings.S3_REGION = "us-east-1"
    settings.S3_ACCESS_KEY_ID = "test"
    settings.S3_SECRET_ACCESS_KEY = "test"
    settings.S3_ADDRESSING_STYLE = "path"
    monkeypatch.setenv("GARAGE_ADMIN_URL", garage.url)
    monkeypatch.setenv("GARAGE_ADMIN_TOKEN", TOKEN)
    monkeypatch.setenv("PUBLIC_ORIGIN", "https://upload.example.org")
    return storage


def test_einrichten_legt_garage_und_betreiber_an(s3_umgebung, garage, monkeypatch, settings):
    monkeypatch.setenv("ADMIN_USER", "betreiber")
    monkeypatch.setenv("ADMIN_PASSWORD", "sternenstaub-2026")
    monkeypatch.setenv("ADMIN_EMAIL", "b@example.org")
    call_command("einrichten")
    assert settings.S3_BUCKET in garage.buckets
    cors = s3_umgebung.client.get_bucket_cors(Bucket=settings.S3_BUCKET)["CORSRules"][0]
    assert cors["AllowedOrigins"] == ["https://upload.example.org"]
    user = get_user_model().objects.get(username="betreiber")
    assert user.is_superuser
    assert user.check_password("sternenstaub-2026")


def test_einrichten_legt_kein_zweites_konto_an(s3_umgebung, monkeypatch, operator):
    monkeypatch.setenv("ADMIN_USER", "betreiber")
    monkeypatch.setenv("ADMIN_PASSWORD", "sternenstaub-2026")
    call_command("einrichten")
    assert list(get_user_model().objects.values_list("username", flat=True)) == ["ada"]


def test_einrichten_ohne_admin_angaben_legt_kein_konto_an(s3_umgebung, monkeypatch):
    monkeypatch.delenv("ADMIN_USER", raising=False)
    call_command("einrichten")
    assert not get_user_model().objects.exists()


def test_einrichten_ohne_token_nennt_die_variable(s3_umgebung, monkeypatch):
    monkeypatch.delenv("GARAGE_ADMIN_TOKEN")
    with pytest.raises(CommandError, match="GARAGE_ADMIN_TOKEN"):
        call_command("einrichten")


def test_einrichten_ohne_garage_richtet_nur_cors_ein(s3_umgebung, garage, monkeypatch):
    monkeypatch.delenv("GARAGE_ADMIN_URL")
    call_command("einrichten")
    assert garage.calls == []
    assert s3_umgebung.client.get_bucket_cors(Bucket=s3_umgebung.bucket)["CORSRules"]


def test_einrichten_ohne_public_origin_nennt_die_variable(s3_umgebung, monkeypatch):
    monkeypatch.delenv("PUBLIC_ORIGIN")
    with pytest.raises(CommandError, match="PUBLIC_ORIGIN"):
        call_command("einrichten")


@pytest.mark.parametrize(
    ("name", "wert"),
    [
        ("DJANGO_SECRET_KEY", "demo-django-secret-key-nicht-fuer-den-echten-betrieb"),
        ("S3_SECRET_ACCESS_KEY", "deadbeef" * 8),
        ("ADMIN_PASSWORD", "demo-passwort"),
    ],
)
def test_einrichten_lehnt_demo_werte_der_vorlage_ab(name, wert, monkeypatch):
    monkeypatch.setenv(name, wert)
    with pytest.raises(CommandError, match=name):
        call_command("einrichten")


def test_vorlage_enthaelt_nur_demo_geheimnisse():
    """Jedes Geheimnis der .env.example ist ein Demo-Wert, den `einrichten` ablehnt."""
    from pathlib import Path

    from schwarmstack.management.commands.einrichten import GEHEIMNISSE, demo_werte

    vorlage = Path(__file__).resolve().parent.parent / "deploy/self-hosting/.env.example"
    werte = {}
    for zeile in vorlage.read_text().splitlines():
        name, _, wert = zeile.lstrip("#").partition("=")
        if name in GEHEIMNISSE and wert:
            werte[name] = wert
    assert set(werte) == set(GEHEIMNISSE)
    with pytest.MonkeyPatch.context() as mp:
        for name, wert in werte.items():
            mp.setenv(name, wert)
        assert set(demo_werte()) == set(GEHEIMNISSE)
