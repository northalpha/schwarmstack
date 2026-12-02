from django.core.management.base import BaseCommand

from submissions import masters


class Command(BaseCommand):
    help = (
        "Bricht verlassene Uploads (ohne Aktivität seit 48 Stunden) im Speicher ab und setzt die "
        "Master auf „abgebrochen“ (#162). Stündlich per Cron aufrufen."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Nur zählen, nichts abbrechen oder ändern."
        )

    def handle(self, *args, dry_run=False, **options):
        count = masters.abort_abandoned(dry_run=dry_run)
        verb = "würden abgebrochen" if dry_run else "abgebrochen"
        self.stdout.write(f"Verlassene Uploads {verb}: {count}")
