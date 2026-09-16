"""S3-compatible object storage (AWS S3, Cloudflare R2, MinIO, Backblaze B2)."""
from __future__ import annotations

import os

from .base import Delivery, Destination, PermanentDeliveryError, expand_env, render_path

DEFAULT_TEMPLATE = "{account_id}/{doc_type}/{yyyy}/{mm}/{filename}"


class S3Destination(Destination):
    name = "s3"

    def _client(self):
        try:
            import boto3            # imported lazily so the package is optional
        except ImportError as exc:
            raise PermanentDeliveryError(
                "destination 's3' needs boto3 — pip install boto3") from exc
        cfg = self.config
        kwargs = {}
        if cfg.get("endpoint_url"):
            kwargs["endpoint_url"] = expand_env(cfg["endpoint_url"], "destination.s3.endpoint_url")
        if cfg.get("region"):
            kwargs["region_name"] = cfg["region"]
        return boto3.client("s3", **kwargs)

    def _bucket(self) -> str:
        raw = self.config.get("bucket", "")
        if not raw:
            raise PermanentDeliveryError("destination.s3.bucket is not set")
        return expand_env(raw, "destination.s3.bucket")

    def _key(self, d: Delivery) -> str:
        prefix = self.config.get("prefix", "").strip("/")
        key = render_path(self.config.get("path_template", DEFAULT_TEMPLATE), d).lstrip("/")
        return f"{prefix}/{key}" if prefix else key

    def health(self) -> tuple[bool, str]:
        try:
            self._client().head_bucket(Bucket=self._bucket())
            return True, f"bucket {self._bucket()} reachable"
        except PermanentDeliveryError as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def _find(self, d: Delivery) -> str | None:
        """Objects carry the idempotency key in their metadata, so a repeat
        delivery is recognised even if the receipts table was lost."""
        try:
            client = self._client()
            key = self._key(d)
            head = client.head_object(Bucket=self._bucket(), Key=key)
            if head.get("Metadata", {}).get("idempotency-key") == d.idempotency_key:
                return f"s3://{self._bucket()}/{key}"
        except PermanentDeliveryError:
            raise
        except Exception:
            return None
        return None

    def _put(self, d: Delivery) -> tuple[str, bool]:
        client = self._client()
        key = self._key(d)
        meta = {"idempotency-key": d.idempotency_key,
                "account-id": d.account_id, "doc-type": d.doc_type}
        for k, v in (d.metadata or {}).items():
            if v is not None:
                meta[str(k).replace("_", "-")[:120]] = str(v)[:500]
        extra = {"Metadata": meta}
        if self.config.get("sse"):
            extra["ServerSideEncryption"] = self.config["sse"]
        if self.config.get("storage_class"):
            extra["StorageClass"] = self.config["storage_class"]
        client.put_object(Bucket=self._bucket(), Key=key, Body=d.content, **extra)
        return f"s3://{self._bucket()}/{key}", False
