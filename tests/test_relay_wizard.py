"""Exercise the actual terminal reader with a synthetic PTY and fake providers."""

from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant_relay import intake, transport, wizard


KEY = "sk-ant-api03-fixture-only"
START = [
    ("Type PUBLIC or SYNTHETIC", "SYNTHETIC"),
    ("Task", "Plan a picnic.\nعلى القمر\n/done"),
    ("Enter a path to read it locally, or press Enter to skip", ""),
    ("Rounds · 1 to 3, two turns each [1]", ""),
]
LIVE = [
    ("Saved ChatGPT alias", "demo"),
    ("Exact ChatGPT model ID", "moon-draft"),
    ("Exact Claude API model ID", "moon-review"),
    ("Press Enter to approve each turn, or type AUTO for automatic forwarding", ""),
    ("Type START SESSION to continue. Anything else cancels", "START SESSION"),
    ("Type ACCEPT COSTS to continue. Anything else cancels", "ACCEPT COSTS"),
    ("Type USE SAVED demo to continue. Anything else cancels", "USE SAVED demo"),
    ("Claude Developer API key · hidden, this session only", KEY),
]


def _child(mode):
    import fcntl

    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    before = termios.tcgetattr(0)

    def load(alias):
        print("TEST loaded", alias, flush=True)
        return "fixture-only", 10**10

    def send(provider, model, prompt, credential):
        print("TEST sent", provider, flush=True)
        return transport.TurnResult("completed", "A public reply.", 5, 4)

    with patch.object(transport, "load_saved", load), patch.object(transport, "send_turn", send):
        result = wizard.run(mode, event_sink=lambda event: print(
            "TEST event", event["outcome"], flush=True))
    restored = termios.tcgetattr(0) == before
    print("TEST exit", result, "restored", restored, flush=True)


class WizardTests(unittest.TestCase):
    def interact(self, mode, steps, **environment):
        fd, slave = pty.openpty()
        command = "import runpy,sys; runpy.run_path(sys.argv[1])['_child'](sys.argv[2])"
        child = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", "-c", command, str(Path(__file__).resolve()), mode],
            stdin=slave, stdout=slave, stderr=slave, env=environment, start_new_session=True,
        )
        os.close(slave)

        output = bytearray()
        position = 0
        deadline = time.monotonic() + 8

        def wait_for(prompt):
            nonlocal position
            data = prompt.encode()
            while output.find(data, position) < 0:
                if not select.select([fd], [], [], max(0, deadline - time.monotonic()))[0]:
                    self.fail(f"Missing prompt {prompt!r} after {output.decode(errors='replace')}")
                chunk = os.read(fd, 8192)
                if not chunk:
                    self.fail("Terminal closed before the expected prompt.")
                output.extend(chunk)
            position = output.index(data, position) + len(data)

        try:
            for prompt, answer in steps:
                wait_for(prompt + " > ")
                os.write(fd, answer.encode() + (b"" if answer == "\x03" else b"\n"))
            wait_for("restored True")
            self.assertEqual(child.wait(timeout=2), 0)
            return output.decode().replace("\r\n", "\n")
        finally:
            os.close(fd)
            child.kill()
            child.wait()

    def test_real_terminal_step_and_hidden_key(self):
        output = self.interact("live", START + LIVE + [
            ("Type SEND 1 ChatGPT to continue. Anything else cancels", "SEND 1 ChatGPT"),
            ("Type SEND 2 Claude to continue. Anything else cancels", "SEND 2 Claude"),
        ])
        self.assertIn("TEST exit 0", output)
        self.assertIn("> على القمر", output)
        self.assertLess(output.index("Task preview"), output.index("Saved ChatGPT alias"))
        self.assertLess(output.index("ACCEPT COSTS"), output.index("TEST loaded"))
        self.assertEqual(output.count("TEST loaded"), 1)
        self.assertEqual(output.count("TEST sent"), 2)
        self.assertNotIn(KEY, output)
        self.assertNotIn("fixture-only", output)

    def test_paste_cannot_approve_a_future_gate(self):
        for steps in (
                [("Type PUBLIC or SYNTHETIC", "PUBLIC\nTask\n/done\n\n\nSTART SESSION")],
                START + LIVE[:4] + [
                    ("Type START SESSION to continue. Anything else cancels",
                     "START SESSION\nACCEPT COSTS\nUSE SAVED demo")],
                START + LIVE[:-1] + [
                    ("Claude Developer API key · hidden, this session only", KEY + "\nSEND 1 ChatGPT")]):
            with self.subTest(steps=steps):
                output = self.interact("live", steps)
                self.assertIn("TEST exit 2", output)
                self.assertNotIn("TEST sent", output)
                self.assertNotIn(KEY, output)

    def test_manual_multiline_and_limit(self):
        output = self.interact("manual", START + [
            ("Type START SESSION to continue. Anything else cancels", "START SESSION"),
            ("Reply", "One line\nSTART SESSION\nSEND 2 Claude\n/done"),
            ("Reply", "/limit"),
        ])
        self.assertIn("TEST exit 2", output)
        self.assertIn("> One line\n> START SESSION\n> SEND 2 Claude", output)
        self.assertIn("TEST event completed", output)
        self.assertIn("TEST event limit", output)
        self.assertNotIn("TEST sent", output)
        self.assertNotIn("TEST loaded", output)

    def test_custom_preview_is_offline_and_does_not_ask_for_transfer_permission(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Example Supplies.csv"
            path.write_text("Item,Count,Email\nBlanket,4,test@example.org", encoding="utf-8")
            output = self.interact("preview", START[:2] + [
                (START[2][0], f'"{path}"'), (START[3][0], "2"),
            ])
        self.assertIn("TEST exit 0", output)
        self.assertIn("Offline preview", output)
        self.assertEqual(output.count("--- Exact prompt"), 1)
        self.assertEqual(output.count("--- Illustrative prompt"), 3)
        self.assertEqual(output.count("> Blanket,4,[removed]"), 5)
        self.assertIn("Placeholder for ChatGPT’s accepted reply in round 1", output)
        self.assertIn("Placeholder for Claude’s accepted reply in round 1", output)
        self.assertIn("Turn 4/4 · Claude", output)
        for forbidden in ("test@example.org", path.name, "TEST loaded", "TEST sent", "TEST event",
                          "APPROVE FILE", "START SESSION", "ACCEPT COSTS", "USE SAVED", "Reply > "):
            self.assertNotIn(forbidden, output)

    def test_cancel_restores_terminal_and_blocks_unsafe_env(self):
        output = self.interact("live", START + LIVE[:-1] + [
            ("Claude Developer API key · hidden, this session only", "\x03")])
        self.assertIn("TEST exit 2", output)
        self.assertNotIn("TEST sent", output)
        for name in ("SSLKEYLOGFILE", "PYTHONINSPECT", "PYTHONBREAKPOINT"):
            output = self.interact("live", [], **{name: "unsafe-fixture"})
            self.assertIn("TEST exit 2", output)
            self.assertNotIn("Type PUBLIC", output)

    def test_blocked_task_is_not_repeated_or_read_as_a_file(self):
        output = self.interact("manual", START[:1] + [("Task", f"secret={KEY}\n/done")])
        self.assertIn("TEST exit 2", output)
        self.assertNotIn(KEY, output)
        self.assertNotIn("Enter a path", output)

    def test_drag_path_and_quoted_path_are_literal(self):
        literal = "/tmp/A view $(false) $x [1].txt"
        self.assertEqual(wizard._path(literal), literal)
        self.assertEqual(wizard._path(f"'{literal}'"), literal)
        self.assertEqual(wizard._path(f'"{literal}"'), literal)
        self.assertEqual(wizard._path("/tmp/Party\\ Notes.txt "), "/tmp/Party Notes.txt")
        with self.assertRaises(ValueError):
            wizard._path("'a.txt' 'b.txt'")

    def test_approved_snapshot_is_local_and_file_name_is_private(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Private Filename.txt"
            path.write_text("Moon picnic\nsomeone@example.org", encoding="utf-8")
            excerpt = intake.extract(path)
            approval = "APPROVE FILE " + excerpt.sha256[:16]
            output = self.interact("manual", START[:2] + [(START[2][0], f"'{path}'")] + START[3:] + [
                (f"Type {approval} to continue. Anything else cancels", approval),
                ("Type START SESSION to continue. Anything else cancels", "START SESSION"),
                ("Reply", "Draft.\n/done"), ("Reply", "Final.\n/done"),
            ])
        self.assertIn("TEST exit 0", output)
        self.assertIn(excerpt.sha256, output)
        self.assertIn("> Moon picnic\n> [removed]", output)
        self.assertNotIn("someone@example.org", output)
        self.assertNotIn(path.name, output)

    def test_noninteractive_modes_fail_closed_and_demo_never_needs_a_terminal(self):
        with patch.object(sys, "stdin", StringIO("PUBLIC\n")), redirect_stdout(StringIO()):
            self.assertEqual(wizard.run("preview"), 2)
            self.assertEqual(wizard.run("manual"), 2)
            self.assertEqual(wizard.run("live"), 2)
        with patch.object(transport, "send_turn") as send, patch.object(transport, "load_saved") as saved, \
                patch.object(intake, "extract") as read:
            for scenario, exit_code, turns in (
                    ("complete", 0, 4), ("chatgpt-limit", 2, 1), ("claude-limit", 2, 2)):
                events = []
                with redirect_stdout(StringIO()) as output:
                    self.assertEqual(wizard.run("demo", event_sink=events.append, scenario=scenario), exit_code)
                self.assertIn("Simulation", output.getvalue())
                self.assertEqual(len(events), turns)
                self.assertEqual(events[-1]["outcome"], "completed" if turns == 4 else "limit")
                self.assertFalse(any(event["attempted"] for event in events))
                self.assertTrue(all(event["input_tokens"] is None for event in events))
            saved.assert_not_called()
            send.assert_not_called()
            read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
