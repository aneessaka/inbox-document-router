# Proposal template

For any job that is "watch an inbox, sort the attachments, put them somewhere".
Upwork, a referral, an inbound lead — the shape is the same. Swap the bracketed
parts. ~330 words: long enough to show you understood, short enough to be read.

The Loom link goes on line one. It is the only thing that separates you from
the other proposals.

---

Here is this exact workflow already running, so you can judge the work instead
of the pitch: **[LOOM LINK]** (4 min)

I've built this before. It watches an inbox, opens every attachment including
ZIPs, classifies each file individually, extracts the account identifier
wherever it hides, routes on a mapping table, and holds anything ambiguous.
On the reference corpus — 17 emails, 27 files across PDF, CSV, TXT and ZIP,
including a corrupt attachment, an unknown account code, conflicting customer
information in one file, and redundant copies of one report — 17/17 produced
the expected outcome. 74% filed with no human involvement, 7 held, 0 misfiled.

In the video I also run a completely different document set — freight paperwork
routed on a shipper code instead of financial documents routed on a vendor
number — through the same engine with zero code changes. That is what you are
buying: [YOUR DOMAIN] becomes configuration, not a project.

How it's put together, and why:

**Rules are not in the workflow.** The n8n side is
10 nodes carrying no logic — Gmail in, one HTTP call, apply the label and Slack
message it gets back. Document types, ignore rules, where the customer
identifier hides per format, redundancy rules and every threshold live in one
commented YAML file. Adding a document type is a config edit and a reload. I've
written the same transport layer as 6 Make modules too; the platform is
interchangeable here.

**Guardrails are explicit, not vibes.** Classification happens per file, not per
email. Identifier confidence is a property of *where* it was found — a CSV
column is 0.98, a filename token 0.88, free text in an email body 0.55, which is
below the floor and so can suggest a customer but never choose one. Conflicting
hits hold. Company names are never used for routing.

**Duplicates have three independent guards** — message id, content hash, and an
idempotency key at the destination. I prove it in the video by replaying the
whole corpus and showing the document count unchanged.

**Documents can land wherever you keep them** — your API, a shared drive, S3,
Google Drive, or a webhook. If you don't have a document API, that is not a
blocker.

**Rollout is a config switch**: corpus → shadow → pilot accounts → live, same
decision path in all four, so shadow is real evidence.

First block of work is turning your historical examples and documented rules
into that config and replaying them until each matches. That regression then
protects you on every rule change afterwards.

Typical build: [5-7] days from your examples to a shadow-mode deployment.
Available [X] hrs/week, [TIMEZONE] with [N] hours of [THEIR TIMEZONE] overlap.

— Anees

---

## Before you send

- [ ] **Loom link first.** Without it this is just another proposal.
- [ ] Replace `[YOUR DOMAIN]`, `[X]`, `[TIMEZONE]`, `[N]`. State your real
      overlap hours honestly — a real number is a selling point; vagueness is not.
- [ ] If they named specific pain (ZIPs, multiple doc types per email, wrong-account
      risk), mirror their words in paragraph two. Do not just paste this.
- [ ] Price the build as a fixed number, not hourly. You are faster than the
      estimate because most of it exists; hourly punishes you for that.
      See `delivery-playbook.md` for pricing.
- [ ] Mention the retainer in the same message, not two months later.
- [ ] Repo link goes in the Loom description, not the proposal body — most
      marketplaces deprioritise proposals with external links in the text.

## If they reply

**"How do you handle formats you haven't seen?"** — That is what the corpus
stage is for, and why the classifier reports evidence and a score rather than a
yes/no: a format scoring 40 when it should score 100 tells you exactly which
signal is missing. Unknowns go to the queue with an optional model suggestion
attached, and each becomes a new rule plus a new corpus case.

**"Can you work with our API?"** — The destination is a single adapter with one
method. Point it at their endpoint, keep the idempotency contract, nothing else
changes. If they have no API, name the drive/S3/webhook options — this often
turns a "we're not ready" into a start date.

**"How do we know it won't misfile something?"** — The guardrail list, then the
confidence model, then shadow mode. In that order. Do not lead with accuracy
percentages; lead with what happens when it is unsure.

**The one to raise yourself:** most clients with this problem have five more
like it. Say that the pattern — thin workflow, config-driven service, regression
corpus, exception queue — transfers to the next one, and offer to scope it.
That is how a five-day build becomes a relationship.
