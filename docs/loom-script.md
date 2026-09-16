# Demo walkthrough script

**Target length: 4:30–5:00.** One take. This is the video you attach to a
proposal, send to an inbound lead, or leave on a landing page.

**Before you record**

1. `python run_demo.py` — let all four suites finish (90/90), leave the
   service running. The dashboard is on `http://127.0.0.1:8099`.
2. A second service on the freight vertical, already up on another port:
   `python run_demo.py --vertical freight --port 8100` (82/82). Two browser
   tabs, remittance and freight, same theme. You switch at the 3:00 mark.
3. The terminal with the remittance run's reliability block scrolled into view
   for the last beat.
4. Dashboard in light mode unless the deck is dark. Auto-refresh paused (`p`)
   so nothing moves under the cursor. Notifications off. Share the full screen.

---

## 0:00 — 0:25 · Open on the result

*Dashboard, Review queue tab. The stat row is the first thing on screen.*

> "This is an inbox document router. It watches a mailbox, opens every
> attachment including the ones inside ZIPs, works out what each file is and
> which account it belongs to, files it, and hands anything ambiguous to a
> person with a reason attached.
>
> This is it after a corpus of seventeen emails — twenty-seven files across PDF,
> CSV, TXT and ZIP, including the awkward ones. Thirty-four files assessed,
> seventy-four percent filed with nobody touching them, zero in the wrong
> account, and eight waiting for a person. Those eight are the interesting part."

## 0:25 — 1:25 · The queue: clearing work without the mouse

*Stay on Review queue. Cursor on the filter chips.*

> "Every held file is here with the reason it stopped and what the engine
> suggests doing about it. One filter per reason — conflicting account codes,
> unreadable file, low confidence, unknown sender. On the right is the one
> that's selected."

*Press `j` twice, then `Enter`. The identifier field focuses.*

> "It's built to be cleared from the keyboard. j and k move, Enter puts you in
> the account field. Watch what happens as I type an account code —"

*Type a mapped identifier. The green `→ ACCT-… · name` line appears.*

> "— it resolves against the mapping table as I type. If it's a code nobody
> has seen before, the commonest case, the fix is right here: add the row,
> release, next item. No redeploy, no developer."

*Press `Ctrl+Enter`. The toast names the destination reference; the selection
moves on.*

> "And it went out through exactly the same idempotent path as an automatic
> upload. Notice the badge here — LIVE, documents are being filed. In shadow
> mode this button is disabled and says why, so nobody files something by
> accident during the evaluation week."

## 1:25 — 2:15 · The journey: why a file stopped, as a picture

*Select the low-confidence item (`advice_sept09.pdf`). Scroll to the rail.*

> "This is the part I'd ask you to judge. Every file gets this picture — seven
> steps, received to filed, green as far as it got.
>
> This one got four steps in and stopped. The account code was found — but
> only in the email body, and there it scores 0.55. The floor is 0.75. That
> bar is the whole explanation: prose can suggest an account, it can never
> choose one, because free text is where a human typo lands."

*Select the conflicting-identifier item.*

> "This one stopped for a different reason: two different codes in one file,
> both from a structured column, both at 0.98. High confidence, but they
> disagree, so it holds rather than guessing."

*Switch to Activity, click the partly-held email (E008).*

> "And the reassuring version. A ZIP with two files: the remittance advice
> went all seven steps — score 145, code from inside the PDF at 0.95, mapped,
> filed, here's the reference the destination returned. The second file is a
> truncated PDF, held at *read*. The bad file didn't block the good one, and
> underneath is the audit trail written as it happened."

## 2:15 — 3:00 · The rules, and the tester

*Rules tab. Scroll slowly past Intake, Document types, the identifier scale.*

> "Every business decision lives in one commented config file, and this tab
> is that file rendered as a document. Which senders. What gets ignored. Each
> document type with the signals that identify it and their weights. And this
> — every place the account code can appear, how much each is trusted, on one
> scale with the floor marked. Email body sits under the line. That's the
> earlier hold, explained by the config itself."

*Scroll up to "Try a file". Click "Fill a sample", then run it.*

> "Then the piece that makes day one of a deployment fast. Paste one of your
> filenames and a bit of text — the engine runs its real per-file code path
> and shows what it would decide. Remittance advice, score 145, account code
> VN-10482 from the body at 0.95, routed to Acme Foods, would file. Nothing
> written, nothing sent. Change a pattern, test it, seconds instead of a
> re-run."

## 3:00 — 3:45 · The part that proves it is a product

*Switch to the freight tab. Stay on Review queue.*

> "Same engine, different world. This is carrier paperwork — bills of lading,
> proofs of delivery, freight invoices — routed on a shipper code into shipper
> accounts.
>
> Look at the interface. It says shipper code. The filters say shipper code.
> The form says shipper account. Not one line of application code changed
> between these two deployments — a different config file, a different
> routing table, a different corpus. Twelve out of twelve."

*Rules tab on freight, cursor on the identifier scale.*

> "Same picture, its own strategies, its own floor. That's the whole point. A
> new deployment is configuration and a corpus, not a project."

## 3:45 — 4:30 · Reliability, then close

*Terminal, the reliability block.*

> "Four things proved rather than promised.
>
> I replayed all seventeen emails a second time — not one extra record. I took
> a file that had already been filed and sent it under a brand-new message id,
> like a forward — caught by content hash.
>
> I forced the destination to fail twice: absorbed, filed on the third attempt,
> no human. Then held it down permanently: the file lands in the review queue
> rather than being dropped or retried forever.
>
> And shadow mode — same decisions, zero calls to the destination. That's how
> this goes live: historical corpus, shadow on real mail, two pilot accounts,
> then everything. Same decision path in all four, so shadow is evidence, not a
> rehearsal."

> "Typical build is five to seven days from your historical examples to a
> shadow-mode deployment. Happy to walk through any part of it live."

---

## Recording notes

- **Don't read this.** Know the six beats and talk normally.
- **Cursor is your pointer.** When you say "0.55", the cursor is on the bar.
  Silence while you hunt for something on screen is what makes a demo feel
  unrehearsed in the bad way.
- **The freight switch at 3:00 is the most persuasive 45 seconds.** Do not cut
  it for time — cut the tester demo down instead. It is the difference between
  "he built a thing once" and "he has a product".
- **The keyboard beat only works if it's fluent.** Rehearse `j j Enter`, type,
  `Ctrl+Enter` until it's automatic. If it isn't, use the mouse and say
  "keyboard-driven" once.
- **Name the corpus as synthetic once, early, then move on.** Building a test
  corpus from a written spec is the skill, not an apology.
- **Thumbnail frame**: the journey rail on the low-confidence hold
  (`docs/screens/journey-held-light.png`).
- If you are sending this to a specific prospect, re-record 0:00–0:25 with
  their vocabulary, and run the tester on one of *their* filenames at 2:40.
  Everything else stands.
