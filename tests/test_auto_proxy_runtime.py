"""从托管运行入口核对账号准入、MaaEnd 写盘队列和游戏收尾。"""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from app.config import ConfigAggregateError, ConfigCollection, config_manager
from app.core import History
from app.models.config.game import TRIGGER_TICKET, GameDeviceEntry, GameEntry
from app.models.emulator import DeviceInfo, DeviceStatus
from app.models.game_maintenance import MaintenanceWindow
from app.models.task import TaskItem, TaskMode, TaskScriptItem, TaskUserItem
from app.plugin.base.emulator import EmulatorControl
from app.plugin.base.game import DeviceHandle, GameControl
from app.services import script_install
from app.task.history_core import TaskHistorySession
from app.utils import MAAEND_TASKS, UTC4
from app.utils.common.io import (
    commit_native_config_snapshot,
    mark_native_config_injected,
)
from pydantic import Field

from auto_mas_maaend_adapter import auto_proxy, expander
from auto_mas_maaend_adapter.config import (
    MaaEndConfig,
    MaaEndPlanConfig,
    MaaEndUserConfig,
)
from auto_mas_maaend_adapter.resource_loader import MaaEndResourceLoader
from auto_mas_maaend_adapter.tools.cloud_web_log import CloudWebLoginLog

TASK_NAMES = ("SeizeDeliveryJobs", "AutoEssence", "ProtocolSpace", "CloseGamePC")
_WAIT_MAAEND_STAGE = auto_proxy.AutoProxyTask._wait_maaend_stage


@pytest.fixture(autouse=True)
def registered_devices(monkeypatch):
    from auto_mas_maaend_adapter.config.binding import GameManager

    monkeypatch.setattr(
        GameManager,
        "game_type_key",
        lambda game: "hypergryph_launcher" if game.info.type == "client" else "general",
    )


class BoundaryControl(GameControl):
    async def refresh(self):
        pass

    async def open(self, device_uid, *, ticket):
        self.check_subscription(device_uid, ticket)

    close = show = hide = minimize = maximize = open


class BoundaryGame(GameEntry):
    class Info(GameEntry.Info):
        channel: str = "CN"
        path: Path | None = None
        launch_path: Path | None = None

    info: Info = Field(default_factory=Info)


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def installation(tmp_path_factory):
    root = tmp_path_factory.mktemp("maaend-runtime")
    (root / "resource").mkdir()
    for executable in ("MaaEnd.exe", "Endfield.exe"):
        (root / executable).touch()
    _write_json(
        root / "interface.json",
        {
            "interface_version": 2,
            "name": "MaaEnd",
            "languages": {"zh_cn": "zh.json"},
            "controller": [
                {"name": "Win32-Front", "type": "Win32", "win32": {}},
                {"name": "ADB", "type": "Adb", "adb": {}},
                {"name": "CloudADB", "type": "Adb", "adb": {}},
            ],
            "resource": [{"name": "Default", "path": ["resource"]}],
            "import": ["ProtocolSpace.json"],
        },
    )
    _write_json(
        root / "zh.json",
        {"task.SceneManager.focus.color_match_failed_prefix": "颜色识别失败"},
    )
    options = {
        "ProtocolSpaceMode": {
            "type": "select",
            "cases": [{"name": "TargetInventory"}, {"name": "ByCount"}],
        },
        "SupplyPlanLimits": {
            "type": "input",
            "inputs": [{"name": "material", "label": "测试材料", "verify": "[0-9]+"}],
        },
        "ProtocolSpaceObtainModeClaim": {
            "type": "select",
            "cases": [{"name": "ObtainScaling2"}],
        },
        "ProtocolSpaceUseSpMedication": {
            "type": "select",
            "cases": [{"name": "UseMedication"}, {"name": "EndTask"}],
        },
    }
    _write_json(
        root / "ProtocolSpace.json",
        {
            "task": [
                {
                    "name": name,
                    "label": name,
                    "entry": name,
                    "option": list(options) if name == "ProtocolSpace" else [],
                }
                for name in (
                    *TASK_NAMES,
                    "AccountSwitch",
                    "AndroidOpenGame",
                    "CloseGame",
                )
            ],
            "option": options,
            "pretask": [{"name": "LaunchGamePC", "controller": ["Win32-Front"]}],
        },
    )
    return root


async def _build_task(
    root, accounts, *, controller="Win32-Front", close=False, takeover=False
):
    games = ConfigCollection.build([BoundaryGame])
    config_manager._collections["games"] = games
    await games.activate()
    game_uid = games.add(
        BoundaryGame,
        payload={
            "info": {
                "type": "client" if controller.startswith("Win32") else "emulator",
                "path": str(root / "Endfield.exe"),
            }
        },
    )
    await games.commit()
    game = games[game_uid]
    device_uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    config = MaaEndConfig.build(
        payload={
            "Info": {"Name": "测试托管", "Path": str(root)},
            "game": {"game_id": str(game_uid), "device_id": str(device_uid)},
            "Game": {
                "ControllerType": controller,
                "close_on_manual_stop": close,
                "SetResolution": False,
            },
            "Run": {"RunTimesLimit": 2, "IfSaveLogBundle": False},
            "Update": {"TakeoverEnabled": takeover},
        }
    )
    await config.activate()
    task = TaskItem(info={"mode": TaskMode.AUTO_PROXY})
    await task.activate()
    script_id = task.scripts.add(
        TaskScriptItem,
        payload={"info": {"script_id": str(config.uid), "name": "测试托管"}},
    )
    await task.scripts.commit()
    script = task.scripts[script_id]
    for i, payload in enumerate(accounts):
        uid = config.users.add(
            MaaEndUserConfig, payload={**payload, "game": {"game_id": "@parent"}}
        )
        script.users.add(
            TaskUserItem,
            payload={"info": {"user_id": str(uid), "name": f"账号 {i + 1}"}},
        )
    await config.users.commit()
    await script.users.commit()
    control = Mock(spec=GameControl)
    control.config = game
    handle = (
        None
        if controller == "CloudWeb"
        else DeviceHandle(control=control, ticket=TRIGGER_TICKET, device_uid=device_uid)
    )
    runner = expander.MaaEndExpander(script, config, device=handle)
    runner._test_game = game
    runner.history = TaskHistorySession(task)
    return runner


async def test_shared_launcher_only_offers_and_accepts_endfield(
    tmp_path, monkeypatch, isolated_host
):

    from auto_mas_maaend_adapter import panel_api
    from auto_mas_maaend_adapter.config.binding import compatible

    class SharedLauncher(BoundaryGame):
        class Info(BoundaryGame.Info):
            arknights_path: Path | None = None
            launcher_path: Path | None = None

        info: Info = Field(default_factory=Info)

    games = ConfigCollection.build([SharedLauncher])
    monkeypatch.setitem(config_manager._collections, "games", games)
    monkeypatch.setattr(isolated_host, "GameConfig", games)
    await games.activate()
    uid = games.add(
        SharedLauncher,
        payload={
            "info": {
                "type": "client",
                "path": str(tmp_path / "Endfield.exe"),
                "arknights_path": str(tmp_path / "Arknights.exe"),
                "launcher_path": str(tmp_path / "Launcher.exe"),
            }
        },
    )
    await games.commit()
    game = games[uid]
    ark = game.devices.add(
        GameDeviceEntry, payload={"info": {"index": "arknights", "name": "明日方舟"}}
    )
    end = game.devices.add(
        GameDeviceEntry, payload={"info": {"index": "client", "name": "终末地"}}
    )
    await game.devices.commit()
    script = MaaEndConfig.build(
        payload={
            "game_settings": {"controller_type": "Win32-Front"},
            "game": {"game_id": str(uid), "device_id": str(end)},
        }
    )
    await script.activate()
    monkeypatch.setattr(panel_api, "_script", lambda _: script)
    monkeypatch.setattr(panel_api, "_authorize", lambda *_: None)
    options = await panel_api.device_options(None, script.uid, uid)
    assert [item.value for item in options.data] == [str(end)]
    # 启动器可在托管前找回留空的客户端路径，绑定依据仍为终末地设备。
    game.info.path = game.info.arknights_path = None
    await game.commit()
    options = await panel_api.device_options(None, script.uid, uid)
    assert [item.value for item in options.data] == [str(end)]
    with pytest.raises(ConfigAggregateError, match="终末地设备"):
        script.selection.device_id = ark
        await script.commit()
    assert script.selection.device_id == end
    assert script.game.game_id == script.game.device_id == "-"
    script.selection.device_id = "-"
    await script.commit()
    game.devices.remove(end)
    await game.devices.commit()
    assert not compatible("Win32-Front", game)
    assert not (await panel_api.device_options(None, script.uid, uid)).data


@pytest.mark.parametrize("controller", ["Win32-Front", "ADB"])
async def test_account_device_recovers_and_game_removal_clears_explicit_choices(
    installation, isolated_host, monkeypatch, controller
):
    from auto_mas_maaend_adapter.config.binding import validate_device

    runner = await _build_task(installation, [{}, {}], controller=controller)
    script, game = runner.script_config, runner._test_game
    games = config_manager.get_collection("games")
    monkeypatch.setattr(isolated_host, "GameConfig", games)
    inherited, explicit = script.users.values()
    index = "client" if controller == "Win32-Front" else "1"
    payload = {"info": {"index": index}}
    device = game.devices.add(GameDeviceEntry, payload=payload)
    await game.devices.commit()
    choice = {"game_id": str(game.uid), "device_id": str(device)}
    await explicit.update(explicit.validate_update({"selection": choice}))
    default = script.selection if controller == "Win32-Front" else script.game
    original = default.device_id
    assert original != device
    game.devices.remove(device)
    await game.devices.commit()
    assert explicit.game.device_id == explicit.selection.device_id == device
    assert default.device_id == original
    with pytest.raises(ValueError, match="设备已失效"):
        validate_device(script, explicit, None)
    restored = game.devices.add(GameDeviceEntry, payload=payload)
    await game.devices.commit()
    assert restored == explicit.game.device_id == device
    games.remove(game.uid)
    await games.commit()
    assert (default.game_id, default.device_id) == ("-", "-")
    assert (explicit.selection.game_id, explicit.selection.device_id) == ("-", "-")
    assert inherited.selection.game_id == "@parent"


@pytest.mark.parametrize("whole_game", [False, True])
async def test_unused_pc_default_keeps_only_missing_device_uid(
    installation, isolated_host, monkeypatch, whole_game
):
    runner = await _build_task(installation, [])
    games = config_manager.get_collection("games")
    monkeypatch.setattr(isolated_host, "GameConfig", games)
    script, game = runner.script_config, runner._test_game
    device = script.selection.device_id
    collection, uid = (games, game.uid) if whole_game else (game.devices, device)
    assert script.game.game_id == "-"
    saved = await script.to_dict()
    ticket = await script.lock_s()
    try:
        collection.remove(uid)
        if whole_game:
            with pytest.raises(ConfigAggregateError):
                await collection.commit()
            assert uid in collection and await script.to_dict() == saved
        else:
            await collection.commit()
    finally:
        await script.unlock(ticket)
    if whole_game:
        collection.remove(uid)
        await collection.commit()
    assert uid not in collection
    copy = MaaEndConfig.build(payload=saved)
    await copy.activate()
    for entry in (script, copy):
        assert entry.selection.game_id == ("-" if whole_game else game.uid)
        assert entry.selection.device_id == ("-" if whole_game else device)
        assert entry.selection.unavailable_reason == ""


def _write_queue(root, runner, enabled=TASK_NAMES[:-1], *, use_native=False):
    native_path = root / "config/mxu-MaaEnd.json"
    installed_config = {
        "instances": [{"id": "automas", "tasks": []}],
        "settings": {"language": "zh-CN"},
    }
    _write_json(native_path, installed_config)
    queue_path = (
        native_path
        if use_native
        else (
            Path("data")
            / runner.script_info.script_id
            / "Default/ConfigFile/mxu-MaaEnd.json"
        )
    )
    _write_json(
        queue_path,
        {
            **installed_config,
            "instances": [
                {
                    "id": "automas",
                    "name": "AUTO-MAS",
                    "tasks": [
                        {
                            "id": name,
                            "taskName": name,
                            "enabled": name in enabled,
                            "optionValues": {
                                "preserved": {"type": "switch", "value": True}
                            },
                        }
                        for name in TASK_NAMES
                    ],
                }
            ],
        },
    )
    return native_path


@pytest.fixture
def runtime(monkeypatch, installation):
    """MaaEnd 安装与写盘保持真实，只替换终末地及 MaaEnd 进程、网络和截图。"""
    launches = []
    attached_devices = []
    launch_controllers = []
    launch_configs = []
    launch_pretasks = []
    launch_envs = []
    process_managers = []
    start_game = AsyncMock()
    monkeypatch.setattr(auto_proxy, "_confirm_pc_window", lambda root, target: None)
    monkeypatch.setattr(auto_proxy.AutoProxyTask, "_start_game", start_game)
    monkeypatch.setattr(
        auto_proxy.AutoProxyTask, "_capture_failure_shot", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        auto_proxy.process, "kill_process", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        auto_proxy, "update_maaend_after_stage", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        expander.GameMaintenance, "get_active", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(expander.Notify, "send_notice", AsyncMock())
    monkeypatch.setattr(expander.Notify, "push_proxy_result", AsyncMock())
    monkeypatch.setattr(History, "record", AsyncMock())
    sleep = asyncio.sleep

    async def fast_sleep(delay, result=None):
        return await sleep(0 if delay in (1, 3) else delay, result)

    monkeypatch.setattr(auto_proxy.asyncio, "sleep", fast_sleep)

    async def launch(*args, **kwargs):
        settings = json.loads(
            (installation / "config/mxu-MaaEnd.json").read_text(encoding="utf-8")
        )
        launch_configs.append(settings)
        instance = settings["instances"][0]
        launches.append([task for task in instance["tasks"] if task["enabled"]])
        attached_devices.append(instance.get("savedDevice"))
        launch_controllers.append(instance.get("controllerName"))
        launch_envs.append(kwargs.get("env"))

    def make_process_manager():
        manager = SimpleNamespace(kill=AsyncMock(), launched_process=None)

        async def open_process(program, *args, **kwargs):
            if Path(program).stem == "go-service":
                launch_pretasks.append((Path(program), args, kwargs))
                manager.launched_process = SimpleNamespace(
                    returncode=0, communicate=AsyncMock(return_value=(b"", None))
                )
            else:
                await launch(program, *args, **kwargs)

        manager.open_process = open_process
        process_managers.append(manager)
        return manager

    monkeypatch.setattr(auto_proxy, "ProcessManager", make_process_manager)

    async def run_maaend_output(worker, offsets):
        lines = [
            line
            for task in launches[-1]
            for line in (
                f"任务开始: {task['taskName']}\n",
                f"任务完成: {task['taskName']}\n",
            )
        ]
        await worker.check_log(lines, datetime.now().astimezone(), if_stream_end=True)

    monkeypatch.setattr(
        auto_proxy.AutoProxyTask, "_wait_maaend_stage", run_maaend_output
    )
    return SimpleNamespace(
        launches=launches,
        attached_devices=attached_devices,
        launch_controllers=launch_controllers,
        launch_configs=launch_configs,
        launch_pretasks=launch_pretasks,
        launch_envs=launch_envs,
        process_managers=process_managers,
        start_game=start_game,
    )


@pytest.mark.parametrize("unsupported", [True, False])
async def test_channel_mismatch_stops_account_but_launch_fault_retries(
    installation, runtime, unsupported
):
    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}])
    _write_queue(installation, runner)
    message = "请先升级鹰角插件，当前版本不支持所选渠道"
    runtime.start_game.side_effect = (
        auto_proxy.UnsupportedLauncherPlugin(message)
        if unsupported
        else RuntimeError("临时故障")
    )
    await asyncio.wait_for(runner.run(), timeout=5)
    account = runner.script_info.user_list[0]
    assert account.status == "异常", (runner.error, account.result)
    assert runtime.start_game.await_count, (runner.error, account.result)
    assert not runtime.launches
    assert (
        runtime.start_game.await_count
        == len(account.log_record)
        == (1 if unsupported else 2)
    )
    history = next(iter(account.log_record.values())).content
    if unsupported:
        assert message in str(history)
    else:
        assert "游戏启动失败" in str(history) and "临时故障" not in str(history)


async def test_legacy_web_controller_kept_but_blocked(installation, runtime):
    runner = await _build_task(installation, [{}], controller="CloudWeb")
    await asyncio.wait_for(runner.run(), timeout=5)
    assert runner.script_config.game_settings.controller_type == "CloudWeb"
    assert "暂不支持" in str(runner.error)
    assert runner.script_info.info.status == "异常"
    assert not runtime.launches
    runtime.start_game.assert_not_awaited()


_WEB_LOGIN_HIT = (
    b'[INF] reco [result={"box":[490,240,100,25],'
    b'"name":"__ScenePrivateCloudWebLoginRequired"}]\n'
)


@pytest.mark.parametrize("name", ["maafw.log", "maa.log"])
def test_cloud_web_login_log_uses_new_complete_success_records(tmp_path, name):
    log_path = tmp_path / name
    log_path.write_bytes(_WEB_LOGIN_HIT)
    reader = CloudWebLoginLog(tmp_path)
    with log_path.open("ab") as log:
        log.write(_WEB_LOGIN_HIT.replace(b"[490,240,100,25]", b"null"))
        log.write(_WEB_LOGIN_HIT[:-1])
        log.flush()
        assert not reader.login_required()
        log.write(b"\n")
    assert reader.login_required()
    assert not reader.login_required()
    log_path.unlink()
    log_path.write_bytes(_WEB_LOGIN_HIT)
    assert reader.login_required()


@pytest.mark.parametrize(
    ("scenario", "routine"),
    [
        ("both", ["ProtocolSpace", "AutoEssence"]),
        ("stock_completed", ["AutoEssence"]),
        ("essence_off", ["ProtocolSpace"]),
        ("native", ["ProtocolSpace", "AutoEssence"]),
        ("essence_retry", ["ProtocolSpace", "AutoEssence"]),
        ("delivery_failure", []),
    ],
)
async def test_stage_queue_keeps_each_task_independent(
    installation, runtime, monkeypatch, scenario, routine
):
    """送货失败阻断日常，已完成的日常节点即使同阶段重试也不再入队。"""
    runner = await _build_task(
        installation,
        [
            {
                "Info": {
                    "SanityStrategy": "Native" if scenario == "native" else "Inventory",
                    "AutoEssenceMode": "Native" if scenario == "native" else "Fixed",
                },
                "Task": {
                    **{f"If{name}": False for name in MAAEND_TASKS},
                    "IfSanity": True,
                    "IfSeizeDeliveryJobs": True,
                    "IfProtocolSpace": True,
                    "IfAutoEssence": scenario != "essence_off",
                    "IfAutoCollect": False,
                    "AutoEssenceSpecifiedLocation": "test_location",
                    "SupplyPlanLimits": '{"material":"10"}',
                    "DailyOnceTasks": '["ProtocolSpace", "AutoEssence"]',
                },
                "Data": {
                    "PeriodTaskRecords": json.dumps(
                        {
                            "daily": {
                                "ProtocolSpace": datetime.now(tz=UTC4).strftime(
                                    "%Y-%m-%d"
                                )
                            }
                        }
                    )
                }
                if scenario == "stock_completed"
                else {},
            }
        ],
    )
    native_path = _write_queue(installation, runner)
    original_native = native_path.read_bytes()

    async def upstream_result(worker, offsets):
        lines = []
        for task in runtime.launches[-1]:
            name = task["taskName"]
            failure = (
                scenario == "delivery_failure" and name == "SeizeDeliveryJobs"
            ) or (
                scenario == "essence_retry"
                and len(runtime.launches) == 2
                and name == "AutoEssence"
            )
            result = "失败" if failure else "完成"
            lines.extend([f"任务开始: {name}\n", f"任务{result}: {name}\n"])
        await worker.check_log(lines, datetime.now().astimezone(), if_stream_end=True)

    monkeypatch.setattr(auto_proxy.AutoProxyTask, "_wait_maaend_stage", upstream_result)
    await asyncio.wait_for(runner.run(), timeout=5)

    expected = [["SeizeDeliveryJobs"]]
    if scenario == "delivery_failure":
        expected.append(["SeizeDeliveryJobs"])
    else:
        expected.append(routine)
    if scenario == "essence_retry":
        expected.append(["AutoEssence"])
    assert [[t["taskName"] for t in queue] for queue in runtime.launches] == expected
    assert runner.script_info.user_list[0].status == (
        "异常" if scenario == "delivery_failure" else "完成"
    )
    if scenario == "native":
        assert [task["optionValues"] for task in runtime.launches[1]] == [
            {"preserved": {"type": "switch", "value": True}},
            {"preserved": {"type": "switch", "value": True}},
        ]
    elif "ProtocolSpace" in routine:
        assert (
            runtime.launches[1][0]["optionValues"]["ProtocolSpaceMode"]["caseName"]
            == "TargetInventory"
        )
    assert native_path.read_bytes() == original_native


@pytest.mark.parametrize(
    ("location", "default_location", "saved_ticket"),
    [
        ("WLSwordVaultDale", "VFTheHub", None),
        ("WLSwordVaultDale", "VFTheHub", True),
        ("WLSwordVaultDale", "VFTheHub", False),
        ("", "VFTheHub", None),
        ("", "WLSwordVaultDale", None),
        ("", "WLSwordVaultDale", True),
        ("", None, None),
    ],
)
async def test_fixed_location_keeps_native_ticket_choice(
    installation, runtime, location, default_location, saved_ticket
):
    tickets = {
        name: f"AutoEssenceUseEngraveTicket_{name}"
        for name in ("VFTheHub", "WLSwordVaultDale")
    }
    ticket = tickets.get(location or default_location)
    runner = await _build_task(
        installation,
        [
            {
                "Info": {"AutoEssenceMode": "Fixed"},
                "Task": {
                    **{f"If{name}": False for name in MAAEND_TASKS},
                    "IfSanity": True,
                    "IfAutoEssence": True,
                    "IfAutoCollect": False,
                    "AutoEssenceMenu": "Location",
                    "AutoEssenceSpecifiedLocation": location,
                },
            }
        ],
    )
    # 3.5 的指定地点使用自己的券开关，未指定时默认开。
    path = installation / "interface.json"
    interface = json.loads(path.read_text())
    interface["import"].append("AutoEssence.json")
    _write_json(path, interface)
    select_location = {
        "type": "select",
        "cases": [{"name": name, "option": [key]} for name, key in tickets.items()],
    }
    if default_location is not None:
        select_location["default_case"] = default_location
    _write_json(
        installation / "AutoEssence.json",
        {
            "option": {
                "AutoEssenceMenu": {"type": "select"},
                "AutoEssenceSelectLocation": select_location,
                **{
                    key: {"type": "switch", "default_case": "Yes"}
                    for key in tickets.values()
                },
            }
        },
    )
    _write_queue(installation, runner, ("AutoEssence",))
    saved = (
        Path("data")
        / runner.script_info.script_id
        / "Default/ConfigFile/mxu-MaaEnd.json"
    )
    queue = json.loads(saved.read_text())
    source = next(
        t for t in queue["instances"][0]["tasks"] if t["taskName"] == "AutoEssence"
    )
    source["optionValues"] = {
        "AutoEssenceMenu": {"type": "select", "caseName": "Random"},
        "AutoEssenceObtainMode": {"type": "select", "caseName": "ObtainScaling2"},
        "AutoEssenceDoOverride": {"type": "switch", "value": False},
    }
    if saved_ticket is not None:
        source["optionValues"][ticket] = {"type": "switch", "value": saved_ticket}
    _write_json(saved, queue)
    await asyncio.wait_for(runner.run(), timeout=5)
    [active] = [
        t for run in runtime.launches for t in run if t["taskName"] == "AutoEssence"
    ]
    options = active["optionValues"]
    if location:
        assert options["AutoEssenceSelectLocation"]["caseName"] == location
    else:
        assert "AutoEssenceSelectLocation" not in options
    assert {key: options[key] for key in tickets.values() if key in options} == (
        {ticket: {"type": "switch", "value": saved_ticket is True}} if ticket else {}
    )
    assert json.loads(saved.read_text()) == queue


@pytest.mark.parametrize(
    "scenario",
    [
        "single_retry",
        "separate_instances",
        "ambiguous_extra",
        "ambiguous_extra_failure",
        "early_eof",
    ],
)
async def test_duplicate_task_terminals_keep_retry_ids(
    installation, runtime, monkeypatch, scenario
):
    """从原生任务队列验证重试终态和同名实例归属，检查下一次真正启用的 ID。"""
    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}])
    _write_queue(installation, runner)
    queue_path = (
        Path("data")
        / runner.script_info.script_id
        / "Default/ConfigFile/mxu-MaaEnd.json"
    )
    queue = json.loads(queue_path.read_text(encoding="utf-8"))
    ids = ["idA"] if scenario == "single_retry" else ["idA", "idB"]
    queue["instances"][0]["tasks"] = [
        {"id": uid, "taskName": "AutoEssence", "enabled": True, "optionValues": {}}
        for uid in ids
    ]
    _write_json(queue_path, queue)
    statuses = []
    queue_log = installation / "debug/2026-12-02-1.log"

    async def upstream_result(worker, offsets):
        first = len(runtime.launches) == 1
        early_eof = first and scenario == "early_eof"
        if first and scenario in {"single_retry", "separate_instances", "early_eof"}:
            results = ["失败", "完成"]
        elif first and scenario == "ambiguous_extra":
            results = ["完成", "失败", "完成"]
        elif first and scenario == "ambiguous_extra_failure":
            results = ["失败", "完成", "失败"]
        else:
            results = ["完成"] * len(runtime.launches[-1])
        lines = [
            line
            for result in results
            for line in ("任务开始: AutoEssence\n", f"任务{result}: AutoEssence\n")
        ]
        if not early_eof:
            queue_log.parent.mkdir(exist_ok=True)
            with queue_log.open("a", encoding="utf-8") as log:
                log.write(
                    "收到 state-changed，已刷新运行时状态, kind: tasks-completed\n"
                )
        stdout = asyncio.StreamReader()
        stdout.feed_data("".join(lines).encode("utf-8"))
        stdout.feed_eof()
        worker.maaend_process_manager.launched_process = SimpleNamespace(
            pid=10, returncode=1 if early_eof else 0, stdout=stdout
        )
        await _WAIT_MAAEND_STAGE(worker, offsets)
        statuses.append(worker.cur_user_log.status)

    monkeypatch.setattr(auto_proxy.AutoProxyTask, "_wait_maaend_stage", upstream_result)
    await asyncio.wait_for(runner.run(), timeout=5)
    expected = [ids]
    if scenario == "separate_instances":
        expected.append(["idA"])
    elif scenario in {"ambiguous_extra", "ambiguous_extra_failure", "early_eof"}:
        expected.append(ids)
    assert [
        [task["id"] for task in attempt] for attempt in runtime.launches
    ] == expected
    assert "MaaEnd 任务执行情况解析失败" not in statuses
    assert runner.script_info.user_list[0].status == "完成"


def _bound_emulator(runner, monkeypatch):
    from auto_mas_core.host import core

    device = DeviceInfo("测试设备", DeviceStatus.ONLINE, "127.0.0.1:5555")
    emulator = SimpleNamespace(open=AsyncMock(return_value=device), close=AsyncMock())
    control = Mock(spec=EmulatorControl)
    control.config = runner._test_game
    control.open = emulator.open
    control.close = emulator.close
    control.device_info = AsyncMock(return_value=device)
    control.resolve_device = Mock(return_value=SimpleNamespace(emulator_type="general"))
    runner.device = DeviceHandle(
        control=control,
        ticket=TRIGGER_TICKET,
        device_uid=next(iter(runner._test_game.devices.keys())),
    )
    monkeypatch.setattr(
        core,
        "MaaFWManager",
        SimpleNamespace(
            convert_adb=AsyncMock(return_value=SimpleNamespace(name=device.title))
        ),
    )
    return emulator


async def test_bound_launcher_skips_native_close_game_task(installation, runtime):
    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}])
    native_path = _write_queue(
        installation, runner, ("ProtocolSpace", "CloseGamePC"), use_native=False
    )
    queue_path = (
        Path("data")
        / runner.script_info.script_id
        / "Default/ConfigFile/mxu-MaaEnd.json"
    )
    native_before = native_path.read_bytes()
    queue_before = queue_path.read_bytes()

    await asyncio.wait_for(runner.run(), timeout=5)

    assert [[task["taskName"] for task in queue] for queue in runtime.launches] == [
        ["ProtocolSpace"]
    ]
    assert runner.script_info.user_list[0].status == "完成"
    # 只停用本轮运行副本，保存的配置保持原样。
    assert native_path.read_bytes() == native_before
    assert queue_path.read_bytes() == queue_before


@pytest.mark.parametrize("controller", ["Win32-Front", "ADB"])
async def test_empty_queue_leaves_game_and_emulator_untouched(
    controller, installation, runtime, monkeypatch
):
    runner = await _build_task(
        installation, [{"Info": {"IfQuickConfig": False}}], controller=controller
    )
    _write_queue(installation, runner, ())
    emulator = _bound_emulator(runner, monkeypatch) if controller == "ADB" else None

    await asyncio.wait_for(runner.run(), timeout=5)

    runtime.start_game.assert_not_awaited()
    runner.device.control.close.assert_not_awaited()
    if emulator is not None:
        emulator.open.assert_not_awaited()
        emulator.close.assert_not_awaited()
    assert runtime.launches == []
    user = runner.script_info.user_list[0]
    assert user.status == "异常"
    assert len(user.logs) == 1
    assert "没有可执行任务" in user.result


@pytest.mark.parametrize(
    ("controller", "package", "tasks"),
    [
        ("ADB", None, ["AndroidOpenGame", "ProtocolSpace"]),
        ("CloudADB", "", ["AndroidOpenGame", "ProtocolSpace"]),
    ],
)
async def test_emulator_closes_instance_on_completion(
    controller, package, tasks, installation, runtime, monkeypatch
):
    runner = await _build_task(
        installation, [{"Info": {"IfQuickConfig": False}}], controller=controller
    )
    _write_queue(installation, runner, ("ProtocolSpace",))
    emulator = _bound_emulator(runner, monkeypatch)

    await asyncio.wait_for(runner.run(), timeout=5)

    emulator.open.assert_awaited_once_with(
        runner.device.device_uid, ticket=runner.device.ticket
    )
    assert runtime.attached_devices == [{"adbDeviceName": "测试设备"}]
    assert runtime.launch_envs == [None]
    assert [[task["taskName"] for task in queue] for queue in runtime.launches] == [
        tasks
    ]
    assert runner.script_info.user_list[0].status == "完成"
    emulator.close.assert_awaited_once()


@pytest.mark.parametrize("env_ready", [True, False])
async def test_mod_avd_uses_own_address_and_adb_port(
    installation, runtime, monkeypatch, env_ready
):
    """宿主 MaaFW 找不到 ModAVD；MaaEnd 按地址连接，并使用 ModAVD 的 ADB 端口。"""
    from auto_mas_core.host import core

    runner = await _build_task(
        installation, [{"Info": {"IfQuickConfig": False}}], controller="ADB"
    )
    _write_queue(installation, runner, ("ProtocolSpace",))
    _bound_emulator(runner, monkeypatch)
    core.MaaFWManager.convert_adb.side_effect = RuntimeError("无法找到指定设备")
    control = runner.device.control
    control.device_info.return_value = DeviceInfo(
        "游戏", DeviceStatus.ONLINE, "127.0.0.1:20011"
    )
    control.resolve_device.return_value = SimpleNamespace(
        emulator_type="avd", native_index="1"
    )
    env = {"ANDROID_ADB_SERVER_PORT": "20049"}
    control.process_env = AsyncMock(
        return_value=env, side_effect=None if env_ready else RuntimeError("端口被占用")
    )

    await asyncio.wait_for(runner.run(), timeout=5)

    user = runner.script_info.user_list[0]
    if env_ready:
        assert runtime.attached_devices == [
            {
                "adbDeviceName": "emu-1-ModAVD",
                "adbDeviceAddress": "127.0.0.1:20011",
            }
        ]
        assert runtime.launch_envs == [env]
        assert user.status == "完成"
    else:
        assert runtime.launches == []
        assert "运行准备失败" in user.result


@pytest.mark.parametrize("mismatch", ["game", "device"])
async def test_reject_mismatched_device_before_launch(installation, runtime, mismatch):
    from uuid import uuid4

    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}])
    _write_queue(installation, runner, ("ProtocolSpace",))
    handle = runner.device
    if mismatch == "game":
        handle.control.config = SimpleNamespace(
            uid=uuid4(), info=handle.control.config.info
        )
    else:
        runner.device = DeviceHandle(
            control=handle.control, ticket=handle.ticket, device_uid=uuid4()
        )
    await asyncio.wait_for(runner.run(), timeout=5)
    runtime.start_game.assert_not_awaited()
    runner.device.control.close.assert_not_awaited()
    assert "不匹配" in str(runner.error)
    assert runner.script_info.info.status == "异常"


@pytest.mark.parametrize("reason", ["", "原设备不可用"])
async def test_missing_account_never_runs_native_launcher(
    installation, runtime, reason
):
    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}])
    _write_queue(installation, runner, ("ProtocolSpace",))
    user = next(runner.script_config.users.values())
    user.selection.game_id = "-"
    user.selection.unavailable_reason = reason
    await user.commit()
    await asyncio.wait_for(runner.run(), timeout=5)
    item = runner.script_info.user_list[0]
    runtime.start_game.assert_not_awaited()
    assert item.status == "异常"
    assert (reason or "账号设置") in item.result
    runner.device.control.close.assert_not_awaited()


async def test_account_selecting_the_script_instance_reuses_its_device(
    installation, runtime, monkeypatch
):
    runner = await _build_task(
        installation, [{"Info": {"IfQuickConfig": False}}], controller="ADB"
    )
    _write_queue(installation, runner, ("ProtocolSpace",))
    emulator = _bound_emulator(runner, monkeypatch)
    user = next(runner.script_config.users.values())
    user.selection.game_id = str(runner.script_config.game.game_id)
    user.selection.device_id = str(runner.device.device_uid)
    await user.commit()
    acquire = AsyncMock()
    monkeypatch.setattr("app.task.user_expander.acquire_configured_device", acquire)

    await asyncio.wait_for(runner.run(), timeout=5)

    acquire.assert_not_awaited()
    emulator.open.assert_awaited_once()
    assert runner.script_info.user_list[0].status == "完成"


async def test_config_error_before_launch_is_not_reported_as_emulator_failure(
    installation, runtime, monkeypatch
):
    runner = await _build_task(
        installation, [{"Info": {"IfQuickConfig": False}}], controller="ADB"
    )
    _write_queue(installation, runner, ("ProtocolSpace",))
    emulator = _bound_emulator(runner, monkeypatch)
    monkeypatch.setattr(
        auto_proxy.AutoProxyTask,
        "set_maaend",
        AsyncMock(side_effect=ValueError("配置损坏")),
    )

    await asyncio.wait_for(runner.run(), timeout=5)

    emulator.open.assert_not_awaited()
    result = runner.script_info.user_list[0].result
    assert "运行准备失败" in result
    assert "模拟器启动失败" not in result


async def test_parent_does_not_close_device_again(installation, runtime):
    runner = await _build_task(
        installation, [{"Info": {"IfQuickConfig": False}}], close=True
    )
    _write_queue(installation, runner, ("ProtocolSpace",))
    await asyncio.wait_for(runner.run(), timeout=5)
    runtime.start_game.assert_awaited_once()
    runner.device.control.close.assert_awaited_once_with(
        runner.device.device_uid, ticket=runner.device.ticket
    )


async def test_trailing_skipped_accounts_still_close_game_once(installation, runtime):
    runner = await _build_task(
        installation,
        [
            {"Info": {"IfQuickConfig": False, "RemainedDay": 1}},
            {"Info": {"IfQuickConfig": False, "Status": False}},
            {"Info": {"IfQuickConfig": False, "RemainedDay": 0}},
        ],
    )
    _write_queue(installation, runner, ("ProtocolSpace",))

    await asyncio.wait_for(runner.run(), timeout=5)

    assert [user.status for user in runner.script_info.user_list] == [
        "完成",
        "跳过",
        "跳过",
    ]
    configs = list(runner.script_config.users.values())
    assert [account.info.remained_day for account in configs] == [0, -1, 0]
    assert runtime.start_game.await_count == 1
    runner.device.control.close.assert_awaited_once()


@pytest.mark.parametrize("stopped", [False, True])
async def test_update_progress_queue_finishes_and_keeps_terminal_result(
    installation, runtime, monkeypatch, stopped
):
    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}])
    _write_queue(installation, runner, ("ProtocolSpace",))
    progress_queued = asyncio.Event()

    async def publish_status(root_path, log_offsets, *, on_status, **kwargs):
        on_status("下载完成")
        on_status("开始应用更新")
        progress_queued.set()
        if stopped:
            await asyncio.Future()
        return None

    monkeypatch.setattr(auto_proxy, "update_maaend_after_stage", publish_status)
    if stopped:
        runner.start()
        try:
            await asyncio.wait_for(progress_queued.wait(), timeout=5)
        finally:
            await asyncio.wait_for(runner.stop(), timeout=5)
    else:
        await asyncio.wait_for(runner.run(), timeout=5)

    user = runner.script_info.user_list[0]
    (update_log,) = (
        record for record in user.logs.values() if record.phase == "Update"
    )
    assert update_log.content == ["下载完成\n", "开始应用更新\n"]
    assert update_log.status == ("MaaEnd 更新被中止" if stopped else "跳过更新")
    assert user.status == ("已取消" if stopped else "完成")


@pytest.mark.parametrize(
    ("case", "policy"),
    [
        ("full_with_later", "仅失败时"),
        ("full_single", "仅失败时"),
        ("full_single", "任何时刻"),
        ("full_single", "不推送"),
        ("partial_failure", "仅失败时"),
        ("ordinary", "仅失败时"),
        ("ordinary", "任何时刻"),
        ("update_cancel", "仅失败时"),
    ],
)
async def test_update_failure_reports_account_tasks_and_blocked_accounts(
    installation, runtime, monkeypatch, case, policy
):
    from app.core import Config
    from app.core.notify.content import render_for_target
    from app.execution_session.rpc_bridge import pack_payload, unpack_payload
    from app.models.config.queue import Webhook
    from app.models.config.setting import GlobalConfig
    from app.models.notification.channel import DispatchResult

    from auto_mas_maaend_adapter import update_takeover

    root = installation
    setting = GlobalConfig.build(
        payload={
            "Notify": {
                "SendTaskResultTime": policy,
                "IfSendStatistic": False,
                "IfPushPlyer": True,
            }
        }
    )
    await setting.activate()
    webhook_uid = setting.Notify_CustomWebhooks.add(
        Webhook,
        payload={
            "Info": {"Name": "fixture-report"},
            "Data": {
                "Url": "https://fixture.invalid/never-send",
                "Template": '{"title": "{title}", "content": "{content}"}',
            },
        },
    )
    await setting.Notify_CustomWebhooks.commit()
    monkeypatch.setattr(Config, "setting", setting)

    active = {"Info": {"IfQuickConfig": False, "RemainedDay": 2}}
    accounts = (
        [
            {"Info": {"IfQuickConfig": False, "Status": False}},
            active,
            active,
        ]
        if case == "full_with_later"
        else [active, active]
        if case == "update_cancel"
        else [active]
    )
    runner = await _build_task(root, accounts)
    _write_queue(root, runner, ("AutoEssence",))

    sent, reports = [], []
    real_push = type(expander.Notify).push_proxy_result.__get__(expander.Notify)

    async def send_payload(payload, targets, **kwargs):
        sent.append((payload, tuple(targets)))
        return DispatchResult()

    async def observe_report(**kwargs):
        reports.append(kwargs["report"])
        return await real_push(**kwargs)

    # Keep actual notification policy, payload construction and selection;
    # substitute only the last transport. The fixture's local toast is fake.
    monkeypatch.setattr(expander.Notify, "dispatch", send_payload)
    monkeypatch.setattr(expander.Notify, "push_proxy_result", observe_report)
    monkeypatch.setattr(expander.Publisher, "send", AsyncMock())
    monkeypatch.setattr(
        auto_proxy,
        "update_maaend_after_stage",
        update_takeover.update_maaend_after_stage,
    )
    loop = asyncio.get_running_loop()
    waiting = asyncio.Event()
    state = {}

    def running_mxu(executable):
        if case == "update_cancel":
            loop.call_soon_threadsafe(waiting.set)
            return [state["process"]]
        return []

    monkeypatch.setattr(update_takeover, "_find_executable_processes", running_mxu)
    monkeypatch.setattr(
        update_takeover,
        "_run_update_session",
        AsyncMock(side_effect=AssertionError("no actual update process")),
    )

    async def stage(worker, offsets):
        process = SimpleNamespace(
            pid=10,
            returncode=None if case == "update_cancel" else 0,
            stdout=asyncio.StreamReader(),
        )
        manager = worker.maaend_process_manager
        manager.launched_process = process
        state["process"] = process

        async def stop_process():
            process.returncode = -1

        manager.kill.side_effect = stop_process
        for task in runtime.launches[-1]:
            name = task["taskName"]
            status = "失败" if case == "partial_failure" else "完成"
            process.stdout.feed_data(
                f"任务开始: {name}\n任务{status}: {name}\n".encode()
            )
        process.stdout.feed_eof()

        if case != "ordinary":
            log = root / "debug/2026-12-09-1.log"
            log.parent.mkdir(exist_ok=True)
            lines = [
                "2026-12-09 04:59:29 INFO [App] 已保存待安装更新信息: v3.5.0-beta.4",
                "2026-12-09 05:36:58 INFO [App] 开始安装更新: MaaEnd.zip",
            ]
            if case != "update_cancel":
                lines.append(
                    "2026-12-09 05:37:20 ERROR [App] 更新安装失败: fixture permission denied"
                )
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")

        await _WAIT_MAAEND_STAGE(worker, offsets)

    monkeypatch.setattr(auto_proxy.AutoProxyTask, "_wait_maaend_stage", stage)
    if case == "update_cancel":
        runner.start()
        try:
            await asyncio.wait_for(waiting.wait(), timeout=5)
        finally:
            await asyncio.wait_for(runner.stop(), timeout=5)
    else:
        await asyncio.wait_for(runner.run(), timeout=10)

    assert len(runtime.launches) == 1
    users = runner.script_info.user_list
    first_index = 1 if case == "full_with_later" else 0
    first = users[first_index]
    config = list(runner.script_config.users.values())[first_index]
    history = [call.args[0] for call in History.record.await_args_list]
    if case in ("full_single", "full_with_later"):
        # Account game result is complete in reports, but full workflow and
        # scheduling counters keep their original failure/rollback semantics.
        assert first.status == "异常"
        assert config.data.proxy_times == 0
        assert config.data.last_proxy_status == "失败"
        assert config.info.remained_day == 2
        assert "游戏任务已完成" in first.result
        assert "MXU 日志报告安装失败" in first.result
        assert "游戏任务已完成" in runner.script_info.result
        assert runner.script_info.status == "异常"
        assert "安装状态未确认" in str(runner.error)
        assert any(r.status == "success" for r in history)
        assert any(r.status == "error" and "更新" in r.message for r in history)
        if case == "full_with_later":
            assert users[0].status == "跳过"
            assert "用户已禁用" in users[0].result
            assert users[2].status == "跳过"
            assert "安装状态未确认" in users[2].result
            assert "未执行" in users[2].result
            assert (reports[0].completed_count, reports[0].uncompleted_count) == (1, 1)
            assert len(sent) == 1
            assert "游戏任务已完成" in sent[0][0].text
            assert "安装状态未确认" in sent[0][0].text
        else:
            # The actual transport must receive exactly one error notification
            # in both sending modes, with true 1/0 account counts.
            assert not reports
            assert len(sent) == int(policy != "不推送")
            if sent:
                payload = sent[0][0]
                assert "更新失败" in payload.title
                assert "游戏任务已完成" in payload.text
                assert "已完成用户数：1" in payload.text
                assert "未完成用户数：0" in payload.text
                assert "更新失败" in payload.summary.title
                assert payload.summary.text == "已完成用户数：1，未完成用户数：0"
                # dev6 uses this actual serialization between the plugin and
                # host. Exercise deferred HTML + summary + full text.
                payload = unpack_payload(pack_payload(payload))
                assert "MaaEnd 更新失败" in payload.html
                assert "账号游戏任务已完成" in payload.html
                assert "MXU 日志报告安装失败" in payload.html
                targets = sent[0][1]
                assert len(targets) == 1
                channel_targets = [t for _, t in targets[0].channels]
                webhook_target = next(
                    t for t in channel_targets if t.id.endswith(str(webhook_uid))
                )
                rendered = render_for_target(
                    payload,
                    webhook_target.capabilities,
                    summary_policy=webhook_target.summary_policy,
                    use_summary_title=webhook_target.use_summary_title,
                )
                assert rendered.format == "text"
                assert "更新失败" in rendered.title
                assert "MXU 日志报告安装失败" in rendered.content
                assert "已完成用户数：1，未完成用户数：0" in rendered.content
                system_target = next(t for t in channel_targets if t.is_local)
                compact = render_for_target(
                    payload,
                    system_target.capabilities,
                    summary_policy=system_target.summary_policy,
                    use_summary_title=system_target.use_summary_title,
                )
                assert "更新失败" in compact.title
                assert "已完成用户数：1，未完成用户数：0" in compact.content
    elif case == "partial_failure":
        assert first.status == "异常"
        assert config.data.proxy_times == 0
        assert "游戏任务已完成" not in first.result
        assert "MXU 日志报告安装失败" in first.result
        assert (reports[0].completed_count, reports[0].uncompleted_count) == (0, 1)
        assert len(sent) == 1
    elif case == "ordinary":
        assert first.status == "完成"
        assert config.data.proxy_times == 1
        assert runner.error is None
        assert (reports[0].completed_count, reports[0].uncompleted_count) == (1, 0)
        assert len(sent) == int(policy == "任何时刻")
    else:
        assert first.status == "已取消"
        assert config.data.proxy_times == 0
        assert "MaaEnd 更新被中止" in first.result
        assert "游戏任务已完成" not in first.result
        assert "安装状态未确认" not in users[1].result


@pytest.mark.parametrize("failure", ["swapped_install", "invalid_interface"])
async def test_recovery_restores_install_and_previous_native_queue_before_check(
    installation, runtime, failure
):
    runner = await _build_task(
        installation, [{"Info": {"IfQuickConfig": False, "Base": "native"}}]
    )
    native_path = _write_queue(
        installation, runner, ("ProtocolSpace",), use_native=True
    )
    original_config = native_path.read_bytes()
    script_id = runner.script_info.script_id
    snapshot = Path("data") / script_id / "Temp"
    assert commit_native_config_snapshot(
        snapshot, native_path.parent, script_id=script_id
    )
    _write_json(native_path, {"injected": True})
    mark_native_config_injected(snapshot, native_path.parent, script_id=script_id)

    interface = installation / "interface.json"
    original_interface = interface.read_bytes()
    workspace = script_install.workspace(installation)
    if failure == "swapped_install":
        journal = workspace / "transaction.json"
        _write_json(
            journal,
            {
                "root": str(installation.resolve()),
                "files": {},
                "original_files": script_install.tree_hashes(installation, Event()),
            },
        )
        installation.rename(workspace / "previous")
    else:
        journal = workspace / "runtime-interface.json"
        _write_json(
            journal,
            {
                "original": base64.b64encode(original_interface).decode(),
                "injected": base64.b64encode(b"{}").decode(),
            },
        )
        interface.write_bytes(b"{}")

    await asyncio.wait_for(runner.run(), timeout=5)

    assert (installation / "MaaEnd.exe").is_file()
    assert interface.read_bytes() == original_interface
    assert native_path.read_bytes() == original_config
    assert not journal.exists()
    assert [[task["taskName"] for task in queue] for queue in runtime.launches] == [
        ["ProtocolSpace"]
    ]
    assert runner.script_info.user_list[0].status == "完成"


async def test_all_users_in_maintenance_leave_installation_untouched(
    installation, runtime, monkeypatch
):
    runner = await _build_task(
        installation,
        [{"Info": {"RemainedDay": 1}}, {"Info": {"RemainedDay": 0}}],
        takeover=True,
    )
    # 待恢复的记录无法解析。进入安装恢复会报错，只有在维护检查提前返回时才能保留。
    journal = script_install.workspace(installation) / "runtime-interface.json"
    _write_json(journal, {"interrupted": True})
    before = journal.read_bytes()
    notice = AsyncMock()
    monkeypatch.setattr(expander, "push_maintenance_notice", notice)
    now = datetime.now().astimezone()
    window = MaintenanceWindow(now - timedelta(hours=1), now + timedelta(hours=1))
    monkeypatch.setattr(
        expander.GameMaintenance, "get_active", AsyncMock(return_value=window)
    )

    runner.device.control.can_update_game = lambda uid: True
    runner.device.control.update_game = AsyncMock(return_value="ready")
    monkeypatch.setattr(
        expander.script_update, "check_update", AsyncMock(return_value="无需更新")
    )
    await _prefetch(runner, monkeypatch)
    await asyncio.wait_for(runner.run(), timeout=5)
    runner.device.control.update_game.assert_not_awaited()

    assert runner.script_info.status == "跳过"
    maintained, expired = runner.script_info.user_list
    assert (maintained.status, expired.status) == ("跳过", "跳过")
    assert "游戏维护中" in maintained.result
    assert "剩余天数不足" in expired.result
    assert journal.read_bytes() == before
    runtime.start_game.assert_not_awaited()
    runner.device.control.close.assert_not_awaited()
    notice.assert_awaited_once()


async def test_check_keeps_run_date_when_routes_are_reloaded(installation, monkeypatch):
    runner = await _build_task(installation, [{"Task": {"IfAutoCollect": True}}])
    _write_queue(installation, runner)
    account = next(runner.script_config.users.values())
    worker = runner.build_worker(
        runner.script_info.user_list[0], account, device=runner.device
    )
    start = datetime(2026, 12, 18, 23, 59, tzinfo=UTC4)
    account.data.last_proxy_date = start - timedelta(days=1)
    clock = Mock(wraps=datetime)
    clock.now.return_value = start
    monkeypatch.setattr(auto_proxy, "datetime", clock)
    routes = ["Route1", "Route2", "Route3"]
    group = {
        "value": "routes",
        "configKey": "AutoCollectRoutes",
        "options": [{"value": route} for route in routes],
        "defaultCases": routes,
    }
    monkeypatch.setattr(
        auto_proxy,
        "get_loaded_maaend_options",
        lambda _: {"autoCollectGroups": [group]},
    )

    assert await worker.check() is None
    assert worker._plan_run_at == worker.auto_collect_run_at == start
    initial_routes = worker.auto_collect_routes
    clock.now.return_value = start + timedelta(minutes=2)
    worker._prepare_auto_collect_routes()
    assert worker.auto_collect_routes == initial_routes
    assert worker.auto_collect_run_at == account.data.last_proxy_date == start
    assert worker.curdate == "2026-12-18"


def test_inventory_ignores_only_zero_unknown_targets(installation):
    loader = MaaEndResourceLoader.get_loaded(installation)
    loader.get_options()
    task = {}
    limits = {"material": "10", "新材料": "0"}
    loader.write_inventory_options(
        task, json.dumps(limits), "ObtainScaling2", use_medication=False
    )
    assert task["optionValues"]["SupplyPlanLimits"]["values"] == {"material": "10"}

    limits["新材料"] = "1"
    with pytest.raises(ValueError, match="新材料"):
        loader.write_inventory_options(
            task, json.dumps(limits), "ObtainScaling2", use_medication=False
        )


async def test_check_snapshots_day_overrides_without_saving_them(
    installation, monkeypatch
):
    plans = ConfigCollection.build([MaaEndPlanConfig])
    monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
    monkeypatch.setitem(MaaEndUserConfig.related_config, "PlanConfig", plans)
    await plans.activate()
    overrides = {
        "IfAutoCollect": False,
        "IfProtocolSpace": False,
        "sanity_strategy": "Native",
        "DailyOnceTasks": "[]",
    }
    uid = plans.add(MaaEndPlanConfig, payload={"ALL": {"Overrides": overrides}})
    await plans.commit()
    runner = await _build_task(installation, [{"info": {"task_plan": str(uid)}}])
    _write_queue(installation, runner)
    account = next(runner.script_config.users.values())
    worker = runner.build_worker(
        runner.script_info.user_list[0], account, device=runner.device
    )
    assert worker.effective_task.if_protocol_space
    before = account.task.model_dump(), account.info.model_dump()
    assert await worker.check() is None
    assert not worker._quick_sanity_task_enabled("ProtocolSpace")
    assert worker.effective_sanity_strategy == "Native"
    assert worker.effective_task.daily_once_tasks == "[]"
    await account.commit()
    assert (account.task.model_dump(), account.info.model_dump()) == before


async def _independent_device(root):
    games = config_manager.get_collection("games")
    folder = root / "B"
    folder.mkdir(exist_ok=True)
    exe, launcher = folder / "Endfield.exe", folder / "Launcher.exe"
    exe.touch()
    launcher.touch()
    uid = games.add(
        BoundaryGame,
        payload={
            "info": {"type": "client", "path": str(exe), "launch_path": str(launcher)}
        },
    )
    await games.commit()
    game = games[uid]
    device_uid = game.devices.add(GameDeviceEntry)
    await game.devices.commit()
    control = Mock(spec=GameControl)
    control.config = game
    control.is_running = AsyncMock(return_value=True)
    independent = DeviceHandle(
        control=control, ticket=TRIGGER_TICKET, device_uid=device_uid
    )
    return independent


async def test_unbound_script_never_runs_native_launcher(installation, runtime):
    runner = await _build_task(installation, [{}])
    _write_queue(installation, runner, ("ProtocolSpace",))
    runner.script_config.selection.game_id = "-"
    runner.script_config.selection.device_id = "-"
    await runner.script_config.commit()
    runner.device = None
    await asyncio.wait_for(runner.run(), timeout=5)
    assert runner.script_info.user_list[0].status == "异常"
    assert "继承托管" in runner.script_info.user_list[0].result
    assert not runtime.launches
    runtime.start_game.assert_not_awaited()


@pytest.mark.parametrize(
    "case",
    [
        "ordinary",
        "install_success",
        "install_failure",
        "install_timeout",
        "install_cancel",
        "download",
        "old",
    ],
)
async def test_queue_end_preserves_active_mxu_install(
    installation, runtime, monkeypatch, case
):
    from auto_mas_maaend_adapter import update_takeover

    root = installation
    interface_path = root / "interface.json"
    interface = json.loads(interface_path.read_text(encoding="utf-8"))
    interface["version"] = "v3.5.0-beta.3"
    _write_json(interface_path, interface)
    runner = await _build_task(
        root, [{"Info": {"IfQuickConfig": False}} for _ in range(2)]
    )
    _write_queue(root, runner, ("AutoEssence",))
    if case == "old":
        # A prior installation-start line is outside the current offset.
        old_log = root / "debug" / "2026-12-08-1.log"
        old_log.parent.mkdir(exist_ok=True)
        old_log.write_text(
            "2026-12-08 05:36:58 INFO [App] 开始安装更新: old.zip\n", encoding="utf-8"
        )
    events = []
    state = {"process": None, "installing": False}
    loop = asyncio.get_running_loop()
    install_observed = asyncio.Event()

    def complete_install():
        assert state["process"].returncode is None
        if case == "install_success":
            interface["version"] = "v3.5.0-beta.4"
            _write_json(interface_path, interface)
            result = "更新安装完成"
            events.append("install_complete")
        else:
            result = "更新安装失败: fixture permission denied"
            events.append("install_failure")
        with state["log"].open("a", encoding="utf-8") as log:
            log.write(f"2026-12-09 05:37:20 INFO [App] {result}\n")
        state["installing"] = False
        state["process"].returncode = 0
        state["process"].stdout.feed_eof()

    def running_mxu(executable):
        process = state["process"]
        if process is not None and process.returncode is None:
            if state["installing"]:
                events.append("observe_installing")
                loop.call_soon_threadsafe(install_observed.set)
                if case not in ("install_timeout", "install_cancel"):
                    loop.call_soon_threadsafe(complete_install)
            return [process]
        return []

    async def interrupted_update_session(**kwargs):
        events.append("replacement_update")
        raise update_takeover.MaaEndUpdateError("MXU 日志报告更新失败")

    monkeypatch.setattr(update_takeover, "_find_executable_processes", running_mxu)
    if case == "install_timeout":
        monkeypatch.setattr(update_takeover, "_UPDATE_SESSION_TIMEOUT", 0.05)
    monkeypatch.setattr(
        update_takeover, "_run_update_session", interrupted_update_session
    )
    monkeypatch.setattr(
        auto_proxy,
        "update_maaend_after_stage",
        update_takeover.update_maaend_after_stage,
    )

    async def stage_with_mxu_log(worker, offsets):
        manager = worker.maaend_process_manager
        process = SimpleNamespace(
            returncode=None, stdout=asyncio.StreamReader(), pid=10
        )
        manager.launched_process = process
        state["process"] = process
        first = len(runtime.launches) == 1
        state["installing"] = case.startswith("install_") and first
        state["log"] = root / "debug" / f"2026-12-09-{len(runtime.launches)}.log"
        state["log"].parent.mkdir(exist_ok=True)
        records = [
            "2026-12-09 05:36:53 INFO [App] 收到 state-changed，已刷新运行时状态, kind: tasks-completed"
        ]
        if state["installing"]:
            records[:0] = [
                "2026-12-09 04:59:29 INFO [App] 已保存待安装更新信息: v3.5.0-beta.4",
                "2026-12-09 05:36:58 INFO [App] 开始安装更新: MaaEnd.zip",
            ]
        elif case == "download" and first:
            records[:0] = ["2026-12-09 04:59:22 INFO [App] 开始下载更新: MaaEnd.zip"]
        state["log"].write_text("\n".join(records) + "\n", encoding="utf-8")
        for task in runtime.launches[-1]:
            name = task["taskName"]
            process.stdout.feed_data(f"任务开始: {name}\n任务完成: {name}\n".encode())

        async def kill():
            if process.returncode is None:
                events.append(
                    "killed_installing" if state["installing"] else "killed_hung"
                )
                process.returncode = -1
                process.stdout.feed_eof()

        manager.kill.side_effect = kill
        await _WAIT_MAAEND_STAGE(worker, offsets)

    monkeypatch.setattr(
        auto_proxy.AutoProxyTask, "_wait_maaend_stage", stage_with_mxu_log
    )
    if case == "install_cancel":
        runner.start()
        try:
            await asyncio.wait_for(install_observed.wait(), timeout=10)
        finally:
            await asyncio.wait_for(runner.stop(), timeout=5)
    else:
        await asyncio.wait_for(runner.run(), timeout=15)

    assert "replacement_update" not in events, events
    users = runner.script_info.user_list
    if case == "install_cancel":
        assert len(runtime.launches) == 1
        assert users[0].status == "已取消"
        assert users[1].status != "完成"
        (update_log,) = [
            record for record in users[0].logs.values() if record.phase == "Update"
        ]
        assert update_log.status == "MaaEnd 更新被中止"
        assert events[-1] == "killed_installing", events
        assert events[:-1] and set(events[:-1]) == {"observe_installing"}, events
    elif case in ("install_failure", "install_timeout"):
        assert len(runtime.launches) == 1
        assert users[0].status == "异常"
        assert users[1].status != "完成"
        assert "安装状态未确认" in str(runner.error)
        (update_log,) = [
            record for record in users[0].logs.values() if record.phase == "Update"
        ]
        assert "MaaEnd 更新失败" in update_log.status
        if case == "install_failure":
            assert events == ["observe_installing", "install_failure"], events
            assert "MXU 日志报告安装失败" in update_log.status
        else:
            assert events[-1] == "killed_installing", events
            assert events[:-1] and set(events[:-1]) == {"observe_installing"}, events
            assert "等待 MaaEnd 原进程完成安装超时" in update_log.status
    else:
        assert len(runtime.launches) == 2
        assert [user.status for user in users] == ["完成", "完成"]
        if case == "install_success":
            assert events == [
                "observe_installing",
                "install_complete",
                "killed_hung",
            ], events
        else:
            assert events == ["killed_hung", "killed_hung"], events


@pytest.mark.parametrize(
    ("controller", "method", "next_tasks", "closes"),
    [
        ("Win32-Front", "NoAction", [], 1),
        ("Win32-Front", "ExitGame", [], 2),
        ("ADB", "NoAction", [], 1),
        ("ADB", "ExitGame", ["CloseGame", "AndroidOpenGame"], 1),
        ("CloudADB", "ExitGame", ["CloseGame", "AndroidOpenGame"], 1),
        ("ADB", "ExitEmulator", ["AndroidOpenGame"], 2),
    ],
)
async def test_two_accounts_transition(
    installation, runtime, monkeypatch, controller, method, next_tasks, closes
):
    account = {"Info": {"IfQuickConfig": False}}
    runner = await _build_task(
        installation,
        [account, {"Info": {"Status": False}}, account],
        controller=controller,
    )
    runner.script_config.run.account_transition_method = method
    await runner.script_config.commit()
    if controller != "Win32-Front":
        _bound_emulator(runner, monkeypatch)
    _write_queue(installation, runner, ("ProtocolSpace",))
    await asyncio.wait_for(runner.run(), timeout=8)
    assert [u.status for u in runner.script_info.user_list] == ["完成", "跳过", "完成"]
    assert [[t["taskName"] for t in q] for q in runtime.launches] == [
        (["AndroidOpenGame"] if controller != "Win32-Front" else [])
        + ["ProtocolSpace"],
        next_tasks + ["ProtocolSpace"],
    ]
    assert runner.device.control.close.await_count == closes


@pytest.mark.parametrize("close", [False, True])
@pytest.mark.parametrize("controller", ["Win32-Front", "ADB"])
async def test_manual_stop_during_run(
    installation, runtime, monkeypatch, close, controller
):
    runner = await _build_task(
        installation,
        [{"Info": {"IfQuickConfig": False}}],
        controller=controller,
        close=close,
    )
    if controller == "ADB":
        _bound_emulator(runner, monkeypatch)
    _write_queue(installation, runner, ("ProtocolSpace",))
    started = asyncio.Event()

    async def wait_for_stop(worker, offsets):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(auto_proxy.AutoProxyTask, "_wait_maaend_stage", wait_for_stop)
    task = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert runner.device.control.close.await_count == int(close)


@pytest.mark.parametrize(
    ("channel", "legacy_server", "expected"),
    [("Bilibili", "官服", "完成"), ("CN", "国际服", "跳过")],
)
async def test_first_session_dispatch_checks_mounted_game_maintenance(
    installation, runtime, monkeypatch, channel, legacy_server, expected
):
    from app.core import GameManager
    from app.task import user_expander

    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}])
    _write_queue(installation, runner, ("ProtocolSpace",))
    independent = await _independent_device(installation)
    game = independent.control.config
    game.info.channel = channel
    await game.commit()
    entry = next(iter(runner.script_config.users.values()))
    entry.info.server = legacy_server
    # 分身初始只挂载托管实例，独立账号的引用在申请设备期间由宿主还原。
    entry.selection.game_id = "-"
    entry.selection.device_id = "-"
    await entry.commit()

    @asynccontextmanager
    async def mount(user):
        entry.selection.game_id = game.uid
        entry.selection.device_id = independent.device_uid
        await entry.commit()
        yield game.uid, independent.device_uid

    runner.account_game_scope = mount
    acquire = AsyncMock(return_value=(independent.ticket, independent))
    monkeypatch.setattr(user_expander, "acquire_configured_device", acquire)
    monkeypatch.setattr(GameManager, "unsubscribe", AsyncMock())
    monkeypatch.setattr(expander, "push_maintenance_notice", AsyncMock())
    now = datetime.now().astimezone()
    window = MaintenanceWindow(now - timedelta(hours=1), now + timedelta(hours=1))
    lookup = AsyncMock(return_value=window)
    monkeypatch.setattr(expander.GameMaintenance, "get_active", lookup)
    await asyncio.wait_for(runner.run(), timeout=8)
    assert [user.status for user in runner.script_info.user_list] == [expected]
    acquire.assert_awaited_once()
    assert lookup.await_count == int(channel == "CN")


async def test_session_rechecks_maintenance_after_reacquiring_independent_game(
    installation, runtime, monkeypatch
):
    from app.core import GameManager
    from app.task import user_expander

    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}] * 3)
    _write_queue(installation, runner, ("ProtocolSpace",))
    runner._test_game.info.channel = "Bilibili"
    await runner._test_game.commit()
    independent = await _independent_device(installation)
    game = independent.control.config
    first, _, last = runner.script_config.users.values()
    first.selection.game_id = "-"
    first.selection.device_id = "-"
    await first.commit()
    last.selection.game_id = game.uid
    last.selection.device_id = independent.device_uid
    await last.commit()
    # 实例仍在分身配置里。中间账号归还独立设备后，只有再申请才有权确认其类型。
    leased = False

    def game_type(entry):
        if entry is game and not leased:
            return None
        return "hypergryph_launcher"

    @asynccontextmanager
    async def mount(user):
        nonlocal leased
        leased = True
        if user.info.user_id == str(first.uid):
            first.selection.game_id = game.uid
            first.selection.device_id = independent.device_uid
            await first.commit()
        try:
            if user.info.user_id in (str(first.uid), str(last.uid)):
                yield game.uid, independent.device_uid
            else:
                yield runner._test_game.uid, runner.script_config.selection.device_id
        finally:
            leased = False

    runner.account_game_scope = mount
    monkeypatch.setattr(GameManager, "game_type_key", game_type)
    monkeypatch.setattr(
        user_expander,
        "acquire_configured_device",
        AsyncMock(return_value=(independent.ticket, independent)),
    )
    monkeypatch.setattr(GameManager, "unsubscribe", AsyncMock())
    monkeypatch.setattr(expander, "push_maintenance_notice", AsyncMock())
    now = datetime.now().astimezone()
    window = MaintenanceWindow(now - timedelta(hours=1), now + timedelta(hours=1))
    monkeypatch.setattr(
        expander.GameMaintenance, "get_active", AsyncMock(return_value=window)
    )
    await asyncio.wait_for(runner.run(), timeout=8)
    assert [user.status for user in runner.script_info.user_list] == [
        "跳过",
        "完成",
        "跳过",
    ]
    assert len(runtime.launches) == 1


@pytest.mark.parametrize("skip_middle", [False, True])
async def test_direct_independent_device_then_parent(
    installation, runtime, monkeypatch, skip_middle
):
    from app.core import GameManager
    from app.task import user_expander

    account = {"Info": {"IfQuickConfig": False}}
    runner = await _build_task(installation, [account] * 4)
    runner.script_config.run.account_transition_method = "NoAction"
    await runner.script_config.commit()
    _write_queue(installation, runner, ("ProtocolSpace",))
    independent = await _independent_device(installation)
    independent.control.config.info.channel = "Bilibili"
    await independent.control.config.commit()
    for index, entry in enumerate(runner.script_config.users.values()):
        if index in (0, 2):
            entry.selection.game_id = independent.control.config.uid
            entry.selection.device_id = independent.device_uid
        if index == 1 and skip_middle:
            entry.selection.game_id = "-"
        await entry.commit()
        # 旧账号都保留默认的“官服”，绑定 B 服实例的账号不受官服维护影响。
        if index in (0, 2):
            assert runner.maintenance_game(entry) is None
        elif entry.game.game_id == "@parent":
            assert runner.maintenance_game(entry) == "endfield"
    events = []
    independent.control.close.side_effect = lambda *a, **k: events.append("close")
    runner.device.control.close.side_effect = lambda *a, **k: events.append("parent")
    acquire = AsyncMock(return_value=(independent.ticket, independent))
    release = AsyncMock(side_effect=lambda *a, **k: events.append("release"))
    monkeypatch.setattr(user_expander, "acquire_configured_device", acquire)
    monkeypatch.setattr(GameManager, "unsubscribe", release)
    await asyncio.wait_for(runner.run(), timeout=8)
    assert [u.status for u in runner.script_info.user_list] == [
        "完成",
        "异常" if skip_middle else "完成",
        "完成",
        "完成",
    ]
    expected = 1 if skip_middle else 2
    assert acquire.await_count == release.await_count == expected
    assert events == ["close", "release", "parent"] * expected


async def _prefetch(runner, monkeypatch, *, during_subscription=None):
    """运行插件登记的同一入口，先查下载，再在托管锁内复查。"""
    from app.core import Config, GameManager
    from app.models.task import current_task_info

    from auto_mas_maaend_adapter.plugin import Plugin

    task, config, game = runner.task_info, runner.script_config, runner._test_game
    monkeypatch.setattr(Config, "GameConfig", config_manager.get_collection("games"))
    monkeypatch.setattr(Config, "ScriptConfig", {config.uid: config})

    class Control(BoundaryControl):
        async def _on_device_subscribed(self, device_uid, expect):
            assert config.is_locked
            if during_subscription is not None:
                await during_subscription()

    control = GameManager.create_control(config=game, control_class=Control)
    control.can_update_game = lambda uid: True
    control.update_game = runner.device.control.update_game
    check = Plugin.decl.prefetch_check
    token = current_task_info.set(task)
    try:
        await check(config)
        control.update_game.assert_not_awaited()
        await task.set_current_index(0)
        ticket = await config.lock_x(cascade=False)
        try:
            await check(config)
        finally:
            await config.unlock(ticket)
    finally:
        current_task_info.reset(token)
    assert not game.is_locked and control.device_usage(runner.device.device_uid) is None


async def test_default_update_failure_only_blocks_matching_accounts(
    installation, runtime, monkeypatch
):
    from app.core import GameManager
    from app.task import user_expander

    account = {"Info": {"IfQuickConfig": False}}
    runner = await _build_task(installation, [account] * 3)
    _write_queue(installation, runner, ("ProtocolSpace",))
    independent = await _independent_device(installation)
    independent.control.config.info.channel = "Bilibili"
    await independent.control.config.commit()
    second = list(runner.script_config.users.values())[1]
    second.selection.game_id = independent.control.config.uid
    second.selection.device_id = independent.device_uid
    await second.commit()
    acquire = AsyncMock(return_value=(independent.ticket, independent))
    monkeypatch.setattr(user_expander, "acquire_configured_device", acquire)
    parent_update = AsyncMock(side_effect=TimeoutError("下载超时"))
    runner.device.control.can_update_game = lambda uid: True
    independent.control.can_update_game = lambda uid: True
    runner.device.control.update_game = parent_update
    independent.control.update_game = AsyncMock(return_value="ready")
    await _prefetch(runner, monkeypatch)
    parent_update.assert_awaited_once()
    monkeypatch.setattr(GameManager, "unsubscribe", AsyncMock())
    await asyncio.wait_for(runner.run(), timeout=8)
    assert [u.status for u in runner.script_info.user_list] == ["异常", "完成", "异常"]
    parent_update.assert_awaited_once()
    assert parent_update.await_args.args == (runner.device.device_uid,)
    independent.control.update_game.assert_awaited_once_with(
        independent.device_uid, ticket=independent.ticket
    )
    assert len(runtime.launches) == 1


@pytest.mark.parametrize(
    "case", ["limit", "yesterday", "direct", "daily", "rebound", "no_path"]
)
async def test_prefetch_respects_daily_admission_before_borrowing_device(
    installation, runtime, monkeypatch, case
):
    runner = await _build_task(installation, [{}])
    config, script = runner.script_config, runner.script_info
    account = runner.resolve_user(script.user_list[0])
    now = datetime.now(tz=UTC4)
    monkeypatch.setattr(
        TaskItem, "is_queue_task", property(lambda task: case != "direct")
    )
    config.run.proxy_times_limit = 1
    if case == "no_path":
        config.info.path = None
    account.data.proxy_times = 0 if case in {"daily", "rebound", "no_path"} else 1
    account.data.last_proxy_date = now - timedelta(days=int(case == "yesterday"))
    if case == "daily":
        account.info.if_quick_config = True
        account.data.period_task_records = json.dumps(
            {"daily": {"ProtocolSpace": now.date().isoformat()}}
        )
    await config.commit()
    await account.commit()
    before = account.data.model_dump()

    async def rebind():
        independent = await _independent_device(installation)
        account.selection.game_id = independent.control.config.uid
        account.selection.device_id = independent.device_uid
        await account.commit()

    runner.device.control.update_game = AsyncMock(return_value="ready")
    await _prefetch(
        runner, monkeypatch, during_subscription=rebind if case == "rebound" else None
    )
    if case in {"limit", "daily", "no_path", "rebound"}:
        runner.device.control.update_game.assert_not_awaited()
    else:
        runner.device.control.update_game.assert_awaited_once()
    assert account.data.model_dump() == before


async def test_cancel_preparation_releases_temporary_subscription(
    installation, monkeypatch
):
    monkeypatch.setattr(
        expander.GameMaintenance, "get_active", AsyncMock(return_value=None)
    )
    runner = await _build_task(installation, [{}])
    started = asyncio.Event()

    async def update(uid, *, ticket):
        started.set()
        await asyncio.Event().wait()

    runner.device.control.update_game = AsyncMock(side_effect=update)
    task = asyncio.create_task(_prefetch(runner, monkeypatch))
    try:
        await asyncio.wait_for(started.wait(), 3)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert not runner._test_game.is_locked and not runner.script_config.is_locked


async def test_only_independent_account_skips_default_update(
    installation, runtime, monkeypatch
):
    from app.core import GameManager
    from app.task import user_expander

    account = {"Info": {"IfQuickConfig": False}}
    runner = await _build_task(installation, [account])
    # 托管中另有继承默认设备的账号，但未进入本次计划。
    runner.script_config.users.add(
        MaaEndUserConfig, payload={**account, "game": {"game_id": "@parent"}}
    )
    await runner.script_config.users.commit()
    _write_queue(installation, runner, ("ProtocolSpace",))
    independent = await _independent_device(installation)
    independent.control.config.info.channel = "Bilibili"
    await independent.control.config.commit()
    selected = runner.resolve_user(runner.script_info.user_list[0])
    selected.selection.game_id = independent.control.config.uid
    selected.selection.device_id = independent.device_uid
    await selected.commit()
    monkeypatch.setattr(
        user_expander,
        "acquire_configured_device",
        AsyncMock(return_value=(independent.ticket, independent)),
    )
    monkeypatch.setattr(GameManager, "unsubscribe", AsyncMock())
    for device in (runner.device, independent):
        device.control.can_update_game = lambda uid: True
        device.control.update_game = AsyncMock(return_value="ready")

    await _prefetch(runner, monkeypatch)
    await asyncio.wait_for(runner.run(), timeout=8)
    runner.device.control.update_game.assert_not_awaited()
    independent.control.update_game.assert_awaited_once_with(
        independent.device_uid, ticket=independent.ticket
    )
    assert (
        runner.script_info.user_list[0].status == "完成" and len(runtime.launches) == 1
    )


async def test_missing_android_default_only_blocks_inheriting_account(
    installation, runtime, monkeypatch
):
    from app.core import GameManager
    from app.task import user_expander

    account = {"Info": {"IfQuickConfig": False}}
    runner = await _build_task(installation, [account, account], controller="ADB")
    _write_queue(installation, runner, ("ProtocolSpace",))
    script, game = runner.script_config, runner._test_game
    missing = script.game.device_id
    other = game.devices.add(GameDeviceEntry, payload={"info": {"index": "1"}})
    await game.devices.commit()
    inherited, explicit = script.users.values()
    explicit.selection.game_id = game.uid
    explicit.selection.device_id = other
    await explicit.commit()
    game.devices.remove(missing)
    await game.devices.commit()
    emulator = _bound_emulator(runner, monkeypatch)
    independent, runner.device = runner.device, None
    assert independent.device_uid == other
    acquire = AsyncMock(return_value=(independent.ticket, independent))
    monkeypatch.setattr(user_expander, "acquire_configured_device", acquire)
    monkeypatch.setattr(GameManager, "unsubscribe", AsyncMock())

    await asyncio.wait_for(runner.run(), timeout=8)

    failed, completed = runner.script_info.user_list
    assert failed.status == "异常" and "设备已失效" in failed.result
    assert inherited.selection.game_id == "@parent" and script.game.device_id == missing
    assert completed.status == "完成"
    assert len(runtime.launches) == 1
    emulator.open.assert_awaited_once()
    acquire.assert_awaited_once()
    assert acquire.await_args.args[0] is explicit


async def test_android_failed_handoff_restarts_instance(
    installation, runtime, monkeypatch
):
    account = {"Info": {"IfQuickConfig": False}}
    runner = await _build_task(installation, [account, account], controller="ADB")
    emulator = _bound_emulator(runner, monkeypatch)
    _write_queue(installation, runner, ("ProtocolSpace",))
    original = auto_proxy.AutoProxyTask._wait_maaend_stage

    async def fail_handoff(worker, offsets):
        if len(runtime.launches) == 2:
            await worker.cur_user_log.set_state(status="重启游戏失败")
        else:
            await original(worker, offsets)

    monkeypatch.setattr(auto_proxy.AutoProxyTask, "_wait_maaend_stage", fail_handoff)
    await asyncio.wait_for(runner.run(), timeout=8)
    assert [[t["taskName"] for t in q] for q in runtime.launches] == [
        ["AndroidOpenGame", "ProtocolSpace"],
        ["CloseGame", "AndroidOpenGame", "ProtocolSpace"],
        ["AndroidOpenGame", "ProtocolSpace"],
    ]
    assert emulator.close.await_count == 2
    assert [u.status for u in runner.script_info.user_list] == ["完成", "完成"]


@pytest.mark.parametrize("has_id", [False, True])
async def test_android_stage_switch_only_once(
    installation, runtime, monkeypatch, has_id
):
    from auto_mas_maaend_adapter.tools import account_switch

    runner = await _build_task(
        installation,
        [
            {
                "Info": {"Id": "1234" if has_id else "", "SanityStrategy": "Native"},
                "Task": {
                    **{f"If{name}": False for name in MAAEND_TASKS},
                    "IfSanity": True,
                    "IfSeizeDeliveryJobs": True,
                    "IfProtocolSpace": True,
                    "IfAutoCollect": False,
                },
            }
        ],
        controller="ADB",
    )
    _bound_emulator(runner, monkeypatch)
    monkeypatch.setattr(account_switch, "switch_options", lambda *args: {})
    _write_queue(installation, runner, ("ProtocolSpace", "SeizeDeliveryJobs"))
    path = (
        Path("data")
        / runner.script_info.script_id
        / "Default/ConfigFile/mxu-MaaEnd.json"
    )
    queue = json.loads(path.read_text(encoding="utf8"))
    queue["instances"][0]["tasks"].extend(
        {"taskName": name, "id": str(i), "enabled": True, "optionValues": {}}
        for i, name in enumerate(
            ["AccountSwitch", "AccountSwitch", "CloseGame", "__MXU_KILLPROC__"]
        )
    )
    _write_json(path, queue)
    await asyncio.wait_for(runner.run(), timeout=8)
    assert [[t["taskName"] for t in q] for q in runtime.launches] == [
        ["AndroidOpenGame"]
        + (["AccountSwitch"] if has_id else [])
        + ["SeizeDeliveryJobs"],
        ["ProtocolSpace"],
    ]
    assert json.loads(path.read_text(encoding="utf8")) == queue


@pytest.mark.parametrize("close", [False, True])
async def test_manual_stop_between_accounts(installation, runtime, monkeypatch, close):
    account = {"Info": {"IfQuickConfig": False}}
    runner = await _build_task(installation, [account, account], close=close)
    runner.script_config.run.account_transition_method = "NoAction"
    await runner.script_config.commit()
    _write_queue(installation, runner, ("ProtocolSpace",))
    waiting = asyncio.Event()
    original = runner._dispatch_user

    async def wait_for_second(user):
        if user is runner.script_info.user_list[1]:
            waiting.set()
            await asyncio.Event().wait()
        await original(user)

    monkeypatch.setattr(runner, "_dispatch_user", wait_for_second)
    task = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(waiting.wait(), timeout=5)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert runner.cancelled
    assert runner.device.control.close.await_count == int(close)
    assert len(runtime.launches) == 1
    assert not any(entry.is_locked for entry in runner.script_config.users.values())


async def test_pc_dispatch_uses_account_projection_and_releases_before_channel_switch(
    installation, runtime, monkeypatch, isolated_host
):
    """真实宿主串行订阅，游戏进程和上游任务使用隔离边界替身。"""
    from app.config.task_projection import _export_task_input
    from app.core import GameManager

    events = []

    class Control(GameControl):
        async def refresh(self):
            pass

        async def open(self, device_uid, *, ticket):
            self.check_subscription(device_uid, ticket)

        async def close(self, device_uid, *, ticket):
            self.check_subscription(device_uid, ticket)
            events.append(("close", self.config.info.channel))

        async def _on_device_unsubscribed(self, uid):
            events.append(("release", self.config.info.channel))

        async def is_running(self, device_uid, *, ticket):
            return True

        show = hide = minimize = maximize = open

    runner = await _build_task(installation, [{"Info": {"IfQuickConfig": False}}] * 3)
    runner.device = None
    _write_queue(installation, runner, ("ProtocolSpace",))
    script = runner.script_config
    second = await _independent_device(installation)
    other = second.control.config
    other.info.channel = "Bilibili"
    await other.commit()
    games = config_manager.get_collection("games")
    monkeypatch.setattr(isolated_host, "GameConfig", games)
    for game in games.values():
        assert not game.info.concurrent_execution
        GameManager.create_control(config=game, control_class=Control)
    inherited, independent, last = script.users.values()
    default = (script.selection.game_id, script.selection.device_id)
    target = (other.uid, second.device_uid)
    independent.selection.game_id, independent.selection.device_id = target
    await independent.commit()
    assert script.game.game_id == "-"
    assert inherited.selection.game_id == last.selection.game_id == "@parent"
    assert (inherited.game.game_id, inherited.game.device_id) == default
    assert (independent.game.game_id, independent.game.device_id) == target
    script.selection.game_id, script.selection.device_id = target
    await script.commit()
    assert independent.selection.game_id == inherited.game.game_id == other.uid
    script.selection.game_id, script.selection.device_id = default
    await script.commit()
    assert (
        inherited.game.game_id == default[0] and independent.game.game_id == other.uid
    )
    assert _export_task_input(independent)["selection"]["game_id"] == str(other.uid)
    assert _export_task_input(script)["selection"]["game_id"] == str(default[0])
    from app.execution_session import projection

    # v2 用白名单回传快照增量，v3 直接通过宿主配置事务读写。
    if hasattr(projection, "runtime_paths"):
        for owner in (script, independent):
            assert all(
                group not in ("game", "selection")
                for group, _ in projection.runtime_paths(
                    owner, _export_task_input(owner)
                )
            )
    persisted = await script.to_dict()
    copy = MaaEndConfig.build(payload=persisted)
    await copy.activate()
    assert copy.users[independent.uid].game.game_id == other.uid
    assert copy.users[inherited.uid].selection.game_id == "@parent"
    assert copy.users[inherited.uid].game.device_id == default[1]
    await asyncio.wait_for(runner.run(), timeout=10)
    assert [u.status for u in runner.script_info.user_list] == ["完成"] * 3
    assert [channel for action, channel in events if action == "release"] == [
        "CN",
        "Bilibili",
        "CN",
    ]
    assert all(not game.is_locked for game in games.values())
