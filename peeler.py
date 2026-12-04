"""Peeler: turns files into plain text, and long text into numbered pages.

peel(path) -> str               the file's text, or raises CantPeel saying why not
paginate(prompt, docs, size)    -> messages, each starting "Page k of N", the prompt on the last
"""
import html
import json
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

# Formats with no text inside to get out (or that need software Fountainhead doesn't carry).
CANT = {
    **dict.fromkeys(".png .jpg .jpeg .gif .webp .bmp .tif .tiff .heic .heif .ico .raw .cr2 .nef .avif".split(),
                    "it's an image (pictures have no text to extract; that would need OCR)"),
    **dict.fromkeys(".mp3 .wav .flac .aac .ogg .m4a .wma .opus".split(), "it's audio"),
    **dict.fromkeys(".mp4 .mov .avi .mkv .webm .wmv .flv .m4v".split(), "it's video"),
    **dict.fromkeys(".doc .xls .ppt .msg .pub .vsd".split(),
                    "it's an old binary Office format; save it as .docx/.xlsx/.pptx first"),
    **dict.fromkeys(".pages .numbers .key".split(), "it's an Apple iWork file; export it to PDF or Office first"),
    **dict.fromkeys(".rar .7z .gz .tgz .bz2 .xz .tar .cab .iso .dmg .img".split(),
                    "it's an archive or disk image (only .zip can be opened)"),
    **dict.fromkeys(".exe .dll .msi .bin .so .dylib .class .jar .apk .pyc .o .obj .wasm".split(),
                    "it's a program, not a document"),
    **dict.fromkeys(".sqlite .db .mdb .accdb .sav .dta".split(), "it's a database or data store"),
    **dict.fromkeys(".psd .ai .fig .sketch .xd .indd .dwg .dxf .blend .fbx .stl .3ds .skp".split(),
                    "it's a design or 3D file"),
    **dict.fromkeys(".ttf .otf .woff .woff2".split(), "it's a font"),
}


OCR_IMAGES = set(".png .jpg .jpeg .gif .webp .bmp .tif .tiff".split())


class CantPeel(Exception):
    pass


def peel(path):
    p = Path(path)
    ext = p.suffix.lower()
    if ext in OCR_IMAGES:  # a screenshot or a scan: Windows' own OCR, when it has text
        try:
            import desktop
            text = desktop.ocr_file(p)
        except Exception:
            text = ""
        if text:
            return f"[Text read from the picture {p.name} by OCR: the layout is lost, and some words may be wrong]\n{text}"
        raise CantPeel(f"Can't peel {p.name}: it's an image, and OCR found no text in it.")
    if ext in CANT:
        raise CantPeel(f"Can't peel {p.name}: {CANT[ext]}.")
    data = p.read_bytes()
    try:
        if ext == ".pdf":
            text = _pdf(p)
        elif ext in (".docx", ".docm", ".dotx", ".dotm"):
            text = _docx(p)
        elif ext in (".pptx", ".pptm", ".potx"):
            text = _pptx(p)
        elif ext in (".xlsx", ".xlsm", ".xltx"):
            text = _xlsx(p)
        elif ext in (".odt", ".ods", ".odp", ".odg"):
            text = _odf(p)
        elif ext == ".epub":
            text = _epub(p)
        elif ext == ".zip":
            text = _zip(p)
        elif ext in (".html", ".htm", ".xhtml", ".mhtml"):
            text = _html(_decode(data, p.name))
        elif ext == ".rtf":
            text = _rtf(_decode(data, p.name))
        elif ext == ".ipynb":
            text = _ipynb(_decode(data, p.name))
        else:  # .txt, .md, .csv, .json, code, logs, .svg, .eml... anything that is text underneath
            text = _decode(data, p.name)
    except CantPeel:
        raise
    except zipfile.BadZipFile:
        raise CantPeel(f"Can't peel {p.name}: it's damaged, or password-protected.")
    except Exception as e:
        raise CantPeel(f"Can't peel {p.name}: {e}")
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not text:
        raise CantPeel(f"Can't peel {p.name}: there's no text in it.")
    return text


def _decode(data, name):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\x00" in data[:8192]:  # real text never has NUL bytes
        raise CantPeel(f"Can't peel {name}: it's a binary file, not text.")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def _pdf(p):
    from pypdf import PdfReader

    r = PdfReader(str(p))
    if r.is_encrypted and not r.decrypt(""):
        raise CantPeel(f"Can't peel {p.name}: it's password-protected.")
    pages = [(pg.extract_text() or "").strip() for pg in r.pages]
    if not any(pages):
        raise CantPeel(f"Can't peel {p.name}: it's scanned pictures with no text layer (would need OCR).")
    return "\n\n".join(f"[PDF page {i}]\n{t}" for i, t in enumerate(pages, 1) if t)


def _xml(z, name):
    return ET.fromstring(z.read(name))


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _paras(root, para, run_text=("t",)):
    """Text of each paragraph-like element, in document order."""
    out = []
    for el in root.iter():
        if _local(el.tag) != para:
            continue
        bits = []
        for x in el.iter():
            t = _local(x.tag)
            if t in run_text and x.text:
                bits.append(x.text)
            elif t == "tab":
                bits.append("\t")
            elif t in ("br", "cr"):
                bits.append("\n")
        out.append("".join(bits))
    return out


def _docx(p):
    with zipfile.ZipFile(p) as z:
        names = ["word/document.xml"] + sorted(n for n in z.namelist() if re.match(r"word/(footnotes|endnotes)\.xml$", n))
        return "\n".join(line for n in names if n in z.namelist() for line in _paras(_xml(z, n), "p"))


def _pptx(p):
    with zipfile.ZipFile(p) as z:
        slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                        key=lambda n: int(re.search(r"(\d+)\.xml$", n)[1]))
        return "\n\n".join(f"[Slide {i}]\n" + "\n".join(t for t in _paras(_xml(z, n), "p") if t.strip())
                           for i, n in enumerate(slides, 1))


def _xlsx(p):
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = ["".join(t.text or "" for t in si.iter() if _local(t.tag) == "t")
                      for si in _xml(z, "xl/sharedStrings.xml") if _local(si.tag) == "si"]
        rels = {r.get("Id"): r.get("Target") for r in _xml(z, "xl/_rels/workbook.xml.rels")}
        out = []
        for sh in _xml(z, "xl/workbook.xml").iter():
            if _local(sh.tag) != "sheet":
                continue
            rid = next(v for k, v in sh.attrib.items() if k.endswith("}id"))
            target = rels[rid].lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            rows = []
            for row in _xml(z, target).iter():
                if _local(row.tag) != "row":
                    continue
                cells = []
                for c in row:
                    v = next((x for x in c if _local(x.tag) == "v"), None)
                    if c.get("t") == "s" and v is not None:
                        cells.append(shared[int(v.text)])
                    elif c.get("t") == "inlineStr":
                        cells.append("".join(t.text or "" for t in c.iter() if _local(t.tag) == "t"))
                    else:
                        cells.append(v.text if v is not None and v.text else "")
                if any(cells):
                    rows.append("\t".join(cells))
            out.append(f"[Sheet: {sh.get('name')}]\n" + "\n".join(rows))
        return "\n\n".join(out)


def _odf(p):
    with zipfile.ZipFile(p) as z:
        root = _xml(z, "content.xml")
        return "\n".join("".join(el.itertext()) for el in root.iter() if _local(el.tag) in ("p", "h"))


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre", "table"}

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(self.skip - 1, 0)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def _html(s):
    t = _Text()
    t.feed(s)
    return re.sub(r"[ \t]+", " ", html.unescape("".join(t.out)))


def _rtf(s):
    s = re.sub(r"\{\\\*[^{}]*\}", "", s)                              # ignorable groups
    s = re.sub(r"\{\\(?:fonttbl|colortbl|stylesheet|info|pict)(?:[^{}]|\{[^{}]*\})*\}", "", s)  # tables, not text
    s = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m[1]).decode("cp1252"), s)
    s = re.sub(r"\\(par|line)\b ?", "\n", s)
    s = re.sub(r"\\tab\b ?", "\t", s)
    s = re.sub(r"\\[a-zA-Z]+-?\d* ?|[{}]", "", s)                     # control words, braces
    return s


def _ipynb(s):
    nb = json.loads(s)
    return "\n\n".join(f"[{c.get('cell_type', 'cell')} cell]\n" + "".join(c.get("source", []))
                       for c in nb.get("cells", []))


def _epub(p):
    with zipfile.ZipFile(p) as z:
        docs = sorted(n for n in z.namelist() if n.lower().endswith((".xhtml", ".html", ".htm")))
        return "\n\n".join(_html(z.read(n).decode("utf-8", "replace")) for n in docs)


def _zip(p):
    """Each file inside that can be peeled; the rest are listed as skipped."""
    import tempfile

    out, skipped = [], []
    with zipfile.ZipFile(p) as z, tempfile.TemporaryDirectory() as tmp:
        for info in z.infolist():
            if info.is_dir():
                continue
            if info.flag_bits & 1:
                raise CantPeel(f"Can't peel {p.name}: it's password-protected.")
            if Path(info.filename).suffix.lower() == ".zip":
                skipped.append(info.filename)  # no zips inside zips
                continue
            dest = Path(tmp) / Path(info.filename).name
            dest.write_bytes(z.read(info))
            try:
                out.append(f"--- {info.filename} ---\n{peel(dest)}")
            except CantPeel:
                skipped.append(info.filename)
    if skipped:
        out.append("[Not text, skipped: " + ", ".join(skipped) + "]")
    return "\n\n".join(out)


def _split(text, n):
    """Pieces of at most n characters, cut at line breaks where possible."""
    out = []
    while len(text) > n:
        cut = text.rfind("\n", n // 2, n)
        cut = cut if cut > 0 else n
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    out.append(text)
    return out


ROOM = 400  # characters kept free on each page for its "Page k of N" header and instructions


def paginate(prompt, docs, size, chat=True):
    """docs: [(file name, text)]. Every message fits in `size` characters and starts with
    "Page k of N"; the last one carries the prompt. For a chat, the earlier pages ask for a
    short "OK"; for a tool reading pages itself (chat=False) they just say what comes next."""
    names = ", ".join(n for n, _ in docs)
    body = "\n\n".join(f"===== {n} =====\n{t}" for n, t in docs)
    chunks = _split(body, max(size - ROOM, 200))
    if len(chunks[-1]) + len(prompt) + ROOM > size:  # the prompt gets a page of its own
        chunks.append("")
    total = len(chunks)
    pages = []
    for k, chunk in enumerate(chunks, 1):
        head = f"Page {k} of {total}"
        if total > 1 and k == 1:
            head += f" (the text of {names}, sent in {total} parts)"
        if k < total:
            more = (f"[More follows. Reply only with \"OK\" and wait for page {k + 1}.]" if chat
                    else f"[Continued on page {k + 1} of {total}.]")
            pages.append(f"{head}\n\n{chunk}\n\n{more}")
        else:
            pages.append(f"{head}\n\n{chunk}\n\n{prompt}".replace("\n\n\n\n", "\n\n").rstrip())
    return pages


def main(argv=None):
    """Command line, so any tool (Claude Code's Bash, scripts) can turn a file into readable text."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="peeler", description="Turn files into plain-text pages an AI can read.")
    ap.add_argument("files", nargs="+", help="files to peel (several are joined, in order)")
    ap.add_argument("--page", type=int, default=1, help="which page to print (default 1)")
    ap.add_argument("--size", type=int, default=12000, help="most characters per page (default 12000)")
    ap.add_argument("--all", action="store_true", help="print every page")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        docs = [(Path(f).name, peel(f)) for f in a.files]
    except (CantPeel, OSError) as e:
        print(e, file=sys.stderr)
        return 2
    pages = paginate("", docs, max(1000, a.size), chat=False)
    if a.all:
        print("\n\n".join(pages))
    elif 1 <= a.page <= len(pages):
        print(pages[a.page - 1])
    else:
        print(f"There are {len(pages)} pages; --page must be 1 to {len(pages)}.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
