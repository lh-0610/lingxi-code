"""外壳里排 PDF（src/shell_print.py、electron/print.ts）：真 Electron 打印，和不起 Electron 的那半。

HTML 怎么拼、@page 怎么读在 test_pdf_web.py。
"""
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import pytest

import run_shell
from src import pdf_web, state
from src.doc_writers import DocError
from src.shell_print import ShellPrinter
from test_shell_view import ui, window  # noqa: F401

SETUP = {"size": "A4", "paper_mm": (210, 297), "landscape": False, "margins_mm": (15.0, 17.0, 15.0, 17.0)}


class Outside:
    """假的外壳：听到什么都记下，按 answer 回话。"""

    def __init__(self, answer=None):
        self.said, self.answer = [], answer
        self.printer = ShellPrinter(self.tell)

    def tell(self, **words):
        self.said.append(words)
        if "print" in words and self.answer is not None:
            threading.Thread(target=self.answer, args=(self.printer, words["print"])).start()

    def run(self, stopped=lambda: False, timeout=5):
        got = []
        t = threading.Thread(target=lambda: got.append(self.printer("<p>一</p>", SETUP, timeout, stopped)))
        t.start()
        t.join(20)
        assert not t.is_alive(), "卡住了"
        assert self.printer._waiting == {}
        for words in self.said:
            if "print" in words:
                assert not os.path.exists(os.path.dirname(words["print"]["html"])), "临时文件夹没删"
        return got[0]


def one_page():
    import pypdf
    w, out = pypdf.PdfWriter(), io.BytesIO()
    w.add_blank_page(100, 100)
    w.write(out)
    return out.getvalue()


def test_the_file_comes_back_and_nothing_is_left_behind():
    def answer(printer, job):
        with open(job["html"], encoding="utf-8") as f:
            assert f.read() == "<p>一</p>"
        with open(job["to"], "wb") as f:
            f.write(one_page())
        printer.done(job["id"], {"error": "", "blocked": ["https://a.example/x.png"]})
    out = Outside(answer)
    got = out.run()
    assert (got["pages"], got["blocked"]) == (1, ["https://a.example/x.png"]) and got["pdf"].startswith(b"%PDF")
    job = out.said[0]["print"]
    assert [round(n, 2) for n in job["paper"]] == [8.27, 11.69] and [round(n * 25.4) for n in job["margins"]] == [15, 17, 15, 17]


@pytest.mark.parametrize("what", ["报错", "说好了却没有文件", "空文件"])
def test_a_print_that_failed_says_so(what):
    def answer(printer, job):
        if what == "空文件":
            open(job["to"], "w").close()
        printer.done(job["id"], {"error": "页面加载失败" if what == "报错" else ""})
    got = Outside(answer).run()
    assert "pdf" not in got and got["error"]


def test_stopping_does_not_wait_for_the_answer():
    out, t0 = Outside(), time.monotonic()
    assert out.run(stopped=lambda: time.monotonic() - t0 > 0.2, timeout=60) is None
    assert time.monotonic() - t0 < 3 and out.said[-1] == {"unprint": out.said[0]["print"]["id"]}
    out.printer.done(out.said[0]["print"]["id"], {"error": ""})          # 晚到的没人认


def test_no_answer_and_the_shell_going_away(monkeypatch):
    monkeypatch.setattr("src.shell_print.GRACE_S", 0.1)
    out = Outside()
    assert out.run(timeout=0.2)["error"] == "外壳没有回应" and "unprint" in out.said[-1]
    out = Outside(lambda printer, _job: printer.shut())
    assert out.run(timeout=60)["error"] == "外壳没了"
    assert out.run(timeout=60)["error"] == "外壳没了", "之后来的当场就说"


def test_the_interface_thread_never_waits():
    assert Outside().printer("<p>", SETUP, 60, lambda: False)["error"]


def test_a_failure_is_an_error_not_an_empty_document(monkeypatch):
    """外壳里的 Qt 一个字体都没有：不能退回它，做出一份空白的。"""
    monkeypatch.setattr(pdf_web, "outside", lambda *_a: {"error": "排版超时", "blocked": []})
    with pytest.raises(DocError, match="排版超时"):
        pdf_web.build_pdf("# 一", lambda s: None)
    monkeypatch.setattr(pdf_web, "outside", lambda *_a: None)
    with pytest.raises(DocError, match="已停止"):
        pdf_web.build_pdf("# 一", lambda s: None)
    seen = []
    monkeypatch.setattr(pdf_web, "outside", lambda _html, setup, _t, stopped: seen.append((setup, stopped())) or {"pdf": b"%PDF", "pages": 3, "blocked": []})
    monkeypatch.setattr(state, "stop_flag", False)
    assert pdf_web.build_pdf("# 一", lambda s: None, "@page { size: letter landscape; margin: 0 }") == (b"%PDF", ["共 3 页"])
    assert seen == [({"size": "Letter", "paper_mm": (215.9, 279.4), "landscape": True, "margins_mm": (0.0,) * 4}, False)]


def test_every_paper_has_a_size():
    assert set(pdf_web._PAGE_SIZES.values()) == set(pdf_web._PAPER_MM)


def test_the_window_passes_the_answer_on(ui):  # noqa: F811
    assert pdf_web.outside is ui.printer
    done, got = threading.Event(), {}
    ui.printer._waiting["a1"] = done, got
    ui.heard(json.dumps({"printed": "b2", "error": "", "blocked": []}))
    assert not done.is_set()
    ui.heard(json.dumps({"printed": "a1", "error": "坏了", "blocked": []}))
    assert done.is_set() and got["error"] == "坏了"
    ui.printer._waiting.clear()


# ── 真 Electron ──

EXE = run_shell.electron()
real = pytest.mark.skipif(sys.platform != "win32" or not EXE, reason="没有 electron.exe")
MAIN = """
const { app } = require('electron');
const { print, stop } = require(process.env.LX_PRINT);
app.setPath('userData', process.env.LX_DATA);
app.enableSandbox();
app.on('window-all-closed', () => {});
app.whenReady().then(async () => {
  const jobs = JSON.parse(process.env.LX_JOBS), out = [];
  for (const j of jobs) { if (j.stopAfter) setTimeout(() => stop(j.id), j.stopAfter); const t = Date.now(); out.push({ ...await print(j), ms: Date.now() - t }); }
  require('node:fs').writeFileSync(process.env.LX_OUT, JSON.stringify(out));
  app.exit(0);
});
"""


def printed(tmp_path, *pages, **more):
    """一次起一个 Electron，把几份都排了。pages：(Markdown, CSS)。返回 [(PDF, 外壳说的)]。"""
    import pypdf
    tmp_path = tmp_path / "print"
    (tmp_path / "app").mkdir(parents=True)
    (tmp_path / "app" / "package.json").write_text('{"main": "main.js"}')
    (tmp_path / "app" / "main.js").write_text(MAIN, encoding="utf-8")
    jobs = []
    for i, (md, css) in enumerate(pages):
        html = tmp_path / f"{i}.html"
        html.write_text(pdf_web.build_html(md, lambda s: str(tmp_path.parent / s), css, str(tmp_path.parent), []), encoding="utf-8")
        setup = pdf_web.page_setup(pdf_web.DEFAULT_CSS + css)
        jobs.append({"id": str(i), "html": str(html), "to": str(tmp_path / f"{i}.pdf"), "paper": [mm / 25.4 for mm in pdf_web._PAPER_MM[setup["size"]]],
                     "landscape": setup["landscape"], "margins": [mm / 25.4 for mm in setup["margins_mm"]], "ms": 20000} | more)
    env = os.environ | {"LX_PRINT": os.path.join(run_shell.ROOT, "electron", "dist", "print.js"), "LX_DATA": str(tmp_path / "data"), "LX_JOBS": json.dumps(jobs), "LX_OUT": str(tmp_path / "out.json")}
    env.pop("ELECTRON_RUN_AS_NODE", None)
    done = subprocess.run([EXE, str(tmp_path / "app")], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr[-1500:]
    said = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    return [(pypdf.PdfReader(j["to"]) if os.path.exists(j["to"]) else None, s) for j, s in zip(jobs, said)]


@real
def test_what_the_shell_prints(tmp_path):
    from PIL import Image
    Image.new("RGB", (1600, 500), "#3a7bd5").save(tmp_path / "pic.png")
    (tmp_path / "secret.html").write_text("<p>JUMPED</p>")
    asked = []

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"
    script = "<script>document.body.insertAdjacentHTML('beforeend', '<p>JS-RAN</p>')</script>"
    jump = f'<meta http-equiv="refresh" content="0;url={(tmp_path / "secret.html").as_uri()}">'
    long = "\n\n".join(f"第 {i} 段：一段足够长的正文，用来把页面排满。" * 3 for i in range(60))
    try:
        (doc, said), (wide, blocked), (small, _s), (big, _b) = printed(
            tmp_path,
            (f"# 报告 Report\n\n中文正文 body\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n{script}\n\n{jump}\n\n---\n\n## 第二页\n\n![图](pic.png)\n", ""),
            (f'# 横向 wide\n\n<iframe src="{site}/frame"></iframe><img src="{site}/pic.png">', f"@page {{ size: A4 landscape; margin: 0 }} body {{ background: url({site}/bg.png) }}"),
            (long, "@page { margin: 5mm }"), (long, "@page { margin: 60mm }"))
    finally:
        server.shutdown()
        server.server_close()
    text = " ".join(p.extract_text() for p in doc.pages)
    assert (said["error"], said["blocked"], len(doc.pages), sum(len(p.images) for p in doc.pages)) == ("", [], 2, 1)
    assert all(word in text for word in ("Report", "body", "中文正文")) and "JS-RAN" not in text and "JUMPED" not in text
    assert [round(float(n)) for n in (doc.pages[0].mediabox.width, doc.pages[0].mediabox.height)] in ([595, 842], [596, 842], [595, 841])
    assert float(wide.pages[0].mediabox.width) > float(wide.pages[0].mediabox.height)
    assert asked == [] and {u.rsplit("/", 1)[1] for u in blocked["blocked"]} >= {"bg.png", "frame"}
    assert len(big.pages) > len(small.pages), "页边距照 @page 的来"


@real
def test_one_that_is_stopped_or_too_slow(tmp_path):
    (_pdf, said), = printed(tmp_path, ("# 一", ""), ms=1)
    assert "超时" in said["error"] and said["ms"] < 3000


@real
def test_the_model_makes_a_pdf_in_the_shell(tmp_path):
    """整条走通：工具 → 确认 → 外壳排版 → 文件落在项目里。"""
    import pypdf
    from test_shell_electron import Shell
    s = Shell(str(tmp_path))
    try:
        s.ready()
        before = {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("lingxi_pdf_")}
        s.say("做 PDF")
        time.sleep(0.7)
        s.js("(document.querySelector('.gate [data-key=\"1\"]') ?? [...document.querySelectorAll('.gate button')].find(b => /接受|允许/.test(b.innerText))).click()")
        s.until("document.querySelector('#col').innerText.includes('做完了')", 30)
        doc = pypdf.PdfReader(os.path.join(s.work, "out.pdf"))
        assert len(doc.pages) == 2 and "中文正文" in doc.pages[0].extract_text()
        assert {n for n in os.listdir(tempfile.gettempdir()) if n.startswith("lingxi_pdf_")} <= before, "临时文件夹删了"
        assert s.js("document.hasFocus() || true") and s.ask("state")["alive"]
    finally:
        s.p.kill()
        s.p.wait(10)
