# Architecture

## The shape of the thing

```
        ┌──────────────────────────────────────────────────────────────┐
        │  n8n  (transport only — 10 nodes, zero business rules)        │
        │                                                              │
        │  Gmail Trigger ─► Build payload ─► HTTP POST ─► Route ─┬─► Gmail label
        │   (allowed          (binary →       /ingest/email      │    + mark read
        │    senders,          base64)         ▲   │             └─► Slack alert
        │    has:attachment)                   │   │                  + review label
        └──────────────────────────────────────┼───┼──────────────────┘
                                               │   │
                          ┌────────────────────┘   └────────────────┐
                          │                                          ▼
        ┌─────────────────┴──────────────────────────────────────────────────────┐
        │  Ingestion service  (FastAPI + PostgreSQL)                             │
        │                                                                         │
        │  1  intake gate       allowed senders; unknown → rejected + logged      │
        │  2  idempotency       Gmail message id seen before? → stop here         │
        │  3  expand            ZIP → members, recursive, depth/size capped       │
        │  4  ignore filter     signature images, Outlook artefacts, stubs        │
        │  5  read              PDF text, CSV rows, TXT; unreadable → corrupt     │
        │  6  classify          PER FILE, weighted signals, evidence retained     │
        │  7  identify          identifier from filename/subject/body/content  │
        │                       /CSV column — every hit kept, conflicts surfaced  │
        │  8  map               routing table lookup. Never on company name.      │
        │  9  de-duplicate      redundant copies of one run; content-hash receipts│
        │ 10  upload            customer API, Idempotency-Key, bounded retries    │
        │ 11  record            audit row for every stage of every file           │
        │ 12  surface           exceptions queue + Gmail/Slack actions returned   │
        └──────────────────────────────┬──────────────────────────────────────────┘
                                       │
                ┌──────────────────────┴──────────────────────┐
                ▼                                              ▼
        Customer application API                    Operations dashboard
        (authenticated, idempotent)                 (trace, queue, routing table)
```

## Why the work is split this way

The brief asks for business rules that stay maintainable "rather than burying
everything in workflow nodes". That single line drives the whole design.

A workflow node graph is a bad place to keep rules, because a rule expressed as
nodes cannot be diffed, cannot be unit tested, and cannot be reviewed by the
person who actually owns the rule. So the node graph here does exactly three
things: watch an inbox, make one HTTP call, and carry out the two or three
Gmail/Slack actions the service hands back. Adding a fifth document type, a new
place a identifier can hide, or a new sender never touches it.

Everything that encodes a business decision lives in `config/verticals/<vertical>/rules.yaml`, and
every one of those decisions is replayable against the historical corpus before
it goes anywhere near a live inbox.

## Guardrail model

The philosophy in the brief — "we would rather have an ambiguous document held
for review than incorrectly upload a financial document into the wrong
customer's account" — is implemented as a set of explicit holds rather than as
general caution. A file is uploaded only when every one of these is true:

| Check | Held when it fails |
|---|---|
| File is readable | `corrupt_attachment` |
| Size within bounds | `oversized_attachment` |
| Classification scores above `min_score` | `unknown_doc_type` |
| All identifier hits agree | `conflicting_identifier` |
| At least one identifier hit | `missing_identifier` |
| Best hit ≥ `min_identifier_confidence` | `low_confidence_identifier` |
| Vendor number exists in the routing table | `unknown_identifier` |
| Mapped account is active | `inactive_account` |
| Redundant copies agree on totals | `redundancy_value_mismatch` |
| Upload succeeds within retry budget | `upload_failed` |

Confidence is not a model score. It is a property of *where* the identifier was
found, declared per strategy in the config: a `VendorID` column in a CSV is
0.98, a structured `VN-#####` token in a filename is 0.88, a free-text mention
in an email body is 0.55 and therefore always below the 0.75 floor. This is
deliberate — prose in an email is the one place a human typo lands, so it can
suggest a customer but never choose one.

## Duplicate safety

Three independent layers, because "retries, repeated emails, and previously
uploaded documents should never result in accidental duplicate records" has
three different failure modes behind it:

1. **Email replay** — `message_id` is unique in `email_events`. A redelivered
   webhook, a re-run workflow or a double poll short-circuits before any work.
2. **Content replay** — an `upload_receipts` row keyed on
   `sha256(bytes) + customer_account_id + doc_type`. The partner resending the
   same file in a new email is caught here, even though the message id differs.
3. **API-level** — the same key is sent as `Idempotency-Key` on the upload. Even
   if the service crashed between uploading and writing its receipt, the API
   returns the original document id rather than creating a second record.

Layer 2 is scoped to the customer and document type on purpose: the identical
bytes legitimately filed under two different document workflows is a real case,
and scoping the key keeps that possible while still blocking true duplicates.

## Where an LLM is and is not used

The known Northline formats are handled by deterministic rules: they are
repeatable, free, auditable, and they do not change their mind between runs on
the same file. `classify.llm_fallback()` is the hook for files that score below
`min_score` — genuinely novel layouts. Its answer is written onto the exception
as a suggestion for the reviewer and is never sufficient on its own to upload a
document. It is off by default so the corpus regression stays deterministic.

This is the right split for financial documents: the model helps a person
triage an unknown, it does not get a vote on where money paperwork is filed.

## Rollout, as a config switch

`rollout.mode` implements the four stages from the brief without a code change:

- `corpus` — historical examples only
- `shadow` — live email, full pipeline, upload call skipped and logged as
  `shadow_ok`. The dashboard shows exactly what *would* have happened.
- `pilot` — uploads only for accounts in `rollout.pilot_accounts`; everything
  else is recorded as `skipped_not_in_pilot`
- `live` — uploads for every mapped customer

Because the decision path is identical in all four, a shadow run is real
evidence about the live run and not a separate code path that might behave
differently.

## Production notes

- **Database**: swap `DATABASE_URL` to PostgreSQL. The models are plain
  SQLAlchemy 2.0; SQLite is only the zero-setup default for the demo.
- **Scale**: the brief describes a high volume from one partner. The current
  design handles one email per request synchronously, which is correct up to a
  few thousand a day. Past that the intake endpoint should enqueue and a worker
  should drain — the pipeline function is already side-effect-isolated and takes
  its session as an argument, so that is a wrapper change, not a rewrite.
- **Secrets**: `APP_API_TOKEN`, `INGESTION_API_KEY` and the Gmail/Slack
  credentials come from the environment and the n8n credential store. Nothing
  is in the workflow JSON.
- **Retention**: quarantined bytes under `data/quarantine/` back the "release"
  action in the review queue. Set a retention job on it in line with whatever
  the client's financial document retention policy already says.
