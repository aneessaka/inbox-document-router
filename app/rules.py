"""Rules loader. The only place that reads config/rules.yaml."""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from typing import Any

import yaml

from . import config_schema as schema

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# One deployment = one vertical directory under config/verticals/. Everything
# that differs between clients lives in there; nothing in app/ knows which one
# is loaded.
VERTICAL = os.environ.get("VERTICAL", "remittance")
# A deployment-level override for the rollout stage. Trusted, because setting an
# environment variable means you control the process — unlike a request
# parameter, which anyone who can reach the port controls.
ROLLOUT_MODE_ENV = os.environ.get("ROLLOUT_MODE", "").strip()
_VDIR = os.path.join(ROOT, "config", "verticals", VERTICAL)
RULES_PATH = os.environ.get("RULES_PATH", os.path.join(_VDIR, "rules.yaml"))
MAP_PATH = os.environ.get("ROUTING_MAP_PATH", os.path.join(_VDIR, "routing_map.csv"))

_lock = threading.Lock()
_cache: "Rules | None" = None


RulesError = schema.RulesError
VALID_MODES = schema.VALID_MODES


@dataclass
class Rules:
    raw: dict[str, Any]
    mtime: float

    # -- convenience accessors ------------------------------------------
    @property
    def version(self) -> int:
        return int(self.raw.get("version", 0))

    @property
    def intake(self) -> dict:
        return self.raw["intake"]

    @property
    def ignore(self) -> dict:
        return self.raw["ignore"]

    @property
    def archives(self) -> dict:
        return self.raw["archives"]

    @property
    def doc_types(self) -> dict:
        return self.raw["doc_types"]

    @property
    def redundancy(self) -> dict:
        return self.raw.get("redundancy") or {}

    @property
    def identifier(self) -> dict:
        return self.raw["identifier"]

    @property
    def label(self) -> str:
        """What this deployment calls the thing it routes on."""
        return self.raw["identifier"].get("label", "identifier")

    @property
    def account_label(self) -> str:
        return self.raw["identifier"].get("account_label", "account")

    @property
    def vertical(self) -> str:
        return self.raw.get("vertical", VERTICAL)

    @property
    def statement_ref(self) -> dict:
        return self.raw.get("statement_ref", {"strategies": []})

    @property
    def guardrails(self) -> dict:
        return self.raw["guardrails"]

    @property
    def reliability(self) -> dict:
        return self.raw.get("reliability") or {}

    @property
    def rollout(self) -> dict:
        cfg = dict(self.raw["rollout"])
        if ROLLOUT_MODE_ENV:
            if ROLLOUT_MODE_ENV not in schema.VALID_MODES:
                raise RulesError(
                    f"ROLLOUT_MODE={ROLLOUT_MODE_ENV!r} is not one of "
                    f"{sorted(schema.VALID_MODES)}")
            cfg["mode"] = ROLLOUT_MODE_ENV
        return cfg

    @property
    def notifications(self) -> dict:
        return self.raw.get("notifications") or {}


def _validate(raw: dict) -> None:
    """Delegates to the config contract in config_schema."""
    schema.validate(raw)


def load(force: bool = False) -> Rules:
    global _cache
    with _lock:
        mtime = os.path.getmtime(RULES_PATH)
        if _cache is None or force or mtime != _cache.mtime:
            with open(RULES_PATH, encoding="utf-8") as fh:
                raw = yaml.safe_load(fh)
            _validate(raw)
            _cache = Rules(raw=raw, mtime=mtime)
        return _cache


def compile_flags(spec: dict) -> int:
    flags = 0
    if spec.get("multiline"):
        flags |= re.MULTILINE
    if spec.get("dotall"):
        flags |= re.DOTALL
    return flags
