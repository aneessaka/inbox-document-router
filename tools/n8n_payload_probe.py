#!/usr/bin/env python3
"""
Post one email to /ingest/email in exactly the shape the n8n "Build ingest
payload" Code node produces, using a real exported attachment, and print what
the service says. This proves the contract before Gmail is in the loop.

    python tools/export_corpus_attachments.py            # once — writes real files
    python tools/n8n_payload_probe.py                    # first exported email
    python tools/n8n_payload_probe.py --email E004       # a specific corpus email
    python tools/n8n_payload_probe.py --file path/to/RA.pdf --from ap@example.com
    python tools/n8n_payload_probe.py --base http://127.0.0.1:8099 --mode shadow

The service URL comes from --base or INGESTION_BASE_URL (default
http://127.0.0.1:8099); the key from INGESTION_API_KEY, sent as x-api-key —
the same two variables the n8n container is given. The key is never printed.

Every run uses a fresh message_id so the service processes it rather than
answering "duplicate"; pass --message-id to test the duplicate path on purpose.
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPORTS = os.path.join(ROOT, "data", "sample-attachments")


def find_export(vertical: str, corpus_id: str | None) -> tuple[dict, list[str]]:
    """The email.json written by export_corpus_attachments.py plus its files."""
    dirs = sorted(glob.glob(os.path.join(EXPORTS, vertical, "*", "email.json")))
    if not dirs:
        sys.exit(f"Nothing under {os.path.join(EXPORTS, vertical)}.\n"
                 f"Run:  python tools/export_corpus_attachments.py --vertical {vertical}")
    for meta_path in dirs:
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
        if corpus_id is None or meta.get("corpus_id") == corpus_id:
            folder = os.path.dirname(meta_path)
            files = [os.path.join(folder, a["filename"]) for a in meta.get("attachments", [])]
            return meta, files
    sys.exit(f"No exported email with corpus_id {corpus_id!r} under {os.path.join(EXPORTS, vertical)}")


def attachment(path: str) -> dict:
    # Mirrors the Code node: filename, mime_type, content_base64 — nothing else.
    with open(path, "rb") as fh:
        data = fh.read()
    if not data:
        sys.exit(f"{path} is empty — the Code node would throw here too")
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return {"filename": os.path.basename(path), "mime_type": mime,
            "content_base64": base64.b64encode(data).decode("ascii")}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default=os.environ.get("INGESTION_BASE_URL", "http://127.0.0.1:8099"))
    ap.add_argument("--vertical", default=os.environ.get("VERTICAL", "remittance"))
    ap.add_argument("--email", metavar="CORPUS_ID", help="which exported corpus email to replay (default: first)")
    ap.add_argument("--file", action="append", help="attach this file instead of the export's (repeatable)")
    ap.add_argument("--from", dest="sender", default=os.environ.get("TEST_SENDER"),
                    help="sender address (default: TEST_SENDER env, else the exported email's)")
    ap.add_argument("--subject")
    ap.add_argument("--message-id", help="fixed id, to exercise the duplicate path")
    ap.add_argument("--mode", choices=["corpus", "shadow", "pilot", "live"],
                    help="narrow the rollout mode for this call (?mode=)")
    args = ap.parse_args()

    key = os.environ.get("INGESTION_API_KEY", "").strip()
    meta, files = find_export(args.vertical, args.email)
    if args.file:
        files = args.file

    # Exactly the object the n8n Code node returns — same keys, same order.
    payload = {
        "message_id": args.message_id or f"probe-{uuid.uuid4().hex[:16]}",
        "thread_id": meta.get("thread_id") or f"thread-probe-{int(time.time())}",
        "from": args.sender or meta.get("from", ""),
        "subject": args.subject or meta.get("subject", ""),
        "body_text": meta.get("body_text", ""),
        "received_at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
        "attachments": [attachment(f) for f in files],
    }

    url = f"{args.base.rstrip('/')}/ingest/email" + (f"?mode={args.mode}" if args.mode else "")
    headers = {"content-type": "application/json"}
    if key:
        headers["x-api-key"] = key
    body = json.dumps(payload).encode("utf-8")

    print(f"POST {url}")
    print(f"  x-api-key: {'set' if key else 'NOT SET (fine on localhost only)'}")
    print(f"  message_id {payload['message_id']}  from {payload['from']!r}")
    print(f"  subject    {payload['subject']!r}")
    for a in payload["attachments"]:
        print(f"  attachment {a['filename']}  {a['mime_type']}  {len(a['content_base64']) * 3 // 4:,} bytes")

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            status, text = resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status, text = exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        print(f"\nCould not reach {args.base}: {exc.reason}\n"
              "  Is the service running?  python run_demo.py --serve-only")
        return 2
    elapsed = (time.perf_counter() - started) * 1000

    print(f"\nHTTP {status} in {elapsed:.0f} ms")
    try:
        data = json.loads(text)
    except ValueError:
        print(text[:2000])
        return 1
    print(json.dumps(data, indent=2, ensure_ascii=False))

    if status != 200:
        return 1
    # The two things n8n acts on, called out so the eye lands on them.
    actions = data.get("actions", {})
    print(f"\nstatus={data.get('status')}  rollout_mode={data.get('rollout_mode')}  "
          f"files={len(data.get('files', []))}")
    print(f"gmail.add_labels={actions.get('gmail', {}).get('add_labels')}  "
          f"mark_read={actions.get('gmail', {}).get('mark_read')}  "
          f"slack.send={actions.get('slack', {}).get('send')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
