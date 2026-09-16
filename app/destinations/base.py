"""
Where a classified, routed document actually gets filed.

Most buyers of this system do not have a document API. They have a shared
drive, an S3 bucket, or a folder on a server. So the destination is an adapter
chosen in config, and every adapter honours the same two guarantees:

  1. An idempotency key is enough to make delivery safe to repeat. Calling
     deliver() twice with the same key must not create a second record.
  2. Failures are retried on a bounded backoff and then reported, never
     swallowed and never retried forever.

Adding a destination is one file implementing deliver(), plus a line in
DESTINATIONS. Nothing in the pipeline changes.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx

# One HTTP client for every HTTP-shaped destination. Building an httpx.Client
# costs ~600 ms on Windows (SSL context bootstrap); build_destination() runs
# once per email, so the client must outlive any adapter instance. Module
# scope, created on first use, safe for concurrent requests (httpx clients
# are thread-safe; each call passes its own timeout).
_HTTP: httpx.Client | None = None
_HTTP_LOCK = threading.Lock()


def http_client() -> httpx.Client:
    global _HTTP
    if _HTTP is None:
        with _HTTP_LOCK:
            if _HTTP is None:
                _HTTP = httpx.Client(timeout=60)
    return _HTTP


@dataclass
class Delivery:
    """One document, ready to be filed."""
    idempotency_key: str
    account_id: str
    doc_type: str
    target_workflow: str
    filename: str
    content: bytes
    metadata: dict = field(default_factory=dict)


@dataclass
class DeliveryResult:
    ok: bool
    ref: str = ""                 # id/path/url of the filed document
    attempts: int = 0
    deduplicated: bool = False    # destination recognised the key; nothing new created
    error: str = ""
    permanent: bool = False       # do not retry — a human must look


class Destination:
    """Base class. Subclasses implement _put() and, optionally, _find()."""

    name = "base"

    def __init__(self, config: dict, retries: int = 3, backoff: list[int] | None = None):
        self.config = config or {}
        self.retries = max(1, int(retries))
        self.backoff = backoff or [2, 8, 30]

    # -- implemented by subclasses -------------------------------------
    def _find(self, d: Delivery) -> str | None:
        """Return an existing reference for this key, or None. Destination-side
        duplicate guard — the second line of defence after the receipts table."""
        return None

    def _put(self, d: Delivery) -> tuple[str, bool]:
        """Do the delivery. Return (reference, was_deduplicated)."""
        raise NotImplementedError

    def health(self) -> tuple[bool, str]:
        """Cheap reachability check, for /health and pre-flight during setup."""
        return True, "no health check implemented"

    # -- shared retry policy, so no adapter reimplements backoff -------
    def deliver(self, d: Delivery) -> DeliveryResult:
        try:
            existing = self._find(d)
        except Exception:
            existing = None                 # a failed lookup must not block delivery
        if existing:
            return DeliveryResult(ok=True, ref=existing, attempts=0, deduplicated=True)

        last = ""
        for attempt in range(1, self.retries + 1):
            try:
                ref, dedup = self._put(d)
                return DeliveryResult(ok=True, ref=ref, attempts=attempt, deduplicated=dedup)
            except PermanentDeliveryError as exc:
                return DeliveryResult(ok=False, attempts=attempt, error=str(exc), permanent=True)
            except Exception as exc:
                last = f"{type(exc).__name__}: {exc}"
            if attempt < self.retries:
                time.sleep(self.backoff[min(attempt - 1, len(self.backoff) - 1)])
        return DeliveryResult(ok=False, attempts=self.retries, error=last)


class PermanentDeliveryError(Exception):
    """Retrying will not help — bad credentials, rejected payload, missing account."""


def expand_env(value: str, field: str) -> str:
    """
    Expand ${VAR} in a config value, refusing to carry an unset one through.

    os.path.expandvars leaves an unset variable as the literal text "${VAR}",
    which then passes any "is it set?" check — that is how a deployment ends up
    with a folder genuinely named ${DOCS_ROOT}.
    """
    import os as _os
    import re as _re

    raw = str(value or "")
    out = _os.path.expandvars(raw)
    leftover = _re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", out)
    if leftover:
        raise PermanentDeliveryError(
            f"{field} references environment variable(s) {leftover} that are not set")
    return out


def render_path(template: str, d: Delivery) -> str:
    """
    Expand a path template against the delivery. Used by every file-shaped
    destination so folder layout is a config string, not code.

    Available: {account_id} {doc_type} {workflow} {filename} {stem} {ext}
               {identifier} {statement_ref} {sha8} {yyyy} {mm} {dd}
    """
    import os
    import datetime as _dt

    stem, ext = os.path.splitext(d.filename)
    now = _dt.datetime.now(_dt.timezone.utc)
    meta = d.metadata or {}
    values = {
        "account_id": _safe(d.account_id),
        "doc_type": _safe(d.doc_type),
        "workflow": _safe(d.target_workflow or ""),
        "filename": _safe(d.filename),
        "stem": _safe(stem),
        "ext": ext.lstrip("."),
        "identifier": _safe(str(meta.get("identifier") or "")),
        "statement_ref": _safe(str(meta.get("statement_ref") or "")),
        "sha8": str(meta.get("sha256") or "")[:8],
        "yyyy": now.strftime("%Y"),
        "mm": now.strftime("%m"),
        "dd": now.strftime("%d"),
    }
    try:
        return template.format(**values)
    except KeyError as exc:
        raise PermanentDeliveryError(
            f"path_template references unknown field {exc}; available: {sorted(values)}") from exc


# Names Windows refuses outright, with or without an extension.
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_name(value: str) -> str:
    """
    Filesystem- and object-key-safe on every OS.

    Guards three separate ways a partner-supplied filename can hurt us: path
    traversal, characters Windows rejects, and reserved device names such as
    CON.pdf that raise OSError rather than creating a file.
    """
    bad = '<>:"\\|?*\x00' + "".join(chr(i) for i in range(1, 32))
    out = "".join("_" if c in bad else c for c in str(value)).replace("/", "_")
    out = out.strip(" .")
    stem, dot, ext = out.partition(".")
    if stem.upper() in _WINDOWS_RESERVED:
        out = f"_{stem}{dot}{ext}"
    return out[:180] or "unnamed"


# Kept for callers that used the private name.
_safe = safe_name
