"""
Customer identifier extraction.

Design rule from the brief, taken literally: the system never guesses from a
company name. It gathers every place the identifier appears, normalises them to
one canonical shape, and then either they agree or a human is asked.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .extract import ExtractedFile
from .rules import Rules, compile_flags


@dataclass
class Candidate:
    value: str
    raw: str
    source: str
    confidence: float


@dataclass
class Identification:
    value: str | None = None
    source: str = ""
    confidence: float = 0.0
    candidates: list[Candidate] = field(default_factory=list)
    conflict: bool = False
    conflict_values: list[str] = field(default_factory=list)

    def as_dict(self) -> list[dict]:
        return [{"value": c.value, "raw": c.raw, "source": c.source, "confidence": c.confidence}
                for c in self.candidates]


def normalise(raw: str, cfg: dict) -> str | None:
    v = (raw or "").strip()
    if cfg.get("upper"):
        v = v.upper()
    for ch in cfg.get("strip_chars", ""):
        v = v.replace(ch, "")
    pat = cfg.get("pattern")
    if pat:
        m = re.match(pat, v)
        if not m:
            return None
        v = m.group(1)
    fmt = cfg.get("output_format")
    return fmt.format(v) if fmt else v


def _haystack(source: str, f: ExtractedFile, subject: str, body: str) -> str:
    return {
        "filename": f.basename,
        "subject": subject,
        "content": f.text,
        "body": body,
    }.get(source, "")


def _csv_values(f: ExtractedFile, columns: list[str]) -> list[str]:
    if not f.csv_rows:
        return []
    wanted = {c.strip().lower() for c in columns}
    hit_cols = [h for h in (f.csv_headers or []) if h and h.strip().lower() in wanted]
    vals: list[str] = []
    for row in f.csv_rows:
        for col in hit_cols:
            v = (row.get(col) or "").strip()
            if v:
                vals.append(v)
    return vals


def extract_identifier(f: ExtractedFile, subject: str, body: str, r: Rules) -> Identification:
    cfg = r.identifier
    norm_cfg = cfg.get("normalise", {})
    found: list[Candidate] = []

    for strat in cfg["strategies"]:
        source = strat.get("source")
        conf = float(strat.get("confidence", 0.5))
        raws: list[str] = []

        if source == "csv":
            raws = _csv_values(f, strat.get("columns", []))
        else:
            hay = _haystack(source, f, subject, body)
            if hay:
                raws = [m.group(1) for m in re.finditer(strat["pattern"], hay, compile_flags(strat))]

        seen_raw: set[str] = set()
        for raw in raws:
            if raw in seen_raw:
                continue
            seen_raw.add(raw)
            val = normalise(raw, norm_cfg)
            if val:
                found.append(Candidate(value=val, raw=raw, source=strat["id"], confidence=conf))

    if not found:
        return Identification(candidates=[])

    distinct = sorted({c.value for c in found})
    if len(distinct) > 1:
        return Identification(
            value=None, source="", confidence=0.0, candidates=found,
            conflict=True, conflict_values=distinct)

    best = max(found, key=lambda c: c.confidence)
    return Identification(value=best.value, source=best.source, confidence=best.confidence,
                          candidates=found)


def extract_statement_ref(f: ExtractedFile, r: Rules) -> str | None:
    """Groups files belonging to one payment run / claim. Best effort by design."""
    for strat in r.statement_ref.get("strategies", []):
        source = strat.get("source")
        if source == "csv":
            vals = _csv_values(f, strat.get("columns", []))
            uniq = sorted(set(vals))
            if len(uniq) == 1:
                return uniq[0]
            continue
        hay = {"filename": f.basename, "content": f.text}.get(source, "")
        if not hay:
            continue
        m = re.search(strat["pattern"], hay, compile_flags(strat))
        if m:
            return m.group(1).strip()
    return None


def extract_total(f: ExtractedFile, r: Rules) -> float | None:
    """
    Pull the headline money figure so redundant copies of one report can be
    compared. If two "identical" versions disagree on the total, they are not
    identical and neither is safe to treat as canonical.

    Where that figure lives is per-vertical and therefore config: a remittance
    advice says "Net Paid", a freight invoice says "Total Charges". Hard-coding
    one vertical's wording here silently disabled the guard for the other.
    """
    for strat in (r.redundancy.get("total_strategies") or []):
        source = strat.get("source")

        if source == "csv":
            if not f.csv_rows:
                continue
            values = _csv_values(f, strat.get("columns", []))
            numbers = []
            for v in values:
                try:
                    numbers.append(float(str(v).replace(",", "").replace("$", "").strip()))
                except ValueError:
                    continue
            if not numbers:
                continue
            return round(sum(numbers) if strat.get("aggregate", "sum") == "sum"
                         else numbers[0], 2)

        hay = {"filename": f.basename, "content": f.text}.get(source, "")
        if not hay:
            continue
        m = re.search(strat["pattern"], hay, compile_flags(strat))
        if m:
            try:
                return round(float(m.group(1).replace(",", "")), 2)
            except ValueError:
                continue
    return None
