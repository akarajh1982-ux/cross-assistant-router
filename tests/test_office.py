"""Offline tests for document editing: what may change, what never does, and what stays byte-identical."""
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import office

S = 'xmlns="urn:s" xmlns:r="urn:r"'
RELS = '<Relationships>{}</Relationships>'
REL = '<Relationship Id="{}" Type="http://x/{}" Target="{}"/>'


def text_cell(ref, value, style=""):
    return f'<c r="{ref}"{style} t="inlineStr"><is><t>{value}</t></is></c>'


class OfficeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)

    def make(self, name, parts):
        path = self.temp / name
        with zipfile.ZipFile(path, "w") as archive:
            for part, text in parts.items():
                archive.writestr(part, text)
        return path

    def workbook(self):
        rows = ('<row r="1">' + text_cell("A1", "Vendor") + text_cell("B1", "Status") + text_cell("C1", "Weight")
                + '</row><row r="2">' + text_cell("A2", "Alpha", ' s="3"') + text_cell("B2", "waiting")
                + '<c r="C2"><v>40</v></c><c r="D2"><f>C2*2</f><v>80</v></c></row>'
                + '<row r="3">' + text_cell("A3", "Beta 2") + '</row><row r="4"/>')
        return self.make("t.xlsx", {
            "xl/workbook.xml": f'<workbook {S}><sheets><sheet name="RFP" r:id="r1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": RELS.format(REL.format("r1", "worksheet", "s.xml")),
            "xl/s.xml": f'<worksheet {S}><sheetData>{rows}</sheetData></worksheet>',
            "xl/other.bin": "untouched"})

    def test_workbook_edits_and_refusals(self):
        source, target = self.workbook(), self.temp / "out.xlsx"
        before = source.read_bytes()
        changes = [{"where": w, "old": o, "new": n} for w, o, n in (
            ("RFP!B2", "waiting", "Awaiting proposal"), ("RFP!A2", "Alpha", "Alpha & <Co>"),
            ("RFP!B3", "", "To confirm"), ("RFP!B4", "", "Owner to confirm"),
            ("RFP!C2", "40", "50"), ("RFP!D2", "80", "x"), ("RFP!C3", "", "high"),
            ("RFP!A3", "Beta 2", "Beta 3"), ("RFP!A1", "wrong", "x"), ("RFP!B9", "", "x"),
            ("Nope!A1", "", "x"), ("RFP!E2", "", "due in 5 days"), ("RFP!E3", "", "=HYPERLINK()"))]
        applied, refused = office.apply(source, target, changes)
        self.assertEqual([c["where"] for c in applied], ["RFP!B2", "RFP!A2", "RFP!B3", "RFP!B4"])
        self.assertEqual({c["where"]: c["refused"] for c in refused}, {
            "RFP!C2": "number_or_date", "RFP!D2": "formula", "RFP!C3": "weight_or_criteria",
            "RFP!A3": "numbers_would_change", "RFP!A1": "old_text_does_not_match", "RFP!B9": "row_does_not_exist",
            "Nope!A1": "no_such_place", "RFP!E2": "numbers_would_change", "RFP!E3": "text_not_allowed"})
        text = office.read_file(target)
        for line in ("B2: Awaiting proposal", "A2: Alpha & <Co>", "B3: To confirm", "B4: Owner to confirm",
                     "C2: 40", "D2: 80  [=C2*2]"):
            self.assertIn(line, text)
        self.assertEqual(source.read_bytes(), before)
        with zipfile.ZipFile(source) as a, zipfile.ZipFile(target) as b:
            self.assertEqual(a.namelist(), b.namelist())
            self.assertIn(b'<calcPr fullCalcOnLoad="1"/>', b.read("xl/workbook.xml"))
            for name in a.namelist():
                if name not in ("xl/s.xml", "xl/workbook.xml"):
                    self.assertEqual(a.read(name), b.read(name))
            self.assertIn(b' s="3" t="inlineStr"', b.read("xl/s.xml"))
        self.assertIn("4 applied, 9 refused", office.report("t.xlsx", applied, refused))

    def test_named_column_can_be_protected_and_original_never_replaced(self):
        source = self.workbook()
        applied, refused = office.apply(source, self.temp / "o.xlsx",
                                        [{"where": "RFP!B2", "old": "waiting", "new": "done"}], ["status"])
        self.assertEqual((applied, refused[0]["refused"]), ([], "weight_or_criteria"))
        with self.assertRaises(office.Stop):
            office.apply(source, source, [])

    def test_document_and_slide_paragraphs(self):
        w = 'xmlns:w="urn:w"'
        doc = self.make("d.docx", {"word/document.xml": (
            f'<w:document {w}><w:body><w:p w:a="x>y"><w:r><w:t>Vendor </w:t></w:r><w:r><w:t>pending</w:t></w:r></w:p>'
            '<w:p/><w:p><w:r><w:t>Weight 40%</w:t></w:r></w:p>'
            '<w:p><w:del/><w:r><w:t>tracked</w:t></w:r></w:p></w:body></w:document>')})
        applied, refused = office.apply(doc, self.temp / "d2.docx", [
            {"where": "p1", "old": "Vendor pending", "new": "Vendor reply pending"},
            {"where": "p3", "old": "Weight 40%", "new": "Weight 45%"},
            {"where": "p4", "old": "tracked", "new": "x"}])
        self.assertEqual(len(applied), 1)
        self.assertEqual([c["refused"] for c in refused], ["numbers_would_change", "complex_paragraph"])
        self.assertIn("[p1] Vendor reply pending", office.read_file(self.temp / "d2.docx"))
        deck = self.make("s.pptx", {
            "ppt/presentation.xml": f'<p:presentation xmlns:p="urn:p" xmlns:r="urn:r"><p:sldIdLst>'
                                    '<p:sldId id="256" r:id="r1"/></p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels": RELS.format(REL.format("r1", "slide", "slides/slide1.xml")),
            "ppt/slides/slide1.xml": '<p:sld xmlns:p="urn:p" xmlns:a="urn:a"><a:p><a:r><a:t>Old title</a:t></a:r></a:p></p:sld>'})
        applied, _ = office.apply(deck, self.temp / "s2.pptx",
                                  [{"where": "s1.p1", "old": "Old title", "new": "عنوان أوضح"}])
        self.assertEqual(len(applied), 1)
        self.assertEqual(office.read_file(self.temp / "s2.pptx"), "## Slide 1\n[s1.p1] عنوان أوضح")

    def test_figures_cannot_change_sign_unit_order_or_date(self):
        for old, new in (("-5%", "5%"), ("2026-03-04", "2026-04-03"), ("Discount 20%", "Discount 20"),
                         ("Budget 100, target 200", "Budget 200, target 100"), ("30 days", "30 months"),
                         ("SAR 5", "USD 5"), ("5 مليون", "5 مليار"), ("5 kg", "5 lb"),
                         ("5 million USD", "5 million EUR"), ("-.5", ".5")):
            with self.subTest(old=old), self.assertRaises(office.Refused):
                office._check_text(old, new, old)
        office._check_text("Pay 30 days after SAR 5 invoice", "Payment: 30 days after the SAR 5 invoice.",
                           "Pay 30 days after SAR 5 invoice")

    def test_links_mixed_formats_double_edits_and_limits_are_refused(self):
        w = 'xmlns:w="urn:w"'
        doc = self.make("m.docx", {"word/document.xml": (
            f'<w:document {w}><w:body><w:p><w:hyperlink><w:r><w:t>Read</w:t></w:r></w:hyperlink></w:p>'
            '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Bold </w:t></w:r><w:r><w:t>plain</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Old</w:t></w:r></w:p></w:body></w:document>')})
        applied, refused = office.apply(doc, self.temp / "m2.docx", [
            {"where": "p1", "old": "Read", "new": "See"}, {"where": "p2", "old": "Bold plain", "new": "Other"},
            {"where": "p3", "old": "Old", "new": "First"}, {"where": "[p3]", "old": "Old", "new": "Second"}])
        self.assertEqual(len(applied), 1)
        self.assertEqual([c["refused"] for c in refused],
                         ["complex_paragraph", "mixed_formatting", "same_place_twice"])
        for reference in ("XFE1", "A1048577"):
            with self.assertRaises(office.Refused):
                office._split_reference(reference)

    def test_merged_header_protects_every_column_under_it(self):
        rows = ('<row r="1">' + text_cell("B1", "Evaluation criteria") + '</row><row r="2">'
                + text_cell("C2", "Technical fit") + "</row>")
        book = self.make("g.xlsx", {
            "xl/workbook.xml": f'<workbook {S}><sheets><sheet name="S" r:id="r1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": RELS.format(REL.format("r1", "worksheet", "s.xml")),
            "xl/s.xml": f'<worksheet {S}><sheetData>{rows}</sheetData>'
                        '<mergeCells><mergeCell ref="B1:D1"/></mergeCells></worksheet>'})
        _, refused = office.apply(book, self.temp / "g2.xlsx",
                                  [{"where": "S!C2", "old": "Technical fit", "new": "Other"}])
        self.assertEqual(refused[0]["refused"], "weight_or_criteria")

    def test_cells_filled_by_an_array_formula_are_refused(self):
        rows = ('<row r="1"><c r="A1" t="str"><f t="array" ref="A1:B1">X</f><v>x</v></c>'
                '<c r="B1" t="str"><v>spread</v></c></row>')
        book = self.make("a.xlsx", {
            "xl/workbook.xml": f'<workbook {S}><sheets><sheet name="S" r:id="r1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": RELS.format(REL.format("r1", "worksheet", "s.xml")),
            "xl/s.xml": f'<worksheet {S}><sheetData>{rows}</sheetData></worksheet>'})
        _, refused = office.apply(book, self.temp / "a2.xlsx", [{"where": "S!B1", "old": "spread", "new": "y"}])
        self.assertEqual(refused[0]["refused"], "formula")

    def test_hidden_slides_give_neither_text_nor_pictures(self):
        parts = {
            "ppt/presentation.xml": '<p xmlns:r="urn:r"><sldIdLst><sldId id="1" r:id="r1"/>'
                                    '<sldId id="2" r:id="r2"/></sldIdLst></p>',
            "ppt/_rels/presentation.xml.rels": RELS.format(REL.format("r1", "slide", "slides/a.xml")
                                                           + REL.format("r2", "slide", "slides/b.xml")),
            "ppt/slides/a.xml": "<s><p><t>Public</t></p></s>",
            "ppt/slides/b.xml": '<s show="false"><p><t>Secret</t></p></s>',
            "ppt/slides/_rels/a.xml.rels": RELS.format(REL.format("r1", "image", "../media/ok.png")),
            "ppt/slides/_rels/b.xml.rels": RELS.format(REL.format("r1", "image", "../media/secret.png")
                                                       + REL.format("r2", "comments", "../comments/c.xml")),
            "ppt/comments/c.xml": "<c><t>Secret comment</t></c>",
            "ppt/media/ok.png": "x" * 9000, "ppt/media/secret.png": "x" * 9000}
        out = self.temp / "pics"
        out.mkdir()
        documents, images, _ = office.load([self.make("h.pptx", parts)], out)
        self.assertNotIn("Secret", documents[0][1])
        self.assertEqual([p.name for p in images], ["0-h.pptx-ok.png"])

    def test_comments_and_pictures_are_included(self):
        doc = self.make("c.docx", {
            "word/document.xml": "<d><p><t>Body</t></p></d>", "word/comments.xml": "<c><p><t>Check this</t></p></c>",
            "word/header1.xml": "<h><p><t>Confidential</t></p></h>",
            "word/media/big.png": "x" * 9000, "word/media/icon.png": "x" * 10, "word/media/v.emf": "x" * 9000})
        text = office.read_file(doc)
        self.assertIn("Check this", text)
        self.assertIn("Confidential", text)
        out = self.temp / "pics"
        out.mkdir()
        _, images, notes = office.load([doc], out)
        self.assertEqual([p.name for p in images], ["0-c.docx-big.png"])
        self.assertIn("1 pictures left out", notes[0])


if __name__ == "__main__":
    unittest.main()
