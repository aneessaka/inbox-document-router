"""
HTTP surface.

Three groups of endpoints:
  /ingest/*   — what the n8n workflow calls
  /api/*      — what the operations dashboard reads and writes
  /mock-app/* — the stand-in customer application (demo only; delete in prod)
"""
from __future__ import annotations

import base64
import binascii
import csv
import json
import os
import secrets
from datetime import datetime, timezone

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from . import notify
from .mock_app import router as mock_router
from .models import (AuditLog, Document, EmailEvent, Exception_, SessionLocal,
                     UploadReceipt, RoutingMap, init_db)
from .destinations import Delivery, build_destination
from . import extract as extract_mod
from .pipeline import VALID_MODES, assess_file, idempotency_key, process_email
from .rules import MAP_PATH, RulesError, load as load_rules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

app = FastAPI(title="Remittance Ingestion Service", version="1.0.0",
              description="Email to classified, mapped, uploaded — with guardrails.")
app.include_router(mock_router)


# --------------------------------------------------------------------------
# Access control
#
# Off by default so the demo runs on localhost with no ceremony; the moment
# INGESTION_API_KEY is set, every /ingest, /api and /admin route requires it.
# Anyone who can reach an unprotected port can release a document into any
# account, so the startup banner says loudly when it is unset.
# --------------------------------------------------------------------------
API_KEY = os.environ.get("INGESTION_API_KEY", "").strip()


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not API_KEY:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, API_KEY):
        raise HTTPException(status_code=401, detail="missing or invalid x-api-key")


def iso(value: datetime | None) -> str | None:
    """
    Every timestamp this service stores is UTC, but SQLite hands them back
    naive. Serialise with an explicit offset so no client has to "know" that,
    and so a deployment whose system clock is not UTC cannot misread them.
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


# Audit rows carry a stage and an outcome; the outcome vocabulary depends on
# the stage (an email status at "complete", a file decision at "decide", a
# reviewer's action at "review"). The family is derived here so the UI never
# has to guess which label set applies — no column, no migration.
AUDIT_FAMILY_BY_STAGE = {"intake": "status", "expand": "status", "complete": "status",
                         "decide": "decision", "review": "review"}
DECISION_OUTCOMES = {"uploaded", "shadow_ok", "skipped_duplicate", "skipped_redundant",
                     "skipped_ignored", "skipped_not_in_pilot", "pending"}


def audit_family(stage: str, outcome: str) -> str:
    fam = AUDIT_FAMILY_BY_STAGE.get(stage)
    if fam:
        return fam
    return "decision" if outcome in DECISION_OUTCOMES else "status"


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


LIST_DOCS_CAP = 12   # markers shown per list row; the rest is a "+N"


def seed_routing_map(db: Session, reconcile: bool = False) -> dict:
    """
    The mapping table is a maintained CSV (or a Google Sheet export).

    Upserts every row in the file. With reconcile=True, rows that exist in the
    database but not in the file are marked INACTIVE - never deleted, because
    filed documents reference the account historically and a reviewer must be
    able to read that history. Returns what changed, by identifier.
    """
    report = {"added": [], "updated": [], "unchanged": [], "deactivated": [], "rows": 0}
    if not os.path.exists(MAP_PATH):
        return report
    seen: set[str] = set()
    with open(MAP_PATH, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            vid = (row.get("identifier") or "").strip()
            if not vid:
                continue
            seen.add(vid)
            fields = dict(account_id=row["account_id"].strip(),
                          account_name=row["account_name"].strip(),
                          status=(row.get("status") or "active").strip().lower(),
                          notes=(row.get("notes") or "").strip())
            existing = db.scalar(select(RoutingMap).where(RoutingMap.identifier_value == vid))
            if existing:
                changed = any(getattr(existing, k) != v for k, v in fields.items())
                for k, v in fields.items():
                    setattr(existing, k, v)
                report["updated" if changed else "unchanged"].append(vid)
            else:
                db.add(RoutingMap(identifier_value=vid, **fields))
                report["added"].append(vid)
            report["rows"] += 1
    if reconcile:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for vm in db.scalars(select(RoutingMap)).all():
            if vm.identifier_value in seen or vm.status == "inactive":
                continue
            vm.status = "inactive"
            note = f"absent from routing_map.csv on {stamp}"
            vm.notes = f"{vm.notes} | {note}" if vm.notes else note
            report["deactivated"].append(vm.identifier_value)
    db.commit()
    return report


@app.on_event("startup")
def _startup() -> None:
    init_db()
    r = load_rules(force=True)
    if not API_KEY:
        print("  [warn] INGESTION_API_KEY is not set — /ingest, /api and /admin are "
              "unauthenticated. Fine on localhost; set it before exposing the port.")
    print(f"  [ok] vertical={r.vertical} rules=v{r.version} "
          f"rollout={r.rollout.get('mode')} destination="
          f"{(r.raw.get('destination') or {}).get('type', 'rest_api')}")
    db = SessionLocal()
    try:
        seed_routing_map(db)
    finally:
        db.close()


# ------------------------------------------------------------------ ingest --
_INGEST_STRINGS = ("message_id", "from", "sender", "subject", "body_text", "body",
                   "thread_id", "received_at")


def _type_name(v) -> str:
    return {dict: "object", list: "array", str: "string", bool: "boolean",
            int: "number", float: "number", type(None): "null"}.get(type(v), type(v).__name__)


def _reject_malformed(payload: dict) -> None:
    """
    The contract is flat strings plus a list of {filename, mime_type,
    content_base64}. Anything else is refused with a 422 that names the field,
    because the alternative was found the hard way: n8n's Gmail Trigger with
    Simplify off sends `from` as {value:[{address,name}], text, html}, and that
    object used to reach SQLite and come back as a 500 with no hint of why.
    """
    def bad(field: str, why: str) -> None:
        raise HTTPException(status_code=422, detail=f"{field} {why}")

    if not isinstance(payload, dict):
        bad("payload", f"must be a JSON object, got {_type_name(payload)}")
    for field in _INGEST_STRINGS:
        v = payload.get(field)
        if v is not None and not isinstance(v, str):
            hint = ""
            if field in ("from", "sender") and isinstance(v, dict):
                hint = (" — this is the raw Gmail Trigger shape; the workflow's "
                        "'Build ingest payload' node must send from.value[0].address")
            bad(field, f"must be a string, got {_type_name(v)}{hint}")
    if not payload.get("message_id"):
        bad("message_id", "is required for idempotency")

    atts = payload.get("attachments")
    if atts is None:
        return
    if not isinstance(atts, list):
        bad("attachments", f"must be an array, got {_type_name(atts)}")
    for i, a in enumerate(atts):
        if not isinstance(a, dict):
            bad(f"attachments[{i}]", f"must be an object, got {_type_name(a)}")
        for key in ("filename", "mime_type"):
            if a.get(key) is not None and not isinstance(a[key], str):
                bad(f"attachments[{i}].{key}", f"must be a string, got {_type_name(a[key])}")
        content = a.get("content_base64")
        name = a.get("filename") or f"#{i}"
        if not isinstance(content, str):
            bad(f"attachments[{i}].content_base64",
                f"must be a base64 string, got {_type_name(content)} (file {name!r}); "
                "an attachment with no bytes is a workflow bug, not an empty document")
        try:
            base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError):
            bad(f"attachments[{i}].content_base64", f"is not valid base64 (file {name!r})")


@app.post("/ingest/email")
def ingest_email(payload: dict = Body(...), mode: str | None = Query(None),
                 db: Session = Depends(get_db), _: None = Depends(require_api_key)):
    """
    The single entry point the workflow layer calls, once per Gmail message.

    Returns the per-file decisions plus the Gmail/Slack actions n8n should
    carry out. Safe to call twice with the same message_id.
    """
    r = load_rules()
    _reject_malformed(payload)
    if mode is not None and mode not in VALID_MODES:
        # Fail closed and loudly. Silently treating an unknown mode as "live"
        # is how documents get filed during a shadow week.
        raise HTTPException(
            status_code=422,
            detail=f"unknown rollout mode {mode!r}; expected one of {sorted(VALID_MODES)}")
    outcome = process_email(payload, db, rules=r, mode_override=mode)
    return {
        "message_id": outcome.message_id,
        "status": outcome.status,
        "reason": outcome.reason,
        "rollout_mode": outcome.rollout_mode,
        "email_id": outcome.email_row_id,
        "counts": outcome.counts(),
        "files": [
            {
                "path": f.file.display_path,
                "doc_type": f.doc_type,
                "doc_type_score": f.doc_type_score,
                "identifier_value": f.identifier_value,
                "identifier_source": f.identifier_source,
                "identifier_confidence": f.identifier_confidence,
                "account_id": f.account_id,
                "account_name": f.account_name,
                "decision": f.decision,
                "reason": f.reason,
                "upload_ref": f.upload_ref,
                "exception": f.exception_kind,
            }
            for f in outcome.files
        ],
        "actions": notify.build(outcome, r),
    }


@app.get("/health")
def health(db: Session = Depends(get_db), check_destination: bool = False):
    r = load_rules()
    body = {"status": "ok", "vertical": r.vertical, "rules_version": r.version,
            "rollout_mode": r.rollout["mode"],
            "destination": (r.raw.get("destination") or {}).get("type", "rest_api"),
            "emails": db.scalar(select(func.count(EmailEvent.id))),
            "open_exceptions": db.scalar(
                select(func.count(Exception_.id)).where(Exception_.status == "open"))}
    if check_destination:
        try:
            ok, detail = build_destination(r).health()
        except Exception as exc:
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        body["destination_ok"], body["destination_detail"] = ok, detail
        if not ok:
            body["status"] = "degraded"
    return body


@app.post("/admin/reload-rules")
def reload_rules(_: None = Depends(require_api_key)):
    try:
        r = load_rules(force=True)
    except RulesError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "version": r.version, "rollout_mode": r.rollout["mode"]}


@app.post("/admin/reload-routing-map")
def reload_map(db: Session = Depends(get_db), _: None = Depends(require_api_key)):
    """Re-read routing_map.csv and reconcile: rows missing from the file go
    inactive (kept for history). The response says exactly what changed."""
    report = seed_routing_map(db, reconcile=True)
    return {"ok": True, **report}


# --------------------------------------------------------------------- api --
@app.get("/api/meta")
def meta(_: None = Depends(require_api_key)):
    """
    Everything the dashboard needs to render itself in this deployment's own
    vocabulary and thresholds — read once at page load, no business data.
    """
    r = load_rules()
    g = r.guardrails
    ident = r.identifier
    intake = r.intake
    return {
        "vertical": r.vertical,
        "labels": {"identifier": r.label, "account": r.account_label},
        "rules_version": r.version,
        "rollout_mode": r.rollout.get("mode"),
        "pilot_accounts": list(r.rollout.get("pilot_accounts") or []),
        "destination": (r.raw.get("destination") or {}).get("type", "rest_api"),
        "source_profile": r.raw.get("source_profile"),
        "confidence_floor": float(g.get("min_identifier_confidence", 0.75)),
        "min_classification_score": float(g.get("min_classification_score", 60)),
        "doc_types": [
            {"key": key, "label": spec.get("label", key),
             "workflow": spec.get("target_workflow"),
             "extensions": list(spec.get("extensions") or []),
             "min_score": spec.get("min_score", g.get("min_classification_score", 60)),
             "signals": spec.get("signals") or {}}
            for key, spec in r.doc_types.items()
        ],
        "identifier_strategies": [
            {"id": s.get("id"), "source": s.get("source"),
             "confidence": s.get("confidence"),
             "pattern": s.get("pattern"), "columns": list(s.get("columns") or [])}
            for s in ident.get("strategies") or []
        ],
        "senders": list(intake.get("allowed_senders") or []),
        "sender_domains": list(intake.get("allowed_sender_domains") or []),
    }


@app.get("/api/stats")
def stats(db: Session = Depends(get_db), _: None = Depends(require_api_key)):
    by_status = dict(db.execute(
        select(EmailEvent.status, func.count(EmailEvent.id)).group_by(EmailEvent.status)).all())
    by_decision = dict(db.execute(
        select(Document.decision, func.count(Document.id)).group_by(Document.decision)).all())
    by_kind = dict(db.execute(
        select(Exception_.kind, func.count(Exception_.id))
        .where(Exception_.status == "open").group_by(Exception_.kind)).all())
    r = load_rules()
    total_files = sum(by_decision.values()) or 1
    touched = by_decision.get("held", 0) + by_decision.get("failed", 0)
    return {
        "emails": sum(by_status.values()),
        "emails_by_status": by_status,
        "documents": sum(by_decision.values()),
        "documents_by_decision": by_decision,
        "open_exceptions_by_kind": by_kind,
        "open_exceptions": sum(by_kind.values()),
        "straight_through_rate": round(100 * (1 - touched / total_files), 1),
        "rollout_mode": r.rollout["mode"],
        "rules_version": r.version,
        "vertical": r.vertical,
        "labels": {"identifier": r.label, "account": r.account_label},
    }


@app.get("/api/emails")
def list_emails(status: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0,
                db: Session = Depends(get_db), _: None = Depends(require_api_key)):
    """Newest first. Returns a page plus the total so a client can page
    instead of silently truncating. `q` matches subject, sender, message id
    and any attachment filename, case-insensitively."""
    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    base = select(EmailEvent)
    if status:
        base = base.where(EmailEvent.status == status)
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        base = base.where(or_(
            EmailEvent.subject.ilike(like), EmailEvent.sender.ilike(like),
            EmailEvent.message_id.ilike(like),
            exists().where(Document.email_id == EmailEvent.id).where(
                or_(Document.filename.ilike(like), Document.container_path.ilike(like)))))
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    rows = db.scalars(base.order_by(EmailEvent.id.desc()).offset(offset).limit(limit)).all()
    out = []
    for e in rows:
        docs = db.scalars(select(Document).where(Document.email_id == e.id)).all()
        out.append({
            "id": e.id, "message_id": e.message_id, "sender": e.sender, "subject": e.subject,
            "status": e.status, "status_reason": e.status_reason,
            "received_at": iso(e.received_at), "processed_at": iso(e.processed_at),
            "rollout_mode": e.rollout_mode, "attachments": e.attachment_count,
            "files": len(docs),
            "uploaded": sum(1 for d in docs if d.decision in ("uploaded", "shadow_ok")),
            "held": sum(1 for d in docs if d.decision in ("held", "failed")),
            # One marker per document in the list view; the rest of the
            # document lives behind the detail endpoint.
            "documents": [{"id": d.id, "filename": d.filename, "container_path": d.container_path,
                           "decision": d.decision, "doc_type": d.doc_type} for d in docs[:LIST_DOCS_CAP]],
            "documents_total": len(docs),
        })
    return {"items": out, "total": total, "offset": offset, "limit": limit}


@app.get("/api/emails/{email_id}")
def email_detail(email_id: int, db: Session = Depends(get_db), _: None = Depends(require_api_key)):
    e = db.get(EmailEvent, email_id)
    if not e:
        raise HTTPException(404, "no such email")
    docs = db.scalars(select(Document).where(Document.email_id == email_id)).all()
    audit = db.scalars(select(AuditLog).where(AuditLog.email_id == email_id)
                       .order_by(AuditLog.id)).all()
    exc = db.scalars(select(Exception_).where(Exception_.email_id == email_id)).all()
    return {
        "email": {"id": e.id, "message_id": e.message_id, "sender": e.sender,
                  "subject": e.subject, "status": e.status, "status_reason": e.status_reason,
                  "received_at": iso(e.received_at), "processed_at": iso(e.processed_at),
                  "rollout_mode": e.rollout_mode, "rules_version": e.rules_version},
        "documents": [
            {"id": d.id, "filename": d.filename, "container_path": d.container_path,
             "extension": d.extension, "size_bytes": d.size_bytes, "sha256": d.sha256[:16],
             "doc_type": d.doc_type, "doc_type_score": d.doc_type_score,
             "doc_type_evidence": d.doc_type_evidence,
             "identifier_value": d.identifier_value, "identifier_source": d.identifier_source,
             "identifier_confidence": d.identifier_confidence,
             "identifier_candidates": json.loads(d.identifier_candidates or "[]"),
             "statement_ref": d.statement_ref,
             "account_id": d.account_id, "account_name": d.account_name,
             "target_workflow": d.target_workflow,
             "decision": d.decision, "decision_reason": d.decision_reason,
             "upload_ref": d.upload_ref, "attempts": d.attempts}
            for d in docs
        ],
        "exceptions": [{"id": x.id, "document_id": x.document_id, "kind": x.kind,
                        "detail": x.detail, "suggested_action": x.suggested_action,
                        "status": x.status, "resolution": x.resolution} for x in exc],
        "audit": [{"stage": a.stage, "outcome": a.outcome,
                   "family": audit_family(a.stage, a.outcome),
                   "document_id": a.document_id, "message": a.message,
                   "payload": json.loads(a.payload or "{}"), "ts": iso(a.ts)} for a in audit],
    }


def _exception_row(x: Exception_, d: Document | None, e: EmailEvent | None) -> dict:
    return {
        "id": x.id, "kind": x.kind, "detail": x.detail,
        "suggested_action": x.suggested_action, "status": x.status,
        "created_at": iso(x.created_at), "resolved_at": iso(x.resolved_at),
        "email": {"id": e.id, "subject": e.subject, "sender": e.sender} if e else None,
        # The whole journey of the file, so the queue never needs a second
        # request to explain why something is waiting on a person.
        "document": ({"id": d.id, "filename": d.filename,
                      "container_path": d.container_path,
                      "extension": d.extension, "size_bytes": d.size_bytes,
                      "sha256": (d.sha256 or "")[:12],
                      "doc_type": d.doc_type, "doc_type_score": d.doc_type_score,
                      "doc_type_evidence": d.doc_type_evidence,
                      "identifier_value": d.identifier_value,
                      "identifier_source": d.identifier_source,
                      "identifier_confidence": d.identifier_confidence,
                      "candidates": json.loads(d.identifier_candidates or "[]"),
                      "statement_ref": d.statement_ref,
                      "account_id": d.account_id, "account_name": d.account_name,
                      "decision": d.decision, "decision_reason": d.decision_reason,
                      "releasable": bool(d.stored_path)} if d else None),
    }


@app.get("/api/exceptions")
def list_exceptions(status: str = "open", kind: str | None = None, q: str | None = None,
                    limit: int | None = None, offset: int = 0, focus_id: int | None = None,
                    db: Session = Depends(get_db), _: None = Depends(require_api_key)):
    """
    Newest first. Without `limit` this returns the plain list it always did
    (the workflow and the reliability suite read it that way). With `limit`
    it returns a page plus the total and per-kind counts for the whole
    status, so a queue of thousands renders as fast as a queue of ten.
    `focus_id` guarantees that one item is in the page (a cross-link target).
    """
    base = (select(Exception_, Document, EmailEvent)
            .outerjoin(Document, Document.id == Exception_.document_id)
            .outerjoin(EmailEvent, EmailEvent.id == Exception_.email_id)
            .where(Exception_.status == status))
    if kind:
        base = base.where(Exception_.kind == kind)
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        base = base.where(or_(Document.filename.ilike(like), Document.container_path.ilike(like),
                              Document.identifier_value.ilike(like), Document.identifier_candidates.ilike(like),
                              EmailEvent.subject.ilike(like), EmailEvent.sender.ilike(like)))
    ordered = base.order_by(Exception_.id.desc())
    if limit is None:
        return [_exception_row(x, d, e) for x, d, e in db.execute(ordered).all()]

    limit = max(1, min(int(limit), 500))
    offset = max(0, int(offset))
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    rows = [_exception_row(x, d, e) for x, d, e in db.execute(ordered.offset(offset).limit(limit)).all()]
    if focus_id and not any(r["id"] == focus_id for r in rows):
        hit = db.execute(base.where(Exception_.id == focus_id)).first()
        if hit:
            rows.insert(0, _exception_row(*hit))
    by_kind = dict(db.execute(
        select(Exception_.kind, func.count(Exception_.id))
        .where(Exception_.status == status).group_by(Exception_.kind)).all())
    return {"items": rows, "total": total, "offset": offset, "limit": limit, "by_kind": by_kind}


@app.post("/api/exceptions/{exc_id}/resolve")
def resolve_exception(exc_id: int, body: dict = Body(...), db: Session = Depends(get_db),
                      _: None = Depends(require_api_key)):
    """
    A reviewer's decision. Two actions:
      dismiss  — the file genuinely needs no upload; recorded with a note.
      release  — assign the right customer (and doc type) and upload it now,
                 through the same idempotent path as automatic uploads.
    """
    x = db.get(Exception_, exc_id)
    if not x:
        raise HTTPException(404, "no such exception")
    if x.status != "open":
        raise HTTPException(409, f"exception is already {x.status}")

    action = body.get("action", "dismiss")
    who = body.get("resolved_by", "ops")
    note = body.get("note", "")

    if action == "dismiss":
        x.status = "dismissed"
        x.resolution = f"dismissed: {note}" if note else "dismissed"
        x.resolved_by, x.resolved_at = who, datetime.now(timezone.utc)
        db.add(AuditLog(email_id=x.email_id, document_id=x.document_id, stage="review",
                        outcome="dismissed", message=note, payload=json.dumps({"by": who})))
        db.commit()
        return {"ok": True, "status": x.status}

    if action != "release":
        raise HTTPException(422, "action must be 'release' or 'dismiss'")

    r = load_rules()
    d = db.get(Document, x.document_id) if x.document_id else None
    if not d or not d.stored_path or not os.path.exists(d.stored_path):
        raise HTTPException(409, "no stored content for this document — ask the partner to resend")

    account = body.get("account_id")
    identifier_value = body.get("identifier_value")
    if identifier_value and not account:
        vm = db.scalar(select(RoutingMap).where(RoutingMap.identifier_value == identifier_value))
        if not vm:
            raise HTTPException(422, f"{r.label} {identifier_value} is not in the routing table")
        account, d.account_name = vm.account_id, vm.account_name
    if not account:
        raise HTTPException(422, "release needs account_id or a mappable identifier_value")

    doc_type = body.get("doc_type") or d.doc_type
    if not doc_type:
        raise HTTPException(422, "release needs a doc_type for an unclassified file")
    mode = r.rollout.get("mode", "shadow")
    if mode not in ("pilot", "live"):
        raise HTTPException(
            409,
            f"rollout mode is {mode!r}; releasing would deliver a document during a "
            f"non-delivering stage. Switch to pilot or live first.")
    workflow = r.doc_types.get(doc_type, {}).get("target_workflow", d.target_workflow or "")

    with open(d.stored_path, "rb") as fh:
        content = fh.read()
    key = idempotency_key(d.sha256, account, doc_type)
    prior = db.scalar(select(UploadReceipt).where(UploadReceipt.idempotency_key == key))
    if prior:
        d.decision, d.upload_ref = "skipped_duplicate", prior.remote_id
        d.decision_reason = f"already filed as {prior.remote_id}"
    else:
        dest = build_destination(r)
        res = dest.deliver(Delivery(
            idempotency_key=key, account_id=account, doc_type=doc_type,
            target_workflow=workflow, filename=d.filename, content=content,
            metadata={"released_by": who, "sha256": d.sha256,
                      "identifier": identifier_value or d.identifier_value}))
        if not res.ok:
            raise HTTPException(502, f"delivery to {dest.name} failed: {res.error}")
        d.decision, d.upload_ref, d.attempts = "uploaded", res.ref, res.attempts
        d.decision_reason = f"released by {who}: {note}".strip()
        db.add(UploadReceipt(idempotency_key=key, document_id=d.id, remote_id=res.ref,
                             account_id=account, doc_type=doc_type))

    d.account_id, d.doc_type, d.target_workflow = account, doc_type, workflow
    if identifier_value:
        d.identifier_value, d.identifier_source, d.identifier_confidence = identifier_value, "human_review", 1.0
    x.status = "resolved"
    x.resolution = f"released to {account} by {who}. {note}".strip()
    x.resolved_by, x.resolved_at = who, datetime.now(timezone.utc)

    still_open = db.scalar(select(func.count(Exception_.id)).where(
        Exception_.email_id == x.email_id, Exception_.status == "open"))
    if x.email_id and not still_open:
        e = db.get(EmailEvent, x.email_id)
        if e:
            e.status = "processed"
            e.status_reason = (e.status_reason + " | resolved in review").strip(" |")

    db.add(AuditLog(email_id=x.email_id, document_id=d.id, stage="review", outcome="released",
                    message=f"released to {account}", payload=json.dumps({"by": who, "note": note})))
    db.commit()
    return {"ok": True, "status": x.status, "document_decision": d.decision, "upload_ref": d.upload_ref}


@app.get("/api/routing-map")
def routing_map(db: Session = Depends(get_db), _: None = Depends(require_api_key)):
    # Documents that resolved to each account, whatever happened to them next.
    # A row with zero usage is either a typo or a customer who stopped sending.
    usage = dict(db.execute(
        select(Document.account_id, func.count(Document.id))
        .where(Document.account_id.is_not(None)).group_by(Document.account_id)).all())
    return [{"identifier_value": v.identifier_value, "account_id": v.account_id,
             "account_name": v.account_name, "status": v.status, "notes": v.notes,
             "documents": usage.get(v.account_id, 0)}
            for v in db.scalars(select(RoutingMap).order_by(RoutingMap.identifier_value)).all()]


@app.delete("/api/routing-map/{identifier_value}")
def delete_route(identifier_value: str, db: Session = Depends(get_db),
                 _: None = Depends(require_api_key)):
    """Explicit removal from the UI. Documents keep their account_id text, so
    history still reads; only future routing for this identifier stops."""
    vm = db.scalar(select(RoutingMap).where(RoutingMap.identifier_value == identifier_value))
    if not vm:
        raise HTTPException(404, "no such routing row")
    db.delete(vm)
    db.commit()
    return {"ok": True, "identifier_value": identifier_value}


@app.post("/api/routing-map")
def upsert_customer(body: dict = Body(...), db: Session = Depends(get_db),
                    _: None = Depends(require_api_key)):
    vid = (body.get("identifier_value") or "").strip()
    if not vid:
        raise HTTPException(422, "identifier_value is required")
    vm = db.scalar(select(RoutingMap).where(RoutingMap.identifier_value == vid))
    if not vm:
        vm = RoutingMap(identifier_value=vid, account_id="", account_name="")
        db.add(vm)
    vm.account_id = body.get("account_id", vm.account_id)
    vm.account_name = body.get("account_name", vm.account_name)
    vm.status = body.get("status", vm.status or "active")
    vm.notes = body.get("notes", vm.notes)
    db.commit()
    return {"ok": True, "identifier_value": vid}


@app.get("/api/rules")
def get_rules(_: None = Depends(require_api_key)):
    r = load_rules()
    return JSONResponse(r.raw)


@app.post("/api/rules/test")
def test_rules(body: dict = Body(...), db: Session = Depends(get_db),
               _: None = Depends(require_api_key)):
    """
    What the engine WOULD decide for one file, using the exact per-file code
    path the pipeline runs (pipeline.assess_file). Nothing is written and no
    destination is called: the routing table is read, that is all.
    """
    r = load_rules()
    filename = (body.get("filename") or "").strip() or "unnamed.txt"
    subject = body.get("subject") or ""
    email_body = body.get("body_text") or body.get("body") or ""
    content = body.get("content") or ""
    f = extract_mod.ExtractedFile(filename=filename, container_path="",
                                  data=content.encode("utf-8"))
    if f.extension not in (".csv", ".tsv", ".txt", ".dat", ".rpt"):
        # Text formats go through the real reader inside assess_file (so CSV
        # columns work). For anything else the pasted text stands in for what
        # the PDF reader would have produced, and the reader is told so.
        f.text, f.text_ready = content, True
    fo = assess_file(f, subject, email_body, r, db)
    return {
        "filename": filename, "extension": f.extension, "size_bytes": len(f.data),
        "sha256": f.sha256[:12] if f.data else "",
        "decision": fo.decision,
        "would": ("file" if fo.decision == "pending" else
                  "skip" if fo.decision.startswith("skipped") else "hold"),
        "decision_reason": (fo.reason if fo.decision != "pending" else
                            f"all guardrails passed - would file to {fo.account_id} / {fo.target_workflow}"),
        "exception_kind": fo.exception_kind, "suggested_action": fo.suggested_action,
        "doc_type": fo.doc_type, "doc_type_score": fo.doc_type_score,
        "doc_type_evidence": "; ".join(fo.evidence), "target_workflow": fo.target_workflow,
        "identifier_value": fo.identifier_value, "identifier_source": fo.identifier_source,
        "identifier_confidence": fo.identifier_confidence,
        "candidates": fo.identifier_candidates, "statement_ref": fo.statement_ref,
        "account_id": fo.account_id, "account_name": fo.account_name,
        "csv_headers": f.csv_headers, "csv_rows": len(f.csv_rows),
    }


# --------------------------------------------------------------- dashboard --
@app.get("/", response_class=HTMLResponse)
def dashboard():
    with open(os.path.join(ROOT, "app", "dashboard.html"), encoding="utf-8") as fh:
        return HTMLResponse(fh.read())
