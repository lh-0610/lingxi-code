# -*- mode: python ; coding: utf-8 -*-

import os
import shutil as _shutil

from PyInstaller.utils.hooks import collect_submodules, collect_data_files

# 随包发 ruff（完整 lint）：构建时定位系统 ruff，打进包根目录（运行时落在 _MEIPASS，
# tools_check._bundled_ruff() 会优先找它）。找不到就跳过——产物退化到内置 py_compile 语法检查，
# 不影响打包。要指定特定 ruff 用环境变量 RUFF_PATH。
_ruff_path = os.environ.get("RUFF_PATH") or _shutil.which("ruff")
if not _ruff_path:
    # pip 装的 ruff 在解释器的 Scripts 目录，那里不一定在 PATH 上（Python 安装管理器装的就不在），
    # 只认 PATH 会悄悄打出一个没有 ruff 的包
    try:
        from ruff.__main__ import find_ruff_bin as _find_ruff_bin
        _ruff_path = _find_ruff_bin()
    except Exception:
        _ruff_path = None
if _ruff_path and os.path.isfile(_ruff_path):
    _ruff_datas = [(_ruff_path, '.')]
    print(f"[lingxi.spec] 随包打入 ruff: {_ruff_path}")
else:
    _ruff_datas = []
    print("[lingxi.spec] 未找到 ruff，跳过；产物将退化到 py_compile 语法检查。"
          "（pip install ruff 或设 RUFF_PATH 可启用完整 lint）")

# MCP 客户端（可选功能）：mcp SDK 的子模块大多是函数内懒导入
# （如 from mcp.client.sse import sse_client），PyInstaller 静态分析抓不到，
# 这里全量收集子模块；jsonschema_specifications 还带 JSON 数据文件要一起打进去。
# 没装 mcp 时 collect_* 返回空，不影响打包。
try:
    _mcp_hiddenimports = collect_submodules('mcp')
    _mcp_datas = collect_data_files('jsonschema_specifications')
except Exception:
    _mcp_hiddenimports = []
    _mcp_datas = []

# RAG 向量库 Chroma：内部大量按名字动态装配（execution provider / 各类 registry），
# 静态分析基本抓不到，全量收子模块 + 带 JSON/配置数据文件。onnxruntime 与 tokenizers 是
# chromadb 的依赖，同样懒导入。chromadb 是 RAG 的必需依赖（不是可选），但没装时仍不阻断
# 打包——产物只是没有知识库功能，与其它可选块保持一致的失败姿势。
try:
    _chroma_hiddenimports = (collect_submodules('chromadb')
                             + collect_submodules('chromadb_rust_bindings'))
    _chroma_datas = (collect_data_files('chromadb')
                     + collect_data_files('onnxruntime')
                     + collect_data_files('tokenizers'))
except Exception:
    _chroma_hiddenimports = []
    _chroma_datas = []

# 知识库 PDF 摄取（可选）：没装 pypdf 时产物只支持 .md
try:
    _pdf_hiddenimports = collect_submodules('pypdf')
except Exception:
    _pdf_hiddenimports = []

# jedi 代码导航（可选）：PyInstaller 静态分析可能漏掉 jedi 的子模块
try:
    _jedi_hiddenimports = collect_submodules('jedi')
    _jedi_datas = collect_data_files('jedi')
except Exception:
    _jedi_hiddenimports = []
    _jedi_datas = []

# tree-sitter 多语言代码分析（可选）：PyInstaller 静态分析抓不到懒导入的语言模块；
# tree-sitter-javascript / tree-sitter-typescript 等带 .so / .dll 二进制 + 数据文件。
# 没装时 collect_* 返回空，不影响打包。
# tree-sitter-language-pack 0.x 带 170 种语言（解压 178MB），按名字懒加载（import_module），
# 只带常用的这些（约 +27MB）；没带的语言在代码地图里退回通用正则（src/codeintel.py）。
# Python / JS / TS 用上面的官方单语言包，不从这里带。C# / YAML 是它依赖的独立包，静态分析能抓到。
_TS_PACK_LANGUAGES = ['java', 'kotlin', 'scala', 'groovy', 'go', 'rust', 'c', 'cpp', 'php', 'ruby',
                      'swift', 'dart', 'lua', 'bash', 'powershell']
try:
    _ts_hiddenimports = collect_submodules('tree_sitter')
    _ts_datas = (collect_data_files('tree_sitter_python')
                 + collect_data_files('tree_sitter_javascript')
                 + collect_data_files('tree_sitter_typescript'))
    import importlib.util as _ilu
    if _ilu.find_spec('tree_sitter_language_pack') is not None:
        _ts_hiddenimports += ['tree_sitter_language_pack', 'tree_sitter_language_pack.bindings'] + [
            f'tree_sitter_language_pack.bindings.{lang}' for lang in _TS_PACK_LANGUAGES]
except Exception:
    _ts_hiddenimports = []
    _ts_datas = []


# installer/build_shell.py 打外壳用的后台时设：入口换成 src/shell_main，不带 QtWebEngine（外壳有自己的浏览器内核）
_SHELL = os.environ.get('LINGXI_PACK') == 'shell'

a = Analysis(
    ['installer/shell_backend.py' if _SHELL else 'main.py'],
    pathex=[os.path.abspath('.')] if _SHELL else [],
    binaries=[],
    datas=[
        ('icon.ico', '.'),                  # 应用图标
        ('icons', 'icons'),                 # SVG 按钮图标（顶栏/设置/搜索等，走 BASE_DIR/_MEIPASS 读）
        ('roles', 'roles'),                 # 默认角色卡目录
        ('config.example.json', '.'),       # 配置模板，首次启动时复制成 config.json
        # src 下的非 py 资源：代码里按文件路径读，静态分析带不上（漏了 tree.js 安装版的侧栏浏览器起不来）
        ('src/browser/tree.js', 'src/browser'),
        ('src/ui/web/messages.css', 'src/ui/web'),   # 网页版消息区（scripts/web_build.py 的产物）
        ('src/ui/web/messages.js', 'src/ui/web'),
        ('src/ui/web/page.html', 'src/ui/web'),
    ] + _ruff_datas + _mcp_datas + _jedi_datas + _ts_datas + _chroma_datas,
    hiddenimports=[
        # LangChain 各 provider 包，PyInstaller 静态分析有时识别不到
        'langchain_anthropic',
        'langchain_openai',
        'langchain_ollama',
        'langchain_google_genai',
        'langchain_core',
        'markdown',
        # MCP 及其依赖（懒导入 + 第三方传输库，静态分析容易漏）
        'mcp',
        'mcp.client.sse',
        'mcp.client.stdio',
        'mcp.client.streamable_http',
        'mcp.client.session',
        'sse_starlette',
        'httpx_sse',
        'python_multipart',
        'jsonschema',
        'jsonschema_specifications',
        'referencing',
        'rpds',
        # Chroma 向量库（RAG）及其懒导入依赖
        'chromadb',
        'onnxruntime',
        'tokenizers',
        'pypdf',
        # 本机 Office 转文档（pywin32，函数里才导入）
        'pythoncom',
        'pywintypes',
    ] + (_mcp_hiddenimports + _jedi_hiddenimports + _ts_hiddenimports
         + _chroma_hiddenimports + _pdf_hiddenimports),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'PySide6.QtWebEngineQuick', 'PySide6.QtWebChannel',
              'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtPdf', 'PySide6.QtPdfWidgets',
              'imageio_ffmpeg'] if _SHELL else [],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# onedir 模式（产物是 dist/灵犀Code/ 文件夹，里面有 灵犀Code.exe + _internal/）。
# 相比 onefile：启动**秒开**（不必每次把 175MB 解压到临时目录），代价是分发的是文件夹
# 而非单个 exe。打 zip 发布即可。EXE 只装引导器 + 脚本，二进制/数据交给 COLLECT。
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,        # onedir：二进制不塞进 exe，由 COLLECT 收进 _internal/
    name='灵犀Code',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['icon.ico'],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='灵犀Code',
)
