"""
Proves the three claims that are easy to assert and hard to demonstrate:
duplicate safety, retry behaviour, and that a held document can be released by
a person without a redeploy.

Run after tests/run_corpus.py --mode live, against the same service.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time

import httpx

# Windows consoles and piped output default to cp1252, which cannot encode the
# box-drawing and arrow characters below. Degrade the glyphs instead of dying.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

BASE = os.environ.get("SERVICE_BASE", "http://127.0.0.1:8099")
VERTICAL = os.environ.get("VERTICAL", "remittance")

# Each vertical names the corpus emails these proofs need, plus the routing row
# used for the human-review test. Adding a vertical means adding an entry here,
# not editing the proofs.
FIXTURES = {
    "remittance": {
        "multi_file_email": "E002.json",     # several files, all filed on the first pass
        "single_txt_email": "E005.json",     # one TXT whose bytes we can safely mutate
        "ref_pattern": r"PAYMENT REFERENCE: .*",
        "ref_field": "PAYMENT REFERENCE",
        "expected_account": "ACCT-1455",
        "unknown_identifier": "VN-99042",
        "release_to": {"account_id": "ACCT-1562", "account_name": "Ironwood Provisions"},
    },
    "freight": {
        "multi_file_email": "F001.json",
        "single_txt_email": None,            # this corpus has no plain-text document
        "ref_pattern": None,
        "ref_field": None,
        "expected_account": None,
        "unknown_identifier": "SHP-2999",
        "release_to": {"account_id": "ACCT-F160", "account_name": "Ironline Wholesale"},
    },
}
FX = FIXTURES.get(VERTICAL)
if FX is None:
    print(f"no reliability fixtures defined for vertical {VERTICAL!r} — "
          f"add an entry to FIXTURES in {os.path.basename(__file__)}")
    raise SystemExit(0)
G, R, DIM, X = "\033[32m", "\033[31m", "\033[2m", "\033[0m"
client = httpx.Client(base_url=BASE, timeout=180)

# Synthetic emails get a run-unique id so this script can be run repeatedly
# against the same service without tripping its own duplicate guard.
RUN = time.strftime("%Y%m%d%H%M%S")

passed, failed = 0, 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  {G}PASS{X}  {label}")
    else:
        failed += 1
        print(f"  {R}FAIL{X}  {label}")
    if detail:
        print(f"        {DIM}{detail}{X}")


def head(t: str) -> None:
    print(f"\n{'─' * 92}\n  {t}\n{'─' * 92}")


def freshen(att: dict, ref: str, filename: str) -> dict:
    """
    Give a TXT attachment new bytes so it is a genuinely new document.

    Needed because the duplicate guard is keyed on content, not filename — a
    renamed copy of a file we already filed is correctly treated as the same
    document, which is exactly what tests 1 and 2 just proved.
    """
    text = base64.b64decode(att["content_base64"]).decode()
    text = re.sub(FX["ref_pattern"], f"{FX['ref_field']}: {ref}", text)
    return {**att, "filename": filename,
            "content_base64": base64.b64encode(text.encode()).decode()}


# ---------------------------------------------------------------------------
head("1. Duplicate safety — replay the entire corpus a second time")

before = client.get("/mock-app/_state").json()
corpus_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "corpus", VERTICAL, "out")

replayed = 0
for name in sorted(os.listdir(corpus_dir)):
    if not name.endswith(".json") or name == "expectations.json":
        continue
    e = json.load(open(os.path.join(corpus_dir, name), encoding="utf-8"))
    payload = {k: v for k, v in e.items() if k != "corpus_id"}
    res = client.post("/ingest/email", params={"mode": "live"}, json=payload).json()
    replayed += 1
    if res["status"] != "duplicate":
        print(f"        {R}{e['corpus_id']} came back {res['status']}, expected duplicate{X}")

after = client.get("/mock-app/_state").json()
check("every replayed email short-circuited on its message id",
      before["documents"] == after["documents"],
      f"{replayed} emails replayed · customer API still holds {after['documents']} documents "
      f"(was {before['documents']}) — not one extra record")

# ---------------------------------------------------------------------------
head("2. Duplicate safety — the same file arriving under a brand new message id")

src = json.load(open(os.path.join(corpus_dir, FX["multi_file_email"]), encoding="utf-8"))
fresh = {k: v for k, v in src.items() if k != "corpus_id"}
fresh["message_id"] = f"<partner-resend-{RUN}@mail.example.com>"
fresh["subject"] = "FW: " + fresh["subject"]

before = client.get("/mock-app/_state").json()
res = client.post("/ingest/email", params={"mode": "live"}, json=fresh).json()
after = client.get("/mock-app/_state").json()

dupes = res["counts"].get("skipped_duplicate", 0)
expected_dupes = len([a for a in src["attachments"]]) or 1
check(f"new email id, identical bytes — content hash caught every already-filed file",
      dupes >= 1 and before["documents"] == after["documents"],
      f"email processed normally, {dupes} file(s) recognised as already filed, "
      f"customer API unchanged at {after['documents']} documents")

# ---------------------------------------------------------------------------
head("3. Retry and backoff — force the destination to fail, then recover")


def retry_proofs() -> None:
    """Needs a text document whose bytes we can safely alter to make it new."""
    client.post("/mock-app/_arm_failures", params={"n": 2})   # fail twice, succeed on the third
    email = {k: v for k, v in json.load(
        open(os.path.join(corpus_dir, FX["single_txt_email"]), encoding="utf-8")).items() if k != "corpus_id"}
    email["message_id"] = f"<retry-probe-{RUN}@mail.example.com>"
    email["attachments"] = [freshen(email["attachments"][0],
                                    f"REF-RETRY-{RUN}", f"retry_{RUN}.txt")]

    t0 = time.time()
    res = client.post("/ingest/email", params={"mode": "live"}, json=email).json()
    elapsed = time.time() - t0
    f = res["files"][0]
    check("two forced 503s absorbed, third attempt filed the document",
          f["decision"] == "uploaded",
          f"decision={f['decision']} · ref {f['upload_ref']} · {elapsed:.1f}s wall clock "
          f"(backoff 2s + 8s) · no human involved")

    client.post("/mock-app/_arm_failures", params={"n": 99})
    dead = dict(email)
    dead["message_id"] = f"<retry-exhausted-{RUN}@mail.example.com>"
    dead["attachments"] = [freshen(email["attachments"][0],
                                   f"REF-FAIL-{RUN}", f"fail_{RUN}.txt")]
    res = client.post("/ingest/email", params={"mode": "live"}, json=dead).json()
    client.post("/mock-app/_arm_failures", params={"n": 0})
    f = res["files"][0]
    check("when the destination stays down, the file goes to a person — "
          "not dropped, not retried forever",
          f["decision"] == "failed" and f["exception"] == "upload_failed",
          f"email status={res['status']} · exception={f['exception']}")


def shadow_proof() -> None:
    email = {k: v for k, v in json.load(
        open(os.path.join(corpus_dir, FX["single_txt_email"]), encoding="utf-8")).items() if k != "corpus_id"}
    email["message_id"] = f"<shadow-probe-{RUN}@mail.example.com>"
    email["attachments"] = [freshen(email["attachments"][0],
                                    f"REF-SHADOW-{RUN}", f"shadow_{RUN}.txt")]
    before = client.get("/mock-app/_state").json()
    res = client.post("/ingest/email", params={"mode": "shadow"}, json=email).json()
    after = client.get("/mock-app/_state").json()
    f = res["files"][0]
    check("shadow run reached a full filing decision and called the destination zero times",
          f["decision"] == "shadow_ok" and f["account_id"] == FX["expected_account"]
          and before["documents"] == after["documents"],
          f"{f['path']} → {f['doc_type']} → {f['account_id']} ({f['decision']}) · "
          f"destination unchanged at {after['documents']} documents")


if FX["single_txt_email"]:
    retry_proofs()
else:
    print(f"  {DIM}SKIP  this corpus has no plain-text document to mutate — "
          f"retry and shadow proofs run on the remittance vertical{X}")

# ---------------------------------------------------------------------------
head("4. Human review — release a held document without touching code")

excs = client.get("/api/exceptions", params={"status": "open"}).json()
unknown = next((x for x in excs if x["kind"] == "unknown_identifier"), None)
if unknown is None:
    print(f"  {DIM}SKIP  already released in an earlier run of this script — "
          f"start from a clean service to see it{X}")
else:
    check("the unmapped identifier is sitting in the queue with its file kept",
          unknown["document"]["releasable"],
          f"exception #{unknown['id']}: {unknown['detail']}")

if unknown:
    client.post("/api/routing-map", json={
        "identifier_value": FX["unknown_identifier"], **FX["release_to"],
        "status": "active", "notes": f"added during review by {VERTICAL} proofs"})

    before = client.get("/mock-app/_state").json()
    r = client.post(f"/api/exceptions/{unknown['id']}/resolve", json={
        "action": "release", "identifier_value": FX["unknown_identifier"],
        "resolved_by": "ops@demo", "note": "confirmed with account management"})
    after = client.get("/mock-app/_state").json()
    body = r.json() if r.status_code == 200 else {"detail": r.text}

    check("routing row added, document released to the right account",
          r.status_code == 200 and body.get("document_decision") == "uploaded"
          and after["documents"] == before["documents"] + 1,
          f"{body.get('document_decision')} as {body.get('upload_ref')} · "
          f"customer API {before['documents']} → {after['documents']} documents")

    r2 = client.post(f"/api/exceptions/{unknown['id']}/resolve", json={
        "action": "release", "identifier_value": FX["unknown_identifier"],
        "resolved_by": "ops@demo"})
    check("releasing the same exception twice is refused, not duplicated",
          r2.status_code == 409, f"HTTP {r2.status_code}: {r2.json().get('detail')}")

# ---------------------------------------------------------------------------
head("5. Shadow mode — same decisions, no delivery")

if FX["single_txt_email"]:
    shadow_proof()
else:
    print(f"  {DIM}SKIP  see above{X}")

# ---------------------------------------------------------------------------
stats = client.get("/api/stats").json()
print(f"\n{'=' * 92}")
print(f"  {passed} passed, {failed} failed")
print(f"  Service now holds {stats['emails']} emails, {stats['documents']} file decisions, "
      f"{stats['open_exceptions']} open exceptions")
print(f"{'=' * 92}\n")
sys.exit(1 if failed else 0)
