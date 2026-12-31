#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   This file is part of AUTO-MAS.
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
#   Contact: DLmaster_361@163.com
"""MaaEnd 托管级展开器：在 L2 已锁的托管配置里准备安装与原生配置，逐账号派发执行器。

手动客户端更新使用普通脚本配置任务，专项参数选择本插件内部执行器。
"""

import asyncio
from contextlib import ExitStack, suppress
from contextvars import ContextVar
from datetime import datetime
from functools import partial
from pathlib import Path
from time import time_ns
from uuid import UUID

from auto_mas_core import TaskMode, TaskUserItem, UserExpander
from auto_mas_core.adapters.script import point
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host import core_notify_report as _node_report
from auto_mas_core.host.config import ConfigCollection, config_manager
from auto_mas_core.host.core import (
    Config,
    GameMaintenance,
    GameManager,
    Notify,
    Publisher,
)
from auto_mas_core.host.core_notify_task_content import (
    push_maintenance_notice,
    screenshot_entries,
)
from auto_mas_core.host.core_script_update import (
    ScriptUpdateRequest,
    auto_recover_script_install,
    run_script_update,
)
from auto_mas_core.host.models_notification_report import (
    TaskResultReport,
    UserReportText,
)
from auto_mas_core.host.models_schema import DownloadRequest, WSTaskNoticeData
from auto_mas_core.host.models_task import current_task_info
from auto_mas_core.host.services import script_install
from auto_mas_core.host.task_maintenance import get_user_maintenance
from auto_mas_core.host.task_proxy_helpers import push_dispatch_log
from auto_mas_core.host.utils import (
    BASE_NATIVE,
    BASE_SOURCE_LABELS,
    LOG_TYPE_ERROR,
    TASK_MODE_ZH,
    UTC4,
    get_logger,
    log_box,
)
from auto_mas_core.host.utils import io as _utils_io
from auto_mas_core.host.utils_common_fluxdown_cli import FluxdownCancelUnconfirmed
from auto_mas_core.services import wait_until_settled

from . import notifications as _format_maaend
from .config import MaaEndConfig, MaaEndUserConfig
from .config_session import ScriptConfigTask, ScriptViewTask, maaend_config_base
from .device_update import DeviceUpdates
from .resource_loader import (
    CLOUD_WEB_CONTROLLER,
    MaaEndResourceLoader,
    load_maaend_controller_protocol,
)
from .tools import script_update
from .tools.backup_archive import archive_native_backup
from .tools.managed_recovery import MaaEndInstallAdapter, discard_uncommitted_staging

logger = get_logger("MaaEnd 调度器")
# L2 的持锁复查与本地 L3 在同一任务上下文内执行。只交接本次运行的结果，不传票据。
_prepared: ContextVar[tuple[UUID, DeviceUpdates] | None] = ContextVar(
    "maaend_prepared_devices", default=None
)
_SUPPORTED_MODES = (
    TaskMode.AUTO_PROXY,
    TaskMode.SCRIPT_CONFIG,
    TaskMode.SCRIPT_VIEW,
)
"""本专项能派发执行器的任务模式；其余模式由宿主其它入口处理。"""


class _UpdateBlocked(RuntimeError):
    """本轮安装状态未确认；保留原来的托管异常，并记录被挡下的实际派发范围。"""

    def __init__(self, user_uid: UUID):
        super().__init__("MaaEnd 安装状态未确认，后续账号不再执行")
        self.user_uid = user_uid


class MaaEndExpander(UserExpander[MaaEndConfig]):
    """MaaEnd 控制器"""

    maintenance_message = "终末地正在维护"

    def _awaiting_account_game(self, user_config: MaaEndUserConfig) -> bool:
        """分身只能在取得游戏授权后查验控制器和渠道。"""
        from .config.binding import PC, compatible

        uid = user_config.game.game_id
        if (
            self.account_game_scope is None
            or self.script_config.game_settings.controller_type != PC
            or uid == "@parent"
        ):
            return False
        return uid == "-" or not compatible(
            PC, config_manager.get_collection("games").get(uid)
        )

    def maintenance_game(self, user_config: MaaEndUserConfig) -> str | None:
        """PC 按所选游戏实例判断官服维护，其他控制器仍按账号服务器判断。"""
        from .config.binding import PC, compatible

        if not isinstance(user_config, MaaEndUserConfig) or self._awaiting_account_game(
            user_config
        ):
            return None
        if self.script_config.game_settings.controller_type == PC:
            uid = user_config.game.game_id
            if uid == "@parent":
                uid = self.script_config.game.game_id
            if uid != "-":
                game = config_manager.get_collection("games").get(uid)
                if not compatible(PC, game):
                    return None
                return "endfield" if game.info.channel == "CN" else None
        # 宿主可在尚未绑定设备时提前检查维护公告。旧账号仅在这里沿用服务器信息。
        return "endfield" if user_config.info.server in {"官服", "CN"} else None

    def __init__(self, script, config, *, device=None):
        """绑定 L3 上下文并初始化安装访问、原生配置快照、更新准备与报告汇总状态。"""
        super().__init__(script, config, device=device)
        self.user_config: ConfigCollection[MaaEndUserConfig] = config.users

        self.controller_protocol = ""
        self.maaend_config_dir: Path | None = None
        self.temp_path: Path | None = None
        self.had_original_script_config = False
        self.prepared = False
        # 只跨账号保留本轮设备和关闭应用所需的公开客户端选项。
        self.pending_device = None
        self.device_updates = DeviceUpdates()
        self.pending_client = {}
        self._stop_requested = False
        self.error_image_start_ns: int | None = None
        self.error_screenshot_paths: list[Path] = []
        self._install_access = ExitStack()
        self._install_access_released = False
        self._program_update_prepared = False
        self._update_candidate: script_update.PreparedUpdate | str | None = None
        # 本轮被维护时段挡下的账号；全部账号都在维护期时报告改成维护提示。
        self._maintenance_skipped: set[str] = set()
        self._maintenance_only = False
        # 配置/查看会话要留到 finish() 再决定是否保留 GUI 写回，这里记住最后跑的那个。
        self._active_config_task = None
        # 本轮跑过的自动代理执行器，按账号运行节点索引，收尾报告从它们取节点详情。
        self._proxy_tasks: dict = {}
        # 仅供本轮报告计数：因安装失败未执行的账号与普通禁用/维护跳过不同。
        self._update_blocked_users: set[UUID] = set()

    @classmethod
    async def check_prefetch(cls, config) -> list:
        """首次只报程序下载需求。L2 已选定本轮托管并持锁复查时，先准备游戏。"""
        task = current_task_info.get()
        if (
            task is not None
            and task.mode == TaskMode.AUTO_PROXY
            and task.current.index is not None
        ):
            script = task.scripts[task.current.index]
            if (
                script.info.execution_session.kind == "main"
                and script.info.script_id == str(config.uid)
                and config.is_locked
            ):
                await cls(script, config)._prepare_default_device()

        # 游戏更新与 MaaEnd 脚本程序的更新开关相互独立。
        if (
            not config.program_update.takeover_enabled
            or config.info.path is None
            or config.program_update.package_mode == "incremental"
        ):
            return []
        candidate = await script_update.check_update(config.info.path, config)
        if isinstance(candidate, str):
            return []
        # 有 CDK 的普通候选由专项在实际下载时申请一次性链接；通用预取不下载
        # GitHub 全量包代替它。原生回执恢复仍使用精确匹配的官方资产。
        if not candidate.recover_native and script_update.mirror_cdk(config):
            return []
        return [
            DownloadRequest(
                url=candidate.url,
                content_hash=candidate.digest or None,
            )
        ]

    def _uses_default_device(self, account: MaaEndUserConfig) -> bool:
        binding = account.game
        default = self.script_config.selection
        return not binding.unavailable_reason and (
            binding.game_id == "@parent"
            or (
                str(binding.game_id) == str(default.game_id)
                and str(binding.device_id) == str(default.device_id)
            )
        )

    async def _prepare_default_device(self) -> None:
        """只为本轮可运行账号使用的默认设备借用一次临时订阅。"""
        from .auto_proxy import daily_limit_reached, daily_task_records
        from .config.binding import PC, compatible

        config, script = self.script_config, self.script_info
        default = config.selection
        if (
            config.game_settings.controller_type != PC
            or config.info.path is None
            or default.unavailable_reason
            or default.game_id == "-"
            or default.device_id == "-"
            or not compatible(
                PC,
                config_manager.get_collection("games").get(default.game_id),
                default.device_id,
            )
        ):
            return

        def eligible(user, account):
            now = datetime.now(tz=UTC4)
            return (
                isinstance(account, MaaEndUserConfig)
                and self.resolve_user(user) is account
                and self.can_run_user(account)
                and self._uses_default_device(account)
                and not daily_limit_reached(self.task_info, config, account, now)
                # 已有当天的每日任务记录时，交给账号结合实际计划判断还有没有任务。
                and not (
                    account.info.if_quick_config
                    and now.date().isoformat() in daily_task_records(account).values()
                )
            )

        for user in script.users.values():
            account = self.resolve_user(user)
            if eligible(user, account):
                break
        else:
            return

        # 同一默认设备只有一个渠道。这里只读准入，不提前结算账号或发送维护通知。
        if await self._maintenance_window(account) is not None or not eligible(
            user, account
        ):
            return

        ticket = None
        try:
            try:
                # 忙时留到账号申请正式订阅后再做。临时订阅不调整游戏显示设置。
                async with asyncio.timeout(5):
                    control, ticket = await GameManager.subscribe(
                        default.game_id, subscriber_id=self.task_info.uid, kind="client"
                    )
                    device = await control.subscribe_device(
                        ticket, default.device_id, f"{script.info.name} 预更新"
                    )
            except (TimeoutError, ValueError, OSError, RuntimeError) as exc:
                await script.append_log(f"预更新暂未取得设备，派发时重新准备：{exc}\n")
                return
            # 等待订阅期间账号仍可被禁用、删除或改绑。
            if eligible(user, account):
                await self.device_updates.ensure(script, device)
                _prepared.set((script.uid, self.device_updates))
        finally:
            if ticket is not None:
                await wait_until_settled(
                    asyncio.create_task(GameManager.unsubscribe(ticket))
                )

    @classmethod
    async def prepare_execution_session(cls, script, config) -> None:
        """在主端托管锁内完成分身所需的程序更新；配置和下载授权不下发。"""
        if (
            script.task_info is None
            or script.task_info.mode != TaskMode.AUTO_PROXY
            or not isinstance(config, MaaEndConfig)
            or not config.program_update.takeover_enabled
            or (root := config.info.path) is None
        ):
            return
        runner = cls(script, config)
        if await runner._skip_all_in_maintenance(ignore_missing=True):
            # A removed/replaced task account has no worker to settle its row.
            for user in script.users.values():
                if user.info.status == "等待":
                    await runner.record_user_state(
                        user, status="跳过", reason="用户配置已删除或替换"
                    )
            runner.report_account_admission(False)
            await script.set_state(status="跳过")
            return
        if not any(
            isinstance(entry := runner.resolve_user(user), MaaEndUserConfig)
            and runner.can_run_user(entry)
            for user in script.users.values()
        ):
            reason = "本轮没有可运行的 MaaEnd 账号"
            for user in script.users.values():
                if user.info.status == "等待":
                    await runner.record_user_state(user, status="跳过", reason=reason)
            runner.report_account_admission(False)
            await script.set_log(reason)
            await script.set_state(status="跳过")
            return

        runner._set_install_paths(root)
        try:
            with script_install.installation_access(root):
                await runner._recover_install_transactions(
                    root, config, host_preparation=True
                )
                await script_update.confirm_current_install(root)
                # 本轮写事务前失败可能留下暂存；在主端锁内，只清理无日志
                # 和无切换备份的暂存，不把已开始的事务交给分身处理。
                await script_install.run_worker(
                    discard_uncommitted_staging, root, True, False
                )
        except FluxdownCancelUnconfirmed:
            # Keep the scheduler's special cancellation handling, without URL details.
            raise FluxdownCancelUnconfirmed("MaaEnd 更新下载尚未确认停止") from None
        except Exception:
            raise script_install.InstallUnsafeError(
                "MaaEnd 分身更新准备失败，请检查更新源及原安装状态"
            ) from None

    async def prefetch_script_update(self) -> None:
        """在托管锁内准备一次 MaaEnd 程序更新，供随后运行直接安装。"""
        config = self.script_config
        if config.program_update.takeover_enabled and config.info.path is not None:
            self._update_candidate = await script_update.prepare_update(
                config.info.path, config
            )

    async def discard_prefetched_update(self) -> None:
        """丢弃尚未消费的预取更新，释放它占用的下载产物。"""
        candidate, self._update_candidate = self._update_candidate, None
        if candidate is not None:
            script_update.discard_update(candidate)

    def can_run_user(self, entry) -> bool:
        """在账号锁内保留 MaaEnd 的到期限制，配置与查看会话不受限制。"""
        return super().can_run_user(entry) and (
            self.task_info.mode != TaskMode.AUTO_PROXY
            or not isinstance(entry, MaaEndUserConfig)
            or entry.info.remained_day != 0
        )

    async def main_task(self) -> None:
        """全部可用账号在维护期时，直接记跳过并保留安装和设备现场。"""
        if self._host_already_skipped:
            # The host already recorded this run's actual result and account notices.
            self.report_account_admission(False)
            return
        if (
            self.task_info.mode == TaskMode.AUTO_PROXY
            and await self._skip_all_in_maintenance()
        ):
            return
        await super().main_task()

    def on_stop_requested(self) -> None:
        """分身在请求停止时先于取消协程收到通知。"""
        self._stop_requested = True

    async def _release_dispatch_device(self) -> None:
        """由基类在换设备和派发结束时调用，关窗必须先于归还独立设备。"""
        pending, self.pending_device = self.pending_device, None
        self.pending_client = {}
        try:
            stopping = (
                self.cancelled
                or self._stop_requested
                or self.task_info.info.status == "cancelled"
            )
            if pending is not None and (
                not stopping or self.script_config.game_settings.close_on_manual_stop
            ):
                await pending.close()
        finally:
            await super()._release_dispatch_device()

    async def _dispatch_user(self, user: TaskUserItem) -> None:
        if self.task_info.mode != TaskMode.AUTO_PROXY:
            await super()._dispatch_user(user)
            return
        # 账号通过维护、每日限制和配置检查后再换设备，不能让跳过项打断交接。
        await self._run_locked_user(user, None)

    async def bind_worker_device(self, worker) -> str | None:
        """完成派发前最后的设备申请和维护检查，返回已经登记的跳过原因。"""
        if worker.user_config is not self._user_config:
            raise RuntimeError("账号未持有当前配置锁")
        deferred = self._awaiting_account_game(worker.user_config)
        if not await self._prepare_dispatch_device(worker.user_info):
            return "设备申请失败"
        worker.device = self._user_device
        if deferred and self._user_device is not None:
            window = await self._maintenance_window(worker.user_config)
            if window is not None:
                await self._skip_maintenance(worker.user_info, window)
                return window.reason
        return None

    async def dispatch_users(self, users: tuple[TaskUserItem, ...]) -> None:
        try:
            await super().dispatch_users(users)
        except _UpdateBlocked as error:
            blocked = False
            for user in users:
                if user.uid == error.user_uid:
                    blocked = True
                    continue
                if blocked and user.info.status == "等待":
                    await self.record_user_state(
                        user,
                        status="跳过",
                        reason="前一账号更新失败，安装状态未确认，本轮未执行",
                    )
                    self._update_blocked_users.add(user.uid)
            raise

    @property
    def _uses_host_program_update(self) -> bool:
        return (
            is_worker()
            and self.task_info.mode == TaskMode.AUTO_PROXY
            and self.script_config.program_update.takeover_enabled
        )

    @property
    def _host_already_skipped(self) -> bool:
        return self._uses_host_program_update and self.script_info.info.status == "跳过"

    async def _skip_all_in_maintenance(self, *, ignore_missing: bool = False) -> bool:
        users = []
        windows = {}
        for user in self.script_info.users.values():
            config = self.resolve_user(user)
            if not isinstance(config, MaaEndUserConfig):
                if ignore_missing:
                    continue
                return False
            users.append((user, config))
            game = self.maintenance_game(config)
            if game is not None and game not in windows and self.can_run_user(config):
                windows[game] = await self._maintenance_window(config)

        runnable = []
        for user, config in users:
            if self.resolve_user(user) is not config:
                return False
            if self.can_run_user(config):
                window = windows.get(self.maintenance_game(config))
                if window is None:
                    return False
                runnable.append((user, window))
        if not runnable:
            return False
        if ignore_missing:
            suspended = {user.uid for user, _ in runnable}
            if any(
                user.uid not in suspended
                and isinstance(entry := self.resolve_user(user), MaaEndUserConfig)
                and self.can_run_user(entry)
                for user in self.script_info.users.values()
            ):
                # An account may have become available while querying maintenance.
                return False

        for user, window in runnable:
            await self._skip_maintenance(user, window)
        for user, _ in users:
            if user.info.user_id not in self._maintenance_skipped:
                await self.record_user_state(
                    user, status="跳过", reason="用户已禁用或剩余天数不足"
                )
        self._maintenance_only = True
        await self.notify_maintenance()
        return True

    def _check_game_binding(self) -> str | None:
        script_config = self.script_config
        from .config.binding import compatible, default_binding

        # 默认设备缺失时仍有账号可以独立订阅，交给各账号在派发后校验。
        if self.device is None:
            return None
        binding = default_binding(script_config)
        if binding.unavailable_reason:
            return f"{binding.unavailable_reason}，请重新选择托管游戏设备"
        if binding.game_id == "-" or binding.device_id == "-":
            return "请先在托管设置中选择游戏和设备"
        game = self.device.control.config
        if (
            str(binding.game_id) != str(game.uid)
            or str(binding.device_id) != str(self.device.device_uid)
            or not compatible(
                script_config.game_settings.controller_type,
                game,
                self.device.device_uid,
            )
        ):
            return "托管游戏设备与当前控制器不匹配，请重新选择"
        return None

    async def check(self) -> str | None:
        """恢复旧安装与原生配置，再校验程序和游戏／模拟器配置。"""
        mode = self.task_info.mode
        if mode not in _SUPPORTED_MODES:
            return "不支持的任务模式, 请检查任务配置！"

        script_config = self.script_config
        if not isinstance(script_config, MaaEndConfig):
            return "托管配置类型错误, 不是 MaaEnd 托管类型"

        if script_config.game_settings.controller_type == CLOUD_WEB_CONTROLLER:
            return "暂不支持云终末地网页端，请重新选择控制器并绑定游戏"
        if mode == TaskMode.AUTO_PROXY and (reason := self._check_game_binding()):
            return reason

        root_path = script_config.info.path
        if root_path is None:
            return "MaaEnd.exe文件不存在, 请检查MaaEnd路径设置！"

        # 安装访问锁要一直持有到收尾：同一目录不能被两个任务同时改写或恢复。
        self._install_access.enter_context(
            script_install.installation_access(root_path)
        )
        self._set_install_paths(root_path)
        if self._uses_host_program_update:
            # Do not use the worker's intentionally redacted settings to choose a source.
            # Reacquire the installation lock and reject any unfinished shared transaction.
            workspace = script_install.workspace(root_path)
            if any(
                (path := workspace / name).exists() or path.is_symlink()
                for name in (
                    "transaction.json",
                    "runtime-interface.json",
                    "previous",
                    "ready",
                )
            ):
                raise script_install.InstallUnsafeError(
                    "MaaEnd 安装状态在分身启动前发生变化，请重新运行"
                )
            assert self.temp_path is not None
            if (
                self.temp_path.exists()
                or self.temp_path.is_symlink()
                or _utils_io.read_native_config_snapshot(self.temp_path) is not None
            ):
                raise script_install.InstallUnsafeError(
                    "MaaEnd 原生配置快照在分身启动前发生变化，请重新运行"
                )
            await script_update.confirm_current_install(root_path)
            self._program_update_prepared = True
        else:
            # 安装事务可能移走了程序或资源；必须恢复之后才能据这些文件决定能否运行。
            await self._recover_install_transactions(root_path, script_config)

        if not (root_path / "MaaEnd.exe").exists():
            return "MaaEnd.exe文件不存在, 请检查MaaEnd路径设置！"

        controller_name = str(script_config.game_settings.controller_type or "").strip()
        if not controller_name:
            return "未选择 MaaEnd 控制器，请在托管编辑页选择控制器！"

        try:
            self.controller_protocol = load_maaend_controller_protocol(
                root_path, controller_name
            )
        except (OSError, KeyError, ValueError) as error:
            return f"MaaEnd 控制器配置读取失败: {error}"
        if self._uses_host_program_update and self.controller_protocol != "Win32":
            return "更新后的 MaaEnd 控制器不支持桌面分身，请重新检查所选控制器！"

        if (
            mode == TaskMode.AUTO_PROXY
            and not (root_path / "config/mxu-MaaEnd.json").exists()
        ):
            return (
                "MaaEnd 配置文件不存在, 请检查 MaaEnd 路径设置"
                "或先启动 MaaEnd 完成配置文件生成！"
            )

        return None

    async def prepare(self) -> None:
        """接收本轮预更新结果，缺少的设备由准入后的账号按实际绑定补做。"""
        prepared = _prepared.get()
        if prepared is not None and prepared[0] == self.script_info.uid:
            self.device_updates = prepared[1]
            _prepared.set(None)

        # 与旧实现一致：开始时间在检查通过、进入准备阶段时取，不把等锁与检查算进去。
        self.begin_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 通知收图使用未取整的时间，避免带入同一秒内上一轮留下的截图。
        self.error_image_start_ns = time_ns()

        assert self.temp_path is not None and self.maaend_config_dir is not None

        if _utils_io.commit_native_config_snapshot(
            self.temp_path,
            self.maaend_config_dir,
            script_id=self.script_info.info.script_id,
        ):
            self.had_original_script_config = True
        elif self.task_info.mode == TaskMode.SCRIPT_VIEW:
            # 共享配置可在原生目录缺失时打开，查看结束后应恢复为缺失状态。
            self.temp_path.mkdir(parents=True)
            _utils_io.write_native_config_snapshot(
                self.temp_path,
                script_id=self.script_info.info.script_id,
                original_exists=False,
                baseline="",
            )

        # 任务级一次性归档 MaaEnd 原生配置（项目级池，指纹去重，失败不阻断
        # 任务）：原生配置物理上跨账号共享，只代表「本轮任务动手前」的安装
        # 现场，必须在任何下发前归档这一次
        if self.maaend_config_dir.exists():
            with suppress(Exception):
                archive_native_backup(self.maaend_config_dir)

        logger.success(f"{self.script_info.info.script_id}已锁定, MAAEnd配置提取完成")
        self.prepared = True

    def _set_install_paths(self, root: Path) -> None:
        self.maaend_config_dir = root / "config"
        self.temp_path = Path.cwd() / f"data/{self.script_info.info.script_id}/Temp"

    async def _recover_install_transactions(
        self,
        root_path: Path,
        script_config: MaaEndConfig,
        *,
        host_preparation: bool = False,
    ) -> None:
        """结算上次未完成的 MaaEnd 原生安装事务，并决定本轮是否接管程序更新。"""
        workspace = script_install.workspace(root_path)
        if (workspace / "runtime-interface.json").exists():
            await asyncio.to_thread(script_update.assert_idle, root_path)
            script_update.recover_runtime_interface(root_path)

        journal = workspace / "transaction.json"
        if journal.is_symlink():
            raise script_install.InstallUnsafeError("MaaEnd 原生事务路径不安全")

        takeover = (
            self.task_info.mode == TaskMode.AUTO_PROXY
            and script_config.program_update.takeover_enabled
        )
        adapter = MaaEndInstallAdapter(
            root_path,
            script_config,
            takeover_enabled=script_config.program_update.takeover_enabled,
            allow_damaged_repair=takeover,
        )
        request = ScriptUpdateRequest(str(self.script_info.info.script_id), "MaaEnd")
        recovered_automatically = False

        try:
            # 原生事务恢复不能以旧 MAS 收据校验作为前置门槛；
            # MXU 独立更新后的收据可能旧，但本体仍可正确修复。
            await adapter.recover_native()
        except script_install.InstallUnsafeError:
            if not journal.is_file():
                raise

        if journal.is_file():
            # 只有无可回滚目录、原生安装完整且身份可信时，公共层
            # 才允许清理过期 journal；否则重新尝试原生恢复。
            outcome = await auto_recover_script_install(
                request,
                install_root=root_path,
                inspect=adapter.inspect,
                acknowledge=adapter.acknowledge,
                reinstall=adapter.retry_native,
            )
            if outcome not in {"verified", "reinstalled"}:
                raise script_install.InstallUnsafeError(
                    "MaaEnd 原生事务未完成，拒绝启动"
                )
            await self.script_info.set_log(f"MaaEnd 原生事务自动恢复：{outcome}")
            recovered_automatically = True

        # 关闭接管或配置会话不主动覆盖用户自行维护的 MaaEnd。
        # 仅在已开启托管且存在可信安装身份时才自动修复损坏的发行包。
        identity = script_install.record_path(root_path, "program-identity.json")
        if takeover and identity.is_file() and not identity.is_symlink():
            state = await adapter.inspect()
            if not state.healthy:
                if state.pending:
                    raise script_install.InstallUnsafeError(
                        "MaaEnd 尚有未完成原生事务，不能重新安装"
                    )
                outcome = await auto_recover_script_install(
                    request,
                    install_root=root_path,
                    inspect=adapter.inspect_repair,
                    acknowledge=adapter.acknowledge,
                    reinstall=adapter.repair_program,
                )
                if outcome != "reinstalled":
                    raise script_install.InstallUnsafeError(
                        "MaaEnd 完整包自动修复尚未确认成功"
                    )
                await self.script_info.set_log(f"MaaEnd 官方完整包自动修复：{outcome}")
                recovered_automatically = True

        if (
            not takeover
            and script_install.record_path(root_path, "installed.json").exists()
        ):
            # 非接管模式沿用 MXU 自行更新的安装。恢复事务仍须完成，
            # 但旧 MAS 回执不应阻断后续配置或运行，也不重算哈希冒充可信。
            await script_update.confirm_current_install(root_path, verify_receipt=False)

        # 上次中断的快照要在程序更新或读取原生配置之前恢复，否则唯一的原始
        # 配置可能被更新覆盖或被当作缺失。当前任务的快照稍后在 prepare() 建立。
        self._recover_previous_run()
        if takeover:
            # 修复在原有资源预检之前，损坏的旧资源不能堵死恢复入口。
            if recovered_automatically:
                await self._refresh_after_program_install(root_path)
                self._program_update_prepared = True
            elif host_preparation:
                await self._prepare_script_update(root_path, redact_failures=True)
            else:
                await self._prepare_script_update(root_path)

    async def _prepare_script_update(
        self, root: Path, *, redact_failures: bool = False
    ) -> None:
        """按接管开关准备一次 MaaEnd 程序更新，失败时沿用当前安装继续任务。"""
        if self._program_update_prepared:
            return
        if (
            self.task_info.mode != TaskMode.AUTO_PROXY
            or not self.script_config.program_update.takeover_enabled
        ):
            return
        await push_dispatch_log(self.script_info, "正在检查 MaaEnd 程序更新…")
        point(self, "script_update")

        async def progress(downloaded: int, total: int, speed: float) -> None:
            await self.script_info.set_log(
                f"MaaEnd 更新下载：{downloaded / 1024**2:.1f} / {total / 1024**2:.1f} MB"
            )

        try:
            request = ScriptUpdateRequest(
                str(self.script_info.info.script_id), "MaaEnd"
            )
            if self._update_candidate is not None and not isinstance(
                self._update_candidate, str
            ):
                result = await run_script_update(
                    request, script_update.apply_update, root, self._update_candidate
                )
            else:
                # A no-update observation is not an install snapshot. Recheck
                # the live version and recovery state before starting MaaEnd.
                result = await run_script_update(
                    request,
                    script_update.update_before_run,
                    root,
                    self.script_config,
                    progress=progress,
                )
        except (script_install.InstallUnsafeError, FluxdownCancelUnconfirmed):
            point(self, "script_update", state="failed")
            raise
        except Exception as error:
            point(self, "script_update", state="failed")
            await script_update.confirm_current_install(root)
            result = "MaaEnd 更新准备未完成，沿用检查通过的当前安装继续任务"
            if not redact_failures:
                result = f"MaaEnd 更新准备未完成，沿用当前安装继续任务：{error}"
            logger.warning(result)
            await self.script_info.set_log(result)
            with suppress(Exception):
                await Publisher.send(
                    id=self.task_info.task_id,
                    type="task.notice",
                    data=WSTaskNoticeData(
                        sourceScriptType="MaaEnd", level="warning", message=result
                    ),
                )
        else:
            point(self, "script_update", state="succeeded", key="checked")
            await push_dispatch_log(self.script_info, result)
        await self._refresh_after_program_install(root)
        self._program_update_prepared = True

    async def _refresh_after_program_install(self, root: Path) -> None:
        """不重复安装，但必须照常校验资源并清理过时的 MXU 缓存包。"""
        await asyncio.to_thread(
            MaaEndResourceLoader.get_cached, root, force_reload=True
        )
        self.controller_protocol = load_maaend_controller_protocol(
            root, str(self.script_config.game_settings.controller_type)
        )
        removed = await script_install.run_worker(
            script_update.discard_obsolete_mxu_packages, root
        )
        if removed:
            await push_dispatch_log(
                self.script_info,
                f"已移除 {len(removed)} 个过期 MXU 更新包；"
                "MXU 启动时将清除对应的待安装记录",
            )

    def build_worker(self, user, config, *, device=None):
        """按任务模式构造 L4：自动代理 / 脚本配置 / 只读查看会话。"""
        from .auto_proxy import AutoProxyTask

        worker = {
            TaskMode.AUTO_PROXY: AutoProxyTask,
            TaskMode.SCRIPT_CONFIG: ScriptConfigTask,
            TaskMode.SCRIPT_VIEW: ScriptViewTask,
        }[self.task_info.mode]
        return worker(self, user, config, device=device)

    async def spawn(self, child) -> None:
        """派发单账号执行器：维护状态先判，跑完再还原安装目录的原生配置。"""
        mode = self.task_info.mode
        if mode == TaskMode.AUTO_PROXY:
            window = await self._maintenance_window(child.user_config)
            if window is not None:
                await self._skip_maintenance(child.user_info, window)
                return
            user_config = child.user_config
            config_base = maaend_config_base(
                user_config.info.mode if user_config is not None else None
            )
            logger.info(
                f"账号 {child.user_info.info.user_id} 配置来源: "
                f"{BASE_SOURCE_LABELS.get(config_base, config_base)}"
            )
            if config_base == BASE_NATIVE:
                # 原生来源直接用安装目录的配置：先还原任务前快照，
                # 别让上一个账号下发过的托管配置留在现场。
                await self._restore_script_config_from_temp()
        else:
            # 配置/查看会话的写回要留到 finish() 判断，先记下当前会话。
            self._active_config_task = child
        try:
            await super().spawn(child)
        finally:
            if mode == TaskMode.AUTO_PROXY:
                if child.game_start_attempted:
                    self.pending_device = (
                        child.device if child.device_close_pending else None
                    )
                    self.pending_client = (
                        child.game_client_options if self.pending_device else {}
                    )
                    if child.stopped_manually:
                        self._stop_requested = True
                # 执行器自持本轮的节点详情素材与诊断截图，收尾报告从这里取。
                self._proxy_tasks[child.user_info.uid] = child
                self.error_screenshot_paths.extend(
                    getattr(child, "error_screenshot_paths", ())
                )
                # 每个账号跑完就把 MaaEnd 原生配置恢复到任务前状态。
                await self._restore_script_config_from_temp()
        if mode == TaskMode.AUTO_PROXY and getattr(child, "update_failed", False):
            # 安装状态未确认时，同一目录上的后续账号也不能继续执行。
            raise _UpdateBlocked(child.user_info.uid)

    async def _maintenance_window(self, user_config):
        """按当前已授权账号的服务器查询宿主维护信息。"""
        game = self.maintenance_game(user_config)
        window = await get_user_maintenance(
            game,
            lookup=partial(GameMaintenance.get_active, proxy=Config.proxy),
        )
        return window

    async def _skip_maintenance(self, user, window) -> None:
        """登记因维护跳过本轮执行的账号，并写入跳过原因。

        与旧实现一致：账号状态与日志记录之外，调度台流水里留一行，并推一条
        info 通知，免得用户只看到托管被跳过却不知道是维护。
        """
        self._maintenance_skipped.add(user.info.user_id)
        await self.record_user_state(user, status="跳过", reason=window.reason)
        line = f"{self.script_info.name} - {user.name}: {window.reason}"
        await self.script_info.set_log(
            f"{self.script_info.log}\n{line}" if self.script_info.log else line
        )
        logger.info(line)
        await Publisher.send(
            id=self.task_info.task_id,
            type="task.notice",
            data=WSTaskNoticeData(
                sourceScriptType="MaaEnd", level="info", message=line
            ),
        )

    @property
    def all_users_maintenance_skipped(self) -> bool:
        """判断本次确有账号，且全部都被维护时段挡下。"""
        users = self.script_info.users.values()
        return bool(self.script_info.users) and all(
            user.info.user_id in self._maintenance_skipped for user in users
        )

    async def notify_maintenance(self) -> None:
        """记录全部账号处于维护期的结论，并通过宿主推送维护提示。"""
        await self.script_info.set_log("所选账号均处于游戏维护时段，本轮跳过")
        try:
            await push_maintenance_notice(
                message=self.maintenance_message, task_info=self.task_info
            )
        except Exception as error:
            logger.opt(exception=True).warning(f"推送维护通知失败: {error}")

    async def final_task(self) -> None:
        """执行 L3 公共收尾；全部账号因维护跳过且无错误或取消时把托管结果记为跳过。"""
        if self._host_already_skipped and not self._entered and not self.cancelled:
            return
        if self._maintenance_only and not self.cancelled and self.error is None:
            await self.script_info.set_state(status="跳过")
            return
        await super().final_task()
        if (
            self.all_users_maintenance_skipped
            and not self.cancelled
            and self.error is None
        ):
            await self.script_info.set_state(status="跳过")

    async def finish(self) -> None:
        """还原原生配置、推送报告与通知，并清理任务前快照。"""
        try:
            if not self.prepared:
                return
            if self._keep_script_config_changes():
                logger.info("原生来源配置会话成功，保留 MaaEnd 原生配置")
            else:
                try:
                    await self._restore_script_config_from_temp()
                except Exception as error:
                    logger.opt(exception=True).error(
                        f"原生配置恢复失败，已保留快照以供下次恢复: {error}"
                    )
                    raise
            self._cleanup_script_config_temp()

            if self.task_info.mode == TaskMode.AUTO_PROXY:
                await config_manager.flush()
                await self._push_proxy_report()
        finally:
            self._install_access_released = True
            self._install_access.close()

    async def _push_proxy_report(self) -> None:
        """把账号结果整理成自动代理报告，连同错误截图一起推送。"""
        users = tuple(self.script_info.users.values())
        update_failures = {
            uid: task
            for uid, task in self._proxy_tasks.items()
            if task.update_failed and not task.stopped_manually
        }
        # 报告区分游戏任务完成和托管/安装失败；不修改账号运行状态、
        # 每日代理计数、失败后清理或安装状态未确认时的阻断。
        completed_users = {
            user.uid
            for user in users
            if user.info.status == "完成"
            or (
                user.uid in update_failures
                and all(update_failures[user.uid].completed_phases.values())
            )
        }
        completed = len(completed_users)
        uncompleted = sum(
            user.uid not in completed_users
            and (
                user.info.status in {"异常", "等待"}
                or user.uid in self._update_blocked_users
            )
            for user in users
        )
        error_count = sum(user.info.status == "异常" for user in users)

        title = (
            f"{datetime.now().strftime('%m-%d')} | "
            f"{self.script_info.info.name or '空白'}"
            f"的{TASK_MODE_ZH[TaskMode.AUTO_PROXY]}任务报告"
        )
        user_result_text = self._render_user_results(
            has_uncompleted=uncompleted > 0 or bool(update_failures)
        )
        # 报告正文整块镜像进调度台，没配推送的用户也能看到账号结果
        if user_result_text:
            await self.script_info.set_log(
                f"{self.script_info.current.log}\n{user_result_text}"
                if self.script_info.current.log
                else user_result_text
            )
        error_images = (
            _format_maaend.collect_recent_error_images(
                self.script_config.info.path,
                started_at_ns=self.error_image_start_ns,
                ended_at_ns=time_ns(),
                diagnostic_paths=self.error_screenshot_paths,
            )
            if error_count and self.error_image_start_ns is not None
            else ()
        )
        report = {
            "title": f"{TASK_MODE_ZH[TaskMode.AUTO_PROXY]}任务报告",
            "script_name": self.script_info.info.name or "空白",
            "start_time": self.begin_time,
            "end_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "completed_count": completed,
            "uncompleted_count": uncompleted,
            "result": user_result_text,
        }
        if error_images:
            report["screenshots"] = screenshot_entries(
                [(image.alt, image) for image in error_images]
            )

        try:
            if self.all_users_maintenance_skipped:
                await self.notify_maintenance()
            elif update_failures and not uncompleted:
                # 游戏任务确实都完成，但安装失败。普通任务报告的失败推送门槛
                # 依赖未完成数，改用现有失败通知目标，避免虚增未完成账号或漏报。
                targets = Notify.failure_targets()
                if targets:
                    await Notify.dispatch_task_notification(
                        payload=_format_maaend.build_update_failure_payload(
                            title=f"{title}：MaaEnd 更新失败",
                            message=report,
                            images=error_images,
                        ),
                        targets=targets,
                        task_info=self.task_info,
                    )
            else:
                await Notify.push_proxy_result(
                    title=title,
                    report=TaskResultReport.from_message(report),
                    task_info=self.task_info,
                    images=error_images,
                )
        except Exception as error:
            logger.opt(exception=True).warning(f"推送代理结果时出现异常: {error}")
            with suppress(Exception):
                await Publisher.send(
                    id=self.task_info.task_id,
                    type="task.notice",
                    data=WSTaskNoticeData(
                        sourceScriptType="MaaEnd",
                        level="error",
                        message=f"推送代理结果时出现异常: {error}",
                    ),
                )

    async def on_crash(self, exc: BaseException) -> None:
        """标记托管异常，尽力还原原生配置并发布错误提示。"""
        await self.script_info.set_state(status="异常")
        logger.opt(exception=True).warning(f"MaaEnd任务出现异常: {exc}")
        # 正常结束的恢复失败会进入此处，但此时安装锁已释放；
        # 留下已提交的快照，由下一次持锁进入时恢复，不再无锁改写安装目录。
        if self.prepared and not self._install_access_released:
            try:
                await self._restore_script_config_from_temp()
            except Exception as error:
                logger.opt(exception=True).warning(
                    f"原生配置恢复失败，已保留快照以供下次恢复: {error}"
                )
            else:
                self._cleanup_script_config_temp()
        if self.task_info.mode == TaskMode.AUTO_PROXY and self.user_config:
            with suppress(Exception):
                await config_manager.flush()
        with suppress(Exception):
            await Publisher.send(
                id=self.task_info.task_id,
                type="task.notice",
                data=WSTaskNoticeData(
                    sourceScriptType="MaaEnd",
                    level="error",
                    message=f"MaaEnd任务出现异常: {exc}",
                ),
            )

    def _render_user_results(self, *, has_uncompleted: bool) -> str:
        """本专项选择报告条目和展示模式，公共服务只负责排版。

        节点详情素材由各账号执行器自持（旧基类的 user_state 已移除），这里只按
        账号选条目、选渲染方式，不读任何旧 manager 私有状态。
        """
        rows = []
        for user in self.script_info.users.values():
            task = self._proxy_tasks.get(user.uid)
            entries = [
                item
                if isinstance(item, log_box.LogEntry)
                else log_box.LogEntry.from_legacy(item)
                for item in (task.push_log if task is not None else ())
                if (item.log_type if isinstance(item, log_box.LogEntry) else item[0])
                != LOG_TYPE_ERROR
                or has_uncompleted
            ]
            mode = task.push_log_mode if task is not None else "关闭"
            if mode == "关闭":
                details = []
            elif mode == "汇总":
                details = _node_report.render_aggregate_push_log(entries)
            else:
                details = _node_report.render_scatter_push_log(entries)
            rows.append(
                UserReportText(
                    name=user.info.name,
                    result=user.info.result,
                    detail_lines=tuple(details),
                )
            )
        return _node_report.render_user_result_text(rows)

    def _keep_script_config_changes(self) -> bool:
        """原生来源配置会话成功时保留 MaaEnd GUI 的写回。

        配置会话的唯一正常出口就是用户在配置窗口点「保存配置」发起的中止，因此这里
        不能把取消当作丢弃的依据，否则原生来源模式下 MaaEnd GUI 的写回会被随后的
        配置复原抹掉。查看会话（ScriptView）不保留任何现场改动，结束后恢复任务前快照。
        """

        task = self._active_config_task
        return (
            self.task_info.mode == TaskMode.SCRIPT_CONFIG
            and task is not None
            and bool(getattr(task, "native_config_saved", False))
        )

    async def _restore_script_config_from_temp(self) -> None:
        """恢复任务开始前的 MaaEnd working 配置。"""

        if (
            not self.temp_path
            or not self.temp_path.exists()
            or not self.maaend_config_dir
        ):
            return
        if not self.had_original_script_config:
            _utils_io.force_rmtree(self.maaend_config_dir)
            if self.maaend_config_dir.exists():
                raise OSError(f"未能清理任务期注入的配置目录: {self.maaend_config_dir}")
            return

        logger.info(f"复原 MaaEnd 脚本配置文件: {self.temp_path}")
        _utils_io.swap_in_dir(self.temp_path, self.maaend_config_dir)

    def _recover_previous_run(self) -> None:
        """处置上次崩溃残留的原始配置快照。"""

        result = _utils_io.recover_native_config(
            self.temp_path,
            self.maaend_config_dir,
            expected_script_id=self.script_info.info.script_id,
            preserve_on_mismatch=True,
        )
        if result == "restored":
            logger.info("已恢复上次中断前的 MaaEnd 原始配置")
        elif result == "legacy":
            logger.warning(
                "检测到上次中断残留的 MaaEnd 原生配置快照由旧版本生成, "
                "已改名保留以便手动恢复"
            )
        elif result == "skipped":
            logger.warning(
                "检测到 MaaEnd 原生配置在中断后被改动, 已保留当前配置和原始快照以便手动恢复"
            )

    def _cleanup_script_config_temp(self) -> None:
        """清掉任务前快照，避免下一轮把它当成待恢复的现场。"""

        if self.temp_path:
            _utils_io.clear_native_config_snapshot(self.temp_path)
