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
    python tools/n8n_payload_probe.py --shape gmail-parsed        # what the Gmail Trigger really emits
    python tools/n8n_payload_probe.py --shape gmail-parsed --raw  # …posted untouched: expect a 422

--shape builds the item exactly as n8n's Gmail Trigger emits it (fixtures
below, taken from n8n's own GmailTrigger/GenericFunctions source) and runs it
through the workflow's real "Build ingest payload" Code node with `node`
before posting — so the node code and the service contract are proved
together. --raw skips the node, which is the mistake the contract now refuses.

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
import subprocess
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
WORKFLOW = os.path.join(ROOT, "n8n", "inbox-document-router.local.json")


# ----------------------------------------------------------------------------
# The two shapes the Gmail Trigger really produces. Verified against n8n's
# GmailTrigger.node.js / GenericFunctions.js: Simplify OFF fetches format=raw
# and hands back mailparser output plus attachment_N binaries; Simplify ON
# fetches format=metadata, flattens From/To/Subject onto the item, deletes
# payload.headers, and never downloads attachments.
# ----------------------------------------------------------------------------
def gmail_parsed_item(meta: dict, sender: str, files: list[str], msg_id: str) -> dict:
    """Simplify OFF — the shape that passed the live test on 2026-09-17."""
    name = sender.split("@")[0]
    binary = {}
    for i, path in enumerate(files):
        a = attachment(path)
        binary[f"attachment_{i}"] = {
            "data": a["content_base64"], "fileName": a["filename"], "mimeType": a["mime_type"],
            "fileExtension": os.path.splitext(a["filename"])[1].lstrip("."),
            "fileSize": f"{len(a['content_base64']) * 3 // 4 / 1024:.1f} kB",
        }
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    return {
        "json": {
            "id": msg_id, "threadId": msg_id, "labelIds": ["INBOX", "UNREAD"], "sizeEstimate": 9876,
            "from": {"value": [{"address": sender, "name": name}],
                     "html": f'<span class="mp_address_name">{name}</span> &lt;<a href="mailto:{sender}">{sender}</a>&gt;',
                     "text": f"{name} <{sender}>"},
            "to": {"value": [{"address": "inbox@example.com", "name": ""}], "html": "", "text": "inbox@example.com"},
            "subject": meta.get("subject", ""),
            "text": meta.get("body_text", ""),
            "textAsHtml": "<p>" + meta.get("body_text", "").replace("\n", "<br/>") + "</p>",
            "html": False,
            "messageId": f"<{msg_id}@mail.gmail.com>",
            "date": now,
            "headers": {"from": f"From: {name} <{sender}>", "subject": f"Subject: {meta.get('subject', '')}",
                        "date": f"Date: {time.strftime('%a, %d %b %Y %H:%M:%S +0000', time.gmtime())}"},
        },
        "binary": binary,
    }


def gmail_simplified_item(meta: dict, sender: str, msg_id: str) -> dict:
    """Simplify ON — no attachments can ever arrive this way."""
    name = sender.split("@")[0]
    return {
        "json": {
            "id": msg_id, "threadId": msg_id, "sizeEstimate": 9876, "historyId": "1234567",
            "internalDate": str(int(time.time() * 1000)),
            "snippet": meta.get("body_text", "")[:100],
            "labels": [{"id": "INBOX", "name": "INBOX"}, {"id": "UNREAD", "name": "UNREAD"}],
            "From": f"{name} <{sender}>", "To": "inbox@example.com", "Subject": meta.get("subject", ""),
            "payload": {"mimeType": "multipart/mixed"},
        }
    }


def run_code_node(item: dict) -> dict:
    """Run the workflow's own 'Build ingest payload' jsCode on one item, via node."""
    with open(WORKFLOW, encoding="utf-8") as fh:
        wf = json.load(fh)
    code = next(n for n in wf["nodes"] if n["name"] == "Build ingest payload")["parameters"]["jsCode"]
    # Item and code both go over stdin: argv would shift under `node -e` and a
    # multi-kilobyte argument with newlines is not something to trust on Windows.
    js = ("const {item, code} = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
          "const out = (new Function('$input', code))({item});\n"
          "process.stdout.write(JSON.stringify(out.json));\n")
    try:
        proc = subprocess.run(["node", "-e", js], input=json.dumps({"item": item, "code": code}).encode("utf-8"),
                              capture_output=True, timeout=30)
    except FileNotFoundError:
        sys.exit("--shape needs `node` on PATH to run the workflow's Code node (n8n's Code node is JavaScript). "
                 "Install Node.js, or use the default shape which posts the node's output directly.")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        msg = next((l for l in err if "Error:" in l), err[-1] if err else "unknown error")
        sys.exit(f"the Code node threw on this item — exactly what it should do:\n  {msg}")
    return json.loads(proc.stdout.decode("utf-8"))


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
    ap.add_argument("--shape", choices=["code-node", "gmail-parsed", "gmail-simplified"], default="code-node",
                    help="code-node: post what the Code node builds (default); gmail-parsed: Simplify OFF "
                         "trigger item; gmail-simplified: Simplify ON trigger item — both run through the "
                         "workflow's real Code node first")
    ap.add_argument("--raw", action="store_true",
                    help="with --shape gmail-*: post the trigger item as-is, skipping the Code node "
                         "(the service must answer 422, never 500)")
    args = ap.parse_args()

    key = os.environ.get("INGESTION_API_KEY", "").strip()
    meta, files = find_export(args.vertical, args.email)
    if args.file:
        files = args.file

    msg_id = args.message_id or f"probe-{uuid.uuid4().hex[:16]}"
    sender = args.sender or meta.get("from", "")
    if args.subject:
        meta["subject"] = args.subject

    if args.shape == "code-node":
        # Exactly the object the n8n Code node returns — same keys, same order.
        payload = {
            "message_id": msg_id,
            "thread_id": meta.get("thread_id") or f"thread-probe-{int(time.time())}",
            "from": sender,
            "subject": meta.get("subject", ""),
            "body_text": meta.get("body_text", ""),
            "received_at": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
            "attachments": [attachment(f) for f in files],
        }
    else:
        item = (gmail_parsed_item(meta, sender, files, msg_id) if args.shape == "gmail-parsed"
                else gmail_simplified_item(meta, sender, msg_id))
        if args.raw:
            payload = item["json"]
            print(f"shape {args.shape}, posted RAW (no Code node): `from` is "
                  f"{'an object' if isinstance(payload.get('from'), dict) else 'absent'} — expect 422")
        else:
            payload = run_code_node(item)
            print(f"shape {args.shape} → through the workflow's 'Build ingest payload' node")
            if args.shape == "gmail-simplified":
                print("  (Simplify ON never carries attachments — the service will see none)")

    url = f"{args.base.rstrip('/')}/ingest/email" + (f"?mode={args.mode}" if args.mode else "")
    headers = {"content-type": "application/json"}
    if key:
        headers["x-api-key"] = key
    body = json.dumps(payload).encode("utf-8")

    print(f"POST {url}")
    print(f"  x-api-key: {'set' if key else 'NOT SET (fine on localhost only)'}")
    print(f"  message_id {payload.get('message_id') or payload.get('id')}  from {payload.get('from') or payload.get('From')!r}")
    print(f"  subject    {payload.get('subject') or payload.get('Subject')!r}")
    for a in (payload.get("attachments") or []):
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
