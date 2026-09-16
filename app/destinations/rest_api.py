"""Generic authenticated REST endpoint — the shape most in-house apps expose."""
from __future__ import annotations

import os

from .base import Delivery, Destination, PermanentDeliveryError, expand_env, http_client


class RestApiDestination(Destination):
    name = "rest_api"

    def _client_bits(self) -> tuple[str, dict, int]:
        cfg = self.config
        raw_base = cfg.get("base_url") or os.environ.get("APP_API_BASE", "")
        if not raw_base:
            raise PermanentDeliveryError("destination.rest_api.base_url is not set")
        base = expand_env(raw_base, "destination.rest_api.base_url")
        token = expand_env(cfg.get("token") or os.environ.get("APP_API_TOKEN", ""),
                           "destination.rest_api.token") if (cfg.get("token") or os.environ.get("APP_API_TOKEN")) else ""
        headers = {k: expand_env(str(v), f"destination.rest_api.headers.{k}")
                   for k, v in (cfg.get("headers") or {}).items()}
        if token:
            headers.setdefault(cfg.get("auth_header", "Authorization"),
                               cfg.get("auth_scheme", "Bearer ") + token)
        return base.rstrip("/"), headers, int(cfg.get("timeout_seconds", 60))

    def health(self) -> tuple[bool, str]:
        try:
            base, headers, timeout = self._client_bits()
        except PermanentDeliveryError as exc:
            return False, str(exc)
        path = self.config.get("health_path")
        if not path:
            return True, f"configured for {base} (no health_path set)"
        try:
            r = http_client().get(f"{base}{path}", headers=headers, timeout=timeout)
            return (200 <= r.status_code < 300), f"GET {path} -> {r.status_code}"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def _put(self, d: Delivery) -> tuple[str, bool]:
        base, headers, timeout = self._client_bits()
        cfg = self.config
        url = base + cfg.get("path", "/api/v1/documents")
        headers = {**headers, cfg.get("idempotency_header", "Idempotency-Key"): d.idempotency_key}

        field_map = cfg.get("field_map") or {}
        data = {
            field_map.get("account_id", "account_id"): d.account_id,
            field_map.get("doc_type", "document_type"): d.doc_type,
            field_map.get("workflow", "workflow"): d.target_workflow,
            field_map.get("source", "source"): cfg.get("source_tag", "inbox-document-router"),
        }
        for k, v in (d.metadata or {}).items():
            data[f"{cfg.get('metadata_prefix', 'meta_')}{k}"] = str(v)
        for k, v in (cfg.get("extra_fields") or {}).items():
            data[k] = expand_env(str(v), f"destination.rest_api.extra_fields.{k}")

        files = {cfg.get("file_field", "file"): (os.path.basename(d.filename), d.content,
                                                 "application/octet-stream")}
        resp = http_client().post(url, headers=headers, data=data, files=files, timeout=timeout)

        if resp.status_code in (200, 201):
            try:
                body = resp.json()
            except Exception:
                return resp.text.strip()[:120] or "ok", False
            ref_field = cfg.get("response_id_field", "document_id")
            return str(body.get(ref_field, "")) or "ok", bool(body.get("deduplicated"))

        if 400 <= resp.status_code < 500 and resp.status_code != 429:
            raise PermanentDeliveryError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
