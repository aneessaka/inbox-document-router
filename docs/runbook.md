# Operator runbook

Written for the person who owns the inbox, not for an engineer. Everything
below is a config edit or a click — none of it needs a deployment.

---

## Daily: work the review queue

Open the dashboard → **Review queue** (it is the tab you land on). The left
side lists everything waiting for a person, one filter chip per reason; the
right side is the item you have selected: why it stopped, what the engine
suggests, the release form, and the file's journey — seven steps, green as far
as it got, amber where it stopped.

You can clear the queue without touching the mouse: `j` / `k` move, `Enter`
puts you in the identifier field, `Ctrl+Enter` releases, `d` dismisses, `/`
searches, `?` lists every shortcut. After each action the next item is
selected for you.

- **Release** — type or pick the identifier; the account it maps to appears
  under the field as you type. If it is not in the routing table yet, the
  link under the field adds it without leaving the page. Pick the document
  type if the file was unclassified, add a note if you like, and release. The
  file goes out through the same idempotent path as an automatic upload — if
  it turns out it was already filed, you get "already filed as DOC-…" instead
  of a second copy. Release is disabled, with the reason shown, while the
  deployment is in shadow mode or when the file has no stored bytes.
- **Dismiss** — the file genuinely needs no upload. Recorded with a note; the
  audit trail keeps it. Tick several rows and **Dismiss N selected** for a
  burst of one noise kind — there is deliberately no bulk release.

When the last open exception on an email is resolved, that email flips from
`held`/`partial` to `processed` on its own. Any email can be opened from
**Activity** to see every file's journey and the audit trail; a held file
there has an "Open in Review queue" button.

### What each reason means, and the usual fix

| Reason | What happened | Usual fix |
|---|---|---|
| `unknown_identifier` | The identifier is real but not in the routing table | Add the row (below), then release |
| `conflicting_identifier` | The filename and the file contents name different vendors | Check the document, release to the right one, and tell the partner |
| `low_confidence_identifier` | The number appeared only in free-text email prose | Confirm and release |
| `missing_identifier` | No identifier anywhere | Assign manually; if it is a new format, ask for a rule (below) |
| `unknown_doc_type` | Nothing matched a known document profile | If it is a real document type, ask for a profile; if it is noise, dismiss |
| `corrupt_attachment` | The file will not open | Ask the partner to resend |
| `inactive_account` | Vendor maps to an offboarded account | Check with account management |
| `redundancy_value_mismatch` | Two "identical" copies disagree on totals | Compare, release the authoritative one |
| `upload_failed` | The application API refused or was down | Retry from the queue once it is healthy |
| `unknown_sender` | Mail from outside the allowed senders | Add the address if legitimate |

---

## Add a customer

Two ways, same result:

- From the queue: type the new identifier in the release form, click **Add …
  to the routing map**, give the account id and name, release.
- From the **Routing** tab: the add form at the top. The table shows each
  row's status, whether it is in the pilot, and how many documents have
  routed to it — a row with zero after a month is a typo or a partner who
  stopped sending. **Deactivate** holds every future document for that account
  (with a confirmation); the bin removes the row for good.

The file of record is `config/verticals/<vertical>/routing_map.csv`:

```csv
identifier,account_id,account_name,status,notes
VN-11380,ACCT-1562,Ironwood Provisions,active,Added 2026-09-14
```

**Reload from CSV** on the Routing tab (or `POST /admin/reload-routing-map`)
re-reads it and reconciles: rows in the file are added or updated, rows in the
table but not in the file are marked inactive — never deleted, because filed
documents refer to them — and the page tells you exactly what changed. Note
that rows added from the dashboard are not in the file until you put them
there. Anything sitting in the queue for a newly added identifier can be
released immediately afterwards.

## Rollout stages

`rollout.mode` in `config/verticals/<vertical>/rules.yaml`, then
`POST /admin/reload-rules`. A deployment can also set `ROLLOUT_MODE` in the
environment, which wins over the file — useful for keeping one config and
staging it per environment.

| Mode | Behaviour |
|---|---|
| `corpus` | Historical test examples only |
| `shadow` | Live email, full pipeline, **no uploads** — the dashboard shows what would have happened |
| `pilot` | Uploads only for accounts listed in `rollout.pilot_accounts` |
| `live` | Uploads for every mapped customer |

The recommended path is exactly the one in the brief: corpus → shadow for a
week → pilot with two accounts → live. Because the decision path is identical
in every mode, a shadow week is genuine evidence, not a rehearsal.

---

## Change a business rule

All of these are edits to `config/verticals/<vertical>/rules.yaml` followed by
`POST /admin/reload-rules`. **Run `python run_demo.py` first** — it replays the
whole historical corpus and fails if your change reroutes a document that used
to be handled correctly.

Every key and value in that file is checked when it loads. A typo in a key name,
a confidence written as `98` instead of `0.98`, or a value this build does not
implement will refuse to load and tell you exactly what is wrong — rather than
being quietly ignored, which is the failure that costs you a week.

**A new sender** → `intake.allowed_senders`.

**A new file to ignore** → `ignore.filename_patterns`.

**A new document type** → add a block under `doc_types`:

```yaml
  freight_claim:
    label: "Freight Claim"
    target_workflow: "deductions.freight"
    extensions: [".pdf", ".txt"]
    signals:
      filename:
        - { pattern: '(?i)\bfrt[_\-]', weight: 40 }
      content:
        - { pattern: '(?i)freight\s+claim', weight: 50 }
    min_score: 60
```

Scores add up; a file needs `min_score` to be classified at all. Keeping the
threshold at 60 means one strong signal plus one supporting signal, which is
what stops a passing mention of the word "invoice" from classifying anything.

**A new place the identifier hides** → add a strategy under
`identifier.strategies`, with a confidence that reflects how trustworthy that
location is. Below `guardrails.min_identifier_confidence` (0.75) means it can
suggest a customer but never choose one by itself.

**Stricter or looser holding** → `guardrails.min_identifier_confidence`. Raise
it to send more to review; lower it only with corpus evidence.

---

## When something is wrong

**"A document went to the wrong customer."** Open the email in the dashboard.
Every file shows the identifier, which strategy found it, the confidence,
and every competing candidate. That tells you in one screen whether the rule
was wrong or the source document was. Fix the rule, re-run the corpus, reload.

**"An email is stuck unread and unlabelled."** The service was unreachable when
the workflow tried. That is intentional — the email stays in the queue and the
next poll picks it up. Check the Slack "service unreachable" alert.

**"The same document was uploaded twice."** It should not be possible: the
content hash, the email id and the API idempotency key each block it
independently. If it happens, check whether the two copies differ by even one
byte (a re-rendered PDF from the partner has a different hash and is, by
design, a different document).

**"The queue suddenly filled up."** Usually the partner changed a format. Sort
the queue by reason — a burst of one reason type names the change, and the
fix is a rule edit plus a corpus re-run, not a code change.
