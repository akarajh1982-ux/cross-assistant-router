"""End-to-end offline acceptance tests at the HTTPS boundary, using only fictional data."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from assistant_relay import intake, session


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def sse(*objects):
    return b"".join(b"data: " + encoded(item) + b"\n\n" for item in objects)


def reply(body, status=200, stream=False):
    headers = {"Content-Type": "text/event-stream" if stream else "application/json"}
    return Mock(status=status, getheader=Mock(side_effect=headers.get),
                read1=Mock(side_effect=io.BytesIO(body).read))


def complete(index):
    usage = {"input_tokens": 100 * index, "output_tokens": index}
    text = "Fictional finding %d, وجهة نظر" % index
    if index % 2:
        return reply(sse(
            {"type": "response.output_text.delta", "delta": text},
            {"type": "response.completed", "response": {
                "status": "completed", "model": "test-o", "usage": usage, "output": [
                    {"type": "message", "role": "assistant", "status": "completed",
                     "content": [{"type": "output_text", "text": text}]}]}}), stream=True)
    return reply(encoded({"type": "message", "role": "assistant", "model": "test-c", "usage": usage,
                          "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}))


class OfflineAcceptance(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.home = Path(sandbox.name)
        self.access = "inert-local-fixture"
        self.key = "sk-ant-api03-" + "fixture-only"
        self.fixture = self.home / "never-disclose-filename.csv"
        self.fixture.write_text("name,count,email\nAster,9,team@example.invalid\n", encoding="utf-8")
        self.snapshot = intake.extract(self.fixture)
        self._registration()
        self.events = []
        self.prompts = []
        self.ui = Mock()
        self.ui.secret.return_value = self.key
        self.ui.confirm.return_value = True
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        stack.enter_context(patch.object(Path, "home", return_value=self.home))
        self.network = stack.enter_context(patch("socket.socket", side_effect=AssertionError("No sockets")))
        self.dns = stack.enter_context(patch("socket.getaddrinfo", side_effect=AssertionError("No DNS")))
        self.https = stack.enter_context(patch("http.client.HTTPSConnection"))
        self.providers = []

    def _registration(self):
        base = self.home / ".route-assistant-chatgpt"
        base.mkdir(mode=0o700)
        host = {"id": "urn:uuid:dddddddd-aaaa-4000-b000-dddddddddddd"}
        now = int(time.time())
        record = {
            "alias": "unit", "subject": "synthetic", "issuer": "https://auth.openai.com",
            "client_id": "mock-client", "ext_agent_host_id": host["id"],
            "saved_at": now - 20, "expires_at": now + 3600,
            "token_type": "Bearer", "access_token": self.access,
            "refresh_token": "inert-refresh", "id_token": "inert-id",
            "scopes": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct".split(),
        }
        for name, obj in (("host.json", host), ("account-unit.json", record)):
            path = base / name
            path.write_bytes(encoded(obj))
            path.chmod(0o600)

    def _exchange(self, responses, *, auto=False):
        connections = []
        for response in responses:
            connection = Mock()
            connection.getresponse.return_value = response
            connections.append(connection)
        self.https.side_effect = connections
        plan = session.Plan(mode="live", task="Review the fictional labels.", data="synthetic",
                            rounds=3, attachment=self.snapshot, alias="unit", auto=auto,
                            chatgpt_model="test-o", claude_model="test-c")
        rc = session.run(plan, self.ui, event_sink=self.events.append)
        self.assertEqual(len(responses), self.https.call_count)
        for index, connection in enumerate(connections, 1):
            host = "api.openai.com" if index % 2 else "api.anthropic.com"
            self.assertEqual(self.https.call_args_list[index - 1].args[0], host)
            connection.request.assert_called_once()
            connection.close.assert_called_once()
            request = connection.request.call_args
            body = json.loads(request.kwargs["body"])
            headers = request.kwargs["headers"]
            if index % 2:
                self.assertEqual(headers["Authorization"], "Bearer " + self.access)
                self.assertNotIn("x-api-key", headers)
                self.assertEqual(request.args[1], "/v1/responses")
                self.assertEqual(set(body), {"model", "input", "stream", "store"})
                prompt = body["input"][0]["content"]
            else:
                self.assertEqual(headers["x-api-key"], self.key)
                self.assertNotIn("Authorization", headers)
                self.assertEqual(request.args[1], "/v1/messages")
                self.assertEqual(set(body), {"model", "messages", "max_tokens"})
                prompt = body["messages"][0]["content"]
            self.prompts.append(prompt)
            self.assertIn("Aster,9,[removed]", prompt)
            self.assertIn("Review the fictional labels.", prompt)
            for earlier in range(1, index):
                self.assertIn("Fictional finding %d, وجهة نظر" % earlier, prompt)
            self.assertNotIn("Fictional finding %d," % index, prompt)
            for marker in (self.access, self.key, self.fixture.name, "team@example", "replacement-data"):
                self.assertNotIn(marker, prompt)
        for marker in ("Fictional", "Aster", "team@", self.fixture.name, self.access,
                       self.key, "inert-refresh", "test-o", "test-c", "replacement-data", "unit"):
            self.assertNotIn(marker, json.dumps(self.events))
        for marker in (self.access, self.key, "team@", "confidential error", "partial-draft"):
            self.assertNotIn(marker, str(self.ui.say.call_args_list))
        self.network.assert_not_called()
        self.dns.assert_not_called()
        return rc

    def test_full_exchange_bound_to_original_preview(self):
        def approve(phrase):
            if phrase.startswith("APPROVE FILE "):
                digest = hashlib.sha256(self.snapshot.text.encode()).hexdigest()
                self.assertEqual(phrase.split()[-1], digest[:16])
                self.fixture.write_text("replacement-data", encoding="utf-8")
            return True
        self.ui.confirm.side_effect = approve
        self.assertEqual(self._exchange([complete(i) for i in range(1, 7)]), 0)
        self.assertEqual([event["outcome"] for event in self.events], ["completed"] * 6)
        self.assertEqual(sum(row["input_tokens"] for row in self.events), 2100)
        self.assertEqual([row["chars"] for row in self.events], list(map(len, self.prompts)))
        self.assertEqual(sum(call.args[0].startswith("SEND ") for call in self.ui.confirm.call_args_list), 6)

    def test_quota_error_after_three_billable_turns_stops_everything(self):
        failure = reply(encoded({"error": {"type": "invalid_request_error",
                         "message": "The workspace spend limit is reached. confidential error"}}), 400)
        self.assertEqual(self._exchange([complete(1), complete(2), complete(3), failure], auto=True), 2)
        self.assertEqual([row["outcome"] for row in self.events],
                         ["completed", "completed", "completed", "limit"])
        self.assertIsNone(self.events[-1]["input_tokens"])
        self.ui.confirm.assert_any_call("AUTO FOR THIS SESSION")

    def test_openai_exhaustion_after_partial_stream_never_reaches_claude(self):
        failure = reply(sse(
            {"type": "response.output_text.delta", "delta": "partial-draft"},
            {"type": "response.failed", "response": {
                "error": {"code": "subscription_sharing_usage_limit_exceeded"},
                "usage": {"input_tokens": 172, "output_tokens": 3}}},
            {"type": "response.completed", "response": {"status": "completed"}}), stream=True)
        self.assertEqual(self._exchange([failure], auto=True), 2)
        self.assertEqual(self.events[0]["outcome"], "limit")
        self.assertEqual(self.events[0]["output_tokens"], 3)
        self.assertEqual(len(self.events), 1)

    def test_declined_auto_never_loads_any_credentials(self):
        self.ui.confirm.side_effect = lambda phrase: phrase != "AUTO FOR THIS SESSION"
        with patch.object(session.transport, "load_saved") as read:
            self.assertEqual(self._exchange([], auto=True), 2)
            read.assert_not_called()
        self.ui.secret.assert_not_called()
        self.assertEqual(self.events, [])
