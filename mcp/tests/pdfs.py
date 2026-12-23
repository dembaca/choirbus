"""Small PDFs made in the tests (RT-6.23 step 5), whole ones and broken ones."""

import zlib

CATALOG = b"<</Type/Catalog/Pages 2 0 R>>"
FONT = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"


def build(objects: list[bytes]) -> bytes:
    """A PDF of these objects, numbered from 1; the first is the catalog."""
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % n + body + b"endobj\n"
    table = b"".join(b"%010d 00000 n \n" % at for at in offsets)
    return out + (b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + table
                  + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, len(out)))


def stream(content: bytes) -> bytes:
    packed = zlib.compress(content, 9)
    return b"<</Length %d/Filter/FlateDecode>>stream\n" % len(packed) + packed + b"\nendstream"


def shows(text: str) -> bytes:
    """A page's content that shows this text; '' shows none, as a scan does."""
    return f"BT /F1 11 Tf 50 780 Td ({text}) Tj ET".encode() if text else b""


def pdf(*contents: bytes) -> bytes:
    """A PDF with one page per content."""
    objects, kids = [CATALOG, b"", FONT], []
    for content in contents:
        objects.append(stream(content))
        objects.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]"
                       b"/Resources<</Font<</F1 3 0 R>>>>/Contents %d 0 R>>" % len(objects))
        kids.append(b"%d 0 R" % len(objects))
    objects[1] = b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(kids), b" ".join(kids))
    return build(objects)


def pages(*texts: str) -> bytes:
    return pdf(*(shows(t) for t in texts))


PAGE = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 9 9]>>"
WHOLE = pages("one")
BROKEN = {
    "nothing after the magic": b"%PDF-",
    "truncated": WHOLE[:len(WHOLE) // 2],
    "no xref": WHOLE[:WHOLE.index(b"xref\n")],
    "binary rubbish": b"%PDF-" + bytes(range(256)) * 400,
    "a page tree that holds itself": build([CATALOG, b"<</Type/Pages/Count 2/Kids[2 0 R 3 0 R]>>", PAGE]),
    "a billion pages declared": build([CATALOG, b"<</Type/Pages/Count 1000000000/Kids[3 0 R]>>", PAGE]),
    "a huge declared object": build([
        CATALOG, b"<</Type/Pages/Count 1/Kids[4 0 R]>>", b"<</Length 99999999999>>stream\nBT ET\nendstream",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 9 9]/Contents 3 0 R>>"]),
    "100,000 nested arrays": build([b"[" * 100_000]),
    "a page that unpacks to 700 MB": pdf(b" " * (700 << 20)),
}
# 60 MB of text on one page, in 60 KB
GREEDY = pdf(b"BT /F1 9 Tf (" + b"A" * 60_000_000 + b") Tj ET")
