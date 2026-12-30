"""Offline tests for chat.py. Stub `codex` and `claude` programs stand in for the real ones."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import chat

CODEX = r'''
import json, os, sys
if sys.argv[1:] == ["app-server"]:
    mode = os.environ["HOME"] + "/money"
    mode = open(mode).read() if os.path.exists(mode) else "ok"
    for line in sys.stdin:
        if json.loads(line).get("id") == 2:
            result = {"ordinaryUsageAllowed": True, "accountId": "secret-account",
                      "rateLimits": {"primary": {"usedPercent": 5},
                                     "credits": {"hasCredits": mode == "credits", "unlimited": False}}}
            print(json.dumps({"id": 2, "result": {} if mode == "unknown" else result}), flush=True)
    sys.exit()
if sys.argv[1:] == ["login", "status"]:
    print("Logged in using ChatGPT"); sys.exit()
prompt = sys.stdin.read()
assert "OPENAI_API_KEY" not in os.environ and "apps" in sys.argv
if "TOOL" in prompt:
    print(json.dumps({"type": "item.completed", "item": {"type": "tool_call"}}))
if "Now propose" in prompt:
    changes = [{"file": "a.docx", "where": "p1", "old": "Offer", "new": "Offer received", "reason": "clearer"}]
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(changes)}}))
    print(json.dumps({"type": "turn.completed"})); sys.exit()
if "LIMIT" in prompt:
    print(json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}})); sys.exit(1)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "draft-4821"}}))
print(json.dumps({"type": "turn.completed"}))
'''

CLAUDE = r'''
import json, os, re, sys
if sys.argv[1:] == ["auth", "status"]:
    print(json.dumps({"authMethod": "claude.ai"})); sys.exit()
content = json.loads(sys.stdin.read())["message"]["content"]
prompt = content[0]["text"]
assert "ANTHROPIC_API_KEY" not in os.environ
print(json.dumps({"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "apiKeySource": "none"}))
over = "OVERAGE" in prompt
print(json.dumps({"type": "rate_limit_event",
                  "rate_limit_info": {"isUsingOverage": over, "overageStatus": "rejected"}}))
if "Reply with OK" in prompt:
    print(json.dumps({"type": "result", "is_error": False, "result": "OK"})); sys.exit()
if "Verify each item" in prompt:
    listed = prompt[prompt.index("return the final array."):]
    print(json.dumps({"type": "result", "is_error": False, "result": listed[listed.index("["):listed.rindex("]") + 1]}))
    sys.exit()
seen = re.search(r"draft-\d+", prompt)
print(json.dumps({"type": "result", "is_error": False, "result": f"seen {seen.group()} images={len(content) - 1}"}))
'''


class ChatTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        for name, body in (("codex", CODEX), ("claude", CLAUDE)):
            stub = self.temp / name
            stub.write_text(f"#!{sys.executable}\n{body}")
            stub.chmod(0o755)
        env = patch.dict("os.environ", {"PATH": f"{self.temp}{os.pathsep}{os.defpath}", "HOME": str(self.temp),
                                        "OPENAI_API_KEY": "x", "ANTHROPIC_API_KEY": "x"})
        env.start()
        self.addCleanup(env.stop)

    def room(self, *answers, args=()):
        said, replies = [], iter(answers)
        status = chat.main(list(args), ask=lambda _: next(replies), say=said.append)
        return status, "\n".join(said)

    def office(self, name, parts):
        path = self.temp / name
        with zipfile.ZipFile(path, "w") as archive:
            for part, text in parts.items():
                archive.writestr(part, text)
        return path

    def test_both_take_turns_and_claude_sees_chatgpt(self):
        image = self.temp / "slide.png"
        image.write_bytes(b"synthetic")
        status, said = self.room("Review this", "y", "/stop", args=[str(image)])
        self.assertEqual(status, 0, said)
        self.assertIn("seen draft-4821 images=1", said)
        saved = next((self.temp / "GroupChat").glob("*/conversation.md")).read_text()
        self.assertIn("## ChatGPT", saved)
        self.assertIn("## Claude", saved)

    def test_stops(self):
        for task, marker in (("LIMIT", "usage limit reached"), ("TOOL", "tried to use a tool"),
                             ("OVERAGE", "paid extra usage")):
            with self.subTest(task=task):
                status, said = self.room(task, "", "y")
                self.assertEqual(status, 2, said)
                self.assertIn(marker, said)
                self.assertNotIn("=== Claude ===", said)

    def test_money_gate_stops_before_the_task_is_sent(self):
        (self.temp / "money").write_text("credits")
        status, said = self.room("Review", "", "y")
        self.assertEqual((status, "credits that could be spent" in said, "replying" in said), (2, True, False))
        (self.temp / "money").write_text("unknown")
        status, said = self.room("Review", "", "y", "n")
        self.assertEqual((status, "replying" in said), (2, False))
        status, said = self.room("Review", "", "y", "y", "/stop")
        self.assertEqual((status, "seen draft-4821" in said), (0, True), said)
        self.assertNotIn("secret-account", said)

    def test_cli_improved_copy(self):
        doc = self.office("a.docx", {"word/document.xml": '<w:d xmlns:w="urn:w"><w:p><w:r><w:t>Offer</w:t></w:r></w:p></w:d>'})
        status, said = self.room("Review", "y", "/improve", "all", "/stop", args=[str(doc)])
        self.assertEqual(status, 0, said)
        self.assertIn("1 applied, 0 refused", said)
        copy = next((self.temp / "GroupChat").glob("*/a (improved).docx"))
        self.assertEqual(chat.read_file(copy), "[p1] Offer received")
        self.assertEqual(chat.read_file(doc), "[p1] Offer")

    def test_a_stopped_thread_cannot_start_another_request(self):
        chat.begin()
        chat.cancel()
        with self.assertRaises(chat.Stop):
            chat.ask_chatgpt("Review", [])
        chat.begin()
        self.assertEqual(chat.ask_chatgpt("Review", []), "draft-4821")

    def test_stop_before_the_worker_starts(self):
        asked = chat.epoch()
        chat.cancel()
        chat.begin(asked)
        with self.assertRaises(chat.Stop):
            chat.ask_chatgpt("Review", [])
        chat.begin()

    def test_nothing_sent_without_approval(self):
        status, said = self.room("Review", "", "n")
        self.assertEqual((status, "replying" in said), (0, False))

    def test_office_text(self):
        rel = '<Relationships><Relationship Id="r1" Target="{}"/></Relationships>'
        workbook = self.office("plan.xlsx", {
            "xl/workbook.xml": '<w xmlns:r="urn:r"><sheet name="RFP" r:id="r1"/></w>',
            "xl/_rels/workbook.xml.rels": rel.format("worksheets/s.xml"),
            "xl/sharedStrings.xml": "<s><si><t>Weight</t></si></s>",
            "xl/worksheets/s.xml": '<w><c r="A1" t="s"><v>0</v></c><c r="B1"><f>1+1</f><v>2</v></c></w>'})
        self.assertEqual(chat.read_file(workbook), "## Sheet RFP\nA1: Weight\nB1: 2  [=1+1]")
        dated = self.office("dates.xlsx", {
            "xl/workbook.xml": '<w xmlns:r="urn:r"><sheet name="D" r:id="r1"/></w>',
            "xl/_rels/workbook.xml.rels": rel.format("s.xml"),
            "xl/styles.xml": '<s><numFmts><numFmt numFmtId="164" formatCode="d/mm/yyyy"/></numFmts>'
                             '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/></cellXfs></s>',
            "xl/s.xml": '<w><c r="A1" s="1" t="n"><v>46387</v></c><c r="B1" s="2"><v>46387.5</v></c>'
                        '<c r="C1" s="0"><v>46387</v></c></w>'})
        self.assertEqual(chat.read_file(dated),
                         "## Sheet D\nA1: 2026-12-31\nB1: 2026-12-31 12:00\nC1: 46387")
        deck = self.office("deck.pptx", {
            "ppt/presentation.xml": '<p xmlns:r="urn:r"><sldIdLst><sldId id="256" r:id="r1"/></sldIdLst><ext><sldIdLst><sldId id="256"/></sldIdLst></ext></p>',
            "ppt/_rels/presentation.xml.rels": rel.format("slides/slide1.xml"),
            "ppt/slides/slide1.xml": "<s><p><t>Committee </t><t>plan</t></p></s>"})
        self.assertEqual(chat.read_file(deck), "## Slide 1\n[s1.p1] Committee plan")
        doc = self.office("a.docx", {"word/document.xml": "<d><p><t>Offer</t></p></d>"})
        self.assertEqual(chat.read_file(doc), "[p1] Offer")
        with self.assertRaises(chat.Stop):
            chat.read_file(self.temp / "x.exe")


if __name__ == "__main__":
    unittest.main()
