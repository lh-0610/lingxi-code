"""灵犀 Code 的入口。`python main.py` 打开窗口（Electron 外壳 + Python 后台）；`python main.py -p "任务"` 不开窗口，跑完就退（src/cli.py）。"""
import sys

if __name__ == "__main__":
    from src.cli import wants_cli
    if wants_cli(sys.argv[1:]):
        from src import cli
        sys.exit(cli.main(sys.argv[1:]))
    from src import open_shell
    sys.exit(open_shell.main())
