"""通过配置按钮使用的调度接口比较 MaaEnd 原生会话的配置。"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from app.api import dispatch
from app.config import ConfigCollection
from app.core import Config
from app.core import Plugin as HostPlugin
from app.core.task_manager import _TaskManager
from app.models.config import PluginRecord, PluginRegistryCollection
from fastapi import FastAPI

from auto_mas_maaend_adapter.config import MaaEndConfig
from auto_mas_maaend_adapter.config_session import ProcessManager
from auto_mas_maaend_adapter.plugin import Plugin


def _write_config(path, tasks):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "instances": [
                    {
                        "id": "automas",
                        "tasks": [
                            {"id": name, "taskName": name, "enabled": enabled}
                            for name, enabled in tasks
                        ],
                    }
                ],
                "lastActiveInstanceId": "automas",
                "settings": {"autoRunOnLaunch": True},
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("shared_exists", "native_exists"), [(True, True), (False, True), (True, False)]
)
async def test_view_and_edit_open_the_same_shared_tasks(
    monkeypatch, tmp_path_factory, shared_exists, native_exists
):
    install = tmp_path_factory.mktemp("maaend-install")
    executable = install / "MaaEnd.exe"
    executable.touch()
    (install / "interface.json").write_text(
        json.dumps(
            {
                "interface_version": 2,
                "name": "MaaEnd",
                "languages": {"zh_cn": "zh.json"},
                "controller": [{"name": "Win32-Front", "type": "Win32"}],
                "resource": [],
                "import": ["tasks.json"],
            }
        ),
        encoding="utf-8",
    )
    (install / "zh.json").write_text("{}", encoding="utf-8")
    (install / "tasks.json").write_text('{"task": []}', encoding="utf-8")
    native = install / "config/mxu-MaaEnd.json"
    native_tasks = [("AutoEssence", True)]
    if native_exists:
        _write_config(native, native_tasks)
        original_native = native.read_bytes()

    scripts = ConfigCollection.build([MaaEndConfig])
    registry = PluginRegistryCollection.build()
    await scripts.activate()
    await registry.activate()
    script_id = scripts.add(
        MaaEndConfig,
        payload={
            "info": {"name": "配置会话测试", "path": str(install)},
            "game_settings": {"controller_type": "Win32-Front"},
        },
    )
    await scripts.commit()
    plugin_id = registry.add(
        PluginRecord, payload={"info": {"plugin_name": "maaend_adapter"}}
    )
    await registry.commit()
    record = registry[plugin_id]
    record._plugin_cls = Plugin
    record.info.state = "enabled"
    await record.commit()
    monkeypatch.setattr(Config, "ScriptConfig", scripts)
    monkeypatch.setattr(Config, "plugin_registry", registry)
    monkeypatch.setitem(HostPlugin.script_types, plugin_id, Plugin.decl)
    dispatch_manager = _TaskManager(plugin_expander=HostPlugin.resolve_script_expander)
    monkeypatch.setattr(dispatch, "TaskManager", dispatch_manager)

    shared = Path("data") / str(script_id) / "Default/ConfigFile/mxu-MaaEnd.json"
    saved_tasks = [("AutoEssence", False), ("ProtocolSpace", True)]
    if shared_exists:
        _write_config(shared, saved_tasks)
        original_shared = shared.read_bytes()

    launched = asyncio.Queue()

    async def read_launch_config(self, program):
        # 替换 Windows MXU 进程入口，读取启动时真实写入安装目录的配置。
        assert program == executable
        config = json.loads(native.read_text(encoding="utf-8"))
        tasks = config["instances"][0]["tasks"]
        await launched.put(
            (
                [(task["taskName"], task["enabled"]) for task in tasks],
                config["settings"]["autoRunOnLaunch"],
            )
        )

    monkeypatch.setattr(ProcessManager, "open_process", read_launch_config)

    app = FastAPI()
    app.include_router(dispatch.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def open_session(mode, *, action, edit=None):
            response = await client.post(
                "/api/dispatch/start",
                json={
                    "mode": mode,
                    "tasks": {
                        "0": {
                            "uid": str(script_id),
                            "children": {"0": {"uid": "default"}},
                        }
                    },
                },
            )
            response.raise_for_status()
            result = response.json()
            assert result["code"] == 200, result
            task_id = result["taskId"]
            try:
                observed = await asyncio.wait_for(launched.get(), timeout=3)
                if edit is not None:
                    _write_config(native, edit)
            finally:
                stopped = await client.post(
                    "/api/dispatch/stop",
                    json={"taskId": task_id, "nativeConfigAction": action},
                )
                stopped.raise_for_status()
                assert stopped.json()["code"] == 200, stopped.json()
            return observed

        viewed = await open_session(
            "ScriptView", action="close", edit=[("ProtocolSpace", False)]
        )
        assert viewed == (saved_tasks if shared_exists else native_tasks, False)
        if not native_exists:
            assert not native.parent.exists()
            assert shared.read_bytes() == original_shared
            return
        assert native.read_bytes() == original_native
        if shared_exists:
            assert shared.read_bytes() == original_shared
        else:
            assert not shared.exists()

        updated_tasks = [("ProtocolSpace", False), ("AutoEssence", True)]
        edited = await open_session("ScriptConfig", action="save", edit=updated_tasks)
        assert native.read_bytes() == original_native
        saved = json.loads(shared.read_text(encoding="utf-8"))["instances"][0]["tasks"]
        assert [(task["taskName"], task["enabled"]) for task in saved] == updated_tasks
        assert viewed == edited
