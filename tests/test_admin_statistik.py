"""Statistik als Startseite des Admin, bei einem bekannten Datenbestand (Ticket #29)."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from admin_helper import ADMIN, submission_url
from django.utils import timezone
from files import fits, xisf
from uploads_helper import new_submission, start, start_with_head, upload

from submissions.models import Master, Submission

pytestmark = pytest.mark.django_db

GIB = 1024**3
BERLIN = ZoneInfo("Europe/Berlin")
L_DATA = fits()
HA_DATA = xisf()


@pytest.fixture
def bestand(campaign, valid_form, settings, tmp_path, operator_client):
    """A: L + Hα angenommen. B: Dublette von A, zwei abgelehnt, zwei vorab abgelehnt.
    C: ein Upload läuft.
    D: gelöscht. E: ein abgebrochener Upload."""
    settings.STORAGE_LOCAL_DIR = tmp_path
    a_client, a = new_submission(valid_form)
    upload(a_client, a.reference, L_DATA, channel="L")
    upload(a_client, a.reference, HA_DATA, channel="Ha", filename="ha.xisf")

    b_client, b = new_submission(valid_form)
    upload(b_client, b.reference, L_DATA, channel="L")
    upload(b_client, b.reference, fits(bitpix=16), channel="R", filename="r.fits", lying=True)
    upload(b_client, b.reference, fits(), channel="RGB", filename="rgb.fits", lying=True)
    start_with_head(b_client, b.reference, fits(bitpix=16), channel="G")  # vorab abgelehnt
    start_with_head(b_client, b.reference, xisf(), filename="falsch.fits")  # vorab abgelehnt

    c_client, c = new_submission(valid_form)
    start(c_client, c.reference, size=10_000)

    d_client, d = new_submission(valid_form)
    upload(d_client, d.reference, fits(width=9), channel="B", filename="b.fits")
    operator_client.post(submission_url(d, "loeschen/"))

    e_client, e = new_submission(valid_form)
    master_id = start(e_client, e.reference, size=20_000).json()["masterId"]
    e_client.post(f"/submission/{e.reference}/master/{master_id}/abbrechen/")
    return {"a": a, "b": b, "c": c, "d": d, "e": e}


def statistik(client):
    response = client.get(ADMIN)
    assert response.status_code == 200
    return response, response.context["statistik"]


def test_submissions_aktiv_und_geloescht(operator_client, bestand):
    _, s = statistik(operator_client)
    assert s.submissions_active == 4
    assert s.submissions_deleted == 1


def test_master_je_zustand(operator_client, bestand):
    _, s = statistik(operator_client)
    assert dict(s.masters_by_state) == {
        "im Upload": 1,
        "angenommen": 3,
        "abgelehnt": 2,
        "abgebrochen": 1,
    }


def aufgeben(submission):
    """Der laufende Upload von `submission` ist aufgegeben (älter als `STALE_AFTER`), aber noch
    nicht geräumt."""
    Master.objects.filter(submission=submission, state=Master.State.UPLOADING).update(
        created_at=timezone.now() - dt.timedelta(days=8)
    )


def test_aufgegebener_upload_zaehlt_als_abgebrochen(operator_client, bestand):
    aufgeben(bestand["c"])
    _, s = statistik(operator_client)
    assert dict(s.masters_by_state) == {
        "im Upload": 0,
        "angenommen": 3,
        "abgelehnt": 2,
        "abgebrochen": 2,
    }
    assert s.reserved == 0


def test_statistik_schreibt_nicht(operator_client, bestand):
    """Die Statistik räumt aufgegebene Uploads nicht ab, sie liest nur (#198)."""
    aufgeben(bestand["c"])
    statistik(operator_client)
    assert Master.objects.filter(submission=bestand["c"], state=Master.State.UPLOADING).exists()


def test_angenommene_master_je_kanal(operator_client, bestand):
    _, s = statistik(operator_client)
    assert {c.label: (c.count, c.size) for c in s.channels} == {
        "L": (2, 2 * len(L_DATA)),
        "Hα": (1, len(HA_DATA)),
    }


def test_belegung_gegen_die_gesamtgrenze(operator_client, bestand):
    _, s = statistik(operator_client)
    assert s.accepted == 2 * len(L_DATA) + len(HA_DATA)
    assert s.reserved == 10_000
    assert s.used == s.accepted + 10_000
    assert s.global_cap == 400 * GIB


def test_dubletten(operator_client, bestand):
    _, s = statistik(operator_client)
    assert s.duplicates == 1


def test_ablehnungen_nach_kategorie_mit_link_zur_liste(operator_client, bestand):
    response, s = statistik(operator_client)
    counts = {r.label: r.count for r in s.rejections}
    assert counts["kein 32-Bit-Gleitkomma"] == 1
    assert counts["falsche Ebenen für den Kanal"] == 1
    assert counts["falsches Format"] == 0

    link = next(r.url for r in s.rejections if r.label == "kein 32-Bit-Gleitkomma")
    assert link in response.content.decode().replace("&amp;", "&")
    listed = operator_client.get(link).context["cl"].result_list
    assert [m.original_name for m in listed] == ["r.fits"]


def test_vorab_abgelehnte_als_eigene_zahl_je_kategorie(operator_client, bestand):
    """Beim Start abgelehnte Dateien haben keinen Master; sie zählen getrennt (#204)."""
    response, s = statistik(operator_client)
    early = {r.label: r.early for r in s.rejections}
    assert early["kein 32-Bit-Gleitkomma"] == 1
    assert early["falsches Format"] == 1
    assert early["falsche Ebenen für den Kanal"] == 0
    counts = {r.label: r.count for r in s.rejections}
    assert counts["kein 32-Bit-Gleitkomma"] == 1
    assert "vorab beim Start" in response.content.decode()


def test_verlauf_je_tag_in_berliner_zeit(operator_client, bestand):
    # 23:30 UTC am 10. Januar ist in Berlin schon der 11.
    Submission.objects.filter(pk=bestand["e"].pk).update(
        created_at=dt.datetime(2025, 1, 10, 23, 30, tzinfo=dt.UTC)
    )
    Master.objects.filter(submission=bestand["a"], channel="Ha").update(
        completed_at=dt.datetime(2025, 1, 10, 23, 30, tzinfo=dt.UTC)
    )
    _, s = statistik(operator_client)
    days = {d.day: d for d in s.days}
    today = timezone.now().astimezone(BERLIN).date()

    earlier = days[dt.date(2025, 1, 11)]
    assert (earlier.new_submissions, earlier.accepted, earlier.deletions) == (
        1,
        len(HA_DATA),
        0,
    )
    # Gelöschte Submissions fallen aus dem Verlauf heraus, ihre Löschung steht daneben.
    assert (days[today].new_submissions, days[today].deletions) == (3, 1)
    assert days[today].accepted == 2 * len(L_DATA)


def test_ohne_aktion_trotzdem_erreichbar(operator_client, db):
    assert operator_client.get(ADMIN).status_code == 200


def test_verlauf_graph_fuellt_luecken_und_summiert():
    from submissions.statistics import Day
    from submissions.verlauf import charts

    tage = [
        Day(dt.date(2025, 1, 4), new_submissions=1),
        Day(dt.date(2025, 1, 1), new_submissions=3),
    ]
    submissions, daten = charts(tage)
    assert submissions.total == "4"
    assert (submissions.first_day, submissions.last_day) == (
        dt.date(2025, 1, 1),
        dt.date(2025, 1, 4),
    )
    assert [b.height > 0 for b in submissions.bars] == [True, False, False, True]
    # Linie kumuliert: endet auf voller Höhe, steigt nie.
    ys = [float(p.split(",")[1]) for p in submissions.line.split()]
    assert ys == sorted(ys, reverse=True) and ys[-1] == 8
    assert daten.total == "0\xa0Bytes"
    assert charts([]) == []


def test_verlauf_graph_in_der_statistik(bestand, operator_client):
    html = operator_client.get(ADMIN).content.decode()
    assert html.count('<svg viewBox="0 0 640 180" role="img"') == 2
    assert "Neue Submissions: 4" in html
