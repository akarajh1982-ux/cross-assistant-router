"""Offline tests for the browser version: access control and one full session with stub assistants."""
import http.client
import json
from pathlib import Path
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat
import test_chat
import web


class WebTests(unittest.TestCase):
    setUp_stubs = test_chat.ChatTests.setUp
    office = test_chat.ChatTests.office

    def setUp(self):
        self.setUp_stubs()
        self.server = web.serve()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.room.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        headers = {"X-Token": self.server.token, **headers}
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        connection.request("GET" if body is None else "POST", path, body,
                           {k.replace("_", "-"): v for k, v in headers.items()})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def wait(self):
        for _ in range(400):
            state = json.loads(self.call("/api/state")[1])
            if not state["busy"]:
                return state
            time.sleep(0.05)
        self.fail("still busy")

    def test_only_this_page_with_its_token(self):
        for headers in ({"X-Token": "wrong"}, {"Host": "evil.example"}, {"Origin": "http://evil.example"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.call("/api/state", **headers)[0], 403)
                self.assertEqual(self.call("/api/round", {}, **headers)[0], 403)
        status, page = self.call("/?t=" + self.server.token, X_Token="")
        self.assertEqual(status, 200)
        self.assertNotIn(b"{{NONCE}}", page)
        self.assertEqual(self.call("/api/file?name=../../etc/passwd")[0], 404)
        self.assertEqual(self.call("/api/upload?name=.hidden", b"x")[0], 400)
        self.assertEqual(self.call("/api/round", {})[0], 400)

    def test_full_session(self):
        doc = self.office("a.docx", {"word/document.xml": "<d><p><t>Offer</t></p></d>"})
        self.assertEqual(self.call("/api/upload?name=a.docx", doc.read_bytes())[0], 200)
        self.assertEqual(self.call("/api/prepare", {"task": "Review", "pictures": True})[0], 200)
        state = self.wait()
        self.assertEqual((state["ready"], state["approved"], state["error"]), (True, False, ""), state)
        self.assertEqual([m["state"] for m in state["money"]], ["ok", "ok"])
        self.assertEqual(self.call("/api/round", {"message": ""})[0], 200)
        state = self.wait()
        self.assertEqual([h["who"] for h in state["history"]], ["Human", "ChatGPT", "Claude"], state["error"])
        self.call("/api/propose", {})
        state = self.wait()
        self.assertEqual(len(state["changes"]), 1, state["error"])
        state = json.loads(self.call("/api/apply", {"ids": [state["changes"][0]["id"]]})[1])
        self.assertEqual(state["changes"][0]["verdict"], "applied")
        name = state["outputs"][0]
        status, data = self.call("/api/file?name=" + name.replace(" ", "%20"))
        self.assertEqual((status, data[:2]), (200, b"PK"))
        self.assertEqual(json.loads(self.call("/api/reset", {})[1])["history"], [])

    def test_credits_block_the_page_too(self):
        (self.temp / "money").write_text("credits")
        self.call("/api/prepare", {"task": "Review"})
        state = self.wait()
        self.assertFalse(state["ready"])
        self.assertIn("credits", state["error"])


if __name__ == "__main__":
    unittest.main()
