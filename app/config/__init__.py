# config/__init__.py
# -*- coding: utf-8 -*-

"""
Provide the configuration access points most commonly used by higher-level modules.

These helpers wrap the nested Config structure in a clearer interface so that entry points do not
have to construct configuration paths themselves.
"""

from .product_version import PRODUCT_NAME, PRODUCT_VERSION, get_product_version
from .system_settings import Config


def get_live_vision_plugin_name():
    return Config.get_live_vision_plugin_name()


def get_live_vision_recipe_id():
    return Config.get_live_vision_recipe_id()


def get_offline_vision_plugin_name():
    return Config.get_offline_vision_plugin_name()


def get_offline_vision_recipe_id():
    return Config.get_offline_vision_recipe_id()


def get_selected_camera_config():
    return Config.get_camera_config()





def get_offline_state_assessor_name():
    return str(getattr(Config, "OFFLINE_STATE_ASSESSOR_NAME", "legacy_rule_based"))


__all__ = [
    "Config",
    "PRODUCT_NAME",
    "PRODUCT_VERSION",
    "get_product_version",
    "get_live_vision_plugin_name",
    "get_live_vision_recipe_id",
    "get_offline_vision_plugin_name",
    "get_offline_vision_recipe_id",
    "get_offline_state_assessor_name",
    "get_selected_camera_config",

]
