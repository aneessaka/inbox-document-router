# Inbox Document Router — the offer

*Prospect-facing. Adapt the vocabulary to their industry; the structure holds.*

---

## The problem this solves

Someone on your team opens an inbox every morning. They download attachments,
unzip the ones that need unzipping, work out which customer or account each file
belongs to, decide what kind of document it is, and upload it into the right
place in your system. It takes them one to three hours a day, it is the least
interesting work they do, and the cost of a mistake is a financial document
sitting in the wrong account.

## What you get

An automation that does the routine cases with nobody watching, and hands you
the ambiguous ones with a reason attached.

- **Watches the inbox** for a defined set of senders
- **Opens everything**, including ZIPs inside ZIPs
- **Classifies each file individually** — one email routinely carries three
  different document types, so classifying the email is not good enough
- **Finds the account identifier** wherever it hides: filename, subject, email
  body, inside a PDF, a column in a CSV
- **Routes on your mapping table only** — never on company-name matching, which
  is how documents end up in the wrong account
- **Files each document** into your API, your shared drive, S3, Google Drive, or
  any endpoint you can receive a webhook on
- **Cannot create duplicates** — three independent guards, demonstrable
- **Records everything** so any email can be traced end to end afterwards
- **Queues the exceptions** with a plain-English reason and a one-click fix
- **Labels Gmail and posts to Slack** so your team sees at a glance what needs them

## The philosophy

Better to hold an ambiguous document for review than to file it into the wrong
account. But the ordinary, well-understood cases should need nobody at all.

Every rule that decides what a file is and where it goes lives in one commented
configuration file — not buried in workflow nodes. Your team can read it, change
it, and replay the change against your historical documents before it goes live.

## How it goes live

1. **Historical** — your real past emails, replayed until every one produces the
   outcome your rules say it should
2. **Shadow** — live inbox, full pipeline, nothing uploaded. You see exactly what
   *would* have happened
3. **Pilot** — two accounts filing for real
4. **Live** — everything, once accuracy is demonstrated

Same decision path in all four, so shadow results are evidence, not a rehearsal.

## What it looks like running

*(attach `docs/screens/remittance-queue-light.png`, `journey-held-light.png`,
`activity-light.png`, `rules-tester-light.png` — dark versions of each are in
the same folder for a slide deck)*

- **Review queue** — the work surface for whoever owns the inbox. Every held
  document with a plain-English reason and the engine's suggested fix, a
  filter per reason, and a form that resolves the account as you type. The
  commonest fix — an account code that is not in your mapping table yet — is
  one click: add the row, release, next. Clearable entirely from the keyboard.
- **File journey** — one picture per file: seven steps from *received* to
  *filed*, green as far as it got, amber where it stopped and why. Confidence
  and classification score are drawn as bars against your thresholds, so
  "held because the account code only appeared in the email body" is visible
  before anyone reads a sentence. Every filed document has the same picture,
  ending in the reference your system returned.
- **Activity** — the whole inbox, newest first, with a coloured marker per
  file so a partly-held email stands out on a scan. Search by subject, sender,
  message id or attachment name; open any email to see each file's journey and
  the full audit trail.
- **Routing** — your mapping table, with how many documents each row has
  routed (a row with zero after a month is a typo or a customer who stopped
  sending), which accounts are in the pilot, and reload-from-spreadsheet that
  tells you exactly what changed.
- **Rules** — your configuration rendered as a readable document: senders,
  what gets ignored, each document type with the signals that identify it and
  their weights, where the account code may appear and how much each location
  is trusted, the guardrails, the destination, the rollout stage. And a
  **tester**: paste one of your filenames and some text and watch the engine
  reason about it — the same code path the inbox goes through, nothing
  written. Change a rule, test it, in seconds instead of a re-run.

Light and dark, works on a phone, runs behind your VPN with no outside
dependencies.

## Proven, not asserted

Delivered with a regression suite over your own historical documents. On the
reference corpus:

| | |
|---|---|
| Emails replaying to their expected outcome | 17 / 17 |
| Reliability proofs (duplicates, retries, review, shadow) | 8 / 8 |
| Hardening regressions and dashboard checks | 65 / 65 |
| Files filed with no human involvement | 74% |
| Documents filed to the wrong account | 0 |
| Duplicate records after replaying the entire corpus | 0 |

A second, completely different document set — freight paperwork routed on a
shipper code instead of financial remittances routed on a vendor number — runs
on the same engine with **zero code changes**, 12 / 12. What changes between
deployments is configuration.

## Engagement

| | |
|---|---|
| **Build** | Fixed price. Five to seven working days from your historical examples to a shadow-mode deployment. |
| **Included** | The automation, your rule configuration, the regression suite over your documents, an operator runbook written for whoever owns the inbox, and a handover walkthrough. |
| **Ongoing** | Optional monthly: hosting, monitoring, rule updates as your senders change their formats, and queue triage. Formats do change — this is the work that keeps the straight-through rate up. |
| **After** | Most clients have a backlog of similar processes. The second one is faster, because the pattern is already deployed. |

## What I need from you to start

- 20-50 historical emails covering your formats, including the awkward ones
- Whatever documented rules already exist, however informal
- Your current mapping table, and the name of whoever owns it
- API documentation and a sandbox token, or access to the drive

## What I need to know before quoting

Five questions, one call:

1. Which senders, and roughly what daily volume?
2. What document types, and which attachments should be ignored?
3. What identifier decides the account, and everywhere it can appear?
4. Where should filed documents land?
5. How much time does this take someone today?
