"""In-memory transport fixtures only. No provider processes, sign-ins or sockets."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dispatcher", ROOT / ".agents/skills/route-assistant/scripts/dispatch.py")
dispatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)
PROMPT = "Count the imaginary stars A and B."
BINARY = "/fixture/bin/copilot"
ANSWER = "Two imaginary stars."
TARGETS = {"openai-api": "chatgpt", "chatgpt-plan": "chatgpt", "anthropic-api": "claude",
           "workiq": "m365", "graph-beta": "m365", "github-cli": "github-cli"}


def request(name):
    data = dict(adapter=name, account="demo", task=dict(kind="general", allow=[TARGETS[name]],
                                                       prompt=PROMPT, data="synthetic"))
    if TARGETS[name] == "m365":
        data["task"]["kind"] = "work"
    else:
        data["model"] = "fictional-model"
    return data


def response(body, status=200):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return Mock(status=status, read=Mock(return_value=data))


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
        prefix = {"github-cli": "github_pat_", "openai-api": "sk-"}.get(name, "")
        self.credential.return_value = prefix + "fixture-only"
        result = dispatch.execute(request(name), BINARY if name == "github-cli" else None, live=True)
        self.confirm.assert_called_once()
        self.credential.assert_called_once()
        preview = self.display.call_args.args[0]
        self.assertEqual(preview["prompt"], PROMPT)
        self.assertEqual(preview["adapter"], name)
        self.assertNotIn("fixture-only", json.dumps([preview, result]))
        self.assertNotIn(PROMPT, json.dumps(result))
        return result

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

    def test_all_previews_are_offline(self):
        self.assertEqual(set(dispatch.ADAPTERS), set(TARGETS))
        for name, target in TARGETS.items():
            result = dispatch.execute(request(name), BINARY if name == "github-cli" else None)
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
        for name, changes in [("anthropic-api", dict(kind="artifact")), ("graph-beta", dict(data="public")),
                              ("github-cli", dict(prompt="@hidden")), ("github-cli", dict(prompt="/login"))]:
            data = request(name)
            data["task"].update(changes)
            with self.assertRaises(dispatch.Blocked):
                dispatch.execute(data, BINARY if name == "github-cli" else None, live=True)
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
        self.conn.getresponse.return_value = response(dict(status="completed", output=[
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
            b'data: {"type":"response.completed"}\n\n')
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

    def test_anthropic(self):
        self.conn.getresponse.return_value = response(dict(stop_reason="end_turn", content=[
            dict(type="thinking"), dict(type="text", text=ANSWER)]))
        self.assertEqual(self.approved("anthropic-api")["answer"], ANSWER)
        body, headers = self.calls("api.anthropic.com", ["/v1/messages"])
        self.assertEqual(body, dict(model="fictional-model", max_tokens=1024,
                                    messages=[dict(role="user", content=PROMPT)]))
        self.assertEqual(headers["x-api-key"], "fixture-only")
        self.assertIn("anthropic-version", headers)
        self.assertNotIn("Authorization", headers)

    def microsoft(self, name, host, path):
        self.conn.getresponse.side_effect = [
            response(dict(id="synthetic-id", turnCount=0), 201),
            response(dict(id="synthetic-id", turnCount=1, messages=[dict(text=PROMPT), dict(text=ANSWER)]))]
        self.assertEqual(self.approved(name)["answer"], ANSWER)
        body, headers = self.calls(host, [path, path + "/synthetic-id/chat"])
        self.assertEqual(json.loads(self.conn.request.call_args_list[0].kwargs["body"]), {})
        self.assertEqual(headers["Authorization"], "Bearer fixture-only")
        self.assertEqual(body, dict(message=dict(text=PROMPT), locationHint=dict(timeZone="UTC"),
                                    contextualResources=dict(webContext=dict(isWebEnabled=False))))

    def test_workiq(self):
        self.microsoft("workiq", "workiq.svc.cloud.microsoft", "/rest/conversations")

    def test_graph_beta(self):
        self.microsoft("graph-beta", "graph.microsoft.com", "/beta/copilot/conversations")

    def test_reject_path_injection(self):
        self.conn.getresponse.return_value = response(dict(id="../other"), 201)
        self.assertIsNone(self.approved("workiq")["sent"])
        self.assertEqual(self.conn.request.call_count, 1)
        self.assertEqual(self.conn.request.call_args.kwargs["body"], b"{}")

    def test_label_withheld(self):
        self.conn.getresponse.side_effect = [
            response(dict(id="cid"), 201),
            response(dict(id="cid", turnCount=1, messages=[dict(text=PROMPT),
                          dict(text=ANSWER, sensitivityLabel=dict(displayName="Synthetic"))]))]
        result = self.approved("workiq")
        self.assertNotIn("answer", result)
        self.assertIsNone(result["sent"])

    def test_github_cli_isolation(self):
        self.run.return_value = Mock(returncode=0, stdout=ANSWER.encode())
        with patch.object(Path, "is_file", return_value=True), patch("os.access", return_value=True):
            self.assertEqual(self.approved("github-cli")["answer"], ANSWER)
        self.https.assert_not_called()
        self.run.assert_called_once()
        args = self.run.call_args.args[0]
        options = self.run.call_args.kwargs
        self.assertEqual(args[0], BINARY)
        self.assertIn("--disable-builtin-mcps", args)
        self.assertIn("--deny-tool=read", args)
        self.assertIn("--no-auto-update", args)
        self.assertNotIn(PROMPT, str(args))
        self.assertNotIn("fixture-only", str(args))
        self.assertFalse(options["shell"])
        self.assertEqual(options["input"], PROMPT.encode())
        self.assertEqual(set(options["env"]), {"HOME","TMPDIR","PATH","COPILOT_HOME","COPILOT_GITHUB_TOKEN"})
        self.assertFalse(Path(options["cwd"]).exists())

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
