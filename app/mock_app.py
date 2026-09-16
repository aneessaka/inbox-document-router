"""
Stand-in for the customer's own application API.

It exists so the demo can prove the idempotency contract end to end instead of
asserting it. It honours Idempotency-Key exactly the way a well-behaved API
should: the same key returns the same document id and creates nothing new.
`/_arm_failures` lets the demo force transient 503s to show retry + backoff.
"""
from __future__ import annotations

import hashlib
import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile

router = APIRouter(prefix="/mock-app", tags=["mock customer application"])

_STORE: dict[str, dict] = {}       # idempotency key -> stored record
_ACCOUNTS: dict[str, list[dict]] = {}
_FAIL_BUDGET = {"n": 0}


@router.post("/_arm_failures")
def arm_failures(n: int = 0) -> dict:
    _FAIL_BUDGET["n"] = int(n)
    return {"armed": _FAIL_BUDGET["n"]}


@router.get("/_state")
def state() -> dict:
    return {
        "documents": len(_STORE),
        "accounts": {k: len(v) for k, v in sorted(_ACCOUNTS.items())},
        "pending_forced_failures": _FAIL_BUDGET["n"],
    }


@router.post("/_reset")
def reset() -> dict:
    _STORE.clear()
    _ACCOUNTS.clear()
    _FAIL_BUDGET["n"] = 0
    return {"ok": True}


@router.post("/api/v1/documents", status_code=201)
async def create_document(
    file: Annotated[UploadFile, File()],
    account_id: Annotated[str, Form()],
    document_type: Annotated[str, Form()],
    workflow: Annotated[str, Form()] = "",
    source: Annotated[str, Form()] = "",
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")

    if _FAIL_BUDGET["n"] > 0:
        _FAIL_BUDGET["n"] -= 1
        raise HTTPException(status_code=503, detail="upstream temporarily unavailable")

    content = await file.read()
    key = idempotency_key or hashlib.sha256(content).hexdigest()

    if key in _STORE:
        rec = _STORE[key]
        return {"document_id": rec["document_id"], "deduplicated": True,
                "account_id": rec["account_id"]}

    doc_id = f"DOC-{uuid.uuid4().hex[:12].upper()}"
    rec = {
        "document_id": doc_id,
        "account_id": account_id,
        "document_type": document_type,
        "workflow": workflow,
        "filename": file.filename,
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "source": source,
    }
    _STORE[key] = rec
    _ACCOUNTS.setdefault(account_id, []).append(rec)
    return {"document_id": doc_id, "deduplicated": False, "account_id": account_id}
