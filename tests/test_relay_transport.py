"""Synthetic fixtures only. All HTTP requests, DNS and sockets are intercepted."""
from dataclasses import FrozenInstanceError
import http.client
import io
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant_relay import transport
from assistant_relay.transport import TurnResult


PROMPT = "Name a fictional star.\nKeep the answer short."
TOKEN = "fixture-bearer-only"
KEY = "sk-ant-api03-fixture-only"
MODEL = "fictional-model"
USAGE = {"input_tokens": 17, "output_tokens": 0}


def json_bytes(body):
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


def event(kind, **fields):
    return b"data: " + json_bytes(dict(type=kind, **fields)) + b"\n\n"


def delta(text):
    return event("response.output_text.delta", delta=text)


def completed(**fields):
    body = dict(status="completed", usage=USAGE, model=MODEL, output=[answer("partial")])
    return event("response.completed", response=dict(body, **fields))


def answer(text):
    return dict(type="message", role="assistant", status="completed",
                content=[dict(type="output_text", text=text)])


def claude(**fields):
    body = dict(type="message", role="assistant", stop_reason="end_turn", model=MODEL,
                content=[dict(type="text", text="Aster")], usage=USAGE)
    return json_bytes(dict(body, **fields))


class Transport(unittest.TestCase):
    def mock(self, target, **kwargs):
        p = patch(target, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.socket = self.mock("socket.socket", side_effect=AssertionError("No sockets"))
        self.dns = self.mock("socket.getaddrinfo", side_effect=AssertionError("No DNS"))
        self.https = self.mock("http.client.HTTPSConnection")
        self.conn = self.https.return_value
        self.home = self.mock("pathlib.Path.home", side_effect=AssertionError("No profiles"))

    def tearDown(self):
        self.socket.assert_not_called()
        self.dns.assert_not_called()

    def reply(self, raw=b"", status=200, headers=None):
        response = Mock(spec=http.client.HTTPResponse)
        response.status = status
        response.getheader.side_effect = (headers or {}).get
        response.read1.side_effect = io.BytesIO(raw).read
        self.conn.getresponse.return_value = response
        return response

    def send(self, provider="chatgpt"):
        self.https.reset_mock()
        result = transport.send_turn(provider, MODEL, PROMPT, TOKEN if provider == "chatgpt" else KEY)
        self.https.assert_called_once()
        self.conn.request.assert_called_once()
        self.conn.getresponse.assert_called_once()
        self.conn.close.assert_called_once()
        if result.outcome != "completed":
            self.assertEqual(result.text, "")
            for secret in (PROMPT, KEY, TOKEN, "private diagnostics"):
                self.assertNotIn(secret, repr(result))
        return result

    def test_exact_requests_and_response_shapes(self):
        text = "Aster 🌟"
        stream = b"".join([
            event("response.created", response={"status": "in_progress"}),
            event("response.output_item.added", item=dict(answer(""), status="in_progress", content=[])),
            event("response.content_part.added", part=dict(type="output_text", text="")),
            delta("Aster "), delta("🌟"),
            event("response.output_text.done", text=text),
            event("response.content_part.done", part=dict(type="output_text", text=text)),
            event("response.output_item.done", item=answer(text)),
            completed(output=[dict(type="reasoning", summary=[]), answer(text)]),
        ])
        self.reply(stream, headers={"Content-Type": "text/event-stream; charset=utf-8"})
        result = self.send()
        self.assertEqual(result, TurnResult("completed", text, 17, 0, 200))
        with self.assertRaises(FrozenInstanceError):
            result.outcome = "rejected"
        self.assertEqual(transport.DEADLINE_SECONDS, 180)
        args, kwargs = self.https.call_args
        self.assertEqual(args, ("api.openai.com",))
        self.assertTrue(0 < kwargs["timeout"] < transport.DEADLINE_SECONDS)
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/v1/responses"))
        messages = [{"role": "user", "content": PROMPT}]
        self.assertEqual(json.loads(kwargs["body"]),
                         dict(model=MODEL, input=messages, stream=True, store=False))
        self.assertEqual(kwargs["headers"], {"Content-Type": "application/json",
                                             "Authorization": "Bearer " + TOKEN})

        raw = claude(content=[dict(type="thinking", thinking="hidden"),
                              dict(type="text", text="Aster"),
                              dict(type="redacted_thinking", data="hidden"),
                              dict(type="text", text="Bravo")])
        self.reply(raw, headers={"Content-Length": str(len(raw)), "Content-Type": "application/json"})
        self.assertEqual(self.send("claude"), TurnResult("completed", "Aster\nBravo", 17, 0, 200))
        self.assertEqual(self.https.call_args.args, ("api.anthropic.com",))
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/v1/messages"))
        self.assertEqual(json.loads(kwargs["body"]), dict(model=MODEL, messages=messages, max_tokens=4096))
        self.assertEqual(kwargs["headers"], {"Content-Type": "application/json",
                                             "x-api-key": KEY, "anthropic-version": "2026-10-21"})
        self.assertGreaterEqual(self.https.call_args.kwargs["timeout"], 170)

    def test_approved_unicode_and_model_checks(self):
        prompt = "A\u00a0B \u200c \u200d"
        self.reply(claude())
        self.assertEqual(transport.send_turn("claude", MODEL, prompt, KEY).outcome, "completed")
        body = json.loads(self.conn.request.call_args.kwargs["body"])
        self.assertEqual(body["messages"][0]["content"], prompt)
        self.https.reset_mock()
        for provider, model, key in (("chatgpt", "claude-opus", TOKEN), ("claude", "gpt-6", KEY)):
            self.assertFalse(transport.valid_route_model(provider, model))
            self.assertEqual(transport.send_turn(provider, model, PROMPT, key).outcome, "blocked")
        self.assertTrue(transport.valid_route_model("chatgpt", "gpt-6.2-sol"))
        self.assertTrue(transport.valid_route_model("claude", "claude-opus-4-6"))
        self.assertFalse(transport.valid_route_model("claude", "CHATGPT-6"))
        self.assertFalse(transport.valid_route_model("claude", "codex-mini"))
        self.assertFalse(transport.valid_route_model("other", MODEL))
        self.assertFalse(transport.valid_route_model(None, MODEL))
        self.assertFalse(transport.valid_route_model("chatgpt", None))
        self.https.assert_not_called()
        self.reply(claude(model="different-model"))
        self.assertEqual(self.send("claude"), TurnResult("rejected", "", 17, 0, 200))
        self.reply(delta("text") + completed(model="different-model"))
        self.assertEqual(self.send(), TurnResult("rejected", "", 17, 0, 200))

    def test_validation_before_network(self):
        for model in ("gpt-6.2-sol", "claude-opus-4-6", "task-model", "x" * 96):
            self.assertTrue(transport.valid_model(model))
        for model in ("", "AUTO", " auto", "-bad", "foo/bar", "sk-mock", "name.sk-ant-api03-xyz",
                      "ghp_mock", "eyJabc.def.ghi", "github_pat_mock", "x" * 97, None, 42, b"model"):
            self.assertFalse(transport.valid_model(model))
            self.assertEqual(transport.send_turn("chatgpt", model, PROMPT, TOKEN).outcome, "blocked")
        for provider, key in (("chatgpt", KEY), ("chatgpt", "SK-project"), ("chatgpt", "ghp_example"),
                              ("chatgpt", "abc\n"), ("chatgpt", "a" * 65537), ("chatgpt", None),
                              ("claude", TOKEN), ("claude", "sk-ant-admin-mock"),
                              ("claude", "sk-ant-oat01-mock"), ("claude", "sk-ant-api03-"),
                              ("other", TOKEN), ([], KEY)):
            self.assertFalse(transport.valid_credential(provider, key))
            self.assertEqual(transport.send_turn(provider, MODEL, PROMPT, key).outcome, "blocked")
        for prompt in (None, b"text", "", " ", "a" * 48001, "prefix " + TOKEN, "\x1b[2J", "\ud800"):
            self.assertEqual(transport.send_turn("chatgpt", MODEL, prompt, TOKEN).outcome, "blocked")
        with patch.dict(os.environ, {"SSLKEYLOGFILE": "fixture"}):
            self.assertEqual(transport.send_turn("chatgpt", MODEL, PROMPT, TOKEN).outcome, "blocked")
        with patch("signal.getitimer", return_value=(1, 0)):
            self.assertEqual(transport.send_turn("chatgpt", MODEL, PROMPT, TOKEN).outcome, "blocked")
        self.https.assert_not_called()
        self.home.assert_not_called()

    def test_completion_requires_model_and_matching_final_output(self):
        full = dict(status="completed", usage=USAGE, model=MODEL, output=[answer("Aster")])
        for missing in ("model", "output"):
            body = dict(full)
            del body[missing]
            self.reply(delta("Aster") + event("response.completed", response=body))
            self.assertEqual(self.send(), TurnResult("rejected", "", 17, 0, 200))
        for output in (None, "Aster", {"text": "Aster"}):
            self.reply(delta("Aster") + completed(output=output))
            self.assertEqual(self.send(), TurnResult("rejected", "", 17, 0, 200))
        self.reply(delta("Aster") + completed(output=[answer("Aster and more")]))
        self.assertEqual(self.send(), TurnResult("truncated", "", 17, 0, 200))
        body = json.loads(claude())
        del body["model"]
        self.reply(json_bytes(body))
        self.assertEqual(self.send("claude"), TurnResult("rejected", "", 17, 0, 200))
        body["stop_reason"] = "refusal"
        self.reply(json_bytes(body))
        self.assertEqual(self.send("claude"), TurnResult("refused", "", 17, 0, 200))

    def test_http_status_and_provider_limits(self):
        for provider, status, error, expected in [
            ("chatgpt", 429, {"code": "subscription_sharing_usage_limit_exceeded"}, "limit"),
            ("chatgpt", 429, {}, "rate_limit"),
            ("chatgpt", 503, {"code": "subscription_sharing_usage_unavailable"}, "unavailable"),
            ("chatgpt", 401, {}, "auth"),
            ("chatgpt", 403, {}, "auth"),
            ("chatgpt", 302, {}, "rejected"),
            ("claude", 400, {"message": "Your organization has reached its spend limit."}, "limit"),
            ("claude", 400, {"message": "Your credit balance is too low."}, "billing"),
            ("claude", 402, {}, "billing"),
            ("claude", 429, {"details": {"error_code": "enforced_spend_limit_reached"}}, "limit"),
            ("claude", 429, {}, "rate_limit"),
            ("claude", 529, {}, "unavailable"),
            ("claude", 400, {"message": "Bad request"}, "rejected"),
        ]:
            with self.subTest(provider=provider, status=status, error=error):
                self.reply(json_bytes({"error": dict({"message": KEY + PROMPT}, **error)}), status)
                self.assertEqual(self.send(provider), TurnResult(expected, status=status))
        for raw in (b"", b"private diagnostics", b"\xff", b'{"error":false}'):
            self.reply(raw, status=429)
            self.assertEqual(self.send(), TurnResult("rate_limit", status=429))
        self.assertEqual(self.home.call_count, 0)

    def test_model_list_shows_only_ordered_valid_slugs(self):
        first = dict(visibility="list", slug="gpt-6.2-sol", display_name="private diagnostics")
        hidden = dict(visibility="hidden", slug="private", display_name=TOKEN)
        second = dict(visibility="list", slug="gpt-6.1-sol", display_name="Fixture")
        response = self.reply(json_bytes(dict(models=[first, hidden, second], account=TOKEN)))
        self.assertEqual(transport.list_models(TOKEN), ("gpt-6.2-sol", "gpt-6.1-sol"))
        self.https.assert_called_once_with("api.openai.com", timeout=30)
        self.conn.request.assert_called_once_with("GET", "/v1/models",
                                                headers={"Authorization": "Bearer " + TOKEN})
        self.conn.close.assert_called_once()
        response.close.assert_called_once()
        for models in (None, [None], [first, first], [dict(first, slug=TOKEN)],
                       [dict(first, slug="sk-secret")], [dict(first, slug="foo\nbar")],
                       [dict(first, visibility=None)], [dict(first, display_name=123)]):
            self.https.reset_mock()
            self.reply(json_bytes({"models": models}))
            with self.assertRaisesRegex(ValueError, "^ChatGPT model list unavailable.$"):
                transport.list_models(TOKEN)
            self.conn.request.assert_called_once()
            self.conn.close.assert_called_once()
        for status in (302, 401, 429, 503):
            self.https.reset_mock()
            response = self.reply(json_bytes({"models": [first]}), status=status)
            with self.assertRaises(ValueError):
                transport.list_models(TOKEN)
            response.read1.assert_not_called()
            self.conn.request.assert_called_once()
        self.https.reset_mock()
        with self.assertRaises(ValueError):
            transport.list_models(KEY)
        self.https.assert_not_called()
        self.home.assert_not_called()

    def test_stream_limits_interrupt_before_next_read(self):
        for code, outcome in [("subscription_sharing_usage_limit_exceeded", "limit"),
                              ("subscription_sharing_usage_unavailable", "unavailable"),
                              ("rate_limit_exceeded", "rate_limit"),
                              ("unknown", "uncertain")]:
            response = self.reply()
            failure = event("response.failed", response=dict(status="failed", usage=USAGE,
                            error={"code": code, "message": "private diagnostics " + TOKEN}))
            response.read1.side_effect = [delta("partial "), failure, AssertionError("Unexpected read")]
            self.assertEqual(self.send(), TurnResult(outcome, "", 17, 0, 200))
            self.assertEqual(response.read1.call_count, 2)
            response.close.assert_called_once()
        for failure, expected in [
            (event("error", code="subscription_sharing_usage_limit_exceeded"), "limit"),
            (event("response.incomplete", response=dict(status="incomplete")), "truncated"),
            (event("response.refusal.delta", delta="no"), "refused"),
            (event("response.content_part.added", part={"type": "refusal"}), "refused"),
            (event("response.output_item.added", item={"type": "function_call"}), "rejected"),
        ]:
            response = self.reply()
            response.read1.side_effect = [delta("partial") + failure, AssertionError("Unexpected read")]
            self.assertEqual(self.send().outcome, expected)
            response.read1.assert_called_once()

    def test_sse_framing_and_chunk_boundaries(self):
        raw = (b"\xef\xbb\xbf: ping\r\n\r\n"
               b"event: response.output_text.delta\rdata: {\"type\":\"response.output_text.delta\",\r"
               b'data: "delta":"\xe2\xad\x90"}\r\r' + completed(output=[answer("⭐")]).replace(b"\n", b"\r\n"))
        response = self.reply()
        response.read1.side_effect = [bytes((byte,)) for byte in raw] + [b""]
        self.assertEqual(self.send(), TurnResult("completed", "⭐", 17, 0, 200))
        # Use HTTPResponse itself to exercise chunked decoding over an in-memory socket.
        wire = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: text/event-stream\r\n\r\n"
        for chunk in [delta("Aster"), completed(output=[answer("Aster")])]:
            wire += ("%x\r\n" % len(chunk)).encode() + chunk + b"\r\n"
        fake = Mock()
        fake.makefile.return_value = io.BytesIO(wire)
        response = http.client.HTTPResponse(fake)
        response.begin()
        self.conn.getresponse.return_value = response
        self.assertEqual(self.send(), TurnResult("completed", "Aster", 17, 0, 200))
        self.assertTrue(response.isclosed())

    def test_invalid_and_incomplete_streams_release_no_text(self):
        for tail in (b"", b"data: [DONE]\n\n", completed()[:-1], event("response.completed"),
                     event("response.completed", response={"status": "failed"}),
                     event("response.completed", response={"status": "completed", "error": {}}),
                     event("response.completed", response={"status": "completed", "incomplete_details": {}}),
                     b"event: response.failed\n" + completed(), b"data: \xff\n\n" + completed(),
                     b'data: {"type":"response.failed","type":"response.completed"}\n\n' + completed(),
                     delta(None) + completed(), completed(output=[answer("different")]),
                     event("response.output_text.done", text="unmatched") + completed(),
                     event("response.output_text.delta", delta="x", content_index=-1) + completed(),
                     completed(output=[answer("partial"), {"type": "function_call"}]),
                     completed(output=[dict(answer("partial"), role="user")]),
                     completed(output=[dict(answer("partial"), status="in_progress")]),
                     completed(output=[answer("partial"), None]), completed(output=[answer("partial"),
                     dict(answer("partial"), content=[dict(type="refusal", refusal="no")])])):
            with self.subTest(tail=tail):
                self.reply(delta("partial") + tail)
                self.assertNotEqual(self.send().outcome, "completed")
        self.reply(delta("partial") + completed(output=[dict(answer("partial"),
                   content=[dict(type="output_text", text="partial"), dict(type="refusal")])]))
        self.assertEqual(self.send(), TurnResult("refused", "", 17, 0, 200))

    def test_claude_stops_and_malformed_bodies(self):
        for reason, expected in [("max_tokens", "truncated"), ("refusal", "refused"),
                                 ("model_context_window_exceeded", "context_limit"),
                                 ("tool_use", "rejected"), ("pause_turn", "rejected"), (None, "rejected")]:
            self.reply(claude(stop_reason=reason))
            self.assertEqual(self.send("claude"), TurnResult(expected, "", 17, 0, 200))
        for raw in (b"[]", b'{"type":"message","type":"error"}', b"\xff", b"partial",
                    claude(role="user"), claude(type="error"), claude(content=None),
                    claude(content=[{"type": "text", "text": 4}]), claude(content=[None]),
                    claude(content=[{"type": "text", "text": "ok"}, {"type": "tool_use"}]),
                    claude(content=[{"type": "text", "text": "ok"}, {"type": "refusal"}])):
            self.reply(raw)
            self.assertNotEqual(self.send("claude").outcome, "completed")

    def test_exact_credential_echo_and_unknown_usage(self):
        self.reply(delta(TOKEN[:5]) + delta(TOKEN[5:]) + completed(output=[answer(TOKEN)]))
        self.assertEqual(self.send(), TurnResult("withheld", "", 17, 0, 200))
        self.reply(claude(content=[{"type": "text", "text": "Prefix " + KEY}]))
        self.assertEqual(self.send("claude"), TurnResult("withheld", "", 17, 0, 200))
        self.reply(claude(usage={"input_tokens": True, "output_tokens": -2}))
        self.assertEqual(self.send("claude"), TurnResult("completed", "Aster", status=200))
        self.reply(delta("ok") + event("response.completed", response={
            "status": "completed", "model": MODEL, "output": [answer("ok")]}))
        self.assertEqual(self.send(), TurnResult("completed", "ok", status=200))
        body = json.loads(claude())
        body["content"][0]["text"] = "\ud800"
        self.reply(json.dumps(body).encode())
        self.assertEqual(self.send("claude"), TurnResult("withheld", "", 17, 0, 200))

    def test_bounded_reads_and_invalid_framing(self):
        for headers in ({"Content-Length": "-1"}, {"Content-Length": "3, 3"},
                        {"Content-Length": str(transport._BODY_LIMIT + 1)},
                        {"Content-Length": "1", "Transfer-Encoding": "chunked"},
                        {"Content-Encoding": "gzip"}):
            response = self.reply(headers=headers)
            self.assertEqual(self.send().outcome, "rejected")
            response.read1.assert_not_called()
        self.reply(claude(), headers={"Content-Length": "9999"})
        self.assertEqual(self.send("claude").outcome, "uncertain")
        with patch.object(transport, "_BODY_LIMIT", 8), patch.object(transport, "_ERROR_LIMIT", 8):
            for status in (200, 429):
                response = self.reply(b"x" * 200, status)
                self.assertEqual(self.send().outcome, "rejected" if status == 200 else "rate_limit")
                response.read1.assert_called_once_with(9)

    def test_network_failure_cancellation_and_wall_deadline(self):
        handler = signal.getsignal(signal.SIGALRM)
        for error, outcome in [(TimeoutError(TOKEN), "uncertain"), (OSError(PROMPT), "uncertain"),
                               (http.client.IncompleteRead(b"partial"), "uncertain"),
                               (KeyboardInterrupt(), "cancelled")]:
            response = self.reply()
            response.read1.side_effect = [delta("partial"), error]
            self.assertEqual(self.send().outcome, outcome)
            response.close.assert_called_once()
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))
            self.assertEqual(signal.getsignal(signal.SIGALRM), handler)
        response = self.reply()
        response.read1.side_effect = lambda n: signal.raise_signal(signal.SIGALRM)
        self.assertEqual(self.send().outcome, "uncertain")
        self.assertEqual(signal.getsignal(signal.SIGALRM), handler)
        self.reply(delta("partial") + completed())
        with patch("time.monotonic", side_effect=[10, 190]):
            self.assertEqual(self.send().outcome, "uncertain")
        self.conn.getresponse.side_effect = OSError(PROMPT)
        self.assertEqual(self.send().outcome, "uncertain")

    def test_saved_grant_and_expiry_use_protected_store(self):
        for alias in ("../demo", "sk-foo", "ghp_foo", "Demo", "a" * 33, None):
            with self.assertRaises(ValueError):
                transport.load_saved(alias)
        self.home.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            self.home.side_effect = None
            self.home.return_value = Path(tmp)
            base = Path(tmp) / ".route-assistant-chatgpt"
            base.mkdir(mode=0o700)
            host = {"id": "urn:uuid:00000000-0000-4000-8000-000000000000"}
            now = int(time.time())
            data = dict(alias="demo", issuer="https://auth.openai.com", subject="fixture",
                        client_id="fixture-client", ext_agent_host_id=host["id"], token_type="Bearer",
                        scopes="openid profile email offline_access resource.invoke chatgpt.tokens.use.direct".split(),
                        saved_at=now, expires_at=now + 5000, access_token=TOKEN,
                        id_token="mock-id", refresh_token="mock-renew")
            record = base / "account-demo.json"
            for path, body in ((base / "host.json", host), (record, data)):
                path.write_bytes(json_bytes(body))
                path.chmod(0o600)
            before = record.read_bytes()
            self.assertEqual(transport.load_saved("demo"), (TOKEN, now + 5000))
            self.assertEqual(record.read_bytes(), before)
            lock = base / ".lock"
            self.assertFalse(lock.exists())
            lock.mkdir()
            with self.assertRaises(ValueError):
                transport.load_saved("demo")
            self.assertTrue(lock.exists())
            lock.rmdir()
            for changes in ({"access_token": KEY}, {"expires_at": now + 60}, {"alias": "other"}):
                record.write_bytes(json_bytes(dict(data, **changes)))
                with self.assertRaises(ValueError) as caught:
                    transport.load_saved("demo")
                self.assertNotIn(TOKEN, str(caught.exception))
                self.assertNotIn(KEY, str(caught.exception))
                self.assertFalse(lock.exists())
            record.chmod(0o644)
            with self.assertRaises(ValueError):
                transport.load_saved("demo")
        self.https.assert_not_called()


if __name__ == "__main__":
    unittest.main()
