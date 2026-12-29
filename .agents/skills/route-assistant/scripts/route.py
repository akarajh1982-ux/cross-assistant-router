"""Offline, single-destination planner. Reads one JSON object on stdin, writes stdout only."""
import json
import sys

# Values identify product surfaces, never account IDs or sessions.
SURFACES = {
    "chatgpt": ("ChatGPT", "https://chatgpt.com/", "Confirm plan, selected tools and usage remaining."),
    "codex": ("Codex", "Codex in the intended project", "Check workspace, billing mode, file and shell permissions."),
    "claude": ("Claude", "Claude Desktop or https://claude.ai/", "Confirm workspace, enabled features and usage remaining."),
    "claude-code": ("Claude Code", "Claude Code in the intended project", "Check account, billing mode, file and shell permissions."),
    "github-cli": ("GitHub Copilot CLI", "Copilot CLI in the intended project", "Check GitHub identity, AI credits, project scope and tool permissions."),
    "github": ("GitHub Copilot", "https://github.com/copilot", "Confirm GitHub identity, seat, policy, repository scope and AI credits."),
    "m365": ("Microsoft 365 Copilot", "Work or school Copilot Chat", "Check tenant, work grounding, license and metered agents."),
    "personal": ("Microsoft Copilot (personal)", "Personal Copilot app", "Check personal profile and plan limits. Exclude organization data."),
}

# A fit is a documented workflow, not a model-quality ranking.
FITS = {
    "research": ("chatgpt", "Deep research can produce a source-linked report.",
                 "https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt"),
    "analysis": ("chatgpt", "Data analysis supports file-based calculations and charts.",
                 "https://help.openai.com/en/articles/8437071-data-analysis-with-chatgpt"),
    "artifact": ("claude", "Claude Artifacts provides an editable preview beside the chat.",
                 "https://support.claude.com/en/articles/17153992-what-are-artifacts-and-how-do-i-use-them"),
    "github": ("github", "GitHub Copilot Chat supports repository and pull request context.",
               "https://docs.github.com/en/copilot/how-tos/copilot-on-github/chat-with-copilot/chat-in-github"),
    "work": ("m365", "Licensed work grounding can use permitted Microsoft Graph content.",
             "https://learn.microsoft.com/en-us/copilot/plan/copilot-overview"),
}
CODE = {
    "github-cli": "https://docs.github.com/en/copilot/concepts/copilot-surfaces/copilot-cli",
    "codex": "https://developers.openai.com/codex/cli",
    "claude-code": "https://code.claude.com/docs/en/how-claude-code-works",
}
KINDS = set(FITS) | {"code", "general"}
# Native context is essential for these intents. Do not silently export it.
REQUIRED = {"artifact", "github", "work", "code"}


def status():
    return {"mode": "offline planner", "sent": False, "connections": [],
            "account_access": "Unverified. No credentials or sessions inspected.",
            "surfaces": {k: v[0] for k, v in SURFACES.items()}, "kinds": sorted(KINDS)}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    obj = {}
    for k, v in pairs:
        check(k not in obj, "Duplicate field.")
        obj[k] = v
    return obj


def route(data, draft=False):
    fields = {"kind", "current", "target", "allow", "data"}
    if draft:
        fields.add("prompt")
    check(isinstance(data, dict) and data.keys() <= fields, "Expected one object with documented fields.")
    kind = data.get("kind")
    check(isinstance(kind, str) and kind in KINDS, "Choose one documented kind.")
    for field in ("current", "target"):
        if field in data:
            value = data[field]
            check(isinstance(value, str) and (value in SURFACES or (field == "target" and value == "copilot")),
                  "Unknown surface.")
    allow = data.get("allow", list(SURFACES))
    check(isinstance(allow, list) and all(isinstance(s, str) and s in SURFACES for s in allow),
          "allow must be an array of known surfaces.")
    sensitivity = data.get("data", "unknown")
    check(sensitivity in ("unknown", "private", "secret", "public", "synthetic"), "Unknown data class.")
    target, current = data.get("target"), data.get("current")
    def hold(reason):
        return {"state": "hold", "destination": None, "sent": False,
                "access": "unverified", "reason": reason}

    if sensitivity == "secret":
        return hold("Omit credentials and secrets before routing.")
    if not allow:
        return hold("No destinations permitted.")
    if target == "copilot":
        return hold("Specify GitHub, Microsoft personal or Microsoft 365 work/school Copilot.")
    if target and target not in allow:
        return hold("Requested destination is excluded. Do not fall back.")
    if kind in FITS:
        choice, reason, source = FITS[kind]
        basis = "documented feature, conditional on access"
        if target and target != choice:
            if kind in REQUIRED:
                return hold("Override conflicts with the required native workflow. Clarify or rescope.")
            choice, reason, source = target, "User override. Verify equivalent tools or accept a text-only answer.", None
            basis = "preference only"
    else:
        compatible = set(allow) & (set(CODE) if kind == "code" else set(SURFACES))
        choice = target or (current if current in compatible else None)
        if not choice and len(compatible) == 1:
            choice = next(iter(compatible))
        if not choice:
            return hold("No unique fit. Specify one compatible destination or current host.")
        if choice not in compatible:
            return hold("Local project execution requires a compatible coding client. Clarify or rescope.")
        reason = ("Use the selected coding client's project tools." if kind == "code"
                  else "No demonstrated quality advantage for a general task.")
        source = CODE[choice] if kind == "code" else None
        basis = "user preference" if target else "current host or only eligible option"
    if choice not in allow:
        return hold("Feature match excluded. Clarify or specify a compatible override.")
    label, where, verify = SURFACES[choice]
    result = dict(state="recommendation", sent=False, access="unverified",
                  destination=choice, product=label, where=where,
                  reason=reason, basis=basis, evidence=source, override=bool(target),
                  verify=verify, next="Review account, data, context, tools and possible costs before use.")
    if sensitivity in ("unknown", "private"):
        result.update(state="review", next="Classify or sanitize first. No prompt prepared. Keep private context in its approved boundary.")
    elif draft:
        if "allow" not in data:
            return hold("Draft requires an explicit allow list. It grants no permission to send.")
        prompt = data.get("prompt")
        check(isinstance(prompt, str) and 0 < len(prompt) <= 4000 and prompt.strip(),
              "Supply a nonblank public or synthetic prompt of at most 4000 characters.")
        check(all(c in "\n\t" or c.isprintable() for c in prompt), "Remove control or hidden characters.")
        result.update(state="unsent draft", prompt=prompt,
                      next="Inspect the exact prompt and destination. Review separately before manual submission or optional local dispatch. No attachments included.")
    return result


def main():
    try:
        check(len(sys.argv) == 2 and sys.argv[1] in ("status", "plan", "draft"),
              "Usage: route.py status | plan | draft")
        action = sys.argv[1]
        if action == "status":
            result = status()
        else:
            raw = sys.stdin.buffer.read(65537)
            check(len(raw) <= 65536, "Input too large.")
            result = route(json.loads(raw.decode("utf-8"), object_pairs_hook=unique), action == "draft")
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        result = {"state": "invalid", "sent": False, "reason": "Invalid UTF-8 JSON."}
    except ValueError as error:
        result = {"state": "invalid", "sent": False, "reason": str(error)}
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 2 if result.get("state") == "invalid" else 0


if __name__ == "__main__":
    sys.exit(main())
