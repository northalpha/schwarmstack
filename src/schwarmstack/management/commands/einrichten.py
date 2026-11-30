"""Richtet eine Installation ein, bei jedem Start und ohne Wirkung beim zweiten Mal (#142).

Der Compose-Dienst `einrichten` führt das vor dem Start der App aus und bricht ab, solange
ein Demo-Wert aus der `.env.example` in einem Geheimnis steht. Es ersetzt, was `setup.sh`
für den Demo-Modus noch von Hand erledigt:

1. Datenbank migrieren.
2. Garage einrichten (Layout, Schlüssel, Bucket), wenn `GARAGE_ADMIN_URL` gesetzt ist.
3. CORS und Lifecycle im Bucket setzen und den Preflight prüfen (`s3_bucket_setup`).
4. Das erste Betreiber-Konto anlegen, wenn `ADMIN_USER` und `ADMIN_PASSWORD` gesetzt sind und
   es noch keinen Betreiber gibt.

Die Aktion legen die Betreiber danach im Admin an.
"""

import os
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from storage.garage import GarageAdmin, GarageError

# Die Vorlage .env.example trägt öffentlich bekannte Demo-Werte; mit ihnen darf nichts starten.
GEHEIMNISSE = (
    "DJANGO_SECRET_KEY",
    "ADMIN_PATH",
    "ADMIN_PASSWORD",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "GARAGE_RPC_SECRET",
    "GARAGE_ADMIN_TOKEN",
)


def demo_werte() -> list[str]:
    """Namen der Geheimnisse, in denen noch ein Demo-Wert aus der .env.example steht."""
    return [
        name
        for name in GEHEIMNISSE
        if (wert := os.environ.get(name, "")).startswith("demo") or "deadbeef" in wert
    ]


class Command(BaseCommand):
    help = "Migriert, richtet Speicher und erstes Betreiber-Konto ein (wiederholbar)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--cors-versuche",
            type=int,
            default=30,
            help="Wie oft der CORS-Preflight wiederholt wird (alle 3 s); Caddy braucht beim "
            "ersten Start einen Moment für das Zertifikat.",
        )

    def handle(self, *args, **opts):
        if demo := demo_werte():
            raise CommandError(
                f"In der .env steht noch ein Demo-Wert aus der .env.example: {', '.join(demo)}. "
                "Jeder Wert braucht für den echten Betrieb ein eigenes Geheimnis "
                "(Befehle in den Kommentaren der .env.example)."
            )
        self.stdout.write("Datenbank migrieren")
        call_command("migrate", interactive=False, verbosity=0)

        if settings.STORAGE_BACKEND == "s3":
            self._garage()
            self._bucket(opts["cors_versuche"])
        self._operator()

    def _garage(self):
        url = os.environ.get("GARAGE_ADMIN_URL", "")
        if not url:
            return
        token = os.environ.get("GARAGE_ADMIN_TOKEN", "")
        if not token:
            raise CommandError(
                "GARAGE_ADMIN_TOKEN fehlt (nötig, wenn GARAGE_ADMIN_URL gesetzt ist)."
            )
        self.stdout.write("Garage einrichten")
        garage = GarageAdmin(url, token)
        try:
            garage.wait_until_reachable()
            done = garage.setup(
                bucket=settings.S3_BUCKET,
                access_key_id=settings.S3_ACCESS_KEY_ID,
                secret_access_key=settings.S3_SECRET_ACCESS_KEY,
            )
        except GarageError as exc:
            raise CommandError(f"Garage lässt sich nicht einrichten: {exc}") from exc
        if done:
            self.stdout.write(f"  neu: {', '.join(done)}")

    def _bucket(self, attempts: int):
        origin = os.environ.get("PUBLIC_ORIGIN", "")
        if not origin:
            raise CommandError("PUBLIC_ORIGIN fehlt (Browser-Adresse der Seite, für CORS).")
        self.stdout.write("CORS im Bucket einrichten und prüfen")
        for attempt in range(1, attempts + 1):
            try:
                call_command("s3_bucket_setup", "--origin", origin, stdout=self.stdout)
                return
            except CommandError as exc:
                if attempt == attempts:
                    raise
                self.stdout.write(f"  Versuch {attempt}/{attempts}: {exc}")
                time.sleep(3)

    def _operator(self):
        user = os.environ.get("ADMIN_USER", "")
        password = os.environ.get("ADMIN_PASSWORD", "")
        if not user or not password:
            return
        model = get_user_model()
        if model.objects.filter(is_superuser=True).exists():
            return
        model.objects.create_superuser(user, os.environ.get("ADMIN_EMAIL", ""), password)
        self.stdout.write(f"Betreiber-Konto angelegt: {user}")
