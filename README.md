<!-- auto-mas:i18n
{
  "display_name_i18n": {
    "de_DE": "MaaEnd-Adapter",
    "sv_SE": "MaaEnd-adapter",
    "zh_TW": "MaaEnd 專項",
    "zh_CN": "MaaEnd 专项",
    "en": "MaaEnd Adapter",
    "ja": "MaaEnd アダプター"
  },
  "description_i18n": {
    "de_DE": "MaaEnd in AUTO-MAS einbinden, um Aufgaben in Arknights: Endfield zu verwalten.",
    "sv_SE": "Integrerar MaaEnd med AUTO-MAS för att hantera uppgifter i Arknights: Endfield.",
    "zh_TW": "將 MaaEnd 接入 AUTO-MAS，用於託管《明日方舟：終末地》。",
    "zh_CN": "将 MaaEnd 接入 AUTO-MAS，用于托管《明日方舟：终末地》。",
    "en": "Integrates MaaEnd with AUTO-MAS to manage Arknights: Endfield tasks.",
    "ja": "MaaEnd を AUTO-MAS に連携し、『アークナイツ：エンドフィールド』のタスクを管理します。"
  },
  "tags_i18n": {
    "de_DE": ["Skriptadapter", "Arknights: Endfield"],
    "sv_SE": ["Skriptadapter", "Arknights: Endfield"],
    "zh_TW": ["專項適配","明日方舟：終末地"],
    "zh_CN": ["专项适配", "明日方舟：终末地"],
    "en": ["Script adapter", "Arknights: Endfield"],
    "ja": ["スクリプトアダプター", "アークナイツ：エンドフィールド"]
  }
}
-->

# MaaEnd Adapter

AUTO-MAS 的 MaaEnd 专项适配插件，把 MaaEnd 接入 AUTO-MAS 的托管、账号、计划与执行体系。

MaaEnd 是《明日方舟：终末地》的 MaaFramework PI V2 项目，外置图形界面由 MXU 承载。
专项负责安装目录、脚本配置、程序更新、备份恢复、日志和通知。游戏内操作和切换账号由上游执行。

## 功能

本版需要支持清理自定义设备绑定的宿主。请先更新宿主，再启用托管插件。旧宿主无法在删除设备时解除这类绑定，同一编号重新创建后可能连错设备，因此插件会在启用前提示升级。

- 在托管的「游戏管理」中选择鹰角启动器下的终末地设备或安卓模拟器及设备。手动添加鹰角启动器时，两款游戏的客户端路径都可留空，刷新设备后即可选择终末地。账号可以继承托管设备，也能固定选择同一设备或其他兼容设备。修改默认设备只影响继承账号。PC 托管按账号依次切换渠道，先归还旧设备再申请新设备。暂不支持云终末地网页端。
- PC 端由鹰角插件负责游戏更新、启动和关闭。一个启动器实例只对应一个渠道，共用启动器的两款游戏分别显示为设备。托管插件仅选择终末地设备，按设备所属实例确认渠道，账号无需再选服务器。
- 仅当本轮有可运行账号使用默认设备时，宿主才会为预更新临时订阅该设备。整组维护或只选独立设备时跳过默认设备预更新。正式派发时重新订阅，未预更新的设备由对应账号在准备时更新。同一轮复用同一设备的结果。更新失败只影响该设备上的账号。不支持独立更新的渠道在启动时交给平台或启动器处理。请配套更新宿主和鹰角插件。
- 账号：共享、独立、原生三种配置来源，支持账号切换与配置写回。
- 计划：周计划、任务选项、难度、采集与理智配置。
- 专项接管 MaaEnd 程序更新。客户端的手动更新入口位于鹰角游戏适配插件。
- 备份恢复：MAS 账号配置与 MaaEnd 原生 `config/` 的归档、预览、恢复。
- 运行：日志采集、失败截图、通知、奖励与库存统计。
- 桌面分身：Win32 控制器的托管可保存「单独启动时使用的 Windows 会话」
  （`execution_session.target` 取 `main` / `child_session`），队列仍按整条派发。
  历史会话配置由宿主迁移，托管模型不以旧 `Run.ExecutionSession` 覆盖当前选择。

## 环境

- Python 3.12。
- 已安装的 MaaEnd（MXU）及其 `config/mxu-MaaEnd.json`。
- 游戏、模拟器、窗口与账号切换相关功能需要 Windows；配置读写与单元测试可在 Linux 运行。

### 账号切换与游戏管理

MAS 负责启动与关闭游戏。新托管默认在切换账号时重启游戏。选择直接切换时，仅当下一个可运行账号使用相同游戏和设备时保留游戏，脚本仍会重启。
使用模拟器时，重启游戏只重启实例内的应用，重启模拟器则重启整个实例。

托管正常结束会关闭游戏或整个模拟器实例。手动停止默认保留游戏，可在「游戏管理」中改为关闭。

## 安装

请在已迁移 MaaEnd 的 AUTO-MAS 中通过插件中心安装 `auto-mas-maaend-adapter`。
插件 ID 为 `maaend_adapter`，本轮面向 `auto-mas-core==5.10.0b2.dev6`。只依赖公共解析库 `auto-mas-maafw-interface==0.5.1`，由 MXU 运行计划。

### 恢复接管前的配置

已经升级到配置格式 `v2.2` 的用户，首次接管前会保留 `scripts.yaml`、`plans.yaml` 和 `queues.yaml`
的原件，备份位于用户数据目录的 `config/legacy-maaend-plugin/`。更早格式的原件仍备份到
`config/legacy-json/pre-upgrade/`。

新版读取旧托管、账号和计划后，只保存小写下划线格式。要还原首次接管前的 `v2.2` 数据，退出新版并另存
当前三份文件，再从 `legacy-maaend-plugin/` 把同名文件复制回 `config/`。

## 目录

```text
src/auto_mas_maaend_adapter/
├── plugin.py              # 插件入口与生命周期
├── script_api.py          # /api/scripts/maaend/* 路由
├── auto_proxy.py          # MaaEnd 任务执行与账号切换
├── expander.py            # 托管级编排
├── config_service.py      # 动态选项和日志包服务
├── config_session.py      # 脚本配置/查看会话
├── config/                # 托管/账号/计划三类配置模型与旧载荷迁移
├── resource_loader.py     # interface.json、任务定义与词表解析
├── update_takeover.py     # MXU 自身更新会话接管
├── notifications.py       # 通知图片与统计/库存负载
├── push_log.py            # 日志采集规则
├── inventory_report.py    # 奖励与库存展示
└── tools/                 # 安装更新、备份恢复、日志包与切号参数检查
```

## 构建

使用 `uv` 调用 Setuptools 构建。

```bash
uv build                 # 同时生成 sdist 和 wheel
uv build --sdist         # 只生成源码包
uv build --wheel         # 只生成 wheel
```

产物在 `dist/`。`auto-mas-core` 由 AUTO-MAS 宿主在运行时以合成发行版提供，不是 PyPI 包，
所以本仓库不生成 `uv.lock`，也不建议直接 `uv sync`。

## 发布

CI、演练和发布按插件声明的 `auto-mas-core` 依赖匹配主仓 SDK 标签。手动运行 `publish.yml` 可在 Windows 和 Linux 上严格验收，不会上传 PyPI。

默认分支推送和 PR 会构建并校验 wheel 和源码包。官方仓库推送与 `pyproject.toml` 版本一致的
`v<版本>` 标签后，发布任务通过 PyPI Trusted Publishing 上传通过校验的分发包。

| PyPI 字段 | 值 |
| --- | --- |
| PyPI project name | `auto-mas-maaend-adapter` |
| Owner | `AUTO-MAS-Project` |
| Repository name | `auto-mas-plugin-script-maaend` |
| Workflow name | `publish.yml` |
| Environment name | `pypi` |

发版时将本版说明从 `未发布` 移到 [CHANGELOG.md](CHANGELOG.md) 的 `## [版本] - YYYY-MM-DD`
小节。插件市场按 PyPI 发行版本收录更新日志。

## 开发与测试

单元测试使用已包含 MaaEnd 迁移的 AUTO-MAS 源码。即使该源码还显示 `v5.10.0-beta.1`，
测试仍可直接引用源码提供的接口。以下命令从插件仓库运行，并把测试数据放在临时目录。

```bash
host=/path/to/AUTO-MAS
adapter="$(pwd)"
test_dir="$(mktemp -d -t maaend-adapter-tests-XXXXXX)"
UV_PROJECT_ENVIRONMENT="$test_dir/.venv" uv sync --project "$host" --locked --group dev
uv pip install --python "$test_dir/.venv/bin/python" "auto-mas-maafw-interface==0.5.1"
(cd "$test_dir" && AUTO_MAS_HOST_SOURCE="$host" \
  "$test_dir/.venv/bin/python" -m pytest -q "$adapter/tests")
"$test_dir/.venv/bin/ruff" check src tests
```

用完整应用联调时，把插件源码放在兼容宿主的 `plugins/maaend_adapter` 下。
请核对宿主实际 SDK 版本与插件依赖是否一致。

插件通过 `auto-mas-core` 和 `auto-mas-maafw-interface` 提供的接口访问宿主和解析库。

## 许可

AGPL-3.0-or-later。
