"""Register recipe-backed historical aliases without wrapper modules."""

from __future__ import annotations

from typing import Any, Optional

from vision_module.recipes.loader import VisionRecipeLoader, get_default_recipe_loader


class _RecipeFactory:
    def __init__(self, alias: str, loader: VisionRecipeLoader):
        self.alias = str(alias)
        self.loader = loader

    def __call__(self, config: Optional[dict[str, Any]] = None):
        return self.loader.create(self.alias, config=config)


def register_recipe_catalog(registry, loader: Optional[VisionRecipeLoader] = None) -> None:
    selected_loader = loader or get_default_recipe_loader()
    for alias in selected_loader.list_aliases():
        registry.register(alias, _RecipeFactory(alias, selected_loader))
