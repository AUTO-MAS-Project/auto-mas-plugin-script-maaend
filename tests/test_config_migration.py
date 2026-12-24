"""配置模型迁移：旧字段形状与插件基类投影。"""

from datetime import datetime
from uuid import UUID

import pytest
from app.config import ConfigCollection, config_manager
from app.utils import io
from pydantic import ValidationError

from auto_mas_maaend_adapter.config import (
    MaaEndConfig,
    MaaEndPlanConfig,
    MaaEndUserConfig,
)


def test_plan_preserves_explicit_overrides_and_legacy_slots():
    overrides = {
        "IfAutoCollect": False,
        "SeizeDeliveryJobsReward": 0,
        "AutoCollectRoutes": [],
    }
    normalized = MaaEndPlanConfig.normalize_payload(
        {
            "Days": {
                "Monday": {"Overrides": {**overrides, "IfAutoEssence": None}},
                "Tuesday": {"SanityTaskType": "Essence"},
            },
            "Info": {"Mode": "Weekly"},
        }
    )
    assert set(normalized["tuesday"]) == {"key"}
    plan = MaaEndPlanConfig.model_validate(normalized)
    assert plan.get_current_overrides(datetime(2026, 12, 14)) == {
        "if_auto_collect": False,
        "seize_delivery_jobs_reward": 0,
        "auto_collect_routes": [],
    }
    assert plan.get_current_overrides(datetime(2026, 12, 15)) == {}
    with pytest.raises(ValidationError, match="extra_forbidden"):
        MaaEndPlanConfig.model_validate({"Day31": {"Overrides": {"unknown": True}}})
    with pytest.raises(ValidationError, match="daily_once_tasks"):
        MaaEndPlanConfig.model_validate(
            {"ALL": {"Overrides": {"DailyOnceTasks": "not-json"}}}
        )
    with pytest.raises(ValidationError, match="supply_plan_limits"):
        MaaEndPlanConfig.model_validate(
            {"ALL": {"Overrides": {"SupplyPlanLimits": "[]"}}}
        )


def test_day_override_follows_task_plan_only(monkeypatch):
    plans = {
        name: MaaEndPlanConfig.model_validate(
            {"ALL": {"Overrides": {"DailyOnceTasks": f'["{name}"]'}}}
        )
        for name in ("task", "sanity", "essence")
    }
    monkeypatch.setattr(MaaEndUserConfig, "related_config", {"PlanConfig": plans})
    user = MaaEndUserConfig.model_validate(
        {
            "info": {
                "task_plan": "task",
                "sanity_strategy": "MAS",
                "sanity_mode": "sanity",
                "auto_essence_mode": "essence",
            }
        }
    )
    assert user.get_effective_day_overrides() == {"daily_once_tasks": '["task"]'}
    del plans["task"]
    assert user.get_effective_day_overrides() == {}
    user.info.task_plan = "Fixed"
    assert user.get_effective_day_overrides() == {}


def test_script_payload_moves_user_data_to_users():
    payload = {
        "Info": {"Name": "测试托管"},
        "UserData": {"u1": {"Info": {"Name": "账号一"}}},
        "SubConfigsInfo": {"UserData": {"u2": {"Info": {"Name": "账号二"}}}},
    }
    normalized = MaaEndConfig.normalize_payload(payload)
    assert "UserData" not in normalized
    assert set(normalized["users"]) == {"u1"}
    assert "UserData" not in MaaEndConfig.model_fields
    assert set(normalized["SubConfigsInfo"]["users"]) == {"u2"}


@pytest.mark.asyncio
async def test_saved_accounts_only_write_current_fields(tmp_path):
    """读取旧账号后，磁盘和接口都只写现行格式，保留原账号标识。"""
    script_id = UUID("1a79b6d8-11c1-4c8b-b729-13247f019cc4")
    user_id = UUID("6b45f422-3276-4853-989f-22b7cc2d9e2a")
    path = tmp_path / "scripts.yaml"
    io.write_file(
        path,
        {
            "order": [{"uid": str(script_id), "type": "MaaEndConfig"}],
            "data": {
                str(script_id): {
                    "UserData": {
                        "order": [{"uid": str(user_id), "type": "MaaEndUserConfig"}],
                        "data": {str(user_id): {"Info": {"Name": "旧账号"}}},
                    },
                },
            },
        },
    )
    scripts = ConfigCollection.build([MaaEndConfig], file=path)
    await scripts.activate()
    script = scripts[script_id]
    assert script.users[user_id].info.name == "旧账号"
    script.users[user_id].info.name = "在新版改名"
    await script.users[user_id].commit()
    await config_manager.flush()

    api = script.model_dump()
    assert api["users"]["data"][str(user_id)]["info"]["name"] == "在新版改名"
    assert "UserData" not in api
    saved = io.read_dict_file(path)["data"][str(script_id)]
    assert "UserData" not in saved
    account = saved["users"]["data"][str(user_id)]
    assert not {"Info", "Notify", "Data", "Task"} & account.keys()
    assert {"info", "task", "data", "notify"} <= account.keys()
    assert account["info"]["name"] == "在新版改名"
    reloaded = ConfigCollection.build([MaaEndConfig], payload=io.read_dict_file(path))
    await reloaded.activate()
    assert reloaded[script_id].users[user_id].info.name == "在新版改名"


@pytest.mark.asyncio
async def test_maaend_plan_http_supports_both_create_names_and_legacy_consumer(
    isolated_host, monkeypatch
):
    """部署插件后，旧客户端仍可创建 MaaEnd 计划和列出原计划。"""
    from app.api import info, plan
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    plan_id = UUID("5924194a-fcc0-49b6-8a2b-f1d1875def93")
    plans = ConfigCollection.build([MaaEndPlanConfig])
    await plans.activate()
    plans.add(MaaEndPlanConfig, uid=plan_id, payload={"Info": {"Name": "原计划"}})
    await plans.commit()
    monkeypatch.setattr(isolated_host, "PlanConfig", plans)
    app = FastAPI()
    app.include_router(plan.router)
    app.include_router(info.router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        for create_type in ("MaaEndPlan", "MaaEndPlanConfig"):
            created = await client.post("/api/plan/add", json={"type": create_type})
            assert created.json()["status"] == "success", created.json()
            assert isinstance(plans[created.json()["planId"]], MaaEndPlanConfig)
        selected = await client.post(
            "/api/info/combox/plan", json={"consumer": "maaend"}
        )
        assert {"label": "原计划", "value": str(plan_id)} in selected.json()["data"]


def test_legacy_display_keys_do_not_override_device_expectations():
    model = MaaEndConfig.GameFields.model_validate({"RestoreResolution": "Fullscreen"})
    assert not model.set_resolution and model.auto_hdr == "Unchanged"
    assert "RestoreResolution" not in model.model_dump()


def test_user_fields_read_legacy_info():
    user = MaaEndUserConfig.model_validate(
        {"Info": {"Name": "账号一", "Status": False}}
    )
    assert user.info.name == "账号一"
    assert user.info.enabled is False


def test_user_legacy_mode_maps_to_base():
    user = MaaEndUserConfig.model_validate({"Info": {"Mode": "自定义"}})
    assert user.info.mode == "independent"


def test_plan_name_projects_to_info():
    plan = MaaEndPlanConfig.model_validate({"Info": {"Name": "计划一"}})
    assert plan.info.name == "计划一"
    assert (
        plan.normalize_payload(
            {
                "ALL": {
                    "SanityTaskType": "OperatorProgression",
                    "OperatorProgression": "OperatorEXP",
                }
            }
        )["all"]["key"]["sanity_task_type"]
        == "OperatorProgression"
    )


def test_plan_payload_expands_legacy_days_container():
    """旧计划表的 Days 容器展开到日期分组，与已有字段冲突时以 Days 为准。"""
    normalized = MaaEndPlanConfig.normalize_payload(
        {
            "Days": {
                "Monday": {"SanityTaskType": "Essence", "AutoEssenceMenu": "Random"},
                "Friday": {"SanityTaskType": "Essence", "AutoEssenceMenu": "Location"},
                "3": {
                    "SanityTaskType": "OperatorProgression",
                    "OperatorProgression": "Promotions",
                },
            },
            "Monday": {"Key": {"SanityTaskType": "OperatorProgression"}},
        }
    )
    assert "Days" not in normalized
    assert normalized["monday"]["key"]["sanity_task_type"] == "Essence"
    assert normalized["friday"]["key"]["sanity_task_type"] == "Essence"
    assert normalized["day_3"]["key"]["operator_progression"] == "Promotions"
    plan = MaaEndPlanConfig.model_validate(normalized)
    assert plan.monday.key.sanity_task_type == "Essence"
    assert plan.day_3.key.operator_progression == "Promotions"


def test_plan_payload_ignores_unknown_days_names():
    """Days 里认不出的日期名直接忽略，不凭空造分组。"""
    normalized = MaaEndPlanConfig.normalize_payload(
        {"Days": {"Mon": {"SanityTaskType": "Essence"}, "32": {}}}
    )
    assert "Days" not in normalized
    assert "Mon" not in normalized
    assert "Day32" not in normalized
    assert "Monday" not in normalized


@pytest.mark.parametrize(
    ("in_targets", "expected_target"), [(False, "main"), (True, "child_session")]
)
async def test_host_migrates_current_execution_session_targets(
    isolated_host, monkeypatch, tmp_path, in_targets, expected_target
):
    """旧字段仍为 desktop 时，只有当前清单内的托管会进入分身。"""
    from app.core.config.upgrade import migrate_execution_sessions
    from app.models.config import GlobalConfig, QueueConfig

    script_id = UUID("1a79b6d8-11c1-4c8b-b729-13247f019cc4")
    path = tmp_path / "scripts.yaml"
    io.write_file(
        path,
        {
            "order": [{"uid": str(script_id), "type": "MaaEndConfig"}],
            "data": {
                str(script_id): {
                    "Run": {"ExecutionSession": "desktop", "HardTimeLimit": 30}
                }
            },
        },
    )
    scripts = ConfigCollection.build([MaaEndConfig], file=path)
    queues = ConfigCollection.build([QueueConfig])
    setting = GlobalConfig.build(
        payload={
            "DesktopSession": {
                "LegacyMigrated": True,
                "Targets": [str(script_id)] if in_targets else [],
            }
        }
    )
    await scripts.activate()
    await queues.activate()
    await setting.activate()
    monkeypatch.setattr(isolated_host, "ScriptConfig", scripts)
    monkeypatch.setattr(isolated_host, "QueueConfig", queues)
    monkeypatch.setattr(isolated_host, "setting", setting)
    await migrate_execution_sessions(isolated_host)
    await config_manager.flush()

    script = scripts[script_id]
    assert script.execution_session.target == expected_target
    assert script.run.hard_time_limit == 30
    assert "ExecutionSession" not in script.model_dump()["run"]
    assert setting.DesktopSession.Targets == []


@pytest.mark.asyncio
async def test_bound_game_options_and_save_follow_controller(
    monkeypatch, tmp_path_factory
):
    from uuid import uuid4

    from app.config import ConfigAggregateError
    from pydantic import BaseModel

    from auto_mas_maaend_adapter.config.binding import GameManager

    class GameInfo(BaseModel):
        name: str
        type: str
        channel: str = "CN"

    class Game(BaseModel):
        info: GameInfo

    win, launcher, emulator = [uuid4() for _ in range(3)]
    targets = {
        win: Game(info=GameInfo(name="win", type="client")),
        launcher: Game(info=GameInfo(name="hypergryph_launcher", type="client")),
        emulator: Game(info=GameInfo(name="mumu", type="emulator")),
    }

    class Games(dict):
        def get(self, key, default=None):
            return super().get(UUID(str(key)), default)

    uid, user_id = uuid4(), uuid4()
    scripts = ConfigCollection.build([MaaEndConfig])
    await scripts.activate()
    scripts.add(
        MaaEndConfig,
        uid=uid,
        payload={
            "Info": {
                "Name": "测试托管",
                "Path": str(tmp_path_factory.mktemp("valid-install")),
            },
            "Game": {"ControllerType": "Win32-Front", "SetResolution": True},
        },
    )
    await scripts.commit()
    script = scripts[uid]
    script.users.add(MaaEndUserConfig, uid=user_id)
    await script.users.commit()
    user = script.users[user_id]
    assert script.info.name == "测试托管"
    assert script.info.path is not None
    get_collection = config_manager.get_collection
    monkeypatch.setattr(
        config_manager,
        "get_collection",
        lambda name: Games(targets) if name == "games" else get_collection(name),
    )
    monkeypatch.setattr(GameManager, "game_type_key", lambda game: game.info.name)

    def options(entry):
        field = next(
            item for item in entry.ui.hints["game"] if item["field"] == "game_id"
        )
        return {item["value"] for item in field["options"]}

    async def select(entry, target):
        await entry.update(entry.validate_update({"game": {"game_id": str(target)}}))

    assert options(script) == {str(launcher)}
    assert options(user) == {str(launcher)}
    for entry in (script, user):
        with pytest.raises(ConfigAggregateError, match="控制器不匹配"):
            await select(entry, win)
        assert entry.game.game_id == "-"
    await select(user, launcher)
    await select(script, launcher)
    assert user.game.game_id == "@parent"
    assert options(user) == {"@parent"}
    with pytest.raises(ConfigAggregateError, match="控制器不匹配"):
        await select(user, launcher)
    await select(user, "@parent")
    assert user.game.expect is None
    assert script.game.expect["resolution"]["width"] == 1280
    await script.update(
        script.validate_update({"game_settings": {"controller_type": "ADB"}})
    )
    assert script.game.game_id == "-"
    assert options(user) == {str(emulator)}
    await select(script, emulator)
    # 模拟器可另选实例，因此账号仍能选托管的同一模拟器。
    assert options(user) == {"@parent", str(emulator)}
    assert script.game.expect is None
    await script.update(
        script.validate_update({"Run": {"account_transition_method": "ExitEmulator"}})
    )
    await script.update(
        script.validate_update({"game_settings": {"controller_type": "Win32-Front"}})
    )
    assert script.run.account_transition_method == "ExitGame"


@pytest.mark.parametrize(
    ("old", "expected"),
    [(None, "ExitGame"), ("NoAction", "NoAction"), ("ExitGame", "ExitGame")],
)
async def test_old_transition_is_preserved_without_changing_manual_stop(old, expected):
    run = {"AccountSwitchMethod": "MAS"}
    if old is not None:
        run["TaskTransitionMethod"] = old
    config = MaaEndConfig.build(payload={"Run": run, "Game": {"CloseOnFinish": True}})
    await config.activate()
    assert config.run.account_transition_method == expected
    assert not config.game_settings.close_on_manual_stop
    assert "TaskTransitionMethod" not in config.run.model_dump()
    assert "AccountSwitchMethod" not in config.run.model_dump()
    assert "CloseOnFinish" not in config.game.model_dump()
    payload = {
        "Run": {**run, "account_transition_method": "ExitGame"},
        "Game": {"close_on_manual_stop": True},
    }
    normalized = MaaEndConfig.normalize_payload(payload)
    assert MaaEndConfig.normalize_payload(normalized) == normalized
    assert normalized["run"] == {"account_transition_method": "ExitGame"}
    assert normalized["game_settings"]["close_on_manual_stop"]


async def test_game_settings_merge_without_replacing_binding_or_new_values():
    source = {
        "Game": {
            "ControllerType": "ADB",
            "AutoHDR": "Disable",
            "WaitTime": 75,
            "SetResolution": True,
            "CloseOnFinish": True,
        },
        "game": {
            "game_id": "-",
            "device_id": "-",
            "controller_type": "Win32-Front",
            "wait_time": 96,
        },
    }
    entry = MaaEndConfig.build(payload=source)
    await entry.activate()
    assert entry.game_settings.wait_time == 96
    assert entry.game_settings.controller_type == "Win32-Front"
    assert (
        entry.game_settings.auto_hdr == "Disable" and entry.game_settings.set_resolution
    )
    assert not entry.game_settings.close_on_manual_stop
    saved = await entry.to_dict()
    assert "Game" not in saved
    assert saved["game"]["game_id"] == saved["game"]["device_id"] == "-"
    assert not (saved["game"].keys() & saved["game_settings"].keys())
    assert saved["game_settings"]["wait_time"] == 96
    assert source["Game"]["WaitTime"] == 75

    # 再次读取混合版本时，现行显式设置优先于旧值。
    source["game_settings"] = {"wait_time": 120, "set_resolution": False}
    current = MaaEndConfig.normalize_payload(source)
    assert current == MaaEndConfig.normalize_payload(current)
    assert current["game_settings"]["wait_time"] == 120
    assert current["game_settings"]["set_resolution"] is False


@pytest.mark.parametrize(
    ("device", "reason", "inherited"),
    [
        ("A", "", True),
        ("-", "", True),
        ("B", "", False),
        ("A", "原设备不可用", False),
    ],
)
def test_migration_inherits_only_the_same_instance(device, reason, inherited):
    binding = {"game_id": "game", "device_id": device, "unavailable_reason": reason}
    normalized = MaaEndConfig.normalize_payload(
        {
            "game": {"game_id": "game", "device_id": "A"},
            "users": {"data": {"user": {"game": dict(binding)}}},
        }
    )
    migrated = normalized["users"]["data"]["user"]["game"]
    if inherited:
        assert (migrated["game_id"], migrated["device_id"]) == ("@parent", "-")
    else:
        assert migrated == binding
