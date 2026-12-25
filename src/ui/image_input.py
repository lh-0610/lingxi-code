"""图片和文件：待发送的图片、拖放 / 粘贴 / 选文件进来的怎么处理。

窗口（shell/app.py 的 ShellApp）的 mixin；方法里的 self 就是窗口。
"""
import os
import base64

from . import desktop
from .desktop import FileDialog


# 拖进来 / 粘贴进来的文件怎么处理（拖放、Ctrl+V、右键「粘贴」共用 _accept_local_files）
_IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.bmp', '.gif', '.webp')
# 这些把内容直接贴进输入框（任何模型都看得懂，不依赖它会不会调工具）
_INLINE_TEXT_EXTS = ('.txt', '.md', '.py', '.js', '.ts', '.html', '.css',
                     '.json', '.xml', '.yaml', '.yml', '.toml', '.ini',
                     '.cfg', '.sh', '.bat', '.ps1', '.c', '.cpp', '.h',
                     '.java', '.go', '.rs', '.rb', '.php', '.sql', '.csv',
                     '.log')
_INLINE_TEXT_LIMIT = 200000  # 字符上限（不是字节——中文一个字符 3 字节）


class ImageInputMixin:
    def _accept_local_files(self, paths, *, at_cursor=True) -> bool:
        """拖进来或粘贴进来的本地文件：图片进待发送图片；代码 / 文本文件把内容贴进输入框；
        其它（PDF、Word、Excel、PPT、文件夹……）插入它的路径，模型用 read_file 读。

        以前粘贴文件只插 "file:///C:/..." 这串网址（剪贴板里附带的文字），拖进 PDF / Office
        文件则什么都不发生。返回是否处理了（一个都没处理就交还给默认行为）。"""
        texts = []
        handled = False
        for path in paths:
            lower = path.lower()
            if lower.endswith(_IMAGE_EXTS) and os.path.isfile(path):
                self._add_pending_image(path)
                handled = True
            elif lower.endswith(_INLINE_TEXT_EXTS) and os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        # 多读 1 个字符探测是否真被截断，避免拿字节数跟字符上限比
                        content = f.read(_INLINE_TEXT_LIMIT + 1)
                except OSError:
                    texts.append(path)
                    continue
                fname = os.path.basename(path)
                if len(content) > _INLINE_TEXT_LIMIT:
                    texts.append(f"[File: {fname}]\n[文件过长，仅插入前 {_INLINE_TEXT_LIMIT // 1000}K 字符]\n"
                                 f"{content[:_INLINE_TEXT_LIMIT]}")
                else:
                    texts.append(f"[File: {fname}]\n{content}")
            elif os.path.exists(path):
                texts.append(path)
        if texts:
            self._insert_block("\n".join(texts) + "\n", at_end=not at_cursor)
            self.entry.setFocus()
            handled = True
        return handled

    def _insert_block(self, text, *, at_end):
        """贴进输入框的一整块：前面不在行首就先换行。"""
        self.entry.insert_block(text, at_end)

    def _paste_attachments(self) -> bool:
        """Ctrl+V：剪贴板里是图片或文件就按附件收下，返回 True；普通文字返回 False，照常粘贴。"""
        picture = desktop.clipboard.picture()
        if picture:
            self._add_picture(picture)
            return True
        # 从资源管理器复制的文件：和拖进来一样处理（图片进待发送、文本贴内容、其它插路径）。
        # 剪贴板里同时附带 "file:///..." 文字，走默认粘贴就只剩这串网址
        return self._accept_local_files(desktop.clipboard.files(), at_cursor=True)

    def _add_picture(self, png: bytes):
        """剪贴板里的截图这类没有文件的图：存成临时文件，进待发送。"""
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False, dir=os.environ.get("TEMP", ".")) as f:
            f.write(png)
        self._add_pending_image(f.name)


    def _insert_images_in_chat(self, images):
        """用户发出去的图画进消息区。读不了的跳过。"""
        for _path, b64 in images:
            self.chat_area.add_image(base64.b64decode(b64), max_w=480)

    def _pick_image(self):
        from .. import session as _session
        if _session.get_active().is_generating:
            return
        paths, _ = FileDialog.getOpenFileNames(
            self, "选择图片", "",
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;所有文件 (*)"
        )
        for path in paths:
            self._add_pending_image(path)

    def _add_pending_image(self, path):
        try:
            with open(path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("utf-8")
        except Exception:
            return

        self._pending_images.append((path, b64))
        self._refresh_image_preview()
        self._check_input_state()

    def _refresh_image_preview(self):
        self.web_composer.set_images(self._pending_images)

    def _remove_pending_image(self, index):
        if 0 <= index < len(self._pending_images):
            self._pending_images.pop(index)
            self._refresh_image_preview()
            self._check_input_state()


