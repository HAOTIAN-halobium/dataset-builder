"""Reviewed integration profiles for the novice workbench, never COMPONENT imports.

A profile reuses an existing integration; it is not inferred from symbol names.
Unknown packages require developer review instead of user-written code.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Mapping

PROFILE = "abstract_mapping"

def identify_component(source: str | Path, reference_source: str | Path = "") -> dict[str, Any]:
    from runtime_module.adapter_source_inspection import inspect_component_sources
    inspection = inspect_component_sources(source)
    base = {"supported": False, "inspection": inspection,
            "source_root": inspection["source_root"], "message": inspection["message"]}
    return base

def profile_mapping(identified, adapter_id):
    raise ValueError("Use an explicitly reviewed mapping")

def validate_profile(mapping):
    return ["No built-in device profile"]

def create_profile_adapter(mapping, **kwargs):
    raise ValueError("An independently reviewed extension is required")
