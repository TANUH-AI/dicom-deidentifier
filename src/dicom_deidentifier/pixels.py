"""Inspect DICOM pixel data for burned-in text with OCR.

`check_pixels_dataset` runs `rapidocr_onnxruntime` over a dataset's pixel data and returns
`DicomFinding`s for detected text outside `ALLOWED_ORIENTATION_MARKERS`; multi-frame series
are sampled at their first, middle and last frames, and large frames are downscaled first.
`ensure_ocr_available` checks the library is importable before a batch starts and raises
`PixelOcrUnavailable` when the `ocr` extra is not installed.

Text the OCR reads is never copied into a finding, because it may be the patient's own name.
Anything outside the marker list is reported, digits, scale marks and vendor names included,
so a clean-but-annotated image can be held for review; a name the check misses costs more
than a false alarm. Frames the installed decoders cannot unpack are reported as errors, since
a file that could not be checked must not read as one that was.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

import numpy as np
from PIL import Image
from pydicom.dataset import Dataset

from dicom_deidentifier.models import DicomFinding, Severity

ALLOWED_ORIENTATION_MARKERS: frozenset[str] = frozenset(
    {
        "L",
        "R",
        "A",
        "P",
        "S",
        "I",
        "CC",
        "MLO",
        "RCC",
        "LCC",
        "RMLO",
        "LMLO",
        "AP",
        "PA",
        "LAT",
        "OBL",
        "ML",
        "LM",
    }
)

_MAX_OCR_SIDE = 2048
_MIN_CONFIDENCE = 0.5
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")

BURNED_IN_TEXT = "burned_in_text_detected"
PIXEL_DECODE_ERROR = "pixel_decode_error"


class PixelOcrUnavailable(RuntimeError):
    """Raised when `rapidocr-onnxruntime` is not installed."""


@lru_cache(maxsize=1)
def _ocr_engine() -> Any:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as error:
        raise PixelOcrUnavailable(
            "Pixel OCR requires rapidocr-onnxruntime; install with: uv pip install -e '.[ocr]'"
        ) from error
    return RapidOCR()


def ensure_ocr_available() -> None:
    """Verify `rapidocr-onnxruntime` is importable before starting a batch."""
    _ocr_engine()


def _normalize_frame(frame: np.ndarray[Any, Any], *, invert: bool) -> np.ndarray[Any, Any]:
    """Convert a 2D grayscale or 3D RGB array to an 8-bit uint8 image, resizing if huge."""
    arr = np.asarray(frame, dtype=np.float32)
    lo = float(np.min(arr))
    hi = float(np.max(arr))
    scaled = (arr - lo) / (hi - lo) * 255.0 if hi > lo else np.zeros_like(arr)
    if invert:
        scaled = 255.0 - scaled
    img_u8 = np.clip(scaled, 0, 255).astype(np.uint8)

    pil = Image.fromarray(img_u8)
    w, h = pil.size
    longest = max(w, h)
    if longest > _MAX_OCR_SIDE:
        ratio = _MAX_OCR_SIDE / longest
        pil = pil.resize(
            (max(1, int(w * ratio)), max(1, int(h * ratio))), Image.Resampling.BILINEAR
        )
    return np.asarray(pil)


def _sample_frames(pixel_array: np.ndarray[Any, Any]) -> list[np.ndarray[Any, Any]]:
    """Return the frames to inspect: all for single-frame, first/middle/last for cine."""
    if pixel_array.ndim == 2:
        return [pixel_array]
    if pixel_array.ndim == 3 and pixel_array.shape[-1] in (3, 4):
        return [pixel_array]
    if pixel_array.ndim >= 3:
        n = pixel_array.shape[0]
        indices = sorted({0, n // 2, n - 1})
        return [pixel_array[i] for i in indices]
    return []


def _is_non_marker_text(text: str) -> bool:
    cleaned = _NON_ALNUM.sub("", text).upper()
    if not cleaned:
        return False
    return cleaned not in ALLOWED_ORIENTATION_MARKERS


def check_pixels_dataset(dataset: Dataset) -> tuple[DicomFinding, ...]:
    """Run OCR on `dataset.pixel_array` and return findings for any non-marker text."""
    if "PixelData" not in dataset:
        return ()

    engine = _ocr_engine()
    try:
        pixels = dataset.pixel_array
    except Exception as error:
        return (
            DicomFinding(
                tag="(7FE0,0010)",
                keyword="PixelData",
                severity=Severity.ERROR,
                code=PIXEL_DECODE_ERROR,
                message=f"Could not decode pixel data for OCR: {type(error).__name__}",
            ),
        )

    photometric = str(dataset.get("PhotometricInterpretation", "")).strip().upper()
    invert = photometric == "MONOCHROME1"

    detected_regions = 0
    for frame in _sample_frames(pixels):
        img = _normalize_frame(frame, invert=invert)
        result, _ = engine(img)
        if not result:
            continue
        for item in result:
            if len(item) < 3:
                continue
            text = str(item[1])
            try:
                conf = float(item[2])
            except (TypeError, ValueError):
                conf = 0.0
            if conf >= _MIN_CONFIDENCE and _is_non_marker_text(text):
                detected_regions += 1

    if detected_regions == 0:
        return ()

    return (
        DicomFinding(
            tag="(7FE0,0010)",
            keyword="PixelData",
            severity=Severity.ERROR,
            code=BURNED_IN_TEXT,
            message=(
                f"Potential burned-in text detected in pixel data ({detected_regions} region(s))"
            ),
        ),
    )
