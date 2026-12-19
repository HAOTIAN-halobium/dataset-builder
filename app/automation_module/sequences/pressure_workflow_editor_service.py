"""Shared, UI-neutral editing backend for pressure workflow authoring."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from .pressure_channel_configuration import (
    PressureChannelConfiguration,
    compatibility_values,
    normalized_pressure_map,
    runtime_channel_block_reason,
    store_basis_pressures,
    store_channel_configuration,
    store_target_pressures,
)
from .pressure_plan_compiler import compile_pressure_plan_document
from .pressure_plan_document import PressurePlanDocument, PressurePlanNode
from .pressure_plan_validator import validate_pressure_plan_document


class PressureWorkflowEditorService:
    """Own document mutations without owning widgets, pumps or run state."""

    def __init__(self, document: PressurePlanDocument):
        self.document = document

    @property
    def channel_configuration(self) -> PressureChannelConfiguration:
        return self.document.channel_configuration()

    def runtime_block_reason(self) -> str:
        return runtime_channel_block_reason(self.channel_configuration)

    def configure_channels(
        self,
        configuration: PressureChannelConfiguration,
        *,
        basis_pressures: Mapping[str, Any] | None = None,
    ) -> None:
        old_configuration = self.document.channel_configuration()
        groups = self.document.metadata.get('closed_hysteresis_groups') or {}
        if groups and {c.channel_id for c in configuration.channels} != {c.channel_id for c in old_configuration.channels}:
            raise ValueError('A dynamic hysteresis group keeps its channel IDs. Create a new workflow to change participating channels; names and colours may be edited.')
        old_basis = self.document.basis_pressures()
        old_defaults = self.new_phase_defaults()
        old_targets = {
            node.node_id: self.document.node_target_pressures(node)
            for node in self.document.nodes
        }

        def migrate(values: Mapping[str, float]) -> dict[str, float]:
            by_old_role = {
                channel.runtime_role: channel.channel_id
                for channel in old_configuration.channels
                if channel.runtime_role
            }
            result: dict[str, float] = {}
            for channel in configuration.channels:
                if channel.channel_id in values:
                    result[channel.channel_id] = float(values[channel.channel_id])
                elif channel.runtime_role in by_old_role:
                    result[channel.channel_id] = float(
                        values[by_old_role[channel.runtime_role]]
                    )
                else:
                    result[channel.channel_id] = 0.0
            return result

        migrated_basis = (
            normalized_pressure_map(
                basis_pressures,
                configuration,
                label="basis pressure",
            )
            if basis_pressures is not None
            else migrate(old_basis)
        )
        migrated_targets = {
            node_id: migrate(values) for node_id, values in old_targets.items()
        }
        self.document.configure_channels(
            configuration,
            basis_pressures=migrated_basis,
            node_targets=migrated_targets,
        )
        if 'studio_new_phase_defaults_mbar' in self.document.metadata:
            self.set_new_phase_defaults(migrate(old_defaults))
        for group in groups.values():
            if group.get('pressure_channel_configuration'):
                group['pressure_channel_configuration'] = configuration.to_dict()
                group['pressure_basis_mbar'] = dict(migrated_basis)

    def set_basis_pressures(self, values: Mapping[str, Any]) -> dict[str, float]:
        configuration = self.channel_configuration
        # Freeze the authoring seed before changing an execution setting.
        defaults = normalized_pressure_map(self.new_phase_defaults(), configuration, label='new-step default')
        normalized_pressure_map(values, configuration, label="run basis")
        normalized = store_basis_pressures(
            self.document.metadata, configuration, values
        )
        self.document.metadata.setdefault('studio_new_phase_defaults_mbar', dict(defaults))
        for group in (self.document.metadata.get('closed_hysteresis_groups') or {}).values():
            if group.get('pressure_channel_configuration'):
                group['pressure_basis_mbar'] = dict(normalized)
        for node in self.document.nodes:
            if 'pressure_basis_mbar' in node.advanced_metadata:
                node.advanced_metadata['pressure_basis_mbar'] = dict(normalized)
        (
            self.document.basis_oil_mbar,
            self.document.basis_water_mbar,
        ) = compatibility_values(
            configuration,
            normalized,
            fallback_oil=self.document.basis_oil_mbar,
            fallback_water=self.document.basis_water_mbar,
        )
        return normalized

    def new_phase_defaults(self) -> dict[str, float]:
        values = self.document.metadata.get('studio_new_phase_defaults_mbar')
        if values is None:
            return self.document.basis_pressures()
        return normalized_pressure_map(values, self.channel_configuration, label='new-step default')

    def set_new_phase_defaults(self, values: Mapping[str, Any]) -> dict[str, float]:
        normalized = normalized_pressure_map(values, self.channel_configuration, label='new-step default')
        self.document.metadata['studio_new_phase_defaults_mbar'] = normalized
        return normalized

    def add_phase(self, node_id: str, *, title: str) -> PressurePlanNode:
        basis = self.new_phase_defaults()
        configuration = self.channel_configuration
        oil, water = compatibility_values(configuration, basis)
        node = PressurePlanNode(
            node_id=str(node_id),
            title=str(title),
            target_oil_mbar=oil,
            target_water_mbar=water,
        )
        store_target_pressures(node.advanced_metadata, configuration, basis)
        self.document.append_node(node)
        return node

    def apply_node_patch(
        self,
        node_id: str,
        patch: Mapping[str, Any],
    ) -> PressurePlanNode:
        node = self.document.find_node(str(node_id))
        if node is None:
            raise ValueError("Select a valid phase before applying changes")
        if node.locked_group and node.group_id in (self.document.metadata.get('closed_hysteresis_groups') or {}):
            # Dynamic steps are expanded from the group specification. Editing
            # one seed cannot safely change that specification independently.
            for key, value in patch.items():
                current = (
                    self.document.node_target_pressures(node)
                    if key == 'pressure_targets_mbar' else getattr(node, key, None)
                )
                if key not in {'title', 'note'} and value != current:
                    raise ValueError('Dynamic hysteresis pressures and completion rules belong to the whole group. Generate a new workflow to change them.')
        prior = deepcopy(node.to_dict())
        try:
            values = patch.get("pressure_targets_mbar")
            for key, value in patch.items():
                if key == "pressure_targets_mbar":
                    continue
                if not hasattr(node, key):
                    raise ValueError(f"unknown phase field: {key}")
                setattr(node, key, value)
            if isinstance(values, Mapping):
                configuration = self.channel_configuration
                normalized = store_target_pressures(
                    node.advanced_metadata, configuration, values
                )
                node.target_oil_mbar, node.target_water_mbar = compatibility_values(
                    configuration,
                    normalized,
                    fallback_oil=node.target_oil_mbar,
                    fallback_water=node.target_water_mbar,
                )
            result = validate_pressure_plan_document(self.document)
            errors = [issue for issue in result.errors if issue.node_id == node.node_id]
            if errors:
                raise ValueError("; ".join(issue.message for issue in errors))
        except Exception:
            restored = PressurePlanNode.from_dict(prior)
            index = self.document.nodes.index(node)
            self.document.nodes[index] = restored
            raise
        return node

    def normalize_metadata(self) -> None:
        configuration = self.channel_configuration
        basis = self.document.basis_pressures()
        store_channel_configuration(self.document.metadata, configuration)
        store_basis_pressures(self.document.metadata, configuration, basis)
        for node in self.document.nodes:
            store_target_pressures(
                node.advanced_metadata,
                configuration,
                self.document.node_target_pressures(node),
            )

    def compile(self):
        self.normalize_metadata()
        return compile_pressure_plan_document(self.document)


__all__ = ["PressureWorkflowEditorService"]
