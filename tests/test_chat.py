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
if sys.argv[1:] == ["login", "status"]:
    print("Logged in using ChatGPT"); sys.exit()
prompt = sys.stdin.read()
assert "OPENAI_API_KEY" not in os.environ and "apps" in sys.argv
if "TOOL" in prompt:
    print(json.dumps({"type": "item.completed", "item": {"type": "tool_call"}}))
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
if "OVERAGE" in prompt:
    print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"isUsingOverage": True}}))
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
        saved = next((self.temp / "GroupChat").iterdir()).read_text()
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
            "xl/s.xml": '<w><c r="A1" s="1"><v>46387</v></c><c r="B1" s="2"><v>46387.5</v></c>'
                        '<c r="C1" s="0"><v>46387</v></c></w>'})
        self.assertEqual(chat.read_file(dated),
                         "## Sheet D\nA1: 2026-12-31\nB1: 2026-12-31 12:00\nC1: 46387")
        deck = self.office("deck.pptx", {
            "ppt/presentation.xml": '<p xmlns:r="urn:r"><sldIdLst><sldId id="256" r:id="r1"/></sldIdLst><ext><sldIdLst><sldId id="256"/></sldIdLst></ext></p>',
            "ppt/_rels/presentation.xml.rels": rel.format("slides/slide1.xml"),
            "ppt/slides/slide1.xml": "<s><p><t>Committee </t><t>plan</t></p></s>"})
        self.assertEqual(chat.read_file(deck), "## Slide 1\nCommittee plan")
        doc = self.office("a.docx", {"word/document.xml": "<d><p><t>Offer</t></p></d>"})
        self.assertEqual(chat.read_file(doc), "Offer")
        with self.assertRaises(chat.Stop):
            chat.read_file(self.temp / "x.exe")


if __name__ == "__main__":
    unittest.main()
