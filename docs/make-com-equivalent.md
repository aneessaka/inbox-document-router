# The same transport layer in Make.com

The brief says "n8n, Make, or similar tooling". Because all the business logic
sits behind one HTTP call, the choice of workflow tool is genuinely an
implementation detail — the Make version is six modules and carries no rules
either. Included so the client can pick whichever platform their team already
operates.

## Scenario: `Inbox Document Router — Gmail intake`

| # | Module | Configuration | Notes |
|---|---|---|---|
| 1 | **Gmail → Watch emails** | Folder: `INBOX`. Criteria: `Only unread`. Filter query: `from:(ap-remittance@northline-dp.com OR noreply-ap@northline-dp.com OR deductions@northline-dp.com) has:attachment`. Max results: `5`. | Set **Download attachments = Yes**. No `-label:` exclusions in the query: Gmail search silently returns nothing when a `-label:` names a label that does not exist yet, and replays are already answered `duplicate` by the service. The sender list here is only a bandwidth pre-filter; `rules.yaml` remains authoritative and the service re-checks it. |
| 2 | **Tools → Set multiple variables** | `message_id` = `{{1.Message ID}}`, `subject` = `{{1.Subject}}`, `from` = `{{1.Sender.Address}}`, `body_text` = `{{1.Text content}}`, `received_at` = `{{formatDate(1.Date; "YYYY-MM-DDTHH:mm:ss[Z]"; "UTC")}}` | Keeps the payload builder readable instead of inlining fifteen references. |
| 3 | **Tools → Iterator** over `{{1.Attachments[]}}` | — | Make exposes attachments as a collection; the iterator gives one item per file. |
| 4 | **Tools → Array aggregator** (source module: 3) | Target structure type: **Custom**. Fields: `filename` = `{{3.fileName}}`, `mime_type` = `{{3.contentType}}`, `content_base64` = `{{toBase64(3.data)}}` | This is the whole attachment-handling job on the Make side. ZIPs are *not* opened here — the service does that, so nesting depth and zip-bomb limits stay in one place. |
| 5 | **HTTP → Make a request** | `POST {{INGESTION_BASE_URL}}/ingest/email`, Body type **Raw / JSON**, body: see below. Headers: `x-api-key: {{INGESTION_API_KEY}}`. **Parse response = Yes.** Timeout `120`. | Enable **Advanced settings → Evaluate all states as errors = No** so a 4xx reaches the router instead of stopping the scenario. |
| 6 | **Router** on `{{5.data.status}}` | Route A `processed`/`duplicate` → Gmail **Add label** — Gmail wants label *ids* (`Label_123…`), the service returns the *names* from `rules.yaml`; map name → id in a Set variable module first (ids from Gmail → *List labels*), exactly as the n8n workflow's *Resolve Gmail label ids* node does → Gmail **Mark as read**. Route B `partial`/`held`/`failed`/`rejected` → Slack **Create a message** (channel `{{5.data.actions.slack.channel}}`, text `{{5.data.actions.slack.text}}`) → Gmail **Add label**. | Which label, and whether Slack fires at all, is decided by the service. The router only reads the answer. |

### Module 5 body

```json
{
  "message_id": "{{2.message_id}}",
  "thread_id": "{{1.Thread ID}}",
  "from": "{{2.from}}",
  "subject": "{{2.subject}}",
  "body_text": "{{2.body_text}}",
  "received_at": "{{2.received_at}}",
  "attachments": {{4.array}}
}
```

Note `{{4.array}}` is intentionally *not* wrapped in quotes — it is injected as
a JSON array, not a string.

### Error handling

Attach an error handler to module 5:

- **Break** with `Number of attempts = 3`, `Interval = 5 minutes`.
- On final failure, a Slack module posting that the service is unreachable —
  and **nothing else**. Do not label or mark the email read on this path. An
  email the service never saw must stay unread so the next run picks it up.

Retrying module 5 is safe: the service keys on the Gmail message id, so the
second call returns the first call's result rather than reprocessing anything.

## Make-specific things worth knowing

- Turn **Parse response** ON here (opposite of the usual advice for feeding raw
  bodies to an LLM) — the router needs `status` as a real field.
- Make's `toBase64()` on binary attachment data is the equivalent of n8n
  handing you `b.data` already base64-encoded.
- Operations cost is roughly `2 + attachments + 3` per email. With a high daily
  volume from one partner, the iterator/aggregator pair is the only part that
  scales with attachment count — which is why nothing else per-file happens on
  the Make side.
- Scenario scheduling: every 1–5 minutes with `Max results = 5` is usually the
  right trade. A large backlog drains over several runs instead of one very
  long execution that risks the scenario timeout.
