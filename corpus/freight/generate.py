"""
Freight vertical corpus.

Deliberately smaller than the remittance one — its job is not to re-test the
engine, it is to prove that a completely different document set, identifier and
vocabulary works with zero application-code changes.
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

SWIFT = "docs@swiftline-carriers.com"
RIDGE = "pod@ridgeway-freight.com"
CASCADE = "billing@cascade-transport.com"

random.seed(20260915)

SHIPPERS = {
    "SHP-2041": "Northwind Retail Group",
    "SHP-2088": "Prairie Farms Distribution",
    "SHP-2153": "Lakeshore Building Supply",
    "SHP-2204": "Copperfield Electronics",
    "SHP-2310": "Rosewood Furniture Co",
}

PDF, CSVM, TXT, ZIPM, PNG, HTM = (
    "application/pdf", "text/csv", "text/plain",
    "application/zip", "image/png", "text/html",
)


def _page(lines: list[tuple[str, str]], title: str) -> bytes:
    """Render a simple document. lines are (style, text) with style in b|n|s."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    y = LETTER[1] - 0.9 * inch
    c.setFont("Helvetica-Bold", 14)
    c.drawString(inch, y, title)
    y -= 0.34 * inch
    for style, text in lines:
        if style == "s":
            y -= 0.14 * inch
            continue
        c.setFont("Helvetica-Bold" if style == "b" else "Helvetica", 10 if style == "b" else 9.5)
        c.drawString(inch, y, text)
        y -= 0.21 * inch
    c.showPage()
    c.save()
    return buf.getvalue()


def bol(shipper: str | None, name: str, load: str, include_code: bool = True) -> bytes:
    rows = [
        ("n", f"Load Number: {load}"),
        ("n", f"Pro Number: PRO-{random.randint(400000, 499999)}"),
        ("n", f"Ship Date: {(datetime(2026, 9, 2) + timedelta(days=random.randint(0, 6))):%m/%d/%Y}"),
        ("s", ""),
        ("b", "Shipper"),
        ("n", f"{name}"),
        ("b", "Consignee"),
        ("n", f"{random.choice(['Midway Depot', 'Eastgate DC', 'Harbor Point Warehouse'])}"),
        ("s", ""),
        ("n", "Freight charges are PREPAID"),
        ("n", f"Pieces: {random.randint(4, 40)}   Weight: {random.randint(500, 18000)} lbs"),
    ]
    if include_code and shipper:
        rows.insert(3, ("n", f"Bill To Code: {shipper}"))
    return _page(rows, "BILL OF LADING")


def pod(shipper: str, name: str, load: str) -> bytes:
    return _page([
        ("n", f"Load Number: {load}"),
        ("n", f"Bill To Code: {shipper}"),
        ("n", f"Shipper: {name}"),
        ("s", ""),
        ("n", f"Delivery Date: {(datetime(2026, 9, 8)):%m/%d/%Y}"),
        ("n", f"Received By: {random.choice(['J. Alvarez', 'M. Okafor', 'T. Brennan'])}"),
        ("n", f"Pieces Delivered: {random.randint(4, 40)}"),
        ("n", "Condition: Good — no exceptions noted"),
    ], "PROOF OF DELIVERY")


def invoice_pdf(shipper: str, name: str, load: str, inv: str, total: float) -> bytes:
    return _page([
        ("n", f"Invoice Number: {inv}"),
        ("n", f"Load Number: {load}"),
        ("n", f"Bill To Code: {shipper}"),
        ("n", f"Bill To: {name}"),
        ("s", ""),
        ("b", "Charges"),
        ("n", f"Linehaul                     {total * 0.78:>12,.2f}"),
        ("n", f"Fuel surcharge               {total * 0.17:>12,.2f}"),
        ("n", f"Accessorials                 {total * 0.05:>12,.2f}"),
        ("s", ""),
        ("b", f"Total Charges                {total:>12,.2f}"),
    ], "FREIGHT INVOICE")


def invoice_csv(shipper: str, name: str, load: str, inv: str, total: float,
                second_shipper: str | None = None) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["BillToCode", "BillToName", "LoadNumber", "InvoiceNumber",
                "ChargeType", "TotalCharges"])
    parts = [("Linehaul", total * 0.78), ("Fuel", total * 0.17), ("Accessorial", total * 0.05)]
    for i, (kind, amount) in enumerate(parts):
        code = second_shipper if (second_shipper and i == len(parts) - 1) else shipper
        w.writerow([code, name, load, inv, kind, f"{amount:.2f}"])
    return buf.getvalue().encode()


def ratecon(shipper: str, name: str, load: str) -> bytes:
    return _page([
        ("n", f"Load Number: {load}"),
        ("n", f"Bill To Code: {shipper}"),
        ("n", f"Shipper: {name}"),
        ("s", ""),
        ("n", f"Agreed Rate: USD {random.uniform(900, 4200):,.2f}"),
        ("n", "Payment Terms: Net 30 from receipt of signed POD"),
    ], "RATE CONFIRMATION")


def tracking_notice() -> bytes:
    return _page([
        ("n", "This is an automated tracking update. No action required."),
        ("n", "Load status: IN TRANSIT"),
        ("n", "Do not reply to this message."),
    ], "TRACKING UPDATE")


def make_zip(members: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in members:
            z.writestr(n, d)
    return buf.getvalue()


def tiny_png() -> bytes:
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAYAAACNMs+9AAAAHUlEQVQokWNgYGD4z0AswK"
        "gQryoYgqoYGBgYAAB0lQX9tR1nAAAAAElFTkSuQmCC")


EMAILS: list[dict] = []
EXPECT: dict[str, dict] = {}


def add(eid, sender, subject, body, attachments, expect, message_id=None):
    EMAILS.append({
        "corpus_id": eid,
        "message_id": message_id or f"<{eid.lower()}.freight@mail.carrier-net.com>",
        "thread_id": f"thr-{eid.lower()}",
        "from": sender,
        "subject": subject,
        "body_text": body,
        "received_at": datetime(2026, 9, 9, 10, 0).isoformat() + "Z",
        "attachments": [{"filename": n, "mime_type": m,
                         "content_base64": base64.b64encode(d).decode()}
                        for n, m, d in attachments],
    })
    EXPECT[eid] = expect


# --- F001  a full document pack for one load, four types in one email -------
_load = "LD-884120"
add("F001", SWIFT, "Document pack - Load LD-884120",
    "Full pack attached for this load.",
    [("pack_LD884120.zip", ZIPM, make_zip([
        ("BOL_LD884120.pdf", bol("SHP-2041", "Northwind Retail Group", _load)),
        ("POD_LD884120.pdf", pod("SHP-2041", "Northwind Retail Group", _load)),
        ("RATECON_LD884120.pdf", ratecon("SHP-2041", "Northwind Retail Group", _load)),
        ("INV_884120.pdf", invoice_pdf("SHP-2041", "Northwind Retail Group", _load,
                                       "FI-551204", 2480.00)),
    ]))],
    {"email_status": "processed", "uploads": 4, "held": 0,
     "note": "One ZIP, four document types, all routed to one shipper account."})

# --- F002  invoice sent twice: PDF and CSV extract of the same invoice ------
_l2, _inv2 = "LD-884377", "FI-551390"
add("F002", CASCADE, "Invoice FI-551390",
    "Invoice attached in both formats as requested.",
    [("INV_551390.pdf", PDF, invoice_pdf("SHP-2088", "Prairie Farms Distribution",
                                         _l2, _inv2, 1875.40)),
     ("INV_551390.csv", CSVM, invoice_csv("SHP-2088", "Prairie Farms Distribution",
                                          _l2, _inv2, 1875.40))],
    {"email_status": "processed", "uploads": 1, "redundant": 1, "held": 0,
     "note": "Same invoice in two formats — CSV kept, PDF logged as redundant."})

# --- F003  shipper code only in the filename --------------------------------
add("F003", RIDGE, "POD",
    "Signed POD attached.",
    [("POD_SHP2153_LD884502.pdf", PDF,
      pod("SHP-2153", "Lakeshore Building Supply", "LD-884502"))],
    {"email_status": "processed", "uploads": 1, "held": 0,
     "note": "Different carrier, different format — code recovered from the filename."})

# --- F004  unknown shipper code ---------------------------------------------
add("F004", SWIFT, "BOL - Load LD-884610",
    "BOL attached.",
    [("BOL_LD884610.pdf", PDF, bol("SHP-2999", "Ironline Wholesale", "LD-884610"))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "unknown_identifier",
     "note": "Shipper code is not in the routing table — held, never guessed from the name."})

# --- F005  conflicting codes -------------------------------------------------
add("F005", SWIFT, "BOL - SHP-2041",
    "BOL attached.",
    [("BOL_SHP2204_LD884700.pdf", PDF,
      bol("SHP-2041", "Northwind Retail Group", "LD-884700"))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "conflicting_identifier",
     "note": "Filename says SHP-2204, the document body says SHP-2041 — two shippers, held."})

# --- F006  automated tracking noise, nothing to file ------------------------
add("F006", SWIFT, "Tracking update - LD-884120",
    "Automated status notification.",
    [("tracking_update_884120.pdf", PDF, tracking_notice()),
     ("image001.png", PNG, tiny_png())],
    {"email_status": "processed", "uploads": 0, "held": 0, "ignored": 2,
     "note": "Automated carrier noise filtered by rule — never reaches the review queue."})

# --- F007  inactive shipper account -----------------------------------------
add("F007", CASCADE, "Invoice FI-551455",
    "Invoice attached.",
    [("INV_551455.pdf", PDF, invoice_pdf("SHP-2310", "Rosewood Furniture Co",
                                         "LD-884812", "FI-551455", 940.15))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "inactive_account",
     "note": "Shipper account ended — held rather than filed into a closed account."})

# --- F008  corrupt attachment alongside a good one --------------------------
add("F008", RIDGE, "Load LD-884905 paperwork",
    "Paperwork attached.",
    [("docs_884905.zip", ZIPM, make_zip([
        ("BOL_LD884905.pdf", bol("SHP-2204", "Copperfield Electronics", "LD-884905")),
        ("POD_LD884905.pdf", b"%PDF-1.5\n%broken-object-stream\ntrailer"),
    ]))],
    {"email_status": "partial", "uploads": 1, "held": 1, "exception": "corrupt_attachment",
     "note": "Good document files, damaged one is held. One bad file never blocks a good one."})

# --- F009  CSV covering two shippers ----------------------------------------
add("F009", CASCADE, "Consolidated invoice extract",
    "Extract attached.",
    [("INV_consolidated_0909.csv", CSVM,
      invoice_csv("SHP-2088", "Prairie Farms Distribution", "LD-885001", "FI-551500",
                  2210.00, second_shipper="SHP-2153"))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "conflicting_identifier",
     "note": "One file, two shipper codes — cannot belong to one account."})

# --- F010  replay of F001 ----------------------------------------------------
EMAILS.append({**EMAILS[0], "corpus_id": "F010"})
EXPECT["F010"] = {"email_status": "duplicate", "uploads": 0, "held": 0,
                  "note": "Identical message id replayed — short-circuits before any work."}

# --- F011  unknown sender ----------------------------------------------------
add("F011", "dispatch@unknown-broker.net", "Load documents",
    "Please process.",
    [("BOL_LD885100.pdf", PDF, bol("SHP-2041", "Northwind Retail Group", "LD-885100"))],
    {"email_status": "rejected", "uploads": 0, "held": 0, "exception": "unknown_sender",
     "note": "Carrier is outside the allowed set — rejected at the door, logged."})

# --- F012  code only in the email body (below the confidence floor) ---------
add("F012", SWIFT, "BOL attached",
    "Hi — BOL attached for bill to code 2204. Thanks.",
    [("bol_sept09.pdf", PDF,
      bol(None, "Copperfield Electronics", "LD-885240", include_code=False))],
    {"email_status": "held", "uploads": 0, "held": 1, "exception": "low_confidence_identifier",
     "note": "Only a free-text mention in the body — below the floor, so a person confirms."})


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        os.remove(os.path.join(OUT, f))
    for e in EMAILS:
        with open(os.path.join(OUT, f"{e['corpus_id']}.json"), "w", encoding="utf-8") as fh:
            json.dump(e, fh, indent=2)
    with open(os.path.join(OUT, "expectations.json"), "w", encoding="utf-8") as fh:
        json.dump(EXPECT, fh, indent=2)
    n = sum(len(e["attachments"]) for e in EMAILS)
    print(f"freight corpus written to {OUT}")
    print(f"  emails            : {len(EMAILS)}")
    print(f"  top-level attach. : {n}")
    print(f"  expectations      : {len(EXPECT)}")


if __name__ == "__main__":
    main()
