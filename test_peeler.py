"""Peeler self-check, no browser needed: python test_peeler.py"""
import tempfile
import zipfile
from pathlib import Path

import peeler

d = Path(tempfile.mkdtemp())


def make(name, data):
    (d / name).write_bytes(data if isinstance(data, bytes) else data.encode())
    return d / name


def must_fail(path, why):
    try:
        peeler.peel(path)
    except peeler.CantPeel as e:
        assert why in str(e), e
    else:
        raise AssertionError(f"{path} should not peel")


assert peeler.peel(make("a.txt", "hello\r\nworld")) == "hello\nworld"
assert peeler.peel(make("u16.txt", "hi".encode("utf-16"))) == "hi"
assert "x = 1" in peeler.peel(make("s.py", "x = 1\n"))
assert peeler.peel(make("p.html", "<html><head><style>b{}</style></head><body><p>One</p><p>Two &amp; more</p></body></html>")) == "One\n\nTwo & more"
assert peeler.peel(make("r.rtf", r"{\rtf1\ansi{\fonttbl\f0 Arial;}\f0 Hello\par World}")).split() == ["Hello", "World"]

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
with zipfile.ZipFile(d / "w.docx", "w") as z:
    z.writestr("word/document.xml", f'<w:document {W}><w:body><w:p><w:r><w:t>First</w:t></w:r></w:p>'
                                    f'<w:p><w:r><w:t>Second</w:t><w:tab/><w:t>col</w:t></w:r></w:p></w:body></w:document>')
assert peeler.peel(d / "w.docx") == "First\nSecond\tcol"

S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
with zipfile.ZipFile(d / "s.xlsx", "w") as z:
    z.writestr("xl/workbook.xml", f'<workbook {S} {R}><sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>')
    z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                             '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
    z.writestr("xl/sharedStrings.xml", f'<sst {S}><si><t>Name</t></si><si><t>Ana</t></si></sst>')
    z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {S}><sheetData><row><c t="s"><v>0</v></c><c><v>7</v></c></row>'
                                           f'<row><c t="s"><v>1</v></c><c><v>9</v></c></row></sheetData></worksheet>')
assert peeler.peel(d / "s.xlsx") == "[Sheet: Data]\nName\t7\nAna\t9"

with zipfile.ZipFile(d / "bundle.zip", "w") as z:
    z.writestr("notes.md", "# Notes")
    z.writestr("pic.png", b"\x89PNG\x00\x00")
out = peeler.peel(d / "bundle.zip")
assert "--- notes.md ---\n# Notes" in out and "skipped: pic.png" in out, out

must_fail(make("photo.jpg", b"\xff\xd8\xff"), "image")
must_fail(make("old.doc", b"\xd0\xcf\x11\xe0"), "old binary Office")
must_fail(make("mystery.dat", b"\x00\x01\x02binary"), "binary")
must_fail(make("empty.txt", "   \n "), "no text")

# paging: every message fits, says "Page k of N", and the prompt rides on the last one
text = "\n".join(f"line {i} " + "x" * 50 for i in range(400))  # ~24k characters
pages = peeler.paginate("Summarize it.", [("big.txt", text)], 5000)
assert len(pages) > 4 and all(len(p) <= 5000 for p in pages), [len(p) for p in pages]
assert all(p.startswith(f"Page {k} of {len(pages)}") for k, p in enumerate(pages, 1))
assert pages[-1].endswith("Summarize it.") and "Reply only with \"OK\"" in pages[0]
assert "".join(pages).count("line 399 ") == 1  # nothing lost or doubled
one = peeler.paginate("Q?", [("a.txt", "short")], 5000)
assert one == ["Page 1 of 1\n\n===== a.txt =====\nshort\n\nQ?"], one
print("ok")
