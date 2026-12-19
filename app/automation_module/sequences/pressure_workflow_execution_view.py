"""Read-only projection of stored workflow boundaries; no executable steps."""
from .closed_hysteresis_step import STEP_SEQUENCE_MODE


def pressure_text(document, values):
    return ', '.join(f'{c.display_name} {values[c.channel_id]:g}'
                     for c in document.channel_configuration().channels) + ' mbar'


def phase_boundary_text(document, node):
    """Describe returns without hiding legacy per-step basis overrides."""
    closed = node.mode == 'step' and node.advanced_metadata.get('pressure_sequence_mode') == STEP_SEQUENCE_MODE
    if node.mode == 'startup' or closed:
        legacy = {
            'oil': document.basis_oil_mbar if node.basis_oil_mbar is None else node.basis_oil_mbar,
            'water': document.basis_water_mbar if node.basis_water_mbar is None else node.basis_water_mbar,
        }
        mapped = node.advanced_metadata.get('pressure_basis_mbar') or document.basis_pressures()
        channels = document.channel_configuration().channels
        role_values = {c.channel_id: legacy[c.runtime_role] for c in channels if c.runtime_role in legacy}
        target = pressure_text(document, mapped)
        # Live uses mapped targets when scientific channels are active, and
        # legacy role fields otherwise. Both are retained in old documents.
        if len(role_values) == len(channels) and role_values != mapped:
            target += '\nLegacy Oil/Water return: ' + pressure_text(document, role_values)
        when = 'On group completion' if closed else 'After point is saved'
        return (f'{when} → return: {target}\n'
                'Wait for pressure convergence, then operator confirmation.\n'
                'Run confirmation may replace the stored basis.')
    if node.step_purpose == 'terminal_basis':
        action = node.advanced_metadata.get('terminal_action', 'return_manual_ready')
        target = document.node_target_pressures(node)
        has_next = document.find_node(node.next_node_id) is not None
        ending = ('Continue to next step after saving' if has_next and action in {'continue_plan', 'release_startup_gate'}
                  else 'Finish; queue handoff checked separately' if action == 'continue_plan'
                  else 'Return to manual ready')
        wait = {'pressure_ready': 'pressure convergence', 'operator': 'operator confirmation',
                'fixed_duration': f'{node.condition_duration_sec:g} s' if node.condition_duration_sec is not None else 'duration not set',
                'steady_state': 'condition gate'}.get(node.completion_policy, node.completion_policy)
        text = f'Explicit end target: {pressure_text(document, target)}\n{ending}; wait: {wait}.'
        if target != document.basis_pressures():
            text += '\nEnd target differs from run basis.'
        return text
    if node.requires_operator_confirmation:
        return 'Before this step: operator confirmation.\nKeep the preceding target while waiting.'
    return ''


def workflow_start_text(document):
    node = document.find_node(document.entry_node_id)
    target = pressure_text(document, document.node_target_pressures(node)) if node else 'no entry step'
    return (f'Start → {target}\nAfter preparation and required confirmations.\n'
            'Stored run basis: ' + pressure_text(document, document.basis_pressures()))
