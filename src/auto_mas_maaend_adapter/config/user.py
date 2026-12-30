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

"""MaaEnd 账号配置，保留原字段名并投影插件基类字段。"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, tzinfo
from typing import Annotated, Any, ClassVar, Literal
from uuid import UUID

from auto_mas_core import (
    DeclarativeBlock,
    PluginBlock,
    TagItem,
    UiVisibility,
    UserEntry,
    ui,
    ui_visibility,
)
from auto_mas_core.host.config import (
    ConfigCollection,
    ConfigGroup,
    Trigger,
    UiHintsMap,
    Virtual,
    collection,
    encrypted,
    legacy,
    ref,
    trigger,
    trigger_field,
    tz,
    virtual_field,
)
from auto_mas_core.host.config_types import (
    FilePath,
    JsonDictString,
    JsonListString,
    WindowsNameString,
)
from auto_mas_core.host.models_config_queue import Webhook
from auto_mas_core.host.models_config_shared import (
    ProxyStatus,
    migrate_maaend_sanity_tasks,
    none_as,
    normalize_maaend_plan_key,
)
from auto_mas_core.host.utils import UTC4
from auto_mas_core.host.utils import constants as _utils_constants
from pydantic import Field, PrivateAttr, model_validator
from pydantic.alias_generators import to_snake

from ..resource_loader import CLOUD_WEB_CONTROLLER
from .binding import (
    PC,
    AccountTarget,
    DeviceChoice,
    default_binding,
    normalize_choice,
)
from .plan import MaaEndPlanConfig

_LEGACY_SANITY_TASK_TYPES = (
    "OperatorProgression",
    "WeaponProgression",
    "CrisisDrills",
    "Essence",
)
_LEGACY_ESSENCE_MENUS = ("Random", "Location", "Target")


# 旧配置转换归本专项维护，不调用宿主私有迁移函数。
def _normalize_maaend_sanity_task_type(task_data: object) -> None:
    """将旧版 MaaEnd 理智任务配置迁移到当前结构"""

    if not isinstance(task_data, dict):
        return

    sanity_task_type = task_data.get("SanityTaskType")
    if sanity_task_type == "ProtocolSpace":
        protocol_space_tab = task_data.get("ProtocolSpaceTab")
        if protocol_space_tab in _LEGACY_SANITY_TASK_TYPES[:-1]:
            task_data["SanityTaskType"] = protocol_space_tab

    if task_data.get("SanityTaskType") not in _LEGACY_SANITY_TASK_TYPES:
        return

    # 2.28+ 将基质模式拆为 AutoEssenceMenu；旧用户配置只有地点字段。
    menu = task_data.get("AutoEssenceMenu")
    if menu not in _LEGACY_ESSENCE_MENUS:
        target_weapons = task_data.get("AutoEssenceTargetWeapons")
        if isinstance(target_weapons, list) and target_weapons:
            task_data["AutoEssenceMenu"] = "Target"
        elif isinstance(task_data.get("AutoEssenceSpecifiedLocation"), str):
            task_data["AutoEssenceMenu"] = "Location"


# 专项自行生成账号标签，不依赖宿主私有展示函数。
def _tag_last_status(status: object) -> str:
    """「上次」标签文案。存储值的默认是「未知」，但从没跑过的用户显示「未知」很怪，
    页面上写成「未运行」；其余状态（成功 / 失败 / 运行中）原样。"""

    text = str(status or "").strip()
    return "未运行" if text in ("", "未知") else text


def _tag_notes(config: Any) -> dict:
    """备注标签。"""
    notes = config.info.notes
    return {
        "text": (f"备注：{notes}" if len(notes) <= 20 else f"备注：{notes[:20]}..."),
        "color": "default",
    }


def _tag_proxy(config: Any, label: str = "日常", tz: tzinfo = UTC4) -> dict:
    """上次代理标签（默认使用东4区时间，tz 为游戏日时区），label 区分日常/任务文案。"""
    if (
        config.data.last_proxy_date.astimezone(tz).date() == datetime.now(tz=tz).date()
        and config.data.proxy_times > 0
    ):
        return {"text": f"{label}：已代理{config.data.proxy_times}次", "color": "green"}
    return {"text": f"{label}：未代理", "color": "orange"}


def _tag_remained_days(config: Any) -> dict:
    """剩余天数标签。"""
    remained_day = config.info.remained_day
    if remained_day == -1:
        tag_color = "default"
    elif remained_day == 0:
        tag_color = "red"
    elif remained_day <= 3:
        tag_color = "orange"
    elif remained_day <= 7:
        tag_color = "yellow"
    elif remained_day <= 30:
        tag_color = "blue"
    else:
        tag_color = "green"
    return {
        "text": (
            f"剩余天数：{remained_day}天" if remained_day >= 0 else "剩余天数：无期限"
        ),
        "color": tag_color,
    }


class MaaEndUserConfig(UserEntry):
    ui_blocks = (
        PluginBlock("user", ("info", "selection", "task", "action")),
        DeclarativeBlock(("notify",)),
    )

    # 冻结分组使其作为任务输入下发，编辑时仍允许按字段保存。
    selection: Annotated[
        DeviceChoice, ui(visibility=lambda entry: entry._game_visibility())
    ] = Field(default_factory=DeviceChoice, frozen=True)

    def _effective_binding(self):
        script = self.parent.parent if self.parent is not None else None
        if script is not None and self.selection.game_id == "@parent":
            if script.game_settings.controller_type == PC:
                return script.selection
            # 旧宿主清空默认游戏时会改写所有 @parent。只投影空值，保留真实继承选择。
            if script.game.game_id == "-":
                return script.game
        return self.selection

    @virtual_field("game.game_id")
    def _resolved_game(self):
        return self._effective_binding().game_id

    @virtual_field("game.device_id")
    def _resolved_device(self):
        return self._effective_binding().device_id

    @virtual_field("game.unavailable_reason")
    def _resolved_reason(self):
        return self._effective_binding().unavailable_reason

    @ui_visibility("game.device_id")
    def _inherited_device_visibility(self) -> UiVisibility:
        # 账号可从继承直接改绑到另一实例，两个字段由同一笔草稿成对保存。
        return self._game_visibility()

    game: Annotated[
        AccountTarget, ui(visibility=lambda entry: entry._game_visibility())
    ] = Field(default_factory=AccountTarget)

    def _game_visibility(self) -> UiVisibility:
        script = self.parent.parent if self.parent is not None else None
        return script._game_visibility() if script else UiVisibility.HIDE

    @virtual_field("game.expect")
    def _get_game_expect(self):
        from .binding import expectation

        return expectation(
            self.parent.parent if self.parent is not None else None, self.game
        )

    related_config: ClassVar = {}

    @ui_visibility("action.import_native")
    def _import_native_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE
            if self.info.mode == _utils_constants.BASE_NATIVE
            else UiVisibility.SHOW
        )

    @trigger_field("action.import_native", finish_on_cancel=True)
    async def import_native(self) -> None:
        from ..config_service import import_native_config

        await import_native_config(self)

    class DataFields(ConfigGroup):
        last_proxy_date: Annotated[datetime, tz(UTC4), ui(format="date")] = Field(
            default_factory=lambda: datetime(2000, 1, 1, tzinfo=UTC4),
            description="上次代理日期",
        )
        proxy_times: Annotated[int, Field(ge=0, le=9999)] = Field(
            default=0, description="代理次数"
        )
        last_proxy_status: ProxyStatus = Field(
            default="未知", description="上次代理状态"
        )
        period_task_records: JsonDictString = Field(
            default_factory=lambda: "{ }",
            description="MaaEnd 每日任务完成记录，结构为 daily -> task name -> 日期",
        )

    data: DataFields = Field(default_factory=DataFields)

    @model_validator(mode="before")
    @classmethod
    def _prepare_input(cls, value):
        """旧版同时保存了基类默认值和专项设置，读取专项实际使用的值。"""
        if isinstance(value, dict) and ("Task" in value or "Data" in value):
            value = cls.normalize_payload(value)
        if isinstance(value, dict) and ("Info" in value or "Notify" in value):
            value = dict(value)
            if isinstance(value.get("Info"), dict) and isinstance(
                value.get("info"), dict
            ):
                metadata = dict(value["info"])
                for old, current in (
                    ("Base", "mode"),
                    ("Mode", "mode"),
                    ("IfQuickConfig", "if_quick_config"),
                ):
                    if old in value["Info"]:
                        metadata.pop(current, None)
                value["info"] = metadata
            if "Notify" in value:
                value.pop("notify", None)
        return super()._prepare_input(value)

    class Action(ConfigGroup):
        import_native: Trigger = trigger(timeout=300, description="导入原生配置")

    action: Action = Field(default_factory=Action)

    class InfoFields(UserEntry.Info):
        config_path: Virtual[str] = None
        name: Annotated[WindowsNameString, legacy(group="Info", name="Name")] = Field(
            default_factory=lambda: "新账号", description="账号名称"
        )
        notes: Annotated[
            str, legacy(group="Info", name="Notes"), ui(widget="textarea")
        ] = Field(default_factory=lambda: "无", description="备注")
        remained_day: Annotated[
            int,
            Field(ge=-1, le=9999),
            none_as(-1),
            legacy(group="Info", name="RemainedDay"),
        ] = Field(default_factory=lambda: -1, description="剩余天数")
        enabled: Annotated[bool, legacy(group="Info", name="Status")] = Field(
            default_factory=lambda: True, description="是否启用"
        )
        id: Annotated[str, encrypted(), legacy(group="Info", name="Id")] = Field(
            default_factory=lambda: "", description="账号ID"
        )
        password: Annotated[str, encrypted(), legacy(group="Info", name="Password")] = (
            Field(default_factory=lambda: "", description="密码")
        )
        if_script_after_task: Annotated[
            bool, legacy(group="Info", name="IfScriptAfterTask")
        ] = Field(default_factory=lambda: False, description="是否在任务后执行脚本")
        if_script_before_task: Annotated[
            bool, legacy(group="Info", name="IfScriptBeforeTask")
        ] = Field(default_factory=lambda: False, description="是否在任务前执行脚本")
        script_after_task: Annotated[
            FilePath, legacy(group="Info", name="ScriptAfterTask")
        ] = Field(default_factory=lambda: None, description="任务后脚本路径")
        script_before_task: Annotated[
            FilePath, legacy(group="Info", name="ScriptBeforeTask")
        ] = Field(default_factory=lambda: None, description="任务前脚本路径")
        mode: Annotated[
            Literal["shared", "independent", "native"],
            legacy(
                group="Info",
                name="Mode",
                convert=_utils_constants.normalize_base_source,
            ),
            legacy(group="Info", name="Base"),
        ] = Field(
            default_factory=lambda: "shared",
            description="base 来源（shared=共享/independent=独立/native=原生）",
        )
        if_quick_config: Annotated[bool, legacy(group="Info", name="IfQuickConfig")] = (
            Field(default_factory=lambda: True, description="是否启用覆写常规配置")
        )
        server: Annotated[str, legacy(group="Info", name="Resource")] = Field(
            default_factory=lambda: "官服",
            description="MaaEnd 启动服务器选项原值，官服为旧配置兼容值",
        )
        sanity_strategy: Annotated[
            Literal["MAS", "Native", "Inventory"],
            legacy(group="Info", name="SanityStrategy"),
        ] = Field(
            default="Inventory",
            description="协议空间策略：库存保持、指定任务或原生配置",
        )
        task_plan: Annotated[
            UUID | str,
            ref(
                "PlanConfig",
                default="Fixed",
                allow_values=("Fixed",),
                entry_types=(MaaEndPlanConfig,),
                display_field="info.name",
            ),
        ] = Field(default="Fixed", description="按日任务覆写计划表")
        sanity_mode: Annotated[
            UUID | str,
            ref(
                "PlanConfig",
                default="Fixed",
                allow_values=("Fixed",),
                entry_types=(MaaEndPlanConfig,),
                display_field="info.name",
            ),
            legacy(group="Info", name="SanityMode"),
        ] = Field(default_factory=lambda: "Fixed", description="理智任务配置模式")
        auto_essence_mode: Annotated[
            UUID | str,
            ref(
                "PlanConfig",
                default="Fixed",
                allow_values=("Fixed", "Native"),
                entry_types=(MaaEndPlanConfig,),
                display_field="info.name",
            ),
            legacy(group="Info", name="AutoEssenceMode"),
        ] = Field(default_factory=lambda: "Fixed", description="基质刷取配置模式")

    info: InfoFields = Field(default_factory=InfoFields)

    class NotifyFields(UserEntry.Notify):
        if_send_inventory: Annotated[
            bool,
            legacy(group="Notify", name="IfSendInventory"),
            ui(visibility=lambda entry: entry._notify_visibility()),
        ] = Field(default=False, description="是否推送本轮养成材料状态")
        if_send_statistic: Annotated[
            bool,
            legacy(group="Notify", name="IfSendStatistic"),
            ui(visibility=lambda entry: entry._notify_visibility()),
        ] = Field(default_factory=lambda: False, description="是否发送统计信息")
        push_log_mode: Annotated[
            Literal["关闭", "逐条", "汇总"],
            legacy(group="Notify", name="PushLogMode"),
            ui(visibility=lambda entry: entry._notify_visibility()),
        ] = Field(
            default_factory=lambda: "汇总",
            description="任务报告节点详情的推送模式（log_box 采集的关键节点）： 关闭 = 不采集；逐条 = 采集并逐条带回时间戳；汇总 = 采集并按状态聚合",
        )

    notify: NotifyFields = Field(default_factory=NotifyFields)

    class TaskFields(ConfigGroup):
        supply_plan_limits: JsonDictString = Field(
            default_factory=lambda: json.dumps(
                _utils_constants.MAAEND_INVENTORY_TARGET_DEFAULTS
            ),
            description="上游库存目标输入值，原字段名与字符串值透传",
        )
        protocol_space_obtain_mode_claim: str = Field(
            default="ObtainScaling2", description="库存任务领取方式，由 MaaEnd 声明"
        )

        auto_collect_common_routes: Any = Field(
            description="自动采集通用资源路线", default_factory=lambda: None
        )

        auto_collect_mode: Literal["Distributed", "Concentrated"] = Field(
            description="自动采集路线安排：分散或集中",
            default_factory=lambda: "Distributed",
        )

        auto_collect_routes: Any = Field(
            description="自动采集区域资源路线", default_factory=lambda: None
        )

        auto_essence_menu: Literal["Random", "Location", "Target"] = Field(
            description="基质刷取模式", default_factory=lambda: "Location"
        )

        auto_essence_specified_location: str = Field(
            description="基质刷取指定地点", default_factory=lambda: ""
        )

        auto_essence_target_weapons: list[str] = Field(
            description="基质目标武器 ID 列表", default_factory=lambda: []
        )

        crisis_drills: str = Field(
            description="危境预演任务，由 MaaEnd 声明",
            default="AdvancedProgression1",
            min_length=1,
        )

        daily_once_tasks: JsonListString = Field(
            description="每日正常完成一次后当天跳过的 MaaEnd 任务名列表（JSON 字符串）",
            default_factory=lambda: "[ ]",
        )

        if_auto_collect: bool = Field(
            description="自动采集", default_factory=lambda: True
        )

        if_auto_eco_farm: bool = Field(
            description="生态农场", default_factory=lambda: True
        )

        if_auto_sell: bool = Field(
            description="售卖弹性物资", default_factory=lambda: True
        )

        if_auto_stock_staple: bool = Field(
            description="购买稳定物资", default_factory=lambda: True
        )

        if_auto_stockpile: bool = Field(
            description="自动囤货", default_factory=lambda: True
        )

        if_auto_use_sp_medication: bool = Field(
            description="应急理智加强剂", default_factory=lambda: True
        )

        if_credit_shopping_n2: bool = Field(
            description="信用点购物", default_factory=lambda: True
        )

        if_daily_rewards: bool = Field(
            description="日常奖励领取", default_factory=lambda: True
        )

        if_delivery_jobs: bool = Field(
            description="转交委托", default_factory=lambda: True
        )

        if_dijiang_rewards: bool = Field(
            description="基建任务", default_factory=lambda: True
        )

        if_environment_monitoring: bool = Field(
            description="环境监测", default_factory=lambda: True
        )

        if_pull_count_calculator: bool = Field(
            description="抽数计算", default_factory=lambda: False
        )

        if_resource_recycle_station: bool = Field(
            description="资源回收站", default_factory=lambda: True
        )

        if_protocol_space: bool = Field(
            default=True, description="协议空间（库存保持）"
        )

        if_auto_essence: bool = Field(default=False, description="基质刷取")

        if_seize_delivery_jobs: bool = Field(
            description="抢委托送货", default_factory=lambda: True
        )

        if_sell_product: bool = Field(
            description="售卖产品", default_factory=lambda: True
        )

        if_trial_of_swordmancy: bool = Field(
            description="选剑演武", default_factory=lambda: True
        )

        if_visit_friends: bool = Field(
            description="拜访好友", default_factory=lambda: True
        )

        operator_progression: Literal[
            "OperatorEXP", "Promotions", "T-Creds", "SkillUp"
        ] = Field(description="干员养成任务", default_factory=lambda: "OperatorEXP")

        rewards_set_option: Literal["RewardsSetA", "RewardsSetB"] = Field(
            description="奖励组选项", default_factory=lambda: "RewardsSetA"
        )

        sanity_task_type: Literal[
            "OperatorProgression", "WeaponProgression", "CrisisDrills", "Essence"
        ] = Field(
            description="理智任务类型", default_factory=lambda: "OperatorProgression"
        )

        seize_delivery_jobs_commission_source: Literal[
            "Unlimited", "WulingCity", "TestArea"
        ] = Field(
            description="抢委托送货委托接收点", default_factory=lambda: "Unlimited"
        )

        seize_delivery_jobs_reward: Annotated[float, Field(ge=0, le=9999)] = Field(
            description="抢委托送货最低接取价格（万）",
            default_factory=lambda: 15.9,
        )

        weapon_progression: Literal["WeaponEXP", "WeaponTune"] = Field(
            description="武器养成任务", default_factory=lambda: "WeaponEXP"
        )

    task: TaskFields = Field(default_factory=TaskFields)
    custom_webhooks: Annotated[
        ConfigCollection[Webhook], legacy(group="", name="Notify_CustomWebhooks")
    ] = collection(Webhook)
    _maaend_crisis_drills_labels: dict[str, str] = PrivateAttr(default_factory=dict)
    _maaend_server_options: list[dict[str, str]] = PrivateAttr(default_factory=list)

    @ui_visibility("info.server")
    def _login_server_visibility(self) -> UiVisibility:
        from .script import MaaEndConfig

        collection = self.parent
        script = collection.parent if collection is not None else None
        if isinstance(
            script, MaaEndConfig
        ) and script.game_settings.controller_type in (PC, CLOUD_WEB_CONTROLLER):
            return UiVisibility.HIDE
        return UiVisibility.SHOW

    def cache_maaend_resource(self, resource: dict[str, Any], controller: str) -> None:
        """缓存 MaaEnd 动态资源的展示文本。"""
        self._maaend_crisis_drills_labels = {
            str(item["value"]): str(item["label"])
            for item in resource.get("crisisDrills", [])
        }
        self._maaend_server_options = (
            resource.get("servers", [])
            if resource.get("controllerTypes", {}).get(controller) == "Win32"
            else [{"value": "官服", "label": "官服"}]
        )

    @virtual_field("ui.hints")
    def _get_ui_hints(self) -> UiHintsMap:
        hints = super()._get_ui_hints()
        if self._maaend_server_options:
            options = list(self._maaend_server_options)
            # 配置可先于本体升级或切换；未知旧值仍应原样展示和保存。
            if self.info.server not in {item["value"] for item in options}:
                options.insert(
                    0, {"value": self.info.server, "label": self.info.server}
                )
            for hint in hints.get("info", ()):
                if hint["field"] == "server":
                    hint.update(component="select", options=options)
        from .binding import filter_games

        return filter_games(
            hints, self.parent.parent if self.parent is not None else None, user=self
        )

    def get_effective_day_overrides(
        self, now: datetime | None = None
    ) -> dict[str, Any]:
        if self.info.task_plan == "Fixed":
            return {}
        plan = self.related_config.get("PlanConfig", {}).get(self.info.task_plan)
        if isinstance(plan, MaaEndPlanConfig):
            return plan.get_current_overrides(now)
        return {}

    def get_effective_sanity_task_key(
        self, now: datetime | None = None
    ) -> tuple[dict[str, Any], str]:
        """获取当前生效的完整 MaaEnd key。"""
        mode = self.info.sanity_mode
        if mode == "Fixed":
            return (
                normalize_maaend_plan_key(
                    {
                        field: getattr(self.task, to_snake(field))
                        for field in _utils_constants.MAAEND_SANITY_TASK_FIELDS
                    }
                ),
                "Fixed",
            )
        try:
            plan = self.related_config["PlanConfig"][mode]
        except (KeyError, ValueError) as e:
            raise ValueError("引用的理智任务计划表不存在") from e
        return (plan.get_current_key(now), str(mode))

    def get_effective_essence_task_key(
        self, now: datetime | None = None
    ) -> dict[str, Any] | None:
        """读取独立基质配置，计划表当天为协议空间时不执行基质。"""
        mode = self.info.auto_essence_mode
        if mode == "Native":
            return None
        if mode == "Fixed":
            return normalize_maaend_plan_key(
                {
                    "SanityTaskType": "Essence",
                    "AutoEssenceMenu": self.task.auto_essence_menu,
                    "AutoEssenceSpecifiedLocation": self.task.auto_essence_specified_location,
                    "AutoEssenceTargetWeapons": self.task.auto_essence_target_weapons,
                }
            )
        try:
            plan = self.related_config["PlanConfig"][mode]
        except (KeyError, ValueError) as error:
            raise ValueError("引用的基质刷取计划表不存在") from error
        key = plan.get_current_key(now)
        return key if key["SanityTaskType"] == "Essence" else None

    def getTags(self) -> list[dict[str, str]]:
        """生成账号摘要标签"""
        tags = []
        tags.append(
            {
                "text": f"上次：{_tag_last_status(self.data.last_proxy_status)}",
                "color": "red" if self.data.last_proxy_status == "失败" else "green",
            }
        )
        tags.append(_tag_proxy(self))
        tags.append(_tag_remained_days(self))
        if not self.info.if_quick_config:
            tags.append(_tag_notes(self))
            return tags

        if self.task.if_protocol_space and self.info.sanity_strategy in (
            "Native",
            "Inventory",
        ):
            label = (
                "库存目标"
                if self.info.sanity_strategy == "Inventory"
                else "MaaEnd 原生策略"
            )
            tags.append({"text": f"协议空间：{label}", "color": "blue"})
        elif self.task.if_protocol_space:
            task_key, _ = self.get_effective_sanity_task_key()
            sanity_task_type = task_key["SanityTaskType"]
            if sanity_task_type != "Essence":
                tags.append(
                    {
                        "text": f"协议空间：{_utils_constants.MAAEND_SANITY_TASK_LABELS[sanity_task_type]}",
                        "color": "blue",
                    }
                )
                detail_key = task_key[sanity_task_type]
                detail_label = self._maaend_crisis_drills_labels.get(
                    detail_key,
                    _utils_constants.MAAEND_SANITY_TASK_DETAIL_LABELS.get(
                        detail_key, detail_key
                    ),
                )
                tags.append({"text": f"详细任务：{detail_label}", "color": "blue"})
                if detail_key in _utils_constants.MAAEND_STAGE_WITH_AB:
                    label = (
                        "奖励组 A"
                        if task_key["RewardsSetOption"] == "RewardsSetA"
                        else "奖励组 B"
                    )
                    tags.append({"text": f"奖励组：{label}", "color": "blue"})
        if self.task.if_auto_essence:
            tags.append({"text": "基质刷取", "color": "blue"})
        tags.append(_tag_notes(self))
        return tags

    @classmethod
    def normalize_payload(cls, data):
        data = migrate_maaend_sanity_tasks(deepcopy(data))
        if "game" in data:
            data.setdefault("selection", data.pop("game"))
        info_data = data.get("Info")
        if isinstance(info_data, dict):
            legacy_base = str(info_data.get("Mode") or "")
            # 旧 Mode 同时决定来源和覆写常规配置开关；已给出的新来源始终优先。
            if "Base" not in info_data and legacy_base == "自定义":
                info_data["Base"] = "independent"
                info_data["IfQuickConfig"] = False
            elif (
                "Base" not in info_data
                and legacy_base in ("简洁", "详细")
                and "SanityMode" not in info_data
            ):
                info_data["Base"] = "shared"
                info_data.pop("IfQuickConfig", None)
        task_data = data.get("Task")
        if isinstance(task_data, dict):
            _normalize_maaend_sanity_task_type(task_data)
        for old, current in (("Task", "task"), ("Data", "data")):
            fields = data.pop(old, None)
            if isinstance(fields, dict):
                target = data.setdefault(current, {})
                for name, value in fields.items():
                    target.setdefault(to_snake(name), value)
        return data

    async def _activate_from_payload(self, payload, *, regenerate_uuids=False):
        """先迁移历史载荷，再交给配置框架激活节点与嵌套集合。"""
        data = type(self).normalize_payload(payload)
        script = self.parent.parent if self.parent is not None else None
        # 仅对新建且未指明选择的账号沿用宿主默认继承。显式的“-”也必须保留。
        if (
            "selection" not in data
            and script is not None
            and default_binding(script).game_id != "-"
        ):
            data["selection"] = {"game_id": "@parent"}
        await super()._activate_from_payload(
            type(self)._prepare_input(data),
            regenerate_uuids=regenerate_uuids,
        )

    @virtual_field("info.tags")
    def compute_tags(self) -> list[TagItem]:
        try:
            return [TagItem(**item) for item in self.getTags()]
        except Exception as exc:
            return [TagItem(text=str(exc), color="red")]

    @virtual_field("info.config_path")
    def plugin_config_path(self) -> str:
        from auto_mas_core import Config

        from .script import MaaEndConfig

        parent = self.parent
        script = parent.parent if parent is not None else None
        if not isinstance(script, MaaEndConfig):
            return ""
        if self.info.mode == "native":
            return str(script.info.path / "config") if script.info.path else ""
        owner = self.uid if self.info.mode == "independent" else "Default"
        return str(Config.data_path / str(script.uid) / str(owner) / "ConfigFile")


for _field in ("game_id", "device_id"):
    MaaEndUserConfig.connect(
        normalize_choice, phase="runtime", group="selection", field=_field
    )
