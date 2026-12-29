#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#
#   This file is part of AUTO-MAS.
#
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#   GNU Affero General Public License for more details.
#
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

"""MaaEnd 托管配置与旧版字段迁移。"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path as NativePath
from typing import Annotated, ClassVar, Literal

from auto_mas_core import DeclarativeBlock, Plugin, PluginBlock, ScriptEntry, ui
from auto_mas_core.host.config import (
    ConfigCollection,
    ConfigGroup,
    Trigger,
    UiVisibility,
    collection,
    encrypted,
    trigger,
    trigger_field,
    ui_visibility,
    virtual_field,
)
from auto_mas_core.host.config_types import (
    STANDARD_BLOCKED_DIRS,
    FolderPath,
    path_policy,
)
from auto_mas_core.host.models_config_shared import none_as
from pydantic import Field, model_validator

from .binding import PC, DeviceChoice, ScriptTarget, normalize_choice, restore_choice
from .user import MaaEndUserConfig

MaaEndInstallPath = Annotated[
    NativePath | None, path_policy(kind="folder", blocked_dirs=STANDARD_BLOCKED_DIRS)
]
"""保留更新中断时暂缺的安装路径，供恢复入口定位相邻的原安装备份。"""


class MaaEndConfig(ScriptEntry):
    # PC 默认设备只用于解析账号目标，原生 game 保留给安卓托管。
    ui_blocks = (
        DeclarativeBlock(("info", "action")),
        PluginBlock("game", ("game_settings", "game", "selection")),
        DeclarativeBlock(("execution_session", "run", "program_update")),
    )

    class GameFields(ConfigGroup):
        controller_type: str = Field(default="", description="控制器类型")

        close_on_manual_stop: Annotated[bool, ui(span=6)] = Field(
            default=False, description="手动结束任务时关闭游戏"
        )

        wait_time: Annotated[
            int,
            Field(ge=60, le=9999),
            none_as(60),
            ui(span=6, show_when={"game_settings.controller_type": ["Win32-Front"]}),
        ] = Field(default=60, description="启动等待时间（秒）")

        set_resolution: Annotated[
            bool,
            ui(span=6, show_when={"game_settings.controller_type": ["Win32-Front"]}),
        ] = Field(default=False, description="启动时设置分辨率")

        auto_hdr: Annotated[
            Literal["Unchanged", "Disable", "Enable"],
            ui(span=6, show_when={"game_settings.controller_type": ["Win32-Front"]}),
        ] = Field(default="Unchanged", description="启动时的自动 HDR")

    game: Annotated[
        ScriptTarget, ui(visibility=lambda entry: entry._native_visibility())
    ] = Field(default_factory=ScriptTarget)
    # 冻结分组使其作为任务输入下发，编辑时仍允许按字段保存。
    selection: Annotated[
        DeviceChoice, ui(visibility=lambda entry: entry._pc_visibility())
    ] = Field(default_factory=DeviceChoice, frozen=True)
    game_settings: GameFields = Field(default_factory=GameFields)

    @ui_visibility("game_settings.controller_type")
    def _controller_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.info.path else UiVisibility.DISABLE

    def _pc_visibility(self) -> UiVisibility:
        return (
            UiVisibility.SHOW
            if self.game_settings.controller_type == PC
            else UiVisibility.HIDE
        )

    def _native_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE
            if self.game_settings.controller_type == PC
            else self._game_visibility()
        )

    def _game_visibility(self) -> UiVisibility:
        from .binding import ANDROID

        return (
            UiVisibility.SHOW
            if self.game_settings.controller_type in (PC, *ANDROID)
            else UiVisibility.HIDE
        )

    @virtual_field("game.expect")
    def _get_game_expect(self):
        from .binding import expectation

        return expectation(self, self.game)

    @virtual_field("ui.hints")
    def _get_ui_hints(self):
        from .binding import ANDROID, filter_games

        hints = filter_games(super()._get_ui_hints(), self)
        for hint in hints.get("run", ()):
            if (
                hint["field"] == "account_transition_method"
                and self.game_settings.controller_type not in ANDROID
            ):
                hint["options"] = [
                    option
                    for option in hint["options"]
                    if option["value"] != "ExitEmulator"
                ]
        order = (
            "info",
            "game_settings",
            "selection",
            "game",
            "execution_session",
            "run",
            "program_update",
        )
        return {key: hints[key] for key in order if key in hints} | hints

    related_config: ClassVar = {}

    class Action(ConfigGroup):
        import_native: Annotated[Trigger, ui(action_ref="@header")] = trigger(
            timeout=300, description="导入原生配置"
        )

    action: Action = Field(default_factory=Action)

    @ui_visibility("action.import_native")
    def _import_native_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.info.path else UiVisibility.HIDE

    @trigger_field("action.import_native", finish_on_cancel=True)
    async def import_native(self) -> None:
        from ..config_service import import_native_config

        await import_native_config(self)

    class InfoFields(ScriptEntry.Info):
        name: Annotated[str, ui(span=8)] = Field(
            default_factory=lambda: "新 MaaEnd 托管", description="MaaEnd 托管名称"
        )

        # 目录切换中断时路径可能暂时不存在，必须保留以便运行前恢复原安装。
        path: Annotated[MaaEndInstallPath, ui(span=16)] = Field(
            default_factory=lambda: None, description="MaaEnd 路径"
        )

    info: InfoFields = Field(default_factory=InfoFields)

    class RunFields(ConfigGroup):
        account_transition_method: Literal["ExitGame", "NoAction", "ExitEmulator"] = (
            Field(default="ExitGame", description="账号切换方式")
        )
        hard_time_limit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default=120, description="单账号总时限（分钟）"
        )
        run_time_limit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default=10, description="日志停滞超时（分钟）"
        )
        run_times_limit: Annotated[int, Field(ge=1, le=9999), none_as(1)] = Field(
            default=3, description="每阶段最多尝试次数"
        )
        proxy_times_limit: Annotated[int, Field(ge=0, le=9999), none_as(0)] = Field(
            default=0, description="每日代理次数上限"
        )
        if_save_log_bundle: Annotated[bool, ui(span=8)] = Field(
            default=False, description="失败时保存日志包"
        )
        failure_replay_enabled: Annotated[bool, ui(span=8)] = Field(
            default=False, description="失败时保存 OBS 回放"
        )
        log_bundle_path: Annotated[
            FolderPath, ui(span=16, show_when={"run.if_save_log_bundle": [True]})
        ] = Field(default=None, description="日志包保存目录")

    run: RunFields = Field(default_factory=RunFields)

    @ui_visibility("run.failure_replay_enabled")
    def _failure_replay_visibility(self) -> UiVisibility:
        return (
            UiVisibility.SHOW
            if Plugin.services.get("obs.save_replay") is not None
            else UiVisibility.HIDE
        )

    class UpdateFields(ConfigGroup):
        takeover_enabled: Annotated[bool, ui(span=8)] = Field(
            default=False, description="运行前由 MAS 更新 MaaEnd"
        )
        channel: Annotated[
            Literal["stable", "beta"],
            ui(show_when={"program_update.takeover_enabled": [True]}),
        ] = Field(default="stable", description="更新通道")
        package_mode: Annotated[
            Literal["full", "incremental"],
            ui(show_when={"program_update.takeover_enabled": [True]}),
        ] = Field(default="full", description="安装包类型")
        mirror_chyan_cdk: Annotated[
            str,
            encrypted(),
            ui(
                secret=True,
                span=16,
                show_when={"program_update.takeover_enabled": [True]},
            ),
        ] = Field(default="", description="Mirror 酱 CDK")

    program_update: UpdateFields = Field(default_factory=UpdateFields)

    @model_validator(mode="before")
    @classmethod
    def _prepare_input(cls, value):
        if isinstance(value, dict):
            game = value.get("game")
            if value.keys() & {"Info", "Game", "Run", "Update", "UserData"} or (
                isinstance(game, dict)
                and game.keys() & cls.GameFields.model_fields.keys()
            ):
                value = cls.normalize_payload(value)
        return super()._prepare_input(value)

    @classmethod
    def normalize_payload(cls, data):
        data = deepcopy(data)
        if "UserData" in data:
            data.setdefault("users", data.pop("UserData"))
        sub = data.get("SubConfigsInfo")
        if isinstance(sub, dict) and "UserData" in sub:
            sub.setdefault("users", sub.pop("UserData"))
        # 已使用小写键的调试版本也要迁移，保留当前显式值和原始绑定。
        game = data.get("game")
        if isinstance(game, dict):
            for field in cls.GameFields.model_fields:
                if field in game:
                    data.setdefault("game_settings", {}).setdefault(
                        field, game.pop(field)
                    )
        # 旧键仅在载入时消费，保留已迁移值（包括显式关闭和空字符串）。
        for old_group, group, keys in (
            ("Info", "info", {"Name": "name", "Path": "path"}),
            (
                "Game",
                "game_settings",
                {
                    "ControllerType": "controller_type",
                    "WaitTime": "wait_time",
                    "SetResolution": "set_resolution",
                    "AutoHDR": "auto_hdr",
                    "close_on_manual_stop": "close_on_manual_stop",
                },
            ),
            (
                "Run",
                "run",
                {
                    "HardTimeLimit": "hard_time_limit",
                    "RunTimeLimit": "run_time_limit",
                    "RunTimesLimit": "run_times_limit",
                    "ProxyTimesLimit": "proxy_times_limit",
                    "IfSaveLogBundle": "if_save_log_bundle",
                    "LogBundlePath": "log_bundle_path",
                    "failure_replay_enabled": "failure_replay_enabled",
                    "account_transition_method": "account_transition_method",
                },
            ),
            (
                "Update",
                "program_update",
                {
                    "TakeoverEnabled": "takeover_enabled",
                    "Channel": "channel",
                    "PackageMode": "package_mode",
                    "MirrorChyanCDK": "mirror_chyan_cdk",
                },
            ),
        ):
            legacy = data.pop(old_group, None)
            if not isinstance(legacy, dict):
                continue
            values = data.setdefault(group, {})
            for old, current in keys.items():
                if old in legacy:
                    values.setdefault(current, legacy[old])
            if old_group == "Run":
                method = legacy.get("TaskTransitionMethod")
                if method in ("NoAction", "ExitGame"):
                    values.setdefault("account_transition_method", method)
        if data.get("game_settings", {}).get("controller_type") == PC:
            legacy = data.pop("game", {})
            data.setdefault("selection", legacy)
        run_data = data.get("run") or {}
        if (
            run_data.get("account_transition_method") == "ExitEmulator"
            and (data.get("game_settings") or {}).get("controller_type")
            == "Win32-Front"
        ):
            run_data["account_transition_method"] = "ExitGame"
        return data

    async def _activate_from_payload(self, payload, *, regenerate_uuids=False):
        data = type(self).normalize_payload(payload)
        restore_choice(data)
        await super()._activate_from_payload(data, regenerate_uuids=regenerate_uuids)

    users: ConfigCollection[MaaEndUserConfig] = collection(MaaEndUserConfig)


@MaaEndConfig.connect(phase="runtime", group="game_settings", field="controller_type")
async def reset_controller_options(sender, event):
    from .binding import ANDROID, allowed

    if (
        sender.game_settings.controller_type not in ANDROID
        and sender.run.account_transition_method == "ExitEmulator"
    ):
        sender.run.account_transition_method = "ExitGame"
        await sender.commit()
    if (
        not allowed(sender, sender.game.game_id)
        or sender.game_settings.controller_type == PC
    ):
        sender.game.game_id = "-"
        sender.game.device_id = "-"
        await sender.commit()
    for owner in sender.users.values():
        if not allowed(sender, owner.selection.game_id, account=True):
            owner.selection.game_id = "-"
            owner.selection.device_id = "-"
            await owner.commit()


for _field in ("game_id", "device_id"):
    MaaEndConfig.connect(
        normalize_choice, phase="runtime", group="selection", field=_field
    )
