"""Tests for OCR pixel inspection: stubbed for unit speed, one real run behind a marker."""

from __future__ import annotations

import io
from pathlib import Path

import pydicom
import pytest

from tanuh_deidentifier.audit import audit_bytes
from tanuh_deidentifier.models import Severity
from tanuh_deidentifier.pixels import (
    BURNED_IN_TEXT,
    PIXEL_DECODE_ERROR,
    check_pixels_dataset,
)
from tests.synth import KEY, make_multiframe_bytes, make_text_dicom_bytes


def test_marker_only_text_passes(monkeypatch: pytest.MonkeyPatch):
    """A stubbed engine that reads only markers must produce no findings."""
    import tanuh_deidentifier.pixels as pixels_module

    box = [[0, 0], [10, 0], [10, 10], [0, 10]]

    def fake_engine():
        class Engine:
            def __call__(self, img):
                return ([[box, "MLO", 0.99]], None)

        return Engine()

    pixels_module._ocr_engine.cache_clear()
    monkeypatch.setattr(pixels_module, "_ocr_engine", fake_engine)
    try:
        ds = pydicom.dcmread(io.BytesIO(make_text_dicom_bytes("MLO")))
        assert check_pixels_dataset(ds) == ()
    finally:
        monkeypatch.undo()
        pixels_module._ocr_engine.cache_clear()


def test_non_marker_text_flagged_without_echoing_it(monkeypatch: pytest.MonkeyPatch):
    import tanuh_deidentifier.pixels as pixels_module

    box = [[0, 0], [10, 0], [10, 10], [0, 10]]

    def fake_engine():
        class Engine:
            def __call__(self, img):
                return ([[box, "JANE DOE", 0.99]], None)

        return Engine()

    pixels_module._ocr_engine.cache_clear()
    monkeypatch.setattr(pixels_module, "_ocr_engine", fake_engine)
    try:
        ds = pydicom.dcmread(io.BytesIO(make_text_dicom_bytes("anything")))
        findings = check_pixels_dataset(ds)
        assert len(findings) == 1
        assert findings[0].code == BURNED_IN_TEXT
        assert findings[0].severity is Severity.ERROR
        assert "JANE" not in str(findings[0].message)
    finally:
        monkeypatch.undo()
        pixels_module._ocr_engine.cache_clear()


def test_multiframe_sampling_first_middle_last(monkeypatch: pytest.MonkeyPatch):
    import numpy as np

    import tanuh_deidentifier.pixels as pixels_module

    seen_shapes: list[tuple[int, ...]] = []

    def fake_engine():
        class Engine:
            def __call__(self, img):
                seen_shapes.append(tuple(img.shape))
                return None, None

        return Engine()

    pixels_module._ocr_engine.cache_clear()
    monkeypatch.setattr(pixels_module, "_ocr_engine", fake_engine)
    try:
        ds = pydicom.dcmread(io.BytesIO(make_multiframe_bytes(5)))
        assert check_pixels_dataset(ds) == ()
        assert len(seen_shapes) == 3  # first, middle, last
    finally:
        monkeypatch.undo()
        pixels_module._ocr_engine.cache_clear()
        _ = np  # referenced to keep the import meaningful


def test_undecodable_pixel_data_is_an_error(tmp_path: Path):
    data = make_text_dicom_bytes("x")
    ds = pydicom.dcmread(io.BytesIO(data))
    ds.PixelData = b"\x00\x01"  # wrong length; decoding raises
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    result = audit_bytes(buf.getvalue(), "broken_px", check_pixels=True)
    assert not result.ok
    assert PIXEL_DECODE_ERROR in set(result.codes())


@pytest.mark.slow_ocr
def test_real_ocr_clean_vs_burned_in_text(tmp_path: Path):
    # Audit pixel behaviour on already-de-identified bytes, so header findings cannot mask it.
    from tanuh_deidentifier.dicom import deidentify_bytes

    def deidentified(data: bytes, name: str) -> bytes:
        result = deidentify_bytes(
            data, tmp_path / f"{name}.dcm", tmp_path / "_review", source_key=name, key=KEY
        )
        assert result.output_rel is not None, result.to_dict()
        return Path(result.output_rel).read_bytes()

    clean = audit_bytes(
        deidentified(make_text_dicom_bytes(None), "clean"), "clean_px", check_pixels=True
    )
    assert clean.ok, clean.to_dict()

    burned = audit_bytes(
        deidentified(make_text_dicom_bytes("PATIENT JANE DOE"), "burned"),
        "burned_px",
        check_pixels=True,
    )
    assert not burned.ok
    assert BURNED_IN_TEXT in set(burned.codes())
    assert "JANE" not in str(burned.to_dict()).upper()
