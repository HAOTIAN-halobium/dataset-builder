"""Small replaceable file-picker boundary for offline single-video replay."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional


SUPPORTED_OFFLINE_VIDEO_EXTENSIONS = frozenset({".avi", ".mp4"})


class OfflineVideoSelectionError(ValueError):
    """Raised when an explicitly selected offline source is unusable."""


def normalize_offline_video_path(raw_path) -> str:
    """Normalize one explicit video path without trying to discover a file."""

    text = str(raw_path or "").strip()
    quote_chars = {"'", '"'}
    has_balanced_outer_quotes = (
        len(text) >= 2 and text[0] == text[-1] and text[0] in quote_chars
    )
    if text and (text[0] in quote_chars or text[-1] in quote_chars) and not (
        has_balanced_outer_quotes
    ):
        raise OfflineVideoSelectionError('Unmatched path quotes; select or paste the path again.')
    if has_balanced_outer_quotes:
        text = text[1:-1].strip()
    if not text:
        raise OfflineVideoSelectionError('No video file selected.')

    path = Path(text).expanduser()
    if not path.exists():
        raise OfflineVideoSelectionError(f'Video file not found: {path}')
    if not path.is_file():
        raise OfflineVideoSelectionError(f'The selected path is not a regular file: {path}')
    if path.suffix.lower() not in SUPPORTED_OFFLINE_VIDEO_EXTENSIONS:
        extensions = ", ".join(sorted(SUPPORTED_OFFLINE_VIDEO_EXTENSIONS))
        raise OfflineVideoSelectionError(
            f"Unsupported video extension {path.suffix or '<none>'}; supported: {extensions}"
        )
    return str(path.resolve())


def choose_offline_video_file(
    *,
    initial_dir: Optional[str] = None,
    chooser: Optional[Callable[..., str]] = None,
) -> Optional[str]:
    """Open a native picker and return a validated path, or ``None`` on cancel."""

    root = None
    if chooser is None:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chooser = filedialog.askopenfilename
    try:
        selected = chooser(
            title='Select the Offline video',
            initialdir=str(initial_dir or ""),
            filetypes=(
                ('Video files', "*.avi *.mp4"),
                ('All files', "*.*"),
            ),
        )
    finally:
        if root is not None:
            root.destroy()
    if not str(selected or "").strip():
        return None
    return normalize_offline_video_path(selected)
