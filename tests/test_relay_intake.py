"""Offline intake checks using only synthetic text and in-memory Office packages."""

from dataclasses import FrozenInstanceError
import hashlib
import io
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant_relay import intake


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_CONTENT = "application/vnd.openxmlformats-officedocument.spreadsheetml."
_SHEET = "xl/worksheets/sheet2.xml"


def _fixture():
    sheets = (
        '<sheet name="HiddenFirst" sheetId="1" r:id="rId1" state="hidden"/>'
        '<sheet name="VisibleName" sheetId="2" r:id="rId2"/>'
        '<sheet name="VeryHiddenName" sheetId="3" r:id="rId3" state="veryHidden"/>'
        '<sheet name="VisibleAgain" sheetId="4" r:id="rId4" state="visible"/>'
    )
    refs = "".join(
        f'<Relationship Id="rId{i}" Type="{_REL}/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, 5)
    )
    types = {"xl/workbook.xml": "sheet.main", "xl/sharedStrings.xml": "sharedStrings"}
    types.update({f"xl/worksheets/sheet{i}.xml": "worksheet" for i in range(1, 5)})
    overrides = "".join(
        f'<Override PartName="/{part}" ContentType="{_CONTENT}{kind}+xml"/>'
        for part, kind in types.items()
    )
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{_TYPES}">{overrides}</Types>',
        "_rels/.rels": f'<Relationships xmlns="{_PACKAGE}">'
                       f'<Relationship Id="root" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>'
                       "</Relationships>",
        "xl/workbook.xml": f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><sheets>{sheets}</sheets>'
                           "<definedNames><definedName name='Private'>HiddenName</definedName></definedNames>"
                           "</workbook>",
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{_PACKAGE}">{refs}'
                                      f'<Relationship Id="str" Type="{_REL}/sharedStrings" Target="sharedStrings.xml"/>'
                                      f'<Relationship Id="url" Type="{_REL}/externalLink" TargetMode="External" '
                                      'Target="https://example.invalid/HiddenURL"/></Relationships>',
        "xl/sharedStrings.xml": f'<sst xmlns="{_MAIN}"><si><t>HiddenShared</t></si>'
                                '<si><r><rPr><b/></rPr><t>Red </t></r><r><t>kite</t></r></si>'
                                '<si><t>HiddenUnused</t></si></sst>',
        "docProps/core.xml": "<metadata>HiddenProperties</metadata>",
        "xl/comments1.xml": "<comments>HiddenComment</comments>",
        "xl/pivotCache/pivotCacheRecords1.xml": "<records>HiddenPivot</records>",
    }
    for i in (1, 3):
        parts[f"xl/worksheets/sheet{i}.xml"] = (
            f'<worksheet xmlns="{_MAIN}"><sheetData><row r="1">'
            '<c r="A1" t="inlineStr"><is><t>HiddenValue</t></is></c>'
            "</row></sheetData></worksheet>"
        )
    parts[_SHEET] = (
        f'<worksheet xmlns="{_MAIN}"><cols><col min="2" max="3" hidden="true"/></cols>'
        '<sheetData><row r="1">'
        '<c r="A1" t="s"><v>1</v></c>'
        '<c r="B1" t="s"><v>0</v></c>'
        '<c r="C1" t="inlineStr"><is><t>HiddenColumn</t></is></c>'
        '<c r="D1" t="str"><f>HiddenFormula</f><v>HiddenCache</v></c>'
        '<c r="E1"><f/><v>777</v></c>'
        '<c r="F1" s="2"><v>45782.50</v></c>'
        '<c r="G1" t="b"><v>1</v></c>'
        '</row><row r="2" hidden="1">'
        '<c r="A2" t="inlineStr"><is><t>HiddenRow</t></is></c>'
        '<c r="D2"><f>HiddenFormula</f><v>123</v></c>'
        '</row><row r="3">'
        '<c r="A3" t="inlineStr"><is><r><t><![CDATA[Hello]]></t></r><r><t> &amp; world</t></r></is></c>'
        '<c r="D3" t="inlineStr"><is><t>user@example.invalid</t></is></c>'
        "</row></sheetData></worksheet>"
    )
    parts["xl/worksheets/sheet4.xml"] = (
        f'<worksheet xmlns="{_MAIN}"><sheetData><row r="6">'
        '<c r="AA6" t="d"><v>2026-04-01</v></c><c r="AB6"><f>HiddenFormula</f></c>'
        "</row></sheetData></worksheet>"
    )
    return parts


def _zip(parts):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class FilterTests(unittest.TestCase):
    def test_redaction_digest_and_immutability(self):
        result = intake.filter_text(
            "a@example.invalid and b+2@example.invalid\r\n+1 (202) 555-0100\t"
            "1111 2222 3333 4444\nSSN: 123-45-6789\nCustomer ID: ABC-091"
        )
        for value in ("example.invalid", "202", "555", "1111", "123-45", "ABC-091", "\r"):
            self.assertNotIn(value, result.text)
        self.assertIn("Email addresses removed (2)", result.findings)
        self.assertIn("Phone numbers removed (1)", result.findings)
        self.assertIn("Card-like numbers removed (1)", result.findings)
        self.assertEqual(result.sha256, hashlib.sha256(result.text.encode()).hexdigest())
        self.assertEqual(result.excluded, ())
        self.assertEqual(intake.filter_text(result.text).text, result.text)
        with self.assertRaises(FrozenInstanceError):
            result.text = ""

    def test_prose_and_urls(self):
        for text in ("The bearer of good news", "Bearer token format", "api_key: str",
                     "https://example.invalid/?state=NY", "2026-12-30", "0.23456789",
                     "مرحبا 🌙", "Keep this text literal $(echo harmless)"):
            with self.subTest(text=text):
                self.assertEqual(intake.filter_text(text).text, text)

    def test_credentials_always_block_without_echo(self):
        for text in ("Bearer fictional", "Bearer token-example", 'api_key="fictional"',
                     "Bearer token.fictional", "api_key=string-fictional", "password: null-fictional",
                     "password,fictional", "sk-" + "x" * 20, "ghp_" + "x" * 25, "-----BEGIN PRIVATE KEY-----",
                     "eyJfake.first.second", "password: fictional", "client_secret=fictional",
                     "x-api-key: fictional", "Authorization: Basic fictional",
                     '{"access_token": "fictional"}', "https://example.invalid/callback?code=fictional&state=a",
                     "https://user:fictional@example.invalid", "password: user@example.invalid",
                     "api\u200d_key=fictional"):
            with self.subTest(text=text), self.assertRaises(intake.IntakeError) as error:
                intake.filter_text(text)
            self.assertNotIn(text, str(error.exception))
            self.assertNotIn("fictional", str(error.exception))

    def test_controls_and_length(self):
        for text in ("", "  ", None, "x\r", "x\0", "\x1b[31m", "x\x85", "x\u202e", "x\u2069",
                     "x\ud800", "\u200b", "\ufeff", "x" * 16001):
            with self.subTest(text=text), self.assertRaises(intake.IntakeError):
                intake.filter_text(text)
        self.assertEqual(len(intake.filter_text("x" * 16000).text), 16000)
        self.assertEqual(intake.filter_text("a" * 17000 + "@example.invalid").text, "[removed]")


class FileTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "PrivateSource.xlsx"

    def fail_file(self, data):
        self.path.write_bytes(data)
        with self.assertRaises(intake.IntakeError) as error:
            intake.extract(self.path)
        self.assertNotIn("PrivateSource", str(error.exception))
        self.assertNotIn("Hidden", str(error.exception))

    def test_plain_formats_and_snapshot(self):
        for suffix in (".txt", ".MD", ".csv"):
            path = self.path.with_suffix(suffix)
            path.write_bytes(b"\xef\xbb\xbfA, B\r\nx, y")
            snapshot = intake.extract(path)
            path.write_text("later change")
            self.assertEqual(snapshot.text, "A, B\nx, y")
            self.assertNotIn("PrivateSource", snapshot.text)

    def test_unsafe_files(self):
        for suffix, content in (
            (".txt", b"\xff"), (".txt", b"x" * (1024 * 1024 + 1)),
            (".csv", b"password,fictional"), (".csv", b"user,api_key\nA,fictional"),
            (".xlsm", _zip(_fixture())), (".pdf", b"test"),
        ):
            with self.subTest(suffix=suffix):
                self.path = self.path.with_suffix(suffix)
                self.fail_file(content)
        self.path = self.path.with_suffix(".txt")
        self.path.unlink(missing_ok=True)
        self.path.symlink_to(self.root)
        with self.assertRaises(intake.IntakeError):
            intake.extract(self.path)
        with self.assertRaises(intake.IntakeError):
            intake.extract(self.root / "unknown.txt")

    def test_change_during_read(self):
        self.path = self.path.with_suffix(".txt")
        self.path.write_text("before")
        original = intake.os.stat

        def replace(path, **kwargs):
            self.path.write_text("after")
            return original(path, **kwargs)

        with patch.object(intake.os, "stat", side_effect=replace), self.assertRaises(intake.IntakeError):
            intake.extract(self.path)

    def test_visible_cells_and_local_exclusions(self):
        self.path.write_bytes(_zip(_fixture()))
        result = intake.extract(self.path)
        for expected in ("Sheet 1 A1 [text] \"Red kite\"", "Sheet 1 F1 [number] 45782.50",
                         "Sheet 1 G1 [boolean] true", "Sheet 1 A3 [text] \"Hello & world\"",
                         "Sheet 2 AA6 [date] 2026-04-01", "unformatted", "serial"):
            self.assertIn(expected, result.text)
        for forbidden in ("Hidden", "VisibleName", "VisibleAgain", "777", "Sheet 1 D1",
                          "Sheet 1 E1", "Sheet 2 AB6", "Sheet 1 B1", "Sheet 1 A2", "PrivateSource",
                          "example.invalid"):
            self.assertNotIn(forbidden, result.text)
        self.assertIn("Email addresses removed (1)", result.findings)
        self.assertIn("Hidden sheets omitted (2)", result.excluded)
        self.assertIn("Cells in hidden rows or columns omitted (4)", result.excluded)
        self.assertIn("Formula cells and cached results omitted (3)", result.excluded)
        for location in ("Sheet 1 D1", "Sheet 1 E1", "Sheet 2 AB6"):
            self.assertIn(location, result.excluded)
        self.assertNotIn("HiddenValue", str(result.excluded))
        self.assertNotIn("VisibleName", str(result.excluded))
        self.assertEqual(result.sha256, hashlib.sha256(result.text.encode()).hexdigest())
        self.assertEqual(intake.filter_text(result.text).text, result.text)

    def test_visible_cell_safety(self):
        for text in ("api key", "Password", "Bearer <![CDATA[fictional]]>", "password=fictional",
                     "bearer &#x2066;fictional", "_x000D_", "x" * 16001):
            parts = _fixture()
            parts[_SHEET] = parts[_SHEET].replace("user@example.invalid", text)
            with self.subTest(text=text[:30]):
                self.fail_file(_zip(parts))

    def test_invalid_worksheet_structures(self):
        for old, new in (('hidden="true"', 'hidden="maybe"'), ('<v>1</v>', '<v>500</v>'),
                         ('r="A3"', 'r="A1"'), ('r="A3"', 'r="XFE3"'), ('r="F1"', 'r="D1"'),
                         ('<f/>', '<f t="array" ref="E1:F1"/>'), ('<f/>', '<unexpected/>'),
                         ('<v>45782.50</v>', '<v><f>Hidden</f>123</v>'),
                         ('</worksheet>', '<mergeCells/></worksheet>'),
                         ('<sheetData>', '<sheetFormatPr zeroHeight="true"/><sheetData>')):
            parts = _fixture()
            parts[_SHEET] = parts[_SHEET].replace(old, new)
            with self.subTest(new=new):
                self.fail_file(_zip(parts))

    def test_invalid_package_and_unsafe_xml(self):
        for name, value in (("../private.xml", "<x/>"), ("xl/vbaProject.bin", b""),
                            ("XL/WORKBOOK.XML", "<x/>"), ("xl/unused.xml", "<not_closed>"),
                            ("xl/unused.xml", '<!DOCTYPE x [<!ENTITY y "Hidden">]><x>&y;</x>'),
                            ("xl/unused.xml", '<!DOCTYPE x SYSTEM "https://example.invalid/a"><x/>'),
                            ("xl/unused.xml", "<z>" * 50 + "</z>" * 50),
                            ("docProps/bomb.xml", "<x>" + "A" * (8 * 1024 * 1024) + "</x>")):
            parts = _fixture()
            parts[name] = value
            with self.subTest(name=name):
                self.fail_file(_zip(parts))
        parts = _fixture()
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace("sheet.main", "macroEnabled.main")
        self.fail_file(_zip(parts))
        parts = _fixture()
        name = "xl/_rels/workbook.xml.rels"
        parts[name] = parts[name].replace("worksheets/sheet2.xml", "https://example.invalid/sheet.xml")
        self.fail_file(_zip(parts))

    def test_bad_zip_and_encryption(self):
        data = _zip(_fixture())
        central = data.index(b"PK\x01\x02")
        for offset in (6, central + 8):
            corrupted = bytearray(data)
            corrupted[offset] |= 1
            self.fail_file(corrupted)
        for offset in (14, central + 16, central + 24):
            corrupted = bytearray(data)
            struct.pack_into("<I", corrupted, offset, 1)
            self.fail_file(corrupted)
        self.fail_file(data[:-1])
        self.fail_file(b"not a zip")
        with patch.object(intake, "_parts", side_effect=RuntimeError("HiddenParserValue")):
            self.fail_file(data)


if __name__ == "__main__":
    unittest.main()
