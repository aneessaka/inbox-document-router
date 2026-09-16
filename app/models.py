"""
Persistence layer.

SQLite by default so the demo runs with zero infrastructure; the models are
plain SQLAlchemy 2.0 and move to PostgreSQL by changing DATABASE_URL only.
Every table here exists to answer one operational question:

  email_events    - what arrived, and what did we decide about it as a whole
  documents       - what did we decide about each individual file, and why
  routing_map      - which source identifier belongs to which account
  exceptions      - what needs a human, and has a human dealt with it
  upload_receipts - what have we already sent (this is the duplicate guard)
  audit_log       - the append-only narrative of every stage, for tracing
"""
from __future__ import annotations

import datetime as dt
import os

from sqlalchemy import (
    Boolean, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint, create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ingestion.db")
)


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Base(DeclarativeBase):
    pass


class EmailEvent(Base):
    __tablename__ = "email_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    thread_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sender: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # processed | partial | held | failed | rejected | duplicate
    status: Mapped[str] = mapped_column(String(32), default="processed", index=True)
    status_reason: Mapped[str] = mapped_column(Text, default="")
    rollout_mode: Mapped[str] = mapped_column(String(16), default="shadow")
    rules_version: Mapped[int] = mapped_column(Integer, default=0)

    attachment_count: Mapped[int] = mapped_column(Integer, default=0)
    documents: Mapped[list["Document"]] = relationship(back_populates="email", cascade="all, delete-orphan")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    email_id: Mapped[int] = mapped_column(ForeignKey("email_events.id"), index=True)
    email: Mapped[EmailEvent] = relationship(back_populates="documents")

    filename: Mapped[str] = mapped_column(String(512))
    container_path: Mapped[str] = mapped_column(String(1024), default="")   # e.g. "batch.zip/inner.zip"
    extension: Mapped[str] = mapped_column(String(16), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), index=True, default="")

    doc_type: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    doc_type_score: Mapped[float] = mapped_column(Float, default=0.0)
    doc_type_evidence: Mapped[str] = mapped_column(Text, default="")

    identifier_value: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    identifier_source: Mapped[str] = mapped_column(String(64), default="")
    identifier_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    identifier_candidates: Mapped[str] = mapped_column(Text, default="")     # JSON

    statement_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    account_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    account_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    target_workflow: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # uploaded | skipped_duplicate | skipped_redundant | skipped_ignored
    # | held | failed | shadow_ok
    decision: Mapped[str] = mapped_column(String(32), default="held", index=True)
    decision_reason: Mapped[str] = mapped_column(Text, default="")
    upload_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    stored_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)  # quarantined bytes
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RoutingMap(Base):
    __tablename__ = "routing_map"

    id: Mapped[int] = mapped_column(primary_key=True)
    identifier_value: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    account_id: Mapped[str] = mapped_column(String(64))
    account_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="active")
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Exception_(Base):
    __tablename__ = "exceptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    email_id: Mapped[int | None] = mapped_column(ForeignKey("email_events.id"), nullable=True, index=True)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"), nullable=True, index=True)

    # unknown_identifier | conflicting_identifier | low_confidence_identifier
    # | unknown_doc_type | corrupt_attachment | upload_failed
    # | inactive_account | unknown_sender | oversized_attachment
    kind: Mapped[str] = mapped_column(String(48), index=True)
    severity: Mapped[str] = mapped_column(String(16), default="review")
    detail: Mapped[str] = mapped_column(Text, default="")
    suggested_action: Mapped[str] = mapped_column(Text, default="")

    status: Mapped[str] = mapped_column(String(16), default="open", index=True)  # open | resolved | dismissed
    resolution: Mapped[str] = mapped_column(Text, default="")
    resolved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UploadReceipt(Base):
    """The duplicate guard. One row per (content, customer, doc type)."""
    __tablename__ = "upload_receipts"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_receipt_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), index=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    remote_id: Mapped[str] = mapped_column(String(128))
    account_id: Mapped[str] = mapped_column(String(64))
    doc_type: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    email_id: Mapped[int | None] = mapped_column(ForeignKey("email_events.id"), nullable=True, index=True)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"), nullable=True, index=True)
    stage: Mapped[str] = mapped_column(String(48))
    outcome: Mapped[str] = mapped_column(String(32), default="ok")
    message: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[str] = mapped_column(Text, default="")
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


engine = create_engine(DATABASE_URL, future=True, connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_db() -> None:
    os.makedirs(os.path.join(os.path.dirname(os.path.dirname(__file__)), "data"), exist_ok=True)
    Base.metadata.create_all(engine)
