"""托管只从绑定设备启动，游戏内操作仍走已安装的 PI。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from maafw_interface.interface.models import MaaFWInterface

from auto_mas_maaend_adapter import auto_proxy
from auto_mas_maaend_adapter.tools import account_switch
from auto_mas_maaend_adapter.tools.account_switch import switch_options


@pytest.mark.parametrize(
    "value,mode,expected",
    [
        ("13800001234", "LastFourDigits", "1234"),
        ("138****1234", "Email", "138****1234"),
        ("ab*****ef@gmail.com", "Email", "ab*****ef@gmail.com"),
    ],
)
def test_switch(value, mode, expected, installed_pi):
    result = switch_options(value, "Win32-Front", Path())
    assert result["AccountSwitchMatchMode"]["value"] == mode
    assert result["AccountSwitch" + mode]["values"][mode] == expected


@pytest.mark.parametrize(
    "controller,value",
    [
        ("CloudWeb", "1234"),
        ("CloudADB", "1234"),
        ("Win32-Front", "invalid1234"),
        ("ADB", "**"),
    ],
)
def test_no_guessing(controller, value, installed_pi):
    with pytest.raises(ValueError):
        switch_options(value, controller, Path())
    assert not switch_options("", controller, Path())


CHANNELS = ("CN", "Bilibili", "Global", "TapTap", "Steam", "Epic")


@pytest.fixture
def pc_worker(tmp_path, monkeypatch):
    """无需脚本启动预任务，保留真实渠道与游戏类型检查。"""
    from auto_mas_maaend_adapter.config.binding import GameManager

    monkeypatch.setattr(
        GameManager, "game_type_key", lambda game: "hypergryph_launcher"
    )
    monkeypatch.setattr(auto_proxy, "_pc_client", lambda path: "target")
    monkeypatch.setattr(auto_proxy, "wait_process_window_ready", AsyncMock())
    game = SimpleNamespace(
        uid="game",
        info=SimpleNamespace(
            type="client",
            channel="Bilibili",
            path=tmp_path / "Endfield.exe",
            launcher_path=tmp_path / "终末地 Launcher" / "Launcher.exe",
        ),
    )

    game.info.arknights_path = None
    game.info.name = "测试终末地"
    game.devices = {"client": SimpleNamespace(uid="client")}

    device = SimpleNamespace(
        device_uid="client",
        ticket=object(),
        open=AsyncMock(),
        control=SimpleNamespace(config=game),
    )
    worker = SimpleNamespace(
        device=device,
        maaend_root_path=tmp_path,
        script_config=SimpleNamespace(
            game_settings=SimpleNamespace(controller_type="Win32-Front", wait_time=60),
            game=SimpleNamespace(
                game_id="game", device_id="client", unavailable_reason=""
            ),
            run=SimpleNamespace(hard_time_limit=30),
        ),
    )
    return worker


async def test_pc_game_filter_and_launch_follow_the_resolved_client(
    pc_worker, monkeypatch
):
    from auto_mas_maaend_adapter.config.binding import compatible

    worker = pc_worker
    ctrl = worker.device.control
    info = ctrl.config.info
    info.path = info.path.with_name("Arknights.exe")
    assert not compatible("Win32-Front", ctrl.config)
    with pytest.raises(ValueError, match="控制器不匹配"):
        await auto_proxy.AutoProxyTask._start_game(worker)
    worker.device.open.assert_not_awaited()
    info.path = info.path.with_name("Endfield.exe")
    info.path = info.path.parent / "移动后" / info.path.name
    monkeypatch.setattr(auto_proxy, "_pc_client", lambda path: path)
    assert await auto_proxy.AutoProxyTask._start_game(worker) == info.path


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pc_launch_uses_bound_game_channel(pc_worker, channel):
    pc_worker.device.control.config.info.channel = channel
    assert await auto_proxy.AutoProxyTask._start_game(pc_worker) == "target"
    pc_worker.device.open.assert_awaited_once_with()


async def test_update_result_is_scoped_to_bound_device(pc_worker):
    from copy import copy

    from auto_mas_maaend_adapter.device_update import DeviceUpdates

    worker = pc_worker
    script = SimpleNamespace(append_log=AsyncMock())
    device = worker.device
    update = AsyncMock(side_effect=TimeoutError("补丁校验超时"))
    device.control.can_update_game = lambda uid: True
    device.control.update_game = update
    prepared = DeviceUpdates()
    await prepared.ensure(script, device)
    # L2 重新订阅后使用新票据，同一设备复用已失败的结论。
    original = device.ticket
    device.ticket = object()
    assert "补丁校验超时" in await prepared.ensure(script, device)
    update.assert_awaited_once_with(device.device_uid, ticket=original)
    other = copy(device.control.config)
    other.uid = "second"
    other.info = copy(other.info)
    other.info.channel = "Steam"
    other_control = SimpleNamespace(
        config=other,
        can_update_game=lambda uid: False,
        update_game=AsyncMock(return_value="unsupported"),
    )
    independent = SimpleNamespace(
        control=other_control, ticket=object(), device_uid="client"
    )
    assert await prepared.ensure(script, independent) is None
    assert "不支持独立预更新" in script.append_log.await_args.args[0]
    assert "补丁校验超时" in await prepared.ensure(script, device)
    other.info.channel = "CN"
    other_control.update_game.return_value = "ready"
    assert await prepared.ensure(script, independent) is None
    assert "游戏已就绪" in script.append_log.await_args.args[0]


async def test_legacy_manual_update_is_not_a_subscription_service(pc_worker):
    from auto_mas_maaend_adapter.device_update import DeviceUpdates

    script = SimpleNamespace(append_log=AsyncMock())
    pc_worker.device.control.update_game = AsyncMock(
        side_effect=RuntimeError("托管正在使用")
    )
    assert await DeviceUpdates().ensure(script, pc_worker.device) is None
    pc_worker.device.control.update_game.assert_not_awaited()
    assert await auto_proxy.AutoProxyTask._start_game(pc_worker) == "target"


async def test_bound_client_uses_only_device(tmp_path, monkeypatch):
    from auto_mas_maaend_adapter.config.binding import GameManager

    monkeypatch.setattr(
        GameManager, "game_type_key", lambda game: "hypergryph_launcher"
    )
    game = SimpleNamespace(
        devices={"client": SimpleNamespace(uid="client")},
        info=SimpleNamespace(
            type="client", channel="CN", path=tmp_path / "Endfield.exe"
        ),
    )
    device = SimpleNamespace(
        open=AsyncMock(), control=SimpleNamespace(config=game), device_uid="client"
    )
    worker = SimpleNamespace(
        device=device,
        _native_launch=AsyncMock(),
        script_config=SimpleNamespace(
            game_settings=SimpleNamespace(controller_type="Win32-Front", wait_time=60)
        ),
    )
    monkeypatch.setattr(auto_proxy, "_pc_client", lambda path: "target")
    monkeypatch.setattr(auto_proxy, "wait_process_window_ready", AsyncMock())
    await auto_proxy.AutoProxyTask._start_game(worker)
    device.open.assert_awaited_once_with()
    worker._native_launch.assert_not_awaited()
    game.info.channel = "Bilibili"
    with pytest.raises(ValueError, match="升级鹰角插件"):
        await auto_proxy.AutoProxyTask._start_game(worker)
    game.info.channel = "CN"
    monkeypatch.setattr(GameManager, "game_type_key", lambda game: "win_process")
    with pytest.raises(ValueError):
        await auto_proxy.AutoProxyTask._start_game(worker)
    device.open.assert_awaited_once()


@pytest.fixture
def installed_pi(monkeypatch):
    options = {"AccountSwitchMatchMode": {"type": "select", "cases": []}}
    for mode, rule in (
        ("Email", r"(?:\d{3}\*{4}\d{4}|\w+\*{5}\w+@\w+\.com)"),
        ("LastFourDigits", r"\d{4}"),
    ):
        key = "AccountSwitch" + mode
        options["AccountSwitchMatchMode"]["cases"].append(
            {"name": mode, "option": [key]}
        )
        options[key] = {"type": "input", "inputs": [{"name": mode, "verify": rule}]}
    pi = MaaFWInterface(
        interface_version=2,
        name="example",
        task=[
            {
                "name": "AccountSwitch",
                "entry": "Switch",
                "controller": ["Win32-Front", "ADB"],
                "option": ["AccountSwitchMatchMode"],
            }
        ],
        option=options,
    )
    monkeypatch.setattr(account_switch, "load_interface_model", lambda root: pi)
    return pi


def test_switch_uses_installed_rules(installed_pi):
    options = installed_pi.option
    options["AccountSwitchEmail"].inputs[0].verify = "user-[A-Z]+"
    assert (
        switch_options("user-AB", "ADB", Path())["AccountSwitchEmail"]["values"][
            "Email"
        ]
        == "user-AB"
    )
    with pytest.raises(ValueError):
        switch_options("138****1234", "ADB", Path())
    options["AccountSwitchMatchMode"].cases[0].option.clear()
    with pytest.raises(ValueError):
        switch_options("user-AB", "ADB", Path())
    options["AccountSwitchLastFourDigits"].inputs[0].verify = "["
    with pytest.raises(ValueError, match="校验规则"):
        switch_options("1234", "ADB", Path())


def test_mxu_requires_unique_matching_client(monkeypatch, tmp_path):
    import sys

    win32gui = SimpleNamespace(
        IsWindowVisible=lambda hwnd: True,
        IsIconic=lambda hwnd: False,
        GetClientRect=lambda hwnd: (0, 0, 1280, 720),
    )
    win32process = SimpleNamespace(GetWindowThreadProcessId=lambda hwnd: (1, 1234))
    monkeypatch.setitem(sys.modules, "win32gui", win32gui)
    monkeypatch.setitem(sys.modules, "win32process", win32process)

    target = auto_proxy.ProcessInfo(pid=1234, exe=str(tmp_path / "Endfield.exe"))
    monkeypatch.setattr(auto_proxy, "_pc_client", lambda path: target)
    monkeypatch.setattr(
        auto_proxy,
        "load_interface_model",
        lambda root: SimpleNamespace(controller=[SimpleNamespace(name="Win32-Front")]),
    )
    windows = [SimpleNamespace(hWnd=1)]
    monkeypatch.setattr(
        auto_proxy, "match_controller_windows", lambda controller: windows
    )
    auto_proxy._confirm_pc_window(tmp_path, target)
    windows.append(SimpleNamespace(hWnd=2))
    with pytest.raises(RuntimeError, match="2 个窗口"):
        auto_proxy._confirm_pc_window(tmp_path, target)
    windows.pop()
    monkeypatch.setattr(
        win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 5678)
    )
    with pytest.raises(RuntimeError, match="进程"):
        auto_proxy._confirm_pc_window(tmp_path, target)
