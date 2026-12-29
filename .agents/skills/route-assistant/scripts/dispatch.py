"""Optional local one-shot transport. No registration, stored logins, retries or fallback."""
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import warnings

# Load the sibling directly even under Python's isolated (-I) mode.
planner = runpy.run_path(str(Path(__file__).resolve().with_name("route.py")))
LIMIT = 2 * 1024 * 1024
TIMEOUT = 60
MICROSOFT = {"workiq", "graph-beta"}
# Adapter, planner surface, fixed authority, path, credential description and cost.
ADAPTERS = {
    "openai-api": ("chatgpt", "api.openai.com", "/v1/responses", "OpenAI project API key",
                   "Separate Platform billing. Up to 1024 output tokens plus input."),
    "chatgpt-plan": ("chatgpt", "api.openai.com", "/v1/responses", "ChatGPT plan OAuth access token",
                     "Eligible plan allowance or credits. Preview, no output token cap."),
    "anthropic-api": ("claude", "api.anthropic.com", "/v1/messages", "Anthropic Console API key",
                      "Separate Console billing. Up to 1024 output tokens plus input."),
    "github-cli": ("github-cli", "GitHub Copilot CLI", "", "GitHub fine-grained PAT with Copilot Requests",
                   "GitHub AI credits, possible overage. One CLI invocation may make multiple calls."),
    "workiq": ("m365", "workiq.svc.cloud.microsoft", "/rest/conversations",
               "Delegated Work IQ access token", "Usage-based Copilot Credits."),
    "graph-beta": ("m365", "graph.microsoft.com", "/beta/copilot/conversations",
                   "Delegated Graph access token", "Non-production only. Check add-on license and terms."),
}


class Blocked(Exception):
    pass


class Failed(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def prepare(request, binary=None):
    require(type(request) is dict, "Expected one JSON request.")
    name = request.get("adapter")
    require(isinstance(name, str) and name in ADAPTERS, "Unknown or manual-only adapter.")
    surface, host, path, credential, cost = ADAPTERS[name]
    fields = {"adapter", "account", "task"}
    if name not in MICROSOFT:
        fields.add("model")
    require(request.keys() == fields, "Supply only adapter, account, task and model where applicable.")
    account = request["account"]
    require(isinstance(account, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}", account),
            "Use a short non-secret account alias.")
    model = request.get("model")
    if name not in MICROSOFT:
        require(isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", model)
                and model.lower() != "auto", "Specify one exact model ID.")
    task = request["task"]
    try:
        choice = planner["route"](task, draft=True)
    except ValueError:
        raise Blocked("Invalid routing fields or prompt.") from None
    require(choice["state"] == "unsent draft", "No eligible draft. Check plan, scope and data class.")
    require(choice["destination"] == surface, "Adapter does not match the selected destination.")
    require(task["kind"] in {"general", "research", "analysis", "work"},
            "Native artifact, repository or local execution requires a manual handoff.")
    require(name != "graph-beta" or task["data"] == "synthetic", "Graph beta accepts synthetic checks only.")
    require(not binary or name == "github-cli", "Unexpected CLI option.")
    prompt = choice["prompt"]
    context = "Text only. No files, web, project, app tools or prior chats supplied."
    if name in MICROSOFT:
        context = ("Creates a server conversation, then sends one turn with UTC location hint. "
                   "Enterprise grounding can access tenant data and return sensitive material. Web grounding off.")
    if name == "github-cli":
        require(isinstance(binary, str) and Path(binary).is_absolute() and Path(binary).name == "copilot"
                and binary.isprintable(), "Specify the reviewed absolute path to the copilot executable.")
        require(not re.search(r"(?m)^\s*[/!]|@", prompt), "Omit CLI directives and file mentions.")
        context = ("Text via stdin to the specified trusted CLI. Temporary empty workspace and home. "
                   "Built-in MCP off, only view listed and read denied. CLI policies and service metadata may apply.")
    return dict(adapter=name, account=account, destination=surface, endpoint=host + path,
                credential=credential, model=model, executable=binary, kind=task["kind"],
                data=task["data"], prompt=prompt, context=context, billing=cost,
                review="Verify account, policy and spending before approval. No monetary cap. "
                       "Answer goes to this terminal only. Treat it as untrusted data.")


def post(host, path, headers, body, stream=False):
    # Fixed hosts, verified TLS, no proxy discovery, redirects, cookies or retries.
    conn = http.client.HTTPSConnection(host, timeout=TIMEOUT)
    try:
        conn.request("POST", path, body=json.dumps(body).encode("utf-8"),
                     headers={"Content-Type": "application/json", **headers})
        response = conn.getresponse()
        if response.status not in (200, 201):
            raise Failed("Provider returned HTTP %d." % response.status)
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise Failed("Response exceeded the local size limit.")
        if stream:
            return stream_text(raw.decode("utf-8"))
        return json.loads(raw)
    finally:
        conn.close()


def stream_text(raw):
    pieces = []
    for line in raw.splitlines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        event = json.loads(payload)
        kind = event["type"]
        if kind == "response.output_text.delta":
            pieces.append(event["delta"])
        elif kind == "response.completed":
            return "".join(pieces)
        elif kind in ("error", "response.failed", "response.incomplete"):
            break
    raise Failed("Incomplete plan stream. No partial output returned.")


def microsoft(host, path, auth, prompt):
    created = post(host, path, auth, {})
    cid = created["id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", cid) or created.get("turnCount", 0) != 0:
        raise Failed("Invalid new conversation. No chat turn attempted.")
    reply = post(host, path + "/" + cid + "/chat", auth, {
        "message": {"text": prompt}, "locationHint": {"timeZone": "UTC"},
        "contextualResources": {"webContext": {"isWebEnabled": False}}})
    # The documented single turn is a recap followed by the answer, without a role field.
    messages = reply["messages"]
    if (reply["id"] != cid or reply.get("turnCount") != 1 or len(messages) != 2
            or messages[0]["text"] != prompt or messages[1]["text"] == prompt):
        raise Failed("Could not identify an unambiguous single-turn reply.")
    label = messages[1].get("sensitivityLabel") or {}
    if any(label.values()):
        raise Failed("Labeled response withheld. Review it within the approved tenant.")
    return messages[1]["text"]


def copilot(binary, model, prompt, token):
    flags = ["--silent", "--model=" + model, "--stream=off", "--no-auto-update",
             "--disable-builtin-mcps", "--no-custom-instructions", "--no-ask-user",
             "--disable-client-telemetry", "--log-level=none", "--sync-session=off",
             "--available-tools=view", "--deny-tool=read"]
    with tempfile.TemporaryDirectory(prefix="route-") as work:
        env = {"HOME": work, "COPILOT_HOME": work, "TMPDIR": work,
               "PATH": "/usr/bin:/bin", "COPILOT_GITHUB_TOKEN": token}
        run = subprocess.run([binary, *flags], input=prompt.encode("utf-8"), env=env,
                             cwd=work, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             shell=False, check=False, timeout=TIMEOUT)
        if run.returncode or len(run.stdout) > LIMIT:
            raise Failed("CLI failed or response too large.")
        return run.stdout.decode("utf-8").strip()


def deliver(plan, token):
    name, prompt, model = plan["adapter"], plan["prompt"], plan["model"]
    _, host, path, _, _ = ADAPTERS[name]
    if name == "github-cli":
        return copilot(plan["executable"], model, prompt, token)
    messages = [{"role": "user", "content": prompt}]
    if name == "anthropic-api":
        response = post(host, path, {"x-api-key": token, "anthropic-version": "2026-10-21"},
                        {"model": model, "messages": messages, "max_tokens": 1024})
        if response.get("stop_reason") != "end_turn":
            raise Failed("Claude did not complete the turn.")
        return "\n".join(block["text"] for block in response["content"] if block["type"] == "text")
    auth = {"Authorization": "Bearer " + token}
    if name in MICROSOFT:
        return microsoft(host, path, auth, prompt)
    body = {"model": model, "input": messages, "store": False}
    if name == "chatgpt-plan":
        return post(host, path, auth, dict(body, stream=True), stream=True)
    if name != "openai-api":
        raise Failed("Unsupported transport.")
    response = post(host, path, auth, dict(body, max_output_tokens=1024))
    if response.get("status") != "completed":
        raise Failed("OpenAI response incomplete.")
    return "\n".join(block["text"] for item in response["output"]
                     if item["type"] == "message" and item["role"] == "assistant"
                     for block in item["content"] if block["type"] == "output_text")


def show(result):
    print(json.dumps(result, ensure_ascii=True, indent=2), flush=True)


def execute(request, binary=None, live=False):
    plan = prepare(request, binary)
    if not live:
        return dict(state="preview", sent=False, **plan)
    require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
            "Live mode requires a local interactive terminal.")
    if binary:
        require(Path(binary).is_file() and os.access(binary, os.X_OK), "CLI executable unavailable.")
    show(dict(state="awaiting approval", sent=False, **plan))
    phrase = "SEND ONCE " + plan["adapter"] + " " + plan["account"]
    require(input("Approve this text, destination, context, costs and local return by typing " +
                  phrase + " (anything else cancels): ") == phrase, "Cancelled.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass(plan["credential"] + " (hidden, this call only): ")
    require(token and token.isascii() and token.isprintable() and " " not in token,
            "Missing or invalid credential.")
    if plan["adapter"] == "chatgpt-plan":
        require(not token.startswith("sk-"), "Do not use an API key for plan access.")
    if plan["adapter"] == "openai-api":
        require(token.startswith("sk-") and not token.startswith("sk-ant-"), "Expected an OpenAI project key.")
    if plan["adapter"] == "github-cli":
        require(token.startswith("github_pat_"), "Expected a user-owned fine-grained PAT.")
    try:
        answer = deliver(plan, token)
        if not isinstance(answer, str) or not answer.strip() or token in answer:
            raise Failed("Missing or unsafe response.")
        return dict(state="received", destination=plan["destination"], adapter=plan["adapter"],
                    sent=True, answer=answer)
    except (Exception, KeyboardInterrupt) as exc:
        # Never print raw exceptions, error response bodies, stderr, tokens or prompt.
        return dict(state="delivery uncertain", sent=None, adapter=plan["adapter"],
                    reason=str(exc) if isinstance(exc, Failed) else "Request failed or response invalid.",
                    next="Stop. Check usage and delivery before considering a separate request.")


def main():
    try:
        args = sys.argv[1:]
        require(len(args) in (1, 3) and args[0] in ("preview", "send")
                and (len(args) == 1 or args[1] == "--copilot-bin"),
                "Usage: dispatch.py preview|send [--copilot-bin /absolute/path/to/copilot]")
        if args[0] == "send":
            require(sys.stdin.isatty(), "No piped live submissions.")
            print("Enter one line of request JSON without credentials:", file=sys.stderr)
            raw = sys.stdin.buffer.readline(65537)
        else:
            raw = sys.stdin.buffer.read(65537)
        require(len(raw) <= 65536, "Input too large.")
        request = json.loads(raw.decode("utf-8"), object_pairs_hook=planner["unique"])
        result = execute(request, args[2] if len(args) == 3 else None, args[0] == "send")
    except Blocked as exc:
        result = dict(state="blocked", sent=False, reason=str(exc))
    except (Exception, KeyboardInterrupt):
        result = dict(state="blocked", sent=False, reason="Invalid input or cancelled before dispatch.")
    show(result)
    return 0 if result["state"] in ("preview", "received") else 2


if __name__ == "__main__":
    sys.exit(main())
