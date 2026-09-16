"""
The config contract.

Two rules govern everything here:

  1. **A key that exists must do something.** If the engine does not read a
     value, it does not belong in the file. A client who sets
     `on_unmapped_identifier: auto_create` and sees no change has been lied to,
     and the moment they discover it the whole "rules you can read and trust"
     story is gone.
  2. **An unknown or unsupported value is an error at load, not a surprise at
     runtime.** A typo in a key name, a confidence written as 98 instead of
     0.98, a mode this build does not implement — all rejected before the
     service accepts a single email.

So this module enumerates every permitted key and every permitted value, and
`validate()` rejects anything else. It is deliberately strict and deliberately
boring.
"""
from __future__ import annotations

import re
from typing import Any

# --------------------------------------------------------------------------
# Permitted keys, per section. Anything not listed is rejected.
# --------------------------------------------------------------------------
TOP_LEVEL = {
    "version", "vertical", "source_profile", "intake", "ignore", "archives",
    "doc_types", "redundancy", "identifier", "statement_ref", "guardrails",
    "destination", "reliability", "rollout", "notifications",
}

REQUIRED_SECTIONS = ["intake", "ignore", "archives", "doc_types", "identifier",
                     "guardrails", "rollout"]

SECTION_KEYS: dict[str, set[str]] = {
    "intake": {"allowed_senders", "allowed_sender_domains",
               "unlisted_sender_from_allowed_domain", "reject_unknown_senders"},
    "ignore": {"filename_patterns", "extensions", "max_bytes", "min_bytes",
               "min_bytes_ignores_known_types"},
    "archives": {"extensions", "recurse", "max_depth", "max_members",
                 "max_uncompressed_bytes", "on_password_protected", "on_corrupt"},
    "redundancy": {"enabled", "group_by", "prefer_extension_order", "keep",
                   "hold_on_value_mismatch", "total_strategies"},
    "identifier": {"name", "label", "account_label", "normalise", "strategies"},
    "statement_ref": {"strategies"},
    "guardrails": {"min_identifier_confidence", "min_classification_score",
                   "on_conflicting_identifiers", "on_unmapped_identifier",
                   "on_inactive_account", "on_unknown_doc_type", "on_corrupt_file",
                   "on_upload_failure", "on_ambiguous_doc_type"},
    "reliability": {"upload_retries", "retry_backoff_seconds", "upload_timeout_seconds"},
    "rollout": {"mode", "pilot_accounts"},
    "notifications": {"gmail_labels", "slack"},
}

DOC_TYPE_KEYS = {"label", "target_workflow", "extensions", "signals", "min_score"}
SIGNAL_SOURCES = {"filename", "content", "subject"}
STRATEGY_KEYS = {"id", "source", "pattern", "columns", "confidence", "multiline",
                 "dotall", "aggregate"}
IDENTIFIER_SOURCES = {"filename", "subject", "content", "body", "csv"}
NORMALISE_KEYS = {"upper", "lower", "strip_chars", "pattern", "output_format"}
GROUP_FIELDS = {"doc_type", "identifier", "account", "statement_ref", "extension"}

# --------------------------------------------------------------------------
# Permitted VALUES, for every option the engine branches on. If this build
# does not implement a behaviour, its value is not listed — so asking for it
# is a config error rather than a silently ignored line.
# --------------------------------------------------------------------------
ENUMS: dict[str, set[str]] = {
    "intake.unlisted_sender_from_allowed_domain": {"flag_and_process", "reject"},
    "archives.on_password_protected": {"hold_for_review"},
    "archives.on_corrupt": {"hold_for_review"},
    "guardrails.on_conflicting_identifiers": {"hold_for_review"},
    "guardrails.on_unmapped_identifier": {"hold_for_review"},
    "guardrails.on_inactive_account": {"hold_for_review"},
    "guardrails.on_unknown_doc_type": {"hold_for_review"},
    "guardrails.on_ambiguous_doc_type": {"hold_for_review", "take_highest"},
    "guardrails.on_corrupt_file": {"hold_for_review"},
    "guardrails.on_upload_failure": {"retry_then_hold"},
    "rollout.mode": {"corpus", "shadow", "pilot", "live"},
}

VALID_MODES = ENUMS["rollout.mode"]
DESTINATION_TYPES = {"rest_api", "folder", "s3", "gdrive", "webhook"}


class RulesError(ValueError):
    pass


def _unknown(section: str, got, allowed: set[str]) -> None:
    if not isinstance(got, dict):
        raise RulesError(f"{section} must be a mapping, got {type(got).__name__}")
    extra = sorted(set(got) - allowed)
    if extra:
        raise RulesError(
            f"{section} contains key(s) this build does not implement: {extra}. "
            f"Supported: {sorted(allowed)}. Remove them — a key that does nothing "
            f"is worse than no key.")


def _enum(path: str, value) -> None:
    allowed = ENUMS.get(path)
    if allowed is None or value is None:
        return
    if value not in allowed:
        raise RulesError(
            f"{path}: {value!r} is not implemented by this build. Supported: {sorted(allowed)}")


def _number(path: str, value, lo: float | None = None, hi: float | None = None,
            required: bool = True) -> None:
    if value is None:
        if required:
            raise RulesError(f"{path} is required")
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RulesError(f"{path} must be a number, got {value!r}")
    if lo is not None and value < lo:
        raise RulesError(f"{path} must be >= {lo}, got {value}")
    if hi is not None and value > hi:
        raise RulesError(f"{path} must be <= {hi}, got {value}")


def _regex(path: str, pattern: str) -> re.Pattern:
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise RulesError(f"invalid regex at {path}: {pattern!r} ({exc})") from exc


def _extensions(path: str, values) -> None:
    if values is None:
        return
    if not isinstance(values, list):
        raise RulesError(f"{path} must be a list")
    bad = [v for v in values if not (isinstance(v, str) and v.startswith("."))]
    if bad:
        raise RulesError(f"{path}: extensions must start with a dot, got {bad}")


def _strategies(path: str, strategies, *, need_confidence: bool) -> None:
    if not isinstance(strategies, list) or not strategies:
        raise RulesError(f"{path} must be a non-empty list")
    seen: set[str] = set()
    for i, st in enumerate(strategies):
        here = f"{path}[{i}]"
        if not isinstance(st, dict):
            raise RulesError(f"{here} must be a mapping")
        _unknown(here, st, STRATEGY_KEYS)
        sid = st.get("id")
        if not sid:
            raise RulesError(f"{here} has no id")
        if sid in seen:
            raise RulesError(f"{path}: duplicate strategy id {sid!r}")
        seen.add(sid)

        source = st.get("source")
        if source not in IDENTIFIER_SOURCES:
            raise RulesError(
                f"{here}.source {source!r} is not one of {sorted(IDENTIFIER_SOURCES)}")
        if source == "csv":
            if not st.get("columns"):
                raise RulesError(f"{here} uses source 'csv' but lists no columns")
        else:
            if not st.get("pattern"):
                raise RulesError(f"{here} has no pattern")
            rx = _regex(f"{here}.pattern", st["pattern"])
            if rx.groups < 1:
                raise RulesError(
                    f"{here}.pattern has no capture group — the engine reads group 1")

        if need_confidence:
            conf = st.get("confidence")
            if conf is None:
                raise RulesError(f"{here} has no confidence")
            # 98 instead of 0.98 would sail past every threshold in the file.
            _number(f"{here}.confidence", conf, lo=0.0, hi=1.0)


def validate(raw: Any) -> None:
    """Raise RulesError on anything this build cannot honour exactly."""
    if not isinstance(raw, dict):
        raise RulesError("rules file must contain a mapping at the top level")

    _unknown("rules", raw, TOP_LEVEL)
    missing = [k for k in REQUIRED_SECTIONS if k not in raw]
    if missing:
        raise RulesError(f"rules file is missing required section(s): {missing}")

    for name, allowed in SECTION_KEYS.items():
        if name in raw:
            _unknown(name, raw[name], allowed)

    # ---- intake ----------------------------------------------------------
    intake = raw["intake"]
    if not (intake.get("allowed_senders") or intake.get("allowed_sender_domains")):
        raise RulesError("intake lists neither allowed_senders nor allowed_sender_domains")
    _enum("intake.unlisted_sender_from_allowed_domain",
          intake.get("unlisted_sender_from_allowed_domain"))

    # ---- ignore ----------------------------------------------------------
    ig = raw["ignore"]
    for i, pat in enumerate(ig.get("filename_patterns") or []):
        _regex(f"ignore.filename_patterns[{i}]", pat)
    _extensions("ignore.extensions", ig.get("extensions"))
    _number("ignore.max_bytes", ig.get("max_bytes"), lo=1, required=False)
    _number("ignore.min_bytes", ig.get("min_bytes"), lo=0, required=False)

    # ---- archives --------------------------------------------------------
    ar = raw["archives"]
    _extensions("archives.extensions", ar.get("extensions"))
    _number("archives.max_depth", ar.get("max_depth"), lo=1, required=False)
    _number("archives.max_members", ar.get("max_members"), lo=1, required=False)
    _number("archives.max_uncompressed_bytes", ar.get("max_uncompressed_bytes"),
            lo=1, required=False)
    _enum("archives.on_password_protected", ar.get("on_password_protected"))
    _enum("archives.on_corrupt", ar.get("on_corrupt"))

    # ---- doc types -------------------------------------------------------
    doc_types = raw["doc_types"]
    if not isinstance(doc_types, dict) or not doc_types:
        raise RulesError("doc_types is empty — nothing could ever be classified")
    for name, spec in doc_types.items():
        here = f"doc_types.{name}"
        _unknown(here, spec, DOC_TYPE_KEYS)
        if not spec.get("target_workflow"):
            raise RulesError(f"{here} has no target_workflow")
        _extensions(f"{here}.extensions", spec.get("extensions"))
        _number(f"{here}.min_score", spec.get("min_score"), lo=0, required=False)
        signals = spec.get("signals") or {}
        if not isinstance(signals, dict) or not signals:
            raise RulesError(f"{here}.signals is empty — this type can never match")
        extra = sorted(set(signals) - SIGNAL_SOURCES)
        if extra:
            raise RulesError(f"{here}.signals has unknown source(s) {extra}; "
                             f"supported: {sorted(SIGNAL_SOURCES)}")
        for source, sigs in signals.items():
            for i, sig in enumerate(sigs or []):
                sig_here = f"{here}.signals.{source}[{i}]"
                if not isinstance(sig, dict) or "pattern" not in sig:
                    raise RulesError(f"{sig_here} has no pattern")
                _regex(f"{sig_here}.pattern", sig["pattern"])
                # A missing weight used to raise KeyError once per email.
                _number(f"{sig_here}.weight", sig.get("weight"), lo=0)

    # ---- identifier ------------------------------------------------------
    ident = raw["identifier"]
    _unknown("identifier.normalise", ident.get("normalise") or {}, NORMALISE_KEYS)
    norm = ident.get("normalise") or {}
    if norm.get("pattern"):
        rx = _regex("identifier.normalise.pattern", norm["pattern"])
        fmt = norm.get("output_format", "")
        needed = len(re.findall(r"\{(\d+)\}", fmt))
        if needed and rx.groups < needed:
            raise RulesError(
                f"identifier.normalise.output_format {fmt!r} needs {needed} capture "
                f"group(s) but the pattern has {rx.groups}")
    _strategies("identifier.strategies", ident.get("strategies"), need_confidence=True)

    if "statement_ref" in raw:
        _strategies("statement_ref.strategies",
                    raw["statement_ref"].get("strategies"), need_confidence=False)

    # ---- redundancy ------------------------------------------------------
    red = raw.get("redundancy") or {}
    if red.get("enabled", True) and red:
        keys = red.get("group_by") or []
        if not keys:
            raise RulesError("redundancy is enabled but group_by is empty")
        unknown = [k for k in keys if k not in GROUP_FIELDS]
        if unknown:
            raise RulesError(
                f"redundancy.group_by contains unknown field(s) {unknown}; allowed: "
                f"{sorted(GROUP_FIELDS)}. A typo here would silently disable "
                "duplicate-version detection, so it is rejected at load.")
        _extensions("redundancy.prefer_extension_order", red.get("prefer_extension_order"))
        _number("redundancy.keep", red.get("keep"), lo=1, required=False)
        if red.get("hold_on_value_mismatch") and not red.get("total_strategies"):
            raise RulesError(
                "redundancy.hold_on_value_mismatch is true but no total_strategies are "
                "defined, so no total can ever be read and the guard would never fire. "
                "Add total_strategies, or set hold_on_value_mismatch: false.")
        if red.get("total_strategies"):
            _strategies("redundancy.total_strategies", red["total_strategies"],
                        need_confidence=False)

    # ---- guardrails ------------------------------------------------------
    g = raw["guardrails"]
    _number("guardrails.min_identifier_confidence", g.get("min_identifier_confidence"),
            lo=0.0, hi=1.0)
    _number("guardrails.min_classification_score", g.get("min_classification_score"),
            lo=0, required=False)
    for key in ("on_conflicting_identifiers", "on_unmapped_identifier",
                "on_inactive_account", "on_unknown_doc_type", "on_ambiguous_doc_type",
                "on_corrupt_file", "on_upload_failure"):
        _enum(f"guardrails.{key}", g.get(key))

    # ---- destination -----------------------------------------------------
    dest = raw.get("destination") or {"type": "rest_api"}
    kind = dest.get("type", "rest_api")
    if kind not in DESTINATION_TYPES:
        raise RulesError(
            f"destination.type {kind!r} is unknown; available: {sorted(DESTINATION_TYPES)}")
    extra = sorted(set(dest) - {"type"} - DESTINATION_TYPES)
    if extra:
        raise RulesError(f"destination contains unknown key(s) {extra}")
    if kind not in dest:
        raise RulesError(f"destination.type is {kind!r} but there is no destination.{kind} block")

    # ---- reliability -----------------------------------------------------
    rel = raw.get("reliability") or {}
    _number("reliability.upload_retries", rel.get("upload_retries"), lo=1, required=False)
    _number("reliability.upload_timeout_seconds", rel.get("upload_timeout_seconds"),
            lo=1, required=False)
    backoff = rel.get("retry_backoff_seconds")
    if backoff is not None:
        if not isinstance(backoff, list) or not backoff:
            raise RulesError("reliability.retry_backoff_seconds must be a non-empty list")
        for i, v in enumerate(backoff):
            _number(f"reliability.retry_backoff_seconds[{i}]", v, lo=0)

    # ---- rollout ---------------------------------------------------------
    _enum("rollout.mode", raw["rollout"].get("mode"))
    if raw["rollout"].get("mode") == "pilot" and not raw["rollout"].get("pilot_accounts"):
        raise RulesError("rollout.mode is 'pilot' but pilot_accounts is empty — "
                         "nothing would ever be delivered")
