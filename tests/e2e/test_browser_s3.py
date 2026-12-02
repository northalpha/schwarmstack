"""E2E-Test im echten Browser: Uppy lädt direkt in S3 (Garage), Tickets #12 und #39.

Prüft nur den Weg Browser -> S3 -> Abschluss; fachliche Regeln testen die HTTP-Tests.
Läuft nur, wenn Garage gestartet ist (scripts/garage.sh start).
"""

import hashlib
import os
from datetime import timedelta

import pytest
from django.utils import timezone
from files import fits, xisf
from storage_backends import GARAGE_ENV, garage_available

from storage import get_storage
from submissions import header
from submissions.models import Campaign, Master

pytestmark = [
    pytest.mark.e2e,
    # Uppy teilt nie kleiner als 5 MiB; der Server muss dieselben Längen signieren (#166).
    pytest.mark.usefixtures("echte_teilgroesse"),
    pytest.mark.skipif(not garage_available(), reason="Garage nicht gestartet"),
]

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def s3_settings(settings):
    settings.STORAGE_BACKEND = "s3"
    for name in GARAGE_ENV + ["S3_REGION", "S3_ADDRESSING_STYLE"]:
        setattr(settings, name, os.environ.get(name, ""))
    settings.S3_REGION = settings.S3_REGION or "garage"
    settings.S3_ADDRESSING_STYLE = settings.S3_ADDRESSING_STYLE or "path"
    return settings


@pytest.fixture
def browser():
    # Playwright betreibt eine eigene Ereignisschleife; die Datenbankzugriffe im Test sind sync.
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
    with playwright.sync_playwright() as p:
        instance = p.chromium.launch(executable_path=executable)
        yield instance
        instance.close()


@pytest.fixture
def campaign(transactional_db):
    """Wie in conftest.py, aber mit transactional_db: der Live-Server sieht die Daten."""
    now = timezone.now()
    return Campaign.objects.create(
        object_name="M 101",
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=1),
        quota=2 * 1024**3,
        global_cap=10 * 1024**3,
    )


def csp_violations(page):
    """Meldungen, mit denen der Browser Verstöße gegen die Content-Security-Policy anzeigt."""
    verstoesse = []
    page.on(
        "console",
        lambda msg: verstoesse.append(msg.text) if "Content Security Policy" in msg.text else None,
    )
    return verstoesse


def test_master_geht_direkt_in_s3(live_server, campaign, s3_settings, browser, tmp_path):
    data = fits(width=2000, height=1500)  # 12 MB: zwei Teile à 5 MiB und der Rest
    path = tmp_path / "m101_L.fits"
    path.write_bytes(data)

    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    verstoesse = csp_violations(page)
    page.goto(live_server.url)
    # Der Name hängt am Häkchen zur Namensnennung (Ticket #33).
    assert page.is_disabled("[name=credit_name]")
    page.check("[name=consent_publish_credit]")
    assert page.is_enabled("[name=credit_name]")
    page.fill("[name=credit_name]", "Ada Sternguck")
    page.check("[name=consent_project_use]")
    page.click("button[type=submit]")

    # upload.js wird mit defer geladen und blendet den Uploader erst ein, wenn es bereit ist.
    page.wait_for_selector("#uploader", state="visible")
    page.set_input_files("#files", str(path))
    page.locator(".queue select").first.select_option("L")
    page.click(".uploader button.start")
    page.wait_for_selector("table.masters td:has-text('angenommen')", timeout=60_000)
    assert errors == []
    # Die scharfe Policy (schwarmstack/security_headers.py) hat nichts blockiert: weder Uppy noch
    # der Worker für die Prüfsumme noch der direkte Upload zu S3.
    assert verstoesse == []

    master = Master.objects.get()
    assert master.state == Master.State.ACCEPTED
    assert master.sha256 == hashlib.sha256(data).hexdigest()  # vom Browser gemeldet
    storage = get_storage()
    assert storage.size(master.key) == len(data)
    assert storage.read_head(master.key, 80).startswith(b"SIMPLE  =")
    assert storage.size(master.sidecar_key) is not None

    # Die Master-Daten liefen nicht über den App-Server.
    assert "/_lokal/" not in page.content()


@pytest.mark.parametrize(
    ("blocked", "held", "begun"),
    [
        # Die Teile kommen nie an; der Multipart-Upload im Speicher ist angelegt.
        # Ohne diesen ersten Teil kann der Upload nicht abschließen.
        ("partNumber=", 1, lambda: Master.objects.exclude(upload_id="").exists()),
        # Schon die erste Sign-Anfrage kommt nie an: Master ohne upload_id.
        ("/signieren/", 1, lambda: Master.objects.exists()),
    ],
    ids=["mit-upload-id", "ohne-upload-id"],
)
def test_nach_neuladen_unterbrochenen_upload_abbrechen(
    live_server, campaign, s3_settings, browser, tmp_path, blocked, held, begun
):
    path = tmp_path / "m101_L.fits"
    path.write_bytes(fits(width=2000, height=1500))

    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(live_server.url)
    page.check("[name=consent_project_use]")
    page.click("button[type=submit]")
    page.wait_for_selector("#uploader", state="visible")

    # Der Upload hängt, bis die Seite neu geladen wird.
    # Die Anfragen bleiben in der Hand des Tests: Sie werden weder fortgesetzt noch beantwortet.
    hanging = []
    page.route(lambda url: blocked in url, lambda route: hanging.append(route))
    page.set_input_files("#files", str(path))
    page.locator(".queue select").first.select_option("L")
    page.click(".uploader button.start")
    for _ in range(300):
        if begun():
            break
        page.wait_for_timeout(100)
    else:
        pytest.fail("Upload hat nicht begonnen")
    # Erst freigeben, wenn die Anfrage hängt. Sonst geht der Teil, den der Browser noch
    # nicht abgeschickt hat, durch, der Upload schließt ab, und der Abbruch kommt zu spät (#164).
    for _ in range(300):
        if len(hanging) >= held:
            break
        page.wait_for_timeout(100)
    else:
        pytest.fail(f"Nur {len(hanging)} von {held} Anfragen hängen")
    page.unroute_all(behavior="ignoreErrors")
    page.reload()
    # Der Upload ist noch unfertig: Das ist die Voraussetzung des ganzen Tests.
    master = Master.objects.get()
    assert master.state == Master.State.UPLOADING, (
        f"Master ist {master.state}, {len(hanging)} hängen"
    )

    # Eben noch aktiv: Abbrechen fragt nach, ob er nicht in einem anderen Fenster läuft.
    dialogs = []
    page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.accept()))
    row = page.locator("table.masters tr[data-master-id]")
    row.locator("button.abort").click()
    row.locator("td:has-text('abgebrochen')").wait_for()
    assert "anderen Fenster" in dialogs[0]
    assert Master.objects.get().state == Master.State.ABORTED
    assert page.text_content("label[for=usage]").startswith("Belegt: 0\xa0Bytes")

    page.reload()
    assert page.locator("table.masters").count() == 0  # Reservierung frei, Master weg
    assert errors == []


def test_admin_laeuft_unter_scharfem_csp(live_server, campaign, operator, client, browser):
    """Statistik und Änderungsseiten laden ihre Skripte und Styles ohne Verstoß."""
    client.force_login(operator)
    session = client.cookies["sessionid"].value
    context = browser.new_context()
    context.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
    page = context.new_page()
    verstoesse = csp_violations(page)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(live_server.url + "/betrieb-test/")
    page.wait_for_load_state("networkidle")
    assert page.locator("div.statistik").count() == 1
    page.goto(live_server.url + "/betrieb-test/submissions/campaign/")
    page.wait_for_load_state("networkidle")
    assert verstoesse == []
    assert errors == []


def test_falsche_datei_wird_schon_beim_start_abgelehnt(
    live_server, campaign, s3_settings, browser, tmp_path
):
    """Der Uploader schickt den Anfang der Datei mit dem Start; der Server lehnt ab, bevor etwas
    hochgeladen wird, mit dem gewohnten Grund (#204). Solange er prüft: „Prüfe Header …“."""
    path = tmp_path / "m101_L.fits"
    path.write_bytes(fits(width=2000, height=1500, bitpix=8))

    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    verstoesse = csp_violations(page)
    page.goto(live_server.url)
    page.check("[name=consent_project_use]")
    page.click("button[type=submit]")
    page.wait_for_selector("#uploader", state="visible")

    # Den Start festhalten, um die Anzeige während der Prüfung zu sehen.
    held = []
    page.route(lambda url: url.endswith("/master/"), lambda route: held.append(route))
    page.set_input_files("#files", str(path))
    page.locator(".queue select").first.select_option("L")
    page.click(".uploader button.start")
    page.locator(".queue .status:has-text('Prüfe Header')").wait_for()
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    body = held[0].request.post_data_buffer
    held[0].continue_()
    page.unroute_all(behavior="ignoreErrors")

    page.locator(
        ".queue .status:has-text('Weder 32-Bit-Gleitkomma noch 16-Bit-Ganzzahl (BITPIX = 8).')"
    ).wait_for()
    assert b'name="head"' in body
    assert len(body) < 1024**2 + 2048  # nur der Anfang, nicht die 3 MB
    assert not Master.objects.exists()
    assert errors == []
    assert verstoesse == []


def test_grosser_xisf_header_wird_beim_start_nachgeladen(
    live_server, campaign, s3_settings, browser, tmp_path
):
    """Ein XISF-Header über 1 MiB: Der Server verlangt beim Start mehr Bytes (`needBytes`), der
    Uploader schickt den Start mit so vielen erneut, und der Upload läuft (#204)."""
    gross = "x" * (header.HEAD_BYTES + 100_000)
    data = xisf(properties=[("Vorschau", "String", gross)], position=header.HEAD_BYTES + 200_000)
    path = tmp_path / "m101_L.xisf"
    path.write_bytes(data)

    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    starts = []
    page.on("request", lambda r: starts.append(r) if r.url.endswith("/master/") else None)
    page.goto(live_server.url)
    page.check("[name=consent_project_use]")
    page.click("button[type=submit]")
    page.wait_for_selector("#uploader", state="visible")
    page.set_input_files("#files", str(path))
    page.locator(".queue select").first.select_option("L")
    page.click(".uploader button.start")
    page.wait_for_selector("table.masters td:has-text('angenommen')", timeout=60_000)

    assert len(starts) == 2
    assert Master.objects.get().state == Master.State.ACCEPTED
    assert errors == []
