"""从已登记的游戏目标收窄本专项可使用的控制器。"""

import asyncio
from functools import partial
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from auto_mas_core import (
    AccountGameBinding,
    DualKeyCollection,
    GameBinding,
    GameEntry,
    UiVisibility,
    config_manager,
    ui,
)
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.config import ConfigGroup, NodeState, Virtual
from auto_mas_core.host.core import Config, GameManager
from maafw_interface.host.device_state import bound_game
from pydantic import Field, ValidationInfo, field_validator

PC = "Win32-Front"
PC_CHANNELS = {"CN", "Bilibili", "Global", "TapTap", "Steam", "Epic"}
ANDROID = {"ADB", "CloudADB"}


def compatible(controller, game, device_id=None):
    if game is None:
        return False
    if controller == PC:
        # 多游戏启动器沿用旧版终末地的稳定设备编号 client。设备名称可翻译，不能用作标识。
        path = getattr(game.info, "path", None)
        if (
            GameManager.game_type_key(game) != "hypergryph_launcher"
            or game.info.type != "client"
            or game.info.channel not in PC_CHANNELS
            or (path and Path(path).name.casefold() != "endfield.exe")
        ):
            return False
        if not hasattr(game.info, "arknights_path"):
            return True
        endfield = game.devices.get("client")
        return bool(
            (path or getattr(game.info, "launcher_path", None))
            and endfield is not None
            and (device_id is None or str(endfield.uid) == str(device_id))
        )
    return (
        controller in ANDROID
        and game.info.type == "emulator"
        and GameManager.game_type_key(game) != "avd"
    )


def validate_device(script, account, device):
    """按已锁定的两级配置核实本轮授权。"""
    entry = bound_game(script, account, device)
    if entry is None:
        raise ValueError("请在账号设置中选择游戏和设备，或继承托管")
    controller = script.game_settings.controller_type
    if not compatible(controller, entry, device.device_uid):
        raise ValueError("所选设备与 MaaEnd 控制器不匹配")


def default_binding(script):
    return (
        script.selection if script.game_settings.controller_type == PC else script.game
    )


def allowed(script, value, *, account=False):
    if value == "-":
        return True
    if value == "@parent":
        return account
    game = config_manager.get_collection("games").get(value)
    return compatible(script.game_settings.controller_type, game)


def _check_target(value, info: ValidationInfo):
    entry = (info.context or {}).get("entry")
    if entry is not None and entry.activation_state == NodeState.ACTIVE:
        account = isinstance(entry.game, AccountGameBinding)
        script = entry.parent.parent if account else entry
        if not allowed(script, value, account=account):
            raise ValueError("所选游戏设备与 MaaEnd 控制器不匹配，请重新选择")
    return value


class ScriptTarget(GameBinding):
    """安卓模式继续由宿主 L2 订阅。"""

    _check_game = field_validator("game_id")(_check_target)


class DeviceChoice(ConfigGroup):
    """保存用户选择。分身取得设备授权之前，游戏集合尚未挂载，不能用 ref 重置 ID。"""

    game_id: UUID | Literal["-", "@parent"] = Field(default="-", description="游戏目标")
    device_id: UUID | Literal["-"] = Field(default="-", description="实例 / 设备")
    unavailable_reason: Annotated[
        str,
        ui(
            visibility=lambda entry: (
                UiVisibility.DISABLE
                if entry.selection.unavailable_reason
                else UiVisibility.HIDE
            )
        ),
    ] = ""

    _check_game = field_validator("game_id")(_check_target)

    @field_validator("device_id")
    @classmethod
    def _check_device(cls, value, info: ValidationInfo):
        uid = info.data.get("game_id")
        if uid in ("-", "@parent"):
            return "-"
        entry = (info.context or {}).get("entry")
        if value == "-" or entry is None or entry.activation_state != NodeState.ACTIVE:
            return value
        script = (
            entry.parent.parent if isinstance(entry.game, AccountGameBinding) else entry
        )
        game = config_manager.get_collection("games").get(uid)
        if game is None or value not in game.devices:
            raise ValueError("设备不属于所选游戏目标")
        if not compatible(script.game_settings.controller_type, game, value):
            raise ValueError("MaaEnd 只能绑定终末地设备")
        return value


class AccountTarget(AccountGameBinding):
    """宿主只读投影。真实选择由 DeviceChoice 持久化。"""

    game_id: Virtual[UUID | Literal["-", "@parent"]] = None
    device_id: Virtual[UUID | Literal["-"]] = None
    unavailable_reason: Virtual[str] = None


async def normalize_choice(sender, event):
    """差量切换目标时剔除旧设备。删除事件写入的原因保留到重新选择。"""
    choice = sender.selection
    changed = False
    if event.field == "game_id" and choice.device_id != "-":
        game = (
            config_manager.get_collection("games").get(choice.game_id)
            if choice.game_id not in ("-", "@parent")
            else None
        )
        if game is None or choice.device_id not in game.devices:
            choice.device_id = "-"
            changed = True
    if choice.unavailable_reason and (
        event.field == "game_id" or choice.device_id != "-"
    ):
        choice.unavailable_reason = ""
        changed = True
    if changed:
        await sender.commit()


def _missing_choice(games, game_id, device_id, *, restoring=False):
    if game_id in ("-", "@parent"):
        return None
    game = games.get(game_id)
    if game is None:
        return {"game_id": "-", "device_id": "-", "unavailable_reason": ""}
    if device_id != "-" and (restoring or device_id not in game.devices):
        return {"device_id": "-", "unavailable_reason": "所绑定的设备实例已删除"}
    return None


def restore_choice(data):
    """托管和账号在游戏集合之后激活。分身只载入部分游戏，不能以此判定删除。"""
    selection = data.get("selection")
    if not isinstance(selection, dict) or is_worker():
        return
    games = Config.GameConfig
    if games.activation_state != NodeState.ACTIVE:
        return
    choice = DeviceChoice.model_validate(selection)
    if patch := _missing_choice(games, choice.game_id, choice.device_id):
        selection.update(patch)


async def clear_missing_choice(owner, games, *, restoring=False):
    choice = owner.selection
    if patch := _missing_choice(
        games, choice.game_id, choice.device_id, restoring=restoring
    ):
        await owner.update(
            type(owner).model_validate({"selection": patch}), check_visibility=False
        )


def watch_selections(games, scripts, background_tasks):
    """主进程只维护本插件保存的选择，分身只拥有部分游戏快照。"""
    from .script import MaaEndConfig

    pending = {}
    retry = None
    worker = None

    async def repair():
        for key, (script, owner) in list(pending.items()):
            async with config_manager.transaction():
                if script.is_locked or owner.is_locked:
                    continue
                pending.pop(key, None)
                if not (owner.deleted or script.deleted):
                    await clear_missing_choice(owner, games)

    def schedule():
        nonlocal retry, worker
        retry = None
        if not pending or background_tasks.closing:
            return
        # 只在有可写对象时借用插件任务组，等锁和等待空闲名额期间不占用任务槽。
        if any(not s.is_locked and not o.is_locked for s, o in pending.values()):
            worker = background_tasks.spawn(repair, retain_result=False)
            if worker is not None:
                worker.add_done_callback(lambda _: schedule())
                return
        retry = asyncio.get_running_loop().call_later(0.15, schedule)

    def defer(script, owner):
        pending[id(owner)] = script, owner
        if retry is None and (worker is None or worker.done()):
            schedule()

    async def changed(sender, event):
        if is_worker() or event.kind not in ("add", "remove"):
            return
        if sender is games:
            game_id, device_id = event.uid, None
        else:
            game = sender.parent
            if not isinstance(game, GameEntry) or game.parent is not games:
                return
            game_id, device_id = game.uid, event.uid
        for script in scripts.values():
            if not isinstance(script, MaaEndConfig):
                continue
            for owner in (script, *script.users.values()):
                choice = owner.selection
                if choice.game_id != game_id or (
                    device_id is not None and choice.device_id != device_id
                ):
                    continue
                # 同编号重建设备可能复用旧 UUID，旧引用未清理前不能接管账号。
                if script.is_locked or owner.is_locked:
                    if event.kind == "add":
                        raise ValueError("设备仍被托管引用，请在托管结束后重新刷新")
                    config_manager.on_commit(partial(defer, script, owner))
                    continue
                await clear_missing_choice(owner, games, restoring=event.kind == "add")

    games.connect(changed)
    DualKeyCollection.connect(changed)

    def disconnect():
        if retry is not None:
            retry.cancel()
        pending.clear()
        DualKeyCollection.disconnect(changed)
        games.disconnect(changed)

    return disconnect


def filter_games(hints, script, *, user=None):
    account = user is not None
    if not script:
        return hints
    controller = script.game_settings.controller_type
    custom = account or controller == PC
    if custom:
        hints.pop("game", None)
    group = "selection" if custom else "game"
    games = config_manager.get_collection("games")
    selected = user.selection if account else default_binding(script)
    for hint in hints.get(group, ()):
        if hint["field"] == "device_id":
            hint.pop("endpoint", None)
            hint.pop("deps", None)
            hint["component"] = "select"
            # 声明式回退也只列当前控制器可用的设备，自定义面板再按草稿目标刷新。
            game = (
                games.get(selected.game_id)
                if selected.game_id not in ("-", "@parent")
                else None
            )
            hint["options"] = (
                [
                    {"value": str(uid), "label": device.info.name}
                    for uid, device in game.devices.items()
                    if compatible(controller, game, uid)
                ]
                if game is not None and hasattr(game, "devices")
                else []
            )
        if hint["field"] != "game_id":
            continue
        options = [{"value": "-"}]
        if account:
            options.append({"value": "@parent"})
        options.extend(
            {"value": str(uid), "label": game.info.name}
            for uid, game in games.items()
            if compatible(controller, game)
        )
        hint.update(component="select", options=options)
    return hints


def expectation(script, binding):
    if (
        script is None
        or binding.game_id in ("-", "@parent")
        or script.game_settings.controller_type != PC
    ):
        return None
    settings = script.game_settings
    expect = {}
    if settings.set_resolution:
        expect["resolution"] = {"mode": "Window", "width": 1280, "height": 720}
    if settings.auto_hdr != "Unchanged":
        expect["auto_hdr"] = settings.auto_hdr
    return expect or None
