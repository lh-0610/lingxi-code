"""老格式（.doc / .xls / .ppt）：认得出真假、选谁来转、转不了怎么说；真的转换器和 LibreOffice 没装就跳过。

有没有往外发请求用本机回环地址上的服务器验证，不联网。
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import pytest

from src import doc_convert as C
from src import doc_upgrade as U
from src import doc_writers as W
from src import office_host, tools
from test_doc_convert import make_pdf  # noqa: F401
from test_doc_sanitize import add_external, repack
from test_office_real import server  # noqa: F401  夹具按名字导入才会生效

OLE = U._OLE_MAGIC + b"\0" * 600
needs_libreoffice = pytest.mark.skipif(not C.soffice_path(), reason="没装 LibreOffice")


def _converter(ext):
    home = os.path.dirname(office_host.program_path(U._CONVERTERS[ext][0]))
    return os.path.join(home, U._CONVERTERS[ext][1]) if home else ""


needs_converters = pytest.mark.skipif(not all(os.path.isfile(_converter(e)) for e in U._CONVERTERS), reason="没有 Office 的转换器")


@pytest.fixture(autouse=True)
def _isolated(project_dir, isolated_memory, monkeypatch):
    from src import paths
    cache = paths.doc_cache_dir()
    monkeypatch.setattr(paths, "doc_cache_dir", lambda: cache)


def docx_bytes(text="正文"):
    return W.build_docx(f"# 标题\n\n{text}", lambda p: None)[0]


# ── 认真假 ──

def test_new_format_with_an_old_name_is_used_as_it_is(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "_convert", lambda *a: pytest.fail("不用转"))
    path = tmp_path / "a.doc"
    path.write_bytes(docx_bytes("其实是新格式"))
    data, ext, note = U.upgrade(str(path))
    assert data == path.read_bytes() and ext == ".docx" and "已经是 .docx" in note
    assert "其实是新格式" in tools.read_file.func(str(path))


def test_web_page_named_xls_is_read_as_text(tmp_path):
    """网站导出的 .xls 多半是网页：不交给 Excel（它会去取里面的图片、样式），当文本读。"""
    path = tmp_path / "导出.xls"
    path.write_text("<html><table><tr><td>订单</td><td>12</td></tr></table></html>", encoding="utf-8")
    assert "<td>订单</td>" in tools.read_file.func(str(path))
    assert "内容却不是 Office 文件" in tools.read_image.func(str(path))


def test_rtf_and_empty_files_say_what_they_are(tmp_path):
    (tmp_path / "a.doc").write_bytes(b"{\\rtf1 x}")
    (tmp_path / "b.doc").write_bytes(b"")
    assert "其实是 RTF" in tools.read_file.func(str(tmp_path / "a.doc"))
    assert "空文件" in tools.read_file.func(str(tmp_path / "b.doc"))


@pytest.mark.parametrize("data, far", [
    (rb"\\server\share\a.png", True), ("\\\\文件服务器\\x".encode("utf-16-le"), False),
    ("\\\\srv-01\\docs\\a.doc".encode("utf-16-le"), True), (b"file://host/a.png", True), ("file://host/a".encode("utf-16-le"), True),
    (rb"C:\Users\me\a.png", False), (b"file:///C:/a.png", False), (b"http://example.com/a.png", False), (rb"\\\\", False)])
def test_paths_to_other_computers_are_spotted(data, far):
    assert bool(U._OTHER_COMPUTER.search(b"\0\x01" + data + b"\0")) == far


# ── 选谁来转 ──

@pytest.fixture()
def programs(monkeypatch, tmp_path):
    """选这台电脑上有什么；calls 记下用了谁。"""
    calls, home = [], tmp_path / "office"
    home.mkdir()
    made = tmp_path / "made.docx"
    made.write_bytes(docx_bytes("转出来的"))

    def use(office=True, converters=True, lo=True, ok=True):
        for _app, exe, _args in U._CONVERTERS.values():
            (home / exe).unlink(missing_ok=True)
            if converters:
                (home / exe).write_bytes(b"")
        monkeypatch.setattr(office_host, "program_path", lambda name: str(home / "X.EXE") if office else "")
        monkeypatch.setattr(C, "soffice_path", lambda: "soffice" if lo else "")

        def convert(cmd, out, deadline, stop):
            calls.append(os.path.basename(cmd[0]))
            if ok:
                shutil.copy(made, out)
            return ok

        def libre(src, workdir, target, ext, deadline, stop):
            calls.append("LibreOffice")
            shutil.copy(made, os.path.join(workdir, "lo" + ext))
            return os.path.join(workdir, "lo" + ext)

        def run(app, work, timeout, stop=None):
            calls.append(app)
            if not ok:
                raise office_host.OfficeError("打不开")
            shutil.copy(made, next(c.cell_contents for c in work.__closure__ if str(c.cell_contents).endswith(".pptx")))
        monkeypatch.setattr(U, "_run_converter", convert)
        monkeypatch.setattr(C, "libreoffice_convert", libre)
        monkeypatch.setattr(office_host, "run", run)
        return calls
    return use


def old(tmp_path, ext, extra=b""):
    path = tmp_path / ("a" + ext)
    path.write_bytes(OLE + extra)
    return str(path)


@pytest.mark.parametrize("ext, who", [(".doc", "Wordconv.exe"), (".xls", "excelcnv.exe"), (".ppt", "PowerPoint")])
def test_office_first_and_converted_once(tmp_path, programs, ext, who):
    calls = programs()
    path = old(tmp_path, ext)
    data, new_ext, note = U.upgrade(path)
    assert calls == [who] and new_ext == ext + "x" and f"老格式（{ext}）" in note and data[:2] == b"PK"
    assert U.upgrade(path)[0] == data and calls == [who], "第二次从缓存里取"


@pytest.mark.parametrize("ext", [".doc", ".xls", ".ppt"])
def test_libreoffice_when_there_is_no_office(tmp_path, programs, ext):
    calls = programs(office=False)
    U.upgrade(old(tmp_path, ext))
    assert calls == ["LibreOffice"]


def test_nothing_to_convert_with(tmp_path, programs):
    programs(office=False, lo=False)
    out = tools.read_file.func(old(tmp_path, ".doc"))
    assert "没有能转 .doc 的程序" in out and "另存为 .docx" in out


def test_converter_refusal_is_final_and_explained(tmp_path, programs):
    calls = programs(ok=False)
    with pytest.raises(C.ConvertError, match="密码，或者文件已损坏"):
        U.upgrade(old(tmp_path, ".doc"))
    assert calls == ["Wordconv.exe"], "有密码 / 坏的文件，换一家也一样"


@pytest.mark.parametrize("ext, office", [(".ppt", True), (".ppt", False), (".doc", False), (".xls", False)])
def test_paths_to_other_computers_are_not_opened_outside_the_isolated_converters(tmp_path, programs, ext, office):
    calls = programs(office=office)
    with pytest.raises(C.ConvertError, match="指向别的电脑"):
        U.upgrade(old(tmp_path, ext, rb"\\server\share\a.png"))
    assert calls == []


def test_isolated_converters_take_files_with_such_paths(tmp_path, programs):
    calls = programs()
    U.upgrade(old(tmp_path, ".doc", rb"\\server\share\old name.doc"))
    assert calls == ["Wordconv.exe"], "老 Word 会把保存过的位置记在文件里，不能因此不读"


def test_encrypted_ppt_is_not_opened(tmp_path, programs):
    calls = programs()
    with pytest.raises(C.ConvertError, match="密码"):
        U.upgrade(old(tmp_path, ".ppt", U._PPT_ENCRYPTED))
    assert calls == []


# ── 转换器写完不退 ──

def _fake_tool(tmp_path, body):
    script = tmp_path / "tool.py"
    script.write_text("import shutil, sys, time\n" + body, encoding="utf-8")
    (tmp_path / "good.docx").write_bytes(docx_bytes())
    return [sys.executable, str(script), str(tmp_path / "good.docx"), str(tmp_path / "out.docx")]


def test_lingering_converter_is_ended_once_the_file_is_complete(tmp_path, monkeypatch):
    started, real = [], subprocess.Popen
    monkeypatch.setattr(U.subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    cmd, began = _fake_tool(tmp_path, "shutil.copy(sys.argv[1], sys.argv[2]); time.sleep(60)"), time.monotonic()
    assert U._run_converter(cmd, str(tmp_path / "out.docx"), time.monotonic() + 30, None)
    assert time.monotonic() - began < 15
    assert len(started) == 1 and started[0].poll() is not None, "写完不退的要结束掉，不能留着"


def test_half_written_file_is_not_taken(tmp_path):
    cmd = _fake_tool(tmp_path, "d = open(sys.argv[1], 'rb').read(); f = open(sys.argv[2], 'wb'); f.write(d[:900]); f.flush();"
                               " time.sleep(1.5); f.write(d[900:]); f.close()")
    assert U._run_converter(cmd, str(tmp_path / "out.docx"), time.monotonic() + 30, None)
    assert (tmp_path / "out.docx").read_bytes() == (tmp_path / "good.docx").read_bytes()


def test_converter_failure_timeout_and_stop(tmp_path):
    cmd = _fake_tool(tmp_path, "sys.exit(0)")
    assert not U._run_converter(cmd, str(tmp_path / "out.docx"), time.monotonic() + 30, None), "返回 0 却没有文件：没成"
    cmd = _fake_tool(tmp_path, "time.sleep(60)")
    with pytest.raises(office_host.TimedOut):
        U._run_converter(cmd, str(tmp_path / "out.docx"), time.monotonic() + 0.5, None)
    with pytest.raises(office_host.Stopped):
        U._run_converter(cmd, str(tmp_path / "out.docx"), time.monotonic() + 30, lambda: True)


# ── 真的转换器、真的 LibreOffice ──

def _linked_doc(tmp_path, server):  # noqa: F811
    """带链接图片的 .doc。用 LibreOffice 造（Word 存这种会弹安全声明）；造的时候不走灵犀那份配置，图才链得上。"""
    import io

    import docx
    d = docx.Document()
    d.add_paragraph("正文第一段")
    d.add_picture(io.BytesIO(server.png))
    buf = io.BytesIO()
    d.save(buf)

    def link(files):
        add_external(files, "word/document.xml", "rId98", "image", server.base + "/linked.png")
        files["word/document.xml"] = re.sub(rb'r:embed="[^"]+"', b'r:link="rId98"', files["word/document.xml"], count=1)
    src = tmp_path / "linked.docx"
    src.write_bytes(repack(buf.getvalue(), link))
    subprocess.run([C.soffice_path(), "--headless", "--norestore", (tmp_path / "造").as_uri().join(["-env:UserInstallation=", ""]),
                    "--convert-to", "doc", "--outdir", str(tmp_path), str(src)], timeout=90, env={**os.environ, **C.LO_NO_PRINTER}, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    path = tmp_path / "linked.doc"
    assert (server.base + "/linked.png").encode() in path.read_bytes(), "没造出链接图片，后面的就白测了"
    return path


@needs_libreoffice
@needs_converters
def test_isolated_converter_reads_and_fetches_nothing(tmp_path, server):  # noqa: F811
    path = _linked_doc(tmp_path, server)
    mark = len(server.hits)
    out = tools.read_file.func(str(path))
    time.sleep(1)
    assert "正文第一段" in out and "老格式（.doc）" in out
    assert server.hits[mark:] == []


@needs_libreoffice
def test_libreoffice_fallback_fetches_nothing(tmp_path, server, monkeypatch):  # noqa: F811
    path = _linked_doc(tmp_path, server)
    monkeypatch.setattr(office_host, "program_path", lambda name: "")
    mark = len(server.hits)
    out = tools.read_file.func(str(path))
    time.sleep(1)
    assert "正文第一段" in out and server.hits[mark:] == []
    # 对照：没有那几条代理设置，它真的会去取
    monkeypatch.setattr(C, "_LO_SETTINGS", re.sub(r'<item oor:path="/org.openoffice.Inet.*?</item>\n', "", C._LO_SETTINGS))
    shutil.rmtree(C._lo_profile())
    work = tmp_path / "对照"
    work.mkdir()
    C.libreoffice_convert(str(path), str(work), "docx", ".docx", time.monotonic() + 90, None)
    time.sleep(1)
    assert any(p == "/linked.png" for _, p in server.hits[mark:])


def test_two_readers_at_once_convert_once(tmp_path, programs, monkeypatch):
    calls = programs()
    real = U._run_converter
    monkeypatch.setattr(U, "_run_converter", lambda *a: (time.sleep(0.4), real(*a))[1])
    path, got = old(tmp_path, ".doc"), []
    threads = [threading.Thread(target=lambda: got.append(U.upgrade(path)[0])) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert calls == ["Wordconv.exe"] and len(got) == 3 and len(set(got)) == 1
