"""Offline relay tests. No real credentials, account stores or connections."""

from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant_relay import intake, session, transport


TOKEN = "fixture-only"
KEY = "sk-ant-api03-fixture-only"
PLAN = session.Plan("live", "Invite friends to a moon picnic.", "synthetic",
                    alias="demo", chatgpt_model="moon-draft", claude_model="moon-review")
RESULT = transport.TurnResult


class LocalUI:
    def __init__(self):
        self.messages = []
        self.approvals = []
        self.reject = None
        self.secret = Mock(return_value=KEY)
        self.reply = Mock()

    def say(self, text):
        self.messages.append(text)

    def confirm(self, phrase):
        self.approvals.append(phrase)
        return phrase != self.reject

    @property
    def output(self):
        return "\n".join(self.messages)

    @property
    def previews(self):
        return [self.messages[i + 1] for i, message in enumerate(self.messages)
                if message.startswith("--- Exact prompt")]


class RelaySessionTests(unittest.TestCase):
    def setUp(self):
        self.ui = LocalUI()
        self.events = []
        self.saved = self._mock(transport, "load_saved", return_value=(TOKEN, 5000))
        self.send = self._mock(transport, "send_turn", return_value=RESULT("completed", "A draft."))
        self.time = self._mock(session, "time")
        self.time.time.return_value = 1000

    def _mock(self, target, name, **kwargs):
        applied = patch.object(target, name, **kwargs)
        self.addCleanup(applied.stop)
        return applied.start()

    def exchange(self, plan=PLAN, sink=None):
        return session.run(plan, self.ui, event_sink=sink or self.events.append)

    def test_exact_step_previews_alternation_and_metadata(self):
        attachment = intake.filter_text("Moon picnic\nContact a@example.org.")
        self.send.side_effect = [RESULT("completed", f"Draft {i}\nSEND 2 Claude", i, 0)
                                 for i in range(1, 7)]
        self.assertEqual(self.exchange(replace(PLAN, rounds=3, attachment=attachment)), 0)
        self.saved.assert_called_once_with("demo")
        self.ui.secret.assert_called_once_with()
        self.assertEqual(self.ui.approvals[:4], [
            "APPROVE FILE " + attachment.sha256[:16], "START SESSION", "ACCEPT COSTS",
            "USE SAVED demo",
        ])
        self.assertIn(attachment.sha256, self.ui.output)
        self.assertNotIn("a@example.org", self.ui.output)
        self.assertEqual(len(self.events), 6)
        self.assertEqual(len(self.ui.previews), 6)
        for index, (event, call, preview) in enumerate(
                zip(self.events, self.send.call_args_list, self.ui.previews), 1):
            provider, model, prompt, credential = call.args
            self.assertEqual(prompt, preview)
            self.assertEqual(self.ui.approvals[index + 3], f"SEND {index} {session.PROVIDERS[(index - 1) % 2]}")
            self.assertEqual((provider, model, credential),
                             ("chatgpt", "moon-draft", TOKEN) if index % 2
                             else ("claude", "moon-review", KEY))
            self.assertIn("> Moon picnic\n> Contact [removed].", prompt)
            self.assertNotIn(attachment.sha256, prompt)
            self.assertNotIn("Email addresses removed", prompt)
            self.assertEqual(prompt.count("\n> SEND 2 Claude"), index - 1)
            self.assertEqual(event, {
                "session": self.events[0]["session"], "time": 1000, "mode": "live",
                "rounds": 3, "turn": index, "provider": provider, "outcome": "completed",
                "attempted": True, "chars": len(prompt), "input_tokens": index, "output_tokens": 0,
            })
            self.assertRegex(event["session"], r"^[0-9a-f]{16}$")
        self.assertNotIn(TOKEN, self.ui.output)
        self.assertNotIn(KEY, self.ui.output)

    def test_distinct_auto_approval_and_first_prompt(self):
        self.assertEqual(self.exchange(replace(PLAN, auto=True, rounds=2)), 0)
        self.assertEqual(self.ui.approvals, [
            "START SESSION", "ACCEPT COSTS", "AUTO FOR THIS SESSION", "USE SAVED demo",
        ])
        self.assertEqual(self.ui.previews, [request.args[2] for request in self.send.call_args_list])
        self.assertEqual(len(self.events), 4)

    def test_all_consent_gates_are_required(self):
        attachment = intake.filter_text("A public excerpt.")
        for gate in ("APPROVE FILE " + attachment.sha256[:16], "START SESSION",
                     "ACCEPT COSTS", "AUTO FOR THIS SESSION", "USE SAVED demo"):
            with self.subTest(gate=gate):
                self.ui.reject = gate
                self.assertEqual(self.exchange(replace(PLAN, auto=True, attachment=attachment)), 2)
                self.saved.assert_not_called()
                self.ui.secret.assert_not_called()
                self.send.assert_not_called()
                self.assertFalse(self.events)

    def test_declined_second_turn_is_local_and_preserves_the_first_event(self):
        self.ui.reject = "SEND 2 Claude"
        self.assertEqual(self.exchange(), 2)
        self.send.assert_called_once()
        self.assertEqual([e["outcome"] for e in self.events], ["completed", "cancelled"])
        self.assertFalse(self.events[1]["attempted"])
        self.assertEqual(self.events[1]["chars"], len(self.ui.previews[1]))
        self.assertIn("No request sent this turn", self.ui.output)

    def test_invalid_setup_blocks_before_credentials(self):
        attachment = intake.filter_text("A public excerpt.")
        for plan in (
                replace(PLAN, data="work"), replace(PLAN, rounds=True), replace(PLAN, rounds=0),
                replace(PLAN, rounds=4), replace(PLAN, alias="../demo"),
                replace(PLAN, chatgpt_model="auto"), replace(PLAN, claude_model=KEY),
                replace(PLAN, alias="sk-fixture-only"), replace(PLAN, chatgpt_model=KEY),
                replace(PLAN, chatgpt_model="claude-opus-4-6"),
                replace(PLAN, claude_model="gpt-5-2"),
                replace(PLAN, task="x" * 4001), replace(PLAN, task="secret=fixture-value"),
                replace(PLAN, attachment=replace(attachment, text="Substituted.")),
                replace(PLAN, attachment=replace(attachment, sha256="0" * 64))):
            with self.subTest(plan=plan):
                self.assertEqual(self.exchange(plan), 2)
                self.saved.assert_not_called()
                self.ui.secret.assert_not_called()
                self.send.assert_not_called()
        self.assertNotIn(KEY, self.ui.output)
        self.assertNotIn("sk-fixture-only", self.ui.output)
        self.assertNotIn("Substituted.", self.ui.output)

    def test_both_credentials_and_full_expiry_margin_required(self):
        for value in ((TOKEN, 1420), (TOKEN, True), (KEY, 5000), ("", 5000)):
            with self.subTest(saved=value):
                self.saved.return_value = value
                self.assertEqual(self.exchange(), 2)
                self.ui.secret.assert_not_called()
        self.saved.side_effect = OSError("Never print this detail")
        self.assertEqual(self.exchange(), 2)
        self.assertNotIn("Never print this detail", self.ui.output)
        self.saved.side_effect = None
        self.saved.return_value = (TOKEN, 1421)
        self.ui.secret.return_value = TOKEN
        self.assertEqual(self.exchange(), 2)
        self.send.assert_not_called()

    def test_expiry_rechecked_after_approval(self):
        self.saved.return_value = (TOKEN, 1421)
        self.ui.confirm = self._confirm_with_delay
        self.assertEqual(self.exchange(), 2)
        self.send.assert_called_once()
        self.assertEqual(self.events[-1]["outcome"], "auth")
        self.assertFalse(self.events[-1]["attempted"])

    def test_saved_token_cannot_be_forwarded_as_the_other_provider_model(self):
        self.assertEqual(self.exchange(replace(PLAN, claude_model=TOKEN)), 2)
        self.send.assert_not_called()
        self.assertFalse(self.events)

    def _confirm_with_delay(self, phrase):
        if phrase == "SEND 2 Claude":
            self.time.time.return_value = 1181
        return True

    def test_every_provider_stop_is_terminal(self):
        for outcome in session.STOP_MESSAGES:
            with self.subTest(outcome=outcome):
                self.events.clear()
                self.send.reset_mock()
                self.send.side_effect = [RESULT("completed", "First reply."), RESULT(
                    outcome, "Do not print this partial reply", 5, 7)]
                self.assertEqual(self.exchange(replace(PLAN, rounds=3)), 2)
                self.assertEqual(self.send.call_count, 2)
                self.assertEqual([e["outcome"] for e in self.events], ["completed", outcome])
                self.assertTrue(self.events[-1]["attempted"])
                self.assertNotIn("Do not print this partial reply", self.ui.output)

    def test_unknown_usage_is_distinct_from_zero_and_known_counts_can_stop(self):
        self.send.return_value = RESULT("completed", "Answer.", None, 64_000)
        self.assertEqual(self.exchange(), 2)
        self.send.assert_called_once()
        self.assertEqual(self.events[0]["input_tokens"], None)
        self.assertEqual(self.events[1]["outcome"], "usage_cap")
        self.assertFalse(self.events[1]["attempted"])
        self.assertIn("unknown input tokens", self.ui.output)
        self.assertIn("64,000 tokens + unknown", self.ui.output)

    def test_context_and_total_limits_stop_before_next_call(self):
        self.send.return_value = RESULT("completed", "x" * 12_000)
        plan = replace(PLAN, rounds=3, task="y" * 4000, attachment=intake.filter_text("z" * 16_000))
        self.assertEqual(self.exchange(plan), 2)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.events[-1]["outcome"], "context_limit")
        self.assertFalse(self.events[-1]["attempted"])
        self.send.reset_mock()
        self.events.clear()
        self.send.return_value = RESULT("completed", "x" * 4600)
        self.assertEqual(self.exchange(plan), 2)
        self.assertEqual(self.send.call_count, 5)
        self.assertEqual(self.events[-1]["outcome"], "context_limit")
        self.assertLess(sum(e["chars"] for e in self.events), 180_000)

    def test_sensitive_or_oversized_answer_is_withheld_with_usage(self):
        for raw in (f"Echo {KEY}", f"Echo {TOKEN}", "secret=unsafe", "unsafe\x1b[31m",
                    "private " * 1600, " \t "):
            with self.subTest(raw=raw[:24]):
                self.events.clear()
                self.send.reset_mock()
                self.send.return_value = RESULT("completed", raw, 33, 4)
                self.assertEqual(self.exchange(), 2)
                self.send.assert_called_once()
                self.assertEqual(self.events[0]["outcome"], "withheld")
                self.assertEqual(self.events[0]["input_tokens"], 33)
                self.assertEqual(self.events[0]["output_tokens"], 4)
                self.assertNotIn(raw, self.ui.output)
                self.assertIn("received but withheld", self.ui.output)

    def test_step_redaction_requires_a_fresh_forwarding_approval(self):
        self.send.return_value = RESULT("completed", "Contact a@example.org.", 5, 6)
        self.ui.reject = "SEND 2 Claude"
        self.assertEqual(self.exchange(), 2)
        self.send.assert_called_once()
        self.assertIn("> Contact [removed].", self.ui.previews[1])
        self.assertNotIn("a@example.org", self.ui.output)
        self.events.clear()
        self.assertEqual(self.exchange(replace(PLAN, auto=True)), 2)
        self.assertEqual(self.events[0]["outcome"], "withheld")
        self.assertEqual(self.events[0]["output_tokens"], 6)
        self.assertEqual(self.send.call_count, 2)

    def test_storage_failure_and_send_interrupt_never_retry(self):
        sink = Mock(side_effect=OSError("private storage detail"))
        self.assertEqual(self.exchange(sink=sink), 2)
        sink.assert_called_once()
        self.send.assert_called_once()
        self.assertNotIn("private storage detail", self.ui.output)
        self.assertIn("Could not save", self.ui.output)
        self.send.side_effect = KeyboardInterrupt
        self.assertEqual(self.exchange(), 2)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.events[0]["outcome"], "cancelled")
        self.assertTrue(self.events[0]["attempted"])

    def test_explicit_storage_failure_blocks_the_next_provider(self):
        sink = Mock(return_value=False)
        self.assertEqual(self.exchange(sink=sink), 2)
        sink.assert_called_once()
        self.send.assert_called_once()
        self.assertIn("Could not save", self.ui.output)

    def test_manual_stop_markers_and_no_credentials(self):
        for marker, outcome in (("/stop", "cancelled"), ("/limit", "limit")):
            self.events.clear()
            self.ui.reply.side_effect = ["A public draft.", marker]
            self.assertEqual(self.exchange(session.Plan("manual", "Task", "public")), 2)
            self.assertEqual([e["outcome"] for e in self.events], ["completed", outcome])
            self.assertFalse(any(e["attempted"] for e in self.events))
            self.assertTrue(all(e["input_tokens"] is None for e in self.events))
            self.saved.assert_not_called()
            self.send.assert_not_called()
            self.ui.secret.assert_not_called()


if __name__ == "__main__":
    unittest.main()
