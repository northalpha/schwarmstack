from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone
from uploads_helper import PART_SIZE, Participant

from submissions import uploads
from submissions.models import Campaign, Submission

GIB = 1024**3
MIB = 1024**2


@pytest.fixture(autouse=True)
def kleine_teile(monkeypatch):
    """Die Tests laden in kleinen Teilen hoch (`PART_SIZE`); die 5 MiB für Teilnummern und
    Teillängen gelten nur in `echte_teilgroesse` (#135, #166)."""
    monkeypatch.setattr(uploads, "MIN_PART_SIZE", PART_SIZE)


@pytest.fixture
def echte_teilgroesse(monkeypatch):
    monkeypatch.setattr(uploads, "MIN_PART_SIZE", 5 * MIB)


@pytest.fixture
def campaign(db):
    now = timezone.now()
    return Campaign.objects.create(
        object_name="M 101",
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=30),
        quota=2 * GIB,
        global_cap=400 * GIB,
    )


@pytest.fixture
def storage_dir(settings, tmp_path):
    """Lokaler Speicher-Adapter in einem eigenen Verzeichnis je Test."""
    settings.STORAGE_LOCAL_DIR = tmp_path / "speicher"
    return settings.STORAGE_LOCAL_DIR


@pytest.fixture
def valid_form():
    return {
        "credit_name": "Ada Sternguck",
        "setup_description": "RedCat 51, ASI2600MM",
        "consent_project_use": "on",
        "consent_publish_credit": "on",
    }


@pytest.fixture
def reference(client, campaign, valid_form, storage_dir):
    """Eine angelegte Submission, deren Submission-ID im Cookie des Test-Clients steht."""
    client.post("/", valid_form)
    return Submission.objects.get().reference


@pytest.fixture
def participant(campaign, valid_form, storage_dir):
    return Participant(valid_form)


@pytest.fixture
def another(campaign, valid_form, storage_dir):
    return lambda: Participant(valid_form)


@pytest.fixture
def operator_password():
    """Passwort des Betreiber-Kontos `operator`."""
    return "sternenstaub-2026"


@pytest.fixture
def operator(db, django_user_model, operator_password):
    """Ein Betreiber-Konto für den Admin."""
    return django_user_model.objects.create_superuser("ada", "ada@example.org", operator_password)


@pytest.fixture
def operator_client(operator):
    """Test-Client, als Betreiber angemeldet."""
    client = Client()
    client.force_login(operator)
    return client


@pytest.fixture(scope="session")
def moto_endpoint():
    """S3 mit moto als eigener Server, einmal je Testlauf."""
    from moto.server import ThreadedMotoServer

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    yield f"http://{host}:{port}"
    server.stop()


def pytest_collection_modifyitems(config, items):
    """In CI (REQUIRE_GARAGE=1) dürfen Garage-Tests nicht still übersprungen werden."""
    import os

    from storage_backends import garage_available

    if os.environ.get("REQUIRE_GARAGE") and not garage_available():
        raise pytest.UsageError("REQUIRE_GARAGE ist gesetzt, aber Garage ist nicht konfiguriert")
