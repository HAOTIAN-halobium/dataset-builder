"""Read-only pressure-sequence views shared by automation and persistence."""

from __future__ import annotations

from typing import Any, Protocol, Sequence


class PressureSequenceStepView(Protocol):
    @property
    def step_id(self) -> str: ...

    @property
    def mode(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def basis_oil_mbar(self) -> float: ...

    @property
    def basis_water_mbar(self) -> float: ...

    @property
    def target_oil_mbar(self) -> float: ...

    @property
    def target_water_mbar(self) -> float: ...

    @property
    def group_id(self) -> str | None: ...

    @property
    def locked_group(self) -> bool: ...

    @property
    def requires_operator_confirmation(self) -> bool: ...

    @property
    def regime_code(self) -> str: ...

    @property
    def note(self) -> str: ...

    @property
    def created_at(self) -> str: ...

    @property
    def metadata(self) -> dict[str, Any]: ...


class PressureSequencePlanView(Protocol):
    @property
    def plan_id(self) -> str: ...

    @property
    def schema_version(self) -> int: ...

    @property
    def created_at(self) -> str: ...

    @property
    def basis_oil_mbar(self) -> float: ...

    @property
    def basis_water_mbar(self) -> float: ...

    @property
    def metadata(self) -> dict[str, Any]: ...

    @property
    def steps(self) -> Sequence[PressureSequenceStepView]: ...
