"""One bounded, text-only request to a preapproved provider."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import lru_cache
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import signal
import time
from typing import Optional

from .intake import IntakeError, _clean


DEADLINE_SECONDS = 180
ANTHROPIC_VERSION = "2026-10-21"
_IDLE_SECONDS = {"chatgpt": 120, "claude": 175}
_BODY_LIMIT = 2 * 1024 * 1024
_ERROR_LIMIT = 64 * 1024
_KEY_PREFIX = re.compile(r"sk[-_]|github_pat_|gh[pousr]_", re.I)
_SECRET_NAME = re.compile(r"(?<![a-z0-9])(?:sk[-_]|github_pat_|gh[pousr]_|eyJ[\w-]*\.[\w-]+\.)", re.I)


@dataclass(frozen=True)
class TurnResult:
    outcome: str
    text: str = ""
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    status: Optional[int] = None


def valid_model(model: str) -> bool:
    return (type(model) is str and model.lower() != "auto"
            and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", model))
            and not _SECRET_NAME.search(model))


def valid_route_model(provider: str, model: str) -> bool:
    """Reject obviously swapped model IDs before either provider can be called."""
    if type(provider) is not str or not valid_model(model):
        return False
    if provider == "chatgpt":
        return not model.lower().startswith("claude-")
    if provider == "claude":
        return not model.lower().startswith(("gpt-", "chatgpt-", "codex-"))
    return False


def valid_alias(alias: str) -> bool:
    return (type(alias) is str and bool(re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", alias))
            and not _SECRET_NAME.search(alias))


def valid_credential(provider: str, credential: str) -> bool:
    if (type(provider) is not str or type(credential) is not str
            or not 0 < len(credential) <= 65536
            or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential)):
        return False
    if provider == "chatgpt":
        return not _KEY_PREFIX.match(credential)
    if provider == "claude":
        return bool(re.fullmatch(r"sk-ant-api(?:[0-9]{2})?-[a-zA-Z0-9_-]+", credential))
    return False


@lru_cache(maxsize=1)
def _dispatcher():
    # The standalone dispatcher also owns the response validators. Load only its
    # definitions by absolute path so an isolated checkout needs no installation.
    script = (Path(__file__).resolve().parents[1] / ".agents" / "skills"
              / "route-assistant" / "scripts" / "dispatch.py")
    return runpy.run_path(str(script))


def load_saved(alias: str) -> tuple[str, int]:
    """Call only after explicit approval. The dispatcher owns the store and its lock."""
    if valid_alias(alias):
        try:
            token, expiry = _dispatcher()["stored_grant"](alias)
            if valid_credential("chatgpt", token) and type(expiry) is int:
                return token, expiry
        except Exception:
            pass
    raise ValueError("Saved ChatGPT access unavailable.")


@contextmanager
def _deadline():
    # The idle socket timeout alone cannot stop a stream that keeps trickling.
    def expired(*_):
        raise TimeoutError()

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        deadline = time.monotonic() + DEADLINE_SECONDS
        signal.setitimer(signal.ITIMER_REAL, DEADLINE_SECONDS)
        yield
        if time.monotonic() >= deadline:
            raise TimeoutError()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _chunks(response, limit):
    length = response.getheader("Content-Length")
    encoding = response.getheader("Transfer-Encoding")
    if encoding is not None and (length is not None or encoding.lower() != "chunked"):
        raise ValueError()
    if response.getheader("Content-Encoding") not in (None, "identity"):
        raise ValueError()
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,12}", length) or int(length) > limit:
            raise ValueError()
        length = int(length)
    total = 0
    while True:
        # read1 yields available bytes without waiting for a full buffer or EOF.
        data = response.read1(min(8192, limit - total + 1))
        if not data:
            if length is not None and total != length:
                raise http.client.IncompleteRead(b"")
            return
        total += len(data)
        if total > limit or (length is not None and total > length):
            raise ValueError()
        yield data


def _object(raw):
    return _dispatcher()["provider_object"](raw)


def _json_response(response):
    media = response.getheader("Content-Type")
    if media is not None and media.partition(";")[0].strip().lower() != "application/json":
        raise ValueError()
    return _object(b"".join(_chunks(response, _BODY_LIMIT)).decode("utf-8"))


def list_models(credential: str) -> tuple[str, ...]:
    """List the approved ChatGPT plan catalog. Never expose other account fields."""
    try:
        if (not valid_credential("chatgpt", credential) or "SSLKEYLOGFILE" in os.environ
                or any(signal.getitimer(signal.ITIMER_REAL))):
            raise ValueError()
        with _deadline(), closing(http.client.HTTPSConnection("api.openai.com", timeout=30)) as conn:
            conn.request("GET", "/v1/models", headers={"Authorization": "Bearer " + credential})
            with closing(conn.getresponse()) as response:
                if response.status != 200:
                    raise ValueError()
                models = _json_response(response)["models"]
            if not isinstance(models, list):
                raise ValueError()
            names = {}
            for model in models:
                if not isinstance(model.get("visibility"), str):
                    raise ValueError()
                if model["visibility"] != "list":
                    continue
                slug = model["slug"]
                if (not valid_route_model("chatgpt", slug) or credential in slug or slug in names
                        or not isinstance(model.get("display_name"), str)):
                    raise ValueError()
                names[slug] = None
            return tuple(names)
    except Exception:
        pass
    raise ValueError("ChatGPT model list unavailable.")


def _result(outcome, body, text=""):
    usage = body.get("usage")
    if not isinstance(usage, dict):
        usage = {}

    def count(name):
        value = usage.get(name)
        return value if type(value) is int and value >= 0 else None

    return TurnResult(outcome, text, count("input_tokens"), count("output_tokens"), status=200)


def _failure(body, status):
    error = body.get("error", body)
    if not isinstance(error, dict):
        error = {}
    details = error.get("details")
    code = details.get("error_code") if isinstance(details, dict) else None
    code = code or error.get("code") or error.get("type")
    message = error.get("message")
    message = message.lower() if isinstance(message, str) else ""
    if code in ("subscription_sharing_usage_limit_exceeded", "insufficient_quota",
                "contract_spend_limit_reached", "enforced_spend_limit_reached",
                "linked_organization_spend_limit_reached", "spend_limit_exceeded"):
        return "limit"
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable",
                "server_error", "overloaded_error") or status >= 500:
        return "unavailable"
    if code in ("context_length_exceeded", "context_window_exceeded"):
        return "context_limit"
    if code in ("content_filter", "refusal"):
        return "refused"
    if status in (400, 402, 429):
        if "spend limit" in message or "spending limit" in message:
            return "limit"
        if "credit balance" in message or "insufficient credit" in message or "out of credits" in message:
            return "billing"
    if status == 402 or code in ("billing_error", "insufficient_credits"):
        return "billing"
    if status in (401, 403) or code in ("authentication_error", "subscription_sharing_invalid_user"):
        return "auth"
    if status == 429 or code in ("rate_limit_exceeded", "rate_limit_error"):
        return "rate_limit"
    return "uncertain" if status in (200, 408) else "rejected"


def _http_failure(response):
    body = {}
    if response.status in (400, 402, 429):
        try:
            body = _object(b"".join(_chunks(response, _ERROR_LIMIT)).decode("utf-8"))
        except Exception:
            # The status itself is sufficient to stop even if the body is unreadable.
            pass
    return TurnResult(_failure(body, response.status), status=response.status)


def _claude(body, model):
    if body.get("error") is not None or body.get("type") == "error":
        return _result(_failure(body, 200), body)
    reason = body.get("stop_reason")
    if reason != "end_turn":
        if not isinstance(reason, str):
            return _result("rejected", body)
        outcome = {"max_tokens": "truncated", "refusal": "refused",
                   "model_context_window_exceeded": "context_limit"}.get(reason, "rejected")
        return _result(outcome, body)
    if (body.get("type") != "message" or body.get("role") != "assistant"
            or body.get("model") != model):
        return _result("rejected", body)
    try:
        answer = _dispatcher()["claude_output"](body.get("content"))
    except ValueError:
        return _result("rejected", body)
    if answer is None:
        return _result("refused", body)
    return _result("completed", body, answer)


def _chatgpt(chunks, model):
    dispatcher = _dispatcher()
    events = dispatcher["stream_events"](chunks)
    outcome, body, answer = dispatcher["parse_plan_stream"](events, model)
    if outcome == "error":
        outcome = _failure(body, 200)
    return _result(outcome, body, answer)


def _request(provider, model, prompt, credential):
    messages = [{"role": "user", "content": prompt}]
    if provider == "chatgpt":
        host, path = "api.openai.com", "/v1/responses"
        headers = {"Authorization": "Bearer " + credential}
        body = dict(model=model, input=messages, store=False, stream=True)
    else:
        host, path = "api.anthropic.com", "/v1/messages"
        headers = {"x-api-key": credential, "anthropic-version": ANTHROPIC_VERSION}
        body = dict(model=model, messages=messages, max_tokens=4096)
    headers["Content-Type"] = "application/json"
    with closing(http.client.HTTPSConnection(host, timeout=_IDLE_SECONDS[provider])) as conn:
        conn.request("POST", path, body=json.dumps(body).encode("utf-8"), headers=headers)
        with closing(conn.getresponse()) as response:
            if response.status != 200:
                return _http_failure(response)
            try:
                if provider == "chatgpt":
                    media = response.getheader("Content-Type")
                    if media is not None and media.partition(";")[0].strip().lower() != "text/event-stream":
                        raise ValueError()
                    return _chatgpt(_chunks(response, _BODY_LIMIT), model)
                return _claude(_json_response(response), model)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                return TurnResult("rejected", status=200)


def send_turn(provider: str, model: str, prompt: str, credential: str) -> TurnResult:
    """Never retry, switch providers, or publish a partial reply or an error body."""
    try:
        if (not valid_route_model(provider, model) or not valid_credential(provider, credential)
                or type(prompt) is not str or not 0 < len(prompt) <= 48000 or not prompt.strip()
                or _clean(prompt) != prompt
                or credential in prompt or credential in model
                or "SSLKEYLOGFILE" in os.environ or any(signal.getitimer(signal.ITIMER_REAL))):
            return TurnResult("blocked")
        with _deadline():
            result = _request(provider, model, prompt, credential)
        if result.outcome == "completed":
            try:
                result.text.encode("utf-8")
            except UnicodeEncodeError:
                return TurnResult("withheld", "", result.input_tokens, result.output_tokens, result.status)
            if not result.text.strip() or credential in result.text:
                return TurnResult("withheld", "", result.input_tokens, result.output_tokens, result.status)
        return result
    except KeyboardInterrupt:
        return TurnResult("cancelled")
    except IntakeError:
        return TurnResult("blocked")
    except Exception:
        return TurnResult("uncertain")
