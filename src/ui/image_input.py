"""图片：待发送图片和预览条、聊天区里点图看大图、拖放文件或图片进窗口。

从 chat_window.py 的 ChatUI 拆出（2026-12-14），作为 mixin 混进 ChatUI；
方法里的 self 就是主窗口，跨 mixin 照常 self.xxx() 调用。
"""
import os
import base64

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFrame,
    QFileDialog,
)
from PySide6.QtCore import Qt, QSize, QUrl
from PySide6.QtGui import (
    QIcon, QTextCursor, QPixmap, QImage,
)


# 拖进来 / 粘贴进来的文件怎么处理（拖放、Ctrl+V、右键「粘贴」共用 _accept_local_files）
_IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.bmp', '.gif', '.webp')
# 这些把内容直接贴进输入框（任何模型都看得懂，不依赖它会不会调工具）
_INLINE_TEXT_EXTS = ('.txt', '.md', '.py', '.js', '.ts', '.html', '.css',
                     '.json', '.xml', '.yaml', '.yml', '.toml', '.ini',
                     '.cfg', '.sh', '.bat', '.ps1', '.c', '.cpp', '.h',
                     '.java', '.go', '.rs', '.rb', '.php', '.sql', '.csv',
                     '.log')
_INLINE_TEXT_LIMIT = 200000  # 字符上限（不是字节——中文一个字符 3 字节）


def local_paths_of(mime) -> list:
    """剪贴板 / 拖放数据里的本地文件路径（Windows 写法）。不是本地文件（网址等）的不算。"""
    if mime is None or not mime.hasUrls():
        return []
    out = []
    for url in mime.urls():
        path = url.toLocalFile()
        if path:
            out.append(os.path.normpath(path))
    return out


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
        if self.web_composer is not None:
            self.entry.insert_block(text, at_end)
            return
        cursor = self.entry.textCursor()
        if at_end:
            cursor.movePosition(QTextCursor.End)
        before = cursor.document().characterAt(cursor.position() - 1) if cursor.position() else ""
        lead = "" if not before or before in ("\n", "\u2029") else "\n"
        cursor.insertText(lead + text)
        self.entry.setTextCursor(cursor)

    def _paste_attachments(self) -> bool:
        """Ctrl+V：剪贴板里是图片或文件就按附件收下，返回 True；普通文字返回 False，照常粘贴。"""
        from PySide6.QtWidgets import QApplication
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if mime.hasImage():
            img = clipboard.image()
            if not img.isNull():
                self._add_image_from_qimage(img)
                return True
        # 从资源管理器复制的文件：和拖进来一样处理（图片进待发送、文本贴内容、其它插路径）。
        # 剪贴板里同时附带 "file:///..." 文字，走默认粘贴就只剩这串网址
        return self._accept_local_files(local_paths_of(mime), at_cursor=True)

    def _add_image_from_qimage(self, qimage):
        """从 QImage（剪贴板截图等）添加待发送图片"""
        import tempfile
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False, dir=os.environ.get("TEMP", "."))
        tmp.close()
        qimage.save(tmp.name, "PNG")
        self._add_pending_image(tmp.name)

    def _insert_image_path(self, path):
        """从本地路径加载图片并插入聊天区（MessageView 图片块）。"""
        if not path or not os.path.exists(path):
            return
        img = QImage(path)
        if img.isNull():
            return
        self.chat_area.add_image(img, max_w=480)

    def _insert_images_in_chat(self, images):
        """在聊天区插入用户发送的图片缩略图（MessageView 图片块）。"""
        for path, _b64 in images:
            img = QImage(path)
            if not img.isNull():
                self.chat_area.add_image(img, max_w=480)


    def _pick_image(self):
        from .. import session as _session
        if _session.get_active().is_generating:
            return
        paths, _ = QFileDialog.getOpenFileNames(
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
        if self.web_composer is not None:
            self.web_composer.set_images(self._pending_images)
            return
        # 清空旧预览
        while self.image_preview_layout.count() > 1:
            item = self.image_preview_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        from .mv_base import _icon, _svg
        close_svg = _svg('<path d="M4 4l8 8M12 4l-8 8"/>')
        for i, (path, _b64) in enumerate(self._pending_images):
            chip = QFrame()
            chip.setObjectName("attachChip")
            chip.setStyleSheet(
                f"#attachChip {{ background: {self._t('mv_header_bg')}; border: 1px solid {self._t('mv_card_border')}; "
                f"border-radius: 6px; }}"
                f"QLabel {{ background: transparent; color: {self._t('mv_text3')}; font-size: 12px; }}"
                f"QPushButton {{ background: transparent; border: none; border-radius: 4px; }}"
                f"QPushButton:hover {{ background: {self._t('mv_chip_border')}; }}")
            row = QHBoxLayout(chip)
            row.setContentsMargins(4, 2, 2, 2)
            row.setSpacing(6)
            thumb = QLabel()
            thumb.setFixedSize(18, 18)
            pix = QPixmap(path)
            if not pix.isNull():
                thumb.setPixmap(pix.scaled(18, 18, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                                .copy(0, 0, 18, 18))
            row.addWidget(thumb)
            name = os.path.basename(path) or f"图片 {i + 1}"
            label = QLabel(name if len(name) <= 24 else name[:21] + "…")
            row.addWidget(label)
            del_btn = QPushButton()
            del_btn.setFixedSize(18, 18)
            del_btn.setCursor(Qt.PointingHandCursor)
            del_btn.setToolTip("移除这张图片")
            del_btn.setAccessibleName("移除这张图片")
            del_btn.setIcon(QIcon(_icon(close_svg, self._t("mv_text_sec"), 10)))
            del_btn.setIconSize(QSize(10, 10))
            del_btn.clicked.connect(lambda checked=False, ii=i: self._remove_pending_image(ii))
            row.addWidget(del_btn)
            # 悬停看大图（tooltip 支持富文本里的本地图片）
            chip.setToolTip(f"<img src='{QUrl.fromLocalFile(path).toString()}' width='240'><br>{path}")
            self.image_preview_layout.insertWidget(self.image_preview_layout.count() - 1, chip)

        self.image_preview_area.setVisible(len(self._pending_images) > 0)

    def _remove_pending_image(self, index):
        if 0 <= index < len(self._pending_images):
            self._pending_images.pop(index)
            self._refresh_image_preview()
            self._check_input_state()

    def _show_image_dialog(self, pixmap):
        """点击聊天区图片：在应用内显示半透明遮罩 + 居中大图（传 QPixmap 全分辨率原图）。"""
        if pixmap is None or pixmap.isNull():
            return

        # 已有遮罩则先关闭
        if getattr(self, "_image_overlay", None) is not None:
            self._image_overlay.deleteLater()
            self._image_overlay = None

        from PySide6.QtWidgets import QLabel as _QLabel

        overlay = QWidget(self)
        overlay.setObjectName("imageOverlay")
        overlay.setStyleSheet(
            "#imageOverlay { background-color: rgba(0, 0, 0, 160); }"
        )
        overlay.setGeometry(0, 0, self.width(), self.height())

        # 居中放图片
        label = _QLabel(overlay)
        max_w = int(self.width() * 0.85)
        max_h = int(self.height() * 0.85)
        if pixmap.width() > max_w or pixmap.height() > max_h:
            pixmap = pixmap.scaled(max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        label.setPixmap(pixmap)
        label.setAlignment(Qt.AlignCenter)
        # 居中定位
        lw, lh = pixmap.width(), pixmap.height()
        label.setGeometry(
            (overlay.width() - lw) // 2,
            (overlay.height() - lh) // 2,
            lw, lh
        )

        # 点击遮罩任意位置关闭
        def _close(event):
            overlay.deleteLater()
            self._image_overlay = None
        overlay.mousePressEvent = _close

        overlay.show()
        overlay.raise_()
        self._image_overlay = overlay


    # ---- #8 Drag & Drop ----
    def _show_drag_overlay(self):
        """Show fullscreen semi-transparent drag overlay"""
        if hasattr(self, '_drag_overlay') and self._drag_overlay is not None:
            return
        overlay = QWidget(self)
        overlay.setObjectName("dragOverlay")
        overlay.setGeometry(0, 0, self.width(), self.height())
        overlay.setStyleSheet(
            f"QWidget#dragOverlay {{"
            f"  background-color: {self._t('drag_bg')};"
            f"  border: {self._t('drag_border_style')} {self._t('drag_border')};"
            f"  border-radius: 18px;"
            f"}}"
        )
        layout = QVBoxLayout(overlay)
        layout.setAlignment(Qt.AlignCenter)
        icon_label = QLabel(overlay)
        icon_label.setPixmap(self._svg_icon("folder_open_lucide.svg", self._t("drag_text")).pixmap(QSize(64, 64)))
        icon_label.setFixedSize(72, 72)
        icon_label.setAlignment(Qt.AlignCenter)
        icon_label.setStyleSheet("background: transparent; border: none; padding: 0;")
        text_label = QLabel("拖拽文件到这里", overlay)
        text_label.setAlignment(Qt.AlignCenter)
        text_label.setStyleSheet(
            f"font-size: 20px; font-weight: 600; color: {self._t('drag_text')}; "
            f"background: transparent; border: none; padding: 0;"
        )
        sub_label = QLabel("支持图片和文本文件", overlay)
        sub_label.setAlignment(Qt.AlignCenter)
        sub_label.setStyleSheet(
            f"font-size: 13px; color: {self._t('drag_subtext')}; background: transparent; "
            f"border: none; padding: 0;"
        )
        layout.addWidget(icon_label)
        layout.addWidget(text_label)
        layout.addWidget(sub_label)
        overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        overlay.show()
        overlay.raise_()
        self._drag_overlay = overlay

    def _hide_drag_overlay(self):
        """Hide drag overlay"""
        ov = getattr(self, '_drag_overlay', None)
        if ov is not None:
            ov.deleteLater()
            self._drag_overlay = None

    def dragEnterEvent(self, event):
        """Accept drag if it contains files or images, show overlay"""
        if event.mimeData().hasImage() or event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._show_drag_overlay()
        else:
            super().dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        """Hide drag overlay when leaving"""
        self._hide_drag_overlay()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        """Handle dropped files and images"""
        self._hide_drag_overlay()

        if event.mimeData().hasImage():
            img = event.mimeData().imageData()
            if img and not img.isNull():
                self._add_image_from_qimage(img)
                event.acceptProposedAction()
                return

        if self._accept_local_files(local_paths_of(event.mimeData()), at_cursor=False):
            event.acceptProposedAction()
            return
        super().dropEvent(event)
