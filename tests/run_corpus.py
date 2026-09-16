"""
Regression run against the historical corpus.

Every corpus email ships with the outcome it is supposed to produce, so this
is a pass/fail gate, not a demo script. Run it before any rules change goes
live: if a new pattern quietly reroutes an old document, this catches it.

    python3 tests/run_corpus.py --mode live
    python3 tests/run_corpus.py --mode shadow
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict

import httpx

# Windows consoles and piped output default to cp1252, which cannot encode the
# box-drawing and arrow characters below. Degrade the glyphs instead of dying.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.environ.get("SERVICE_BASE", "http://127.0.0.1:8099")
VERTICAL = os.environ.get("VERTICAL", "remittance")
CORPUS = os.path.join(ROOT, "corpus", VERTICAL, "out")

UPLOADED_LIKE = {"uploaded", "shadow_ok"}
G, R, Y, DIM, X = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


def load_corpus() -> tuple[list[dict], dict]:
    expectations = json.load(open(os.path.join(CORPUS, "expectations.json"), encoding="utf-8"))
    emails = []
    for name in sorted(os.listdir(CORPUS)):
        if name.endswith(".json") and name != "expectations.json":
            emails.append(json.load(open(os.path.join(CORPUS, name), encoding="utf-8")))
    emails.sort(key=lambda e: e["corpus_id"])
    return emails, expectations


def check(eid: str, exp: dict, res: dict) -> list[str]:
    """Compare one email's actual outcome against what the corpus says it should be."""
    problems: list[str] = []
    counts: dict[str, int] = defaultdict(int, res.get("counts", {}))

    if res["status"] != exp["email_status"]:
        problems.append(f"email status {res['status']!r}, expected {exp['email_status']!r}")

    if "uploads" in exp:
        actual = sum(counts[k] for k in UPLOADED_LIKE)
        if actual != exp["uploads"]:
            problems.append(f"{actual} file(s) filed, expected {exp['uploads']}")

    if "held" in exp:
        actual = counts["held"] + counts["failed"]
        if actual != exp["held"]:
            problems.append(f"{actual} file(s) held, expected {exp['held']}")

    for key, decision in (("redundant", "skipped_redundant"),
                          ("duplicates", "skipped_duplicate"),
                          ("ignored", "skipped_ignored")):
        if key in exp and counts[decision] != exp[key]:
            problems.append(f"{counts[decision]} {decision}, expected {exp[key]}")

    if "exception" in exp:
        kinds = {f.get("exception") for f in res.get("files", []) if f.get("exception")}
        # email-level exceptions (unknown sender) do not attach to a file
        if exp["exception"] not in kinds and res["status"] != "rejected":
            problems.append(f"expected exception {exp['exception']!r}, saw {sorted(kinds) or 'none'}")

    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="live", choices=["corpus", "shadow", "pilot", "live"])
    ap.add_argument("--reset", action="store_true", default=True)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    emails, expectations = load_corpus()
    client = httpx.Client(base_url=BASE, timeout=120)

    if args.reset:
        client.post("/mock-app/_reset")

    print(f"\n{'=' * 96}\n  CORPUS REGRESSION — vertical: {VERTICAL} — {len(emails)} emails "
          f"— rollout mode: {args.mode}\n{'=' * 96}\n")

    failures: list[tuple[str, list[str]]] = []
    totals: dict[str, int] = defaultdict(int)

    for e in emails:
        eid = e["corpus_id"]
        exp = expectations[eid]
        payload = {k: v for k, v in e.items() if k != "corpus_id"}
        res = client.post("/ingest/email", params={"mode": args.mode}, json=payload).json()

        for k, v in res.get("counts", {}).items():
            totals[k] += v
        totals["emails"] += 1

        problems = check(eid, exp, res)
        ok = not problems
        if not ok:
            failures.append((eid, problems))

        mark = f"{G}PASS{X}" if ok else f"{R}FAIL{X}"
        counts = " ".join(f"{v}×{k}" for k, v in sorted(res.get("counts", {}).items())) or "—"
        print(f"  {mark}  {eid}  {res['status']:<10} {counts}")
        if not args.quiet:
            print(f"        {DIM}{exp['note']}{X}")
            for f in res.get("files", []):
                name = f["path"].split("/")[-1]
                who = f.get("account_id") or f.get("identifier_value") or "—"
                print(f"        {DIM}· {name:<40} {str(f['doc_type'] or 'unclassified'):<19}"
                      f"{who:<12} {f['decision']}{X}")
        for p in problems:
            print(f"        {R}✗ {p}{X}")
        print()

    stats = client.get("/api/stats").json()
    mock = client.get("/mock-app/_state").json()

    print(f"{'=' * 96}")
    print(f"  Emails            {totals['emails']}")
    print("  File decisions    " + ", ".join(f"{v} {k}" for k, v in sorted(totals.items()) if k != "emails"))
    print(f"  Straight through  {stats['straight_through_rate']}% of files needed no human")
    print(f"  Open exceptions   {stats['open_exceptions']} — " +
          ", ".join(f"{v} {k}" for k, v in sorted(stats["open_exceptions_by_kind"].items())))
    print(f"  Customer API      {mock['documents']} distinct documents stored across "
          f"{len(mock['accounts'])} accounts")
    print(f"                    {mock['accounts']}")
    print(f"{'=' * 96}")

    if failures:
        print(f"\n  {R}{len(failures)} of {len(emails)} emails did not match expectations:{X}")
        for eid, problems in failures:
            print(f"    {eid}: " + "; ".join(problems))
        return 1

    print(f"\n  {G}All {len(emails)} emails matched their expected outcome.{X}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
