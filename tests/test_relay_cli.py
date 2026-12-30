"""Entry point tests with temporary homes and entirely synthetic activity."""
from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import relay
from assistant_relay import dashboard, ledger, transport, wizard


def row(turn=1, **changes):
    data = dict(session="123456789abcdef0", time=1798621200, mode="live", rounds=1, turn=turn,
                provider="chatgpt" if turn % 2 else "claude", outcome="completed",
                attempted=True, chars=1024, input_tokens=17, output_tokens=0)
    return dict(data, **changes)


class CLI(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.store = self.home / ".route-assistant-relay"
        stack.enter_context(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        self.network = stack.enter_context(patch("socket.socket", side_effect=AssertionError("no sockets")))
        self.dns = stack.enter_context(patch("socket.getaddrinfo", side_effect=AssertionError("no DNS")))
        self.saved = stack.enter_context(patch.object(transport, "load_saved", return_value=(
            "bearer-fixture", int(time.time()) + 5000)))
        self.models = stack.enter_context(patch.object(transport, "list_models", return_value=("model-a", "model-b")))
        self.send = stack.enter_context(patch.object(transport, "send_turn", side_effect=AssertionError("no requests")))
        self.tty = stack.enter_context(patch.object(relay, "_interactive", return_value=False))
        self.terminal = stack.enter_context(patch.object(wizard, "_check_terminal"))
        self.menu = stack.enter_context(patch.object(wizard, "menu_choice"))

    def tearDown(self):
        self.network.assert_not_called()
        self.dns.assert_not_called()
        self.send.assert_not_called()

    def run_cli(self, args, status=0):
        with redirect_stdout(io.StringIO()) as out:
            result = relay.main(args)
        self.assertEqual(result, status, out.getvalue())
        return out.getvalue()

    def test_help_setup_and_pipe_safety(self):
        with patch.object(ledger, "live") as live, patch.object(ledger, "history") as history:
            self.assertIn("Assistant Relay", self.run_cli([]))
            self.assertIn("chatgpt.mjs preview", self.run_cli(["setup"]))
            self.assertIn("relay.py models", self.run_cli(["setup"]))
            for action in ("menu", "preview", "manual", "start", "models"):
                self.run_cli([action], 2)
            self.tty.return_value = True
            with patch.dict(os.environ, {"SSLKEYLOGFILE": "fixture"}):
                for action in ("preview", "manual", "start", "models"):
                    self.run_cli([action], 2)
            for args in (["start", "--html", "private"], ["unknown", "private"], ["demo", "--scenario"],
                         ["demo", "--scenario", "private"], ["demo", "--scenario", "complete",
                         "--scenario", "complete"], ["usage", "--scenario", "complete"]):
                self.assertNotIn("private", self.run_cli(args, 2))
            live.assert_not_called()
            history.assert_not_called()
        self.menu.assert_not_called()
        self.saved.assert_not_called()
        self.models.assert_not_called()
        self.assertFalse(self.store.exists())

    def test_preview_is_interactive_and_offline(self):
        self.assertIn("preview", self.run_cli(["--help"]))
        self.tty.return_value = True
        with patch.object(ledger, "live") as live, patch.object(ledger, "history") as history, \
                patch.object(wizard, "run", return_value=0) as run:
            self.run_cli(["preview", "--html", "test.html"], 2)
            run.assert_not_called()
            self.run_cli(["preview"])
            self.terminal.assert_called_once()
            run.assert_called_once_with("preview")
            for choice in ("P", "p"):
                run.reset_mock()
                self.menu.return_value = choice
                self.assertIn("Preview your task", self.run_cli([]))
                run.assert_called_once_with("preview")
            live.assert_not_called()
            history.assert_not_called()
        self.saved.assert_not_called()
        self.models.assert_not_called()
        self.assertFalse(self.store.exists())

    def test_demo_and_manual_isolation(self):
        self.tty.return_value = True
        with patch.object(ledger, "live") as live, patch.object(ledger, "history") as history:
            self.menu.return_value = ""
            self.assertIn("4 of 4", self.run_cli([]))
            self.menu.assert_called_once()
            self.menu.return_value = "2"
            self.assertIn("ChatGPT reached a usage limit", self.run_cli(["menu"], 2))
            self.menu.return_value = "3"
            self.assertIn("Claude reached a usage limit", self.run_cli(["menu"], 2))
            self.menu.return_value = "invalid"
            self.assertNotIn("invalid", self.run_cli(["menu"], 2))
            self.menu.return_value = "0"
            self.assertEqual(self.run_cli(["menu"]).strip(), relay._MENU)
            with patch.object(wizard, "run", return_value=2) as run:
                self.run_cli(["manual"], 2)
                self.assertEqual(run.call_args.args, ("manual",))
            live.assert_not_called()
            history.assert_not_called()
        self.saved.assert_not_called()
        self.models.assert_not_called()
        self.assertFalse(self.store.exists())

    def test_model_approvals_before_credential_or_network(self):
        self.tty.return_value = True
        with patch.object(wizard, "Terminal") as terminal:
            ui = terminal.return_value.__enter__.return_value
            ui.ask.return_value = "../unsafe"
            self.run_cli(["models"], 2)
            ui.confirm.assert_not_called()
            ui.ask.return_value = "demo"
            for approval in ([False], [True, False]):
                ui.confirm.side_effect = approval
                self.run_cli(["models"], 2)
                self.saved.assert_not_called()
                self.models.assert_not_called()
            ui.reset_mock()
            ui.confirm.side_effect = [True, True]
            self.run_cli(["models"])
            self.assertEqual(ui.confirm.call_args_list, [call("USE SAVED demo"), call("LIST MODELS")])
            self.saved.assert_called_once_with("demo")
            self.models.assert_called_once_with("bearer-fixture")
            self.assertIn("GET https://api.openai.com/v1/models", str(ui.say.call_args_list))
            ui.say.assert_any_call("  model-a")
            ui.say.assert_any_call("  model-b")
            self.assertNotIn("bearer-fixture", str(ui.say.call_args_list))
            self.models.reset_mock()
            self.saved.return_value = ("bearer-fixture", int(time.time()) + 30)
            ui.confirm.side_effect = [True, True]
            self.run_cli(["models"], 2)
            self.models.assert_not_called()
            self.saved.side_effect = OSError("private diagnostics")
            ui.confirm.side_effect = [True, True]
            self.run_cli(["models"], 2)
            self.assertNotIn("private diagnostics", str(ui.say.call_args_list))
        self.assertFalse(self.store.exists())

    def test_live_summary_prior_stop_and_record_persistence(self):
        self.tty.return_value = True

        def limited(mode, event_sink):
            self.assertEqual(mode, "live")
            self.assertTrue((self.store / ".active").exists())
            event_sink(row(outcome="limit"))
            return 2

        with patch.object(wizard, "run", side_effect=limited):
            self.assertIn("ChatGPT reached a usage limit", self.run_cli(["start"], 2))
        self.assertEqual(ledger.history(), ([row(outcome="limit")], False))
        with patch.object(wizard, "Terminal") as terminal, patch.object(wizard, "run") as run:
            ui = terminal.return_value.__enter__.return_value
            ui.confirm.return_value = False
            self.run_cli(["start"], 2)
            ui.confirm.assert_called_once_with("CHECKED USAGE")
            run.assert_not_called()
            ui.confirm.return_value = True

            def completed(mode, event_sink):
                event_sink(row(session="2" * 16))
                event_sink(row(2, session="2" * 16))
                return 0

            run.side_effect = completed
            self.assertIn("All turns completed", self.run_cli(["start"]))
            self.assertIn("2 sessions", self.run_cli(["usage"]))
        self.assertEqual(len(ledger.history()[0]), 3)
        self.saved.assert_not_called()

    def test_interrupted_run_and_storage_failure(self):
        self.tty.return_value = True
        with patch.object(wizard, "run", side_effect=KeyboardInterrupt()):
            self.assertIn("Cancelled", self.run_cli(["start"], 2))
        self.assertIn("interrupted", self.run_cli(["usage"]))
        file = self.home / "interrupted.html"
        with patch.object(dashboard, "render_dashboard", wraps=dashboard.render_dashboard) as render:
            self.run_cli(["usage", "--html", str(file)])
            render.assert_called_once_with([], mode="live", interrupted=True)
            self.assertIn("interrupted", file.read_text().lower())
        with patch.object(wizard, "Terminal") as terminal, patch.object(wizard, "run") as run:
            terminal.return_value.__enter__.return_value.confirm.return_value = True
            run.side_effect = OSError("private diagnostics")
            output = self.run_cli(["start"], 2)
            self.assertIn("storage", output)
            self.assertNotIn("private diagnostics", output)
        self.assertTrue((self.store / ".active").exists())
        (self.store / "usage.jsonl").write_bytes(b"private diagnostics\n")
        self.assertNotIn("private diagnostics", self.run_cli(["usage"], 2))

    def test_failed_last_write_never_reports_completed_session(self):
        self.tty.return_value = True

        def failed(mode, event_sink):
            event_sink(row())
            with patch("os.fsync", side_effect=OSError("private diagnostics")):
                try:
                    event_sink(row(2))
                except OSError:
                    return 2
            return 0

        with patch.object(wizard, "run", side_effect=failed):
            output = self.run_cli(["start"], 2)
        self.assertIn("storage", output)
        self.assertNotIn("All turns completed", output)
        self.assertTrue((self.store / ".active").exists())

    def test_export_exclusive_private_html_and_no_state_creation(self):
        file = self.home / "report with spaces.html"
        with patch.object(dashboard, "render_dashboard", return_value="<html>fixture</html>") as render:
            self.run_cli(["demo", "--scenario", "claude-limit", "--html", str(file)], 2)
            self.assertEqual(render.call_args.kwargs, {"mode": "demo", "interrupted": False})
            self.assertEqual(len(render.call_args.args[0]), 2)
            self.assertEqual(file.read_text(), "<html>fixture</html>")
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.run_cli(["usage", "--html", str(file)], 2)
            self.assertEqual(file.read_text(), "<html>fixture</html>")
            link = self.home / "link.html"
            link.symlink_to(file)
            self.run_cli(["usage", "--html", str(link)], 2)
            self.assertTrue(link.is_symlink())
            self.run_cli(["usage", "--html", str(self.home / "bad.txt")], 2)
            self.run_cli(["usage", "--html", str(self.home / ".." / "traversal.html")], 2)
            self.run_cli(["usage", "--html", str(self.home / "invalid\npath.html")], 2)
            alias = self.home / "alias"
            alias.symlink_to(self.home, target_is_directory=True)
            self.run_cli(["usage", "--html", str(alias / "unsafe.html")], 2)
            self.assertFalse((self.home / "unsafe.html").exists())
            self.tty.return_value = True
            self.menu.return_value = "8"
            output = self.run_cli([])
            saved = list(self.home.glob("Assistant-Relay-*.html"))
            self.assertEqual(len(saved), 1)
            self.assertIn(saved[0].name, output)
            self.assertEqual(render.call_args.kwargs, {"mode": "live", "interrupted": False})
            self.assertEqual(render.call_args.args[0], [])
        self.assertFalse(self.store.exists())

    def test_launcher_from_another_directory_with_spaces(self):
        app = self.home / "My Relay"
        app.mkdir()
        shutil.copy2(ROOT / "Open Relay.command", app)
        shutil.copy2(ROOT / "relay.py", app)
        shutil.copytree(ROOT / "assistant_relay", app / "assistant_relay")
        result = subprocess.run([str(app / "Open Relay.command")], cwd=self.home,
                                env={"HOME": str(self.home), "CDPATH": "/nonexistent", "PATH": "/nonexistent"},
                                input=b"", capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"Assistant Relay", result.stdout)
        self.assertFalse(self.store.exists())


if __name__ == "__main__":
    unittest.main()
