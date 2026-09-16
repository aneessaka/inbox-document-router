"""
The ingestion pipeline.

Reads like the brief, in order: intake -> expand -> filter -> classify ->
identify -> map -> de-duplicate -> upload -> record -> surface exceptions.
Every branch writes an audit row, so any email can be traced end to end
afterwards without re-running anything.
"""
from __future__ import annotations

import base64
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import classify as classify_mod
from . import extract as extract_mod
from . import identify as identify_mod
from .destinations import Delivery, Destination, build_destination, safe_name
from .models import AuditLog, Document, EmailEvent, Exception_, UploadReceipt, RoutingMap
from .rules import Rules, load as load_rules

TERMINAL_OK = {"uploaded", "shadow_ok", "skipped_duplicate", "skipped_redundant",
               "skipped_ignored", "skipped_not_in_pilot"}
UPLOADED_LIKE = {"uploaded", "shadow_ok"}

# The only modes permitted to call the destination. Everything else — including
# a typo — is held, never delivered.
DELIVERING_MODES = {"pilot", "live"}
VALID_MODES = {"corpus", "shadow", "pilot", "live"}

# How much each stage is allowed to do. A request may ask for a LOWER rank than
# the deployment is configured for, never a higher one: a caller who can reach
# the port must not be able to end a client's shadow week by adding ?mode=live.
MODE_RANK = {"corpus": 0, "shadow": 1, "pilot": 2, "live": 3}


def effective_mode(configured: str, requested: str | None) -> str:
    """The more conservative of what is configured and what was asked for."""
    if not requested or requested not in MODE_RANK:
        return configured
    if configured not in MODE_RANK:
        return configured
    return requested if MODE_RANK[requested] < MODE_RANK[configured] else configured


@dataclass
class FileOutcome:
    file: extract_mod.ExtractedFile
    decision: str = "held"
    reason: str = ""
    doc_type: str | None = None
    doc_type_score: float = 0.0
    evidence: list[str] = field(default_factory=list)
    identifier_value: str | None = None
    identifier_source: str = ""
    identifier_confidence: float = 0.0
    identifier_candidates: list[dict] = field(default_factory=list)
    statement_ref: str | None = None
    total: float | None = None
    account_id: str | None = None
    account_name: str | None = None
    target_workflow: str | None = None
    exception_kind: str | None = None
    exception_detail: str = ""
    suggested_action: str = ""
    upload_ref: str | None = None
    attempts: int = 0


@dataclass
class EmailOutcome:
    message_id: str
    status: str
    reason: str = ""
    rollout_mode: str = "shadow"
    files: list[FileOutcome] = field(default_factory=list)
    email_row_id: int | None = None

    def counts(self) -> dict[str, int]:
        c: dict[str, int] = defaultdict(int)
        for f in self.files:
            c[f.decision] += 1
        return dict(c)


# ---------------------------------------------------------------- helpers --
def _audit(db: Session, email_id: int | None, document_id: int | None,
           stage: str, outcome: str, message: str, payload: dict | None = None) -> None:
    db.add(AuditLog(email_id=email_id, document_id=document_id, stage=stage,
                    outcome=outcome, message=message,
                    payload=json.dumps(payload or {}, default=str)[:8000]))


def sender_allowed(sender: str, r: Rules) -> tuple[bool, str]:
    s = (sender or "").strip().lower()
    addr = s.split("<")[-1].rstrip(">").strip() if "<" in s else s
    intake = r.intake
    if addr in {a.lower() for a in intake.get("allowed_senders", [])}:
        return True, "listed sender"
    domain = addr.rsplit("@", 1)[-1] if "@" in addr else ""
    if domain in {d.lower() for d in intake.get("allowed_sender_domains", [])}:
        policy = intake.get("unlisted_sender_from_allowed_domain", "flag_and_process")
        if policy == "reject":
            return False, (f"{addr!r} is on the allowed domain {domain} but is not a listed "
                           f"sender, and unlisted_sender_from_allowed_domain is 'reject'")
        return True, f"unlisted address on allowed domain {domain} — processed and flagged"
    return False, f"sender {addr!r} is not in the allowed set"


def idempotency_key(sha256: str, account: str, doc_type: str) -> str:
    return f"{sha256}:{account}:{doc_type}"


def resolve_route(db: Session, identifier_value: str) -> RoutingMap | None:
    return db.scalar(select(RoutingMap).where(RoutingMap.identifier_value == identifier_value))


def assess_file(f: extract_mod.ExtractedFile, subject: str, body: str,
                r: Rules, db: Session) -> FileOutcome:
    """
    Everything the engine decides about ONE file, in pipeline order: ignore
    rules, size, readability, classification, identifier, routing table, and
    the guardrails between them. Returns the outcome with decision "pending"
    when every guardrail passed and the file is ready to deliver.

    This is the single code path — process_email() calls it per attachment,
    and /api/rules/test calls it to show what the engine WOULD do. The tester
    can therefore never drift from the pipeline. It reads the routing table
    and writes nothing.
    """
    fo = FileOutcome(file=f)

    ig = classify_mod.should_ignore(f, r)
    if ig.ignored:
        fo.decision, fo.reason = "skipped_ignored", ig.reason
        return fo

    if classify_mod.is_oversized(f, r):
        fo.decision = "held"
        fo.reason = f"{len(f.data)} bytes exceeds ignore.max_bytes"
        fo.exception_kind, fo.exception_detail = "oversized_attachment", fo.reason
        fo.suggested_action = "Confirm the file is legitimate, then raise ignore.max_bytes or split the file."
        return fo

    extract_mod.read_content(f)
    if f.corrupt:
        fo.decision = "held"
        fo.reason = f.corrupt_reason
        fo.exception_kind, fo.exception_detail = "corrupt_attachment", f.corrupt_reason
        fo.suggested_action = "Ask the partner to resend this attachment."
        return fo

    cl = classify_mod.classify(f, subject, r)
    fo.doc_type, fo.doc_type_score, fo.evidence = cl.doc_type, cl.score, cl.evidence
    fo.target_workflow = cl.target_workflow

    ident = identify_mod.extract_identifier(f, subject, body, r)
    fo.identifier_candidates = ident.as_dict()
    fo.statement_ref = identify_mod.extract_statement_ref(f, r)
    fo.total = identify_mod.extract_total(f, r)

    if cl.doc_type is not None and cl.is_ambiguous and \
            r.guardrails.get("on_ambiguous_doc_type", "hold_for_review") == "hold_for_review":
        fo.decision = "held"
        fo.reason = (f"{cl.doc_type} scored {cl.score:.0f} and {cl.runner_up} scored "
                     f"{cl.runner_up_score:.0f} — too close to call")
        fo.exception_kind, fo.exception_detail = "ambiguous_doc_type", fo.reason
        fo.suggested_action = (
            "Pick the right type in review, then sharpen the signals in rules.yaml "
            "so the two profiles separate.")
        return fo

    if cl.doc_type is None:
        fo.decision = "held"
        fo.reason = "; ".join(cl.evidence) or "no document profile matched"
        fo.exception_kind, fo.exception_detail = "unknown_doc_type", fo.reason
        hint = classify_mod.llm_fallback(f, subject, r)
        fo.suggested_action = (
            f"Model suggests {hint.get('doc_type')} ({hint.get('confidence')}): {hint.get('reason')}"
            if hint else
            "Add a document profile to rules.yaml under doc_types, or add the filename to ignore.")
        return fo

    if ident.conflict:
        fo.decision = "held"
        fo.reason = f"conflicting {r.label}s: {', '.join(ident.conflict_values)}"
        fo.exception_kind, fo.exception_detail = "conflicting_identifier", fo.reason
        fo.suggested_action = (f"Pick the correct {r.account_label} in review, "
                               f"or ask the sender to clarify.")
        return fo

    if not ident.value:
        fo.decision = "held"
        fo.reason = f"no {r.label} found in filename, subject, body or file content"
        fo.exception_kind, fo.exception_detail = "missing_identifier", fo.reason
        fo.suggested_action = (f"Assign the {r.account_label} manually, or add an "
                               f"extraction strategy for this format.")
        return fo

    fo.identifier_value, fo.identifier_source, fo.identifier_confidence = ident.value, ident.source, ident.confidence

    floor = float(r.guardrails.get("min_identifier_confidence", 0.75))
    if ident.confidence < floor:
        fo.decision = "held"
        fo.reason = (f"{r.label} {ident.value} found only via {ident.source} "
                     f"(confidence {ident.confidence:.2f} < {floor:.2f})")
        fo.exception_kind, fo.exception_detail = "low_confidence_identifier", fo.reason
        fo.suggested_action = f"Confirm this belongs to {ident.value} and release, or reassign."
        return fo

    cust = resolve_route(db, ident.value)
    if cust is None:
        fo.decision = "held"
        fo.reason = f"{r.label} {ident.value} is not in the routing table"
        fo.exception_kind, fo.exception_detail = "unknown_identifier", fo.reason
        fo.suggested_action = f"Add {ident.value} to the routing table, then release."
        return fo
    if (cust.status or "").strip().lower() != "active":
        fo.decision = "held"
        fo.reason = f"{r.label} {ident.value} maps to {cust.account_id}, which is {cust.status}"
        fo.exception_kind, fo.exception_detail = "inactive_account", fo.reason
        fo.suggested_action = (f"Confirm with account management before filing to a "
                               f"closed {r.account_label}.")
        return fo

    fo.account_id, fo.account_name = cust.account_id, cust.account_name
    fo.decision = "pending"
    return fo


# --------------------------------------------------------------- pipeline --
def process_email(payload: dict, db: Session, *, rules: Rules | None = None,
                  mode_override: str | None = None,
                  destination: Destination | None = None) -> EmailOutcome:
    r = rules or load_rules()
    mode = effective_mode(r.rollout.get("mode", "shadow"), mode_override)
    message_id = payload.get("message_id") or payload.get("id") or ""
    sender = payload.get("from") or payload.get("sender") or ""
    subject = payload.get("subject") or ""
    body = payload.get("body_text") or payload.get("body") or ""

    out = EmailOutcome(message_id=message_id, status="processed", rollout_mode=mode)

    # -- 1. email-level idempotency: the cheapest possible short circuit -----
    existing = db.scalar(select(EmailEvent).where(EmailEvent.message_id == message_id))
    if existing:
        out.status = "duplicate"
        out.reason = f"message id already processed on {existing.processed_at:%Y-%m-%d %H:%M} (status {existing.status})"
        out.email_row_id = existing.id
        _audit(db, existing.id, None, "intake", "duplicate", out.reason)
        db.commit()
        return out

    ev = EmailEvent(
        message_id=message_id, thread_id=payload.get("thread_id"), sender=sender,
        subject=subject, rollout_mode=mode, rules_version=r.version,
        attachment_count=len(payload.get("attachments") or []),
        received_at=_parse_dt(payload.get("received_at")),
    )
    db.add(ev)
    db.flush()
    out.email_row_id = ev.id

    # -- 2. sender gate ------------------------------------------------------
    ok, why = sender_allowed(sender, r)
    if not ok and r.intake.get("reject_unknown_senders", True):
        ev.status = out.status = "rejected"
        ev.status_reason = out.reason = why
        db.add(Exception_(email_id=ev.id, kind="unknown_sender", severity="review", detail=why,
                          suggested_action="Add the address to intake.allowed_senders in rules.yaml, or ignore."))
        _audit(db, ev.id, None, "intake", "rejected", why, {"sender": sender})
        db.commit()
        return out
    _audit(db, ev.id, None, "intake", "ok", why, {"sender": sender, "subject": subject})

    # -- 3. attachments -> flat file list ------------------------------------
    raw_files = [
        extract_mod.ExtractedFile(
            filename=a.get("filename", "unnamed"),
            container_path="",
            data=base64.b64decode(a.get("content_base64", "")),
            mime_type=a.get("mime_type", ""),
        )
        for a in (payload.get("attachments") or [])
    ]
    flat = extract_mod.expand(raw_files, r.archives)
    _audit(db, ev.id, None, "expand", "ok",
           f"{len(raw_files)} attachment(s) expanded to {len(flat)} file(s)",
           {"files": [f.display_path for f in flat]})

    outcomes: list[FileOutcome] = []

    # -- 4. per-file assessment ---------------------------------------------
    for f in flat:
        outcomes.append(assess_file(f, subject, body, r, db))

    # -- 5. redundant versions of the same report ----------------------------
    _apply_redundancy(outcomes, r)

    # -- 6. persist rows, then upload ----------------------------------------
    destination = destination or build_destination(r)
    seen_keys_this_run: set[str] = set()

    for fo in outcomes:
        doc = Document(
            email_id=ev.id, filename=fo.file.basename, container_path=fo.file.container_path,
            extension=fo.file.extension, size_bytes=len(fo.file.data),
            sha256=fo.file.sha256 if fo.file.data else "",
            doc_type=fo.doc_type, doc_type_score=fo.doc_type_score,
            doc_type_evidence="; ".join(fo.evidence)[:4000],
            identifier_value=fo.identifier_value, identifier_source=fo.identifier_source,
            identifier_confidence=fo.identifier_confidence,
            identifier_candidates=json.dumps(fo.identifier_candidates),
            statement_ref=fo.statement_ref,
            account_id=fo.account_id, account_name=fo.account_name,
            target_workflow=fo.target_workflow,
            decision=fo.decision, decision_reason=fo.reason,
        )
        db.add(doc)
        db.flush()

        if fo.decision == "pending":
            key = idempotency_key(doc.sha256, fo.account_id or "", fo.doc_type or "")

            prior = db.scalar(select(UploadReceipt).where(UploadReceipt.idempotency_key == key))
            if prior or key in seen_keys_this_run:
                fo.decision = "skipped_duplicate"
                fo.reason = (f"already uploaded as {prior.remote_id} on {prior.created_at:%Y-%m-%d %H:%M}"
                             if prior else "identical file already handled earlier in this same email")
                fo.upload_ref = prior.remote_id if prior else None

            # Delivery is opt-in per mode and fails CLOSED. An unrecognised
            # mode must never reach the destination: a typo in a workflow node
            # during what the client believes is a shadow week would otherwise
            # file real documents.
            elif mode in ("corpus", "shadow"):
                fo.decision = "shadow_ok"
                fo.reason = (f"{mode} mode — would file to {fo.account_id} "
                             f"/ {fo.target_workflow} via {destination.name}; no call made")

            elif mode == "pilot" and fo.account_id not in set(r.rollout.get("pilot_accounts", [])):
                fo.decision = "skipped_not_in_pilot"
                fo.reason = f"{fo.account_id} is not in rollout.pilot_accounts"

            elif mode not in DELIVERING_MODES:
                fo.decision = "held"
                fo.reason = (f"rollout mode {mode!r} is not a recognised mode "
                             f"({sorted(VALID_MODES)}); refusing to deliver")
                fo.exception_kind, fo.exception_detail = "invalid_rollout_mode", fo.reason
                fo.suggested_action = ("Fix rollout.mode in rules.yaml, or the mode "
                                       "parameter the workflow is sending, then re-run.")

            else:
                # Commit before the delivery attempt. Retry backoff can sleep
                # for the better part of a minute; holding a SQLite write lock
                # across that blocks every other ingest and every dashboard
                # action, which n8n then sees as a timeout and retries.
                db.commit()
                res = destination.deliver(Delivery(
                    idempotency_key=key,
                    account_id=fo.account_id or "",
                    doc_type=fo.doc_type or "",
                    target_workflow=fo.target_workflow or "",
                    filename=fo.file.basename,
                    content=fo.file.data,
                    metadata={"identifier": fo.identifier_value, "statement_ref": fo.statement_ref,
                              "message_id": message_id, "sha256": doc.sha256},
                ))
                fo.attempts = res.attempts
                if res.ok:
                    fo.decision = "uploaded"
                    fo.upload_ref = res.ref
                    fo.reason = (f"filed to {fo.account_id} / {fo.target_workflow} "
                                 f"via {destination.name}"
                                 + (" (destination recognised the idempotency key)"
                                    if res.deduplicated else ""))
                    db.add(UploadReceipt(idempotency_key=key, document_id=doc.id,
                                         remote_id=res.ref,
                                         account_id=fo.account_id or "",
                                         doc_type=fo.doc_type or ""))
                    seen_keys_this_run.add(key)
                else:
                    fo.decision = "failed"
                    fo.reason = (f"delivery to {destination.name} failed after "
                                 f"{res.attempts} attempt(s): {res.error}")
                    fo.exception_kind, fo.exception_detail = "upload_failed", fo.reason
                    fo.suggested_action = (
                        "Fix the configuration and retry from the queue." if res.permanent
                        else "Retry from the exception queue once the destination is healthy.")

        doc.decision, doc.decision_reason = fo.decision, fo.reason[:4000]
        doc.upload_ref, doc.attempts = fo.upload_ref, fo.attempts

        # Held and failed files keep their bytes so a reviewer can release
        # them later without asking the partner to resend.
        if fo.decision in ("held", "failed") and fo.file.data:
            doc.stored_path = _quarantine(doc.id, fo.file)

        if fo.exception_kind:
            db.add(Exception_(email_id=ev.id, document_id=doc.id, kind=fo.exception_kind,
                              detail=fo.exception_detail[:4000],
                              suggested_action=fo.suggested_action[:1000]))

        _audit(db, ev.id, doc.id, "decide", fo.decision, fo.reason[:1000],
               {"file": fo.file.display_path, "doc_type": fo.doc_type,
                "identifier_value": fo.identifier_value, "account": fo.account_id})

    # -- 7. roll the file decisions up into one email status -----------------
    ev.status, ev.status_reason = _email_status(outcomes)
    ev.processed_at = datetime.now(timezone.utc)
    out.status, out.reason, out.files = ev.status, ev.status_reason, outcomes
    _audit(db, ev.id, None, "complete", ev.status, ev.status_reason,
           {k: v for k, v in out.counts().items()})
    db.commit()
    return out


QUARANTINE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "quarantine")


def _quarantine(doc_id: int, f: extract_mod.ExtractedFile) -> str:
    """
    Keep a held file's bytes so a reviewer can release it later.

    The name comes from a partner's archive, so it is sanitised first: a member
    called CON.pdf or one containing ':' would raise OSError on Windows and take
    down the whole email — breaking the promise that one bad file never blocks
    a good one.
    """
    os.makedirs(QUARANTINE, exist_ok=True)
    path = os.path.join(QUARANTINE, f"{doc_id}_{safe_name(f.basename)}")
    with open(path, "wb") as fh:
        fh.write(f.data)
    return path


# Config speaks the user's vocabulary; these are the FileOutcome attributes
# behind each name. Anything not listed here is rejected at config load, so a
# typo in group_by can never silently disable redundancy detection.
GROUP_FIELDS: dict[str, str] = {
    "doc_type": "doc_type",
    "identifier": "identifier_value",
    "account": "account_id",
    "statement_ref": "statement_ref",
    "extension": None,          # resolved from the file itself
}


def _group_value(fo: "FileOutcome", key: str):
    if key == "extension":
        return fo.file.extension
    return getattr(fo, GROUP_FIELDS[key], None)


def _apply_redundancy(outcomes: list[FileOutcome], r: Rules) -> None:
    cfg = r.redundancy
    if not cfg.get("enabled", True):
        return
    keys = cfg.get("group_by", ["doc_type", "identifier_value", "statement_ref"])
    order = cfg.get("prefer_extension_order", [])
    keep = int(cfg.get("keep", 1))

    groups: dict[tuple, list[FileOutcome]] = defaultdict(list)
    for fo in outcomes:
        if fo.decision != "pending":
            continue
        key = tuple(_group_value(fo, k) for k in keys)
        # A missing grouping key means we cannot prove two files are the same
        # report. Two chargebacks with no payment reference are two documents,
        # not a duplicate — so ungroupable files are left alone.
        if any(v in (None, "") for v in key):
            continue
        groups[key].append(fo)

    for key, members in groups.items():
        if len(members) <= keep:
            continue

        if cfg.get("hold_on_value_mismatch", True):
            totals = {round(m.total, 2) for m in members if m.total is not None}
            if len(totals) > 1:
                for m in members:
                    m.decision = "held"
                    m.reason = (f"redundancy group {key} disagrees on totals {sorted(totals)} — "
                                "the copies are not identical")
                    m.exception_kind = "redundancy_value_mismatch"
                    m.exception_detail = m.reason
                    m.suggested_action = "Compare the copies and choose which one is authoritative."
                continue

        def rank(m: FileOutcome) -> tuple[int, int, str]:
            ext = m.file.extension
            return (order.index(ext) if ext in order else len(order),
                    -len(m.file.data), m.file.basename)

        members.sort(key=rank)
        winner = members[0]
        for m in members[keep:]:
            m.decision = "skipped_redundant"
            m.reason = (f"redundant copy of {winner.file.basename} "
                        f"(same {', '.join(f'{k}={v}' for k, v in zip(keys, key))}); "
                        f"{winner.file.extension} preferred over {m.file.extension}")


def _email_status(outcomes: list[FileOutcome]) -> tuple[str, str]:
    c = defaultdict(int)
    for fo in outcomes:
        c[fo.decision] += 1
    good = sum(c[k] for k in UPLOADED_LIKE)
    held = c["held"]
    failed = c["failed"]
    # Only report what actually happened — a row of zeroes reads as noise and
    # buries the one count an operator is looking for.
    summary = ", ".join(f"{v} {k}" for k, v in sorted(c.items()) if v)

    if failed and good == 0 and held == 0:
        return "failed", summary
    if (held or failed) and good:
        return "partial", summary
    if held or failed:
        return "held", summary
    return "processed", summary or "no processable attachments"


def _parse_dt(value) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)
    # A timestamp with no offset is taken as UTC, which is what every other
    # datetime in this service is. Never let a naive value in.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
