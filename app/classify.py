"""
Per-file document classification and the ignore filter.

Classification is a transparent weighted-signal score, not a black box: every
decision carries the list of signals that fired, so an operator reading the
audit trail can see exactly why a file was called a deduction detail.

Where an LLM belongs: `llm_fallback` is the hook for files that score below
min_score. Deterministic rules handle the known formats at zero cost and with
repeatable results; the model is only asked about genuinely novel layouts, and
its answer is treated as a suggestion attached to a human-review exception —
never as authority to upload.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from .extract import ExtractedFile
from .rules import Rules, compile_flags


@dataclass
class Classification:
    doc_type: str | None = None
    score: float = 0.0
    evidence: list[str] = field(default_factory=list)
    runner_up: str | None = None
    runner_up_score: float = 0.0
    target_workflow: str | None = None

    @property
    def is_ambiguous(self) -> bool:
        return bool(self.runner_up) and (self.score - self.runner_up_score) < 15


@dataclass
class IgnoreVerdict:
    ignored: bool
    reason: str = ""


def should_ignore(f: ExtractedFile, r: Rules) -> IgnoreVerdict:
    cfg = r.ignore
    name = f.basename

    for pat in cfg.get("filename_patterns", []):
        if re.search(pat, name):
            return IgnoreVerdict(True, f"filename matches ignore pattern {pat!r}")

    if f.extension in set(cfg.get("extensions", [])):
        return IgnoreVerdict(True, f"extension {f.extension} is on the ignore list")

    size = len(f.data)
    if not f.corrupt and size < int(cfg.get("min_bytes", 0)):
        known_exts = {e for spec in r.doc_types.values() for e in (spec.get("extensions") or [])}
        if f.extension in known_exts and not cfg.get("min_bytes_ignores_known_types", False):
            # Truncated financial document, not junk — let it reach the corrupt
            # check so it is held rather than silently dropped.
            return IgnoreVerdict(False, "")
        return IgnoreVerdict(True, f"{size} bytes is below min_bytes={cfg['min_bytes']}")
    if size > int(cfg.get("max_bytes", 1 << 40)):
        return IgnoreVerdict(False, "")   # oversize is a held exception, not an ignore
    return IgnoreVerdict(False, "")


def is_oversized(f: ExtractedFile, r: Rules) -> bool:
    return len(f.data) > int(r.ignore.get("max_bytes", 1 << 40))


def classify(f: ExtractedFile, subject: str, r: Rules) -> Classification:
    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}

    for name, spec in r.doc_types.items():
        allowed = spec.get("extensions")
        if allowed and f.extension not in set(allowed):
            continue
        total = 0.0
        hits: list[str] = []
        for source, haystack in (("filename", f.basename), ("content", f.text), ("subject", subject)):
            for sig in spec.get("signals", {}).get(source, []) or []:
                if re.search(sig["pattern"], haystack or "", compile_flags(sig)):
                    total += float(sig["weight"])
                    hits.append(f"{source}~{sig['pattern']} (+{sig['weight']})")
        if total > 0:
            scores[name] = total
            evidence[name] = hits

    if not scores:
        return Classification(doc_type=None, score=0.0, evidence=["no document profile produced a signal"])

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best, best_score = ranked[0]
    runner, runner_score = (ranked[1] if len(ranked) > 1 else (None, 0.0))

    min_score = float(r.doc_types[best].get("min_score", r.guardrails.get("min_classification_score", 60)))
    if best_score < min_score:
        return Classification(
            doc_type=None, score=best_score,
            evidence=[f"best candidate {best} scored {best_score:.0f}, below min_score {min_score:.0f}"]
                     + evidence[best],
            runner_up=runner, runner_up_score=runner_score)

    return Classification(
        doc_type=best, score=best_score, evidence=evidence[best],
        runner_up=runner, runner_up_score=runner_score,
        target_workflow=r.doc_types[best].get("target_workflow"))


def llm_fallback(f: ExtractedFile, subject: str, r: Rules) -> dict | None:
    """
    Suggest a document type for a file the deterministic rules could not place.

    Disabled unless LLM_CLASSIFIER_ENABLED=1 and a key is present, so the demo
    and the regression suite stay fully deterministic. The output is advisory:
    it is written onto the exception as a suggested_action for the reviewer,
    and it never raises a held file to uploaded on its own.
    """
    if os.environ.get("LLM_CLASSIFIER_ENABLED") != "1":
        return None
    api_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return None
    try:
        import json
        import urllib.request

        known = ", ".join(f"{k} ({v['label']})" for k, v in r.doc_types.items())
        prompt = (
            "You are classifying one financial document from a remittance email.\n"
            f"Known document types: {known}.\n"
            "Reply with STRICT JSON: {\"doc_type\": <one of the keys or \"unknown\">, "
            "\"confidence\": <0-1>, \"reason\": <one sentence>}.\n\n"
            f"Filename: {f.basename}\nEmail subject: {subject}\n"
            f"First 1500 characters:\n{(f.text or '')[:1500]}"
        )
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps({
                "model": os.environ.get("LLM_CLASSIFIER_MODEL", "claude-sonnet-4-5"),
                "max_tokens": 300,
                "messages": [{"role": "user", "content": prompt}],
            }).encode(),
            headers={"content-type": "application/json", "x-api-key": api_key,
                     "anthropic-version": "2023-06-01"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read())
        text = "".join(b.get("text", "") for b in body.get("content", []))
        m = re.search(r"\{.*\}", text, re.DOTALL)
        return json.loads(m.group(0)) if m else None
    except Exception:
        return None       # advisory only — never fail ingestion because of it
