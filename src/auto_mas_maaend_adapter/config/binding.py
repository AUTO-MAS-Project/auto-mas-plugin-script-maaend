"""从已登记的游戏目标收窄本专项可使用的控制器。"""

from pathlib import Path

from auto_mas_core import AccountGameBinding, GameBinding, config_manager
from auto_mas_core.host.config import NodeState
from auto_mas_core.host.core import GameManager
from maafw_interface.host.device_state import bound_game
from pydantic import ValidationInfo, field_validator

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


def allowed(script, value, *, account=False):
    if value == "-":
        return True
    uid = script.game.game_id if value == "@parent" else value
    if uid == "-":
        return False
    game = config_manager.get_collection("games").get(uid)
    # 同一启动器只有一台终末地设备，账号可直接继承；模拟器可另选实例。
    if (
        account
        and str(value) == str(script.game.game_id)
        and (game is None or game.info.type != "emulator")
    ):
        return False
    return compatible(script.game_settings.controller_type, game)


def _check_target(value, info: ValidationInfo):
    # 旧数据加载时保留原选择，避免错误绑定被当成原生启动。
    entry = (info.context or {}).get("entry")
    if entry is not None and entry.activation_state == NodeState.ACTIVE:
        script = (
            entry.parent.parent if isinstance(entry.game, AccountGameBinding) else entry
        )
        if not allowed(script, value, account=entry is not script):
            raise ValueError("所选游戏设备与 MaaEnd 控制器不匹配，请重新选择")
    return value


def _check_device(value, info: ValidationInfo):
    entry = (info.context or {}).get("entry")
    if value == "-" or entry is None or entry.activation_state != NodeState.ACTIVE:
        return value
    game_id = info.data.get("game_id")
    script = (
        entry.parent.parent if isinstance(entry.game, AccountGameBinding) else entry
    )
    if script.game_settings.controller_type == PC:
        game = config_manager.get_collection("games").get(game_id)
        if not compatible(PC, game, value):
            raise ValueError("MaaEnd 只能绑定终末地设备")
    return value


class ScriptTarget(GameBinding):
    _check_game = field_validator("game_id")(_check_target)
    _check_client = field_validator("device_id")(_check_device)


class AccountTarget(AccountGameBinding):
    _check_game = field_validator("game_id")(_check_target)
    _check_client = field_validator("device_id")(_check_device)

    @field_validator("device_id", mode="before")
    @classmethod
    def _inherit_device(cls, value, info: ValidationInfo):
        # 继承是整个目标，不能把上一个独立实例一起带到托管上。
        return "-" if info.data.get("game_id") == "@parent" else value


def filter_games(hints, script, *, account=False):
    if not script:
        return hints
    for hint in hints.get("game", ()):
        if hint["field"] == "device_id":
            # 由插件游戏区块按草稿目标加载，继承标记不传给宿主设备接口。
            hint.pop("endpoint", None)
            hint.pop("deps", None)
        if hint["field"] != "game_id":
            continue
        hint["options"] = [
            option
            for option in hint.get("options", ())
            if option["value"] != "-"
            and allowed(script, option["value"], account=account)
        ]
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
