"""
Fire a JSON webhook and let the receiving system do the filing.

The escape hatch: any platform with an inbound webhook (Zapier, Make, n8n,
Retool, a client's own endpoint) becomes a valid destination without a new
adapter. The file goes base64-encoded in the body, so keep an eye on size
limits — over a few MB, prefer s3 or folder and send a reference instead.
"""
from __future__ import annotations

import base64
import os

from .base import Delivery, Destination, PermanentDeliveryError, expand_env, http_client

MAX_INLINE_BYTES = 8 * 1024 * 1024


class WebhookDestination(Destination):
    name = "webhook"

    def health(self) -> tuple[bool, str]:
        raw = self.config.get("url", "")
        if not raw:
            return False, "destination.webhook.url is not set"
        try:
            return True, f"posting to {expand_env(raw, 'destination.webhook.url')}"
        except PermanentDeliveryError as exc:
            return False, str(exc)

    def _put(self, d: Delivery) -> tuple[str, bool]:
        if not self.config.get("url"):
            raise PermanentDeliveryError("destination.webhook.url is not set")
        url = expand_env(self.config["url"], "destination.webhook.url")

        limit = int(self.config.get("max_inline_bytes", MAX_INLINE_BYTES))
        if len(d.content) > limit:
            raise PermanentDeliveryError(
                f"{len(d.content)} bytes exceeds the webhook inline limit of {limit}; "
                "use the s3 or folder destination for files this size")

        headers = {k: expand_env(str(v), f"destination.webhook.headers.{k}")
                   for k, v in (self.config.get("headers") or {}).items()}
        headers[self.config.get("idempotency_header", "Idempotency-Key")] = d.idempotency_key
        body = {
            "idempotency_key": d.idempotency_key,
            "account_id": d.account_id,
            "document_type": d.doc_type,
            "workflow": d.target_workflow,
            "filename": os.path.basename(d.filename),
            "content_base64": base64.b64encode(d.content).decode(),
            "metadata": d.metadata or {},
        }
        resp = http_client().post(url, headers=headers, json=body,
                                  timeout=int(self.config.get("timeout_seconds", 60)))

        if 200 <= resp.status_code < 300:
            try:
                ref = str(resp.json().get(self.config.get("response_id_field", "id"), ""))
            except Exception:
                ref = ""
            return ref or f"webhook:{resp.status_code}", False
        if 400 <= resp.status_code < 500 and resp.status_code != 429:
            raise PermanentDeliveryError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
