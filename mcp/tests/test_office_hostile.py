"""RT-6.23 step 5: Office files made to do harm: they end as a reason, soon, and touch nothing."""

import io
import struct
import time
import zipfile

import pytest

from choirbus import documents, office, ooxml
from choirbus.docout import Out, Refused
from ooxmls import document, docx, p, pack

DOC = "word/document.xml"
XML = '<?xml version="1.0"?>'
SHOW = '<w:document xmlns:w="w"><w:p><w:r><w:t>{}</w:t></w:r></w:p></w:document>'
BLANKS = document(p("x") + " " * (3 << 20))  # 3 MB of nothing, a few KB in the zip


def _with(body: str | bytes) -> dict:
    return docx("") | {DOC: body}


def _refused(data: bytes) -> str:
    began = time.monotonic()
    with pytest.raises(Refused) as why:
        office.read(data, Out())
    assert time.monotonic() - began < 5
    return str(why.value)


def _say_size(data: bytes, name: str, size: int) -> bytes:
    """The same zip with another unpacked size in both of the entry's headers."""
    out = bytearray(data)
    at = out.find(b"PK\x01\x02")
    while out[at + 46:at + 46 + len(name)] != name.encode():
        at = out.index(b"PK\x01\x02", at + 4)
    out[at + 24:at + 28] = struct.pack("<L", size)
    local = struct.unpack("<L", out[at + 42:at + 46])[0]
    out[local + 22:local + 26] = struct.pack("<L", size)
    return bytes(out)


def test_a_part_that_unpacks_to_too_much(monkeypatch):
    monkeypatch.setattr(ooxml, "PART_MAX", 1 << 20)
    assert _refused(pack(_with(BLANKS))) == "it unpacks to too much"


def test_the_header_s_size_is_not_believed(monkeypatch):
    """A header that says little gives no more than it says; one that says much is not refused for it."""
    monkeypatch.setattr(ooxml, "PART_MAX", 1 << 20)
    with pytest.raises((zipfile.BadZipFile, Refused)):
        office.read(_say_size(pack(_with(BLANKS)), DOC, 1_000), Out())
    assert _refused(_say_size(pack(_with(BLANKS)), DOC, 3 << 30)) == "it unpacks to too much"


def test_all_parts_together(monkeypatch):
    monkeypatch.setattr(ooxml, "TOTAL_MAX", 5 << 20)
    header = '<w:hdr xmlns:w="w">' + " " * (3 << 20) + "</w:hdr>"
    assert _refused(pack(docx(p("x") + " " * (3 << 20), header=header))) == "it unpacks to too much"


async def test_a_200_mb_bomb_in_the_reader_s_process():
    bomb = pack(_with(document(" " * (200 << 20))))
    began = time.monotonic()
    assert await documents.read(bomb) == {"refused": "it unpacks to too much"}
    assert time.monotonic() - began < 10


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_only_what_unpacks_in_bounded_steps_is_unpacked(method):
    assert "compression" in _refused(pack(_with(BLANKS), method))


def test_the_entries_are_counted_before_the_list_is_built(monkeypatch):
    many = pack(docx(p("x")) | {f"x{n}": "" for n in range(ooxml.ENTRIES_MAX)})
    monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("the list was built"))
    assert _refused(many) == "a zip with too many entries"


def _say(data: bytes, entries: int, size: int) -> bytes:
    """The same zip with another number of entries and list size in its end record."""
    at = data.rfind(b"PK\x05\x06")
    return data[:at + 8] + struct.pack("<HHL", entries, entries, size) + data[at + 16:]


def _list_size(data: bytes) -> int:
    return struct.unpack("<L", data[data.rfind(b"PK\x05\x06") + 12:][:4])[0]


def test_the_end_record_s_number_of_entries_is_not_believed():
    many = pack(docx(p("x")) | {f"x{n}": "" for n in range(ooxml.ENTRIES_MAX)})
    assert _refused(_say(many, 3, _list_size(many))) == "a zip with too many entries"


@pytest.mark.parametrize("again", ["word/document.xml", "WORD/Document.xml", "word\\document.xml"])
def test_a_part_that_is_there_twice_is_refused(again):
    """Which of the two a person sees is for their program to choose."""
    data = pack(docx(p("x")) | {"word/documenT.xm_": document(p("other"))})
    assert _refused(data.replace(b"word/documenT.xm_", again.encode())) == "a zip that holds a part twice"


def test_a_look_at_a_part_s_beginning_counts_as_unpacked(monkeypatch):
    package = ooxml.Package(pack(docx("") | {"x.xml": SHOW.format("x" * 20_000)}))
    monkeypatch.setattr(ooxml, "TOTAL_MAX", 2 * ooxml.ROOT_MAX)
    package.root("x.xml"), package.root("x.xml")
    with pytest.raises(Refused, match="unpacks to too much"):
        package.root("x.xml")


@pytest.mark.parametrize("says", [0, 46, ooxml.DIRECTORY_MAX])
def test_of_a_longer_list_no_more_is_read_than_the_end_record_says(monkeypatch, says):
    """So the record's size, checked before, bounds what `ZipFile` reads."""
    taken = []

    class Spy(io.BytesIO):
        def read(self, size=-1):
            got = super().read(size)
            taken.append(len(got))
            return got

    many = pack(docx(p("x")) | {f"{n:0>200}": "" for n in range(12_000)})
    assert _list_size(many) > ooxml.DIRECTORY_MAX
    monkeypatch.setattr(io, "BytesIO", Spy)
    with pytest.raises((Refused, zipfile.BadZipFile)):
        office.read(_say(many, 3, says), Out())
    assert max(taken) <= ooxml.DIRECTORY_MAX


@pytest.mark.parametrize("change", ["size", "zip64"])
def test_the_list_s_size_and_a_second_end_record(monkeypatch, change):
    data = pack(docx(p("x")))
    at = data.rfind(b"PK\x05\x06")
    if change == "size":
        data = data[:at + 12] + struct.pack("<L", ooxml.DIRECTORY_MAX + 1) + data[at + 16:]
    else:
        data = data[:at] + b"PK\x06\x07" + bytes(16) + data[at:]
    monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("the list was built"))
    assert _refused(data) == "a zip with too many entries"


LAUGHS = XML + '<!DOCTYPE l [<!ENTITY a "lol">' + "".join(
    f'<!ENTITY {chr(98 + n)} "{f"&{chr(97 + n)};" * 10}">' for n in range(9)) + "]>" + SHOW.format("&j;")
OUTSIDE = XML + '<!DOCTYPE l [<!ENTITY a SYSTEM "file:///etc/passwd">]>' + SHOW.format("&a;")


@pytest.mark.parametrize("body", [
    LAUGHS, OUTSIDE, XML + '<!DOCTYPE l SYSTEM "http://example.org/x.dtd">' + SHOW.format("x"),
    OUTSIDE.replace('"1.0"', '"1.0" encoding="UTF-16"').encode("utf-16"),
], ids=["a billion laughs", "an outside entity", "an outside DTD", "in UTF-16"])
def test_a_dtd_is_refused_in_any_part(body):
    assert _refused(pack(_with(body))) == "its XML has a DTD"
    assert _refused(pack(docx(p("x")) | {"[Content_Types].xml": body})) == "its XML has a DTD"


def test_deep_nesting():
    assert _refused(pack(_with(document("<w:p>" * 100_000 + "</w:p>" * 100_000)))) == "its XML is nested too deep"


def test_names_that_point_outside_are_only_names(tmp_path, monkeypatch):
    """Nothing is unpacked to disk, and a target outside the archive is a part that is missing."""
    monkeypatch.chdir(tmp_path)
    out = Out()
    office.read(pack(docx(p("x")) | {"../../evil": "x", "/etc/evil": "x"}), out)
    assert out.text == "x" and list(tmp_path.iterdir()) == []
    parts = docx(p("x"))
    parts["_rels/.rels"] = str(parts["_rels/.rels"]).replace(DOC, "../../../etc/passwd")
    assert "no Word, Excel or PowerPoint file" in _refused(pack(parts))


def test_an_external_target_is_not_looked_at():
    parts = docx(p("x"))
    parts["word/_rels/document.xml.rels"] = ('<Relationships><Relationship Id="r1" Type="x/header" TargetMode="External" '
                                             'Target="document.xml"/></Relationships>')
    out = Out()
    office.read(pack(parts), out)
    assert out.text == "x"


@pytest.mark.parametrize("parts", [
    _with("<w:document"), _with(b"\xff\xfe\x00"),
    {k: v for k, v in docx("").items() if k != "[Content_Types].xml"},
], ids=["XML that ends", "no XML", "no content types"])
async def test_a_broken_file_is_a_reason(parts):
    got = await documents.read(pack(parts))
    assert got["refused"] and "text" not in got


async def test_a_truncated_file_is_a_reason():
    data = pack(docx(p("x")))
    assert (await documents.read(data[:len(data) // 2]))["refused"] == "a broken zip"
