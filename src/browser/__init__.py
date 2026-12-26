"""侧边栏浏览器（模型能用的那种）。

网页在外壳里（Electron 的 WebContentsView，electron/browser*.ts），这里是 Python 这边：shell_engine.py 把动作送过去、收回话，
bridge.py 是「现在用哪个浏览器」（命令行无界面运行时是另起的那个不露面的 Electron，见 electron_app.py），page.py 记着模型那边的状态。

**第一次真正用到才起**（docs/browser-design.md §11.7）：不用浏览器就什么都不建。

security.py（网址、来源、有没有后果的判定）和 tree.py（文字树的对比、围栏、上限）是纯逻辑，可单测。
"""
