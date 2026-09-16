"""
A folder — local disk, a mounted network share, or anything the host can see.

This is the destination most small and mid-size buyers actually want: the
documents land in the same shared drive their team already opens.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile

from .base import Delivery, Destination, PermanentDeliveryError, expand_env, render_path

DEFAULT_TEMPLATE = "{account_id}/{doc_type}/{yyyy}-{mm}/{filename}"


class FolderDestination(Destination):
    name = "folder"

    def _root(self) -> str:
        raw = self.config.get("root", "")
        if not raw:
            raise PermanentDeliveryError("destination.folder.root is not set")
        return os.path.abspath(os.path.expanduser(expand_env(raw, "destination.folder.root")))

    def _target(self, d: Delivery) -> str:
        root = self._root()
        rel = render_path(self.config.get("path_template", DEFAULT_TEMPLATE), d)
        path = os.path.abspath(os.path.join(root, rel))
        if not path.startswith(root + os.sep):
            raise PermanentDeliveryError(f"path template escaped the root: {rel}")
        return path

    def health(self) -> tuple[bool, str]:
        try:
            root = self._root()
        except PermanentDeliveryError as exc:
            return False, str(exc)
        if not os.path.isdir(root):
            return False, f"{root} does not exist"
        return (os.access(root, os.W_OK), f"{root} "
                + ("writable" if os.access(root, os.W_OK) else "NOT writable"))

    def _find(self, d: Delivery) -> str | None:
        """
        Already-filed check, two ways: the sidecar receipt, and identical bytes
        already sitting at the target path. The second matters because a retry
        may happen after the file landed but before the receipt was written —
        without it, the retry writes a second copy.
        """
        path = self._target(d)
        marker = self._marker(d)
        if os.path.exists(marker):
            with open(marker, encoding="utf-8") as fh:
                recorded = fh.read().strip()
            if recorded and os.path.exists(recorded):
                return recorded
            # Stale receipt — the file it names is gone. Treat as not delivered.

        if os.path.exists(path) and self.config.get("compare_content", True):
            with open(path, "rb") as fh:
                if hashlib.sha256(fh.read()).hexdigest() == hashlib.sha256(d.content).hexdigest():
                    return path
        return None

    def _marker(self, d: Delivery) -> str:
        keydir = os.path.join(self._root(), self.config.get("receipts_dir", ".delivered"))
        digest = hashlib.sha256(d.idempotency_key.encode()).hexdigest()
        return os.path.join(keydir, f"{digest}.ref")

    def _put(self, d: Delivery) -> tuple[str, bool]:
        root = self._root()
        if not os.path.isdir(root):
            # Never create the root implicitly. A mistyped or unmounted share
            # would otherwise be silently created somewhere harmless-looking
            # and the documents would quietly pile up in the wrong place.
            raise PermanentDeliveryError(
                f"destination.folder.root {root!r} does not exist. Create it, mount the "
                f"share, or fix the config — it is not created automatically.")
        path = self._target(d)
        os.makedirs(os.path.dirname(path), exist_ok=True)

        if os.path.exists(path) and self.config.get("on_name_clash", "suffix") == "suffix":
            stem, ext = os.path.splitext(path)
            n = 2
            while os.path.exists(f"{stem} ({n}){ext}"):
                n += 1
            path = f"{stem} ({n}){ext}"

        # Write to a temp file in the same directory, then rename: a reader can
        # never see a half-written financial document.
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".partial-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(d.content)
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

        # The document is now delivered. Writing the receipt is best effort:
        # if it fails, the content comparison in _find still stops a duplicate,
        # so a receipt problem must not turn a successful delivery into a
        # failure — that is what produced duplicate copies on retry.
        try:
            marker = self._marker(d)
            os.makedirs(os.path.dirname(marker), exist_ok=True)
            tmp_marker = marker + ".tmp"
            with open(tmp_marker, "w", encoding="utf-8") as fh:
                fh.write(path)
            os.replace(tmp_marker, marker)
        except OSError:
            pass
        return path, False
