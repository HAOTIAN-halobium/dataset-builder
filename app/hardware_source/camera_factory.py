# hardware_source/camera_factory.py

import json
from collections.abc import Mapping
from typing import Any

from config import Config
from contracts_module.hardware_backend_contract import DeviceClass
from hardware_source.frame_source import FrameSource
from runtime_module.hardware_adapter_registry import (
    construct_adapter,
    external_adapter_identity,
    resolve_adapter_declaration,
)
from runtime_module.prepare_hardware_capabilities import (
    ConfirmedAdapterSelection, require_current_installation,
)


def _get_camera_config(source_name):
    return Config.get_camera_config(source_name)


def _validate_frame_source(camera) -> FrameSource:
    if not isinstance(camera, FrameSource):
        raise TypeError(
            "相机源必须实现 FrameSource 接口: "
            "start/get_frame/get_frame_size/get_info/close"
        )
    return camera


def _canonical_source_name(source_name: object) -> str:
    source = str(source_name or "").strip().lower()
    if not source:
        raise ValueError("Select a camera adapter first.")
    try:
        declaration = resolve_adapter_declaration(source)
    except KeyError as exc:
        raise ValueError(
            f"未知 CAMERA_SOURCE: {source}. 请检查声明式相机适配器清单"
        ) from exc
    if declaration.device_class not in {DeviceClass.CAMERA, DeviceClass.SIMULATOR}:
        raise ValueError(f"适配器不是相机源: {declaration.adapter_id}")
    return declaration.adapter_id


def get_camera_source_spec(
    source_name: object | None = None,
    *,
    selection: ConfirmedAdapterSelection | None = None,
) -> dict[str, Any]:
    """Return a plain spawn-safe description without constructing an COMPONENT.

    Windows child processes do not inherit process-local ``Config`` overrides.
    Serializing the selected source and its exact configuration prevents an
    isolated child from silently reopening the default camera instead.
    """

    requested_source = (
        selection.adapter_id
        if selection is not None
        else getattr(Config, "CAMERA_SOURCE", "")
        if source_name is None
        else source_name
    )
    canonical = _canonical_source_name(requested_source)
    if selection is not None and selection.adapter_id != canonical:
        raise ValueError("confirmed camera adapter does not match requested source")
    raw_config = dict(_get_camera_config(canonical) or {})
    declaration = resolve_adapter_declaration(canonical)
    if (
        selection is not None
        and declaration.component_config_key
    ):
        if declaration.component_path_kind != "none" and not selection.component_path.strip():
            raise ValueError("Select and validate the camera COMPONENT path; configured defaults will not replace an empty selection")
        raw_config[declaration.component_config_key] = selection.component_path
    try:
        # The JSON round trip both validates and detaches nested mutable values.
        config = json.loads(
            json.dumps(raw_config, ensure_ascii=False, allow_nan=False)
        )
    except (TypeError, ValueError) as exc:
        raise TypeError(
            f"相机配置必须可序列化后才能跨进程启动: source={canonical}"
        ) from exc
    if not isinstance(config, dict):
        raise TypeError("相机配置序列化后必须仍为字典")
    spec = {
        "schema_version": "camera-source-spec-v1",
        "source": canonical,
        "config": config,
    }
    if selection is not None:
        spec["adapter_selection"] = selection.to_dict()
    elif not declaration.builtin:
        spec["source_identity"] = external_adapter_identity(declaration)
    return spec


def create_camera_source_from_spec(spec: Mapping[str, Any]) -> FrameSource:
    """Construct exactly the camera declared by a validated plain spec."""

    if str(spec.get("schema_version", "")) != "camera-source-spec-v1":
        raise ValueError("不支持的相机源规格版本")
    source = _canonical_source_name(spec.get("source"))
    raw_selection = spec.get("adapter_selection")
    if "adapter_selection" in spec and not isinstance(raw_selection, Mapping):
        raise ValueError("Invalid camera adapter selection.")
    if isinstance(raw_selection, Mapping):
        selection = ConfirmedAdapterSelection.from_mapping(raw_selection)
        if selection.adapter_id != source:
            raise ValueError("camera source spec does not match confirmed adapter")
    raw_config = spec.get("config")
    if not isinstance(raw_config, Mapping):
        raise TypeError("相机源规格中的 config 必须是映射")
    if not all(isinstance(key, str) for key in raw_config):
        raise TypeError("相机源规格中的 config key 必须是字符串")
    config: dict[str, Any] = {str(key): value for key, value in raw_config.items()}
    declaration = resolve_adapter_declaration(source)
    if isinstance(raw_selection, Mapping) and declaration.component_config_key:
        selected_path = str(raw_selection.get('component_path') or '')
        if config.get(declaration.component_config_key) != selected_path:
            raise ValueError('camera COMPONENT path does not match the confirmed selection')
        if declaration.component_path_kind != 'none' and not selected_path.strip():
            raise ValueError('confirmed camera COMPONENT path is empty')
    if isinstance(raw_selection, Mapping):
        require_current_installation(selection)
    elif not declaration.builtin and spec.get("source_identity") != external_adapter_identity(declaration):
        raise ValueError("External camera source changed. Select and validate again.")

    return _validate_frame_source(construct_adapter(source, config=config))


def create_camera_source(
    selection: ConfirmedAdapterSelection | None = None,
) -> FrameSource:
    """
    Create the camera source selected by Config.CAMERA_SOURCE.

    Key principles:
    1. main.py does not need to know the specific camera model.
    2. Import only the selected camera's COMPONENT, so a missing COMPONENT for an unused camera cannot crash the
    application.
    3. Each camera reads only its own configuration block.
    """
    # Preserve the legacy in-process configuration path exactly. Strict JSON
    # detachment is required only when a spec crosses the process boundary.
    return create_camera_source_from_spec(
        get_camera_source_spec(selection=selection)
    )
