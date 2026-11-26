"""Every feature is tested here against the mock TV, never the real one."""
import json
import socket
import time

import pytest

import samsung_tv_finder
import tv_remote
from conftest import wait_for
from mock_tv import MOCK_MAC

CHANNEL = "/api/v2/channels/samsung.remote.control?name=UEMgUmVtb3Rl"


def test_device_info(tv):
    info = tv.device_info()
    assert info["modelName"] == "QA65S95HXULXL"
    assert info["PowerState"] == "on"


def test_pairing_saves_token_and_mac(tv, mock):
    tv.connect()
    saved = json.load(open(tv_remote.CONFIG_PATH))
    assert saved["token"] in mock.tokens
    assert saved["mac"] == MOCK_MAC
    assert mock.prompts == 1


def test_saved_token_skips_the_allow_prompt(tv, mock):
    tv.connect()
    tv.ws.close()
    again = tv_remote.SamsungTV(dict(tv.cfg), log=lambda *a: None)
    again.connect()
    again.ws.close()
    assert mock.prompts == 1


def test_denied_pairing_raises(tv, mock):
    mock.allow = False
    with pytest.raises(PermissionError):
        tv.connect()
    assert "token" not in tv.cfg


def test_plain_ws_on_8001_is_refused(mock):
    ws = tv_remote.WebSocket("127.0.0.1", 8001, CHANNEL, secure=False)
    assert json.loads(ws.recv(timeout=2)) == {"event": "ms.channel.unauthorized"}
    with pytest.raises(ConnectionError):
        ws.recv(timeout=2)


def test_keys_with_repeat_count(tv, mock):
    assert tv_remote.run_command(tv, "vol+ 3") == "vol+ x3"
    assert wait_for(lambda: mock.volume == 23)
    assert mock.keys == ["KEY_VOLUP"] * 3
    tv_remote.run_command(tv, "mute")
    assert wait_for(lambda: mock.muted)


def test_raw_key_code(tv, mock):
    tv_remote.run_command(tv, "key_voldown")
    assert wait_for(lambda: mock.keys == ["KEY_VOLDOWN"])


def test_app_launch(tv, mock):
    assert tv_remote.run_command(tv, "youtube") == "Opening Youtube"
    assert wait_for(lambda: mock.app == "111299001912")
    app = tv_remote.http_json("http://127.0.0.1:8001/api/v2/applications/111299001912")
    assert app["name"] == "YouTube" and app["visible"] is True


def test_power_key_puts_tv_in_standby(tv, mock):
    tv_remote.run_command(tv, "power")
    assert wait_for(lambda: mock.power == "standby")
    assert "power standby" in tv_remote.run_command(tv, "info")


def test_wake_on_lan(tv, mock):
    if mock._wol is None:
        pytest.skip("UDP port 9 is taken on this PC")
    mock.power = "standby"
    tv.cfg["mac"] = MOCK_MAC
    tv_remote.run_command(tv, "on")
    assert wait_for(lambda: mock.power == "on")


def test_recv_deadline_holds_while_tv_keeps_pinging(tv, mock):
    # the 18 Nov bug: with a per-read timeout, constant pings meant recv never returned
    tv.connect()
    start = time.time()
    with pytest.raises(socket.timeout):
        tv.ws.recv(timeout=0.5)
    assert 0.4 < time.time() - start < 1.5
    assert mock.pongs > 0


def test_unknown_command(tv):
    assert "Unknown command" in tv_remote.run_command(tv, "nope")


def test_finder_confirms_the_mock(mock):
    found = samsung_tv_finder.scan_host("127.0.0.1", 0.5)
    assert found["confidence"] == "confirmed"
    assert found["model"] == "QA65S95HXULXL"
    assert found["ports"] == [8001, 8002]


# ---- known bugs, reproduced on the mock. Remove the xfail when each is fixed.
@pytest.mark.xfail(strict=True, reason="_send retries PermissionError (an OSError): prompts twice")
def test_denied_pairing_prompts_only_once(tv, mock):
    mock.allow = False
    with pytest.raises(PermissionError):
        tv_remote.run_command(tv, "mute")
    assert mock.prompts == 1


@pytest.mark.xfail(reason="nothing reads the socket between sends, so a dropped link "
                          "goes unnoticed and the next key is lost")
def test_key_survives_a_dropped_connection(tv, mock):
    tv_remote.run_command(tv, "mute")
    assert wait_for(lambda: mock.muted)
    mock.drop_clients()
    assert wait_for(lambda: not mock.clients)
    tv_remote.run_command(tv, "mute")
    assert wait_for(lambda: not mock.muted, timeout=1)
