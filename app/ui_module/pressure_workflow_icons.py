"""Small dependency-free pixel icons for the pressure workflow Studio."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

PRESSURE_WORKFLOW_ICON_NAMES = (
    "new",
    "open",
    "save",
    "undo",
    "redo",
    "copy",
    "paste",
    "duplicate",
    "add_phase",
    "delete",
    "move_left",
    "move_right",
    "zoom_out",
    "zoom_reset",
    "validate",
    "export",
    "close",
    "phase",
    "pressure_oil",
    "pressure_water",
    "timer",
    "steady",
    "operator",
    "pressure_ready",
    "dataset",
    "evidence",
    "lock",
    "unlock",
    "lock_light",
    "unlock_light",
    "confirm",
)

_INK = "#263238"
_BLUE = "#3978b8"
_GOLD = "#d89a2b"
_GREEN = "#2e8b57"
_RED = "#c74646"
_PAPER = "#f8fbff"


def _rect(image: Any, color: str, x0: int, y0: int, x1: int, y1: int) -> None:
    image.put(color, to=(x0, y0, x1, y1))


def _pixels(image: Any, color: str, points: tuple[tuple[int, int], ...]) -> None:
    for x, y in points:
        image.put(color, (x, y))


def _page(image: Any) -> None:
    _rect(image, _INK, 3, 1, 12, 2)
    _rect(image, _INK, 3, 1, 4, 15)
    _rect(image, _INK, 3, 14, 14, 15)
    _rect(image, _INK, 13, 5, 14, 15)
    _rect(image, _PAPER, 4, 2, 12, 14)
    _pixels(image, _INK, ((12, 2), (12, 3), (13, 4)))
    _pixels(image, _BLUE, ((10, 2), (11, 3), (12, 4)))


def _tray(image: Any) -> None:
    _rect(image, _INK, 2, 11, 3, 15)
    _rect(image, _INK, 13, 11, 14, 15)
    _rect(image, _INK, 2, 14, 14, 15)
    _rect(image, _GOLD, 3, 12, 13, 14)


def _draw_new(image: Any) -> None:
    _page(image)
    _rect(image, _GREEN, 9, 9, 15, 11)
    _rect(image, _GREEN, 11, 7, 13, 13)


def _draw_open(image: Any) -> None:
    _tray(image)
    _rect(image, _BLUE, 7, 3, 9, 12)
    _pixels(image, _BLUE, ((5, 5), (6, 4), (9, 4), (10, 5)))


def _draw_save(image: Any) -> None:
    _tray(image)
    _rect(image, _BLUE, 7, 2, 9, 11)
    _pixels(image, _BLUE, ((5, 8), (6, 9), (9, 9), (10, 8)))


def _draw_undo(image: Any) -> None:
    _rect(image, _BLUE, 4, 5, 12, 7)
    _rect(image, _BLUE, 10, 6, 13, 11)
    _pixels(image, _BLUE, ((2, 6), (3, 5), (3, 7), (4, 4), (4, 8)))


def _draw_redo(image: Any) -> None:
    _rect(image, _BLUE, 4, 5, 12, 7)
    _rect(image, _BLUE, 3, 6, 6, 11)
    _pixels(image, _BLUE, ((13, 6), (12, 5), (12, 7), (11, 4), (11, 8)))


def _draw_copy(image: Any) -> None:
    _rect(image, _INK, 5, 2, 14, 12)
    _rect(image, _PAPER, 6, 3, 13, 11)
    _rect(image, _BLUE, 2, 5, 4, 15)
    _rect(image, _BLUE, 3, 13, 11, 15)


def _draw_paste(image: Any) -> None:
    _rect(image, _GOLD, 4, 2, 12, 5)
    _rect(image, _INK, 2, 4, 14, 15)
    _rect(image, _PAPER, 4, 6, 12, 14)


def _draw_duplicate(image: Any) -> None:
    _draw_copy(image)
    _rect(image, _GREEN, 9, 10, 16, 12)
    _rect(image, _GREEN, 11, 8, 13, 14)


def _draw_add_phase(image: Any) -> None:
    _rect(image, _INK, 1, 3, 12, 4)
    _rect(image, _INK, 1, 3, 2, 14)
    _rect(image, _INK, 1, 13, 12, 14)
    _rect(image, _INK, 11, 3, 12, 14)
    _rect(image, _GREEN, 9, 9, 16, 11)
    _rect(image, _GREEN, 11, 7, 13, 14)


def _draw_delete(image: Any) -> None:
    _rect(image, _INK, 2, 3, 14, 4)
    _rect(image, _INK, 2, 3, 3, 15)
    _rect(image, _INK, 13, 3, 14, 15)
    _rect(image, _INK, 2, 14, 14, 15)
    _pixels(
        image,
        _RED,
        ((5, 6), (6, 7), (7, 8), (8, 9), (9, 10), (10, 11),
         (10, 6), (9, 7), (8, 8), (7, 9), (6, 10), (5, 11)),
    )


def _draw_move_left(image: Any) -> None:
    _rect(image, _BLUE, 7, 9, 21, 13)
    _rect(image, _BLUE, 5, 7, 9, 15)
    _rect(image, _BLUE, 3, 9, 7, 13)
    _rect(image, _BLUE, 1, 10, 5, 12)


def _draw_move_right(image: Any) -> None:
    _rect(image, _BLUE, 1, 9, 15, 13)
    _rect(image, _BLUE, 13, 7, 17, 15)
    _rect(image, _BLUE, 15, 9, 19, 13)
    _rect(image, _BLUE, 17, 10, 21, 12)


def _draw_zoom_out(image: Any) -> None:
    _rect(image, _INK, 4, 2, 11, 3)
    _rect(image, _INK, 2, 4, 3, 11)
    _rect(image, _INK, 12, 4, 13, 11)
    _rect(image, _INK, 4, 12, 11, 13)
    _pixels(image, _INK, ((3, 3), (12, 3), (3, 12), (12, 12)))
    _rect(image, _BLUE, 5, 7, 10, 9)
    _rect(image, _INK, 11, 11, 16, 13)
    _rect(image, _INK, 14, 13, 17, 16)


def _draw_zoom_reset(image: Any) -> None:
    _rect(image, _BLUE, 3, 3, 13, 5)
    _rect(image, _BLUE, 3, 3, 5, 8)
    _pixels(image, _BLUE, ((2, 4), (3, 3), (4, 2)))
    _rect(image, _INK, 5, 11, 13, 13)
    _rect(image, _INK, 11, 5, 13, 12)
    _pixels(image, _INK, ((4, 10), (5, 11), (12, 12), (13, 11)))


def _draw_validate(image: Any) -> None:
    _page(image)
    _pixels(
        image,
        _GREEN,
        ((6, 9), (7, 10), (8, 11), (9, 10), (10, 9), (11, 8), (12, 7)),
    )


def _draw_export(image: Any) -> None:
    _page(image)
    _rect(image, _BLUE, 7, 8, 15, 10)
    _pixels(image, _BLUE, ((15, 9), (13, 7), (13, 8), (13, 10), (13, 11)))


def _draw_close(image: Any) -> None:
    _pixels(
        image,
        _RED,
        tuple((index, index) for index in range(3, 13))
        + tuple((15 - index, index) for index in range(3, 13)),
    )


def _draw_phase(image: Any) -> None:
    _rect(image, _BLUE, 2, 3, 6, 7)
    _rect(image, _BLUE, 10, 9, 14, 13)
    _rect(image, _INK, 5, 5, 7, 11)
    _rect(image, _INK, 6, 9, 11, 11)


def _draw_pressure_drop(image: Any, color: str) -> None:
    _pixels(
        image,
        color,
        (
            (8, 2),
            (7, 3), (8, 3), (9, 3),
            (6, 4), (7, 4), (8, 4), (9, 4), (10, 4),
            (5, 5), (6, 5), (7, 5), (8, 5), (9, 5), (10, 5), (11, 5),
            (4, 6), (5, 6), (6, 6), (7, 6), (8, 6), (9, 6), (10, 6), (11, 6), (12, 6),
            (4, 7), (5, 7), (6, 7), (7, 7), (8, 7), (9, 7), (10, 7), (11, 7), (12, 7),
            (4, 8), (5, 8), (6, 8), (7, 8), (8, 8), (9, 8), (10, 8), (11, 8), (12, 8),
            (5, 9), (6, 9), (7, 9), (8, 9), (9, 9), (10, 9), (11, 9),
            (6, 10), (7, 10), (8, 10), (9, 10), (10, 10),
            (7, 11), (8, 11), (9, 11),
        ),
    )


def _draw_pressure_oil(image: Any) -> None:
    _draw_pressure_drop(image, _GOLD)


def _draw_pressure_water(image: Any) -> None:
    _draw_pressure_drop(image, "#55bfe7")


def _draw_timer(image: Any) -> None:
    _rect(image, _INK, 6, 1, 10, 3)
    _pixels(
        image,
        _BLUE,
        (
            (6, 3), (7, 3), (8, 3), (9, 3), (10, 3),
            (4, 4), (5, 4), (11, 4), (12, 4),
            (3, 5), (13, 5), (3, 6), (13, 6), (3, 7), (13, 7),
            (3, 8), (13, 8), (3, 9), (13, 9), (3, 10), (13, 10),
            (4, 11), (5, 12), (6, 13), (7, 13), (8, 13), (9, 13), (10, 13),
            (11, 12), (12, 11),
        ),
    )
    _rect(image, _BLUE, 8, 5, 9, 9)
    _rect(image, _BLUE, 8, 8, 11, 9)


def _draw_steady(image: Any) -> None:
    _rect(image, _GREEN, 2, 8, 5, 10)
    _rect(image, _GREEN, 4, 10, 7, 12)
    _rect(image, _GREEN, 6, 8, 9, 11)
    _rect(image, _GREEN, 8, 6, 11, 9)
    _rect(image, _GREEN, 10, 4, 14, 7)


def _draw_operator(image: Any) -> None:
    _rect(image, _BLUE, 6, 2, 10, 6)
    _rect(image, _INK, 4, 7, 12, 9)
    _rect(image, _INK, 3, 9, 5, 14)
    _rect(image, _INK, 11, 9, 13, 14)
    _rect(image, _INK, 6, 9, 10, 15)


def _draw_pressure_ready(image: Any) -> None:
    _draw_pressure_oil(image)
    _rect(image, _GREEN, 9, 10, 15, 12)
    _rect(image, _GREEN, 11, 8, 13, 14)


def _draw_dataset(image: Any) -> None:
    _rect(image, _BLUE, 3, 3, 13, 5)
    _rect(image, _BLUE, 2, 4, 4, 13)
    _rect(image, _BLUE, 12, 4, 14, 13)
    _rect(image, _BLUE, 3, 7, 13, 9)
    _rect(image, _BLUE, 3, 11, 13, 13)


def _draw_evidence(image: Any) -> None:
    _page(image)
    _rect(image, _GREEN, 6, 7, 11, 9)
    _rect(image, _GREEN, 8, 5, 9, 11)


def _draw_lock(image: Any) -> None:
    _rect(image, _INK, 4, 9, 14, 17)
    _rect(image, _GOLD, 5, 10, 13, 16)
    _rect(image, _INK, 5, 4, 7, 10)
    _rect(image, _INK, 11, 4, 13, 10)
    _rect(image, _INK, 6, 2, 12, 4)


def _draw_unlock(image: Any) -> None:
    _rect(image, _INK, 4, 9, 14, 17)
    _rect(image, _PAPER, 5, 10, 13, 16)
    _rect(image, _INK, 5, 4, 7, 10)
    _rect(image, _INK, 6, 2, 12, 4)
    _rect(image, _INK, 11, 3, 15, 5)
    _rect(image, _INK, 13, 4, 15, 7)


def _draw_lock_light(image: Any) -> None:
    _rect(image, _PAPER, 4, 9, 14, 17)
    _rect(image, _PAPER, 5, 4, 7, 10)
    _rect(image, _PAPER, 11, 4, 13, 10)
    _rect(image, _PAPER, 6, 2, 12, 4)


def _draw_unlock_light(image: Any) -> None:
    _rect(image, _PAPER, 4, 9, 14, 17)
    _rect(image, _PAPER, 5, 4, 7, 10)
    _rect(image, _PAPER, 6, 2, 12, 4)
    _rect(image, _PAPER, 11, 3, 15, 5)
    _rect(image, _PAPER, 13, 4, 15, 7)


def _draw_confirm(image: Any) -> None:
    _pixels(
        image,
        _GREEN,
        ((3, 8), (4, 9), (5, 10), (6, 11), (7, 10), (8, 9), (9, 8), (10, 7), (11, 6), (12, 5), (13, 4)),
    )


_DRAWERS: dict[str, Callable[[Any], None]] = {
    "new": _draw_new,
    "open": _draw_open,
    "save": _draw_save,
    "undo": _draw_undo,
    "redo": _draw_redo,
    "copy": _draw_copy,
    "paste": _draw_paste,
    "duplicate": _draw_duplicate,
    "add_phase": _draw_add_phase,
    "delete": _draw_delete,
    "move_left": _draw_move_left,
    "move_right": _draw_move_right,
    "zoom_out": _draw_zoom_out,
    "zoom_reset": _draw_zoom_reset,
    "validate": _draw_validate,
    "export": _draw_export,
    "close": _draw_close,
    "phase": _draw_phase,
    "pressure_oil": _draw_pressure_oil,
    "pressure_water": _draw_pressure_water,
    "timer": _draw_timer,
    "steady": _draw_steady,
    "operator": _draw_operator,
    "pressure_ready": _draw_pressure_ready,
    "dataset": _draw_dataset,
    "evidence": _draw_evidence,
    "lock": _draw_lock,
    "unlock": _draw_unlock,
    "lock_light": _draw_lock_light,
    "unlock_light": _draw_unlock_light,
    "confirm": _draw_confirm,
}


def build_pressure_workflow_icons(master: Any) -> dict[str, Any]:
    """Create dependency-free PhotoImages owned by the supplied Tk root."""

    import tkinter as tk

    icons: dict[str, Any] = {}
    for name in PRESSURE_WORKFLOW_ICON_NAMES:
        size = (
            22
            if name in {"move_left", "move_right"}
            else 18
            if name in {"lock", "unlock", "lock_light", "unlock_light"}
            else 16
        )
        image = tk.PhotoImage(master=master, width=size, height=size)
        _DRAWERS[name](image)
        icons[name] = image
    return icons


__all__ = ["PRESSURE_WORKFLOW_ICON_NAMES", "build_pressure_workflow_icons"]
