"""旧的安全闸门用例（test_browser_gate_real.py：撒谎的网页、公网子框架、等确认时页面换了……）原样在 Electron 上再跑一遍，断言不改。"""
import sys

import pytest

import shell_browser_host
from test_browser_gate_real import *  # noqa: F401,F403 - 用例和夹具都要
from test_browser_gate_real import _run  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "win32" or not shell_browser_host.EXE, reason="没有 electron.exe")


@pytest.fixture(scope="module")
def host(qapp, tmp_path_factory):  # noqa: F811
    h = shell_browser_host.Host(tmp_path_factory.mktemp("host"))
    yield h
    h.end()


@pytest.fixture(autouse=True)
def on_electron(host, monkeypatch):
    shell_browser_host.pretend_qt(monkeypatch, host)
