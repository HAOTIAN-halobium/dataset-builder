"""Vendor-neutral discovery evidence from an opened pressure adapter."""
from datetime import UTC, datetime
import json

from contracts_module.hardware_backend_contract import DeviceClass, DeviceDescriptor, DeviceLifecycleState, PumpChannelDescriptor
from runtime_module.prepare_hardware_capabilities import CapabilityEvidenceOrigin, PrepareCapabilityEvidence


def pressure_capability_evidence(selection, controller):
    descriptor = controller.describe_device()
    channels = tuple(controller.describe_channels())
    if not isinstance(descriptor, DeviceDescriptor):
        raise TypeError('Pressure adapter must return a DeviceDescriptor')
    if descriptor.backend_id != selection.adapter_id:
        raise ValueError('Pressure device descriptor does not match the selected adapter')
    if descriptor.device_class not in {DeviceClass.PRESSURE_CONTROLLER, DeviceClass.FLOW_CONTROLLER,
                                     DeviceClass.COMPOSITE_CONTROLLER, DeviceClass.SIMULATOR}:
        raise ValueError('Selected adapter did not report a pressure-capable device')
    if not descriptor.device_id or not descriptor.runtime_available or descriptor.lifecycle_state not in {
            DeviceLifecycleState.OPEN, DeviceLifecycleState.ACTIVE}:
        raise ValueError('Pressure adapter must report current opened device identity; static candidate descriptors cannot admit a run')
    if not channels or any(not isinstance(c, PumpChannelDescriptor) for c in channels):
        raise ValueError('Pressure adapter did not report current channel descriptors')
    if any(c.physical_index is None or not c.controller_id or not c.channel_id or 'mbar' not in c.supported_units for c in channels):
        raise ValueError('Pressure channels require identity, physical index and mbar support')
    if len({c.channel_id for c in channels}) != len(channels):
        raise ValueError('Pressure channel identities must be unique')
    info = getattr(controller, 'component_load_info', None)
    return PrepareCapabilityEvidence(
        origin=CapabilityEvidenceOrigin.SIM_FIXTURE if descriptor.device_class == DeviceClass.SIMULATOR else CapabilityEvidenceOrigin.LIVE_READBACK,
        descriptor=descriptor, pump_channels=channels,
        observed_at_utc=datetime.now(UTC).isoformat().replace('+00:00', 'Z'),
        evidence_reference='current adapter describe_device / describe_channels'
            + (' · COMPONENT: ' + json.dumps(info, ensure_ascii=True) if info else ''),
    )


def builtin_pressure_descriptors(controller, *, simulated):
    """Compatibility conversion at the built-in adapter boundary, never the UI."""
    if not simulated:
        raise ValueError("An extension must provide its own capability evidence")
    backend, vendor, transport = "simulated_pressure","Dataset Builder","in_memory"
    channels = []
    identities = set()
    for item in controller.get_available_pressure_channels():
        index = int(item['index'])
        identity = 'simulated-pressure-0'
        if not identity:
            raise ValueError('Interface omitted controller/device serial identity')
        native = str(item.get('index_id') or index)  # Preserve existing saved channel identities.
        channel_id = f'{backend}:{identity}:{native}:{index}'
        identities.add(identity)
        channels.append(PumpChannelDescriptor(
            channel_id=channel_id, controller_id=identity,
            display_name=f"Physical channel {index + 1} · raw index {index} · {item.get('instrument_type') or 'Pressure channel'}",
            physical_index=index, supported_units=('mbar',),
            setpoint_capability_key=f'pressure.set.{channel_id}', actual_readback_capability_key=f'pressure.actual.{channel_id}',
        ))
    identity = '+'.join(sorted(identities))
    descriptor = DeviceDescriptor(
        backend_id=backend, device_class=DeviceClass.SIMULATOR if simulated else DeviceClass.PRESSURE_CONTROLLER,
        vendor=vendor,
        model='Deterministic simulated pressure controller' if simulated else 'COMPONENT-reported pressure controller',
        device_id=identity, adapter_version='project-current', transport=transport,
        lifecycle_state=DeviceLifecycleState.CLOSED if controller.closed else DeviceLifecycleState.OPEN,
        runtime_available=not controller.closed, capabilities=(),
        serial_number=None if simulated or len(identities) != 1 else identity,
        unavailable_reason='Pressure controller is closed' if controller.closed else None,
    )
    return descriptor, tuple(channels)
