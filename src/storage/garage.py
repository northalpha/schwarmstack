"""Garage einrichten über seine Admin-API (v2): Layout, Schlüssel, Bucket.

Das Garage-Image hat keine Shell und kein Werkzeug außer `/garage`; so läuft die Einrichtung
aus dem App-Image heraus, ohne Skript auf dem Host (Ticket #142, ADR 0011). Alles hier ist
wiederholbar: Was schon da ist, bleibt unverändert.
"""

import json
import time
import urllib.error
import urllib.request

# Garage erlaubt für einen einzelnen Knoten jede Kapazität; sie ist dort nur ein Gewicht.
ZONE = "dc1"
CAPACITY = 1_000_000_000


class GarageError(Exception):
    pass


class GarageAdmin:
    def __init__(self, url: str, token: str, *, timeout: float = 10):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def call(self, path: str, body: dict | None = None, **query: str) -> dict:
        url = f"{self.url}/v2/{path}"
        if query:
            url += "?" + "&".join(f"{k}={v}" for k, v in query.items())
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(  # noqa: S310  # URL kommt aus der .env der Betreiber
            url,
            data=data,
            method="POST" if body is not None else "GET",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                raw = response.read()
        except urllib.error.HTTPError as exc:
            # Garage meldet "kein solcher Schlüssel" je nach Aufruf mit 404 oder 500; der Code im
            # Körper ist verlässlich.
            try:
                code = json.loads(exc.read()).get("code", "")
            except ValueError:
                code = ""
            raise GarageError(f"{path}: HTTP {exc.code} {code}".strip()) from exc
        return json.loads(raw) if raw.strip() else {}

    def exists(self, path: str, **query: str) -> bool:
        try:
            self.call(path, **query)
        except GarageError as exc:
            if "NoSuch" in str(exc):
                return False
            raise
        return True

    def wait_until_reachable(self, seconds: int = 60) -> None:
        deadline = time.monotonic() + seconds
        while True:
            try:
                self.call("GetClusterStatus")
                return
            except (GarageError, OSError) as exc:
                if time.monotonic() > deadline:
                    raise GarageError(f"Garage antwortet nicht unter {self.url}: {exc}") from exc
                time.sleep(1)

    def setup(self, *, bucket: str, access_key_id: str, secret_access_key: str) -> list[str]:
        """Richtet Layout, Schlüssel und Bucket ein; gibt zurück, was neu entstanden ist."""
        done = []
        status = self.call("GetClusterStatus")
        node = status["nodes"][0]
        if node.get("role") is None:
            self.call(
                "UpdateClusterLayout",
                {"roles": [{"id": node["id"], "zone": ZONE, "capacity": CAPACITY, "tags": []}]},
            )
            version = self.call("GetClusterLayout")["version"]
            self.call("ApplyClusterLayout", {"version": version + 1})
            done.append("Layout")
        if not self.exists("GetKeyInfo", id=access_key_id):
            self.call(
                "ImportKey",
                {
                    "accessKeyId": access_key_id,
                    "secretAccessKey": secret_access_key,
                    "name": "schwarmstack",
                },
            )
            done.append("Schlüssel")
        if not self.exists("GetBucketInfo", globalAlias=bucket):
            self.call("CreateBucket", {"globalAlias": bucket})
            done.append("Bucket")
        bucket_id = self.call("GetBucketInfo", globalAlias=bucket)["id"]
        self.call(
            "AllowBucketKey",
            {
                "bucketId": bucket_id,
                "accessKeyId": access_key_id,
                "permissions": {"read": True, "write": True, "owner": True},
            },
        )
        return done
