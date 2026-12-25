"""拼 PDF（src/pdf_edit.py）和 edit_pdf 工具。页对不对靠 PDFium 画出来逐点比，不靠 pypdf 自己说。"""
import io

import pytest

import src.tools as tools
from src import hooks, pdf_edit as P, run_records, streaming
from src.pdf_pages import Pdf
from test_tools_fs import _CardUI, _drive, _no_real_models, bound, workspace  # noqa: F401

pypdf = pytest.importorskip("pypdf")


def make(label, pages=3, size=(300, 400), extra=""):
    """每页一段字、一个颜色和位置都不同的方块；extra：再加几个对象和页上的属性。"""
    objects = ["<< /Type /Catalog /Pages 2 0 R %s >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for i in range(1, pages + 1):
        body = f"BT /F1 30 Tf 40 {size[1] - 60} Td ({label}{i}) Tj ET {i / 10} {hash(label) % 7 / 10} 0.5 rg {20 * i} 20 60 40 re f"
        objects += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size[0]} {size[1]}] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects) + 2} 0 R >>", f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"]
        kids.append(f"{len(objects) - 1} 0 R")
    objects[1] = f"<< /Type /Pages /Count {pages} /Kids [{' '.join(kids)}] >>"
    objects[0] %= extra
    out, at = "%PDF-1.7\n", []
    for n, o in enumerate(objects, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n"
    table = "".join(f"{x:010d} 00000 n \n" for x in at)
    return (out + f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF").encode()


A, B = make("A", 5), make("B", 2, (400, 300))


def looks(data, wide=150):
    """每页画出来的样子。"""
    with Pdf(data) as pdf:
        return [pdf.draw(i + 1, wide, round(wide * h / w)).convert("RGB") for i, (w, h) in enumerate(pdf.sizes())]


def same(one, two):
    from PIL import ImageChops, ImageStat
    return one.size == two.size and max(ImageStat.Stat(ImageChops.difference(one, two)).mean) < 1


def part(data, pages=None, rotate=0, name="a.pdf"):
    return P.Part(name, data, pages or P.page_list("", P.count(name, data)), rotate)


def test_joining_keeps_every_page_as_it_was():
    out = looks(P.build([part(A), part(B, name="b.pdf")]))
    assert len(out) == 7 and all(same(x, y) for x, y in zip(out, looks(A) + looks(B))) and not same(out[0], out[1])


def test_picking_reordering_and_repeating():
    a = looks(A)
    out = looks(P.build([part(A, [4, 2, 2, 5]), part(B, [1], name="b.pdf"), part(A, [1])]))
    assert all(same(x, y) for x, y in zip(out, [a[3], a[1], a[1], a[4], looks(B)[0], a[0]])) and len(out) == 6


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_turning_is_clockwise_and_only_what_was_asked(angle):
    from PIL import Image
    a = looks(A, 300)
    out = looks(P.build([part(A, [1, 2], angle), part(A, [2, 3])]), 300)
    with Pdf(P.build([part(A, [1], angle)])) as pdf:
        assert pdf.sizes()[0] == ((400, 300) if angle != 180 else (300, 400))
    turned = a[0].rotate(-angle, expand=True).resize(out[0].size, Image.LANCZOS)
    from PIL import ImageChops, ImageStat
    assert max(ImageStat.Stat(ImageChops.difference(turned, out[0])).mean) < 4 and same(out[2], a[1]) and same(out[3], a[2]), "没说要转的不转，同一页也是"


def test_text_stays_selectable_and_unused_pages_are_really_gone():
    out = P.build([part(A, [2])])
    assert pypdf.PdfReader(io.BytesIO(out)).pages[0].extract_text() == "A2" and b"(A1)" not in out and b"(A3)" not in out and len(out) < len(A)


def test_bookmarks_follow_their_pages():
    writer = pypdf.PdfWriter(clone_from=io.BytesIO(A))
    for i in (0, 2, 4):
        writer.add_outline_item(f"第{i + 1}页", i)
    buf = io.BytesIO()
    writer.write(buf)

    def outline(data):
        reader = pypdf.PdfReader(io.BytesIO(data))

        def flat(items):
            for x in items:
                yield from flat(x) if isinstance(x, list) else [(x.title, reader.get_destination_page_number(x))]
        return list(flat(reader.outline))
    assert outline(P.build([part(buf.getvalue(), [3, 5])])) == [("第3页", 0), ("第5页", 1)]
    joined = outline(P.build([part(B, name="附件.pdf"), part(buf.getvalue(), name="正文.pdf")]))
    assert ("附件", 0) in joined and ("正文", 2) in joined and ("第3页", 4) in joined, "几份拼在一起，每份开头一个书签"


def test_what_two_files_share_is_stored_once():
    from PIL import Image
    buf = io.BytesIO()
    Image.effect_noise((400, 400), 90).save(buf, "PNG")
    one = P.from_image("a.png", buf.getvalue())
    assert len(P.build([part(one), part(bytes(bytearray(one)), name="b.pdf")])) < 1.3 * len(one)


def test_forms_with_the_same_field_name_do_not_mix():
    def form(value):
        reader = pypdf.PdfWriter(clone_from=io.BytesIO(make("F", 1)))
        from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, TextStringObject
        box = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"), NameObject("/FT"): NameObject("/Tx"), NameObject("/T"): TextStringObject("name"), NameObject("/V"): TextStringObject(value),
                                NameObject("/Rect"): ArrayObject(NumberObject(n) for n in (10, 10, 100, 30))})
        ref = reader._add_object(box)
        reader.pages[0][NameObject("/Annots")] = ArrayObject([ref])
        reader.root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): ArrayObject([ref])})
        buf = io.BytesIO()
        reader.write(buf)
        return buf.getvalue()
    fields = pypdf.PdfReader(io.BytesIO(P.build([part(form("甲")), part(form("乙"), name="b.pdf")]))).get_fields()
    values = sorted(str(f.get("/V")) for f in fields.values() if f.get("/V") is not None)
    assert values == ["乙", "甲"]


@pytest.mark.parametrize("text, pages", [("", [1, 2, 3, 4, 5]), ("1-3,5", [1, 2, 3, 5]), ("4-", [4, 5]), ("-2", [1, 2]), ("5-3", [5, 4, 3]), ("2，2、1", [2, 2, 1]), (3, [3]), (" 1 - 2 ", [1, 2])])
def test_page_lists(text, pages):
    assert P.page_list(text, 5) == pages


@pytest.mark.parametrize("text", ["0", "6", "1-9", "a", "1-2-3", "-", "1.5"])
def test_bad_page_lists(text):
    with pytest.raises(P.PdfEditError):
        P.page_list(text, 5)


def test_pages_said_short():
    assert P.short([1, 2, 3, 8]) == "1–3、8" and P.short([5, 4, 3]) == "5–3" and P.short([1, 2]) == "1、2" and P.short([2, 2]) == "2、2" and P.short([1, 3, 5]) == "1、3、5"


def test_splitting():
    def pages(groups):
        return [[(p.name, p.pages, p.rotate) for p in g] for g in groups]
    assert pages(P.split([part(A, [1], 90), part(A, [2])], 5)) == [[("a.pdf", [1], 90), ("a.pdf", [2], 0)]]
    parts = [part(A, [1, 2, 3]), part(B, [1, 2], 90, "b.pdf")]
    assert pages(P.split(parts, 2)) == [[("a.pdf", [1, 2], 0)], [("a.pdf", [3], 0), ("b.pdf", [1], 90)], [("b.pdf", [2], 90)]]
    assert pages(P.split(parts, "part")) == [[("a.pdf", [1, 2, 3], 0)], [("b.pdf", [1, 2], 90)]] and len(P.split(parts, "1")) == 5
    for bad in (0, "x", -1, 1.0j):
        with pytest.raises(P.PdfEditError):
            P.split(parts, bad)


def locked(user="", owner="o", allow=0):
    writer = pypdf.PdfWriter(clone_from=io.BytesIO(A))
    writer.encrypt(user, owner, permissions_flag=allow, algorithm="RC4-128")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_locked_files_are_left_alone():
    from pypdf.constants import UserAccessPermissions as Allowed
    with pytest.raises(P.PdfEditError, match="加了密码"):
        P.count("a.pdf", locked("secret"))
    with pytest.raises(P.PdfEditError, match="不许改动"):
        P.build([P.Part("a.pdf", locked(allow=Allowed.PRINT), [1])])
    assert len(looks(P.build([P.Part("a.pdf", locked(allow=Allowed.ASSEMBLE_DOC | Allowed.PRINT), [1])]))) == 1
    with pytest.raises(P.PdfEditError, match="坏了"):
        P.count("a.pdf", b"not a pdf")


def picture(size, turn=0, mode="RGB", kind="JPEG"):
    from PIL import Image
    im = Image.new(mode, size, {"RGB": (200, 30, 30), "RGBA": (200, 30, 30, 0), "L": 90}[mode])
    im.paste({"RGB": (0, 0, 255), "RGBA": (0, 0, 255, 255), "L": 0}[mode], (0, 0, size[0] // 2, size[1] // 4))         # 左上角一块蓝的
    exif = Image.Exif()
    exif[274] = {0: 1, 90: 6}[turn]
    buf = io.BytesIO()
    im.save(buf, kind, **({"exif": exif} if kind == "JPEG" else {}))
    return buf.getvalue()


def test_photos_become_a4_pages_the_right_way_up():
    data = P.from_image("a.jpg", picture((800, 600)))
    with Pdf(data) as pdf:
        assert [round(x) for x in pdf.sizes()[0]] == [842, 595]
    (page,) = looks(data, 842)
    assert page.getpixel((5, 5)) == (255, 255, 255), "照片四周留边"
    assert page.getpixel((100, 60))[2] > 200 > page.getpixel((700, 500))[2]
    with Pdf(P.from_image("a.jpg", picture((800, 600), 90))) as pdf:
        assert pdf.sizes()[0][0] < pdf.sizes()[0][1], "竖着拍的：方向记在照片信息里"
    (scan,) = looks(P.from_image("scan.png", picture((1240, 1754), kind="PNG")), 300)
    assert scan.getpixel((2, 2))[0] < 60 and scan.getpixel((297, 420))[0] > 150, "A4 扫描件铺满"
    (clear,) = looks(P.from_image("a.png", picture((400, 400), mode="RGBA", kind="PNG")), 300)
    assert clear.getpixel((280, 300)) == (255, 255, 255), "透明的地方是白的，不是黑的"
    with pytest.raises(P.PdfEditError, match="读不了"):
        P.from_image("a.jpg", b"nope")


def test_result_is_checked_before_it_is_written(monkeypatch):
    monkeypatch.setattr(P, "_size", lambda page: (300, 401.9))
    P.build([part(A, [1])])
    monkeypatch.setattr(P, "_size", lambda page: (300, 500))
    with pytest.raises(P.PdfEditError, match="不对"):
        P.build([part(A, [1])])
    with pytest.raises(P.PdfEditError, match="不对"):
        P._check(A, [(300, 400)] * 4)
    with pytest.raises(P.PdfEditError, match="不对"):
        P._check(A, [(300, 300)] * 5)


# ── 工具 ──

@pytest.fixture
def folder(workspace):  # noqa: F811
    (workspace / "a.pdf").write_bytes(A)
    (workspace / "b.pdf").write_bytes(B)
    (workspace / "照片.jpg").write_bytes(picture((800, 600)))
    return workspace


def test_the_tool_joins_and_the_card_says_what_comes_from_where(folder):
    out, ui = _drive("edit_pdf", {"output": "合.pdf", "parts": [{"file": "a.pdf", "pages": "1-3", "rotate": 90}, {"file": "照片.jpg"}, {"file": "b.pdf"}]})
    diff = ui.cards[0][1]
    assert "已生成 PDF" in out and "（6 页）" in out and len(looks((folder / "合.pdf").read_bytes())) == 6
    for text in (out, diff):
        assert "第 1–3 页：a.pdf 的第 1–3 页，顺时针转 90°" in text and "第 4 页：照片.jpg 的第 1 页" in text and "第 5–6 页：b.pdf 的第 1、2 页" in text


def test_the_same_file_can_be_written_back(folder):
    out, ui = _drive("edit_pdf", {"output": "a.pdf", "parts": [{"file": "a.pdf", "pages": "2-"}]})
    assert "4 页" in out and all(same(x, y) for x, y in zip(looks((folder / "a.pdf").read_bytes()), looks(A)[1:])) and "-A1" in ui.cards[0][1]


def test_one_file_twice_is_still_one_file(folder):
    _drive("edit_pdf", {"output": "o.pdf", "parts": [{"file": "a.pdf", "pages": "3"}, {"file": "a.pdf", "pages": "1"}]})
    assert pypdf.PdfReader(folder / "o.pdf").outline == [], "只有一份，不用拿文件名当书签"


def test_numbers_line_up_and_files_count_as_changed(folder, monkeypatch):
    from src import tools_pdf
    seen = []
    monkeypatch.setattr(tools_pdf, "_mark_current_dirty", seen.append)
    _drive("edit_pdf", {"output": "拆/{n}.pdf", "parts": [{"file": "a.pdf"}] * 2, "split": 1})
    names = sorted(p.name for p in (folder / "拆").iterdir())
    assert names[0] == "01.pdf" and names[-1] == "10.pdf" and len(seen) == 10


def test_the_tool_splits(folder):
    out, ui = _drive("edit_pdf", {"output": "拆/第{n}份.pdf", "parts": [{"file": "a.pdf"}], "split": 2})
    assert ui.cards[0][0] == "(3 个 PDF)" and "3 个 PDF" in out and [len(looks(p.read_bytes())) for p in sorted((folder / "拆").iterdir())] == [2, 2, 1] and "第3份.pdf：第 1 页：a.pdf 的第 5 页" in ui.cards[0][1]


def test_refusing_writes_nothing(folder):
    _drive("edit_pdf", {"output": "拆/{n}.pdf", "parts": [{"file": "a.pdf"}], "split": "1"}, _CardUI(approve=False))
    assert not (folder / "拆").exists()


@pytest.mark.parametrize("change, words", [
    ({"output": "a.docx"}, ".pdf"), ({"parts": []}, "parts"), ({"parts": [{"pages": "1"}]}, "parts"), ({"parts": [{"file": "无.pdf"}]}, "不存在"), ({"parts": [{"file": "a.pdf", "pages": "9"}]}, "没有第 9 页"),
    ({"parts": [{"file": "a.pdf", "rotate": 45}]}, "rotate"), ({"parts": [{"file": "a.pdf", "rotate": "右"}]}, "rotate"), ({"split": 2}, "{n}"), ({"output": "{n}.pdf"}, "怎么拆"), ({"parts": [{"file": "x.txt"}]}, "拼不进来")])
def test_what_is_wrong_is_said(folder, change, words):
    (folder / "x.txt").write_text("x", encoding="utf-8")
    out, ui = _drive("edit_pdf", {"output": "o.pdf", "parts": [{"file": "a.pdf"}], **change})
    assert out.startswith("没有生成") and words in out and not ui.cards


def test_office_files_go_through_the_converter(folder, monkeypatch):
    from src import doc_convert
    (folder / "合同.docx").write_bytes(b"PK")
    made = folder / "made.pdf"
    made.write_bytes(B)
    monkeypatch.setattr(doc_convert, "convert", lambda path, should_stop=None: doc_convert.Converted(pdf=str(made), engine="Word", removed=1))
    out, _ui = _drive("edit_pdf", {"output": "合同.pdf", "parts": [{"file": "合同.docx"}]})
    assert "由 Word 排版" in out and "1 处指向外面的引用" in out and len(looks((folder / "合同.pdf").read_bytes())) == 2

    def broken(path, should_stop=None):
        raise doc_convert.ConvertError("没装 Office")
    monkeypatch.setattr(doc_convert, "convert", broken)
    assert "转不成 PDF：没装 Office" in _drive("edit_pdf", {"output": "o.pdf", "parts": [{"file": "合同.docx"}]})[0]


def test_a_signature_is_mentioned(folder):
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject
    writer = pypdf.PdfWriter(clone_from=io.BytesIO(A))
    ref = writer._add_object(DictionaryObject({NameObject("/FT"): NameObject("/Sig"), NameObject("/T"): TextStringObject("s"), NameObject("/V"): DictionaryObject({NameObject("/Type"): NameObject("/Sig")})}))
    writer.root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): ArrayObject([ref])})
    writer.write(folder / "a.pdf")
    assert not P.signed("b.pdf", B)
    out, ui = _drive("edit_pdf", {"output": "o.pdf", "parts": [{"file": "a.pdf"}]})
    assert "签名就失效了" in out and "签名就失效了" in ui.cards[0][1]


def test_it_is_known_as_a_writing_tool():
    assert "edit_pdf" in hooks.EDIT_TOOLS and "edit_pdf" in run_records._FILE_ONLY_TOOLS and "edit_pdf" not in streaming.PLAN_MODE_READONLY_TOOLS and "edit_pdf" in tools.TOOL_DISPLAY_NAMES
    assert "a.pdf、b.pdf → o.pdf" in str(streaming.describe_tool_call("edit_pdf", {"output": "o.pdf", "parts": [{"file": "x/a.pdf"}, {"file": "b.pdf"}, {"file": "x/a.pdf"}]}))


@pytest.mark.parametrize("kind", ["I;16", "I", "F"])
def test_scans_with_more_than_eight_bits(kind):
    """16 位灰度的扫描件：以前 255 以上全当白的，整页空白，还报成功。"""
    import numpy
    from PIL import Image
    ramp = numpy.tile(numpy.linspace(0, 65535, 300), (400, 1))
    picture = Image.fromarray(ramp.astype({"I;16": "uint16", "I": "int32", "F": "float32"}[kind]))
    assert picture.mode == kind
    got = numpy.asarray(P._eight_bits(picture))
    assert got.dtype == numpy.uint8 and got[0, 0] == 0 and got[0, -1] == 255 and 120 < got[0, 150] < 136
    buf = io.BytesIO()
    if kind == "I;16":
        picture.save(buf, "PNG")
        import pypdfium2
        page = pypdfium2.PdfDocument(P.from_image("扫描.png", buf.getvalue()))[0].render().to_numpy()
        assert page[page.shape[0] // 2].min() < 40, "真的画出来了"


# ── 真模型用出来的（2026-12-26，本机 qwen3.5）──

def test_pages_left_out_are_said(workspace):  # noqa: F811
    """模型想合并两个文件，每个都只写了第 1 页：以前只说「共 2 页」，它就跟用户说合并好了。"""
    (workspace / "a.pdf").write_bytes(A)
    (workspace / "b.pdf").write_bytes(B)
    out = tools.edit_pdf.invoke({"output": "c.pdf", "parts": [{"file": "a.pdf", "pages": "1"}, {"file": "b.pdf"}, {"file": "a.pdf", "pages": "3-4"}]})
    assert "a.pdf 一共 5 页，第 2、5 页没有用上" in out and "b.pdf 一共" not in out


@pytest.mark.parametrize("top, darkest_white", [(4095, 230), (1023, 230), (60000, 200)])
def test_scans_of_fewer_bits_are_not_black(top, darkest_white):
    import numpy
    from PIL import Image
    dots = numpy.full((40, 40), top, dtype="uint16")
    dots[:5] = 0
    got = numpy.asarray(P._eight_bits(Image.fromarray(dots)))
    assert got[20, 20] >= darkest_white and got[0, 0] == 0


@pytest.mark.parametrize("kind", ["PNG", "TIFF"])
def test_black_and_white_scans(kind):
    from PIL import Image
    picture = Image.new("1", (200, 300), 1)
    picture.paste(0, (20, 20, 100, 100))
    buf = io.BytesIO()
    picture.save(buf, kind)
    assert len(looks(P.from_image("扫描", buf.getvalue()))) == 1
