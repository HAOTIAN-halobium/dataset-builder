"""Application projection over the existing authoritative operation lease."""

from __future__ import annotations

from pathlib import Path

from runtime_module.offline_execution import (
    LeaseMode,
    LeaseReceipt,
    OperationLeaseService,
)


class OperationCoordinator:
    """Coordinate LIVE and Offline without adding page-local ownership flags.

    Diagnostics tools retain their existing workflow-specific admission and
    safe-close contracts. They are not silently mapped onto LIVE/OFFLINE here.
    """

    def __init__(self, lease_path: str | Path) -> None:
        self._service = OperationLeaseService(lease_path)

    @property
    def lease_path(self) -> Path:
        return self._service.lease_path

    def acquire_live(self, owner_id: str) -> LeaseReceipt:
        return self._service.acquire(LeaseMode.LIVE, owner_id)

    def acquire_offline(self, owner_id: str) -> LeaseReceipt:
        return self._service.acquire(LeaseMode.OFFLINE, owner_id)

    def current(self) -> LeaseReceipt | None:
        return self._service.current()

    def release(self, receipt: LeaseReceipt) -> None:
        self._service.release(receipt)

    @property
    def lease_service(self) -> OperationLeaseService:
        """Return the existing service for already-typed Offline workers."""

        return self._service


__all__ = ["OperationCoordinator"]
