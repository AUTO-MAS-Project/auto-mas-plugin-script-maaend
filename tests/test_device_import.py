"""按 MaaEnd 保存的设备绑定游戏管理里的条目。"""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.config import ConfigCollection, config_manager

from auto_mas_maaend_adapter import device_import
from auto_mas_maaend_adapter.config import MaaEndConfig, MaaEndUserConfig
from auto_mas_maaend_adapter.config.binding import GameManager


def _game(kind, **device_info):
    device = uuid4()
    return SimpleNamespace(
        uid=uuid4(),
        info=SimpleNamespace(
            type=kind, channel="CN", path=device_info.pop("path", None)
        ),
        devices={device: SimpleNamespace(info=SimpleNamespace(**device_info))},
    )


@pytest.fixture(autouse=True)
def game_types(monkeypatch):
    monkeypatch.setattr(
        GameManager,
        "game_type_key",
        lambda game: "hypergryph_launcher" if game.info.type == "client" else "mumu",
    )


def test_match_device_by_address_or_program_path(tmp_path):
    exe = tmp_path / "Endfield.exe"
    client = _game("client", path=exe)
    emulator = _game("emulator", adb_address="127.0.0.1:16384")
    games = [client, emulator]
    saved = [
        {"adbDeviceAddress": "127.0.0.1:16384"},
        {"connectedProgramPath": str(exe)},
    ]

    assert device_import.match_device("ADB", saved, games) == (
        emulator.uid,
        next(iter(emulator.devices)),
    )
    assert device_import.match_device("Win32-Front", saved, games) == (
        client.uid,
        next(iter(client.devices)),
    )
    # 同一地址对应两个设备时不猜。
    twin = _game("emulator", adb_address="127.0.0.1:16384")
    assert device_import.match_device("ADB", saved, [emulator, twin]) is None


@pytest.mark.parametrize("reason", ["", "原设备不可用"])
async def test_import_only_fills_empty_binding(tmp_path_factory, monkeypatch, reason):
    root = tmp_path_factory.mktemp("install")
    (root / "config").mkdir()
    (root / "config/mxu-MaaEnd.json").write_text(
        json.dumps(
            {"instances": [{"savedDevice": {"adbDeviceAddress": "127.0.0.1:16384"}}]}
        ),
        encoding="utf-8",
    )
    emulator = _game("emulator", adb_address="127.0.0.1:16384")

    class Games(dict):
        def get(self, key, default=None):
            return emulator if str(key) == str(emulator.uid) else default

    scripts = ConfigCollection.build([MaaEndConfig])
    await scripts.activate()
    uid, user_id = uuid4(), uuid4()
    scripts.add(
        MaaEndConfig,
        uid=uid,
        payload={
            "Info": {"Name": "测试托管", "Path": str(root)},
            "Game": {"ControllerType": "ADB"},
            "game": {"unavailable_reason": reason},
        },
    )
    await scripts.commit()
    script = scripts[uid]
    script.users.add(MaaEndUserConfig, uid=user_id)
    await script.users.commit()
    get_collection = config_manager.get_collection
    games = Games({emulator.uid: emulator})
    monkeypatch.setattr(
        config_manager,
        "get_collection",
        lambda name: games if name == "games" else get_collection(name),
    )

    assert await device_import.import_saved_device(script) is (not reason)

    user = script.users[user_id]
    if reason:
        assert (script.game.game_id, user.game.game_id) == ("-", "-")
    else:
        assert str(script.game.game_id) == str(emulator.uid)
        assert str(script.game.device_id) == str(next(iter(emulator.devices)))
        assert user.game.game_id == "@parent"
