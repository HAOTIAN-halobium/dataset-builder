"""Convert a frame to an owned Qt image without importing any application host."""
import sys
import numpy as np
from PySide6 import QtGui


def frame_to_qimage(frame: np.ndarray) -> QtGui.QImage:
    array = np.ascontiguousarray(frame)
    height, width = array.shape[:2]
    if array.ndim == 2:
        image = QtGui.QImage(
            array.data,
            width,
            height,
            int(array.strides[0]),
            QtGui.QImage.Format.Format_Grayscale8,
        )
    elif array.shape[2] == 3:
        image = QtGui.QImage(
            array.data,
            width,
            height,
            int(array.strides[0]),
            QtGui.QImage.Format.Format_BGR888,
        )
    elif array.shape[2] == 4:
        image = QtGui.QImage(
            array.data,
            width,
            height,
            int(array.strides[0]),
            QtGui.QImage.Format.Format_ARGB32,
        )
    else:
        raise ValueError("unsupported shared live-frame channel count")
    return image.copy()



def recording_bgr(image: QtGui.QImage) -> np.ndarray:
    """One owned BGR allocation, independent of the GUI image lifetime."""
    if image.isNull():
        raise ValueError("empty recording image")
    if sys.byteorder == "little" and image.format() == QtGui.QImage.Format.Format_RGB32:
        import cv2
        raw = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.bytesPerLine())
        bgra = raw[:, :image.width() * 4].reshape(image.height(), image.width(), 4)
        return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
    converted = image.convertToFormat(QtGui.QImage.Format.Format_BGR888)
    raw = np.frombuffer(converted.constBits(), np.uint8).reshape(image.height(), converted.bytesPerLine())
    return raw[:, :image.width() * 3].reshape(image.height(), image.width(), 3).copy()
