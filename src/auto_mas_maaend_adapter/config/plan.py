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

"""MaaEnd 计划表配置与专项计划 key。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Annotated, Any, Literal, Optional

from auto_mas_core import PlanEntry
from auto_mas_core.host.config import (
    ConfigGroup,
)
from auto_mas_core.host.config_types import JsonDictString, JsonListString
from auto_mas_core.host.models_config_shared import (
    normalize_maaend_plan_key,
    schema_model,
)
from auto_mas_core.host.utils import constants as _utils_constants
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_pascal, to_snake

_WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
_LEGACY_SLOTS = (
    "ALL",
    *_WEEKDAYS,
    *(f"Day{i}" for i in range(1, schema_model.PLAN_ROTATE_DAYS_MAX + 1)),
)


class PlanDaysConfig(PlanEntry):
    """计划槽位以星期和 DayN 配置分组保存，按当前模式选择生效槽位。"""

    @staticmethod
    def day_group_of(day: str) -> str | None:
        if day in _WEEKDAYS:
            return day
        if day.isdigit() and 1 <= int(day) <= schema_model.PLAN_ROTATE_DAYS_MAX:
            return f"Day{int(day)}"
        return None

    def rotate_days(self) -> int:
        return self.info.rotate_days

    def rotate_group(self, now: datetime) -> str:
        return f"day_{now.date().toordinal() % self.rotate_days() + 1}"

    def current_group(self, now: datetime) -> str:
        mode = self.info.mode
        if mode == "ALL":
            return "all"
        if mode == "Weekly":
            return _WEEKDAYS[now.weekday()].lower()
        if mode == "Rotate":
            return self.rotate_group(now)
        raise ValueError("非法的计划表模式")


class WeeklyKeyPlan(PlanDaysConfig):
    def get_current_key(self, now: datetime | None = None):
        key = getattr(
            self, self.current_group(now or datetime.now(tz=_utils_constants.UTC4))
        ).key
        # 上游 PI 使用原始选项名称，配置键的转换只到这一层。
        return {
            to_pascal(name): value
            for name, value in key.model_dump(exclude_none=True).items()
        }


class MaaEndAutoEssencePlanKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sanity_task_type: Literal["Essence"] = Field(
        default="Essence", description="基质刷取任务类型"
    )
    auto_essence_specified_location: str = Field(
        default="", description="基质刷取指定地点"
    )
    auto_essence_menu: Optional[Literal["Random", "Location", "Target"]] = Field(
        default=None, description="基质刷取模式"
    )
    auto_essence_target_weapons: list[str] = Field(
        default_factory=list, description="基质目标武器 ID 列表"
    )


class MaaEndProtocolSpacePlanKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sanity_task_type: Literal[
        "OperatorProgression", "WeaponProgression", "CrisisDrills"
    ] = Field(default="OperatorProgression", description="协议空间任务类型")
    operator_progression: Literal["OperatorEXP", "Promotions", "T-Creds", "SkillUp"] = (
        Field(default="OperatorEXP", description="干员养成任务")
    )
    weapon_progression: Literal["WeaponEXP", "WeaponTune"] = Field(
        default="WeaponEXP", description="武器养成任务"
    )
    crisis_drills: str = Field(
        default="AdvancedProgression1",
        description="危境预演任务，由 MaaEnd 声明",
        min_length=1,
    )
    rewards_set_option: Literal["RewardsSetA", "RewardsSetB"] = Field(
        default="RewardsSetA", description="奖励组选项"
    )


# 未提供任务类型时使用协议空间模型的默认值；显式类型仍由各分支的 Literal 校验。
MaaEndPlanKey = MaaEndProtocolSpacePlanKey | MaaEndAutoEssencePlanKey


class MaaEndDayOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid")

    if_protocol_space: Optional[bool] = None
    sanity_strategy: Optional[Literal["Inventory", "MAS", "Native"]] = None
    protocol_space_obtain_mode_claim: Optional[str] = None
    if_auto_use_sp_medication: Optional[bool] = None
    supply_plan_limits: Optional[JsonDictString] = None
    if_auto_essence: Optional[bool] = None

    if_dijiang_rewards: Optional[bool] = None
    if_delivery_jobs: Optional[bool] = None
    if_sell_product: Optional[bool] = None
    if_auto_stockpile: Optional[bool] = None
    if_auto_stock_staple: Optional[bool] = None
    if_auto_sell: Optional[bool] = None
    if_visit_friends: Optional[bool] = None
    if_credit_shopping_n2: Optional[bool] = None
    if_auto_eco_farm: Optional[bool] = None
    if_environment_monitoring: Optional[bool] = None
    if_trial_of_swordmancy: Optional[bool] = None
    if_daily_rewards: Optional[bool] = None
    if_resource_recycle_station: Optional[bool] = None
    if_pull_count_calculator: Optional[bool] = None

    if_auto_collect: Optional[bool] = None
    auto_collect_mode: Optional[Literal["Distributed", "Concentrated"]] = None
    auto_collect_routes: Optional[list[str]] = None
    auto_collect_common_routes: Optional[list[str]] = None

    if_seize_delivery_jobs: Optional[bool] = None
    seize_delivery_jobs_reward: Optional[Annotated[float, Field(ge=0, le=9999)]] = None
    seize_delivery_jobs_commission_source: Optional[
        Literal["Unlimited", "WulingCity", "TestArea"]
    ] = None
    daily_once_tasks: Optional[JsonListString] = None

    @field_validator("daily_once_tasks", "supply_plan_limits", mode="wrap")
    @classmethod
    def validate_override_json(cls, value, handler):
        # 宿主会将非法 JSON 替换为空容器，覆写时这会清空账号配置。
        result = handler(value)
        if result != value:
            raise ValueError("任务覆写的 JSON 格式不正确")
        return result


class MaaEndPlanConfig(WeeklyKeyPlan):
    class ALLFields(ConfigGroup):
        key: MaaEndPlanKey = Field(
            description="MaaEnd 计划表专项 key",
            default_factory=MaaEndProtocolSpacePlanKey,
        )
        overrides: MaaEndDayOverrides = Field(
            default_factory=MaaEndDayOverrides, description="按日任务与参数覆写"
        )

    all: ALLFields = Field(default_factory=ALLFields)

    class FridayFields(ALLFields):
        pass

    friday: FridayFields = Field(default_factory=FridayFields)

    day_1: ALLFields = Field(default_factory=ALLFields)
    day_2: ALLFields = Field(default_factory=ALLFields)
    day_3: ALLFields = Field(default_factory=ALLFields)
    day_4: ALLFields = Field(default_factory=ALLFields)
    day_5: ALLFields = Field(default_factory=ALLFields)
    day_6: ALLFields = Field(default_factory=ALLFields)
    day_7: ALLFields = Field(default_factory=ALLFields)
    day_8: ALLFields = Field(default_factory=ALLFields)
    day_9: ALLFields = Field(default_factory=ALLFields)
    day_10: ALLFields = Field(default_factory=ALLFields)
    day_11: ALLFields = Field(default_factory=ALLFields)
    day_12: ALLFields = Field(default_factory=ALLFields)
    day_13: ALLFields = Field(default_factory=ALLFields)
    day_14: ALLFields = Field(default_factory=ALLFields)
    day_15: ALLFields = Field(default_factory=ALLFields)
    day_16: ALLFields = Field(default_factory=ALLFields)
    day_17: ALLFields = Field(default_factory=ALLFields)
    day_18: ALLFields = Field(default_factory=ALLFields)
    day_19: ALLFields = Field(default_factory=ALLFields)
    day_20: ALLFields = Field(default_factory=ALLFields)
    day_21: ALLFields = Field(default_factory=ALLFields)
    day_22: ALLFields = Field(default_factory=ALLFields)
    day_23: ALLFields = Field(default_factory=ALLFields)
    day_24: ALLFields = Field(default_factory=ALLFields)
    day_25: ALLFields = Field(default_factory=ALLFields)
    day_26: ALLFields = Field(default_factory=ALLFields)
    day_27: ALLFields = Field(default_factory=ALLFields)
    day_28: ALLFields = Field(default_factory=ALLFields)
    day_29: ALLFields = Field(default_factory=ALLFields)
    day_30: ALLFields = Field(default_factory=ALLFields)
    day_31: ALLFields = Field(default_factory=ALLFields)

    class InfoFields(PlanEntry.Info):
        rotate_days: Annotated[int, Field(ge=1, le=31)] = Field(
            default=7, description="多天轮换天数"
        )
        mode: Literal["ALL", "Weekly", "Rotate"] = Field(
            description="计划表模式", default_factory=lambda: "ALL"
        )

        name: str = Field(
            description="计划表名称", default_factory=lambda: "新 MaaEnd 计划表"
        )

    info: InfoFields = Field(default_factory=InfoFields)

    class MondayFields(ALLFields):
        pass

    monday: MondayFields = Field(default_factory=MondayFields)

    class SaturdayFields(ALLFields):
        pass

    saturday: SaturdayFields = Field(default_factory=SaturdayFields)

    class SundayFields(ALLFields):
        pass

    sunday: SundayFields = Field(default_factory=SundayFields)

    class ThursdayFields(ALLFields):
        pass

    thursday: ThursdayFields = Field(default_factory=ThursdayFields)

    class TuesdayFields(ALLFields):
        pass

    tuesday: TuesdayFields = Field(default_factory=TuesdayFields)

    class WednesdayFields(ALLFields):
        pass

    wednesday: WednesdayFields = Field(default_factory=WednesdayFields)

    def get_current_overrides(self, now: datetime | None = None) -> dict[str, Any]:
        group = self.current_group(now or datetime.now(tz=_utils_constants.UTC4))
        return getattr(self, group).overrides.model_dump(exclude_none=True)

    @classmethod
    def normalize_payload(cls, data):
        normalized_data = deepcopy(data)
        # 历史 JSON 的 Days 容器：与宿主一次性升级同一口径展开到日期分组，
        # 冲突时以 Days 内容为准（宿主即整体覆盖）。运行期只认配置分组。
        days = normalized_data.pop("Days", None)
        if isinstance(days, dict):
            for day, value in days.items():
                group = cls.day_group_of(str(day))
                if group is not None:
                    normalized_data[group] = value
        info = normalized_data.pop("Info", None)
        if isinstance(info, dict):
            current = normalized_data.setdefault("info", {})
            for name, value in info.items():
                current.setdefault(to_snake(name), value)
        for group in _LEGACY_SLOTS:
            old = normalized_data.pop(group, None)
            if not isinstance(old, dict):
                continue
            target = normalized_data.setdefault(to_snake(group), {})
            key = normalize_maaend_plan_key(old)
            target.setdefault("key", {to_snake(k): v for k, v in key.items()})
            if "Overrides" in old:
                target.setdefault(
                    "overrides", {to_snake(k): v for k, v in old["Overrides"].items()}
                )
        return normalized_data

    @model_validator(mode="before")
    @classmethod
    def _prepare_input(cls, value):
        if isinstance(value, dict) and value.keys() & {"Info", "Days", *_LEGACY_SLOTS}:
            value = cls.normalize_payload(value)
        return super()._prepare_input(value)

    async def _activate_from_payload(self, payload, *, regenerate_uuids=False):
        await super()._activate_from_payload(
            type(self).normalize_payload(payload), regenerate_uuids=regenerate_uuids
        )
