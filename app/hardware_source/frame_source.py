# -*- coding: utf-8 -*-

"""Hardware-independent contracts for live frame sources."""

from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, Tuple, runtime_checkable


@runtime_checkable
class FrameSource(Protocol):
    """Required lifecycle shared by every live frame source."""

    def start(self) -> bool:
        ...

    def get_frame(self) -> Optional[Any]:
        ...

    def get_frame_size(self) -> Tuple[int, int]:
        ...

    def get_info(self) -> Dict[str, Any]:
        ...

    def close(self) -> None:
        ...


