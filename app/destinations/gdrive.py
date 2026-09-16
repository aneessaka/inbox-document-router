"""
Google Drive — a shared drive folder per account, which is how a lot of
finance and ops teams already file documents.

Uses a service account with domain-wide delegation, or a shared-drive folder
the service account has been granted access to. The idempotency key is stored
in the file's appProperties, so a repeat delivery finds the existing file
rather than creating a second copy with the same name.
"""
from __future__ import annotations

import io
import os

from .base import Delivery, Destination, PermanentDeliveryError, expand_env


class GoogleDriveDestination(Destination):
    name = "gdrive"

    def _service(self):
        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise PermanentDeliveryError(
                "destination 'gdrive' needs google-api-python-client and "
                "google-auth — pip install google-api-python-client google-auth") from exc

        raw_key = self.config.get("service_account_file", "")
        key_file = (expand_env(raw_key, "destination.gdrive.service_account_file")
                    if raw_key else os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", ""))
        if not key_file or not os.path.exists(key_file):
            raise PermanentDeliveryError(
                "destination.gdrive.service_account_file does not point at a key file")
        creds = service_account.Credentials.from_service_account_file(
            key_file, scopes=["https://www.googleapis.com/auth/drive"])
        if self.config.get("impersonate"):
            creds = creds.with_subject(self.config["impersonate"])
        return build("drive", "v3", credentials=creds, cache_discovery=False)

    def health(self) -> tuple[bool, str]:
        try:
            svc = self._service()
            folder = self._root_folder_id()
            svc.files().get(fileId=folder, fields="id,name",
                            supportsAllDrives=True).execute()
            return True, f"folder {folder} reachable"
        except PermanentDeliveryError as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def _root_folder_id(self) -> str:
        raw = self.config.get("root_folder_id", "")
        if not raw:
            raise PermanentDeliveryError("destination.gdrive.root_folder_id is not set")
        return expand_env(raw, "destination.gdrive.root_folder_id")

    def _folder_for(self, svc, d: Delivery) -> str:
        """Walk/create the folder path from the template, one segment at a time."""
        from .base import render_path
        template = self.config.get("folder_template", "{account_id}/{doc_type}")
        parent = self._root_folder_id()
        for segment in [s for s in render_path(template, d).split("/") if s]:
            safe = segment.replace("'", "\\'")
            q = (f"name = '{safe}' and '{parent}' in parents and "
                 "mimeType = 'application/vnd.google-apps.folder' and trashed = false")
            found = svc.files().list(q=q, fields="files(id)", pageSize=1,
                                     supportsAllDrives=True,
                                     includeItemsFromAllDrives=True).execute().get("files", [])
            if found:
                parent = found[0]["id"]
            else:
                created = svc.files().create(
                    body={"name": segment, "parents": [parent],
                          "mimeType": "application/vnd.google-apps.folder"},
                    fields="id", supportsAllDrives=True).execute()
                parent = created["id"]
        return parent

    def _find(self, d: Delivery) -> str | None:
        try:
            svc = self._service()
            key = d.idempotency_key.replace("'", "")
            q = f"appProperties has {{ key='idempotencyKey' and value='{key}' }} and trashed = false"
            files = svc.files().list(q=q, fields="files(id,webViewLink)", pageSize=1,
                                     supportsAllDrives=True,
                                     includeItemsFromAllDrives=True).execute().get("files", [])
            if files:
                return files[0].get("webViewLink") or files[0]["id"]
        except PermanentDeliveryError:
            raise
        except Exception:
            return None
        return None

    def _put(self, d: Delivery) -> tuple[str, bool]:
        from googleapiclient.http import MediaIoBaseUpload
        svc = self._service()
        folder = self._folder_for(svc, d)
        props = {"idempotencyKey": d.idempotency_key, "accountId": d.account_id,
                 "docType": d.doc_type}
        media = MediaIoBaseUpload(io.BytesIO(d.content), mimetype="application/octet-stream",
                                  resumable=False)
        created = svc.files().create(
            body={"name": os.path.basename(d.filename), "parents": [folder],
                  "appProperties": props},
            media_body=media, fields="id,webViewLink", supportsAllDrives=True).execute()
        return created.get("webViewLink") or created["id"], False
