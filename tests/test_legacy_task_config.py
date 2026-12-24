"""把原宿主管的旧任务开关、计划引用的回归交给适配器。"""

import json

import pytest
from app.config import ConfigCollection, config_manager

from auto_mas_maaend_adapter.config import MaaEndPlanConfig, MaaEndUserConfig
from auto_mas_maaend_adapter.config.plan import MaaEndProtocolSpacePlanKey
from auto_mas_maaend_adapter.tools.backup_archive import (
    build_overlay_summary,
    group_overlay,
    read_overlay_values,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "strategy,kind,enabled,expected",
    [
        ("Inventory", "Essence", True, (True, False)),
        ("MAS", "Essence", True, (False, True)),
        ("MAS", "OperatorProgression", True, (True, False)),
        ("Native", "Essence", True, (True, True)),
        ("Inventory", "Essence", False, (False, False)),
    ],
)
async def test_old_switch_migrates_without_enabling_extra_tasks(
    strategy, kind, enabled, expected
):
    users = ConfigCollection.build([MaaEndUserConfig])
    await users.activate()
    uid = users.add(
        MaaEndUserConfig,
        payload={
            "Info": {"SanityStrategy": strategy},
            "Task": {
                "IfSanity": enabled,
                "SanityTaskType": kind,
                "DailyOnceTasks": '["Sanity"]',
            },
            "Data": {"PeriodTaskRecords": '{"daily":{"Sanity":"2026-11-16"}}'},
        },
    )
    await users.commit()
    user = users[uid]
    assert (user.task.if_protocol_space, user.task.if_auto_essence) == expected
    assert json.loads(user.task.daily_once_tasks) == ["ProtocolSpace", "AutoEssence"]
    assert json.loads(user.data.period_task_records)["daily"] == {
        "ProtocolSpace": "2026-11-16",
        "AutoEssence": "2026-11-16",
    }
    saved = read_overlay_values(user)
    assert all(key == key.lower() for key in saved)
    assert saved["if_protocol_space"] == expected[0]
    assert saved["if_auto_essence"] == expected[1]
    assert build_overlay_summary(saved)
    restored_current = group_overlay(saved)
    assert "mode" not in restored_current["info"]
    assert restored_current["task"]["if_auto_essence"] == expected[1]
    assert restored_current["task"]["daily_once_tasks"] == user.task.daily_once_tasks
    restored = group_overlay(
        {"SanityStrategy": strategy, "IfSanity": enabled, "SanityTaskType": kind}
    )
    assert (
        restored["task"]["if_protocol_space"],
        restored["task"]["if_auto_essence"],
    ) == expected


@pytest.mark.asyncio
async def test_old_plan_routes_each_native_task_and_unbinds_on_delete(
    isolated_host, monkeypatch
):
    plans = ConfigCollection.build([MaaEndPlanConfig])
    monkeypatch.setitem(config_manager._collections, "PlanConfig", plans)
    await plans.activate()
    plan_id = plans.add(
        MaaEndPlanConfig,
        payload={
            "ALL": {
                "Key": {
                    "SanityTaskType": "Essence",
                    "AutoEssenceSpecifiedLocation": "test_location",
                }
            }
        },
    )
    await plans.commit()
    monkeypatch.setattr(
        MaaEndUserConfig,
        "related_config",
        {"PlanConfig": plans, "games": isolated_host.GameConfig},
    )
    users = ConfigCollection.build([MaaEndUserConfig])
    await users.activate()
    uid = users.add(
        MaaEndUserConfig,
        payload={
            "Info": {"SanityStrategy": "MAS", "SanityMode": str(plan_id)},
            "Task": {"IfSanity": True},
        },
    )
    await users.commit()
    user = users[uid]
    assert str(user.info.auto_essence_mode) == str(plan_id)
    assert (
        user.get_effective_essence_task_key()["AutoEssenceSpecifiedLocation"]
        == "test_location"
    )
    assert user.get_effective_sanity_task_key()[0]["SanityTaskType"] == "Essence"
    plans[plan_id].all.key = MaaEndProtocolSpacePlanKey()
    await plans[plan_id].commit()
    assert user.get_effective_essence_task_key() is None
    assert (
        user.get_effective_sanity_task_key()[0]["SanityTaskType"]
        == "OperatorProgression"
    )
    plans.remove(plan_id)
    await plans.commit()
    assert user.info.sanity_mode == "Fixed"
    assert user.info.auto_essence_mode == "Fixed"
