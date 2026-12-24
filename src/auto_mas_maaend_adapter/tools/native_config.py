from pathlib import Path

from auto_mas_core.host.utils import io as _utils_io


def inject_native_config(source: Path, target: Path, script_id: str) -> None:
    """换入前记录来源指纹，确保目录改名后、确认注入前中断仍可恢复。"""
    snapshot = Path.cwd() / "data" / script_id / "Temp"
    state = _utils_io.read_native_config_snapshot(snapshot, expected_script_id=script_id)
    if state is not None:
        fingerprint = _utils_io.dir_fingerprint(source)
        # 基线本身无需恢复，避免重换未改动的原生目录。
        if fingerprint != state.baseline:
            _utils_io.write_native_config_snapshot(
                snapshot,
                script_id=script_id,
                original_exists=state.original_exists,
                baseline=state.baseline,
                injected=state.injected,
                pending_injected=fingerprint,
            )
    _utils_io.swap_in_dir(source, target)
    _utils_io.mark_native_config_injected(snapshot, target, script_id=script_id)
