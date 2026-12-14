"""输入框里的 @文件名 补全：检测、浮窗定位与配色、选中替换、发送前追加读文件提示。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""
import os

from PySide6.QtCore import QPoint
from PySide6.QtGui import (
    QTextCursor, QColor, QTextCharFormat,
)



class MentionMixin:
    # ── @文件名补全 ──

    def _check_at_mention(self):
        """检测输入框光标前是否有 @文件名 上下文，有则弹出补全浮窗。"""
        if not hasattr(self, '_file_completer'):
            return
        mention = self._get_active_mention()
        if mention is not None:
            _pos, partial = mention
            if not self._file_completer.isVisible():
                self._file_completer.open_root()   # 首次打 @：从项目根开始逐层浏览
            self._file_completer.filter_and_show(partial)
            self._position_completer()
        else:
            self._file_completer.hide()

    def _get_active_mention(self):
        """检测光标前是否有未完成的 @文件名 提及。

        规则：@ 前是行首/空白/非字母数字（排除 email 和装饰器），
        @ 后到光标间是路径字符（不含空白和 @），且后面要么是光标末尾，
        要么是非路径字符（已完成的 @path 后面跟空格则不算）。

        返回 (at_pos, partial_path) 或 None。
        """
        cursor = self.entry.textCursor()
        pos = cursor.position()
        if pos == 0:
            return None
        text_before = self.entry.toPlainText()[:pos]
        # 从光标往前找最近的 @
        idx = text_before.rfind('@')
        if idx < 0:
            return None
        # @ 前必须是行首 / 空白 / 非字母数字（排除 user@domain 和 @decorator）
        if idx > 0 and text_before[idx - 1].isalnum():
            return None
        partial = text_before[idx + 1:]
        # @ 后不能包含空白或 @
        if ' ' in partial or '\t' in partial or '\n' in partial or '@' in partial:
            return None
        return (idx, partial)

    def _list_project_dir(self, rel_dir):
        """列出 项目根/rel_dir 的直接子项 [(name, is_dir)]，跳噪声目录，文件夹优先。
        逐层浏览：@ 浮窗每次只列一层，选文件夹进入下一层。"""
        from ..tools_common import _project_cwd
        project_root = _project_cwd()          # 与工具 cwd 同源（无项目时是无项目工作区）
        target = os.path.join(project_root, rel_dir) if rel_dir else project_root
        ignore = {
            ".git", ".hg", ".svn", "node_modules", "bower_components",
            "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
            ".venv", "venv", "env", ".env",
            "build", "dist", "target", "out",
            ".next", ".nuxt", ".idea", ".vscode",
        }
        try:
            names = os.listdir(target)
        except Exception:
            return []
        out = []
        for n in names:
            if n in ignore:
                continue
            is_dir = os.path.isdir(os.path.join(target, n))
            out.append((n, is_dir))
        out.sort(key=lambda t: (not t[1], t[0].lower()))  # 文件夹优先，再按名
        return out

    _COMPLETER_WIDTH = 320

    def _position_completer(self):
        """补全浮窗跟着 @ 走（设计稿状态 3b）：横向左边对齐 @，靠近右边时往左收、右边和
        输入框对齐；纵向始终贴在输入框外框的上沿——@ 在第二行时也不盖住第一行。
        浮窗是主窗口子控件，用相对主窗口的本地坐标 move + raise_。"""
        frame = getattr(self, "input_container", self.entry)
        width = min(self._COMPLETER_WIDTH, frame.width())
        self._file_completer.setFixedWidth(width)
        top_left = frame.mapTo(self, QPoint(0, 0))
        x = top_left.x()
        mention = self._get_active_mention()
        if mention is not None:
            cur = QTextCursor(self.entry.document())
            cur.setPosition(mention[0])
            rect = self.entry.cursorRect(cur)               # @ 在输入框视口里的位置
            x = self.entry.viewport().mapTo(self, rect.topLeft()).x() - 12
        x = max(top_left.x(), min(x, top_left.x() + frame.width() - width))
        y = top_left.y() - self._file_completer.height() - 6
        self._file_completer.move(x, max(0, y))
        self._file_completer.raise_()

    def _apply_completer_theme(self):
        """按当前主题给文件补全器涂色：外框 + hover 走 QSS，文字/选中色交给 delegate
        （delegate 自绘文字，所以颜色不能只靠 QSS 的 item color）。"""
        frame_bg = self._t("mv_card_bg")
        frame_border = self._t("mv_chip_border")
        hover_bg = self._t("mv_header_bg")
        text_color = self._t("mv_text")
        sel_bg = self._t("mv_indigo_soft")
        icon_color = self._t("mv_text_sec")
        self._file_completer.setStyleSheet(
            f"FileCompleter {{ background: {frame_bg}; border: 1px solid {frame_border}; "
            f"border-radius: 10px; padding: 4px; }}"
            f"QLabel#completerHint {{ color: {self._t('mv_text_sec')}; font-size: 12px; background: transparent; "
            f"border-top: 1px solid {self._t('mv_card_border')}; padding: 6px 10px 2px 10px; }}")
        self._file_completer.list_widget.setStyleSheet(
            "QListWidget { background: transparent; border: none; outline: none; }"
            "QListWidget::item { border-radius: 6px; }"
            f"QListWidget::item:hover {{ background: {hover_bg}; }}")
        dlg = self._file_completer.list_widget.itemDelegate()
        if dlg is not None and hasattr(dlg, "text_color"):
            dlg.text_color = text_color
            dlg.sel_bg = sel_bg
            dlg.highlight_color = self._t("mv_indigo")
            dlg.folder_icon = self._svg_icon("folder_lucide.svg", icon_color).pixmap(16, 16)
            dlg.file_icon = self._svg_icon("file_text_lucide.svg", icon_color).pixmap(16, 16)

    def _on_file_completer_selected(self, relative_path: str):
        """补全浮窗选中文件 → 替换输入框中的 @partial 为 @相对路径。"""
        mention = self._get_active_mention()
        if mention is None:
            return
        at_pos, _partial = mention
        cursor = self.entry.textCursor()
        # 选中从 @ 位置到当前光标之间的文本
        cursor.setPosition(at_pos)
        cursor.setPosition(self.entry.textCursor().position(), QTextCursor.KeepAnchor)
        # 替换为 "@相对路径 "，并给引用上强调色 + 加粗（视觉标识这是文件引用）；
        # 随后的空格用默认格式插入，避免用户接着打字时文字继续带色
        ref_fmt = QTextCharFormat()
        ref_fmt.setForeground(QColor(self._t("mv_indigo")))
        ref_fmt.setFontWeight(700)
        self.entry.blockSignals(True)
        cursor.insertText(f"@{relative_path}", ref_fmt)
        cursor.insertText(" ", QTextCharFormat())
        self.entry.setTextCursor(cursor)                     # 同步光标到空格后
        self.entry.setCurrentCharFormat(QTextCharFormat())   # 重置输入框当前格式，后续打字恢复默认色
        self.entry.blockSignals(False)
        self.entry.setFocus()

    def _expand_file_mentions(self, text: str) -> str:
        """扫描 @相对路径，【不注入文件内容】，而是末尾追加强提示，让 AI 自己用
        read_file / list_directory 工具读取（历史干净 + 与工具体系一致）。"""
        import re as _re
        from ..tools_common import _project_cwd
        project_root = _project_cwd()          # 与工具 cwd 同源（无项目时是无项目工作区）
        pattern = _re.compile(r'(?<!\S)@([^\s@]+)')
        refs = []
        for m in pattern.finditer(text):
            rel_path = m.group(1)
            abs_path = os.path.join(project_root, rel_path)
            if os.path.isdir(abs_path):
                refs.append((rel_path, "目录", "list_directory"))
            elif os.path.isfile(abs_path):
                refs.append((rel_path, "文件", "read_file"))
        if not refs:
            return text
        lines = [f"  - {rel}（{kind}）→ 用 {tool} 读取" for rel, kind, tool in refs]
        hint = (
            "\n\n[用户用 @ 引用了以下文件/目录，请【务必先调用对应工具读取其内容】"
            "再据此回答，不要凭空作答]：\n" + "\n".join(lines)
        )
        return text + hint
