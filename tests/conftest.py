"""Shared fixtures: every test talks to the mock TV, never the real one."""
import time

import pytest

import tv_remote
from mock_tv import MockTV


@pytest.fixture
def mock():
    with MockTV(ping_interval=0.05) as tv:
        yield tv


@pytest.fixture
def tv(mock, tmp_path, monkeypatch):
    monkeypatch.setattr(tv_remote, "CONFIG_PATH", str(tmp_path / "tv_config.json"))
    remote = tv_remote.SamsungTV({"ip": "127.0.0.1"}, log=lambda *a: None)
    yield remote
    if remote.ws:
        remote.ws.close()


def wait_for(condition, timeout=3):
    """Keys are fire-and-forget, so give the mock a moment to receive them."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False
