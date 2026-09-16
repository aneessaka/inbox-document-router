# Delivery playbook

How to take this from "signed contract" to "running in the client's production
inbox" in five working days, repeatedly, without rebuilding anything.

The rule that makes it work: **you configure, you do not code.** If a client
need pushes you toward editing `app/`, stop and ask whether it can be a config
field instead. Every time it can, the next client gets it free.

---

## Before you quote

Send this questionnaire. It is also the scoping call agenda, and the answers
map one-to-one onto `rules.yaml` — so a filled-in copy is most of the build.

### 1. The inbox
- Which mailbox, and which provider? (Gmail / Google Workspace / Microsoft 365 / IMAP)
- Which senders should be processed? Full addresses, or whole domains?
- Roughly how many emails a day, and how many attachments each?
- Who owns the mailbox, and who can grant access?

### 2. The documents
- What document types arrive? Name each one the way the team names it.
- For each: which file formats, and roughly what does one look like?
- Which attachments should be ignored entirely? (signatures, logos, auto-notices)
- Does the same report ever arrive twice in different formats?
- Do ZIP files arrive? Nested? Password protected?

### 3. The identifier — the most important section
- What value decides which account a document belongs to?
- Where does it appear? Filename, subject, email body, inside the PDF, a CSV
  column? **Which of those is the most trustworthy?**
- What does it look like? Prefix, digit count, zero padding, variants?
- Where does the mapping live today — a spreadsheet, a database, someone's head?
- What should happen when it is missing or ambiguous? (Expect: hold for review.)

### 4. The destination
- Where should a filed document end up? An API, a shared drive, S3, Google Drive?
- If an API: is there documentation, a sandbox, and a token you can have on day one?
- Does it accept an idempotency key? If not, does it expose a "search by
  reference" endpoint you can check before uploading?
- What folder structure do they want if it is a drive?

### 5. Operations
- Who works the review queue, and what do they use today — Gmail labels, Slack, both?
- What is the current manual time cost? **Get a number.** It is your pricing anchor.
- Is there a compliance or retention requirement on the documents?

### 6. Rollout
- Can they give you 20-50 historical emails as a test corpus? (If not, budget an
  extra day to collect samples from the live inbox in shadow mode.)
- Who signs off that shadow-mode results look right?
- Which two accounts are the pilot cohort?

**Red flags that should change your quote:** no historical examples available;
no API docs and no drive access; the identifier genuinely does not exist on some
documents; more than ~8 document types; the mapping table does not exist yet and
nobody owns it.

---

## The five-day build

### Day 1 — Corpus and rules skeleton
Load their historical emails into `corpus/<client>/`. Write the expectations
file *from their documented rules*, before writing any config — you want the
target defined by them, not by what your rules happen to do.

Create `config/verticals/<client>/rules.yaml` from the nearest existing
vertical. Fill in intake, ignore list and document types. Run the regression;
expect most of it to fail. That is the point — the failures are your task list.

### Day 2 — Classification and identifier extraction
Work the regression until document types are right. Then identifier strategies,
one location at a time, assigning confidence by how trustworthy the location is:

| Where the identifier was found | Sensible confidence |
|---|---|
| A dedicated CSV/structured field | 0.95 – 0.98 |
| A labelled line inside the document ("Vendor No: …") | 0.90 – 0.95 |
| A structured token in the filename | 0.85 – 0.90 |
| A structured token in the subject | 0.80 – 0.88 |
| Free text in the email body | 0.50 – 0.60 (always below the floor) |

Keep `guardrails.min_identifier_confidence` at 0.75 unless they ask otherwise,
and explain the trade in their terms: lower it and more files file themselves,
but the chance of a document reaching the wrong account goes up.

### Day 3 — Destination and the routing table
Wire the real destination. If it is their API and it has no idempotency support,
say so early and agree on the fallback (a reference check before upload, or a
receipts table on your side only — with the risk stated in writing).

Import their mapping table into `routing_map.csv`. Get the owner of that table
named in the handover document; an unowned mapping table is the thing that
quietly rots.

Green regression by end of day. If it is not green, the corpus or the rules are
wrong — do not move on.

### Day 4 — Workflow layer and operations
Import the n8n workflow (or build the six Make modules), point it at the
service, connect Gmail and Slack. Create the labels. Run real mail in **shadow**
mode and watch the dashboard with the person who does the job today. Their
"that one should have gone to X" is the most valuable input in the whole
project — every correction becomes a corpus case.

**Before you hand over:** set `INGESTION_API_KEY`, confirm
`GET /health?check_destination=true` reports `destination_ok`, and leave
`rollout.mode` on `shadow`.

### Day 5 — Handover
Deploy. Write the client-specific runbook section (start from `docs/runbook.md`).
Walk the ops owner through: working the queue, adding a mapping row, adding a
document type, and the four rollout modes. Leave them in `shadow`.

---

## Rollout after handover

This is not part of the five days, and it is where a retainer starts.

| Week | Mode | What you are checking |
|---|---|---|
| 1 | `shadow` | Every decision the system would have made, reviewed by a human |
| 2 | `pilot` | Two accounts filing for real; queue volume settling |
| 3 | `pilot` widened | New formats appearing; rules added and regression rerun |
| 4+ | `live` | Straight-through rate trending up, queue trending down |

Do not let a client jump straight to `live` because shadow looked good after two
days. The formats you have not seen yet are the entire risk.

---

## Pricing

Price the manual cost, not your hours. If a person spends two hours a day on
this, that is roughly 500 hours a year — the number that makes a four-figure
fixed price obviously worth it.

| | |
|---|---|
| **Fixed-price build** | Scope it at 5-7 days. Quote a single number, not an hourly rate — you are faster than the estimate because 80% is already built, and hourly punishes you for that. |
| **Extra document types** | Beyond ~6, price per additional type. |
| **Extra destination** | A second place documents must land is a real add-on. |
| **Retainer** | Monthly: hosting, monitoring, rule updates as formats change, queue triage. Formats *will* change — this is real work, not a maintenance tax. |
| **Second workflow** | The client in the original brief had "a sizable backlog". The second automation is where your margin is, because the pattern is already deployed. |

Quote the retainer in the same conversation as the build, not later. It is
normal when it is part of the original offer and awkward when it arrives as a
surprise two months in.

---

## What to hand over

- The repo, with their vertical config and corpus
- `docs/runbook.md` with a client-specific section on top
- The n8n workflow export or Make blueprint
- A one-page architecture note (adapt `docs/architecture.md`)
- The regression command, and the instruction to run it before any rule change
- A named owner for the routing table

## What to keep

The engine, the destination adapters, the test harness and this playbook. What
you hand over is their configuration and their corpus. Say that plainly in the
contract: the client owns their configuration, data and workflow; you license
them the engine to use. Nobody has ever objected, and it is the difference
between selling the same work once and selling it repeatedly.

---

## Adding a vertical to this repo

When a client's domain is genuinely new, add it as a vertical so the next
similar client starts from it:

```
config/verticals/<name>/rules.yaml
config/verticals/<name>/routing_map.csv
corpus/<name>/generate.py          # or their real corpus
tests/prove_reliability.py         # add a FIXTURES entry
```

Then `python run_demo.py --vertical <name>`. No application code changes. If you
find yourself needing one, that is a signal the engine is missing a config field
— add the field, not a special case.

`tests/test_findings.py` runs against every vertical and locks down each defect
ever found in this codebase. Add to it whenever a client deployment surfaces a
new one: a bug found once and fixed without a test is a bug that comes back.
