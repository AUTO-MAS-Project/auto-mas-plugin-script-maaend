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

<h1 align="center">AUTO-MAS · MaaEnd 专项</h1>

<p align="center">通过 MaaEnd 托管《明日方舟：终末地》。</p>

<p align="center">
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/AUTO-MAS-Project/auto-mas-plugin-script-maaend?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/forks"><img alt="Forks" src="https://img.shields.io/github/forks/AUTO-MAS-Project/auto-mas-plugin-script-maaend?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/commits/main"><img alt="最近提交" src="https://img.shields.io/github/last-commit/AUTO-MAS-Project/auto-mas-plugin-script-maaend?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/graphs/contributors"><img alt="贡献人数" src="https://img.shields.io/github/contributors/AUTO-MAS-Project/auto-mas-plugin-script-maaend?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/AUTO-MAS-Project/auto-mas-plugin-script-maaend/ci.yml?style=flat-square"></a>
  <a href="https://pypi.org/project/auto-mas-maaend-adapter/"><img alt="PyPI" src="https://img.shields.io/pypi/v/auto-mas-maaend-adapter?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/blob/main/LICENSE"><img alt="许可证" src="https://img.shields.io/github/license/AUTO-MAS-Project/auto-mas-plugin-script-maaend?style=flat-square"></a>
</p>

<!-- maintainers:start -->
**主要负责人**　[@ClozyA](https://github.com/ClozyA)
<!-- maintainers:end -->

## 功能介绍

在托管中选择鹰角插件下的终末地设备或安卓模拟器。每个账号可以继承托管的默认设备，也能固定选择任一兼容设备。修改默认设备只影响选择继承的账号。你可以安排周计划、采集和理智使用，查看奖励、库存、日志与失败截图。暂不支持云终末地网页端。

MaaEnd 脚本程序通过 MXU 执行游戏内操作和账号切换。托管插件管理脚本程序更新、账号配置和备份。鹰角插件负责 PC 游戏的更新、启动和关闭。

## 首次使用

1. 在 Windows 上准备好 MaaEnd 和 MXU，确认安装目录中有 `config/mxu-MaaEnd.json`。
2. 启用 MaaEnd 专项，新建托管，在「游戏管理」中选好游戏和设备。
3. 为账号选择共享、独立或原生配置，设置任务并运行一次。备份可用于预览和恢复账号配置及原生 `config/` 目录。

### PC 设备与游戏更新

本版托管插件至少需要 5.10.0-beta.5 的宿主，请配套更新鹰角插件。每个启动器实例只对应一个发行渠道。共用启动器的两款游戏会分别显示为设备，托管插件只列出终末地设备，账号无需重复选择渠道。切换渠道时，托管插件会先归还旧设备，再申请新设备。

本轮有可运行账号使用默认设备时，托管插件会在预下载阶段临时订阅该设备并检查游戏更新。正式运行时会重新订阅，未检查的设备在对应账号开始前检查。同一轮复用同一设备的更新结果，更新失败只影响使用该设备的账号。不支持独立更新的渠道由平台或启动器在启动时处理。默认设备的检查早于任务列表判空，启用的账号即使没有可执行任务，也可能下载游戏补丁，但不会启动游戏。手动更新入口在设备的「更多」菜单中，使用 5.10.0-beta.5 宿主时请从游戏操作区更新。

删除整个游戏会清空指向它的显式选择，账号的继承设置保留。支持保留设备绑定的宿主只会阻止使用失效设备的账号运行。同一游戏实例重新发现同编号设备后，绑定自动恢复。

### 账号切换与游戏管理

MAS 负责启动与关闭游戏。新托管默认在切换账号时重启游戏。选择直接切换时，仅当下一个可运行账号使用相同游戏和设备时保留游戏，脚本仍会重启。
使用模拟器时，重启游戏只重启实例内的应用，重启模拟器则重启整个实例。

托管正常结束会关闭游戏或整个模拟器实例。手动停止默认保留游戏，可在「游戏管理」中改为关闭。

### 恢复接管前的配置

已经升级到配置格式 `v2.2` 的用户，首次接管前会保留 `scripts.yaml`、`plans.yaml` 和 `queues.yaml`
的原件，备份位于用户数据目录的 `config/legacy-maaend-plugin/`。更早格式的原件仍备份到
`config/legacy-json/pre-upgrade/`。

新版读取旧托管、账号和计划后，只保存小写下划线格式。要还原首次接管前的 `v2.2` 数据，退出新版并另存
当前三份文件，再从 `legacy-maaend-plugin/` 把同名文件复制回 `config/`。

## 问题反馈

遇到问题或有功能建议，请前往 [AUTO-MAS 主仓 Issues](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues) 反馈。

## 参与贡献

先阅读[插件开发与调试](https://doc.auto-mas.top/developer/plugins/fundamentals/develop.html)。插件源码位于 [src](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/tree/main/src)，SDK 和第三方依赖见 [pyproject.toml](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/blob/main/pyproject.toml)。历次更新见[更新日志](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/blob/main/CHANGELOG.md)。

<details>
<summary>开发、测试与发布说明</summary>

### 目录

```text
src/auto_mas_maaend_adapter/
├── plugin.py              # 插件入口与生命周期
├── api.py                 # /api/scripts/maaend/* 路由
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

### 构建

使用 `uv` 调用 Setuptools 构建。

```bash
uv build                 # 同时生成 sdist 和 wheel
uv build --sdist         # 只生成源码包
uv build --wheel         # 只生成 wheel
```

产物在 `dist/`。`auto-mas-core` 由 AUTO-MAS 宿主在运行时以合成发行版提供，不是 PyPI 包，
所以本仓库不生成 `uv.lock`，也不建议直接 `uv sync`。

### 发布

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

### 开发与测试

单元测试使用与插件依赖匹配的 AUTO-MAS 源码。以下命令从插件仓库运行，并把测试数据放在临时目录。

```bash
host=/path/to/AUTO-MAS
adapter="$(pwd)"
test_dir="$(mktemp -d -t maaend-adapter-tests-XXXXXX)"
UV_PROJECT_ENVIRONMENT="$test_dir/.venv" uv sync --project "$host" --locked --group dev
uv pip install --python "$test_dir/.venv/bin/python" "auto-mas-maafw-interface==0.5.4"
(cd "$test_dir" && AUTO_MAS_HOST_SOURCE="$host" \
  "$test_dir/.venv/bin/python" -m pytest -q "$adapter/tests")
"$test_dir/.venv/bin/ruff" check src tests
```

用完整应用联调时，把插件源码放在兼容宿主的 `plugins/maaend_adapter` 下。
请核对宿主实际 SDK 版本与插件依赖是否一致。

插件通过 `auto-mas-core` 和 `auto-mas-maafw-interface` 提供的接口访问宿主和解析库。

</details>

## 关于

### 特别鸣谢

- 感谢 [MaaEnd](https://github.com/MaaEnd/MaaEnd) 开发者维护《明日方舟：终末地》自动化项目。
- 感谢 [AUTO-MAS-MaaFW](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW) 开发者维护项目解析库。

### 贡献者

感谢以下贡献者对本项目做出的贡献

<a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-maaend/graphs/contributors">

  <img src="https://contrib.rocks/image?repo=AUTO-MAS-Project/auto-mas-plugin-script-maaend" />

</a>

### Star History

[![仓库 Star 趋势](https://api.star-history.com/chart?repos=AUTO-MAS-Project/auto-mas-plugin-script-maaend&type=date)](https://www.star-history.com/?repos=AUTO-MAS-Project/auto-mas-plugin-script-maaend&type=date)

### 官方社区

欢迎加入 AUTO-MAS 项目组官方社群！

- QQ 交流群：[957750551](https://qm.qq.com/q/bd9fISNoME)
- QQ 开发者交流群：[1094208135](https://qm.qq.com/q/MJYbfjwScM)
- Telegram：[@AUTO_MAS_top](https://t.me/AUTO_MAS_top)
