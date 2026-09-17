# Inbox Document Router

Watch an inbox. Open every attachment, including the ones inside ZIPs. Work out
what each individual file is and which account it belongs to. File it where it
belongs. Hand anything ambiguous to a person, with a reason.

One engine, configured per client. Two verticals ship in this repo and both are
green; the only difference between them is a YAML file, a CSV and a corpus.

```bash
pip install -r requirements.txt

python run_demo.py                        # remittance vertical  → 90/90
python run_demo.py --vertical freight     # freight vertical     → 82/82, zero code changes
```

`run_demo.py` works on Windows, macOS and Linux. `run_demo.sh` is the bash
equivalent for a Linux server or CI.

---

## Proof

| | Remittance | Freight |
|---|---|---|
| Corpus emails matching their expected outcome | **17 / 17** | **12 / 12** |
| Reliability proofs | **8 / 8** | 5 / 5 (2 N/A) |
| Hardening regressions | **41 / 41** | **41 / 41** |
| Dashboard UI, headless, both themes | **24 / 24** | **24 / 24** |
| Files filed with no human | 74.1% | 62.5% |
| Documents filed to the wrong account | **0** | **0** |
| Duplicate records after a full corpus replay | **0** | **0** |
| Application code changed between the two | — | **none** |

Routes on a *vendor number* to a *customer account* in one, a *shipper code* to
a *shipper account* in the other. Document types, senders, identifier locations,
confidence weights, destination and vocabulary are all config.

## The design rule

Everything that encodes a business decision is in
`config/verticals/<vertical>/rules.yaml`. Nothing is in the workflow nodes, and
nothing is in `app/`.

That is not tidiness. It is what makes this sellable more than once: a new
client is a config file and a corpus, not a project. It is also what clients
actually ask for — rules they can read, diff, and replay against their own
historical documents before the change goes live.

If a client need pushes you toward editing `app/`, the engine is missing a
config field. Add the field, not a special case.

## Structure

```
config/verticals/
  remittance/rules.yaml, routing_map.csv      financial remittance + deductions
  freight/rules.yaml, routing_map.csv         carrier paperwork: BOL, POD, invoices
app/
  rules.py             loads and validates config; every regex compiled at load
  extract.py           recursive ZIP expansion, PDF/CSV/TXT reading
  classify.py          per-file typing by weighted signals, evidence retained
  identify.py          identifier extraction + conflict detection
  pipeline.py          the twelve stages, in order
  destinations/        rest_api · folder · s3 · gdrive · webhook
  mock_app.py          stand-in client API (demo only — delete in production)
  main.py              /ingest · /api · /admin
  dashboard.html       operations UI — one self-contained file, no CDN, no build
corpus/<vertical>/     corpus generator + expectations
n8n/                   importable workflow — 10 nodes, no business rules
tests/run_corpus.py        the corpus regression gate
tests/prove_reliability.py duplicate safety, retries, human review, shadow mode
tests/test_findings.py     hardening regressions — one per defect ever found
app/config_schema.py       the config contract: every permitted key and value
run_demo.py            cold start → proven, any OS
requirements.txt       core deps; optional ones are commented per destination
docs/                  architecture · runbook · playbook · sales · Make equivalent
```

## Guardrails

A file is filed only when all of these hold. Any failure holds it, with the
reason recorded and a suggested action:

readable · within size bounds · classification above threshold · all identifier
hits agree · at least one identifier hit · best hit above the confidence floor ·
identifier present in the routing table · account active · redundant copies
agree on totals · delivery succeeded within the retry budget

Confidence is a property of *where* the identifier was found, declared in
config: a structured CSV column is 0.98, a token in a filename 0.88, free text
in an email body 0.55 — always below the 0.75 floor. Prose can suggest an
account; it can never pick one. Company names are never used for routing.

## Duplicate safety — three independent layers

1. **Email replay** — unique `message_id`; a redelivered webhook or re-run
   workflow short-circuits before any work
2. **Content replay** — receipt keyed on `sha256(bytes) + account + doc_type`;
   catches the same file resent under a new message id
3. **Destination** — the same key goes out as `Idempotency-Key`, or as object
   metadata / a sidecar for file destinations, so even a crash mid-delivery
   cannot create a second record

`tests/prove_reliability.py` replays the whole corpus and asserts the
destination's document count is unchanged.

## Destinations

Set `destination.type` and the documents land somewhere else. No code change.

| Type | For |
|---|---|
| `rest_api` | The client's own API. Field names remapped in config. |
| `folder` | Local or network share. Atomic writes, path templates, traversal-guarded. |
| `s3` | S3, R2, MinIO, B2. Idempotency key stored in object metadata. |
| `gdrive` | Google shared drive. Folders auto-created; key in `appProperties`. |
| `webhook` | Anything with an inbound hook — Zapier, Make, n8n, a client endpoint. |

`GET /health?check_destination=true` verifies reachability before you go live.

## Rollout — and why it cannot be switched off by accident

`rollout.mode`: `corpus` → `shadow` → `pilot` → `live`. Identical decision path
in all four, so a shadow week is evidence rather than a rehearsal.

The stage comes from config, or from `ROLLOUT_MODE` in the environment — both
of which mean you control the process. A request may pass `?mode=`, but it can
only ever **narrow** the stage, never widen it: `?mode=live` against a
shadow-configured deployment still runs shadow. Only `pilot` and `live` are
allowed to reach the destination; anything unrecognised is held, never
delivered. Releasing a document from the review queue is refused outside a
delivering stage too — a human click is still a delivery.

This matters more than it looks. The failure mode it removes is a typo in a
workflow node quietly filing a client's real documents during the week they
believe nothing is being written.

## The config cannot lie

Every key in `rules.yaml` is read by the engine, and every value is checked when
the file loads. Unknown keys, unimplemented values, a confidence written as `98`
instead of `0.98`, a signal missing its weight, a regex with no capture group, a
`group_by` field that does not exist, `hold_on_value_mismatch` with no way to
read a total — all rejected at startup with a message naming the problem.

A key that does nothing is worse than no key: a client who sets
`on_unmapped_identifier: auto_create`, sees no change, and later discovers it was
never read has lost confidence in the whole file.

## The dashboard

One HTML file, no build step, no CDN, no external fonts — it runs behind a VPN
or fully offline. Light and dark, keyboard-first, and every word of vocabulary
comes from `rules.yaml` via `/api/meta`: the freight deployment says "shipper
code" without the file changing.

| | |
|---|---|
| **Review queue** | A two-pane workspace for clearing held items one after another without the mouse: search, per-reason filters, `j`/`k` to move, `d` to dismiss, an identifier field that resolves to the account as you type, and an inline "add to routing map" for the commonest fix. Release is disabled — with the reason — when the stage is shadow or the file has no stored bytes. Bulk is dismiss-only, on purpose. |
| **File journey** | A seven-step rail (received → filtered → read → classified → identified → routed → filed) that shows how far a file got and where it stopped. Confidence and classification score are drawn as bars against the floor and the minimum; every identifier candidate is listed with its source; the signals that fired are bars with the regex kept quiet. Works for every outcome, filed or held. |
| **Activity** | The whole inbox at a glance: status filters, a marker per file coloured by its decision, server-side search over subject, sender, message id and filename, paging. Any email opens a slide-over with a rail per document and the audit trail, and a held document jumps straight to its queue item. |
| **Routing** | The mapping table with usage counts, pilot marks, inline add, activate/deactivate with a confirmation, delete, and reload-from-CSV that reconciles and reports exactly what changed. |
| **Rules** | The loaded config as a document — senders, ignore rules, document types with their signal weights, identifier strategies on one scale with the floor marked, guardrails, destination, the rollout stages — plus a **tester**: paste a filename and some text and see what the engine would decide, through the pipeline's own per-file code path. |

Screenshots in [`docs/screens/`](docs/screens/). Auto-refreshes every 15 s
(never over unsaved input), tells you when the service is unreachable and when
it is back, and asks for the API key in-page when one is required.

## Access

Unauthenticated by default so the demo runs on localhost with no ceremony; the
service says so at startup. Set `INGESTION_API_KEY` and every `/ingest`, `/api`
and `/admin` route requires an `x-api-key` header. The dashboard asks for the
key once and keeps it in that tab's `sessionStorage`. Set it before the port is
reachable by anything but you.

## Running it

```bash
pip install -r requirements.txt
# optional, per destination: boto3 · google-api-python-client google-auth

python run_demo.py                             # remittance, live mode
python run_demo.py --mode shadow               # full pipeline, nothing delivered
python run_demo.py --vertical freight          # freight
python run_demo.py --serve-only                # dashboard only, no test run
python run_demo.py --port 8100                 # if 8099 is taken
```

Running a suite on its own, against an already-running service:

```bash
python tests/run_corpus.py --mode live      # the corpus regression gate
python tests/prove_reliability.py           # duplicates, retries, review, shadow
python tests/test_findings.py               # hardening regressions
python tests/test_ui.py                     # dashboard, headless, both themes
```

`test_ui.py` uses Playwright's Chromium when the package is installed and
otherwise drives a Chromium/Edge/Chrome already on the machine over the DevTools
protocol; with no browser at all it skips and says so rather than failing the
gate.

On Linux or CI, `./run_demo.sh` and `VERTICAL=freight ./run_demo.sh` do the same
thing. The service log is written to `data/service.log`.

Dashboard on <http://127.0.0.1:8099>. SQLite by default; set `DATABASE_URL` to
PostgreSQL for production.

## Where an LLM is used

Known formats are handled by deterministic rules — repeatable, free, auditable,
and they do not change their mind between runs. `classify.llm_fallback()` is the
hook for files that score below threshold. Its answer is attached to the review
exception as a suggestion for the person and is never sufficient on its own to
file a document. Off by default so the regression stays deterministic.

## Docs

- [`docs/delivery-playbook.md`](docs/delivery-playbook.md) — scoping
  questionnaire, the five-day build, pricing, handover
- [`docs/sales-onepager.md`](docs/sales-onepager.md) — the prospect-facing offer
- [`docs/architecture.md`](docs/architecture.md) — how it fits together and why
- [`docs/runbook.md`](docs/runbook.md) — for the person who owns the inbox
- [`docs/make-com-equivalent.md`](docs/make-com-equivalent.md) — the same
  transport layer as six Make modules
- [`docs/loom-script.md`](docs/loom-script.md) — demo walkthrough script
