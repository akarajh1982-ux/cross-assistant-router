"""In-memory transport fixtures only. No provider processes, sign-ins or sockets."""
import importlib.util
import json
import os
import tempfile
import signal
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dispatcher", ROOT / ".agents/skills/route-assistant/scripts/dispatch.py")
dispatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)
PROMPT = "Count the imaginary stars A and B."
ANSWER = "Two imaginary stars."
TARGETS = {"openai-api": "chatgpt", "chatgpt-plan": "chatgpt", "anthropic-api": "claude"}


def request(name):
    return dict(adapter=name, account="demo", model="fictional-model",
                task=dict(kind="general", allow=[TARGETS[name]], prompt=PROMPT, data="synthetic"))


def response(body, status=200):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return Mock(status=status, getheader=Mock(return_value=None), read=Mock(return_value=data))


def event(kind, **fields):
    return b"data: " + json.dumps(dict(type=kind, **fields)).encode() + b"\n\n"


def openai_answer(text):
    return dict(status="completed", output=[dict(type="message", role="assistant", status="completed",
                                                content=[dict(type="output_text", text=text)])])


def complete(text):
    return event("response.completed", response=openai_answer(text))


class Dispatch(unittest.TestCase):
    def mock(self, name, **kwargs):
        item = patch(name, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def setUp(self):
        self.network = self.mock("socket.socket", side_effect=AssertionError("socket forbidden"))
        self.dns = self.mock("socket.getaddrinfo", side_effect=AssertionError("DNS forbidden"))
        self.child = self.mock("subprocess.Popen", side_effect=AssertionError("process forbidden"))
        self.run = self.mock("subprocess.run")
        self.https = self.mock("http.client.HTTPSConnection")
        self.conn = self.https.return_value
        self.credential = self.mock("getpass.getpass", return_value="fixture-only")
        self.confirm = self.mock("builtins.input", return_value="NO")
        for stream in ("stdin", "stdout", "stderr"):
            self.mock("sys." + stream + ".isatty", return_value=True)
        display = patch.object(dispatch, "show")
        self.addCleanup(display.stop)
        self.display = display.start()

    def tearDown(self):
        for forbidden in (self.network, self.dns, self.child):
            forbidden.assert_not_called()

    def approved(self, name):
        self.confirm.return_value = "SEND ONCE " + name + " demo"
        # Inert literal fixtures to exercise input format checks. All transports are mocked.
        prefix = {"openai-api": "sk-", "anthropic-api":"sk-ant-api03-"}.get(name, "")
        self.credential.return_value = prefix + "fixture-only"
        result = dispatch.execute(request(name), live=True)
        self.confirm.assert_called_once()
        self.credential.assert_called_once()
        preview = self.display.call_args.args[0]
        self.assertEqual(preview["prompt"], PROMPT)
        self.assertEqual(preview["adapter"], name)
        self.assertNotIn("fixture-only", json.dumps([preview, result]))
        self.assertNotIn(PROMPT, json.dumps(result))
        return result

    def assert_withheld(self, name, raw):
        for mock in (self.https, self.confirm, self.credential, self.display):
            mock.reset_mock()
        self.conn.getresponse.return_value = response(raw)
        result = self.approved(name)
        self.assertIsNone(result["sent"])
        self.assertNotIn("answer", result)
        self.assertNotIn("partial-draft", json.dumps(result))
        self.assertNotIn("private diagnostics", json.dumps(result))
        self.conn.request.assert_called_once()
        self.conn.close.assert_called_once()

    def calls(self, host, paths):
        self.run.assert_not_called()
        self.assertEqual(self.https.call_count, len(paths))
        for call in self.https.call_args_list:
            self.assertEqual(call.args, (host,))
            self.assertEqual(call.kwargs, {"timeout": 60})
        calls = self.conn.request.call_args_list
        self.assertEqual([c.args for c in calls], [("POST", path) for path in paths])
        bodies = [json.loads(c.kwargs["body"]) for c in calls]
        self.assertEqual(json.dumps(bodies).count(PROMPT), 1)
        self.assertNotIn("demo", json.dumps(bodies))
        self.assertEqual(self.conn.close.call_count, len(paths))
        return bodies[-1], calls[-1].kwargs["headers"]

    def test_saved_alias_needs_two_approvals_and_never_falls_back(self):
        data = request("chatgpt-plan")
        with patch.object(dispatch, "stored_access", side_effect=FileNotFoundError) as read:
            self.assertFalse(dispatch.execute(data, saved=True)["sent"])
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(request("openai-api"), saved=True, live=True)
            for choices in (["NO"], ["SEND ONCE chatgpt-plan demo", "NO"]):
                self.confirm.side_effect = choices
                with self.assertRaises(dispatch.Blocked):
                    dispatch.execute(data, saved=True, live=True)
            read.assert_not_called()
            self.confirm.side_effect = ["SEND ONCE chatgpt-plan demo", "USE SAVED demo"]
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(data, saved=True, live=True)
            read.assert_called_once_with("demo")
        self.https.assert_not_called()
        self.credential.assert_not_called()

    def test_saved_registration_is_bound_and_expires(self):
        data = dict(alias="demo", issuer="https://auth.openai.com", subject="fictional-user",
                    client_id="fixture-client", ext_agent_host_id="urn:uuid:00000000-0000-4000-8000-000000000000", token_type="Bearer",
                    scopes="openid email profile offline_access resource.invoke chatgpt.tokens.use.direct".split(),
                    saved_at=10, expires_at=200, access_token="fixture-only", id_token="mock-id", refresh_token="mock-renew")
        host = dict(id="urn:uuid:00000000-0000-4000-8000-000000000000")
        self.assertEqual(dispatch.checked_access("demo",host,data,20), "fixture-only")
        for changes in [dict(alias="other"),dict(issuer="elsewhere"),dict(client_id="dynamic_agent_client"),
                        dict(ext_agent_host_id="other"),dict(scopes=["openid"]),dict(expires_at=80)]:
            with self.assertRaises(dispatch.Blocked):
                dispatch.checked_access("demo",host,dict(data,**changes),20)

    def test_saved_plan_uses_only_selected_registration_once(self):
        self.confirm.side_effect = ["SEND ONCE chatgpt-plan demo", "USE SAVED demo"]
        self.conn.getresponse.return_value = response(
            event("response.output_text.delta", delta="mock answer") + complete("mock answer"))
        with patch.object(dispatch,"stored_access",return_value="fixture-only") as read:
            result = dispatch.execute(request("chatgpt-plan"), saved=True, live=True)
            read.assert_called_once_with("demo")
        self.assertEqual(result["answer"],"mock answer")
        self.assertNotIn("fixture-only",json.dumps(result))
        self.credential.assert_not_called()
        self.calls("api.openai.com",["/v1/responses"])

    def test_no_secrets_in_preview_or_approval(self):
        for prompt in ["Bearer fixture-only", "refresh_token=example", "id_token=example",
                       "code_verifier: mock", "-----BEGIN " + "PRIVATE KEY-----"]:
            data = request("chatgpt-plan")
            data["task"]["prompt"] = prompt
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(data, live=True)
        self.display.assert_not_called()
        self.confirm.assert_not_called()
        self.credential.assert_not_called()
        self.https.assert_not_called()

    def test_reject_secret_like_alias_or_model_before_approval(self):
        for key in ("account", "model"):
            data = request("openai-api")
            data[key] = "sk-" + "synthetic-example"
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(data, live=True)
        self.display.assert_not_called()
        self.confirm.assert_not_called()
        self.credential.assert_not_called()
        self.https.assert_not_called()

    def test_tls_key_logging_blocks_before_approval(self):
        with patch.dict(os.environ, {"SSLKEYLOGFILE": "example"}), self.assertRaises(dispatch.Blocked):
            dispatch.execute(request("openai-api"), live=True)
        self.credential.assert_not_called()
        self.https.assert_not_called()

    def test_cross_provider_material_is_blocked(self):
        for name, fixture in [("chatgpt-plan","github_pat_example"),("chatgpt-plan","sk-example"),
                              ("anthropic-api","sk-ant-admin-mock"),("anthropic-api","sk-example"),
                              ("openai-api","sk-ant-example"),("chatgpt-plan","ghp_example")]:
            self.confirm.return_value = "SEND ONCE " + name + " demo"
            self.credential.return_value = fixture
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(request(name),live=True)
        self.https.assert_not_called()

    def test_saved_files_and_lock_in_synthetic_home(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            base = Path(tmp) / ".route-assistant-chatgpt"
            base.mkdir(mode=0o700)
            host = base / "host.json"
            account = base / "account-demo.json"
            lock = base / ".lock"
            for file in (host, account):
                with os.fdopen(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
                    json.dump({"expires_at": 200} if file == account else {}, stream)
            with patch.object(dispatch, "checked_access", return_value="fixture") as validation:
                self.assertEqual(dispatch.stored_access("demo"),"fixture")
                self.assertEqual(dispatch.stored_grant("demo"), ("fixture", 200))
                self.assertFalse(lock.exists())
                lock.mkdir()
                with self.assertRaises(FileExistsError):
                    dispatch.stored_access("demo")
                self.assertTrue(lock.exists())
                lock.rmdir()
                account.unlink()
                account.symlink_to(host)
                with self.assertRaises(OSError):
                    dispatch.stored_access("demo")
                self.assertFalse(lock.exists())
                account.unlink()
                os.link(host,account)
                with self.assertRaises(dispatch.Blocked):
                    dispatch.stored_access("demo")
                self.assertFalse(lock.exists())
                self.assertEqual(validation.call_count, 2)

    def test_deadline_interrupts_once_and_restores_handler(self):
        original = signal.getsignal(signal.SIGALRM)
        def stall():
            signal.raise_signal(signal.SIGALRM)
        self.conn.getresponse.side_effect = stall
        result = self.approved("openai-api")
        self.assertIsNone(result["sent"])
        self.assertEqual(signal.getsignal(signal.SIGALRM),original)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL),(0,0))
        self.calls("api.openai.com",["/v1/responses"])

    def test_oversized_or_truncated_response_is_withheld(self):
        for length, raw in [(None, b"x" * (dispatch.LIMIT + 1)), ("7", b"{}"),
                            (str(dispatch.LIMIT + 1), b""), ("-2", b"{}")]:
            reply = response(raw)
            reply.getheader.return_value = length
            self.conn.getresponse.return_value = reply
            with self.assertRaises(dispatch.Failed):
                dispatch.post("example.invalid", "/", {}, {})
        self.assertEqual(self.conn.close.call_count, 4)

    def test_incomplete_completion_event_returns_no_text(self):
        self.conn.getresponse.return_value = response(
            b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'
            b'data: {"type":"response.completed"}\n\n')
        result = self.approved("chatgpt-plan")
        self.assertIsNone(result["sent"])
        self.assertNotIn("answer", result)
        self.calls("api.openai.com", ["/v1/responses"])

    def test_completion_with_failed_status_returns_no_text(self):
        self.conn.getresponse.return_value = response(
            b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'
            b'data: {"type":"response.completed","response":{"status":"failed"}}\n\n')
        result = self.approved("chatgpt-plan")
        self.assertIsNone(result["sent"])
        self.assertNotIn("answer", result)
        self.calls("api.openai.com",["/v1/responses"])

    def test_echoed_credential_not_returned(self):
        self.conn.getresponse.return_value = response(dict(type="message", role="assistant", stop_reason="end_turn",
            content=[dict(type="text",text="sk-ant-api03-" + "fixture-only")]))
        result = self.approved("anthropic-api")
        self.assertNotIn("answer", result)
        self.assertIsNone(result["sent"])

    def test_all_previews_are_offline(self):
        self.assertEqual(set(dispatch.ADAPTERS), set(TARGETS))
        for name, target in TARGETS.items():
            result = dispatch.execute(request(name))
            self.assertIs(result["sent"], False)
            self.assertEqual(result["destination"], target)
        for mock in (self.run, self.https, self.credential, self.confirm):
            mock.assert_not_called()

    def test_no_implicit_switch_or_extra_fields(self):
        for changes in [dict(adapter="personal"), dict(adapter="copilot"), dict(adapter="anthropic-api"),
                        dict(url="fake"), dict(token="fixture"), dict(model="auto"), dict(model="--flag"),
                        dict(account="bad\nlabel"), dict(approved=True)]:
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(dict(request("chatgpt-plan"), **changes), live=True)
        for changes in [dict(kind="code"), dict(data="private"), dict(data="unknown"),
                        dict(data="secret"), dict(allow=[]), dict(target="claude"),
                        dict(target="copilot"), dict(kind="github"), dict(allow=["claude","chatgpt"])]:
            data = request("openai-api")
            data["task"].update(changes)
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(data, live=True)
        data = request("anthropic-api")
        data["task"]["kind"] = "artifact"
        with self.assertRaises(dispatch.Blocked):
            dispatch.execute(data, live=True)
        for mock in (self.confirm, self.credential, self.run, self.https):
            mock.assert_not_called()

    def test_confirmation_and_tty_are_required(self):
        for approval in ("", "yes", "SEND ONCE openai-api other", "SEND ONCE chatgpt-plan demo"):
            self.confirm.return_value = approval
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(request("openai-api"), live=True)
        self.confirm.return_value = "SEND ONCE openai-api demo"
        with patch("sys.stdout.isatty", return_value=False), self.assertRaises(dispatch.Blocked):
            dispatch.execute(request("openai-api"), live=True)
        self.credential.assert_not_called()
        self.https.assert_not_called()

    def test_no_credential_or_wrong_billing_type(self):
        for adapter, value in [("openai-api", ""), ("chatgpt-plan", "sk-fixture"),
                               ("openai-api", "wrong"), ("anthropic-api", "x\ny")]:
            self.confirm.return_value = "SEND ONCE " + adapter + " demo"
            self.credential.return_value = value
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(request(adapter), live=True)
        self.https.assert_not_called()

    def test_openai(self):
        self.conn.getresponse.return_value = response(dict(status="completed", model="resolved-model", output=[
            dict(type="reasoning"), dict(type="message", role="assistant",
                                         content=[dict(type="output_text", text=ANSWER)])]))
        self.assertEqual(self.approved("openai-api")["answer"], ANSWER)
        body, headers = self.calls("api.openai.com", ["/v1/responses"])
        self.assertEqual(body, dict(model="fictional-model", store=False, max_output_tokens=1024,
                                    input=[dict(role="user", content=PROMPT)]))
        self.assertEqual(headers["Authorization"], "Bearer sk-fixture-only")

    def test_plan_sse(self):
        self.conn.getresponse.return_value = response(
            b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"Two "}\n\n'
            b'data: {"type":"response.output_text.delta","delta":"imaginary stars."}\n\n'
            + event("response.output_text.done", text=ANSWER) + complete(ANSWER) + b"data: [DONE]\n\n")
        self.assertEqual(self.approved("chatgpt-plan")["answer"], ANSWER)
        body, headers = self.calls("api.openai.com", ["/v1/responses"])
        self.assertEqual(body, dict(model="fictional-model", stream=True, store=False,
                                    input=[dict(role="user", content=PROMPT)]))
        self.assertEqual(headers["Authorization"], "Bearer fixture-only")

    def test_incomplete_stream(self):
        self.conn.getresponse.return_value = response(
            b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n')
        result = self.approved("chatgpt-plan")
        self.assertIsNone(result["sent"])
        self.assertNotIn("answer", result)
        self.calls("api.openai.com", ["/v1/responses"])

    def test_plan_stream_rejects_conflicts_and_refusals(self):
        first = event("response.output_text.delta", delta="partial-draft")
        final = complete("partial-draft")
        mixed = openai_answer("partial-draft")
        mixed["output"][0]["content"].append(dict(type="refusal", refusal="private diagnostics"))
        for tail in (event("response.output_text.done", text="different") + final,
                     event("response.output_text.done", text="partial-draft") + complete("different"),
                     event("response.content_part.done", part=dict(type="output_text", text="different")) + final,
                     event("response.output_item.done", item=openai_answer("different")["output"][0]) + final,
                     event("response.completed", response=dict(status="completed")),
                     event("response.completed", response=mixed),
                     event("response.refusal.delta", delta="declined") + final,
                     event("response.refusal.done", refusal="declined") + final,
                     event("response.content_part.done", part=dict(type="refusal")) + final,
                     event("response.output_item.done", item=mixed["output"][0]) + final,
                     event("response.failed", response={"error": {"message": "private diagnostics"}}) + final,
                     event("response.incomplete", response={"status": "incomplete"}) + final,
                     event("error", message="private diagnostics") + final,
                     event("response.output_text.done", text="partial-draft") + first + final,
                     final + event("response.failed", response={"status": "failed"}),
                     b'event: response.failed\n' + final, final[:-1],
                     b'data: {"type":"response.failed","type":"response.completed"}\n\n' + final):
            with self.subTest(tail=tail):
                self.assert_withheld("chatgpt-plan", first + tail)

    def test_api_paths_reject_refusal_or_incomplete_mixed_content(self):
        for block in ({"type": "refusal", "refusal": "private diagnostics"},
                      {"type": "function_call"}, {"type": "output_text", "text": None}):
            body = openai_answer("partial-draft")
            body["output"][0]["content"].append(block)
            self.assert_withheld("openai-api", body)
        for fields in ({"status": "incomplete"}, {"error": {}}, {"incomplete_details": {}}):
            self.assert_withheld("openai-api", dict(openai_answer("partial-draft"), **fields))
        for fields in ({"status": "incomplete"}, {"role": "user"}):
            body = openai_answer("partial-draft")
            body["output"][0].update(fields)
            self.assert_withheld("openai-api", body)
        body = dict(type="message", role="assistant", stop_reason="end_turn",
                    content=[dict(type="text", text="partial-draft")])
        for reason in ("max_tokens", "refusal", "pause_turn", "tool_use"):
            self.assert_withheld("anthropic-api", dict(body, stop_reason=reason))
        for block in ({"type": "refusal"}, {"type": "tool_use"}, {"type": "text", "text": None}):
            self.assert_withheld("anthropic-api", dict(body, content=body["content"] + [block]))
        self.assert_withheld("anthropic-api", dict(body, error={"message": "private diagnostics"}))

    def test_anthropic(self):
        self.conn.getresponse.return_value = response(dict(type="message", role="assistant",
            model="resolved-model", stop_reason="end_turn", content=[
            dict(type="thinking"), dict(type="text", text=ANSWER)]))
        self.assertEqual(self.approved("anthropic-api")["answer"], ANSWER)
        body, headers = self.calls("api.anthropic.com", ["/v1/messages"])
        self.assertEqual(body, dict(model="fictional-model", max_tokens=1024,
                                    messages=[dict(role="user", content=PROMPT)]))
        self.assertEqual(headers["x-api-key"], "sk-ant-api03-" + "fixture-only")
        self.assertIn("anthropic-version", headers)
        self.assertNotIn("Authorization", headers)

    def test_manual_only_and_removed_routes_block_before_approval(self):
        with patch.object(dispatch, "stored_access") as read:
            for name in ("copilot", "github", "github-cli", "workiq", "graph-beta", "personal", "m365"):
                with self.assertRaises(dispatch.Blocked):
                    dispatch.execute(dict(request("openai-api"), adapter=name), live=True)
            for name in TARGETS:
                for kind in ("work", "github", "general", "research", "analysis"):
                    data = request(name)
                    data["task"].update(kind=kind, target="copilot", allow=["copilot", TARGETS[name]])
                    with self.assertRaises(dispatch.Blocked):
                        dispatch.execute(data, live=True, saved=name == "chatgpt-plan")
            for spy in (read, self.display, self.confirm, self.credential, self.run, self.https):
                spy.assert_not_called()

    def test_plan_auth_error_no_refresh(self):
        self.conn.getresponse.return_value = response({"message":"fixture-only"}, 401)
        self.assertIsNone(self.approved("chatgpt-plan")["sent"])
        self.calls("api.openai.com", ["/v1/responses"])

    def test_rate_limit_no_fallback(self):
        self.conn.getresponse.return_value = response({"message":"fixture-only"}, 429)
        self.assertIsNone(self.approved("chatgpt-plan")["sent"])
        self.calls("api.openai.com", ["/v1/responses"])

    def test_redirect_no_retry(self):
        self.conn.getresponse.return_value = response({"message":"fixture-only"}, 302)
        result = self.approved("openai-api")
        self.assertIsNone(result["sent"])
        self.assertNotIn("answer", result)
        self.calls("api.openai.com", ["/v1/responses"])

    def test_timeout_no_fallback_or_error_leak(self):
        self.conn.getresponse.side_effect = TimeoutError("fixture-only " + PROMPT)
        result = self.approved("anthropic-api")
        self.assertIsNone(result["sent"])
        self.calls("api.anthropic.com", ["/v1/messages"])


if __name__ == "__main__":
    unittest.main()
