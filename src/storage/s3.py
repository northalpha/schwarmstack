"""Speicher im S3-kompatiblen Bucket (Hetzner in Produktion, Garage in CI).

Der Server spricht S3 nur für Größe, Range Request, Löschen, Auflisten, Begleitdateien,
Equipment-Fotos (sie laufen durch den Server) und Download-Links für Betreiber; die Master selbst
lädt der Browser mit signierten Links direkt hoch (ADR 0005).
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import NotFound, S3Request, StorageError

_MISSING = {"404", "NoSuchKey", "NotFound", "NoSuchUpload"}


@contextmanager
def _translated():
    """S3-Fehler als Fehler der Schnittstelle: fehlendes Objekt -> NotFound, sonst StorageError."""
    try:
        yield
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        raise (NotFound if code in _MISSING else StorageError)(str(exc)) from exc
    except BotoCoreError as exc:  # z. B. Verbindung nicht möglich
        raise StorageError(str(exc)) from exc


# S3-Anfrage des Browsers -> boto3-Operation
_OPERATIONS = {
    ("POST", False): "create_multipart_upload",
    ("PUT", True): "upload_part",
    ("GET", True): "list_parts",
    ("POST", True): "complete_multipart_upload",
    ("DELETE", True): "abort_multipart_upload",
}


class S3Storage:
    def __init__(
        self,
        *,
        bucket,
        endpoint_url=None,
        region=None,
        access_key_id=None,
        secret_access_key=None,
        addressing_style="virtual",
        link_seconds=900,
    ):
        self.bucket = bucket
        self.link_seconds = link_seconds
        verbindung = dict(
            endpoint_url=endpoint_url or None,
            region_name=region or None,
            aws_access_key_id=access_key_id or None,
            aws_secret_access_key=secret_access_key or None,
        )
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": addressing_style},
            # Nur dort Prüfsummen, wo S3 sie verlangt (Garage und Hetzner kennen nicht alle).
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )
        self.client = boto3.client("s3", **verbindung, config=config)
        # Für /healthz: ein hängender Speicher soll schnell als nicht erreichbar gelten.
        self._erreichbarkeit = boto3.client(
            "s3",
            **verbindung,
            config=config.merge(
                Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1})
            ),
        )

    def presign(self, request: S3Request) -> str:
        operation = _OPERATIONS.get((request.method, request.upload_id is not None))
        if operation is None or (operation == "upload_part") != (request.part_number is not None):
            raise ValueError(f"Nicht signierbar: {request}")
        params = {"Bucket": self.bucket, "Key": request.key}
        if request.upload_id is not None:
            params["UploadId"] = request.upload_id
        if request.part_number is not None:
            params["PartNumber"] = request.part_number
            if request.content_length is not None:
                # Landet in X-Amz-SignedHeaders: S3 lehnt einen Teil anderer Länge ab (#166).
                params["ContentLength"] = request.content_length
        return self.client.generate_presigned_url(
            operation, Params=params, ExpiresIn=self.link_seconds
        )

    def size(self, key: str) -> int | None:
        try:
            with _translated():
                return self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"]
        except NotFound:
            return None

    def read_head(self, key: str, length: int) -> bytes:
        with _translated():
            response = self.client.get_object(
                Bucket=self.bucket, Key=key, Range=f"bytes=0-{length - 1}"
            )
            return response["Body"].read()

    def delete(self, key: str) -> None:
        with _translated():
            self.client.delete_object(Bucket=self.bucket, Key=key)

    def put_json(self, key: str, data: dict) -> None:
        self.put_bytes(
            key, json.dumps(data, ensure_ascii=False, indent=2).encode(), "application/json"
        )

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        with _translated():
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def read(self, key: str) -> bytes:
        with _translated():
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def abort_multipart(self, key: str, upload_id: str) -> None:
        with _translated():
            self.client.abort_multipart_upload(Bucket=self.bucket, Key=key, UploadId=upload_id)

    def ensure_reachable(self) -> None:
        self._erreichbarkeit.head_bucket(Bucket=self.bucket)

    def download_url(self, key: str, seconds: int | None = None) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=self.link_seconds if seconds is None else seconds,
        )

    def keys(self) -> Iterator[str]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket):
            for item in page.get("Contents", []):
                yield item["Key"]
