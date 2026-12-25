"""改已有的 Excel 时，openpyxl 保不住的东西怎么办。

openpyxl 打开再保存，只认得一部分：图片、下拉框还在，切片器、瀑布图、文本框就没了，也不报错。两道：

1. **图表原样放回去**（`remember_charts` / `put_charts_back`）。openpyxl 认得图表，但重写一遍会丢整张图的字体、删掉的标题、
   从单元格取的数据标签，直角变圆角。所以存完以后换回原来那份，只改里面引用的地址（`each_ref`）。
2. **改之前先比**（`losses`）：什么都不改、读写一遍，少了什么。部件和标记**凡是少了的都算**，除非在「少了没关系」的名单上——
   名单反过来列（只列会丢的）的话，没想到的东西丢了不会说，瀑布图以前就是这样悄悄没的。

2026-12-26 用真 Excel 存的文件核对过：再普通的表，Excel 也会写进三个空标记（默认的切片器样式名之类）。以前这算「会丢东西」，
于是**凡是用 Excel 存过的表都改不了**。
"""
from __future__ import annotations

import io
import re
import zipfile
from html import escape, unescape

_MAX_PART = 64 * 1024 * 1024

# 少了没关系的部件：Excel 打开时自己重建，或者只管图表在界面上能选哪些样式
_FINE_PARTS = re.compile(r"\[Content_Types\]\.xml|(?:.*/)?_rels/.*|docProps/.*|xl/calcChain\.xml|xl/sharedStrings\.xml|xl/metadata\.xml"
                         r"|xl/charts/(?:style|colors)\d*\.xml|xl/worksheets/.*\.xml|xl/theme/.*|xl/printerSettings/.*|customXml/.*|docMetadata/.*|xl/persons/.*")
_PART_NAMES = [
    (r"xl/vbaProject", "宏（VBA）"), (r"xl/pivot", "数据透视表"), (r"xl/slicer", "切片器"), (r"xl/timeline", "日程表"), (r"xl/externalLinks/", "外部链接"),
    (r"xl/activeX/", "ActiveX 控件"), (r"xl/ctrlProps/", "窗体控件"), (r"xl/charts/chartEx", "新式图表（瀑布图、树状图、直方图等）"), (r"xl/charts/", "图表"),
    (r"xl/threadedComments/", "讨论批注"), (r"xl/comments|xl/drawings/.*\.vml", "批注"), (r"xl/media/", "图片"), (r"xl/diagrams/", "SmartArt"), (r"xl/embeddings/", "嵌入的文件"),
    (r"xl/(?:queryTables/|connections)", "数据连接"), (r"xl/model/", "数据模型"), (r"xl/richData/", "单元格里的图片或数据类型"), (r"xl/tables/", "表格（套用表格格式）"),
    (r"xl/drawings/", "图片、形状和图表"), (r"xl/ink/", "手写墨迹"), (r"xl/chartsheets/", "图表工作表"),
]
# 按内容数的：部件还在，里面的东西少了
_FEATURES = [
    ("图片", rb"<xdr:pic[ >]"),
    ("形状 / 文本框", rb"<xdr:sp[ >]"),
    ("组合图形", rb"<xdr:grpSp[ >]"),
    ("图表", rb"<c:chart "),
    ("批注", rb"<comment "),
    ("数据验证（下拉框等）", rb"<dataValidation "),
    ("条件格式", rb"<conditionalFormatting"),
    ("超链接", rb"<hyperlink "),
    ("表格（套用表格格式）", rb"<tableParts"),
    ("迷你图", rb"sparklineGroup "),
    ("合并单元格", rb"<mergeCell "),
    ("定义的名称", rb"<definedName "),
    ("数据透视表", rb"<pivotTableDefinition"),
    ("窗体控件", rb"<control "),
    ("筛选", rb"<filterColumn "),
    ("工作表保护", rb"<sheetProtection "),
    ("工作簿保护", rb"<(?:workbookProtection|fileSharing) "),
    ("方案", rb"<scenario "),
    ("自定义视图", rb"<customSheetView "),
]
# 扩展标记（extLst 里的 ext）：编号 → 里面是这样的才算没关系。都是真 Excel 存出来核对过的
_FINE_EXTS = {
    "{B58B0392-4F1F-4190-BB64-5DF3571DCE5F}": rb"",                                       # 算公式用到哪些新功能
    "{EB79DEF2-80B8-43E5-95BD-54CBDDF9020C}": rb"\s*<x14:slicerStyles [^>]*/>\s*",         # 默认切片器样式叫什么；里面有自己做的样式就不行
    "{9260A510-F301-46A8-8635-F512D64BE5F5}": rb"\s*<x15:timelineStyles [^>]*/>\s*",
    "{140A7094-0E35-4892-8432-C4D2E57EDEB5}": rb"",                                       # 图表跟不跟着数据点走
    "{79F54976-1DA5-4618-B147-4CDE4B953A38}": rb"",                                       # 图片要不要压缩
    "{FF2B5EF4-FFF2-40B4-BE49-F238E27FC236}": rb"",                                       # 图形的编号
    "{28A0092B-C50C-407E-A947-70E740481C1C}": rb"",                                       # 图片按什么分辨率显示
    "{504A1905-F514-4F6F-8877-14C23A59335A}": rb"\s*<x14:table\s*/>\s*",                   # 表格的替代文字，空的
}
_EXT_NAMES = {
    "{78C0D931-6437-407D-A8EE-F0AAD7539E65}": "新式条件格式（数据条、图标集）", "{CCE6A557-97BC-4B89-ADB6-D9C93CAAB3DF}": "引用别的工作表的下拉框",
    "{05C60535-1F16-4FD2-B633-F4F36F0B64E0}": "迷你图", "{A8765BA9-456A-4DAB-B4F3-ACF838C121DE}": "切片器", "{3A4CF648-6AED-40F4-86FF-DC5316D8AED3}": "切片器",
    "{7E03D99C-DC04-49D9-9315-930204A7B6E9}": "日程表",
}
_EXT = re.compile(rb'<(?:\w+:)?ext\b[^>]*?\buri="(\{[^"]+\})"[^>]*?(?:/>|>(.*?)</(?:\w+:)?ext>)', re.S)
_REF = re.compile(r"(<(?:\w+:)?f>)([^<]*)(</(?:\w+:)?f>)")
_CHART = re.compile(r"xl/charts/chart\d+\.xml")


def _parts(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) if n.endswith((".xml", ".vml")) and z.getinfo(n).file_size <= _MAX_PART else b"" for n in z.namelist() if not n.endswith("/")}


def _family(name: str) -> str:
    """chart1.xml、chart2.xml 是一家的：读写以后编号会重排，只比个数。"""
    return re.sub(r"\d+(?=\.\w+$)", "", name)


def _tally(items) -> dict:
    out = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return out


def _odd_exts(parts: dict) -> dict:
    """少了就真少了东西的扩展标记：{说法: 几个}。"""
    out = []
    for name, text in parts.items():
        if name.startswith("xl/theme/") or b"uri=" not in text:
            continue
        for uri, inside in _EXT.findall(text):
            uri = uri.decode().upper()
            fine = _FINE_EXTS.get(uri)
            if fine is None or fine and not re.fullmatch(fine, inside, re.S):
                out.append(_EXT_NAMES.get(uri, "图表里的新式设置" if name.startswith("xl/charts/") else "新版 Excel 的扩展设置"))
    return _tally(out)


def losses(before: bytes, after: bytes) -> tuple:
    """after 是 before 读写一遍的结果。返回 ([(类别, 原来几个, 之后几个)], [少了但不要紧、说一声的])。前一样不空就不能改。"""
    old, new = _parts(before), _parts(after)
    lost = {}

    def note(label, n, m):
        if m < n:
            had = lost.get(label, (0, 0))
            lost[label] = max(had[0], n), min(had[1], m) if label in lost else m
    was, now = (_tally(_family(n) for n in parts if not _FINE_PARTS.fullmatch(n)) for parts in (old, new))
    for family, n in was.items():
        label = next((words for pattern, words in _PART_NAMES if re.match(pattern, family)), "")
        if label or not family.startswith(("xl/workbook", "xl/styles")):
            note(label or f"认不得的内容（{family}）", n, now.get(family, 0))
    for label, pattern in _FEATURES:
        n = sum(len(re.findall(pattern, text)) for text in old.values())
        if n:
            note(label, n, sum(len(re.findall(pattern, text)) for text in new.values()))
    kept = _odd_exts(new)
    for label, n in _odd_exts(old).items():
        note(label, n, kept.get(label, 0))

    small = []
    if any(n.startswith("xl/printerSettings/") for n in old):
        small.append("打印机自己的设置没有保留（纸张、方向、页边距还在）")
    if any(b"DataMashup" in text for n, text in old.items() if n.startswith("customXml/")):
        note("Power Query 查询", 1, 0)
    elif any(n.startswith("customXml/item") for n in old) and not any(n.startswith("customXml/item") for n in new):
        small.append("文档库（SharePoint 之类）附带的属性没有保留")
    if any(n.startswith("docMetadata/") for n in old):
        small.append("公司加的保密标签没有保留，要重新标")
    strings = old.get("xl/sharedStrings.xml", b"")
    if b"<rPh" in strings and not any(b"<rPh" in text for text in new.values()):
        if any(b"PHONETIC(" in text for n, text in old.items() if n.startswith("xl/worksheets/")):
            note("日文的读音（有公式在用）", 1, 0)
        else:
            small.append("日文单元格附带的读音（ふりがな）没有保留")
    return [(label, n, m) for label, (n, m) in lost.items()], small


# ── 图表 ──────────────────────────────────────────────

def remember_charts(wb, data: bytes) -> None:
    """给每个读进来的图表记下原来那份（chart.source）。对不上号的不记，照 openpyxl 写的来。"""
    from openpyxl.drawing.spreadsheet_drawing import SpreadsheetDrawing
    from openpyxl.packaging.relationship import get_dependents, get_rels_path
    from openpyxl.xml.functions import fromstring

    from .sheet_formulas import _sheet_parts
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())

        def linked(part):
            rels = get_rels_path(part)
            return get_dependents(z, rels) if rels in names else None
        for title, part in _sheet_parts(z).items():
            charts = getattr(wb[title], "_charts", None) if title in wb.sheetnames else None
            deps = linked(part) if charts and part in names else None
            if not deps:
                continue
            found = []
            for rel in deps:
                if rel.Type.endswith("/drawing") and rel.target in names:
                    drawing = SpreadsheetDrawing.from_tree(fromstring(z.read(rel.target)))
                    inside = linked(rel.target)
                    # 和 openpyxl 读图表的先后一样（reader/drawings.find_images）
                    found += [inside.get(r.id).target for r in drawing._chart_rels] if inside else []
            if len(found) == len(charts):
                for chart, name in zip(charts, found):
                    xml = z.read(name).decode("utf-8")
                    if not re.search(r"\br:(?:id|embed|link|pict)=", xml):          # 里面又连着别的部件（图片、形状）：换回去会断
                        chart.source = xml


def each_ref(chart, change) -> None:
    """原来那份里引用的每个地址过一遍 change。"""
    if xml := getattr(chart, "source", None):
        chart.source = _REF.sub(lambda m: m[1] + escape(change(unescape(m[2])), quote=False) + m[3], xml)


def put_charts_back(wb, data: bytes) -> bytes:
    """存好以后，没动过的图表换回原来那份。"""
    keep = {chart.path.lstrip("/"): chart.source for ws in [*wb.worksheets, *wb.chartsheets] for chart in ws._charts if getattr(chart, "source", None)}
    if not keep:
        return data
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info, keep[info.filename].encode("utf-8") if info.filename in keep else src.read(info.filename))
    return out.getvalue()
