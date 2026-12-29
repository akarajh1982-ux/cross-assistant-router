"""Offline, single-destination planner. Reads one JSON object on stdin, writes stdout only."""
import json
import re
import sys

# Values identify product surfaces, never account IDs or sessions.
SURFACES = {
    "chatgpt": ("ChatGPT", "https://chatgpt.com/", "Confirm plan, selected tools and usage remaining."),
    "codex": ("Codex", "Codex in the intended project", "Check workspace, billing mode, file and shell permissions."),
    "claude": ("Claude", "Claude Desktop or https://claude.ai/", "Confirm workspace, enabled features and usage remaining."),
    "claude-code": ("Claude Code", "Claude Code in the intended project", "Check account, billing mode, file and shell permissions."),
    "copilot": ("Copilot", "Manual handoff only", "Check feature fit yourself. No account access or automatic delivery."),
}

# A fit is a documented workflow, not a model-quality ranking.
FITS = {
    "research": ("chatgpt", "Deep research can produce a source-linked report.",
                 "https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt"),
    "analysis": ("chatgpt", "Data analysis supports file-based calculations and charts.",
                 "https://help.openai.com/en/articles/8437071-data-analysis-with-chatgpt"),
    "artifact": ("claude", "Claude Artifacts provides an editable preview beside the chat.",
                 "https://support.claude.com/en/articles/17153992-what-are-artifacts-and-how-do-i-use-them"),
    "github": ("copilot", "Some interfaces support repository and pull request context. Check availability manually.",
               "https://docs.github.com/en/copilot/how-tos/copilot-on-github/chat-with-copilot/chat-in-github"),
    "work": ("copilot", "Some interfaces support work context. Check availability manually.",
             "https://learn.microsoft.com/en-us/copilot/plan/copilot-overview"),
}
CODE = {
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


def resembles_secret(value):
    # Best effort only. The caller must still classify and sanitize text.
    return bool(re.search(
        r"(?i)(?:\b(?:sk-|github_pat_|gh[pousr]_)[a-z0-9_-]{12,}|"
        r"\bBearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY|"
        r"\beyJ[\w-]+\.[\w-]+\.[\w-]+|"
        r"(?:access_token|refresh_token|id_token|code_verifier|api[_-]?key)[\"']?\s*[:=]|"
        r"[?&](?:code|state|id_token_hint)=)", value))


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
            check(isinstance(value, str) and value in SURFACES,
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
    if choice == "copilot":
        result.update(manual_only=True, next="Manual only. Keep context in its approved environment.")
    if sensitivity in ("unknown", "private"):
        result.update(state="review", next="Classify or sanitize first. No prompt prepared. Keep private context in its approved boundary.")
    elif draft:
        if "allow" not in data:
            return hold("Draft requires an explicit allow list. It grants no permission to send.")
        prompt = data.get("prompt")
        check(isinstance(prompt, str) and 0 < len(prompt) <= 4000 and prompt.strip(),
              "Supply a nonblank public or synthetic prompt of at most 4000 characters.")
        check(all(c in "\n\t" or c.isprintable() for c in prompt), "Remove control or hidden characters.")
        if resembles_secret(prompt):
            return hold("Remove possible authentication material. No draft prepared.")
        result.update(state="unsent draft", prompt=prompt,
                      next="Manual only. Review the exact text before sharing. No attachments included."
                      if choice == "copilot" else "Review the text and destination separately before use. No attachments included.")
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
