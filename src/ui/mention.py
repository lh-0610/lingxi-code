"""输入框里的 @文件名 补全：一层层列出项目里有什么、发送前追加读文件提示。列表画在网页里（web_composer）。

窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""
import os


class MentionMixin:
    # ── @文件名补全 ──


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
        if not rel_dir:
            # 最上面一层也列附加目录，写完整路径（进去以后每一层都从它开始）。带空格的写不进 @，不列
            from .. import session
            out += [(root.replace("\\", "/"), True) for root in session.extra_roots() if not any(ch.isspace() or ch == "@" for ch in root)]
        return out


    def _expand_file_mentions(self, text: str) -> str:
        from ..control.input_text import expand_file_mentions
        return expand_file_mentions(text)
