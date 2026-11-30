from django.db import migrations


def clear_credit_without_consent(apps, schema_editor):
    """Begleitdatei und Manifest vertrauen `credit_name`: Altbestand ohne gültige Einwilligung
    zur Namensnennung wird anonym (Issue #152)."""
    Submission = apps.get_model("submissions", "Submission")
    Submission.objects.exclude(credit_name="").exclude(
        consents__kind="publish_credit", consents__revoked_at__isnull=True
    ).update(credit_name="")


class Migration(migrations.Migration):
    dependencies = [("submissions", "0013_kanal_aus_header")]

    operations = [migrations.RunPython(clear_credit_without_consent, migrations.RunPython.noop)]
