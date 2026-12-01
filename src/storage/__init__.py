"""Speicher für Master und Begleitdateien (ADR 0005, ADR 0009).

Eine kleine Schnittstelle mit zwei Adaptern: lokale Platte (Tests, lokale Entwicklung) und S3.
Der Browser lädt Master per Multipart-Upload direkt in den Speicher; der Server stellt nur
signierte Links für einzelne S3-Anfragen aus und liest danach Größe und Header.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

# Eigener Pfad für die Sicherungen der Datenbank (ADR 0006). Die Löschung nach der Löschfrist
# lässt ihn stehen; die Sicherungen laufen von selbst aus.
BACKUP_PREFIX = "sicherungen/"


class StorageError(Exception):
    """Gemeinsamer Fehler beider Adapter; Aufrufer fangen ihn, nie ein blankes `Exception`."""


class NotFound(StorageError):
    """Das Objekt (oder der Multipart-Upload) gibt es im Speicher nicht."""


@dataclass(frozen=True)
class S3Request:
    """Eine S3-Anfrage, die der Browser mit einem signierten Link ausführt."""

    method: str
    key: str
    upload_id: str | None = None
    part_number: int | None = None
    # Länge genau dieses Teils. Sie steht in der Signatur; der Speicher lehnt jede andere ab (#166).
    content_length: int | None = None


class Storage(Protocol):
    def presign(self, request: S3Request) -> str: ...
    def size(self, key: str) -> int | None: ...
    def read_head(self, key: str, length: int) -> bytes: ...
    def delete(self, key: str) -> None: ...
    def put_json(self, key: str, data: dict) -> None: ...
    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        """Legt ein kleines Objekt (Equipment-Foto, ADR 0005) ab, das durch den Server läuft."""
        ...

    def read(self, key: str) -> bytes:
        """Liest ein ganzes kleines Objekt; für Equipment-Fotos, die die App ausliefert."""
        ...

    def abort_multipart(self, key: str, upload_id: str) -> None: ...
    def ensure_reachable(self) -> None:
        """Wirft eine Ausnahme, wenn der Speicher nicht erreichbar ist."""
        ...

    def download_url(self, key: str, seconds: int | None = None) -> str:
        """Zeitlich begrenzter Link, mit dem ein Betreiber genau dieses Objekt herunterlädt.

        Ohne `seconds` gilt er so lange wie die Links für den Upload (`UPLOAD_LINK_SECONDS`).
        """
        ...

    def keys(self) -> Iterator[str]:
        """Alle Objekt-Schlüssel im Speicher, z. B. für die Löschung nach der Löschfrist."""
        ...


def get_storage() -> Storage:
    """Der Adapter zu den aktuellen Einstellungen; er wird geteilt, solange sie gleich bleiben
    (der S3-Adapter baut beim Anlegen zwei boto3-Clients)."""
    return _build(
        settings.STORAGE_BACKEND,
        str(getattr(settings, "STORAGE_LOCAL_DIR", "")),
        settings.S3_BUCKET,
        settings.S3_ENDPOINT_URL,
        settings.S3_REGION,
        settings.S3_ACCESS_KEY_ID,
        settings.S3_SECRET_ACCESS_KEY,
        settings.S3_ADDRESSING_STYLE,
        settings.UPLOAD_LINK_SECONDS,
    )


@lru_cache(maxsize=4)
def _build(backend, local_dir, bucket, endpoint_url, region, key_id, secret, style, link_seconds):
    if backend == "local":
        from .local import LocalStorage

        return LocalStorage(local_dir)
    if backend == "s3":
        from .s3 import S3Storage

        return S3Storage(
            bucket=bucket,
            endpoint_url=endpoint_url,
            region=region,
            access_key_id=key_id,
            secret_access_key=secret,
            addressing_style=style,
            link_seconds=link_seconds,
        )
    raise ImproperlyConfigured(f"Unbekannter Speicher: {backend!r}")
