"""Verify releases from source in isolated temporary folders, including extracted entry points."""

from contextlib import ExitStack
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import package_relay
from assistant_relay import dashboard, wizard


_FILES = (
    "Open Relay.command", "RELAY.md", "CONNECTIONS.md", "relay.py", "examples/sample.csv",
    "assistant_relay/__init__.py", "assistant_relay/dashboard.py", "assistant_relay/dashboard.html",
    "assistant_relay/ledger.py", "assistant_relay/intake.py", "assistant_relay/session.py",
    "assistant_relay/transport.py", "assistant_relay/wizard.py",
    ".agents/skills/route-assistant/SKILL.md",
    ".agents/skills/route-assistant/references/connections.md",
    ".agents/skills/route-assistant/references/routing.md",
    ".agents/skills/route-assistant/references/collaboration.md",
    ".agents/skills/route-assistant/scripts/route.py",
    ".agents/skills/route-assistant/scripts/chatgpt.mjs",
    ".agents/skills/route-assistant/scripts/dispatch.py",
)
_PREFIX = "Assistant Relay/"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="relay release ")
        self.addCleanup(sandbox.cleanup)
        self.temp = Path(sandbox.name).resolve()
        self.home = self.temp / "empty home"
        self.home.mkdir()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict("os.environ", {"HOME": str(self.home)}, clear=True))
        for target in ("socket.socket", "socket.getaddrinfo", "http.client.HTTPSConnection",
                       "pathlib.Path.home", "assistant_relay.transport.load_saved",
                       "assistant_relay.transport.send_turn"):
            guard = stack.enter_context(patch(target, side_effect=AssertionError("Unexpected access")))
            self.addCleanup(guard.assert_not_called)

    def test_deterministic_demonstrations(self):
        rows = package_relay._demo_events()
        self.assertEqual(rows, package_relay._demo_events())
        self.assertEqual([row["turn"] for row in rows], [1, 2, 3, 4, 1, 1, 2])
        self.assertEqual([row["outcome"] for row in rows], ["completed"] * 4 + ["limit", "completed", "limit"])
        self.assertEqual(len({row["session"] for row in rows}), 3)
        self.assertTrue(all(row["mode"] == "demo" and row["attempted"] is False for row in rows))
        self.assertFalse(list(self.home.iterdir()))

    def test_block_unexpected_activity(self):
        events = package_relay._demo_events()

        def unexpected(mode, *, event_sink, scenario):
            event_sink(dict(events[0], mode="live", attempted=True))
            return 0

        with patch.object(wizard, "run", unexpected), self.assertRaises(ValueError):
            package_relay._demo_events()

    def _build(self):
        path = package_relay.build(output=self.temp / "local archive.zip")
        self.assertEqual(path, self.temp / "local archive.zip")
        return path

    def test_release_manifest_and_demo_guide(self):
        path = self._build()
        original = path.read_bytes()
        self.assertEqual(original, self._build().read_bytes())
        with ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()), {_PREFIX + name for name in (*_FILES, "Start Here.html")})
            self.assertEqual(len(archive.namelist()), len(_FILES) + 1)
            self.assertFalse(archive.comment)
            for info in archive.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.create_system, 3)
                expected = 0o100755 if info.filename == _PREFIX + "Open Relay.command" else 0o100644
                self.assertEqual(info.external_attr >> 16, expected)
                self.assertFalse(info.comment or info.extra)
            for name in _FILES:
                self.assertEqual(archive.read(_PREFIX + name), (ROOT / name).read_bytes())
            html = archive.read(_PREFIX + "Start Here.html").decode("utf-8")
            self.assertEqual(html, dashboard.render_dashboard(package_relay._demo_events(), mode="demo"))
            for label in ("All turns", "ChatGPT limit", "Claude limit"):
                self.assertIn(label, html)
            for forbidden in ("{{REPORT}}", str(ROOT), str(self.home), "moon picnic"):
                self.assertNotIn(forbidden, html)
        self.assertFalse(list(self.home.iterdir()))

    def test_standalone_build_from_another_directory(self):
        source = self.temp / "fresh checkout"
        for name in (*_FILES, "package_skill.py", "package_relay.py"):
            copy = source / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, copy)
        (source / "unrelated.txt").write_text("synthetic excluded content")
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(source / "package_relay.py")],
                                cwd=self.temp, env={"HOME": str(self.home)}, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((source / "assistant-relay.zip").read_bytes(), self._build().read_bytes())
        self.assertFalse(list(self.home.iterdir()))

    def test_extracted_cli_offline(self):
        with ZipFile(self._build()) as archive:
            archive.extractall(self.temp)
        app = self.temp / "Assistant Relay"

        # Run the extracted __main__ under isolated Python, with socket and DNS access disabled.
        invoke = """
import http.client, runpy, socket, sys
def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected access")
socket.socket = socket.getaddrinfo = http.client.HTTPSConnection = forbidden
sys.argv = sys.argv[1:]
if sys.argv[-1] == "synthetic-manual":
    from pathlib import Path
    from unittest.mock import MagicMock
    sys.path.insert(0, str(Path(sys.argv[0]).parent))
    from assistant_relay import ledger, transport, wizard
    ledger.history = ledger.live = transport.load_saved = transport.send_turn = forbidden
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.isatty = lambda: True
    wizard._check_terminal = lambda: None
    ui = MagicMock()
    ui.__enter__.return_value = ui
    ui.say.side_effect = print
    ui.ask.side_effect = ["SYNTHETIC", "", "1"]
    ui._read.return_value = "Review the fictional supply list."
    ui.confirm.return_value = True
    ui.reply.side_effect = ["First draft", "Revised draft"]
    ui.secret.side_effect = forbidden
    wizard.Terminal = lambda: ui
    sys.argv[-1] = "manual"
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        for args, status, marker in (
            (["demo"], 0, "All turns completed"),
            (["demo", "--scenario", "chatgpt-limit"], 2, "ChatGPT reached a usage limit"),
            (["demo", "--scenario", "claude-limit"], 2, "Claude reached a usage limit"),
            (["usage"], 0, "No live activity recorded"),
            (["setup"], 0, "ChatGPT"),
            (["manual"], 2, "terminal"),
            (["synthetic-manual"], 0, "Manual handoff"),
        ):
            with self.subTest(args=args):
                command = [sys.executable, "-I", "-B", "-S", "-c", invoke, str(app / "relay.py"), *args]
                result = subprocess.run(command, cwd=self.temp, env={"HOME": str(self.home)},
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(marker.lower(), result.stdout.decode("utf-8").lower())
                self.assertFalse(list(self.home.iterdir()))

        launcher = app / "Open Relay.command"
        # Python's extractall omits UNIX modes. Apply the verified release permission.
        launcher.chmod(0o755)
        result = subprocess.run([str(launcher)], cwd=self.temp, env={"HOME": str(self.home)},
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"Assistant Relay", result.stdout)
        self.assertFalse(list(self.home.iterdir()))


if __name__ == "__main__":
    unittest.main()
