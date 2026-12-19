from __future__ import annotations

from typing import Optional, Tuple

import cv2
import numpy as np


def prepare_frame_pair(frame) -> Tuple[np.ndarray, np.ndarray]:
    if frame is None:
        raise ValueError("Input frame is None.")
    if frame.dtype != np.uint8:
        frame = np.clip(frame, 0, 255).astype(np.uint8)
    if frame.ndim == 2:
        gray = frame
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), gray
    if frame.ndim == 3 and frame.shape[2] == 1:
        gray = frame[:, :, 0]
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), gray
    if frame.ndim == 3 and frame.shape[2] == 3:
        return frame, cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    if frame.ndim == 3 and frame.shape[2] == 4:
        frame_bgr = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
        return frame_bgr, cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    raise ValueError(f"Unsupported frame shape: {getattr(frame, 'shape', None)}")


def apply_standard_preprocessing(gray: np.ndarray, params: Optional[dict] = None) -> np.ndarray:
    params = params or {}
    work = gray.copy()
    if params.get("use_clahe", True):
        clip_limit = float(params.get("clahe_clip_limit", 2.0))
        grid = int(params.get("clahe_grid_size", 8))
        clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(grid, grid))
        work = clahe.apply(work)
    blur_ksize = int(params.get("blur_ksize", 5))
    if blur_ksize > 1:
        if blur_ksize % 2 == 0:
            blur_ksize += 1
        work = cv2.GaussianBlur(work, (blur_ksize, blur_ksize), 0)
    return work


def threshold_gray(gray: np.ndarray, params: Optional[dict] = None) -> np.ndarray:
    params = params or {}
    mode = str(params.get("threshold_mode", "adaptive")).lower()
    invert = bool(params.get("invert", True))
    binary_flag = cv2.THRESH_BINARY_INV if invert else cv2.THRESH_BINARY

    if mode == "adaptive":
        block_size = int(params.get("adaptive_block_size", 11))
        if block_size % 2 == 0:
            block_size += 1
        block_size = max(3, block_size)
        return cv2.adaptiveThreshold(
            gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            binary_flag,
            block_size,
            float(params.get("adaptive_c", 2)),
        )

    if mode == "otsu":
        _, thresh = cv2.threshold(gray, 0, 255, binary_flag | cv2.THRESH_OTSU)
        return thresh

    fixed_threshold = int(params.get("fixed_threshold", 127))
    _, thresh = cv2.threshold(gray, fixed_threshold, 255, binary_flag)
    return thresh


def apply_morphology(binary: np.ndarray, params: Optional[dict] = None) -> np.ndarray:
    params = params or {}
    work = binary.copy()
    kernel_size = int(params.get("morph_kernel_size", 3))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_size, kernel_size))
    open_iter = int(params.get("morph_open_iter", 0))
    close_iter = int(params.get("morph_close_iter", 0))
    dilate_iter = int(params.get("dilate_iter", 0))
    if open_iter > 0:
        work = cv2.morphologyEx(work, cv2.MORPH_OPEN, kernel, iterations=open_iter)
    if close_iter > 0:
        work = cv2.morphologyEx(work, cv2.MORPH_CLOSE, kernel, iterations=close_iter)
    if dilate_iter > 0:
        work = cv2.dilate(work, kernel, iterations=dilate_iter)
    return work


def build_polygon_mask(shape, polygon) -> Optional[np.ndarray]:
    if polygon is None:
        return None
    h, w = int(shape[0]), int(shape[1])
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask, [np.asarray(polygon, dtype=np.int32)], (255,))
    return mask


def apply_channel_mask(binary: np.ndarray, polygon, shape) -> np.ndarray:
    mask = build_polygon_mask(shape, polygon)
    if mask is None:
        return binary
    return cv2.bitwise_and(binary, mask)


def extract_external_contours(binary: np.ndarray):
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return contours
