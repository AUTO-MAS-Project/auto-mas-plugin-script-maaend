"""原生启动交给安装的 PI，绑定时只应有一个启动方。"""

import json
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
    """只替代桌面进程边界，使用 MaaFW 的实际选项解析、参数序列化。"""
    from auto_mas_maaend_adapter.config.binding import GameManager

    monkeypatch.setattr(
        GameManager, "game_type_key", lambda game: "hypergryph_launcher"
    )
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent/go-service.exe").touch()
    interface = MaaFWInterface(
        interface_version=2,
        name="MaaEnd",
        controller=[{"name": "Win32-Front", "type": "Win32", "win32": {}}],
        resource=[{"name": "Resources", "path": ["resource"]}],
        pretask=[
            {
                "name": "LaunchGamePC",
                "controller": ["Win32-Front"],
                "exec": "agent/go-service.exe",
                "args": ["--pretask", "LaunchGamePC"],
                "option": [
                    "LaunchGamePCRegion",
                    "LaunchGamePCLauncherPath",
                    "LaunchGamePCGameSetting",
                ],
            }
        ],
        option={
            "LaunchGamePCRegion": {
                "type": "select",
                "cases": [{"name": name} for name in CHANNELS],
                "default_case": "CN",
            },
            "LaunchGamePCLauncherPath": {
                "type": "select",
                "cases": [
                    {"name": "Auto"},
                    {"name": "Manual", "option": ["LaunchGamePCLauncherExe"]},
                ],
                "default_case": "Auto",
            },
            "LaunchGamePCLauncherExe": {
                "type": "input",
                "inputs": [{"name": "LauncherExe", "default": ""}],
            },
            "LaunchGamePCGameSetting": {
                "type": "switch",
                "cases": [{"name": "Yes"}, {"name": "No"}],
            },
        },
    )
    monkeypatch.setattr(auto_proxy, "load_interface_model", lambda root: interface)
    manager = SimpleNamespace(
        open_process=AsyncMock(),
        kill=AsyncMock(),
        launched_process=SimpleNamespace(
            returncode=0, communicate=AsyncMock(return_value=(b"", None))
        ),
    )
    monkeypatch.setattr(auto_proxy, "ProcessManager", lambda: manager)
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

    from auto_mas_maaend_adapter.plugin import Plugin

    provider = Plugin(config=None)
    game.info.arknights_path = None
    game.devices = {"client": SimpleNamespace(uid="client")}

    async def open_device():
        assert provider.pc_launch("arknights", device.ticket) is None
        assert provider.pc_launch(device.device_uid, object()) is None
        prepare = provider.pc_launch(device.device_uid, device.ticket)
        launch = prepare(game.info.channel, game.info.launcher_path)
        await launch()

    device = SimpleNamespace(
        device_uid="client",
        ticket=object(),
        open=AsyncMock(side_effect=open_device),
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
    worker._prepare_pc_launch = auto_proxy.AutoProxyTask._prepare_pc_launch.__get__(
        worker
    )
    return worker, interface, manager


async def test_pc_game_filter_and_launch_follow_the_resolved_client(
    pc_worker, monkeypatch
):
    from auto_mas_maaend_adapter.config.binding import compatible

    worker, _, manager = pc_worker
    ctrl = worker.device.control
    info = ctrl.config.info
    info.path = info.path.with_name("Arknights.exe")
    assert not compatible("Win32-Front", ctrl.config)
    with pytest.raises(ValueError, match="控制器不匹配"):
        await auto_proxy.AutoProxyTask._start_game(worker)
    manager.open_process.assert_not_awaited()
    info.path = info.path.with_name("Endfield.exe")
    info.path = info.path.parent / "移动后" / info.path.name
    monkeypatch.setattr(auto_proxy, "_pc_client", lambda path: path)
    assert await auto_proxy.AutoProxyTask._start_game(worker) == info.path


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pc_launch_uses_bound_game_channel(pc_worker, channel):
    from auto_mas_maaend_adapter.config.binding import validate_device

    worker, _, manager = pc_worker
    device = worker.device
    info = device.control.config.info
    info.channel = channel
    if channel == "Steam":
        info.launcher_path = None
    account = SimpleNamespace(
        info=SimpleNamespace(server="官服"),
        game=SimpleNamespace(game_id="@parent", unavailable_reason=""),
    )
    validate_device(worker.script_config, account, device)
    account.game = worker.script_config.game
    validate_device(worker.script_config, account, device)
    assert await auto_proxy.AutoProxyTask._start_game(worker) == "target"
    device.open.assert_awaited_once_with()
    manager.kill.assert_awaited_once()
    run = manager.open_process
    run.assert_awaited_once()
    assert run.await_args.kwargs["owned"] is False
    assert run.await_args.kwargs["breakaway"] is True
    assert run.await_args.args[1:3] == ("--pretask", "LaunchGamePC")
    options = json.loads(run.await_args.args[-1])
    assert options["LaunchGamePCRegion"] == channel
    assert options["LaunchGamePCGameSetting"] == "No"
    if channel in {"CN", "Global", "Bilibili"}:
        assert options["LaunchGamePCLauncherPath"] == "Manual"
        assert options["LaunchGamePCLauncherExe"] == {
            "LauncherExe": str(info.launcher_path)
        }
    else:
        assert "LaunchGamePCLauncherExe" not in options


async def test_unsupported_channel_never_defaults_to_cn(pc_worker):
    worker, interface, manager = pc_worker
    interface.option["LaunchGamePCRegion"].cases = interface.option[
        "LaunchGamePCRegion"
    ].cases[:1]
    with pytest.raises(auto_proxy.UnsupportedLaunchChannel, match="Bilibili"):
        await auto_proxy.AutoProxyTask._start_game(worker)
    manager.open_process.assert_not_awaited()
    worker.device.open.assert_awaited_once_with()
    assert auto_proxy.pc_launch_request.get() is None


async def test_failed_pretask_never_starts_second_launcher(pc_worker):
    worker, _, manager = pc_worker
    manager.launched_process.returncode = 1
    with pytest.raises(RuntimeError, match="Bilibili"):
        await auto_proxy.AutoProxyTask._start_game(worker)
    manager.open_process.assert_awaited_once()
    manager.kill.assert_awaited_once()
    worker.device.open.assert_awaited_once_with()
    assert auto_proxy.pc_launch_request.get() is None


async def test_bound_client_uses_only_device(tmp_path, monkeypatch):
    from auto_mas_maaend_adapter.config.binding import GameManager

    monkeypatch.setattr(
        GameManager, "game_type_key", lambda game: "hypergryph_launcher"
    )
    game = SimpleNamespace(
        info=SimpleNamespace(
            type="client", channel="CN", path=tmp_path / "Endfield.exe"
        )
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
    with pytest.raises(ValueError, match="更新鹰角启动器插件"):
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
