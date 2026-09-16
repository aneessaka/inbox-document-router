"""
Builds the operations signals the workflow layer applies.

The service decides WHAT should happen to the Gmail thread and whether Slack
should be told; n8n just carries it out. That keeps the notification policy in
rules.yaml with everything else instead of inside a node.
"""
from __future__ import annotations

from .pipeline import EmailOutcome
from .rules import Rules


def build(outcome: EmailOutcome, r: Rules) -> dict:
    labels = r.notifications.get("gmail_labels", {})
    slack_cfg = r.notifications.get("slack", {})
    counts = outcome.counts()

    label = labels.get(outcome.status)
    if outcome.status in ("duplicate", "rejected"):
        label = labels.get("processed") if outcome.status == "duplicate" else labels.get("held")

    notify_on = set(slack_cfg.get("notify_on", []))
    should_slack = outcome.status in notify_on or (
        outcome.status == "rejected" and "held" in notify_on)

    held = [f for f in outcome.files if f.decision in ("held", "failed")]
    lines = [f"*Remittance ingestion — {outcome.status.upper()}*",
             f"Subject: {outcome.message_id}"]
    if held:
        lines.append(f"{len(held)} item(s) need review:")
        for f in held[:8]:
            lines.append(f"  • `{f.file.display_path}` — {f.exception_kind or f.decision}: {f.reason[:160]}")
        if len(held) > 8:
            lines.append(f"  … and {len(held) - 8} more")

    return {
        "gmail": {
            "add_labels": [label] if label else [],
            "mark_read": outcome.status in ("processed", "duplicate"),
        },
        "slack": {
            "send": bool(should_slack),
            "channel": slack_cfg.get("channel", "#ops"),
            "text": "\n".join(lines),
        },
        "counts": counts,
        "status": outcome.status,
    }
