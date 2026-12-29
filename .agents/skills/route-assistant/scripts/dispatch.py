"""Optional local one-shot transport. Saved ChatGPT access requires explicit selection. No retries or fallback."""
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import signal
import runpy
import stat
import time
import sys
import warnings

# Load the sibling directly even under Python's isolated (-I) mode.
planner = runpy.run_path(str(Path(__file__).resolve().with_name("route.py")))
LIMIT = 2 * 1024 * 1024
TIMEOUT = 60
# Adapter, planner surface, fixed authority, path, credential description and cost.
ADAPTERS = {
    "openai-api": ("chatgpt", "api.openai.com", "/v1/responses", "OpenAI project API key",
                   "Separate Platform billing. Up to 1024 output tokens plus input."),
    "chatgpt-plan": ("chatgpt", "api.openai.com", "/v1/responses", "ChatGPT plan OAuth access token",
                     "Eligible plan allowance or credits. Preview, no output token cap."),
    "anthropic-api": ("claude", "api.anthropic.com", "/v1/messages", "Anthropic Console API key",
                      "Separate Console billing. Up to 1024 output tokens plus input."),
}


class Blocked(Exception):
    pass


class Failed(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def prepare(request):
    require(type(request) is dict, "Expected one JSON request.")
    name = request.get("adapter")
    require(isinstance(name, str) and name in ADAPTERS, "Unknown or manual-only adapter.")
    surface, host, path, credential, cost = ADAPTERS[name]
    fields = {"adapter", "account", "task", "model"}
    require(request.keys() == fields, "Supply only adapter, account, task and model.")
    account = request["account"]
    require(isinstance(account, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}", account),
            "Use a short non-secret account alias.")
    model = request.get("model")
    require(isinstance(model, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", model)
            and model.lower() != "auto", "Specify one exact model ID.")
    task = request["task"]
    try:
        choice = planner["route"](task, draft=True)
    except ValueError:
        raise Blocked("Invalid routing fields or prompt.") from None
    require(choice["state"] == "unsent draft", "No eligible draft. Check plan, scope and data class.")
    require(choice["destination"] == surface, "Adapter does not match the selected destination.")
    require(task["kind"] in {"general", "research", "analysis"},
            "Native artifact, repository or local execution requires a manual handoff.")
    prompt = choice["prompt"]
    require(not any(planner["resembles_secret"](value) for value in (account, model)),
            "Remove possible authentication material before preview or submission.")
    context = "Text only. No files, web, project, app tools or prior chats supplied."
    return dict(adapter=name, account=account, destination=surface, endpoint=host + path,
                credential=credential, model=model, kind=task["kind"],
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
        if response.status != 200:
            raise Failed("Provider returned HTTP %d." % response.status)
        declared = response.getheader("Content-Length")
        if declared is not None and not re.fullmatch(r"[0-9]{1,12}", declared):
            raise Failed("Invalid response length.")
        if declared is not None and int(declared) > LIMIT:
            raise Failed("Response exceeded the local size limit.")
        raw = response.read(LIMIT + 1)
        if declared is not None and len(raw) != int(declared):
            raise Failed("Truncated response.")
        if len(raw) > LIMIT:
            raise Failed("Response exceeded the local size limit.")
        if stream:
            return stream_text(raw.decode("utf-8"))
        return json.loads(raw)
    finally:
        conn.close()


def stream_text(raw):
    pieces = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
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
            final = event.get("response", {})
            if final.get("status") != "completed" or final.get("error"):
                break
            return "".join(pieces)
        elif kind in ("error", "response.failed", "response.incomplete"):
            break
    raise Failed("Incomplete plan stream. No partial output returned.")


def deliver(plan, token):
    name, prompt, model = plan["adapter"], plan["prompt"], plan["model"]
    _, host, path, _, _ = ADAPTERS[name]
    messages = [{"role": "user", "content": prompt}]
    if name == "anthropic-api":
        response = post(host, path, {"x-api-key": token, "anthropic-version": "2026-10-21"},
                        {"model": model, "messages": messages, "max_tokens": 1024})
        if response.get("stop_reason") != "end_turn":
            raise Failed("Claude did not complete the turn.")
        return "\n".join(block["text"] for block in response["content"] if block["type"] == "text")
    auth = {"Authorization": "Bearer " + token}
    body = {"model": model, "input": messages, "store": False}
    if name == "chatgpt-plan":
        return post(host, path, auth, dict(body, stream=True), stream=True)
    if name != "openai-api":
        raise Failed("Unsupported transport.")
    response = post(host, path, auth, dict(body, max_output_tokens=1024))
    if response.get("status") != "completed" or response.get("error"):
        raise Failed("OpenAI response incomplete.")
    return "\n".join(block["text"] for item in response["output"]
                     if item["type"] == "message" and item["role"] == "assistant"
                     for block in item["content"] if block["type"] == "output_text")


def show(result):
    print(json.dumps(result, ensure_ascii=True, indent=2), flush=True)


def stored_access(alias):
    """Read only the selected record. Never inspect host app credentials."""
    require(os.name == "posix" and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", alias),
            "Invalid saved alias or unsupported platform.")
    home = Path.home()
    owner = home.lstat()
    require(stat.S_ISDIR(owner.st_mode) and owner.st_uid == os.getuid() and not owner.st_mode & 0o022,
            "Unsafe home directory.")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    folder = os.open(home / ".route-assistant-chatgpt", flags | os.O_DIRECTORY)
    locked = False
    try:
        meta = os.fstat(folder)
        require(meta.st_uid == os.getuid() and stat.S_IMODE(meta.st_mode) == 0o700, "Unsafe store.")

        # Share the bootstrap's exclusive lock. A concurrent update or deletion blocks access.
        os.mkdir(".lock", mode=0o700, dir_fd=folder)
        locked = True

        def read(name):
            fd = os.open(name, flags | os.O_NONBLOCK, dir_fd=folder)
            with os.fdopen(fd, "rb") as f:
                mode = os.fstat(f.fileno())
                require(stat.S_ISREG(mode.st_mode) and mode.st_nlink == 1 and mode.st_uid == os.getuid()
                        and stat.S_IMODE(mode.st_mode) == 0o600 and mode.st_size < 524288, "Unsafe record.")
                return json.loads(f.read(524288), object_pairs_hook=planner["unique"])

        host = read("host.json")
        record = read("account-" + alias + ".json")
    finally:
        try:
            if locked:
                os.rmdir(".lock", dir_fd=folder)
        finally:
            os.close(folder)
    return checked_access(alias, host, record, time.time())


def checked_access(alias, host, record, timestamp):
    required = set("openid profile email offline_access resource.invoke chatgpt.tokens.use.direct".split())
    require(record["alias"] == alias and record["issuer"] == "https://auth.openai.com"
            and re.fullmatch(r"urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", host["id"])
            and record["ext_agent_host_id"] == host["id"]
            and isinstance(record["subject"], str) and record["subject"].strip()
            and re.fullmatch(r"[a-zA-Z0-9_.-]{1,256}", record["client_id"])
            and record["client_id"] != "dynamic_agent_client"
            and record["token_type"] == "Bearer" and type(record["scopes"]) is list
            and len(record["scopes"]) == len(required) and set(record["scopes"]) == required
            and all(isinstance(record[k], str) and record[k] for k in ("access_token", "refresh_token", "id_token"))
            and len({record["access_token"], record["refresh_token"], record["id_token"]}) == 3
            and type(record["saved_at"]) is int and type(record["expires_at"]) is int
            and record["saved_at"] <= timestamp < record["expires_at"] - 60,
            "Saved grant invalid, mismatched or near expiry. Stop and review reauthorization.")
    return record["access_token"]


def check_credential(name, token):
    require(isinstance(token, str) and 0 < len(token) <= 65536
            and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token), "Missing or invalid credential.")
    if name == "openai-api":
        allowed = token.startswith("sk-") and not token.startswith(("sk-ant-", "sk-admin-"))
    elif name == "anthropic-api":
        allowed = token.startswith("sk-ant-api")
    else:
        allowed = not token.lower().startswith(("sk-", "github_pat_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_"))
    require(allowed, "Credential type does not match the selected route.")


def deliver_with_deadline(plan, token):
    # Main-thread CLI. Bound the total HTTP attempt, even when data trickles in.
    def expired(*_):
        raise TimeoutError()

    old = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, TIMEOUT)
        return deliver(plan, token)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def execute(request, *, live=False, saved=False):
    plan = prepare(request)
    if saved:
        require(plan["adapter"] == "chatgpt-plan" and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", plan["account"]),
                "Saved access requires chatgpt-plan and an exact local alias.")
        plan["credential"] = "Explicitly selected local ChatGPT registration. No automatic refresh."
    if not live:
        return dict(state="preview", sent=False, **plan)
    require(all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)),
            "Live mode requires a local interactive terminal.")
    require(not os.environ.get("SSLKEYLOGFILE"), "Live mode disabled while TLS key logging is configured.")
    require(hasattr(signal, "setitimer") and not any(signal.getitimer(signal.ITIMER_REAL)),
            "Use a dedicated POSIX terminal with no existing process timer.")
    show(dict(state="awaiting approval", sent=False, **plan))
    phrase = "SEND ONCE " + plan["adapter"] + " " + plan["account"]
    require(input("Approve this text, destination, context, costs and local return by typing " +
                  phrase + " (anything else cancels): ") == phrase, "Cancelled.")
    if saved:
        approval = "USE SAVED " + plan["account"]
        require(input("Authorize reading this registration by typing " + approval + ": ") == approval,
                "Saved access cancelled.")
        try:
            token = stored_access(plan["account"])
        except (KeyError, ValueError, OSError, TypeError, RecursionError):
            raise Blocked("Saved access unavailable. No fallback.") from None
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass(plan["credential"] + " (hidden, this call only): ")
    check_credential(plan["adapter"], token)
    try:
        answer = deliver_with_deadline(plan, token)
        if (not isinstance(answer, str) or not answer.strip() or token in answer
                or planner["resembles_secret"](answer)):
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
        saved = args[1:] == ["--saved-chatgpt"]
        require(args and args[0] in ("preview", "send")
                and (len(args) == 1 or saved),
                "Usage: dispatch.py preview|send [--saved-chatgpt]")
        if args[0] == "send":
            require(sys.stdin.isatty(), "No piped live submissions.")
            print("Enter one line of request JSON without credentials:", file=sys.stderr)
            raw = sys.stdin.buffer.readline(65537)
        else:
            raw = sys.stdin.buffer.read(65537)
        require(len(raw) <= 65536, "Input too large.")
        request = json.loads(raw.decode("utf-8"), object_pairs_hook=planner["unique"])
        result = execute(request, live=args[0] == "send", saved=saved)
    except Blocked as exc:
        result = dict(state="blocked", sent=False, reason=str(exc))
    except (Exception, KeyboardInterrupt):
        result = dict(state="blocked", sent=False, reason="Invalid input or cancelled before dispatch.")
    show(result)
    return 0 if result["state"] in ("preview", "received") else 2


if __name__ == "__main__":
    sys.exit(main())
