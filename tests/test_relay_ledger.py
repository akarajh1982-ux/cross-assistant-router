"""Synthetic events and temporary homes only."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant_relay import ledger


def event(turn=1, **changes):
    row = dict(session="0123456789abcdef", time=1798621200, mode="live", rounds=1, turn=turn,
               provider="chatgpt" if turn % 2 else "claude", outcome="completed", attempted=True,
               chars=103, input_tokens=0, output_tokens=7)
    return dict(row, **changes)


class Ledger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = self.home / ".route-assistant-relay"
        self.file = self.store / "usage.jsonl"
        self.marker = self.store / ".active"
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        self.confirm = Mock(return_value=True)

    def test_event_projection_and_bounds(self):
        row = event()
        copy = ledger.validate_event(row)
        self.assertEqual(row, copy)
        self.assertIsNot(row, copy)
        row["session"] = "changed"
        self.assertEqual(copy["session"], "0123456789abcdef")
        for mode in ("manual", "demo"):
            local = event(mode=mode, attempted=False, input_tokens=None, output_tokens=None)
            self.assertEqual(ledger.validate_event(local), local)
        for changes in ({"session": "ABCDEF1234567890"}, {"session": "bad"}, {"time": -1},
                        {"time": True}, {"time": 2**64}, {"rounds": 4}, {"turn": 0}, {"turn": 3},
                        {"provider": "claude"}, {"mode": "demo"}, {"outcome": "error"},
                        {"attempted": 1}, {"chars": 48001}, {"chars": -1}, {"chars": 0},
                        {"output_tokens": -1}, {"input_tokens": 10**30}, {"model": "private"},
                        {"prompt": "private"}, {"alias": "private"}, {"attempted": False}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                ledger.validate_event(event(**changes))
        for field in ("rounds", "turn", "chars", "time", "input_tokens", "output_tokens"):
            with self.assertRaises(ValueError):
                ledger.validate_event(event(**{field: True}))
        del row["time"]
        with self.assertRaises(ValueError):
            ledger.validate_event(row)

    def test_history_read_only_and_durable_private_rows(self):
        self.assertEqual(ledger.history(), ([], False))
        self.assertFalse(self.store.exists())
        with ledger.live(self.confirm) as record:
            self.assertTrue(self.marker.is_file())
            self.assertEqual((self.store / ".gitignore").read_bytes(), b"*\n")
            with patch("os.fsync", wraps=os.fsync) as sync:
                record(event())
                sync.assert_called_once()
            self.assertEqual(json.loads(self.file.read_text()), event())
            with self.assertRaises(BlockingIOError):
                ledger.history()
            with self.assertRaises(BlockingIOError):
                with ledger.live(self.confirm):
                    self.fail("Concurrent live session")
            record(event(2))
        self.confirm.assert_not_called()
        self.assertFalse(self.marker.exists())
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)
        for file in self.store.iterdir():
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        before = self.file.read_bytes()
        self.assertEqual(ledger.history(), ([event(), event(2)], False))
        self.assertEqual(self.file.read_bytes(), before)
        with ledger.live(self.confirm):
            pass
        self.confirm.assert_not_called()
        self.assertEqual(ledger.history(), ([event(), event(2)], False))

    def test_prior_stop_requires_fresh_check(self):
        for i, outcome in enumerate(("limit", "rate_limit", "billing", "uncertain", "cancelled"), 1):
            row = event(session=f"{i:016x}", outcome=outcome)
            with ledger.live(self.confirm) as record:
                record(row)
            confirm = Mock(return_value=False)
            with self.assertRaises(ledger.Cancelled):
                with ledger.live(confirm):
                    self.fail("Missing usage review")
            confirm.assert_called_once()
            self.assertEqual(ledger.history()[0][-1], row)
        self.assertEqual(self.confirm.call_count, 4)

    def test_interrupted_session_is_visible_and_requires_review(self):
        with self.assertRaises(KeyboardInterrupt):
            with ledger.live(self.confirm) as record:
                record(event())
                raise KeyboardInterrupt()
        self.assertEqual(ledger.history(), ([event()], True))
        with self.assertRaises(ledger.Cancelled):
            with ledger.live(lambda: False):
                self.fail("Missing review after interruption")
        self.assertTrue(self.marker.exists())
        with ledger.live(self.confirm) as record:
            record(event(session="a" * 16, outcome="blocked", attempted=False, chars=0,
                         input_tokens=None, output_tokens=None))
        self.confirm.assert_called_once()
        self.assertFalse(self.marker.exists())
        self.assertFalse(ledger.history()[1])
        self.assertEqual(len(ledger.history()[0]), 2)

    def test_interruption_before_first_turn_and_incomplete_rows(self):
        with self.assertRaises(RuntimeError):
            with ledger.live(self.confirm):
                raise RuntimeError()
        self.assertEqual(ledger.history(), ([], True))
        with self.assertRaises(ledger.StorageError):
            with ledger.live(self.confirm) as record:
                record(event())
        self.assertTrue(self.marker.exists())
        self.marker.unlink()
        self.assertEqual(ledger.history(), ([event()], True))
        self.confirm.assert_called_once()

    def test_failed_persistence_never_clears_active_marker(self):
        write = os.write
        with self.assertRaises(ledger.StorageError):
            with ledger.live(self.confirm) as record:
                with patch("os.write", side_effect=lambda fd, data: write(fd, data[:7])):
                    with self.assertRaises(ledger.StorageError):
                        record(event())
        self.assertTrue(self.marker.exists())
        self.assertEqual(ledger.history(), ([], True))
        with self.assertRaises(ledger.StorageError):
            with ledger.live(self.confirm) as record:
                with patch("os.fsync", side_effect=OSError("private diagnostics")):
                    with self.assertRaises(OSError):
                        record(event())
        self.assertTrue(self.marker.exists())
        self.assertEqual(ledger.history(), ([event()], True))

    def test_illegal_live_sequence_and_local_modes_rejected(self):
        for bad in (event(2), event(mode="demo", attempted=False, input_tokens=None, output_tokens=None),
                    event(mode="manual", attempted=False, input_tokens=None, output_tokens=None),
                    event(prompt="private")):
            with self.assertRaises(ValueError):
                with ledger.live(self.confirm) as record:
                    record(bad)
            self.assertEqual(self.file.read_bytes(), b"")
        with self.assertRaises(ledger.StorageError):
            with ledger.live(self.confirm) as record:
                record(event(outcome="limit"))
                record(event(2))
        self.assertEqual(ledger.history(), ([event(outcome="limit")], True))
        with self.assertRaises(ledger.StorageError):
            with ledger.live(self.confirm) as record:
                record(event())

    def test_malformed_and_oversized_history_is_never_truncated(self):
        self.store.mkdir(mode=0o700)
        self.file.touch(mode=0o600)
        valid = json.dumps(event()).encode("ascii")
        for bad in (valid, b"\n", b"{}\n", b"\xff\n", valid + b"\n" + valid + b"\n",
                    valid[:-1] + b', "time":0}\n', valid[:-1] + b', "prompt":"private"}\n',
                    json.dumps(event(2)).encode("ascii") + b"\n", valid + b" " * 512 + b"\n"):
            self.file.write_bytes(bad)
            with self.assertRaises(ValueError):
                ledger.history()
            with self.assertRaises(ValueError):
                with ledger.live(self.confirm):
                    self.fail("Malformed history allowed")
            self.assertEqual(self.file.read_bytes(), bad)
        with patch.object(ledger, "MAX_EVENTS", 6):
            self.file.write_bytes(json.dumps(event(outcome="limit")).encode() + b"\n")
            with self.assertRaises(ledger.StorageError):
                with ledger.live(self.confirm):
                    self.fail("Insufficient capacity")
            self.file.write_bytes(b"x" * 3073)
            with self.assertRaises(ledger.StorageError):
                ledger.history()

    def test_store_and_file_links_or_permissions_are_blocked(self):
        outside = self.home / "outside"
        outside.mkdir(mode=0o700)
        self.store.symlink_to(outside)
        with self.assertRaises(OSError):
            with ledger.live(self.confirm):
                self.fail("Store symlink followed")
        self.assertEqual(list(outside.iterdir()), [])
        self.store.unlink()
        self.store.mkdir(mode=0o755)
        with self.assertRaises(ledger.StorageError):
            ledger.history()
        self.store.chmod(0o700)
        self.file.touch(mode=0o644)
        with self.assertRaises(ledger.StorageError):
            ledger.history()
        self.file.chmod(0o600)
        link = outside / "link"
        os.link(self.file, link)
        with self.assertRaises(ledger.StorageError):
            ledger.history()
        self.file.unlink()
        self.file.symlink_to(link)
        with self.assertRaises(OSError):
            ledger.history()
        self.file.unlink()
        self.marker.symlink_to(link)
        with self.assertRaises(OSError):
            with ledger.live(self.confirm):
                self.fail("Marker symlink followed")
        self.marker.unlink()
        os.mkfifo(self.file, 0o600)
        with self.assertRaises(ledger.StorageError):
            ledger.history()


if __name__ == "__main__":
    unittest.main()
