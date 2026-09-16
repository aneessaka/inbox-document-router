"""
Destination registry.

    destination:
      type: folder            # rest_api | folder | s3 | gdrive | webhook
      folder:
        root: /srv/documents
        path_template: "{account_id}/{doc_type}/{yyyy}-{mm}/{filename}"

Switching where documents land is a config change and a restart. Adding a new
destination is one file and one line here.
"""
from __future__ import annotations

from .base import (Delivery, DeliveryResult, Destination, PermanentDeliveryError,
                   safe_name)
from .folder import FolderDestination
from .gdrive import GoogleDriveDestination
from .rest_api import RestApiDestination
from .s3 import S3Destination
from .webhook import WebhookDestination

DESTINATIONS: dict[str, type[Destination]] = {
    "rest_api": RestApiDestination,
    "folder": FolderDestination,
    "s3": S3Destination,
    "gdrive": GoogleDriveDestination,
    "webhook": WebhookDestination,
}

__all__ = ["Delivery", "DeliveryResult", "Destination", "PermanentDeliveryError",
           "DESTINATIONS", "build_destination", "safe_name"]


def build_destination(rules) -> Destination:
    """Construct the destination this deployment is configured for."""
    cfg = rules.raw.get("destination") or {"type": "rest_api"}
    kind = cfg.get("type", "rest_api")
    if kind not in DESTINATIONS:
        raise PermanentDeliveryError(
            f"unknown destination type {kind!r}; available: {sorted(DESTINATIONS)}")
    reliability = rules.raw.get("reliability") or {}
    adapter_cfg = dict(cfg.get(kind) or {})
    # A single place to say "give up after N seconds", honoured by every
    # adapter that talks over a network.
    if "upload_timeout_seconds" in reliability:
        adapter_cfg.setdefault("timeout_seconds", reliability["upload_timeout_seconds"])
    return DESTINATIONS[kind](
        config=adapter_cfg,
        retries=int(reliability.get("upload_retries", 3)),
        backoff=list(reliability.get("retry_backoff_seconds", [2, 8, 30])),
    )
