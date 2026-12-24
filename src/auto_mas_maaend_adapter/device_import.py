"""托管未选游戏设备时，按 MaaEnd 已保存的设备匹配游戏管理里的条目并绑定。"""

import json
import os
from collections.abc import Iterable
from pathlib import Path
from uuid import UUID

from auto_mas_core.host.config import config_manager
from auto_mas_core.host.utils import get_logger

from .config import MaaEndConfig
from .config.binding import PC, compatible

logger = get_logger("MaaEnd 设备导入")


def saved_devices(root: Path) -> list[dict]:
    """读取 MaaEnd 各实例保存的设备，MAS 实例与当前实例优先。"""
    try:
        data = json.loads((root / "config/mxu-MaaEnd.json").read_text("utf-8-sig"))
        active = data.get("lastActiveInstanceId")

        def rank(instance: dict) -> int:
            if instance.get("id") == "automas" or instance.get("name") == "AUTO-MAS":
                return 0
            return 1 if instance.get("id") == active else 2

        return [
            saved
            for instance in sorted(data.get("instances") or [], key=rank)
            if isinstance(saved := instance.get("savedDevice"), dict)
        ]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def _same_path(left, right) -> bool:
    def key(path):
        return os.path.normcase(str(Path(path).resolve()))

    return key(left) == key(right)


def match_device(
    controller: str, saved: Iterable[dict], games: Iterable
) -> tuple[UUID, UUID] | None:
    """按程序路径或 ADB 地址找唯一对应的设备；找不到或有多个时不猜。"""
    games = [game for game in games if compatible(controller, game)]
    for entry in saved:
        if controller == PC:
            if not (expected := entry.get("connectedProgramPath")):
                continue
            found = [
                (game.uid, uid)
                for game in games
                if game.info.path and _same_path(game.info.path, expected)
                for uid in game.devices.keys()
            ]
        else:
            if not (address := entry.get("adbDeviceAddress")):
                continue
            found = [
                (game.uid, uid)
                for game in games
                for uid, device in game.devices.items()
                if device.info.adb_address == address
            ]
        if len(found) == 1:
            return found[0]
    return None


async def import_saved_device(script: MaaEndConfig) -> bool:
    """只填空着的绑定：用户选过的、或因目标失效而清空的都不改。"""
    binding = script.game
    root = script.info.path
    if (
        script.deleted
        or root is None
        or binding.game_id != "-"
        or binding.unavailable_reason
    ):
        return False
    try:
        target = match_device(
            script.game_settings.controller_type,
            saved_devices(root),
            list(config_manager.get_collection("games").values()),
        )
        if target is None:
            return False
        script.game.game_id, script.game.device_id = target
        await script.commit()
        # 未选择的账号原本就跟着 MaaEnd 的设备走，一并改为继承托管。
        for user in script.users.values():
            if user.game.game_id == "-" and not user.game.unavailable_reason:
                user.game.game_id = "@parent"
                await user.commit()
    except Exception as error:
        logger.opt(exception=True).warning(f"导入 MaaEnd 设备配置失败：{error}")
        return False
    logger.info(f"已按 MaaEnd 保存的设备绑定游戏：{script.info.name}")
    return True
