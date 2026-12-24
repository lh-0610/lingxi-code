"""打包用的入口：外壳（Electron）起的后台。见 src/shell_main.py。"""
import multiprocessing
import os
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))        # 分析依赖时从 installer/ 找得到 src
    from src.shell_main import main
    sys.exit(main())
