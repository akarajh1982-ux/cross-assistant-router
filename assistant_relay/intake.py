"""Offline intake of public or synthetic text and a limited SpreadsheetML subset."""

from dataclasses import dataclass
import hashlib
import io
import json
import os
import re
import stat
import struct
import unicodedata
import warnings
from xml.etree import ElementTree as ET
import zipfile
import zlib


@dataclass(frozen=True)
class Extract:
    text: str
    sha256: str
    findings: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()


class IntakeError(ValueError):
    """A local failure with a fixed message safe to display."""


_MAX_FILE = 1024 * 1024
_MAX_EXPANDED = 8 * _MAX_FILE
_MAX_TEXT = 16000
_INVALID_XLSX = "Unsupported or invalid XLSX. Export visible values to UTF-8 text and review them."
_SUSPECT = "Possible credentials detected. Remove them before continuing."
_TOO_LONG = "The sanitized text exceeds 16,000 characters. Shorten it and try again."

# A heuristic for public or synthetic material, never a substitute for reviewing it.
_SECRET = re.compile(r"""
    -----BEGIN[ -][A-Z0-9 -]{0,48}PRIVATE[ -]KEY-----
    | \b(?:sk-|github_pat_|gh[pousr]_|glpat-|xox[baprs]-|AIza|ya29\.|hf_|npm_)
        [a-z\d_-]{10,}
    | \b(?:AKIA|ASIA)[A-Z0-9]{16}\b
    | \beyJ[\w-]+\.[\w-]+\.[\w-]+
    | \bBearer(?:[ \t]+|[ \t]*[:=][ \t]*)["']?
        (?!(?:of|token|authentication|scheme|header|is)[.,;:!?]?(?:\s|\Z))
        [\w+./=-]+
    | \b(?:access|refresh|id|auth|session|personal[ _-]?access)[ _-]?token\b
        ["']?\s*[:=]\s*["']?[^\s,"'\]}]+
    | \b(?:api[ _-]?key|client[ _-]?secret|secret[ _-]?key|private[ _-]?key|
        password|passwd|passphrase|code[ _-]?verifier|authorization|cookie|
        session[ _-]?id|otp|one[ _-]?time[ _-]?code|token|secret)\b
        ["']?[ \t]*[:=]\s*["']?
        (?!(?:str(?:ing)?|Optional\[str\]|None|null)(?:\s|[,;]|\Z))[^\s,"'\]}]+
    | [?#&](?:access_token|refresh_token|id_token|id_token_hint|code_verifier)=[^&\s]+
    | (?:callback|oauth|authorize)[^\s?#]{0,256}[?#][^\s#]{0,512}\bcode=[^&\s]+
    | https?://[^/\s:@]+:[^/\s@]+@
""", re.IGNORECASE | re.VERBOSE)

_CREDENTIAL_FIELD = re.compile(r"""
    (?:^|[,;\t\n])[ ]*["']?
    (?:api[ _-]?key|password|passwd|passphrase|secret|secret[ _-]?key|client[ _-]?secret|
       private[ _-]?key|(?:access|refresh|auth|id|session)[ _-]?token|authorization|
       code[ _-]?verifier|session[ _-]?id|cookie|otp|one[ _-]?time[ _-]?code)
    ["']?[ ]*(?=[,;\t\n]|\Z)
""", re.IGNORECASE | re.VERBOSE)

_EMAIL_LOCAL = r"[\w.!#$%&'*+/=?^_\x60{|}~-]"
_EMAIL = re.compile(rf"(?<!{_EMAIL_LOCAL}){_EMAIL_LOCAL}+@[\w-]+(?:\.[\w-]+)+")
_ID = re.compile(
    r"(?i)\b(?:id|ssn|passport|national|government|tax|employee|customer|account|driver'?s?)"
    r"(?:[ _-]?(?:id|number|no|licen[cs]e))?[ \t]*[:=#][ \t]*[\"']?"
    r"([a-z0-9][a-z0-9-]{2,})"
)
_SSN = re.compile(r"(?<!\d)\d{3}[- ]\d{2}[- ]\d{4}(?!\d)")
_DIGITS = re.compile(r"(?<!\d)(?:\+?\d{1,3}[ -]?)?(?:\(\d{2,4}\)[ -]?)?\d(?:[ .-]?\d){3,}(?!\d)")
_DATE = re.compile(r"(?:\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{4})")


def _clean(text: str) -> str:
    if type(text) is not str or len(text) > _MAX_FILE:
        raise IntakeError("Use a short plain text input.")
    text = text.replace("\r\n", "\n")
    if any(c not in "\t\n\u200c\u200d" and unicodedata.category(c) in
           {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text):
        raise IntakeError("The text contains unsupported control or direction characters.")
    return text


def _check_secrets(text: str, *, table: bool = False) -> None:
    normalized = unicodedata.normalize("NFKC", text).replace("\u200c", "").replace("\u200d", "")
    has_fields = table or any(delimiter in normalized for delimiter in ",;\t")
    if _SECRET.search(normalized) or (has_fields and _CREDENTIAL_FIELD.search(normalized)):
        raise IntakeError(_SUSPECT)


def _redact(text: str, counts: dict[str, int]) -> str:
    def removed(label: str) -> str:
        counts[label] = counts.get(label, 0) + 1
        return "[removed]"

    def number(match: re.Match) -> str:
        value = match.group()
        digits = sum(c.isdecimal() for c in value)
        if digits < 7 or _DATE.fullmatch(value):
            return value
        if value.count(".") == 1 and value.replace(".", "").isdecimal():
            return value
        if 13 <= digits <= 19 and "+" not in value:
            return removed("Card-like numbers")
        if digits >= 9 and value.isdecimal():
            return removed("ID-like numbers")
        return removed("Phone numbers")

    text = _EMAIL.sub(lambda m: removed("Email addresses"), text)
    text = _ID.sub(lambda m: m.group()[:m.start(1) - m.start()] + removed("IDs"), text)
    text = _SSN.sub(lambda m: removed("IDs"), text)
    return _DIGITS.sub(number, text)


def _finish(text: str, counts: dict[str, int], excluded: tuple[str, ...] = ()) -> Extract:
    if not text.strip():
        raise IntakeError("There is no visible text to review.")
    if len(text) > _MAX_TEXT:
        raise IntakeError(_TOO_LONG)
    findings = tuple(f"{label} removed ({count})" for label, count in counts.items())
    return Extract(text, hashlib.sha256(text.encode("utf-8")).hexdigest(), findings, excluded)


def _filter(text: str, *, table: bool) -> Extract:
    text = _clean(text)
    _check_secrets(text, table=table)
    counts = {}
    return _finish(_redact(text, counts), counts)


def filter_text(text: str) -> Extract:
    """Check before redaction so another match cannot mask a credential."""
    return _filter(text, table=False)


def _snapshot(path) -> bytes:
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    # Avoid blocking on FIFOs or following a final symlink. Read the checked descriptor once.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags), "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_FILE:
            raise IntakeError("Choose a regular file up to 1 MiB.")
        data = source.read(_MAX_FILE + 1)
        after = os.fstat(source.fileno())
        current = os.stat(path, follow_symlinks=False)
        if (len(data) != before.st_size or identity(before) != identity(after)
                or identity(after) != identity(current)):
            raise IntakeError("The file changed during reading. Choose a stable copy.")
    return data


def extract(path) -> Extract:
    """Read one bounded file into memory. Only the sanitized snapshot survives."""
    try:
        path = os.fspath(path)
        if type(path) is not str:
            raise IntakeError("Choose a text file path.")
        extension = os.path.splitext(path)[1].lower()
        if extension not in {".txt", ".md", ".csv", ".xlsx"}:
            raise IntakeError("Choose a .txt, .md, .csv or .xlsx file.")
        data = _snapshot(path)
    except IntakeError:
        raise
    except Exception:
        raise IntakeError("Cannot read this file. Choose a regular local file.") from None
    if extension != ".xlsx":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            raise IntakeError("Save the text as UTF-8 and try again.") from None
        return _filter(text, table=extension == ".csv")

    try:
        return _workbook(_parts(data))
    except IntakeError:
        raise
    except Exception:
        # Parser exceptions can contain private XML, member names or file identifiers.
        raise IntakeError(_INVALID_XLSX) from None


def _require(condition) -> None:
    if not condition:
        raise IntakeError(_INVALID_XLSX)


class _Tree(ET.TreeBuilder):
    """Reject DTDs before entity expansion, and bound the XML tree before allocating it."""

    def __init__(self, limit):
        super().__init__()
        self.depth = 0
        self.remaining = limit

    def doctype(self, name, pubid, system):
        raise IntakeError(_INVALID_XLSX)

    def start(self, tag, attrs):
        self.depth += 1
        self.remaining -= 1
        _require(self.depth <= 48 and self.remaining >= 0 and len(attrs) <= 64)
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def _member(data: bytes, info: zipfile.ZipInfo, end: int) -> bytes:
    # The central directory can lie about sizes. Bound the inflater itself, and check
    # its end marker and CRC instead of trusting a truncated read of ZipExtFile.
    offset = info.header_offset
    header = struct.unpack_from("<4s5H3I2H", data, offset)
    signature, _, flags, method, _, _, crc, packed, size, name_len, extra_len = header
    _require(signature == b"PK\x03\x04" and flags == info.flag_bits and method == info.compress_type)
    name_start = offset + 30
    _require(data[name_start:name_start + name_len] == info.filename.encode("ascii"))
    start = name_start + name_len + extra_len
    stop = start + info.compress_size
    _require(stop <= end)
    if flags & 8:
        # Streaming ZIP writers put sizes in a trailing data descriptor.
        descriptor = data[stop:end]
        if len(descriptor) == 16:
            _require(descriptor.startswith(b"PK\x07\x08"))
            descriptor = descriptor[4:]
        _require(descriptor == struct.pack("<3I", info.CRC, info.compress_size, info.file_size))
    else:
        _require(stop == end and crc == info.CRC)
        if packed == size == 0xffffffff:
            # openpyxl streams parts with a ZIP64 local header even for small files.
            extra = data[name_start + name_len:start]
            _require(extra == struct.pack("<HHQQ", 1, 16, info.file_size, info.compress_size))
        else:
            _require(packed == info.compress_size and size == info.file_size)
    content = data[start:stop]
    if method == zipfile.ZIP_DEFLATED:
        inflater = zlib.decompressobj(-15)
        content = inflater.decompress(content, info.file_size + 1)
        _require(inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail)
    _require(len(content) == info.file_size and zlib.crc32(content) == info.CRC)
    return content


def _parts(data: bytes) -> dict[str, ET.Element]:
    # Require a single, unambiguous ZIP directory with no leading or trailing data.
    _require(len(data) >= 22)
    signature, disk, first_disk, count, total, size, start, comment = struct.unpack_from(
        "<4s4H2IH", data, len(data) - 22)
    _require(signature == b"PK\x05\x06" and not (disk or first_disk or comment))
    _require(count == total and 1 <= count <= 512 and start + size == len(data) - 22)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = sorted(archive.infolist(), key=lambda entry: entry.header_offset)
    _require(len(entries) == count and entries[0].header_offset == 0)
    _require(sum(entry.file_size for entry in entries) <= _MAX_EXPANDED)
    names = set()
    parts = {}
    remaining_nodes = 100000
    for index, entry in enumerate(entries):
        name = entry.filename
        lower = name.lower()
        _require(name == entry.orig_filename and len(name) <= 255)
        _require(re.fullmatch(r"[A-Za-z0-9_.\[\] /-]+", name))
        _require(all(component not in {"", ".", ".."} for component in name.removesuffix("/").split("/")))
        _require(lower not in names and not entry.volume and not stat.S_ISLNK(entry.external_attr >> 16))
        _require(not entry.flag_bits & ~0x80e and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
        _require(entry.file_size <= max(65536, entry.compress_size * 100))
        _require(not re.search(r"vba|macro|activex|encrypted", lower))
        _require(not lower.endswith(".bin") or lower.startswith("xl/printersettings/"))
        names.add(lower)
        end = entries[index + 1].header_offset if index + 1 < count else start
        content = _member(data, entry, end)
        if entry.is_dir():
            _require(not content)
        elif lower.endswith((".xml", ".rels", ".vml")):
            tree = _Tree(remaining_nodes)
            parser = ET.XMLParser(target=tree, encoding="utf-8")
            parser.feed(content.decode("utf-8-sig"))
            parts[name] = parser.close()
            remaining_nodes = tree.remaining
    return parts


_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_CONTENT = "application/vnd.openxmlformats-officedocument.spreadsheetml."
_WORKBOOK = "xl/workbook.xml"
_SHARED = "xl/sharedStrings.xml"


def _content_types(root: ET.Element) -> dict[str, str]:
    _require(root.tag == _TYPES + "Types")
    overrides = {}
    for item in root:
        kind = item.attrib["ContentType"]
        _require(not re.search(r"macro|vba|activex|encrypted", kind, re.I))
        if item.tag == _TYPES + "Override":
            name = item.attrib["PartName"]
            _require(name.startswith("/") and name[1:] not in overrides)
            overrides[name[1:]] = kind
        else:
            _require(item.tag == _TYPES + "Default")
    _require(overrides.get(_WORKBOOK) == _CONTENT + "sheet.main+xml")
    return overrides


def _relationships(root: ET.Element, base: str) -> dict[str, tuple[str, str]]:
    _require(root.tag == _PACKAGE + "Relationships")
    refs = {}
    for item in root:
        _require(item.tag == _PACKAGE + "Relationship")
        ident = item.attrib["Id"]
        kind = item.attrib["Type"]
        _require(ident and ident not in refs and not re.search(r"macro|vba|activex", kind, re.I))
        if kind in {_REL + "/officeDocument", _REL + "/worksheet", _REL + "/sharedStrings"}:
            _require(item.get("TargetMode", "Internal") == "Internal")
            target = item.attrib["Target"]
            name = target[1:] if target.startswith("/") else base + target
            _require(re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", name))
            _require(not {".", ".."}.intersection(name.split("/")))
            refs[ident] = (kind, name)
        else:
            # Metadata and external links are never resolved or included.
            refs[ident] = (kind, "")
    return refs


def _string(element: ET.Element) -> str:
    # Rich text is the concatenation of visible runs, excluding formatting and phonetics.
    values = []
    for item in element:
        if item.tag == _MAIN + "r":
            _require([child.tag for child in item] in ([_MAIN + "t"], [_MAIN + "rPr", _MAIN + "t"]))
            item = item[-1]
        _require(item.tag == _MAIN + "t" and not len(item))
        values.append(item.text or "")
    _require(values and (len(values) == 1 or all(item.tag == _MAIN + "r" for item in element)))
    raw = "".join(values)
    # SpreadsheetML escapes control characters as _xHHHH_. Refuse ambiguous escapes.
    _require(not re.search(r"_x[0-9a-f]{4}_", raw, re.I))
    return raw


def _strings(parts, refs, types) -> list[str]:
    targets = [name for kind, name in refs.values() if kind == _REL + "/sharedStrings"]
    if not targets:
        _require(_SHARED not in parts)
        return []
    _require(targets == [_SHARED] and types.get(_SHARED) == _CONTENT + "sharedStrings+xml")
    root = parts[_SHARED]
    _require(root.tag == _MAIN + "sst" and all(item.tag == _MAIN + "si" for item in root))
    return [_string(item) for item in root]


def _positive(value: str, maximum: int) -> int:
    _require(re.fullmatch(r"[1-9][0-9]{0,6}", value))
    result = int(value)
    _require(result <= maximum)
    return result


def _hidden(element: ET.Element, attr: str = "hidden") -> bool:
    value = element.get(attr, "0")
    _require(value in {"0", "1", "false", "true"})
    return value in {"1", "true"}


def _columns(sheet: ET.Element) -> set[int]:
    hidden = set()
    previous = 0
    for group in sheet.findall(_MAIN + "cols"):
        for col in group:
            _require(col.tag == _MAIN + "col" and not len(col))
            first = _positive(col.attrib["min"], 16384)
            last = _positive(col.attrib["max"], 16384)
            _require(previous < first <= last)
            previous = last
            if _hidden(col) or float(col.get("width", "1")) == 0:
                hidden.update(range(first, last + 1))
    return hidden


def _column(address: str, row: int) -> int:
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", address)
    _require(match and int(match[2]) == row)
    number = 0
    for letter in match[1]:
        number = number * 26 + ord(letter) - ord("A") + 1
    _require(number <= 16384)
    return number


def _value(cell: ET.Element, strings: list[str]) -> tuple[str, str]:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        _require(cell[0].tag == _MAIN + "is")
        return "text", _string(cell[0])
    _require(cell[0].tag == _MAIN + "v" and not len(cell[0]))
    value = cell[0].text or ""
    if kind == "s":
        _require(re.fullmatch(r"0|[1-9][0-9]{0,6}", value) and int(value) < len(strings))
        return "text", strings[int(value)]
    if kind == "b":
        _require(value in {"0", "1"})
        return "boolean", "true" if value == "1" else "false"
    if kind == "d":
        _require(re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)?", value))
        return "date", value
    _require(kind == "n" and re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value))
    return "number", value


def _cells(sheet: ET.Element, ordinal: int, strings: list[str], formulas: list[str]):
    _require(sheet.tag == _MAIN + "worksheet")
    data = sheet.findall(_MAIN + "sheetData")
    formats = sheet.findall(_MAIN + "sheetFormatPr")
    _require(len(data) == 1 and len(formats) <= 1)
    if formats:
        fmt = formats[0]
        _require(not _hidden(fmt, "zeroHeight") and float(fmt.get("defaultColWidth", "1")) > 0)
    _require(sheet.find(_MAIN + "mergeCells") is None)
    hidden_cols = _columns(sheet)
    previous_row = 0
    for row in data[0]:
        _require(row.tag == _MAIN + "row")
        number = _positive(row.attrib["r"], 1048576)
        _require(number > previous_row)
        previous_row = number
        hidden_row = _hidden(row) or float(row.get("ht", "1")) == 0
        previous_col = 0
        for cell in row:
            _require(cell.tag == _MAIN + "c" and not {"cm", "vm"}.intersection(cell.attrib))
            address = cell.attrib["r"]
            column = _column(address, number)
            _require(column > previous_col)
            previous_col = column
            tags = [child.tag for child in cell]
            if _MAIN + "f" in tags:
                _require(tags in ([_MAIN + "f"], [_MAIN + "f", _MAIN + "v"]))
                # Array and table formulas can cache results in neighbouring cells.
                formula = cell[0]
                _require(formula.get("t", "normal") == "normal" and formula.get("ref", address) == address)
                _require(not len(formula))
            else:
                _require(len(tags) <= 1)
            if hidden_row or column in hidden_cols:
                yield None
            elif _MAIN + "f" in tags:
                formulas.append(f"Sheet {ordinal} {address}")
                _require(len(formulas) <= 1024)
            elif tags:
                kind, value = _value(cell, strings)
                yield f"Sheet {ordinal} {address}", kind, value


def _workbook(parts: dict[str, ET.Element]) -> Extract:
    types = _content_types(parts["[Content_Types].xml"])
    root_refs = _relationships(parts["_rels/.rels"], "")
    _require([name for kind, name in root_refs.values() if kind == _REL + "/officeDocument"] == [_WORKBOOK])
    refs = _relationships(parts["xl/_rels/workbook.xml.rels"], "xl/")
    strings = _strings(parts, refs, types)
    workbook = parts[_WORKBOOK]
    sheets = workbook.findall(_MAIN + "sheets")
    _require(workbook.tag == _MAIN + "workbook" and len(sheets) == 1)
    visible = hidden = skipped = 0
    used = set()
    formulas = []
    values = []
    raw_size = 0
    for sheet in sheets[0]:
        _require(sheet.tag == _MAIN + "sheet")
        kind, name = refs[sheet.attrib["{" + _REL + "}id"]]
        _require(kind == _REL + "/worksheet" and name not in used)
        _require(name.startswith("xl/worksheets/") and types.get(name) == _CONTENT + "worksheet+xml")
        _require(parts[name].tag == _MAIN + "worksheet")
        used.add(name)
        state = sheet.get("state", "visible")
        _require(state in {"visible", "hidden", "veryHidden"})
        if state != "visible":
            hidden += 1
            continue
        visible += 1
        for cell in _cells(parts[name], visible, strings, formulas):
            if cell is None:
                skipped += 1
                continue
            location, kind, value = cell
            raw_size += len(value) + len(location)
            _require(raw_size <= _MAX_FILE)
            values.append((location, kind, _clean(value)))
    _require(used == {name for kind, name in refs.values() if kind == _REL + "/worksheet"})
    if not values:
        raise IntakeError("No visible, non-formula cells to review.")

    _check_secrets("\n".join(value for _, _, value in values), table=True)
    counts = {}
    lines = ["Numbers are stored, unformatted values. Dates may be serial numbers."]
    for location, kind, value in values:
        safe = _redact(value, counts)
        if kind == "text":
            safe = json.dumps(safe, ensure_ascii=False)
        lines.append(f"{location} [{kind}] {safe}")
    excluded = (
        f"Hidden sheets omitted ({hidden})",
        f"Cells in hidden rows or columns omitted ({skipped})",
        f"Formula cells and cached results omitted ({len(formulas)})",
        *formulas,
        "Sheet names and other workbook metadata omitted.",
        "Visually concealed values may still appear. Check the exact extract.",
    )
    return _finish("\n".join(lines), counts, excluded)
