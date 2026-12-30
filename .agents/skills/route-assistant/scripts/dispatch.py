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


def provider_object(raw):
    def invalid_number(_):
        raise ValueError()

    obj = json.loads(raw, object_pairs_hook=planner["unique"], parse_constant=invalid_number)
    if not isinstance(obj, dict):
        raise ValueError()
    return obj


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
        return provider_object(raw.decode("utf-8"))
    finally:
        conn.close()


def openai_output(output, separator=""):
    """Only assistant text is eligible. A refusal anywhere invalidates the whole answer."""
    if not isinstance(output, list):
        raise ValueError()
    pieces = []
    for item in output:
        if not isinstance(item, dict):
            raise ValueError()
        if item.get("type") == "reasoning":
            continue
        if (item.get("type") != "message" or item.get("role") != "assistant"
                or item.get("status", "completed") != "completed"
                or not isinstance(item.get("content"), list)):
            raise ValueError()
        for block in item["content"]:
            if not isinstance(block, dict):
                raise ValueError()
            if block.get("type") == "refusal":
                return None
            if block.get("type") != "output_text" or not isinstance(block.get("text"), str):
                raise ValueError()
            pieces.append(block["text"])
    return separator.join(pieces)


def claude_output(content):
    if not isinstance(content, list):
        raise ValueError()
    pieces = []
    for block in content:
        if not isinstance(block, dict):
            raise ValueError()
        kind = block.get("type")
        if kind == "refusal":
            return None
        if kind in ("thinking", "redacted_thinking"):
            continue
        if kind != "text" or not isinstance(block.get("text"), str):
            raise ValueError()
        pieces.append(block["text"])
    return "\n".join(pieces)


def _lines(chunks):
    # SSE permits CR, LF and CRLF, including a CRLF split across HTTP chunks.
    pending = bytearray()
    skip_lf = False
    for chunk in chunks:
        if skip_lf and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        start = 0
        for match in re.finditer(rb"\r\n|[\r\n]", chunk):
            pending.extend(chunk[start:match.start()])
            yield pending.decode("utf-8")
            pending.clear()
            start = match.end()
        pending.extend(chunk[start:])
        skip_lf = chunk.endswith(b"\r")


def stream_events(chunks):
    name = None
    data = []
    for index, line in enumerate(_lines(chunks)):
        if index == 0:
            line = line.removeprefix("\ufeff")
        if not line:
            if name is not None and not data:
                raise ValueError()
            if data:
                payload = "\n".join(data)
                if payload == "[DONE]":
                    return
                event = provider_object(payload)
                if not isinstance(event.get("type"), str) or name not in (None, event["type"]):
                    raise ValueError()
                yield event
            name, data = None, []
        elif not line.startswith(":"):
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "data":
                data.append(value)
            elif field == "event":
                if name is not None:
                    raise ValueError()
                name = value


def _terminal(event, text, model):
    kind = event["type"]
    body = event["response"]
    if kind == "response.failed" or body.get("error") is not None:
        return "error", body, ""
    if kind == "response.incomplete" or body.get("status") == "incomplete":
        details = body.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        return ("refused" if reason == "content_filter" else "truncated"), body, ""
    if (kind != "response.completed" or body.get("status") != "completed"
            or body.get("incomplete_details") is not None
            or (model is not None and body.get("model") != model)):
        return "rejected", body, ""
    try:
        final = openai_output(body.get("output"))
    except ValueError:
        return "rejected", body, ""
    if final is None:
        return "refused", body, ""
    if final != text or not final.strip():
        return "truncated", body, ""
    return "completed", body, final


def _part_index(event):
    index = (event.get("output_index", 0), event.get("content_index", 0))
    if any(type(i) is not int or i < 0 for i in index):
        raise ValueError()
    return index


def parse_plan_stream(events, model=None):
    """Stop on the first terminal event. Return text only after independent final validation."""
    parts = {}
    done = set()
    for event in events:
        kind = event["type"]
        if kind in ("response.completed", "response.failed", "response.incomplete"):
            text = "".join("".join(part) for part in parts.values())
            return _terminal(event, text, model)
        if kind == "error" or event.get("error") is not None:
            return "error", event, ""
        if kind in ("response.refusal.delta", "response.refusal.done"):
            return "refused", {}, ""
        if kind in ("response.output_text.delta", "response.output_text.done"):
            index = _part_index(event)
            if index in done:
                raise ValueError()
            if kind == "response.output_text.delta":
                if not isinstance(event.get("delta"), str):
                    raise ValueError()
                parts.setdefault(index, []).append(event["delta"])
            else:
                if event.get("text") != "".join(parts.get(index, ())):
                    return "truncated", {}, ""
                done.add(index)
        elif kind in ("response.content_part.added", "response.content_part.done"):
            part = event["part"]
            if part.get("type") == "refusal":
                return "refused", {}, ""
            if part.get("type") != "output_text" or not isinstance(part.get("text"), str):
                raise ValueError()
            if kind.endswith(".done") and part["text"] != "".join(parts.get(_part_index(event), ())):
                return "truncated", {}, ""
        elif kind in ("response.output_item.added", "response.output_item.done"):
            item = event["item"]
            if kind.endswith(".added") and item.get("status") == "in_progress":
                item = dict(item, status="completed")
            text = openai_output([item])
            if text is None:
                return "refused", {}, ""
            if kind.endswith(".done") and item.get("type") == "message":
                output_index, _ = _part_index(event)
                observed = "".join("".join(piece) for index, piece in parts.items()
                                   if index[0] == output_index)
                if text != observed:
                    return "truncated", {}, ""
        elif kind in ("response.created", "response.in_progress", "response.queued"):
            body = event["response"]
            if body.get("error") is not None or body.get("status") == "failed":
                return "error", body, ""
            if (body.get("status") not in ("in_progress", "queued")
                    or (model is not None and body.get("model", model) != model)):
                raise ValueError()
        elif kind not in ("response.reasoning_summary_part.added", "response.reasoning_summary_part.done",
                          "response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
                          "response.reasoning_text.delta", "response.reasoning_text.done"):
            raise ValueError()
    return "truncated", {}, ""


def stream_text(raw):
    try:
        events = stream_events([raw.encode("utf-8")])
        outcome, _, text = parse_plan_stream(events)
        if outcome == "completed" and next(events, None) is None:
            return text
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    raise Failed("Incomplete plan stream. No partial output returned.")


def deliver(plan, token):
    name, prompt, model = plan["adapter"], plan["prompt"], plan["model"]
    _, host, path, _, _ = ADAPTERS[name]
    messages = [{"role": "user", "content": prompt}]
    if name == "anthropic-api":
        response = post(host, path, {"x-api-key": token, "anthropic-version": "2026-10-21"},
                        {"model": model, "messages": messages, "max_tokens": 1024})
        if (response.get("stop_reason") != "end_turn" or response.get("error") is not None
                or response.get("type") != "message" or response.get("role") != "assistant"):
            raise Failed("Claude did not complete the turn.")
        answer = claude_output(response.get("content"))
        if answer is None:
            raise Failed("Claude declined the request.")
        return answer
    auth = {"Authorization": "Bearer " + token}
    body = {"model": model, "input": messages, "store": False}
    if name == "chatgpt-plan":
        return post(host, path, auth, dict(body, stream=True), stream=True)
    if name != "openai-api":
        raise Failed("Unsupported transport.")
    response = post(host, path, auth, dict(body, max_output_tokens=1024))
    if (response.get("status") != "completed" or response.get("error") is not None
            or response.get("incomplete_details") is not None):
        raise Failed("OpenAI response incomplete.")
    answer = openai_output(response.get("output"), separator="\n")
    if answer is None:
        raise Failed("OpenAI declined the request.")
    return answer


def show(result):
    print(json.dumps(result, ensure_ascii=True, indent=2), flush=True)


def stored_access(alias):
    """Keep the one-shot interface limited to the selected access token."""
    return stored_grant(alias)[0]


def stored_grant(alias):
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
    token = checked_access(alias, host, record, time.time())
    return token, record["expires_at"]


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
