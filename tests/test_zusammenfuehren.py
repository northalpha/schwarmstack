"""Submissions zusammenführen: Fachverhalten (Ticket #31)."""

import json

import pytest
from admin_helper import log_messages
from files import fits
from uploads_helper import start

from submissions import protokoll, services
from submissions.models import Master, Submission

pytestmark = pytest.mark.django_db


@pytest.fixture
def operator_actor(operator):
    return protokoll.Operator(operator)


@pytest.fixture
def zwei(participant, another):
    """Ziel und Quelle: zwei Submissions derselben Person in zwei Browsern."""
    return participant, another()


def merge(operator_actor, target, source):
    return services.merge_submissions(
        Submission.objects.get(pk=target.pk),
        Submission.objects.get(pk=source.pk),
        actor=operator_actor,
    )


def test_master_der_quelle_gehoeren_danach_dem_ziel(zwei, operator_actor):
    ziel, quelle = zwei
    master_ziel = ziel.upload(fits(width=5), channel="L")
    master_quelle = quelle.upload(fits(width=6), channel="R")

    merge(operator_actor, ziel.submission, quelle.submission)

    master_ziel.refresh_from_db()
    master_quelle.refresh_from_db()
    assert master_ziel.submission == ziel.submission
    assert master_quelle.submission == ziel.submission
    assert ziel.used() == master_ziel.size + master_quelle.size


def test_quelle_bleibt_als_alias_ohne_angaben(zwei, operator_actor):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)

    alias = Submission.objects.get(pk=quelle.submission.pk)
    assert alias.merged_into == ziel.submission
    assert alias.merged_at is not None
    assert alias.credit_name == ""
    assert alias.setup_description == ""
    assert alias.reference == quelle.reference


def test_zusammenfuehren_steht_an_beiden_im_protokoll(zwei, operator_actor):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)

    assert any(quelle.reference in m for m in log_messages(ziel.submission))
    assert any(ziel.reference in m for m in log_messages(quelle.submission))


# -- Gültige Paare und Zeitfenster ---------------------------------------------


def test_gleiche_submission_wird_abgelehnt(zwei, operator_actor):
    ziel, _ = zwei
    with pytest.raises(services.MergeRefused):
        merge(operator_actor, ziel.submission, ziel.submission)


def test_geloeschte_oder_zusammengefuehrte_werden_abgelehnt(zwei, another, operator_actor):
    ziel, quelle = zwei
    dritte = another()
    services.delete_submission(dritte.submission, actor=operator_actor)
    with pytest.raises(services.MergeRefused):
        merge(operator_actor, ziel.submission, dritte.submission)
    with pytest.raises(services.MergeRefused):
        merge(operator_actor, dritte.submission, ziel.submission)

    merge(operator_actor, ziel.submission, quelle.submission)
    with pytest.raises(services.MergeRefused):  # Alias als Quelle
        merge(operator_actor, ziel.submission, quelle.submission)
    with pytest.raises(services.MergeRefused):  # Alias als Ziel
        merge(operator_actor, quelle.submission, ziel.submission)


def test_laufender_upload_blockiert(zwei, operator_actor):
    from uploads_helper import start

    ziel, quelle = zwei
    assert start(quelle.client, quelle.reference, size=10_240).status_code == 201
    with pytest.raises(services.MergeRefused) as refused:
        merge(operator_actor, ziel.submission, quelle.submission)
    assert "Upload" in refused.value.reasons[0]
    assert not Submission.objects.get(pk=quelle.submission.pk).is_merged


def test_nach_dem_endgueltigen_export_nicht_mehr(zwei, operator_actor, campaign):
    from django.utils import timezone

    from submissions import window

    ziel, quelle = zwei
    campaign.exported_at = timezone.now()
    campaign.save()
    with pytest.raises(window.NotAllowed):
        merge(operator_actor, ziel.submission, quelle.submission)


def test_teilnehmende_duerfen_nicht_zusammenfuehren(zwei):
    ziel, quelle = zwei
    with pytest.raises(ValueError):
        services.merge_submissions(ziel.submission, quelle.submission, actor=protokoll.PARTICIPANT)


def test_aliase_der_quelle_zeigen_danach_aufs_ziel(zwei, another, operator_actor):
    ziel, quelle = zwei
    frueher = another()
    merge(operator_actor, quelle.submission, frueher.submission)
    merge(operator_actor, ziel.submission, quelle.submission)
    assert Submission.objects.get(pk=frueher.submission.pk).merged_into == ziel.submission


# -- Quote ----------------------------------------------------------------------


def test_summe_ueber_der_quote_ist_erlaubt_und_bremst_neue_uploads(zwei, operator_actor, campaign):
    from uploads_helper import start

    ziel, quelle = zwei
    ziel.upload(fits(width=5), channel="L")
    quelle.upload(fits(width=6), channel="R")
    campaign.quota = ziel.used() - 1
    campaign.save()

    merge(operator_actor, ziel.submission, quelle.submission)

    assert start(ziel.client, ziel.reference, size=10_240).status_code != 201


# -- Namensnennung ---------------------------------------------------------------


@pytest.fixture
def anonym_form(valid_form):
    return {k: v for k, v in valid_form.items() if k != "consent_publish_credit"} | {
        "credit_name": ""
    }


def test_nennung_bleibt_nur_wenn_beide_sie_erteilt_haben(zwei, operator_actor):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)
    ziel_neu = Submission.objects.get(pk=ziel.submission.pk)
    assert ziel_neu.credit_name == "Ada Sternguck"
    assert ziel_neu.publishes_credit


def test_ohne_nennung_der_quelle_wird_das_ziel_anonym(participant, anonym_form, operator_actor):
    from uploads_helper import Participant

    quelle = Participant(anonym_form)
    ziel = participant
    preview = merge(operator_actor, ziel.submission, quelle.submission)

    ziel_neu = Submission.objects.get(pk=ziel.submission.pk)
    assert preview.credit_dropped
    assert ziel_neu.credit_name == ""
    assert not ziel_neu.publishes_credit
    consent = ziel_neu.consents.get(kind="publish_credit")
    assert consent.revoked_at is not None  # bleibt als Nachweis stehen
    assert any(
        "durch Zusammenführen, nicht durch Teilnehmende" in m for m in log_messages(ziel_neu)
    )


def test_ohne_nennung_des_ziels_bleibt_es_anonym(anonym_form, another, operator_actor):
    from uploads_helper import Participant

    ziel = Participant(anonym_form)
    quelle = another()
    preview = merge(operator_actor, ziel.submission, quelle.submission)
    assert not preview.credit_dropped
    assert Submission.objects.get(pk=ziel.submission.pk).credit_name == ""


def test_name_und_setup_der_quelle_verschwinden_die_einwilligungen_bleiben(zwei, operator_actor):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)
    alias = Submission.objects.get(pk=quelle.submission.pk)
    assert alias.credit_name == "" and alias.setup_description == ""
    assert {c.kind for c in alias.consents.all()} == {"project_use", "publish_credit"}
    assert {c.kind for c in Submission.objects.get(pk=ziel.submission.pk).consents.all()} == {
        "project_use",
        "publish_credit",
    }


def test_loeschung_des_ziels_loescht_auch_die_einwilligungen_der_aliase(zwei, operator_actor):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)
    services.delete_submission(Submission.objects.get(pk=ziel.submission.pk), actor=operator_actor)
    assert not Submission.objects.get(pk=quelle.submission.pk).consents.exists()


# -- Dubletten --------------------------------------------------------------------


def test_dublette_zwischen_beiden_loescht_den_juengeren(zwei, operator_actor, storage_dir):
    ziel, quelle = zwei
    aelter = ziel.upload(fits(width=5), channel="L")
    juenger = quelle.upload(fits(width=5), channel="L")
    behalten = quelle.upload(fits(width=6), channel="R")

    preview = merge(operator_actor, ziel.submission, quelle.submission)

    assert [m.public_id for m in preview.duplicates] == [juenger.public_id]
    assert not Master.objects.filter(pk=juenger.pk).exists()
    assert not (storage_dir / "objects" / juenger.key).exists()
    assert Master.objects.filter(pk=aelter.pk, submission=ziel.submission).exists()
    assert Master.objects.filter(pk=behalten.pk, submission=ziel.submission).exists()
    assert ziel.used() == aelter.size + behalten.size


def test_dublette_in_dritter_submission_zeigt_danach_auf_den_verbliebenen(
    zwei, another, operator_actor
):
    ziel, quelle = zwei
    dritte = another()
    original = ziel.upload(fits(width=5), channel="L")
    quelle_master = quelle.upload(fits(width=5), channel="L")
    dublette = dritte.upload(fits(width=5), channel="L")
    assert dublette.duplicate_of == original

    merge(operator_actor, ziel.submission, quelle.submission)

    dublette.refresh_from_db()
    assert not Master.objects.filter(pk=quelle_master.pk).exists()
    assert dublette.duplicate_of == original


# -- Foto -------------------------------------------------------------------------


def _with_photo(participant):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from photo_files import foto

    response = participant.client.post(
        f"/submission/{participant.reference}/aendern/foto/",
        {
            "equipment_photo": SimpleUploadedFile("f.jpg", foto("jpeg"), "image/jpeg"),
            "consent_equipment_photo": "on",
        },
    )
    assert response.status_code == 302
    return Submission.objects.get(pk=participant.submission.pk).photo


def test_foto_des_ziels_gewinnt_das_der_quelle_wird_geloescht(zwei, operator_actor, storage_dir):
    ziel, quelle = zwei
    foto_ziel = _with_photo(ziel)
    foto_quelle = _with_photo(quelle)

    merge(operator_actor, ziel.submission, quelle.submission)

    assert Submission.objects.get(pk=ziel.submission.pk).photo.pk == foto_ziel.pk
    assert not (storage_dir / "objects" / foto_quelle.key).exists()
    consent = Submission.objects.get(pk=quelle.submission.pk).consents.get(kind="equipment_photo")
    assert consent.revoked_at is not None


def test_foto_nur_bei_der_quelle_wandert_mit_einwilligung_ans_ziel(
    zwei, operator_actor, storage_dir
):
    ziel, quelle = zwei
    foto_quelle = _with_photo(quelle)

    merge(operator_actor, ziel.submission, quelle.submission)

    ziel_neu = Submission.objects.get(pk=ziel.submission.pk)
    assert ziel_neu.photo.pk == foto_quelle.pk
    assert (storage_dir / "objects" / foto_quelle.key).exists()
    assert ziel_neu.consents.get(kind="equipment_photo").revoked_at is None


# -- Begleitdateien ---------------------------------------------------------------


def test_begleitdateien_nennen_das_ziel_und_die_quelle(zwei, operator_actor, storage_dir):
    ziel, quelle = zwei
    master = quelle.upload(fits(width=6), channel="R")
    key = master.key  # die Quell-ID steckt im Schlüssel und bleibt es

    merge(operator_actor, ziel.submission, quelle.submission)

    master.refresh_from_db()
    assert master.key == key and key.startswith(quelle.reference + "/")
    data = json.loads((storage_dir / "objects" / master.sidecar_key).read_text())
    assert data["reference"] == ziel.reference
    assert data["merged_from"] == [quelle.reference]


# -- Zugang über den Alias (Cookie) ---------------------------------------------


def test_alte_kennung_fuehrt_auf_das_ziel_und_zeigt_alle_master(zwei, operator_actor):
    ziel, quelle = zwei
    ziel.upload(fits(width=5), channel="L", filename="vom_ziel.fits")
    quelle.upload(fits(width=6), channel="R", filename="von_der_quelle.fits")
    merge(operator_actor, ziel.submission, quelle.submission)

    response = quelle.client.get(f"/submission/{quelle.reference}/")
    assert response.status_code == 302
    assert response["Location"] == f"/submission/{ziel.reference}/"
    page = quelle.client.get(response["Location"]).content.decode()
    assert "vom_ziel.fits" in page and "von_der_quelle.fits" in page


def test_browser_der_quelle_arbeitet_auf_dem_ziel_weiter(zwei, operator_actor):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)

    master = Master.objects.get(
        public_id=start(quelle.client, ziel.reference, filename="neu.fits", size=10_240).json()[
            "masterId"
        ]
    )
    assert master.submission == ziel.submission


def test_fremder_browser_kommt_weiter_nicht_ans_ziel(zwei, another, operator_actor):
    ziel, quelle = zwei
    fremd = another()
    merge(operator_actor, ziel.submission, quelle.submission)
    assert fremd.client.get(f"/submission/{ziel.reference}/").status_code == 404
    assert fremd.client.get(f"/submission/{quelle.reference}/").status_code == 404


def test_ziel_und_alias_im_selben_browser_zaehlen_einmal(
    client, campaign, valid_form, operator_actor
):
    for _ in range(2):
        client.post("/neu/", valid_form)
    ziel, quelle = Submission.objects.order_by("pk")
    merge(operator_actor, ziel, quelle)
    page = client.get(f"/submission/{ziel.reference}/").content.decode()
    assert quelle.reference not in page  # kein zweiter Eintrag zum Wechseln
    assert client.get("/neu/").status_code == 200  # beide zählten sonst schon zwei von drei


def test_nach_loeschung_des_ziels_zeigt_die_alte_kennung_geloescht(zwei, operator_actor):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)
    services.delete_submission(Submission.objects.get(pk=ziel.submission.pk), actor=operator_actor)
    response = quelle.client.get(f"/submission/{quelle.reference}/", follow=True)
    assert response.status_code == 200
    assert "gelöscht" in response.content.decode()


# -- Statistik, Community-Zahlen, Export --------------------------------------------


def test_alias_zaehlt_nicht_als_submission(zwei, operator_actor):
    from submissions import statistics

    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)

    stats = statistics.compute()
    assert stats.submissions_active == 1
    assert sum(day.new_submissions for day in stats.days) == 1
    assert statistics.community_numbers()["submissions"] == 1


def test_manifest_fuehrt_den_alias_ohne_angaben_auf(zwei, operator_actor, campaign):
    from submissions import export

    ziel, quelle = zwei
    quelle.upload(fits(width=6), channel="R")
    merge(operator_actor, ziel.submission, quelle.submission)

    entries = {e["reference"]: e for e in export.manifest(campaign)["submissions"]}
    assert entries[quelle.reference]["merged_into"] == ziel.reference
    assert "credit_name" not in entries[quelle.reference]
    assert len(entries[ziel.reference]["masters"]) == 1


def _manifest_entries(campaign):
    from submissions import export

    return {e["reference"]: e for e in export.manifest(campaign)["submissions"]}


def test_manifest_nennt_die_einwilligungen_der_quelle_beim_ziel(zwei, operator_actor, campaign):
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)

    entries = _manifest_entries(campaign)
    (aus,) = entries[ziel.reference]["merged_from"]
    assert aus["reference"] == quelle.reference
    assert aus["merged_at"] and aus["created_at"]
    assert {c["kind"] for c in aus["consents"]} == {"project_use", "publish_credit"}
    assert all(c["text_version"] and c["granted_at"] for c in aus["consents"])
    # Der Alias-Eintrag bleibt ohne Einwilligungen.
    assert "consents" not in entries[quelle.reference]
    assert entries[ziel.reference]["merged_from"][0].keys().isdisjoint({"credit_name"})


def test_manifest_ohne_zusammenfuehrung_hat_leeres_merged_from(participant, campaign):
    assert _manifest_entries(campaign)[participant.reference]["merged_from"] == []


def test_manifest_leitet_aus_der_quelle_keinen_namen_ab(
    participant, anonym_form, operator_actor, campaign
):
    from uploads_helper import Participant

    quelle = Participant(anonym_form)
    merge(operator_actor, participant.submission, quelle.submission)
    entry = _manifest_entries(campaign)[participant.reference]
    assert entry["credit_name"] is None
    assert "Sternguck" not in json.dumps(entry["merged_from"])


def test_manifest_fuehrt_ketten_flach(zwei, another, operator_actor, campaign):
    ziel, quelle = zwei
    frueher = another()
    merge(operator_actor, quelle.submission, frueher.submission)
    merge(operator_actor, ziel.submission, quelle.submission)
    entry = _manifest_entries(campaign)[ziel.reference]
    assert {m["reference"] for m in entry["merged_from"]} == {quelle.reference, frueher.reference}


def test_widerruf_einer_alias_einwilligung_nach_dem_export_wird_am_ziel_gemeldet(
    zwei, operator_actor, campaign, mailoutbox, settings
):
    from datetime import timedelta

    from django.utils import timezone

    from submissions import einwilligung

    settings.OPERATOR_EMAILS = ["betrieb@example.org"]
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)
    campaign.starts_at = timezone.now() - timedelta(days=60)
    campaign.ends_at = timezone.now() - timedelta(days=10)
    campaign.exported_at = timezone.now() - timedelta(days=2)
    campaign.save()

    consent = Submission.objects.get(pk=quelle.submission.pk).consents.get(kind="publish_credit")
    einwilligung.revoke(consent, actor=protokoll.PARTICIPANT)

    assert Submission.objects.get(pk=ziel.submission.pk).amended_at is not None
    assert Submission.objects.get(pk=quelle.submission.pk).amended_at is None
    assert quelle.reference in mailoutbox[0].body


def test_loeschung_des_ziels_nach_dem_export_ist_ein_nachtrag_am_ziel(
    zwei, operator_actor, campaign, mailoutbox, settings
):
    from datetime import timedelta

    from django.utils import timezone

    settings.OPERATOR_EMAILS = ["betrieb@example.org"]
    ziel, quelle = zwei
    merge(operator_actor, ziel.submission, quelle.submission)
    campaign.starts_at = timezone.now() - timedelta(days=60)
    campaign.ends_at = timezone.now() - timedelta(days=10)
    campaign.exported_at = timezone.now() - timedelta(days=2)
    campaign.save()

    services.delete_submission(Submission.objects.get(pk=ziel.submission.pk), actor=operator_actor)

    assert Submission.objects.get(pk=ziel.submission.pk).amended_at is not None
    assert not Submission.objects.get(pk=quelle.submission.pk).consents.exists()
    entry = _manifest_entries(campaign)[ziel.reference]
    assert entry["amended_at"] and "merged_from" not in entry
    assert len(mailoutbox) == 1


# -- Löschfrist ---------------------------------------------------------------------


def test_loeschfrist_loescht_auch_zusammengefuehrte_submissions(
    zwei, operator_actor, campaign, mailoutbox, settings
):
    from datetime import timedelta

    from django.core.management import call_command
    from django.utils import timezone

    settings.OPERATOR_EMAILS = ["betrieb@example.org"]
    ziel, quelle = zwei
    ziel.upload(fits(width=5), channel="L")
    merge(operator_actor, ziel.submission, quelle.submission)
    campaign.starts_at = timezone.now() - timedelta(days=90)
    campaign.ends_at = timezone.now() - timedelta(days=32)
    campaign.exported_at = timezone.now() - timedelta(days=31)
    campaign.save()

    call_command("delete_after_export")

    assert Submission.objects.count() == 0


# -- Setup, Foto-Einwilligung, Speicherfehler (Review) ---------------------------------


def test_setup_laesst_sich_im_selben_schritt_anpassen(zwei, operator_actor):
    ziel, quelle = zwei
    services.merge_submissions(
        Submission.objects.get(pk=ziel.submission.pk),
        Submission.objects.get(pk=quelle.submission.pk),
        actor=operator_actor,
        setup_description="RedCat 51 und zweite Kamera",
    )
    assert (
        Submission.objects.get(pk=ziel.submission.pk).setup_description
        == "RedCat 51 und zweite Kamera"
    )


def test_foto_der_quelle_geht_ans_ziel_auch_wenn_dort_nur_die_einwilligung_steht(
    zwei, operator_actor
):
    from django.conf import settings

    from submissions.models import Consent

    ziel, quelle = zwei
    Consent.objects.create(
        submission=ziel.submission,
        kind=Consent.Kind.EQUIPMENT_PHOTO,
        text_version=settings.CONSENT_TEXT_VERSION,
    )
    foto_quelle = _with_photo(quelle)

    merge(operator_actor, ziel.submission, quelle.submission)

    ziel_neu = Submission.objects.get(pk=ziel.submission.pk)
    assert ziel_neu.photo.pk == foto_quelle.pk
    valid = ziel_neu.consents.filter(kind="equipment_photo", revoked_at__isnull=True)
    assert valid.count() == 1


def test_speicherfehler_nach_dem_commit_nimmt_das_zusammenfuehren_nicht_zurueck(
    zwei, operator_actor, monkeypatch
):
    from storage import StorageError
    from submissions import ablage

    def fail(submission):
        raise StorageError("Speicher nicht erreichbar")

    ziel, quelle = zwei
    quelle.upload(fits(width=6), channel="R")
    monkeypatch.setattr(ablage, "write_sidecars", fail)

    merge(operator_actor, ziel.submission, quelle.submission)

    assert Submission.objects.get(pk=quelle.submission.pk).merged_into == ziel.submission
    assert any(quelle.reference in m for m in log_messages(ziel.submission))
