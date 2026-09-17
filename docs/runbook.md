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

---

## n8n on Docker (local)

The one section here that is for whoever wires up the end-to-end test, not
for the inbox owner. It puts a real Gmail message through n8n (Docker Desktop)
into the service running on this machine. Two scripts do the machine part.

**Up.** From the repo root, in PowerShell:

```powershell
.\tools\local-up.ps1
```

On the first run it creates `.env.local` with a fresh 40-character
`INGESTION_API_KEY` and an empty `TEST_SENDER`. Put the address you will send
test mail *from* on that line and run it again. Every run, in order, with a
PASS/FAIL line each:

1. **Preflight** — Docker running, port 8099 free (names the holder if not),
   `.venv` importable, `.env.local` present and gitignored.
2. **Placeholders** — writes `TEST_SENDER` in place of `{{TEST_SENDER}}` in
   `config/verticals/remittance/rules.yaml` and
   `n8n/inbox-document-router.local.json`; fails if any other `{{…}}` token
   is left. (`GMAIL_CRED_ID` is not a token — you pick the credential in n8n.)
3. **Container** — `docker rm -f n8n`, then `docker run` on the `n8n_data`
   volume (so the Gmail credential and imported workflows survive), with
   `INGESTION_BASE_URL=http://host.docker.internal:8099`, the key via
   `--env-file .env.local`, `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` (lets
   `{{ $env.… }}` resolve in the HTTP node), `N8N_DEFAULT_BINARY_DATA_MODE=default`
   (attachments stay in memory as real base64), timezone `Asia/Karachi`.
4. **Key check** — `docker exec n8n printenv` compared to `.env.local`:
   `MATCH` or `MISMATCH`. The key itself is never printed.
5. **Service** — `python run_demo.py --serve-only --bind 0.0.0.0` in the
   background with the key in *its* environment only, PID in
   `data/local-service.pid`, output in `data/local-up.log`, uvicorn in
   `data/service.log`. Waits for `/health`; on timeout prints the last 30 log
   lines and stops.
6. **The test that matters** — `docker exec n8n wget http://host.docker.internal:8099/health`.
   From inside the container `localhost` is the container itself, so this is
   the only proof that n8n can reach the host. If it fails, see *Firewall* below.
7. **Attachments** — runs `tools/export_corpus_attachments.py` and names the
   one folder to use for the first test email (a message with two or more
   attachments), with its subject line and file names.
8. **Probe** — `tools/n8n_payload_probe.py` posts that email in the exact
   shape the n8n Code node builds, with the key as `x-api-key`, and prints the
   status and `actions.gmail.add_labels`. `HTTP 200 · status=processed ·
   ['Remittance/Processed']` is what n8n will route on.
9. Prints the manual checklist below with the exact strings to paste.

**Down.** Stops the service by its recorded PID, removes the pid file, removes
the container. Safe to run twice; the `n8n_data` volume is never touched.

```powershell
.\tools\local-down.ps1
```

The key lives only in `.env.local` (gitignored), the container's environment
and the service's own process. Neither script sets it in your shell, so
`python run_demo.py --exit-after-tests` afterwards runs unauthenticated as it
should — the suites do not send a key and would get 401s if one leaked.

**Why `--bind` needs a key.** `--bind` defaults to `127.0.0.1`. Anything else
without `INGESTION_API_KEY` set is refused at startup: an open port with no
key would let anything on the network release documents into any account.

**Firewall.** When step 6 fails but `http://127.0.0.1:8099/health` answers,
Windows Firewall is blocking inbound connections to `python.exe` on the
Docker/WSL virtual adapter. Allow it on Private networks only — PowerShell as
Administrator:

```powershell
New-NetFirewallRule -DisplayName 'Inbox Document Router :8099' -Direction Inbound `
  -Protocol TCP -LocalPort 8099 -Profile Private -Action Allow
```

or *Windows Security → Firewall & network protection → Allow an app through
firewall → Allow another app → `.venv\Scripts\python.exe`*, ticking Private
only. If it is still refused, `Get-NetConnectionProfile` may show the
`vEthernet (WSL)` adapter on the Public profile; move it with
`Set-NetConnectionProfile -InterfaceAlias 'vEthernet (WSL)' -NetworkCategory Private`.
On Linux hosts `host.docker.internal` does not resolve by itself — add
`--add-host=host.docker.internal:host-gateway` to the `docker run` in
`tools/local-up.ps1`.

### Manual steps (once per mailbox)

1. **Create the four Gmail labels** in the watched mailbox, spelled exactly as
   `notifications.gmail_labels` in `rules.yaml`: `Remittance/Processed`,
   `Remittance/Partial`, `Remittance/Needs-Review`, `Remittance/Failed`
   (*Settings → Labels → Create new label*, nest under `Remittance`).
2. **Import** `n8n/inbox-document-router.local.json` at http://localhost:5678
   (*Workflows → ⋯ → Import from File*) — not the client-facing
   `inbox-document-router.json`. Pick the mailbox's Gmail OAuth2 credential on
   the trigger and on all three Gmail nodes. Both Slack nodes stay disabled:
   the review path goes straight to *Label for review*, and the error path
   ends, leaving the message unread and unlabelled for the next poll. Leave
   the trigger's **Simplify off** — that is the only mode that downloads
   attachments (see *Two Gmail facts* below).
3. **Label ids.** Add a temporary Gmail node — Resource *Label*, Operation
   *Get Many*, *Return All* on — and *Execute step*. Copy the four ids into
   `LABEL_IDS` at the top of the **Resolve Gmail label ids** Code node, then
   delete the temporary node. A name missing from the map is passed through
   unchanged and listed in `actions.gmail.label_lookup_missing` on the
   execution, so a gap is visible rather than silently wrong.
4. **Send the test email** from `TEST_SENDER` to the watched mailbox with the
   files from step 7 attached. In n8n press *Execute workflow* (manual) before
   activating, and open the output of **Build ingest payload**: `from` must be
   a plain address string and `attachments[].content_base64` real base64 (a
   PDF starts `JVBERi0`), not empty and not a `filesystem-v2:…` reference. The
   HTTP node's output is the same JSON the probe printed, and the thread gets
   the label the service chose. Then activate.

The local copy's trigger has *Read Status: both* and no label exclusions, so a
message sent *from* the watched mailbox itself is still picked up. Replays
are harmless either way: the service keys on the Gmail message id and answers
`status=duplicate` without reprocessing.

### Two Gmail facts that each cost hours (2026-09-17)

**`addLabels` takes label *ids*, not names.** The service returns the names
from `rules.yaml` (`Remittance/Processed`) because that is what a person can
read and change; Gmail wants `Label_1234567890123456789`. Feeding a name to
the Gmail node fails with an error about an invalid label — or, in the worst
case, applies nothing. The **Resolve Gmail label ids** node is the one place
the two meet, which is why it exists in both workflow files and why its
`LABEL_IDS` map is a per-deployment fill-in (step 3). If you ever see
`label_lookup_missing` on an execution, that map is incomplete.

**A `-label:` clause naming a label that does not exist returns nothing.**
Gmail search does not error on an unknown label; the query silently matches
zero messages, which is indistinguishable from "no new mail". The original
trigger query carried `-label:Remittance/Processed -label:Remittance/Needs-Review`
as an optimisation, and on a fresh mailbox — before step 1 — it hid every
message. Both shipped workflows now poll with `from:(…) has:attachment` only.
Nothing is lost: an email seen twice is answered `status=duplicate` by the
service's message-id idempotency, so the exclusion was only ever saving a
round trip, and it failed closed in the worst possible way.

**Bonus, from the same afternoon:** with *Simplify* off the Gmail Trigger
parses the raw message itself — `from` arrives as
`{value:[{address,name}], text, html}`, `subject`/`text`/`date` are top-level,
and attachments come as `attachment_0…` binaries. With *Simplify* on you get
flattened `From`/`To`/`Subject` header strings, `snippet`, `internalDate`, and
**no attachments at all**. The *Build ingest payload* node accepts both (and
the raw Gmail API shape with `payload.headers`) and refuses to guess a sender;
the service refuses a non-string `from` with a 422 that says so, instead of
the 500 it used to produce. `python tools/n8n_payload_probe.py --shape
gmail-parsed` runs the real node code over the real trigger shape end to end.
