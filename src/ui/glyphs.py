"""图标（SVG 文字，颜色用 currentColor 占位）和消息栏的几个宽度：Qt 版和网页版画的是同一份。不碰 Qt。"""

GUTTER = 38          # 每轮左侧线槽的宽度
COLUMN_MAX = 820     # 消息栏最大宽度（含线槽）；窗口再宽，两侧留白
COLUMN_SIDE = 24     # 消息栏两侧至少留这么宽（窄窗口时就是这么宽）


def _svg(body: str) -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="currentColor" stroke-width="1.4" stroke-linecap="round" '
            f'stroke-linejoin="round">{body}</svg>')


# 内联 SVG（currentColor 占位）
SVG_CLIPBOARD = _svg('<rect x="3" y="2.5" width="10" height="11.5" rx="1.5"/><path d="M5.5 6h5M5.5 8.5h5M5.5 11h3"/>')
SVG_STAR = _svg('<path d="M8 1.8l1.7 3.9 4.2.4-3.2 2.8 1 4.1L8 10.8l-3.7 2.2 1-4.1-3.2-2.8 4.2-.4z"/>')
SVG_COPY = _svg('<rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M3 10.5V3.5A1 1 0 014 2.5h6.5"/>')
SVG_REFRESH = _svg('<path d="M13.5 3v3.2h-3.2"/><path d="M13.3 6.2A5.5 5.5 0 102.6 9.5"/>')
SVG_UNDO = _svg('<path d="M2.5 3v3.2h3.2"/><path d="M2.7 6.2A5.5 5.5 0 1113.4 9.5"/>')
SVG_FORK = _svg('<circle cx="4" cy="3.3" r="1.7"/><circle cx="4" cy="12.7" r="1.7"/><circle cx="12" cy="5.3" r="1.7"/><path d="M4 5v6M12 7v.5a2 2 0 01-2 2H4"/>')
SVG_TERMINAL = _svg('<rect x="1.8" y="2.5" width="12.4" height="11" rx="1.5"/><path d="M4.5 6l2 2-2 2M8.5 10h3"/>')
SVG_FILE = _svg('<path d="M9 1.8H4.5A1.5 1.5 0 003 3.3v9.4a1.5 1.5 0 001.5 1.5h7a1.5 1.5 0 001.5-1.5V5.8z"/><path d="M9 1.8v4h4"/>')
SVG_PEN = _svg('<path d="M10.5 2.5l3 3L6 13H3v-3z"/>')
SVG_BOOKMARK = _svg('<path d="M4 2.5h8v11l-4-2.6-4 2.6z"/>')
SVG_SEARCH = _svg('<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5l3.5 3.5"/>')
SVG_TOOL = _svg('<path d="M10 2.2a3.3 3.3 0 00-3.9 4.3L2.3 10.3a1.4 1.4 0 002 2l3.8-3.8A3.3 3.3 0 0012.4 4.6l-2 2-1.7-.4-.4-1.7z"/>')
SVG_CHEVRON_RIGHT = _svg('<path d="M6 4l4 4-4 4"/>')
SVG_CHEVRON_DOWN = _svg('<path d="M4 6l4 4 4-4"/>')
SVG_CHEVRON_UP = _svg('<path d="M4 10l4-4 4 4"/>')
SVG_QUESTION = _svg('<circle cx="8" cy="8" r="6"/><path d="M6.2 6.2a1.9 1.9 0 013.7.6c0 1.3-1.9 1.9-1.9 1.9M8 11.2h.01"/>')
SVG_ANCHOR = _svg('<circle cx="8" cy="3.6" r="1.7"/><path d="M8 5.3V14M5 8H2.6a5.4 5.4 0 0010.8 0H11"/>')
SVG_GLOBE = _svg('<circle cx="8" cy="8" r="6"/><path d="M2 8h12M8 2c1.8 1.7 2.6 3.7 2.6 6S9.8 12.3 8 14c-1.8-1.7-2.6-3.7-2.6-6S6.2 3.7 8 2z"/>')
# 工具名（显示名）里出现这些词，就用对应图标
_TOOL_ICONS = (
    (("执行命令", "测试", "代码检查", "后台"), SVG_TERMINAL),
    (("写入", "编辑", "追加", "补丁"), SVG_PEN),
    (("搜索", "查找", "跳转", "检索", "探索"), SVG_SEARCH),
    (("读取", "目录", "文件", "地图", "改动", "历史", "状态", "查看"), SVG_FILE),
    (("计划", "步骤", "方案"), SVG_CLIPBOARD),
    (("问你",), SVG_QUESTION),
)


def _tool_icon(name: str) -> str:
    if "浏览器" in name or name in ("抓取网页", "网络搜索"):
        return SVG_GLOBE
    for words, svg in _TOOL_ICONS:
        if any(w in name for w in words):
            return svg
    return SVG_TOOL


# 图标（Lucide 风格描边，24 视框；和设计稿同一组路径）
DIALOG = {
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 7.5h.01"/>',
    "question": ('<circle cx="12" cy="12" r="9"/><path d="M9.6 9.3a2.5 2.5 0 0 1 4.8.9c0 1.7-2.4'
                 ' 2.3-2.4 3.6"/><path d="M12 17h.01"/>'),
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "warning": ('<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0'
                ' 0-3.4 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/>'),
    "error": '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5"/><path d="M12 16.5h.01"/>',
    "trash": '<path d="M4 7h16"/><path d="M9 7V4.5h6V7"/><path d="M6.5 7l1 13h9l1-13"/>',
    "rewind": '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/>',
    "folder": ('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>'),
}
