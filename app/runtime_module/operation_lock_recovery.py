"""Short cross-process lock transactions and explicit stale-owner evidence."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
from runtime_module.runtime_continuity import process_birth


@contextmanager
def lease_transaction(path: Path):
    """The OS releases this guard on process death; its empty file is harmless."""
    guard = path.with_name(path.name + '.guard')
    guard.parent.mkdir(parents=True, exist_ok=True)
    with guard.open('a+b') as stream:
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def owner_status(payload: dict) -> str:
    if not payload.get('pid') or not payload.get('process_birth'):
        return 'unknown' if payload.get('token') else 'legacy_unknown'
    state, birth = process_birth(int(payload['pid']))
    if state == 'alive' and birth != payload['process_birth']:
        return 'dead'  # PID reused by a different process.
    return state
