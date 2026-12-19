"""Public UI exports; load a component only when it is requested."""
from importlib import import_module

_EXPORTS = {
    "DisplayComposer": "display_composer",
    "render_vision_result_for_display": "display_composer",
    "PressureSequenceEditorWindow": "pressure_sequence_editor",
    "DropletGenerationStateSelectorWindow": "droplet_generation_state_selector",
    "UiVideoCompressionProgressWindow": "ui_video_compression_progress",
    "OfflineVideoSelectionError": "offline_video_selector",
    "choose_offline_video_file": "offline_video_selector",
    "normalize_offline_video_path": "offline_video_selector",
    "choose_offline_supplement_context": "offline_supplement_dialog",
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
