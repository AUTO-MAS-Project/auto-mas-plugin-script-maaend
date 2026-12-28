"""终末地设备更新归属本轮托管，不写入脚本程序的配置或下载清单。"""

from dataclasses import dataclass, field
from uuid import UUID

from .config.binding import PC, compatible


@dataclass
class DeviceUpdates:
    # 即便设备 UID 没变，移动游戏或切换渠道后也必须复核新目标。
    results: dict[tuple[UUID, UUID, str, str, str], str | None] = field(
        default_factory=dict
    )

    async def ensure(self, script, device) -> str | None:
        game = device.control.config
        if not compatible(PC, game, device.device_uid):
            return "所选设备与终末地不匹配"
        info = game.info
        key = (
            game.uid,
            device.device_uid,
            info.channel,
            str(info.path),
            str(getattr(info, "launcher_path", None)),
        )
        if key in self.results:
            return self.results[key]

        # 旧版鹰角插件也有同名手动动作，但拒绝托管票据。仅新版声明设备更新能力。
        supports_updates = callable(getattr(device.control, "can_update_game", None))
        error = None
        try:
            result = (
                await device.control.update_game(
                    device.device_uid, ticket=device.ticket
                )
                if supports_updates
                else "unsupported"
            )
            if result == "unsupported":
                message = "当前入口不支持独立预更新，启动时由游戏平台或启动器处理"
            elif result == "running":
                message = "游戏已在运行，跳过预更新，启动时复核目标窗口"
            elif result in ("updated", "ready"):
                message = "游戏更新完成" if result == "updated" else "游戏已就绪"
            else:
                raise RuntimeError("鹰角插件未确认更新结果")
        except Exception as exc:
            error = f"终末地（{info.channel}）游戏更新失败：{exc or type(exc).__name__}"
            message = error
        self.results[key] = error
        await script.append_log(f"{info.name}：{message}\n")
        return error


def prefetch_device(config):
    """只向宿主请求默认 PC 设备。安卓与脚本程序的预下载流程保持不变。"""
    if config.game_settings.controller_type != PC or config.game.unavailable_reason:
        return None

    async def prepare(script, device):
        updates = DeviceUpdates()
        await updates.ensure(script, device)
        return updates

    return prepare
