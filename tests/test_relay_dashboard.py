"""Offline usage reports, simulated outcomes and validation of all report inputs."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant_relay import dashboard, wizard


def event(turn=1, *, session="ace0123456789def", outcome="completed", **options):
    row = dict(session=session, time=1_798_621_200, mode="live", rounds=2, turn=turn,
               provider="chatgpt" if turn % 2 else "claude", outcome=outcome,
               attempted=True, chars=320, input_tokens=80, output_tokens=20)
    row.update(options)
    return row


def payload(html):
    return json.loads(html.split("const report = ", 1)[1].split(";\n", 1)[0])


class DashboardTests(unittest.TestCase):
    def test_full_demo_is_deterministic_and_contains_no_session_ids_or_dates(self):
        events = []
        with redirect_stdout(StringIO()) as stdout:
            for scenario in ("complete", "chatgpt-limit", "claude-limit"):
                wizard.run("demo", scenario=scenario, event_sink=events.append)
        self.assertIn("Simulation", stdout.getvalue())
        html = dashboard.render_dashboard(events, mode="demo")
        normalized = [dict(row, time=0, session=row["session"][::-1]) for row in events]
        self.assertEqual(html, dashboard.render_dashboard(normalized, mode="demo"))
        self.assertTrue(all(row["session"] not in html for row in events))
        self.assertNotIn("moon picnic", html)
        self.assertNotIn("{{REPORT}}", html)
        self.assertIn("Offline simulation", html)
        self.assertIn("العربية", html)
        self.assertIn("Open Relay.command", html)
        self.assertIn("python3 -I -B -S relay.py", html)
        self.assertIn("connect-src 'none'", html)
        for unsafe in ("innerHTML", "eval(", "localStorage", "fetch(", "https://", "<script src"):
            self.assertNotIn(unsafe, html)
        reports = payload(html)["sessions"]
        self.assertEqual([item["choice"] for item in reports],
                         ["All turns", "ChatGPT limit", "Claude limit"])
        self.assertEqual([item["completed"] for item in reports], [4, 0, 1])
        self.assertEqual([len(item["turns"]) for item in reports], [4, 1, 2])
        self.assertTrue(all(item["attempts"] == 0 and "input" not in item["usage"][0]
                            for item in reports))

    def test_latest_session_first_partial_totals_and_unknown(self):
        rows = [event(), event(2, output_tokens=None), event(3, input_tokens=None, output_tokens=0),
                event(4, outcome="limit", input_tokens=None, output_tokens=None)]
        old = event(session="0" * 16, outcome="cancelled", attempted=False, chars=0,
                    input_tokens=None, output_tokens=None)
        reports = payload(dashboard.render_dashboard([old, *rows]))["sessions"]
        self.assertEqual(len(reports), 2)
        recent = reports[0]
        self.assertEqual((recent["completed"], recent["attempts"], recent["planned"]), (3, 4, 4))
        self.assertEqual(recent["title"], "Claude reached a usage limit")
        self.assertEqual(recent["usage"][0]["input"], "80 + unknown")
        self.assertEqual(recent["usage"][0]["output"], "20")
        self.assertEqual(recent["usage"][1]["input"], "80 + unknown")
        self.assertEqual(recent["usage"][1]["output"], "Unknown")
        self.assertEqual(recent["turns"][2]["output"], "0")
        self.assertEqual(reports[1]["attempts"], 0)
        self.assertEqual(reports[1]["usage"][0]["input"], "No requests")
        text = dashboard.terminal_summary([old, *rows])
        self.assertIn("2 sessions", text)
        self.assertIn("4 of 4 requests attempted", text)
        self.assertIn("80 + unknown input tokens", text)
        self.assertIn("Unknown output tokens", text)
        self.assertNotIn(rows[0]["session"], text)

    def test_distinct_stops_interruption_and_single_request(self):
        titles = {"limit": "usage limit", "rate_limit": "Rate limit",
                  "billing": "Billing issue", "withheld": "Reply withheld",
                  "uncertain": "Delivery uncertain", "auth": "Access issue"}
        for outcome, title in titles.items():
            with self.subTest(outcome=outcome):
                text = dashboard.terminal_summary([event(outcome=outcome)])
                self.assertIn(title, text)
                self.assertIn("ChatGPT · 1 request ·", text)
                self.assertIn("Claude · 0 requests ·", text)
                self.assertNotIn("1 requests", text)
        report = payload(dashboard.render_dashboard([event()]))["sessions"][0]
        self.assertEqual(report["title"], "Incomplete record")
        self.assertFalse(report["stopped"])
        self.assertEqual(report["attempts"], 1)

    def test_manual_is_unmetered_and_never_combined_with_live(self):
        manual = dict(mode="manual", attempted=False, input_tokens=None, output_tokens=None)
        rows = [event(**manual), event(2, outcome="limit", **manual)]
        text = dashboard.terminal_summary(rows, mode="manual")
        self.assertIn("Manual handoff", text)
        self.assertIn("Claude reached a usage limit", text)
        self.assertIn("ChatGPT · 1 turn ·", text)
        self.assertNotIn("tokens", text)
        self.assertNotIn("requests", text)
        with self.assertRaises(ValueError):
            dashboard.render_dashboard(rows)
        with self.assertRaises(ValueError):
            dashboard.terminal_summary([*rows, event()], mode="manual")

    def test_empty_usage_is_read_only(self):
        with patch("pathlib.Path.home", side_effect=AssertionError("No home reads")) as home, \
                patch("socket.socket", side_effect=AssertionError("No networking")) as network:
            html = dashboard.render_dashboard([])
            self.assertEqual(payload(html)["sessions"], [])
            self.assertIn("No turns recorded", html)
            self.assertIn("No live activity recorded", dashboard.terminal_summary([]))
            home.assert_not_called()
            network.assert_not_called()

    def test_interruption_warning_is_independent_of_recorded_turns(self):
        for rows in ([], [event(rounds=1), event(2, rounds=1)]):
            with self.subTest(rows=rows):
                normal = dashboard.render_dashboard(rows)
                warning = dashboard.render_dashboard(rows, interrupted=True)
                self.assertFalse(payload(normal)["interrupted"])
                self.assertTrue(payload(warning)["interrupted"])
                self.assertIn("The last session may have ended before all requests were recorded", warning)
                self.assertIn('byId("interruption").hidden = !report.interrupted', warning)
                self.assertLess(warning.index("Possible interruption"), warning.index("Session activity"))
        for mode in ("manual", "demo"):
            with self.assertRaises(ValueError):
                dashboard.render_dashboard([], mode=mode, interrupted=True)
        with self.assertRaises(ValueError):
            dashboard.render_dashboard([], interrupted=1)

    def test_reject_unexpected_data_wrong_mode_and_corrupt_sequence(self):
        for events in (
                [event(prompt="</script><script>alert(1)</script>")],
                [event(provider="claude")], [event(input_tokens=True)], [event(turn=2)],
                [event(), event()], [event(), event(2, rounds=1)],
                [event(outcome="limit"), event(2)], [event(mode="manual")]):
            with self.subTest(events=events):
                with self.assertRaises(ValueError):
                    dashboard.render_dashboard(events)
                with self.assertRaises(ValueError):
                    dashboard.terminal_summary(events)

    def test_event_bound_is_enforced(self):
        rows = (event(session=f"{i:016x}", outcome="limit") for i in range(10_001))
        with self.assertRaises(ValueError):
            dashboard.render_dashboard(rows)


if __name__ == "__main__":
    unittest.main()
