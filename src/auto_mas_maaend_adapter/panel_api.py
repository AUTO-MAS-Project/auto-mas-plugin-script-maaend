"""MaaEnd 面板需要的上下文及宿主操作。"""

import asyncio
from datetime import datetime
from typing import Annotated
from uuid import UUID

from auto_mas_core import Config, Plugin
from auto_mas_core.host.models_schema import ComboBoxOut
from auto_mas_core.host.utils import MAAEND_INVENTORY_TARGET_DEFAULTS, UTC4
from fastapi import APIRouter, Depends, HTTPException, Request

from .config import MaaEndConfig, MaaEndPlanConfig, MaaEndUserConfig
from .resource_loader import MaaEndResourceLoader, get_loaded_maaend_options
from .script_api import MaaEndOptionsOut

PLUGIN_ID = "maaend_adapter"
router = APIRouter()


def _authorize(request: Request, entry, page: str) -> None:
    if (
        request.headers.get("x-plugin-ui-provider") != PLUGIN_ID
        or request.headers.get("x-plugin-ui-page") != page
    ):
        raise HTTPException(403, "面板与配置类型不匹配")
    mount = (
        Plugin.frontend_block_pages(entry)
        if page in ("user", "game")
        else Plugin.resolve_frontend_surfaces(entry)
    ).get(page)
    if mount is None or mount.activationId != request.headers.get(
        "x-plugin-ui-activation"
    ):
        raise HTTPException(409, "插件界面已失效，请重新打开")


def _script(script_id: UUID) -> MaaEndConfig:
    script = Config.ScriptConfig.get(script_id)
    if not isinstance(script, MaaEndConfig):
        raise HTTPException(404, "找不到 MaaEnd 托管")
    return script


async def _user_panel(
    request: Request, script_id: UUID, user_id: UUID
) -> MaaEndUserConfig:
    user = _script(script_id).users.get(user_id)
    if not isinstance(user, MaaEndUserConfig):
        raise HTTPException(404, "找不到 MaaEnd 账号")
    _authorize(request, user, "user")
    return user


async def _plan_panel(request: Request, plan_id: UUID) -> MaaEndPlanConfig:
    plan = Config.PlanConfig.get(plan_id)
    if not isinstance(plan, MaaEndPlanConfig):
        raise HTTPException(404, "找不到 MaaEnd 计划表")
    _authorize(request, plan, "plan")
    return plan


UserPanel = Annotated[MaaEndUserConfig, Depends(_user_panel)]
PlanPanel = Annotated[MaaEndPlanConfig, Depends(_plan_panel)]


@router.get("/editor/devices/{script_id}/{game_id}")
async def device_options(
    request: Request, script_id: UUID, game_id: UUID, user_id: UUID | None = None
) -> ComboBoxOut:
    """只提供本托管或账号可选目标的实例，保留宿主绑定的原始 UUID。"""
    from .config.binding import allowed, compatible

    script = _script(script_id)
    if user_id is None:
        _authorize(request, script, "game")
    else:
        await _user_panel(request, script_id, user_id)
    if not allowed(script, game_id, account=user_id is not None):
        return ComboBoxOut(data=[])
    game = Config.GameConfig[game_id]
    return ComboBoxOut.model_validate(
        {
            "data": [
                {"label": entry.info.name, "value": str(uid)}
                for uid, entry in game.devices.items()
                if compatible(script.game_settings.controller_type, game, uid)
            ]
        }
    )


@router.get("/options/controllers")
async def controller_options(script_id: UUID, locale: str = "zh-CN") -> ComboBoxOut:
    """声明式选项查询只能读取对应托管已保存的安装目录。"""
    path = _script(script_id).info.path
    if not path:
        return ComboBoxOut(data=[])

    def read_controllers():
        return MaaEndResourceLoader.get_loaded(path).controller_options(locale)

    try:
        return ComboBoxOut.model_validate(
            {"data": await asyncio.to_thread(read_controllers)}
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise HTTPException(
            422, "无法读取 MaaEnd 控制器，请检查安装目录和资源文件"
        ) from error


@router.get("/editor/user/{script_id}/{user_id}")
async def user_context(script_id: UUID, user: UserPanel):
    script = _script(script_id)
    return {
        "path": script.info.path,
        "controller": script.game_settings.controller_type,
        "base": user.info.mode,
        "quickConfig": user.info.if_quick_config,
        "sanityStrategy": user.info.sanity_strategy,
        "sanityMode": user.info.sanity_mode,
        "essenceMode": user.info.auto_essence_mode,
        "inventoryDefaults": MAAEND_INVENTORY_TARGET_DEFAULTS,
        # 草稿切换计划时不回写账号，只预取各 MaaEnd 计划当天的任务供面板预览。
        "plans": {
            str(uid): {"name": plan.info.name, "key": plan.get_current_key()}
            for uid, plan in Config.PlanConfig.items()
            if isinstance(plan, MaaEndPlanConfig)
        },
    }


@router.get("/editor/plan/{plan_id}")
async def plan_context(plan: PlanPanel):
    return {
        "mode": plan.info.mode,
        "rotateDays": plan.info.rotate_days,
        "currentSlot": plan.current_group(datetime.now(tz=UTC4)),
        "inventoryDefaults": MAAEND_INVENTORY_TARGET_DEFAULTS,
    }


@router.get("/editor/plan/{plan_id}/options")
async def plan_options(_plan: PlanPanel) -> MaaEndOptionsOut:
    paths = dict.fromkeys(
        script.info.path
        for script in Config.ScriptConfig.values()
        if isinstance(script, MaaEndConfig) and script.info.path is not None
    )
    resources = await asyncio.gather(
        *(asyncio.to_thread(get_loaded_maaend_options, path) for path in paths),
        return_exceptions=True,
    )
    choices = {
        name: {} for name in ("crisisDrills", "essenceLocations", "essenceMenus")
    }
    groups = {"essenceTargetWeaponGroups": {}, "autoCollectGroups": {}}
    inventory = None
    inventory_choices = {"inputs": {}, "claimModes": {}}
    failures = []
    for resource in resources:
        if isinstance(resource, Exception):
            failures.append(str(resource))
            continue
        for name, values in choices.items():
            for item in resource[name]:
                values.setdefault(item["value"], item)
        for name, merged in groups.items():
            for group in resource[name]:
                entry = merged.setdefault(group["value"], {**group, "options": {}})
                for item in group["options"]:
                    entry["options"].setdefault(item["value"], item)
                if name == "autoCollectGroups":
                    entry["defaultCases"] = list(
                        dict.fromkeys(entry["defaultCases"] + group["defaultCases"])
                    )
        if source := resource["inventory"]:
            if inventory is None:
                inventory = {"description": source["description"]}
            for name, values in inventory_choices.items():
                for item in source[name]:
                    values.setdefault(item["value"], item)
    if failures and len(failures) == len(resources):
        raise HTTPException(422, failures[0])
    if inventory is not None:
        for name, values in inventory_choices.items():
            inventory[name] = list(values.values())
    for merged in groups.values():
        for entry in merged.values():
            entry["options"] = list(entry["options"].values())
    return MaaEndOptionsOut(
        controllers=[],
        controllerTypes={},
        inventory=inventory,
        **{name: list(values.values()) for name, values in groups.items()},
        **{name: list(values.values()) for name, values in choices.items()},
    )
