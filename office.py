"""Read documents for the room, and write approved text changes into copies of them.

Editing splices only the changed cell or paragraph into the original XML, so the rest of the
file is kept (a workbook is also told to recalculate on open). Formulas, numbers and weight/criteria cells are never changed.
"""
import os
import posixpath
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from xml.parsers import expat
from xml.sax.saxutils import escape
import zipfile

MAX_TEXT = 200_000           # characters of file text per session
MAX_UNZIPPED = 100_000_000   # bytes, per Office file
MAX_IMAGE = 3_500_000        # bytes, so the base64 form fits Claude's image limit
MAX_IMAGES = 20
MIN_PICTURE = 8_000          # embedded pictures smaller than this are icons and bullets
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
TEXT = {".txt", ".md", ".csv", ".json"}
EDITABLE = {".xlsx", ".docx", ".pptx"}
PROTECTED = ("weight", "criteria", "criterion", "وزن", "أوزان", "الأوزان", "معيار", "معايير", "المعايير")


class Stop(Exception):
    """The room cannot continue. The message says why."""


# ---------------------------------------------------------------- xml helpers

def _local(tag):
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


def _attr(element, name):
    return next((value for key, value in element.attrib.items() if _local(key) == name), None)


def _all(element, name):
    return (child for child in element.iter() if _local(child.tag) == name)


def _words(element):
    return "".join(node.text or "" for node in _all(element, "t"))


def _xml(archive, name):
    return ET.fromstring(archive.read(name))


def _rels(archive, part):
    """Relationship id to (type, target part) for one part."""
    folder, base = posixpath.split(part)
    name = f"{folder}/_rels/{base}.rels"
    if name not in archive.namelist():
        return {}
    out = {}
    for rel in _xml(archive, name):
        target = rel.get("Target", "")
        target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        out[rel.get("Id")] = (rel.get("Type", "").rsplit("/", 1)[-1], target)
    return out


def _paragraphs(data):
    return [_words(p) for p in _all(ET.fromstring(data), "p")]


def _slides(archive):
    """(number, part, hidden) in presentation order."""
    part = "ppt/presentation.xml"
    rels = _rels(archive, part)
    # Only the first list: PowerPoint sections repeat slide ids later, without a file reference.
    listed = next(_all(_xml(archive, part), "sldIdLst"), [])
    for number, entry in enumerate(listed, 1):
        rel = next(v for k, v in entry.attrib.items() if k.endswith("}id"))
        target = rels[rel][1]
        yield number, target, _xml(archive, target).get("show") in ("0", "false", "off")


def _visible(archive):
    """Parts reachable from the slides that are shown: the only ones whose extras and pictures are read."""
    found, queue = set(), [part for _, part, hidden in _slides(archive) if not hidden]
    while queue:
        part = queue.pop()
        if part in found:
            continue
        found.add(part)
        for kind, target in _rels(archive, part).values():
            if kind not in ("slide", "slideLayout", "slideMaster", "notesMaster") and target in archive.namelist():
                queue.append(target)
    return found


def _sheets(archive):
    """(name, part, hidden) in workbook order."""
    part = "xl/workbook.xml"
    rels = _rels(archive, part)
    for sheet in _all(_xml(archive, part), "sheet"):
        yield sheet.get("name"), rels[_attr(sheet, "id")][1], sheet.get("state") in ("hidden", "veryHidden")


def _shared(archive):
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    return [_words(item) for item in _all(_xml(archive, "xl/sharedStrings.xml"), "si")]


# ---------------------------------------------------------------- dates

def _date_styles(archive):
    """Indexes of the cell styles that show a number as a date."""
    if "xl/styles.xml" not in archive.namelist():
        return set()
    styles = _xml(archive, "xl/styles.xml")
    custom = {f.get("numFmtId"): re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", f.get("formatCode", "")).lower()
              for f in _all(styles, "numFmt")}
    dates = {str(number) for number in (14, 15, 16, 17, 22)}
    dates |= {key for key, code in custom.items() if "y" in code or "d" in code}
    formats = next(_all(styles, "cellXfs"), [])
    return {str(index) for index, style in enumerate(formats) if style.get("numFmtId") in dates}


def _date(value, start):
    try:
        moment = start + timedelta(days=float(value))
    except (ValueError, OverflowError):
        return value
    return moment.strftime("%Y-%m-%d %H:%M" if moment.hour or moment.minute else "%Y-%m-%d")


# ---------------------------------------------------------------- reading

def _cells(archive, part, shared):
    """(reference, value, formula, type, style) for one sheet."""
    for cell in _all(_xml(archive, part), "c"):
        kind = cell.get("t")
        value = next((v.text or "" for v in _all(cell, "v")), "")
        formula = next((f.text or "" for f in _all(cell, "f")), None)
        if kind == "s" and value:
            value = shared[int(value)]
        elif kind == "inlineStr":
            value = _words(cell)
        yield cell.get("r"), value, formula, kind, cell.get("s")


def _extras(archive, names):
    """Text from parts that sit beside the body: comments, notes, headers, charts, diagrams."""
    groups = (("Comments", r"(word/comments|xl/comments\d*|xl/threadedComments/[^/]+|ppt/comments/[^/]+)\.xml"),
              ("Headers and footers", r"word/(header|footer)\d+\.xml"),
              ("Footnotes", r"word/(footnotes|endnotes)\.xml"),
              ("Charts", r"(word|xl|ppt)/charts/chart\w*\.xml"),
              ("Diagrams", r"(word|xl|ppt)/diagrams/data\d+\.xml"),
              ("Text boxes", r"xl/drawings/drawing\d+\.xml"))
    out = []
    for title, pattern in groups:
        found = []
        for name in sorted(names):
            if re.fullmatch(pattern, name):
                words = [(node.text or "").strip() for node in _xml(archive, name).iter()
                         if _local(node.tag) in ("t", "v", "text")]
                if any(words):
                    found.append(" | ".join(filter(None, words)))
        if found:
            out.append(f"## {title} (read only)\n" + "\n".join(found))
    return out


def _docx(archive):
    lines = [f"[p{number}] {text}" for number, text in
             enumerate(_paragraphs(archive.read("word/document.xml")), 1) if text]
    return lines


def _pptx(archive):
    out = []
    for number, part, hidden in _slides(archive):
        if hidden:
            continue
        out.append(f"## Slide {number}")
        out += [f"[s{number}.p{index}] {text}" for index, text in
                enumerate(_paragraphs(archive.read(part)), 1) if text]
        for kind, target in _rels(archive, part).values():
            if kind == "notesSlide":
                notes = [t for t in _paragraphs(archive.read(target)) if t and not t.isdigit()]
                out += ["Speaker notes (read only): " + " ".join(notes)] if notes else []
    return out


def _xlsx(archive):
    out, dates, shared = [], _date_styles(archive), _shared(archive)
    book = _xml(archive, "xl/workbook.xml")
    old = any(p.get("date1904") in ("1", "true") for p in _all(book, "workbookPr"))
    start = datetime(1904, 1, 1) if old else datetime(1899, 12, 30)
    for name, part, hidden in _sheets(archive):
        out.append(f"## Sheet {name}{' (hidden)' if hidden else ''}")
        for reference, value, formula, kind, style in _cells(archive, part, shared):
            if kind in (None, "n") and value and style in dates:
                value = _date(value, start)
            if value or formula:
                out.append(f"{reference}: {value}" + (f"  [={formula}]" if formula else ""))
    return out


OFFICE = {".docx": _docx, ".pptx": _pptx, ".xlsx": _xlsx}


def _open(path):
    archive = zipfile.ZipFile(path)
    if sum(item.file_size for item in archive.infolist()) > MAX_UNZIPPED:
        archive.close()
        raise Stop(f"{path.name} is too large when unpacked.")
    return archive


def _pdf_text(path):
    tool = shutil.which("pdftotext")
    if tool:
        command = [tool, "-layout", str(path), "-"]
    elif sys.platform == "darwin":
        script = ('ObjC.import("Quartz"); function run(a) { return ObjC.unwrap('
                  '$.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(a[0])).string) }')
        command = ["/usr/bin/osascript", "-l", "JavaScript", "-e", script, str(path)]
    else:
        raise Stop(f"{path.name}: reading PDF needs pdftotext (install poppler).")
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=120).stdout


def read_file(path):
    """Text of one document. Editable places carry an address such as A1, [p3] or [s2.p1]."""
    kind = path.suffix.lower()
    try:
        if kind in TEXT:
            text = path.read_text(encoding="utf-8-sig")
        elif kind in OFFICE:
            with _open(path) as archive:
                lines = OFFICE[kind](archive)
                names = _visible(archive) if kind == ".pptx" else archive.namelist()
                text = "\n".join(lines + _extras(archive, names))
        elif kind == ".pdf":
            text = _pdf_text(path)
        else:
            raise Stop(f"{path.name}: unsupported type. Use docx, pptx, xlsx, pdf, txt, md, csv, json, png or jpg.")
    except Stop:
        raise
    except Exception as error:
        raise Stop(f"Could not read {path.name} ({type(error).__name__}).") from None
    if not text.strip():
        raise Stop(f"{path.name} has no readable text. Export its pages as PNG or JPG instead.")
    return text


def _pictures(path, folder, room):
    """Copy pictures out of an Office file or render PDF pages. Returns (paths, number left out)."""
    kind, found, left = path.suffix.lower(), [], 0
    if kind in OFFICE:
        with _open(path) as archive:
            visible = _visible(archive) if kind == ".pptx" else None
            for item in archive.infolist():
                if visible is not None and item.filename not in visible:
                    continue
                suffix = Path(item.filename).suffix.lower()
                if "/media/" not in item.filename or item.file_size < MIN_PICTURE:
                    continue
                if suffix not in IMAGES or item.file_size > MAX_IMAGE or len(found) >= room:
                    left += 1
                    continue
                target = Path(folder) / f"{MAX_IMAGES - room + len(found)}-{path.name}-{Path(item.filename).name}"
                target.write_bytes(archive.read(item))
                found.append(target)
    elif kind == ".pdf" and shutil.which("pdftoppm") and room:
        prefix = Path(folder) / f"{MAX_IMAGES - room}-{path.name}-page"
        subprocess.run([shutil.which("pdftoppm"), "-png", "-r", "80", "-l", str(room), str(path), str(prefix)],
                       check=False, timeout=180, capture_output=True)
        found = sorted(p for p in Path(folder).glob(f"{prefix.name}*.png") if p.stat().st_size <= MAX_IMAGE)
    return found, left


def load(paths, pictures_to=None):
    """(documents, images, notes). With pictures_to, pictures inside the files are attached too."""
    documents, images, notes = [], [], []
    paths = [Path(p) for p in paths]
    for path in paths:
        if not path.is_file():
            raise Stop(f"File not found: {path}")
        if path.suffix.lower() in IMAGES:
            if path.stat().st_size > MAX_IMAGE:
                raise Stop(f"{path.name} is over {MAX_IMAGE // 1_000_000} MB. Export it smaller.")
            images.append(path.resolve())
        else:
            documents.append((path.name, read_file(path)))
    if len(images) > MAX_IMAGES:
        raise Stop(f"Attach at most {MAX_IMAGES} images.")
    if len({label for label, _ in documents}) != len(documents):
        raise Stop("Two attached files have the same name. Rename one.")
    if sum(len(text) for _, text in documents) > MAX_TEXT:
        raise Stop(f"The files hold more than {MAX_TEXT:,} characters of text. Attach fewer.")
    if pictures_to:
        for path in paths:
            if path.suffix.lower() not in IMAGES:
                found, left = _pictures(path, pictures_to, MAX_IMAGES - len(images))
                images += found
                if left:
                    notes.append(f"{path.name}: {left} pictures left out (limit, size or format).")
    return documents, images, notes


# ---------------------------------------------------------------- editing

_TAG = re.compile(rb"""<(?:[^>"']|"[^"]*"|'[^']*')*>""")


def _spans(data):
    """Every element as [local name, start, end, inner start, inner end, attributes, parents]."""
    found, stack = [], []
    parser = expat.ParserCreate()

    def start(name, attributes):
        begin = parser.CurrentByteIndex
        opening = _TAG.match(data, begin)
        node = [_local(name), begin, opening.end(), opening.end(), opening.end(), attributes,
                tuple(n[0] for n in stack)]
        found.append(node)
        stack.append(node)

    def end(_name):
        node = stack.pop()
        if not data[node[1]:node[3]].endswith(b"/>"):
            node[4] = parser.CurrentByteIndex
            node[2] = data.index(b">", node[4]) + 1

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.Parse(data, True)
    return found


def _inside(spans, outer, names):
    return [s for s in spans if s[0] in names and outer[1] < s[1] and s[2] <= outer[2]]


def _prefix(data, node):
    name = re.match(rb"<([\w.-]+:)?", data[node[1]:node[3]])
    return (name.group(1) or b"").decode()


def _splice(data, edits):
    for start, end, replacement in sorted(edits, reverse=True):
        data = data[:start] + replacement + data[end:]
    return data


# A figure is its sign, currency, digits and the word that follows ("30 days", "5 million USD"),
# so none of those can silently change. Deliberately strict: some harmless rewording is refused too.
_CURRENCY = r"(?:[$€£]|SAR|USD|AED|EUR|GBP|ريال|دولار|درهم)"
_SCALE = r"(?:thousand|million|billion|ألف|مليون|مليار)"
_NUMBER = re.compile(rf"(?:(?<![\w])[-−+]\s?)?(?:{_CURRENCY}\s?)?(?:\d+(?:[.,:/\-]\d+)*|(?<!\w)\.\d+)"
                     rf"(?:\s?(?:[%٪$€£]|{_SCALE}\s+[^\W\d_]+|[^\W\d_]+))?", re.IGNORECASE)


def _numbers(text):
    """Figures in reading order."""
    return [re.sub(r"\s", "", match).casefold() for match in _NUMBER.findall(text)]


class Refused(Exception):
    """One proposed change may not be made. The message is a short code."""


def _check_text(old, new, expected):
    if expected.strip() != old.strip():
        raise Refused("old_text_does_not_match")
    if not new.strip() or new == old:
        raise Refused("no_change")
    if _numbers(new) != _numbers(old):
        raise Refused("numbers_would_change")
    if new.lstrip().startswith("=") or len(new) > 2000 or any(ord(c) < 32 and c not in "\n\t" for c in new):
        raise Refused("text_not_allowed")


def _format(data, spans, run):
    """A run's formatting, ignoring spell-check and language marks."""
    properties = next(iter(_inside(spans, run, ("rPr",))), None)
    if not properties:
        return b""
    raw = data[properties[1]:properties[2]]
    raw = re.sub(rb"""\s(?:lang|altLang|dirty|err|noProof)=("[^"]*"|'[^']*')""", b"", raw)
    raw = re.sub(rb"<(?:w:)?(?:lang|noProof)\b[^>]*/>", b"", raw)
    return b"" if re.fullmatch(rb"<[\w:]*rPr\s*/>|<[\w:]*rPr\s*>\s*</[\w:]*rPr>", raw) else raw


def _paragraph_edit(data, spans, number, old, new):
    paragraphs = [s for s in spans if s[0] == "p"]
    if not 1 <= number <= len(paragraphs):
        raise Refused("no_such_place")
    node = paragraphs[number - 1]
    if _inside(spans, node, ("p", "fld", "fldSimple", "instrText", "ins", "del", "oMath", "br", "tab",
                             "hyperlink", "hlinkClick", "footnoteReference", "endnoteReference")):
        raise Refused("complex_paragraph")
    texts = _inside(spans, node, ("t",))
    if not texts:
        raise Refused("complex_paragraph")
    if len({_format(data, spans, run) for run in _inside(spans, node, ("r",))
            if _inside(spans, run, ("t",))}) > 1:
        raise Refused("mixed_formatting")
    current = "".join(ET.fromstring(b"<a>%s</a>" % data[t[3]:t[4]]).text or "" for t in texts)
    _check_text(current, new, old)
    edits = []
    for index, item in enumerate(texts):
        prefix = _prefix(data, item)
        space = ' xml:space="preserve"' if prefix == "w:" else ""
        body = escape(new.replace("\n", " ")) if index == 0 else ""
        edits.append((item[1], item[2], f"<{prefix}t{space}>{body}</{prefix}t>".encode()))
    return edits


def _split_reference(reference):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})", reference)
    if not match:
        raise Refused("no_such_place")
    column = 0
    for letter in match.group(1):
        column = column * 26 + ord(letter) - 64
    if column > 16384 or int(match.group(2)) > 1048576:
        raise Refused("no_such_place")
    return column, int(match.group(2))


def _box(area):
    first, _, last = area.partition(":")
    (c1, r1), (c2, r2) = _split_reference(first), _split_reference(last or first)
    return c1, r1, c2, r2


def _protected(cells, column, row, words, merged):
    """A weight or criteria header above, or a label to the left, protects the cell."""
    for reference, value, _formula, kind, _style in cells:
        first_column, first_row = _split_reference(reference)
        last_column, last_row = next(((c2, r2) for c1, r1, c2, r2 in merged if (c1, r1) == (first_column, first_row)),
                                     (first_column, first_row))
        header = (first_column <= column <= last_column and first_row <= row) or (
            first_row <= row <= last_row and first_column <= column)
        if header and kind in ("s", "str", "inlineStr"):
            text = value.casefold()
            # Long sentences that merely mention weights are not headers. Words the user named always count.
            if any(word in text for word in words[len(PROTECTED):]) or (
                    len(value) <= 60 and any(word in text for word in words[:len(PROTECTED)])):
                return True
    return False


def _cell_edit(data, spans, cells, reference, old, new, words, tables, merged, rich):
    column, row = _split_reference(reference)
    existing = next((c for c in cells if c[0] == reference), None)
    value, formula, kind = existing[1:4] if existing else ("", None, None)
    spread = [_box(s[5]["ref"]) for s in spans if s[0] == "f" and s[5].get("ref")]
    if formula is not None or any(c1 <= column <= c2 and r1 <= row <= r2 for c1, r1, c2, r2 in spread):
        raise Refused("formula")
    if value and kind not in ("s", "str", "inlineStr"):
        raise Refused("number_or_date")
    if _protected(cells, column, row, words, merged):
        raise Refused("weight_or_criteria")
    if any(c1 <= column <= c2 and r1 == row for c1, r1, c2, _ in tables):
        raise Refused("table_header")
    if any(c1 <= column <= c2 and r1 <= row <= r2 and (column, row) != (c1, r1) for c1, r1, c2, r2 in merged):
        raise Refused("merged_cell")
    _check_text(value, new, old)
    node = next((s for s in spans if s[0] == "c" and s[5].get("r") == reference), None)
    if node and (_inside(spans, node, ("r",)) or (kind == "s" and reference in rich)):
        raise Refused("mixed_formatting")

    def cell(prefix, style):
        style = f' s="{style}"' if style else ""
        return (f'<{prefix}c r="{reference}"{style} t="inlineStr"><{prefix}is><{prefix}t xml:space="preserve">'
                f"{escape(new)}</{prefix}t></{prefix}is></{prefix}c>").encode()

    if node:
        return (node[1], node[2], cell(_prefix(data, node), node[5].get("s")))
    rows = [s for s in spans if s[0] == "row"]
    target = next((s for s in rows if s[5].get("r") == str(row)), None)
    if target is None:
        raise Refused("row_does_not_exist")
    later = next((c for c in _inside(spans, target, ("c",))
                  if _split_reference(c[5].get("r"))[0] > column), None)
    xml = cell(_prefix(data, target), None)
    if later:
        return (later[1], later[1], xml)
    if data[target[1]:target[3]].endswith(b"/>"):
        prefix = _prefix(data, target)
        return (target[1], target[2], data[target[1]:target[3] - 2] + b">" + xml + f"</{prefix}row>".encode())
    return (target[4], target[4], xml)


def _rich_cells(archive, part):
    """Cells whose shared string mixes formats: replacing the text would flatten it."""
    if "xl/sharedStrings.xml" not in archive.namelist():
        return set()
    rich = {str(i) for i, item in enumerate(_all(_xml(archive, "xl/sharedStrings.xml"), "si"))
            if any(True for _ in _all(item, "rPr"))}
    return {c.get("r") for c in _all(_xml(archive, part), "c")
            if c.get("t") == "s" and any(v.text in rich for v in _all(c, "v"))}


def _recalculate(data):
    """Ask Excel to recalculate everything when the copy is opened."""
    spans = _spans(data)
    node = next((s for s in spans if s[0] == "calcPr"), None)
    if node:
        tag = data[node[1]:node[3]]
        tag = re.sub(rb"""\s(?:fullCalcOnLoad|calcMode)=("[^"]*"|'[^']*')""", b"", tag)  # default is automatic
        cut = -2 if tag.endswith(b"/>") else -1
        return _splice(data, [(node[1], node[3], tag[:cut] + b' fullCalcOnLoad="1"' + tag[cut:])])
    # calcPr belongs right after sheets, external references and defined names.
    after = [s for s in spans if s[0] in ("sheets", "functionGroups", "externalReferences", "definedNames")]
    end = max(s[2] for s in after)
    name = _prefix(data, after[0])
    return data[:end] + f'<{name}calcPr fullCalcOnLoad="1"/>'.encode() + data[end:]


def apply(source, target, changes, protect=()):
    """Write a copy of source with the allowed changes. Returns (applied, refused) lists of changes."""
    source, target = Path(source), Path(target)
    kind = source.suffix.lower()
    if kind not in EDITABLE:
        raise Stop(f"{source.name}: only xlsx, docx and pptx can be edited.")
    if target.resolve() == source.resolve():
        raise Stop("The improved copy cannot replace the original.")
    words = tuple(w.casefold() for w in (*PROTECTED, *protect) if w.strip())
    applied, refused, edits, seen = [], [], {}, set()
    with _open(source) as archive:
        shared = _shared(archive) if kind == ".xlsx" else []
        sheets = {name: part for name, part, _ in _sheets(archive)} if kind == ".xlsx" else {}
        slides = {number: part for number, part, hidden in _slides(archive) if not hidden} if kind == ".pptx" else {}
        parsed = {}
        for change in changes:
            where, old, new = (str(change.get(k, "")) for k in ("where", "old", "new"))
            try:
                if kind == ".xlsx":
                    sheet, _, reference = where.rpartition("!")
                    part = sheets.get(sheet.strip("'"))
                elif kind == ".docx":
                    match = re.fullmatch(r"p(\d+)", where.strip("[]"))
                    part = "word/document.xml" if match else None
                else:
                    match = re.fullmatch(r"s(\d+)\.p(\d+)", where.strip("[]"))
                    part = slides.get(int(match.group(1))) if match else None
                if not part:
                    raise Refused("no_such_place")
                place = (part, reference if kind == ".xlsx" else int(match.group(1 if kind == ".docx" else 2)))
                if place in seen:
                    raise Refused("same_place_twice")
                if part not in parsed:
                    data = archive.read(part)
                    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
                        raise Refused("unsupported_encoding")
                    parsed[part] = (data, _spans(data))
                data, spans = parsed[part]
                if kind == ".xlsx":
                    tables = [_box(_xml(archive, t).get("ref")) for k, t in _rels(archive, part).values()
                              if k == "table"]
                    merged = [_box(s[5]["ref"]) for s in spans if s[0] == "mergeCell"]
                    edit = _cell_edit(data, spans, list(_cells(archive, part, shared)), reference,
                                      old, new, words, tables, merged, _rich_cells(archive, part))
                    if any(e[0] == edit[0] for e in edits.get(part, ())):
                        raise Refused("apply_separately")
                    edits.setdefault(part, []).append(edit)
                else:
                    number = int(match.group(1 if kind == ".docx" else 2))
                    edits.setdefault(part, []).extend(_paragraph_edit(data, spans, number, old, new))
                seen.add(place)
                applied.append(change)
            except Refused as reason:
                refused.append(dict(change, refused=str(reason)))
        if applied:
            if kind == ".xlsx":
                data = archive.read("xl/workbook.xml")
                changed = _recalculate(data)
                edits["xl/workbook.xml"] = [(0, len(data), changed)]
            partial = target.with_name(target.name + ".partial")
            try:
                with zipfile.ZipFile(partial, "w") as out:
                    for item in archive.infolist():
                        data = archive.read(item)
                        if item.filename in edits:
                            data = _splice(data, edits[item.filename])
                            ET.fromstring(data)  # never ship a part that does not parse
                        out.writestr(item, data)
                os.replace(partial, target)
            finally:
                if partial.exists():
                    partial.unlink()
    return applied, refused


def report(name, applied, refused):
    """A Markdown change report."""
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ")

    lines = [f"# Changes to {name}", "", f"{len(applied)} applied, {len(refused)} refused. "
             "The original file was not modified. Formulas recalculate when the copy is opened.", "",
             "| Where | Before | After | Why |", "|---|---|---|---|"]
    lines += [f"| {cell(c['where'])} | {cell(c['old'])} | {cell(c['new'])} | {cell(c.get('reason', ''))} |"
              for c in applied]
    if refused:
        lines += ["", "## Refused", "", "| Where | Proposed | Rule |", "|---|---|---|"]
        lines += [f"| {cell(c.get('where'))} | {cell(c.get('new'))} | {c['refused']} |" for c in refused]
    return "\n".join(lines) + "\n"
