"""Text out of Word, Excel and PowerPoint files (zipped XML), with the standard library only, for Ask AI to read."""

import io
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import PurePosixPath

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
MAX_PART = 50_000_000  # bytes of XML read from one part: a zip bomb stops here
KINDS = {".docx": "word", ".docm": "word", ".xlsx": "excel", ".xlsm": "excel", ".pptx": "powerpoint", ".pptm": "powerpoint"}


class OfficeError(Exception):
    pass


def kind(name: str) -> str | None:
    return KINDS.get(PurePosixPath(name).suffix.lower())


def text_of(name: str, data: bytes) -> str | None:
    """The text of a Word, Excel or PowerPoint file, or None when the name is not one of those."""
    k = kind(name)
    if not k:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return {"word": word, "excel": excel, "powerpoint": powerpoint}[k](z).strip()
    except (zipfile.BadZipFile, ET.ParseError, KeyError, ValueError) as e:
        raise OfficeError(f"{name} could not be read ({e})")


def part(z: zipfile.ZipFile, path: str) -> ET.Element:
    info = z.getinfo(path)
    if info.file_size > MAX_PART:
        raise ValueError(f"{path} is too big")
    with z.open(info) as f:
        return ET.fromstring(f.read(MAX_PART + 1))


def word(z: zipfile.ZipFile) -> str:
    out = []

    def para(p: ET.Element) -> str:
        bits = []
        for el in p.iter():
            if el.tag == W + "t":
                bits.append(el.text or "")
            elif el.tag in (W + "tab",):
                bits.append("\t")
            elif el.tag in (W + "br", W + "cr"):
                bits.append("\n")
        return "".join(bits)

    def block(el: ET.Element) -> None:
        for child in el:
            if child.tag == W + "p":
                out.append(para(child))
            elif child.tag == W + "tbl":
                for row in child.iter(W + "tr"):
                    cells = [" ".join(para(p) for p in tc.iter(W + "p")).strip() for tc in row.iter(W + "tc")]
                    out.append(" | ".join(cells))
                out.append("")
            elif child.tag == W + "sdt":
                block(child.find(W + "sdtContent") if child.find(W + "sdtContent") is not None else child)

    body = part(z, "word/document.xml").find(W + "body")
    if body is not None:
        block(body)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out))


def column(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]*", ref).group():
        n = n * 26 + ord(ch) - 64
    return n


def excel(z: zipfile.ZipFile) -> str:
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in part(z, "xl/sharedStrings.xml").iter(S + "si"):
            shared.append("".join(t.text or "" for t in si.iter(S + "t")))
    rels = {r.get("Id"): r.get("Target") for r in part(z, "xl/_rels/workbook.xml.rels").iter(PR + "Relationship")}
    out = []
    for sheet in part(z, "xl/workbook.xml").iter(S + "sheet"):
        target = rels.get(sheet.get(R + "id"), "")
        path = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        if path not in z.namelist():
            continue
        out.append(f"## Sheet: {sheet.get('name')}")
        for row in part(z, path).iter(S + "row"):
            cells: dict[int, str] = {}
            for c in row.iter(S + "c"):
                t, v = c.get("t"), c.find(S + "v")
                if t == "s" and v is not None:
                    value = shared[int(v.text)] if v.text and int(v.text) < len(shared) else ""
                elif t == "inlineStr":
                    value = "".join(x.text or "" for x in c.iter(S + "t"))
                else:
                    value = v.text if v is not None and v.text else ""
                if value != "":
                    cells[column(c.get("r", "")) or len(cells) + 1] = value
            if cells:
                out.append("\t".join(cells.get(i, "") for i in range(1, max(cells) + 1)))
        out.append("")
    return "\n".join(out)


def powerpoint(z: zipfile.ZipFile) -> str:
    slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[1]).group()))
    out = []
    for i, name in enumerate(slides, 1):
        paras = ["".join(t.text or "" for t in p.iter(A + "t")) for p in part(z, name).iter(A + "p")]
        out.append(f"## Slide {i}\n" + "\n".join(p for p in paras if p.strip()))
    return "\n\n".join(out)
