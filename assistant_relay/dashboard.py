"""Offline reports from turn metadata. Rendering never opens a usage store."""

from datetime import datetime
import json
from pathlib import Path

from .ledger import MAX_EVENTS, validate_event


NAMES = {"chatgpt": "ChatGPT", "claude": "Claude"}
STOPS = {
    "limit": ("Usage limit", "Check the provider’s allowance before starting again."),
    "rate_limit": ("Rate limit", "Check the request rate and provider status. A rate limit alone says nothing about remaining credits."),
    "billing": ("Billing issue", "Review funding, credit balance and spending limits."),
    "auth": ("Access issue", "Check account access, model permissions and expiry."),
    "unavailable": ("Service unavailable", "Check provider status before starting another session."),
    "truncated": ("Incomplete reply", "Try a shorter task in a new session."),
    "refused": ("Request declined", "Review the task and the provider’s content rules."),
    "rejected": ("Request rejected", "Check the selected model and account access."),
    "uncertain": ("Delivery uncertain", "Check provider usage. The request may have reached the service."),
    "withheld": ("Reply withheld", "The relay received a reply and held it back. Review the privacy rules."),
    "cancelled": ("Cancelled", "A new session requires fresh approval."),
    "context_limit": ("Text limit", "Shorten the task or choose fewer rounds."),
    "usage_cap": ("Local token limit", "The reported total reached 64,000 tokens. Check provider usage."),
    "storage": ("Storage issue", "Check local storage and compare the record with provider usage."),
    "blocked": ("Blocked", "Review the task, data permissions and account settings."),
}


def _groups(events, mode):
    if mode not in ("live", "manual", "demo"):
        raise ValueError("Unknown report mode.")
    groups = {}
    for count, event in enumerate(events, 1):
        row = validate_event(event)
        if row["mode"] != mode or count > MAX_EVENTS:
            raise ValueError("Invalid report scope or size.")
        session = groups.setdefault(row["session"], [])
        if (row["turn"] != len(session) + 1 or session and
                (row["rounds"] != session[0]["rounds"] or session[-1]["outcome"] != "completed")):
            raise ValueError("Invalid turn sequence.")
        session.append(row)
    if mode == "manual" and len(groups) > 1:
        raise ValueError("Manual reports cover a single session.")
    return list(groups.values())[::-1] if mode == "live" else list(groups.values())


def _when(timestamp):
    try:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, OverflowError):
        return "Time unavailable"


def _tokens(rows, key):
    if not rows:
        return "No requests"
    known = [row[key] for row in rows if row[key] is not None]
    if not known:
        return "Unknown"
    return f"{sum(known):,}" + (" + unknown" if len(known) < len(rows) else "")


def _usage(rows, mode):
    usage = []
    for provider, name in NAMES.items():
        selected = [row for row in rows if row["provider"] == provider
                    and (mode != "live" or row["attempted"])]
        count = len(selected)
        item = dict(name=name, count=count, chars=f"{sum(row['chars'] for row in selected):,}")
        if mode == "live":
            item["input"] = _tokens(selected, "input_tokens")
            item["output"] = _tokens(selected, "output_tokens")
        usage.append(item)
    return usage


def _detail(row, mode):
    outcome = row["outcome"]
    detail = dict(provider=NAMES[row["provider"]], outcome=outcome, chars=f"{row['chars']:,}",
                  status="Completed" if outcome == "completed" else STOPS[outcome][0])
    if mode == "live":
        detail.update(attempted=row["attempted"], time=_when(row["time"]))
        for key in ("input", "output"):
            value = row[key + "_tokens"]
            detail[key] = "Unknown" if value is None else f"{value:,}"
    return detail


def _summary(rows, mode):
    last = rows[-1]
    provider = NAMES[last["provider"]]
    planned = rows[0]["rounds"] * 2
    completed = sum(row["outcome"] == "completed" for row in rows)
    outcome = last["outcome"]
    if outcome != "completed":
        label, next_step = STOPS[outcome]
        title = f"{provider} reached a usage limit" if outcome == "limit" else f"{label} on turn {last['turn']}"
        if mode == "demo":
            next_step = ("The sequence stops here. No further turns run and the relay never switches billing routes.")
        elif mode == "live" and not last["attempted"]:
            next_step = "The relay stopped before sending this turn. " + next_step
    elif completed == planned:
        title, label = "All turns completed", "Completed"
        next_step = "Claude finished the review. The session ended after the planned rounds."
    else:
        title, label = "Incomplete record", "Incomplete"
        next_step = "No further turns were recorded. Check provider usage before starting again."
    if mode == "live":
        status = "Stopped" if outcome != "completed" else label
        choice = f"{_when(rows[0]['time'])} · {status} · {completed}/{planned}"
    elif outcome == "limit":
        choice = f"{provider} limit"
    else:
        choice = "All turns" if completed == planned else label
    return dict(choice=choice, title=title, next=next_step, completed=completed, planned=planned,
                attempts=sum(row["attempted"] for row in rows), stopped=outcome != "completed",
                usage=_usage(rows, mode), turns=[_detail(row, mode) for row in rows])


def _report(events, mode):
    groups = _groups(events, mode)
    return dict(mode=mode, sessions=[_summary(rows, mode) for rows in groups])


def terminal_summary(events, *, mode="live") -> str:
    """Summarize the latest recorded session, keeping missing usage distinct from zero."""
    reports = _report(events, mode)["sessions"]
    if not reports:
        return "No live activity recorded on this machine." if mode == "live" else "No turns recorded."
    report = reports[0]
    lines = []
    if mode == "live":
        unit = "session" if len(reports) == 1 else "sessions"
        lines.append(f"Live usage · {len(reports)} {unit} on this machine")
        lines.append(report["choice"])
        lines.append(f"{report['attempts']} of {report['planned']} requests attempted")
    else:
        lines.append("Simulation" if mode == "demo" else "Manual handoff")
        lines.append(f"{report['completed']} of {report['planned']} turns completed")
    lines.append(report["title"])
    for usage in report["usage"]:
        line = f"{usage['name']} · {usage['count']} "
        if mode == "live":
            line += "request" if usage["count"] == 1 else "requests"
            if usage["count"]:
                line += f" · {usage['input']} input tokens · {usage['output']} output tokens"
        else:
            line += "turn" if usage["count"] == 1 else "turns"
        lines.append(line + f" · {usage['chars']} prompt characters")
    lines.append(report["next"])
    if mode == "live":
        lines.append("Provider counters only. Check your accounts for charges and balances.")
    return "\n".join(lines)


def render_dashboard(events, *, mode="live", interrupted=False) -> str:
    """Return a standalone, offline HTML document containing only validated facts."""
    if type(interrupted) is not bool or (interrupted and mode != "live"):
        raise ValueError("An interruption warning requires live history.")
    report = _report(events, mode)
    report["interrupted"] = interrupted
    template = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
    payload = json.dumps(report, ensure_ascii=True, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return template.replace("{{REPORT}}", payload)
