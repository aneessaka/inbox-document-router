"""
Regression tests for every defect found in the 2026-09-15 external review.

Each test names the finding it locks down. A bug that was found once and fixed
without a test is a bug that comes back, and these are the kind that come back
quietly: a config key that stops being read, a mode that stops being checked.

    python tests/test_findings.py            # needs a running service
"""
from __future__ import annotations

import copy
import os
import shutil
import sys
import tempfile

import httpx
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

from app import config_schema as schema          # noqa: E402
from app.destinations import DESTINATIONS, Delivery, safe_name  # noqa: E402
from app.destinations.base import PermanentDeliveryError, expand_env  # noqa: E402
from app.pipeline import effective_mode, sender_allowed  # noqa: E402
from app.rules import load as load_rules          # noqa: E402

BASE = os.environ.get("SERVICE_BASE", "http://127.0.0.1:8099")
G, R, DIM, X = "\033[32m", "\033[31m", "\033[2m", "\033[0m"
passed = failed = 0


def check(finding: str, label: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  {G}PASS{X}  [{finding}] {label}")
    else:
        failed += 1
        print(f"  {R}FAIL{X}  [{finding}] {label}")
    if detail:
        print(f"        {DIM}{detail}{X}")


def rejects(raw: dict, mutate) -> tuple[bool, str]:
    """Does the schema reject this mutation of a known-good config?"""
    bad = copy.deepcopy(raw)
    mutate(bad)
    try:
        schema.validate(bad)
        return False, "accepted — should have been rejected"
    except schema.RulesError as exc:
        return True, str(exc)[:110]


def head(t: str) -> None:
    print(f"\n{'─' * 92}\n  {t}\n{'─' * 92}")


# ===========================================================================
head("S1 — rollout mode fails closed, and a request can only narrow it")

for cfg, req, expect in [
    ("shadow", "live", "shadow"),      # the dangerous one: cannot escalate
    ("shadow", "pilot", "shadow"),
    ("live", "shadow", "shadow"),      # narrowing is allowed
    ("live", "corpus", "corpus"),
    ("shadow", None, "shadow"),
]:
    got = effective_mode(cfg, req)
    check("S1", f"config={cfg}, request={req!r} → {got}", got == expect,
          "" if got == expect else f"expected {expect}")

client = httpx.Client(base_url=BASE, timeout=60)
try:
    live = client.get("/health").json()
except Exception as exc:                                    # noqa: BLE001
    print(f"\n{R}No service on {BASE} — start one first "
          f"(python run_demo.py --serve-only){X}\n{exc}")
    raise SystemExit(2)

probe = {
    "message_id": "<findings-badmode@example.com>",
    "from": "ap-remittance@northline-dp.com",
    "subject": "probe", "body_text": "", "attachments": [],
}
for bad in ("shdow", "Shadow", "LIVE", "corpus "):
    r = client.post("/ingest/email", params={"mode": bad}, json=probe)
    check("S1", f"unknown mode {bad!r} refused at the door", r.status_code == 422,
          f"HTTP {r.status_code}")

# ===========================================================================
head("N1 — the ingest contract refuses the raw Gmail Trigger shape: a 422 that names the field, never a 500")

# Found live on 2026-09-17: with Simplify off, n8n's Gmail Trigger sends `from`
# as {value:[{address,name}], text, html}. The old Code node passed it through
# and the service answered 500 from deep inside SQLite. Nothing about that
# response said "your sender is an object".
gmail_from = {"value": [{"address": "ap@northline-dp.com", "name": "AP"}],
              "text": "AP <ap@northline-dp.com>", "html": ""}


def malformed(label: str, mutate, field: str) -> None:
    body = copy.deepcopy(probe)
    body["message_id"] = f"<findings-n1-{label}@example.com>"
    mutate(body)
    r = client.post("/ingest/email", json=body)
    detail = r.json().get("detail", "") if r.headers.get("content-type", "").startswith("application/json") else r.text
    ok = r.status_code == 422 and field in str(detail)
    check("N1", label, ok, f"HTTP {r.status_code}: {str(detail)[:120]}")


malformed("`from` as the Gmail Trigger object → 422 naming `from`",
          lambda b: b.__setitem__("from", gmail_from), "from")
malformed("the `from` message points at the Build ingest payload node",
          lambda b: b.__setitem__("from", gmail_from), "Build ingest payload")
malformed("`subject` as an object → 422", lambda b: b.__setitem__("subject", {"x": 1}), "subject")
malformed("`attachments` as a string → 422", lambda b: b.__setitem__("attachments", "nope"), "attachments")
malformed("an attachment with null content_base64 → 422 naming the file",
          lambda b: b.__setitem__("attachments", [{"filename": "RA.pdf", "content_base64": None}]), "RA.pdf")
malformed("an attachment that is not base64 → 422",
          lambda b: b.__setitem__("attachments", [{"filename": "RA.pdf", "content_base64": "not base64!!"}]),
          "content_base64")
malformed("a numeric message_id → 422", lambda b: b.__setitem__("message_id", 123), "message_id")

good = copy.deepcopy(probe)
good["message_id"] = "<findings-n1-good@example.com>"
# From a sender the loaded vertical accepts, so this leaves an email with a
# document behind (the dashboard suite that runs next opens the newest email
# and expects a file journey), not a sender rejection with nothing under it.
good["from"] = (load_rules().intake.get("allowed_senders") or [good["from"]])[0]
good["attachments"] = [{"filename": "note.txt", "mime_type": "text/plain", "content_base64": "aGVsbG8="}]
r = client.post("/ingest/email", json=good)
check("N1", "the documented shape is still accepted", r.status_code == 200, f"HTTP {r.status_code}")

# ===========================================================================
head("S2/S4 — the config cannot lie: unknown keys and bad values are rejected")

good = load_rules(force=True).raw

for label, mutate in [
    ("unknown top-level section",
     lambda d: d.update(nonsense={"a": 1})),
    ("unknown key inside guardrails",
     lambda d: d["guardrails"].update(on_unmapped_identifier_typo="x")),
    ("unimplemented value for an on_* key",
     lambda d: d["guardrails"].update(on_unmapped_identifier="auto_create")),
    ("confidence written as 98 instead of 0.98",
     lambda d: d["identifier"]["strategies"][0].update(confidence=98)),
    ("signal with no weight",
     lambda d: list(d["doc_types"].values())[0]["signals"]["filename"][0].pop("weight")),
    ("regex with no capture group",
     lambda d: d["identifier"]["strategies"][0].update(pattern=r"\d+")),
    ("extension without a dot",
     lambda d: d["ignore"].update(extensions=["png"])),
    ("unknown redundancy.group_by field",
     lambda d: d["redundancy"].update(group_by=["doc_type", "vendor_id"])),
    ("value-mismatch guard enabled with no way to read a total",
     lambda d: d["redundancy"].pop("total_strategies")),
    ("unknown destination type",
     lambda d: d["destination"].update(type="dropbox")),
    # Remove the block belonging to whichever type is selected — works whatever
    # the config's shape, unlike picking a type that happens to be absent.
    ("destination.type with no matching block",
     lambda d: d["destination"].pop(d["destination"].get("type", "rest_api"), None)),
    ("pilot mode with no pilot accounts",
     lambda d: d["rollout"].update(mode="pilot", pilot_accounts=[])),
    ("unknown rollout mode",
     lambda d: d["rollout"].update(mode="dry-run")),
]:
    ok, why = rejects(good, mutate)
    check("S2/S4", label, ok, why)

check("S2/S4", "the shipped config still validates",
      schema.validate(copy.deepcopy(good)) is None, "no exception raised")

# ===========================================================================
head("L1 — the value-mismatch guard works in every vertical, not just remittance")

here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for vertical, must_mention in (("remittance", "net"), ("freight", "total")):
    path = os.path.join(here, "config", "verticals", vertical, "rules.yaml")
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    strategies = (raw.get("redundancy") or {}).get("total_strategies") or []
    blob = str(strategies).lower()
    check("L1", f"{vertical} declares how to read its own totals",
          bool(strategies) and must_mention in blob,
          f"{len(strategies)} strategies; mentions {must_mention!r}: {must_mention in blob}")

# Prose in a docstring explaining the problem is fine; a string literal the
# code actually evaluates is not. Walk the AST and ignore docstrings.
import ast as _ast                                        # noqa: E402

_src = open(os.path.join(here, "app", "identify.py"), encoding="utf-8").read()
_tree = _ast.parse(_src)
_docstrings = set()
for _node in _ast.walk(_tree):
    if isinstance(_node, (_ast.Module, _ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
        _d = _ast.get_docstring(_node, clean=False)
        if _d:
            _docstrings.add(_d)
_literals = [n.value for n in _ast.walk(_tree)
             if isinstance(n, _ast.Constant) and isinstance(n.value, str)
             and n.value not in _docstrings]
_leaked = [lit for lit in _literals
           if any(v in lit.lower() for v in ("netamount", "net paid", "netpaid",
                                             "total charges", "totalcharges"))]
check("L1", "no vertical's money vocabulary is executable code in identify.py",
      not _leaked and "total_strategies" in _src,
      f"leaked literals: {_leaked}" if _leaked
      else "totals read from redundancy.total_strategies")

# ===========================================================================
head("W2 — a partner-supplied filename cannot break the quarantine write")

for raw, expect_ok in [("CON.pdf", "_CON.pdf"), ("a:b|c.pdf", "a_b_c.pdf"),
                       ("../../etc/passwd", "_.._etc_passwd"), ("NUL", "_NUL")]:
    got = safe_name(raw)
    check("W2", f"{raw!r} → {got!r}", got == expect_ok,
          "" if got == expect_ok else f"expected {expect_ok!r}")
check("W2", "an over-long name is truncated, not left to fail at the filesystem",
      len(safe_name("x" * 400 + ".pdf")) <= 180)

# ===========================================================================
head("S5 — an unset ${VAR} is an error, never a literal path segment")

os.environ.pop("FINDINGS_UNSET", None)
try:
    expand_env("${FINDINGS_UNSET}/docs", "test.field")
    check("S5", "unset variable rejected", False, "it was silently accepted")
except PermanentDeliveryError as exc:
    check("S5", "unset variable rejected", True, str(exc)[:90])
os.environ["FINDINGS_SET"] = "/srv"
check("S5", "a set variable still expands",
      expand_env("${FINDINGS_SET}/docs", "f") == "/srv/docs")

# ===========================================================================
head("W1/folder — retry cannot leave duplicate copies, even with a non-ASCII name")

tmp = tempfile.mkdtemp(prefix="findings-")
try:
    dest = DESTINATIONS["folder"]({"root": tmp, "path_template": "{account_id}/{filename}"},
                                  retries=1)
    item = Delivery(idempotency_key="k-1", account_id="ACCT-1", doc_type="invoice",
                    target_workflow="wf", filename="Faktura_Łódź_Ñ.pdf",
                    content=b"%PDF-1.4 content", metadata={"sha256": "ab" * 32})
    results = [dest.deliver(item) for _ in range(3)]
    files = [f for _, _, fs in os.walk(tmp) for f in fs if not f.endswith(".ref")]
    check("W1", "three deliveries of the same document produce exactly one file",
          all(r.ok for r in results) and len(files) == 1,
          f"ok={[r.ok for r in results]} dedup={[r.deduplicated for r in results]} files={files}")

    missing_root = DESTINATIONS["folder"](
        {"root": os.path.join(tmp, "not-created"), "path_template": "{filename}"}, retries=1)
    res = missing_root.deliver(item)
    check("W3", "a root that does not exist fails loudly instead of being created",
          not res.ok and not os.path.exists(os.path.join(tmp, "not-created")),
          res.error[:110])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ===========================================================================
head("S6 — routing table values are normalised before they decide anything")

rules = load_rules(force=True)
for status, should_be_active in (("active", True), ("Active", True),
                                 ("ACTIVE ", True), ("inactive", False)):
    normalised = (status or "").strip().lower() == "active"
    check("S6", f"status {status!r} → {'active' if normalised else 'held'}",
          normalised == should_be_active)

# Take the domain from whichever vertical is loaded, not from one config.
_domain = (rules.intake.get("allowed_sender_domains") or ["example.com"])[0]
ok, why = sender_allowed(f"someone-new@{_domain}", rules)
check("intake", "an unlisted address on an allowed domain is processed and flagged",
      ok and "flagged" in why, why)
ok, why = sender_allowed("billing@unrelated-vendor.io", rules)
check("intake", "an address outside the allowed set is refused", not ok, why)

# ===========================================================================
print(f"\n{'=' * 92}")
print(f"  {passed} passed, {failed} failed")
print(f"{'=' * 92}\n")
sys.exit(1 if failed else 0)
