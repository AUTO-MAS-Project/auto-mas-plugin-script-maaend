"""从已登记的游戏目标收窄本专项可使用的控制器。"""

from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from auto_mas_core import (
    AccountGameBinding,
    GameBinding,
    UiVisibility,
    config_manager,
    ui,
)
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.config import (
    ConfigGroup,
    NodeState,
    RefDeleteAction,
    Virtual,
    ref,
)
from auto_mas_core.host.core import GameManager
from maafw_interface.host.device_state import bound_game
from pydantic import Field, TypeAdapter, ValidationInfo, field_validator

PC = "Win32-Front"
PC_CHANNELS = {"CN", "Bilibili", "Global", "TapTap", "Steam", "Epic"}
ANDROID = {"ADB", "CloudADB"}


def compatible(controller, game, device_id=None):
    if game is None or (device_id is not None and device_id not in game.devices):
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
    binding = account.game
    if binding.game_id == "@parent":
        binding = default_binding(script)
    if device is None and binding.game_id != "-" and binding.device_id != "-":
        raise ValueError("账号绑定的设备已失效，请恢复设备或重新选择")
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


async def clear_deleted_game(entry, event):
    """由游戏外键在删除事务中一并清空显式选择，继承账号保留 @parent。"""
    await entry.update(
        type(entry).model_validate(
            {"selection": {"game_id": "-", "device_id": "-", "unavailable_reason": ""}}
        ),
        check_visibility=False,
    )


class DeviceChoice(ConfigGroup):
    """游戏使用宿主外键，设备保留原 UID 以便同编号恢复。"""

    game_id: Annotated[
        UUID | Literal["-", "@parent"],
        ref(
            "games",
            allow_values=("@parent",),
            display_field="info.name",
            on_delete=RefDeleteAction.CUSTOM,
            on_delete_callback=clear_deleted_game,
        ),
    ] = Field(default="-", description="游戏目标")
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

    @field_validator("game_id", mode="wrap")
    @classmethod
    def _game_target(cls, value, handler, info: ValidationInfo):
        entry = (info.context or {}).get("entry")
        # v2 在分身本地激活快照，此时账号的游戏尚未挂载。v3 受管配置只在宿主校验。
        if (
            entry is not None
            and entry.activation_state == NodeState.INITIALIZING
            and is_worker()
        ):
            return TypeAdapter(UUID | Literal["-", "@parent"]).validate_python(value)
        _check_target(value, info)
        return handler(value)

    @field_validator("device_id")
    @classmethod
    def _check_device(cls, value, info: ValidationInfo):
        uid = info.data.get("game_id")
        if uid in ("-", "@parent"):
            return "-"
        entry = (info.context or {}).get("entry")
        if (
            value == "-"
            or entry is None
            or entry.activation_state == NodeState.INACTIVE
        ):
            return value
        # 使用宿主现有的归属校验，允许盘上保留暂时消失的设备。
        GameBinding.model_validate(
            {"game_id": uid, "device_id": value}, context=info.context
        )
        if entry.activation_state != NodeState.ACTIVE:
            return value
        script = (
            entry.parent.parent if isinstance(entry.game, AccountGameBinding) else entry
        )
        game = config_manager.get_collection("games").get(uid)
        if not compatible(script.game_settings.controller_type, game, value):
            raise ValueError("MaaEnd 只能绑定终末地设备")
        return value


class AccountTarget(AccountGameBinding):
    """宿主只读投影。真实选择由 DeviceChoice 持久化。"""

    game_id: Virtual[UUID | Literal["-", "@parent"]] = None
    device_id: Virtual[UUID | Literal["-"]] = None
    unavailable_reason: Virtual[str] = None


async def normalize_choice(sender, event):
    """差量切换目标时剔除旧设备。旧存档的失效提示保留到重新选择。"""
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
