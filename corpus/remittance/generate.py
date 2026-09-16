"""
Builds a synthetic stand-in for the client's historical email corpus.

The point is not volume, it is coverage: every branch the pipeline can take
has at least one email that exercises it, including the ones that must NOT
result in an upload. Each email ships with its expected outcome so the whole
corpus doubles as the regression suite.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import os
import random
import zipfile
from datetime import datetime, timedelta

from reportlab.lib.pagesizes import LETTER
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
PARTNER = "Northline Distribution Partners"
AP = "ap-remittance@northline-dp.com"
DED = "deductions@northline-dp.com"

random.seed(20260914)

VENDORS = {
    "VN-10482": "Acme Foods LLC",
    "VN-10517": "Bayside Produce Co",
    "VN-10633": "Cedar Mill Bakers",
    "VN-10744": "Delta Grove Beverages",
    "VN-10891": "Evergreen Snack Partners",
    "VN-11002": "Fairview Dairy Group",
    "VN-11154": "Granite Peak Meats",
    "VN-11267": "Harbor Line Seafood",
}

REASON_CODES = [
    ("D12", "Shortage / receiving discrepancy"),
    ("D28", "Unauthorised price difference"),
    ("D41", "Promotional allowance"),
    ("D55", "Damaged goods claim"),
    ("D73", "Late delivery penalty"),
]


# ---------------------------------------------------------------- builders --
def make_lines(n: int = 5) -> list[dict]:
    """One payment run's invoice lines, shared by every rendering of that run."""
    out = []
    for i in range(n):
        gross = round(random.uniform(800, 9000), 2)
        ded = round(gross * random.uniform(0, 0.09), 2)
        out.append({
            "invoice": f"INV-{random.randint(200000, 299999)}",
            "date": datetime(2026, 8, 5) + timedelta(days=i * 3),
            "gross": gross,
            "deduction": ded,
            "net": round(gross - ded, 2),
        })
    return out


def pdf_remittance(identifier_value: str | None, vendor_name: str, stmt: str, pay_date: str,
                   include_vendor_line: bool = True, lines: int = 5,
                   rows_data: list[dict] | None = None) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    w, h = LETTER
    y = h - 0.9 * inch
    c.setFont("Helvetica-Bold", 15)
    c.drawString(inch, y, PARTNER)
    y -= 0.26 * inch
    c.setFont("Helvetica-Bold", 12)
    c.drawString(inch, y, "REMITTANCE ADVICE")
    y -= 0.34 * inch
    c.setFont("Helvetica", 9.5)
    c.drawString(inch, y, f"Payment Reference:  {stmt}")
    y -= 0.19 * inch
    c.drawString(inch, y, f"Payment Date:  {pay_date}")
    y -= 0.19 * inch
    c.drawString(inch, y, f"Payee:  {vendor_name}")
    if include_vendor_line and identifier_value:
        y -= 0.19 * inch
        c.drawString(inch, y, f"Vendor No: {identifier_value}")
    y -= 0.34 * inch
    c.setFont("Helvetica-Bold", 9)
    for label, x in (("Invoice", 1.0), ("Inv Date", 2.5), ("Gross", 3.9), ("Deductions", 4.9), ("Net", 6.1)):
        c.drawString(x * inch, y, label)
    y -= 0.06 * inch
    c.line(inch, y, w - inch, y)
    y -= 0.18 * inch
    c.setFont("Helvetica", 9)
    rows = rows_data if rows_data is not None else make_lines(lines)
    net_t = 0.0
    for r in rows:
        net_t += r["net"]
        c.drawString(1.0 * inch, y, r["invoice"])
        c.drawString(2.5 * inch, y, r["date"].strftime("%m/%d/%Y"))
        c.drawRightString(4.6 * inch, y, f"{r['gross']:,.2f}")
        c.drawRightString(5.8 * inch, y, f"{r['deduction']:,.2f}")
        c.drawRightString(7.0 * inch, y, f"{r['net']:,.2f}")
        y -= 0.2 * inch
    y -= 0.1 * inch
    c.line(4.0 * inch, y, w - inch, y)
    y -= 0.22 * inch
    c.setFont("Helvetica-Bold", 10)
    c.drawString(4.0 * inch, y, "Net Paid")
    c.drawRightString(7.0 * inch, y, f"USD {net_t:,.2f}")
    c.setFont("Helvetica-Oblique", 7.5)
    c.drawString(inch, 0.7 * inch, "System generated. Do not reply. Northline Distribution Partners AP Services.")
    c.showPage()
    c.save()
    return buf.getvalue()


def pdf_chargeback(identifier_value: str, vendor_name: str, claim: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    w, h = LETTER
    y = h - 0.9 * inch
    c.setFont("Helvetica-Bold", 14)
    c.drawString(inch, y, "CHARGEBACK NOTICE")
    y -= 0.3 * inch
    c.setFont("Helvetica", 10)
    for line in (
        f"Claim Number: {claim}",
        f"Vendor Number: {identifier_value}",
        f"Vendor: {vendor_name}",
        f"Issued: {datetime(2026, 9, 2).strftime('%m/%d/%Y')}",
    ):
        c.drawString(inch, y, line)
        y -= 0.21 * inch
    y -= 0.2 * inch
    code, desc = random.choice(REASON_CODES)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(inch, y, "Chargeback Backup Detail")
    y -= 0.26 * inch
    c.setFont("Helvetica", 9.5)
    for line in (
        f"Reason Code: {code} — {desc}",
        f"PO Number: PO-{random.randint(700000, 799999)}",
        f"Original Invoice: INV-{random.randint(200000, 299999)}",
        f"Claim Amount: USD {round(random.uniform(120, 3400), 2):,.2f}",
        "Dispute window: 60 days from issue date.",
    ):
        c.drawString(inch, y, line)
        y -= 0.21 * inch
    c.showPage()
    c.save()
    return buf.getvalue()


def pdf_invoice_copy(vendor_name: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    h = LETTER[1]
    y = h - inch
    c.setFont("Helvetica-Bold", 14)
    c.drawString(inch, y, "INVOICE")
    y -= 0.3 * inch
    c.setFont("Helvetica", 10)
    for line in (
        f"Invoice Number: INV-{random.randint(200000, 299999)}",
        "Bill To: Northline Distribution Partners",
        f"From: {vendor_name}",
        f"Amount Due: USD {round(random.uniform(500, 6000), 2):,.2f}",
    ):
        c.drawString(inch, y, line)
        y -= 0.22 * inch
    c.showPage()
    c.save()
    return buf.getvalue()


def pdf_unclassifiable() -> bytes:
    """A PDF from the partner that matches no known document profile."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    h = LETTER[1]
    y = h - inch
    c.setFont("Helvetica-Bold", 13)
    c.drawString(inch, y, "SUPPLIER PORTAL — SCHEDULED MAINTENANCE")
    y -= 0.32 * inch
    c.setFont("Helvetica", 10)
    for line in (
        "Vendor No: VN-10633",
        "The supplier portal will be unavailable Saturday 03:00-07:00 ET.",
        "No action is required from your team.",
        "Questions: portal-support@northline-dp.com",
    ):
        c.drawString(inch, y, line)
        y -= 0.22 * inch
    c.showPage()
    c.save()
    return buf.getvalue()


def csv_remittance(identifier_value: str, vendor_name: str, stmt: str, rows: int = 5,
                   second_vendor: str | None = None,
                   rows_data: list[dict] | None = None) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["VendorID", "VendorName", "PaymentReference", "InvoiceNumber",
                "InvoiceDate", "GrossAmount", "DeductionAmount", "NetAmount"])
    data = rows_data if rows_data is not None else make_lines(rows)
    for i, r in enumerate(data):
        vid = second_vendor if (second_vendor and i == len(data) - 1) else identifier_value
        w.writerow([vid, vendor_name, stmt, r["invoice"], r["date"].strftime("%Y-%m-%d"),
                    f"{r['gross']:.2f}", f"{r['deduction']:.2f}", f"{r['net']:.2f}"])
    return buf.getvalue().encode()


def txt_deduction(identifier_value: str | None, vendor_name: str, stmt: str, count: int = 4) -> bytes:
    lines = [
        f"{PARTNER.upper()}",
        "DEDUCTION DETAIL REPORT",
        "=" * 62,
    ]
    if identifier_value:
        lines.append(f"VENDOR: {identifier_value}")
    lines += [
        f"VENDOR NAME: {vendor_name}",
        f"PAYMENT REFERENCE: {stmt}",
        f"GENERATED: {datetime(2026, 9, 3).strftime('%Y-%m-%d %H:%M')}",
        "=" * 62,
        "",
        f"{'CLAIM':<14}{'REASON CODE':<14}{'INVOICE':<16}{'DEDUCTION AMOUNT':>18}",
        "-" * 62,
    ]
    total = 0.0
    for _ in range(count):
        code, _desc = random.choice(REASON_CODES)
        amt = round(random.uniform(40, 1800), 2)
        total += amt
        lines.append(f"{'CLM-' + str(random.randint(80000, 89999)):<14}{code:<14}"
                     f"{'INV-' + str(random.randint(200000, 299999)):<16}{amt:>18,.2f}")
    lines += ["-" * 62, f"{'TOTAL DEDUCTION AMOUNT':<44}{total:>18,.2f}", ""]
    return "\n".join(lines).encode()


def make_zip(members: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members:
            z.writestr(name, data)
    return buf.getvalue()


def tiny_png() -> bytes:
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs+9AAAAHUlEQVQokWNgYGD4z0AswK"
        "gQryoYgqoYGBgYAAB0lQX9tR1nAAAAAElFTkSuQmCC"
    )


# ------------------------------------------------------------------ emails --
EMAILS: list[dict] = []
EXPECT: dict[str, dict] = {}


def add(eid, sender, subject, body, attachments, expect, received=None, message_id=None):
    EMAILS.append({
        "corpus_id": eid,
        "message_id": message_id or f"<{eid.lower()}.northline@mail.northline-dp.com>",
        "thread_id": f"thr-{eid.lower()}",
        "from": sender,
        "subject": subject,
        "body_text": body,
        "received_at": (received or datetime(2026, 9, 1, 9, 0)).isoformat() + "Z",
        "attachments": [
            {"filename": n, "mime_type": m, "content_base64": base64.b64encode(d).decode()}
            for n, m, d in attachments
        ],
    })
    EXPECT[eid] = expect


PDF, CSVM, TXT, ZIPM, PNG, HTM = (
    "application/pdf", "text/csv", "text/plain",
    "application/zip", "image/png", "text/html",
)

# --- E001  happy path, PDF + redundant CSV of the same run -------------------
_s = "PAY-2026-0901-44817"
_run1 = make_lines(5)          # one payment run, rendered twice
add("E001", AP, "Remittance Advice - Payment PAY-2026-0901-44817",
    "Please find attached your remittance advice.\n\nNorthline AP Services",
    [("RA_20260901_Acme.pdf", PDF, pdf_remittance("VN-10482", "Acme Foods LLC", _s, "09/01/2026", rows_data=_run1)),
     ("remit_20260901_acme.csv", CSVM, csv_remittance("VN-10482", "Acme Foods LLC", _s, rows_data=_run1))],
    {"email_status": "processed", "uploads": 1, "redundant": 1, "held": 0,
     "note": "Same remittance run in two formats; CSV is canonical, PDF logged as redundant."})

# --- E002  one email, four documents, three different types -----------------
_s2 = "PAY-2026-0902-44902"
add("E002", AP, "Remittance + supporting documents - PAY-2026-0902-44902",
    "Attached: remittance, deduction detail and chargeback backup.",
    [("NDP_batch_20260902.zip", ZIPM, make_zip([
        ("RA_20260902_VN10517.pdf", pdf_remittance("VN-10517", "Bayside Produce Co", _s2, "09/02/2026")),
        ("DEDUCT_VN10517_20260902.txt", txt_deduction("VN-10517", "Bayside Produce Co", _s2)),
        ("CHB_VN10517_CLM88214.pdf", pdf_chargeback("VN-10517", "Bayside Produce Co", "CLM-88214")),
        ("INV_copy_VN10517.pdf", pdf_invoice_copy("Bayside Produce Co")),
    ]))],
    {"email_status": "processed", "uploads": 4, "held": 0,
     "note": "Per-file classification: one email carries 4 files of 4 different types."})

# --- E003  vendor number only in the filename -------------------------------
_s3 = "PAY-2026-0903-45010"
add("E003", AP, "Remittance Advice",
    "Remittance attached.",
    [("RA_20260903_VN10744.pdf", PDF,
      pdf_remittance(None, "Delta Grove Beverages", _s3, "09/03/2026", include_vendor_line=False))],
    {"email_status": "processed", "uploads": 1, "held": 0,
     "note": "PDF body has no vendor line; identifier recovered from the filename."})

# --- E004  vendor number only in the subject --------------------------------
_s4 = "PAY-2026-0903-45044"
add("E004", AP, "Remittance Advice - VN-10891 - 09/03/2026",
    "Remittance attached.",
    [("payment_advice_sept.pdf", PDF,
      pdf_remittance(None, "Evergreen Snack Partners", _s4, "09/03/2026", include_vendor_line=False))],
    {"email_status": "processed", "uploads": 1, "held": 0,
     "note": "Neither filename nor body carries the vendor number; the subject does."})

# --- E005  deduction-only email from the deductions mailbox -----------------
_s5 = "PAY-2026-0904-45120"
add("E005", DED, "Deduction detail - VN-11154",
    "Deduction detail for this week's settlement.",
    [("SHORTPAY_DETAIL_20260904.txt", TXT, txt_deduction("VN-11154", "Granite Peak Meats", _s5, 6))],
    {"email_status": "processed", "uploads": 1, "held": 0,
     "note": "Different sender, different format, vendor number in a TXT header line."})

# --- E006  unknown vendor number --------------------------------------------
add("E006", AP, "Remittance Advice - VN-99042",
    "Remittance attached.",
    [("RA_20260904_VN99042.pdf", PDF, pdf_remittance("VN-99042", "Ironwood Provisions", "PAY-2026-0904-45166", "09/04/2026"))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "unknown_identifier",
     "note": "Vendor number is absent from the mapping table — held, never guessed from the company name."})

# --- E007  conflicting identifiers ------------------------------------------
_s7 = "PAY-2026-0905-45233"
add("E007", AP, "Remittance Advice",
    "Remittance attached.",
    [("RA_20260905_VN10482.pdf", PDF,
      pdf_remittance("VN-10517", "Bayside Produce Co", _s7, "09/05/2026"))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "conflicting_identifier",
     "note": "Filename says VN-10482, the PDF body says VN-10517. Two customers, no winner — held."})

# --- E008  corrupt attachment inside an otherwise good ZIP ------------------
_s8 = "PAY-2026-0905-45288"
add("E008", AP, "Remittance batch 09/05",
    "Batch attached.",
    [("NDP_batch_20260905.zip", ZIPM, make_zip([
        ("RA_20260905_VN10633.pdf", pdf_remittance("VN-10633", "Cedar Mill Bakers", _s8, "09/05/2026")),
        ("DEDUCT_VN10633_20260905.pdf", b"%PDF-1.4\n%truncated-stream\n0000000000 65535 f"),
    ]))],
    {"email_status": "partial", "uploads": 1, "held": 1, "exception": "corrupt_attachment",
     "note": "One good file uploads, the corrupt one is held. A bad file never blocks a good one."})

# --- E009  unfamiliar document format ---------------------------------------
add("E009", AP, "Supplier portal maintenance notice",
    "For your awareness.",
    [("portal_notice_sept.pdf", PDF, pdf_unclassifiable())],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "unknown_doc_type",
     "note": "A real email from an allowed sender that matches no document profile."})

# --- E010  nothing but ignorable attachments --------------------------------
add("E010", AP, "Re: Remittance query",
    "Thanks — see below.\n\n[signature]",
    [("image001.png", PNG, tiny_png()),
     ("ATT00001.htm", HTM, b"<html><body>Sent from Outlook</body></html>"),
     ("logo_northline.png", PNG, tiny_png())],
    {"email_status": "processed", "uploads": 0, "held": 0, "ignored": 3,
     "note": "Signature images and Outlook artefacts are dropped before classification — no noise in the queue."})

# --- E011  inactive customer -------------------------------------------------
_s11 = "PAY-2026-0906-45340"
add("E011", AP, "Remittance Advice - VN-11002",
    "Remittance attached.",
    [("RA_20260906_VN11002.pdf", PDF, pdf_remittance("VN-11002", "Fairview Dairy Group", _s11, "09/06/2026"))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "inactive_account",
     "note": "Vendor maps to an offboarded account — held rather than filed into a closed workflow."})

# --- E012  exact replay of E001 (same Gmail message id) ---------------------
_e1 = EMAILS[0]
EMAILS.append({**_e1, "corpus_id": "E012"})
EXPECT["E012"] = {"email_status": "duplicate", "uploads": 0, "held": 0,
                  "note": "Identical message id replayed — short-circuits before any work is done."}

# --- E013  same file, new email (resend by the partner) ---------------------
add("E013", AP, "FW: Remittance Advice - Payment PAY-2026-0901-44817",
    "Resending, the first one bounced.",
    [(a["filename"], a["mime_type"], base64.b64decode(a["content_base64"])) for a in _e1["attachments"]],
    {"email_status": "processed", "uploads": 0, "duplicates": 1, "redundant": 1,
     "note": "New message id, byte-identical file — content hash stops the duplicate upload."},
    received=datetime(2026, 9, 6, 14, 30))

# --- E014  unknown sender ----------------------------------------------------
add("E014", "billing@unrelated-vendor.io", "Remittance Advice attached",
    "Please process.",
    [("RA_sept.pdf", PDF, pdf_remittance("VN-10482", "Acme Foods LLC", "PAY-X", "09/07/2026"))],
    {"email_status": "rejected", "uploads": 0, "held": 0, "exception": "unknown_sender",
     "note": "Sender is outside the allowed set — rejected at the door, logged for visibility."})

# --- E015  nested ZIP --------------------------------------------------------
_s15 = "PAY-2026-0908-45501"
_inner = make_zip([
    ("CHB_VN11267_CLM88990.pdf", pdf_chargeback("VN-11267", "Harbor Line Seafood", "CLM-88990")),
    ("CHB_VN11267_CLM88991.pdf", pdf_chargeback("VN-11267", "Harbor Line Seafood", "CLM-88991")),
])
add("E015", AP, "Weekly settlement pack - VN-11267",
    "Full pack attached.",
    [("settlement_20260908.zip", ZIPM, make_zip([
        ("RA_20260908_VN11267.pdf", pdf_remittance("VN-11267", "Harbor Line Seafood", _s15, "09/08/2026")),
        ("DEDUCT_VN11267_20260908.txt", txt_deduction("VN-11267", "Harbor Line Seafood", _s15, 5)),
        ("backup/chargebacks.zip", _inner),
        ("backup/thumbs/image001.png", tiny_png()),
    ]))],
    {"email_status": "processed", "uploads": 4, "held": 0, "ignored": 1,
     "note": "ZIP inside a ZIP, plus junk in a subfolder. Depth-limited recursion, junk still filtered."})

# --- E016  identifier only in the email body (low confidence) ---------------
_s16 = "PAY-2026-0909-45610"
add("E016", AP, "Payment advice",
    "Hi team,\n\nPayment advice attached for vendor no. 10891.\n\nRegards,\nNorthline AP",
    [("advice_sept09.pdf", PDF,
      pdf_remittance(None, "Evergreen Snack Partners", _s16, "09/09/2026", include_vendor_line=False))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "low_confidence_identifier",
     "note": "Only a free-text mention in the body. Below the confidence floor, so a person confirms it."})

# --- E017  CSV carrying two different vendor numbers ------------------------
_s17 = "PAY-2026-0909-45655"
add("E017", AP, "Consolidated remittance file",
    "Consolidated file attached.",
    [("remit_consolidated_20260909.csv", CSVM,
      csv_remittance("VN-10633", "Cedar Mill Bakers", _s17, rows=5, second_vendor="VN-10744"))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "conflicting_identifier",
     "note": "One file, two vendor numbers in the VendorID column — cannot belong to one account."})


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        os.remove(os.path.join(OUT, f))
    for e in EMAILS:
        with open(os.path.join(OUT, f"{e['corpus_id']}.json"), "w", encoding="utf-8") as fh:
            json.dump(e, fh, indent=2)
    with open(os.path.join(OUT, "expectations.json"), "w", encoding="utf-8") as fh:
        json.dump(EXPECT, fh, indent=2)

    n_att = sum(len(e["attachments"]) for e in EMAILS)
    size = sum(len(base64.b64decode(a["content_base64"])) for e in EMAILS for a in e["attachments"])
    print(f"corpus written to {OUT}")
    print(f"  emails            : {len(EMAILS)}")
    print(f"  top-level attach. : {n_att}")
    print(f"  total bytes       : {size:,}")
    print(f"  expectations      : {len(EXPECT)}")


if __name__ == "__main__":
    main()
