"""Single source of truth for the Dataset Builder product version.

This is deliberately separate from dataset, UI, plugin, recipe, and filter
schema versions. Those contracts evolve independently and must not be inferred
from the application release label.
"""

PRODUCT_NAME = "DATASET BUILDER"
PRODUCT_VERSION = "0.9.0-alpha.1"


def get_product_version() -> str:
    """Return the human-facing application version."""

    return PRODUCT_VERSION


__all__ = ["PRODUCT_NAME", "PRODUCT_VERSION", "get_product_version"]
